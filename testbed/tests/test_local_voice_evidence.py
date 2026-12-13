"""Exercise read-only evidence against exact saved isolated native operations."""

import asyncio
import hashlib
from copy import deepcopy

import pytest
from test_node_audio_host import AudioSerial
from test_node_control_native import native_library as native_library
from test_voice_matrix import add_reference

from lora_testbed import local_voice_evidence
from lora_testbed.host import Host
from lora_testbed.integration_matrices import MatrixRequest


@pytest.mark.parametrize(
    ("group", "files"),
    [
        ("C1", {"capture.wav"}),
        ("C2", {"capture.wav", "decoded.wav", "encoded.codec2"}),
        ("C3", {"source.wav", "decoded.wav", "encoded.codec2"}),
        ("C4", {"recovery.wav"}),
    ],
)
def test_voice01_report_binds_real_native_jobs_and_artifacts(
    tmp_path, native_library, group, files
):
    async def scenario():
        host = Host(tmp_path)
        node = host.physical["B"]
        node.opener = lambda _: AudioSerial(native_library)
        try:
            await node.connect("fixture-only-B")
            request = {
                "catalog_id": "VOICE-01",
                "groups": [group],
                "roles": ["B"],
                "repetitions": 1,
            }

            async def audio(action, **options):
                started = await host.audio_action("B", action, **options)
                async with asyncio.timeout(20):
                    await host.audio.task
                saved = host.audio.get(started["id"])
                assert saved["status"] == "completed", saved["error"]
                return saved

            if group in ("C1", "C2"):
                capture = await audio("capture")
                entry = {
                    "group": group,
                    "role": "B",
                    "utterance": 1,
                    "repetition": 1,
                    "capture": capture["id"],
                }
                artifact = capture["artifact_id"]
                if group == "C2":
                    codec = await audio("codec", artifact_id=artifact)
                    entry["codec"] = codec["id"]
                    artifact = codec["artifact_id"]
                play = await audio("play", artifact_id=artifact)
                entry["playback"] = play["id"]
                request["local_voice_evidence"] = [entry]
            elif group == "C3":
                request["voice_reference_ids"] = [add_reference(host, tmp_path, 24000)]

            started = await host.start_procedure_matrix(MatrixRequest(**request))
            async with asyncio.timeout(35):
                await host.procedures.task
            await node.close()
            saved = host.procedures.get(started["id"])
            case = next(row for row in saved["cases"] if row["status"] == "completed")
            entries = list(host.procedures.all_evidence(saved["id"], case_id=case["id"]))
            report, data = local_voice_evidence.project(
                host.audio, saved, case, evidence=entries, include_files=True
            )
            assert report["group"] == group and not report["hardware_qualified"]
            assert report["physical_binding"]["role"] == "B"
            assert report["instrument"] == {"sample_rate_hz": None, "onset_us": None}
            assert set(data) == files, report
            assert report["status"] == "available", report
            assert "listening" not in report
            for item in report["artifacts"]:
                exact = data[item["name"]]
                assert item["sha256"] == hashlib.sha256(exact).hexdigest()
                assert item["bytes"] == len(exact)
                if item["format"] == "wav":
                    assert exact.startswith(b"RIFF")
                else:
                    assert len(exact) == 1200
            metadata, empty = local_voice_evidence.project(
                host.audio, saved, case, evidence=entries
            )
            assert metadata == report and empty == {}
            assert host.procedures.get(saved["id"]) == saved

            by_name = {row["stage"]: row for row in report["stages"]}
            if group in ("C2", "C3"):
                for stage in ("encode", "decode"):
                    row = by_name[stage]
                    assert row["duration_us"] == row["finished_us"] - row["started_us"]
                    assert row["frames_completed"] == 150
                assert by_name["decode"]["memory"]["scope"] == "platform_heap_snapshots_not_peak"
            if group == "C4":
                stopped = by_name["controlled_cancel"]
                assert stopped["status"] == "cancelled"
                assert report["cancel_latency_ms"] is not None
                resources = report["resources"]
                assert resources["scope"] == "node_local_idle_status_snapshots_not_peak"
                assert resources["after"]["uptime_us"] > resources["before"]["uptime_us"]
                assert (
                    resources["after"]["memory"]["buffers"]["artifacts_reserved"]
                    == (resources["before"]["memory"]["buffers"]["artifacts_reserved"])
                )
                assert report["capture_quality"]["sample_count"] == 160
            else:
                playback = by_name["playback"]
                assert playback["samples_completed"] == 24000
                assert playback["sample_rate_hz"] == 8000
                assert playback["timing_scope"] == "node_audio_operation_v1"
                assert playback["time_basis"] == "node_monotonic_us"
                assert playback["duration_us"] == playback["finished_us"] - playback["started_us"]

            if group == "C1":
                damaged = host.audio.directory / f"{capture['id']}.ndjson"
                with damaged.open("ab") as stream:
                    stream.write(b"altered trace\n")
                degraded, removed = local_voice_evidence.project(
                    host.audio, saved, case, include_files=True
                )
                assert not removed and degraded["status"] == "partial"
                assert degraded["stages"][0]["duration_us"] is None
                foreign = deepcopy(saved)
                case_index = saved["cases"].index(case)
                foreign_case = foreign["cases"][case_index]
                foreign_case["measurements"]["physical_binding"]["boot_id"] = "wrong-boot"
                invalid, files_after_break = local_voice_evidence.project(
                    host.audio, foreign, foreign_case, include_files=True
                )
                assert not files_after_break and invalid["status"] == "unavailable"
        finally:
            await host.close()

    asyncio.run(scenario())
