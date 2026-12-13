"""Exercise VOICE-04 planning and review with saved data only."""

import hashlib
from collections import Counter
from copy import deepcopy
from types import SimpleNamespace
from uuid import UUID

import pytest

from lora_testbed import voice_quality, voice_study
from lora_testbed.audio import inspect_wav, pcm_wav, save_wav
from lora_testbed.experiments_v2 import ldro_enabled
from lora_testbed.storage import Store
from lora_testbed.voice_runs import VoiceRuns


def identifier(index):
    return str(UUID(int=index))


def pcm(index):
    return index.to_bytes(2, "little") * 24000


def digest(value):
    return hashlib.sha256(value).hexdigest()


@pytest.fixture
def study():
    return voice_study.StudySpec(
        study_id="listen-01",
        configuration_id="fixed-gain",
        gain_setting="both nodes at 6 dB",
        listening_level="fixed verified listening setting",
        playback_equipment="same speaker and fixed seating",
        environment="same indoor bench",
        references=[
            voice_study.StudyReference(
                reference_id=identifier(index),
                wav_sha256=digest(f"wav {index}".encode()),
                pcm_sha256=digest(pcm(index)),
                transcript=f"Phrase {index}",
                microphone_instruction=f"Read phrase {index} once",
            )
            for index in (1, 2, 3)
        ],
    )


def select(study, plan, case):
    return voice_study.CaseSelection(
        study=study, plan_sha256=plan["plan_sha256"], case_id=case["case_id"]
    )


def test_exact_plan_is_stable_and_covers_both_sources_in_both_directions(study):
    plan = voice_study.plan(study)
    assert plan == voice_study.plan(study)
    assert plan["case_count"] == 36 and not plan["hardware_qualified"]
    assert len({case["case_id"] for case in plan["cases"]}) == 36
    assert [case["index"] for case in plan["cases"]] == list(range(1, 37))
    assert Counter(
        (case["source"], case["direction"], case["reference_id"]) for case in plan["cases"]
    ) == {
        (source, direction, reference.reference_id): 3
        for source in ("reference", "microphone")
        for direction in ("A_TO_B", "B_TO_A")
        for reference in study.references
    }
    changed = voice_study.plan(study.model_copy(update={"configuration_id": "other-gain"}))
    assert changed["reference_cohort_sha256"] == plan["reference_cohort_sha256"]
    assert changed["plan_sha256"] != plan["plan_sha256"]
    assert {row["case_id"] for row in changed["cases"]}.isdisjoint(
        case["case_id"] for case in plan["cases"]
    )


def test_case_selection_binds_exact_plan_and_only_one_normal_voice_request(study):
    plan = voice_study.plan(study)
    cases = {row["source"]: row for row in plan["cases"]}
    for source, case in cases.items():
        selection = select(study, plan, case)
        request, binding = voice_study.prepare_case(selection)
        assert request.direction == case["direction"] and request.source == source
        expected_reference = case["reference_id"] if source == "reference" else None
        assert request.reference_id == expected_reference
        assert request.radio == study.radio and request.link == study.link
        assert request.sample_count == 24000 and not request.include_comparisons
        assert binding["case_id"] == case["case_id"]
        assert (
            binding["case"] == case
            and binding["fixed_reference"]["reference_id"] == case["reference_id"]
        )
        assert binding["declared_conditions"]["gain_setting"] == study.gain_setting
    with pytest.raises(ValueError, match="plan changed"):
        voice_study.prepare_case(selection.model_copy(update={"plan_sha256": "f" * 64}))
    with pytest.raises(ValueError, match="Unknown case"):
        voice_study.prepare_case(selection.model_copy(update={"case_id": "f" * 64}))


def test_preflight_checks_associated_fixed_pcm_before_allowing_attended_microphone(study, tmp_path):
    store = Store(tmp_path)
    try:
        references = []
        for index, reference in enumerate(study.references, 1):
            wav = pcm_wav(pcm(index), 24000)
            uploaded = inspect_wav(wav, f"fixed-{index}.wav")
            uploaded["id"] = reference.reference_id
            save_wav(tmp_path, uploaded, wav)
            store.save_reference(uploaded)
            references.append(reference.model_copy(update={"wav_sha256": uploaded["sha256"]}))
        study = study.model_copy(update={"references": references})
        plan = voice_study.plan(study)
        case = next(row for row in plan["cases"] if row["source"] == "microphone")
        selection = select(study, plan, case)
        recorder = VoiceRuns(store, {}, None, None, SimpleNamespace(adapter=None))
        calls = []

        def preflight(request):
            calls.append(request)
            return {"ready": True, "blockers": []}

        voice = SimpleNamespace(reference=recorder.reference, preflight=preflight)
        result = voice_study.preflight(voice, selection)
        assert result["ready"] and len(calls) == 1 and calls[0].source == "microphone"
        (tmp_path / "audio" / f"{case['reference_id']}.wav").write_bytes(b"corrupted fixture")
        result = voice_study.preflight(voice, selection)
        assert not result["ready"] and "integrity" in result["blockers"][0]
        assert len(calls) == 1
    finally:
        store.close()


def archive(study, plan, case, index):
    request, binding = voice_study.prepare_case(select(study, plan, case))
    run_id, radio_id, playback, decode, capture = (
        identifier(index * 10 + offset) for offset in range(5)
    )
    sender, receiver = case["direction"].split("_TO_")
    receiver_binding = {
        "role": receiver,
        "device_id": f"fixture-{receiver}",
        "boot_id": f"fixture-{receiver}:1",
        "connection_id": identifier(index * 10 + 5),
    }
    sender_binding = {
        "role": sender,
        "device_id": f"fixture-{sender}",
        "boot_id": f"fixture-{sender}:1",
        "connection_id": identifier(index * 10 + 6),
    }
    listening = {"heard": "heard", "notes": "saved example", "recorded_at": "2026-12-10T12:00:00Z"}
    reference = binding["fixed_reference"]
    source_hash = (
        reference["pcm_sha256"] if case["source"] == "reference" else digest(b"captured speech")
    )
    session = "0" * 15 + "1"
    encoded_sha256 = digest(b"isolation-fixture-encoded")
    jobs = {"playback": playback, "decode": decode}
    stages = [
        ("encode", sender, None),
        ("sender_encoded_artifact_wait", sender, radio_id),
        ("receiver_decode", receiver, decode),
        ("playback", receiver, playback),
    ]
    if case["source"] == "microphone":
        jobs["source_audio"] = capture
        stages.append(("capture", sender, capture))
    view = {
        "record": {
            "id": run_id,
            "radio_run_id": radio_id,
            "request": request.model_dump(),
            "voice_study": binding,
            "status": "completed",
            "sample_count": 24000,
            "sender": sender,
            "receiver": receiver,
            "physical_bindings": {sender: sender_binding, receiver: receiver_binding},
            "reference": {
                "id": reference["reference_id"],
                "sha256": reference["wav_sha256"],
                "sample_count": 24000,
            }
            if case["source"] == "reference"
            else None,
            "cleanup": {"confirmed": True},
            "playback_completed": True,
            "jobs": jobs,
            "listening": listening,
        },
        "files": {
            "source": {"available": True, "length_bytes": 48000, "sha256": source_hash},
            "decoded": {"available": True, "length_bytes": 48000, "sha256": digest(b"decoded")},
            **{
                kind: {
                    "sha256": encoded_sha256,
                    "manifest": {
                        "frame_count": 150,
                        "codec": study.codec,
                        "artifact_id": identifier(703),
                    },
                }
                for kind in ("encoded", "recovered")
            },
        },
        "stages": [
            {
                "name": name,
                "status": "completed",
                "job_id": job_id,
                "provenance": {"verified": True},
                "timing": {
                    "basis": "node_monotonic_us",
                    "duration_us": 20,
                    "role": role,
                    **(
                        {
                            **sender_binding,
                            "radio_run_id": radio_id,
                            "session_id": session,
                            "encoded_sha256": encoded_sha256,
                        }
                        if name == "sender_encoded_artifact_wait"
                        else {}
                    ),
                },
            }
            for name, role, job_id in stages
        ],
        "encoded_integrity": {"verified": True},
        "radio": {
            "id": radio_id,
            "session_id": session,
            "status": "completed",
            "plan": {
                "spec": {
                    "direction": case["direction"],
                    "security": "aes128_gcm",
                    "source": "encoded_source",
                    "message_bytes": 1200,
                    "source_artifact_id": identifier(703),
                }
            },
            "applied_settings": {
                role: {
                    "radio": {
                        **study.radio.model_dump(),
                        "ldro_enabled": ldro_enabled(study.radio),
                    },
                    "link": study.link.model_dump(),
                }
                for role in "AB"
            },
        },
        "one_way_latency": {"valid": True, "value_us": 100},
    }
    terminal = {"status": "completed"}
    audio = {
        playback: {
            "artifact_id": identifier(999),
            "node_result": terminal,
            "listening": listening,
            "physical_binding": receiver_binding,
        },
        decode: {
            "physical_binding": receiver_binding,
            "playback_observations": [
                {
                    "operation_id": playback,
                    "artifact_id": identifier(999),
                    "stage": "decoded",
                    "node_result": terminal,
                    "listening": listening,
                }
            ],
        },
        capture: {"clip": {"pcm_sha256": source_hash}},
    }
    return run_id, deepcopy(view), deepcopy(audio)


def test_saved_study_keeps_partial_slots_and_links_independent_ratings(study, monkeypatch):
    plan = voice_study.plan(study)
    reference = next(row for row in plan["cases"] if row["source"] == "reference")
    microphone = next(row for row in plan["cases"] if row["source"] == "microphone")
    absent, wrong = [row for row in plan["cases"] if row not in (reference, microphone)][:2]
    reference_id, ref_view, ref_audio = archive(study, plan, reference, 10)
    microphone_id, mic_view, mic_audio = archive(study, plan, microphone, 11)
    store = {reference_id: ref_view, microphone_id: mic_view, identifier(9999): ref_view}

    def inspect(run_id):
        if run_id not in store:
            raise ValueError("Unknown voice run")
        return store[run_id]

    radio_service = object()

    def saved_radio_trace(service, record, basis, child_id, size, files):
        view = store[record["id"]]
        assert service is radio_service and basis == "encoded_voice" and size == 1200
        assert child_id == record["radio_run_id"] == view["radio"]["id"]
        assert files == view["files"]
        receiver = record["receiver"]
        checksum = digest(b"isolation-fixture-encoded")
        return {
            "radio_run_id": child_id,
            "status": "verified",
            "session_id": "0" * 15 + "1",
            "source_and_recovered_sha256": checksum,
            "receiver_reassembly": {
                "assessment": "verified",
                "context": {
                    "receiver": receiver,
                    "child_id": child_id,
                    "session_id": "0" * 15 + "1",
                    "nodes": record["physical_bindings"],
                },
                "phase": {"clock_domain": "receiver_boot_uptime_us", "start_us": 3, "end_us": 5},
                "verified_sha256": checksum,
                "reassembly_duration_us": 2,
            },
        }

    monkeypatch.setattr(voice_study.voice_matrix, "_saved_radio_trace", saved_radio_trace)
    voice = SimpleNamespace(
        inspect=inspect,
        radio=radio_service,
        audio=SimpleNamespace(get=(ref_audio | mic_audio).__getitem__, wav=lambda _: b""),
    )
    scope = voice_study.StudyReview(
        study=study,
        plan_sha256=plan["plan_sha256"],
        runs=[
            voice_study.CaseRun(case_id=case["case_id"], run_id=run_id)
            for case, run_id in (
                (reference, reference_id),
                (microphone, microphone_id),
                (absent, identifier(8888)),
                (wrong, identifier(9999)),
            )
        ],
    )
    partial = voice_study.review(scope, voice)
    assert partial["reviewed_case_count"] == 0
    assert len(partial["listening_review"]["presentation_order"]) == 4
    ratings = [
        voice_quality.Rating(
            listener_id="listener", clip_code=clip["code"], audio_sha256=clip["sha256"], score=4
        )
        for clip in partial["listening_review"]["presentation_order"]
    ]
    ratings.append(ratings[0].model_copy(update={"listener_id": "stale", "audio_sha256": "f" * 64}))
    result = voice_study.review(scope.model_copy(update={"ratings": ratings}), voice)
    assert result["reviewed_case_count"] == 2
    assert Counter(row["status"] for row in result["cases"]) == {
        "missing": 32,
        "reviewed": 2,
        "unavailable": 1,
        "mismatch": 1,
    }
    assert len(result["listening_review"]["reference_coverage"]["rating_exclusions"]) == 1
    assert result["listening_review"]["stage_distributions"]
    assert not result["one_way_latency"]["valid"]
    assert all(not row["one_way_latency"]["valid"] for row in result["listening_review"]["runs"])
    assert not result["hardware_qualified"]
    assert all("kind" not in row for row in result["listening_review"]["presentation_order"])
    assert {
        row["radio_transfer"]["radio_run_id"]
        for row in result["cases"]
        if row["status"] == "reviewed"
    } == {ref_view["radio"]["id"], mic_view["radio"]["id"]}

    # A case that did not apply the study configuration has no clips in its listening pool.
    radio = mic_view["radio"]["applied_settings"]["A"]["radio"]
    original_power = radio["tx_power_dbm"]
    radio["tx_power_dbm"] = 2
    wrong_profile = voice_study.review(scope.model_copy(update={"ratings": ratings}), voice)
    excluded = next(row for row in wrong_profile["cases"] if row["run_id"] == microphone_id)
    assert excluded["status"] == "excluded" and not excluded["acquisition_profile_verified"]
    assert all(row["run_id"] != microphone_id for row in wrong_profile["listening_review"]["runs"])
    assert excluded["evidence"].endswith(f"/{microphone_id}/inspection")
    radio["tx_power_dbm"] = original_power

    # Unbound hearing stays as history, while both review views exclude it.
    ref_audio[ref_view["record"]["jobs"]["playback"]]["listening"] = {"heard": "not_checked"}
    mic_audio[mic_view["record"]["jobs"]["source_audio"]]["clip"]["pcm_sha256"] = "f" * 64
    unbound = voice_study.review(scope.model_copy(update={"ratings": ratings}), voice)
    assert unbound["reviewed_case_count"] == 0
    by_run = {row["run_id"]: row for row in unbound["cases"]}
    assert by_run[reference_id]["historical_listening"]["heard"] == "heard"
    assert by_run[reference_id]["receiver_listening"] is None
    assert any("capture" in reason for reason in by_run[microphone_id]["reasons"])
    assert unbound["listening_review"]["reference_coverage"]["reviewed_case_count"] == 0
