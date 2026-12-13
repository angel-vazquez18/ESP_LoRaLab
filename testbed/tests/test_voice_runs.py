"""Exercise interrupted handoffs through the native VOICE-04 acquisition path."""

import asyncio
import hashlib
import json
from uuid import uuid4

import pytest
from test_artifact_transfers import finished
from test_node_audio_host import AutoAudio
from test_node_control_native import native_library as native_library
from test_time02_c4_live_recovery import TimedPair, TimedSerial, TrustedPreparation, wire_clock
from test_time02_c4_live_recovery import clock_ports as clock_ports
from test_time02_live_adapter import FixtureSerial
from test_voice_workflows import AudioPair

from lora_testbed import time02_live_adapter, voice_matrix, voice_study
from lora_testbed.audio import inspect_wav, pcm_wav, save_wav
from lora_testbed.host import Host


def _selection(host, direction="A_TO_B"):
    references = []
    for number in range(1, 4):
        pcm = number.to_bytes(2, "little") * voice_study.SAMPLES
        wav = pcm_wav(pcm, voice_study.SAMPLES)
        reference = inspect_wav(wav, f"reference-{number}.wav")
        save_wav(host.store.root, reference, wav)
        host.store.save_reference(reference)
        references.append(
            voice_study.StudyReference(
                reference_id=reference["id"],
                wav_sha256=reference["sha256"],
                pcm_sha256=hashlib.sha256(pcm).hexdigest(),
                transcript=f"Phrase {number}",
                microphone_instruction=f"Read phrase {number}",
            )
        )
    study = voice_study.StudySpec(
        study_id="voice-ownership",
        configuration_id="native",
        references=references,
        gain_setting="fixed",
        listening_level="fixed",
        playback_equipment="Native fixture",
        environment="Native fixture",
    )
    plan = voice_study.plan(study)
    case = next(
        row
        for row in plan["cases"]
        if row["source"] == "microphone" and row["direction"] == direction
    )
    return voice_study.CaseSelection(
        study=study, plan_sha256=plan["plan_sha256"], case_id=case["case_id"]
    )


@pytest.mark.parametrize(
    "break_at", ["recovery", "playback_input", "playback_link", "stop", "capture_custody"]
)
def test_voice_handoff_preserves_owned_originals_after_break(
    native_library, tmp_path, monkeypatch, break_at
):
    async def scenario():
        host = Host(tmp_path)
        pair = AudioPair(host, native_library)
        bridge = None
        awaiting_playback = asyncio.Event()
        try:
            await pair.connect()
            selection = _selection(host)
            bridge = asyncio.create_task(pair.bridge())
            if break_at == "recovery":
                original_content = host.radio.content
                alternate = tmp_path / "different-recovery.bin"

                def changed_recovery(identifier, kind):
                    path = original_content(identifier, kind)
                    if kind == "recovered":
                        data = path.read_bytes()
                        alternate.write_bytes(bytes([data[0] ^ 1]) + data[1:])
                        return alternate
                    return path

                monkeypatch.setattr(host.radio, "content", changed_recovery)
            elif break_at == "playback_input":
                original_start = host.audio.start

                async def changed_manifest(role, action, **kwargs):
                    job = await original_start(role, action, **kwargs)
                    if action == "play":
                        job["source_manifest"] = {**job["source_manifest"], "sha256": "0" * 64}
                    return job

                monkeypatch.setattr(host.audio, "start", changed_manifest)
            elif break_at == "playback_link":

                def rejected_link(*_):
                    raise ValueError("Recording the verified playback link failed")

                monkeypatch.setattr(host.audio, "link_playback", rejected_link)
            else:
                original_boundary = host.voice.sample_memory_boundary

                async def hold_playback(record, stage, edge, child_id=None):
                    if (stage, edge) == ("receiver_playback", "before"):
                        awaiting_playback.set()
                        await asyncio.Future()
                    await original_boundary(record, stage, edge, child_id)

                monkeypatch.setattr(host.voice, "sample_memory_boundary", hold_playback)

            started = await host.start_voice_study_case(selection)
            stopped = break_at in ("stop", "capture_custody")
            foreign_artifact = str(uuid4())
            async with asyncio.timeout(24):
                if stopped:
                    await awaiting_playback.wait()
                    if break_at == "capture_custody":
                        running = host.voice.get(started["id"])
                        original_audio_get = host.audio.get
                        capture_id = running["jobs"]["source_audio"]

                        def wrong_capture_connection(identifier):
                            job = original_audio_get(identifier)
                            if identifier == capture_id:
                                monkeypatch.setattr(host.audio, "get", original_audio_get)
                                job["artifact_id"] = foreign_artifact
                                job["physical_binding"]["connection_id"] = "foreign"
                            return job

                        monkeypatch.setattr(host.audio, "get", wrong_capture_connection)
                    record = await host.voice.stop(started["id"])
                else:
                    record = await finished(host.voice, started["id"])

            assert record["cleanup"]["confirmed"] is (break_at != "capture_custody")
            assert not host.busy
            assert record["status"] == ("cancelled" if stopped else "failed")
            assert record["delivery_verified"] is (break_at != "recovery")
            assert not record["playback_completed"]
            assert pair.serials["B"].audio.starts == (1 if break_at == "playback_link" else 0)
            if break_at == "recovery":
                assert "Retained RF bytes" in record["error"]
                assert "decode" not in record["jobs"]
            elif break_at == "playback_input":
                assert "verified manifest" in record["error"]
                assert host.audio.get(record["jobs"]["playback"])["status"] == "cancelled"
            elif break_at == "playback_link":
                playback = host.audio.get(record["jobs"]["playback"])
                assert playback["status"] == "completed"
                original = (host.audio.directory / f"{playback['id']}.ndjson").read_bytes()
                assert hashlib.sha256(original).hexdigest() == playback["evidence_sha256"]
            else:
                assert "playback" not in record["jobs"]
                if break_at == "capture_custody":
                    assert "connection" in record["cleanup"]["nodes"]["children"]
                    decoded = host.audio.get(record["jobs"]["decode"])
                    assert record["owned"]["B"][decoded["artifact_id"]]["retired"]
                    assert all(foreign_artifact not in files for files in record["owned"].values())

            radio = host.radio.get(record["radio_run_id"])
            assert radio["status"] == "completed" and radio["cleanup"]["confirmed"]
            assert radio["physical_bindings"] == record["physical_bindings"]
            assert host.radio.content(radio["id"], "wire").read_bytes()
            capture = host.audio.get(record["jobs"]["source_audio"])
            custody = record["voice_study_timing"]
            receipt = custody["receipt"]
            assert receipt["execution_outcome"] == record["status"]
            assert (
                receipt["capture_start"]["phase"]["local_us"]
                == capture["node_result"]["result"]["started_us"]
            )
            capture_wire = (host.audio.directory / f"{capture['id']}.ndjson").read_bytes()
            assert (
                hashlib.sha256(capture_wire).hexdigest()
                == receipt["capture_start"]["endpoint_receipt"]["wire_sha256"]
            )
            assert receipt["playback_completion"]["phase"] is None
            assert (
                custody["receipt_sha256"]
                == hashlib.sha256(
                    json.dumps(receipt, sort_keys=True, separators=(",", ":")).encode()
                ).hexdigest()
            )
            assert host.voice.inspect(record["id"])["one_way_latency"]["value_us"] is None
            if break_at == "stop":
                assert receipt["protected_rf"]["wire_sha256"] == radio["wire_sha256"]
                original_get = host.radio.get

                def unavailable_radio(identifier):
                    if identifier == radio["id"]:
                        raise ValueError("Original protected child unavailable")
                    return original_get(identifier)

                monkeypatch.setattr(host.radio, "get", unavailable_radio)
                view = host.voice.inspect(record["id"])
                assert view["radio"] is None
                assert view["radio_error"] == "Original protected child unavailable"
                assert voice_matrix.summarize(view)["voice_link"] is None
                [capture_stage] = [row for row in view["stages"] if row["name"] == "capture"]
                assert (
                    capture_stage["timing"]["started_us"]
                    == receipt["capture_start"]["phase"]["local_us"]
                )
                assert view["record"]["voice_study_timing"] == custody
        finally:
            if bridge is not None:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())


class ContinuousVoiceSerial(TimedSerial):
    def __init__(self, pair, role):
        self.audio = AutoAudio()
        FixtureSerial.__init__(
            self,
            pair.lib,
            role=role,
            fixture_pulses=lambda: None,
            advertise=True,
            clock_supplement={"activation_receipt_version": 1},
            device=wire_clock.A if role == "A" else wire_clock.B,
            boot=4294967295,
            radio=pair.lib.native_radio_create(),
            audio=self.audio.port,
        )
        self.lock = pair.lock
        self.pair = pair


class ContinuousVoicePair(TimedPair):
    async def connect(self):
        for role in "AB":
            serial = ContinuousVoiceSerial(self, role)
            self.serials[role] = serial
            node = self.host.physical[role]
            node.opener = lambda _, current=serial: current
            await node.connect("isolated-continuous-voice-" + role)


class VoiceStudyPreparation(TrustedPreparation):
    def check_preparation(self, case, bindings):
        assert case["driver"] == "voice04_microphone"
        assert case["sample_count"] == 24000 and case["message_bytes"] == 1200
        assert set(bindings) == {"A", "B"}


@pytest.mark.parametrize(
    ("direction", "stop_stage"),
    [
        ("A_TO_B", None),
        ("B_TO_A", None),
        ("A_TO_B", "capture"),
        ("A_TO_B", "playback"),
        ("A_TO_B", "slow_capture_stop"),
    ],
)
def test_native_voice_study_session_spans_audio_and_rf(
    native_library, clock_ports, tmp_path, monkeypatch, direction, stop_stage
):
    async def scenario():
        monkeypatch.setattr(
            time02_live_adapter,
            "CAPTURE_METHODS",
            time02_live_adapter.CAPTURE_METHODS | {"fixture"},
        )
        host = Host(tmp_path)
        pair = ContinuousVoicePair(host, native_library, clock_ports)
        bridge = None
        try:
            await pair.connect()
            selection = _selection(host, direction)
            source_role, sink_role = direction.split("_TO_")
            assert host.voice_study_preflight(selection)["clock_acquisition"]["status"] == (
                "unavailable"
            )
            voice_request, binding = voice_study.prepare_case(selection)
            with pytest.raises(ValueError, match="clock preparation changed"):
                await host.voice.start(
                    voice_request, study_binding=binding, _expected_clock_acquisition="ready"
                )
            assert not host.busy and not host.voice.snapshot()["runs"]
            assert all("session.open" not in node.history for node in pair.serials.values())
            host.voice.mount_voice04_clock(VoiceStudyPreparation(pair))
            assert host.voice_study_preflight(selection)["clock_acquisition"]["status"] == "ready"
            if stop_stage:
                serial = pair.serials[sink_role if stop_stage == "playback" else source_role]
                serial.audio.hold = True
            if stop_stage == "slow_capture_stop":
                audio_stop = host.audio.stop

                async def wait_for_clock_stop(identifier):
                    async with asyncio.timeout(4):
                        while not all(
                            "clock.stop" in node.history for node in pair.serials.values()
                        ):
                            assert all(
                                "session.close" not in node.history
                                for node in pair.serials.values()
                            )
                            await asyncio.sleep(0.01)
                    return await audio_stop(identifier)

                monkeypatch.setattr(host.audio, "stop", wait_for_clock_stop)
            bridge = asyncio.create_task(pair.bridge())
            started = await host.start_voice_study_case(selection)
            async with asyncio.timeout(28):
                if stop_stage:
                    while not serial.audio.starts:
                        if not host.voice.busy:
                            pytest.fail(host.voice.get(started["id"])["error"])
                        await asyncio.sleep(0.01)
                    record = await host.voice.stop(started["id"])
                else:
                    record = await finished(host.voice, started["id"])
            assert record["status"] == ("cancelled" if stop_stage else "completed"), record["error"]
            assert record["cleanup"]["confirmed"], record["cleanup"]
            assert not host.busy
            child = host.radio.get(record["radio_run_id"])
            for node in pair.serials.values():
                assert node.history.index("session.open") < node.history.index("clock.install")
                assert node.history.index("clock.stop") < node.history.index("session.close")
            sender, receiver = (pair.serials[role].history for role in (source_role, sink_role))
            assert sender.index("clock.lookup") < sender.index("audio.capture")
            proof = record["voice04_clock"]
            review_request = voice_study.StudyReview(
                study=selection.study,
                plan_sha256=selection.plan_sha256,
                runs=[voice_study.CaseRun(case_id=selection.case_id, run_id=record["id"])],
            )

            def reviewed_row():
                review = voice_study.review(review_request, host.voice)
                return next(row for row in review["cases"] if row["run_id"] == record["id"])

            row = reviewed_row()
            clock_custody = row["continuous_clock_custody"]
            assert clock_custody["status"] == "retained", clock_custody
            assert clock_custody["archive_sha256"] == proof["archive_sha256"]
            assert clock_custody["clock_fence_confirmed"]
            if stop_stage:
                assert clock_custody["state"] == "partial" and not row["one_way_latency"]["valid"]
            if stop_stage in ("capture", "slow_capture_stop"):
                assert "run.prepare" not in sender and "audio.play" not in receiver
                assert proof["state"] == "partial"
                return
            assert sender.index("audio.encode") < sender.index("run.prepare")
            assert receiver.index("run.stop") < receiver.index("audio.play")
            assert receiver.index("audio.play") < receiver.index("clock.stop")
            assert child["voice_reservation"]["voice_run_id"] == record["id"]
            assert child["verification"]["bytes_equal"], child["error"]
            assert proof["protected_radio_retirement"]["run_id"] == child["id"]
            assert proof["protected_radio_retirement"]["session_id"] == child["session_id"]
            assert proof["state"] == ("partial" if stop_stage else "verified"), child["clock_fence"]
            assert host.voice.get(record["id"])["playback_completed"] is (not stop_stage)
            if not stop_stage:
                assert child["clock_fence"]["terminal_observation"] == "retained"
                assert proof["live_observations"]["total"] == 1
                assert not record["hardware_qualified"]
                delay = row["one_way_latency"]
                retirement = proof["protected_radio_retirement"]
                assert clock_custody["retirement_wire_sha256"] == retirement["wire_sha256"]
                if delay["evidence"].get("custody_rejection") == (
                    "observer_projection_no_longer_eligible"
                ):
                    # Terminal pulse replay can change an excluded local marker's
                    # reason. The strict reader must withhold the entire interval.
                    assert proof["live_observations"]["excluded"] == 1
                    assert delay["valid"] is False
                else:
                    assert (
                        delay["evidence"].get("custody", {}).get("protected_radio_retirement")
                        == retirement
                    ), delay
                if not delay["valid"]:
                    assert delay["value_us"] is None
                host.radio.save({**child, "voice_retirement_wire_offset": 0})
                try:
                    changed = reviewed_row()["one_way_latency"]
                    assert not changed["valid"]
                    assert "retirement bytes failed verification" in changed["reason"]
                finally:
                    host.radio.save(child)
        finally:
            if bridge is not None:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())
