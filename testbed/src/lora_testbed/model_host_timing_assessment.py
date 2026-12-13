"""Assess retained MODEL-01 C3 acquisitions through trusted local server custody."""

import io
import json
import sqlite3
from collections import Counter
from copy import deepcopy
from typing import Protocol

from pydantic import Field

from . import fault_accounting, model_series
from .experiments_v2 import SHA256, known_data
from .local_voice_instrument import Timestamp, _utc
from .model_host_timing_evidence import (
    CaseID,
    HostCaptureContext,
    RegisteredIndependentEvidence,
    _scope,
    _target,
    _unassessed,
    assess_host_transaction,
)
from .model_host_timing_store import HostTimingStore
from .model_timing_evidence import _sha
from .models import StrictModel
from .procedure_radio_archives import _has_saved_wire
from .radio_runs import MAX_WIRE_BYTES, LabRadioRunRequest, RadioRuns
from .rf_events_v2 import RunID
from .v2 import unique_object

_ARCHIVE_ERRORS = (AttributeError, KeyError, TypeError, ValueError, OSError, sqlite3.Error)
_CONTROL_STAGES = ("before", "fault", "after")


class TrustedHostTimingAcquisition(StrictModel):
    """Server receipt for an exact member's pre-run selection and actual capture."""

    case_id: CaseID
    member_ordinal: int = Field(ge=1, le=10)
    declaration_id: RunID
    declaration_sha256: SHA256
    selected_at_utc: Timestamp
    prediction: RegisteredIndependentEvidence
    uncertainty: RegisteredIndependentEvidence
    capture: HostCaptureContext


class HostTimingProvider(Protocol):
    """Read authenticated local selection, separate origin registrations and capture.

    After observing committed declaration custody, the implementation must commit
    its exact cohort and member selection before parent acquisition. Bind the
    resulting run and child IDs through the actual acquisition receipt. Authenticate
    prediction and calibration independently, and record the original host runtime
    and wire. The selection timestamp attests committed visibility.
    Install the provider in trusted server composition. Request payloads and
    uploaded evidence cannot supply these receipts.
    """

    def load_acquisition(
        self, procedure_run_id: str, case_id: str, child_run_id: str
    ) -> TrustedHostTimingAcquisition | None: ...


def _read_original_wire(child, radio):
    wire = child["saved_files"]["wire"]
    length = wire["length_bytes"]
    if type(length) is not int or not 0 < length <= MAX_WIRE_BYTES:
        raise ValueError("The original host trace exceeds the read bound")
    with radio.content(child["id"], "wire").open("rb") as stream:
        trace = stream.read(length + 1)
    if (
        len(trace) != length
        or _sha(trace) != wire["sha256"]
        or wire["sha256"] != child["wire_sha256"]
    ):
        raise ValueError("The original host trace differs from the saved wire identity")
    return trace


def assess_saved_host_transaction(
    run,
    case,
    child_run_id: str,
    *,
    radio: RadioRuns,
    store: HostTimingStore,
    provider: HostTimingProvider | None = None,
):
    """Read the original C3 child and verify its host timing comparison."""
    unavailable = _unassessed(child_run_id)
    if provider is None:
        return {**unavailable, "reason": "No trusted local host timing provider is configured"}
    try:
        if child_run_id not in case["run_ids"]:
            raise ValueError("The case does not own this child")
        child = radio.get(child_run_id)
        if child["id"] != child_run_id:
            raise ValueError("The saved child has a different ID")
        request, ordinal = _target(run, case, child)
    except (KeyError, TypeError, ValueError, OSError, sqlite3.Error):
        return {**unavailable, "reason": "The original completed C3 member is unavailable"}

    try:
        acquired = provider.load_acquisition(run["id"], case["id"], child_run_id)
        if not isinstance(acquired, TrustedHostTimingAcquisition):
            raise ValueError("No trusted acquisition receipt")
        acquired = TrustedHostTimingAcquisition.model_validate(acquired.model_dump())
        if (acquired.case_id, acquired.member_ordinal) != (case["id"], ordinal + 1):
            raise ValueError("The selection belongs to a different member")
        scope = _scope(run, case, child, ordinal, acquired.capture)
        selected = _utc(acquired.selected_at_utc)
        if not selected < _utc(run["created_at"]):
            raise ValueError("The selection does not precede procedure acquisition")
    except (LookupError, TypeError, ValueError, OSError, RuntimeError, sqlite3.Error):
        return {
            **unavailable,
            "reason": "No matching trusted preselected host capture is available",
        }

    try:
        custody = store.load_predeclared(
            acquired.declaration_id,
            scope=scope,
            acquisition_started_at_utc=run["created_at"],
        )
        if (
            custody is None
            or custody.declaration_sha256 != acquired.declaration_sha256
            or custody.declaration.prediction != acquired.prediction
            or custody.declaration.uncertainty != acquired.uncertainty
            or _utc(custody.declaration.recorded_at_utc) > selected
        ):
            raise ValueError("The independently authenticated origins or custody do not match")
    except (LookupError, TypeError, ValueError, OSError, sqlite3.Error):
        return {
            **unavailable,
            "reason": "No matching immutable declaration with independently registered origins",
        }

    try:
        trace = _read_original_wire(child, radio)
    except (KeyError, TypeError, ValueError, OSError, sqlite3.Error):
        return {**unavailable, "reason": "The verified original host wire trace is unavailable"}

    try:
        payload = _verify_saved_payload(child, request, radio)
    except _ARCHIVE_ERRORS:
        return {**unavailable, "reason": "The original source and recovered payload did not verify"}

    result = assess_host_transaction(
        run,
        case,
        child,
        host_trace=trace,
        capture_context=acquired.capture,
        declaration=custody.declaration,
        prediction_raw=custody.prediction_raw,
        uncertainty_raw=custody.uncertainty_raw,
    )
    if result["whole"] is not None:
        result.update(
            declaration_sha256=custody.declaration_sha256,
            selected_at_utc=acquired.selected_at_utc,
            payload_receipt=payload,
        )
    return result


def _verify_saved_payload(child, request, radio):
    expected = known_data(request.source_seed, 1, request.message_bytes)
    receipt = {"length_bytes": len(expected), "sha256": _sha(expected)}
    for kind in ("source", "recovered"):
        if child["saved_files"].get(kind) != receipt:
            raise ValueError("The saved payload receipt differs from the exact case bytes")
        with radio.content(child["id"], kind).open("rb") as stream:
            if stream.read(len(expected) + 1) != expected:
                raise ValueError("The original payload differs from the exact case bytes")
    return receipt


def _read_retry_delivery(child, request, radio):
    if not _has_saved_wire("MODEL-01", child):
        raise ValueError("The original radio wire is unavailable")
    trace = _read_original_wire(child, radio)
    retained = iter(child["events"])
    for line in io.BytesIO(trace):
        row = json.loads(line, object_pairs_hook=unique_object)
        if row["direction"] == "node_event" and {"role": row["role"], **row["record"]} != next(
            retained, None
        ):
            raise ValueError("A retained event differs from the original radio wire")
    if next(retained, None) is not None:
        raise ValueError("The original radio wire is missing a retained event")

    _verify_saved_payload(child, request, radio)
    observed = model_series.message_observation(child, request, host_trace=trace)
    if observed is None:
        raise ValueError("The archived delivery and attempts do not reconcile")
    return observed


def _retry_control_links(run, case, evidence):
    trial_owners = Counter(
        trial_id for row in run["cases"] for trial_id in row.get("trial_ids", ())
    )
    child_owners = {child_id for row in run["cases"] for child_id in row.get("run_ids", ())}
    links = []
    children = Counter()
    trials = Counter()
    claimed_faults = set()
    for row in evidence:
        if not isinstance(row, dict) or (row.get("run_id"), row.get("case_id")) != (
            run["id"],
            case["id"],
        ):
            continue
        document = row.get("document")
        if not isinstance(document, dict) or "trial_id" not in document:
            continue
        trial_id = document["trial_id"]
        if isinstance(trial_id, str):
            trials[trial_id] += 1
        stages = document.get("children")
        if not isinstance(stages, dict):
            continue
        children.update(identifier for identifier in stages.values() if isinstance(identifier, str))
        fault = stages.get("fault")
        if isinstance(fault, str):
            claimed_faults.add(fault)
        if (
            isinstance(trial_id, str)
            and set(stages) == set(_CONTROL_STAGES)
            and all(isinstance(identifier, str) and identifier for identifier in stages.values())
        ):
            links.append({**document, "received_at": row.get("received_at")})

    # Keep any readable ownership claim, even when its row cannot authorize a pair.
    result = dict.fromkeys(claimed_faults)
    for link in links:
        trial_id, stages = link["trial_id"], link["children"]
        if (
            trial_id in case.get("trial_ids", ())
            and trial_owners[trial_id] == trials[trial_id] == 1
            and all(children[identifier] == 1 for identifier in stages.values())
            and all(stages[stage] not in child_owners for stage in ("before", "after"))
        ):
            result[stages["fault"]] = link
    return result


def _retry_controls(run, child, request, link, *, radio, lab_trials):
    trial = lab_trials.get(link["trial_id"])
    if not (
        trial["id"] == link["trial_id"]
        and trial["enclosing_procedure_id"] == run["id"]
        and trial["bindings"] == run["physical_bindings"]
        and trial["status"] == link["status"] == "completed"
        and trial["outcome"] == link["outcome"] == "pass"
        and link["cleanup_confirmed"] is True
        and trial["children"] == link["children"]
        and set(link["child_wire_sha256"]) == set(_CONTROL_STAGES)
        and LabRadioRunRequest.model_validate(trial["request"]) == request
    ):
        raise ValueError("The original trial and case evidence disagree")

    records = {stage: radio.get(trial["children"][stage]) for stage in ("before", "after")}
    before, after = records["before"], records["after"]
    records["fault"] = child
    if not (
        all(
            record["id"] == trial["children"][stage]
            and record["wire_sha256"] == link["child_wire_sha256"][stage]
            and record["host_sources"] == child["host_sources"]
            and record["host_version"] == child["host_version"]
            and record["identities"] == child["identities"]
            for stage, record in records.items()
        )
        and _utc(run["created_at"])
        <= _utc(trial["created_at"])
        <= _utc(before["created_at"])
        < _utc(before["finished_at"])
        <= _utc(child["created_at"])
        < _utc(child["finished_at"])
        <= _utc(after["created_at"])
        < _utc(after["finished_at"])
        <= _utc(trial["finished_at"])
        <= _utc(link["received_at"])
        <= _utc(run["finished_at"])
        and len({record["wire_sha256"] for record in records.values()}) == 3
        and all(record["session_id"] for record in records.values())
        and len({record["security"]["key_set_id"] for record in records.values()} - {None}) == 3
        and fault_accounting.matched_controls(before, child, after)
    ):
        raise ValueError("The saved controls do not bracket the exact retry radio member")
    receipt = {"trial_id": trial["id"]}
    control = request.control()
    for stage in ("before", "after"):
        observed = _read_retry_delivery(records[stage], control, radio)
        receipt[stage] = {
            key: observed[key] for key in ("child_run_id", "session_id", "recorded_wire_sha256")
        }
    return receipt


def _controlled_retry_result(run, case, members, *, radio, lab_trials, evidence):
    try:
        links = _retry_control_links(run, case, evidence) if lab_trials is not None else {}
    except _ARCHIVE_ERRORS:
        links = {}
    signed = {member["child_run_id"] for member in members if member["whole"] is not None}
    observations = []
    for identifier in case["run_ids"]:
        row = {
            "child_run_id": identifier,
            "retry": None,
            "controls": None,
            "control_custody": "unassessed",
            "signed_timing_verified": identifier in signed,
        }
        observations.append(row)
        try:
            child = radio.get(identifier)
            if child["id"] != identifier:
                raise ValueError("The saved child has a different ID")
            request, _ = _target(run, case, child)
            retry = _read_retry_delivery(child, request, radio)
        except _ARCHIVE_ERRORS:
            row["finding"] = "original_retry_delivery_unavailable"
            continue
        row["retry"] = {
            key: retry[key]
            for key in (
                "session_id",
                "recorded_wire_sha256",
                "data_retries",
                "data_attempts",
                "accepted_ack_observations",
                "within_expanded_budget",
            )
        }
        link = links.get(identifier)
        if link is None:
            row["control_custody"] = "invalid" if identifier in links else "missing"
        else:
            try:
                row["controls"] = _retry_controls(
                    run, child, request, link, radio=radio, lab_trials=lab_trials
                )
                row["control_custody"] = "verified"
            except _ARCHIVE_ERRORS:
                row["control_custody"] = "invalid"
        if row["controls"] is None:
            row["finding"] = "original_matched_before_and_after_controls_unavailable"

    verdict = model_series.message_host_timing_result(run, case, members)
    requested = verdict["requested_members"]
    retries = sum(row["retry"] is not None for row in observations)
    controls = sum(row["controls"] is not None for row in observations)
    complete = requested == retries == controls == verdict["verified_members"]
    verdict.update(
        retry_observations=observations,
        verified_retry_members=retries,
        verified_control_pairs=controls,
        signed_timing_status=verdict["status"],
    )
    verdict["assertions"].update(
        original_retry_cohort="pass" if retries == requested else "inconclusive",
        original_matched_before_and_after_controls=(
            "pass" if controls == requested else "inconclusive"
        ),
    )
    sender_over_budget = any(
        row["retry"] is not None and row["retry"]["within_expanded_budget"] is False
        for row in observations
    )
    if sender_over_budget:
        verdict["assertions"]["matched_message_evidence_and_budget_containment"] = "fail"
    elif retries == requested and all(
        row["retry"]["within_expanded_budget"] is True for row in observations
    ):
        verdict["assertions"]["matched_message_evidence_and_budget_containment"] = "pass"
    if not complete:
        verdict.update(
            outcome="inconclusive",
            status="inconclusive",
            reason=(
                "The exact retry cohort requires original retry deliveries, signed host timing, "
                "and matching before and after controls for every member"
            ),
        )
    elif sender_over_budget and verdict["outcome"] != "fail":
        verdict.update(
            outcome="fail",
            status="discrepancy",
            reason="An original retry exceeded the expanded sender completion budget",
        )
    return verdict


def saved_host_timing_view(run, case, *, radio, store, provider=None, lab_trials=None, evidence=()):
    """Use the same read-only timing view for dashboard inspection and case export."""
    configured = callable(getattr(provider, "load_acquisition", None))
    report = {
        "provider_configured": configured,
        "members": [
            assess_saved_host_transaction(
                run, case, child_id, radio=radio, store=store, provider=provider
            )
            for child_id in case.get("run_ids", [])
        ]
        if configured
        else [],
        "reason": None if configured else "No trusted local host timing provider is configured",
    }
    summary = (case.get("measurements") or {}).get("trusted_host_timing")
    if summary is not None:
        report["terminal_assessment"] = summary
    if (
        run.get("catalog_id") == "MODEL-01"
        and run.get("status") == "completed"
        and case.get("driver") == "model_message"
        and case.get("status") == "completed"
    ):
        if case.get("policy") == "controlled_retry":
            report["controlled_retry_assessment"] = _controlled_retry_result(
                run, case, report["members"], radio=radio, lab_trials=lab_trials, evidence=evidence
            )
        elif configured:
            report["timing_readback"] = {
                "requested_members": case["message_count"],
                "verified_members": sum(
                    member["whole"] is not None for member in report["members"]
                ),
            }
    return report


def finalize_saved_host_timing(
    run, *, radio, store, provider=None, lab_trials=None, case_evidence=None
):
    """Return the completed procedure with its C3 verdicts, without writing custody."""
    if run["catalog_id"] != "MODEL-01" or run["status"] != "completed":
        return run
    configured = callable(getattr(provider, "load_acquisition", None))
    if not configured and not any(
        case.get("policy") == "controlled_retry" and case.get("status") == "completed"
        for case in run["cases"]
    ):
        return run
    finalized = deepcopy(run)
    for case in finalized["cases"]:
        if case["driver"] != "model_message" or case["status"] != "completed":
            continue
        controlled = case["policy"] == "controlled_retry"
        if not controlled and not configured:
            continue
        view = saved_host_timing_view(
            finalized,
            case,
            radio=radio,
            store=store,
            provider=provider,
            lab_trials=lab_trials,
            evidence=case_evidence(case["id"]) if controlled and case_evidence is not None else (),
        )
        verdict = (
            view["controlled_retry_assessment"]
            if controlled
            else model_series.message_host_timing_result(finalized, case, view["members"])
        )
        case.update(assessment=verdict["outcome"], reason=verdict["reason"])
        case["measurements"]["trusted_host_timing"] = verdict
        if configured:
            outcomes = verdict["assertions"]
            case["assertions"] = [
                row for row in case["assertions"] if row["code"] not in outcomes
            ] + [{"code": code, "outcome": outcome} for code, outcome in outcomes.items()]
            case["measurements"]["whole_transaction_assessment"] = verdict["status"]
    assessments = {case["assessment"] for case in finalized["cases"]}
    finalized["assessment"] = (
        "fail" if "fail" in assessments else "pass" if assessments == {"pass"} else "inconclusive"
    )
    return finalized
