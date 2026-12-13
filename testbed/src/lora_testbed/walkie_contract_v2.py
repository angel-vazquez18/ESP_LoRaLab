"""Standalone push-to-talk walkie mode; reported through health, paired through the host."""

import hashlib
import json
from functools import lru_cache
from typing import Literal

from pydantic import Field

from .artifact_contract_v2 import SHA256
from .models import StrictModel

PROFILE = "walkie_v1"
PAIR = "walkie.pair"
CLEAR = "walkie.clear"
STATUS = "walkie.status"
COMMANDS = (PAIR, CLEAR, STATUS)
HEX_KEY = r"^[0-9a-f]{32}$"
PAIR_ID = r"^[0-9a-f]{16}$"

POLICY = {
    "radio": {
        "frequency_hz": 917000000,
        "bandwidth_hz": 250000,
        "spreading_factor": 7,
        "coding_rate_denominator": 5,
        "tx_power_dbm": 14,
        "preamble_symbols": 8,
    },
    "talk": "hold_to_talk_send_on_release",
    "min_samples": 1600,
    "max_samples": 24000,
    "codec": "codec2_3200_v1",
    "fragment_payload_bytes": 160,
    "max_fragments": 8,
    "frame": {
        "header_bytes": 40,
        "magic": "LWK1",
        "nonce": "sender_id_u32be|boot_count_u32be|frame_counter_u32be",
        "aad": "complete_header",
        "tag_bytes": 16,
    },
    "security": "aes128_gcm_paired_key",
    "key_storage": "nvs_plaintext_namespace_walkie",
    "replay": "per_sender_monotonic_boot_and_counter_in_ram",
    "inter_frame_guard_us": 50000,
    "rx_message_timeout_us": 5000000,
    "host_hold_us": 10000000,
    "pause": "host_operation_rf_session_clock_memory_or_recent_host_command",
    "playback": "after_complete_message",
}


class Pair(StrictModel):
    walkie_key_hex: str = Field(pattern=HEX_KEY)
    pair_id: str = Field(pattern=PAIR_ID)


class Empty(StrictModel):
    pass


ARGUMENTS = {PAIR: Pair, CLEAR: Empty, STATUS: Empty}

State = Literal[
    "unpaired",
    "listening",
    "recording",
    "encoding",
    "sending",
    "receiving",
    "decoding",
    "playing",
    "paused",
    "failed",
]


class Last(StrictModel):
    direction: Literal["tx", "rx"]
    message_id: int = Field(ge=1, le=2**32 - 1)
    sender_id: str = Field(pattern=r"^[0-9a-f]{8}$")
    samples: int = Field(ge=1, le=24000)
    encoded_bytes: int = Field(ge=8, le=1200)
    frames: int = Field(ge=1, le=8)
    span_us: int = Field(ge=0)
    radio_busy_us: int | None = Field(default=None, ge=0)
    rssi_dbm: float | None = None
    snr_db: float | None = None
    completed_us: int = Field(ge=0)


class Availability(StrictModel):
    """Compact current-health marker; counters and stats come from walkie.status."""

    profile: Literal["walkie_v1"]
    schema_sha256: SHA256
    state: State
    pair_id: str | None = Field(default=None, pattern=PAIR_ID)


class Report(StrictModel):
    state: State
    pair_id: str | None = Field(default=None, pattern=PAIR_ID)
    tx_messages: int = Field(ge=0)
    rx_messages: int = Field(ge=0)
    rx_rejected: int = Field(ge=0)
    rx_incomplete: int = Field(ge=0)
    last: Last | None


class Paired(StrictModel):
    state: State
    pair_id: str | None = Field(default=None, pattern=PAIR_ID)


RESULTS = {PAIR: Paired, CLEAR: Paired, STATUS: Report}


def schema():
    return {
        "scope": "standalone_walkie_talkie",
        "profile": PROFILE,
        "policy": POLICY,
        "arguments": {key: value.model_json_schema() for key, value in ARGUMENTS.items()},
        "results": {key: value.model_json_schema() for key, value in RESULTS.items()},
        "availability": Availability.model_json_schema(),
    }


@lru_cache(maxsize=1)
def schema_digest():
    return hashlib.sha256(
        json.dumps(schema(), sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def availability(health):
    """Return the exact current walkie marker, or None when the image lacks it."""
    if health is None:
        return None
    value = health.resource_limits.get("walkie")
    if value is None:
        return None
    parsed = Availability.model_validate(value)
    if parsed.schema_sha256 != schema_digest():
        raise ValueError("Exact walkie capability is unavailable")
    return parsed
