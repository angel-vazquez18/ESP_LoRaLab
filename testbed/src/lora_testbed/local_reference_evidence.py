"""Read-only linkage of a saved VOICE-01 C3 reference to its listening observation."""

import json
from datetime import datetime
from hashlib import sha256

from pydantic import TypeAdapter, ValidationError

from . import codec_contract_v2, local_voice
from .control_v2 import UUID
from .voice_matrix import EXPECTED_ENCODED_BYTES, EXPECTED_SAMPLES

_JOB_ID = TypeAdapter(UUID)


def _time(value):
    try:
        stamp = datetime.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("Audio evidence timestamp is invalid") from exc
    if stamp.utcoffset() is None:
        raise ValueError("Audio evidence timestamp lacks a time zone")
    return stamp


def _jobs(run, case):
    _JOB_ID.validate_python(run["id"], strict=True)
    request = run["request"]
    role, reference, repetition = case["role"], case["reference_id"], case["repetition"]
    selected = request["voice_reference_ids"]
    if (
        run["catalog_id"] != "VOICE-01"
        or request["catalog_id"] != "VOICE-01"
        or case["group"] != "C3"
        or case["driver"] != "local_voice_reference"
        or (request["groups"] is not None and "C3" not in request["groups"])
        or role not in request["roles"]
        or role not in ("A", "B")
        or type(repetition) is not int
        or not 1 <= repetition <= request["repetitions"]
        or not isinstance(selected, list)
        or not 1 <= len(selected) <= 3
        or selected.count(reference) != 1
        or case["variant"] != f"reference_codec_and_playback_{selected.index(reference) + 1}"
        or [c for c in run["cases"] if c["id"] == case["id"]] != [case]
    ):
        raise ValueError("Case does not identify the selected VOICE-01 C3 reference repetition")
    measurement = case["measurements"]
    jobs = measurement["jobs"]
    if (
        case["status"] != "completed"
        or case["cleanup_verified"] is not True
        or case["sample_count"] != EXPECTED_SAMPLES
        or measurement["reference_id"] != reference
        or measurement["physical_listening"] != "pending"
        or jobs != case["audio_jobs"]
        or set(jobs) != {"source_upload", "codec", "playback"}
        or len(set(jobs.values())) != 3
    ):
        raise ValueError(
            "Completed reference jobs, cleanup or original measurement are unavailable"
        )
    for job_id in jobs.values():
        _JOB_ID.validate_python(job_id, strict=True)
    if any(
        set(jobs.values()).intersection(other.get("audio_jobs", {}).values())
        for other in run["cases"]
        if other["id"] != case["id"] and isinstance(other.get("audio_jobs"), dict)
    ):
        raise ValueError("Another case uses the same reference operation")
    return jobs


def _actual_terminals(audio, job, terminals, binding):
    # NodeAudio writes at most 1 MiB per job. Only open its canonical UUID trace.
    count = job["wire_bytes"]
    if type(count) is not int or not 0 < count <= 1048576:
        raise ValueError("Invalid saved audio wire length")
    with (audio.directory / f"{_JOB_ID.validate_python(job['id'], strict=True)}.ndjson").open(
        "rb"
    ) as source:
        wire = source.read(count + 1)
    if len(wire) != count or sha256(wire).hexdigest() != job["evidence_sha256"]:
        raise ValueError("Saved audio wire trace failed its length or hash check")
    bound = {}
    for line in wire.splitlines():
        row = json.loads(line)
        if row["direction"] != "node_event" or row["record"].get("name") != "operation.result":
            continue
        event = row["record"]
        data = event["data"]
        operation = data["operation_id"]
        if operation in terminals:
            if operation in bound or (event["device_id"], event["boot_id"], event["node_role"]) != (
                binding["device_id"],
                binding["boot_id"],
                binding["role"],
            ):
                raise ValueError(
                    "Audio terminal is duplicated or belongs to another device or boot"
                )
            bound[operation] = data
    if bound != terminals:
        raise ValueError("Saved audio terminal differs from the bound wire event")


def _artifacts(audio, codec, upload, case, reference_pcm):
    saved = case["measurements"]["codec_manifests"]
    entries = codec["codec_artifacts"]
    if (
        set(saved) != {"source", "encoded", "decoded"}
        or set(entries) != set(saved)
        or codec["verified_roundtrip"] is not True
        or codec["source_manifest"] != saved["source"]
    ):
        raise ValueError("Saved reference codec stages are incomplete")
    for stage, entry in entries.items():
        expected_size = EXPECTED_ENCODED_BYTES if stage == "encoded" else EXPECTED_SAMPLES * 2
        transfer_id = _JOB_ID.validate_python(entry["transfer_id"], strict=True)
        transfer = audio.artifacts.get(transfer_id)
        if (
            entry["manifest"] != saved[stage]
            or transfer["id"] != transfer_id
            or transfer["physical_binding"] != codec["physical_binding"]
            or transfer["direction"] != "download"
            or transfer["manifest"] != saved[stage]
            or (audio.artifacts.directory / f"{transfer_id}.bin").stat().st_size != expected_size
        ):
            raise ValueError("Codec stage differs from its bound download")
        data = audio.codec_content(codec["id"], stage)
        if stage == "source" and data != reference_pcm:
            raise ValueError("Saved codec stage differs from the reference PCM or frame geometry")
    if (
        upload["artifact_id"] != saved["source"]["artifact_id"]
        or upload["manifest"] != saved["source"]
        or upload["direction"] != "upload"
        or (audio.artifacts.directory / f"{upload['id']}.bin").stat().st_size != len(reference_pcm)
        or audio.artifacts.content(upload["id"]).read_bytes() != reference_pcm
    ):
        raise ValueError("Uploaded artifact differs from the selected reference")
    operations = codec["codec_operations"]
    for action, input_stage, output_stage, model in (
        ("encode", "source", "encoded", codec_contract_v2.Result),
        ("decode", "encoded", "decoded", codec_contract_v2.DecodeResult),
    ):
        terminal = operations[action]
        result = model.model_validate(terminal["result"])
        if (
            terminal["status"] != "completed"
            or terminal["error"] is not None
            or result.frames_completed != 150
            or result.source_sha256 != saved[input_stage]["sha256"]
            or result.source_artifact_id != saved[input_stage]["artifact_id"]
            or result.artifact is None
            or result.artifact.model_dump() != saved[output_stage]
        ):
            raise ValueError(
                "Codec completion does not link the uploaded, encoded and decoded artifacts"
            )
    if operations["encode"]["operation_id"] == operations["decode"]["operation_id"]:
        raise ValueError("Encode and decode share a terminal operation ID")
    _actual_terminals(
        audio, codec, {t["operation_id"]: t for t in operations.values()}, codec["physical_binding"]
    )
    return saved


def reference_listening(run, case, audio, resolve_reference):
    """Resolve the exact saved playback. Pass the read-only VoiceRuns.reference resolver."""
    view = {
        "status": "unavailable",
        "reason": None,
        "playback_id": None,
        "listening": None,
        "assessment": "inconclusive",
        "hardware_qualified": False,
    }
    try:
        jobs = _jobs(run, case)
        binding = run["physical_bindings"][case["role"]]
        codec, played, _ = audio.verify_playback_link(jobs["codec"], jobs["playback"], "decoded")
        upload = audio.artifacts.get(jobs["source_upload"])
        for name, job in (("source_upload", upload), ("codec", codec), ("playback", played)):
            if (
                job["id"] != jobs[name]
                or job["status"] != "completed"
                or job["error"]
                or job["role"] != case["role"]
                or binding["role"] != case["role"]
                or job["physical_binding"] != binding
                or not binding["connection_id"]
                or any(job["identity"][key] != binding[key] for key in ("device_id", "boot_id"))
            ):
                raise ValueError(
                    "Saved operations do not share the case's device, boot and USB connection"
                )
        producer = run["source_sha256"]["testbed/src/lora_testbed/node_audio.py"]
        for job, action in ((codec, "codec"), (played, "play")):
            if (
                job["action"] != action
                or job["sample_count"] != EXPECTED_SAMPLES
                or job["evidence_error"]
                or job["cleanup_details"]["confirmed"] is not True
                or job["host_source_sha256"] != producer
                or job["host_sources"]["node_audio.py"] != producer
            ):
                raise ValueError("Audio action, producer provenance or terminal cleanup differs")
        if not (
            _time(run["created_at"])
            <= _time(upload["created_at"])
            <= _time(upload["finished_at"])
            <= _time(codec["created_at"])
            <= _time(codec["finished_at"])
            <= _time(played["created_at"])
            <= _time(played["finished_at"])
        ):
            raise ValueError("Upload, codec and playback are out of order")
        if run.get("finished_at") and _time(played["finished_at"]) > _time(run["finished_at"]):
            raise ValueError("Playback finished after the selected procedure run")
        reference, pcm = resolve_reference(local_voice.request_for(case))
        if reference["id"] != case["reference_id"] or reference["sample_count"] != EXPECTED_SAMPLES:
            raise ValueError("Stored reference does not identify the selected three-second clip")
        saved = _artifacts(audio, codec, upload, case, pcm)
        terminal = played["node_result"]
        output = terminal["result"]
        link = [
            entry
            for entry in codec["playback_observations"]
            if entry["stage"] == "decoded" and entry["operation_id"] == played["id"]
        ]
        if (
            len(link) != 1
            or link[0]["node_result"] != terminal
            or not _time(played["finished_at"])
            <= _time(link[0]["linked_at"])
            <= _time(codec["updated_at"])
            or link[0]["artifact_id"] != saved["decoded"]["artifact_id"]
            or terminal["operation_id"] != played["operation_id"]
            or terminal["status"] != "completed"
            or terminal["error"] is not None
            or output["kind"] != "audio.play"
            or output["artifact_id"] != saved["decoded"]["artifact_id"]
            or output["sample_rate_hz"] != 8000
            or output["samples_requested"] != EXPECTED_SAMPLES
            or output["samples_completed"] != EXPECTED_SAMPLES
            or output["dma_completed"] is not True
            or output["underflows"] != 0
            or output.get("overflows", 0) != 0
        ):
            raise ValueError("Decoded reference lacks its linked completed playback operation")
        _actual_terminals(audio, played, {played["operation_id"]: terminal}, binding)
        # The link captured the then-current note. Listening can be recorded later on the playback.
        listening = played["listening"]
        heard, notes, stamp = listening["heard"], listening["notes"], listening["recorded_at"]
        if (
            heard not in ("not_checked", "heard", "not_heard")
            or not isinstance(notes, str)
            or len(notes) > 1000
        ):
            raise ValueError("Saved listening observation has an invalid outcome or notes")
        if stamp is not None and not _time(played["finished_at"]) <= _time(stamp) <= _time(
            played["updated_at"]
        ):
            raise ValueError("Listening timestamp is outside the completed playback record")
        if heard != "not_checked" and stamp is None:
            raise ValueError("Listening observation lacks a recorded time")
        view.update(
            listening={"heard": heard, "notes": notes, "recorded_at": stamp},
            playback_id=played["id"],
            reference_id=reference["id"],
            role=case["role"],
            repetition=case["repetition"],
            reference_wav_sha256=reference["sha256"],
            source_pcm_sha256=saved["source"]["sha256"],
            decoded_pcm_sha256=saved["decoded"]["sha256"],
        )
        if heard == "not_checked":
            view.update(
                status="pending", reason="Playback completed and operator listening is pending"
            )
        else:
            view.update(
                status="observed",
                assessment="pass" if heard == "heard" else "fail",
                reason=None if heard == "heard" else "Operator reported no audible playback",
            )
    except (
        ValidationError,
        OSError,
        KeyError,
        TypeError,
        AttributeError,
        IndexError,
        RuntimeError,
    ):
        view["reason"] = (
            "Required saved reference, operation, trace or typed evidence is unavailable"
        )
    except ValueError as exc:
        view["reason"] = str(exc)
    return view
