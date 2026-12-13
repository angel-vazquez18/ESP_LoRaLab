"""Bind generic campaign cases to the authored IF-02 procedure runner."""

import hashlib
from typing import Literal
from uuid import UUID

from pydantic import ConfigDict, Field

from .experiments_v2 import SHA256, ContractModel
from .run_protocol_v2 import ARM_WINDOW_US

KIND = "if02_matrix"
CLEANUP_RESERVE_S = 15
DURATION_BASIS = "configured_if02_member_timeout_plus_arm_window_and_host_cleanup_reserve_v1"


class If02Case(ContractModel):
    model_config = ConfigDict(frozen=True)
    kind: Literal["if02_matrix"]
    matrix_case_id: str = Field(pattern=r"^IF-02-[0-9]{3}-C[1-3]-[a-z0-9_]{1,48}$")
    matrix_plan_sha256: SHA256
    workload_sha256: SHA256


def matrix_request():
    from .integration_matrices import MatrixRequest

    return MatrixRequest(catalog_id="IF-02")


def _workload(request, row):
    from .integration_matrices import link_request
    from .radio_runs import PeerMismatchCheck

    control = link_request(request, row, 0)
    rows = [control.model_dump_json()]
    if row["driver"] == "peer_mismatch":
        rows.insert(0, PeerMismatchCheck.from_control(control).model_dump_json())
    return control, hashlib.sha256("\n".join(rows).encode()).hexdigest()


def templates():
    """Materialize the full default matrix as individually addressable campaign intents."""
    from .integration_matrices import compile_matrix

    request = matrix_request()
    canonical = compile_matrix(request)
    if not canonical["full_plan"]:
        raise ValueError("The authored full IF-02 matrix is unavailable")
    return [
        {
            "label": f"{row['id']} {row['direction']} repetition {row['repetition']}",
            "case": If02Case(
                kind=KIND,
                matrix_case_id=row["id"],
                matrix_plan_sha256=compile_matrix(request, case_ids=[row["id"]])["sha256"],
                workload_sha256=_workload(request, row)[1],
            ).model_dump(),
        }
        for row in canonical["cases"]
    ]


def _selection(case):
    from .integration_matrices import compile_matrix

    case = If02Case.model_validate(case)
    request = matrix_request()
    plan = compile_matrix(request, case_ids=[case.matrix_case_id])
    if plan["sha256"] != case.matrix_plan_sha256:
        raise ValueError("The selected IF-02 matrix plan has changed")
    [selected] = plan["cases"]
    radio, digest = _workload(request, selected)
    if digest != case.workload_sha256:
        raise ValueError("The selected IF-02 radio workload has changed")
    return request, plan, radio


def _radio_children(row):
    if row["driver"] == "known_data_batch":
        return row["message_count"]
    if row["driver"] == "peer_mismatch":
        return 2  # One pre-arm refusal and one fresh recovery transfer.
    raise ValueError("This IF-02 case has no scheduled campaign workload")


def budget(case):
    """Schedule the configured timeout and receiver-arm window for each radio child.

    Reserve time for Stop and node idle readback. Preparation and artifact I/O share the
    work window, so retain partial evidence if the campaign reaches its cutoff.
    """
    _, plan, radio = _selection(case)
    [row] = plan["cases"]
    children = _radio_children(row)
    per_child_us = radio.timeout_ms * 1000 + ARM_WINDOW_US
    work_s = (children * per_child_us + 999_999) // 1_000_000
    return {
        "direction": row["direction"],
        "repetition": row["repetition"],
        "planned_radio_children": children,
        "duration_bound_s": work_s + CLEANUP_RESERVE_S,
        "work_cutoff_s": work_s,
        "cleanup_reserve_s": CLEANUP_RESERVE_S,
        "duration_basis": DURATION_BASIS,
    }


def preflight(procedures, radio, case):
    request, plan, _ = _selection(case)
    [selected] = plan["cases"]
    preview = procedures.matrix_preview(request, radio, case_ids=[selected["id"]])
    if (
        preview["sha256"] != plan["sha256"]
        or preview["case_count"] != 1
        or [row["id"] for row in preview["cases"]] != [selected["id"]]
    ):
        raise ValueError("Campaign preflight returned a different IF-02 matrix case")
    [row] = preview["cases"]
    return {
        "ready": row["ready"] is True and preview["ready_case_count"] == 1 and not row["blockers"],
        "blockers": row["blockers"],
        "catalog_id": "IF-02",
        "group": selected["group"],
        "direction": selected["direction"],
        "repetition": selected["repetition"],
        "roles": request.roles,
        "required_nodes": len(request.roles),
        "matrix_case_id": selected["id"],
        "procedure_plan_sha256": plan["sha256"],
        "hardware_validated": False,
    }


def child_projection(record, case, expected_bindings):
    """Bind the terminal selected case and keep its real linked or partial radio evidence."""
    request, plan, radio = _selection(case)
    [selected] = plan["cases"]
    rows = record.get("cases") or []
    if (
        record.get("catalog_id") != "IF-02"
        or record.get("procedure_revision") != plan["procedure_revision"]
        or record.get("mode") != "hardware"
        or record.get("request") != plan["request"]
        or record.get("sha256") != plan["sha256"]
        or record.get("case_count") != 1
        or record.get("full_plan") is not False
        or record.get("full_procedure_passed") is not False
        or record.get("hardware_validated") is not False
        or set(expected_bindings) != set(request.roles)
        or record.get("physical_bindings") != expected_bindings
        or len(rows) != 1
        or any(rows[0].get(key) != value for key, value in selected.items())
    ):
        raise ValueError("The saved procedure does not match the selected IF-02 case and bindings")

    [row] = rows
    children = row["run_ids"]
    expected_children = _radio_children(selected)
    if (
        not isinstance(children, list)
        or len(children) > expected_children
        or any(
            not isinstance(identifier, str) or str(UUID(identifier)) != identifier
            for identifier in children
        )
        or len(set(children)) != len(children)
    ):
        raise ValueError("Invalid radio links for the saved IF-02 case")
    if row["assessment"] == "pass" and (
        row["status"] != "completed"
        or record["status"] != "completed"
        or record["assessment"] != "pass"
        or row.get("cleanup_verified") is not True
        or len(children) != expected_children
        or (
            row["driver"] == "known_data_batch"
            and (row.get("measurements") or {}).get("requested_profile")
            != radio.plan().model_dump()
        )
    ):
        raise ValueError("The saved IF-02 case pass conflicts with its execution or cleanup")
    return {
        "procedure_id": record["id"],
        "procedure_plan_sha256": plan["sha256"],
        "matrix_case_id": row["id"],
        "group": row["group"],
        "direction": row["direction"],
        "repetition": row["repetition"],
        "procedure_status": record["status"],
        "status": row["status"],
        "assessment": row["assessment"],
        "reason": row.get("reason") or record.get("reason"),
        "cleanup_verified": row.get("cleanup_verified"),
        "planned_radio_children": expected_children,
        "linked_radio_run_ids": list(children),
        "hardware_validated": False,
    }
