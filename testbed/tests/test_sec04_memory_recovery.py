"""Verify the matched SEC-04 collector with isolated clocks and saved evidence."""

import asyncio
import io
import json
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID
from zipfile import ZipFile

import pytest
from test_node_control_native import native_library as native_library

from lora_testbed import crypto_benchmark_v2
from lora_testbed import sec04_memory_recovery as recovery
from lora_testbed.hil_coordination import ManagedCaseGuard
from lora_testbed.integration_matrices import MatrixRequest, compile_matrix
from lora_testbed.v2 import Capabilities


def case_plan():
    return compile_matrix(MatrixRequest(catalog_id="SEC-04"))["cases"]


def write_fixture(root, name, payload):
    path = root / name
    data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    path.write_bytes(data)
    path.chmod(0o600)
    return recovery.digest(data)


def historical_source(root):
    original_run = str(UUID(int=1))
    nodes = {
        role: {field: f"{field}-{role}" for field in recovery.IDENTITY_FIELDS}
        for role in recovery.ROLES
    }
    source = b'{"historical":"status"}\n'
    archive = io.BytesIO()
    with ZipFile(archive, "w") as output:
        output.writestr("evidence.jsonl", source)
    archive_sha = write_fixture(root, "procedure.zip", archive.getvalue())
    recovery_sha = write_fixture(root, "memory-recovery.json", {})
    index = {
        "run_id": original_run,
        "nodes": nodes,
        "outcome": "completed",
        "assessment": "pass",
        "planned_cases": 24,
        "passed_cases": 24,
        "archive_sha256": archive_sha,
        "diagnostics": [],
    }
    schedule = {
        "source_procedure_run_id": original_run,
        "source_procedure_archive_sha256": archive_sha,
        "source_original_evidence_sha256": recovery.digest(source),
        "source_memory_recovery_sha256": recovery_sha,
        "case_count": 24,
        "case_wall_cutoff_s": 30,
        "schedule": [],
    }
    start = datetime(2026, 12, 11, tzinfo=UTC)
    for ordinal, case in enumerate(case_plan(), 1):
        diagnostic_id = str(UUID(int=ordinal + 1))
        filename = f"diagnostic-{diagnostic_id}.json"
        duration = 11000 + ordinal
        job = {
            "id": diagnostic_id,
            "role": case["role"],
            "identity": nodes[case["role"]],
            "status": "completed",
            "cleanup": {"confirmed": True},
            "arguments": {"payload_bytes": case["message_bytes"], "iterations": 1000},
            "created_at": start.isoformat(),
            "finished_at": (start + timedelta(milliseconds=duration)).isoformat(),
        }
        index["diagnostics"].append(
            {
                "case": case["id"],
                "file": filename,
                "sha256": write_fixture(root, filename, {"job": job}),
            }
        )
        schedule["schedule"].append(
            {
                "ordinal": ordinal,
                "role": case["role"],
                "payload_bytes": case["message_bytes"],
                "repetition": case["repetition"],
                "case_id": case["id"],
                "previous_run_id": original_run,
                "previous_diagnostic_run_id": diagnostic_id,
                "previous_child_wall_elapsed_ms": duration,
                "matched_idle_control": {"window_target_ms": duration},
            }
        )
    return schedule, index


def test_schedule_binds_authorized_bytes_order_and_original_child_durations(tmp_path):
    schedule, index = historical_source(tmp_path)
    index_sha = write_fixture(tmp_path, "acquisition-index.json", index)
    schedule_sha = write_fixture(tmp_path, "matched-idle-schedule.json", schedule)
    plan, nodes = recovery.load_schedule(tmp_path, schedule_sha, index_sha)
    assert [row["control_ms"] for row in plan["rows"]] == list(range(11001, 11025))
    assert nodes == index["nodes"]
    assert plan["original_run_id"] == index["run_id"]

    first = schedule["schedule"][0]
    first["previous_child_wall_elapsed_ms"] = first["matched_idle_control"]["window_target_ms"] = 10
    changed_sha = write_fixture(tmp_path, "matched-idle-schedule.json", schedule)
    with pytest.raises(ValueError, match="digest mismatch"):
        recovery.load_schedule(tmp_path, schedule_sha, index_sha)
    with pytest.raises(ValueError, match="original diagnostic does not match SEC-04-001"):
        recovery.load_schedule(tmp_path, changed_sha, index_sha)


class Clock:
    ns = 0

    def read(self):
        return self.ns

    async def sleep(self, seconds):
        self.ns += round(seconds * recovery.NS)
        await asyncio.sleep(0)


class StatusAdapter:
    def __init__(self, nodes, clock):
        self.nodes, self.clock = nodes, clock
        self.status = {}
        for role in recovery.ROLES:
            self.status[role] = {
                "node_role": role,
                "state": "idle",
                "run_id": None,
                "operation_id": None,
                "uptime_us": 0,
                "security_ready": False,
                "config_revision": 0,
                "radio": None,
                "link": None,
                "telemetry_drops": 0,
                "capability_availability": nodes[role].identity.capabilities,
                "traffic": {"reply_drops": 0, "completed_operations": 0},
                "memory": {
                    "allocation_failures": 0,
                    "internal": {
                        "free_bytes": 1000,
                        "largest_free_bytes": 750,
                        "minimum_free_bytes": 900,
                    },
                    "psram": {"free_bytes": 2000, "minimum_free_bytes": 2000},
                    "buffers": {"diagnostic": 0, "artifacts_reserved": 0},
                },
            }

    def current(self, binding):
        node = self.nodes[binding["role"]]
        if node.connection_id != binding["connection_id"]:
            raise ValueError("Connection changed")
        return node

    async def request(self, binding, name, *, on_record, timeout, retries):
        assert name == "status.get" and retries == 0 and timeout == recovery.STATUS_TIMEOUT_S
        role = binding["role"]
        self.current(binding)
        status = self.status[role]
        status["uptime_us"] = max(status["uptime_us"] + 1, self.clock.read() // 1000)
        # The real adapter returns a dictionary and records a correlated command and reply.
        on_record({"direction": "host_to_node", "record": {"name": name}})
        reply = deepcopy(status)
        reply["capability_availability"] = reply["capability_availability"].model_dump()
        on_record({"direction": "node_to_host", "record": {"result": reply}})
        return reply


def make_collector():
    clock = Clock()
    cases = case_plan()
    plan = {
        "schedule_sha256": "a" * 64,
        "nodes": {
            role: {
                field: f"{field}-{role}"
                for field in (
                    *recovery.IDENTITY_FIELDS,
                    *recovery.CONNECTION_FIELDS,
                )
            }
            for role in recovery.ROLES
        },
        "rows": [
            {
                "case_id": case["id"],
                "control_ms": 11000 + ordinal,
                "previous_diagnostic_run_id": str(UUID(int=ordinal + 1)),
            }
            for ordinal, case in enumerate(cases, 1)
        ],
    }
    run = {
        "id": "fixture-study",
        "cases": cases,
        "physical_bindings": {
            role: {"role": role}
            | {
                key: node[key]
                for key in (
                    "device_id",
                    "boot_id",
                    "connection_id",
                )
            }
            for role, node in plan["nodes"].items()
        },
    }
    capability = Capabilities(
        resource_limits={
            "diag_kinds": ["crypto_benchmark"],
            "crypto_benchmark": {
                "profile": crypto_benchmark_v2.PROFILE,
                "schema_sha256": crypto_benchmark_v2.schema_digest(),
                "vector_sha256": crypto_benchmark_v2.vector_digest(),
                "max_iterations": 10000,
                "warmup_operations": 50,
                "page_samples": 16,
            },
        }
    )
    nodes = {
        role: SimpleNamespace(
            **expected,
            control_transport=lambda: "native_usb",
            wire_profile="node_control",
            rf_run_id=None,
            event_gaps=0,
            framing_errors=0,
            identity=SimpleNamespace(**expected, capabilities=capability),
        )
        for role, expected in plan["nodes"].items()
    }
    raw = []
    ledger = SimpleNamespace(
        append=lambda _, case_id, row: raw.append((case_id, row["sec04_memory_recovery"])),
        save=lambda run: None,
    )
    lease = {"active": True}

    def guard(duration=0, *, cleanup=False):
        if not lease["active"]:
            raise RuntimeError("Managed lease expired")

    adapter = StatusAdapter(nodes, clock)
    study = recovery.Study(
        ledger,
        run,
        adapter,
        ManagedCaseGuard(guard, plan),
        plan,
        clock=clock.read,
        sleep=clock.sleep,
    )
    return study, adapter, clock, lease, raw


@pytest.mark.parametrize("persistent_residual", [False, True])
def test_collects_exact_24_pairs_on_original_envelope(persistent_residual):
    study, adapter, clock, _, raw = make_collector()

    async def execute():
        await study.baseline()
        seal = deepcopy(study.state["seal"])
        for case in study.run["cases"]:
            before = await study.before(case)
            role = case["role"]
            adapter.status[role]["traffic"]["completed_operations"] += 1
            memory = adapter.status[role]["memory"]["internal"]
            memory["minimum_free_bytes"] -= 1
            if persistent_residual and case["index"] >= 22:
                memory["free_bytes"] = 999
            adapter.status["A"]["memory"]["psram"]["free_bytes"] = (
                1999 if case["index"] == 5 else 2000
            )
            terminal = clock.read()
            immediate = await study.sample(
                "active_recovery", 0, terminal, case["id"], completed_role=role
            )
            await study.after(case, before, terminal, immediate)
        await study.final()
        await study.closeout()
        assert study.state["seal"] == seal
        assert seal["sha256"] == recovery.document_digest(
            {key: value for key, value in seal.items() if key != "sha256"}
        )

    asyncio.run(execute())
    expected = "inconclusive" if persistent_residual else "pass"
    assert study.state["assessment"] == expected
    assert study.state["hardware_qualified"] is False
    assert study.state["cleanup"]["confirmed"] is True
    assert study.state["final_idle_extended"] is persistent_residual
    assert study.envelope["B"]["internal_free_bytes"] == [1000, 1000]
    originals = [(case_id, row) for case_id, row in raw if "status" in row]
    assert sum(row["phase"] == "initial_baseline" for _, row in originals) == 14
    assert sum(row["phase"] == "final_baseline" for _, row in originals) == (
        42 if persistent_residual else 14
    )
    for case, plan in zip(study.run["cases"], study.plan["rows"], strict=True):
        rows = [row for case_id, row in originals if case["id"] == case_id]
        duration = plan["control_ms"] / 1000
        for role in recovery.ROLES:
            per_role = [row for row in rows if row["role"] == role]
            for phase, offsets in {
                "matched_idle_control": [0, duration / 2, duration],
                "before_dispatch": [0],
                "active_recovery": [0, 10, 30, 60],
            }.items():
                assert [row["offset_s"] for row in per_role if row["phase"] == phase] == offsets
            assert all(len(row["wire_record_sha256"]) == 2 for row in per_role)
    last = study.run["cases"][-1]["id"]
    last_control = [
        row
        for case_id, row in raw
        if case_id == last and row.get("phase") == "matched_idle_control"
    ]
    if persistent_residual:
        assert any(row.get("outside_sealed_envelope", {}).get("B") for row in last_control)
        assert study.run["cases"][-1]["memory_recovery"]["sixty_second_delta"]["B"] == {
            name: 0 for name in recovery.COUNTERS
        }


@pytest.mark.parametrize("fault", ["identity", "lease", "drops", "drift"])
def test_fault_stops_before_active_and_preserves_partial_custody(fault):
    study, adapter, _, lease, raw = make_collector()

    async def execute():
        await study.baseline()
        case = study.run["cases"][0]
        if fault == "identity":
            adapter.nodes["B"].identity.boot_id = "changed"
        elif fault == "lease":
            lease["active"] = False
        elif fault == "drops":
            adapter.status["B"]["telemetry_drops"] = 1
        else:
            adapter.status["B"]["config_revision"] = 1
        with pytest.raises((RuntimeError, ValueError)):
            await study.before(case)
        await study.closeout()

    asyncio.run(execute())
    assert study.state["cleanup"]["confirmed"] is False
    assert study.state["seal"]["envelope"]["B"]["internal_free_bytes"] == [1000, 1000]
    assert sum(row.get("phase") == "before_dispatch" for _, row in raw) == 0
    if fault in ("drops", "drift"):
        assert any(row.get("phase") == "matched_idle_control" and "status" in row for _, row in raw)


@pytest.mark.parametrize("failure", [None, "corrupt", "timeout"])
def test_managed_matched_matrix_collects_native_diagnostics_and_exports_all_cases(
    tmp_path, monkeypatch, native_library, failure
):
    """Exercise the shared host entry point with C firmware and isolated serial fixtures."""
    from test_node_control_native import NativeSerial

    from lora_testbed.host import Host

    async def execute():
        host = Host(tmp_path)
        spec = MatrixRequest(catalog_id="SEC-04")
        clock = Clock()
        real_study = recovery.Study

        async def timeout(_diagnostic):
            raise TimeoutError("Isolated active deadline")

        def make_study(*args):
            study = real_study(*args, clock=clock.read, sleep=clock.sleep)
            if failure == "timeout":
                study.supervise = timeout
            return study

        original_evidence = host.diagnostics.evidence

        def damaged_evidence(identifier, **options):
            evidence = original_evidence(identifier, **options)
            page = next(
                event
                for event in evidence["operation_events"]
                if event["name"] == "crypto.benchmark"
            )
            page["data"]["samples"][0][2] = False
            return evidence

        monkeypatch.setattr(recovery, "Study", make_study)
        if failure == "corrupt":
            monkeypatch.setattr(host.diagnostics, "evidence", damaged_evidence)
        try:
            nodes = {}
            for role, end in (("A", "55"), ("B", "56")):
                node = host.physical[role]
                serial = NativeSerial(native_library, device=f"esp-0011223344{end}")
                node.opener = lambda _name, fixture=serial: fixture
                await node.connect(f"isolated-sec04-{role}")
                nodes[role] = {
                    key: getattr(node.identity, key)
                    for key in (
                        *recovery.IDENTITY_FIELDS,
                        "boot_id",
                    )
                } | {"connection_id": node.connection_id, "port": node.port}
            preview = host.procedures.matrices.preview(
                spec, host.radio, host.voice, host.campaign_plans, host.physical_campaigns
            )
            plan = {
                "schedule_sha256": "c" * 64,
                "nodes": nodes,
                "rows": [
                    {
                        "case_id": case["id"],
                        "control_ms": 11000 + ordinal,
                        "previous_diagnostic_run_id": str(UUID(int=ordinal + 1)),
                    }
                    for ordinal, case in enumerate(preview["cases"], 1)
                ],
            }
            guard = ManagedCaseGuard(lambda _duration, **_options: None, plan)
            started = await host.start_procedure_matrix(
                spec,
                expected_plan_sha256=preview["sha256"],
                _hil_case_guard=guard,
            )
            async with asyncio.timeout(90):
                await host.procedures.task
            saved = host.procedures.get(started["id"])
            if failure:
                assert saved["status"] == "failed", saved["reason"]
                reason = "30-second cutoff" if failure == "timeout" else "timing records"
                assert reason in saved["reason"], saved["reason"]
                assert saved["timing_assessment"] == "inconclusive"
                assert saved["sec04_memory_recovery"]["cleanup"]["confirmed"]
                first, *skipped = saved["cases"]
                assert first["cleanup_verified"]
                assert all(case["status"] == "skipped" for case in skipped)
                assert not any(case.get("diagnostic_run_id") for case in skipped)
                assert original_evidence(first["diagnostic_run_id"])["job"]["cleanup"]["confirmed"]
                with ZipFile(io.BytesIO(host.procedures.bundle(saved))) as archive:
                    assert b"sealed_baseline" in archive.read("evidence.jsonl")
                return
            assert saved["status"] == "completed", saved["reason"]
            assert saved["timing_assessment"] == "pass"
            assert saved["sec04_memory_recovery"]["assessment"] == "pass"
            assert saved["sec04_memory_recovery"]["cleanup"]["confirmed"] is True
            assert saved["hardware_validated"] is False
            assert saved["full_procedure_passed"] is False
            ids = {case["diagnostic_run_id"] for case in saved["cases"]}
            assert len(ids) == 24 and all(case["cleanup_verified"] for case in saved["cases"])
            for case in saved["cases"]:
                evidence = host.diagnostics.evidence(
                    case["diagnostic_run_id"], include_records=True
                )
                assert evidence["job"]["cleanup"]["confirmed"]
                assert case["diagnostic_operations_sha256"] == recovery.document_digest(
                    evidence["operation_events"]
                )
                assert case["measurements"]["checked_samples"] == 4 * (1 + 50 + 1000)
                assert case["memory_recovery"]["assessment"] == "pass"
            export = host.procedures.bundle(saved)
            with ZipFile(io.BytesIO(export)) as archive:
                records = archive.read("evidence.jsonl").splitlines()
                manifest = json.loads(archive.read("manifest.json"))
                digest = recovery.digest(archive.read("evidence.jsonl"))
                assert digest == manifest["sha256"]["evidence.jsonl"]
                observations = [
                    json.loads(row)["document"].get("sec04_memory_recovery", {}) for row in records
                ]
                assert sum("status" in obs for obs in observations) == 14 + 24 * 16 + 14 + 2
        finally:
            await host.close()

    asyncio.run(execute())
