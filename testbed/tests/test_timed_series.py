"""Verify grouped timing through the shared bench and durable child evidence."""

import asyncio
from copy import deepcopy

import pytest
from test_multi_fragment_radio import Pair
from test_node_control_native import NativeSerial
from test_node_control_native import native_library as native_library

from lora_testbed import timed_series
from lora_testbed.host import Host
from lora_testbed.integration_matrices import MatrixRequest, compile_matrix


def test_timed_plans_cover_both_roles_and_have_fixed_default_counts():
    echo = compile_matrix(MatrixRequest(catalog_id="TIME-01"))
    assert echo["full_plan"]
    positive = [case for case in echo["cases"] if case["driver"] == "echo_batch"]
    missing = [case for case in echo["cases"] if case["driver"] == "echo_timeout_fixture"]
    assert len(positive) == 36 and all(case["message_count"] == 100 for case in positive)
    assert len(missing) == 6 and all(case["message_count"] == 1 for case in missing)

    local = compile_matrix(MatrixRequest(catalog_id="SEC-04"))
    assert local["full_plan"] and local["case_count"] == 24
    for role in ("A", "B"):
        cases = [case for case in local["cases"] if case["role"] == role]
        assert len(cases) == 12 and {case["iterations"] for case in cases} == {1000}
    assert not compile_matrix(MatrixRequest(catalog_id="SEC-04", roles=["A"]))["full_plan"]


def test_echo_matrix_reconciles_two_samples_per_matched_native_cohort(tmp_path, native_library):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, native_library)
        bridge = None
        try:
            await pair.connect()
            bridge = asyncio.create_task(pair.bridge())
            spec = MatrixRequest(
                catalog_id="TIME-01",
                groups=["C1"],
                directions=["A_TO_B"],
                repetitions=1,
                messages_per_case=2,
            )
            started = await host.start_procedure_matrix(spec)
            async with asyncio.timeout(45):
                await host.procedures.task
            saved = host.procedures.get(started["id"])
            assert saved["status"] == "completed", saved
            assert not saved["hardware_validated"] and not saved["full_procedure_passed"]
            assert [case["assessment"] for case in saved["cases"]] == ["pass"] * 6
            distributions = [
                row["document"]["round_trip_distribution"]
                for row in host.procedures.all_evidence(saved["id"])
                if "round_trip_distribution" in row["document"]
            ]
            assert len(distributions) == 6
            for distribution in distributions:
                assert distribution["selected_runs"] == 2
                [group] = distribution["groups"]
                assert group["n"] == 2 and group["p95_us"] >= group["median_us"] > 0
                assert group["cohort"]["requester"] == "A"
                assert {sample["boot_id"] for sample in group["samples"]} == {
                    group["cohort"]["requester_identity"]["boot_id"]
                }
        finally:
            if bridge:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())


def test_crypto_matrix_uses_only_selected_role_and_records_checked_local_timing(
    tmp_path, native_library
):
    async def scenario():
        host = Host(tmp_path)
        peer = NativeSerial(native_library)
        node = host.physical["B"]
        node.opener = lambda _: peer
        try:
            await node.connect("fixture-only-B")
            spec = MatrixRequest(
                catalog_id="SEC-04", roles=["B"], repetitions=1, diagnostic_iterations=1000
            )
            started = await host.start_procedure_matrix(spec)
            async with asyncio.timeout(45):
                await host.procedures.task
            saved = host.procedures.get(started["id"])
            assert saved["status"] == "completed" and saved["assessment"] == "pass", saved
            assert set(saved["physical_bindings"]) == {"B"}
            assert not saved["hardware_validated"] and not saved["full_procedure_passed"]
            for size, case in zip((16, 64, 160, 199), saved["cases"], strict=True):
                job = host.diagnostics.evidence(case["diagnostic_run_id"], include_records=True)
                assert job["job"]["cleanup"]["confirmed"]
                assert job["job"]["wire_sha256"]
                assert len(job["operation_events"]) > 200
                results = case["measurements"]
                assert results["identification"]["payload_bytes"] == size
                assert results["checked_samples"] == 4 * (1000 + 50 + 1)
                assert set(results["distributions"]) == {
                    "encrypt",
                    "decrypt",
                    "invalid_tag",
                    "copy",
                }
                for path in results["distributions"].values():
                    assert path["n"] == 1000 and path["checked_warmups"] == 50
                    assert path["first_call_us"] >= 0
                    assert path["max_us"] >= path["p95_us"] >= path["min_us"]
        finally:
            await host.close()

    asyncio.run(scenario())


@pytest.fixture(scope="module", params=["A_TO_B", "B_TO_A"])
def controlled_echo(request, tmp_path_factory, native_library):
    direction = request.param

    async def scenario():
        host = Host(tmp_path_factory.mktemp("controlled-echo"))
        pair = Pair(host, native_library)
        bridge = None
        try:
            await pair.connect()
            bridge = asyncio.create_task(pair.bridge())
            spec = MatrixRequest(
                catalog_id="TIME-01", groups=["C2"], directions=[direction], repetitions=1
            )
            started = await host.start_procedure_matrix(spec)
            async with asyncio.timeout(25):
                await host.procedures.task
            saved = host.procedures.get(started["id"])
            assert saved["status"] == "completed" and saved["assessment"] == "pass", saved
            assert not saved["hardware_validated"]
            [case] = saved["cases"]
            assert len(pair.frames) == 5
            return (
                timed_series.echo_request(spec, case),
                case["measurements"],
                [host.radio.get(identifier) for identifier in case["run_ids"]],
            )
        finally:
            if bridge:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    return asyncio.run(scenario())


def test_controlled_echo_timeout_is_bounded_and_keeps_rtt_unavailable(controlled_echo):
    request, report, (before, missing, after) = controlled_echo
    assert (report["requester"], report["responder"]) == tuple(request.direction.split("_TO_"))
    assert report["rtt_us"] is None and report["matched_controls"] and report["verified"]
    assert (
        report["reply_cutoff_us"]
        <= report["timeout_observed_us"]
        <= report["requester_deadline_us"]
    )
    assert (
        missing["timing"]["samples"] == []
        and missing["timing"]["exclusions"][0]["reason"] == "timeout"
    )
    recovery = timed_series.matched_echo_recovery(before, missing, after, request)
    assert recovery["verified"] and recovery["reason"] is None
    assert [row["session_id"] for row in recovery["controls"]] == [
        before["session_id"],
        after["session_id"],
    ]
    assert [row["run_id"] for row in recovery["controls"]] == [before["id"], after["id"]]
    for control, child in zip(recovery["controls"], (before, after), strict=True):
        sample = child["timing"]["samples"][0]
        assert control["rtt_us"] == sample["reply_accepted_us"] - sample["tx_command_us"]
        assert (control["device_id"], control["boot_id"]) == (
            sample["device_id"],
            sample["boot_id"],
        )


@pytest.mark.parametrize(
    "change",
    [
        "request_tx_absent",
        "wrong_result_boot",
        "wrong_reply_role",
        "stale_result_session",
        "wrong_config_revision",
        "wrong_applied_power",
        "wrong_operation",
        "still_owned_responder",
        "wrong_drain",
        "fabricated_zero",
        "wrong_source_hash",
        "missing_responder_cleanup",
    ],
)
def test_inconsistent_no_reply_evidence_keeps_rtt_unavailable(controlled_echo, change):
    request, _, (before, missing, after) = controlled_echo
    missing = deepcopy(missing)
    sender, receiver = missing["sender"], missing["receiver"]
    outcome = next(e for e in missing["events"] if e["name"] == "echo.result")
    if change == "request_tx_absent":
        missing["events"] = [e for e in missing["events"] if e["name"] != "tx.attempt"]
    elif change == "wrong_result_boot":
        outcome["boot_id"] = "previous-boot"
    elif change == "wrong_reply_role":
        outcome["node_role"] = receiver
    elif change == "stale_result_session":
        outcome["data"]["session_id"] = before["session_id"]
    elif change == "wrong_config_revision":
        missing["summaries"][sender]["config_revision"] += 1
    elif change == "wrong_applied_power":
        missing["applied_settings"][receiver]["radio"]["tx_power_dbm"] = 6
    elif change == "wrong_operation":
        missing["echo_timeout_control"]["requester_start"]["operation_id"] = before["id"]
    elif change == "still_owned_responder":
        missing["echo_timeout_control"]["responder_idle"]["run_id"] = before["id"]
    elif change == "wrong_drain":
        missing["echo_timeout_control"]["drain_us"] -= 1
    elif change == "fabricated_zero":
        missing["timing"]["median_us"] = 0
    elif change == "wrong_source_hash":
        missing["verification"]["sha256"] = "0" * 64
    else:
        missing["cleanup"]["details"][receiver]["confirmed"] = False
    no_reply = timed_series.controlled_timeout_report(missing)
    assert not no_reply["verified"] and no_reply["detail"] and no_reply["rtt_us"] is None
    assert not timed_series.matched_echo_recovery(before, missing, after, request)["verified"]


@pytest.mark.parametrize(
    "change",
    [
        "reused_child",
        "reused_session",
        "reversed_children",
        "new_connection",
        "new_boot",
        "stale_reply",
        "missing_reply_event",
        "different_requested_plan",
        "cached_wrong_rtt",
    ],
)
def test_recovery_requires_fresh_exact_control_on_the_same_bound_pair(controlled_echo, change):
    request, _, (before, missing, after) = controlled_echo
    after = deepcopy(after)
    sender = after["sender"]
    if change == "reused_child":
        after = before
    elif change == "reused_session":
        after["session_id"] = missing["session_id"]
    elif change == "reversed_children":
        before, after = after, before
    elif change == "new_connection":
        after["physical_bindings"][sender]["connection_id"] = before["id"]
    elif change == "new_boot":
        after["identities"][sender]["boot_id"] = "another-boot"
        after["physical_bindings"][sender]["boot_id"] = "another-boot"
        for event in after["events"]:
            if event["role"] == sender:
                event["boot_id"] = "another-boot"
        after["timing"]["samples"][0]["boot_id"] = "another-boot"
    elif change == "stale_reply":
        next(e for e in after["events"] if e["name"] == "echo.result")["data"]["reply_hex"] = (
            "dd" * 64
        )
    elif change == "missing_reply_event":
        after["events"] = [e for e in after["events"] if e["name"] != "echo.result"]
    elif change == "different_requested_plan":
        request = request.model_copy(update={"source_seed": request.source_seed + 1})
    else:
        after["timing"]["samples"][0]["rtt_us"] += 1
    recovery = timed_series.matched_echo_recovery(before, missing, after, request)
    assert not recovery["verified"] and recovery["reason"]
    assert all(row["position"] != "after" for row in recovery["controls"])
