"""Additive setup for the production owned clock on an already claimed v2 node."""

from functools import lru_cache
from typing import Annotated, Literal

from pydantic import Field

from .clock_analysis import ClockIdentity
from .control_v2 import UUID
from .experiments_v2 import SHA256, ContractModel
from .v2 import Counter

BOOTSTRAP_PROFILE = "time02_clock_bootstrap_v1"
BOOTSTRAP_COMMANDS = ("clock.prepare", "clock.peer")
MAX_CAPTURE_US = 125_000_000
PEER_TTL_US = 500_000


class ClockBootstrapCapability(ContractModel):
    profile: Literal["time02_clock_bootstrap_v1"]
    schema_sha256: SHA256
    commands: Annotated[
        tuple[Literal["clock.prepare"], Literal["clock.peer"]], Field(strict=False)
    ]
    capture_method: Literal["isr_timestamp"]
    input_gpio: Annotated[int, Field(ge=0, le=48)]
    source_gpio: Annotated[int, Field(ge=0, le=48)]
    pulse_interval_tolerance_us: Annotated[int, Field(ge=1, lt=50_000)]
    preset_sha256: SHA256
    max_capture_us: Literal[125_000_000]
    peer_ttl_us: Literal[500_000]


class ClockBootstrapEpoch(ContractModel):
    run_id: UUID
    session_id: Annotated[str, Field(pattern=r"^[0-9a-f]{16}$")]
    calibration_id: UUID
    role: Literal["A", "B"]
    configuration_sha256: SHA256
    config_revision: Annotated[int, Field(ge=1, le=2**32 - 1)]
    deadline_local_us: Counter
    a: ClockIdentity
    b: ClockIdentity


class ClockPrepareArgs(ContractModel):
    epoch: ClockBootstrapEpoch


class ClockPrepareResult(ContractModel):
    epoch: ClockBootstrapEpoch
    capture_method: Literal["isr_timestamp"]


class ClockArmedEmptyReport(ContractModel):
    state: Literal["armed"]
    cleanup_pending: Literal[False]
    input_bound: Literal[True]
    source_bound: Literal[False]
    capture_state: Literal["active"]
    recorded: Literal[0]
    unread: Literal[0]
    rejected_edge: None


class ClockPeerReceipt(ContractModel):
    epoch: ClockBootstrapEpoch
    count: Literal[0, 32]
    interval_us: Literal[100_000]
    report: ClockArmedEmptyReport


class ClockPeerArgs(ContractModel):
    peer_client_id: UUID
    receipt: ClockPeerReceipt


class ClockPeerResult(ContractModel):
    calibration_id: UUID
    peer_capture_id: UUID
    expires_local_us: Counter


class ClockBootstrapSurface(ContractModel):
    capability: ClockBootstrapCapability
    prepare_args: ClockPrepareArgs
    prepare_result: ClockPrepareResult
    peer_args: ClockPeerArgs
    peer_result: ClockPeerResult


def schema():
    return ClockBootstrapSurface.model_json_schema()


@lru_cache(maxsize=1)
def schema_digest():
    import hashlib
    import json
    return hashlib.sha256(
        json.dumps(schema(), sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


ARGUMENTS = {"clock.prepare": ClockPrepareArgs, "clock.peer": ClockPeerArgs}
RESULTS = {"clock.prepare": ClockPrepareResult, "clock.peer": ClockPeerResult}


def require_capability(identity, health, description=None):
    observed = None
    for caps in (identity, health):
        if caps is None or not caps.radio or not caps.security_gcm:
            raise ValueError("Clock bootstrap requires compatible protected RF hardware")
        raw = (
            description.bootstrap.model_dump(mode="json") if description is not None
            else caps.resource_limits.get("time02_clock_bootstrap")
        )
        value = ClockBootstrapCapability.model_validate(raw)
        if value.schema_sha256 != schema_digest():
            raise ValueError("Exact production clock bootstrap schema is unavailable")
        if observed is not None and value != observed:
            raise ValueError("Clock bootstrap capability differs from enrollment")
        observed = value
    return observed
