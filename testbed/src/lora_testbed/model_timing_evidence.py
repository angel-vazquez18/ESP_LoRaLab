"""Privately retain predeclared uncertainty and frame-bound MODEL-01 C2 observations."""

import base64
import csv
import hashlib
import io
import json
import sqlite3
from contextlib import closing
from typing import Annotated, Literal

from pydantic import Field, model_validator

from . import model_series
from .experiments_v2 import SHA256, ContractModel
from .local_voice_instrument import Identifier, Timestamp, _utc
from .models import StrictModel
from .run_protocol_v2 import AppliedRadio
from .session_keys import require_public_metadata
from .storage import utc_now

MAX_UPLOAD_BYTES = 196_608
Text = Annotated[str, Field(min_length=1, max_length=500, pattern=r"\S")]
Duration = Annotated[int, Field(ge=0, le=3_600_000_000)]
Tick = Annotated[int, Field(ge=0, le=2**63 - 1)]
Basis = Literal["on_air_markers", "tx_command_to_done"]


class Contributions(StrictModel):
    command_transfer: Duration
    radio_ramp: Duration
    dio_isr: Duration


class SoftwareScope(StrictModel):
    device_id: Identifier
    boot_id: Identifier
    applied_radio: AppliedRadio
    frame_bytes: int = Field(ge=40, le=255)

    @model_validator(mode="after")
    def explicit_radio_profile(self):
        if self.applied_radio.model_fields_set != set(AppliedRadio.model_fields):
            raise ValueError("Declare every applied modem setting for the software timing bound")
        return self


class Calibration(StrictModel):
    instrument_id: Identifier
    reference: Text
    method: Text
    basis: Basis
    uncertainty_us: Duration
    software_contributions_us: Contributions | None = None
    software_scope: SoftwareScope | None = None

    @model_validator(mode="after")
    def matching_basis(self):
        if (self.basis == "tx_command_to_done") != (self.software_contributions_us is not None):
            raise ValueError(
                "Declare command transfer, ramp and DIO/ISR bounds for software timing"
            )
        if (self.basis == "tx_command_to_done") != (self.software_scope is not None):
            raise ValueError(
                "Bind software timing bounds to their sender boot, modem and frame size"
            )
        if self.uncertainty_us == 0:
            raise ValueError("Supply a positive independent timing uncertainty")
        return self


class Declaration(ContractModel):
    calibration_b64: str
    calibration_sha256: SHA256
    tolerance_us: Duration
    tolerance_reference: Text
    retain_raw: Literal[True]


class Attachment(ContractModel):
    trace_b64: str
    trace_sha256: SHA256
    retain_raw: Literal[True]


class Trace(StrictModel):
    declaration_id: SHA256
    capture_id: Identifier
    instrument_id: Identifier
    operator_reference: Identifier
    observed_at_utc: Timestamp
    target: dict
    start_marker: Identifier
    end_marker: Identifier
    start_ns: Tick
    end_ns: Tick
    marker_csv_b64: str | None = None
    marker_csv_sha256: SHA256 | None = None


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _decode(text, checksum):
    try:
        data = base64.b64decode(text, validate=True)
    except (ValueError, TypeError):
        raise ValueError("Invalid base64 evidence bytes") from None
    if not 0 < len(data) <= MAX_UPLOAD_BYTES or _sha(data) != checksum:
        raise ValueError("Evidence size or SHA-256 differs from the declared artifact")
    return data


def _document(schema, raw):
    if type(raw) is not bytes or not 0 < len(raw) <= MAX_UPLOAD_BYTES:
        raise ValueError("Supply a bounded, nonempty JSON evidence upload")

    def unique_fields(pairs):
        values = dict(pairs)
        if len(values) != len(pairs):
            raise ValueError("The evidence document repeats a JSON field")
        return values

    try:
        return schema.model_validate(json.loads(raw, object_pairs_hook=unique_fields))
    except RecursionError as exc:
        raise ValueError("Evidence JSON nesting exceeds the parser limit") from exc


def _db(root, *, initialize=True):
    directory = root / "private_model_timing"
    if directory.is_symlink():
        raise ValueError("Invalid model timing evidence directory")
    directory.mkdir(mode=0o700, exist_ok=True)
    path = directory / "evidence.sqlite3"
    if path.is_symlink():
        raise ValueError("Invalid model timing evidence file")
    db = sqlite3.connect(path)
    if not initialize:
        return db
    db.executescript("""
        CREATE TABLE IF NOT EXISTS declarations (id TEXT PRIMARY KEY, at TEXT, raw BLOB);
        CREATE TABLE IF NOT EXISTS captures (
            run TEXT, case_id TEXT, child TEXT, basis TEXT, instrument TEXT, capture TEXT,
            sha TEXT, raw BLOB, UNIQUE(child,basis), UNIQUE(instrument,capture)
        );
        CREATE INDEX IF NOT EXISTS per_case ON captures(run,case_id);
    """)
    return db


def _declaration(raw, at):
    submission = _document(Declaration, raw)
    calibration_raw = _decode(submission.calibration_b64, submission.calibration_sha256)
    calibration = _document(Calibration, calibration_raw)
    require_public_metadata(calibration.model_dump())
    require_public_metadata(submission.tolerance_reference)
    receipt = {
        "recorded_at_utc": at,
        "calibration_sha256": submission.calibration_sha256,
        "calibration": calibration.model_dump(),
        "tolerance_us": submission.tolerance_us,
        "tolerance_reference": submission.tolerance_reference,
        "hardware_qualified": False,
    }
    receipt["declaration_id"] = _sha(_json(receipt))
    return receipt, calibration_raw


def declare(root, raw: bytes):
    """Register the uncertainty evidence and tolerance with the host's current timestamp."""
    at = utc_now()
    receipt, _ = _declaration(raw, at)
    with closing(_db(root)) as db, db:
        db.execute(
            "INSERT OR IGNORE INTO declarations VALUES (?,?,?)",
            (receipt["declaration_id"], at, raw),
        )
    return receipt


def targets(run, case, radio):
    """Report exact captured targets and retain a reason per ineligible case member."""
    if run.get("catalog_id") != "MODEL-01" or case.get("group") != "C2":
        return []
    result = []
    for child in case.get("run_ids", [])[:10]:
        try:
            result.append(model_series.timing_target(run, case, radio, child))
        except (KeyError, TypeError, ValueError, OSError) as exc:
            result.append({"child_run_id": child, "reason": str(exc), "target": None})
    return result


def _markers(trace, calibration, target):
    if trace.end_ns <= trace.start_ns:
        raise ValueError("The instrument endpoint clock did not advance")
    if calibration["basis"] == "tx_command_to_done":
        binding = trace.target["sender_binding"]
        expected_scope = {
            "device_id": binding["device_id"],
            "boot_id": binding["boot_id"],
            "applied_radio": trace.target["applied_radio"],
            "frame_bytes": trace.target["frame_bytes"],
        }
        if _json(calibration["software_scope"]) != _json(expected_scope):
            raise ValueError(
                "The declared software bound applies to another device, boot, modem or frame size"
            )
        if (
            (trace.start_marker, trace.end_marker) != ("tx_command", "tx_done")
            or (trace.start_ns, trace.end_ns)
            != (1000 * target["tx_command_us"], 1000 * target["tx_done_us"])
            or trace.marker_csv_b64 is not None
            or trace.marker_csv_sha256 is not None
        ):
            raise ValueError("Software proxy endpoints differ from the exact sender-local wire")
        return None
    if (trace.start_marker, trace.end_marker) != ("rf_envelope_start", "rf_envelope_end"):
        raise ValueError("An on-air interval needs both observed RF envelope markers")
    capture = _decode(trace.marker_csv_b64, trace.marker_csv_sha256)
    rows = csv.DictReader(io.StringIO(capture.decode("utf-8-sig")))
    fields = ["instrument_id", "capture_id", "child_run_id", "frame_seq", "marker", "time_ns"]
    common = [
        trace.instrument_id,
        trace.capture_id,
        trace.target["child_run_id"],
        str(trace.target["frame_seq"]),
    ]
    expected = [
        dict(zip(fields, [*common, name, str(tick)], strict=True))
        for name, tick in ((trace.start_marker, trace.start_ns), (trace.end_marker, trace.end_ns))
    ]
    try:
        matches = rows.fieldnames == fields and list(rows) == expected
    except csv.Error:
        matches = False
    if not matches:
        raise ValueError("Raw instrument marker rows differ from the capture, frame or endpoints")
    return capture


def _assess(db, run, case, radio, raw):
    submitted = _document(Attachment, raw)
    trace_raw = _decode(submitted.trace_b64, submitted.trace_sha256)
    trace = _document(Trace, trace_raw)
    prior = db.execute(
        "SELECT at,raw FROM declarations WHERE id=?", (trace.declaration_id,)
    ).fetchone()
    if prior is None:
        raise ValueError("No predeclared instrument bound and tolerance exists")
    declaration, calibration_raw = _declaration(prior[1], prior[0])
    calibration = declaration["calibration"]
    if (
        declaration["declaration_id"] != trace.declaration_id
        or calibration["instrument_id"] != trace.instrument_id
    ):
        raise ValueError("Declaration digest or calibrated instrument differs from the capture")
    identifier = trace.target.get("child_run_id")
    if not isinstance(identifier, str):
        raise ValueError("Select an observed frame child")
    try:
        observed = model_series.timing_target(run, case, radio, identifier)
    except (KeyError, TypeError, OSError) as exc:
        raise ValueError("Missing saved frame or wire evidence") from exc
    if _json(trace.target) != _json(observed["target"]):
        raise ValueError(
            "Trace target does not match the saved frame, applied modem or node binding"
        )
    if not (
        _utc(prior[0])
        < _utc(observed["child_start_utc"])
        <= _utc(trace.observed_at_utc)
        <= _utc(observed["child_end_utc"])
    ):
        raise ValueError(
            "Calibration and tolerance must precede the child and capture must lie within it"
        )
    marker_csv = _markers(trace, calibration, observed)
    duration = trace.end_ns - trace.start_ns
    residual = duration - 1000 * observed["predicted_airtime_us"]
    uncertainty = 1000 * calibration["uncertainty_us"]
    overhead = 1000 * sum((calibration["software_contributions_us"] or {}).values())
    lower, upper = residual - uncertainty - overhead, residual + uncertainty
    tolerance = 1000 * declaration["tolerance_us"]
    if lower >= -tolerance and upper <= tolerance:
        outcome = "within_tolerance"
    elif upper < -tolerance or lower > tolerance:
        outcome = "discrepancy"
    else:
        outcome = "inconclusive"
    receipt = {
        "status": outcome,
        "target": trace.target,
        "basis": calibration["basis"],
        "declaration": declaration,
        "capture_id": trace.capture_id,
        "operator_reference": trace.operator_reference,
        "observed_at_utc": trace.observed_at_utc,
        "instrument_id": trace.instrument_id,
        "model_version": observed["model_version"],
        "start_marker": trace.start_marker,
        "end_marker": trace.end_marker,
        "start_ns": trace.start_ns,
        "end_ns": trace.end_ns,
        "observed_ns": duration,
        "predicted_us": observed["predicted_airtime_us"],
        "residual_ns": residual,
        "residual_interval_ns": [lower, upper],
        "trace_sha256": submitted.trace_sha256,
        "marker_csv_sha256": trace.marker_csv_sha256,
        "on_air_markers_observed": marker_csv is not None,
        "hardware_qualified": False,
    }
    require_public_metadata(receipt)
    prefix = f"model-timing/{identifier}/{calibration['basis']}"
    files = {
        f"{prefix}/declaration.json": _json(declaration),
        f"{prefix}/calibration.json": calibration_raw,
        f"{prefix}/trace.json": trace_raw,
        f"{prefix}/assessment.json": _json(receipt),
    }
    if marker_csv is not None:
        files[f"{prefix}/markers.csv"] = marker_csv
    return receipt, files


def attach(root, run, case, radio, raw: bytes):
    """Retain one immutable capture per child and basis, including measured discrepancies."""
    with closing(_db(root)) as db, db:
        receipt, _ = _assess(db, run, case, radio, raw)
        row = (
            run["id"],
            case["id"],
            receipt["target"]["child_run_id"],
            receipt["basis"],
            receipt["instrument_id"],
            receipt["capture_id"],
            receipt["trace_sha256"],
        )
        try:
            db.execute("INSERT INTO captures VALUES (?,?,?,?,?,?,?,?)", (*row, raw))
        except sqlite3.IntegrityError:
            previous = db.execute(
                "SELECT run,case_id,child,basis,instrument,capture,sha,raw FROM captures "
                "WHERE child=? AND basis=?",
                (row[2], row[3]),
            ).fetchone()
            if previous is None or previous[:-1] != row:
                raise ValueError(
                    "This child/basis or instrument capture already has different evidence"
                ) from None
            archived = _document(Attachment, previous[-1])
            _decode(archived.trace_b64, receipt["trace_sha256"])
            if archived.trace_sha256 != receipt["trace_sha256"]:
                raise ValueError("The retained capture digest differs") from None
    return receipt


def records(root, run, case, radio, *, include_raw=False):
    """Recheck private evidence against its original immutable child before review or export."""
    if run.get("catalog_id") != "MODEL-01" or case.get("group") != "C2":
        return
    if not (root / "private_model_timing" / "evidence.sqlite3").exists():
        return
    with closing(_db(root, initialize=False)) as db:
        for child, basis, instrument, capture, digest, raw in db.execute(
            "SELECT child,basis,instrument,capture,sha,raw FROM captures "
            "WHERE run=? AND case_id=? ORDER BY child,basis",
            (run["id"], case["id"]),
        ):
            try:
                receipt, files = _assess(db, run, case, radio, raw)
                if (child, basis, instrument, capture, digest) != (
                    receipt["target"]["child_run_id"],
                    receipt["basis"],
                    receipt["instrument_id"],
                    receipt["capture_id"],
                    receipt["trace_sha256"],
                ):
                    raise ValueError("Saved trace identity or digest differs")
            except (KeyError, TypeError, ValueError, OSError) as exc:
                if include_raw:
                    raise ValueError(
                        "A saved frame trace cannot be verified for raw export"
                    ) from exc
                yield (
                    {
                        "child_run_id": child,
                        "status": "unavailable",
                        "reason": str(exc),
                        "hardware_qualified": False,
                    },
                    {},
                )
            else:
                yield receipt, files if include_raw else {}
