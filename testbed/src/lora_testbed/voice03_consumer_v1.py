"""Owned independent receiver demand observations for the finite encoded-source study."""

import hashlib
import json
from functools import lru_cache
from typing import Annotated, Literal

from pydantic import Field, model_validator

from .control_v2 import UUID
from .experiments_v2 import SHA256, ContractModel
from .rf_events_v2 import SessionID
from .v2 import Counter

PROFILE = "voice03_consumer_v1"
DESCRIBE = "run.consumer.describe"
ARM = "run.consumer.arm"
PAGE = "run.consumer.page"
MAX_SLOTS = 20
MAX_PAGE_ROWS = 4
Session = SessionID


def advertised(capabilities):
    limits = getattr(capabilities, "resource_limits", {}).get("execution_limits")
    return isinstance(limits, dict) and limits.get("voice03_consumer") is True


class ConsumerDescribeArgs(ContractModel):
    pass


class ConsumerCapabilities(ContractModel):
    profile: Literal["voice03_consumer_v1"]
    schema_sha256: SHA256
    max_slots: Literal[20]
    slot_bytes: Literal[1200]
    max_page_rows: Literal[4]


class ConsumerDeadline(ContractModel):
    message_id: Annotated[int, Field(ge=1, le=20)]
    due_us: Counter
    latest_us: Counter


class ConsumerArmArgs(ContractModel):
    session_id: Session
    calibration_id: UUID
    window_start_us: Counter
    window_end_us: Counter
    deadlines: Annotated[list[ConsumerDeadline], Field(min_length=1, max_length=20)]

    @model_validator(mode="after")
    def ordered_window(self):
        previous = self.window_start_us - 1
        seen = set()
        for row in self.deadlines:
            if (
                row.message_id in seen
                or not self.window_start_us <= row.due_us <= row.latest_us < self.window_end_us
                or row.due_us <= previous
            ):
                raise ValueError("Receiver demand requires unique nonoverlapping window intervals")
            seen.add(row.message_id)
            previous = row.latest_us
        return self


class ConsumerArmResult(ContractModel):
    session_id: Session
    calibration_id: UUID
    state: Literal["active"]
    window_start_us: Counter
    window_end_us: Counter
    total_rows: Annotated[int, Field(ge=1, le=20)]


class ConsumerPageArgs(ContractModel):
    session_id: Session
    offset: Annotated[int, Field(ge=0, le=20)]
    limit: Annotated[int, Field(ge=1, le=4)]


class ConsumerObservation(ConsumerDeadline):
    observed_us: Counter | None
    ready_slots: Annotated[int, Field(ge=0, lt=2**20)] | None
    sha256: SHA256 | None
    result: Literal["consumed", "underflow", "missed_deadline", "invalid_payload", "unobserved"]

    @model_validator(mode="after")
    def observation_evidence(self):
        if self.result == "unobserved":
            if any(item is not None for item in (self.observed_us, self.ready_slots, self.sha256)):
                raise ValueError("An unobserved demand cannot claim read evidence")
        elif self.result == "missed_deadline":
            if (
                self.observed_us is None
                or self.observed_us <= self.latest_us
                or self.ready_slots is not None
            ):
                raise ValueError("A missed demand requires the actual late tick and no slot mask")
        else:
            if (
                self.observed_us is None
                or not self.due_us <= self.observed_us <= self.latest_us
                or self.ready_slots is None
                or (self.result == "consumed" and self.sha256 is None)
            ):
                raise ValueError("A receiver read requires its actual bounded observation")
        return self


class ConsumerPageResult(ContractModel):
    session_id: Session
    calibration_id: UUID
    state: Literal["active", "complete", "stopped", "invalid_input"]
    window_start_us: Counter
    window_end_us: Counter
    total_rows: Annotated[int, Field(ge=1, le=20)]
    offset: Annotated[int, Field(ge=0, le=20)]
    next_offset: Annotated[int, Field(ge=0, le=20)]
    rows: Annotated[list[ConsumerObservation], Field(max_length=4)]

    @model_validator(mode="after")
    def bounded_page(self):
        if (
            self.window_start_us >= self.window_end_us
            or self.offset + len(self.rows) != self.next_offset
            or self.next_offset > self.total_rows
            or len({row.message_id for row in self.rows}) != len(self.rows)
            or any(
                not self.window_start_us <= row.due_us <= row.latest_us < self.window_end_us
                for row in self.rows
            )
        ):
            raise ValueError("Receiver demand page has inconsistent original bounds")
        return self


class ConsumerSurface(ContractModel):
    capability: ConsumerCapabilities
    describe_args: ConsumerDescribeArgs
    arm_args: ConsumerArmArgs
    arm_result: ConsumerArmResult
    page_args: ConsumerPageArgs
    page_result: ConsumerPageResult


@lru_cache(maxsize=1)
def schema():
    return ConsumerSurface.model_json_schema()


@lru_cache(maxsize=1)
def schema_digest():
    return hashlib.sha256(
        json.dumps(schema(), sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


ARGUMENTS = {DESCRIBE: ConsumerDescribeArgs, ARM: ConsumerArmArgs, PAGE: ConsumerPageArgs}
RESULTS = {DESCRIBE: ConsumerCapabilities, ARM: ConsumerArmResult, PAGE: ConsumerPageResult}
