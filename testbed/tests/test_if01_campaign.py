"""Verify authored fixed-transport IF-01 intents and selected mounted evidence."""

import asyncio
from collections import Counter
from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from test_node_control_native import NativeSerial
from test_node_control_native import native_library as native_library

from lora_testbed import campaign_plans, if01_campaign
from lora_testbed.app import create_app
from lora_testbed.integration_matrices import MatrixRequest, compile_matrix

ROLES = ("A", "B")
TRANSPORTS = ("native_usb", "uart")


def test_sections_cover_all_authored_cases_and_reuse_linked_batch_limits():
    plan = compile_matrix(MatrixRequest(catalog_id="IF-01", transports=list(TRANSPORTS)))
    assert plan["full_plan"] and len(plan["cases"]) == 292
    assert len(compile_matrix(MatrixRequest(catalog_id="IF-01"))["cases"]) == 146
    recovered = []
    for role in ROLES:
        for transport in TRANSPORTS:
            preset = {"role": role, "transport": transport}
            authored = [
                r for r in plan["cases"] if (r["role"], r["transport"]) == (role, transport)
            ]
            roster = if01_campaign.inventory(preset)
            assert Counter(r["group"] for r in roster) == {
                "C1": 1,
                "C2": 12,
                "C3": 27,
                "C4": 9,
                "C5": 15,
                "C6": 9,
            }
            assert [r["case"].authored_case_id for r in roster] == [r["id"] for r in authored]
            recovered.extend(r["case"].authored_case_id for r in roster)
            for entry, expected in zip(roster, authored, strict=True):
                case = entry["case"]
                assert (entry["cycles"], entry["repetition"]) == (
                    expected["cycles"],
                    expected["repetition"],
                )
                assert entry["cycles"] == (10 if expected["group"] == "C1" else 1)
                budget = if01_campaign.budget(case)
                assert budget["roles"] == [role] and budget["transport"] == transport
                assert budget["requires_attended_port_release"]
                assert budget["blockers"] == entry["blockers"]
                assert budget["schedulable"] == entry["schedulable"]
                if entry["schedulable"]:
                    assert budget["work_cutoff_s"] == 60
                    assert budget["cleanup_reserve_s"] == 15
                    assert budget["duration_bound_s"] == 75
                else:
                    assert budget["duration_bound_s"] is None
            blocked = [entry for entry in roster if not entry["schedulable"]]
            assert Counter(case["evidence_scope"] for case in blocked) == {
                "attended_boot_transition": 3,
                "attended_reconnect": 3,
            }
            ready = list(if01_campaign.expand_preset(preset))
            assert len(ready) == 67
            expanded = [
                {"id": case.authored_case_id, **if01_campaign.budget(case)} for _, case in ready
            ]
            batches = campaign_plans.batches(expanded, str(uuid4()))
            assert [batch["case_count"] for batch in batches] == [24, 24, 19]
            assert [batch["duration_bound_s"] for batch in batches] == [1800, 1800, 1425]
    assert recovered == [r["id"] for r in plan["cases"]]


def test_if01_intents_and_preflight_reject_foreign_section_and_free_form_overrides():
    section = {"role": "B", "transport": "uart"}
    selected = if01_campaign.inventory(section)[0]["case"]
    with pytest.raises(ValidationError, match="frozen"):
        selected.transport = "native_usb"
    for key in ("matrix_plan_sha256", "workload_sha256"):
        with pytest.raises(ValueError, match="workload has changed"):
            if01_campaign.budget(selected.model_copy(update={key: "0" * 64}))
    with pytest.raises(ValueError, match="workload has changed"):
        if01_campaign.budget(selected.model_copy(update={"transport": "native_usb"}))
    with pytest.raises(ValidationError, match="extra"):
        if01_campaign.budget(selected.model_dump() | {"timeout_s": 20})

    def fake_preview(request, radio, *, case_ids):
        assert request.transports == ["uart"]
        assert request.roles == ["B"] and case_ids == [selected.matrix_case_id]
        plan = compile_matrix(request, case_ids=case_ids)
        [case] = plan["cases"]
        case.update(ready=False, blockers=["Node B must advertise transport uart"])
        return {**plan, "ready_case_count": 0}

    mocked = SimpleNamespace(matrix_preview=fake_preview)
    response = if01_campaign.preflight(mocked, None, selected)
    assert not response["ready"] and response["schedulable"]
    assert response["blockers"] == ["Node B must advertise transport uart"]
    assert response["hardware_validated"] is False
    for entry in if01_campaign.inventory(section):
        if not entry["schedulable"]:
            blocked = if01_campaign.preflight(None, None, entry["case"])
            assert not blocked["ready"] and blocked["blockers"] == entry["blockers"]


def test_if01_campaign_cannot_mix_in_generic_cases():
    preset = if01_campaign.If01Preset(role="A")
    owned_case = {"label": "Owned serial", "case": preset}
    for role in ROLES:
        generic = {
            "label": f"Generic serial {role}",
            "case": {"kind": "serial_check", "role": role, "cycles": 1},
        }
        with pytest.raises(ValidationError, match="one owned role, transport and authored plan"):
            campaign_plans.CampaignSpec.model_validate(
                {"name": "Mixed serial campaign", "templates": [owned_case, generic]}
            )


@pytest.mark.parametrize("variant", ["valid_control_cycles", "wire_version"])
def test_mounted_selected_if01_child_stays_in_same_owned_role_and_transport(
    tmp_path, native_library, variant
):
    async def scenario():
        app = create_app(data_dir=tmp_path)
        async with app.router.lifespan_context(app):
            host = app.state.host
            node = host.physical["A"]
            serial = NativeSerial(native_library)
            opens = []

            def open_fake(port):
                opens.append(port)
                return serial

            node.opener = open_fake
            await node.connect("isolated-if01-campaign-A")
            binding = {"A": host.adapter.bind("A")}
            plans = if01_campaign.inventory({"role": "A", "transport": "native_usb"})
            intent = next(row["case"] for row in plans if row["variant"] == variant)
            readiness = if01_campaign.preflight(host.procedures, host.radio, intent)
            assert readiness["ready"], readiness
            assert readiness["requires_attended_port_release"]
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://127.0.0.1"
            ) as ui:
                spec = if01_campaign.matrix_request(intent).model_dump()
                body = spec | {"case_ids": [intent.matrix_case_id]}
                response = await ui.post(
                    "/api/procedures/matrix",
                    params={"expected_plan_sha256": intent.matrix_plan_sha256},
                    json=body,
                )
                assert response.status_code == 202, response.text
                run_id = response.json()["id"]
                async with asyncio.timeout(15):
                    await host.procedures.task
                final = (await ui.get(f"/api/procedures/runs/{run_id}")).json()
                selected = final["cases"][0]
                assert selected["assessment"] == "pass", selected
                ledger = list(host.procedures.all_evidence(run_id, case_id=intent.matrix_case_id))
                proof = if01_campaign.child_projection(final, intent, binding, ledger)
                assert proof["assessment"] == proof["procedure_assessment"] == "pass"
                assert proof["cleanup_verified"] and not proof["hardware_validated"]
                assert proof["ledger_entries"] == len(ledger)
                assert proof["requires_attended_port_release"] and node.connected
                assert host.adapter.bind("A") == binding["A"]
                assert opens == ["isolated-if01-campaign-A"]
                assert not host.physical["B"].connected
                assert proof["transport"] == "native_usb"
                if variant == "wire_version":
                    assert proof["evidence_scope"] == "isolated_host_compatibility_fixture"
                    [fixture] = [
                        r["document"]
                        for r in ledger
                        if r["document"].get("direction") == "host_fixture"
                    ]
                    assert fixture["port_closed"]
                    assert not serial.closed
                else:
                    assert proof["cycles"] == 10
                    assert selected["measurements"]["serial_health"]["complete"]
                with pytest.raises(ValueError, match="conflicts"):
                    if01_campaign.child_projection(final, intent, binding, [])
                wrong = deepcopy(final)
                wrong["connection_transports"]["A"] = "uart"
                with pytest.raises(ValueError, match="case and serial binding"):
                    if01_campaign.child_projection(wrong, intent, binding, ledger)
                wrong = deepcopy(ledger)
                wrong[0]["case_id"] = "foreign"
                with pytest.raises(ValueError, match="different case"):
                    if01_campaign.child_projection(final, intent, binding, wrong)
                partial = deepcopy(final)
                partial.update(status="cancelled", assessment="inconclusive")
                partial["cases"][0].update(
                    status="cancelled", assessment="inconclusive", cleanup_verified=None
                )
                stopped = if01_campaign.child_projection(partial, intent, binding, [])
                assert (
                    stopped["assessment"] == "inconclusive" and stopped["cleanup_verified"] is None
                )

    asyncio.run(scenario())
