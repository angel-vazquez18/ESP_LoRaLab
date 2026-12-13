"""Exercise the MEM-01 C3 runner when host and device clocks advance differently."""

import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from lora_testbed import integration_execution, memory_matrix
from lora_testbed.hil_coordination import MEM01_CODEC_CASE_BUDGET_S
from lora_testbed.memory_observation_v2 import PERIOD_US
from lora_testbed.workload_assessment import MemoryEvidence, assess_memory

BINDING = {"role": "B", "device_id": "fixture-B", "boot_id": "boot-1", "connection_id": "usb-1"}
OBSERVATION_ID = "11111111-1111-4111-8111-111111111111"
WORKLOAD_ID = "22222222-2222-4222-8222-222222222222"
CLEANUP_US = 1_250_000
WINDOW_MS = 30_000
HEAP = {"free_bytes": 400_000, "minimum_free_bytes": 390_000, "largest_free_bytes": 390_000}
MEMORY = {"internal": HEAP, "psram": None, "allocation_failures": 0, "buffers": {}}


class RecoveryObservation:
    def __init__(self, device_rate, *, foreign_binding=False, foreign_observer=False):
        self.device_rate = device_rate
        self.foreign_binding = foreign_binding
        self.foreign_observer = foreign_observer
        self.host_s = 100.0
        self.cleanup_host_s = None
        self.stopped_uptime_us = None
        self.readbacks = 0

    def idle_status(self):
        elapsed_us = round((self.host_s - self.cleanup_host_s) * self.device_rate * 1_000_000)
        return {
            "state": "idle",
            "run_id": None,
            "operation_id": None,
            "security_ready": False,
            "uptime_us": CLEANUP_US + elapsed_us,
        }

    async def request(self, binding, name, **options):
        assert binding == BINDING
        if self.foreign_binding:
            raise ValueError("The bound connection changed")
        if name == "memory.status":
            return {
                "active": True,
                "observation_id": "foreign" if self.foreign_observer else OBSERVATION_ID,
            }
        assert name == "status.get"
        self.readbacks += 1
        return self.idle_status()

    def current(self, binding):
        assert binding == BINDING
        if self.foreign_binding:
            raise ValueError("The bound connection changed")

    async def start_memory(self, role, duration_ms):
        assert role == BINDING["role"]
        self.deadline_us = 1_000_000 + duration_ms * 1000
        return {"observation_id": OBSERVATION_ID}

    async def collect_memory(self, role, identifier, stop=False):
        assert role == BINDING["role"] and identifier == OBSERVATION_ID and stop
        if self.foreign_observer:
            raise ValueError("The current observation ID differs; no other observer was stopped")
        self.stopped_uptime_us = self.idle_status()["uptime_us"]
        points = [
            (1_000_000, "start", "idle", None),
            (1_100_000, "periodic", "idle", None),
            (1_200_000, "periodic", "idle", None),
            (1_210_000, "stage_entry", "encode", WORKLOAD_ID),
            (1_240_000, "stage_exit", "encode", WORKLOAD_ID),
            *(
                (taken_us, "periodic", "idle", None)
                for taken_us in range(1_300_000, self.stopped_uptime_us, PERIOD_US)
            ),
            (self.stopped_uptime_us, "stop", "idle", None),
        ]
        minima = {"internal_free_bytes": HEAP["free_bytes"], "psram_free_bytes": None}
        evidence = MemoryEvidence.model_validate(
            {
                "status": {
                    "active": False,
                    "observation_id": OBSERVATION_ID,
                    "started_us": points[0][0],
                    "deadline_us": self.deadline_us,
                    "stopped_us": self.stopped_uptime_us,
                    "stop_reason": "stop",
                    "deadline_overrun_us": 0,
                    "samples_taken": len(points),
                    "samples_dropped": 0,
                    "missed_periods": 0,
                    "measurement_minimum": minima,
                    "workload_minimum": None,
                },
                "events": [
                    {
                        "v": 2,
                        "kind": "event",
                        "device_id": BINDING["device_id"],
                        "boot_id": BINDING["boot_id"],
                        "node_role": role,
                        "event_seq": index,
                        "uptime_us": taken_us,
                        "run_id": None,
                        "name": "memory.sample",
                        "data": {
                            "observation_id": OBSERVATION_ID,
                            "sample_index": index,
                            "taken_us": taken_us,
                            "finished_us": taken_us,
                            "reason": reason,
                            "stage": stage,
                            "workload_id": workload,
                            "memory": MEMORY,
                            "known_buffers": [],
                            "known_requested_bytes": {"internal": 0, "psram": 0, "unknown": 0},
                            "aliases_omitted": 0,
                            "inventory_truncated": False,
                            "overlap_detected": False,
                            "untracked_allocations": True,
                            "measurement_minimum": minima,
                            "workload_minimum": None,
                            "samples_dropped": 0,
                            "missed_periods": 0,
                        },
                    }
                    for index, (taken_us, reason, stage, workload) in enumerate(points)
                ],
            }
        )
        return {
            "id": "fixture-evidence",
            "evidence_sha256": "fixture-evidence-sha256",
            "provenance": {"binding": BINDING},
            "assessments": {"memory": assess_memory(evidence)},
            "evidence": {"memory": evidence.model_dump()},
        }


def run_c3(monkeypatch, fixture, case):

    async def execute_audio(host, case, binding, emit):
        assert binding == BINDING
        fixture.cleanup_host_s = fixture.host_s
        emit({"audio_artifacts_restored": True, "audio_idle_status": fixture.idle_status()})
        return {
            "id": "fixture-encode",
            "action": "encode",
            "status": "completed",
            "physical_binding": binding,
            "sample_count": 24_000,
            "verified_codec_stage": True,
            "workload_command_ids": {"audio.encode": WORKLOAD_ID},
        }

    async def advance_host_clock(seconds):
        fixture.host_s += seconds
        await asyncio.sleep(0)

    async def run_case():
        monkeypatch.setattr(asyncio.get_running_loop(), "time", lambda: fixture.host_s)
        clock = SimpleNamespace(
            create_task=asyncio.create_task,
            shield=asyncio.shield,
            sleep=advance_host_clock,
            timeout=asyncio.timeout,
        )
        monkeypatch.setattr(integration_execution, "asyncio", clock)
        monkeypatch.setattr(memory_matrix, "asyncio", clock)
        monkeypatch.setattr(memory_matrix, "execute_local_audio", execute_audio)
        runner = integration_execution.IntegrationExecution(Mock())
        run = {"id": "fixture-run", "physical_bindings": {"B": BINDING}}
        host = SimpleNamespace(adapter=fixture, observations=fixture)
        async with asyncio.timeout(MEM01_CODEC_CASE_BUDGET_S):
            await runner.matrix_local_memory_audio(run, case, host)

    asyncio.run(run_case())


def encode_case():
    return {"id": "fixture-case", "role": "B", "variant": "encode", "observation_ms": WINDOW_MS}


@pytest.mark.parametrize(
    ("device_rate", "assessment"),
    [(1, "pass"), (0.95, "pass"), (0, "inconclusive")],
    ids=["normal", "under-advancing", "frozen"],
)
def test_c3_acquires_node_idle_window_or_preserves_partial_evidence(
    monkeypatch, device_rate, assessment
):
    fixture = RecoveryObservation(device_rate)
    case = encode_case()
    run_c3(monkeypatch, fixture, case)
    proof = case["measurements"]["B"]
    assert case["status"] == "completed" and case["cleanup_verified"]
    assert proof["assessment"] == "consistent" and proof["target_stage_complete"]
    assert case["assessment"] == assessment, proof["reasons"]
    assert proof["idle_recovery"]["passed"] is (assessment == "pass")
    elapsed_s = round(fixture.host_s - fixture.cleanup_host_s, 6)
    assert WINDOW_MS / 1000 <= elapsed_s <= WINDOW_MS / 1000 + 5.25
    assert fixture.readbacks >= 1
    if device_rate:
        assert fixture.stopped_uptime_us >= CLEANUP_US + WINDOW_MS * 1000
    else:
        assert fixture.stopped_uptime_us == CLEANUP_US
        assert proof["idle_recovery"]["reason"] == (
            "Samples after confirmed cleanup do not cover the requested idle window"
        )


@pytest.mark.parametrize(
    ("fault", "reason"),
    [
        ("foreign_binding", "The bound connection changed"),
        ("foreign_observer", "The bound memory observation changed"),
    ],
)
def test_c3_wait_for_idle_window_rejects_foreign_scope(monkeypatch, fault, reason):
    fixture = RecoveryObservation(1, **{fault: True})
    case = encode_case()
    with pytest.raises(ValueError, match=reason):
        run_c3(monkeypatch, fixture, case)
    assert fixture.stopped_uptime_us is None
    assert fixture.readbacks == 0
    assert not case.get("cleanup_verified")
