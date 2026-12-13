"""Bind authored MEM-01 cases to the shared procedure runner and campaign scheduler."""

from functools import lru_cache
from typing import Literal
from uuid import UUID

from pydantic import ConfigDict, Field, model_validator

from .experiments_v2 import SHA256, ContractModel

KIND = "mem01_matrix"
PRESET_KIND = "mem01_matrix_preset"
CASE_ID = r"^MEM-01-[0-9]{3}-C[1-5]-[a-z0-9_]{1,48}$"
DURATION_BASIS = "mem01_configured_child_timeouts_plus_window_and_cleanup_reserve_v1"
CLEANUP_RESERVE_S = 15
RADIO_CONTROL_RESERVE_S = 65
STATUS_AND_OBSERVER_RESERVE_S = 25
LOCAL_AUDIO_TIMEOUT_S = 220
VOICE_OTHER_STAGE_TIMEOUT_S = 300

Role = Literal["A", "B"]
Group = Literal["C1", "C2", "C3", "C4", "C5"]


class MessageLimits(ContractModel):
    model_config = ConfigDict(frozen=True)
    A: int = Field(ge=1, le=65536)
    B: int = Field(ge=1, le=65536)


class Mem01Preset(ContractModel):
    model_config = ConfigDict(frozen=True)
    kind: Literal["mem01_matrix_preset"] = PRESET_KIND
    local_role: Role | None = None
    message_limits: MessageLimits | None = None

    @model_validator(mode="after")
    def scope(self):
        if (self.local_role is None) == (self.message_limits is None):
            raise ValueError("Select one local role or provide the full pair's advertised limits")
        return self


class Mem01Case(ContractModel):
    model_config = ConfigDict(frozen=True)
    kind: Literal["mem01_matrix"] = KIND
    authored_case_id: str = Field(pattern=CASE_ID)
    matrix_case_id: str = Field(pattern=CASE_ID)
    group: Group
    local_role: Role | None
    message_limits: MessageLimits | None
    matrix_plan_sha256: SHA256
    workload_sha256: SHA256

    @model_validator(mode="after")
    def scope(self):
        if self.local_role is not None and self.group not in ("C1", "C3"):
            raise ValueError("Only MEM-01 C1 and C3 include local work")
        if self.local_role is None and (self.group == "C1" or self.message_limits is None):
            raise ValueError("Paired MEM-01 cases require both original advertised limits")
        return self


def _limits(value):
    return (value.A, value.B) if value is not None else None


def _request(group=None, role=None):
    from .integration_matrices import MatrixRequest

    options = {}
    if group is not None:
        options["groups"] = [group]
    if role is not None:
        options["roles"] = [role]
    return MatrixRequest(catalog_id="MEM-01", **options)


# Keep the 96 authored selections and their parent matrices through one full preview.
@lru_cache(maxsize=128)
def _plan(group, role, limits, selected=None):
    from .integration_matrices import compile_matrix

    options = {"case_ids": [selected]} if selected is not None else {}
    if limits is not None:
        options.update(
            message_limit=min(limits), message_limits=dict(zip("AB", limits, strict=True))
        )
    return compile_matrix(_request(group, role), **options)


def _key(row):
    return row["group"], row["variant"], row["role"], row["repetition"]


def _workloads(request, row):
    from . import memory_matrix

    driver = row["driver"]
    if driver == "memory_link":
        return (memory_matrix.link_request(request, row),)
    if driver == "memory_audio_pair":
        return (memory_matrix.paired_audio_request(row),)
    if driver == "resource_refusal":
        from .content_series import resource_control_request
        from .integration_execution import IntegrationExecution

        control = resource_control_request(row)
        return IntegrationExecution.resource_refusal_request(row, control), control
    if driver == "memory_recovery":
        from .content_series import resource_control_request

        return memory_matrix.recovery_request(row), resource_control_request(row)
    return ()


def _workload_digest(request, row):
    from .campaign_plans import digest

    # Execution creates a fresh observation identity for C5's bounded failure control.
    return digest(
        {
            "case": row,
            "requests": [
                value.model_dump(exclude={"injection": {"injection_id"}})
                for value in _workloads(request, row)
            ],
        }
    )


def expand_preset(preset):
    """Expand one bounded public template to the exact authored ordinals."""
    preset = Mem01Preset.model_validate(preset)
    limits = _limits(preset.message_limits)
    canonical = _plan(None, None, limits)
    if not canonical["full_plan"]:
        raise ValueError("The authored MEM-01 matrix is unavailable")
    for authored in canonical["cases"]:
        role = authored["role"] if authored["role"] in ("A", "B") else None
        if preset.local_role is not None and role != preset.local_role:
            continue
        group = authored["group"]
        [row] = [row for row in _plan(group, role, limits)["cases"] if _key(row) == _key(authored)]
        plan = _plan(group, role, limits, row["id"])
        case = Mem01Case(
            authored_case_id=authored["id"],
            matrix_case_id=row["id"],
            group=group,
            local_role=role,
            message_limits=preset.message_limits,
            matrix_plan_sha256=plan["sha256"],
            workload_sha256=_workload_digest(_request(group, role), row),
        )
        yield f"{authored['id']} {authored['role']} repetition {authored['repetition']}", case


def _selection(value):
    case = Mem01Case.model_validate(value)
    limits = _limits(case.message_limits)
    request = _request(case.group, case.local_role)
    plan = _plan(case.group, case.local_role, limits, case.matrix_case_id)
    [row] = plan["cases"]
    authored = next(
        (row for row in _plan(None, None, limits)["cases"] if row["id"] == case.authored_case_id),
        None,
    )
    roles = [case.local_role] if case.local_role else ["A", "B"]
    if (
        not authored
        or _key(authored) != _key(row)
        or row["role"] != (case.local_role or row.get("direction"))
        or (row["driver"] in ("memory_idle", "memory_audio_local")) != bool(case.local_role)
        or plan["sha256"] != case.matrix_plan_sha256
        or _workload_digest(request, row) != case.workload_sha256
    ):
        raise ValueError("The selected MEM-01 workload or its authored case has changed")
    return request, plan, row, roles


def matrix_request(case):
    return _selection(case)[0]


def _observation(row):
    basis = {
        "memory_idle": "idle_observer_deadline",
        "memory_link": "after_confirmed_workload_cleanup",
        "memory_audio_local": "after_confirmed_workload_cleanup",
        "memory_audio_pair": "after_confirmed_workload_cleanup",
        "resource_refusal": "bound_idle_readbacks",
        "memory_recovery": "after_confirmed_cleanup_before_recovery_control",
    }[row["driver"]]
    return {
        "observation_ms": row["observation_ms"] if basis != "bound_idle_readbacks" else None,
        "observation_basis": basis,
        "message_bytes": row.get("message_bytes"),
        "sample_count": row.get("sample_count"),
    }


def budget(case):
    """Reserve the configured work windows while leaving each authored case atomic."""
    from .artifact_transfers import TRANSFER_TIMEOUT

    request, _, row, roles = _selection(case)
    work = STATUS_AND_OBSERVER_RESERVE_S
    observation = _observation(row)
    observation_ms = observation["observation_ms"]
    driver = row["driver"]
    workloads = _workloads(request, row)
    if driver == "memory_audio_local":
        work += LOCAL_AUDIO_TIMEOUT_S * (2 if row["variant"] == "decode" else 1)
        if row["variant"] != "capture":
            work += TRANSFER_TIMEOUT
    elif driver == "memory_audio_pair":
        work += (workloads[0].timeout_ms + 999) // 1000 + VOICE_OTHER_STAGE_TIMEOUT_S
    else:
        work += sum((item.timeout_ms + 999) // 1000 + RADIO_CONTROL_RESERVE_S for item in workloads)
    if observation_ms is not None:
        work += (observation_ms + 999) // 1000
    return {
        "roles": roles,
        "direction": row.get("direction"),
        "repetition": row["repetition"],
        **observation,
        "duration_bound_s": work + CLEANUP_RESERVE_S,
        "work_cutoff_s": work,
        "cleanup_reserve_s": CLEANUP_RESERVE_S,
        "duration_basis": DURATION_BASIS,
    }


def preflight(procedures, radio, voice, case):
    request, plan, row, roles = _selection(case)
    result = {
        "ready": False,
        "blockers": [],
        "catalog_id": "MEM-01",
        "group": row["group"],
        "direction": row.get("direction"),
        "repetition": row["repetition"],
        "roles": roles,
        "required_nodes": len(roles),
        "authored_case_id": case["authored_case_id"],
        "matrix_case_id": row["id"],
        "procedure_plan_sha256": plan["sha256"],
        "hardware_validated": False,
        **_observation(row),
    }
    if len(roles) == 2 and procedures.matrices.message_limits(radio) != case["message_limits"]:
        result["blockers"] = [
            "The original A/B advertised message limits are unavailable or have changed"
        ]
        return result
    preview = procedures.matrix_preview(request, radio, voice, case_ids=[row["id"]])
    if (
        preview["sha256"] != plan["sha256"]
        or preview["case_count"] != 1
        or [entry["id"] for entry in preview["cases"]] != [row["id"]]
    ):
        raise ValueError("Campaign preflight returned a different MEM-01 workload")
    [selected] = preview["cases"]
    return {
        **result,
        "ready": selected["ready"] is True and not selected["blockers"],
        "blockers": selected["blockers"],
    }


def child_projection(record, case, campaign_bindings, evidence=()):
    """Link bounded partial/terminal observations without changing the child assessment."""
    _, plan, planned, roles = _selection(case)
    expected = {role: campaign_bindings[role] for role in roles if role in campaign_bindings}
    rows = record.get("cases") or []
    if (
        record.get("catalog_id") != "MEM-01"
        or record.get("mode") != "hardware"
        or record.get("procedure_revision") != plan["procedure_revision"]
        or record.get("request") != plan["request"]
        or record.get("sha256") != plan["sha256"]
        or record.get("case_count") != 1
        or record.get("full_plan") is not False
        or record.get("full_procedure_passed") is not False
        or record.get("hardware_validated") is not False
        or set(expected) != set(roles)
        or record.get("physical_bindings") != expected
        or len(rows) != 1
        or any(rows[0].get(key) != value for key, value in planned.items())
    ):
        raise ValueError("The saved MEM-01 child does not match the authored case or node bindings")
    [row] = rows
    radio_ids = row["run_ids"]
    if (
        not isinstance(radio_ids, list)
        or len(radio_ids) > 2
        or any(not isinstance(value, str) or str(UUID(value)) != value for value in radio_ids)
        or len(set(radio_ids)) != len(radio_ids)
    ):
        raise ValueError("Invalid MEM-01 radio evidence links")
    measurements = dict(row.get("measurements") or {})
    for entry in evidence:
        if entry["run_id"] != record["id"] or entry["case_id"] != row["id"]:
            raise ValueError("The saved MEM-01 ledger belongs to a different case")
        detail = entry["document"]
        if (role := detail.get("role")) in roles and (memory := detail.get("memory")):
            measurements.setdefault(role, memory)
    observations = {}
    for role in roles:
        measured = measurements.get(role) or {}
        if identifier := measured.get("evidence_id"):
            if not isinstance(identifier, str) or str(UUID(identifier)) != identifier:
                raise ValueError("Invalid MEM-01 observer evidence identity")
            observations[role] = {
                "id": identifier,
                "sha256": measured["evidence_sha256"],
                "export": f"/api/workload-assessments/{identifier}/export",
            }
    audio_id = row.get("audio_operation_id")
    voice_id = row.get("voice_run_id")
    for identifier in (audio_id, voice_id):
        if identifier is not None and (
            not isinstance(identifier, str) or str(UUID(identifier)) != identifier
        ):
            raise ValueError("Invalid MEM-01 audio or voice evidence identity")
    expected_radios = {"C1": 0, "C2": 1, "C3": 0, "C4": 2, "C5": 2}[row["group"]]
    if row["assessment"] == "pass" and (
        row["status"] != "completed"
        or record["status"] != "completed"
        or record["assessment"] != "pass"
        or row.get("cleanup_verified") is not True
        or len(radio_ids) != expected_radios
        or (row["group"] != "C4" and set(observations) != set(roles))
        or (row["driver"] == "memory_audio_local" and not audio_id)
        or (row["driver"] == "memory_audio_pair" and not voice_id)
    ):
        raise ValueError("The saved MEM-01 case pass conflicts with its execution or evidence")
    return {
        "procedure_id": record["id"],
        "procedure_plan_sha256": plan["sha256"],
        "authored_case_id": case["authored_case_id"],
        "matrix_case_id": row["id"],
        "group": row["group"],
        "variant": row["variant"],
        "direction": row.get("direction"),
        "roles": roles,
        "repetition": row["repetition"],
        **_observation(row),
        "procedure_status": record["status"],
        "status": row["status"],
        "assessment": row["assessment"],
        "reason": row.get("reason") or record.get("reason"),
        "cleanup_verified": row.get("cleanup_verified"),
        "observer_evidence": observations,
        "radio_run_ids": radio_ids,
        "voice_run_id": voice_id,
        "audio_operation_id": audio_id,
        "hardware_validated": False,
    }
