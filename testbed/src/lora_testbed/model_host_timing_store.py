"""Private, append-only custody for MODEL-01 C3 preacquisition declarations."""

import os
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from stat import S_ISDIR, S_ISREG
from typing import Literal
from uuid import uuid4

from pydantic import TypeAdapter

from .local_voice_instrument import Timestamp, _utc
from .model_host_timing_evidence import (
    PHASES,
    HostTimingScope,
    IndependentPrediction,
    IndependentUncertainty,
    PersistedDeclaration,
    PhaseName,
    RegisteredIndependentEvidence,
    ToleranceNS,
)
from .model_timing_evidence import MAX_UPLOAD_BYTES, Text, _decode, _document, _json, _sha
from .models import StrictModel
from .rf_events_v2 import RunID
from .session_keys import require_public_metadata
from .storage import utc_now

_RUN_ID = TypeAdapter(RunID)
_STAMP = TypeAdapter(Timestamp)
_SCHEMA = """
CREATE TABLE IF NOT EXISTS predeclarations (
    id TEXT PRIMARY KEY NOT NULL,
    declaration BLOB NOT NULL,
    declaration_sha256 TEXT NOT NULL,
    prediction BLOB NOT NULL,
    uncertainty BLOB NOT NULL
);
CREATE TRIGGER IF NOT EXISTS predeclarations_no_replace
BEFORE INSERT ON predeclarations
WHEN EXISTS (SELECT 1 FROM predeclarations WHERE id=NEW.id) BEGIN
    SELECT RAISE(ABORT, 'MODEL-01 C3 declarations are immutable');
END;
CREATE TRIGGER IF NOT EXISTS predeclarations_no_update
BEFORE UPDATE ON predeclarations BEGIN
    SELECT RAISE(ABORT, 'MODEL-01 C3 declarations are immutable');
END;
CREATE TRIGGER IF NOT EXISTS predeclarations_no_delete
BEFORE DELETE ON predeclarations BEGIN
    SELECT RAISE(ABORT, 'MODEL-01 C3 declarations are immutable');
END;
CREATE TABLE IF NOT EXISTS acquisition_custody (
    procedure_run_id TEXT NOT NULL,
    case_id TEXT NOT NULL,
    member_ordinal INTEGER NOT NULL CHECK(member_ordinal BETWEEN 1 AND 10),
    stage TEXT NOT NULL CHECK(stage IN ('selection', 'confirmation', 'capture')),
    child_run_id TEXT UNIQUE CHECK((stage='capture') = (child_run_id IS NOT NULL)),
    document BLOB NOT NULL,
    document_sha256 TEXT NOT NULL,
    PRIMARY KEY (procedure_run_id, case_id, member_ordinal, stage)
);
CREATE TRIGGER IF NOT EXISTS acquisition_custody_no_replace
BEFORE INSERT ON acquisition_custody WHEN EXISTS (
    SELECT 1 FROM acquisition_custody WHERE child_run_id=NEW.child_run_id OR (
        procedure_run_id=NEW.procedure_run_id AND case_id=NEW.case_id
        AND member_ordinal=NEW.member_ordinal AND stage=NEW.stage)
) BEGIN
    SELECT RAISE(ABORT, 'MODEL-01 C3 acquisition custody is immutable');
END;
CREATE TRIGGER IF NOT EXISTS acquisition_custody_no_update
BEFORE UPDATE ON acquisition_custody BEGIN
    SELECT RAISE(ABORT, 'MODEL-01 C3 acquisition custody is immutable');
END;
CREATE TRIGGER IF NOT EXISTS acquisition_custody_no_delete
BEFORE DELETE ON acquisition_custody BEGIN
    SELECT RAISE(ABORT, 'MODEL-01 C3 acquisition custody is immutable');
END;
"""


class SupervisorDeclaration(StrictModel):
    """Typed local input with claimed origin records, pending independent authentication."""

    prediction: RegisteredIndependentEvidence
    uncertainty: RegisteredIndependentEvidence
    phase_tolerances_ns: dict[PhaseName, ToleranceNS]
    whole_tolerance_ns: ToleranceNS
    tolerance_reference: Text


@dataclass(frozen=True)
class HostTimingCustody:
    declaration: PersistedDeclaration
    declaration_sha256: str
    prediction_raw: bytes
    uncertainty_raw: bytes
    authority: Literal["independent_authority_unavailable"] = "independent_authority_unavailable"


def _validate_pair(scope, declaration, prediction_raw, uncertainty_raw):
    saved_at = _utc(declaration.recorded_at_utc)
    require_public_metadata(declaration.model_dump())
    if set(declaration.phase_tolerances_ns) != set(PHASES):
        raise ValueError("Supply all four host phase tolerances")
    if (
        len({node.device_id for node in scope.nodes.values()}) != 2
        or len({node.connection_id for node in scope.nodes.values()}) != 2
    ):
        raise ValueError("Bind two distinct original devices and connections")

    prediction = _document(IndependentPrediction, prediction_raw)
    uncertainty = _document(IndependentUncertainty, uncertainty_raw)
    for document, receipt, raw in (
        (prediction, declaration.prediction, prediction_raw),
        (uncertainty, declaration.uncertainty, uncertainty_raw),
    ):
        if (
            document.scope != scope
            or set(document.phases) != set(PHASES)
            or (document.source_id, document.reference_id, document.trace_sha256)
            != (receipt.source_id, receipt.reference_id, receipt.trace_sha256)
            or _sha(raw) != receipt.document_sha256
        ):
            raise ValueError("Independent evidence scope or digest does not match the declaration")
        started, finished, registered = (
            _utc(receipt.started_at_utc),
            _utc(receipt.finished_at_utc),
            _utc(receipt.registered_at_utc),
        )
        if (
            _utc(document.started_at_utc) != started
            or _utc(document.finished_at_utc) != finished
            or not started < finished <= registered <= saved_at
        ):
            raise ValueError("Independent origin timestamps do not precede local custody")
        _decode(document.trace_b64, receipt.trace_sha256)
        require_public_metadata(document.model_dump(exclude={"trace_b64"}))

    if (
        prediction.source_id == uncertainty.source_id
        or prediction.reference_id == uncertainty.reference_id
        or len(
            {
                declaration.prediction.document_sha256,
                declaration.uncertainty.document_sha256,
                prediction.trace_sha256,
                uncertainty.trace_sha256,
            }
        )
        != 4
    ):
        raise ValueError("Prediction and uncertainty must have distinct origins and bytes")
    for name in PHASES:
        predicted, estimated = prediction.phases[name], uncertainty.phases[name]
        if (predicted.start_boundary, predicted.end_boundary) != (
            estimated.start_boundary,
            estimated.end_boundary,
        ):
            raise ValueError("Independent records must use the same host phase boundaries")


def _custody_bytes(row):
    if row is None:
        return None
    raw, digest = row
    if type(raw) is not bytes or _sha(raw) != digest:
        raise ValueError("Stored acquisition custody bytes do not match their digest")
    return raw


class HostTimingStore:
    """Persist and recheck exact bytes under an exclusively local supervisor data root.

    File custody and matching hashes do not authenticate the stated evidence origins.
    The application cannot use this store alone for a trusted runtime attachment.
    """

    def __init__(self, root: Path):
        self.path = root / "private_model_host_timing" / "evidence.sqlite3"

    def _open(self, *, create):
        directory = self.path.parent
        if directory.is_symlink() or self.path.is_symlink():
            raise ValueError("Invalid host timing evidence path")
        if create:
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            try:
                descriptor = os.open(
                    self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600
                )
            except FileExistsError:
                pass
            else:
                os.close(descriptor)
        directory_mode = directory.stat().st_mode
        file_mode = self.path.stat().st_mode
        if (
            not S_ISDIR(directory_mode)
            or not S_ISREG(file_mode)
            or directory_mode & 0o077
            or file_mode & 0o077
        ):
            raise ValueError("Host timing custody requires a private directory and regular file")
        mode = "rw" if create else "ro"
        db = sqlite3.connect(f"{self.path.absolute().as_uri()}?mode={mode}", uri=True, timeout=2.0)
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 3 * MAX_UPLOAD_BYTES + 4096)
        if create:
            try:
                db.execute("PRAGMA synchronous=FULL")
                db.executescript(_SCHEMA)
            except sqlite3.Error:
                db.close()
                raise
        return db

    def record(
        self,
        scope: HostTimingScope,
        submission: SupervisorDeclaration,
        prediction_raw: bytes,
        uncertainty_raw: bytes,
    ) -> HostTimingCustody:
        if not isinstance(scope, HostTimingScope) or not isinstance(
            submission, SupervisorDeclaration
        ):
            raise TypeError("Use typed local supervisor records for host timing custody")
        # Revalidate model contents because the caller can mutate nested Pydantic fields.
        # The declaration timestamp precedes commit and records no commit guarantee.
        scope = HostTimingScope.model_validate(scope.model_dump())
        declaration = PersistedDeclaration(
            declaration_id=str(uuid4()),
            recorded_at_utc=utc_now(),
            **submission.model_dump(),
        )
        _validate_pair(scope, declaration, prediction_raw, uncertainty_raw)
        raw = _json(declaration.model_dump())
        digest = _sha(raw)
        with closing(self._open(create=True)) as db, db:
            db.execute(
                "INSERT INTO predeclarations VALUES (?, ?, ?, ?, ?)",
                (declaration.declaration_id, raw, digest, prediction_raw, uncertainty_raw),
            )
        return HostTimingCustody(declaration, digest, prediction_raw, uncertainty_raw)

    def load_predeclared(
        self,
        declaration_id: str,
        *,
        scope: HostTimingScope,
        acquisition_started_at_utc: str,
    ) -> HostTimingCustody | None:
        """Return exact local custody with a recorded timestamp before acquisition.

        An independent acquisition admission receipt must establish committed
        visibility before the procedure starts. Absent IDs remain unavailable.
        """
        declaration_id = _RUN_ID.validate_python(declaration_id, strict=True)
        started_at = _utc(_STAMP.validate_python(acquisition_started_at_utc, strict=True))
        if not isinstance(scope, HostTimingScope):
            raise TypeError("Use the exact typed host timing scope for lookup")
        scope = HostTimingScope.model_validate(scope.model_dump())
        if self.path.parent.is_symlink():
            raise ValueError("Invalid host timing evidence path")
        if not self.path.exists() and not self.path.is_symlink():
            return None
        with closing(self._open(create=False)) as db:
            row = db.execute(
                "SELECT declaration, declaration_sha256, prediction, uncertainty "
                "FROM predeclarations WHERE id=?",
                (declaration_id,),
            ).fetchone()
        if row is None:
            return None
        raw, digest, prediction, uncertainty = row
        if type(raw) is not bytes or _sha(raw) != digest:
            raise ValueError("Stored declaration bytes do not match their digest")
        declaration = _document(PersistedDeclaration, raw)
        if declaration.declaration_id != declaration_id:
            raise ValueError("Stored declaration ID does not match the requested record")
        if not _utc(declaration.recorded_at_utc) < started_at:
            raise ValueError("Local custody must precede procedure acquisition")
        _validate_pair(scope, declaration, prediction, uncertainty)
        return HostTimingCustody(declaration, digest, prediction, uncertainty)

    def _record_acquisition(self, stage, run_id, case_id, ordinal, raw, *, child_id=None):
        """Commit the first exact receipt for a stage, preserving it across retries."""
        key = (run_id, case_id, ordinal, stage)
        with closing(self._open(create=True)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            prior = _custody_bytes(
                db.execute(
                    "SELECT document, document_sha256 FROM acquisition_custody "
                    "WHERE procedure_run_id=? AND case_id=? AND member_ordinal=? AND stage=?",
                    key,
                ).fetchone()
            )
            if prior is not None:
                return prior
            db.execute(
                "INSERT INTO acquisition_custody VALUES (?, ?, ?, ?, ?, ?, ?)",
                (*key, child_id, raw, _sha(raw)),
            )
        return raw

    def _read_acquisition(self, stage, run_id, case_id, *, ordinal=None, child_id=None):
        if self.path.parent.is_symlink():
            raise ValueError("Invalid host timing evidence path")
        if not self.path.exists() and not self.path.is_symlink():
            return None
        with closing(self._open(create=False)) as db:
            # An original declaration-only store can still be opened read-only.
            if not db.execute(
                "SELECT 1 FROM sqlite_master WHERE name='acquisition_custody' AND type='table'"
            ).fetchone():
                return None
            return _custody_bytes(
                db.execute(
                    "SELECT document, document_sha256 FROM acquisition_custody "
                    "WHERE procedure_run_id=? AND case_id=? AND stage=? "
                    "AND (member_ordinal=? OR child_run_id=?)",
                    (run_id, case_id, stage, ordinal, child_id),
                ).fetchone()
            )
