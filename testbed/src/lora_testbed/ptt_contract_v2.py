"""Optional host-armed finite capture; no autonomous button/RF operation."""

import hashlib
import json
from functools import lru_cache
from typing import Literal

from . import audio_contract_v2, control_v2
from .artifact_contract_v2 import SHA256
from .models import StrictModel

PROFILE = "ptt_capture_v1"
C5_PROFILE = "ptt_capture_homar_c5_v2"
DEBOUNCE_US = 50000
ARGUMENTS = {"ptt.arm": audio_contract_v2.Capture}


class Availability(StrictModel):
    profile: Literal["ptt_capture_v1"]
    schema_sha256: SHA256
    commands: list[Literal["ptt.arm"]]


class C5Availability(Availability):
    profile: Literal["ptt_capture_homar_c5_v2"]


POLICY = {
    "gpio": 47,
    "internal_pullup": True,
    "active_level": 0,
    "debounce_us": DEBOUNCE_US,
    "release_after_arm_required": True,
    "action": "one_finite_capture",
    "max_samples": 24000,
    "deadline_us": 30000000,
}


MODELS = {PROFILE: Availability, C5_PROFILE: C5Availability}


def policy(profile=PROFILE):
    if not isinstance(profile, str) or profile not in MODELS:
        raise ValueError("Unknown configured PTT profile")
    return {**POLICY, "gpio": 39 if profile == C5_PROFILE else 47}


def schema(profile=PROFILE):
    availability = MODELS[profile]
    return {
        "scope": "host_armed_finite_capture",
        "profile": profile,
        "policy": policy(profile),
        "arguments": {key: value.model_json_schema() for key, value in ARGUMENTS.items()},
        "accepted": control_v2.AcceptedOperation.model_json_schema(),
        "capability": availability.model_json_schema(),
        "availability": availability.model_json_schema(),
    }


@lru_cache(maxsize=2)
def schema_digest(profile=PROFILE):
    return hashlib.sha256(
        json.dumps(schema(profile), sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def require_capability(identity, health):
    audio_contract_v2.require_capability(identity, health, "audio.capture")
    if identity is None or health is None:
        raise ValueError("PTT identity/current health is unavailable")
    def parse(value):
        if (
            not isinstance(value, dict)
            or not isinstance(value.get("profile"), str)
            or value["profile"] not in MODELS
        ):
            raise ValueError("Unknown configured PTT profile")
        return MODELS[value["profile"]].model_validate(value)

    limits = parse(identity.resource_limits.get("ptt_io"))
    current = parse(health.resource_limits.get("ptt_io"))
    if any(
        value.schema_sha256 != schema_digest(value.profile) or value.commands != ["ptt.arm"]
        for value in (limits, current)
    ) or limits != current:
        raise ValueError("Exact configured PTT capability is unavailable")
    audio = audio_contract_v2.validated_capability(identity.resource_limits["audio_io"])
    if (limits.profile == C5_PROFILE) != (audio.profile in audio_contract_v2.C5_PROFILES):
        raise ValueError("PTT and audio electrical profiles differ")
    return limits
