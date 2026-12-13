"""Check declared numerical vectors and link them to real native TX evidence."""

import asyncio
import base64
import csv
import hashlib
import io
import json
import os
import sqlite3
import zipfile
from collections import Counter
from copy import deepcopy
from pathlib import Path

import pytest
from test_multi_fragment_radio import Pair
from test_node_control_native import native_library as native_library

from lora_testbed import model_series
from lora_testbed import model_timing_evidence as markers
from lora_testbed.experiments_v2 import ldro_enabled
from lora_testbed.host import Host
from lora_testbed.integration_matrices import MatrixRequest, compile_matrix


def test_model_plan_retains_factor_cross_product_and_golden_vectors():
    plan = compile_matrix(MatrixRequest(catalog_id="MODEL-01"))
    assert plan["full_plan"]
    reference = [case for case in plan["cases"] if case["group"] == "C1"]
    frames = [case for case in plan["cases"] if case["group"] == "C2"]
    assert len(reference) == 90 and len(frames) == 540
    assert Counter(row["direction"] for row in frames) == {"A_TO_B": 270, "B_TO_A": 270}
    frame_groups = Counter((row["direction"], row["variant"]) for row in frames)
    assert len(frame_groups) == 180 and set(frame_groups.values()) == {3}
    assert {row["repetition"] for row in frames} == {1, 2, 3}
    messages = [case for case in plan["cases"] if case["group"] == "C3"]
    assert len(messages) == 54 and all(case["message_count"] == 10 for case in messages)
    assert {case["message_bytes"] for case in messages} == {64, 160, 1200}
    assert {case["policy"] for case in messages} == {"none", "ack", "controlled_retry"}
    assert all(case["message_count"] == 10 for case in frames)
    assert {case["expected_frame_bytes"] for case in reference} == {104, 120, 200, 216, 255}
    results = [model_series.reference_result(case) for case in reference]
    assert all(result["passed"] for result in results)
    assert {r["worksheet_airtime_us"] for r in results if r["worksheet_airtime_us"]} == {
        199936,
        343296,
        7872512,
    }
    assert {r["reference_ldro"] for r in results} == {False, True}
    reference_case = deepcopy(reference[0])
    reference_case["radio"]["preamble_symbols"] += 1
    assert model_series.reference_result(reference_case)["passed"]


def test_model_rf_profiles_match_formal_settings_without_changing_retry_control():
    spec = MatrixRequest(
        catalog_id="MODEL-01",
        groups=["C2", "C3"],
        directions=["B_TO_A"],
        repetitions=1,
        subset_sizes=[64],
    )
    cases = compile_matrix(spec)["cases"]
    frame = next(case for case in cases if case["group"] == "C2")
    observed_frame = model_series.link_request(spec, frame, 0)
    assert observed_frame.radio.tx_power_dbm == 14 and observed_frame.timeout_ms == 120000
    for case in (case for case in cases if case["group"] == "C3"):
        child = model_series.message_request(spec, case, 0)
        expected = (2, 30000) if case["policy"] == "controlled_retry" else (14, 120000)
        assert (child.radio.tx_power_dbm, child.timeout_ms) == expected
        assert child.radio.model_dump() == case["requested_settings"]
        assert child.timeout_ms == case["requested_child_max_duration_ms"]
    applied_radio = {
        **observed_frame.radio.model_dump(),
        "ldro_enabled": ldro_enabled(observed_frame.radio),
    }
    applied_link = observed_frame.link.model_dump()
    record = {
        "plan": observed_frame.plan().model_dump(),
        "applied_settings": {
            role: {"radio": dict(applied_radio), "link": dict(applied_link)} for role in "AB"
        },
    }
    assert model_series.observed_profile(record, observed_frame)["matched"]
    record["applied_settings"]["B"]["radio"]["tx_power_dbm"] = 2
    observed = model_series.observed_profile(record, observed_frame)
    assert not observed["matched"]
    assert observed["applied"]["B"]["radio"]["tx_power_dbm"] == 2


def test_saved_isolated_frame_comparison_requires_child_link_to_its_case():
    base = {
        "group": "C2",
        "direction": "A_TO_B",
        "repetition": 1,
        "message_bytes": 64,
        "security": "none",
    }
    run = {
        "cases": [
            {**base, "id": "sf7", "variant": "sf7_125khz_cr5_104", "run_ids": ["child-7"]},
            {**base, "id": "sf9", "variant": "sf9_125khz_cr5_104", "run_ids": ["child-9"]},
        ]
    }
    frame = {
        "child_run_id": "child-7",
        "frame_bytes": 104,
        "predicted_airtime_us": 179456,
        "tx_command_to_done_us": 180000,
    }
    doc = {"frame_observation": frame}
    rows = [{"case_id": "sf7", "document": doc}, {"case_id": "sf9", "document": doc}]
    comparison = model_series.observed_comparison(run, rows)
    assert [(p["case_id"], p["child_run_id"], p["residual_us"]) for p in comparison["points"]] == [
        ("sf7", "child-7", 544)
    ]
    assert not comparison["physical_agreement_assessed"]


def test_saved_message_comparison_rejects_duplicate_or_foreign_child_links():
    case = {
        "group": "C3",
        "direction": "A_TO_B",
        "repetition": 1,
        "message_bytes": 64,
        "variant": "bytes_64_ack",
        "id": "case1",
        "run_ids": ["child1"],
    }
    other = {**case, "id": "case2", "run_ids": ["child2"]}
    sample = {
        "child_run_id": "child1",
        "security": "aes128_gcm",
        "modeled_nominal_sender_us": 100,
        "observed_sender_completion_us": 101,
        "modeled_worst_case_run_us": 200,
    }
    run = {"cases": [case, other]}
    doc = {"message_observation": sample}
    ledger = [{"case_id": "case2", "document": doc}, *[{"case_id": "case1", "document": doc}] * 2]
    assert [
        point["child_run_id"] for point in model_series.observed_comparison(run, ledger)["points"]
    ] == ["child1"]
    other["run_ids"] = ["child1"]
    assert model_series.observed_comparison(run, ledger)["points"] == []


def _retain_fixture_zip(name, bundle):
    if output := os.environ.get("LORA_MODEL01_PROOF_DIR"):
        (Path(output) / name).write_bytes(bundle)


def test_numerical_comparison_rejects_a_model_disagreement(tmp_path, monkeypatch):
    async def scenario():
        host = Host(tmp_path)
        try:
            spec = MatrixRequest(catalog_id="MODEL-01", groups=["C1"], subset_sizes=[64])
            assert not any(node.connected for node in host.physical.values())
            started = await host.start_procedure_matrix(spec)
            await host.procedures.task
            saved = host.procedures.get(started["id"])
            assert saved["assessment"] == "fail"
            assert saved["mode"] == "numerical" and saved["physical_bindings"] == {}
            assert not saved["hardware_validated"]
            assert all(case["assessment"] == "fail" for case in saved["cases"])
            assert "model_comparison" not in saved
        finally:
            await host.close()

    monkeypatch.setattr(model_series, "airtime_us", lambda *_: 1)
    asyncio.run(scenario())


def test_isolated_frame_matrix_retains_proxy_residuals_instead_of_on_air_claim(
    tmp_path,
    native_library,
    monkeypatch,
):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, native_library)
        bridge = None
        try:
            await pair.connect()
            bridge = asyncio.create_task(pair.bridge())
            spec = MatrixRequest(
                catalog_id="MODEL-01",
                groups=["C2"],
                directions=["A_TO_B"],
                repetitions=1,
                messages_per_case=10,
            )
            started = await host.start_procedure_matrix(spec)
            async with asyncio.timeout(90):
                await host.procedures.task
            saved = host.procedures.get(started["id"])
            assert saved["assessment"] == "pass", saved
            assert not saved["full_procedure_passed"] and not saved["hardware_validated"]
            assert len(saved["cases"]) == 2
            assert len(pair.frames) == 20
            for case in saved["cases"]:
                report = case["measurements"]
                assert report["sample_count"] == 10 and report["observation_cohort_verified"]
                assert not report["on_air_marker_available"]
                assert report["timing_uncertainty"]["bound_us"] is None
                assert not report["physical_agreement_assessed"]
                assert report["residual_us_median"] is not None
                assert len(case["run_ids"]) == 10
                assert all(
                    host.radio.get(identifier)["verification"]["bytes_equal"]
                    for identifier in case["run_ids"]
                )
                rows = [
                    row["document"]["frame_observation"]
                    for row in host.procedures.all_evidence(saved["id"], case_id=case["id"])
                    if "frame_observation" in row["document"]
                ]
                assert {row["owned_bindings"]["A"]["boot_id"] for row in rows} == {
                    saved["physical_bindings"]["A"]["boot_id"]
                }
                assert {row["frame_attempts"][0]["tag_bytes"] for row in rows} == {
                    16 if case["security"] == "aes128_gcm" else 0
                }
                assert all(
                    row["frame_attempts"][0]["frame_bytes"] == case["expected_frame_bytes"]
                    for row in rows
                )
                assert len({row["session_id"] for row in rows}) == 10
                changed = deepcopy(rows)
                changed[-1]["owned_bindings"]["B"]["connection_id"] = "different"
                assert not model_series.observed_result(report, changed, 10)[
                    "observation_cohort_verified"
                ]
            points = saved["model_comparison"]["points"]
            assert len(points) == 20
            for point in points:
                assert point["basis"] == "isolated_frame" and point["direction"] == "A_TO_B"
                assert point["residual_us"] == point["measured_us"] - point["predicted_us"]
            bundle = host.procedures.bundle(saved)
            _retain_fixture_zip("c2-native-proxy.zip", bundle)
            with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
                table = archive.read("model-comparison.csv")
                manifest = json.loads(archive.read("manifest.json"))["sha256"]
            rows = list(csv.DictReader(io.StringIO(table.decode())))
            assert len(rows) == 20 and {row["frame_bytes"] for row in rows} == {"104", "120"}
            assert manifest["model-comparison.csv"] == hashlib.sha256(table).hexdigest()
        finally:
            if bridge:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    monkeypatch.setattr(model_series, "SPREADING", (7,))
    monkeypatch.setattr(model_series, "BANDWIDTH", (125000,))
    monkeypatch.setattr(model_series, "CODING", (5,))
    monkeypatch.setattr(model_series, "FRAME_PROFILES", ((64, "none"), (64, "aes128_gcm")))
    asyncio.run(scenario())


def test_message_model_reconciles_no_ack_ack_and_one_observed_retry(tmp_path, native_library):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, native_library, lab=True)
        bridge = None
        try:
            await pair.connect()
            bridge = asyncio.create_task(pair.bridge())
            spec = MatrixRequest(
                catalog_id="MODEL-01",
                groups=["C3"],
                directions=["B_TO_A"],
                repetitions=1,
                messages_per_case=10,
                subset_sizes=[64],
            )
            started = await host.start_procedure_matrix(spec)
            async with asyncio.timeout(100):
                await host.procedures.task
            saved = host.procedures.get(started["id"])
            assert saved["status"] == "completed", saved
            assert saved["assessment"] == "inconclusive", saved
            assert all(
                {assertion["code"]: assertion["outcome"] for assertion in case["assertions"]}
                == {
                    "matched_message_evidence_and_budget_containment": "pass",
                    "matched_whole_transaction_comparison": "inconclusive",
                }
                for case in saved["cases"]
            )
            evidence = [
                row["document"]["message_observation"]
                for row in host.procedures.all_evidence(saved["id"])
                if "message_observation" in row["document"]
            ]
            assert len(evidence) == 30
            assert Counter(
                (
                    row["original_data_frames"],
                    row["data_attempts"],
                    row["confirmed_ack_transmissions"],
                )
                for row in evidence
            ) == {
                (1, 1, 0): 10,
                (1, 1, 1): 10,
                (1, 2, 1): 10,
            }
            assert sum(bool(row["controlled_retry_checks"]) for row in evidence) == 10
            assert all(row["within_expanded_budget"] for row in evidence)
            assert all(row["radio_profile"]["matched"] for row in evidence)
            assert Counter(
                row["radio_profile"]["requested"]["radio"]["tx_power_dbm"] for row in evidence
            ) == {14: 20, 2: 10}
            assert len({row["session_id"] for row in evidence}) == 30
            assert not any(row["physical_agreement_assessed"] for row in evidence)
            assert all(row["timing_uncertainty"]["bound_us"] is None for row in evidence)
            assert all(
                row["whole_transaction_ns"] > 0
                and row["whole_transaction_comparison"].startswith("Unavailable")
                for row in evidence
            )
            for row in evidence:
                host_timing = row["host_transaction_observation"]
                assert host_timing["clock"] == "host_monotonic_ns"
                assert host_timing["wire_observation"]["sha256"] == row["recorded_wire_sha256"]
                assert host_timing["partition_complete"]
                assert host_timing["observed_ns"] == row["whole_transaction_ns"]
                assert host_timing["observed_ns"] == sum(
                    phase["duration_ns"] for phase in host_timing["phases"].values()
                )
                assert all(host_timing["configuration_exchanges"][role] for role in "AB")
                assert set(host_timing["verified_readbacks"]) == {"A", "B"}
                assert all(
                    host_timing[key] is None
                    for key in (
                        "predicted_ns",
                        "residual_ns",
                        "timing_uncertainty_ns",
                        "usb_only_duration_ns",
                    )
                )
                assert host_timing["assessment"] == "unavailable"
            assert all(
                row["modeled_worst_case_sender_us"]
                == row["modeled_worst_case_run_us"] - row["modeled_budget_components"]["drain_us"]
                for row in evidence
            )
            assert all(
                row["attempt_conditioned_residual_us"]
                == row["observed_sender_completion_us"]
                - row["modeled_sender_with_observed_retries_us"]
                for row in evidence
            )
            assert all(row["injected_extra_frames"] == 0 for row in evidence)
            assert all(
                case["measurements"]["observation_cohort_verified"] for case in saved["cases"]
            )
            assert all(
                case["measurements"]["whole_transaction_assessment"] == "unavailable"
                and case["measurements"]["host_transaction_partitions_observed"] == 10
                for case in saved["cases"]
            )
            first, *_ = saved["cases"]
            ordinary = host.radio.get(first["run_ids"][0])
            request = model_series.message_request(spec, first, 0)
            assert model_series.message_observation(ordinary, request)
            trace = host.radio.content(ordinary["id"], "wire").read_bytes()
            invalid = model_series.message_observation(ordinary, request, host_trace=trace + b"\n")
            assert invalid["whole_transaction_ns"] == ordinary["host_transaction"]["elapsed_ns"]
            assert (
                invalid["host_transaction_observation"]["wire_observation"]["status"] == "invalid"
            )
            assert not invalid["host_transaction_observation"]["phases"]

            wrong_scope = deepcopy(ordinary)
            wrong_scope["host_transaction"]["scope"] = "sender_transfer"
            unknown = model_series.message_observation(wrong_scope, request, host_trace=trace)
            assert unknown["whole_transaction_ns"] is None
            assert unknown["within_expanded_budget"]
            assert unknown["host_transaction_observation"]["wire_observation"]["status"] == (
                "unavailable"
            )

            # Remove one terminal receipt while preserving a coherent test-only file digest.
            full = model_series.host_transaction_observation(ordinary, trace)
            first_summary = full["boundaries"]["first_terminal_summary"]
            partial = b"".join(
                line
                for line in trace.splitlines(keepends=True)
                if not (
                    (item := json.loads(line))["direction"] == "node_to_host"
                    and item["role"] == first_summary["role"]
                    and item["record"]["command_id"] == first_summary["command_id"]
                )
            )
            incomplete = deepcopy(ordinary)
            incomplete["wire_sha256"] = hashlib.sha256(partial).hexdigest()
            incomplete["saved_files"]["wire"] = {
                "sha256": incomplete["wire_sha256"],
                "length_bytes": len(partial),
            }
            detected = model_series.message_observation(incomplete, request, host_trace=partial)
            windows = detected["host_transaction_observation"]["phases"]
            assert (
                windows["setup"]["duration_ns"]
                and windows["cleanup_and_fingerprinting"]["duration_ns"]
            )
            assert windows["run_wait"]["duration_ns"] is None
            assert windows["readback_and_reconciliation"]["duration_ns"] is None
            assert not detected["host_transaction_observation"]["partition_complete"]
            assert detected["host_transaction_observation"]["predicted_ns"] is None
            assert detected["within_expanded_budget"]
            mismatch = deepcopy(ordinary)
            mismatch["accounting"]["data_retries"] = 1
            assert model_series.message_observation(mismatch, request) is None
            mismatch = deepcopy(ordinary)
            mismatch["events"][0]["boot_id"] = "fabricated-boot"
            assert model_series.message_observation(mismatch, request) is None
            points = saved["model_comparison"]["points"]
            assert {point["configuration"] for point in points} == {
                "bytes_64_none",
                "bytes_64_ack",
                "bytes_64_controlled_retry",
            }
            assert all(point["basis"] == "sender_completion" for point in points)
            assert all(point["security"] == "aes128_gcm" for point in points)
            assert all(point["host_transaction_assessment"] == "unavailable" for point in points)
            bundle = host.procedures.bundle(saved)
            _retain_fixture_zip("c3-native-completion.zip", bundle)
            with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
                table = archive.read("model-comparison.csv")
                manifest = json.loads(archive.read("manifest.json"))["sha256"]
            assert manifest["model-comparison.csv"] == hashlib.sha256(table).hexdigest()
            observations = list(csv.DictReader(io.StringIO(table.decode())))
            assert len(observations) == 30
            assert all(
                int(row["host_transaction_ns"])
                == sum(int(row[key]) for key in model_series.HOST_PHASE_COLUMNS)
                for row in observations
            )
            for point, record in zip(points, evidence, strict=True):
                assert point["predicted_us"] == record["modeled_nominal_sender_us"]
                assert point["measured_us"] == record["observed_sender_completion_us"]
                assert point["expanded_run_budget_us"] == record["modeled_worst_case_run_us"]
        finally:
            if bridge:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())


def _artifact(kind, raw):
    return {
        kind + "_b64": base64.b64encode(raw).decode(),
        kind + "_sha256": hashlib.sha256(raw).hexdigest(),
    }


def _declare(root, basis, scope=None):
    calibration = {
        "instrument_id": "fixture-instrument",
        "reference": "isolated software calibration document",
        "method": "test-only endpoint interval uncertainty",
        "basis": basis,
        "uncertainty_us": 2,
    }
    if scope is not None:
        calibration.update(
            software_scope=scope,
            software_contributions_us={"command_transfer": 1, "radio_ramp": 2, "dio_isr": 3},
        )
    payload = {
        **_artifact("calibration", json.dumps(calibration).encode()),
        "tolerance_us": 10,
        "tolerance_reference": "fixture predetermined comparison",
        "retain_raw": True,
    }
    return markers.declare(root, json.dumps(payload).encode())


def _marker_document(observed, declaration, residual_us, suffix):
    """Generate explicitly synthetic marker bytes only inside the isolated fixture."""
    target = observed["target"]
    start = 777_000
    end = start + 1000 * (observed["predicted_airtime_us"] + residual_us)
    document = {
        "target": deepcopy(target),
        "declaration_id": declaration["declaration_id"],
        "capture_id": f"fixture-{suffix}",
        "instrument_id": "fixture-instrument",
        "operator_reference": "software-fixture",
        "observed_at_utc": observed["child_start_utc"],
        "start_marker": "rf_envelope_start",
        "end_marker": "rf_envelope_end",
        "start_ns": start,
        "end_ns": end,
    }
    if declaration["calibration"]["basis"] == "tx_command_to_done":
        document.update(
            start_marker="tx_command",
            end_marker="tx_done",
            start_ns=observed["tx_command_us"] * 1000,
            end_ns=observed["tx_done_us"] * 1000,
        )
    else:
        capture = io.StringIO(newline="")
        writer = csv.writer(capture)
        writer.writerow(
            ["instrument_id", "capture_id", "child_run_id", "frame_seq", "marker", "time_ns"]
        )
        for marker, tick in [(document["start_marker"], start), (document["end_marker"], end)]:
            writer.writerow(
                [
                    document["instrument_id"],
                    document["capture_id"],
                    target["child_run_id"],
                    target["frame_seq"],
                    marker,
                    tick,
                ]
            )
        document.update(_artifact("marker_csv", capture.getvalue().encode()))
    return document


def _attachment(document):
    return json.dumps(
        {**_artifact("trace", json.dumps(document).encode()), "retain_raw": True}
    ).encode()


def test_frame_timing_declarations_traces_and_export(tmp_path, native_library, monkeypatch):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, native_library)
        bridge = None
        try:
            await pair.connect()
            spec = MatrixRequest(
                catalog_id="MODEL-01",
                groups=["C2"],
                directions=["A_TO_B"],
                repetitions=1,
                messages_per_case=4,
            )
            [planned] = compile_matrix(spec)["cases"]
            sender = host.physical["A"].identity
            scope = {
                "device_id": sender.device_id,
                "boot_id": sender.boot_id,
                "frame_bytes": planned["expected_frame_bytes"],
                "applied_radio": {**planned["radio"], "ldro_enabled": False},
            }
            marker_method = _declare(tmp_path, "on_air_markers")
            proxy_method = _declare(tmp_path, "tx_command_to_done", scope)
            foreign_method = _declare(
                tmp_path, "tx_command_to_done", {**scope, "boot_id": "unrelated-boot"}
            )
            bridge = asyncio.create_task(pair.bridge())
            started = await host.start_procedure_matrix(spec)
            async with asyncio.timeout(45):
                await host.procedures.task
            saved = host.procedures.get(started["id"])
            [case] = saved["cases"]
            observed = markers.targets(saved, case, host.radio)
            assert len(observed) == 4 and all(e.get("target") for e in observed), observed

            def attach(doc):
                return markers.attach(tmp_path, saved, case, host.radio, _attachment(doc))

            assert not list(markers.records(tmp_path, saved, case, host.radio))
            corrupted_model = deepcopy(saved)
            corrupted_model["model_comparison"]["points"][0]["predicted_us"] += 1
            assert markers.targets(corrupted_model, case, host.radio)[0]["target"] is None
            first = _marker_document(observed[0], marker_method, 3, "good")
            # A malformed target or acquisition must be rejected before retention.
            for path, value in [
                (("target", "sender_binding", "boot_id"), "foreign-boot"),
                (("target", "applied_radio", "ldro_enabled"), 0),
                (("target", "frame_bytes"), 999),
                (("target", "event_seq"), 0),
                (("target", "recorded_wire_sha256"), "0" * 64),
                (("target", "session_id"), "1111111111111111"),
                (("target", "child_run_id"), observed[1]["target"]["child_run_id"]),
                (("instrument_id",), "different-instrument"),
                (("marker_csv_sha256",), "0" * 64),
                (("observed_at_utc",), "2000-01-01T00:00:00Z"),
                (("end_ns",), first["end_ns"] + 1),
            ]:
                altered = deepcopy(first)
                branch = altered
                for key in path[:-1]:
                    branch = branch[key]
                branch[path[-1]] = value
                with pytest.raises(ValueError):
                    attach(altered)
            late = _declare(tmp_path, "on_air_markers")
            with pytest.raises(ValueError, match="precede"):
                attach({**first, "declaration_id": late["declaration_id"]})
            good = attach(first)
            assert good == attach(first) and good["status"] == "within_tolerance"
            assert good["residual_interval_ns"] == [1000, 5000]
            assert good["on_air_markers_observed"] and not good["hardware_qualified"]
            different = _marker_document(observed[1], marker_method, 15, "outside")
            assert attach(different)["status"] == "discrepancy"
            with pytest.raises(ValueError, match="already"):
                attach(_marker_document(observed[1], marker_method, 0, "replace-failure"))
            with pytest.raises(ValueError, match="already"):
                attach(_marker_document(observed[2], marker_method, 10, "good"))
            assert (
                attach(_marker_document(observed[2], marker_method, 10, "uncertain"))["status"]
                == "inconclusive"
            )

            proxy = _marker_document(observed[0], proxy_method, 0, "proxy")
            with pytest.raises(ValueError, match="another device"):
                attach({**proxy, "declaration_id": foreign_method["declaration_id"]})
            with pytest.raises(ValueError, match="wire"):
                attach({**proxy, "end_ns": proxy["end_ns"] + 1})
            proxy_result = attach(proxy)
            assert (
                not proxy_result["on_air_markers_observed"]
                and not proxy_result["hardware_qualified"]
            )
            assert proxy_result["residual_interval_ns"] == [
                proxy_result["residual_ns"] - 8000,
                proxy_result["residual_ns"] + 2000,
            ]
            artifacts = list(markers.records(tmp_path, saved, case, host.radio, include_raw=True))
            assert len(artifacts) == 4 and sorted(len(files) for _, files in artifacts) == [
                4,
                5,
                5,
                5,
            ]
            receipts = [receipt for receipt, _ in artifacts]
            original = deepcopy(saved["model_comparison"])
            projected = model_series.with_timing_evidence(original, receipts)
            assert original == saved["model_comparison"] and len(original["points"]) == 4
            assert "timing_assessment" not in model_series.comparison_csv(original).splitlines()[0]
            assert projected["timing_evidence_summary"] == {
                "isolated_frames": 4,
                "frames_with_evidence": 3,
                "frames_without_evidence": 1,
                "exclusions": [],
                "within_tolerance": 1 + int(proxy_result["status"] == "within_tolerance"),
                "discrepancies": 1 + int(proxy_result["status"] == "discrepancy"),
                "inconclusive": 1 + int(proxy_result["status"] == "inconclusive"),
                "model_qualified_preview_blocked": True,
            }
            assert {row["basis"] for row in projected["points"]} == {
                "isolated_frame",
                "isolated_frame_on_air",
                "isolated_frame_bounded_proxy",
            }
            assert len(projected["points"]) == 8 and not projected["physical_agreement_assessed"]
            foreign_receipt = {**good, "target": {**good["target"], "case_id": "foreign"}}
            assert model_series.with_timing_evidence(original, [foreign_receipt])[
                "timing_evidence_summary"
            ]["exclusions"]
            all_files = {name: data for _, files in artifacts for name, data in files.items()}
            bundle = host.procedures.bundle(
                {**saved, "model_comparison": projected}, case_artifacts=lambda _: all_files.items()
            )
            _retain_fixture_zip("c2-timing-native-markers.zip", bundle)
            with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
                hashes = json.loads(archive.read("manifest.json"))["sha256"]
                for name, data in all_files.items():
                    path = f"case-evidence/{case['id']}/{name}"
                    assert (
                        archive.read(path) == data
                        and hashes[path] == hashlib.sha256(data).hexdigest()
                    )
                points = list(
                    csv.DictReader(io.StringIO(archive.read("model-comparison.csv").decode()))
                )
                assert len(points) == 8
                assert any(
                    row["timing_assessment"] == "discrepancy" and row["marker_csv_sha256"]
                    for row in points
                )
            # A changed private trace or child cannot be reused for raw export.
            with sqlite3.connect(tmp_path / "private_model_timing/evidence.sqlite3") as db:
                db.execute("UPDATE captures SET sha=? WHERE capture=?", ("0" * 64, "fixture-good"))
            checked = list(markers.records(tmp_path, saved, case, host.radio))
            assert any(r["status"] == "unavailable" and r["reason"] for r, _ in checked)
            with pytest.raises(ValueError, match="raw export"):
                list(markers.records(tmp_path, saved, case, host.radio, include_raw=True))
        finally:
            if bridge is not None:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    monkeypatch.setattr(model_series, "SPREADING", (7,))
    monkeypatch.setattr(model_series, "BANDWIDTH", (125000,))
    monkeypatch.setattr(model_series, "CODING", (5,))
    monkeypatch.setattr(model_series, "FRAME_PROFILES", ((64, "none"),))
    asyncio.run(scenario())


def test_declaration_retention_and_schema_require_explicit_unambiguous_input(tmp_path):
    marker = {
        "instrument_id": "rack-analyzer",
        "reference": "calibration reference",
        "method": "channel edges",
        "basis": "on_air_markers",
        "uncertainty_us": 1,
    }
    doc = {
        **_artifact("calibration", json.dumps(marker).encode()),
        "retain_raw": True,
        "tolerance_us": 10,
        "tolerance_reference": "fixture before measurement",
    }
    for flag in (False, 1, "true"):
        with pytest.raises(ValueError):
            markers.declare(tmp_path, json.dumps({**doc, "retain_raw": flag}).encode())
    with pytest.raises(ValueError, match="repeats"):
        markers.declare(
            tmp_path,
            json.dumps(doc)
            .replace('"retain_raw": true', '"retain_raw": false, "retain_raw": true')
            .encode(),
        )
    with pytest.raises(ValueError, match="SHA-256"):
        markers.declare(tmp_path, json.dumps({**doc, "calibration_sha256": "0" * 64}).encode())
    assert not (tmp_path / "private_model_timing").exists()
