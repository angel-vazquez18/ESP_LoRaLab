"""Plan IF-01 campaign cases for one already-owned role and serial transport."""

import hashlib
import json
from typing import Literal

from pydantic import ConfigDict, Field

from .experiments_v2 import SHA256, ContractModel

KIND = "if01_matrix"
PRESET_KIND = "if01_matrix_preset"
WORK_CUTOFF_S = 60  # Existing IntegrationExecution.matrix_serial_case deadline.
CLEANUP_RESERVE_S = 15
DURATION_BASIS = "existing_if01_owned_case_timeout_with_campaign_idle_cleanup_reserve_v1"
CASE_ID = r"^IF-01-[0-9]{3}-C[1-6]-[a-z0-9_]{1,48}$"
ATTENDED = {
    "stale_boot": (
        "attended_boot_transition",
        "Needs attended prior/current boot enrollment on the same device and transport.",
    ),
    "health_silence": (
        "attended_reconnect",
        "The existing procedure reconnects the physical port, changing the fixed campaign binding.",
    ),
}


class If01Preset(ContractModel):
    model_config = ConfigDict(frozen=True)
    kind: Literal["if01_matrix_preset"] = PRESET_KIND
    role: Literal["A", "B"]
    transport: Literal["native_usb", "uart"] = "native_usb"


class If01Case(ContractModel):
    model_config = ConfigDict(frozen=True)
    kind: Literal["if01_matrix"] = KIND
    authored_case_id: str = Field(pattern=CASE_ID)
    matrix_case_id: str = Field(pattern=CASE_ID)
    role: Literal["A", "B"]
    transport: Literal["native_usb", "uart"]
    matrix_plan_sha256: SHA256
    workload_sha256: SHA256


def _request(preset=None):
    from .integration_matrices import MatrixRequest

    if preset is None:
        return MatrixRequest(catalog_id="IF-01", transports=["native_usb", "uart"])
    return MatrixRequest(catalog_id="IF-01", roles=[preset.role], transports=[preset.transport])


def _key(row):
    return tuple(
        row[name] for name in ("role", "transport", "group", "variant", "repetition", "cycles")
    )


def _scope(row):
    if row["variant"] in ATTENDED:
        kind, reason = ATTENDED[row["variant"]]
        return kind, [reason]
    if row["group"] == "C4":
        return "isolated_host_compatibility_fixture", []
    if row["variant"] == "split_every_boundary":
        return "owned_serial_with_isolated_boundary_fixture", []
    return "owned_serial_case", []


def _workload(preset, row, authored):
    scope, _ = _scope(row)
    return hashlib.sha256(
        json.dumps(
            {
                "section": preset.model_dump(),
                "authored_case_id": authored["id"],
                "case": row,
                "evidence_scope": scope,
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()


def inventory(preset):
    """Keep every authored case and distinguish fixed-connection and attended work."""
    from .integration_matrices import compile_matrix

    preset = If01Preset.model_validate(preset)
    request = _request(preset)
    canonical = compile_matrix(_request())
    if not canonical["full_plan"]:
        raise ValueError("The complete authored IF-01 matrix is unavailable")
    scoped = compile_matrix(request)
    by_key = {
        _key(row): row
        for row in canonical["cases"]
        if (row["role"], row["transport"]) == (preset.role, preset.transport)
    }
    if [*by_key] != [_key(row) for row in scoped["cases"]]:
        raise ValueError("The IF-01 section differs from the authored plan")

    rows = []
    for row in scoped["cases"]:
        authored = by_key[_key(row)]
        selected = compile_matrix(request, case_ids=[row["id"]])
        case = If01Case(
            authored_case_id=authored["id"],
            matrix_case_id=row["id"],
            role=preset.role,
            transport=preset.transport,
            matrix_plan_sha256=selected["sha256"],
            workload_sha256=_workload(preset, row, authored),
        )
        scope, blockers = _scope(row)
        label = f"{authored['id']} {preset.role} {preset.transport} repetition {row['repetition']}"
        rows.append(
            {
                "label": label,
                "case": case,
                "group": row["group"],
                "variant": row["variant"],
                "cycles": row["cycles"],
                "repetition": row["repetition"],
                "evidence_scope": scope,
                "schedulable": not blockers,
                "blockers": blockers,
            }
        )
    return rows


def expand_preset(preset):
    """Expand only fixed-connection cases. Use inventory to display attended cases."""
    for row in inventory(preset):
        if row["schedulable"]:
            yield row["label"], row["case"]


def _selection(value):
    from .integration_matrices import compile_matrix

    case = If01Case.model_validate(value)
    preset = If01Preset(role=case.role, transport=case.transport)
    request = _request(preset)
    plan = compile_matrix(request, case_ids=[case.matrix_case_id])
    [planned] = plan["cases"]
    canonical = compile_matrix(_request(), case_ids=[case.authored_case_id])
    [authored] = canonical["cases"]
    if (
        _key(planned) != _key(authored)
        or plan["sha256"] != case.matrix_plan_sha256
        or _workload(preset, planned, authored) != case.workload_sha256
    ):
        raise ValueError("The IF-01 section, authored case or workload has changed")
    return request, plan, planned


def matrix_request(case):
    return _selection(case)[0]


def budget(case):
    """Budget the existing case deadline and reserve the managed idle cleanup."""
    request, _, row = _selection(case)
    scope, blockers = _scope(row)
    return {
        "roles": request.roles,
        "transport": row["transport"],
        "direction": None,
        "repetition": row["repetition"],
        "evidence_scope": scope,
        "duration_bound_s": WORK_CUTOFF_S + CLEANUP_RESERVE_S if not blockers else None,
        "work_cutoff_s": WORK_CUTOFF_S if not blockers else None,
        "cleanup_reserve_s": CLEANUP_RESERVE_S if not blockers else None,
        "duration_basis": DURATION_BASIS if not blockers else None,
        "requires_attended_port_release": True,
        "schedulable": not blockers,
        "blockers": blockers,
    }


def preflight(procedures, radio, case):
    """Delegate actual readiness to the selected serial matrix and never open a port."""
    case = If01Case.model_validate(case)
    request, plan, row = _selection(case)
    scope, blockers = _scope(row)
    result = {
        "ready": False,
        "blockers": blockers,
        "catalog_id": "IF-01",
        "group": row["group"],
        "variant": row["variant"],
        "roles": request.roles,
        "required_nodes": 1,
        "transport": row["transport"],
        "direction": None,
        "repetition": row["repetition"],
        "cycles": row["cycles"],
        "authored_case_id": case.authored_case_id,
        "matrix_case_id": row["id"],
        "procedure_plan_sha256": plan["sha256"],
        "evidence_scope": scope,
        "requires_attended_port_release": True,
        "schedulable": not blockers,
        "hardware_validated": False,
    }
    if blockers:
        return result
    preview = procedures.matrix_preview(request, radio, case_ids=[row["id"]])
    if (
        preview["sha256"] != plan["sha256"]
        or preview["catalog_id"] != "IF-01"
        or preview["case_count"] != 1
        or [entry["id"] for entry in preview["cases"]] != [row["id"]]
    ):
        raise ValueError("Campaign preflight returned a different IF-01 matrix case")
    [actual] = preview["cases"]
    if any(actual.get(key) != value for key, value in row.items()):
        raise ValueError("Campaign preflight altered the authored IF-01 serial case")
    return {
        **result,
        "ready": actual["ready"] is True
        and preview["ready_case_count"] == 1
        and not actual["blockers"],
        "blockers": actual["blockers"],
    }


def child_projection(record, case, campaign_bindings, evidence=()):
    """Retain the exact selected case's assessment and distinguish unobserved cleanup."""
    case = If01Case.model_validate(case)
    request, plan, selected = _selection(case)
    scope, blockers = _scope(selected)
    if blockers:
        raise ValueError("Attended IF-01 lifecycle cases cannot be owned campaign children")
    role, transport = selected["role"], selected["transport"]
    expected = {role: campaign_bindings[role]} if role in campaign_bindings else {}
    rows = record.get("cases") or []
    if (
        record.get("catalog_id") != "IF-01"
        or record.get("mode") != "hardware"
        or record.get("procedure_revision") != plan["procedure_revision"]
        or record.get("request") != plan["request"]
        or record.get("roles") != request.roles
        or record.get("sha256") != plan["sha256"]
        or record.get("case_count") != 1
        or record.get("full_plan") is not False
        or record.get("full_procedure_passed") is not False
        or record.get("hardware_validated") is not False
        or set(expected) != {role}
        or record.get("physical_bindings") != expected
        or record.get("connection_transports") != {role: transport}
        or record.get("serial_recovered_bindings")
        or len(rows) != 1
        or any(rows[0].get(key) != value for key, value in selected.items())
    ):
        raise ValueError("The saved IF-01 child does not match its exact case and serial binding")

    [row] = rows
    ledger_count = 0
    fixtures = []
    periodic_health = []
    for entry in evidence:
        if entry["run_id"] != record["id"] or entry["case_id"] != row["id"]:
            raise ValueError("Saved IF-01 evidence belongs to a different case")
        ledger_count += 1
        document = entry["document"]
        if "periodic_health" in document:
            periodic_health.append(document["periodic_health"])
        if (
            scope == "isolated_host_compatibility_fixture"
            and document.get("direction") == "host_fixture"
        ):
            fixtures.append(document)

    health = (row.get("measurements") or {}).get("serial_health", {})
    if row["assessment"] == "pass" and (
        row["status"] != "completed"
        or record["status"] != "completed"
        or record["assessment"] != "pass"
        or row.get("cleanup_verified") is not True
        or row["run_ids"] != []
        or not ledger_count
        or {"code": row["variant"], "outcome": "pass"} not in row["assertions"]
        or (
            row["group"] == "C1"
            and (
                health.get("complete") is not True
                or len(periodic_health) != 1
                or {key: value for key, value in periodic_health[0].items() if key != "rows"}
                != health
            )
        )
        or (
            scope == "isolated_host_compatibility_fixture"
            and (
                len(fixtures) != 1
                or fixtures[0].get("port_closed") is not True
                or fixtures[0].get("outcome") != "pass"
            )
        )
    ):
        raise ValueError("The saved IF-01 case pass conflicts with its execution or evidence")
    return {
        "procedure_id": record["id"],
        "procedure_plan_sha256": plan["sha256"],
        "authored_case_id": case.authored_case_id,
        "matrix_case_id": row["id"],
        "group": row["group"],
        "variant": row["variant"],
        "role": role,
        "transport": transport,
        "repetition": row["repetition"],
        "cycles": row["cycles"],
        "evidence_scope": scope,
        "procedure_status": record["status"],
        "procedure_assessment": record["assessment"],
        "status": row["status"],
        "assessment": row["assessment"],
        "reason": row.get("reason") or record.get("reason"),
        "cleanup_verified": row.get("cleanup_verified"),
        "requires_attended_port_release": True,
        "ledger_entries": ledger_count,
        "hardware_validated": False,
    }
