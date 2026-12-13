"""Profile and command surface for a same-owner representative PSA workload."""

from typing import Annotated, Literal

from pydantic import Field

from .control_v2 import UUID
from .experiments_v2 import SHA256, ContractModel
from .v2 import Counter

PROFILE = "clock_psa_processing_v1"
COMMANDS = ("clock.load.start", "clock.load.page", "clock.load.stop")
PERIOD_US = 100_000
MAX_LATE_US = 25_000
PAYLOAD_BYTES = 160
CALLS_PER_BATCH = 16
PAGE_LIMIT = 8
MAX_BATCHES = 1251


class ClockLoadCapability(ContractModel):
    profile: Literal["clock_psa_processing_v1"]
    schema_sha256: SHA256
    commands: Annotated[
        tuple[Literal["clock.load.start"], Literal["clock.load.page"], Literal["clock.load.stop"]],
        Field(strict=False),
    ]
    period_us: Literal[100_000]
    maximum_lateness_us: Literal[25_000]
    payload_bytes: Literal[160]
    calls_per_batch: Literal[16]
    max_page_batches: Literal[8]


class ClockLoadProfile(ContractModel):
    profile: Literal["clock_psa_processing_v1"]
    kind: Literal["processing"]
    roles: Annotated[tuple[Literal["A"], Literal["B"]], Field(strict=False)]
    period_us: Literal[100_000]
    maximum_lateness_us: Literal[25_000]
    payload_bytes: Literal[160]
    calls_per_batch: Literal[16]


class ClockLoadSelector(ContractModel):
    calibration_id: UUID
    profile_sha256: SHA256


class ClockLoadPageSelector(ClockLoadSelector):
    first_index: Annotated[int, Field(ge=0, le=MAX_BATCHES)]
    limit: Annotated[int, Field(ge=1, le=PAGE_LIMIT)]


class ClockLoadReport(ContractModel):
    state: Literal["running", "stopped", "failed"]
    deadline_local_us: Counter
    started_local_us: Counter
    terminal_local_us: Counter | None
    recorded: Annotated[int, Field(ge=0, le=MAX_BATCHES)]
    checked_calls: Annotated[int, Field(ge=0, le=MAX_BATCHES * CALLS_PER_BATCH)]
    cleanup_pending: bool


class ClockLoadBatch(ContractModel):
    index: Annotated[int, Field(ge=0, lt=MAX_BATCHES)]
    scheduled_local_us: Counter
    started_local_us: Counter
    finished_local_us: Counter
    checked_calls: Literal[16]


class ClockLoadResult(ClockLoadSelector):
    report: ClockLoadReport


class ClockLoadPage(ClockLoadResult):
    first_index: Annotated[int, Field(ge=0, le=MAX_BATCHES)]
    next_index: Annotated[int, Field(ge=0, le=MAX_BATCHES)]
    batches: list[ClockLoadBatch] = Field(max_length=PAGE_LIMIT)


class ClockLoadSurface(ContractModel):
    capability: ClockLoadCapability
    review_profile: ClockLoadProfile
    start_args: ClockLoadSelector
    start_result: ClockLoadResult
    page_args: ClockLoadPageSelector
    page_result: ClockLoadPage
    stop_args: ClockLoadSelector
    stop_result: ClockLoadResult


def schema():
    return ClockLoadSurface.model_json_schema()


def schema_digest():
    import hashlib
    import json
    return hashlib.sha256(
        json.dumps(schema(), sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def review_profile():
    return ClockLoadProfile(
        profile=PROFILE, kind="processing", roles=["A", "B"], period_us=PERIOD_US,
        maximum_lateness_us=MAX_LATE_US, payload_bytes=PAYLOAD_BYTES,
        calls_per_batch=CALLS_PER_BATCH,
    ).model_dump(mode="json")


def profile_digest():
    import hashlib
    import json
    return hashlib.sha256(
        json.dumps(review_profile(), sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


ARGUMENTS = {
    "clock.load.start": ClockLoadSelector, "clock.load.page": ClockLoadPageSelector,
    "clock.load.stop": ClockLoadSelector,
}
RESULTS = {
    "clock.load.start": ClockLoadResult, "clock.load.page": ClockLoadPage,
    "clock.load.stop": ClockLoadResult,
}
