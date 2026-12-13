"""Check an operator-supplied trace against one saved VOICE-01 audio phase."""

import json
from datetime import UTC, datetime
from hashlib import sha256
from typing import Annotated, Literal

from pydantic import Field, model_validator

from .control_v2 import UUID
from .local_reference_evidence import _actual_terminals
from .models import StrictModel

MAX_TRACE_BYTES = 262_144
Identifier = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,95}$")]
Timestamp = Annotated[
    str,
    Field(pattern=r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})$"),
]

TRACE_NAMES = {"csv": "sample-rate-trace.csv", "text": "sample-rate-trace.txt"}


def _utc(value):
    try:
        stamp = datetime.fromisoformat(value)
        if stamp.utcoffset() is not None:
            return stamp.astimezone(UTC)
    except (TypeError, ValueError, OverflowError):
        pass
    raise ValueError("Supply an explicit time zone for every observation and window timestamp")


class AttendedWindow(StrictModel):
    operator_reference: Identifier
    approval_reference: Identifier
    window_start_utc: Timestamp
    window_end_utc: Timestamp

    @model_validator(mode="after")
    def closed_interval(self):
        if _utc(self.window_start_utc) >= _utc(self.window_end_utc):
            raise ValueError("The declared attended window must have a positive duration")
        return self


class TraceMetadata(StrictModel):
    run_id: UUID
    case_id: Annotated[str, Field(pattern=r"^VOICE-01-\d{3}-C[1-4]-[a-z0-9_]+$", max_length=160)]
    role: Literal["A", "B"]
    device_id: Identifier
    boot_id: Identifier
    connection_id: UUID
    job_id: UUID
    operation_id: UUID
    phase: Literal["capture_input", "playback_output"]
    sample_rate_hz: float = Field(gt=0, allow_inf_nan=False)
    observed_start_utc: Timestamp
    observed_end_utc: Timestamp
    attended: AttendedWindow
    trace_format: Literal["csv", "text"]
    trace_sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    trace_bytes: int = Field(ge=1, le=MAX_TRACE_BYTES)
    retain_raw: bool

    @model_validator(mode="after")
    def within_attendance(self):
        if self.retain_raw is not True:
            raise ValueError("Explicitly authorize private raw trace retention")
        if not (
            _utc(self.attended.window_start_utc)
            <= _utc(self.observed_start_utc)
            < _utc(self.observed_end_utc)
            <= _utc(self.attended.window_end_utc)
        ):
            raise ValueError("The declared observation must fall within the attended window")
        return self


def _trace(data, metadata):
    if type(data) is not bytes or not 1 <= len(data) <= MAX_TRACE_BYTES:
        raise ValueError("The trace must be nonempty bytes within the upload limit")
    if len(data) != metadata.trace_bytes or sha256(data).hexdigest() != metadata.trace_sha256:
        raise ValueError("Trace size or SHA-256 differs from the submitted file metadata")
    try:
        content = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError("Select a textual UTF-8 instrument trace") from exc
    if not content.strip() or any(not (char.isprintable() or char in "\t\r\n") for char in content):
        raise ValueError("Trace text is empty or contains binary control characters")


def _phase_label(group, phase):
    if phase == "capture_input":
        return {"C1": "capture", "C2": "capture", "C4": "recovery_capture"}.get(group)
    return "recovery_playback" if group == "C4" else "playback"


def _case_jobs(case):
    if case["group"] in ("C1", "C2"):
        return {
            label: job_id
            for label, job_id in (case.get("capture_evidence") or {}).items()
            if label in ("capture", "codec", "playback") and job_id
        }
    return case.get("audio_jobs") or {}


def _job_for(case, run, audio, metadata):
    group = case["group"]
    label = _phase_label(group, metadata.phase)
    measurements = case.get("measurements") or {}
    jobs = _case_jobs(case)
    reported = measurements.get("jobs") or {}
    action = "capture" if metadata.phase == "capture_input" else "play"
    binding = (
        measurements.get("physical_binding")
        if group in ("C1", "C2")
        else (run.get("physical_bindings", {}).get(metadata.role))
    )
    if (
        not label
        or jobs.get(label) != metadata.job_id
        or reported.get(action if group in ("C1", "C2") else label) != metadata.job_id
        or binding
        != {
            key: getattr(metadata, key) for key in ("role", "device_id", "boot_id", "connection_id")
        }
        or any(
            metadata.job_id in _case_jobs(other).values()
            for other in run["cases"]
            if other["id"] != case["id"]
        )
    ):
        raise ValueError("The observation does not identify the exact saved case phase and binding")
    job = audio.get(metadata.job_id)
    identity = job.get("identity") or {}
    if (
        job.get("id") != metadata.job_id
        or job.get("operation_id") != metadata.operation_id
        or job.get("action") != action
        or job.get("role") != metadata.role
        or job.get("physical_binding") != binding
        or identity.get("device_id") != metadata.device_id
        or identity.get("boot_id") != metadata.boot_id
        or job.get("status") != "completed"
        or (job.get("cleanup_details") or {}).get("confirmed") is not True
        or job.get("evidence_error")
    ):
        raise ValueError("The exact completed audio operation or its cleanup could not be verified")
    terminal = job.get("node_result") or {}
    result = terminal.get("result") or {}
    count = job.get("sample_count")
    if (
        terminal.get("operation_id") != metadata.operation_id
        or terminal.get("status") != "completed"
        or terminal.get("error") is not None
        or result.get("kind") != f"audio.{action}"
        or result.get("artifact_id") != job.get("artifact_id")
        or result.get("dma_completed") is not True
        or type(count) is not int
        or not 0 < count <= 24_000
        or result.get("samples_completed") != count
        or result.get("samples_requested") != count
        or result.get("underflows") != 0
        or result.get("overflows", 0) != 0
        or type(result.get("sample_rate_hz")) is not int
        or result["sample_rate_hz"] <= 0
    ):
        raise ValueError("The device terminal does not attest that the saved DMA stage completed")
    try:
        _actual_terminals(audio, job, {metadata.operation_id: terminal}, binding)
    except (KeyError, OSError, TypeError, ValueError):
        raise ValueError("The saved device terminal failed its trace provenance check") from None
    return job, result


def validate(run, case, audio, metadata, trace):
    """Return a private receipt and original bytes without mutating the saved run or jobs."""
    # Revalidate a supplied Pydantic instance rather than trusting unchecked model_copy updates.
    if isinstance(metadata, TraceMetadata):
        metadata = TraceMetadata.model_validate(metadata.model_dump())
    else:
        metadata = TraceMetadata.model_validate(metadata)
    _trace(trace, metadata)
    if (
        run.get("catalog_id") != "VOICE-01"
        or run.get("id") != metadata.run_id
        or not run.get("finished_at")
        or case.get("id") != metadata.case_id
        or case.get("role") != metadata.role
        or case.get("group") not in ("C1", "C2", "C3", "C4")
        or case.get("status") != "completed"
        or case.get("cleanup_verified") is not True
        or [matched for matched in run["cases"] if matched["id"] == metadata.case_id] != [case]
    ):
        raise ValueError("Select an exact finished and cleaned up VOICE-01 case")
    job, terminal = _job_for(case, run, audio, metadata)
    started, finished = _utc(job.get("created_at")), _utc(job.get("finished_at"))
    if not (
        started
        <= _utc(metadata.observed_start_utc)
        < _utc(metadata.observed_end_utc)
        <= finished
        <= _utc(run["finished_at"])
    ):
        raise ValueError("The declared observation is outside the exact saved audio job window")

    retained = metadata.model_dump()
    for key in ("observed_start_utc", "observed_end_utc"):
        retained[key] = _utc(retained[key]).isoformat()
    for key in ("window_start_utc", "window_end_utc"):
        retained["attended"][key] = _utc(retained["attended"][key]).isoformat()
    name = TRACE_NAMES[metadata.trace_format]
    receipt = {
        "schema": "voice01_operator_instrument_trace_v1",
        "metadata": retained,
        "file": {"name": name, "sha256": metadata.trace_sha256, "bytes": metadata.trace_bytes},
        "raw_retention": "private_case_sidecar",
        "sample_rate_reported_by_device_hz": terminal["sample_rate_hz"],
        "declared_observation_within_saved_host_job": True,
        "host_job_window_utc": {"start": started.isoformat(), "end": finished.isoformat()},
        "truth_verified": False,
        "physical_authorization_verified": False,
        "hardware_qualified": False,
    }
    description = json.dumps(
        receipt, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()
    receipt["evidence_id"] = sha256(description).hexdigest()
    return receipt, {name: trace}
