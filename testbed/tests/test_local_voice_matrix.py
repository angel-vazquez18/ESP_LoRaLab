"""Check the single-node reference workflow without access to another node."""

import asyncio
import base64
import hashlib
import io
import json
import zipfile
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from test_node_audio_host import AudioSerial
from test_node_control_native import native_library as native_library
from test_voice_matrix import add_reference

from lora_testbed.app import create_app
from lora_testbed.host import Host
from lora_testbed.integration_matrices import MatrixRequest


def test_local_reference_roundtrip_preserves_preexisting_device_files(native_library, tmp_path):
    async def scenario():
        host = Host(tmp_path)
        node = host.physical["B"]
        peer = AudioSerial(native_library)
        node.opener = lambda _: peer
        try:
            await node.connect("fixture-only-B")
            old = await host.artifacts.start_upload("B", b"existing data", name="existing.bin")
            await host.artifacts.task
            assert host.artifacts.get(old["id"])["status"] == "completed"
            before = (await node.request("artifact.list"))["artifacts"]
            reference_id = add_reference(host, tmp_path, 24000)
            spec = MatrixRequest(
                catalog_id="VOICE-01",
                groups=["C3"],
                roles=["B"],
                voice_reference_ids=[reference_id],
                repetitions=1,
            )
            started = await host.start_procedure_matrix(spec)
            async with asyncio.timeout(35):
                await host.procedures.task
            saved = host.procedures.get(started["id"])
            assert saved["status"] == "completed" and saved["assessment"] == "pass", saved
            assert set(saved["physical_bindings"]) == {"B"}
            assert not saved["hardware_validated"]
            [case] = saved["cases"]
            evidence = case["measurements"]
            assert evidence["physical_listening"] == "pending"
            assert evidence["codec_manifests"]["encoded"]["length_bytes"] == 1200
            assert evidence["codec_manifests"]["source"]["length_bytes"] == 48000
            assert evidence["codec_manifests"]["decoded"]["length_bytes"] == 48000
            assert (await node.request("artifact.list"))["artifacts"] == before
            assert len(host.audio.codec_content(case["audio_jobs"]["codec"], "decoded")) == 48000
            assert case["cleanup_verified"]
            assert not host.busy
        finally:
            await host.close()

    asyncio.run(scenario())


def test_reference_listening_from_dashboard_stays_linked_to_saved_case(native_library, tmp_path):
    async def scenario():
        app = create_app(tmp_path)
        async with app.router.lifespan_context(app):
            host = app.state.host
            node = host.physical["B"]
            node.opener = lambda _: AudioSerial(native_library)
            await node.connect("fixture-only-B")
            reference_id = add_reference(host, tmp_path, 24000)
            spec = MatrixRequest(
                catalog_id="VOICE-01",
                groups=["C3"],
                roles=["B"],
                voice_reference_ids=[reference_id],
                repetitions=1,
            )
            started = await host.start_procedure_matrix(spec)
            async with asyncio.timeout(35):
                await host.procedures.task
            saved = host.procedures.get(started["id"])
            [case] = saved["cases"]
            assert case["status"] == "completed" and case["cleanup_verified"]
            await node.close()
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://127.0.0.1"
            ) as ui:
                path = f"/api/procedures/runs/{saved['id']}"
                params = {"case_id": case["id"]}
                pending = await ui.get(f"{path}/reference-listening", params=params)
                assert pending.status_code == 200, pending.text
                observation = pending.json()
                playback_id = case["measurements"]["jobs"]["playback"]
                assert observation["status"] == "pending", observation
                assert observation["playback_id"] == playback_id
                assert observation["listening"]["heard"] == "not_checked"
                wrong = await ui.get(f"{path}/reference-listening", params={"case_id": "other"})
                assert wrong.status_code == 404
                captured = await ui.post(
                    f"/api/audio/operations/{playback_id}/listening",
                    json={"heard": "heard", "notes": "Software fixture observation"},
                )
                assert captured.status_code == 200, captured.text
                updated = (await ui.get(f"{path}/reference-listening", params=params)).json()
                assert updated["status"] == "observed" and updated["assessment"] == "pass"
                assert updated["playback_id"] == playback_id
                assert updated["listening"]["heard"] == "heard"
                assert not updated["hardware_qualified"]
                playback = host.audio.get(playback_id)
                trace = b"time_s,fixture_level\n0,0\n0.000125,1\n"
                trace_digest = hashlib.sha256(trace).hexdigest()
                attachment = {
                    "metadata": {
                        "run_id": saved["id"],
                        "case_id": case["id"],
                        **playback["physical_binding"],
                        "job_id": playback_id,
                        "operation_id": playback["operation_id"],
                        "phase": "playback_output",
                        "sample_rate_hz": 8000,
                        "observed_start_utc": playback["created_at"],
                        "observed_end_utc": playback["finished_at"],
                        "attended": {
                            "operator_reference": "fixture-operator",
                            "approval_reference": "isolated-fixture",
                            "window_start_utc": playback["created_at"],
                            "window_end_utc": playback["finished_at"],
                        },
                        "trace_format": "csv",
                        "trace_sha256": trace_digest,
                        "trace_bytes": len(trace),
                        "retain_raw": True,
                    },
                    "trace_b64": base64.b64encode(trace).decode(),
                }
                route = f"{path}/instrument-evidence"
                available = (await ui.get(route, params=params)).json()
                assert not available["receipts"]
                [target] = available["targets"]
                assert target["job_id"] == playback_id and target["phase"] == "playback_output"
                assert target["job_start_utc"] == playback["created_at"]
                assert target["job_end_utc"] == playback["finished_at"]
                retained = await ui.post(route, params=params, json=attachment)
                assert retained.status_code == 201, retained.text
                receipt = retained.json()
                assert receipt["file"]["sha256"] == trace_digest
                assert (
                    not receipt["truth_verified"] and not receipt["physical_authorization_verified"]
                )
                repeat = await ui.post(route, params=params, json=attachment)
                assert repeat.status_code == 201 and repeat.json() == receipt
                assert (await ui.get(route, params=params)).json()["receipts"] == [receipt]
                projected = await ui.get(f"{path}/audio-evidence", params=params)
                assert projected.status_code == 200, projected.text
                metrics = projected.json()
                assert metrics["group"] == "C3" and not metrics["hardware_qualified"]
                assert metrics["instrument"] == {"sample_rate_hz": None, "onset_us": None}
                assert {item["name"] for item in metrics["artifacts"]} == {
                    "source.wav",
                    "encoded.codec2",
                    "decoded.wav",
                }
                response = await ui.get(f"{path}/export/zip", params=params)
                assert response.status_code == 200, response.text
                assert (
                    hashlib.sha256(response.content).hexdigest()
                    == response.headers["X-Content-Sha256"]
                )
                with zipfile.ZipFile(io.BytesIO(response.content)) as bundle:
                    observation_file = f"case-evidence/{case['id']}/reference-listening.json"
                    raw = bundle.read(observation_file)
                    assert json.loads(raw) == updated
                    manifest = json.loads(bundle.read("manifest.json"))
                    assert manifest["sha256"][observation_file] == hashlib.sha256(raw).hexdigest()
                    prefix = f"case-evidence/{case['id']}/"
                    assert json.loads(bundle.read(prefix + "audio-evidence.json")) == metrics
                    for artifact in metrics["artifacts"]:
                        assert (
                            hashlib.sha256(bundle.read(prefix + artifact["name"])).hexdigest()
                            == artifact["sha256"]
                        )
                    retained = json.loads(bundle.read("procedure.json"))
                    assert retained["cases"] == [case]
                    trace_path = prefix + f"instrument/{receipt['evidence_id']}/"
                    assert json.loads(bundle.read(trace_path + "receipt.json")) == receipt
                    assert trace_path + receipt["file"]["name"] not in bundle.namelist()
                private = await ui.get(
                    f"{path}/export/zip", params=params | {"include_instrument_trace": "true"}
                )
                assert private.status_code == 200, private.text
                with zipfile.ZipFile(io.BytesIO(private.content)) as bundle:
                    assert bundle.read(trace_path + receipt["file"]["name"]) == trace
                [sidecar] = list((tmp_path / "private_voice_instrument").glob("*/*.json"))
                sidecar.write_text('{"trace_b64":"damaged"}')
                intact = await ui.get(f"{path}/export/zip", params=params)
                assert intact.status_code == 200, intact.text
                with zipfile.ZipFile(io.BytesIO(intact.content)) as bundle:
                    assert bundle.read(prefix + "decoded.wav").startswith(b"RIFF")
                    assert any(
                        json.loads(bundle.read(name)).get("status") == "unavailable"
                        for name in bundle.namelist()
                        if name.startswith(prefix + "instrument/") and name.endswith("receipt.json")
                    )
                corrupted = await ui.get(
                    f"{path}/export/zip", params=params | {"include_instrument_trace": "true"}
                )
                assert corrupted.status_code == 400
                assert host.procedures.get(saved["id"]) == saved

    asyncio.run(scenario())


def test_negative_local_audio_matrix_rejects_corrupt_input_and_proves_recovery(
    native_library, tmp_path
):
    async def scenario():
        host = Host(tmp_path)
        node = host.physical["B"]
        peer = AudioSerial(native_library)
        node.opener = lambda _: peer
        try:
            spec = MatrixRequest(catalog_id="VOICE-01", groups=["C4"], roles=["B"], repetitions=1)
            initial = host.procedures.matrix_preview(spec, host.radio, host.voice)
            assert initial["case_count"] == 3 and initial["ready_case_count"] == 0
            await node.connect("fixture-only-B")
            existing = await host.artifacts.start_upload("B", b"keep this", name="existing.bin")
            await host.artifacts.task
            assert host.artifacts.get(existing["id"])["status"] == "completed"
            baseline = (await node.request("artifact.list"))["artifacts"]
            started = await host.start_procedure_matrix(spec)
            async with asyncio.timeout(20):
                await host.procedures.task
            saved = host.procedures.get(started["id"])
            assert saved["assessment"] == "pass", saved
            assert not saved["full_procedure_passed"] and not saved["hardware_validated"]
            expected = {
                "oversized_capture": "INVALID_ARGUMENT",
                "non_pcm_format": "INVALID_ARGUMENT",
                "uncommitted_pcm": "INVALID_STATE",
                "bad_chunk_crc": "CHECKSUM_MISMATCH",
                "wrong_chunk_offset": "OFFSET_MISMATCH",
                "wrong_final_hash": "CHECKSUM_MISMATCH",
                "failed_pcm": "INVALID_STATE",
            }
            for case in saved["cases"]:
                assert case["cleanup_verified"]
                report = case["measurements"]
                assert report["refusals"] == {
                    label: {"expected": code, "observed": code} for label, code in expected.items()
                }
                assert 0 < report["cancel_latency_ms"] < 15_000
                jobs = report["jobs"]
                assert host.audio.get(jobs["controlled_cancel"])["status"] == "cancelled"
                recovered = host.audio.get(jobs["recovery_capture"])
                pcm = host.audio.wav(recovered["id"])[44:]
                assert len(pcm) == 320
                assert hashlib.sha256(pcm).hexdigest() == recovered["clip"]["pcm_sha256"]
                played = host.audio.get(jobs["recovery_playback"])
                assert played["artifact_id"] == recovered["artifact_id"]
                assert played["node_result"]["result"]["samples_completed"] == 160
            assert peer.audio.starts == 9
            assert (await node.request("artifact.list"))["artifacts"] == baseline
            assert not host.busy
        finally:
            await host.close()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("group", "heard", "outcome"),
    [
        ("C1", "heard", "pass"),
        ("C1", "not_heard", "fail"),
        ("C1", "not_checked", "inconclusive"),
        ("C2", "heard", "pass"),
    ],
)
def test_saved_microphone_playback_review_separates_listening_from_dma(
    native_library, tmp_path, group, heard, outcome
):
    async def scenario():
        app = create_app(tmp_path)
        async with app.router.lifespan_context(app):
            host = app.state.host
            node = host.physical["B"]
            node.opener = lambda _: AudioSerial(native_library)
            await node.connect("fixture-only-B")
            capture = await host.audio_action("B", "capture")
            async with asyncio.timeout(12):
                await host.audio.task
            capture = host.audio.get(capture["id"])
            assert capture["status"] == "completed", capture["error"]
            selected = capture["artifact_id"]
            reference = {
                "group": group,
                "role": "B",
                "utterance": 1,
                "repetition": 1,
                "capture": capture["id"],
            }
            if group == "C2":
                codec = await host.audio_action("B", "codec", artifact_id=selected)
                async with asyncio.timeout(16):
                    await host.audio.task
                codec = host.audio.get(codec["id"])
                assert codec["verified_roundtrip"], codec["error"]
                reference["codec"] = codec["id"]
                selected = codec["codec_artifacts"]["decoded"]["manifest"]["artifact_id"]
            play = await host.audio_action("B", "play", artifact_id=selected)
            async with asyncio.timeout(6):
                await host.audio.task
            play = host.audio.get(play["id"])
            assert play["status"] == "completed", play["error"]
            if heard != "not_checked":
                host.audio.listening(play["id"], heard, "Isolated fixture listening record")
            reference["playback"] = play["id"]
            await node.close()

            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://127.0.0.1"
            ) as ui:
                path = "/api/procedures/matrix"
                request = {
                    "catalog_id": "VOICE-01",
                    "groups": [group],
                    "roles": ["B"],
                    "repetitions": 1,
                }
                initial = (await ui.post(f"{path}/preview", json=request)).json()
                assert initial["case_count"] == 3 and initial["ready_case_count"] == 0
                request["local_voice_evidence"] = [{**reference, "playback": str(uuid4())}]
                unknown = (await ui.post(f"{path}/preview", json=request)).json()
                assert unknown["ready_case_count"] == 0
                request["local_voice_evidence"] = [reference]
                accepted = await ui.post(path, json=request)
                assert accepted.status_code == 202, accepted.json()
                async with asyncio.timeout(5):
                    await host.procedures.task
                result = host.procedures.get(accepted.json()["id"])
                [case] = [row for row in result["cases"] if row["status"] == "completed"]
                assert case["assessment"] == outcome and case["cleanup_verified"], case
                assert not result["physical_bindings"] and not result["hardware_validated"]
                report = case["measurements"]
                assert report["clip"]["raw_bytes"] == 48000 and report["clip"]["duration_s"] == 3
                assert report["listening"]["heard"] == heard
                assert report["jobs"]["play"] == play["id"]
                path_to_original = report["capture_wav"]
                assert (await ui.get(path_to_original)).content[:4] == b"RIFF"
                if group == "C2":
                    assert len((await ui.get(report["encoded_artifact"])).content) == 1200
                    assert (await ui.get(report["decoded_wav"])).content[:4] == b"RIFF"
                    (host.audio.directory / f"{capture['id']}.wav").write_bytes(b"damaged")
                    accepted = await ui.post(path, json=request)
                    assert accepted.status_code == 202
                    async with asyncio.timeout(5):
                        await host.procedures.task
                    result = host.procedures.get(accepted.json()["id"])
                    assert "integrity verification" in result["cases"][0]["reason"]

    asyncio.run(scenario())
