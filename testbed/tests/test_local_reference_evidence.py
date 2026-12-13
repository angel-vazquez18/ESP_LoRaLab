"""VOICE-01 C3 projection from saved native operations, after disconnect."""

import asyncio
import shutil
from copy import deepcopy
from uuid import uuid4

import pytest
from test_node_audio_host import AudioSerial
from test_node_control_native import native_library as native_library
from test_voice_matrix import add_reference

from lora_testbed.host import Host
from lora_testbed.integration_matrices import MatrixRequest
from lora_testbed.local_reference_evidence import reference_listening


@pytest.fixture(scope="module", params=["A", "B"])
def archive(request, tmp_path_factory, native_library):
    role = request.param
    path = tmp_path_factory.mktemp("local-reference")

    async def collect():
        host = Host(path)
        peer = AudioSerial(native_library)
        node = host.physical[role]
        node.opener = lambda _: peer
        try:
            await node.connect("fixture-only-" + role)
            identifier = add_reference(host, path, 24000)
            spec = MatrixRequest(
                catalog_id="VOICE-01",
                groups=["C3"],
                roles=[role],
                voice_reference_ids=[identifier],
                repetitions=1,
            )
            started = await host.start_procedure_matrix(spec)
            async with asyncio.timeout(35):
                await host.procedures.task
            result = host.procedures.get(started["id"])
            assert result["status"] == "completed" and result["cases"][0]["cleanup_verified"]
            return started["id"]
        finally:
            await host.close()

    return path, asyncio.run(collect())


@pytest.fixture
def saved(archive, tmp_path):
    original, run_id = archive
    host = Host(shutil.copytree(original, tmp_path / "saved"))
    try:
        run = host.procedures.get(run_id)
        yield host, run, run["cases"][0]
    finally:
        asyncio.run(host.close())


def project(host, run, case):
    return reference_listening(run, case, host.audio, resolve_reference=host.voice.reference)


def test_actual_operator_observation_updates_projection_only(saved):
    host, run, case = saved
    original = deepcopy(run)
    first = project(host, run, case)
    assert first["status"] == "pending"
    assert first["listening"] == {"heard": "not_checked", "notes": "", "recorded_at": None}
    assert first["playback_id"] == case["audio_jobs"]["playback"]
    assert first["source_pcm_sha256"] != first["decoded_pcm_sha256"]
    codec_id = case["audio_jobs"]["codec"]
    initial_links = host.audio.get(codec_id)["playback_observations"]
    assert initial_links[0]["listening"]["heard"] == "not_checked"

    for heard, outcome in (
        ("heard", "pass"),
        ("not_heard", "fail"),
        ("not_checked", "inconclusive"),
    ):
        playback = host.audio.listening(first["playback_id"], heard, "Isolated fixture observation")
        result = project(host, run, case)
        assert result["assessment"] == outcome and result["hardware_qualified"] is False
        assert result["status"] == ("pending" if heard == "not_checked" else "observed")
        assert result["listening"] == playback["listening"]
        assert result["listening"] is not playback["listening"]
        assert host.procedures.get(run["id"]) == run == original
        assert host.audio.get(codec_id)["playback_observations"] == initial_links


@pytest.mark.parametrize(
    "change",
    [
        "foreign_case",
        "different_reference",
        "wrong_repetition",
        "different_role",
        "wrong_driver",
        "reused_jobs",
        "wrong_saved_playback",
        "different_connection",
        "stale_boot",
        "cleanup",
        "unsupported_producer",
        "missing_link",
        "stale_link_time",
        "later_run_playback",
        "wrong_played_manifest",
        "wrong_decoded_content",
        "stale_listening",
        "postdated_listening",
        "unknown_outcome",
        "null_checked_time",
        "codec_terminal",
        "playback_terminal",
        "changed_wire",
        "missing_reference",
    ],
)
def test_unavailable_link_returns_only_reason_and_no_listening(saved, change):
    host, run, case = saved
    audio = host.audio
    codec_id, play_id = case["audio_jobs"]["codec"], case["audio_jobs"]["playback"]
    codec = audio.get(codec_id)
    played = audio.listening(play_id, "heard", "fixture")
    if change == "foreign_case":
        case = deepcopy(case)
        case["id"] += "-external"
    elif change == "different_reference":
        case["reference_id"] = str(uuid4())
    elif change == "wrong_repetition":
        case["repetition"] = 2
    elif change == "different_role":
        case["role"] = "B" if case["role"] == "A" else "A"
    elif change == "wrong_driver":
        case["driver"] = "local_voice_capture_review"
    elif change == "reused_jobs":
        run["cases"].append({**case, "id": case["id"] + "-duplicate"})
    elif change == "wrong_saved_playback":
        case["measurements"]["jobs"]["playback"] = codec_id
    elif change == "different_connection":
        run["physical_bindings"][case["role"]]["connection_id"] = str(uuid4())
    elif change == "stale_boot":
        played["identity"]["boot_id"] = "previous-boot"
        host.store.save_audio(played)
    elif change == "cleanup":
        played["cleanup_details"]["confirmed"] = False
        host.store.save_audio(played)
    elif change == "unsupported_producer":
        run["source_sha256"]["testbed/src/lora_testbed/node_audio.py"] = "0" * 64
    elif change == "missing_link":
        codec["playback_observations"] = []
        host.store.save_audio(codec)
    elif change == "stale_link_time":
        codec["playback_observations"][0]["linked_at"] = run["created_at"]
        host.store.save_audio(codec)
    elif change == "later_run_playback":
        run["finished_at"] = codec["created_at"]
    elif change == "wrong_played_manifest":
        played["source_manifest"] = codec["source_manifest"]
        host.store.save_audio(played)
    elif change == "wrong_decoded_content":
        transfer = codec["codec_artifacts"]["decoded"]["transfer_id"]
        audio.artifacts.content(transfer).write_bytes(bytes(48000))
    elif change in {
        "stale_listening",
        "postdated_listening",
        "unknown_outcome",
        "null_checked_time",
    }:
        if change == "stale_listening":
            played["listening"]["recorded_at"] = run["created_at"]
        elif change == "postdated_listening":
            played["listening"]["recorded_at"] = "2099-01-01T00:00:00+00:00"
        elif change == "unknown_outcome":
            played["listening"]["heard"] = "unknown"
        else:
            played["listening"]["recorded_at"] = None
        host.store.save_audio(played)
    elif change == "codec_terminal":
        codec["codec_operations"]["decode"]["result"]["source_sha256"] = "0" * 64
        host.store.save_audio(codec)
    elif change == "playback_terminal":
        played["node_result"]["result"]["underflows"] = 1
        codec["playback_observations"][0]["node_result"] = played["node_result"]
        host.store.save_audio(played)
        host.store.save_audio(codec)
    elif change == "changed_wire":
        file = audio.directory / f"{play_id}.ndjson"
        wire = file.read_bytes()
        file.write_bytes(wire[:-1] + b" ")
    else:
        reference = case["reference_id"]
        (host.store.root / "audio" / f"{reference}.wav").unlink()
    view = project(host, run, case)
    assert view["status"] == "unavailable" and view["reason"]
    assert view["playback_id"] is None and view["listening"] is None
    assert view["hardware_qualified"] is False


def test_returns_only_allowlisted_observation_fields(saved):
    host, run, case = saved
    played = host.audio.listening(case["audio_jobs"]["playback"], "heard", "fixture")
    played["listening"]["unrelated"] = {"job": played["node_result"]}
    host.store.save_audio(played)
    result = project(host, run, case)
    assert result["status"] == "observed"
    assert set(result["listening"]) == {"heard", "notes", "recorded_at"}
