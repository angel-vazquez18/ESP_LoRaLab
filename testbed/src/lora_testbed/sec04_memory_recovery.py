"""Collect and assess matched idle controls within the managed SEC-04 matrix."""

import asyncio
import hashlib
import io
import json
from datetime import datetime, timedelta
from itertools import product
from time import monotonic_ns
from uuid import UUID
from zipfile import ZipFile

from . import crypto_benchmark_v2
from .hil_coordination import read_private_bytes
from .v2 import Capabilities

ROLES = ("A", "B")
CASES = tuple(product(ROLES, (16, 64, 160, 199), range(1, 4)))
CASE_CUTOFF_S = 30
WORK_BUDGET_S = 65 * 60
PREFLIGHT_MAX_S = 5 * 60
CLEANUP_RESERVE_S = 10 * 60
BASELINE_OFFSETS = tuple(range(0, 91, 15))
RECOVERY_OFFSETS = (10, 30, 60)
STATUS_TIMEOUT_S = 2
# Worst case for the matched and active windows, status and the final extension.
MINIMUM_COLLECTION_S = (
    len(CASES) * (2 * CASE_CUTOFF_S + RECOVERY_OFFSETS[-1] + 2 * STATUS_TIMEOUT_S)
    + BASELINE_OFFSETS[-1]
    + 300
    + 2 * STATUS_TIMEOUT_S
)
NS = 10**9
IDENTITY_FIELDS = ("device_id", "firmware_build_id", "board_manifest_hash", "schema_sha256")
CONNECTION_FIELDS = ("boot_id", "connection_id", "port")
RECOVERY_COUNTERS = ("internal_free_bytes", "internal_largest_free_bytes")
COUNTERS = (*RECOVERY_COUNTERS, "psram_free_bytes")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def document_digest(document):
    return digest(json.dumps(document, sort_keys=True, separators=(",", ":")).encode())


def case_key(ordinal, size):
    return f"SEC-04-{ordinal:03d}-C1-bytes_{size}"


def load_schedule(root, schedule_sha256, index_sha256):
    """Reconcile the pinned private schedule with the original index and child records."""

    def checked(name, expected):
        raw = read_private_bytes(root / name)
        if digest(raw) != expected:
            raise ValueError(f"SEC-04 original evidence digest mismatch: {name}")
        return raw

    schedule = json.loads(checked("matched-idle-schedule.json", schedule_sha256))
    index = json.loads(checked("acquisition-index.json", index_sha256))
    prior_run = index["run_id"]
    archive_sha = index["archive_sha256"]
    if (
        str(UUID(prior_run)) != prior_run
        or index["outcome"] != "completed"
        or index["assessment"] != "pass"
        or index["planned_cases"] != len(CASES)
        or index["passed_cases"] != len(CASES)
        or schedule["source_procedure_run_id"] != prior_run
        or schedule["source_procedure_archive_sha256"] != archive_sha
        or schedule["case_count"] != len(CASES)
        or schedule["case_wall_cutoff_s"] != CASE_CUTOFF_S
    ):
        raise ValueError("SEC-04 original matrix or schedule identity changed")
    with ZipFile(io.BytesIO(checked("procedure.zip", archive_sha))) as archive:
        if digest(archive.read("evidence.jsonl")) != schedule["source_original_evidence_sha256"]:
            raise ValueError("SEC-04 original procedure observation digest mismatch")
    checked("memory-recovery.json", schedule["source_memory_recovery_sha256"])

    rows = []
    for ordinal, ((role, size, repetition), row, child) in enumerate(
        zip(CASES, schedule["schedule"], index["diagnostics"], strict=True), 1
    ):
        key = case_key(ordinal, size)
        duration = row["previous_child_wall_elapsed_ms"]
        previous = row["previous_diagnostic_run_id"]
        filename = f"diagnostic-{previous}.json"
        if (
            (row["ordinal"], row["role"], row["payload_bytes"], row["repetition"])
            != (ordinal, role, size, repetition)
            or row["case_id"] != key
            or row["previous_run_id"] != prior_run
            or row["matched_idle_control"]["window_target_ms"] != duration
            or type(duration) is not int
            or not 0 < duration < CASE_CUTOFF_S * 1000
            or str(UUID(previous)) != previous
            or child["case"] != key
            or child["file"] != filename
        ):
            raise ValueError(f"SEC-04 original schedule does not match {key}")
        job = json.loads(checked(filename, child["sha256"]))["job"]
        elapsed_us = (
            datetime.fromisoformat(job["finished_at"]) - datetime.fromisoformat(job["created_at"])
        ) // timedelta(microseconds=1)
        if (
            job["id"] != previous
            or job["role"] != role
            or any(job["identity"][key] != index["nodes"][role][key] for key in IDENTITY_FIELDS)
            or job["status"] != "completed"
            or job["cleanup"]["confirmed"] is not True
            or job["arguments"]["payload_bytes"] != size
            or job["arguments"]["iterations"] != 1000
            or (elapsed_us + 500) // 1000 != duration
        ):
            raise ValueError(f"SEC-04 original diagnostic does not match {key}")
        rows.append(
            {
                "case_id": key,
                "control_ms": duration,
                "previous_diagnostic_run_id": previous,
                "previous_diagnostic_sha256": child["sha256"],
            }
        )
    if len({row["previous_diagnostic_run_id"] for row in rows}) != len(CASES):
        raise ValueError("SEC-04 original diagnostic identities are not distinct")
    return {
        "schedule_sha256": schedule_sha256,
        "original_evidence_index_sha256": index_sha256,
        "original_archive_sha256": archive_sha,
        "original_run_id": prior_run,
        "rows": rows,
    }, index["nodes"]


def heap_counters(status):
    memory = status["memory"]
    return {
        "internal_free_bytes": memory["internal"]["free_bytes"],
        "internal_largest_free_bytes": memory["internal"]["largest_free_bytes"],
        "psram_free_bytes": memory["psram"]["free_bytes"],
    }


def verify_timing_custody(evidence, binding, expected_id, previous_ids):
    job = evidence["job"]
    records = evidence["operation_events"] or []
    if (
        job["id"] != expected_id
        or job["id"] in previous_ids
        or job["physical_binding"] != binding
        or any(
            event["run_id"] is not None
            or event["device_id"] != binding["device_id"]
            or event["boot_id"] != binding["boot_id"]
            or event["node_role"] != binding["role"]
            or event["data"]["operation_id"] != job["operation_id"]
            for event in records
            if event["name"] in ("crypto.benchmark", "operation.result")
        )
    ):
        raise ValueError("SEC-04 timing pages do not match the fresh bound local diagnostic")
    return document_digest(records)


def controls_delta(before, after):
    return {
        role: {
            name: value - before[role]["heap"][name] for name, value in after[role]["heap"].items()
        }
        for role in ROLES
    }


class Study:
    def __init__(
        self, ledger, run, adapter, guard, plan, *, clock=monotonic_ns, sleep=asyncio.sleep
    ):
        self.ledger, self.run, self.adapter, self.guard = ledger, run, adapter, guard
        self.plan, self.clock, self.sleep = plan, clock, sleep
        self.diagnostic_ids = {row["previous_diagnostic_run_id"] for row in plan["rows"]}
        self.previous_uptime = {}
        self.completed_operations = {}
        self.serial_errors = {}
        self.configuration = {}
        self.envelope = {}
        self.recovered = True
        self.state = {
            "status": "collecting",
            "assessment": "not_assessed",
            "hardware_qualified": False,
            "plan": plan,
        }
        run["sec04_memory_recovery"] = self.state
        if [case["id"] for case in run["cases"]] != [row["case_id"] for row in plan["rows"]]:
            raise ValueError("SEC-04 approved matched control order changed")
        if any(
            run["physical_bindings"][role]["connection_id"] != plan["nodes"][role]["connection_id"]
            for role in ROLES
        ):
            raise ValueError("SEC-04 connection changed before matrix admission")
        self.check_connections()

    def record(self, case_id, **document):
        run_id = self.run["id"]
        self.ledger.append(run_id, case_id or run_id, {"sec04_memory_recovery": document})

    def check_connections(self, *, cleanup=False):
        if cleanup:
            self.guard.check_cleanup()
        else:
            self.guard()
        for role in ROLES:
            node = self.adapter.current(self.run["physical_bindings"][role])
            wanted = self.plan["nodes"][role]
            if (
                node.control_transport() != "native_usb"
                or node.port != wanted["port"]
                or node.wire_profile != "node_control"
                or node.rf_run_id is not None
                or any(
                    getattr(node.identity, key) != wanted[key]
                    for key in (*IDENTITY_FIELDS, "boot_id")
                )
            ):
                raise ValueError(f"SEC-04 node {role} identity, transport or RF ownership changed")
            if (counts := (node.event_gaps, node.framing_errors)) != self.serial_errors.setdefault(
                role, counts
            ):
                raise ValueError(f"SEC-04 node {role} serial evidence was lost")

    async def wait_until(self, target, *, cleanup=False):
        self.check_connections(cleanup=cleanup)
        while self.clock() < target:
            await self.sleep(min(0.5, (target - self.clock()) / NS))
            self.check_connections(cleanup=cleanup)

    async def supervise(self, diagnostic):
        """Check the managed lease and both physical bindings while the child runs."""
        while not diagnostic.done():
            self.check_connections()
            await asyncio.wait({diagnostic}, timeout=0.5)
        return diagnostic.result()

    def outside(self, observation):
        return {
            role: [
                name
                for name in COUNTERS
                if not (
                    self.envelope[role][name][0]
                    <= observation[role]["heap"][name]
                    <= self.envelope[role][name][1]
                )
            ]
            for role in ROLES
        }

    async def sample(
        self, phase, offset, anchor, case_id=None, completed_role=None, *, cleanup=False
    ):
        target = anchor + round(offset * NS)
        await self.wait_until(target, cleanup=cleanup)
        if self.clock() >= target + STATUS_TIMEOUT_S * NS:
            raise TimeoutError(f"SEC-04 missed {phase} status deadline")
        observations = {}

        async def sample_role(role, group):
            binding = self.run["physical_bindings"][role]

            trace_hashes = []

            def trace(document):
                trace_hashes.append(document_digest(document))
                self.record(
                    case_id,
                    phase=phase,
                    offset_s=offset,
                    role=role,
                    binding=binding,
                    host_monotonic_ns=self.clock(),
                    wire=document,
                )

            async with asyncio.timeout_at(group):
                status = await self.adapter.request(
                    binding,
                    "status.get",
                    retries=0,
                    timeout=STATUS_TIMEOUT_S,
                    on_record=trace,
                )
            observed = self.clock()
            observation = {
                "binding": binding,
                "scheduled_host_monotonic_ns": target,
                "host_monotonic_ns": observed,
                "status": status,
                "wire_record_sha256": trace_hashes,
            }
            self.record(case_id, phase=phase, offset_s=offset, role=role, **observation)
            observations[role] = observation | {"heap": heap_counters(status)}

        deadline = (
            asyncio.get_running_loop().time() + (target + STATUS_TIMEOUT_S * NS - self.clock()) / NS
        )
        # TaskGroup waits for both requests, including when either role is rejected.
        async with asyncio.TaskGroup() as group:
            for role in ROLES:
                group.create_task(sample_role(role, deadline))
        self.check_connections(cleanup=cleanup)
        for role in ROLES:
            status = observations[role]["status"]
            self.verify_status(role, status, completed_role == role, cleanup=cleanup)
        if self.envelope:
            outside = self.outside(observations)
            if any(outside.values()):
                self.record(case_id, phase=phase, offset_s=offset, outside_sealed_envelope=outside)
        return observations

    def verify_status(self, role, status, completed, *, cleanup=False):
        memory = status["memory"]
        if (
            status["node_role"] != role
            or status["state"] != "idle"
            or status["run_id"] is not None
            or status["operation_id"] is not None
            or status["security_ready"] is not False
            or status["telemetry_drops"] != 0
            or status["traffic"].get("reply_drops") != 0
            or status["memory"]["allocation_failures"] != 0
            or any(
                memory["buffers"].get(name) != 0 for name in ("diagnostic", "artifacts_reserved")
            )
            or status["uptime_us"] <= self.previous_uptime.get(role, -1)
        ):
            raise ValueError(f"SEC-04 node {role} lacks healthy, advancing unkeyed idle status")
        self.previous_uptime[role] = status["uptime_us"]
        count = status["traffic"]["completed_operations"]
        if not cleanup and count != self.completed_operations.get(role, count) + completed:
            raise ValueError(f"SEC-04 node {role} unexpected operation count")
        self.completed_operations[role] = count
        config = {key: status[key] for key in ("radio", "link", "config_revision")}
        if config != self.configuration.setdefault(role, config):
            raise ValueError(f"SEC-04 node {role} configuration drift")
        node = self.adapter.current(self.run["physical_bindings"][role])
        crypto_benchmark_v2.require_capability(
            node.identity.capabilities,
            Capabilities.model_validate(status["capability_availability"]),
        )

    async def baseline(self):
        self.guard(BASELINE_OFFSETS[-1] + STATUS_TIMEOUT_S)
        anchor = self.clock()
        observations = [
            await self.sample("initial_baseline", offset, anchor) for offset in BASELINE_OFFSETS
        ]
        self.envelope = {
            role: {
                name: [
                    min(obs[role]["heap"][name] for obs in observations),
                    max(obs[role]["heap"][name] for obs in observations),
                ]
                for name in COUNTERS
            }
            for role in ROLES
        }
        sealed = {
            "binding": self.run["physical_bindings"],
            "envelope": self.envelope,
            "baseline_sha256": document_digest(observations),
            "schedule_sha256": self.plan["schedule_sha256"],
        }
        self.state["seal"] = {**sealed, "sha256": document_digest(sealed)}
        self.record(None, sealed_baseline=self.state["seal"])
        self.ledger.save(self.run)

    async def before(self, case):
        self.guard(2 * CASE_CUTOFF_S + RECOVERY_OFFSETS[-1] + STATUS_TIMEOUT_S)
        key = case["id"]
        row = self.plan["rows"][case["index"]]
        duration = row["control_ms"] / 1000
        async with asyncio.timeout(CASE_CUTOFF_S):
            anchor = self.clock()
            control = [
                await self.sample("matched_idle_control", offset, anchor, key)
                for offset in (0, duration / 2, duration)
            ]
        before = await self.sample("before_dispatch", 0, self.clock(), key)
        self.guard(CASE_CUTOFF_S + RECOVERY_OFFSETS[-1] + STATUS_TIMEOUT_S)
        self.record(
            key,
            matched_control_duration_ms=row["control_ms"],
            matched_control_delta=controls_delta(control[0], control[-1]),
            previous_diagnostic_run_id=row["previous_diagnostic_run_id"],
        )
        return before

    async def after(self, case, before, terminal_ns, immediate):
        key = case["id"]
        recovery = [
            await self.sample("active_recovery", offset, terminal_ns, key)
            for offset in RECOVERY_OFFSETS
        ]
        outside = self.outside(recovery[-1])
        recovered = not any(counter in outside[case["role"]] for counter in RECOVERY_COUNTERS)
        self.recovered = self.recovered and recovered
        self.state["last_case_outside_envelope"] = any(outside.values())
        case["memory_recovery"] = {
            "assessment": "pass" if recovered else "inconclusive",
            "immediate_delta": controls_delta(before, immediate),
            "sixty_second_delta": controls_delta(before, recovery[-1]),
            "outside_sealed_envelope": outside,
        }
        self.record(key, case_assessment=case["memory_recovery"])

    async def final(self):
        extended = self.state["last_case_outside_envelope"]
        offsets = tuple(range(0, 301, 15)) if extended else BASELINE_OFFSETS
        self.guard(offsets[-1] + STATUS_TIMEOUT_S)
        anchor = self.clock()
        observations = [await self.sample("final_baseline", offset, anchor) for offset in offsets]
        final_within_envelope = not any(
            any(self.outside(observation).values()) for observation in observations
        )
        self.state.update(
            status="completed",
            assessment="pass" if self.recovered and final_within_envelope else "inconclusive",
            final_idle_within_envelope=final_within_envelope,
            final_idle_extended=extended,
        )
        self.record(
            None,
            final_assessment={
                key: self.state[key]
                for key in (
                    "status",
                    "assessment",
                    "final_idle_within_envelope",
                    "final_idle_extended",
                )
            },
        )

    async def closeout(self):
        try:
            self.guard.check_cleanup(STATUS_TIMEOUT_S)
            await self.sample("closeout", 0, self.clock(), cleanup=True)
        except Exception as exc:
            cleanup = {"confirmed": False, "error": describe_error(exc)}
        else:
            cleanup = {"confirmed": True}
        self.state["cleanup"] = cleanup
        self.record(None, cleanup=cleanup)


def describe_error(error):
    if isinstance(error, BaseExceptionGroup):
        return "; ".join(describe_error(exc) for exc in error.exceptions)
    return str(error) or type(error).__name__
