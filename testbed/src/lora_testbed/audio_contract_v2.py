"""Finite local PCM I/O supplement; independent of RF and control schemas."""

import hashlib
import json
from functools import lru_cache
from typing import Literal

from pydantic import ConfigDict, Field, model_validator

from . import control_v2
from .artifact_contract_v2 import SHA256, ArtifactReference
from .experiments_v2 import ContractModel
from .models import StrictModel

PROFILE = "audio_io_v1"
C5_PROFILE = "audio_io_homar_c5_v4"
# Already-installed C5 images: v3 reports 1/2 output; v2 reports 1/8 output, no-gain input.
C5_V3_PROFILE = "audio_io_homar_c5_v3"
C5_V2_PROFILE = "audio_io_homar_c5_v2"
C5_PROFILES = (C5_PROFILE, C5_V3_PROFILE, C5_V2_PROFILE)
C5_INPUT_CONVERSION = "signed_high_16_bits_gain_4_saturating"
MAX_SAMPLES = 24000
SAMPLE_RATE = 8000


class Play(ArtifactReference):
    pass


class Capture(ArtifactReference):
    sample_count: int = Field(ge=1, le=MAX_SAMPLES)


ARGUMENTS = {"audio.play": Play, "audio.capture": Capture}


class Capabilities(StrictModel):
    profile: Literal["audio_io_v1"]
    schema_sha256: SHA256
    commands: list[Literal["audio.play", "audio.capture"]] = Field(min_length=1, max_length=2)
    format: Literal["pcm_s16le_8000_mono"]
    sample_rate_hz: Literal[8000]
    max_samples: Literal[24000]
    output_gain_numerator: Literal[1]
    output_gain_denominator: Literal[8]
    hardware_gain_db: Literal[6]
    output_gpio: list[int] = Field(min_length=3, max_length=3)
    input_gpio: list[int] = Field(min_length=3, max_length=3)
    input_slot: Literal["left_24_msb_in_32"]
    input_conversion: Literal["signed_high_16_bits_no_gain"]
    warmup_samples: Literal[4800]
    underflow_detection: Literal["dma_callback_lateness"]


class C5V2Capabilities(Capabilities, ContractModel):
    # The schema title is part of the installed v2 fingerprint.
    model_config = ConfigDict(title="C5Capabilities")

    profile: Literal["audio_io_homar_c5_v2"]
    format: Literal["pcm_s16le_8000_mono"] = "pcm_s16le_8000_mono"
    sample_rate_hz: Literal[8000] = 8000
    max_samples: Literal[24000] = 24000
    output_gain_numerator: Literal[1] = 1
    output_gain_denominator: Literal[8] = 8
    hardware_gain_db: Literal[12] = 12
    output_gpio: list[int] = Field(
        default=[40, 41, 47], min_length=3, max_length=3,
        json_schema_extra={"const": [40, 41, 47]},
    )
    input_gpio: list[int] = Field(
        default=[4, 6, 38], min_length=3, max_length=3,
        json_schema_extra={"const": [4, 6, 38]},
    )
    input_slot: Literal["left_24_msb_in_32"] = "left_24_msb_in_32"
    input_conversion: Literal["signed_high_16_bits_no_gain"] = "signed_high_16_bits_no_gain"
    warmup_samples: Literal[4800] = 4800
    underflow_detection: Literal["dma_callback_lateness"] = "dma_callback_lateness"
    output_enable_gpio: Literal[48] = 48
    output_enable_active_level: Literal[1] = 1

    @model_validator(mode="after")
    def electrical_map(self):
        if self.input_gpio != [4, 6, 38] or self.output_gpio != [40, 41, 47]:
            raise ValueError("Audio pins differ from the Homar C5 electrical profile")
        return self


class C5V3Capabilities(C5V2Capabilities):
    """Gain-staged C5: 1/2 output at the 12 dB amplifier and +12 dB saturating capture."""

    model_config = ConfigDict(title="C5V3Capabilities")

    profile: Literal["audio_io_homar_c5_v3"]
    output_gain_denominator: Literal[2] = 2
    input_conversion: Literal["signed_high_16_bits_gain_4_saturating"] = C5_INPUT_CONVERSION


class C5Capabilities(C5V3Capabilities):
    """Full-scale C5 output at the 12 dB amplifier and +12 dB saturating capture."""

    model_config = ConfigDict(title="C5V4Capabilities")

    profile: Literal["audio_io_homar_c5_v4"]
    output_gain_denominator: Literal[1] = 1


CAPABILITY_MODELS = {
    PROFILE: Capabilities,
    C5_PROFILE: C5Capabilities,
    C5_V3_PROFILE: C5V3Capabilities,
    C5_V2_PROFILE: C5V2Capabilities,
}


def controller_window(result):
    """Return controller boundaries when the three reported counters agree."""
    start, end = result.get("started_us"), result.get("finished_us")
    duration = result.get("duration_us")
    if (
        result.get("timing_scope") == "node_audio_operation_v1"
        and type(start) is type(end) is type(duration) is int
        and 0 <= start <= end
        and end - start == duration
    ):
        return start, end
    return None


def schema(profile=PROFILE):
    return {
        "scope": "finite_local_audio",
        "profile": profile,
        "arguments": {k: v.model_json_schema() for k, v in ARGUMENTS.items()},
        "accepted": control_v2.AcceptedOperation.model_json_schema(),
        "capability": CAPABILITY_MODELS[profile].model_json_schema(),
    }


@lru_cache(maxsize=4)
def schema_digest(profile=PROFILE):
    return hashlib.sha256(
        json.dumps(schema(profile), sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def validated_capability(value):
    if (
        not isinstance(value, dict)
        or not isinstance(value.get("profile"), str)
        or value["profile"] not in CAPABILITY_MODELS
    ):
        raise ValueError("Unknown configured audio capability profile")
    limits = CAPABILITY_MODELS[value["profile"]].model_validate(value)
    if limits.schema_sha256 != schema_digest(limits.profile):
        raise ValueError("Exact configured audio schema is unavailable")
    return limits


def require_capability(identity, health, name):
    if name not in ARGUMENTS:
        raise ValueError("Unknown finite audio command")
    enrolled = None
    for caps in (identity, health):
        if caps is None:
            raise ValueError("Audio identity/current health is unavailable")
        limits = validated_capability(caps.resource_limits.get("audio_io"))
        flag = "audio_capture" if name == "audio.capture" else "audio_playback"
        if (
            name not in limits.commands
            or not getattr(caps, flag)
        ):
            raise ValueError("Exact configured audio capability is unavailable")
        if enrolled is not None and limits.model_dump() != enrolled.model_dump():
            raise ValueError("Current audio capability differs from enrollment")
        enrolled = limits
    return limits
