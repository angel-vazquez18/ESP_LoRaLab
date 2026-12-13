"""Validate local instrument retention without a physical or instrument session."""

import asyncio
import json
from copy import deepcopy
from hashlib import sha256
from uuid import uuid4

import pytest
from test_node_audio_host import AudioSerial
from test_node_control_native import native_library as native_library

from lora_testbed.host import Host
from lora_testbed.integration_matrices import MatrixRequest
from lora_testbed.local_voice_instrument import MAX_TRACE_BYTES, TraceMetadata, validate

TRACE = b"scope_time_us,input_edge\n1000,1\n1125,1\n"
STAMP = "2026-12-11T02:00:"


class SavedAudio:
    def __init__(self, directory, record):
        self.directory, self.record = directory, record

    def get(self, identifier):
        if identifier != self.record["id"]:
            raise ValueError("Unknown saved audio operation")
        return self.record


def saved(tmp_path, group="C1", phase="capture_input"):
    binding = {
        "role": "A",
        "device_id": "esp-001122334455",
        "boot_id": "esp-001122334455:7",
        "connection_id": str(uuid4()),
    }
    job_id, operation_id, artifact_id = (str(uuid4()) for _ in range(3))
    action = "capture" if phase == "capture_input" else "play"
    if group == "C4":
        label = "recovery_capture" if phase == "capture_input" else "recovery_playback"
        count = 160
    else:
        label = "capture" if phase == "capture_input" else "playback"
        count = 24000
    terminal = {
        "operation_id": operation_id,
        "status": "completed",
        "error": None,
        "result": {
            "kind": f"audio.{action}",
            "artifact_id": artifact_id,
            "sample_rate_hz": 8000,
            "samples_completed": count,
            "samples_requested": count,
            "dma_completed": True,
            "underflows": 0,
        },
    }
    trace_wire = (
        json.dumps(
            {
                "direction": "node_event",
                "record": {
                    "name": "operation.result",
                    "device_id": binding["device_id"],
                    "boot_id": binding["boot_id"],
                    "node_role": binding["role"],
                    "data": terminal,
                },
            }
        )
        + "\n"
    ).encode()
    (tmp_path / f"{job_id}.ndjson").write_bytes(trace_wire)
    job = {
        **binding,
        "id": job_id,
        "sample_count": count,
        "action": action,
        "operation_id": operation_id,
        "artifact_id": artifact_id,
        "status": "completed",
        "cleanup_details": {"confirmed": True},
        "physical_binding": binding,
        "identity": binding,
        "node_result": terminal,
        "created_at": STAMP + "01+00:00",
        "finished_at": STAMP + "05+00:00",
        "wire_bytes": len(trace_wire),
        "evidence_sha256": sha256(trace_wire).hexdigest(),
    }
    case = {
        "id": f"VOICE-01-001-{group}-fixture",
        "role": binding["role"],
        "group": group,
        "status": "completed",
        "cleanup_verified": True,
        "measurements": {},
    }
    run = {
        "id": str(uuid4()),
        "catalog_id": "VOICE-01",
        "finished_at": STAMP + "10+00:00",
        "cases": [case],
        "physical_bindings": {},
        "hardware_validated": False,
    }
    if group in ("C1", "C2"):
        case["capture_evidence"] = {label: job_id}
        case["measurements"] = {"physical_binding": binding, "jobs": {action: job_id}}
    else:
        case["audio_jobs"] = {label: job_id}
        case["measurements"] = {"jobs": {label: job_id}}
        run["physical_bindings"]["A"] = binding
    metadata = {
        "run_id": run["id"],
        "case_id": case["id"],
        **binding,
        "job_id": job_id,
        "operation_id": operation_id,
        "phase": phase,
        "sample_rate_hz": 7999.25,
        "observed_start_utc": STAMP + "02Z",
        "observed_end_utc": STAMP + "04Z",
        "attended": {
            "operator_reference": "fixture-operator",
            "approval_reference": "fixture-window",
            "window_start_utc": STAMP + "00Z",
            "window_end_utc": STAMP + "09Z",
        },
        "trace_format": "csv",
        "trace_sha256": sha256(TRACE).hexdigest(),
        "trace_bytes": len(TRACE),
        "retain_raw": True,
    }
    return run, case, SavedAudio(tmp_path, job), metadata


@pytest.mark.parametrize(
    ("group", "phase"),
    [
        ("C1", "capture_input"),
        ("C1", "playback_output"),
        ("C2", "capture_input"),
        ("C2", "playback_output"),
        ("C3", "playback_output"),
        ("C4", "capture_input"),
        ("C4", "playback_output"),
    ],
)
def test_saved_case_phase_bound_and_receipt_is_deterministic(tmp_path, group, phase):
    run, case, audio, metadata = saved(tmp_path, group, phase)
    before = deepcopy((run, case, audio.record, metadata))
    receipt, files = validate(run, case, audio, metadata, TRACE)
    assert files == {"sample-rate-trace.csv": TRACE}
    assert receipt["file"] == {
        "name": "sample-rate-trace.csv",
        "bytes": len(TRACE),
        "sha256": sha256(TRACE).hexdigest(),
    }
    equivalent = metadata | {"observed_start_utc": "2026-12-10T21:00:02-05:00"}
    assert validate(run, case, audio, TraceMetadata.model_validate(equivalent), TRACE)[0] == receipt
    assert receipt["sample_rate_reported_by_device_hz"] == 8000
    assert receipt["metadata"]["sample_rate_hz"] == 7999.25
    assert receipt["raw_retention"] == "private_case_sidecar"
    assert not receipt["truth_verified"] and not receipt["hardware_qualified"]
    assert not receipt["physical_authorization_verified"]
    assert (run, case, audio.record, metadata) == before


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("run_id", "aab50fca-0b30-4973-9b8e-b437e554113d"),
        ("case_id", "VOICE-01-003-C1-fixture"),
        ("device_id", "esp-998877665544"),
        ("boot_id", "esp-001122334455:8"),
        ("role", "B"),
        ("connection_id", "aab50fca-0b30-4973-9b8e-b437e554113d"),
        ("job_id", "aab50fca-0b30-4973-9b8e-b437e554113d"),
        ("operation_id", "aab50fca-0b30-4973-9b8e-b437e554113d"),
        ("phase", "playback_output"),
        (
            "observed_start_utc",
            STAMP + "00Z",
        ),  # Within the attended window, outside this audio job.
        ("observed_start_utc", STAMP + "02"),  # No time zone.
        ("observed_end_utc", STAMP + "14Z"),
        ("retain_raw", 1),
        ("retain_raw", False),
        ("sample_rate_hz", float("nan")),
        ("trace_bytes", MAX_TRACE_BYTES + 1),
        ("trace_sha256", "0" * 64),
        ("filename", "../../arbitrary"),
    ],
)
def test_closed_boundary_rejects_mismatch(tmp_path, field, value):
    run, case, audio, metadata = saved(tmp_path)
    with pytest.raises(ValueError):
        validate(run, case, audio, metadata | {field: value}, TRACE)


def test_rejects_case_operation_reuse_and_invalid_native_trace(tmp_path):
    run, case, audio, metadata = saved(tmp_path)
    foreign = deepcopy(case)
    foreign["id"] = "VOICE-01-002-C1-fixture"
    run["cases"].append(foreign)
    with pytest.raises(ValueError, match="exact saved case"):
        validate(run, case, audio, metadata, TRACE)
    run["cases"].remove(foreign)
    audio.record["evidence_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="trace provenance"):
        validate(run, case, audio, metadata, TRACE)


@pytest.mark.parametrize("bad", [b" \t", b"scope,\x00", b"\xff"])
def test_rejects_opaque_or_empty_trace_even_with_matching_digest(tmp_path, bad):
    run, case, audio, metadata = saved(tmp_path)
    with pytest.raises(ValueError, match="text"):
        validate(
            run,
            case,
            audio,
            metadata | {"trace_sha256": sha256(bad).hexdigest(), "trace_bytes": len(bad)},
            bad,
        )


def test_reference_playback_cannot_be_labeled_as_a_local_capture(tmp_path):
    run, case, audio, metadata = saved(tmp_path, "C3", "playback_output")
    with pytest.raises(ValueError, match="exact saved case"):
        validate(run, case, audio, metadata | {"phase": "capture_input"}, TRACE)


def test_binds_real_saved_terminal_in_isolated_native_workflow(tmp_path, native_library):
    async def scenario():
        host = Host(tmp_path)
        node = host.physical["A"]
        node.opener = lambda _: AudioSerial(native_library)
        try:
            await node.connect("fixture-only-A")
            capture = await host.audio_action("A", "capture")
            async with asyncio.timeout(15):
                await host.audio.task
            capture = host.audio.get(capture["id"])
            play = await host.audio_action("A", "play", artifact_id=capture["artifact_id"])
            async with asyncio.timeout(15):
                await host.audio.task
            spec = MatrixRequest(
                catalog_id="VOICE-01",
                groups=["C1"],
                roles=["A"],
                repetitions=1,
                local_voice_evidence=[
                    {
                        "group": "C1",
                        "role": "A",
                        "utterance": 1,
                        "repetition": 1,
                        "capture": capture["id"],
                        "playback": play["id"],
                    }
                ],
            )
            started = await host.start_procedure_matrix(spec)
            async with asyncio.timeout(10):
                await host.procedures.task
            run = host.procedures.get(started["id"])
            case = next(row for row in run["cases"] if row["status"] == "completed")
            await node.close()
            metadata = {
                **capture["physical_binding"],
                "run_id": run["id"],
                "case_id": case["id"],
                "job_id": capture["id"],
                "operation_id": capture["operation_id"],
                "phase": "capture_input",
                "observed_start_utc": capture["created_at"],
                "observed_end_utc": capture["finished_at"],
                "attended": {
                    "operator_reference": "fixture",
                    "approval_reference": "fixture",
                    "window_start_utc": capture["created_at"],
                    "window_end_utc": capture["finished_at"],
                },
                "sample_rate_hz": 7999.25,
                "trace_format": "text",
                "trace_bytes": len(TRACE),
                "trace_sha256": sha256(TRACE).hexdigest(),
                "retain_raw": True,
            }
            receipt, files = validate(run, case, host.audio, metadata, TRACE)
            assert receipt["sample_rate_reported_by_device_hz"] == 8000
            assert not receipt["hardware_qualified"]
            assert files == {"sample-rate-trace.txt": TRACE}
            assert host.procedures.get(started["id"]) == run
        finally:
            await host.close()

    asyncio.run(scenario())
