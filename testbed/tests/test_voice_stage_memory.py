"""Verify isolated voice boundary snapshots stay separate from audio and RF timings."""

import asyncio
import hashlib
import json

import pytest
from test_node_control_native import native_library as native_library
from test_voice_matrix import add_reference
from test_voice_workflows import AudioPair

from lora_testbed.host import Host
from lora_testbed.voice_runs import MEMORY_BOUNDARY_TIMEOUT_S, VoiceRunRequest, verify_stage_memory


def digest(projection):
    independent = {key: value for key, value in projection.items() if key != "sha256"}
    return hashlib.sha256(
        json.dumps(independent, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


@pytest.mark.parametrize(
    ("source", "direction", "missing_first"),
    [("reference", "B_TO_A", False), ("microphone", "A_TO_B", True)],
)
def test_exact_voice_memory_boundaries_only_when_all_children_idle(
    tmp_path, native_library, monkeypatch, source, direction, missing_first
):
    async def scenario():
        host = Host(tmp_path)
        pair = AudioPair(host, native_library)
        bridge = None
        asked = []
        actual_request = host.adapter.request

        async def observe(binding, name, args=None, **kwargs):
            if (
                name == "status.get"
                and kwargs.get("timeout") == MEMORY_BOUNDARY_TIMEOUT_S
                and "on_record" not in kwargs
            ):
                assert kwargs["retries"] == 0
                assert not host.radio.busy and not host.audio.busy and not host.artifacts.busy
                asked.append(binding)
                if missing_first and len(asked) == 1:
                    raise TimeoutError("Isolated optional status response timeout")
            return await actual_request(binding, name, args, **kwargs)

        try:
            await pair.connect()
            monkeypatch.setattr(host.adapter, "request", observe)
            bridge = asyncio.create_task(pair.bridge())
            ref = add_reference(host, tmp_path, 24000) if source == "reference" else None
            request = VoiceRunRequest(source=source, direction=direction, reference_id=ref)
            started = await host.start_voice(request)
            async with asyncio.timeout(42):
                await host.voice.task
            saved = host.voice.get(started["id"])
            assert saved["status"] == "completed" and saved["cleanup"]["confirmed"], saved["error"]
            assert saved["delivery_verified"] and saved["playback_completed"]
            assert len(asked) == 14
            data = saved["stage_memory"]
            assert data["sha256"] == digest(data)
            assert verify_stage_memory(saved) == data
            assert verify_stage_memory({"id": saved["id"]}) is None
            assert verify_stage_memory(dict(saved, id="other_voice_run")) is None
            changed = dict(data, capture_applicable=not data["capture_applicable"])
            assert verify_stage_memory(dict(saved, stage_memory=changed)) is None
            assert data["run_id"] == saved["id"] and not data["continuous_coverage"]
            assert not data["peaks_observed"] and not saved["hardware_qualified"]
            assert data["capture_applicable"] == (source == "microphone")
            source_boundary = "capture" if source == "microphone" else "reference_upload"
            assert set(data["boundaries"]) == {
                source_boundary,
                "sender_codec",
                "encoded_transfer",
                "receiver_decode",
                "receiver_playback",
                "equal_encoded_bytes",
                "standard_64_bytes",
            }
            expected_children = {
                source_boundary: saved["jobs"][
                    "source_audio" if source == "microphone" else "source_upload"
                ],
                "sender_codec": saved["jobs"]["codec"],
                "encoded_transfer": saved["radio_run_id"],
                "receiver_decode": saved["jobs"]["decode"],
                "receiver_playback": saved["jobs"]["playback"],
                **{name: item["radio_run_id"] for name, item in saved["comparisons"].items()},
            }
            for stage, edges in data["boundaries"].items():
                for edge, rows in edges.items():
                    for role, sample in rows.items():
                        assert sample["physical_binding"] == saved["physical_bindings"][role]
                        assert sample["child_id"] == (
                            expected_children[stage] if edge == "after" else None
                        )
                        if missing_first and stage == source_boundary and edge == "before":
                            assert sample["status"] == "unavailable" and sample["memory"] is None
                            assert sample["reason"]
                            continue
                        assert sample["status"] == "observed" and sample["memory"]["internal"]
                        if edge == "after" and edges["before"][role]["status"] == "observed":
                            assert (
                                sample["node_uptime_us"] >= edges["before"][role]["node_uptime_us"]
                            )
            assert not host.busy
            assert (
                host.voice.listening(saved["id"], "not_checked", "Isolated fixture")["stage_memory"]
                == data
            )
        finally:
            if bridge:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())


def test_cancelling_optional_boundary_preserves_missing_rows_and_owned_cleanup(
    tmp_path, native_library, monkeypatch
):
    async def scenario():
        host = Host(tmp_path)
        pair = AudioPair(host, native_library)
        entered = asyncio.Event()
        hold = asyncio.Event()
        actual_request = host.adapter.request

        async def delay(binding, name, args=None, **kwargs):
            if (
                name == "status.get"
                and kwargs.get("timeout") == MEMORY_BOUNDARY_TIMEOUT_S
                and "on_record" not in kwargs
            ):
                entered.set()
                await hold.wait()
            return await actual_request(binding, name, args, **kwargs)

        try:
            await pair.connect()
            monkeypatch.setattr(host.adapter, "request", delay)
            started = await host.start_voice(
                VoiceRunRequest(source="microphone", include_comparisons=False)
            )
            async with asyncio.timeout(10):
                await entered.wait()
                saved = await host.voice.stop(started["id"])
            assert saved["status"] == "cancelled" and saved["cleanup"]["confirmed"]
            assert not saved["jobs"] and saved["radio_run_id"] is None
            data = saved["stage_memory"]
            assert data["sha256"] == digest(data)
            assert all(
                row["status"] == "unavailable" and row["memory"] is None
                for stage in data["boundaries"].values()
                for edge in stage.values()
                for row in edge.values()
            )
            assert not host.busy
        finally:
            hold.set()
            await host.close()

    asyncio.run(scenario())
