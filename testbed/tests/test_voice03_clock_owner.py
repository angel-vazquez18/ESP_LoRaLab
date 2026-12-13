"""Join a native fixed-source worker, the real radio runner and two native clock controls."""

import asyncio
import ctypes as C
import json
from hashlib import sha256
from itertools import product
from time import monotonic_ns
from uuid import uuid4

import pytest
from test_fixed_source_rf_native import Producer
from test_sustained_voice import SourcePair
from test_sustained_voice_exports import unpack
from test_time02_c4_live_recovery import (
    Endpoint,
    Scope,
    TimedPair,
    TimedSerial,
    TrustedPreparation,
    uuid_bytes,
    wire_clock,
)
from test_time02_c4_live_recovery import clock_ports as clock_ports
from test_time02_live_adapter import INSTRUMENT, PROFILE, FixtureSerial
from test_time02_live_adapter import native_library as native_library

from lora_testbed import time02_live_adapter as timing
from lora_testbed.audio import inspect_wav, pcm_wav, save_wav
from lora_testbed.clock_analysis import INTERVAL_US, ClockEvidence
from lora_testbed.clock_rf_evidence import radio_clock_context
from lora_testbed.experiments_v2 import Radio
from lora_testbed.host import Host
from lora_testbed.integration_matrices import MatrixRequest
from lora_testbed.source_protocol_v2 import DEMAND_PROFILE, demand_schema_digest
from lora_testbed.sustained_voice import case_exports, saved_receiver_window


class SourceClockSerial(TimedSerial):
    def __init__(self, pair, role, producer):
        FixtureSerial.__init__(
            self,
            pair.lib,
            role=role,
            fixture_pulses=lambda: None,
            advertise=True,
            device=wire_clock.A if role == "A" else wire_clock.B,
            boot=4294967295,
            radio=pair.lib.native_radio_create(),
            source_worker=producer.port if producer is not None else None,
        )
        self.lock = pair.lock
        self.pair = pair


class SourceClockPair(TimedPair):
    hardware_loop = SourcePair.hardware_loop

    def __init__(self, host, lib, ports):
        super().__init__(host, lib, ports)
        self.producers = {role: Producer(lib) for role in "AB"}
        self.now = wire_clock.BASE
        self.previous_ns = monotonic_ns()

    async def connect(self):
        for role in "AB":
            serial = SourceClockSerial(self, role, self.producers[role])
            self.serials[role] = serial
            node = self.host.physical[role]
            node.opener = lambda _, current=serial: current
            await node.connect("fixture-only-voice-clock-" + role)

    def tick(self):
        host_now = monotonic_ns()
        self.now += min(10_000, (host_now - self.previous_ns) * 4 // 1000)
        self.previous_ns = host_now
        if self.ports["A"].port_flags() & 2:
            if self.next_edge is None:
                self.next_edge = self.now + INTERVAL_US
            while self.next_edge <= self.now:
                for port in self.ports.values():
                    port.set_clock(self.next_edge, True)
                self.next_edge += INTERVAL_US
        else:
            self.next_edge = None
        for port in self.ports.values():
            port.set_clock(self.now, False)
        for serial in self.serials.values():
            serial.core.time = self.now
        for producer in self.producers.values():
            producer.step(self.now)

    def prepare_capture(self, record, previous):
        assert previous is None
        context = radio_clock_context(record)
        identities = {
            role: {
                "device_id": node.identity.device_id,
                "boot_id": node.identity.boot_id,
                "capture_id": str(uuid4()),
            }
            for role, node in self.host.physical.items()
        }
        evidence = ClockEvidence(
            a={"identity": identities["A"], "quantum_us": 1, "edges": []},
            b={"identity": identities["B"], "quantum_us": 1, "edges": []},
            calibration_id=str(uuid4()),
            pulse_interval_tolerance_us=100,
            capture_bounds={
                "evidence_sha256": sha256(INSTRUMENT).hexdigest(),
                "skew_us": 8,
                "drift_ppm": 100,
            },
        )
        prepared = {}
        with self.lock:
            self.tick()
            deadline = self.now + 115_000_000
            for i, (role, node) in enumerate(self.host.physical.items()):
                endpoints = [
                    Endpoint(
                        row["device_id"].encode(),
                        row["boot_id"].encode(),
                        uuid_bytes(row["capture_id"]),
                    )
                    for row in identities.values()
                ]
                scope = Scope(
                    uuid_bytes(node.client_id),
                    uuid_bytes(context.run_id),
                    uuid_bytes(evidence.calibration_id),
                    i,
                    node.health.config_revision,
                    (C.c_ubyte * 32).from_buffer_copy(bytes.fromhex(context.configuration_sha256)),
                    deadline,
                    int(context.session_id, 16),
                    *endpoints,
                )
                port = self.ports[role]
                port.load_scope(C.byref(scope))
                assert self.lib.node_control_prepare_clock(
                    self.serials[role].core.node,
                    port.dispatch_control(),
                    port.dispatch_scope(),
                    self.peer_receipt if role == "A" else None,
                    None,
                )
                prepared[role] = {
                    "connection_id": node.connection_id,
                    "owner_id": node.client_id,
                    "config_revision": node.health.config_revision,
                    "deadline_local_us": deadline,
                    "capture_method": "fixture",
                }
        return timing.Time02LiveCapture(
            self.host.adapter,
            context,
            evidence,
            prepared,
            INSTRUMENT,
            expected_schema_sha256=PROFILE,
        )


class VoicePreparation(TrustedPreparation):
    def check_preparation(self, case, bindings):
        assert case["driver"] == "sustained_voice" and set(bindings) == {"A", "B"}


def assert_stop_wait_source_evidence(host, run, case, radio, report):
    sender, receiver = radio["sender"], radio["receiver"]
    link = radio["plan"]["link"]
    assert link["ack_mode"] == "stop_wait" and link["max_retries"] == 2
    assert all(radio["applied_settings"][role]["link"] == link for role in "AB")

    record = host.observations.get(case["measurements"]["id"])
    source = record["evidence"]["source"]
    demand = record["provenance"]["sender_demand"]
    assert demand["binding"] == radio["physical_bindings"][sender]
    assert demand["run_id"] == radio["id"] and demand["complete"]
    assert demand["profile"] == DEMAND_PROFILE
    assert demand["schema_sha256"] == demand_schema_digest()
    assert demand["error"] is None and demand["pages"][-1]["eof"]
    assert len(source["frames"]) == source["status"]["frames_produced"] == 3000
    assert source["status"]["produced_bytes"] == 24_000
    assert source["status"]["peak_occupancy_bytes"] <= 4800
    assert source["status"]["occupancy_bytes"] == 0
    trace = case["measurements"]["radio_profile"]["source_trace"]
    assert trace["queue_audit"]["assessment"] == "consistent"
    radio_counts = trace["rf_local"]
    assert radio_counts["sender_original_data_packets"] == 160
    assert radio_counts["sender_data_attempts"] >= radio_counts["sender_original_data_packets"]
    assert radio_counts["receiver_ack_attempts"] == radio["summaries"][receiver]["tx_attempts"] > 0
    assert any(
        event["name"] == "ack.result"
        and event["role"] == sender
        and event["data"]["status"] == "received"
        for event in radio["events"]
    )

    consumer = trace["sender_consumer"]
    starvation = consumer["observed_starvation"]
    assert starvation["scope"] == "observed_rf_sender_queue_pulls"
    assert starvation["trace_complete"], starvation
    assert starvation["windows"]["startup"]["confirmed_onsets"] >= 1
    assert starvation["observed_successful_takes"] == source["status"]["taken_messages"]
    assert consumer["underflow"]["availability"] == "unavailable"
    assert consumer["underflow"]["observed_count"] is None
    assert report["receiver_underflow"] is None
    assert report["receiver_queue_occupancy"] is None

    attachments = dict(case_exports(run, case, host, selected=True, include_raw=True))
    index = json.loads(attachments["fixed-source-index.json"])
    assert index["availability"] == "available", index
    assert json.loads(attachments["calibrated-receiver-window.json"]) == report
    exported_consumer = json.loads(attachments["sender-consumer-evidence.json"])
    assert exported_consumer["assessment_document_sha256"] == record["document_sha256"]
    assert exported_consumer["evidence"] == consumer
    radio_attachment = index["radio_archive"]
    raw_radio = attachments[radio_attachment["name"]]
    assert sha256(raw_radio).hexdigest() == radio_attachment["sha256"]
    nested, _ = unpack(raw_radio, "sha256.json")
    assert json.loads(nested["fixed-source-assessment.json"]) == record


@pytest.mark.parametrize(
    ("group", "direction", "repetition", "stop_during_clock_admission"),
    [
        pytest.param("C1", "A_TO_B", 1, False, id="terminal"),
        pytest.param("C1", "A_TO_B", 1, True, id="stop"),
    ]
    + [
        pytest.param("C2", direction, repetition, False, id=f"C2-{direction}-{repetition}")
        for direction, repetition in product(("A_TO_B", "B_TO_A"), (1, 2, 3))
    ],
)
def test_owned_fixed_source_fences_clock_before_radio_teardown(
    tmp_path, native_library, clock_ports, group, direction, repetition, stop_during_clock_admission
):
    async def scenario():
        host = Host(tmp_path)
        sender, receiver = direction.split("_TO_")
        pair = SourceClockPair(host, native_library, clock_ports)
        bridge = None
        try:
            await pair.connect()
            host.procedures.matrices.mount_voice03_clock(VoicePreparation(pair))
            wav = pcm_wav(b"\x00\x08" * 24000, 24000)
            reference = inspect_wav(wav, "source.wav")
            save_wav(tmp_path, reference, wav)
            host.store.save_reference(reference)
            spec = MatrixRequest(
                catalog_id="VOICE-03",
                groups=[group],
                directions=["A_TO_B", "B_TO_A"] if group == "C2" else [direction],
                voice_reference_ids=[reference["id"]],
                repetitions=3 if group == "C2" else 1,
            )
            plan = host.procedures.matrix_preview(spec, host.radio, host.voice)
            assert plan["ready_case_count"] == (6 if group == "C2" else 1)
            [selected] = [
                row
                for row in plan["cases"]
                if row["direction"] == direction and row["repetition"] == repetition
            ]
            assert selected["ready"], selected["blockers"]
            pair.profile = Radio.model_validate(selected["radio"])
            selection = host.procedures.matrix_preview(
                spec, host.radio, host.voice, case_ids=[selected["id"]]
            )
            bridge = asyncio.create_task(pair.bridge())
            started = await host.start_procedure_matrix(
                spec, expected_plan_sha256=selection["sha256"], case_ids=[selected["id"]]
            )
            if stop_during_clock_admission:
                async with asyncio.timeout(12):
                    while "clock.emit" not in pair.serials["A"].history:
                        await asyncio.sleep(0.01)
                await host.procedures.stop(expected_run_id=started["id"])
            async with asyncio.timeout(62):
                await host.procedures.task
            run = host.procedures.get(started["id"])
            [case] = run["cases"]
            voice = host.voice.get(case["voice_run_id"])
            radio = host.radio.get(voice["radio_run_id"])
            for serial in pair.serials.values():
                assert serial.history.index("clock.stop") < serial.history.index("session.close")
            assert radio["clock_fence"]["confirmed"], radio["clock_fence"]
            rows = host.procedures.evidence(run["id"], case_id=case["id"])
            captures = [
                row["document"]["time02_acquisition"]
                for row in rows
                if "time02_acquisition" in row["document"]
            ]
            assert len(captures) == 1
            report = saved_receiver_window(run, case, host)
            if stop_during_clock_admission:
                assert run["status"] == "cancelled"
                assert captures[0]["state"] == "partial"
                assert all("run.start" not in serial.history for serial in pair.serials.values())
                assert radio["clock_fence"]["terminal_observation"] == "unavailable"
                assert report["reason"] == "missing_trusted_receiver_window_receipt"
                return

            assert run["status"] == "completed" and radio["status"] == "completed", radio["error"]
            assert captures[0]["state"] == "verified", captures[0]
            assert radio["clock_fence"]["terminal_observation"] == "retained"
            assert case["group"] == group and case["repetition"] == repetition
            assert (radio["sender"], radio["receiver"]) == (sender, receiver)
            assert radio["plan"]["spec"]["direction"] == direction
            for serial in pair.serials.values():
                assert serial.history.index("clock.lookup") < serial.history.index("run.prepare")
            checkpoint = case["measurements"]["voice03_terminal_checkpoint"]
            assert report["terminal_checkpoint"] == checkpoint
            assert report["receiver_window_receipt_sha256"]
            assert not report["hardware_validated"]
            wire = host.radio.content(radio["id"], "wire").read_bytes()
            prefix = wire[: checkpoint["wire_prefix_bytes"]]
            assert sha256(prefix).hexdigest() == checkpoint["wire_prefix_sha256"]
            assert checkpoint["wire_prefix_bytes"] < len(wire)
            assert b'"name":"session.close"' not in prefix
            assert b'"name":"session.close"' in wire[len(prefix) :]
            timing = checkpoint["receiver_timing"]
            assert len(timing["eventual_deliveries"]) == 20
            assert report["receiver_underflow"] is None
            if group == "C2":
                assert case["measurements"]["receiver_demand"]["state"] == "unavailable"
                assert case["measurements"]["receiver_underflow"] is None
            else:
                assert "receiver_demand" not in case["measurements"]
            if report["availability"] == "available":
                assert report["assessment_eligible"], report["assessment_ineligibility_reason"]
                assert case["assessment"] == ("inconclusive" if group == "C2" else "pass")
                assert report["delivery"]["rate_in_sender_window_bps"] == 3200
                assert report["delivery"]["eventual_verified_messages"] == 20
                assert (
                    report["delivery"]["messages_lower"]
                    == report["delivery"]["messages_upper"]
                    == 19
                )
                assert report["finite_throughput_assessment"]["finding"] == "feasible"
            else:
                # Native refreshes run on their original schedule. A real handoff can
                # exclude the observation even with a complete and independently pinned RF case.
                marker, reason = report["reason"].split(":", 1)
                assert reason == "phase_outside_verified_installed_mapping"
                assert case["assessment"] == "inconclusive"
                assert report["delivery"] is None and not report["assessment_eligible"]
                if marker.startswith("message_"):
                    [tick] = [
                        row["receiver_uptime_us"]
                        for row in timing["eventual_deliveries"]
                        if int(marker.removeprefix("message_")) == row["message_id"]
                    ]
                else:
                    tick = report["window"][marker]
                [raw_companion] = host.procedures.db.execute(
                    "SELECT companion FROM time02_supervised_captures WHERE calibration_id=?",
                    (captures[0]["calibration_id"],),
                ).fetchone()
                installs = json.loads(raw_companion)["installs"]
                # The fixture clocks share ticks. Bounds include the largest recorded
                # mapping uncertainty and both roles' separate readback times.
                assert any(
                    min(prior["before_replacement_uptime_us"].values())
                    - 1
                    - max(m["uncertainty_us"] for m in prior["mappings"].values())
                    <= tick
                    <= max(next_install["post_verification_uptime_us"].values())
                    + 1
                    + max(m["uncertainty_us"] for m in next_install["mappings"].values())
                    for prior, next_install in zip(installs, installs[1:], strict=False)
                )
            if group == "C2":
                assert_stop_wait_source_evidence(host, run, case, radio, report)
            host.radio.save(radio | {"clock_fence": {"confirmed": False}})
            try:
                rejected = saved_receiver_window(run, case, host)
                assert rejected["reason"] == "trusted_receiver_window_custody_unverified"
                assert rejected["delivery"] is None
            finally:
                host.radio.save(radio)
            assert saved_receiver_window(run, case, host) == report
        finally:
            if bridge is not None:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())
