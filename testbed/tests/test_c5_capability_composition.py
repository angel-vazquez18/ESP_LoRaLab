"""The enrolled compact C5 record retains its wire shape alongside typed limits."""

import asyncio
from copy import deepcopy

from test_nodes import FirmwarePeer

from lora_testbed import audio_contract_v2 as audio
from lora_testbed import control_v2
from lora_testbed import ptt_contract_v2 as ptt
from lora_testbed.nodes import NodeSession


def test_compact_c5_audio_and_ptt_rehydrate_without_rewriting_enrollment():
    peer = FirmwarePeer()
    peer.identity["schema_sha256"] = control_v2.schema_digest()
    caps = peer.identity["capabilities"]
    caps["audio_capture"] = caps["audio_playback"] = True
    caps["resource_limits"].update(
        audio_io={
            "profile": audio.C5_PROFILE,
            "schema_sha256": audio.schema_digest(audio.C5_PROFILE),
            "commands": ["audio.play", "audio.capture"],
        },
        ptt_io={
            "profile": ptt.C5_PROFILE,
            "schema_sha256": ptt.schema_digest(ptt.C5_PROFILE),
            "commands": ["ptt.arm"],
        },
    )
    peer.status_override["capability_availability"] = deepcopy(caps)
    original_identity = deepcopy(peer.identity)
    original_capabilities = original_identity["capabilities"]

    async def verify():
        node = NodeSession("A", lambda *_: None, opener=lambda _: peer)
        try:
            await node.connect("isolated-c5")
            snapshot = node.snapshot()
            typed = audio.C5Capabilities.model_validate(snapshot["audio_support"]["limits"])
            assert set(snapshot["audio_support"]["commands"]) == {"audio.play", "audio.capture"}
            assert typed.output_gpio == [40, 41, 47]
            assert typed.input_gpio == [4, 6, 38]
            assert (typed.output_enable_gpio, typed.output_enable_active_level) == (48, 1)
            assert typed.hardware_gain_db == 12
            assert (typed.format, typed.sample_rate_hz, typed.max_samples) == (
                "pcm_s16le_8000_mono",
                8000,
                24000,
            )
            assert snapshot["ptt_support"]["commands"] == ["ptt.arm"]
            assert snapshot["ptt_support"]["limits"]["gpio"] == 39
            assert snapshot["identity"] == original_identity
            assert snapshot["health"]["capability_availability"] == original_capabilities
            trace = node.enrollment_receipt["trace"]
            requests = {
                entry["record"]["command_id"]: entry["record"]["name"]
                for entry in trace
                if entry["direction"] == "host_to_node"
            }
            replies = {
                requests[entry["record"]["command_id"]]: entry["record"]["result"]
                for entry in trace
                if entry["direction"] == "node_to_host"
            }
            assert replies["hello"] == original_identity
            assert replies["status.get"]["capability_availability"] == original_capabilities
        finally:
            await node.close()

    asyncio.run(verify())


def test_malformed_optional_receiver_limits_do_not_abort_ordinary_enrollment():
    async def verify(value):
        peer = FirmwarePeer()
        peer.identity["schema_sha256"] = control_v2.schema_digest()
        peer.identity["capabilities"]["resource_limits"]["execution_limits"] = value
        peer.status_override["capability_availability"] = deepcopy(peer.identity["capabilities"])
        node = NodeSession("A", lambda *_: None, opener=lambda _: peer)
        try:
            await node.connect("isolated-optional-limits")
            assert node.connected
            assert not node.receiver_demand_availability()["available"]
            assert node.identity.capabilities.resource_limits["execution_limits"] == value
        finally:
            await node.close()

    for value in (None, [], "unsupported", 7):
        asyncio.run(verify(value))
