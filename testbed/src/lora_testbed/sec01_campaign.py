"""Bind named campaign intents to the existing authored SEC-01 matrix."""

import hashlib
import json
import re
from typing import Literal
from uuid import UUID

from pydantic import ConfigDict, Field

from . import content_series
from .diagnostic_jobs import WAIT_SECONDS as DIAGNOSTIC_WORK_S
from .experiments_v2 import SHA256, ContractModel, known_data
from .radio_runs import KeyMismatchRunRequest, PeerProfileMismatchCheck

KIND = "sec01_matrix"
CLEANUP_RESERVE_S = 15
RADIO_HOST_ALLOWANCE_S = 45  # RadioRuns.run outer work watchdog.
RADIO_CLEANUP_ALLOWANCE_S = 10
VECTOR_CONTROL_ALLOWANCE_S = 10
CASE_READBACK_ALLOWANCE_S = 10
DURATION_BASIS = "configured_sec01_children_and_public_vectors_plus_campaign_cleanup_v1"


class Sec01Case(ContractModel):
    model_config = ConfigDict(frozen=True)
    kind: Literal["sec01_matrix"]
    matrix_case_id: str = Field(pattern=r"^SEC-01-[0-9]{3}-C[1-3]-[a-z0-9_]{1,48}$")
    matrix_plan_sha256: SHA256
    workload_sha256: SHA256


def _digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def matrix_request(case=None):
    """Return the authored request supplying the stable full-matrix case IDs."""
    from .integration_matrices import MatrixRequest

    return MatrixRequest(catalog_id="SEC-01") if case is None else _selection(case)[0]


def _workload(request, row):
    control = content_series.run_request(request, row, 0)
    numbered = row.get("numbered_protection") is True
    lab = row["variant"] == "wrong_key"
    control_step = {"purpose": "intact", "request": control.model_dump()}
    preflight_only = None
    if numbered:
        steps = [
            {
                "purpose": "known_data",
                "request": control.model_dump(),
                "same_numbered_session": True,
                "count": row["message_count"],
            }
        ]
        purposes = ("known_data",) * row["message_count"]
    else:
        steps = [control_step | {"purpose": "intact_before"}]
        if lab:
            trial = KeyMismatchRunRequest(**control.model_dump())
            steps.append(
                {"purpose": "controlled_wrong_receiver_key", "request": trial.model_dump()}
            )
        else:
            preflight_only = PeerProfileMismatchCheck(
                **control.model_dump(), peer_security="none"
            ).model_dump()
        steps.append(control_step | {"purpose": "intact_after"})
        purposes = tuple(step["purpose"] for step in steps)
    workload = {
        "matrix_case_id": row["id"],
        "radio_children": steps,
        "receiver_profile_preflight": preflight_only,
        "public_vectors": {
            "roles": request.roles,
            "request": content_series.public_vector_request(
                row["public_vector_bytes"]
            ).model_dump(),
        },
    }
    return control, purposes, _digest(workload)


def templates(*, groups=None):
    """Expose every authored case unless the caller explicitly selects groups."""
    from .integration_matrices import compile_matrix

    if groups is not None and (not groups or set(groups) - {"C1", "C2", "C3"}):
        raise ValueError("Select authored SEC-01 groups C1, C2 or C3")
    request = matrix_request()
    canonical = compile_matrix(request)
    if not canonical["full_plan"]:
        raise ValueError("The authored SEC-01 matrix is unavailable")
    return [
        {
            "label": f"{row['id']} {row['direction']} repetition {row['repetition']}",
            "case": Sec01Case(
                kind=KIND,
                matrix_case_id=row["id"],
                matrix_plan_sha256=compile_matrix(request, case_ids=[row["id"]])["sha256"],
                workload_sha256=_workload(request, row)[2],
            ).model_dump(),
        }
        for row in canonical["cases"]
        if groups is None or row["group"] in groups
    ]


def _selection(case):
    from .integration_matrices import compile_matrix

    case = Sec01Case.model_validate(case)
    request = matrix_request()
    plan = compile_matrix(request, case_ids=[case.matrix_case_id])
    [row] = plan["cases"]
    control, purposes, workload = _workload(request, row)
    if plan["sha256"] != case.matrix_plan_sha256 or workload != case.workload_sha256:
        raise ValueError("The selected SEC-01 matrix or its workload has changed")
    return request, plan, row, control, purposes


def _budget(request, row, control, purposes):
    from .campaign_plans import BATCH_SECONDS

    child_s = (
        (control.timeout_ms + 999) // 1000 + RADIO_HOST_ALLOWANCE_S + RADIO_CLEANUP_ALLOWANCE_S
    )
    public_vector_s = len(request.roles) * (DIAGNOSTIC_WORK_S + VECTOR_CONTROL_ALLOWANCE_S)
    work_s = len(purposes) * child_s + public_vector_s + CASE_READBACK_ALLOWANCE_S
    bound = work_s + CLEANUP_RESERVE_S
    blockers = []
    if bound > BATCH_SECONDS:
        blockers.append(
            f"SEC-01 {row['group']} needs one atomic {len(purposes)}-message numbered session. "
            f"Configured serialized child, diagnostic and cleanup windows require up to "
            f"{bound} seconds, above the {BATCH_SECONDS}-second campaign batch cap."
        )
    return {
        "direction": row["direction"],
        "repetition": row["repetition"],
        "roles": request.roles,
        "planned_radio_children": len(purposes),
        "planned_public_vectors": len(request.roles),
        "requires_lab_firmware": row["variant"] == "wrong_key",
        "profile_preflight_only": row["variant"] == "peer_profile_mismatch",
        "duration_bound_s": bound,
        "work_cutoff_s": work_s,
        "cleanup_reserve_s": CLEANUP_RESERVE_S,
        "duration_basis": DURATION_BASIS,
        "schedulable": not blockers,
        "blockers": blockers,
    }


def budget(case):
    """Compute configured software caps, including work and cancellation reserve."""
    request, _, row, control, purposes = _selection(case)
    return _budget(request, row, control, purposes)


def preflight(procedures, radio, case):
    """Combine the existing owned readiness checks with the scheduling bound."""
    request, plan, row, control, purposes = _selection(case)
    limits = _budget(request, row, control, purposes)
    preview = procedures.matrix_preview(request, radio, case_ids=[row["id"]])
    if (
        preview["sha256"] != plan["sha256"]
        or preview["catalog_id"] != "SEC-01"
        or preview["case_count"] != 1
        or [entry["id"] for entry in preview["cases"]] != [row["id"]]
    ):
        raise ValueError("Campaign preflight returned a different SEC-01 matrix case")
    [selected] = preview["cases"]
    if any(selected.get(key) != value for key, value in row.items()):
        raise ValueError("Campaign preflight altered the authored SEC-01 case")
    blockers = [*limits["blockers"], *selected["blockers"]]
    return {
        "ready": selected["ready"] is True and preview["ready_case_count"] == 1 and not blockers,
        "blockers": blockers,
        "catalog_id": "SEC-01",
        "group": row["group"],
        "direction": row["direction"],
        "repetition": row["repetition"],
        "roles": request.roles,
        "required_nodes": len(request.roles),
        "matrix_case_id": row["id"],
        "procedure_plan_sha256": plan["sha256"],
        "schedulable": limits["schedulable"],
        "requires_lab_firmware": limits["requires_lab_firmware"],
        "profile_preflight_only": limits["profile_preflight_only"],
        "hardware_validated": False,
    }


def _uuid(value):
    return isinstance(value, str) and str(UUID(value)) == value


def _sha(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def _ledger_refs(record, row, purposes, evidence):
    index = {identifier: ordinal for ordinal, identifier in enumerate(row["run_ids"], 1)}
    children = {}
    vector_lists = []
    sessions = []
    for offset, entry in enumerate(evidence, 1):
        if offset >= 256:
            raise ValueError("SEC-01 selected case evidence exceeds its bounded ledger")
        if entry["run_id"] != record["id"] or entry["case_id"] != row["id"]:
            raise ValueError("SEC-01 ledger belongs to a different procedure or case")
        document = entry["document"]
        if "public_vector_checks" in document:
            vector_lists.append(document["public_vector_checks"])
        if "protection_session_cleanup" in document:
            sessions.append(document)
        if "child_run_id" not in document or "purpose" not in document:
            continue
        identifier = document["child_run_id"]
        ordinal = index.get(identifier)
        if (
            ordinal is None
            or identifier in children
            or ordinal != document.get("ordinal")
            or purposes[ordinal - 1] != document["purpose"]
        ):
            raise ValueError("Invalid SEC-01 radio ledger ownership or purpose")
        children[identifier] = {
            key: document.get(key)
            for key in (
                "child_run_id",
                "ordinal",
                "purpose",
                "session_id",
                "message_id",
                "status",
                "wire_sha256",
                "cleanup_confirmed",
            )
        }
    if len(sessions) > 1 or len(vector_lists) > 1:
        raise ValueError("Duplicate SEC-01 session or public-vector evidence")
    return children, sessions[0] if sessions else None, vector_lists


def _assessed_negative(row, control, children, bindings):
    measurements = row.get("measurements") or {}
    controls = measurements.get("before_after_controls") or {}
    before, *_, after = row["run_ids"]
    if (
        controls.get("verified") is not True
        or controls.get("before_run_id") != before
        or controls.get("after_run_id") != after
        or controls.get("fresh_distinct_sessions_and_key_sets") is not True
        or controls.get("verified_readbacks") != {"before": True, "after": True}
        or controls.get("payload_sha256")
        != hashlib.sha256(known_data(control.source_seed, 1, control.message_bytes)).hexdigest()
        or len({child["session_id"] for child in children.values()}) != len(children)
        or any(child["message_id"] is not None for child in children.values())
    ):
        return False
    idle = measurements.get("idle_after_recovery") or {}
    if not all(
        role in idle and content_series.unkeyed_idle(idle[role], binding)
        for role, binding in bindings.items()
    ):
        return False
    mismatch = measurements.get("profile_preflight")
    wrong_key = measurements.get("wrong_key")
    if row["variant"] == "wrong_key":
        return mismatch is None and wrong_key == {
            "radio_run_id": row["run_ids"][1],
            "verified": True,
            "auth_rejected": 1,
        }
    if (
        wrong_key is not None
        or not isinstance(mismatch, dict)
        or mismatch.get("verified") is not True
    ):
        return False
    try:
        recomputed = content_series.peer_profile_preflight_evidence(
            bindings,
            control,
            {"ready": False, "blockers": mismatch["blockers"]},
            mismatch["idle_before"],
            mismatch["idle_after"],
            {"before": [before], "after": [before]},
        )
    except (KeyError, TypeError):
        return False
    return recomputed == mismatch


def _assessed_numbered(row, control, children, session):
    result = row.get("measurements") or {}
    ids = row["run_ids"]
    count = row["message_count"]
    if session is None:
        return False
    return (
        len({child["session_id"] for child in children.values()}) == 1
        and all(
            children[identifier]["message_id"] == ordinal
            for ordinal, identifier in enumerate(ids, 1)
        )
        and [item.get("child_run_id") for item in result.get("members", [])] == ids
        and all(
            not item.get("exclusions") and item.get("status") == "completed"
            for item in result["members"]
        )
        and result.get("verified_messages") == result.get("requested_messages") == count
        and result.get("source_seed") == control.source_seed
        and result.get("session_id") == session.get("session_id") == children[ids[0]]["session_id"]
        and all(result.get(key) == session.get(key) for key in ("wire_run_id", "key_set_id"))
        and (
            _uuid(session.get("key_set_id"))
            if control.security != "none"
            else session.get("key_set_id") is None
        )
        and session.get("cleanup_confirmed") is True
        and session.get("requested_messages") == session.get("dispatched_messages") == count
        and session.get("assessed_ordinals") == list(range(1, count + 1))
        and session.get("undispatched_ordinals") == []
    )


def child_projection(record, case, expected_bindings, evidence=()):
    """Bind partial or terminal child evidence without repeating the radio assessment."""
    request, plan, planned, control, purposes = _selection(case)
    rows = record.get("cases") or []
    if (
        record.get("catalog_id") != "SEC-01"
        or record.get("mode") != "hardware"
        or record.get("procedure_revision") != plan["procedure_revision"]
        or record.get("request") != plan["request"]
        or record.get("sha256") != plan["sha256"]
        or record.get("case_count") != 1
        or record.get("full_plan") is not False
        or record.get("full_procedure_passed") is not False
        or record.get("hardware_validated") is not False
        or set(expected_bindings) != set(request.roles)
        or record.get("physical_bindings") != expected_bindings
        or len(rows) != 1
        or any(rows[0].get(key) != value for key, value in planned.items())
    ):
        raise ValueError("The saved SEC-01 procedure does not match the selected case and roles")
    [row] = rows
    ids = row["run_ids"]
    if (
        not isinstance(ids, list)
        or len(ids) > len(purposes)
        or any(not _uuid(identifier) for identifier in ids)
        or len(set(ids)) != len(ids)
    ):
        raise ValueError("Invalid SEC-01 radio links")
    children, session, vector_lists = _ledger_refs(record, row, purposes, evidence)
    vectors = content_series.sec_case_vector_receipts(record, row)
    valid_vectors = (
        len(vectors) == len(request.roles)
        and {item["binding"]["role"] for item in vectors} == set(request.roles)
        and vector_lists == [vectors]
        and all(
            item["procedure_run_id"] == record["id"]
            and item["binding"] == expected_bindings[item["binding"]["role"]]
            and item["verified"] is True
            and _uuid(item["diagnostic_run_id"])
            and _sha(item["diagnostic_wire_sha256"])
            and _sha(item["operation_events_sha256"])
            for item in vectors
        )
        and len({item["diagnostic_run_id"] for item in vectors}) == len(request.roles)
    )
    numbered = planned.get("numbered_protection") is True
    # A selected positive child has no paired protection mode in this procedure run.
    # Case delivery and whole-run matched overhead have separate assessments.
    comparisons = record.get("security_comparison") or []
    expected_assessment = "inconclusive" if numbered else "pass"
    if row["assessment"] == "pass" and (
        row["status"] != "completed"
        or record["status"] != "completed"
        or record["assessment"] != expected_assessment
        or numbered
        and (
            len(comparisons) != 1
            or comparisons[0].get("matched_pairs") != 0
            or comparisons[0].get("status") != "inconclusive"
            or any(
                comparisons[0].get(key) != row[key]
                for key in ("group", "direction", "message_bytes", "repetition")
            )
        )
        or row.get("cleanup_verified") is not True
        or len(ids) != len(purposes)
        or len(children) != len(ids)
        or not valid_vectors
        or not all(
            child["status"] == "completed"
            and child["cleanup_confirmed"] is True
            and _sha(child["wire_sha256"])
            and child["session_id"]
            for child in children.values()
        )
        or not (
            _assessed_numbered(row, control, children, session)
            if numbered
            else _assessed_negative(row, control, children, expected_bindings)
        )
    ):
        raise ValueError("The saved SEC-01 case pass conflicts with its execution or evidence")
    return {
        "procedure_id": record["id"],
        "procedure_plan_sha256": plan["sha256"],
        "matrix_case_id": row["id"],
        "group": row["group"],
        "direction": row["direction"],
        "repetition": row["repetition"],
        "procedure_status": record["status"],
        "procedure_assessment": record["assessment"],
        "status": row["status"],
        "assessment": row["assessment"],
        "reason": row.get("reason") or record.get("reason"),
        "cleanup_verified": row.get("cleanup_verified"),
        "planned_radio_children": len(purposes),
        "linked_radio_run_ids": list(ids),
        "completed_radio_links": [
            children[identifier] for identifier in ids if identifier in children
        ],
        "public_vectors": [
            {
                "role": item["binding"]["role"],
                "diagnostic_run_id": item["diagnostic_run_id"],
                "diagnostic_wire_sha256": item["diagnostic_wire_sha256"],
                "operation_events_sha256": item["operation_events_sha256"],
            }
            for item in vectors
            if valid_vectors
        ],
        "configuration_only_mismatch": row["variant"] == "peer_profile_mismatch",
        "numbered_session_id": session.get("session_id") if session else None,
        "hardware_validated": False,
    }
