"""Named MEM-01 campaign intent, ownership, scheduling, and retained procedure evidence."""

import asyncio
import hashlib
import io
import json
from collections import Counter
from threading import Event, get_ident
from uuid import UUID
from zipfile import ZipFile

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from test_memory_matrix import pace_native_clock
from test_multi_fragment_radio import Pair
from test_node_control_native import native_library as native_library

from lora_testbed import campaign_plans, mem01_campaign
from lora_testbed.app import create_app
from lora_testbed.campaign_plans import CampaignSpec, batches, expand
from lora_testbed.host import Host
from lora_testbed.physical_campaign_evidence import verify_campaign_bundle

PLAN_ID = str(UUID(int=1))


def authored_spec(limits=None, *, role=None, **options):
    return CampaignSpec.model_validate(
        {
            "name": "Authored MEM-01",
            "templates": [
                {
                    "label": "MEM-01",
                    "case": {
                        "kind": mem01_campaign.PRESET_KIND,
                        "local_role": role,
                        "message_limits": limits,
                    },
                }
            ],
            **options,
        }
    )


def selected_spec(*cases):
    return CampaignSpec.model_validate(
        {
            "name": "Selected authored MEM-01 cases",
            "templates": [{"label": case["label"], "case": case["case"]} for case in cases],
        }
    )


async def wait_for_owned_idle_health(host, bindings):
    """Wait for new periodic health from the exact enrolled fixture connections."""
    received = set()
    ready = asyncio.Event()
    listeners = {}

    def listen(node, binding, original):
        def on_event(role, event):
            original(role, event)
            if (
                event["name"] == "health"
                and (role, event["node_role"], event["device_id"], event["boot_id"])
                == (binding["role"], binding["role"], binding["device_id"], binding["boot_id"])
                and node.connection_id == binding["connection_id"]
                and node.connected
                and event["data"]["state"] == "idle"
                and event["data"]["operation_id"] is None
                and event["data"]["run_id"] is None
                and not event["data"]["security_ready"]
            ):
                received.add(role)
                if received == bindings.keys():
                    ready.set()

        return on_event

    try:
        for role, binding in bindings.items():
            node = host.adapter.current(binding)
            listeners[role] = node.on_event
            node.on_event = listen(node, binding, node.on_event)
        async with asyncio.timeout(5):
            await ready.wait()
    finally:
        for role, listener in listeners.items():
            host.physical[role].on_event = listener


def test_atomic_campaign_expands_authored_repetitions_under_existing_template_bound():
    mem01_campaign._plan.cache_clear()
    spec = authored_spec({"A": 65536, "B": 65536})
    cases = expand(spec, PLAN_ID)
    assert len(spec.templates) == 1 and len(cases) == 96
    assert Counter(row["case"]["group"] for row in cases) == {
        "C1": 6,
        "C2": 36,
        "C3": 36,
        "C4": 6,
        "C5": 12,
    }
    assert {row["repetition"] for row in cases} == {1, 2, 3}
    assert all(row["case"]["kind"] == mem01_campaign.KIND for row in cases)
    assert [row["case"]["authored_case_id"].split("-")[2] for row in cases] == [
        f"{i:03d}" for i in range(1, 97)
    ]
    assert len({row["id"] for row in cases}) == 96
    assert all(
        row["work_cutoff_s"] + mem01_campaign.CLEANUP_RESERVE_S == row["duration_bound_s"]
        for row in cases
    )
    for row in cases:
        budget = mem01_campaign.budget(row["case"])
        if row["case"]["group"] == "C4":
            assert budget["observation_ms"] is None
            assert budget["observation_basis"] == "bound_idle_readbacks"
        else:
            assert budget["observation_ms"] == 30000
    planned = batches(cases, PLAN_ID)
    assert [value for batch in planned for value in batch["case_ids"]] == [
        row["id"] for row in cases
    ]
    assert all(
        len(batch["case_ids"]) <= 64 and batch["duration_bound_s"] <= 1800 for batch in planned
    )
    for batch in planned:
        children = [row for row in cases if row["batch_id"] == batch["id"]]
        assert batch["duration_bound_s"] == sum(row["duration_bound_s"] for row in children)

    compiled = mem01_campaign._plan.cache_info().misses
    randomized = expand(authored_spec({"A": 65536, "B": 65536}, order="randomized"), PLAN_ID)
    assert mem01_campaign._plan.cache_info().misses == compiled
    assert {row["id"] for row in randomized} == {row["id"] for row in cases}
    assert [row["id"] for row in randomized] != [row["id"] for row in cases]
    with pytest.raises(ValidationError, match="already declare"):
        authored_spec({"A": 65536, "B": 65536}, repetitions=2)
    with pytest.raises(ValidationError, match="at most 64"):
        CampaignSpec(
            name="Too many user templates",
            templates=[spec.templates[0].model_copy(update={"label": str(i)}) for i in range(65)],
        )


def test_local_campaign_intents_independent_of_other_node_and_pair_caps(tmp_path, monkeypatch):
    host = Host(tmp_path)
    try:
        with pytest.raises(ValueError, match="Both node message limits"):
            host.create_mem01_campaign()
        local = host.create_mem01_campaign("B")
        assert local["case_count"] == 15
        assert {row["case"]["group"] for row in local["cases"]} == {"C1", "C3"}
        assert all(row["roles"] == ["B"] and row["required_nodes"] == 1 for row in local["cases"])
        assert all(not row["hardware_preflight"]["ready"] for row in local["cases"])
        assert all(
            not any("Node A" in reason for reason in row["hardware_preflight"]["blockers"])
            for row in local["cases"]
        )

        a_lower_cap = {"A": 48000, "B": 65536}
        caps = a_lower_cap.copy()
        monkeypatch.setattr(host.procedures.matrices, "message_limits", lambda _: caps)
        paired = host.create_mem01_campaign()
        assert paired["case_count"] == 90
        assert Counter(row["case"]["group"] for row in paired["cases"])["C2"] == 30
        refusal = [row for row in paired["cases"] if row["case"]["group"] == "C4"]
        assert {tuple(row["case"]["message_limits"].values()) for row in refusal} == {
            (48000, 65536)
        }
        caps = {"A": 48000, "B": 48000}
        stale = host.campaign_case_preflight(refusal[0])
        assert not stale["ready"] and "changed" in stale["blockers"][0]
        with pytest.raises(ValueError, match="advertised message limits have changed"):
            asyncio.run(
                host.start_procedure_matrix(
                    mem01_campaign.matrix_request(refusal[0]["case"]),
                    _expected_message_limits=a_lower_cap,
                )
            )
        retained_local = next(
            row for row in paired["cases"] if row["case"]["group"] == "C3" and row["roles"] == ["B"]
        )
        caps = None
        bound_local = host.campaign_case_preflight(retained_local)
        assert bound_local["roles"] == ["B"]
        assert "procedure_plan_sha256" in bound_local
        assert all("advertised" not in reason for reason in bound_local["blockers"])
    finally:
        asyncio.run(host.close())


def test_changed_authored_identity_and_profile_rejected_before_scheduling():
    planned = expand(authored_spec({"A": 65536, "B": 65536}), PLAN_ID)
    first = planned[0]
    for changed in (
        {"authored_case_id": planned[1]["case"]["authored_case_id"]},
        {"matrix_plan_sha256": "a" * 64},
        {"workload_sha256": "b" * 64},
    ):
        forged = first | {"case": first["case"] | changed}
        with pytest.raises(ValueError, match="workload or its authored case"):
            expand(selected_spec(forged), PLAN_ID)
    repeated = first | {"label": "Repeated template with a different label"}
    with pytest.raises(ValueError, match="cannot repeat an authored case"):
        expand(selected_spec(first, repeated), PLAN_ID)


def test_native_named_campaign_runs_authoritative_c1_and_c2_with_exports(
    tmp_path, native_library, monkeypatch
):
    async def scenario():
        app = create_app(tmp_path)
        async with app.router.lifespan_context(app):
            host = app.state.host
            pair = Pair(host, native_library)
            await pair.connect()
            for peer in pair.serials.values():
                pace_native_clock(peer)
            bridge = asyncio.create_task(pair.bridge())
            try:
                bindings = {role: host.adapter.bind(role) for role in ("A", "B")}
                await wait_for_owned_idle_health(host, bindings)
                async with AsyncClient(
                    transport=ASGITransport(app=app), base_url="http://127.0.0.1"
                ) as ui:
                    base = "/api/physical-campaigns"
                    loop = asyncio.get_running_loop()
                    owner = get_ident()
                    preparing = asyncio.Event()
                    release = Event()
                    original = campaign_plans.expand

                    def held_expand(*args, **kwargs):
                        assert get_ident() != owner
                        loop.call_soon_threadsafe(preparing.set)
                        assert release.wait(8)
                        return original(*args, **kwargs)

                    with monkeypatch.context() as paused:
                        paused.setattr(campaign_plans, "expand", held_expand)
                        pending = asyncio.create_task(ui.post(f"{base}/plans/mem-01"))
                        try:
                            async with asyncio.timeout(5):
                                await preparing.wait()
                                await wait_for_owned_idle_health(host, bindings)
                                assert not pending.done()
                        finally:
                            release.set()
                            named = await pending
                    assert named.status_code == 201, named.text
                    standard = named.json()
                    assert standard["case_count"] == 96
                    await wait_for_owned_idle_health(host, bindings)
                    one_role = await ui.post(f"{base}/plans/mem-01", params={"role": "B"})
                    assert one_role.status_code == 201, one_role.text
                    assert one_role.json()["case_count"] == 15
                    assert all(case["roles"] == ["B"] for case in one_role.json()["cases"])
                    idle = next(
                        row
                        for row in standard["cases"]
                        if row["case"]["group"] == "C1" and row["roles"] == ["B"]
                    )
                    link = next(row for row in standard["cases"] if row["case"]["group"] == "C2")
                    spec = selected_spec(idle, link)
                    planned = await ui.post(f"{base}/plans", json=spec.model_dump())
                    assert planned.status_code == 201, planned.text
                    plan = planned.json()
                    assert all(case["hardware_preflight"]["ready"] for case in plan["cases"])
                    started = await ui.post(f"{base}/executions", json={"plan_id": plan["id"]})
                    assert started.status_code == 202, started.text
                    execution_id = started.json()["id"]
                    async with asyncio.timeout(95):
                        await host.physical_campaigns.task
                    result = (await ui.get(f"{base}/executions/{execution_id}")).json()
                    assert result["status"] == "completed" and not result["hardware_qualified"]
                    assert all(batch["within_limit"] for batch in result["batch_runtime"])
                    assert result["cleanup"]["confirmed"]
                    for runtime, saved in zip(result["cases"], plan["cases"], strict=True):
                        child = runtime["mem01_result"]
                        assert child["assessment"] == "pass" and child["cleanup_verified"]
                        assert child["observation_ms"] == 30000
                        assert child["roles"] == saved["roles"]
                        assert child["matrix_case_id"] == saved["case"]["matrix_case_id"]
                        assert child["authored_case_id"] == saved["case"]["authored_case_id"]
                        assert child["procedure_plan_sha256"] == saved["case"]["matrix_plan_sha256"]
                        procedure = host.procedures.get(child["procedure_id"])
                        assert list(procedure["physical_bindings"]) == child["roles"]
                        assert set(child["observer_evidence"]) == set(child["roles"])
                        if child["group"] == "C2":
                            [radio] = child["radio_run_ids"]
                            assert host.radio.get(radio)["verification"]["bytes_equal"]
                    archive = await ui.get(f"{base}/executions/{execution_id}/export")
                    assert archive.status_code == 200, archive.text
                    assert (
                        archive.headers["X-Content-SHA256"]
                        == hashlib.sha256(archive.content).hexdigest()
                    )
                    assert verify_campaign_bundle(archive.content)["child_count"] == 2
                    with ZipFile(io.BytesIO(archive.content)) as bundle:
                        campaign = json.loads(bundle.read("campaign.json"))
                        for row in campaign["cases"]:
                            child_id = row["mem01_result"]["procedure_id"]
                            assert f"children/procedure/{child_id}.json" in bundle.namelist()
                            assert f"evidence/procedure/{child_id}.jsonl" in bundle.namelist()
            finally:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)

    asyncio.run(scenario())


def test_native_stop_retains_local_case_and_owned_observer_without_peer(tmp_path, native_library):
    from test_node_control_native import NativeSerial

    async def scenario():
        host = Host(tmp_path)
        node = host.physical["A"]
        peer = NativeSerial(native_library)
        node.opener = lambda _: peer
        try:
            await node.connect("isolated-mem01-campaign")
            pace_native_clock(peer)
            standard = host.create_mem01_campaign("A")
            plan = host.campaign_plans.create(selected_spec(standard["cases"][0]))
            started = await host.start_campaign(plan["id"])
            async with asyncio.timeout(8):
                while True:
                    current = host.procedures.current
                    if current and current["cases"][0].get("observation_ids"):
                        break
                    await asyncio.sleep(0.01)
            result = await host.physical_campaigns.cancel(started["id"])
            assert result["status"] == "cancelled" and result["cleanup"]["confirmed"]
            assert set(result["physical_bindings"]) == {"A"}
            [row] = result["cases"]
            assert row["mem01_result"]["status"] == "cancelled"
            assert not row["mem01_result"]["hardware_validated"]
            assert set(row["mem01_result"]["observer_evidence"]) == {"A"}
            assert not (await node.request("memory.status"))["active"]
            assert not host.busy
        finally:
            await host.close()

    asyncio.run(scenario())
