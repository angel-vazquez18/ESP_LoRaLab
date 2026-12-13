"""Verify packet boundary and matched security cases through the shared runner."""

import asyncio
import json
from collections import Counter
from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_multi_fragment_radio import Pair
from test_node_control_native import native_library as native_library

from lora_testbed import content_series, packet_reassembly_evidence
from lora_testbed.content_series import compare_protection
from lora_testbed.experiments_v2 import preview
from lora_testbed.host import Host
from lora_testbed.integration_execution import IntegrationExecution
from lora_testbed.integration_matrices import MatrixRequest, compile_matrix, link_request
from lora_testbed.radio_runs import PrepareLimitCheck, RadioRuns


def test_packet_case_requires_receiver_evidence_even_after_exact_readback(
    tmp_path, native_library, monkeypatch
):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, native_library)
        await pair.connect()
        bridge = asyncio.create_task(pair.bridge())
        original = packet_reassembly_evidence.assess_reassembly

        def incomplete(*args, **kwargs):
            report = original(*args, **kwargs)
            assert report["assessment"] == "verified"
            return {**report, "assessment": "inconclusive", "reason": "Receipt unavailable"}

        monkeypatch.setattr(packet_reassembly_evidence, "assess_reassembly", incomplete)
        try:
            request = MatrixRequest(
                catalog_id="PKT-01",
                groups=["C1"],
                subset_sizes=[161],
                directions=["A_TO_B"],
                repetitions=1,
                messages_per_case=1,
            )
            run = await host.start_procedure_matrix(request)
            async with asyncio.timeout(20):
                await host.procedures.task
            [case] = host.procedures.get(run["id"])["cases"]
            assert case["assessment"] == "inconclusive"
            assert case["measurements"]["verified_messages"] == 1
            assert {row["code"]: row["outcome"] for row in case["assertions"]} == {
                "complete_independent_readbacks": "pass",
                "exact_receiver_fragment_and_reassembly_evidence": "inconclusive",
            }
            assert case["cleanup_verified"]
        finally:
            bridge.cancel()
            await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())


def test_packet_plan_uses_negotiated_size_and_retains_above_limit_rejection():
    plan = compile_matrix(MatrixRequest(catalog_id="PKT-01"), message_limit=12345)
    limits = {case["message_bytes"] for case in plan["cases"] if case["group"] == "C2"}
    assert limits == {12344, 12345}
    rejects = [case for case in plan["cases"] if case["group"] == "C3"]
    assert len(rejects) == 6
    assert all(case["message_bytes"] == 12346 for case in rejects)
    assert {
        case["final_fragment_bytes"] for case in plan["cases"] if case["message_bytes"] == 161
    } == {1}
    coinciding = compile_matrix(MatrixRequest(catalog_id="PKT-01"), message_limit=321)
    assert not any(case["group"] == "C2" for case in coinciding["cases"])


@pytest.mark.parametrize("security", ["none", "aes128_gcm"])
def test_packet_budget_keeps_every_member_and_distinguishes_limit_from_time(security):
    request = MatrixRequest(catalog_id="PKT-01", rf_security=security)
    plan = compile_matrix(request, message_limits={"A": 12345, "B": 65536})
    data, refusals = [], []
    for case in plan["cases"]:
        (refusals if case["group"] == "C3" else data).append(case)

    assert len(data) == 66 and len(refusals) == 6
    assert all("packet_workload_budget" not in case for case in refusals)
    assert sum(case["packet_workload_budget"]["serialized_sessions"] for case in data) == 6600
    for case in data:
        budget = case["packet_workload_budget"]
        member = link_request(request, case, 0)
        modeled = preview(member.plan())["timing"]["worst_case_duration_us"]
        assert budget == {
            "serialized_sessions": 100,
            "planned_original_fragments": 100 * case["fragment_count"],
            "total_payload_bytes": 100 * case["message_bytes"],
            "payload_bytes_per_session": case["message_bytes"],
            "negotiated_payload_limit_bytes": 12345,
            "within_payload_limit": case["message_bytes"] <= 12345,
            "member_window_ms": member.timeout_ms,
            "total_rf_windows_ms": 100 * member.timeout_ms,
            "modeled_worst_case_us": 100 * modeled,
        }
        assert budget["within_payload_limit"] is (case["message_bytes"] != 48000)


def test_packet_resource_plan_keeps_one_refusal_limit_per_receiver():
    spec = MatrixRequest(catalog_id="PKT-01")
    limits = {"A": 65536, "B": 4096}
    control = compile_matrix(spec, message_limit=4096)
    plan = compile_matrix(spec, message_limits=limits)
    assert [c["id"] for c in plan["cases"]] == [c["id"] for c in control["cases"]]
    assert [c for c in plan["cases"] if c["group"] != "C3"] == [
        c for c in control["cases"] if c["group"] != "C3"
    ]
    refusals = [case for case in plan["cases"] if case["group"] == "C3"]
    assert Counter(case["target_role"] for case in refusals) == {"A": 3, "B": 3}
    for case in refusals:
        role = case["direction"][-1]
        assert case["target_role"] == role
        assert case["target_message_limit"] == limits[role]
        assert case["message_bytes"] == limits[role] + 1
        assert case["planning_message_limit"] == 4096
        assert case["control_message_bytes"] == 64

    probes = []

    def preflight(probe):
        assert isinstance(probe, PrepareLimitCheck)
        probe.require_target_limit(limits[probe.target_role])
        probes.append((probe.direction, probe.target_role, probe.attempted_bytes))
        return {"blockers": []}

    radio = SimpleNamespace(
        nodes={role: resource_node(limit) for role, limit in limits.items()}, preflight=preflight
    )
    preview = IntegrationExecution(None).preview(
        MatrixRequest(catalog_id="PKT-01", groups=["C3"]), radio
    )
    assert preview["ready_case_count"] == 6
    assert Counter(probes) == {("A_TO_B", "B", 4097): 3, ("B_TO_A", "A", 65537): 3}


@pytest.mark.parametrize("limits", [{"A": 0, "B": 1}, {"A": 65537, "B": 1}, {"A": True, "B": 2}])
def test_packet_resource_plan_rejects_unusable_advertised_limits(limits):
    with pytest.raises(ValueError, match="advertised limit"):
        compile_matrix(MatrixRequest(catalog_id="PKT-01"), message_limits=limits)


def resource_node(maximum):
    return SimpleNamespace(
        connected=True,
        health=SimpleNamespace(
            capability_availability=SimpleNamespace(
                resource_limits={"execution_limits": {"max_message_bytes": maximum}}
            )
        ),
    )


@pytest.mark.parametrize("readback_limit", [65536, 8192], ids=["matched", "stale"])
def test_packet_resource_refusal_keeps_the_explicit_higher_cap_receiver(readback_limit):
    async def scenario():
        radio = RadioRuns.__new__(RadioRuns)
        radio.nodes = {"A": resource_node(65536), "B": resource_node(4096)}
        commands = []
        refuse = SimpleNamespace(ok=False, error=SimpleNamespace(code="RESOURCE_LIMIT"))
        refuse.model_dump = lambda: {"ok": False, "error": {"code": "RESOURCE_LIMIT"}}

        async def read(_record, role, command):
            commands.append((role, command))
            if command == "artifact.list":
                return {"artifacts": []}
            assert command == "status.get"
            return {
                "state": "idle",
                "operation_id": None,
                "uptime_us": len(commands),
                "config_revision": 1,
                "radio": {},
                "link": {},
                "reset_cause": "power_on",
                "security_ready": False,
                "memory": {"buffers": {"artifacts_reserved": 0}, "allocation_failures": 0},
                "capability_availability": {
                    "resource_limits": {"execution_limits": {"max_message_bytes": readback_limit}}
                },
            }

        async def retained_refusal(_args, _run, requested, _record):
            # Only return a canned outcome. No command is serialized or passed to a node.
            assert requested == 65537
            commands.append(("A", "saved refusal"))
            return refuse

        radio.command = read
        radio.same_boot = lambda _record, role: radio.nodes[role]
        radio.nodes["A"].exercise_prepare_limit = retained_refusal
        probe = PrepareLimitCheck(direction="B_TO_A", target_role="A", attempted_bytes=65537)
        record = {"sender": "B", "receiver": "A", "id": "isolated", "events": []}
        if readback_limit != 65536:
            with pytest.raises(ValueError, match="Node A advertised message limit changed"):
                await radio.verify_prepare_refusal(record, probe, probe.plan().spec, {})
            assert commands == [("A", "status.get")]
            assert "reply" not in record["resource_refusal"]
            return
        await radio.verify_prepare_refusal(record, probe, probe.plan().spec, {})
        assert record["status"] == "completed"
        assert record["resource_refusal"]["role"] == "A"
        assert record["resource_refusal"]["advertised_limits"] == {"A": 65536, "B": 4096}
        assert commands == [
            ("A", "status.get"),
            ("A", "artifact.list"),
            ("A", "saved refusal"),
            ("A", "status.get"),
            ("A", "artifact.list"),
        ]

    asyncio.run(scenario())


def test_stale_receiver_limit_stops_before_configuration_or_recovery(
    tmp_path, native_library, monkeypatch
):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, native_library)
        try:
            await pair.connect()
            send = host.radio.command

            async def changed_limit(record, role, command, *args, **kwargs):
                status = await send(record, role, command, *args, **kwargs)
                if record["stage"] == "resource_preflight":
                    assert role == "B" and command == "status.get"
                    status = deepcopy(status)
                    status["capability_availability"]["resource_limits"]["execution_limits"][
                        "max_message_bytes"
                    ] = 4096
                return status

            monkeypatch.setattr(host.radio, "command", changed_limit)
            spec = MatrixRequest(catalog_id="PKT-01", groups=["C3"], repetitions=1)
            started = await host.start_procedure_matrix(spec)
            async with asyncio.timeout(12):
                await host.procedures.task
            result = host.procedures.get(started["id"])
            assert result["status"] == "failed" and "limit changed" in result["reason"]
            stale, skipped = result["cases"]
            assert skipped["status"] == "skipped" and not skipped["run_ids"]
            assert stale["status"] == "failed" and stale["assessment"] == "inconclusive"
            assert stale["cleanup_verified"]
            [run_id] = stale["run_ids"]
            saved = host.radio.get(run_id)
            assert saved["failure_stage"] == "resource_preflight"
            assert not saved["applied_settings"] and not saved["events"] and not saved["prepared"]
            assert saved["resource_preflight"] == {
                "role": "B",
                "planned_message_limit": 65536,
                "advertised_message_limit": 4096,
            }
            assert (
                stale["measurements"]["resource_check"]["target_limit_preflight"]
                == saved["resource_preflight"]
            )
            trace = host.radio.content(run_id, "wire").read_text().splitlines()
            assert {
                row["record"]["name"]
                for row in map(json.loads, trace)
                if row["direction"] == "host_to_node"
            } == {"status.get"}
            assert not host.busy and not pair.frames
        finally:
            await host.close()

    asyncio.run(scenario())


def test_sec01_public_vector_gap_blocks_rf_with_partial_receipt(
    tmp_path, native_library, monkeypatch
):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, native_library)
        bridge = None
        try:
            await pair.connect()
            bridge = asyncio.create_task(pair.bridge())
            original = host.diagnostics.evidence

            def interrupted(identifier, include_records=False):
                evidence = original(identifier, include_records)
                if evidence["job"]["role"] == "B":
                    evidence["operation_events"] = []
                return evidence

            monkeypatch.setattr(host.diagnostics, "evidence", interrupted)
            request = MatrixRequest(
                catalog_id="SEC-01",
                groups=["C1"],
                subset_sizes=[64],
                directions=["A_TO_B"],
                repetitions=1,
                messages_per_case=1,
            )
            started = await host.start_procedure_matrix(request)
            async with asyncio.timeout(20):
                await host.procedures.task
            saved = host.procedures.get(started["id"])
            assert saved["status"] == "completed" and saved["assessment"] == "inconclusive"
            assert [row["verified"] for row in saved["public_vector_checks"]] == [True, False]
            assert all(
                case["status"] == "blocked" and not case["run_ids"] for case in saved["cases"]
            )
            assert not pair.frames and not host.busy
        finally:
            if bridge:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())


def test_sec01_full_plan_preserves_all_pairs_negatives_and_public_vectors():
    spec = MatrixRequest(catalog_id="SEC-01")
    plan = compile_matrix(spec)
    assert plan["full_plan"]
    assert Counter(case["group"] for case in plan["cases"]) == {"C1": 36, "C2": 12, "C3": 12}
    assert len({case["id"] for case in plan["cases"]}) == 60
    positives = [case for case in plan["cases"] if case["group"] in ("C1", "C2")]
    assert sum(case["message_count"] for case in positives) == 4800
    rows = {}
    for case in positives:
        assert case["numbered_protection"] and case["message_count"] == 100
        assert case["public_vector_bytes"] == min(case["message_bytes"], 160)
        key = (case["group"], case["direction"], case["message_bytes"], case["repetition"])
        rows.setdefault(key, {})[case["security"]] = case
    for pair in rows.values():
        plain, protected = pair["none"], pair["aes128_gcm"]
        assert (plain["requested_settings"], plain["requested_link"]) == (
            protected["requested_settings"],
            protected["requested_link"],
        )
    negatives = [case for case in plan["cases"] if case["group"] == "C3"]
    assert Counter(case["variant"] for case in negatives) == {
        "wrong_key": 6,
        "peer_profile_mismatch": 6,
    }
    assert all(
        case["message_count"] == 1 and case["public_vector_bytes"] == 64 for case in negatives
    )


@pytest.mark.parametrize("identifier", ["PKT-01", "SEC-01"])
def test_content_series_runs_boundary_cases_and_separate_security_modes(
    tmp_path, native_library, identifier
):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, native_library)
        bridge = None
        try:
            await pair.connect()
            bridge = asyncio.create_task(pair.bridge())
            spec = MatrixRequest(
                catalog_id=identifier,
                repetitions=1,
                messages_per_case=1,
                subset_sizes=[160, 161, 65537] if identifier == "PKT-01" else [16, 64, 160, 321],
            )
            started = await host.start_procedure_matrix(spec)
            async with asyncio.timeout(30):
                await host.procedures.task
            saved = host.procedures.get(started["id"])
            assert saved["status"] == "completed", saved
            assert not saved["full_procedure_passed"] and not saved["hardware_validated"]
            if identifier == "PKT-01":
                assert saved["assessment"] == "pass"
                assert {c["message_bytes"] for c in saved["cases"]} == {160, 161, 65537}
                assert len(pair.frames) == 8
                negative = [case for case in saved["cases"] if case["group"] == "C3"]
                assert len(negative) == 2
                for case in saved["cases"]:
                    if case["group"] == "C3":
                        continue
                    measurements = case["measurements"]["packet_reassembly"]
                    assert measurements["timing_samples"] == measurements["total_members"] == 1
                    assert measurements["median_us"] >= 0
                for case in negative:
                    rejected, recovered = [host.radio.get(run_id) for run_id in case["run_ids"]]
                    assert not rejected["events"] and not rejected["prepared"]
                    assert (
                        rejected["resource_refusal"]["reply"]["error"]["code"] == "RESOURCE_LIMIT"
                    )
                    assert recovered["verification"]["bytes_equal"]
            else:
                assert saved["assessment"] == "inconclusive"
                assert Counter(c["status"] for c in saved["cases"]) == {
                    "completed": 18,
                    "blocked": 2,
                }
                vectors = saved["public_vector_checks"]
                assert len(vectors) == len({row["diagnostic_run_id"] for row in vectors}) == 6
                assert {
                    (row["binding"]["role"], row["vector"]["payload_bytes"]) for row in vectors
                } == {(role, size) for role in ("A", "B") for size in (16, 64, 160)}
                assert all(row["verified"] and row["operation_events_sha256"] for row in vectors)
                paired = {}
                for case in saved["cases"]:
                    if case["driver"] != "content_series":
                        continue
                    record = host.radio.get(case["run_ids"][0])
                    assert record["verification"]["bytes_equal"]
                    lengths = [
                        e["data"]["frame_bytes"]
                        for e in record["events"]
                        if e["name"] == "tx.attempt" and e["data"]["frame_type"] == "data"
                    ]
                    paired[(case["direction"], case["message_bytes"], case["security"])] = lengths
                for direction in ("A_TO_B", "B_TO_A"):
                    for size in (16, 64, 160, 321):
                        assert paired[direction, size, "aes128_gcm"] == [
                            length + 16 for length in paired[direction, size, "none"]
                        ]
                assert len(saved["security_comparison"]) == 8
                for row in saved["security_comparison"]:
                    plain, secure = row["unprotected"], row["protected"]
                    assert row["matched_pairs"] == row["timed_pairs"] == 1
                    assert row["overhead_bytes"] == (48 if row["message_bytes"] == 321 else 16)
                    assert secure["wire_bytes"] - plain["wire_bytes"] == row["overhead_bytes"]
                    for metrics in (plain, secure):
                        assert metrics["unique_original_delivery_ratio"] == 1
                        assert metrics["delivered_bytes"] == row["message_bytes"]
                        assert metrics["goodput_bps"] == (
                            row["message_bytes"]
                            * 8_000_000
                            / metrics["sender_transfer_duration_us"]
                        )
                candidates = [
                    case
                    for case in saved["cases"]
                    if case["driver"] == "content_series"
                    and case["message_bytes"] == 64
                    and case["direction"] == "A_TO_B"
                ]
                sample_rows = {
                    case["id"]: {
                        row["document"]["ordinal"]: row["document"]
                        for row in host.procedures.evidence(saved["id"], case_id=case["id"])
                        if row["document"].get("protection_cohort_member")
                    }
                    for case in candidates
                }
                secure_case = next(
                    case["id"] for case in candidates if case["security"] == "aes128_gcm"
                )
                mismatched = deepcopy(sample_rows)
                mismatched[secure_case][1]["protection_observation"]["source_seed"] += 1
                [bad_source] = compare_protection(candidates, mismatched.get)
                assert bad_source["status"] == "inconclusive" and bad_source["matched_pairs"] == 0
                assert "overhead_bytes" not in bad_source
                sample_rows[secure_case][1]["accounting"]["sender_transfer_window"][
                    "duration_us"
                ] = None
                [untimed] = compare_protection(candidates, sample_rows.get)
                assert untimed["status"] == "inconclusive" and untimed["timed_pairs"] == 0
                assert untimed["overhead_bytes"] == 16
                assert untimed["protected"]["goodput_bps"] is None
        finally:
            if bridge:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("direction", ["A_TO_B", "B_TO_A"])
def test_wrong_key_rejection_and_profile_preflight_keep_secrets_private(
    tmp_path, native_library, direction
):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, native_library, lab=True)
        bridge = None
        try:
            await pair.connect()
            bridge = asyncio.create_task(pair.bridge())
            spec = MatrixRequest(
                catalog_id="SEC-01",
                groups=["C3"],
                directions=[direction],
                repetitions=1,
                messages_per_case=1,
            )
            started = await host.start_procedure_matrix(spec)
            async with asyncio.timeout(20):
                await host.procedures.task
            saved = host.procedures.get(started["id"])
            assert saved["status"] == "completed" and saved["assessment"] == "pass", saved
            wrong_key, profile = saved["cases"]
            rejected = host.radio.get(wrong_key["run_ids"][1])
            assert rejected["security"]["controlled_receiver_key_mismatch"]
            assert rejected["security"]["keys_retired_on_host"] and rejected["cleanup"]["confirmed"]
            receiver = direction[-1]
            assert rejected["summaries"][receiver]["delivered_messages"] == 0
            negative = wrong_key["measurements"]
            assert negative["wrong_key"] == {
                "radio_run_id": rejected["id"],
                "verified": True,
                "auth_rejected": 1,
            }
            assert negative["before_after_controls"]["fresh_distinct_sessions_and_key_sets"]
            request = content_series.run_request(spec, wrong_key, 0)
            for name in ("rx.frame", "rx.rejected"):
                incomplete = {
                    **rejected,
                    "events": [row for row in rejected["events"] if row["name"] != name],
                }
                assert not content_series.matched_auth_rejection(
                    incomplete, request, saved["physical_bindings"]
                )
            archives = dict(content_series.case_exports(saved, wrong_key, host))
            index = json.loads(archives["protection-index.json"])
            assert [row["purpose"] for row in index["children"]] == [
                "intact_before",
                "controlled_wrong_receiver_key",
                "intact_after",
            ]
            assert len(index["public_vectors"]) == 2
            assert all(row["name"] in archives for row in index["children"])
            profile_evidence = profile["measurements"]["profile_preflight"]
            assert profile_evidence["verified"]
            assert profile_evidence["child_ids_before_and_after"] == {
                "before": profile["run_ids"][:1],
                "after": profile["run_ids"][:1],
            }
            assert all(
                not value["security_ready"]
                for value in profile["measurements"]["idle_after_recovery"].values()
            )
            assert len(saved["public_vector_checks"]) == 2
            assert all(row["verified"] for row in saved["public_vector_checks"])
            trace = host.radio.content(rejected["id"], "wire").read_text()
            assert "authentication_failed" in trace and "wire_sha256" in trace
            assert '"tx_key_hex":' not in trace and '"rx_key_hex":' not in trace
            assert len(wrong_key["run_ids"]) == 3 and len(profile["run_ids"]) == 2
            assert len(pair.frames) == 5
        finally:
            if bridge:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())


def test_protected_packet_limit_retires_keys_before_verified_recovery(tmp_path, native_library):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, native_library)
        bridge = None
        try:
            await pair.connect()
            bridge = asyncio.create_task(pair.bridge())
            spec = MatrixRequest(
                catalog_id="PKT-01",
                groups=["C3"],
                repetitions=1,
                directions=["A_TO_B"],
                rf_security="aes128_gcm",
            )
            started = await host.start_procedure_matrix(spec)
            async with asyncio.timeout(20):
                await host.procedures.task
            saved = host.procedures.get(started["id"])
            assert saved["status"] == "completed" and saved["assessment"] == "pass", saved
            [case] = saved["cases"]
            rejected, recovered = [host.radio.get(identifier) for identifier in case["run_ids"]]
            evidence = rejected["resource_refusal"]
            assert evidence["reply"]["error"]["code"] == "RESOURCE_LIMIT"
            assert evidence["status_before"]["security_ready"] is True
            assert evidence["status_after"]["security_ready"] is True
            assert evidence["preserved"]["no_execution_events"]
            assert rejected["cleanup"]["confirmed"] and rejected["security"]["keys_retired_on_host"]
            assert recovered["verification"]["bytes_equal"] and recovered["cleanup"]["confirmed"]
            assert recovered["security"]["key_set_id"] != rejected["security"]["key_set_id"]
            trace = host.radio.content(rejected["id"], "wire").read_text()
            assert '"name":"run.arm"' not in trace and '"name":"run.start"' not in trace
            assert '"tx_key_hex":' not in trace and '"rx_key_hex":' not in trace
            assert len(pair.frames) == 1
        finally:
            if bridge:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())
