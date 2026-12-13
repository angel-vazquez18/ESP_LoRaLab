"""Public dashboard inspection with native codec/radio nodes and isolated I/O."""

import asyncio
import contextlib
from copy import deepcopy
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_artifact_transfers import finished
from test_node_control_native import native_library as native_library
from test_voice_workflows import AudioPair

from lora_testbed.app import create_app
from lora_testbed.run_protocol_v2 import ARM_WINDOW_US


def test_voice_inspection_preserves_files_stage_clocks_and_listening_after_reload(
    native_library, tmp_path
):
    with TestClient(create_app(data_dir=tmp_path)) as client:
        host = client.app.state.host
        pair = AudioPair(host, native_library)

        async def connect():
            await pair.connect()
            return asyncio.create_task(pair.bridge())

        bridge = client.portal.call(connect)
        try:
            started = client.post(
                "/api/voice/runs",
                json={"source": "microphone", "sample_count": 160, "include_comparisons": False},
            )
            assert started.status_code == 202
            result = client.portal.call(finished, host.voice, started.json()["id"])
            assert result["status"] == "completed", result["error"]
            path = f"/api/voice/runs/{result['id']}/inspection"
            response = client.get(path)
            assert response.status_code == 200, response.text
            view = response.json()
            assert view["record"]["id"] == result["id"]
            whole = view["host_timing"]["voice_transaction"]
            assert whole["elapsed_ns"] > 0 and whole["reason"] is None
            assert view["host_timing"]["encoded_radio_handoff"]["elapsed_ns"] >= 0
            for change in ("foreign_run", "reversed", "legacy", "prior_process", "wrong_artifact"):
                altered = deepcopy(result)
                transaction = altered["host_transaction"]
                if change == "foreign_run":
                    transaction["voice_run_id"] = str(uuid4())
                elif change == "reversed":
                    transaction["end_ns"] = transaction["start_ns"] - 1
                elif change == "legacy":
                    del altered["host_transaction"]
                elif change == "prior_process":
                    altered["status"] = "interrupted"
                    transaction.update(end_ns=None, elapsed_ns=None)
                else:
                    transaction["encoded_ready"]["artifact_id"] = str(uuid4())
                host.voice.save(altered)
                bad = client.get(path).json()
                window = bad["host_timing"]["voice_transaction"]
                if change == "wrong_artifact":
                    assert window == whole
                else:
                    assert window["elapsed_ns"] is None and window["reason"]
                assert bad["host_timing"]["encoded_radio_handoff"]["elapsed_ns"] is None
                assert bad["record"]["created_at"] == result["created_at"]
            host.voice.save(result)
            assert view["files"]["source"]["length_bytes"] == 320
            assert len(view["files"]["source"]["pcm"]["waveform"]) > 0
            assert view["files"]["encoded"]["length_bytes"] == 8
            assert view["files"]["encoded"]["sha256"] == view["files"]["recovered"]["sha256"]
            assert view["files"]["decoded"]["pcm"]["sample_count"] == 160
            assert view["encoded_integrity"]["verified"]
            assert (
                view["files"]["encoded"]["manifest"]["artifact_id"]
                != (view["files"]["recovered"]["manifest"]["artifact_id"])
            )
            stages = {row["name"]: row for row in view["stages"]}
            assert stages["encode"]["timing"]["basis"] == "node_monotonic_us"
            assert stages["encode"]["timing"]["role"] == "A"
            assert stages["capture"]["timing"]["basis"] == "node_monotonic_us"
            for name in ("capture", "playback"):
                timing = stages[name]["timing"]
                assert timing["timing_scope"] == "node_audio_operation_v1"
                assert timing["duration_us"] == timing["finished_us"] - timing["started_us"]
            assert stages["receiver_decode"]["timing"]["role"] == "B"
            assert (
                stages["encode"]["timing"]["boot_id"]
                != stages["receiver_decode"]["timing"]["boot_id"]
            )
            assert view["one_way_latency"]["value_us"] is None
            assert not view["one_way_latency"]["valid"]
            assert "calibration" in view["one_way_latency"]["reason"]
            client.post(
                f"/api/voice/runs/{result['id']}/listening",
                json={"heard": "not_checked", "notes": "isolated browser fixture"},
            ).raise_for_status()
            reloaded = client.get(path).json()
            assert reloaded["record"]["listening"]["notes"] == "isolated browser fixture"
            assert not reloaded["record"]["hardware_qualified"]
            capture_job = host.audio.get(result["jobs"]["source_audio"])
            for key in ("started_us", "finished_us", "timing_scope"):
                capture_job["node_result"]["result"].pop(key)
            host.audio.save(capture_job)
            [legacy_capture] = [
                stage for stage in client.get(path).json()["stages"] if stage["name"] == "capture"
            ]
            assert legacy_capture["timing"]["started_us"] is None
            assert legacy_capture["timing"]["finished_us"] is None
            recorded_capture = stages["capture"]["timing"]
            assert legacy_capture["timing"]["duration_us"] == recorded_capture["duration_us"]
            playback_job = host.audio.get(result["jobs"]["playback"])
            foreign = deepcopy(playback_job)
            foreign["physical_binding"]["connection_id"] = str(uuid4())
            host.audio.save(foreign)
            denied = client.post(
                f"/api/voice/runs/{result['id']}/listening",
                json={"heard": "heard", "notes": "unbound fixture"},
            )
            assert denied.status_code == 400
            assert host.voice.get(result["id"])["listening"] == reloaded["record"]["listening"]
            assert host.audio.get(foreign["id"])["listening"] == playback_job["listening"]
            [inspection] = [
                row for row in client.get(path).json()["stages"] if row["name"] == "playback"
            ]
            assert not inspection["provenance"]["verified"]
            assert "connection" in inspection["provenance"]["reason"]
            playback_job["identity"]["boot_id"] = "esp-receiver:other-boot"
            host.audio.save(playback_job)
            partially_unbound = client.get(path).json()
            assert partially_unbound["files"]["source"]["available"]
            assert partially_unbound["files"]["decoded"]["available"]
            assert partially_unbound["encoded_integrity"]["verified"]
            assert partially_unbound["record"]["listening"] == reloaded["record"]["listening"]
            playback = next(
                stage for stage in partially_unbound["stages"] if stage["name"] == "playback"
            )
            assert playback["status"] == "unavailable"
            assert playback["timing"]["basis"] == "unavailable"
            assert playback["result"] == playback_job["node_result"]["result"]
            host.radio.content(result["radio_run_id"], "recovered").write_bytes(b"changed")
            changed = client.get(path).json()
            assert not changed["files"]["recovered"]["available"]
            assert "integrity" in changed["files"]["recovered"]["error"]
            assert not changed["encoded_integrity"]["verified"]
            assert changed["record"]["delivery_verified"]  # Historical observation is unchanged.
        finally:

            async def stop_bridge():
                bridge.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await bridge

            client.portal.call(stop_bridge)


@pytest.mark.parametrize("action", ["cancel", "incomplete"])
def test_incomplete_voice_inspection_keeps_receiver_outputs_unavailable(
    native_library, tmp_path, action
):
    with TestClient(create_app(data_dir=tmp_path)) as client:
        host = client.app.state.host
        pair = AudioPair(host, native_library, drop="data")
        rf_timeout_ms = 15_000

        async def connect():
            await pair.connect()
            return asyncio.create_task(pair.bridge())

        bridge = client.portal.call(connect)
        try:
            started = client.post(
                "/api/voice/runs",
                json={
                    "source": "microphone",
                    "sample_count": 160,
                    "include_comparisons": False,
                    "timeout_ms": rf_timeout_ms,
                },
            ).json()
            if action == "cancel":

                async def wait_for_radio():
                    async with asyncio.timeout(5):
                        while not host.voice.get(started["id"])["radio_run_id"]:
                            await asyncio.sleep(0.002)

                client.portal.call(wait_for_radio)
                stopped = client.post(f"/api/voice/runs/{started['id']}/stop")
                assert stopped.status_code == 200
                assert stopped.json()["status"] == "cancelled"
            else:

                async def wait_for_rf_timeout():
                    task = host.voice.task
                    assert task is not None
                    async with asyncio.timeout(5):
                        while not pair.dropped:
                            assert not task.done(), host.voice.get(started["id"])["error"]
                            await asyncio.sleep(0.01)
                    # Allow the configured RF window, arm and event allowance,
                    # and the voice workflow's bounded cleanup after the observed drop.
                    rf_observation_s = rf_timeout_ms / 1000 + ARM_WINDOW_US / 1_000_000 + 3
                    async with asyncio.timeout(rf_observation_s + 30):
                        await asyncio.shield(task)
                    return host.voice.get(started["id"])

                result = client.portal.call(wait_for_rf_timeout)
                assert result["status"] == "failed"
                assert result["failure_stage"] == "transferring" and "timeout" in result["error"]
                assert result["cleanup"]["confirmed"]
            response = client.get(f"/api/voice/runs/{started['id']}/inspection")
            assert response.status_code == 200, response.text
            view = response.json()
            assert not view["record"]["delivery_verified"]
            assert not view["record"]["playback_completed"]
            assert not view["encoded_integrity"]["verified"]
            assert view["files"]["source"]["available"]
            assert not view["files"]["recovered"]["available"]
            assert not view["files"]["decoded"]["available"]
            assert not view["one_way_latency"]["valid"]
            assert all(
                stage["status"] == "not_started"
                for stage in view["stages"]
                if stage["name"] in ("receiver_decode", "playback")
            )
        finally:

            async def stop_bridge():
                bridge.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await bridge

            client.portal.call(stop_bridge)


@pytest.fixture
def saved_voice_with_receiver_jobs(tmp_path):
    with TestClient(create_app(data_dir=tmp_path)) as client:
        host = client.app.state.host
        identifier, decode, playback, artifact = (str(uuid4()) for _ in range(4))
        timestamp = "2026-12-09T16:00:00Z"
        sender = {"device_id": "esp-sender", "boot_id": "esp-sender:1"}
        receiver = {"device_id": "esp-receiver", "boot_id": "esp-receiver:1"}
        bound = {"role": "B", **receiver, "connection_id": str(uuid4())}
        listening = {"heard": "not_checked", "notes": "", "recorded_at": None}
        manifest = {"artifact_id": artifact}
        host.voice.save(
            {
                "id": identifier,
                "created_at": timestamp,
                "status": "completed",
                "sender": "A",
                "receiver": "B",
                "identities": {"A": sender, "B": receiver},
                "physical_bindings": {"B": bound},
                "jobs": {"decode": decode, "playback": playback},
                "radio_run_id": None,
                "comparisons": {},
                "delivery_verified": False,
                "playback_completed": True,
                "listening": listening,
                "sample_count": 160,
            }
        )
        host.audio.save(
            {
                "id": decode,
                "created_at": timestamp,
                "status": "completed",
                "role": "B",
                "identity": receiver,
                "physical_binding": bound,
                "action": "decode",
                "codec_artifacts": {
                    "decoded": {
                        "verified": True,
                        "transfer_id": str(uuid4()),
                        "manifest": manifest,
                    },
                },
                "playback_observations": [],
            }
        )
        host.audio.save(
            {
                "id": playback,
                "created_at": timestamp,
                "status": "completed",
                "role": "B",
                "identity": receiver,
                "physical_binding": bound,
                "action": "play",
                "artifact_id": artifact,
                "source_manifest": manifest,
                "listening": listening,
                "node_result": {
                    "status": "completed",
                    "result": {
                        "kind": "audio.play",
                        "timing_scope": "node_audio_operation_v1",
                        "started_us": 100,
                        "finished_us": 120,
                        "duration_us": 20,
                        "setup_us": 5,
                    },
                },
            }
        )
        yield client, identifier, decode, playback


@pytest.mark.parametrize(
    "defect",
    ["boot", "device", "role", "action", "unbound", "missing_parent", "missing", "connection"],
)
def test_saved_voice_inspection_gates_unattributable_playback_timing(
    saved_voice_with_receiver_jobs, defect
):
    client, identifier, _, playback_id = saved_voice_with_receiver_jobs
    host = client.app.state.host
    playback = host.audio.get(playback_id)
    if defect == "boot":
        playback["identity"]["boot_id"] = "esp-receiver:2"
    elif defect == "device":
        playback["identity"]["device_id"] = "esp-other"
    elif defect == "role":
        playback["role"] = "A"
    elif defect == "action":
        playback["action"] = "capture"
    elif defect == "unbound":
        del playback["identity"]
    elif defect == "connection":
        del playback["physical_binding"]
    elif defect == "missing_parent":
        parent = host.voice.get(identifier)
        del parent["identities"]["B"]["boot_id"]
        host.voice.save(parent)
    if defect == "missing":
        host.store.db.execute("DELETE FROM audio_operations WHERE id=?", (playback_id,))
        host.store.db.commit()
    else:
        host.audio.save(playback)
    response = client.get(f"/api/voice/runs/{identifier}/inspection")
    assert response.status_code == 200, response.text
    view = response.json()
    stage = next(stage for stage in view["stages"] if stage["name"] == "playback")
    assert stage["timing"]["basis"] == "unavailable"
    assert stage["timing"]["device_id"] is None and stage["timing"]["boot_id"] is None
    assert stage["timing"]["duration_us"] is None and stage["timing"]["components_us"] == {}
    assert stage["timing"]["reason"]
    assert view["record"]["playback_completed"] is True
    if defect != "missing":
        assert stage["result"] == playback["node_result"]["result"]
        assert stage["provenance"]["observed_status"] == "completed"
        assert host.audio.get(playback_id)["node_result"] == playback["node_result"]
    else:
        assert stage["result"] is None


@pytest.mark.parametrize("foreign", ["playback", "decode", "both"])
def test_saved_voice_listening_rejects_foreign_receiver_before_any_mutation(
    saved_voice_with_receiver_jobs, foreign
):
    client, identifier, decode_id, playback_id = saved_voice_with_receiver_jobs
    host = client.app.state.host
    for job, job_id in (("playback", playback_id), ("decode", decode_id)):
        if foreign in (job, "both"):
            child = host.audio.get(job_id)
            child["identity"]["boot_id"] = "esp-receiver:2"
            host.audio.save(child)

    response = client.post(
        f"/api/voice/runs/{identifier}/listening", json={"heard": "heard", "notes": "fixture"}
    )
    assert response.status_code == 400
    assert "boot" in response.json()["detail"]
    assert host.voice.get(identifier)["listening"]["heard"] == "not_checked"
    assert host.audio.get(playback_id)["listening"]["heard"] == "not_checked"
    assert host.audio.get(decode_id)["playback_observations"] == []


@pytest.mark.parametrize(
    ("defect", "status", "reason"),
    [
        ("artifact", 400, "artifact"),
        ("manifest", 400, "manifest"),
        ("decode_action", 400, "action"),
        ("running_decode", 409, "finishes"),
        ("observation_limit", 400, "limit"),
    ],
)
def test_saved_voice_listening_rejects_unverified_playback_without_mutation(
    saved_voice_with_receiver_jobs, defect, status, reason
):
    client, identifier, decode_id, playback_id = saved_voice_with_receiver_jobs
    host = client.app.state.host
    parent = host.voice.get(identifier)
    playback = host.audio.get(playback_id)
    decode = host.audio.get(decode_id)
    if defect == "artifact":
        playback["artifact_id"] = str(uuid4())
    elif defect == "manifest":
        playback["source_manifest"]["length_bytes"] = 640
    elif defect == "decode_action":
        decode["action"] = "codec"
    elif defect == "running_decode":
        decode["status"] = "running"
    else:
        decode["playback_observations"] = [
            {"stage": "decoded", "operation_id": str(uuid4())} for _ in range(32)
        ]
    host.audio.save(playback)
    host.audio.save(decode)

    response = client.post(
        f"/api/voice/runs/{identifier}/listening", json={"heard": "heard", "notes": "fixture"}
    )
    assert response.status_code == status
    assert reason in response.json()["detail"]
    assert host.voice.get(identifier) == parent
    assert host.audio.get(playback_id) == playback
    assert host.audio.get(decode_id) == decode


@pytest.mark.parametrize(
    "defect", [None, "manifest", "artifact", "observation", "terminal", "unlinked", "decode"]
)
def test_saved_voice_inspection_requires_the_linked_receiver_playback(
    saved_voice_with_receiver_jobs, defect
):
    client, identifier, decode_id, playback_id = saved_voice_with_receiver_jobs
    host = client.app.state.host
    parent = host.voice.get(identifier)
    parent["listening"] = {
        "heard": "heard",
        "notes": "historical observation",
        "recorded_at": "2026-12-09T16:00:01Z",
    }
    host.voice.save(parent)
    host.audio.link_playback(decode_id, playback_id)
    playback = host.audio.get(playback_id)
    decode = host.audio.get(decode_id)
    decode["playback_observations"].extend(
        {"stage": "decoded", "operation_id": str(uuid4())} for _ in range(31)
    )
    if defect == "manifest":
        playback["source_manifest"]["length_bytes"] = 640
    elif defect == "artifact":
        playback["artifact_id"] = str(uuid4())
    elif defect == "observation":
        decode["playback_observations"][0]["artifact_id"] = str(uuid4())
    elif defect == "terminal":
        decode["playback_observations"][0]["node_result"]["result"]["duration_us"] = 42
    elif defect == "unlinked":
        decode["playback_observations"].pop(0)
    elif defect == "decode":
        decode["identity"]["boot_id"] = "esp-receiver:another-boot"
    host.audio.save(playback)
    host.audio.save(decode)

    response = client.get(f"/api/voice/runs/{identifier}/inspection")
    assert response.status_code == 200, response.text
    view = response.json()
    playback_stage = next(stage for stage in view["stages"] if stage["name"] == "playback")
    assert view["record"]["listening"] == parent["listening"]
    assert view["record"]["playback_completed"] is True
    assert playback_stage["result"] == playback["node_result"]["result"]
    assert playback_stage["provenance"]["observed_status"] == "completed"
    if defect:
        assert playback_stage["status"] == "unavailable"
        assert playback_stage["timing"]["duration_us"] is None
        assert playback_stage["timing"]["reason"]
    else:
        assert playback_stage["status"] == "completed"
        assert playback_stage["timing"]["duration_us"] == 20
    assert host.voice.get(identifier) == parent
    assert host.audio.get(playback_id) == playback
    assert host.audio.get(decode_id) == decode


def test_early_voice_stop_retains_parent_interval_without_radio_handoff(native_library, tmp_path):
    from lora_testbed.host import Host
    from lora_testbed.voice_runs import VoiceRunRequest

    async def scenario():
        host = Host(tmp_path)
        pair = AudioPair(host, native_library)
        try:
            await pair.connect()
            started = await host.start_voice(
                VoiceRunRequest(source="microphone", sample_count=160, include_comparisons=False)
            )
            result = await host.voice.stop(started["id"])
            assert result["status"] == "cancelled" and result["cleanup"]["confirmed"]
            assert not result["jobs"] and not result["radio_run_id"]
            timing = host.voice.inspect(result["id"])["host_timing"]
            assert timing["voice_transaction"]["elapsed_ns"] > 0
            assert timing["encoded_radio_handoff"]["elapsed_ns"] is None
        finally:
            await host.close()

    asyncio.run(scenario())
