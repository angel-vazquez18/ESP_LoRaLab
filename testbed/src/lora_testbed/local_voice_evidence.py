"""Read-only measurements and verified artifacts for one saved VOICE-01 case."""

import io
import wave
from hashlib import sha256

from pydantic import TypeAdapter

from . import audio_contract_v2, codec_contract_v2, v2
from .control_v2 import UUID
from .local_reference_evidence import _actual_terminals

_ID = TypeAdapter(UUID)

ACTIONS = {
    "C1": {"capture": "capture", "playback": "play"},
    "C2": {"capture": "capture", "codec": "codec", "playback": "play"},
    "C3": {"source_upload": "upload", "codec": "codec", "playback": "play"},
    "C4": {
        "controlled_cancel": "capture",
        "recovery_capture": "capture",
        "recovery_playback": "play",
    },
}
COUNTS = (
    "sample_rate_hz",
    "samples_requested",
    "samples_completed",
    "frames_completed",
    "dma_frames",
    "underflows",
    "overflows",
)


def _counter(value):
    return value if type(value) is int and value >= 0 else None


def _operation_map(case, measurements):
    if case["group"] in ("C1", "C2"):
        source = case.get("capture_evidence") or {}
        jobs = {stage: source[stage] for stage in ACTIONS[case["group"]] if source.get(stage)}
        reported = measurements.get("jobs")
        if reported is not None:
            expected = {
                ACTIONS[case["group"]][stage]: identifier for stage, identifier in jobs.items()
            }
            if reported != expected:
                raise ValueError("Saved audio operations differ from the attached case")
    else:
        jobs = case.get("audio_jobs") or {}
        if measurements.get("jobs", jobs) != jobs:
            raise ValueError("Saved audio operations differ from the executed case")
    if set(jobs) - set(ACTIONS[case["group"]]) or len(set(jobs.values())) != len(jobs):
        raise ValueError("Saved audio operation labels or identifiers are ambiguous")
    return jobs


def _job(audio, identifier, action, binding):
    identifier = _ID.validate_python(identifier, strict=True)
    upload = action == "upload"
    record = (audio.artifacts if upload else audio).get(identifier)
    identity = record["identity"]
    if (
        record["id"] != identifier
        or record["status"] not in ("completed", "failed", "cancelled", "interrupted")
        or record["role"] != binding["role"]
        or record["physical_binding"] != binding
        or any(identity[key] != binding[key] for key in ("device_id", "boot_id"))
        or record["direction" if upload else "action"] != action
    ):
        raise ValueError("Saved operation does not match the case action and exact device binding")
    return record


def _stage(label, job=None, terminal=None):
    result = (terminal or {}).get("result") or {}
    start, end, elapsed = (
        _counter(result.get(key)) for key in ("started_us", "finished_us", "duration_us")
    )
    timing_scope = result.get("timing_scope")
    if result.get("kind") in ("audio.capture", "audio.play") and (
        audio_contract_v2.controller_window(result) is None
    ):
        start, end, timing_scope = None, None, None
    return {
        "stage": label,
        "status": (terminal or {}).get("status") or (job or {}).get("status") or "unavailable",
        "job_id": job["id"] if job else None,
        "job_status": job["status"] if job else None,
        "cleanup_confirmed": (job.get("cleanup_details") or {}).get("confirmed") if job else None,
        "error_code": ((terminal or {}).get("error") or {}).get("code"),
        "operation_id": (terminal or {}).get("operation_id") or (job or {}).get("operation_id"),
        "duration_us": elapsed,
        "timing_scope": timing_scope,
        "started_us": start,
        "finished_us": end,
        "time_basis": (
            "node_monotonic_us"
            if start is not None and end is not None
            else "node_reported_operation_duration_us"
            if elapsed is not None
            else None
        ),
        **{field: _counter(result.get(field)) for field in COUNTS},
        "memory": result.get("memory") if label == "decode" else None,
        "phase_us": {
            field: result[field]
            for field in ("setup_us", "conversion_us", "codec_us", "finalize_us")
            if _counter(result.get(field)) is not None
        },
        "reason": None if terminal else "No bound device terminal metadata was retained",
    }


def _terminal_map(job, label, documents):
    if label == "codec":
        return {
            action: terminal
            for action in ("encode", "decode")
            if (terminal := job.get("codec_operations", {}).get(action))
            and terminal.get("status") in ("completed", "cancelled", "failed")
        }
    terminal = job.get("node_result")
    if label == "controlled_cancel" and terminal is None:
        candidates = [
            entry["cancelled_capture_result"]
            for entry in documents
            if isinstance(entry.get("cancelled_capture_result"), dict)
            and entry["cancelled_capture_result"].get("operation_id") == job["operation_id"]
        ]
        terminal = candidates[0] if len(candidates) == 1 else None
    return {label: terminal} if terminal else {}


def _checked_terminals(audio, job, label, binding, documents):
    terminals = _terminal_map(job, label, documents)
    mapped = {terminal["operation_id"]: terminal for terminal in terminals.values()}
    if not terminals or len(mapped) != len(terminals) or job.get("evidence_error"):
        return {}
    _actual_terminals(audio, job, mapped, binding)
    if label == "codec":
        for action, terminal in terminals.items():
            schema = (
                codec_contract_v2.Result if action == "encode" else codec_contract_v2.DecodeResult
            )
            schema.model_validate(terminal["result"])
    elif (result := terminals[label].get("result")) is not None and not (
        result.get("kind") == f"audio.{job['action']}"
        and result.get("artifact_id") == job["artifact_id"]
    ):
        raise ValueError("Audio result does not match the saved operation and artifact")
    return terminals


def _pcm(manifest, wav):
    with wave.open(io.BytesIO(wav), "rb") as reader:
        if (reader.getnchannels(), reader.getsampwidth(), reader.getframerate()) != (1, 2, 8000):
            raise ValueError("Saved WAV format differs from the procedure")
        pcm = reader.readframes(reader.getnframes())
    if (
        manifest["format"] != "pcm_s16le_8000_mono"
        or len(pcm) != manifest["length_bytes"]
        or len(pcm) != 2 * manifest["sample_count"]
        or sha256(pcm).hexdigest() != manifest["sha256"]
    ):
        raise ValueError("Saved WAV bytes differ from the committed PCM")
    return pcm


def _bounded_transfer(audio, identifier, length):
    identifier = _ID.validate_python(identifier, strict=True)
    if type(length) is not int or not 0 < length <= 48000:
        raise ValueError("Saved transfer size is outside the local audio case")
    if (audio.artifacts.directory / f"{identifier}.bin").stat().st_size != length:
        raise ValueError("Saved transfer size differs from its audio manifest")


def _validated_download(audio, entry, binding):
    _bounded_transfer(audio, entry["transfer_id"], entry["manifest"]["length_bytes"])
    transfer = audio.artifacts.get(_ID.validate_python(entry["transfer_id"], strict=True))
    if (
        not entry["verified"]
        or transfer["direction"] != "download"
        or transfer["status"] != "completed"
        or transfer["physical_binding"] != binding
        or transfer["manifest"] != entry["manifest"]
    ):
        raise ValueError("Saved codec stage has no matching bound download")


def _codec_artifacts(audio, codec, binding, terminals, source, playback):
    entries = codec["codec_artifacts"]
    if (
        not source
        or codec["verified_roundtrip"] is not True
        or set(terminals) != {"encode", "decode"}
        or any(terminal["status"] != "completed" for terminal in terminals.values())
        or codec["source_manifest"] != source
        or entries["source"]["manifest"] != source
    ):
        raise ValueError("Saved codec stages do not match the selected source")
    for action, previous, output in (
        ("encode", "source", "encoded"),
        ("decode", "encoded", "decoded"),
    ):
        result = terminals[action]["result"]
        expected = entries[previous]["manifest"]
        if (
            result["source_artifact_id"] != expected["artifact_id"]
            or result["source_sha256"] != expected["sha256"]
            or result["artifact"] != entries[output]["manifest"]
        ):
            raise ValueError("Saved codec chain does not preserve the source and output manifests")
    if playback and playback["source_manifest"] != entries["decoded"]["manifest"]:
        raise ValueError("Saved playback did not use the selected decoded artifact")
    files = {}
    for name, stage, as_wav in (
        ("source.wav", "source", True),
        ("encoded.codec2", "encoded", False),
        ("decoded.wav", "decoded", True),
    ):
        entry = entries[stage]
        _validated_download(audio, entry, binding)
        data = audio.codec_content(codec["id"], stage, as_wav=as_wav)
        if as_wav:
            _pcm(entry["manifest"], data)
        files[name] = (data, stage, as_wav)
    return files


def _recovery_resources(documents, binding):
    commands, snapshots = set(), {}
    for document in documents:
        wire = document.get("record") or {}
        key = (wire.get("command_id"), wire.get("command_seq"))
        if (
            document.get("direction") == "host_to_node"
            and wire.get("name") == "status.get"
            and wire.get("target_boot_id") == binding["boot_id"]
        ):
            commands.add(key)
        result = wire.get("result") or {}
        if (
            document.get("direction") != "node_to_host"
            or key not in commands
            or wire.get("ok") is not True
            or wire.get("device_id") != binding["device_id"]
            or wire.get("boot_id") != binding["boot_id"]
            or result.get("node_role") != binding["role"]
            or result.get("state") != "idle"
            or result.get("operation_id") is not None
            or (uptime := _counter(result.get("uptime_us"))) is None
        ):
            continue
        snapshots[key] = {
            "uptime_us": uptime,
            "memory": v2.Memory.model_validate(result["memory"]).model_dump(),
        }
    if len(snapshots) < 2:
        return None
    ordered = list(snapshots.values())
    if ordered[-1]["uptime_us"] < ordered[0]["uptime_us"]:
        return None
    return {
        "scope": "node_local_idle_status_snapshots_not_peak",
        "before": ordered[0],
        "after": ordered[-1],
    }


def project(audio, run, case, *, evidence=(), include_files=False):
    """Project only owned audio jobs and immutable evidence for a selected saved case."""
    if (
        run.get("catalog_id") != "VOICE-01"
        or case.get("group") not in ACTIONS
        or [row for row in run["cases"] if row["id"] == case["id"]] != [case]
    ):
        raise ValueError("Select an exact saved VOICE-01 case")
    measurements = case.get("measurements") or {}
    binding = measurements.get("physical_binding") or run.get("physical_bindings", {}).get(
        case["role"]
    )
    valid_binding = (
        binding
        and binding.get("role") == case["role"]
        and all(binding.get(key) for key in ("device_id", "boot_id", "connection_id"))
    )
    documents = [
        row["document"]
        for row in evidence
        if row.get("case_id") == case["id"] and isinstance(row.get("document"), dict)
    ]
    records, terminals, stages, artifacts, files, reasons = {}, {}, [], [], {}, []

    def add(name, data, job, artifact_stage=None, as_wav=True):
        url = f"/api/audio/operations/{job['id']}"
        url += "/wav" if artifact_stage is None else f"/artifacts/{artifact_stage}"
        if artifact_stage is not None and as_wav:
            url += "?as_wav=true"
        artifacts.append(
            {
                "name": name,
                "bytes": len(data),
                "sha256": sha256(data).hexdigest(),
                "url": url,
                "format": "wav" if as_wav else "codec2_3200",
                "job_id": job["id"],
            }
        )
        if include_files:
            files[name] = data

    try:
        ids = _operation_map(case, measurements) if valid_binding else {}
    except (KeyError, TypeError, ValueError) as exc:
        reasons.append(str(exc))
        ids = {}
    if not valid_binding:
        reasons.append("No exact saved device, boot and connection for this case")
    for label, action in ACTIONS[case["group"]].items():
        if identifier := ids.get(label):
            try:
                records[label] = job = _job(audio, identifier, action, binding)
                if action != "upload":
                    terminals[label] = _checked_terminals(audio, job, label, binding, documents)
            except (KeyError, OSError, TypeError, ValueError):
                reasons.append(f"{label}: exact job or terminal provenance is unavailable")
        for stage in ("encode", "decode") if action == "codec" else (label,):
            stages.append(_stage(stage, records.get(label), terminals.get(label, {}).get(stage)))

    source = capture_quality = None
    capture_label = "recovery_capture" if case["group"] == "C4" else "capture"
    playback = records.get("playback") or records.get("recovery_playback")
    if (capture := records.get(capture_label)) and terminals.get(capture_label):
        try:
            source = terminals[capture_label][capture_label]["result"]["artifact"]
            _bounded_transfer(audio, capture["transfer_id"], source["length_bytes"])
            data = audio.wav(capture["id"])
            _pcm(source, data)
            if case["group"] != "C2" and playback and playback["source_manifest"] != source:
                raise ValueError("Saved playback source differs")
            add("recovery.wav" if case["group"] == "C4" else "capture.wav", data, capture)
            clip = capture.get("clip") or {}
            capture_quality = {
                field: clip.get(field)
                for field in (
                    "sample_count",
                    "sample_rate_hz",
                    "duration_s",
                    "peak_abs",
                    "rms",
                    "clipped_samples",
                    "all_zero",
                    "near_silence",
                    "signal_warning",
                )
            }
        except (KeyError, OSError, TypeError, ValueError, wave.Error):
            reasons.append("The bound capture WAV or playback source could not be verified")
            source = None
    if (upload := records.get("source_upload")) and upload["status"] == "completed":
        try:
            manifest = upload["manifest"]
            _bounded_transfer(audio, upload["id"], manifest["length_bytes"])
            content = audio.artifacts.content(upload["id"])
            if manifest["length_bytes"] != 48000:
                raise ValueError("Reference source length differs")
            if sha256(content.read_bytes()).hexdigest() != manifest["sha256"]:
                raise ValueError("Reference source digest differs")
            source = manifest
        except (KeyError, OSError, TypeError, ValueError):
            reasons.append("The bound reference upload could not be verified")

    if (codec := records.get("codec")) and terminals.get("codec"):
        try:
            verified = _codec_artifacts(audio, codec, binding, terminals["codec"], source, playback)
            for name, (data, stage, as_wav) in verified.items():
                if case["group"] != "C2" or stage != "source":
                    add(name, data, codec, stage, as_wav)
        except (KeyError, OSError, TypeError, ValueError, wave.Error):
            reasons.append(
                "The bound source, encoded or decoded codec artifact could not be verified"
            )

    observed = sum(row["duration_us"] is not None for row in stages)
    expected = sum(row["stage"] != "source_upload" for row in stages)
    if observed != expected:
        reasons.append("One or more device stage durations are unavailable")
    resources = None
    if valid_binding and case["group"] == "C4" and case.get("cleanup_verified") is True:
        try:
            resources = _recovery_resources(documents, binding)
        except (AttributeError, KeyError, TypeError, ValueError):
            reasons.append("The idle resource snapshots could not be verified")
    cancel_latency = measurements.get("cancel_latency_ms")
    return {
        "status": "available"
        if observed == expected and not reasons
        else "partial"
        if observed or artifacts
        else "unavailable",
        "group": case["group"],
        "physical_binding": binding if valid_binding else None,
        "stages": stages,
        "artifacts": artifacts,
        "capture_quality": capture_quality,
        "resources": resources,
        "cancel_latency_ms": cancel_latency
        if type(cancel_latency) in (int, float) and "controlled_cancel" in terminals
        else None,
        "instrument": {"sample_rate_hz": None, "onset_us": None},
        "reasons": reasons,
        "hardware_qualified": False,
    }, files
