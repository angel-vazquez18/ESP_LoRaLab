"""Supplement for fixed laboratory replay and ACK rejection workloads."""

import hashlib
import json
from functools import lru_cache
from typing import Literal

from pydantic import Field

from .control_v2 import UUID
from .experiments_v2 import SHA256, ContractModel

PROFILE = "finite_lab_producers_v1"
ARM = "lab.arm"
FIRE = "lab.fire"
STATUS = "lab.status"
Effect = Literal["numbered_replay", "ack_bad_tag", "ack_wrong_reference"]


class Capability(ContractModel):
    profile: Literal["finite_lab_producers_v1"]
    schema_sha256: SHA256


class Arm(ContractModel):
    injection_id: UUID
    effect: Effect
    source_role: Literal["A", "B"]
    retention_ms: int = Field(ge=1, le=3_600_000)


class Fire(ContractModel):
    injection_id: UUID


class Query(ContractModel):
    pass


class RetainedFrame(ContractModel):
    message_id: Literal[1]
    fragment_index: Literal[0]
    frame_seq: int = Field(ge=1, le=2**32 - 1)
    frame_bytes: Literal[120]
    sha256: SHA256


class AckObservation(ContractModel):
    frame_seq: int = Field(ge=1, le=2**32 - 1)
    acked_frame_seq: int = Field(ge=1, le=2**32 - 1)
    outstanding_frame_seq: int = Field(ge=1, le=2**32 - 1)
    attempt_index: Literal[1]
    sha256: SHA256
    observed_us: int = Field(ge=0, le=2**53 - 1)
    ack_deadline_us: int | None = Field(ge=0, le=2**53 - 1)
    outcome: Literal["transmitted", "authentication_failed", "wrong_reference"]


class Status(ContractModel):
    session_id: str = Field(pattern=r"^[0-9a-f]{16}$")
    injection_id: UUID | None
    effect: Effect | None
    state: Literal["idle", "armed", "ready", "submitted", "complete"]
    fire_window_open: bool
    retained: RetainedFrame | None
    ack: AckObservation | None


class Fired(ContractModel):
    injection_id: UUID
    frame_seq: int = Field(ge=1, le=2**32 - 1)
    frame_bytes: Literal[120]
    sha256: SHA256
    status: Literal["submitted"]


ARGUMENTS = {ARM: Arm, FIRE: Fire, STATUS: Query}
RESULTS = {ARM: Status, FIRE: Fired, STATUS: Status}


def schema():
    return {
        "profile": PROFILE,
        "scope": "fixed_laboratory_fault_producers",
        "capability": Capability.model_json_schema(),
        "arguments": {name: model.model_json_schema() for name, model in ARGUMENTS.items()},
        "results": {name: model.model_json_schema() for name, model in RESULTS.items()},
    }


@lru_cache(maxsize=1)
def schema_digest():
    return hashlib.sha256(
        json.dumps(schema(), sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def require_capability(identity, health, name):
    if name not in ARGUMENTS:
        raise ValueError("Unknown fixed laboratory producer command")
    for caps in (identity, health):
        if caps is None or not caps.radio or not caps.fault_injection:
            raise ValueError("Fixed laboratory producer requires a ready lab radio")
        value = Capability.model_validate(caps.resource_limits.get("lab_producers"))
        if value.schema_sha256 != schema_digest():
            raise ValueError("Exact fixed laboratory producer schema is unavailable")
    return value
