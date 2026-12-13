"""Preserve recorded v1 capabilities while admitting the distinct C5 wiring."""

from copy import deepcopy
from time import monotonic
from types import SimpleNamespace

import pytest

from lora_testbed import audio_contract_v2 as audio
from lora_testbed import ptt_contract_v2 as ptt
from lora_testbed.nodes import NodeSession


def capabilities(c5=False, c5_profile=audio.C5_PROFILE):
    profile = c5_profile if c5 else audio.PROFILE
    gained = profile in (audio.C5_PROFILE, audio.C5_V3_PROFILE)
    denominators = {audio.C5_PROFILE: 1, audio.C5_V3_PROFILE: 2}
    value = {
        "profile": profile, "schema_sha256": audio.schema_digest(profile),
        "commands": ["audio.play", "audio.capture"],
        "format": "pcm_s16le_8000_mono", "sample_rate_hz": 8000,
        "max_samples": 24000, "output_gain_numerator": 1,
        "output_gain_denominator": denominators.get(profile, 8),
        "hardware_gain_db": 12 if c5 else 6,
        "output_gpio": [40, 41, 47] if c5 else [38, 39, 40],
        "input_gpio": [4, 6, 38] if c5 else [4, 5, 6],
        "input_slot": "left_24_msb_in_32",
        "input_conversion": audio.C5_INPUT_CONVERSION if gained else "signed_high_16_bits_no_gain",
        "warmup_samples": 4800, "underflow_detection": "dma_callback_lateness",
    }
    if c5:
        value.update(output_enable_gpio=48, output_enable_active_level=1)
    ptt_profile = ptt.C5_PROFILE if c5 else ptt.PROFILE
    return SimpleNamespace(
        audio_capture=True, audio_playback=True,
        resource_limits={"audio_io": value, "ptt_io": {
            "profile": ptt_profile, "schema_sha256": ptt.schema_digest(ptt_profile),
            "commands": ["ptt.arm"],
        }},
    )


def test_existing_recorded_profile_fingerprints_are_unchanged():
    assert audio.schema_digest() == (
        "e2727316e0f0cdaba3367e8ef45bef82d9146e38e5471cc8ee2145d8f83d1160"
    )
    assert ptt.schema_digest() == "547a3d502ecd47b17bdb197fb35350bd7056b5ff73bbfc44d3e770acb3a87def"
    # Installed C5 images from earlier gain stages still enroll under v2 and v3.
    assert audio.schema_digest(audio.C5_V2_PROFILE) == (
        "83e24c8a539f82915adccc3033f2f06600009c8829148244e589c6726c94cd17"
    )
    assert audio.schema_digest(audio.C5_V3_PROFILE) == (
        "64f571e8453151955f8ea4d6834e9ce85ac57897461e6759c30808edffc975fb"
    )


def test_installed_c5_v2_keeps_its_eighth_output_and_unity_input():
    identity = capabilities(True, audio.C5_V2_PROFILE)
    limits = audio.require_capability(identity, deepcopy(identity), "audio.play")
    assert (limits.output_gain_denominator, limits.input_conversion) == (
        8, "signed_high_16_bits_no_gain"
    )
    assert ptt.require_capability(identity, deepcopy(identity)).profile == ptt.C5_PROFILE


def test_installed_c5_v3_keeps_its_half_output():
    identity = capabilities(True, audio.C5_V3_PROFILE)
    limits = audio.require_capability(identity, deepcopy(identity), "audio.play")
    assert (limits.output_gain_denominator, limits.input_conversion) == (
        2, audio.C5_INPUT_CONVERSION
    )


def test_c5_v4_declares_full_scale_output_and_saturating_input_gain():
    identity = capabilities(True)
    limits = audio.require_capability(identity, deepcopy(identity), "audio.capture")
    assert (limits.output_gain_denominator, limits.input_conversion) == (
        1, audio.C5_INPUT_CONVERSION
    )
    for field, value in (
        ("output_gain_denominator", 2),
        ("input_conversion", "signed_high_16_bits_no_gain"),
    ):
        changed = capabilities(True)
        changed.resource_limits["audio_io"][field] = value
        with pytest.raises(ValueError):
            audio.require_capability(changed, deepcopy(changed), "audio.play")


@pytest.mark.parametrize("c5", [False, True])
def test_matching_current_and_enrolled_profiles_admit_bounded_audio_and_ptt(c5):
    identity = capabilities(c5)
    current = deepcopy(identity)
    limits = audio.require_capability(identity, current, "audio.play")
    assert limits.hardware_gain_db == (12 if c5 else 6)
    assert ptt.require_capability(identity, current).profile == (
        ptt.C5_PROFILE if c5 else ptt.PROFILE
    )


@pytest.mark.parametrize("field,value", [
    ("input_gpio", [4, 5, 6]), ("output_gpio", [38, 39, 40]),
    ("hardware_gain_db", 6), ("output_enable_gpio", 47),
    ("schema_sha256", audio.schema_digest()),
])
def test_c5_rejects_legacy_or_changed_electrical_claims(field, value):
    identity = capabilities(True)
    current = deepcopy(identity)
    current.resource_limits["audio_io"][field] = value
    with pytest.raises(ValueError):
        audio.require_capability(identity, current, "audio.play")


def test_profile_cannot_change_within_the_enrolled_connection():
    with pytest.raises(ValueError, match="differs from enrollment"):
        audio.require_capability(capabilities(), capabilities(True), "audio.capture")


def test_ptt_profile_must_match_the_audio_wiring():
    identity = capabilities(True)
    identity.resource_limits["ptt_io"] = capabilities().resource_limits["ptt_io"]
    with pytest.raises(ValueError, match="electrical profiles differ"):
        ptt.require_capability(identity, deepcopy(identity))


@pytest.mark.parametrize("malformed", [[], {}, ["audio_io_v1"]])
def test_malformed_profile_is_an_unavailable_capability(malformed):
    identity = capabilities()
    identity.resource_limits["audio_io"]["profile"] = malformed
    with pytest.raises(ValueError):
        audio.require_capability(identity, deepcopy(identity), "audio.capture")
    identity = capabilities()
    identity.resource_limits["ptt_io"]["profile"] = malformed
    with pytest.raises(ValueError):
        ptt.require_capability(identity, deepcopy(identity))


@pytest.mark.parametrize("c5,pin", [(False, 47), (True, 39)])
def test_public_ptt_availability_uses_negotiated_electrical_policy(c5, pin):
    session = NodeSession("A", lambda *_: None)
    caps = capabilities(c5)
    session.identity = SimpleNamespace(capabilities=caps)
    session.health = SimpleNamespace(capability_availability=deepcopy(caps))
    session.connected = True
    session.connection_state = "connected"
    session.wire_profile = "node_control"
    session.last_health = monotonic()
    assert session.ptt_availability()["limits"]["gpio"] == pin
