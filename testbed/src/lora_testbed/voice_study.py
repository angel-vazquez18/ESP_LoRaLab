"""Plan VOICE-04 acquisition and bind saved runs to its listening study."""

import hashlib
import json
import sqlite3
from copy import deepcopy
from itertools import product
from math import isfinite
from typing import Annotated, Literal

from pydantic import Field, StringConstraints, model_validator

from . import voice_matrix, voice_quality
from .audio import pcm_wav
from .clock_rf_evidence import radio_clock_context
from .control_v2 import UUID
from .experiments_v2 import SHA256, Link, Radio, ldro_enabled
from .live_clock import VoiceObservation
from .models import StrictModel
from .v2 import Identifier
from .voice_runs import VoiceRunRequest

POLICY = "voice04_acquisition_v1"
TIMING_RECEIPT_POLICY = "voice04_terminal_timing_v1"
SAMPLES = 24000
ACQUISITION = {
    "sample_count": SAMPLES,
    "timeout_ms": 120000,
    "security": "aes128_gcm",
    "include_comparisons": False,
}
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]


class StudyReference(voice_quality.FixedReference):
    sample_count: Literal[24000] = SAMPLES
    transcript: Text
    microphone_instruction: Text


class StudySpec(StrictModel):
    study_id: Identifier
    configuration_id: Identifier
    references: list[StudyReference] = Field(min_length=3, max_length=3)
    radio: Radio = Field(default_factory=Radio)
    link: Link = Field(default_factory=Link)
    gain_setting: Text
    listening_level: Text
    playback_equipment: Text
    environment: Text
    codec: Literal["codec2_3200_v1"] = "codec2_3200_v1"
    seed: int = Field(default=743, ge=0, le=2**32 - 1)

    @model_validator(mode="after")
    def distinct_references(self):
        if any(
            len({getattr(reference, field) for reference in self.references}) != 3
            for field in ("reference_id", "wav_sha256", "pcm_sha256")
        ):
            raise ValueError("Declare three distinct fixed references and audio contents")
        return self


class PlanSelection(StrictModel):
    study: StudySpec
    plan_sha256: SHA256


class CaseSelection(PlanSelection):
    case_id: SHA256
    expected_clock_acquisition: Literal["ready", "unavailable", "not_applicable"] | None = None


class CaseRun(StrictModel):
    case_id: SHA256
    run_id: UUID


class StudyReview(PlanSelection):
    runs: list[CaseRun] = Field(default_factory=list, max_length=36)
    ratings: list[voice_quality.Rating] = Field(default_factory=list, max_length=216)

    @model_validator(mode="after")
    def distinct_cases_and_runs(self):
        if any(
            len({getattr(row, field) for row in self.runs}) != len(self.runs)
            for field in ("case_id", "run_id")
        ):
            raise ValueError("Assign at most one distinct saved run to each study case")
        return self


def _digest(document):
    return hashlib.sha256(
        json.dumps(document, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def plan(study: StudySpec) -> dict:
    spec = study.model_dump(mode="json")
    scope = _digest({"policy": POLICY, "study": spec})
    references = sorted(spec["references"], key=lambda reference: reference["reference_id"])
    cases = []
    for reference, source, direction, repetition in product(
        references, ("reference", "microphone"), ("A_TO_B", "B_TO_A"), (1, 2, 3)
    ):
        slot = {
            "reference_id": reference["reference_id"],
            "source": source,
            "direction": direction,
            "repetition": repetition,
        }
        cases.append(
            {
                "case_id": _digest({"scope": scope, "slot": slot}),
                **slot,
                "transcript": reference["transcript"],
                "microphone_instruction": reference["microphone_instruction"]
                if source == "microphone"
                else None,
            }
        )
    document = {
        "policy": POLICY,
        "study": spec,
        "reference_cohort_sha256": _digest(references),
        "case_count": len(cases),
        "cases": [
            {"index": index, **case}
            for index, case in enumerate(sorted(cases, key=lambda row: row["case_id"]), 1)
        ],
        "acquisition": dict(ACQUISITION),
        "hardware_qualified": False,
    }
    return {**document, "plan_sha256": _digest(document)}


def _checked_plan(selection: PlanSelection):
    document = plan(selection.study)
    if document["plan_sha256"] != selection.plan_sha256:
        raise ValueError("Voice study plan changed. Preview the cases again.")
    return document


def _request(study, case):
    return VoiceRunRequest(
        source=case["source"],
        reference_id=case["reference_id"] if case["source"] == "reference" else None,
        direction=case["direction"],
        radio=study.radio,
        link=study.link,
        **ACQUISITION,
    )


def _binding(document, case):
    study = document["study"]
    return {
        "study_id": study["study_id"],
        "configuration_id": study["configuration_id"],
        "plan_sha256": document["plan_sha256"],
        "reference_cohort_sha256": document["reference_cohort_sha256"],
        "case_id": case["case_id"],
        "case": case,
        "fixed_reference": next(
            reference
            for reference in study["references"]
            if reference["reference_id"] == case["reference_id"]
        ),
        "declared_conditions": {
            key: study[key]
            for key in (
                "gain_setting",
                "listening_level",
                "playback_equipment",
                "environment",
                "codec",
            )
        },
    }


def prepare_case(selection: CaseSelection) -> tuple[VoiceRunRequest, dict]:
    document = _checked_plan(selection)
    case = next((row for row in document["cases"] if row["case_id"] == selection.case_id), None)
    if case is None:
        raise ValueError("Unknown case in this voice study plan")
    return _request(selection.study, case), _binding(document, case)


def clock_acquisition(voice, request, binding, *, bindings=None):
    if request.source == "reference":
        return {"status": "not_applicable", "reason": "Uploaded references have no capture start"}
    provider = getattr(voice, "_voice04_clock_provider", None)
    if provider is None:
        return {"status": "unavailable", "reason": "No reviewed paired clock provider is mounted"}
    from .voice04_clock_owner import reviewed_case

    try:
        if bindings is None:
            bindings = {role: voice.adapter.bind(role) for role in "AB"}
        provider.check_preparation(reviewed_case(binding, request), deepcopy(bindings))
    except (RuntimeError, ValueError) as exc:
        return {"status": "unavailable", "reason": str(exc)}
    return {"status": "ready", "reason": None}


def preflight(voice, selection: CaseSelection) -> dict:
    request, binding = prepare_case(selection)
    # A microphone prompt still belongs to the same checked fixed-reference cohort.
    reference_id = binding["case"]["reference_id"]
    reference = next(row for row in selection.study.references if row.reference_id == reference_id)
    try:
        saved, pcm = voice.reference(VoiceRunRequest(source="reference", reference_id=reference_id))
        if (
            saved["id"] != reference_id
            or saved["sha256"] != reference.wav_sha256
            or saved["sample_count"] != reference.sample_count
            or hashlib.sha256(pcm).hexdigest() != reference.pcm_sha256
        ):
            raise ValueError("Uploaded fixed reference differs from the declared WAV or PCM")
    except (OSError, ValueError) as exc:
        clock = (
            clock_acquisition(voice, request, binding)
            if request.source == "reference"
            else {"status": "unavailable", "reason": str(exc)}
        )
        return {
            "ready": False,
            "blockers": [str(exc)],
            "study_binding": binding,
            "clock_acquisition": clock,
            "hardware_qualified": False,
        }
    result = voice.preflight(request)
    clock = clock_acquisition(voice, request, binding)
    if not result["ready"] and clock["status"] == "ready":
        clock = {"status": "unavailable", "reason": "Voice acquisition prerequisites are unmet"}
    return {
        **result,
        "study_binding": binding,
        "clock_acquisition": clock,
        "hardware_qualified": False,
    }


def _workload_matches(study, case, binding, record, run_id):
    return (
        record.get("id") == run_id
        and record.get("voice_study") == binding
        and record.get("request") == _request(study, case).model_dump()
    )


def _study_transfer(voice, view, case, radio_settings, link_settings):
    record = view["record"]
    sender, receiver = case["direction"].split("_TO_")
    radio = view.get("radio") or {}
    radio_spec = (radio.get("plan") or {}).get("spec") or {}
    files = view["files"]
    encoded_id = (files["encoded"].get("manifest") or {}).get("artifact_id")
    applied = radio.get("applied_settings") or {}
    expected_radio = {**radio_settings.model_dump(), "ldro_enabled": ldro_enabled(radio_settings)}
    expected_link = link_settings.model_dump()
    if (
        (record.get("sender"), record.get("receiver")) != (sender, receiver)
        or radio.get("id") is None
        or radio.get("id") != record.get("radio_run_id")
        or radio.get("status") != "completed"
        or radio_spec.get("direction") != case["direction"]
        or radio_spec.get("security") != "aes128_gcm"
        or radio_spec.get("source") != "encoded_source"
        or radio_spec.get("message_bytes") != voice_matrix.EXPECTED_ENCODED_BYTES
        or not encoded_id
        or radio_spec.get("source_artifact_id") != encoded_id
        or any(
            applied.get(role, {}).get("radio") != expected_radio
            or applied.get(role, {}).get("link") != expected_link
            for role in ("A", "B")
        )
    ):
        return None, "The exact protected direction and applied settings are unavailable"
    try:
        transfer = voice_matrix._saved_radio_trace(
            voice.radio,
            record,
            "encoded_voice",
            radio["id"],
            voice_matrix.EXPECTED_ENCODED_BYTES,
            files,
        )
    except (AttributeError, KeyError, OSError, TypeError, ValueError) as exc:
        return None, f"Protected RF transfer evidence is unavailable: {exc}"
    return transfer, None


def _run_observation(study, case, view, voice):
    """Assess acquisition provenance alongside the general saved clip review."""
    record = view["record"]
    sender, receiver = case["direction"].split("_TO_")
    radio = view.get("radio") or {}
    files = view["files"]
    transfer, transfer_error = _study_transfer(voice, view, case, study.radio, study.link)
    reasons = [transfer_error] if transfer_error else []
    if (
        record.get("sample_count") != SAMPLES
        or any(files[kind].get("length_bytes") != 2 * SAMPLES for kind in ("source", "decoded"))
        or any(
            (files[kind].get("manifest") or {}).get("codec") != study.codec
            or (files[kind].get("manifest") or {}).get("frame_count") != 150
            for kind in ("encoded", "recovered")
        )
    ):
        reasons.append("The expected PCM and 150 Codec 2 frames are unavailable")
    stages = {stage["name"]: stage for stage in view["stages"]}
    required = {
        "encode": sender,
        "receiver_decode": receiver,
        "playback": receiver,
    }
    if case["source"] == "microphone":
        required = {"capture": sender, **required}
    timing_gaps = [
        name
        for name, role in required.items()
        if not _verified_local_timing(stages.get(name, {}), role)
    ]
    wait_stage = stages.get("sender_encoded_artifact_wait", {})
    wait = wait_stage.get("timing") or {}
    if (
        not _verified_local_timing(wait_stage, sender)
        or not _same_timing_node(record, sender, wait)
        or wait.get("radio_run_id") != radio.get("id")
        or wait.get("session_id") != radio.get("session_id")
        or wait.get("encoded_sha256") != files["encoded"].get("sha256")
    ):
        timing_gaps.append("sender_encoded_artifact_wait")
    if timing_gaps:
        reasons.append("Node-local timing is unavailable for " + ", ".join(timing_gaps))
    if not (record.get("cleanup") or {}).get("confirmed"):
        reasons.append("Voice run cleanup was not confirmed")
    source_verified = True
    if case["source"] == "microphone":
        capture_id = (record.get("jobs") or {}).get("source_audio")
        capture = stages.get("capture", {})
        try:
            if (
                not capture_id
                or capture.get("job_id") != capture_id
                or capture.get("status") != "completed"
                or (capture.get("provenance") or {}).get("verified") is not True
                or (voice.audio.get(capture_id).get("clip") or {}).get("pcm_sha256")
                != files["source"].get("sha256")
            ):
                raise ValueError("No matching attributed microphone capture")
            voice.audio.wav(capture_id)
        except (OSError, ValueError) as exc:
            source_verified = False
            reasons.append(str(exc))
    playback = voice_matrix._receiver_playback(view)
    if playback["verified"]:
        try:
            listening, reason = voice_matrix._receiver_listening(voice, record, playback["job_id"])
        except (OSError, ValueError) as exc:
            listening, reason = None, str(exc)
        if not listening or listening["heard"] != "heard":
            reasons.append(reason or "The operator heard no receiver playback")
    else:
        listening = None
        reasons.append(playback["reason"])
    return {
        "reasons": reasons,
        "acquisition_profile_verified": transfer_error is None,
        "radio_transfer": transfer,
        "host_timing": view.get("host_timing"),
        "source_verified": source_verified,
        "receiver_playback_verified": playback["verified"],
        "receiver_listening": listening,
        "historical_listening": record.get("listening"),
        "historical_playback_completed": record.get("playback_completed"),
        "evidence": f"/api/voice/runs/{record['id']}/inspection",
        "pcm_observations": {
            kind: {
                key: value
                for key, value in (files[kind].get("pcm") or {}).items()
                if key != "waveform"
            }
            for kind in ("source", "decoded")
        },
    }


def _verified_local_timing(stage, role):
    timing = stage.get("timing") or {}
    duration = timing.get("duration_us")
    return (
        stage.get("status") == "completed"
        and (stage.get("provenance") or {}).get("verified") is True
        and timing.get("role") == role
        and timing.get("basis") == "node_monotonic_us"
        and type(duration) is int
        and duration >= 0
    )


def _same_timing_node(record, role, timed_node):
    binding = (record.get("physical_bindings") or {}).get(role) or {}
    return all(
        isinstance(binding.get(key), str) and binding[key] and timed_node.get(key) == binding[key]
        for key in ("device_id", "boot_id", "connection_id")
    )


def _receiver_reassembly_stage(record, transfer):
    receiver = record["receiver"]
    transfer = transfer or {}
    observed = transfer.get("receiver_reassembly") or {}
    context, phase = observed.get("context") or {}, observed.get("phase") or {}
    node = (context.get("nodes") or {}).get(receiver) or {}
    duration = observed.get("reassembly_duration_us")
    start, end = phase.get("start_us"), phase.get("end_us")
    valid = (
        observed.get("assessment") == "verified"
        and context.get("receiver") == receiver
        and context.get("child_id") == record["radio_run_id"]
        and bool(transfer.get("session_id"))
        and context.get("session_id") == transfer["session_id"]
        and bool(transfer.get("source_and_recovered_sha256"))
        and observed.get("verified_sha256") == transfer["source_and_recovered_sha256"]
        and phase.get("clock_domain") == "receiver_boot_uptime_us"
        and _same_timing_node(record, receiver, node)
        and all(type(tick) is int for tick in (start, end, duration))
        and 0 <= start <= end
        and duration == end - start
    )
    reason = (
        None if valid else observed.get("reason") or "Exact receiver-local timing is unavailable"
    )
    return {
        "name": "receiver_reassembly",
        "status": "completed" if valid else "unavailable",
        "timing": {
            "basis": "node_monotonic_us" if valid else "unavailable",
            "role": receiver,
            "device_id": node.get("device_id"),
            "boot_id": node.get("boot_id"),
            "connection_id": node.get("connection_id"),
            "duration_us": duration if valid else None,
            "started_us": start if valid else None,
            "finished_us": end if valid else None,
            "reason": reason,
        },
    }


def _unavailable_latency(reason, evidence=None):
    return {
        "valid": False,
        "value_us": None,
        "uncertainty_us": None,
        "reason": reason,
        "evidence": evidence,
    }


AUDIO_ENDPOINTS = {
    "capture_start": ("capture", "source_audio", "capture", "sender", "source"),
    "playback_completion": ("playback", "playback", "play", "receiver", "decoded"),
}


def _delay_endpoint(voice, view, stage_name, job_key, action, role, manifest):
    record = view["record"]
    job_id = record["jobs"][job_key]
    stages = [stage for stage in view["stages"] if stage["name"] == stage_name]
    if (
        len(stages) != 1
        or stages[0]["job_id"] != job_id
        or not _verified_local_timing(stages[0], role)
    ):
        raise ValueError("No uniquely attributed controller stage for " + stage_name)
    stage = stages[0]
    binding = record["physical_bindings"][role]
    job = voice.audio.get(job_id)
    if (
        job["id"] != job_id
        or any(job["identity"][key] != binding[key] for key in ("device_id", "boot_id"))
        or any(stage["timing"][key] != binding[key] for key in ("device_id", "boot_id"))
        or binding["role"] != role
    ):
        raise ValueError("The audio controller stage belongs to another device or boot")
    phase, proof = voice_quality.controller_phase(voice.audio, job, action, binding, manifest)
    timing = stage["timing"]
    tick = timing["started_us" if action == "capture" else "finished_us"]
    if (
        stage["result"] != job["node_result"]["result"]
        or timing["timing_scope"] != proof["timing_scope"]
        or tick != phase.local_us
    ):
        raise ValueError("The inspected audio marker differs from the retained wire endpoint")
    return phase, proof


def _delay_endpoints(voice, view, row, *, active=False):
    record, files = view["record"], view["files"]
    if (
        (
            not active
            and (
                record.get("status") != "completed"
                or (record.get("cleanup") or {}).get("confirmed") is not True
            )
        )
        or not row["receiver_playback_verified"]
        or (view.get("encoded_integrity") or {}).get("verified") is not True
    ):
        raise ValueError(
            "Completed voice, exact encoded delivery and receiver playback are required"
        )
    bindings = record["physical_bindings"]
    sender, receiver = record["sender"], record["receiver"]
    if (
        set(bindings) != {"A", "B"}
        or bindings[sender]["device_id"] == bindings[receiver]["device_id"]
        or bindings[sender]["connection_id"] == bindings[receiver]["connection_id"]
    ):
        raise ValueError("Distinct sender and receiver connections are required")
    manifests = {kind: files[kind]["manifest"] for kind in files}
    for kind in ("source", "decoded"):
        file, manifest = files[kind], manifests[kind]
        if (
            file["available"] is not True
            or file["length_bytes"] != 2 * SAMPLES
            or manifest["length_bytes"] != file["length_bytes"]
            or manifest["sample_count"] != SAMPLES
            or manifest["format"] != "pcm_s16le_8000_mono"
            or manifest["sha256"] != file["sha256"]
        ):
            raise ValueError("Source and decoded PCM must match their saved manifests")
    if (
        manifests["encoded"]["source_artifact_id"] != manifests["source"]["artifact_id"]
        or manifests["decoded"]["source_artifact_id"] != manifests["recovered"]["artifact_id"]
    ):
        raise ValueError("Voice codec manifests do not link the capture to the recovered bytes")

    jobs = record["jobs"]
    for key, role, action, manifest in (
        ("codec", sender, "codec", manifests["source"]),
        ("decode", receiver, "decode", manifests["recovered"]),
    ):
        job = voice.audio.get(jobs[key])
        if (
            job["id"] != jobs[key]
            or job["action"] != action
            or job["status"] != "completed"
            or job["physical_binding"] != bindings[role]
            or job["source_manifest"] != manifest
        ):
            raise ValueError("Saved codec operation differs from its voice input and binding")

    source_id = jobs["source_audio"]
    if voice.audio.wav(source_id) != pcm_wav(voice.content(record["id"], "source"), SAMPLES):
        raise ValueError("The saved microphone WAV differs from the transmitted source PCM")
    markers, endpoint_evidence = {}, {}
    for marker, (stage, job_key, action, participant, kind) in AUDIO_ENDPOINTS.items():
        role = record[participant]
        markers[marker], endpoint_evidence[marker] = _delay_endpoint(
            voice, view, stage, job_key, action, role, manifests[kind]
        )
    clip_id = (
        record["id"]
        if record.get("voice04_clock_requested")
        else _digest(
            {
                "voice_run_id": record["id"],
                "case_id": row["case_id"],
                "plan_sha256": record["voice_study"]["plan_sha256"],
            }
        )
    )
    observation = VoiceObservation(clip_id=clip_id, sender_role=sender, **markers)
    return observation, endpoint_evidence


def read_continuous_observation(voice, voice_id, child_id):
    """Re-read original controller markers while the unkeyed RF session still owns the clock."""
    record, radio = voice.get(voice_id), voice.radio.get(child_id)
    if (
        record["status"] != "running"
        or record.get("voice04_clock_requested") is not True
        or record["radio_run_id"] != child_id
        or radio["status"] != "running"
        or radio["stage"] != "voice_playback"
        or radio.get("voice_unkeyed") is not True
        or radio["voice_reservation"] != {"voice_run_id": voice_id, "source_committed": True}
        or radio["physical_bindings"] != record["physical_bindings"]
        or not (radio.get("accounting") or {}).get("evidence_complete")
    ):
        raise ValueError("Original continuous voice observation is outside the owned RF handoff")
    view = voice._inspect_record(record)
    observation, _ = _delay_endpoints(
        voice,
        view,
        {
            "receiver_playback_verified": voice_matrix._receiver_playback(view)["verified"],
            "case_id": record["voice_study"]["case_id"],
        },
        active=True,
    )
    return observation


def _receipt_endpoint(voice, view, spec):
    stage, job_key, action, participant, kind = spec
    record = view["record"]
    job_id = record["jobs"].get(job_key)
    result = {"job_id": job_id, "phase": None, "endpoint_receipt": None}
    if job_id is None:
        return {**result, "reason": "No owned audio operation was started"}
    try:
        if action == "capture":
            job = voice.audio.get(job_id)
            manifest = job["node_result"]["result"]["artifact"]
            wav = voice.audio.wav(job_id)
            pcm = wav[-2 * SAMPLES :]
            if (
                wav != pcm_wav(pcm, SAMPLES)
                or hashlib.sha256(pcm).hexdigest() != manifest["sha256"]
            ):
                raise ValueError("The retained capture WAV differs from its PCM manifest")
        else:
            playback = voice_matrix._receiver_playback(view)
            if not playback["verified"]:
                raise ValueError(playback["reason"])
            file = view["files"][kind]
            manifest = file["manifest"]
            if file["available"] is not True or file["sha256"] != manifest["sha256"]:
                raise ValueError("The retained decoded PCM differs from its manifest")
        if (
            manifest["sample_count"] != SAMPLES
            or manifest["length_bytes"] != 2 * SAMPLES
            or manifest["format"] != "pcm_s16le_8000_mono"
        ):
            raise ValueError("The controller endpoint does not belong to a three-second PCM clip")
        phase, proof = _delay_endpoint(
            voice, view, stage, job_key, action, record[participant], manifest
        )
    except (KeyError, TypeError, OSError, ValueError) as exc:
        reason = (
            str(exc) if isinstance(exc, ValueError) else "Audio endpoint evidence is incomplete"
        )
        return {**result, "reason": reason}
    return {**result, "phase": phase.model_dump(), "endpoint_receipt": proof, "reason": None}


def _timing_receipt(voice, view, transfer):
    record = view["record"]
    study = record["voice_study"]
    protected_rf = None
    if transfer is not None:
        protected_rf = {
            key: transfer[key]
            for key in ("radio_run_id", "session_id", "wire_sha256", "source_and_recovered_sha256")
        }
        protected_rf["context"] = radio_clock_context(view["radio"]).model_dump()
    return {
        "policy": TIMING_RECEIPT_POLICY,
        "clock_domain": "node_boot_uptime_us",
        "voice_run_id": record["id"],
        "case_id": study["case_id"],
        "plan_sha256": study["plan_sha256"],
        "execution_outcome": record["status"],
        "finished_at": record["finished_at"],
        "cleanup_confirmed": (record.get("cleanup") or {}).get("confirmed") is True,
        "physical_bindings": record["physical_bindings"],
        "radio_run_id": record["radio_run_id"],
        "protected_rf": protected_rf,
        **{
            marker: _receipt_endpoint(voice, view, spec) for marker, spec in AUDIO_ENDPOINTS.items()
        },
    }


def retain_terminal_timing(voice, record):
    """Seal the attributed local endpoints in the same saved document as the terminal run."""
    try:
        view = voice._inspect_record(record)
        request = VoiceRunRequest.model_validate(record["request"])
        transfer, _ = _study_transfer(
            voice, view, record["voice_study"]["case"], request.radio, request.link
        )
        receipt = _timing_receipt(voice, view, transfer)
    except (sqlite3.Error, KeyError, OSError, TypeError, ValueError):
        return {"receipt_sha256": None, "receipt": None}
    return {"receipt_sha256": _digest(receipt), "receipt": receipt}


def _review_timing_custody(voice, view, transfer):
    """Read the original terminal receipt and recheck the retained sources."""
    record = view["record"]
    saved = record.get("voice_study_timing")
    receipt, digest = (
        (saved.get("receipt"), saved.get("receipt_sha256"))
        if isinstance(saved, dict)
        else (None, None)
    )
    status, reason = "unavailable", "The run has no sealed terminal audio timing receipt"
    if record["status"] == "running":
        reason = "Terminal audio timing is pending while acquisition is active"
    elif receipt is not None:
        try:
            if _digest(receipt) != digest or _timing_receipt(voice, view, transfer) != receipt:
                raise ValueError("Timing receipt or retained sources changed")
        except (sqlite3.Error, KeyError, OSError, TypeError, ValueError):
            reason = "The terminal timing receipt or its retained sources could not be verified"
        else:
            status, reason = "retained", None
    return {
        "status": status,
        "reason": reason,
        "receipt_sha256": digest,
        "receipt": receipt if status == "retained" else None,
    }


def _continuous_clock_custody(voice, record):
    """Return bounded provenance of an original completed or stopped clock archive."""
    unavailable = {
        "status": "unavailable",
        "reason": "The original continuous clock receipt is unavailable or mismatched",
    }
    receipt = record.get("voice04_clock")
    if record["status"] == "running" or not isinstance(receipt, dict):
        return unavailable
    try:
        epoch = receipt["calibration_id"]
        context = receipt["context"]
        case = record["voice_study"]["case_id"]
        if (
            context["run_id"] != record["radio_run_id"]
            or receipt["bindings"] != record["physical_bindings"]
        ):
            return unavailable
        stored = voice.store.db.execute(
            "SELECT c.state, c.snapshot, c.raw, c.companion, a.receipt "
            "FROM time02_supervised_captures c "
            "JOIN time02_install_acknowledgements a USING(calibration_id) "
            "WHERE c.calibration_id=? AND c.procedure_id=? AND c.case_id=?",
            (epoch, record["id"], case),
        ).fetchone()
        if stored is None:
            return unavailable
        state, snapshot, raw, companion, acknowledgements = stored
        originals = {
            "snapshot_sha256": snapshot,
            "archive_sha256": raw,
            "companion_sha256": companion,
            "install_acknowledgements_sha256": acknowledgements,
        }
        digests = {
            name: hashlib.sha256(data).hexdigest() if data is not None else None
            for name, data in originals.items()
        }
        if (
            state not in ("verified", "partial")
            or state != receipt["state"]
            or any(value != receipt[key] for key, value in digests.items())
        ):
            return unavailable
        observed = json.loads(snapshot)
        retirement = observed.get("protected_radio_retirement") or {}
        failure = observed.get("failure") or {}
    except (KeyError, TypeError, ValueError, sqlite3.Error):
        return unavailable
    return {
        "status": "retained",
        "state": state,
        "calibration_id": epoch,
        "case_id": case,
        "radio_run_id": context["run_id"],
        "session_id": context["session_id"],
        "clock_fence_confirmed": (record.get("cleanup") or {})
        .get("clock_fence", {})
        .get("confirmed")
        is True,
        "failure_reason": failure.get("reason"),
        "retirement_wire_sha256": retirement.get("wire_sha256"),
        **digests,
    }


def _saved_latency(voice, view, row):
    if row["source"] == "reference":
        return _unavailable_latency("Uploaded references have no microphone capture start")
    record = view["record"]
    child_id = record["radio_run_id"]
    transfer = row["radio_transfer"]
    try:
        observation, endpoints = _delay_endpoints(voice, view, row)
        radio = voice.radio.get(child_id)
        context = radio_clock_context(radio)
        bindings = record["physical_bindings"]
        if (
            radio["id"] != child_id
            or transfer["radio_run_id"] != child_id
            or transfer["status"] != "verified"
            or radio["status"] != "completed"
            or (radio.get("cleanup") or {}).get("confirmed") is not True
            or radio["physical_bindings"] != bindings
            or radio["wire_sha256"] != transfer["wire_sha256"]
            or transfer["session_id"] != context.session_id
            or transfer["source_and_recovered_sha256"] != view["files"]["encoded"]["sha256"]
        ):
            raise ValueError("Exact protected RF child or clock context changed")
    except ValueError as exc:
        return _unavailable_latency(str(exc))
    except (AttributeError, KeyError, OSError, TypeError):
        return _unavailable_latency("The saved audio endpoints or RF child evidence are incomplete")

    evidence = {
        "measurement": "capture_start_to_playback_completion",
        "timestamp_scope": "node_audio_operation_v1",
        "voice_run_id": record["id"],
        "case_id": row["case_id"],
        "plan_sha256": record["voice_study"]["plan_sha256"],
        "radio_run_id": child_id,
        "radio_wire_sha256": transfer["wire_sha256"],
        "encoded_sha256": transfer["source_and_recovered_sha256"],
        "context": context.model_dump(),
        "bindings": bindings,
        "markers": observation.model_dump(),
        "endpoint_receipts": endpoints,
    }
    from .time02_supervisor import project_stored_observation

    options = {}
    if record.get("voice04_clock_requested"):
        receipt = record.get("voice04_clock")
        if (
            not receipt
            or receipt.get("state") != "verified"
            or radio.get("clock_fence") != {"confirmed": True, "terminal_observation": "retained"}
        ):
            return _unavailable_latency(
                "The original continuous clock work or fence is unconfirmed"
            )
        retirement = receipt.get("protected_radio_retirement") or {}
        offset, length = (
            radio.get("voice_retirement_wire_offset"),
            retirement.get("wire_length_bytes"),
        )
        if (
            type(offset) is not int
            or offset < 0
            or type(length) is not int
            or not 0 < length <= 65536
        ):
            return _unavailable_latency("Original radio key retirement wire is unavailable")
        try:
            with voice.radio.content(child_id, "wire").open("rb") as wire:
                wire.seek(offset)
                original = wire.read(length)
            if len(original) != length or hashlib.sha256(original).hexdigest() != retirement.get(
                "wire_sha256"
            ):
                raise ValueError("Retirement bytes changed")
        except (OSError, ValueError):
            return _unavailable_latency("Original radio key retirement bytes failed verification")
        options["voice04_receipt"] = receipt
    try:
        projection = project_stored_observation(
            voice.store.db,
            child_id=child_id,
            observer_id=record["id"],
            kind="voice",
            observation=observation,
            context=context,
            bindings=bindings,
            **options,
        )
    except (sqlite3.Error, OSError):
        evidence["custody_rejection"] = "time02_custody_read_failed"
        return _unavailable_latency(
            "The locally retained TIME-02 custody could not be read", evidence
        )
    except ValueError as exc:
        reason = str(exc)
        if len(reason) <= 96 and reason.isidentifier():
            evidence["custody_rejection"] = reason
        return _unavailable_latency(
            "The exact locally retained TIME-02 observation is unavailable or mismatched", evidence
        )

    evidence.update(
        calibration_id=projection["calibration_id"],
        custody=projection["custody"],
        markers=projection["raw"],
        mapping_phases=projection["phases"],
    )
    if "handoff_review" in projection:
        evidence["handoff_review"] = projection["handoff_review"]
    if projection["valid"] is not True:
        return _unavailable_latency(projection["reason"], evidence)
    value = projection["capture_start_to_playback_completion_us"]
    uncertainty = projection["uncertainty_us"]
    if not all(
        type(number) in (int, float) and isfinite(number) and number >= 0
        for number in (value, uncertainty)
    ):
        return _unavailable_latency(
            "TIME-02 returned an incomplete interval or uncertainty", evidence
        )
    return {
        "valid": True,
        "value_us": value,
        "uncertainty_us": uncertainty,
        "reason": None,
        "evidence": evidence,
    }


def review(request: StudyReview, voice) -> dict:
    document = _checked_plan(request)
    study = request.study
    assignment = {row.case_id: row.run_id for row in request.runs}
    known_cases = {case["case_id"] for case in document["cases"]}
    if not assignment.keys() <= known_cases:
        raise ValueError("Each saved run must select a case in this voice study plan")

    coverage = voice_quality.ReferenceCoverage(
        study_id=study.study_id,
        configuration_id=study.configuration_id,
        references=[
            voice_quality.FixedReference.model_validate(
                reference.model_dump(exclude={"transcript", "microphone_instruction"})
            )
            for reference in study.references
        ],
        radio=study.radio,
        link=study.link,
    )
    references = {reference.reference_id: reference for reference in coverage.references}
    archived, reference_runs, microphone_runs, rows = {}, [], [], []
    for case in document["cases"]:
        run_id = assignment.get(case["case_id"])
        row = {
            **case,
            "run_id": run_id,
            "status": "missing",
            "reasons": ["No saved run assigned"],
            "one_way_latency": _unavailable_latency(
                "Uploaded references have no microphone capture start"
                if case["source"] == "reference"
                else "No verified saved acquisition for this case"
            ),
        }
        rows.append(row)
        if not run_id:
            continue
        try:
            view = voice.inspect(run_id)
        except (OSError, ValueError) as exc:
            row.update(status="unavailable", reasons=[str(exc)])
            continue
        record = view["record"]
        if not _workload_matches(study, case, _binding(document, case), record, run_id):
            row.update(
                status="mismatch",
                reasons=["The saved run is not bound to this study plan, case and request"],
            )
            continue
        try:
            row.update(_run_observation(study, case, view, voice))
        except (OSError, ValueError) as exc:
            row["reasons"] = [str(exc)]
        row.update(
            status="incomplete",
            created_at=record.get("created_at"),
            finished_at=record.get("finished_at"),
        )
        if case["source"] == "microphone" and (
            record.get("voice_study_timing_required") or "voice_study_timing" in record
        ):
            row["timing_custody"] = _review_timing_custody(voice, view, row.get("radio_transfer"))
        if record.get("voice04_clock_requested"):
            row["continuous_clock_custody"] = _continuous_clock_custody(voice, record)
        if not row.get("acquisition_profile_verified") or not row.get("source_verified"):
            row["status"] = "excluded"
            continue
        if case["source"] == "reference":
            reference_run = voice_quality.ReferenceCase(
                reference_id=case["reference_id"],
                direction=case["direction"],
                repetition=case["repetition"],
                run_id=run_id,
            )
            finding = voice_quality.reference_finding(
                coverage, references[case["reference_id"]], reference_run, view
            )
            if finding["mismatched_fields"]:
                row.update(
                    status="mismatch", reference_mismatched_fields=finding["mismatched_fields"]
                )
                row["reasons"].append("The saved reference evidence differs from the declared clip")
                continue
            if finding["missing_fields"]:
                row.update(status="excluded", reference_missing_fields=finding["missing_fields"])
                row["reasons"].append("The saved reference identity or evidence is incomplete")
                continue
            reference_runs.append(reference_run)
        else:
            microphone_runs.append(run_id)
        reassembly = _receiver_reassembly_stage(record, row.get("radio_transfer"))
        if reassembly["status"] != "completed":
            row["reasons"].append("Receiver reassembly timing is unavailable")
        row["one_way_latency"] = _saved_latency(voice, view, row)
        custody = row.get("timing_custody")
        if row["one_way_latency"]["valid"] and custody and custody["status"] != "retained":
            row["one_way_latency"] = _unavailable_latency(custody["reason"])
        archived[run_id] = {
            **view,
            "stages": [*view["stages"], reassembly],
            "record": {
                **record,
                "playback_completed": row.get("receiver_playback_verified", False),
                "listening": row.get("receiver_listening")
                or {"heard": "not_checked", "notes": "", "recorded_at": None},
            },
            "one_way_latency": row["one_way_latency"],
        }

    saved_review = voice_quality.review(
        voice_quality.Review(
            run_ids=microphone_runs,
            seed=study.seed,
            ratings=request.ratings,
            reference_coverage=coverage.model_copy(update={"cases": reference_runs}),
        ),
        archived.__getitem__,
    )
    reference_findings = {
        row["run_id"]: row for row in saved_review["reference_coverage"]["cases"] if row["run_id"]
    }
    review_results = {row["run_id"]: row for row in saved_review["runs"]}
    for row in rows:
        if row["status"] != "incomplete":
            continue
        run_id = row["run_id"]
        if finding := reference_findings.get(run_id):
            row["reasons"].extend(finding["reasons"])
        if not (details := review_results.get(run_id)):
            row["reasons"].append("Verified encoded and PCM evidence is incomplete")
        elif not details["paired_listeners"]:
            row["reasons"].append("No listener rated both clips")
        row["reasons"] = list(dict.fromkeys(row["reasons"]))
        row["paired_listeners"] = details["paired_listeners"] if details else []
        if not row["reasons"]:
            row["status"] = "reviewed"

    valid = sum(row["one_way_latency"]["valid"] for row in rows)
    return {
        "plan": document,
        "cases": rows,
        "reviewed_case_count": sum(row["status"] == "reviewed" for row in rows),
        "listening_review": saved_review,
        "one_way_latency": {
            "valid": valid > 0,
            "value_us": None,
            "uncertainty_us": None,
            "reason": None if valid else "No microphone case has a verified TIME-02 interval",
            "valid_case_count": valid,
            "microphone_case_count": sum(row["source"] == "microphone" for row in rows),
        },
        "hardware_qualified": False,
    }
