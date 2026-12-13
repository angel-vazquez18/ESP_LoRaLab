"""Server-only preselection and acquisition custody for MODEL-01 C3."""

import sqlite3
from typing import TYPE_CHECKING, Annotated
from uuid import uuid4

from pydantic import Field, TypeAdapter

from . import model_series
from .experiments_v2 import SHA256
from .integration_matrices import MatrixRequest
from .local_voice_instrument import Identifier, Timestamp, _utc
from .model_host_timing_assessment import TrustedHostTimingAcquisition, _read_original_wire
from .model_host_timing_evidence import (
    CaseID,
    HostCaptureContext,
    HostEnvironment,
    HostTimingScope,
    RegisteredIndependentEvidence,
    _independent_documents,
    _scope,
    _target,
)
from .model_host_timing_store import HostTimingCustody, HostTimingStore
from .model_timing_evidence import MAX_UPLOAD_BYTES, _document, _json, _sha
from .models import StrictModel
from .rf_events_v2 import RunID
from .storage import utc_now

if TYPE_CHECKING:
    from .procedure_runs import ProcedureService
    from .radio_runs import RadioRuns

_IDENTIFIER = TypeAdapter(Identifier)
_SHA256 = TypeAdapter(SHA256)
_RUN_ID = TypeAdapter(RunID)
_CASE_ID = TypeAdapter(CaseID)


class OriginRegistrationManifest(StrictModel):
    """Exact bytes supplied by one origin and independently pinned by the server."""

    registrations: Annotated[list[RegisteredIndependentEvidence], Field(min_length=1)]


class OriginRegistrationPin(StrictModel):
    """Expected origin and manifest digest from trusted server configuration."""

    source_id: Identifier
    manifest_sha256: SHA256


class HostTimingNomination(StrictModel):
    """Private server selection of a declaration for one exact compiled member."""

    scope: HostTimingScope
    declaration_id: RunID


class _Selection(StrictModel):
    procedure_run_id: RunID
    host_runtime_id: RunID
    scope: HostTimingScope
    declaration_id: RunID
    declaration_sha256: SHA256
    prediction_manifest_sha256: SHA256
    uncertainty_manifest_sha256: SHA256
    authority_selector_sha256: SHA256 | None = None


class _Confirmation(StrictModel):
    selection_sha256: SHA256
    selected_at_utc: Timestamp


class _Capture(StrictModel):
    case_id: CaseID
    member_ordinal: int = Field(ge=1, le=10)
    selection_sha256: SHA256
    procedure_started_at_utc: Timestamp
    capture: HostCaptureContext


def _authenticated_origin(pin, manifest_raw):
    if not isinstance(pin, OriginRegistrationPin):
        raise TypeError("Supply a separately authorized origin registration pin")
    pin = OriginRegistrationPin.model_validate(pin.model_dump())
    if (
        type(manifest_raw) is not bytes
        or not 0 < len(manifest_raw) <= MAX_UPLOAD_BYTES
        or _sha(manifest_raw) != pin.manifest_sha256
    ):
        raise ValueError("Origin registration manifest differs from its authorized digest")
    manifest = _document(OriginRegistrationManifest, manifest_raw)
    receipts = {}
    for receipt in manifest.registrations:
        if receipt.source_id != pin.source_id or receipt.document_sha256 in receipts:
            raise ValueError("Origin manifest contains foreign or duplicate registrations")
        if not (
            _utc(receipt.started_at_utc)
            < _utc(receipt.finished_at_utc)
            <= _utc(receipt.registered_at_utc)
        ):
            raise ValueError("Origin registration timestamps are out of order")
        receipts[receipt.document_sha256] = receipt
    return pin, receipts


class LocalHostTimingProvider:
    """Bind privately authorized prior declarations to actual saved host acquisitions.

    Only trusted server composition supplies the two independently authorized
    origin pins and the local runtime identity. The acquisition owner calls
    select with its reserved parent UUID before creating or starting the procedure,
    then records the actual retained child through the same host services.
    The HTTP application consumes only the provider's read interface.
    """

    def __init__(
        self,
        store: HostTimingStore,
        *,
        prediction: tuple[OriginRegistrationPin, bytes],
        uncertainty: tuple[OriginRegistrationPin, bytes],
        capture_source_id: str,
        environment: HostEnvironment,
        nominations: tuple[HostTimingNomination, ...] = (),
        authority_selector_sha256: str | None = None,
    ):
        self._store = store
        self._prediction_pin, self._prediction = _authenticated_origin(*prediction)
        self._uncertainty_pin, self._uncertainty = _authenticated_origin(*uncertainty)
        self._capture_source_id = _IDENTIFIER.validate_python(capture_source_id, strict=True)
        self._environment = HostEnvironment.model_validate(environment.model_dump())
        self._host_runtime_id = str(uuid4())
        self._authority_selector_sha256 = (
            None
            if authority_selector_sha256 is None
            else _SHA256.validate_python(authority_selector_sha256, strict=True)
        )
        if (
            len(
                {
                    self._prediction_pin.source_id,
                    self._uncertainty_pin.source_id,
                    self._capture_source_id,
                }
            )
            != 3
            or self._prediction_pin.manifest_sha256 == self._uncertainty_pin.manifest_sha256
        ):
            raise ValueError("Prediction, calibration, and capture require separate origins")
        self._nominations = tuple(
            HostTimingNomination.model_validate(nomination.model_dump())
            for nomination in nominations
        )
        members = {
            (n.scope.procedure_plan_sha256, n.scope.case_id, n.scope.member_ordinal)
            for n in self._nominations
        }
        if len(members) != len(self._nominations):
            raise ValueError("Nominate at most one declaration for each exact planned member")

    def _nominated_members(self, planned):
        if planned.get("catalog_id") != "MODEL-01":
            return
        for nominee in self._nominations:
            if nominee.scope.procedure_plan_sha256 != planned["sha256"]:
                continue
            matches = [case for case in planned["cases"] if case["id"] == nominee.scope.case_id]
            if len(matches) != 1:
                raise ValueError("Nominated C3 case is absent or ambiguous in the exact plan")
            [case] = matches
            if case["ready"]:
                yield nominee, case

    def prepare_run(self, procedure_run_id: str, planned: dict) -> int:
        """Commit matching server nominations before the parent receives its start stamp."""
        members = list(self._nominated_members(planned))
        if not members:
            return 0
        if planned["id"] != procedure_run_id or planned.get("created_at") is not None:
            raise ValueError("Prepare host timing before stamping the reserved procedure run")
        request = MatrixRequest.model_validate(planned["request"])
        for nominee, case in members:
            scope = nominee.scope
            if (
                scope.procedure_revision != planned["procedure_revision"]
                or scope.procedure_source_sha256
                != planned["source_sha256"]["docs/test_procedures.md"]
                or case["group"] != scope.group
                or case["driver"] != "model_message"
                or case["repetition"] != scope.case_repetition
                or case["policy"] != scope.policy
                or case["message_count"] != scope.case_member_count
                or any(
                    planned["connection_transports"][role] != node.transport
                    or any(
                        planned["physical_bindings"][role][field] != getattr(node, field)
                        for field in ("device_id", "boot_id", "connection_id")
                    )
                    for role, node in scope.nodes.items()
                )
                or model_series.message_request(request, case, scope.member_ordinal - 1).plan()
                != scope.child_plan
            ):
                raise ValueError("The server nomination differs from the assembled C3 procedure")
        for nominee, _ in members:
            self.select(procedure_run_id, nominee.scope, nominee.declaration_id)
        return len(members)

    def finish_run(self, run: dict, *, procedures: "ProcedureService", radio: "RadioRuns") -> None:
        """Seal available nominated captures only after their owning procedure is durable."""
        if run["status"] != "completed":
            return
        errors = []
        for nominee, case in self._nominated_members(run):
            ordinal = nominee.scope.member_ordinal
            if case["status"] != "completed" or ordinal > len(case["run_ids"]):
                continue
            try:
                self.record_capture(
                    run["id"],
                    case["id"],
                    case["run_ids"][ordinal - 1],
                    procedures=procedures,
                    radio=radio,
                )
            except (LookupError, OSError, TypeError, ValueError, sqlite3.Error) as exc:
                errors.append(f"{case['id']} member {ordinal}: {exc}")
        if errors:
            raise ValueError("Host timing custody failed for " + ", ".join(errors))

    def _check_origins(self, custody: HostTimingCustody):
        for receipt, authorized in (
            (custody.declaration.prediction, self._prediction),
            (custody.declaration.uncertainty, self._uncertainty),
        ):
            if authorized.get(receipt.document_sha256) != receipt:
                raise ValueError("Declaration origin registration is not independently authorized")

    def _verified_declaration(
        self, scope: HostTimingScope, declaration_id: str, *, before: str
    ) -> HostTimingCustody:
        if scope.environment != self._environment:
            raise ValueError("The predeclared scope differs from the trusted host runtime")
        custody = self._store.load_predeclared(
            declaration_id, scope=scope, acquisition_started_at_utc=before
        )
        if custody is None:
            raise ValueError("Selection requires a committed private declaration")
        self._check_origins(custody)
        return custody

    def validate_nominations(self) -> None:
        """Check all configured declarations without recording selections or opening the bench."""
        startup = utc_now()
        for nominee in self._nominations:
            self._verified_declaration(nominee.scope, nominee.declaration_id, before=startup)

    def select(self, procedure_run_id: str, scope: HostTimingScope, declaration_id: str) -> str:
        """Commit selection for the reserved parent UUID and return its UTC stamp."""
        procedure_run_id = _RUN_ID.validate_python(procedure_run_id, strict=True)
        if not isinstance(scope, HostTimingScope):
            raise TypeError("Use the exact typed host timing scope for selection")
        scope = HostTimingScope.model_validate(scope.model_dump())
        custody = self._verified_declaration(scope, declaration_id, before=utc_now())
        selection = _Selection(
            procedure_run_id=procedure_run_id,
            host_runtime_id=self._host_runtime_id,
            scope=scope,
            declaration_id=custody.declaration.declaration_id,
            declaration_sha256=custody.declaration_sha256,
            prediction_manifest_sha256=self._prediction_pin.manifest_sha256,
            uncertainty_manifest_sha256=self._uncertainty_pin.manifest_sha256,
            authority_selector_sha256=self._authority_selector_sha256,
        )
        selection_fields = selection.model_dump()
        if self._authority_selector_sha256 is None:
            selection_fields.pop("authority_selector_sha256")
        raw = _json(selection_fields)
        key = (procedure_run_id, scope.case_id, scope.member_ordinal)
        if self._store._record_acquisition("selection", *key, raw) != raw:
            raise ValueError("A different declaration was already selected for this member")
        # The transaction has returned from COMMIT. Only now stamp visibility.
        confirmation = _Confirmation(selection_sha256=_sha(raw), selected_at_utc=utc_now())
        if not _utc(custody.declaration.recorded_at_utc) < _utc(confirmation.selected_at_utc):
            raise ValueError("Selection visibility must follow private declaration custody")
        saved = self._store._record_acquisition(
            "confirmation", *key, _json(confirmation.model_dump())
        )
        return self._confirmation(saved, raw).selected_at_utc

    @staticmethod
    def _confirmation(saved, raw):
        confirmation = _document(_Confirmation, saved)
        if confirmation.selection_sha256 != _sha(raw):
            raise ValueError("Selection confirmation differs from the committed selection")
        return confirmation

    def _selected(self, procedure_run_id, case_id, ordinal):
        raw = self._store._read_acquisition("selection", procedure_run_id, case_id, ordinal=ordinal)
        saved = self._store._read_acquisition(
            "confirmation", procedure_run_id, case_id, ordinal=ordinal
        )
        if raw is None or saved is None:
            raise ValueError("No committed preacquisition selection for this member")
        selection = _document(_Selection, raw)
        confirmation = self._confirmation(saved, raw)
        if (
            (selection.procedure_run_id, selection.scope.case_id, selection.scope.member_ordinal)
            != (procedure_run_id, case_id, ordinal)
            or selection.prediction_manifest_sha256 != self._prediction_pin.manifest_sha256
            or selection.uncertainty_manifest_sha256 != self._uncertainty_pin.manifest_sha256
            or selection.authority_selector_sha256 != self._authority_selector_sha256
        ):
            raise ValueError("Selection differs from the member address or authorized origins")
        custody = self._store.load_predeclared(
            selection.declaration_id,
            scope=selection.scope,
            acquisition_started_at_utc=confirmation.selected_at_utc,
        )
        if custody is None or custody.declaration_sha256 != selection.declaration_sha256:
            raise ValueError("Selection differs from the immutable declaration custody")
        self._check_origins(custody)
        return selection, confirmation, custody

    def record_capture(
        self,
        procedure_run_id: str,
        case_id: str,
        child_run_id: str,
        *,
        procedures: "ProcedureService",
        radio: "RadioRuns",
    ) -> None:
        """Seal the original completed member from the running host's durable records."""
        run_id = _RUN_ID.validate_python(procedure_run_id, strict=True)
        case_id = _CASE_ID.validate_python(case_id, strict=True)
        child_id = _RUN_ID.validate_python(child_run_id, strict=True)
        run = procedures.get(run_id)
        child = radio.get(child_id)
        if run is None or run["id"] != run_id or child["id"] != child_id:
            raise ValueError("The original C3 procedure or radio child is unavailable")
        cases = [case for case in run["cases"] if case["id"] == case_id]
        if len(cases) != 1:
            raise ValueError("Select the exact original C3 case")
        [case] = cases
        _, ordinal = _target(run, case, child)
        selection, confirmation, custody = self._selected(run_id, case_id, ordinal + 1)
        if selection.host_runtime_id != self._host_runtime_id:
            raise ValueError("The preselection belongs to a different acquisition runtime")
        if not _utc(confirmation.selected_at_utc) < _utc(run["created_at"]):
            raise ValueError("The committed selection must precede procedure acquisition")
        capture = HostCaptureContext(
            procedure_run_id=run_id,
            child_run_id=child_id,
            source_id=self._capture_source_id,
            environment=self._environment,
            transports=run["connection_transports"],
            started_at_utc=child["created_at"],
            finished_at_utc=child["finished_at"],
            wire_sha256=child["wire_sha256"],
        )
        if _scope(run, case, child, ordinal, capture) != selection.scope:
            raise ValueError("The original host acquisition differs from the preselected scope")
        _independent_documents(
            run,
            capture,
            custody.declaration,
            custody.prediction_raw,
            custody.uncertainty_raw,
            selection.scope,
        )
        _read_original_wire(child, radio)
        receipt = _Capture(
            case_id=case_id,
            member_ordinal=ordinal + 1,
            selection_sha256=confirmation.selection_sha256,
            procedure_started_at_utc=run["created_at"],
            capture=capture,
        )
        raw = _json(receipt.model_dump())
        if (
            self._store._record_acquisition(
                "capture", run_id, case_id, ordinal + 1, raw, child_id=child_id
            )
            != raw
        ):
            raise ValueError(
                "A different original host capture is already retained for this member"
            )

    def load_acquisition(
        self, procedure_run_id: str, case_id: str, child_run_id: str
    ) -> TrustedHostTimingAcquisition | None:
        run_id = _RUN_ID.validate_python(procedure_run_id, strict=True)
        case_id = _CASE_ID.validate_python(case_id, strict=True)
        child_id = _RUN_ID.validate_python(child_run_id, strict=True)
        raw = self._store._read_acquisition("capture", run_id, case_id, child_id=child_id)
        if raw is None:
            return None
        receipt = _document(_Capture, raw)
        selection, confirmation, custody = self._selected(run_id, case_id, receipt.member_ordinal)
        capture = receipt.capture
        if (
            (capture.procedure_run_id, receipt.case_id, capture.child_run_id)
            != (run_id, case_id, child_id)
            or receipt.selection_sha256 != confirmation.selection_sha256
            or capture.source_id != self._capture_source_id
            or capture.environment != selection.scope.environment
            or not _utc(confirmation.selected_at_utc)
            < _utc(receipt.procedure_started_at_utc)
            <= _utc(capture.started_at_utc)
        ):
            raise ValueError("Saved host capture differs from its committed selection")
        return TrustedHostTimingAcquisition(
            case_id=case_id,
            member_ordinal=receipt.member_ordinal,
            declaration_id=selection.declaration_id,
            declaration_sha256=selection.declaration_sha256,
            selected_at_utc=confirmation.selected_at_utc,
            prediction=custody.declaration.prediction,
            uncertainty=custody.declaration.uncertainty,
            capture=capture,
        )
