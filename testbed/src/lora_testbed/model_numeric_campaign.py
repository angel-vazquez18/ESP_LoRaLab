"""Adapt the numerical MODEL-01 C1 matrix to a generic campaign child."""

from collections import Counter
from typing import Literal

from .experiments_v2 import ContractModel

DURATION_BOUND_S = 60
PHASE = "MODEL-01 C1 independent numerical vectors"
KIND = "model_numeric"


class ModelNumericCase(ContractModel):
    kind: Literal["model_numeric"]


def matrix_request():
    from .integration_matrices import MatrixRequest

    return MatrixRequest(catalog_id="MODEL-01", groups=["C1"])


def preflight(procedures, radio):
    plan = procedures.matrix_preview(matrix_request(), radio)
    blockers = list(dict.fromkeys(reason for row in plan["cases"] for reason in row["blockers"]))
    return {
        "ready": 0 < plan["ready_case_count"] == plan["case_count"],
        "blockers": blockers,
        "catalog_id": "MODEL-01",
        "phase": "C1",
        "roles": [],
        "required_nodes": 0,
        "procedure_plan_sha256": plan["sha256"],
        "planned_vectors": plan["case_count"],
        "scope": PHASE,
        "mode": "numerical",
        "hardware_validated": False,
    }


def child_projection(record, expected_plan_sha256):
    """Summarize the saved numerical child. The procedure exporter owns its raw evidence."""
    from .integration_matrices import compile_matrix

    plan = compile_matrix(matrix_request())
    rows = record["cases"]
    if (
        record.get("catalog_id") != "MODEL-01"
        or record.get("mode") != "numerical"
        or record.get("physical_bindings") != {}
        or record.get("hardware_validated") is not False
        or record.get("full_plan") is not False
        or record.get("full_procedure_passed") is not False
        or record.get("sha256") != expected_plan_sha256
        or expected_plan_sha256 != plan["sha256"]
        or record.get("request") != plan["request"]
        or record.get("case_count") != plan["case_count"]
        or [row["id"] for row in rows] != [row["id"] for row in plan["cases"]]
        or any(
            row["driver"] != "model_reference" or row["group"] != "C1" or row["run_ids"]
            for row in rows
        )
    ):
        raise ValueError("The saved child is not the exact numerical MODEL-01 C1 matrix")

    outcomes = Counter(
        row["assessment"]
        for row in rows
        if row["status"] == "completed"
        and type(reported := (row.get("measurements") or {}).get("passed")) is bool
        and row["assessment"] == ("pass" if reported else "fail")
    )
    verified = outcomes["pass"]
    failed = outcomes["fail"]
    return {
        "procedure_id": record["id"],
        "procedure_plan_sha256": expected_plan_sha256,
        "catalog_id": record["catalog_id"],
        "phase": "C1",
        "scope": PHASE,
        "status": record["status"],
        "assessment": (
            "fail"
            if failed
            else "pass"
            if record["status"] == "completed"
            and record["assessment"] == "pass"
            and verified == len(rows)
            else "inconclusive"
        ),
        "planned_vectors": len(rows),
        "verified_vectors": verified,
        "failed_vectors": failed,
        "unresolved_vectors": len(rows) - verified - failed,
        "hardware_validated": False,
        "full_procedure_passed": False,
    }
