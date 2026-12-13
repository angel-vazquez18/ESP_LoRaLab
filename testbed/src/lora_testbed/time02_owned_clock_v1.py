"""Production fingerprint for the existing seven owned-clock wire commands."""

from functools import lru_cache
from typing import Annotated, Literal

from pydantic import Field

from .control_v2 import UUID
from .experiments_v2 import SHA256, ContractModel
from .time02_clock_bootstrap_v1 import ClockBootstrapEpoch
from .time02_live_adapter import _Page, _Report
from .time02_verified_archive import InstallActivation, _Mapping

CLOCK_PROFILE = "time02_owned_clock_v1"
CLOCK_COMMANDS = (
    "clock.arm", "clock.receipt", "clock.emit", "clock.page",
    "clock.install", "clock.lookup", "clock.stop",
)


class OwnedClockCapability(ContractModel):
    profile: Literal["time02_owned_clock_v1"]
    schema_sha256: SHA256
    commands: Annotated[
        tuple[
            Literal["clock.arm"], Literal["clock.receipt"], Literal["clock.emit"],
            Literal["clock.page"], Literal["clock.install"], Literal["clock.lookup"],
            Literal["clock.stop"],
        ],
        Field(strict=False),
    ]
    max_page_edges: Literal[8]
    activation_receipt_version: Literal[1]


class CaptureSelector(ContractModel):
    calibration_id: UUID


class BurstSelector(CaptureSelector):
    count: Literal[0, 32]
    interval_us: Literal[100_000]


class PageSelector(CaptureSelector):
    first_index: Annotated[int, Field(ge=0, le=2**32 - 1)]
    limit: Annotated[int, Field(ge=1, le=8)]


class InstallSelector(_Mapping, CaptureSelector):
    pass


class ActivatedInstallSelector(InstallSelector):
    activation_receipt_version: Literal[1]


class ClockMutationResult(CaptureSelector):
    report: _Report


class ClockActivationResult(ClockMutationResult):
    activation: InstallActivation


class ClockReceiptResult(ContractModel):
    report: _Report
    epoch: ClockBootstrapEpoch
    count: Literal[0, 32]
    interval_us: Literal[100_000]


class ClockPageResult(ContractModel):
    report: _Report
    epoch: ClockBootstrapEpoch
    page: _Page


class ClockLookupResult(ContractModel):
    report: _Report
    epoch: ClockBootstrapEpoch
    mapping: _Mapping


class OwnedClockSurface(ContractModel):
    capability: OwnedClockCapability
    arm_args: BurstSelector
    arm_result: ClockMutationResult
    receipt_args: CaptureSelector
    receipt_result: ClockReceiptResult
    emit_args: BurstSelector
    emit_result: ClockMutationResult
    page_args: PageSelector
    page_result: ClockPageResult
    install_args: InstallSelector | ActivatedInstallSelector
    install_result: ClockMutationResult | ClockActivationResult
    lookup_args: CaptureSelector
    lookup_result: ClockLookupResult
    stop_args: CaptureSelector
    stop_result: ClockMutationResult


def schema():
    return OwnedClockSurface.model_json_schema()


@lru_cache(maxsize=1)
def schema_digest():
    import hashlib
    import json
    return hashlib.sha256(
        json.dumps(schema(), sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
