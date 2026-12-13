"""Verify that RF measurement distributions use only attributable, reconciled observations."""

import asyncio
import csv
import hashlib
import io
import json
import zipfile
from copy import deepcopy

import pytest
from test_multi_fragment_radio import Pair
from test_node_control_native import native_library as native_library

from lora_testbed import rf_sweeps
from lora_testbed.host import Host
from lora_testbed.integration_matrices import MatrixRequest


@pytest.mark.parametrize("mode", ["none", "aes128_gcm"])
def test_rf_signal_keeps_actual_loss_without_inventing_receiver_samples(
    tmp_path, native_library, mode
):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, native_library, drop="data")
        bridge = None
        try:
            await pair.connect()
            bridge = asyncio.create_task(pair.bridge())
            spec = MatrixRequest(
                catalog_id="RF-01",
                groups=["C2"],
                directions=["A_TO_B"],
                repetitions=1,
                messages_per_case=3,
                rf_security=mode,
            )
            full = host.procedures.matrix_preview(spec, host.radio)
            [case] = [row for row in full["cases"] if row["value"] == 7]
            selections = [case["id"]]
            selected = host.procedures.matrix_preview(spec, host.radio, case_ids=selections)
            run = await host.start_procedure_matrix(
                spec,
                expected_plan_sha256=selected["sha256"],
                case_ids=selections,
            )
            async with asyncio.timeout(22):
                await host.procedures.task
            result = host.procedures.get(run["id"])
            [case] = result["cases"]
            assert case["assessment"] == "pass" and not result["hardware_validated"]
            assert case["cleanup_verified"] and len(case["run_ids"]) == 3
            summary = case["measurements"]
            assert summary["complete_message_ratio"] == 2 / 3
            assert summary["signal_availability"] == {
                "rssi_samples": 2,
                "snr_samples": 2,
                "confirmed_non_deliveries": 1,
                "confirmed_losses_without_receiver_frame": 1,
                "unresolved_members": 0,
            }
            sampled = summary["sampled_distributions"]
            assert sampled["rssi_dbm"]["n"] == sampled["snr_db"]["n"] == 2
            assert sampled["snr_db"]["status"] == "partial"
            assert sampled["frame_bytes"]["samples"] == [120 if mode == "aes128_gcm" else 104] * 3
            observed = sampled["tx_command_to_done_us"]["samples"]
            predicted = sampled["predicted_airtime_us"]["samples"]
            residual = sampled["tx_model_residual_us"]
            assert residual["samples"] == [a - b for a, b in zip(observed, predicted, strict=True)]
            assert residual["p95"] == max(residual["samples"])
            loss_id, valid_id, _ = case["run_ids"]
            loss = rf_sweeps.observation(host.radio.get(loss_id))
            measured = rf_sweeps.report([loss], 1)
            assert measured["sampled_distributions"]["rssi_dbm"]["status"] == "not_observed"
            assert measured["sampled_distributions"]["frame_bytes"]["n"] == 1
            assert measured["complete_message_ratio"] == 0
            corrupt = deepcopy(host.radio.get(valid_id))
            [packet] = [event for event in corrupt["events"] if event["name"] == "rx.frame"]
            packet["boot_id"] = "foreign-boot"
            assert rf_sweeps.observation(corrupt) is None
            corrupted = rf_sweeps.report([], 1)
            assert corrupted["sampled_distributions"]["rssi_dbm"]["status"] == "unavailable"
            assert corrupted["complete_message_ratio"] is None
            with zipfile.ZipFile(io.BytesIO(host.procedures.bundle(result))) as archive:
                table = archive.read("rf-comparison.csv")
                manifest = json.loads(archive.read("manifest.json"))["sha256"]
            [exported] = list(csv.DictReader(io.StringIO(table.decode())))
            assert manifest["rf-comparison.csv"] == hashlib.sha256(table).hexdigest()
            assert json.loads(exported["sampled_distributions_json"]) == sampled
            assert (
                json.loads(exported["signal_availability_json"]) == summary["signal_availability"]
            )
        finally:
            if bridge:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())


def observation_fixture():
    binding = {"role": "A", "device_id": "device", "boot_id": "boot", "connection_id": "connection"}
    context = {"sender": "A", "physical_bindings": {"A": binding}, "security": "none"}
    return {
        "applied_context": context,
        "sender_clock": {key: binding[key] for key in ("device_id", "boot_id", "connection_id")},
        "tx_command_to_done_us": 100,
        "predicted_airtime_us": 120,
        "tx_model_residual_us": -20,
        "delivered_messages": 1,
        "useful_delivered_bytes": 64,
        "frame_bytes": 104,
        "rssi_dbm": None,
        "snr_db": -2,
    }


def test_rf_distribution_counts_each_metric_and_rejects_changed_clock_or_profile():
    row = observation_fixture()
    report = rf_sweeps.report([row], 2)
    signal = report["signal_availability"]
    assert (signal["rssi_samples"], signal["snr_samples"], signal["unresolved_members"]) == (
        0,
        1,
        1,
    )
    assert report["sampled_distributions"]["rssi_dbm"]["status"] == "unavailable"
    assert report["sampled_distributions"]["snr_db"]["samples"] == [-2]
    reconnected = row | {"sender_clock": row["sender_clock"] | {"connection_id": "foreign"}}
    changed = row | {"applied_context": row["applied_context"] | {"security": "aes128_gcm"}}
    for other in (reconnected, changed):
        sampled = rf_sweeps.report([row, other], 2)["sampled_distributions"]
        assert all(item["n"] == 0 and item["status"] == "unavailable" for item in sampled.values())


def test_old_comparison_keeps_scalar_values_without_fabricating_distribution():
    case = {
        "status": "completed",
        "id": "old",
        "repetition": 1,
        "message_count": 2,
        "measurements": {"complete_observation_cohort": True, "rssi_dbm_median": -50},
    }
    report = rf_sweeps.case_measurements(case, rf_sweeps.COMPARISON_METRICS)
    assert report["values"]["rssi_dbm"] == -50
    assert report["sampled_distributions"] is None and report["signal_availability"] is None
