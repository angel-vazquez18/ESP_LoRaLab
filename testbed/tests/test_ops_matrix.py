"""Verify linked bench campaigns and their durable evidence through the shared runner."""

import asyncio
import hashlib
import io
import json
import zipfile
from contextlib import asynccontextmanager
from copy import deepcopy
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from test_multi_fragment_radio import Pair
from test_node_control_native import native_library as native_library

from lora_testbed import campaign_browser, ops_matrix
from lora_testbed.app import create_app
from lora_testbed.campaign_plans import CampaignSpec
from lora_testbed.host import Host
from lora_testbed.integration_matrices import MatrixRequest, compile_matrix


@asynccontextmanager
async def native_ops_browser(tmp_path, native_library):
    app = create_app(tmp_path)
    async with app.router.lifespan_context(app):
        host = app.state.host
        pair = Pair(host, native_library)
        await pair.connect()
        bridge = asyncio.create_task(pair.bridge())
        try:
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://127.0.0.1"
            ) as browser:
                yield browser, host, pair
        finally:
            bridge.cancel()
            await asyncio.gather(bridge, return_exceptions=True)


async def launch_ops(browser, spec):
    request = spec.model_dump(mode="json")
    base = "/api/procedures/matrix"
    preview = await browser.post(base + "/preview", json=request)
    assert preview.status_code == 200, preview.text
    plan = preview.json()
    assert plan["ready_case_count"] == plan["case_count"]
    started = await browser.post(
        base, json=request, params={"expected_plan_sha256": plan["sha256"]}
    )
    assert started.status_code == 202, started.text
    return started.json()["id"]


async def read_saved_ops(browser, identifier):
    base = f"/api/procedures/runs/{identifier}"
    response = await browser.get(base)
    assert response.status_code == 200, response.text
    saved = response.json()
    assert saved["hardware_validated"] is False and saved["full_procedure_passed"] is False
    return saved


async def verify_ops_case_export(browser, identifier, case):
    response = await browser.get(
        f"/api/procedures/runs/{identifier}/export/zip", params={"case_id": case["id"]}
    )
    assert response.status_code == 200, response.text
    assert hashlib.sha256(response.content).hexdigest() == response.headers["X-Content-SHA256"]
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        hashes = manifest["sha256"]
        assert set(archive.namelist()) == set(hashes) | {"manifest.json"}
        for name, sha in hashes.items():
            assert hashlib.sha256(archive.read(name)).hexdigest() == sha
        assert manifest["scope"]["case_id"] == case["id"]
        assert json.loads(archive.read("procedure.json"))["cases"] == [case]
        return [json.loads(line) for line in archive.read("evidence.jsonl").splitlines()]


def test_ops_default_preserves_all_100_unique_linked_cases_and_bounds(tmp_path):
    host = Host(tmp_path)
    try:
        spec = MatrixRequest(catalog_id="OPS-01")
        plan = compile_matrix(spec)
        assert plan["full_plan"]
        stability = [case for case in plan["cases"] if case["group"] == "C6"]
        assert len(stability) == 4
        assert all(
            case["observation_s"] == 3600 and case["firmware_health_hz"] == 1 for case in stability
        )
        assert {case["radio_load_period_s"] for case in stability} == {None, 60}
        assert {(case["direction"], case["variant"]) for case in stability} == {
            (direction, variant)
            for direction in ("A_TO_B", "B_TO_A")
            for variant in ("idle_observation", "loaded_observation")
        }
        restart = [case for case in plan["cases"] if case["group"] == "C3"]
        assert len(restart) == 12
        assert len({(row["variant"], row["direction"], row["repetition"]) for row in restart}) == 12
        assert not compile_matrix(spec.model_copy(update={"ops_observation_s": 5}))["full_plan"]
        stress = next(case for case in plan["cases"] if case["group"] == "C7")
        assert stress["planned_campaign_cases"] == 100
        campaign = host.campaign_plans.preview(ops_matrix.campaign_request(spec, stress))
        assert ops_matrix.verified_batches(campaign, 100)
        assert sum(case["required_nodes"] == 1 for case in campaign["cases"]) == 20
        assert sum(case["required_nodes"] == 2 for case in campaign["cases"]) == 80
        damaged = deepcopy(campaign)
        damaged["batches"][0]["duration_bound_s"] = 1801
        assert not ops_matrix.verified_batches(damaged, 100)
        damaged = deepcopy(campaign)
        damaged["batches"][0]["case_ids"][1] = damaged["batches"][0]["case_ids"][0]
        assert not ops_matrix.verified_batches(damaged, 100)
    finally:
        asyncio.run(host.close())


@pytest.mark.parametrize("operator_mode", ["missing", "observed", "blocked_control"])
def test_ops_quick_campaign_retains_baseline_and_separate_operator_control(
    tmp_path, native_library, monkeypatch, operator_mode
):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, native_library)
        bridge = None
        observe_operator = operator_mode == "observed"
        if operator_mode == "blocked_control":
            preflight = host.campaign_case_preflight

            def block_only_stop_control(case):
                if (
                    case["case"]["kind"] == "known_data"
                    and case["case"]["request"]["message_bytes"] == 1200
                ):
                    return {"ready": False, "blockers": ["Fixture Stop capability unavailable"]}
                return preflight(case)

            monkeypatch.setattr(host, "campaign_case_preflight", block_only_stop_control)
            monkeypatch.setattr(host.campaign_plans, "preflight", block_only_stop_control)
        try:
            await pair.connect()
            bridge = asyncio.create_task(pair.bridge())
            spec = MatrixRequest(
                catalog_id="OPS-01", groups=["C3", "C7"], messages_per_case=1, repetitions=1
            )
            started = await host.start_procedure_matrix(spec)
            async with asyncio.timeout(55):
                pending = host.procedures.task
                if observe_operator:
                    while not campaign_browser.active_case(host):
                        assert not pending.done(), host.procedures.get(started["id"])["reason"]
                        await asyncio.sleep(0.001)
                    identifier = host.physical_campaigns.current["id"]
                    tab, document = str(uuid4()), str(uuid4())
                    for view in ("campaigns", "results", "campaigns"):
                        assert campaign_browser.record(
                            host,
                            identifier,
                            campaign_browser.Observation(
                                tab_id=tab,
                                document_id=document,
                                view=view,
                                navigation_type="navigate",
                            ),
                        )["recorded"]
                    while True:
                        current = host.physical_campaigns.current
                        transfer = host.radio.current
                        if (
                            current
                            and current["name"] == "OPS-01 C7 operator Stop control"
                            and transfer
                            and transfer["stage"] == "transmitting"
                        ):
                            break
                        assert not pending.done(), host.procedures.get(started["id"])["reason"]
                        await asyncio.sleep(0.001)
                    assert campaign_browser.active_case(host) is None
                    stopped = await campaign_browser.cancel(
                        host, current["id"], "Observed fixture Stop"
                    )
                    assert stopped["status"] == "cancelled"
                await pending
            saved = host.procedures.get(started["id"])
            assert saved["status"] == "completed", saved
            assert not saved["hardware_validated"] and not saved["full_procedure_passed"]
            assert all(case["status"] == "blocked" for case in saved["cases"][:-1])
            case = saved["cases"][-1]
            assert case["assessment"] == "inconclusive" and case["cleanup_verified"], case
            measurements = case["measurements"]
            assert measurements["completed_cases"] == measurements["planned_cases"] == 10
            assert measurements["verified_export"]["child_count"] == 26
            baseline, *control_ids = case["campaign_ids"]
            assert case["ops_campaigns"]["baseline"] == baseline
            assert measurements["verified_export"]["execution_id"] == baseline
            assert measurements["navigation"]["verified_in_same_tab"] is observe_operator
            assert measurements["navigation"]["refresh"] is False
            assert measurements["stop_control"]["verified"] is observe_operator, measurements
            assertions = {row["code"]: row["outcome"] for row in case["assertions"]}
            assert assertions["bounded_linkage_and_complete_archive"] == "pass"
            assert assertions["prescribed_100_baseline_cases"] == "inconclusive"
            assert all(batch["within_limit"] for batch in measurements["batch_runtime"])
            original = host.physical_campaigns.get(baseline)
            plan = host.campaign_plans.get(original["plan_id"])
            assert ops_matrix.verified_batch_runtime(plan, original, complete=True)
            original["batch_runtime"][0]["elapsed_ns"] += 1
            assert not ops_matrix.verified_batch_runtime(plan, original, complete=True)
            if operator_mode == "blocked_control":
                assert not control_ids and "stop_control" not in case["ops_campaigns"]
                assert measurements["stop_control_export"] is None
                assert measurements["stop_control"]["blockers"] == [
                    "Fixture Stop capability unavailable"
                ]
            else:
                [control] = control_ids
                assert case["ops_campaigns"]["stop_control"] == control
                assert measurements["stop_control_export"]["execution_id"] == control
                stopped = host.physical_campaigns.get(control)
                if observe_operator:
                    assert stopped["reason"] == "Observed fixture Stop"
                    assert stopped["case_counts"] == {"cancelled": 1, "skipped": 1}
                    assert measurements["stop_control"]["request_to_terminal_ns"] >= 0
                else:
                    assert stopped["case_counts"] == {"completed": 2}
                    assert "actual Stop request" in measurements["stop_control"]["reason"]
        finally:
            if bridge:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("stop_during_load", "final_collection_error"),
    [(False, False), (True, False), (True, True)],
)
def test_ops_stability_tracks_passive_health_and_owns_loaded_transfer_cleanup(
    tmp_path, native_library, monkeypatch, stop_during_load, final_collection_error
):
    class OffsetLoop(asyncio.SelectorEventLoop):
        def time(self):
            return super().time() + 1_000_000

    async def scenario():
        async with native_ops_browser(tmp_path, native_library) as (browser, host, pair):
            spec = MatrixRequest(
                catalog_id="OPS-01",
                groups=["C6"],
                directions=["B_TO_A"],
                ops_observation_s=7,
            )
            identifier = await launch_ops(browser, spec)
            async with asyncio.timeout(25):
                if stop_during_load:
                    while not host.radio.busy:
                        await asyncio.sleep(0.02)
                    if final_collection_error:
                        original = host.store.node_health_after

                        def collect(cursor):
                            if host.procedures.task.cancelling():
                                raise OSError("Fixture final health read failed")
                            return original(cursor)

                        monkeypatch.setattr(host.store, "node_health_after", collect)
                    stopped = await browser.post(
                        "/api/procedures/stop", params={"expected_run_id": identifier}
                    )
                    assert stopped.status_code == 200, stopped.text
                else:
                    await host.procedures.task
            saved = await read_saved_ops(browser, identifier)
            idle, loaded = saved["cases"]
            assert idle["assessment"] == "pass" and idle["cleanup_verified"], idle
            assert not idle["run_ids"] and idle["measurements"]["planned_loads"] == 0
            assert all(
                metrics["samples"] >= 5 and metrics["max_gap_us"] < 2_000_000
                for metrics in idle["measurements"]["health"].values()
            )
            for metrics in idle["measurements"]["health"].values():
                resources = metrics["node_resources"]
                assert resources["node_allocation_failures"] == {"before": 0, "after": 0}
                assert (
                    resources["measurements"]["serial_tx_queued"]["samples"]
                    == metrics["samples"] + 2
                )
                assert resources["queue_capacities_records"]["telemetry_queue_records"] > 0
                assert metrics["baseline_counters"]["node_reply_drops"] == 0
            assert loaded["cleanup_verified"], loaded
            [child_id] = loaded["run_ids"]
            child = host.radio.get(child_id)
            if stop_during_load:
                assert saved["status"] == loaded["status"] == child["status"] == "cancelled"
                partial = loaded["measurements"]
                assert partial["full_observation_window"] is False
                assert partial["observed_host_seconds"] < loaded["observation_s"]
                assert partial["health_collection_error"] == (
                    "Fixture final health read failed" if final_collection_error else None
                )
            else:
                assert saved["status"] == "completed" and loaded["assessment"] == "pass", loaded
                assert loaded["measurements"]["verified_loads"] == 1
                assert loaded["measurements"]["full_observation_window"] is True
                assert loaded["measurements"]["health_collection_error"] is None
                assert child["verification"]["bytes_equal"]
                assert [role for role, _ in pair.frames] == ["B"]
            assert child["cleanup"]["confirmed"]
            assert all(
                not node.rf_run_id and node.health.state == "idle"
                for node in host.physical.values()
            )
            records = [
                row["document"] for row in await verify_ops_case_export(browser, identifier, loaded)
            ]
            assert any("host_peak_rss_bytes" in row for row in records)
            [terminal] = [row for row in records if "stability_observation" in row]
            assert terminal["stability_observation"] == loaded["measurements"]
            assert set(terminal["final_status"]) == {"A", "B"}
            assert all(
                ops_matrix.idle_status(status) for status in terminal["final_status"].values()
            )
            assert not terminal["cleanup_errors"]
            assert any(
                row["host_command_pending"].keys() == {"A", "B"}
                and row["browser_heap_bytes"] is None
                for row in records
                if "host_command_pending" in row
            )
            assert all(
                row["document"]["name"] == "health"
                for batch in records
                for row in batch.get("periodic_health", [])
            )

    with asyncio.Runner(loop_factory=OffsetLoop) as runner:
        runner.run(scenario())


def test_ops_control_faults_preserve_configuration_and_recover_in_both_directions(
    tmp_path, native_library
):
    async def scenario():
        async with native_ops_browser(tmp_path, native_library) as (browser, host, pair):
            spec = MatrixRequest(catalog_id="OPS-01", groups=["C4"])
            identifier = await launch_ops(browser, spec)
            async with asyncio.timeout(35):
                await host.procedures.task
            saved = await read_saved_ops(browser, identifier)
            assert saved["status"] == "completed" and saved["assessment"] == "pass", saved
            assert len(saved["cases"]) == 12
            for case in saved["cases"]:
                assert case["cleanup_verified"]
                result = case["measurements"]
                assert result["target_role"] == case["direction"][0]
                before, after = [host.radio.get(identifier) for identifier in case["run_ids"]]
                assert before["session_id"] != after["session_id"]
                assert before["verification"]["sha256"] == after["verification"]["sha256"]
                assert (
                    before["verification"]["bytes_equal"] and after["verification"]["bytes_equal"]
                )
                request = ops_matrix.known_data_request(case, spec.seed + case["repetition"] - 1)
                verified = ops_matrix.assess_control_series(
                    host.radio, saved["physical_bindings"], request, before, after
                )
                assert verified["verified"], verified
                damaged = deepcopy(after)
                damaged["physical_bindings"][case["direction"][0]]["connection_id"] = str(uuid4())
                report = ops_matrix.assess_control_series(
                    host.radio, saved["physical_bindings"], request, before, damaged
                )
                assert not report["verified"] and "owned recovery workload" in report["reason"]
                misleading = deepcopy([before, after])
                for child in misleading:
                    child["verification"]["sha256"] = "0" * 64
                report = ops_matrix.assess_control_series(
                    host.radio, saved["physical_bindings"], request, *misleading
                )
                assert not report["verified"] and "independent source bytes" in report["reason"]
                rows = await verify_ops_case_export(browser, identifier, case)
                assert [
                    row["document"]["child_run_id"]
                    for row in rows
                    if "child_run_id" in row["document"]
                ] == case["run_ids"]
                control = result["control"]
                if case["variant"] == "invalid_configuration":
                    assert control["observed_error"] == "INVALID_ARGUMENT"
                    assert control["configuration_before"] == control["configuration_after"]
                else:
                    assert control["timed_out"] and len(control["operation_results"]) == 1
            assert [role for role, _ in pair.frames] == [
                case["direction"][0] for case in saved["cases"] for _ in range(2)
            ]

    asyncio.run(scenario())


def test_ops_receive_gap_preserves_verified_bytes_and_excludes_rf_loss(tmp_path, native_library):
    async def scenario():
        async with native_ops_browser(tmp_path, native_library) as (browser, host, pair):
            spec = MatrixRequest(catalog_id="OPS-01", groups=["C5"])
            identifier = await launch_ops(browser, spec)
            async with asyncio.timeout(35):
                await host.procedures.task
            saved = await read_saved_ops(browser, identifier)
            assert saved["status"] == "completed" and saved["assessment"] == "pass", saved
            assert len(saved["cases"]) == 6
            for case in saved["cases"]:
                assert case["cleanup_verified"] and case["assessment"] == "pass", case
                result = case["measurements"]
                assert result["excluded_from_rf_loss_analysis"] and result["verified_recovery"]
                before, trial, after = [
                    host.radio.get(identifier) for identifier in case["run_ids"]
                ]
                assert len({child["session_id"] for child in (before, trial, after)}) == 3
                assert before["status"] == after["status"] == "completed"
                assert trial["status"] == "failed" and trial["cleanup"]["confirmed"]
                assert all(child["verification"]["bytes_equal"] for child in (before, trial, after))
                assert (
                    len({child["verification"]["sha256"] for child in (before, trial, after)}) == 1
                )
                accounting = trial["accounting"]
                assert accounting["reason_code"] == "telemetry_gap"
                assert accounting["evidence_complete"] is False
                assert "unique_original_delivery_ratio" not in accounting
                assert "goodput_bps" not in accounting
                fixture = result["fixture"]
                receiver = trial["receiver"]
                assert (
                    fixture["role"] == receiver and fixture["omitted_event"]["name"] == "rx.frame"
                )
                assert fixture["omitted_event"]["run_id"] == trial["id"]
                assert fixture["deltas"][receiver] == {
                    "event_gaps": 1,
                    "framing_errors": 0,
                    "telemetry_drops": 0,
                }
                assert not any(
                    event["role"] == receiver and event["name"] == "rx.frame"
                    for event in trial["events"]
                )
                report = ops_matrix.receive_gap_report(trial)
                assert (
                    report["verified"]
                    and report["omitted_event_seq"] < report["next_acceptance_event_seq"]
                )
                assert all(value is None for value in report["dependent_metrics"].values())
                damaged = deepcopy(trial)
                damaged["receive_evidence_gap"]["omitted_event"]["data"]["crc_ok"] = False
                assert not ops_matrix.receive_gap_report(damaged)["verified"]
                damaged = deepcopy(trial)
                damaged["accounting"]["goodput_bps"] = 0
                assert not ops_matrix.receive_gap_report(damaged)["verified"]
                request = ops_matrix.known_data_request(case, spec.seed + case["repetition"] - 1)
                verified = ops_matrix.assess_control_series(
                    host.radio, saved["physical_bindings"], request, before, trial, after
                )
                assert verified["verified"], verified
                rows = await verify_ops_case_export(browser, identifier, case)
                assert any("telemetry_gap_assessment" in row["document"] for row in rows)
            assert [role for role, _ in pair.frames] == [
                case["direction"][0] for case in saved["cases"] for _ in range(3)
            ]
            assert all(not node.rf_run_id for node in host.physical.values())

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("variant", "direction"), [("restart_active", "A_TO_B"), ("restart_paused", "B_TO_A")]
)
@pytest.mark.parametrize("catalog", ["OPS-01", "IF-03"])
def test_restart_checks_saved_checkpoint_and_explicit_fresh_campaign(
    tmp_path, native_library, variant, direction, catalog
):
    async def scenario():
        campaign = catalog == "IF-03"
        group, input_key = (
            ("C6", "campaign_restart_evidence") if campaign else ("C3", "ops_restart_evidence")
        )
        arguments = {
            "catalog_id": catalog,
            "groups": [group],
            "repetitions": 1,
            "messages_per_case": 2 if campaign else 1,
        }
        expected_spec = {
            "name": "Restart test",
            "repetitions": 2,
            "directions": [direction],
            "templates": [{"label": "known data", "case": {"kind": "known_data"}}],
        }
        before = Host(tmp_path)
        pair = Pair(before, native_library)
        await pair.connect()
        bridge = None
        try:
            if variant == "restart_paused":
                bridge = asyncio.create_task(pair.bridge())
            if campaign:
                choice = (variant, 1, 743, arguments["messages_per_case"])
                preview = before.preview_if03_restart(*choice)
                assert preview["ready"] and preview["case_count"] == 6
                with pytest.raises(RuntimeError, match="trial plan changed"):
                    await before.start_if03_restart(*choice, "0" * 64)
                started = await before.start_if03_restart(*choice, preview["plan_sha256"])
                saved = before.campaign_plans.get(started["plan_id"])
                assert len(saved["cases"]) == 6 and saved["if03"]["restart_variant"] == variant
            else:
                plan = before.campaign_plans.create(CampaignSpec.model_validate(expected_spec))
                started = await before.start_campaign(plan["id"])
            identifier = started["id"]
            async with asyncio.timeout(5):
                while not before.radio.current or before.radio.current["stage"] != "transmitting":
                    await asyncio.sleep(0.005)
                if variant == "restart_paused":
                    before.physical_campaigns.pause(identifier)
                    while before.physical_campaigns.current["status"] != "paused":
                        await asyncio.sleep(0.005)
        finally:
            await before.close()
            if bridge:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)

        app = create_app(tmp_path)
        async with app.router.lifespan_context(app):
            host = app.state.host
            campaigns = host.physical_campaigns
            original = campaigns.get(identifier)
            assert original["status"] == "interrupted"
            assert original["reason_code"] == "host_shutdown"
            assert not host.busy and not any(node.connected for node in host.physical.values())
            with pytest.raises(ValueError, match="not active"):
                campaigns.resume(identifier)
            case_id = original["cases"][0]["case_id"]
            new_pair = Pair(host, native_library)
            await new_pair.connect()
            bridge = asyncio.create_task(new_pair.bridge())
            try:
                if campaign:
                    with pytest.raises(ValueError, match="reserved for IF-03"):
                        await host.rerun_campaign(identifier, [case_id])
                    fresh = await host.recover_if03_restart(identifier)
                else:
                    fresh = await host.rerun_campaign(identifier, [case_id])
                async with asyncio.timeout(8):
                    await campaigns.task
            finally:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            assert [role for role, _ in new_pair.frames] == [
                original["cases"][0]["direction"][0]
            ] * arguments["messages_per_case"]
            assert campaigns.get(fresh["id"])["status"] == "completed"
            for node in host.physical.values():
                await node.close()
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://127.0.0.1"
            ) as ui:
                endpoint = "/api/procedures/matrix"
                plan = (await ui.post(f"{endpoint}/preview", json=arguments)).json()
                assert plan["ready_case_count"] == 0 and plan["case_count"] == (
                    2 if campaign else 4
                )
                arguments[input_key] = [
                    {
                        "variant": variant,
                        **({} if campaign else {"direction": direction}),
                        "repetition": 1,
                        "interrupted": identifier,
                        "recovery": str(uuid4()),
                    }
                ]
                missing = (await ui.post(f"{endpoint}/preview", json=arguments)).json()
                assert missing["ready_case_count"] == 0
                assert ["Unknown physical campaign execution"] in [
                    row["blockers"] for row in missing["cases"]
                ]
                arguments[input_key][0]["recovery"] = fresh["id"]
                plan = (await ui.post(f"{endpoint}/preview", json=arguments)).json()
                assert plan["ready_case_count"] == 1
                accepted = await ui.post(
                    f"{endpoint}?expected_plan_sha256={plan['sha256']}",
                    json=arguments,
                )
                assert accepted.status_code == 202, accepted.json()
                async with asyncio.timeout(5):
                    await host.procedures.task
                saved = host.procedures.get(accepted.json()["id"])
                [case] = [row for row in saved["cases"] if row["status"] != "blocked"]
                assert case["assessment"] == "pass" and case["cleanup_verified"], case
                assert case["campaign_ids"] == [identifier, fresh["id"]]
                assert case["measurements"]["verification"]["bytes_equal"]
                assert not saved["hardware_validated"] and not saved["full_procedure_passed"]
                assert not host.busy and not saved["physical_bindings"]
                if campaign:
                    assert case["measurements"]["campaign_trials"] == 6
                    assert case["measurements"]["campaign_case_counts"]["skipped"] == 5
                    assert case["measurements"]["messages_per_case"] == 2
                    timing = await ui.get(f"/api/radio/runs/{case['run_ids'][-1]}/timing")
                    assert timing.status_code == 200
                    report = timing.json()
                    assert report["message_id"] == 2 and not report["hardware_validated"]
                    assert report["valid_rx_intervals"] == 0
                    assert (
                        report["observations"][0]["projection"]["reason"] == "missing_calibration"
                    )
                    wrong = await ui.post(endpoint, json={**arguments, "messages_per_case": 3})
                    assert wrong.status_code == 202
                    async with asyncio.timeout(5):
                        await host.procedures.task
                    wrong_plan = host.procedures.get(wrong.json()["id"])
                    [invalid] = [row for row in wrong_plan["cases"] if row["status"] != "blocked"]
                    assert invalid["assessment"] == "inconclusive"
                    assert "prescribed campaign" in invalid["reason"]
                damaged = host.radio.content(case["run_ids"][-1], "recovered")
                damaged.write_bytes(b"unexpected")
                accepted = await ui.post(endpoint, json=arguments)
                assert accepted.status_code == 202
                async with asyncio.timeout(5):
                    await host.procedures.task
                rejected = host.procedures.get(accepted.json()["id"])
                [case] = [row for row in rejected["cases"] if row["status"] != "blocked"]
                assert case["assessment"] == "inconclusive" and "integrity" in case["reason"]

    asyncio.run(scenario())


def test_if03_restart_plans_both_variants_three_times_with_full_workload():
    plan = compile_matrix(MatrixRequest(catalog_id="IF-03", groups=["C6"]))
    assert len(plan["cases"]) == 6
    for case in plan["cases"]:
        campaign = case["campaign_request"]
        spec = CampaignSpec.model_validate(campaign["spec"])
        assert spec.repetitions == 1 and campaign["if03"]["message_count"] == 100
        assert len(spec.templates) == 3
        assert spec.directions == ["A_TO_B", "B_TO_A"]
