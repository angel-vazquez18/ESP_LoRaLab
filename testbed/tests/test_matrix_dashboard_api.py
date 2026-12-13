"""Dashboard and CLI use a shared plan, readiness and durable procedure record."""

import asyncio
import hashlib
import io
import json
import zipfile

from httpx import ASGITransport, AsyncClient
from test_multi_fragment_radio import Pair
from test_node_control_native import NativeSerial
from test_node_control_native import native_library as native_library

from lora_testbed.app import create_app
from lora_testbed.integration_matrices import GROUPS
from lora_testbed.physical_campaign_evidence import verify_campaign_bundle


def test_time02_dashboard_previews_authored_cases_and_refuses_live_run(tmp_path, monkeypatch):
    from lora_testbed import app as app_module

    monkeypatch.setattr(app_module, "discover_ports", lambda: [])

    async def scenario():
        app = create_app(tmp_path)
        async with app.router.lifespan_context(app):
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://127.0.0.1"
            ) as ui:
                route = "/api/procedures/matrix"
                request = {"catalog_id": "TIME-02"}
                preview = await ui.post(f"{route}/preview", json=request)
                assert preview.is_success, preview.text
                plan = preview.json()
                assert plan["case_count"] == 42 and plan["ready_case_count"] == 0
                assert not plan["full_plan"] and not plan["hardware_validated"]
                assert {case["group"] for case in plan["cases"]} == set(GROUPS["TIME-02"])
                assert all(
                    case["attended_stages"]
                    and any("instrument" in item for item in case["blockers"])
                    for case in plan["cases"]
                )
                assert all(
                    case["matched_rf_observations_required"] == 100
                    for case in plan["cases"]
                    if case["group"] in ("C1", "C2")
                )
                loaded = await ui.post(
                    f"{route}/preview",
                    json=request | {
                        "time02_load_condition": {
                            "kind": "processing",
                            "profile_id": "fixture-load",
                            "profile_sha256": "a" * 64,
                        }
                    },
                )
                assert loaded.is_success, loaded.text
                loaded_plan = loaded.json()
                assert loaded_plan["case_count"] == 72 and loaded_plan["full_plan"]
                assert loaded_plan["ready_case_count"] == 0
                selected = request | {"case_ids": [plan["cases"][0]["id"]]}
                declined = await ui.post(route, json=selected)
                assert not declined.is_success, declined.text
                assert app.state.host.radio.task is None
                assert app.state.host.procedures.task is None

    asyncio.run(scenario())


def test_if02_campaign_preset_and_selected_case_use_shared_procedure_runner(
    tmp_path, native_library
):
    async def scenario():
        app = create_app(tmp_path)
        async with app.router.lifespan_context(app):
            host = app.state.host
            pair = Pair(host, native_library)
            await pair.connect()
            bridge = asyncio.create_task(pair.bridge())
            try:
                async with AsyncClient(
                    transport=ASGITransport(app=app), base_url="http://127.0.0.1"
                ) as ui:
                    base = "/api/physical-campaigns"
                    response = await ui.post(f"{base}/plans/if-02")
                    assert response.status_code == 201, response.text
                    plan = response.json()
                    assert plan["case_count"] == 30
                    assert all(case["hardware_preflight"]["ready"] for case in plan["cases"])
                    assert all(batch["duration_bound_s"] <= 1800 for batch in plan["batches"])
                    assert len({row["case"]["matrix_case_id"] for row in plan["cases"]}) == 30
                    chosen = plan["cases"][-1]
                    subset = await ui.post(
                        f"{base}/plans",
                        json={
                            "name": "One authored IF-02 recovery case",
                            "templates": [{"label": chosen["label"], "case": chosen["case"]}],
                        },
                    )
                    assert subset.status_code == 201, subset.text
                    started = await ui.post(
                        f"{base}/executions", json={"plan_id": subset.json()["id"]}
                    )
                    assert started.status_code == 202, started.text
                    identifier = started.json()["id"]
                    async with asyncio.timeout(35):
                        await host.physical_campaigns.task
                    results = (await ui.get(f"{base}/executions/{identifier}")).json()
                    assert results["status"] == "completed"
                    assert not results["hardware_qualified"]
                    [case] = results["cases"]
                    proof = case["if02_result"]
                    assert proof["assessment"] == "pass" and proof["cleanup_verified"]
                    assert proof["matrix_case_id"] == chosen["case"]["matrix_case_id"]
                    assert len(proof["linked_radio_run_ids"]) == 2
                    assert all(batch["cleanup"]["confirmed"] for batch in results["batch_runtime"])
                    campaign = await ui.get(f"{base}/executions/{identifier}/export")
                    assert campaign.status_code == 200, campaign.text
                    assert verify_campaign_bundle(campaign.content)["child_count"] == 1
                    scoped = await ui.get(
                        f"/api/procedures/runs/{proof['procedure_id']}/export/zip",
                        params={"case_id": proof["matrix_case_id"]},
                    )
                    assert scoped.status_code == 200 and len(pair.frames) == 1
            finally:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)

    asyncio.run(scenario())


def test_if02_case_zip_includes_only_its_bound_radio_children(tmp_path, native_library):
    async def scenario():
        app = create_app(tmp_path)
        async with app.router.lifespan_context(app):
            host = app.state.host
            pair = Pair(host, native_library)
            await pair.connect()
            bridge = asyncio.create_task(pair.bridge())
            try:
                async with AsyncClient(
                    transport=ASGITransport(app=app), base_url="http://127.0.0.1"
                ) as ui:
                    payload = {
                        "catalog_id": "IF-02",
                        "groups": ["C1", "C3"],
                        "directions": ["A_TO_B"],
                        "repetitions": 1,
                        "messages_per_case": 2,
                    }
                    endpoint = "/api/procedures/matrix"
                    plan = (await ui.post(f"{endpoint}/preview", json=payload)).json()
                    assert plan["ready_case_count"] == 2
                    reply = await ui.post(
                        endpoint,
                        params={"expected_plan_sha256": plan["sha256"]},
                        json=payload,
                    )
                    assert reply.status_code == 202, reply.text
                    async with asyncio.timeout(35):
                        await host.procedures.task
                    run = host.procedures.get(reply.json()["id"])
                    assert run["assessment"] == "pass"
                    assert not run["hardware_validated"]
                    for case in run["cases"]:
                        response = await ui.get(
                            f"/api/procedures/runs/{run['id']}/export/zip",
                            params={"case_id": case["id"]},
                        )
                        assert response.status_code == 200, response.text
                        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
                            prefix = f"case-evidence/{case['id']}/"
                            index = json.loads(archive.read(prefix + "radio-index.json"))
                            entries = index["children"]
                            assert [row["radio_run_id"] for row in entries] == case["run_ids"]
                            assert sorted(n for n in archive.namelist() if n.endswith(".zip")) == (
                                sorted(prefix + child["name"] for child in entries)
                            )
                            for child in entries:
                                raw = archive.read(prefix + child["name"])
                                assert hashlib.sha256(raw).hexdigest() == child["sha256"]
                                with zipfile.ZipFile(io.BytesIO(raw)) as nested:
                                    hashes = json.loads(nested.read("sha256.json"))
                                    assert all(
                                        hashlib.sha256(nested.read(name)).hexdigest() == digest
                                        for name, digest in hashes.items()
                                    )
            finally:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)

    asyncio.run(scenario())


def test_dashboard_matrix_honors_exact_preview_and_exports_same_cases(tmp_path, native_library):
    async def scenario():
        app = create_app(tmp_path)
        async with app.router.lifespan_context(app):
            host = app.state.host
            node = host.physical["A"]
            peer = NativeSerial(native_library)
            node.opener = lambda _: peer
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://127.0.0.1"
            ) as ui:
                state = (await ui.get("/api/state")).json()
                options = state["procedures"]["matrix_options"]
                assert set(options) == set(GROUPS)
                assert options["SEC-04"]["kind"] == "local"
                assert options["PKT-01"]["choose_security"]
                assert options["IF-01"]["groups"] == list(GROUPS["IF-01"])
                endpoint = "/api/procedures/matrix"
                c7 = {"catalog_id": "IF-03", "groups": ["C7"], "repetitions": 1}
                default_rerun = (await ui.post(f"{endpoint}/preview", json=c7)).json()
                chosen_rerun = c7 | {"rerun_case_ordinals": [4, 2]}
                prepared = await ui.post(f"{endpoint}/preview", json=chosen_rerun)
                assert prepared.status_code == 200
                assert prepared.json()["cases"][0]["rerun_case_ordinals"] == [2, 4]
                assert prepared.json()["sha256"] != default_rerun["sha256"]
                invalid_rerun = await ui.post(
                    f"{endpoint}/preview", json=c7 | {"rerun_case_ordinals": [2, 2]}
                )
                assert invalid_rerun.status_code == 400
                assert (await ui.post(endpoint, json=chosen_rerun)).status_code == 400
                args = {
                    "catalog_id": "IF-01",
                    "groups": ["C2", "C1"],
                    "roles": ["A"],
                    "repetitions": 1,
                    "valid_cycles": 1,
                }
                disconnected = (await ui.post(f"{endpoint}/preview", json=args)).json()
                assert disconnected["ready_case_count"] == 0
                await node.connect("fixture-only-A")
                full = (await ui.post(f"{endpoint}/preview", json=args)).json()
                assert full["ready_case_count"] > 1
                chosen = next(case["id"] for case in full["cases"] if case["group"] == "C1")
                selected = args | {"case_ids": [chosen]}
                response = await ui.post(f"{endpoint}/preview", json=selected)
                assert response.status_code == 200
                plan = response.json()
                assert plan["ready_case_count"] == 1 and not plan["full_plan"]
                assert [case["id"] for case in plan["cases"]] == [chosen]
                for case_ids in ([chosen, chosen], ["unknown-case"]):
                    invalid = await ui.post(
                        f"{endpoint}/preview", json=args | {"case_ids": case_ids}
                    )
                    assert invalid.status_code == 400
                missing_preview = await ui.post(endpoint, json=selected)
                assert missing_preview.status_code == 400
                mismatched = await ui.post(
                    endpoint + "?expected_plan_sha256=" + full["sha256"], json=selected
                )
                assert mismatched.status_code == 409
                assert host.procedures.runs() == [] and not host.busy
                started = await ui.post(
                    endpoint + "?expected_plan_sha256=" + plan["sha256"], json=selected
                )
                assert started.status_code == 202
                run_id = started.json()["id"]
                async with asyncio.timeout(10):
                    await host.procedures.task
                inactive = await ui.post(f"/api/procedures/stop?expected_run_id={run_id}")
                assert inactive.status_code == 409
                state = (await ui.get("/api/state")).json()
                assert state["procedures"]["runs"][0]["procedure_revision"]
                base = f"/api/procedures/runs/{run_id}"
                result = (await ui.get(base)).json()
                assert result["sha256"] == plan["sha256"]
                assert result["status"] == "completed" and result["assessment"] == "pass"
                assert not result["hardware_validated"]
                [case] = result["cases"]
                assert case["id"] == plan["cases"][0]["id"]
                response = await ui.get(f"{base}/evidence", params={"case_id": case["id"]})
                assert response.json()["events"]
                exported = await ui.get(f"{base}/export/zip")
                assert exported.status_code == 200
                with zipfile.ZipFile(io.BytesIO(exported.content)) as bundle:
                    assert bundle.testzip() is None
                    assert all(
                        name in bundle.namelist() for name in ("procedure.json", "cases.csv")
                    )
                scoped = await ui.get(f"{base}/export/zip", params={"case_id": case["id"]})
                assert scoped.status_code == 200
                assert (
                    scoped.headers["x-content-sha256"] == hashlib.sha256(scoped.content).hexdigest()
                )
                with zipfile.ZipFile(io.BytesIO(scoped.content)) as bundle:
                    manifest = json.loads(bundle.read("manifest.json"))
                    assert manifest["scope"]["case_id"] == case["id"]
                    parent = json.dumps(
                        host.procedures.get(run_id), sort_keys=True, separators=(",", ":")
                    ).encode()
                    assert (
                        manifest["scope"]["source_procedure_sha256"]
                        == hashlib.sha256(parent).hexdigest()
                    )
                    assert all(
                        hashlib.sha256(bundle.read(name)).hexdigest() == digest
                        for name, digest in manifest["sha256"].items()
                    )
                    assert [
                        row["id"] for row in json.loads(bundle.read("procedure.json"))["cases"]
                    ] == [case["id"]]
                    assert all(
                        json.loads(line)["case_id"] == case["id"]
                        for line in bundle.read("evidence.jsonl").splitlines()
                    )
                missing = await ui.get(f"{base}/export/zip", params={"case_id": "unknown-case"})
                assert missing.status_code == 404

    asyncio.run(scenario())
