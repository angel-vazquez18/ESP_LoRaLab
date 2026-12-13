"""Immutable private sidecars for supplied instrument traces."""

import base64
import binascii
import hashlib
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from . import local_voice_instrument
from .session_keys import require_public_metadata

MAX_UPLOAD_BYTES = local_voice_instrument.MAX_TRACE_BYTES * 4 // 3 + 16_384
MAX_TRACES_PER_CASE = 8


def _case_dir(root: Path, run, case):
    key = hashlib.sha256(f"{run['id']}/{case['id']}".encode()).hexdigest()
    directory = root / "private_voice_instrument" / key
    if not directory.resolve().is_relative_to(root.resolve()):
        raise ValueError("The trace sidecar directory is outside the private data store")
    return directory


def decode_upload(raw):
    document = json.loads(raw)
    if not isinstance(document, dict) or set(document) != {"metadata", "trace_b64"}:
        raise ValueError("Supply exactly the trace metadata and its base64-encoded bytes")
    encoded = document["trace_b64"]
    if not isinstance(encoded, str):
        raise ValueError("The encoded trace must be text")
    try:
        decoded = base64.b64decode(encoded, validate=True)
    except (ValueError, UnicodeError, binascii.Error):
        raise ValueError("The trace encoding is invalid") from None
    return local_voice_instrument.TraceMetadata.model_validate(document["metadata"]), decoded


def save(root, run, case, audio, raw):
    metadata, trace = decode_upload(raw)
    receipt, _ = local_voice_instrument.validate(run, case, audio, metadata, trace)
    require_public_metadata(receipt)
    directory = _case_dir(root, run, case)
    directory.parent.mkdir(mode=0o700, exist_ok=True)
    directory.mkdir(mode=0o700, exist_ok=True)
    location = directory / f"{receipt['evidence_id']}.json"
    envelope = {
        "receipt": receipt,
        "trace_b64": base64.b64encode(trace).decode("ascii"),
    }
    content = json.dumps(envelope, sort_keys=True, separators=(",", ":")).encode()
    if not location.exists() and len(list(directory.glob("*.json"))) >= MAX_TRACES_PER_CASE:
        raise ValueError("This case already has eight retained instrument traces")
    with NamedTemporaryFile(dir=directory, delete=False) as staged:
        temporary = Path(staged.name)
        try:
            staged.write(content)
            staged.flush()
            try:
                os.link(temporary, location)
            except FileExistsError:
                if location.read_bytes() != content:
                    raise ValueError("The saved trace sidecar differs from this receipt") from None
        finally:
            temporary.unlink()
    return receipt


def targets(report, audio):
    stages = {
        "capture": "capture_input",
        "recovery_capture": "capture_input",
        "playback": "playback_output",
        "recovery_playback": "playback_output",
    }
    binding = report["physical_binding"]
    if not binding:
        return []
    selected = []
    for stage in report["stages"]:
        if (
            stage["stage"] not in stages
            or stage["status"] != "completed"
            or not stage["operation_id"]
            or not stage["job_id"]
            or stage["reason"]
            or stage["cleanup_confirmed"] is not True
        ):
            continue
        job = audio.get(stage["job_id"])
        if job["physical_binding"] == binding and job["finished_at"]:
            selected.append(
                {
                    **binding,
                    "phase": stages[stage["stage"]],
                    "operation_id": stage["operation_id"],
                    "job_id": stage["job_id"],
                    "job_start_utc": job["created_at"],
                    "job_end_utc": job["finished_at"],
                }
            )
    return selected


def records(root, run, case, audio, *, include_raw=False):
    directory = _case_dir(root, run, case)
    paths = sorted(directory.glob("*.json"))
    if len(paths) > MAX_TRACES_PER_CASE:
        raise ValueError("The saved case trace inventory exceeds its limit")
    for path in paths:
        try:
            if path.is_symlink() or path.stat().st_size > MAX_UPLOAD_BYTES:
                raise ValueError("A saved trace sidecar exceeds the bounded size")
            saved = json.loads(path.read_bytes())
            receipt = saved["receipt"]
            metadata, trace = decode_upload(
                json.dumps({"metadata": receipt["metadata"], "trace_b64": saved["trace_b64"]})
            )
            validated, files = local_voice_instrument.validate(run, case, audio, metadata, trace)
            if validated != receipt or path.stem != receipt["evidence_id"]:
                raise ValueError("Saved trace, receipt, or case evidence differs")
            require_public_metadata(validated)
        except (OSError, ValueError, KeyError, TypeError):
            if include_raw:
                raise ValueError("A private trace cannot be verified for raw export") from None
            yield (
                {
                    "evidence_id": hashlib.sha256(path.name.encode()).hexdigest(),
                    "status": "unavailable",
                    "reason": "A retained private trace or its linkage could not be verified",
                    "hardware_qualified": False,
                },
                {},
            )
        else:
            yield validated, files if include_raw else {}
