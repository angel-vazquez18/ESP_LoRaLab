"""Exercise observer ownership, bounded windows and workload linkage."""

import asyncio
import json
from copy import deepcopy
from time import monotonic_ns
from types import SimpleNamespace
from uuid import uuid4

import pytest
from test_multi_fragment_radio import Pair
from test_node_audio_host import AudioSerial
from test_node_control_native import NativeSerial
from test_node_control_native import native_library as native_library
from test_voice_workflows import AudioPair

from lora_testbed import memory_matrix
from lora_testbed.host import Host
from lora_testbed.integration_execution import IntegrationExecution
from lora_testbed.integration_matrices import MatrixRequest, compile_matrix
from lora_testbed.radio_runs import PrepareLimitCheck
from lora_testbed.workload_assessment import MemoryEvidence, assess_memory


def test_memory_plan_counts_and_negotiated_cap():
    plan = compile_matrix(MatrixRequest(catalog_id="MEM-01"), message_limit=9000)
    assert plan["full_plan"]
    cases = plan["cases"]
    assert len([c for c in cases if c["group"] == "C1"]) == 6
    linked = [case for case in cases if case["group"] == "C2"]
    assert len(linked) == 36
    assert {case["message_bytes"] for case in linked} == {64, 160, 321, 1200, 9000, 48000}
    assert {(case["message_bytes"], case["direction"], case["repetition"]) for case in linked} == {
        (size, direction, repetition)
        for size in (64, 160, 321, 1200, 9000, 48000)
        for direction in ("A_TO_B", "B_TO_A")
        for repetition in (1, 2, 3)
    }
    assert all(
        case["observation_period_us"] == 100000
        and case["recovery_band_bytes"] == memory_matrix.RECOVERY_BAND_BYTES
        for case in linked
    )
    deduped = compile_matrix(MatrixRequest(catalog_id="MEM-01", groups=["C2"]), message_limit=48000)
    assert len(deduped["cases"]) == 30
    audio = [case for case in cases if case["group"] == "C3"]
    assert len(audio) == 36
    assert {(case["variant"], case["role"], case["repetition"]) for case in audio} == {
        (stage, scope, rep)
        for stage in memory_matrix.GROUPS["MEM-01"]["C3"]
        for scope in (("A_TO_B", "B_TO_A") if stage in memory_matrix.PAIRED_AUDIO else ("A", "B"))
        for rep in (1, 2, 3)
    }
    assert all(
        case["sample_count"] == 24000
        and case["observation_period_us"] == 100000
        and case["recovery_band_bytes"] == memory_matrix.RECOVERY_BAND_BYTES
        for case in audio
    )
    assert {case["message_bytes"] for case in cases if case["group"] == "C4"} == {9001}
    assert all(case["observation_ms"] == 30000 for case in cases)


def test_memory_c4_plans_max_plus_one_for_each_receiver_instead_of_pair_minimum():
    request = MatrixRequest(catalog_id="MEM-01")
    limits = {"A": 65536, "B": 4096}
    plan = compile_matrix(request, message_limit=4096, message_limits=limits)
    pair_plan = compile_matrix(request, message_limit=4096)
    assert plan["full_plan"]
    cases = [case for case in plan["cases"] if case["group"] == "C4"]
    assert {(case["direction"], case["message_bytes"]) for case in cases} == {
        ("A_TO_B", 4097),
        ("B_TO_A", 65537),
    }
    assert [case for case in plan["cases"] if case["group"] in ("C2", "C5")] == [
        case for case in pair_plan["cases"] if case["group"] in ("C2", "C5")
    ]
    assert [case["id"] for case in cases] == [
        case["id"] for case in pair_plan["cases"] if case["group"] == "C4"
    ]
    assert {(case["target_role"], case["repetition"]) for case in cases} == {
        (role, repetition) for role in "AB" for repetition in (1, 2, 3)
    }
    for case in cases:
        role = case["direction"][-1]
        assert case["target_role"] == role
        assert case["message_bytes"] == limits[role] + 1
        assert case["target_message_limit"] == limits[role]
        assert case["planning_message_limit"] == 4096
        assert case["recovery_band_bytes"] == memory_matrix.RECOVERY_BAND_BYTES


def test_memory_c4_preview_preflights_both_explicit_advertised_receivers():
    limits = {"A": 65536, "B": 4096}
    probes = []

    def preflight(request):
        assert isinstance(request, PrepareLimitCheck)
        request.require_target_limit(limits[request.target_role])
        probes.append((request.target_role, request.attempted_bytes))
        return {"blockers": []}

    def node(limit):
        return SimpleNamespace(
            connected=True,
            health=SimpleNamespace(
                capability_availability=SimpleNamespace(
                    resource_limits={"execution_limits": {"max_message_bytes": limit}}
                )
            ),
        )

    radio = SimpleNamespace(
        nodes={role: node(limit) for role, limit in limits.items()}, preflight=preflight
    )
    preview = IntegrationExecution(None).preview(
        MatrixRequest(catalog_id="MEM-01", groups=["C4"]), radio
    )
    assert preview["ready_case_count"] == 6
    assert probes == [("B", 4097)] * 3 + [("A", 65537)] * 3


def test_single_node_idle_observation_round_trips_through_evidence(tmp_path, native_library):
    async def scenario():
        host = Host(tmp_path)
        node = host.physical["A"]
        peer = NativeSerial(native_library)
        node.opener = lambda _: peer
        try:
            await node.connect("fixture-only-A")
            spec = MatrixRequest(
                catalog_id="MEM-01",
                groups=["C1"],
                roles=["A"],
                repetitions=1,
                memory_window_ms=1000,
            )
            started = await host.start_procedure_matrix(spec)
            async with asyncio.timeout(10):
                await host.procedures.task
            saved = host.procedures.get(started["id"])
            [case] = saved["cases"]
            assert saved["status"] == "completed" and saved["assessment"] == "pass", saved
            assert case["cleanup_verified"]
            summary = case["measurements"]["A"]
            assert summary["sampled_stages"] == ["idle"]
            baseline = summary["idle_baseline_1hz"]
            assert baseline["complete"] and baseline["selected_sample_count"] == 1
            assert not baseline["prescribed_30_second_window"]
            assert baseline["slots"][0]["sample"]["device_id"] == node.identity.device_id
            baseline_status = baseline["baseline_status_readback"]
            assert baseline_status["reset_cause"]
            assert baseline_status["binding"]["boot_id"] == node.identity.boot_id
            assert baseline_status["uptime_us"] <= baseline["first_sample_us"]
            assert summary["stop_reason"] == "deadline" and summary["observed_idle_us"] >= 1_000_000
            full = host.observations.get(summary["evidence_id"])
            assert full["evidence_sha256"] == summary["evidence_sha256"]
            assert full["assessments"]["memory"]["observed"]["sample_count"] >= 9
            assert not saved["hardware_validated"]
        finally:
            await host.close()

    asyncio.run(scenario())


def test_link_memory_captures_two_nodes_and_identifies_radio_workload(tmp_path, native_library):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, native_library)
        bridge = None
        try:
            await pair.connect()
            for peer in pair.serials.values():
                pace_native_clock(peer)
            bridge = asyncio.create_task(pair.bridge())
            spec = MatrixRequest(
                catalog_id="MEM-01",
                groups=["C2", "C3"],
                directions=["A_TO_B"],
                repetitions=1,
                memory_window_ms=1000,
                subset_sizes=[64],
            )
            started = await host.start_procedure_matrix(spec)
            async with asyncio.timeout(30):
                await host.procedures.task
            saved = host.procedures.get(started["id"])
            assert saved["status"] == "completed", saved
            linked, *unavailable = saved["cases"]
            assert linked["assessment"] == "pass" and linked["cleanup_verified"], linked
            assert {case["variant"] for case in unavailable if case["status"] == "blocked"} == {
                "capture",
                "playback",
                "reassembly",
                "integrated_voice",
            }
            assert all(
                case["assessment"] == "pass"
                for case in unavailable
                if case["variant"] in ("encode", "decode")
            )
            [run_id] = linked["run_ids"]
            child = host.radio.get(run_id)
            assert child["verification"]["bytes_equal"]
            bindings = saved["physical_bindings"]
            request = memory_matrix.link_request(spec, linked)
            payload = memory_matrix.link_payload_evidence(
                child, request, bindings, host.radio.content
            )
            assert payload["passed"] and payload["message_bytes"] == 64
            assert set(payload["readbacks"]) == {"A", "B"}
            assert payload["readbacks"]["A"]["kind"] == "source"
            assert payload["readbacks"]["B"]["kind"] == "recovered"
            assert all(
                report["binding"] == bindings[role] for role, report in payload["readbacks"].items()
            )
            corrupt = tmp_path / "copy-recovered.bin"
            recovered = host.radio.content(run_id, "recovered").read_bytes()
            corrupt.write_bytes(recovered[:-1] + bytes([recovered[-1] ^ 1]))
            rejected = memory_matrix.link_payload_evidence(
                child,
                request,
                bindings,
                lambda identifier, kind: (
                    corrupt if kind == "recovered" else host.radio.content(identifier, kind)
                ),
            )
            assert not rejected["passed"] and not rejected["readbacks"]["B"]["verified"]
            assert rejected["readbacks"]["A"]["verified"]
            for role in ("A", "B"):
                measurement = linked["measurements"][role]
                assert measurement["linked_run_id"] == run_id
                assert measurement["observed_idle_us"] >= 800000
                assert measurement["binding"] == bindings[role]
                assert measurement["passed"] and measurement["idle_recovery"]["passed"]
                assert measurement["true_peak"]["value"] is None
                assert measurement["data_stage"]["coverage"]["queue_allocation"] == "unobserved"
                assert measurement["data_stage"]["named_buffer_lifetimes"]
                evidence = host.observations.get(measurement["evidence_id"])
                raw = {
                    row["event_seq"]: row["data"]
                    for row in evidence["evidence"]["memory"]["events"]
                }
                recovery = measurement["idle_recovery"]
                assert (
                    raw[recovery["first_idle_sample_sequence"]]["taken_us"]
                    >= recovery["cleanup_confirmed_uptime_us"]
                )
                cleanup = dict(measurement["cleanup_readback"])
                cleanup.update(
                    child["applied_settings"][role],
                    uptime_us=measurement["baseline_readback"]["uptime_us"],
                )
                stale = memory_matrix.link_summary(
                    evidence,
                    1000,
                    child,
                    bindings[role],
                    baseline_status=measurement["baseline_readback"],
                    cleanup_status=cleanup,
                )
                assert not stale["passed"] and stale["data_stage"]["passed"]
                foreign = deepcopy(bindings[role])
                foreign["connection_id"] = str(uuid4())
                unmatched = memory_matrix.link_summary(evidence, 1000, child, foreign)
                assert not unmatched["passed"] and not unmatched["data_stage"]["bound_sample_count"]
                assert any(
                    row["data"]["workload_id"] == run_id
                    for row in evidence["evidence"]["memory"]["events"]
                )
        finally:
            if bridge:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())


def test_stopping_idle_matrix_releases_only_its_observer(tmp_path, native_library):
    async def scenario():
        host = Host(tmp_path)
        node = host.physical["B"]
        peer = NativeSerial(native_library)
        node.opener = lambda _: peer
        try:
            await node.connect("fixture-only-B")
            spec = MatrixRequest(catalog_id="MEM-01", groups=["C1"], roles=["B"], repetitions=1)
            started = await host.start_procedure_matrix(spec)
            async with asyncio.timeout(5):
                while not host.procedures.current["cases"][0].get("observation_ids"):
                    await asyncio.sleep(0.01)
            await host.stop()
            saved = host.procedures.get(started["id"])
            assert saved["status"] == "cancelled" and saved["cases"][0]["cleanup_verified"]
            status = await node.request("memory.status")
            assert not status["active"] and status["stop_reason"] == "stop"
            assert not host.busy
        finally:
            await host.close()

    asyncio.run(scenario())


def test_memory_audio_keeps_stage_boundaries_readbacks_and_owned_cleanup(tmp_path, native_library):
    async def scenario():
        host = Host(tmp_path)
        node = host.physical["B"]
        peer = AudioSerial(native_library)
        node.opener = lambda _: peer
        try:
            await node.connect("isolated-audio-memory")
            pace_native_clock(peer)
            await host.artifacts.start_upload("B", b"owner-retained", name="existing.bin")
            await host.artifacts.task
            preexisting = (await node.request("artifact.list"))["artifacts"]
            spec = MatrixRequest(
                catalog_id="MEM-01",
                groups=["C3"],
                roles=["B"],
                repetitions=1,
                memory_window_ms=1000,
            )
            preview = host.procedures.matrix_preview(spec, host.radio)
            assert preview["ready_case_count"] == 4
            opened = await host.start_procedure_matrix(spec)
            async with asyncio.timeout(45):
                await host.procedures.task
            saved = host.procedures.get(opened["id"])
            assert saved["status"] == "completed" and saved["assessment"] == "inconclusive", saved
            assert set(saved["physical_bindings"]) == {"B"}
            stages = {
                "capture": "capture",
                "encode": "encode",
                "decode": "decode",
                "playback": "play",
            }
            for case in saved["cases"]:
                if case["variant"] not in stages:
                    assert case["status"] == "blocked"
                    continue
                assert case["assessment"] == "pass" and case["cleanup_verified"], case
                proof = case["measurements"]["B"]
                stage = stages[case["variant"]]
                assert proof["target_stage"] == stage
                assert proof["target_sample_sequences"] and proof["observed_idle_us"] >= 800000
                metrics = proof["target_stage_memory"]
                assert metrics["sample_count"] == len(proof["target_sample_sequences"])
                assert metrics["baseline_sample_sequence"] < proof["target_sample_sequences"][0]
                assert metrics["internal"]["sampled_min_free_bytes"] >= 0
                assert all(metrics["observed_stage_edges"].values())
                assert metrics["true_peak_bytes"] is None and proof["true_peak"]["value"] is None
                assert proof["idle_recovery"]["passed"]
                assert proof["idle_recovery"]["named_buffers_restored"]
                actual = host.audio.get(case["audio_operation_id"])
                assert actual["sample_count"] == 24000 and actual["status"] == "completed"
                assert actual["action"] == stage
                assert set(actual["workload_command_ids"]) == {f"audio.{stage}"}
                assert (
                    proof["target_workload_id"] == actual["workload_command_ids"][f"audio.{stage}"]
                )
                evidence = host.observations.get(proof["evidence_id"])
                raw = {
                    event["event_seq"]: event["data"]
                    for event in evidence["evidence"]["memory"]["events"]
                }
                baseline = raw[metrics["baseline_sample_sequence"]]
                witness = metrics["coobserved_named_buffers"]
                assert witness["buffers"] == raw[witness["sample_sequence"]]["known_buffers"]
                recovered = raw[proof["idle_recovery"]["first_idle_sample_sequence"]]
                assert (
                    recovered["taken_us"] >= proof["idle_recovery"]["cleanup_confirmed_uptime_us"]
                )
                if stage == "play":
                    assert metrics["baseline_basis"] == "preceding_idle_sample"
                else:
                    assert metrics["baseline_basis"] == "workload_preparing_entry"
                    assert (baseline["stage"], baseline["reason"], baseline["workload_id"]) == (
                        "preparing",
                        "stage_entry",
                        proof["target_workload_id"],
                    )
                if stage == "capture":
                    assert metrics["internal"]["baseline_minus_stage_min_free_bytes"] == 48000
                    absent = memory_matrix.local_audio_summary(evidence, 1000, actual, "capture")
                    assert not absent["passed"] and absent["target_stage_complete"]
                    assert absent["idle_recovery"]["cleanup_confirmed_uptime_us"] is None
                if stage == "decode":
                    preparation = proof["decode_input_preparation"]
                    assert preparation["audio_operation_id"] != actual["id"]
                    assert preparation["encoded_sha256"] == actual["source_manifest"]["sha256"]
                    assert set(preparation["workload_command_ids"]) == {"audio.encode"}
                    assert {
                        buffer["requested_bytes"] for buffer in metrics["baseline_live_buffers"]
                    } >= {1200}
                    assert all(
                        buffer["requested_bytes"] != 48000
                        for buffer in metrics["baseline_live_buffers"]
                    )
                assert any(
                    event["event_seq"] in proof["target_sample_sequences"]
                    and event["data"]["stage"] == stage
                    and event["data"]["workload_id"] == proof["target_workload_id"]
                    for event in evidence["evidence"]["memory"]["events"]
                )
            assert (await node.request("artifact.list"))["artifacts"] == preexisting
            assert not (await node.request("memory.status"))["active"]
            assert not saved["hardware_validated"]
        finally:
            await host.close()

    asyncio.run(scenario())


def test_cancelling_memory_capture_releases_audio_and_observer(tmp_path, native_library):
    async def scenario():
        host = Host(tmp_path)
        node = host.physical["A"]
        peer = AudioSerial(native_library)
        peer.audio.hold = True
        node.opener = lambda _: peer
        try:
            await node.connect("isolated-audio-memory-cancel")
            spec = MatrixRequest(catalog_id="MEM-01", groups=["C3"], roles=["A"], repetitions=1)
            opened = await host.start_procedure_matrix(spec)
            async with asyncio.timeout(6):
                while not node.active_operation:
                    await asyncio.sleep(0.01)
            await host.stop()
            saved = host.procedures.get(opened["id"])
            assert saved["status"] == "cancelled", saved
            case = saved["cases"][0]
            assert case["variant"] == "capture" and case["cleanup_verified"]
            assert not host.audio.busy and not host.busy
            assert not (await node.request("memory.status"))["active"]
            assert (await node.request("artifact.list"))["artifacts"] == []
        finally:
            await host.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("speaker_wired", [True, False])
def test_paired_voice_memory_measures_reassembly_separately_from_playback(
    tmp_path, native_library, monkeypatch, speaker_wired
):
    monkeypatch.setitem(memory_matrix.GROUPS["MEM-01"], "C3", ("reassembly", "integrated_voice"))

    async def scenario():
        host = Host(tmp_path)
        pair = AudioPair(host, native_library, missing_playback=None if speaker_wired else "B")
        bridge = None
        try:
            await pair.connect()
            for peer in pair.serials.values():
                pace_native_clock(peer)
            bridge = asyncio.create_task(pair.bridge())
            spec = MatrixRequest(
                catalog_id="MEM-01",
                groups=["C3"],
                directions=["A_TO_B"],
                repetitions=1,
                memory_window_ms=1000,
            )
            plan = host.procedures.matrix_preview(spec, host.radio, host.voice)
            assert plan["ready_case_count"] == (2 if speaker_wired else 1)
            started = await host.start_procedure_matrix(spec)
            async with asyncio.timeout(40):
                await host.procedures.task
            saved = host.procedures.get(started["id"])
            assert saved["status"] == "completed" and not saved["hardware_validated"], saved
            transfer, integrated = saved["cases"]
            assert transfer["assessment"] == "pass" and transfer["cleanup_verified"], transfer
            case = host.voice.get(transfer["voice_run_id"])
            assert case["delivery_verified"] and case["workload"] == "encoded_reassembly"
            assert not case["playback_completed"] and "decode" not in case["jobs"]
            assert transfer["measurements"]["B"]["reassembly_sample_sequences"]
            assert transfer["measurements"]["B"]["reassembly_memory"]["internal"][
                "baseline_free_bytes"
            ]
            for role, report in transfer["measurements"].items():
                assert report["idle_recovery"]["passed"] and report["true_peak"]["value"] is None
                assert report["transfer_role"] == ("receiver" if role == "B" else "sender")
                metrics = report["transfer_memory"]
                assert metrics["baseline_basis"] == "workload_preparing_entry"
                names = {
                    buffer["name"] for buffer in metrics["coobserved_named_buffers"]["buffers"]
                }
                assert "rf_reassembled" in names if role == "B" else "rf_sender" in names
            if speaker_wired:
                assert integrated["assessment"] == "pass" and integrated["cleanup_verified"], (
                    integrated
                )
                case = host.voice.get(integrated["voice_run_id"])
                assert case["playback_completed"] and case["workload"] == "voice_playback"
                source = integrated["measurements"]["A"]["audio_stage_samples"]
                receiver = integrated["measurements"]["B"]["audio_stage_samples"]
                assert (
                    source["capture"]
                    and source["encode"]
                    and receiver["decode"]
                    and receiver["play"]
                )
            else:
                assert integrated["status"] == "blocked"
                assert any("play" in blocker for blocker in integrated["blockers"])
            for role in "AB":
                assert not (await host.physical[role].request("memory.status"))["active"]
                assert (await host.physical[role].request("artifact.list"))["artifacts"] == []
        finally:
            if bridge:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())


def test_memory_limit_reaches_firmware_and_control_recovers_in_each_direction(
    tmp_path, native_library
):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, native_library)
        bridge = None
        try:
            await pair.connect()
            bridge = asyncio.create_task(pair.bridge())
            spec = MatrixRequest(catalog_id="MEM-01", groups=["C4"])
            started = await host.start_procedure_matrix(spec)
            async with asyncio.timeout(30):
                await host.procedures.task
            result = host.procedures.get(started["id"])
            assert result["status"] == "completed" and result["assessment"] == "pass", result
            assert len(result["cases"]) == 6
            assert {(case["target_role"], case["repetition"]) for case in result["cases"]} == {
                (role, repetition) for role in "AB" for repetition in (1, 2, 3)
            }
            sessions = set()
            for case in result["cases"]:
                assert case["cleanup_verified"]
                refusal_id, recovery_id = case["run_ids"]
                refusal = host.radio.get(refusal_id)
                evidence = case["measurements"]
                assert evidence["requested_message_bytes"] == 65537
                assert evidence["role"] == case["target_role"] == case["direction"][-1]
                assert evidence["resource_check"]["target_message_limit"] == 65536
                assert evidence["reply"]["error"]["code"] == "RESOURCE_LIMIT"
                assert all(evidence["preserved"].values())
                assert refusal["verification"] is None and not refusal["events"]
                assert not refusal["prepared"]
                wire = [
                    json.loads(row)
                    for row in host.radio.content(refusal_id, "wire").read_text().splitlines()
                ]
                sent = [row["record"] for row in wire if row["direction"] == "host_to_node"]
                [prepare] = [row for row in sent if row["name"] == "run.prepare"]
                assert prepare["run_id"] == refusal_id
                assert prepare["command_id"] == evidence["reply"]["command_id"]
                assert prepare["args"]["spec"]["message_bytes"] == 65537
                assert not {"run.arm", "run.start"}.intersection(row["name"] for row in sent)
                recovery = host.radio.get(recovery_id)
                assert recovery["verification"]["bytes_equal"]
                assert recovery["plan"]["spec"]["message_bytes"] == 64
                assert recovery["cleanup"]["confirmed"]
                sessions.update((refusal["session_id"], recovery["session_id"]))
                memory = evidence["refusal_memory"]
                assert memory["target_role"] == case["target_role"]
                assert memory["heap_within_band"] is True
                assert memory["regions"]["internal"]["before"]["free_bytes"] >= 0
                assert memory["active_workload_samples"] is None
                assert memory["post_recovery_heap_samples"] is None
                post = evidence["post_control_memory"]
                role = case["target_role"]
                assert post["binding"] == result["physical_bindings"][role]
                assert post["status"]["node_role"] == role
                assert (
                    post["status"]["config_revision"]
                    == recovery["applied_settings"][role]["config_revision"]
                )
                assert post["status"]["uptime_us"] >= evidence["status_after"]["uptime_us"]
                assert post["baseline_uptime_us"] == evidence["status_before"]["uptime_us"]
                assert post["recovery_run_id"] == recovery_id and post["heap_within_band"] is True
                assert not post["continuous_coverage"] and not post["peaks_observed"]
                assert post["status"]["state"] == "idle" and post["status"]["run_id"] is None
                assert all(
                    post["regions"][region]["before"] == memory["regions"][region]["before"]
                    for region in ("internal", "psram")
                )
            assert len(sessions) == 12
            assert len(pair.frames) == 6  # Only the six ordinary recovery transfers.
            assert not result["hardware_validated"]
        finally:
            if bridge:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("outcome", ["missing", "wrong_role", "stale_uptime", "cancelled"])
def test_memory_c4_post_control_readback_withholds_pass_on_untrusted_status(
    tmp_path, native_library, monkeypatch, outcome
):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, native_library)
        bridge = None
        samples = []
        try:
            await pair.connect()
            bridge = asyncio.create_task(pair.bridge())
            original = host.adapter.request

            async def read(binding, name, args=None, **options):
                if name != "status.get" or options != {"timeout": 0.75, "retries": 0}:
                    return await original(binding, name, args, **options)
                assert binding["role"] == "B"
                samples.append(binding)
                if outcome == "missing":
                    raise TimeoutError("Fixture omitted post-control status")
                if outcome == "cancelled":
                    raise asyncio.CancelledError
                result = await original(binding, name, args, **options)
                field, value = ("node_role", "A") if outcome == "wrong_role" else ("uptime_us", 0)
                return {**result, field: value}

            monkeypatch.setattr(host.adapter, "request", read)
            spec = MatrixRequest(
                catalog_id="MEM-01", groups=["C4"], directions=["A_TO_B"], repetitions=1
            )
            started = await host.start_procedure_matrix(spec)
            async with asyncio.timeout(18):
                await host.procedures.task
            run = host.procedures.get(started["id"])
            [case] = run["cases"]
            assert len(case["run_ids"]) == 2 and case["cleanup_verified"] and not host.busy
            assert len(samples) == 1 and len(pair.frames) == 1
            assert case["assessment"] == "inconclusive" and run["assessment"] == "inconclusive"
            assert case["measurements"]["refusal_memory"]["heap_within_band"] is True
            if outcome == "cancelled":
                assert run["status"] == "cancelled" and case["status"] == "cancelled"
                return
            assert run["status"] == case["status"] == "completed"
            post = case["measurements"]["post_control_memory"]
            assert post["heap_within_band"] is None and post["reason"]
            assert (post["status"] is None) == (outcome == "missing")
            assert case["assertions"][-1] == {
                "code": "target_post_recovery_heap_within_declared_band",
                "outcome": "inconclusive",
            }
        finally:
            if bridge:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())


def test_memory_c4_stale_receiver_limit_stops_before_prepare(tmp_path, native_library, monkeypatch):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, native_library)
        try:
            await pair.connect()
            send = host.radio.command

            async def changed_limit(record, role, command, *args, **kwargs):
                status = await send(record, role, command, *args, **kwargs)
                if record["stage"] == "resource_preflight":
                    assert (role, command) == ("B", "status.get")
                    status = deepcopy(status)
                    status["capability_availability"]["resource_limits"]["execution_limits"][
                        "max_message_bytes"
                    ] = 4096
                return status

            monkeypatch.setattr(host.radio, "command", changed_limit)
            spec = MatrixRequest(catalog_id="MEM-01", groups=["C4"], repetitions=1)
            started = await host.start_procedure_matrix(spec)
            async with asyncio.timeout(12):
                await host.procedures.task
            result = host.procedures.get(started["id"])
            stale, skipped = result["cases"]
            assert result["status"] == "failed" and "limit changed" in result["reason"]
            assert stale["target_role"] == "B" and stale["assessment"] == "inconclusive"
            assert skipped["status"] == "skipped" and not skipped["run_ids"]
            [run_id] = stale["run_ids"]
            saved = host.radio.get(run_id)
            assert saved["failure_stage"] == "resource_preflight"
            assert not saved["applied_settings"] and not saved["events"] and not saved["prepared"]
            rows = host.radio.content(run_id, "wire").read_text().splitlines()
            assert {
                row["record"]["name"]
                for row in map(json.loads, rows)
                if row["direction"] == "host_to_node"
            } == {"status.get"}
            assert stale["measurements"]["refusal_memory"]["heap_within_band"] is None
            assert not pair.frames and not host.busy
        finally:
            await host.close()

    asyncio.run(scenario())


def test_refusal_heap_observation_preserves_missing_regions_and_detects_observed_loss():
    heap = {"free_bytes": 20000, "largest_free_bytes": 16000}
    refusal = {
        "role": "A",
        "status_before": {"memory": {"internal": heap}},
        "status_after": {"memory": {"internal": {**heap, "largest_free_bytes": 7000}}},
    }
    report = memory_matrix.refusal_memory_observation(refusal, memory_matrix.RECOVERY_BAND_BYTES)
    assert report["heap_within_band"] is False and report["regions"]["psram"] is None
    assert report["regions"]["internal"]["lower_bounds"]["largest_free_bytes"] == 7808
    del refusal["status_after"]
    report = memory_matrix.refusal_memory_observation(refusal, memory_matrix.RECOVERY_BAND_BYTES)
    assert report["heap_within_band"] is None and report["post_recovery_heap_samples"] is None


def pace_native_clock(peer):
    # A stalled desktop test process must not look like a missed MCU tick.
    with peer.lock:
        core = peer.core
        core.time = core.now()
        core.realtime = False
        last_ns = monotonic_ns()
        tick = core.tick

        def paced_tick():
            nonlocal last_ns
            current_ns = monotonic_ns()
            elapsed_us = (current_ns - last_ns) // 1000
            last_ns = current_ns
            tick(min(elapsed_us, 80000))

        core.tick = paced_tick


def test_memory_recovery_records_cancel_and_confirmed_failure_on_same_pair(
    tmp_path, native_library
):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, native_library, lab=True)
        bridge = None
        try:
            await pair.connect()
            for peer in pair.serials.values():
                pace_native_clock(peer)
            bridge = asyncio.create_task(pair.bridge())
            spec = MatrixRequest(
                catalog_id="MEM-01",
                groups=["C5"],
                directions=["A_TO_B"],
                repetitions=1,
                memory_window_ms=1000,
            )
            started = await host.start_procedure_matrix(spec)
            async with asyncio.timeout(30):
                await host.procedures.task
            result = host.procedures.get(started["id"])
            assert result["status"] == "completed" and result["assessment"] == "pass", result
            cancelled, failed = result["cases"]
            assert set(cancelled["controlled_cancel"]["prepared_events"]) == {"A", "B"}
            stopped = host.radio.get(cancelled["run_ids"][0])
            assert stopped["status"] == "cancelled"
            assert stopped["cleanup"]["retired_data_artifacts"]["A"]["confirmed"]
            assert not any(event["name"] == "tx.attempt" for event in stopped["events"])
            injected = host.radio.get(failed["run_ids"][0])
            assert any(
                event["name"] == "ack.result" and event["data"]["status"] == "timeout"
                for event in injected["events"]
            )
            for case in result["cases"]:
                assert case["cleanup_verified"]
                assert host.radio.get(case["run_ids"][1])["verification"]["length_bytes"] == 64
                for report in case["measurements"].values():
                    recovery = report["recovery"]
                    assert recovery["passed"] and recovery["named_buffers_restored"]
                    assert recovery["regions"]["internal"]["lower_bounds"]
            assert not result["hardware_validated"]
        finally:
            if bridge:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())


def test_memory_recovery_requires_owned_work_and_cleanup_before_idle(tmp_path, native_library):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, native_library)
        bridge = None
        try:
            await pair.connect()
            for peer in pair.serials.values():
                pace_native_clock(peer)
            bridge = asyncio.create_task(pair.bridge())
            spec = MatrixRequest(
                catalog_id="MEM-01",
                groups=["C5"],
                directions=["A_TO_B"],
                repetitions=1,
                memory_window_ms=1000,
            )
            [cancel_case] = [
                case["id"]
                for case in compile_matrix(spec)["cases"]
                if case["variant"] == "cancel_and_recover"
            ]
            preview = host.procedures.matrix_preview(spec, host.radio, case_ids=[cancel_case])
            started = await host.start_procedure_matrix(
                spec, expected_plan_sha256=preview["sha256"], case_ids=[cancel_case]
            )
            async with asyncio.timeout(15):
                await host.procedures.task
            saved = host.procedures.get(started["id"])
            assert saved["status"] == "completed" and saved["assessment"] == "pass", saved
            [case] = saved["cases"]
            assert case["cleanup_verified"]
            cancelled_id, fresh_id = case["run_ids"]
            cancelled = host.radio.get(cancelled_id)
            fresh = host.radio.get(fresh_id)
            assert cancelled["status"] == "cancelled"
            assert fresh["status"] == "completed" and fresh["verification"]["bytes_equal"]
            assert fresh["session_id"] != cancelled["session_id"]
            for run in (cancelled, fresh):
                assert all(
                    settings["radio"]["tx_power_dbm"] == 14
                    for settings in run["applied_settings"].values()
                )

            report = case["measurements"]["A"]
            evidence = host.observations.get(report["evidence_id"])
            cutoff = report["recovery"]["cleanup_confirmed_uptime_us"]
            foreign = deepcopy(evidence)
            events = foreign["evidence"]["memory"]["events"]
            tracked = [event for event in events if event["data"]["workload_id"] == cancelled_id]
            assert len(tracked) > 2
            substituted = tracked[1]
            foreign_id = str(uuid4())
            substituted["run_id"] = substituted["data"]["workload_id"] = foreign_id
            typed = MemoryEvidence.model_validate(foreign["evidence"]["memory"])
            foreign["assessments"]["memory"] = assess_memory(typed)
            assert foreign["assessments"]["memory"]["assessment"] == "consistent"

            band = case["recovery_band_bytes"]
            early_cutoff = tracked[0]["data"]["taken_us"]
            variants = {
                "foreign_workload": (foreign, cutoff),
                "cleanup_overlaps_workload": (evidence, early_cutoff),
                "cleanup_uptime_missing": (evidence, None),
            }
            reports = {
                label: memory_matrix.recovery_summary(record, 1000, cancelled_id, band, marker)
                for label, (record, marker) in variants.items()
            }
            assert {label: item["recovery"] is None for label, item in reports.items()} == {
                label: True for label in variants
            }
            assert all(not result["passed"] for result in reports.values())
            assert all(result["reasons"] for result in reports.values())
        finally:
            if bridge:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())
