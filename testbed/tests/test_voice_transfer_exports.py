"""Verify the public VOICE-02 case export and exact listening association."""

import asyncio
import hashlib
import io
import json
import zipfile

from httpx import ASGITransport, AsyncClient
from test_node_control_native import native_library as native_library
from test_voice_matrix import add_reference
from test_voice_workflows import AudioPair

from lora_testbed.app import create_app


def test_reference_case_zip_retains_linked_listening_without_rewriting_case(
    tmp_path, native_library
):
    async def scenario():
        app = create_app(tmp_path)
        async with app.router.lifespan_context(app):
            host = app.state.host
            pair = AudioPair(host, native_library)
            await pair.connect()
            bridge = asyncio.create_task(pair.bridge())
            ref = add_reference(host, tmp_path, 24000)
            try:
                async with AsyncClient(
                    transport=ASGITransport(app=app), base_url="http://127.0.0.1"
                ) as dashboard:
                    path = "/api/procedures/matrix"
                    request = {
                        "catalog_id": "VOICE-02",
                        "groups": ["C1"],
                        "directions": ["B_TO_A"],
                        "repetitions": 1,
                        "voice_reference_ids": [ref],
                    }
                    response = await dashboard.post(f"{path}/preview", json=request)
                    response.raise_for_status()
                    accepted = await dashboard.post(
                        path,
                        params={"expected_plan_sha256": response.json()["sha256"]},
                        json=request,
                    )
                    accepted.raise_for_status()
                    async with asyncio.timeout(35):
                        await host.procedures.task
                    procedure = accepted.json()["id"]
                    run = host.procedures.get(procedure)
                    [case] = run["cases"]
                    assert case["assessment"] == "pass" and not run["hardware_validated"]
                    voice = case["voice_run_id"]
                    filename = f"case-evidence/{case['id']}/voice-transfer.json"
                    export = f"/api/procedures/runs/{procedure}/export/zip"

                    async def projection():
                        response = await dashboard.get(export, params={"case_id": case["id"]})
                        response.raise_for_status()
                        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
                            proof = archive.read(filename)
                            manifest = json.loads(archive.read("manifest.json"))
                            assert manifest["sha256"][filename] == hashlib.sha256(proof).hexdigest()
                            assert json.loads(archive.read("procedure.json"))["cases"] == [case]
                            return json.loads(proof)

                    before = await projection()
                    assert before["availability"] == "available", before
                    assert before["measurements"]["checked_transfer_and_playback"]
                    assert before["receiver_listening"]["observation"] is None
                    assert before["stage_memory"]["scope"] == "owned_voice_idle_boundary_status_v1"
                    [play_timing] = [
                        stage["timing"]
                        for stage in before["measurements"]["stages"]
                        if stage["name"] == "playback"
                    ]
                    assert play_timing["timing_scope"] == "node_audio_operation_v1"
                    assert play_timing["duration_us"] == (
                        play_timing["finished_us"] - play_timing["started_us"]
                    )
                    observed = await dashboard.post(
                        f"/api/voice/runs/{voice}/listening",
                        json={"heard": "heard", "notes": "isolated fixture observation"},
                    )
                    observed.raise_for_status()
                    after = await projection()
                    assert after["receiver_listening"]["observation"]["heard"] == "heard"
                    playback = host.audio.get(host.voice.get(voice)["jobs"]["playback"])
                    playback["identity"]["boot_id"] = "esp-001122334455:99"
                    host.audio.save(playback)
                    stale = await projection()
                    assert stale["receiver_listening"]["observation"] is None
                    assert stale["receiver_listening"]["reason"]
                    assert host.procedures.get(procedure) == run
            finally:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)

    asyncio.run(scenario())
