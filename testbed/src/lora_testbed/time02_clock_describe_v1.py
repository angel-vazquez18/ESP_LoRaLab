"""A bounded enrollment marker and leased readback for the production clock."""

from functools import lru_cache
from typing import Literal

from .experiments_v2 import SHA256, ContractModel
from .time02_clock_bootstrap_v1 import ClockBootstrapCapability
from .time02_clock_load_v1 import ClockLoadCapability
from .time02_owned_clock_v1 import OwnedClockCapability

PROFILE = "esp32_clock_bundle_v1"
COMMAND = "clock.describe"


class ClockEnrollment(ContractModel):
    profile: Literal["esp32_clock_bundle_v1"]
    schema_sha256: SHA256


class ClockDescribeArgs(ContractModel):
    pass


class ClockDescription(ContractModel):
    clock: OwnedClockCapability
    bootstrap: ClockBootstrapCapability
    load: ClockLoadCapability | None


class ClockDescribeSurface(ContractModel):
    enrollment: ClockEnrollment
    describe_args: ClockDescribeArgs
    describe_result: ClockDescription


def schema():
    return ClockDescribeSurface.model_json_schema()


@lru_cache(maxsize=1)
def schema_digest():
    import hashlib
    import json

    return hashlib.sha256(
        json.dumps(schema(), sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def validate_description(raw):
    from . import time02_clock_bootstrap_v1, time02_clock_load_v1, time02_owned_clock_v1

    value = ClockDescription.model_validate(raw)
    if (
        value.clock.schema_sha256 != time02_owned_clock_v1.schema_digest()
        or value.bootstrap.schema_sha256 != time02_clock_bootstrap_v1.schema_digest()
        or (
            value.load is not None
            and value.load.schema_sha256 != time02_clock_load_v1.schema_digest()
        )
    ):
        raise ValueError("Clock descriptor supplement fingerprint differs")
    return value


def enrollment(caps):
    if caps is None or not caps.clock_sync:
        raise ValueError("Configured clock capability is unavailable")
    value = ClockEnrollment.model_validate(caps.resource_limits.get("time02_clock"))
    if value.schema_sha256 != schema_digest():
        raise ValueError("Clock descriptor marker fingerprint differs")
    return value
