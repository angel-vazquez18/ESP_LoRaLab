"""Assess MODEL-01 C3 host time with independent, predeclared phase evidence."""

import io
import json
from typing import Annotated, Literal

from pydantic import Field, ValidationError, model_validator

from . import model_series
from .experiments_v2 import MODEL_VERSION, SHA256, KnownDataPlan, Link
from .fault_protocol_v2 import Injection
from .integration_matrices import MatrixRequest
from .local_voice_instrument import Identifier, Timestamp, _utc
from .model_timing_evidence import MAX_UPLOAD_BYTES, Text, _decode, _document, _sha
from .models import StrictModel
from .procedure_radio_archives import _has_saved_wire
from .rf_events_v2 import RunID
from .run_protocol_v2 import AppliedRadio
from .session_keys import require_public_metadata
from .v2 import unique_object

PHASES = tuple(model_series.HOST_PHASE_COLUMNS.values())
PhaseName = Literal[
    "setup", "run_wait", "readback_and_reconciliation", "cleanup_and_fingerprinting"
]
Role = Literal["A", "B"]
Transport = Literal["native_usb", "uart"]
CaseID = Annotated[str, Field(pattern=r"^MODEL-01-[0-9]+-C3-[a-z0-9_]+$", max_length=160)]
PositiveNS = Annotated[int, Field(gt=0, le=3_600_000_000_000)]
ToleranceNS = Annotated[int, Field(ge=0, le=3_600_000_000_000)]


class HostEnvironment(StrictModel):
    host_id: Identifier
    host_version: Identifier
    runtime_configuration_sha256: SHA256


class HostCaptureContext(StrictModel):
    """Trusted capture receipt supplied by the actual host, independently of the declaration."""

    procedure_run_id: RunID
    child_run_id: RunID
    source_id: Identifier
    environment: HostEnvironment
    transports: dict[Role, Transport]
    started_at_utc: Timestamp
    finished_at_utc: Timestamp
    wire_sha256: SHA256


class NodeScope(StrictModel):
    device_id: Identifier
    boot_id: Identifier
    connection_id: RunID
    transport: Transport
    firmware_build_id: Identifier
    schema_sha256: SHA256
    applied_radio: AppliedRadio
    applied_link: Link

    @model_validator(mode="after")
    def explicit_configuration(self):
        for config in (self.applied_radio, self.applied_link):
            if config.model_fields_set != set(type(config).model_fields):
                raise ValueError("Declare every applied A/B modem and link field")
        return self


class HostTimingScope(StrictModel):
    catalog_id: Literal["MODEL-01"]
    group: Literal["C3"]
    model_version: Literal["sx126x_lora_v1"]
    procedure_revision: Identifier
    procedure_source_sha256: SHA256
    procedure_plan_sha256: SHA256
    case_id: CaseID
    case_repetition: Annotated[int, Field(ge=1, le=3)]
    member_ordinal: Annotated[int, Field(ge=1, le=10)]
    case_member_count: Annotated[int, Field(ge=1, le=10)]
    policy: Literal["none", "ack", "controlled_retry"]
    sender: Role
    receiver: Role
    clock: Literal["host_monotonic_ns"]
    timing_scope: Literal["host_configuration_through_readback_and_cleanup"]
    child_plan: KnownDataPlan
    nodes: dict[Role, NodeScope]
    environment: HostEnvironment

    @model_validator(mode="after")
    def exact_workload(self):
        if set(self.nodes) != {"A", "B"} or self.sender == self.receiver:
            raise ValueError("Select both original bound roles")
        plan = self.child_plan
        for part in (plan, plan.radio, plan.link, plan.spec, plan.spec.instrumentation):
            if part.model_fields_set != set(type(part).model_fields):
                raise ValueError("Declare the exact compiled child workload without defaults")
        if (
            plan.spec.direction != f"{self.sender}_TO_{self.receiver}"
            or plan.spec.message_count != 1
            or plan.spec.message_bytes not in (64, 160, 1200)
            or plan.spec.security != "aes128_gcm"
            or self.member_ordinal > self.case_member_count
        ):
            raise ValueError("Select an authored protected C3 member")
        return self


class PhaseMarkers(StrictModel):
    start_boundary: Text
    end_boundary: Text


class PredictedPhase(PhaseMarkers):
    nominal_ns: PositiveNS
    worst_case_ns: PositiveNS

    @model_validator(mode="after")
    def expanded_budget(self):
        if self.worst_case_ns < self.nominal_ns:
            raise ValueError("The expanded phase budget cannot be below its nominal prediction")
        return self


class CaptureUncertainty(PhaseMarkers):
    bound_ns: PositiveNS


class _IndependentEvidence(StrictModel):
    source_id: Identifier
    reference_id: Identifier
    method: Text
    started_at_utc: Timestamp
    finished_at_utc: Timestamp
    trace_b64: Annotated[str, Field(max_length=MAX_UPLOAD_BYTES)]
    trace_sha256: SHA256
    scope: HostTimingScope


class IndependentPrediction(_IndependentEvidence):
    kind: Literal["model01_host_phase_prediction_v1"]
    phases: dict[PhaseName, PredictedPhase]


class IndependentUncertainty(_IndependentEvidence):
    kind: Literal["model01_host_phase_uncertainty_v1"]
    phases: dict[PhaseName, CaptureUncertainty]


class RegisteredIndependentEvidence(StrictModel):
    """Host trust registry receipt for one independently authenticated evidence origin."""

    source_id: Identifier
    reference_id: Identifier
    document_sha256: SHA256
    trace_sha256: SHA256
    started_at_utc: Timestamp
    finished_at_utc: Timestamp
    registered_at_utc: Timestamp


class PersistedDeclaration(StrictModel):
    """Locally persisted before acquisition. Callers load this from trusted storage."""

    declaration_id: RunID
    recorded_at_utc: Timestamp
    prediction: RegisteredIndependentEvidence
    uncertainty: RegisteredIndependentEvidence
    phase_tolerances_ns: dict[PhaseName, ToleranceNS]
    whole_tolerance_ns: ToleranceNS
    tolerance_reference: Text


def _target(run, case, child):
    identifier = child["id"]
    members = case["run_ids"]
    if (
        run["catalog_id"] != "MODEL-01"
        or run["status"] != "completed"
        or case["group"] != "C3"
        or case["driver"] != "model_message"
        or case["status"] != "completed"
        or case["cleanup_verified"] is not True
        or [row for row in run["cases"] if row["id"] == case["id"]] != [case]
        or not 1 <= len(members) <= case["message_count"] <= 10
        or len(set(members)) != len(members)
        or sum(row.get("run_ids", []).count(identifier) for row in run["cases"]) != 1
        or identifier not in members
        or child["status"] != "completed"
        or child["cleanup"]["confirmed"] is not True
        or child["physical_bindings"] != run["physical_bindings"]
        or not _has_saved_wire("MODEL-01", child)
        or not _utc(run["created_at"])
        <= _utc(child["created_at"])
        < _utc(child["finished_at"])
        <= _utc(run["finished_at"])
    ):
        raise ValueError("Select a uniquely owned, cleaned up MODEL-01 C3 radio child")
    ordinal = members.index(identifier)
    request = model_series.message_request(
        MatrixRequest.model_validate(run["request"]), case, ordinal
    )
    if child["plan"] != request.plan().model_dump():
        raise ValueError("The saved radio plan differs from the authored C3 member")
    if bool(child.get("lab")) != (case["policy"] == "controlled_retry"):
        raise ValueError("The saved radio member differs from the authored C3 retry policy")
    if case["policy"] == "controlled_retry":
        actual = Injection.model_validate(child["lab"]["injection"])
        if actual.model_dump(exclude={"injection_id"}) != request.injection.model_dump(
            exclude={"injection_id"}
        ):
            raise ValueError("The controlled retry differs from the authored workload")
        # The ordinary runner creates a fresh operation ID at execution, outside the prediction.
        request = request.model_copy(update={"injection": actual})
    return request, ordinal


def _scope(run, case, child, ordinal, capture):
    if (
        capture.procedure_run_id != run["id"]
        or capture.child_run_id != child["id"]
        or capture.wire_sha256 != child["wire_sha256"]
        or capture.environment.host_version != child["host_version"]
        or capture.transports != run["connection_transports"]
        or _utc(capture.started_at_utc) != _utc(child["created_at"])
        or _utc(capture.finished_at_utc) != _utc(child["finished_at"])
    ):
        raise ValueError("Host capture provenance differs from the saved acquisition")
    nodes = {}
    for role in ("A", "B"):
        binding, identity = child["physical_bindings"][role], child["identities"][role]
        applied = child["applied_settings"][role]
        reported = identity["capabilities"]["resource_limits"].get("control_transport")
        if reported is not None and reported != capture.transports[role]:
            raise ValueError("An observed node transport differs from the adjudicated host scope")
        nodes[role] = {
            **{key: binding[key] for key in ("device_id", "boot_id", "connection_id")},
            "transport": capture.transports[role],
            "firmware_build_id": identity["firmware_build_id"],
            "schema_sha256": identity["schema_sha256"],
            "applied_radio": applied["radio"],
            "applied_link": applied["link"],
        }
    return HostTimingScope.model_validate(
        {
            "catalog_id": run["catalog_id"],
            "group": case["group"],
            "model_version": MODEL_VERSION,
            "procedure_revision": run["procedure_revision"],
            "procedure_source_sha256": run["source_sha256"]["docs/test_procedures.md"],
            "procedure_plan_sha256": run["sha256"],
            "case_id": case["id"],
            "case_repetition": case["repetition"],
            "member_ordinal": ordinal + 1,
            "case_member_count": case["message_count"],
            "policy": case["policy"],
            "sender": child["sender"],
            "receiver": child["receiver"],
            "clock": "host_monotonic_ns",
            "timing_scope": model_series.HOST_TRANSACTION_SCOPE,
            "child_plan": child["plan"],
            "nodes": nodes,
            "environment": capture.environment,
        }
    )


def _independent_documents(run, capture, declaration, prediction_raw, uncertainty_raw, scope):
    raws = (prediction_raw, uncertainty_raw)
    registrations = (declaration.prediction, declaration.uncertainty)
    if any(type(raw) is not bytes or not 0 < len(raw) <= MAX_UPLOAD_BYTES for raw in raws) or tuple(
        _sha(raw) for raw in raws
    ) != tuple(registration.document_sha256 for registration in registrations):
        raise ValueError("Independent evidence bytes differ from the persisted declaration")
    sources = (
        _document(IndependentPrediction, prediction_raw),
        _document(IndependentUncertainty, uncertainty_raw),
    )
    declared = _utc(declaration.recorded_at_utc)
    started = _utc(run["created_at"])
    if not declared < started:
        raise ValueError("The declaration was not persisted before procedure acquisition")
    if (
        len({source.source_id for source in sources} | {capture.source_id}) != 3
        or len({source.reference_id for source in sources} | {capture.child_run_id}) != 3
        or len(
            {
                *(registration.document_sha256 for registration in registrations),
                capture.wire_sha256,
                *(source.trace_sha256 for source in sources),
            }
        )
        != 5
    ):
        raise ValueError(
            "Prediction, timing calibration and acquisition require distinct evidence origins"
        )
    require_public_metadata(declaration.tolerance_reference)
    for source, registration in zip(sources, registrations, strict=True):
        if (source.source_id, source.reference_id, source.trace_sha256) != (
            registration.source_id,
            registration.reference_id,
            registration.trace_sha256,
        ) or any(
            _utc(getattr(source, field)) != _utc(getattr(registration, field))
            for field in ("started_at_utc", "finished_at_utc")
        ):
            raise ValueError("Independent source does not match its trusted origin registration")
        if (
            source.scope != scope
            or set(source.phases) != set(PHASES)
            or not _utc(source.started_at_utc)
            < _utc(source.finished_at_utc)
            <= _utc(registration.registered_at_utc)
            <= declared
        ):
            raise ValueError("Independent evidence does not cover the exact prior four-phase scope")
        _decode(source.trace_b64, source.trace_sha256)
        require_public_metadata(source.model_dump(exclude={"trace_b64"}))
    if set(declaration.phase_tolerances_ns) != set(PHASES):
        raise ValueError("Predeclare a tolerance for each host phase and the whole transaction")
    return sources


def _observations(child, request, host_trace):
    observed = model_series.message_observation(child, request, host_trace=host_trace)
    if observed is None:
        raise ValueError("The exact protected MODEL-01 message observation is unavailable")
    host = observed["host_transaction_observation"]
    if (
        host["wire_observation"].get("status") != "verified"
        or not host["partition_complete"]
        or set(host["phases"]) != set(PHASES)
        or not all(host["configuration_exchanges"].get(role) for role in ("A", "B"))
        or set(host["verified_readbacks"]) != {"A", "B"}
    ):
        raise ValueError(
            "All four host phases, both applied configurations and readbacks are required"
        )
    events = iter(child["events"])
    for line in io.BytesIO(host_trace):
        wire = json.loads(line, object_pairs_hook=unique_object)
        if wire["direction"] == "node_event" and {"role": wire["role"], **wire["record"]} != next(
            events, None
        ):
            raise ValueError("A retained RF event differs from the exact host wire")
    if next(events, None) is not None:
        raise ValueError("An observed RF event is absent from the exact host wire")
    boundary = host["start_ns"]
    for name in PHASES:
        phase = host["phases"][name]
        if phase["start_ns"] != boundary or phase["end_ns"] - boundary != phase["duration_ns"]:
            raise ValueError("The host phase observations do not form a contiguous partition")
        boundary = phase["end_ns"]
    if boundary != host["end_ns"] or host["observed_ns"] != boundary - host["start_ns"]:
        raise ValueError("The host phase partition differs from the whole transaction")
    return observed, host


def _compare(observed, nominal, worst, uncertainty, tolerance):
    low, high = max(0, observed - uncertainty), observed + uncertainty
    lower_residual, upper_residual = low - nominal, high - nominal
    nominal_assessment = (
        "within_tolerance"
        if -tolerance <= lower_residual <= upper_residual <= tolerance
        else "discrepancy"
        if upper_residual < -tolerance or lower_residual > tolerance
        else "inconclusive"
    )
    containment = (
        "within_budget" if high <= worst else "exceeds_budget" if low > worst else "inconclusive"
    )
    return {
        "observed_ns": observed,
        "predicted_ns": nominal,
        "worst_case_ns": worst,
        "residual_ns": observed - nominal,
        "residual_interval_ns": [lower_residual, upper_residual],
        "timing_uncertainty_ns": uncertainty,
        "tolerance_ns": tolerance,
        "nominal_assessment": nominal_assessment,
        "budget_containment": containment,
    }


def _unassessed(child_run_id):
    return {
        "status": "inconclusive",
        "reason": None,
        "child_run_id": child_run_id,
        "scope": model_series.HOST_TRANSACTION_SCOPE,
        "whole": None,
        "phases": {},
        "hardware_qualified": False,
    }


def assess_host_transaction(
    run,
    case,
    child,
    *,
    host_trace,
    capture_context=None,
    declaration=None,
    prediction_raw=None,
    uncertainty_raw=None,
):
    """Compare one named C3 member. Custody objects must come from local host persistence."""
    base = _unassessed(child.get("id"))
    try:
        if not isinstance(declaration, PersistedDeclaration):
            raise ValueError("No trusted preacquisition host timing declaration is available")
        if not isinstance(capture_context, HostCaptureContext):
            raise ValueError("No trusted actual host capture context is available")
        request, ordinal = _target(run, case, child)
        scope = _scope(run, case, child, ordinal, capture_context)
        prediction, uncertainty = _independent_documents(
            run, capture_context, declaration, prediction_raw, uncertainty_raw, scope
        )
        observed, host = _observations(child, request, host_trace)
        phases = {}
        for name in PHASES:
            row = host["phases"][name]
            budget, bound = prediction.phases[name], uncertainty.phases[name]
            markers = PhaseMarkers.model_validate(
                {"start_boundary": row["start_boundary"], "end_boundary": row["end_boundary"]}
            )
            if any(
                (item.start_boundary, item.end_boundary)
                != (markers.start_boundary, markers.end_boundary)
                for item in (budget, bound)
            ):
                raise ValueError("Declared and measured host phase markers differ")
            phases[name] = {
                **markers.model_dump(),
                "start_ns": row["start_ns"],
                "end_ns": row["end_ns"],
                **_compare(
                    row["duration_ns"],
                    budget.nominal_ns,
                    budget.worst_case_ns,
                    bound.bound_ns,
                    declaration.phase_tolerances_ns[name],
                ),
            }
        whole = _compare(
            host["observed_ns"],
            sum(row["predicted_ns"] for row in phases.values()),
            sum(row["worst_case_ns"] for row in phases.values()),
            sum(row["timing_uncertainty_ns"] for row in phases.values()),
            declaration.whole_tolerance_ns,
        )
        checks = (*phases.values(), whole)
        if any(
            row["nominal_assessment"] == "discrepancy"
            or row["budget_containment"] == "exceeds_budget"
            for row in checks
        ):
            status, reason = (
                "discrepancy",
                "A declared nominal tolerance or expanded budget was exceeded",
            )
        elif all(
            row["nominal_assessment"] == "within_tolerance"
            and row["budget_containment"] == "within_budget"
            for row in checks
        ):
            status, reason = "within_declared_bounds", None
        else:
            status, reason = (
                "inconclusive",
                "The declared uncertainty overlaps a tolerance or budget boundary",
            )
        return {
            **base,
            "status": status,
            "reason": reason,
            "procedure_run_id": run["id"],
            "case_scope": scope.model_dump(),
            "capture": capture_context.model_dump(),
            "declaration": declaration.model_dump(),
            "independent_sources": [
                source.model_dump(exclude={"trace_b64", "scope", "phases"})
                for source in (prediction, uncertainty)
            ],
            "session_id": observed["session_id"],
            "data_attempts": observed["data_attempts"],
            "data_retries": observed["data_retries"],
            "confirmed_ack_transmissions": observed["confirmed_ack_transmissions"],
            "whole_uncertainty_basis": "conservative sum of the four predeclared phase bounds",
            "whole": whole,
            "phases": phases,
        }
    except ValidationError:
        return {**base, "reason": "A timing evidence document or scope has invalid typed fields"}
    except (KeyError, TypeError, ValueError, OSError, RecursionError) as exc:
        return {**base, "reason": str(exc) or type(exc).__name__}
