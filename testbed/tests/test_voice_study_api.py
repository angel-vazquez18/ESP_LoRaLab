"""Exercise the dashboard study API and shared voice runner using isolated native nodes."""

import asyncio
import hashlib
import json
import sqlite3
from copy import deepcopy
from time import monotonic_ns
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from test_node_control_native import native_library as native_library
from test_voice_workflows import AudioPair

from lora_testbed import time02_supervisor
from lora_testbed.app import create_app
from lora_testbed.audio import inspect_wav, pcm_wav, save_wav


def test_voice04_reviewed_preparation_mount_is_local_to_app(tmp_path):
    class Preparation:
        def check_preparation(self, case, bindings):
            pytest.fail("Opening the app cannot start or prepare a physical case")

        def prepare(self, case, record, *, read_observer, work):
            pytest.fail("Opening the app cannot attach a clock owner")

    async def verify():
        preparation = Preparation()
        app = create_app(tmp_path, voice04_clock_provider=preparation)
        async with app.router.lifespan_context(app):
            assert app.state.host.voice._voice04_clock_provider is preparation
            assert not app.state.host.voice.busy
            assert not any(node.connected for node in app.state.host.physical.values())

    asyncio.run(verify())


def _store_joined_clock_fixture(host, child, voice, active_tick, *, expect_valid):
    """Seal fixtures against actual native voice bytes and controller markers."""
    from lora_testbed import clock_analysis as clock
    from lora_testbed.clock_rf_evidence import radio_clock_context
    from lora_testbed.live_clock import LiveClockCollector, VoiceObservation
    from lora_testbed.time02_acquisition import _canonical, seal_acquisition
    from lora_testbed.time02_verified_archive import (
        VerifiedArchiveCustody,
        VerifiedInstall,
        observer_link,
        open_verified_archive,
        project_verified,
        seal_verified_companion,
    )

    def sha(raw):
        return hashlib.sha256(raw).hexdigest()

    bindings = voice["physical_bindings"]
    assert child["physical_bindings"] == bindings
    context = radio_clock_context(child)
    observer_id = voice["id"]
    instruments = b"Controlled software fixture with paired pulses and an exact B-clock offset"
    first_update = 3_200_000
    offset = {"A": 0, "B": 5_000}
    active = {role: active_tick + offset[role] for role in "AB"}
    capture_size = clock.EXPECTED_PULSES + (active_tick - first_update) // clock.INTERVAL_US
    raw_capture = clock.ClockEvidence.model_validate(
        {
            "calibration_id": str(uuid4()),
            "pulse_interval_tolerance_us": 5,
            "capture_bounds": {
                "evidence_sha256": sha(instruments),
                "skew_us": 8,
                "drift_ppm": 0,
            },
            **{
                role.lower(): {
                    "identity": {
                        "device_id": binding["device_id"],
                        "boot_id": binding["boot_id"],
                        "capture_id": str(uuid4()),
                    },
                    "quantum_us": 100,
                    "edges": [],
                }
                for role, binding in bindings.items()
            },
        }
    )
    capture_ids = {role: getattr(raw_capture, role.lower()).identity for role in "AB"}
    collector = LiveClockCollector(context, raw_capture)
    # Both pulse streams are fixture inputs independent of the recorded voice markers.
    for index in range(capture_size):
        edge = first_update + (index - clock.EXPECTED_PULSES + 1) * clock.INTERVAL_US
        for role in "AB":
            collector.add_edge(
                context,
                role,
                capture_ids[role],
                {
                    "index": index,
                    "local_us": edge + offset[role],
                },
            )
    preparations = {
        role: {
            "connection_id": bindings[role]["connection_id"],
            "config_revision": child["applied_settings"][role]["config_revision"],
            "deadline_local_us": active[role] + clock.MAX_AGE_US,
            "capture_method": "fixture",
        }
        for role in "AB"
    }

    def coefficient(whole):
        return {"whole": whole, "fraction": 0, "denominator": 1}

    # A fixture install has a separate verification barrier and replacement fence.
    # The declared map is the known pulse geometry. Production seal/open refits it.
    installs = {}
    uncertainty = 208  # Two 100 us fixture clocks and the declared 8 us skew.
    for index, pulse_index in enumerate(range(clock.EXPECTED_PULSES - 1, capture_size)):
        update = first_update + index * clock.INTERVAL_US
        installs[pulse_index] = {
            "pulse_index": pulse_index,
            "mappings": {
                role: {
                    "reference_device_id": bindings["A"]["device_id"],
                    "reference_boot_id": bindings["A"]["boot_id"],
                    "scale": coefficient(1),
                    "offset_us": coefficient(-offset[role]),
                    "uncertainty_us": uncertainty,
                    "pulse_index": pulse_index,
                    "update_local_us": update + offset[role],
                    "valid_until_us": update + offset[role] + clock.MAX_AGE_US,
                    "bounds_evidence_sha256": sha(instruments),
                }
                for role in "AB"
            },
            "verified_uptime_us": {role: update + offset[role] + 1 for role in "AB"},
            "post_verification_uptime_us": {role: update + offset[role] + 2 for role in "AB"},
            "before_replacement_uptime_us": (
                {role: update + offset[role] + clock.INTERVAL_US for role in "AB"}
                if pulse_index < capture_size - 1
                else None
            ),
        }
    installs = {i: VerifiedInstall.model_validate(install) for i, install in installs.items()}
    markers = {}
    for role, phase, job_key, tick, pcm in (
        ("A", "capture_start", "source_audio", "started_us", "source"),
        ("B", "playback_completion", "playback", "finished_us", "decoded"),
    ):
        job = host.audio.get(voice["jobs"][job_key])
        assert job["role"] == role
        wire = (host.audio.directory / f"{job['id']}.ndjson").read_bytes()
        assert sha(wire) == job["evidence_sha256"]
        [original_event] = [
            row["record"]
            for line in wire.splitlines()
            if (row := json.loads(line))["direction"] == "node_event"
            and row["record"]["name"] == "operation.result"
            and row["record"]["data"]["operation_id"] == job["operation_id"]
        ]
        assert (
            original_event["node_role"],
            original_event["device_id"],
            original_event["boot_id"],
        ) == (role, bindings[role]["device_id"], bindings[role]["boot_id"])
        original = original_event["data"]
        assert original == job["node_result"]
        markers[phase] = {
            "clock": capture_ids[role].model_dump(),
            "operation_id": original["operation_id"],
            "artifact_sha256": sha(host.voice.content(observer_id, pcm)),
            "local_us": original["result"][tick],
        }
    workload = voice["voice_study"]
    observation = VoiceObservation(
        sender_role="A",
        clip_id=sha(
            _canonical(
                {
                    "voice_run_id": observer_id,
                    "case_id": workload["case_id"],
                    "plan_sha256": workload["plan_sha256"],
                }
            )
        ),
        **markers,
    )
    value = (
        markers["playback_completion"]["local_us"]
        - offset["B"]
        - markers["capture_start"]["local_us"]
    )
    if expect_valid:
        assert 0 < value < clock.INTERVAL_US
    else:
        assert value >= 3_000_000
    row = project_verified(collector, context, installs, active, observation)
    assert row["valid"] is expect_valid, row
    if not expect_valid:
        assert row["reason"] == "discontinuous_verified_mapping_coverage"
    raw = seal_acquisition(collector, bindings, instruments)
    link = observer_link("voice", context, observation, 0, row)
    companion = seal_verified_companion(
        raw,
        collector,
        bindings,
        supplement_sha256=sha(b"isolated timing supplement fixture"),
        active_uptime=active,
        active_observations={
            role: {
                "clock_reply_uptime_us": tick,
                "clock_reply_recorded": capture_size,
                "health_uptime_us": tick,
            }
            for role, tick in active.items()
        },
        preparations=preparations,
        fences={
            role: {
                "stop_reply_uptime_us": tick + 1,
                "stop_report": {
                    "state": "stopped",
                    "capture_state": "stopped",
                    "cleanup_pending": False,
                    "input_bound": False,
                    "source_bound": False,
                    "recorded": capture_size,
                    "unread": 0,
                    "rejected_edge": None,
                },
                "drain": [],
            }
            for role, tick in active.items()
        },
        installs=list(installs.values()),
        observers={observer_id: link},
    )
    custody = VerifiedArchiveCustody(
        acquisition_sha256=sha(raw),
        companion_sha256=sha(companion),
        observers={observer_id: link.receipt},
    )
    reader = open_verified_archive(raw, companion, custody=custody)
    assert reader.project_voice(observer_id, observation) == row
    (host.store.root / "joined-clock-acquisition.json").write_bytes(raw)
    (host.store.root / "joined-clock-companion.json").write_bytes(companion)
    src = time02_supervisor.SourceObservation(
        child_id=child["id"],
        observer_id=observer_id,
        kind="voice",
        context=context,
        bindings=bindings,
        observation=observation,
    )
    db = host.store.db
    time02_supervisor._schema(db)
    # Populate the private supervisor tables as a fixture owner. No request supplies custody.
    with db:
        db.execute(
            "INSERT INTO time02_supervised_captures (calibration_id, procedure_id, case_id, "
            "review, wiring, peer, state, raw, companion, raw_sha256, companion_sha256) "
            "VALUES (?, ?, ?, ?, ?, ?, 'verified', ?, ?, ?, ?)",
            (
                raw_capture.calibration_id,
                str(uuid4()),
                workload["case_id"],
                b"isolated fixture review",
                b"isolated fixture wiring",
                b"isolated fixture peer",
                raw,
                companion,
                custody.acquisition_sha256,
                custody.companion_sha256,
            ),
        )
        db.execute(
            "INSERT INTO time02_supervised_observers VALUES (?, ?, ?, ?, ?)",
            (
                raw_capture.calibration_id,
                child["id"],
                observer_id,
                _canonical(src.model_dump()),
                _canonical(link.receipt.model_dump()),
            ),
        )
    return {
        "calibration_id": raw_capture.calibration_id,
        "archive_sha256": custody.acquisition_sha256,
        "companion_sha256": custody.companion_sha256,
        "capture_sha256": collector.snapshot()["canonical_capture_sha256"],
        "instrument_evidence_sha256": sha(instruments),
        "markers": observation.model_dump(),
        "value_us": value,
        "uncertainty_us": uncertainty,
    }


@pytest.mark.parametrize(
    ("source", "direction", "joined_clock", "stop_after_capture"),
    [
        pytest.param("reference", "A_TO_B", None, False, id="A_TO_B-reference"),
        pytest.param("microphone", "A_TO_B", None, False, id="A_TO_B-microphone"),
        pytest.param("reference", "B_TO_A", None, False, id="B_TO_A-reference"),
        pytest.param("microphone", "B_TO_A", None, False, id="B_TO_A-microphone"),
        pytest.param("microphone", "A_TO_B", "short", False, id="joined-clock-short"),
        pytest.param("microphone", "A_TO_B", "long", False, id="joined-clock-long"),
        pytest.param("microphone", "A_TO_B", None, True, id="stop-after-capture"),
    ],
)
def test_voice_study_routes_bind_run_and_export_exact_report(
    tmp_path, native_library, source, direction, joined_clock, stop_after_capture, monkeypatch
):
    async def scenario():
        app = create_app(tmp_path)
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1") as ui,
        ):
            host = app.state.host
            endpoint = "/api/voice/studies"
            for role_order in ("A_TO_B", "B_TO_A"):
                formal = await ui.get(f"/api/procedures/voice-02/microphone/{role_order}")
                assert formal.status_code == 200
                voice_request = formal.json()
                assert voice_request["direction"] == role_order
                assert voice_request["source"] == "microphone"
                assert voice_request["sample_count"] == 24000
                assert voice_request["reference_id"] is None
                assert voice_request["security"] == "aes128_gcm"
                assert voice_request["radio"]["tx_power_dbm"] == 14
                assert voice_request["timeout_ms"] == 120000
                assert voice_request["include_comparisons"]
            references = []
            for index in range(1, 4):
                wav = pcm_wav(index.to_bytes(2, "little") * 24000, 24000)
                reference = inspect_wav(wav, f"fixture-{index}.wav")
                save_wav(tmp_path, reference, wav)
                host.store.save_reference(reference)
                result = await ui.get(f"{endpoint}/references/{reference['id']}")
                assert result.status_code == 200
                references.append(
                    result.json()
                    | {
                        "transcript": f"Phrase {index}",
                        "microphone_instruction": f"Read phrase {index}",
                    }
                )
            request = {
                "study_id": "voice-api-fixture",
                "configuration_id": "fixed",
                "references": references,
                "gain_setting": "fixed",
                "listening_level": "fixed",
                "playback_equipment": "software fixture",
                "environment": "software fixture",
            }
            if joined_clock:
                request["link"] = {"guard_us": 0 if joined_clock == "short" else 500_000}
            plan_response = await ui.post(f"{endpoint}/plan", json=request)
            assert plan_response.status_code == 200
            plan = plan_response.json()
            assert plan["case_count"] == 36
            case = next(
                row
                for row in plan["cases"]
                if row["direction"] == direction and row["source"] == source
            )
            selection = {
                "study": request,
                "plan_sha256": plan["plan_sha256"],
                "case_id": case["case_id"],
            }
            blocked = await ui.post(f"{endpoint}/case/preflight", json=selection)
            assert not blocked.json()["ready"]
            pair = AudioPair(host, native_library)
            await pair.connect()
            if joined_clock:
                origin = monotonic_ns()
                # A single fit covers the slowed-clock routing fixture. The long
                # fixture advances at normal rate and spans verified replacements.
                divider = 80_000 if joined_clock == "short" else 1_000
                for role, serial in pair.serials.items():
                    offset = 0 if role == "A" else 5_000
                    with serial.lock:
                        serial.core.now = lambda offset=offset: (
                            3_202_037 + offset + (monotonic_ns() - origin) // (100 * divider) * 100
                        )
            capture_completed = asyncio.Event()
            if stop_after_capture:
                sample_boundary = host.voice.sample_memory_boundary

                async def pause_at_capture(record, stage, edge, child_id=None):
                    if (stage, edge) == ("capture", "after"):
                        capture_completed.set()
                        await asyncio.Future()
                    await sample_boundary(record, stage, edge, child_id)

                monkeypatch.setattr(host.voice, "sample_memory_boundary", pause_at_capture)
            bridge = asyncio.create_task(pair.bridge())
            try:
                stale = await ui.post(
                    f"{endpoint}/case/start", json=selection | {"plan_sha256": "0" * 64}
                )
                assert stale.status_code == 400 and not host.voice.busy
                ready = await ui.post(f"{endpoint}/case/preflight", json=selection)
                assert ready.json()["ready"], ready.json()
                started = await ui.post(f"{endpoint}/case/start", json=selection)
                assert started.status_code == 202, started.json()
                run_id = started.json()["id"]
                async with asyncio.timeout(25):
                    if stop_after_capture:
                        await capture_completed.wait()
                        stopped = await ui.post(f"/api/voice/runs/{run_id}/stop")
                        assert (
                            stopped.status_code == 200 and stopped.json()["status"] == "cancelled"
                        )
                    else:
                        await host.voice.task
            finally:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            observed = (await ui.get(f"/api/voice/runs/{run_id}")).json()
            if not stop_after_capture:
                assert observed["delivery_verified"] and observed["playback_completed"], observed[
                    "error"
                ]
            if joined_clock:
                joined_active = pair.serials["A"].core.now()
            assert observed["voice_study"]["case_id"] == case["case_id"]
            assert observed["voice_study"]["plan_sha256"] == plan["plan_sha256"]
            body = {
                "study": request,
                "plan_sha256": plan["plan_sha256"],
                "runs": [{"case_id": case["case_id"], "run_id": run_id}],
            }
            original_receipt = observed.get("voice_study_timing")
            if source == "microphone":
                receipt = original_receipt["receipt"]
                assert (
                    original_receipt["receipt_sha256"]
                    == hashlib.sha256(
                        json.dumps(receipt, sort_keys=True, separators=(",", ":")).encode()
                    ).hexdigest()
                )
                assert receipt["voice_run_id"] == run_id
                assert receipt["case_id"] == case["case_id"]
                assert receipt["plan_sha256"] == plan["plan_sha256"]
                assert receipt["physical_bindings"] == observed["physical_bindings"]
                assert receipt["clock_domain"] == "node_boot_uptime_us"
                assert receipt["radio_run_id"] == observed["radio_run_id"]
                assert receipt["capture_start"]["job_id"] == observed["jobs"]["source_audio"]
                assert receipt["cleanup_confirmed"] is True
            else:
                assert original_receipt is None
            if stop_after_capture:
                review = await ui.post(f"{endpoint}/review", json=body)
                archive = await ui.post(f"{endpoint}/review/export", json=body)
                assert review.status_code == archive.status_code == 200
                assert review.json() == archive.json()
                assert (
                    archive.headers["x-content-sha256"]
                    == hashlib.sha256(archive.content).hexdigest()
                )
                selected = next(row for row in review.json()["cases"] if row["run_id"] == run_id)
                assert selected["status"] == "excluded"
                assert selected["timing_custody"] == {
                    **original_receipt,
                    "status": "retained",
                    "reason": None,
                }
                assert receipt["execution_outcome"] == "cancelled"
                capture = host.audio.get(observed["jobs"]["source_audio"])
                assert (
                    receipt["capture_start"]["phase"]["local_us"]
                    == (capture["node_result"]["result"]["started_us"])
                )
                assert (
                    receipt["capture_start"]["phase"]["artifact_sha256"]
                    == (capture["clip"]["pcm_sha256"])
                )
                assert (
                    receipt["capture_start"]["endpoint_receipt"]["wire_sha256"]
                    == (capture["evidence_sha256"])
                )
                assert receipt["playback_completion"]["phase"] is None
                assert receipt["playback_completion"]["reason"]
                assert receipt["protected_rf"] is None and observed["radio_run_id"] is None
                latency = selected["one_way_latency"]
                assert (
                    not latency["valid"]
                    and latency["value_us"] is latency["uncertainty_us"] is None
                )
                return
            annotation = await ui.post(
                f"/api/voice/runs/{run_id}/listening",
                json={"heard": "heard", "notes": "Isolated software fixture annotation"},
            )
            assert annotation.status_code == 200, annotation.text
            assert host.voice.get(run_id).get("voice_study_timing") == original_receipt
            discovered = await ui.post(f"{endpoint}/review", json=body)
            assert discovered.status_code == 200, discovered.text
            body["ratings"] = [
                {
                    "listener_id": "isolated-fixture-listener",
                    "clip_code": clip["code"],
                    "audio_sha256": clip["sha256"],
                    "score": 4,
                }
                for clip in discovered.json()["listening_review"]["presentation_order"]
            ]
            assert len(body["ratings"]) == 2
            review = await ui.post(f"{endpoint}/review", json=body)
            assert review.status_code == 200, review.text
            archive = await ui.post(f"{endpoint}/review/export", json=body)
            assert archive.status_code == 200 and archive.json() == review.json()
            assert (
                archive.headers["x-content-sha256"] == hashlib.sha256(archive.content).hexdigest()
            )
            assert not archive.json()["hardware_qualified"]
            selected = next(row for row in archive.json()["cases"] if row["run_id"] == run_id)
            assert selected["status"] == "reviewed" and not selected["reasons"]
            transfer = selected["radio_transfer"]
            assert selected["acquisition_profile_verified"] and transfer["status"] == "verified"
            assert transfer["radio_run_id"] == observed["radio_run_id"]
            encoded = await ui.get(f"/api/voice/runs/{run_id}/artifacts/encoded")
            assert (
                transfer["source_and_recovered_sha256"]
                == hashlib.sha256(encoded.content).hexdigest()
            )
            assert transfer["counts"]["useful_bytes"] == 1200
            assert transfer["host_transaction_ns"] > 0
            rx = observed["receiver"]
            child = host.radio.get(transfer["radio_run_id"])
            reassembly = transfer["receiver_reassembly"]
            assert reassembly["assessment"] == "verified", reassembly["reason"]
            assert reassembly["verified_sha256"] == transfer["source_and_recovered_sha256"]
            assert (
                reassembly["context"]["encoded_artifact_id"]
                == child["plan"]["spec"]["source_artifact_id"]
            )
            assert reassembly["context"]["child_id"] == transfer["radio_run_id"]
            assert reassembly["context"]["session_id"] == transfer["session_id"]
            node = reassembly["context"]["nodes"][rx]
            assert all(
                node[key] == observed["physical_bindings"][rx][key]
                for key in ("device_id", "boot_id", "connection_id")
            )
            expected_receipts = [
                row for row in child["events"] if row["role"] == rx and row["name"] == "rx.accepted"
            ]
            [delivered] = [
                row
                for row in child["events"]
                if row["role"] == rx and row["name"] == "message.result"
            ]
            assert [row["payload_bytes"] for row in reassembly["accepted_fragments"]] == [
                160
            ] * 7 + [80]
            phase = reassembly["phase"]
            assert phase["clock_domain"] == "receiver_boot_uptime_us"
            assert phase["start_event_seq"] == expected_receipts[0]["event_seq"]
            assert phase["end_event_seq"] == delivered["event_seq"]
            assert phase["start_us"] == expected_receipts[0]["data"]["accepted_us"]
            assert phase["end_us"] == delivered["data"]["complete_us"]
            [distribution] = [
                row
                for row in archive.json()["listening_review"]["stage_distributions"]
                if row["stage"] == "receiver_reassembly"
            ]
            assert (distribution["role"], distribution["n"], distribution["median_us"]) == (
                rx,
                1,
                reassembly["reassembly_duration_us"],
            )
            assert reassembly["reassembly_duration_us"] == phase["end_us"] - phase["start_us"]
            assert not reassembly["hardware_qualified"]

            timing = selected["host_timing"]
            clock = timing["voice_transaction"]
            handoff = timing["encoded_radio_handoff"]
            assert clock["voice_run_id"] == run_id and clock["reason"] is None
            assert clock["elapsed_ns"] == clock["end_ns"] - clock["start_ns"]
            assert clock["elapsed_ns"] >= transfer["host_transaction_ns"] > 0
            assert handoff["reason"] is None and handoff["radio_run_id"] == observed["radio_run_id"]
            assert handoff["codec_job_id"] == observed["jobs"]["codec"]
            assert handoff["encoded_sha256"] == transfer["source_and_recovered_sha256"]
            assert handoff["elapsed_ns"] == handoff["reserved_ns"] - handoff["ready_ns"]
            assert (
                clock["start_ns"]
                <= handoff["ready_ns"]
                <= handoff["reserved_ns"]
                <= clock["end_ns"]
            )
            assert not archive.json()["one_way_latency"]["valid"]
            latency = selected["one_way_latency"]
            assert not latency["valid"]
            assert latency["value_us"] is latency["uncertainty_us"] is None
            [rated_run] = archive.json()["listening_review"]["runs"]
            assert rated_run["one_way_latency"] == latency
            assert archive.json()["one_way_latency"]["valid_case_count"] == 0
            if source == "reference":
                assert "no microphone capture" in latency["reason"]
                assert latency["evidence"] is None
                assert "timing_custody" not in selected
            else:
                assert selected["timing_custody"] == {
                    **original_receipt,
                    "status": "retained",
                    "reason": None,
                }
                assert "TIME-02 observation" in latency["reason"]
                evidence = latency["evidence"]
                assert evidence["case_id"] == case["case_id"]
                assert evidence["plan_sha256"] == plan["plan_sha256"]
                assert evidence["custody_rejection"] == "missing_verified_time02_child_custody"
                expected_clip = {
                    "voice_run_id": run_id,
                    "case_id": case["case_id"],
                    "plan_sha256": plan["plan_sha256"],
                }
                assert (
                    evidence["markers"]["clip_id"]
                    == hashlib.sha256(
                        json.dumps(expected_clip, sort_keys=True, separators=(",", ":")).encode()
                    ).hexdigest()
                )
                assert evidence["radio_run_id"] == child["id"]
                assert evidence["context"]["session_id"] == child["session_id"]
                assert evidence["bindings"] == observed["physical_bindings"]
                assert evidence["encoded_sha256"] == transfer["source_and_recovered_sha256"]
                assert receipt["execution_outcome"] == "completed"
                assert receipt["protected_rf"] == {
                    **{
                        key: transfer[key]
                        for key in (
                            "radio_run_id",
                            "session_id",
                            "wire_sha256",
                            "source_and_recovered_sha256",
                        )
                    },
                    "context": evidence["context"],
                }
                for job_key, marker, tick, pcm in (
                    ("source_audio", "capture_start", "started_us", "source"),
                    ("playback", "playback_completion", "finished_us", "decoded"),
                ):
                    audio = host.audio.get(observed["jobs"][job_key])
                    node = observed["physical_bindings"][audio["role"]]
                    phase_marker = evidence["markers"][marker]
                    receipt = evidence["endpoint_receipts"][marker]
                    assert phase_marker["clock"] == {
                        "device_id": node["device_id"],
                        "boot_id": node["boot_id"],
                        "capture_id": None,
                    }
                    assert phase_marker["operation_id"] == audio["operation_id"]
                    assert phase_marker["local_us"] == audio["node_result"]["result"][tick]
                    assert (
                        phase_marker["artifact_sha256"]
                        == hashlib.sha256(host.voice.content(run_id, pcm)).hexdigest()
                    )
                    assert receipt["wire_sha256"] == audio["evidence_sha256"]
                    assert original_receipt["receipt"][marker] == {
                        "job_id": audio["id"],
                        "phase": phase_marker,
                        "endpoint_receipt": receipt,
                        "reason": None,
                    }
                for failure in (sqlite3.DatabaseError, OSError):

                    def unreadable_custody(db, failure=failure, **keys):
                        assert db is host.store.db
                        assert keys["child_id"] == child["id"] and keys["observer_id"] == run_id
                        raise failure("private fixture detail")

                    with monkeypatch.context() as patch:
                        patch.setattr(
                            time02_supervisor, "project_stored_observation", unreadable_custody
                        )
                        retained_review = await ui.post(f"{endpoint}/review", json=body)
                        retained_export = await ui.post(f"{endpoint}/review/export", json=body)
                    assert retained_review.status_code == retained_export.status_code == 200
                    assert retained_export.json() == retained_review.json()
                    assert (
                        retained_export.headers["x-content-sha256"]
                        == hashlib.sha256(retained_export.content).hexdigest()
                    )
                    report = retained_export.json()
                    retained = next(row for row in report["cases"] if row["run_id"] == run_id)
                    lost = retained["one_way_latency"]
                    assert not lost["valid"] and lost["value_us"] is lost["uncertainty_us"] is None
                    assert "could not be read" in lost["reason"]
                    assert lost["evidence"] == {
                        **evidence,
                        "custody_rejection": "time02_custody_read_failed",
                    }
                    assert retained == {**selected, "one_way_latency": lost}
                    [saved_run] = report["listening_review"]["runs"]
                    assert saved_run == {**rated_run, "one_way_latency": lost}
                    assert report["one_way_latency"]["valid_case_count"] == 0
                    assert "private fixture detail" not in retained_export.text
                if joined_clock:
                    positive = joined_clock == "short"
                    fixture = _store_joined_clock_fixture(
                        host, child, observed, joined_active, expect_valid=positive
                    )
                    rebound_review = await ui.post(f"{endpoint}/review", json=body)
                    rebound_export = await ui.post(f"{endpoint}/review/export", json=body)
                    assert rebound_review.status_code == rebound_export.status_code == 200
                    assert rebound_review.json() == rebound_export.json()
                    assert (
                        rebound_export.headers["x-content-sha256"]
                        == hashlib.sha256(rebound_export.content).hexdigest()
                    )
                    report = rebound_export.json()
                    [rated] = report["listening_review"]["runs"]
                    bound_case = next(row for row in report["cases"] if row["run_id"] == run_id)
                    projected = bound_case["one_way_latency"]
                    assert rated == {**rated_run, "one_way_latency": projected}
                    assert bound_case == {**selected, "one_way_latency": projected}
                    assert projected["valid"] is positive and report["hardware_qualified"] is False
                    assert report["one_way_latency"]["valid_case_count"] == int(positive)
                    custody = projected["evidence"]["custody"]
                    for key in (
                        "calibration_id",
                        "archive_sha256",
                        "companion_sha256",
                        "capture_sha256",
                        "instrument_evidence_sha256",
                    ):
                        assert custody[key] == fixture[key]
                    assert projected["evidence"]["markers"] == fixture["markers"]
                    if positive:
                        assert projected["value_us"] == fixture["value_us"]
                        assert projected["uncertainty_us"] == fixture["uncertainty_us"]
                        edited_record = host.voice.get(run_id)
                        edited_record["voice_study_timing"]["receipt"]["execution_outcome"] = (
                            "failed"
                        )
                        edited_receipt = edited_record["voice_study_timing"]
                        try:
                            for damaged in (edited_receipt, "unreadable timing receipt", None):
                                if damaged is None:
                                    del edited_record["voice_study_timing"]
                                else:
                                    edited_record["voice_study_timing"] = damaged
                                host.voice.save(edited_record)
                                edited = await ui.post(f"{endpoint}/review", json=body)
                                assert edited.status_code == 200
                                changed = next(
                                    row for row in edited.json()["cases"] if row["run_id"] == run_id
                                )
                                assert changed["timing_custody"]["status"] == "unavailable"
                                assert not changed["one_way_latency"]["valid"]
                                assert changed["status"] == "reviewed"
                        finally:
                            edited_record["voice_study_timing"] = original_receipt
                            host.voice.save(edited_record)
                    else:
                        assert projected["reason"] == "discontinuous_verified_mapping_coverage"
                        assert projected["value_us"] is projected["uncertainty_us"] is None
                    assert projected["evidence"]["radio_run_id"] == child["id"]
                    assert projected["evidence"]["context"] == evidence["context"]
                    (tmp_path / "joined-clock-receipt.json").write_text(
                        json.dumps(
                            {
                                "fixture": joined_clock,
                                "native_controller_span_us": fixture["value_us"],
                                "case_id": case["case_id"],
                                "review_export_sha256": hashlib.sha256(
                                    rebound_export.content
                                ).hexdigest(),
                                "one_way_latency": projected,
                                "hardware_qualified": False,
                            },
                            indent=2,
                            sort_keys=True,
                        )
                        + "\n"
                    )
                    with host.store.db:
                        host.store.db.execute(
                            "UPDATE time02_supervised_captures SET companion = x'00' "
                            "WHERE calibration_id = ?",
                            (fixture["calibration_id"],),
                        )
                    changed_archive = await ui.post(f"{endpoint}/review/export", json=body)
                    assert changed_archive.status_code == 200
                    [rated] = changed_archive.json()["listening_review"]["runs"]
                    rejected = rated["one_way_latency"]
                    assert not rejected["valid"] and rejected["value_us"] is None
                    assert rejected["evidence"]["custody_rejection"] == (
                        "verified_companion_digest_mismatch"
                    )
                    assert rated == {**rated_run, "one_way_latency": rejected}
                capture_job = observed["jobs"]["source_audio"]
                wire = host.audio.directory / f"{capture_job}.ndjson"
                raw = wire.read_bytes()
                try:
                    wire.write_bytes(raw + b"\n")
                    bad_wire = await ui.post(f"{endpoint}/review/export", json=body)
                    assert bad_wire.status_code == 200
                    changed = next(
                        row for row in bad_wire.json()["cases"] if row["run_id"] == run_id
                    )
                    assert "SHA-256" in changed["one_way_latency"]["reason"]
                    assert not changed["one_way_latency"]["valid"]
                    assert changed["timing_custody"]["status"] == "unavailable"
                    assert changed["one_way_latency"]["evidence"] is None
                    assert changed["status"] == "reviewed"
                finally:
                    wire.write_bytes(raw)

            tested_stages = {
                row["stage"]: row
                for row in archive.json()["listening_review"]["runs"][0]["named_stage_timing"]
            }
            encoded_wait = tested_stages["sender_encoded_artifact_wait"]
            assert encoded_wait["status"] == "completed"
            assert encoded_wait["queue_residence_us"] is None
            assert encoded_wait["role"] == observed["sender"]
            assert encoded_wait["wire_sha256"] == transfer["wire_sha256"]
            assert encoded_wait["duration_us"] == sum(encoded_wait["components_us"].values())

            codec = host.audio.get(observed["jobs"]["codec"])
            codec_wire = host.audio.directory / f"{codec['id']}.ndjson"
            original_codec_wire = codec_wire.read_bytes()
            codec_wire.unlink()
            try:
                missing = await ui.post(f"{endpoint}/review/export", json=body)
                assert missing.status_code == 200, missing.text
                assert (
                    missing.headers["x-content-sha256"]
                    == hashlib.sha256(missing.content).hexdigest()
                )
                report = missing.json()
                row = next(row for row in report["cases"] if row["run_id"] == run_id)
                assert row["status"] == "incomplete"
                assert "sender_encoded_artifact_wait" in " ".join(row["reasons"])
                assert row["radio_transfer"]["status"] == "verified"
                [rated_run] = report["listening_review"]["runs"]
                assert rated_run["paired_listeners"] == ["isolated-fixture-listener"]
                [stage] = [
                    x
                    for x in rated_run["named_stage_timing"]
                    if x["stage"] == "sender_encoded_artifact_wait"
                ]
                assert stage["status"] == "unavailable" and stage["duration_us"] is None
                assert all(
                    x["stage"] != stage["stage"]
                    for x in report["listening_review"]["stage_distributions"]
                )
            finally:
                codec_wire.write_bytes(original_codec_wire)

            # A device can publish an invalid local endpoint in an otherwise intact archive.
            # Re-export preserves independently verified delivery and host timing.
            wire_path = host.radio.content(child["id"], "wire")
            original_wire = wire_path.read_bytes()
            bad_child = deepcopy(child)
            bad_result = next(
                e for e in bad_child["events"] if e["role"] == rx and e["name"] == "message.result"
            )
            bad_result["data"]["complete_us"] = phase["start_us"] - 1
            wire_rows = [json.loads(line) for line in original_wire.splitlines()]
            bad_wire_event = next(
                row["record"]
                for row in wire_rows
                if row.get("direction") == "node_event"
                and row["role"] == rx
                and row["record"].get("name") == "message.result"
            )
            bad_wire_event["data"] = bad_result["data"]
            changed_wire = b"".join(json.dumps(row).encode() + b"\n" for row in wire_rows)
            bad_child["wire_sha256"] = hashlib.sha256(changed_wire).hexdigest()
            bad_child["saved_files"]["wire"].update(
                sha256=bad_child["wire_sha256"], length_bytes=len(changed_wire)
            )
            try:
                wire_path.write_bytes(changed_wire)
                host.radio.save(bad_child)
                incomplete = await ui.post(f"{endpoint}/review/export", json=body)
                assert incomplete.status_code == 200
                assert (
                    incomplete.headers["x-content-sha256"]
                    == hashlib.sha256(incomplete.content).hexdigest()
                )
                row = next(row for row in incomplete.json()["cases"] if row["run_id"] == run_id)
                assert row["status"] == "incomplete"
                assert "Receiver reassembly timing is unavailable" in row["reasons"]
                radio = row["radio_transfer"]
                assert (
                    radio["status"] == "verified"
                    and radio["source_and_recovered_sha256"]
                    == transfer["source_and_recovered_sha256"]
                )
                assert radio["host_transaction_ns"] == transfer["host_transaction_ns"]
                assert radio["receiver_reassembly"]["phase"] is None
                assert radio["receiver_reassembly"]["reassembly_duration_us"] is None
                assert radio["receiver_reassembly"]["reason"]
                [retained] = incomplete.json()["listening_review"]["runs"]
                [stage] = [
                    x for x in retained["named_stage_timing"] if x["stage"] == "receiver_reassembly"
                ]
                assert stage["status"] == "unavailable" and stage["duration_us"] is None
                assert retained["paired_listeners"] == ["isolated-fixture-listener"]
                assert all(
                    row["stage"] != "receiver_reassembly"
                    for row in incomplete.json()["listening_review"]["stage_distributions"]
                )
                assert row["host_timing"] == timing
            finally:
                wire_path.write_bytes(original_wire)
                host.radio.save(child)

            original_get = host.radio.get

            def foreign_receiver_connection(identifier):
                child = deepcopy(original_get(identifier))
                if identifier == observed["radio_run_id"]:
                    child["physical_bindings"][observed["receiver"]]["connection_id"] = str(uuid4())
                return child

            monkeypatch.setattr(host.radio, "get", foreign_receiver_connection)
            rejected = await ui.post(f"{endpoint}/review/export", json=body)
            assert rejected.status_code == 200
            selected = next(row for row in rejected.json()["cases"] if row["run_id"] == run_id)
            assert selected["status"] == "excluded"
            assert selected["acquisition_profile_verified"] is False
            assert selected["radio_transfer"] is None
            assert selected["host_timing"]["voice_transaction"] == clock
            assert selected["host_timing"]["encoded_radio_handoff"]["elapsed_ns"] is None
            assert not rejected.json()["listening_review"]["presentation_order"]

    asyncio.run(scenario())
