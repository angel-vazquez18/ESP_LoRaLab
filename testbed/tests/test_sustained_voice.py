"""Exercise the shared fixed-rate runner against both native node cores."""

import asyncio
import ctypes as C
import hashlib
import io
import json
import zipfile
from copy import deepcopy
from time import monotonic_ns
from uuid import uuid4

import pytest
from test_fixed_source_rf_native import Producer
from test_multi_fragment_radio import Pair
from test_node_control_native import NativeSerial
from test_node_control_native import native_library as native_library
from test_time02_acquisition import fixed_window_capture

from lora_testbed.audio import inspect_wav, pcm_wav, save_wav
from lora_testbed.campaign_plans import digest
from lora_testbed.experiments_v2 import Radio, airtime_us
from lora_testbed.host import Host
from lora_testbed.integration_matrices import MatrixRequest, compile_matrix
from lora_testbed.source_protocol_v2 import DEMAND_COMMAND, demand_schema_digest
from lora_testbed.sustained_voice import (
    _sender_starvation,
    calibrated_receiver_window,
    observed_profile,
    request_for,
)
from lora_testbed.workload_assessment import AssessmentRequest


def test_default_sustained_source_plan_preserves_profiles_and_windows():
    request = MatrixRequest(catalog_id="VOICE-03", voice_reference_ids=[str(uuid4())])
    plan = compile_matrix(request)
    assert plan["full_plan"] and len(plan["cases"]) == 18
    assert {c["link"]["ack_mode"] for c in plan["cases"]} == {"none", "stop_wait"}
    assert {c["radio"]["bandwidth_hz"] for c in plan["cases"]} == {125000, 500000}
    for case in plan["cases"]:
        assert case["message_count"] == 20
        assert case["producer_duration_ms"] == 60000 and case["drain_cap_ms"] == 30000
        assert case["queue_max_bytes"] == 4800


class SourcePair(Pair):
    async def connect(self, sender):
        producer = Producer(self.lib)
        for role, device in (("A", "esp-001122334455"), ("B", "esp-66778899aabb")):
            worker = producer if role == sender else None
            peer = NativeSerial(
                self.lib,
                device=device,
                radio=self.lib.native_radio_create(),
                source_worker=worker.port if worker else None,
            )
            self.attach_clock(peer, worker)
            self.serials[role] = peer
            node = self.host.physical[role]
            node.opener = lambda _, selected=peer: selected
            await node.connect("fixture-source-" + role)

    @staticmethod
    def attach_clock(peer, producer):
        core = peer.core
        core.realtime = False
        last_ns = monotonic_ns()
        tick = core.tick

        def advance():
            nonlocal last_ns
            now_ns = monotonic_ns()
            # Run the native device clock faster with sub-frame steps.
            core.time += min(10000, 4 * (now_ns - last_ns) // 1000)
            last_ns = now_ns
            if producer:
                producer.step(core.time)
            tick()

        core.tick = advance

    def hardware_loop(self, stop):
        """Model configured airtime on the native clock and deliver only to listening peers."""
        generations = {role: 0 for role in "AB"}
        pending = {}
        while not stop.is_set():
            for role, peer in self.serials.items():
                with peer.lock:
                    if peer.closed:
                        continue
                    peer._pump()
                    radio = peer.core.radio
                    generation = self.lib.native_radio_generation(radio)
                    if generation != generations[role]:
                        generations[role] = generation
                        output = C.create_string_buffer(255)
                        size = self.lib.native_radio_sent(radio, output)
                        pending[role] = (
                            peer.core.time + airtime_us(self.profile, size),
                            output.raw[:size],
                        )
            with self.serials["A"].lock, self.serials["B"].lock:
                for role, (at, wire) in tuple(pending.items()):
                    peer = self.serials[role]
                    target = self.serials["B" if role == "A" else "A"]
                    if peer.closed or target.closed or peer.core.time < at:
                        continue
                    pending.pop(role)
                    if self.lib.native_radio_transmitting(peer.core.radio):
                        if self.lib.native_radio_listening(target.core.radio):
                            self.lib.native_radio_inject(target.core.radio, wire, len(wire), 2)
                        self.lib.native_radio_tx_done(peer.core.radio)
            stop.wait(0.001)


@pytest.mark.parametrize("direction", ["A_TO_B", "B_TO_A"])
@pytest.mark.parametrize("group", ["C1", "C2", "C3"])
def test_sustained_voice_matrix_saves_source_trace_and_verified_receiver_archive(
    tmp_path, native_library, group, direction
):
    async def scenario():
        host = Host(tmp_path)
        pair = SourcePair(host, native_library)
        bridge = None
        sender, receiver = direction.split("_TO_")
        try:
            await pair.connect(sender)
            wav = pcm_wav(b"\x00\x08" * 24000, 24000)
            reference = inspect_wav(wav, "source.wav")
            save_wav(tmp_path, reference, wav)
            host.store.save_reference(reference)
            spec = MatrixRequest(
                catalog_id="VOICE-03",
                groups=[group],
                directions=[direction],
                voice_reference_ids=[reference["id"]],
                repetitions=1,
            )
            plan = host.procedures.matrix_preview(spec, host.radio, host.voice)
            assert plan["ready_case_count"] == 1, plan["cases"][0]["blockers"]
            pair.profile = Radio.model_validate(plan["cases"][0]["radio"])
            bridge = asyncio.create_task(pair.bridge())
            started = await host.start_procedure_matrix(spec)
            async with asyncio.timeout(65):
                await host.procedures.task
            saved = host.procedures.get(started["id"])
            [case] = saved["cases"]
            voice = host.voice.get(case["voice_run_id"])
            rf = host.radio.get(voice["radio_run_id"])
            assert saved["status"] == "completed" and case["cleanup_verified"], (
                saved["error"],
                voice["error"],
                rf["error"],
            )
            assert rf["cleanup"]["confirmed"]
            link = case["measurements"]
            assert link["accounting"] == "consistent"
            assert link["delivery"]["assessment"] == "verified"
            assert link["delivery"]["verified_messages"] > 0
            assert link["delivery"]["rate_in_sender_window_bps"] is None
            evidence = host.observations.get(link["id"])
            demand = evidence["provenance"]["sender_demand"]
            assert demand["complete"] and demand["error"] is None, demand
            assert demand["binding"] == rf["physical_bindings"][sender]
            assert demand["run_id"] == rf["id"]
            assert demand["schema_sha256"] == demand_schema_digest()
            assert demand["pages"][-1]["eof"]
            rows = [row for page in demand["pages"] for row in page["rows"]]
            assert len(rows) >= 2 and [row["ordinal"] for row in rows] == list(range(len(rows)))
            assert rows[0]["kind"] == 0 and rows[0]["message_id"] == 0
            assert sum(row["kind"] == 1 for row in rows) == evidence["evidence"]["source"][
                "status"
            ]["taken_messages"]
            assert len(demand["wire"]) == 2 * len(demand["pages"])
            assert all(
                row["record"]["name"] == DEMAND_COMMAND
                and row["record"]["run_id"] == rf["id"]
                for row in demand["wire"]
                if row["direction"] == "host_to_node"
            )
            saved_reference, pcm = host.voice.reference(request_for(case))
            inputs = {
                "source_evidence": evidence,
                "reference": saved_reference,
                "reference_pcm_sha256": hashlib.sha256(pcm).hexdigest(),
            }
            profile = observed_profile(case, voice, rf, **inputs)
            assert profile["matched"], profile
            assert saved["assessment"] == ("inconclusive" if group == "C2" else "pass")
            assert link["radio_profile"] == profile
            if group == "C2":
                assert link["receiver_demand"]["state"] == "unavailable"
                assert link["receiver_underflow"] is None
            assert profile["source_trace"]["queue_audit"]["assessment"] == "consistent"
            source = evidence["evidence"]["source"]
            status = source["status"]
            consumer = profile["source_trace"]["sender_consumer"]
            phases = consumer["sample_counts_by_phase"]
            assert consumer["scope"] == "opportunistic_rf_sender_consumer"
            assert consumer["underflow"]["availability"] == "unavailable"
            assert consumer["underflow"]["observed_count"] is None
            starvation = consumer["observed_starvation"]
            assert starvation["trace_complete"], starvation
            assert starvation["observed_successful_takes"] == status["taken_messages"]
            assert starvation["windows"]["startup"]["confirmed_onsets"] >= 1
            if group == "C1" and sender == "A":
                observation = AssessmentRequest.model_validate(evidence["evidence"]).source
                assert len(demand["pages"]) > 1
                early_eof = deepcopy(demand)
                early_eof["pages"][0]["eof"] = True
                early_eof["wire"][1]["record"]["result"]["eof"] = True
                with pytest.raises(ValueError, match="original attributed reply"):
                    _sender_starvation(early_eof, observation, rf, sender)
                impossible_tick = deepcopy(demand)
                impossible_tick["wire"][1]["record"]["uptime_us"] = status["started_us"]
                with pytest.raises(ValueError, match="original attributed reply"):
                    _sender_starvation(impossible_tick, observation, rf, sender)
            assert consumer["successful_queue_takes"] == status["taken_messages"]
            assert consumer["sender_completed_messages"] == status["sent_messages"]
            assert consumer["sender_failed_messages"] == status["failed_messages"]
            assert consumer["sender_discarded_bytes"] == status["consumer_discarded_bytes"]
            for phase, begin, end in (
                ("startup", 0, 3_000_000),
                ("assessment", 3_000_000, 60_000_000),
                ("drain_and_terminal", 60_000_000, float("inf")),
            ):
                expected = [
                    row
                    for row in source["queue_samples"]
                    if begin <= row["actual_elapsed_us"] < end
                ]
                counts = phases[phase]
                assert counts["samples"] == len(expected)
                assert counts["ready_message_present"] == sum(
                    row["status"]["ready_messages"] > 0 for row in expected
                )
                assert counts["no_ready_message_or_active_payload"] == sum(
                    row["status"]["ready_messages"] == row["status"]["active_bytes"] == 0
                    for row in expected
                )
                assert sum(
                    counts[field]
                    for field in (
                        "ready_message_present",
                        "no_ready_message_with_active_payload",
                        "no_ready_message_or_active_payload",
                    )
                ) == len(expected)
            assert phases["startup"]["no_ready_message_or_active_payload"] > 0
            assert any(counts["samples"] > 0 for counts in phases.values())
            local = profile["source_trace"]["rf_local"]
            assert local["production_end_to_sender_terminal_us"] >= 0
            assert len(local["eventual_deliveries"]) == link["delivery"]["verified_messages"]
            assert bool(local["receiver_ack_attempts"]) == (group == "C2")
            intervals = profile["source_trace"]["intervals"]
            assert len(source["frames"]) == status["frames_produced"] == 3000
            assert status["produced_bytes"] == 24000
            assert status["production_end_us"] - status["started_us"] == 60_000_000
            assert status["admitted_messages"] + status["dropped_messages"] == 20
            assert status["occupancy_bytes"] == 0 and status["peak_occupancy_bytes"] <= 4800
            assert intervals["startup"]["produced_complete_messages"] == 1
            assert intervals["production"]["produced_complete_messages"] == 19
            assert intervals["drain"]["terminal"] and intervals["drain"]["remaining_bytes"] == 0
            finding = profile["source_trace"]["capacity"]["finding"]
            if group == "C3":
                assert finding == "unsustainable" and status["dropped_messages"] > 0
            else:
                assert finding == "no_overload_observed" and status["dropped_messages"] == 0

            archive = host.radio.content(rf["id"], "recovered").read_bytes()
            assert hashlib.sha256(archive).hexdigest() == source["delivery"]["archive_sha256"]
            assert len(archive) == 24000 and not saved["hardware_validated"]
            with zipfile.ZipFile(io.BytesIO(host.radio.export(rf["id"]))) as bundle:
                exported = bundle.read("fixed-source-assessment.json")
                manifest = json.loads(bundle.read("sha256.json"))
                assert json.loads(exported)["evidence_sha256"] == link["sha256"]
                assert (
                    hashlib.sha256(exported).hexdigest() == manifest["fixed-source-assessment.json"]
                )
            if group == "C1":
                # The captured Native RF and source archives are genuine software evidence.
                # Calibration pulses and their instrument bounds are synthetic fixture inputs.
                calibration = fixed_window_capture(
                    rf, offset_a=0, offset_b=0, step_b=100_000, count=1100
                )
                pinned = hashlib.sha256(calibration).hexdigest()
                window = calibrated_receiver_window(
                    saved, case, host, calibration, expected_archive_sha256=pinned
                )
                assert window["availability"] == "available", window
                assert (
                    window["window"]["assessment_end_us"] - window["window"]["assessment_start_us"]
                    == 57_000_000
                )
                assert len(window["arrivals"]) == link["delivery"]["verified_messages"]
                assert (
                    window["hardware_validated"] is False and window["receiver_underflow"] is None
                )
                assert window["wire_association"]["wire_sha256"] == rf["wire_sha256"]
                assert window["delivery"]["messages_lower"] <= window["delivery"]["messages_upper"]
                assert window["delivery"]["eventual_verified_messages"] == 20
                with zipfile.ZipFile(io.BytesIO(host.radio.export(rf["id"]))) as bundle:
                    assert json.loads(bundle.read("sha256.json")) == manifest
                assert host.procedures.get(saved["id"]) == saved
                wrong = calibrated_receiver_window(
                    saved,
                    case,
                    host,
                    calibration,
                    expected_archive_sha256="0" * 64,
                )
                assert (
                    wrong["delivery"] is None
                    and wrong["reason"] == "invalid_or_unpinned_saved_acquisition"
                )
                if sender == "A":
                    for kind in ("source", "recovered", "wire"):
                        path = host.radio.content(rf["id"], kind)
                        original = path.read_bytes()
                        try:
                            path.write_bytes(original + b"x")
                            result = calibrated_receiver_window(
                                saved, case, host, calibration, expected_archive_sha256=pinned
                            )
                            assert result["availability"] == "unavailable"
                            assert result["delivery"] is None
                        finally:
                            path.write_bytes(original)
            if group == "C1" and sender == "A":
                assert_saved_profile_excludes_unbound_children(case, voice, rf, inputs, receiver)
                reverse = host.procedures.matrix_preview(
                    spec.model_copy(update={"directions": ["B_TO_A"]}), host.radio, host.voice
                )
                assert (
                    "Node B lacks the independent fixed-rate source worker"
                    in reverse["cases"][0]["blockers"]
                )
        finally:
            if bridge:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())


def assert_saved_profile_excludes_unbound_children(case, voice, rf, inputs, receiver):
    altered = deepcopy(voice)
    altered["physical_bindings"][receiver]["connection_id"] = str(uuid4())
    assert "owned_roles" in observed_profile(case, altered, rf, **inputs)["unavailable"]

    altered = deepcopy(voice)
    altered["reference"]["sha256"] = "0" * 64
    assert "staged_reference" in observed_profile(case, altered, rf, **inputs)["unavailable"]

    altered_rf = deepcopy(rf)
    altered_rf["cleanup"]["details"][receiver]["confirmed"] = False
    assert (
        "completed_children" in observed_profile(case, voice, altered_rf, **inputs)["unavailable"]
    )

    evidence = deepcopy(inputs["source_evidence"])
    evidence["provenance"]["delivery"]["binding"]["boot_id"] = "different-boot"
    evidence["document_sha256"] = digest(
        {key: value for key, value in evidence.items() if key != "document_sha256"}
    )
    altered_inputs = {**inputs, "source_evidence": evidence}
    assert (
        "saved_source_and_receiver_archive"
        in observed_profile(case, voice, rf, **altered_inputs)["unavailable"]
    )
    assert "saved_source_and_receiver_archive" in observed_profile(case, voice, rf)["unavailable"]
