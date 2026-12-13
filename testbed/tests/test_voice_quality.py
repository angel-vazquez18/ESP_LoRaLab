"""Check that listening ratings bind to inspected audio and retain valid clock scope."""

import asyncio
import hashlib
import json
from copy import deepcopy
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_node_control_native import native_library as native_library
from typer.testing import CliRunner

from lora_testbed import cli
from lora_testbed.app import create_app
from lora_testbed.voice_quality import Review, review


def inspection(identifier):
    return {
        "record": {
            "id": identifier,
            "status": "completed",
            "request": {"source": "reference", "direction": "A_TO_B", "radio": {}, "link": {}},
            "playback_completed": True,
            "listening": {"heard": "not_checked"},
        },
        "files": {
            "source": {
                "available": True,
                "sha256": "1" * 64,
                "pcm": {"waveform": [{"min": -0.1, "max": 0.1}]},
            },
            "decoded": {
                "available": True,
                "sha256": "2" * 64,
                "pcm": {"waveform": [{"min": -0.2, "max": 0.2}]},
            },
        },
        "stages": [
            {
                "name": "encode",
                "status": "completed",
                "timing": {"basis": "node_monotonic_us", "duration_us": 10, "role": "A"},
            },
        ],
        "encoded_integrity": {"verified": True},
        "one_way_latency": {"valid": False, "value_us": None, "reason": "No calibration"},
    }


def test_voice_review_matches_each_rating_to_an_exact_clip_and_listener():
    key = str(uuid4())
    requested = Review(run_ids=[key])
    plan = review(requested, inspection)
    assert len(plan["presentation_order"]) == 2
    assert {clip["waveform"][0]["max"] for clip in plan["clip_key"].values()} == {0.1, 0.2}
    [distribution] = plan["stage_distributions"]
    assert distribution["n"] == 1 and distribution["median_us"] == distribution["p95_us"] == 10
    assert distribution["samples"][0]["run_id"] == key
    assert plan["presentation_order"] == review(requested, inspection)["presentation_order"]
    given = [
        {
            "listener_id": "listener-2",
            "clip_code": clip["code"],
            "audio_sha256": clip["sha256"],
            "score": 4 if clip["kind"] == "decoded" else 5,
        }
        for clip in plan["clip_key"].values()
    ]
    output = review(Review.model_validate({**requested.model_dump(), "ratings": given}), inspection)
    [run] = output["runs"]
    assert run["paired_listeners"] == ["listener-2"]
    assert run["ratings"]["decoded"]["score_counts"] == {"4": 1}
    assert run["ratings"]["source"]["score_counts"] == {"5": 1}
    assert run["named_stage_timing"][0]["duration_us"] == 10
    assert not run["one_way_latency"]["valid"] and not output["hardware_validated"]

    altered = deepcopy(given)
    altered[0]["audio_sha256"] = "3" * 64
    with pytest.raises(ValueError, match="changed artifact hash"):
        review(Review.model_validate({**requested.model_dump(), "ratings": altered}), inspection)


def test_voice_api_excludes_a_run_with_missing_encoded_verification(tmp_path, monkeypatch):
    key = str(uuid4())
    damaged = inspection(key)
    damaged["encoded_integrity"]["verified"] = False
    with TestClient(create_app(tmp_path)) as ui:
        monkeypatch.setattr(ui.app.state.host.voice, "inspect", lambda _: damaged)
        response = ui.post("/api/voice/review", json={"run_ids": [key]})
        assert response.status_code == 200, response.text
        report = response.json()
        assert report["presentation_order"] == []
        assert report["exclusions"][0]["run_id"] == key
        assert not report["hardware_validated"]


def test_voice_api_preserves_verified_clips_when_another_run_is_missing(tmp_path, monkeypatch):
    missing, saved = str(uuid4()), str(uuid4())
    with TestClient(create_app(tmp_path)) as ui:
        voice = ui.app.state.host.voice
        inspect_saved_run = voice.inspect

        def inspect(identifier):
            if identifier == saved:
                return inspection(identifier)
            return inspect_saved_run(identifier)

        monkeypatch.setattr(voice, "inspect", inspect)
        response = ui.post("/api/voice/review", json={"run_ids": [missing, saved]})

    assert response.status_code == 200, response.text
    report = response.json()
    assert report["exclusions"] == [{"run_id": missing, "reason": "Unknown voice run"}]
    assert [run["run_id"] for run in report["runs"]] == [saved]
    assert len(report["presentation_order"]) == 2
    assert not report["hardware_validated"]


def test_voice_review_cli_uses_shared_endpoint(tmp_path, monkeypatch):
    args = {"run_ids": [str(uuid4())]}
    source = tmp_path / "review.json"
    source.write_text(json.dumps(args))
    calls = []
    monkeypatch.setattr(cli, "request", lambda path, body: calls.append((path, body)))
    result = CliRunner().invoke(cli.app, ["voice-review", str(source)])
    assert result.exit_code == 0, result.output
    assert calls == [("/api/voice/review", args)]


@pytest.fixture
def saved_reference_study():
    from itertools import product

    from lora_testbed.experiments_v2 import Link, Radio, ldro_enabled

    radio, link = Radio(tx_power_dbm=2), Link()
    references = [
        {
            "reference_id": str(uuid4()),
            "wav_sha256": str(index) * 64,
            "pcm_sha256": str(index + 3) * 64,
            "sample_count": 24000,
        }
        for index in (1, 2, 3)
    ]
    cases, views = [], {}
    for reference, direction, repetition in product(references, ("A_TO_B", "B_TO_A"), (1, 2, 3)):
        identifier = str(uuid4())
        reference_id = reference["reference_id"]
        sender, receiver = direction.split("_TO_")
        cases.append(
            {
                "reference_id": reference_id,
                "direction": direction,
                "repetition": repetition,
                "run_id": identifier,
            }
        )
        view = inspection(identifier)
        view["record"].update(
            request={
                "source": "reference",
                "reference_id": reference_id,
                "direction": direction,
                "security": "aes128_gcm",
                "radio": radio.model_dump(),
                "link": link.model_dump(),
            },
            reference={
                "id": reference_id,
                "sha256": reference["wav_sha256"],
                "sample_count": 24000,
            },
            sample_count=24000,
            sender=sender,
            receiver=receiver,
            jobs={"playback": identifier},
            radio_run_id=identifier,
            listening={"heard": "heard", "recorded_at": "2026-12-09T16:00:00Z"},
        )
        view["files"]["source"].update(sha256=reference["pcm_sha256"], length_bytes=48000)
        view["files"]["decoded"]["length_bytes"] = 48000
        for kind in ("encoded", "recovered"):
            view["files"][kind] = {"manifest": {"codec": "codec2_3200_v1"}}
        view["stages"].append(
            {
                "name": "playback",
                "job_id": identifier,
                "status": "completed",
                "timing": {"basis": "node_monotonic_us", "role": receiver, "duration_us": 3000000},
            }
        )
        view["radio"] = {
            "id": identifier,
            "plan": {"spec": {"direction": direction, "security": "aes128_gcm"}},
            "applied_settings": {
                role: {
                    "radio": {**radio.model_dump(), "ldro_enabled": ldro_enabled(radio)},
                    "link": link.model_dump(),
                }
                for role in ("A", "B")
            },
        }
        views[identifier] = view
    coverage = {
        "study_id": "fixed-reference-study",
        "configuration_id": "bench-sf7",
        "references": references,
        "radio": radio.model_dump(),
        "link": link.model_dump(),
        "cases": cases,
    }
    return {"reference_coverage": coverage}, views


def test_voice04_reference_study_covers_18_exact_saved_cases(saved_reference_study):
    body, views = saved_reference_study
    plan = review(Review.model_validate(body), views.__getitem__)
    coverage = plan["reference_coverage"]
    assert coverage["required_case_count"] == coverage["bound_case_count"] == 18
    assert coverage["reviewed_case_count"] == 0
    body["ratings"] = [
        {
            "listener_id": "listener-1",
            "clip_code": clip["code"],
            "audio_sha256": clip["sha256"],
            "score": 1,
        }
        for clip in plan["clip_key"].values()
    ]
    output = review(Review.model_validate(body), views.__getitem__)
    coverage = output["reference_coverage"]
    assert coverage["reviewed_case_count"] == 18
    assert {case["status"] for case in coverage["cases"]} == {"reviewed"}
    assert not any(case["calibrated_one_way_available"] for case in coverage["cases"])
    assert output["hardware_validated"] is False

    first = coverage["cases"][0]["run_id"]
    views[first]["record"]["listening"]["heard"] = "not_heard"
    amended = review(Review.model_validate(body), views.__getitem__)["reference_coverage"]
    assert amended["reviewed_case_count"] == 17
    assert amended["cases"][0]["bench_heard"] == "not_heard"
    assert amended["cases"][0]["audio_verified"] is True
    assert amended["cases"][0]["paired_listeners"] == ["listener-1"]


def test_voice04_partial_saved_reference_study_keeps_all_case_slots(
    saved_reference_study, tmp_path, monkeypatch
):
    body, views = saved_reference_study
    cases = body["reference_coverage"]["cases"]
    absent = cases.pop()
    missing, mismatch, settings, uninspected = cases[:4]
    plan = review(Review.model_validate(body), views.__getitem__)
    body["ratings"] = [
        {
            "listener_id": "saved-listener",
            "clip_code": clip["code"],
            "audio_sha256": clip["sha256"],
            "score": 4,
        }
        for clip in plan["clip_key"].values()
        if clip["run_id"] in (missing["run_id"], cases[4]["run_id"])
    ]
    views.pop(missing["run_id"])
    views[mismatch["run_id"]]["radio"]["plan"]["spec"]["direction"] = "B_TO_A"
    views[settings["run_id"]]["radio"]["applied_settings"]["A"]["radio"]["tx_power_dbm"] += 1
    views[uninspected["run_id"]]["encoded_integrity"]["verified"] = False

    def inspect_saved(identifier):
        if identifier not in views:
            raise ValueError("Unknown voice run")
        return views[identifier]

    with TestClient(create_app(tmp_path)) as ui:
        monkeypatch.setattr(ui.app.state.host.voice, "inspect", inspect_saved)
        response = ui.post("/api/voice/review", json=body)
    assert response.status_code == 200, response.text
    report = response.json()
    rows = report["reference_coverage"]["cases"]
    by_run = {case["run_id"]: case for case in rows}
    assert len(rows) == 18
    assert by_run[missing["run_id"]]["status"] == "unavailable"
    assert by_run[mismatch["run_id"]]["status"] == "mismatch"
    assert by_run[settings["run_id"]]["status"] == "mismatch"
    assert by_run[uninspected["run_id"]]["status"] == "incomplete"
    assert by_run[None]["status"] == "missing"
    assert by_run[None]["reference_id"] == absent["reference_id"]
    assert len(report["reference_coverage"]["rating_exclusions"]) == 2
    assert by_run[cases[4]["run_id"]]["paired_listeners"] == ["saved-listener"]
    assert len(report["runs"]) == 15
    assert report["hardware_validated"] is False


@pytest.mark.parametrize(
    ("defect", "message"),
    [
        ("run", "distinct saved run"),
        ("case", "one run per reference"),
        ("reference", "select one of the study references"),
        ("pcm", "distinct reference IDs and contents"),
    ],
)
def test_voice04_rejects_duplicate_or_unbound_plan_rows(saved_reference_study, defect, message):
    body, _ = saved_reference_study
    study = body["reference_coverage"]
    first, second = study["cases"][:2]
    if defect == "run":
        second["run_id"] = first["run_id"]
    elif defect == "case":
        second["repetition"] = first["repetition"]
    elif defect == "reference":
        second["reference_id"] = str(uuid4())
    else:
        study["references"][1]["pcm_sha256"] = study["references"][0]["pcm_sha256"]
    with pytest.raises(ValueError, match=message):
        Review.model_validate(body)


def test_voice04_reference_coverage_cli_forwards_shared_request(
    saved_reference_study, tmp_path, monkeypatch
):
    body, _ = saved_reference_study
    path = tmp_path / "study.json"
    path.write_text(json.dumps(body))
    calls = []
    monkeypatch.setattr(cli, "request", lambda path, body: calls.append((path, body)))
    result = CliRunner().invoke(cli.app, ["voice-review", str(path)])
    assert result.exit_code == 0, result.output
    assert calls == [("/api/voice/review", body)]


def test_voice04_reference_study_accepts_archive_from_shared_voice_workflow(
    saved_reference_study, tmp_path, native_library
):
    from test_artifact_transfers import finished
    from test_voice_workflows import AudioPair

    from lora_testbed.audio import inspect_wav, pcm_wav, save_wav
    from lora_testbed.host import Host
    from lora_testbed.voice_runs import VoiceRunRequest

    async def scenario():
        host = Host(tmp_path)
        pair = AudioPair(host, native_library)
        bridge = None
        try:
            await pair.connect()
            pcm = b"\x00\x08" * 160
            wav = pcm_wav(pcm, 160)
            reference = inspect_wav(wav, "reference.wav")
            save_wav(tmp_path, reference, wav)
            host.store.save_reference(reference)
            bridge = asyncio.create_task(pair.bridge())
            started = await host.start_voice(
                VoiceRunRequest(
                    source="reference", reference_id=reference["id"], include_comparisons=False
                )
            )
            saved = await finished(host.voice, started["id"])
            assert saved["status"] == "completed", saved["error"]
            body, _ = saved_reference_study
            study = body["reference_coverage"]
            study["references"][0] = {
                "reference_id": reference["id"],
                "wav_sha256": reference["sha256"],
                "pcm_sha256": hashlib.sha256(pcm).hexdigest(),
                "sample_count": 160,
            }
            study["cases"] = [
                {
                    "reference_id": reference["id"],
                    "direction": "A_TO_B",
                    "repetition": 1,
                    "run_id": saved["id"],
                }
            ]
            report = review(Review.model_validate(body), host.voice.inspect)
            coverage = report["reference_coverage"]
            case = coverage["cases"][0]
            assert coverage["bound_case_count"] == 1, case
            assert coverage["reviewed_case_count"] == 0
            assert case["audio_verified"] and case["playback_command_completed"]
            assert case["status"] == "incomplete" and case["bench_heard"] == "not_checked"
            assert not case["calibrated_one_way_available"] and not report["hardware_validated"]
        finally:
            if bridge:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())


def test_voice04_unfilled_study_can_be_previewed_without_any_run_lookup(saved_reference_study):
    body, _ = saved_reference_study
    body["reference_coverage"]["cases"] = []

    def unexpected_lookup(_):
        pytest.fail("An unfilled saved study should not inspect a run")

    coverage = review(Review.model_validate(body), unexpected_lookup)["reference_coverage"]
    assert coverage["required_case_count"] == 18
    assert coverage["bound_case_count"] == coverage["reviewed_case_count"] == 0
    assert {case["status"] for case in coverage["cases"]} == {"missing"}


@pytest.fixture(scope="module")
def native_sender_phase_archive(native_library, tmp_path_factory):
    from test_artifact_transfers import finished
    from test_voice_workflows import AudioPair

    from lora_testbed.host import Host
    from lora_testbed.voice_runs import VoiceRunRequest

    directory = tmp_path_factory.mktemp("sender-phase-source")

    async def scenario():
        host = Host(directory)
        pair = AudioPair(host, native_library)
        try:
            await pair.connect()
            bridge = asyncio.create_task(pair.bridge())
            try:
                run = await host.start_voice(
                    VoiceRunRequest(
                        source="microphone", direction="B_TO_A", include_comparisons=False
                    )
                )
                final = await finished(host.voice, run["id"])
                assert final["status"] == "completed", final["error"]
                return run["id"]
            finally:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
        finally:
            await host.close()

    return directory, asyncio.run(scenario())


@pytest.mark.parametrize(
    "defect",
    [
        "valid",
        "foreign_boot",
        "radio_session",
        "configuration",
        "missing_hash",
        "audio_hash",
        "untyped_codec_terminal",
        "foreign_codec_acceptance",
        "previous_codec_job",
        "invalid_command_sequence",
        "same_id_command_retry",
        "earlier_conflicting_arm_reply",
        "different_replayed_reply",
        "different_sender_owner",
        "source_mismatch",
        "ambiguous_prepare",
        "wrong_arm_revision",
        "late_prepare",
        "first_data_retry",
        "conflicting_first_attempt_duplicate",
        "contradictory_sender_summary",
        "wrong_start_operation",
        "foreign_start_operation_kind",
        "start_reply_before_tx",
        "unconfirmed_first_tx",
    ],
)
def test_saved_sender_phase_provenance_from_native_archives(
    native_sender_phase_archive, tmp_path, defect
):
    from shutil import copytree

    from lora_testbed.host import Host
    from lora_testbed.rf_events_v2 import SummaryData

    directory, identifier = native_sender_phase_archive
    copytree(directory, tmp_path, dirs_exist_ok=True)
    host = Host(tmp_path)
    job = host.voice.get(identifier)
    radio = host.radio.get(job["radio_run_id"])
    audio = host.audio.get(job["jobs"]["codec"])
    sender = job["sender"]
    if defect == "foreign_boot":
        radio["physical_bindings"][sender]["boot_id"] += "0"
    elif defect == "radio_session":
        radio["session_id"] = "0000000000000000"
    elif defect == "configuration":
        radio["applied_settings"][sender]["radio"]["spreading_factor"] = 12
    elif defect == "missing_hash":
        radio["saved_files"].pop("wire")
    elif defect == "audio_hash":
        audio["evidence_sha256"] = "0" * 64
    elif defect == "untyped_codec_terminal":
        path = host.audio.directory / f"{audio['id']}.ndjson"
        trace = [json.loads(line) for line in path.read_bytes().splitlines()]
        operation = audio["codec_operations"]["encode"]["operation_id"]
        terminal = next(
            row["record"]
            for row in trace
            if row["direction"] == "node_event"
            and row["record"].get("data", {}).get("operation_id") == operation
        )
        terminal.update(v=1, kind="reply")
        raw = b"".join(json.dumps(row, separators=(",", ":")).encode() + b"\n" for row in trace)
        path.write_bytes(raw)
        audio.update(wire_bytes=len(raw), evidence_sha256=hashlib.sha256(raw).hexdigest())
    elif defect == "previous_codec_job":
        audio["created_at"] = "2000-01-01T00:00:00+00:00"
    elif defect == "foreign_codec_acceptance":
        audio["workload_command_ids"]["audio.encode"] = str(uuid4())
    elif defect != "valid":
        # Rehash the test trace deliberately so these negatives reach the semantic checks.
        path = host.radio.content(radio["id"], "wire")
        trace = [json.loads(line) for line in path.read_bytes().splitlines()]
        sender_rows = [row for row in trace if row["role"] == sender]

        def event(name):
            return next(
                row
                for row in sender_rows
                if row["direction"] == "node_event" and row["record"]["name"] == name
            )

        def exchange(name):
            call = next(
                row
                for row in sender_rows
                if row["direction"] == "host_to_node" and row["record"].get("name") == name
            )
            reply = next(
                row
                for row in sender_rows
                if row["direction"] == "node_to_host"
                and row["record"].get("command_id") == call["record"]["command_id"]
            )
            return call, reply

        prep = event("run.prepared")
        first = event("tx.attempt")["record"]
        if defect == "source_mismatch":
            prep["record"]["data"]["source_sha256"] = "0" * 64
        elif defect == "ambiguous_prepare":
            trace.insert(trace.index(prep), deepcopy(prep))
        elif defect == "wrong_arm_revision":
            call = next(
                row["record"] for row in sender_rows if row["record"].get("name") == "run.arm"
            )
            call["args"]["config_revision"] += 1
        elif defect == "invalid_command_sequence":
            call = next(
                row["record"] for row in sender_rows if row["record"].get("name") == "run.arm"
            )
            reply = next(
                row["record"]
                for row in sender_rows
                if row["direction"] == "node_to_host"
                and row["record"].get("command_id") == call["command_id"]
            )
            reply["command_seq"] = float(call["command_seq"])
        elif defect in (
            "same_id_command_retry",
            "earlier_conflicting_arm_reply",
            "different_replayed_reply",
            "different_sender_owner",
        ):
            call, reply = exchange("run.arm")
            if defect == "same_id_command_retry":
                trace.insert(trace.index(call) + 1, deepcopy(call))
                trace.insert(trace.index(reply) + 1, deepcopy(reply))
            elif defect == "different_replayed_reply":
                replay = deepcopy(reply)
                replay["record"]["uptime_us"] += 1
                trace.insert(trace.index(reply) + 1, replay)
            elif defect == "earlier_conflicting_arm_reply":
                replay = deepcopy(reply)
                replay["record"]["uptime_us"] -= 1
                trace.insert(trace.index(call), replay)
            else:
                call["record"]["client_id"] = str(uuid4())
        elif defect == "late_prepare":
            prep["record"]["uptime_us"] = first["data"]["tx_command_us"] + 1
        elif defect == "first_data_retry":
            first["data"]["attempt_index"] = 2
        elif defect == "conflicting_first_attempt_duplicate":
            first_row = event("tx.attempt")
            duplicate = deepcopy(first_row)
            duplicate["record"]["data"]["frame_bytes"] -= 1
            trace.insert(trace.index(first_row) + 1, duplicate)
        elif defect == "contradictory_sender_summary":
            summary = event("run.summary")["record"]["data"]
            _, readback = exchange("run.summary")
            assert summary == SummaryData.model_validate(readback["record"]["result"]).model_dump()
            summary.update(stop_reason="operator", config_revision=summary["config_revision"] + 1)
            radio["summaries"][sender] = summary
        elif defect in (
            "wrong_start_operation",
            "foreign_start_operation_kind",
            "start_reply_before_tx",
        ):
            _, reply = exchange("run.start")
            if defect == "wrong_start_operation":
                reply["record"]["result"]["operation_id"] = str(uuid4())
            elif defect == "foreign_start_operation_kind":
                operation_id = reply["record"]["result"]["operation_id"]
                terminal = next(
                    row["record"]["data"]
                    for row in sender_rows
                    if row["direction"] == "node_event"
                    and row["record"].get("name") == "operation.result"
                    and row["record"].get("data", {}).get("operation_id") == operation_id
                )
                assert terminal["result"] == {"kind": "encoded_voice_tx"}
                terminal["result"]["kind"] = "known_data_tx"
            else:
                _, arm = exchange("run.arm")
                before_tx = first["data"]["tx_command_us"] - 1
                assert arm["record"]["uptime_us"] <= before_tx
                reply["record"]["uptime_us"] = before_tx
        elif defect == "unconfirmed_first_tx":
            first["data"]["tx_command_us"] = None
        raw = b"".join(json.dumps(row, separators=(",", ":")).encode() + b"\n" for row in trace)
        path.write_bytes(raw)
        radio["wire_sha256"] = hashlib.sha256(raw).hexdigest()
        radio["wire_bytes"] = len(raw)
        radio["saved_files"]["wire"].update(sha256=radio["wire_sha256"], length_bytes=len(raw))
        radio["events"] = [
            {"role": r["role"], **r["record"]} for r in trace if r["direction"] == "node_event"
        ]
    host.audio.save(audio)
    host.radio.save(radio)
    view = host.voice.inspect(identifier)
    stage = next(s for s in view["stages"] if s["name"] == "sender_encoded_artifact_wait")
    report = review(Review(run_ids=[identifier]), lambda _: view)
    groups = [s for s in report["stage_distributions"] if s["stage"] == stage["name"]]
    assert view["encoded_integrity"]["verified"]
    assert stage["timing"]["queue_residence_us"] is None
    if defect in ("valid", "same_id_command_retry", "start_reply_before_tx"):
        assert stage["status"] == "completed" and stage["provenance"]["verified"], stage["error"]
        assert len(groups) == 1 and groups[0]["n"] == 1 and groups[0]["direction"] == "B_TO_A"
        assert groups[0]["samples"][0]["duration_us"] == stage["timing"]["duration_us"]
    else:
        assert stage["status"] == "unavailable" and stage["timing"]["duration_us"] is None
        assert stage["error"] and not stage["provenance"]["verified"] and not groups
        if defect == "untyped_codec_terminal":
            assert stage["timing"]["phases"] == []
        if defect in (
            "earlier_conflicting_arm_reply",
            "conflicting_first_attempt_duplicate",
            "contradictory_sender_summary",
            "foreign_start_operation_kind",
        ):
            assert [p["name"] for p in stage["timing"]["phases"]] == ["codec_encode_finished"]
    assert view["one_way_latency"]["valid"] is False
    asyncio.run(host.close())
