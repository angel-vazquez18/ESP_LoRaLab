"""Exercise managed bench ownership using isolated HTTP and process fixtures."""

import json
import os
import subprocess
import sys
from time import monotonic

import pytest
from fastapi.testclient import TestClient
from test_node_control_native import native_library as native_library

from lora_testbed.app import create_app
from lora_testbed.hil_coordination import (
    STATE_LOCK,
    TOKEN_HEADER,
    TRANSACTION_HEADER,
    Transaction,
    authorized_request,
    bench_state,
    exclusive_lock,
    write_json,
)

TOKEN = "fixture-hil-credential-" * 2
RADIO = "/api/radio/runs"
PREFLIGHT = "/api/radio/preflight"


def headers(lease):
    return {
        TOKEN_HEADER: TOKEN,
        TRANSACTION_HEADER: lease.record["transaction"],
        "Content-Type": "application/json",
    }


def test_managed_api_binds_the_exact_body_and_rejects_replay(tmp_path):
    root = tmp_path / "state"
    app = create_app(data_dir=tmp_path / "store", hil_token=TOKEN, hil_state_dir=root)
    with TestClient(app) as client:
        assert client.get("/api/state").status_code == 200
        assert client.post(PREFLIGHT, json={}).status_code == 403
        with exclusive_lock(root, STATE_LOCK):
            lease = Transaction(root, "hil", "fixture", "smoke")
            h = headers(lease)
            assert client.get("/api/hil/guard", headers=h).json() == {"managed": True}
            lease.grant("POST", PREFLIGHT, b"{}")
            assert client.post(PREFLIGHT, content=b" { } ", headers=h).status_code == 403
            assert client.post(RADIO, content=b"{}", headers=h).status_code == 403
            assert client.post(PREFLIGHT, content=b"{}", headers=h).json()["ready"] is False
            assert client.post(PREFLIGHT, content=b"{}", headers=h).status_code == 403
            lease.finish()
        assert client.get("/api/hil/guard", headers=h).status_code == 403


def test_radio_start_rejects_expired_window_before_runner(tmp_path):
    root = tmp_path / "state"
    app = create_app(data_dir=tmp_path / "store", hil_token=TOKEN, hil_state_dir=root)
    with TestClient(app) as client, exclusive_lock(root, STATE_LOCK):
        lease = Transaction(root, "hil", "expired", "smoke", deadline=monotonic() - 1)
        lease.grant("POST", RADIO, b"{}")
        reply = client.post(RADIO, headers=headers(lease), content=b"{}")
        assert reply.status_code == 409
        assert "lease no longer permits radio" in reply.json()["detail"]
        assert app.state.host.radio.current is None
        lease.finish()


@pytest.mark.parametrize(("action", "catalog"), [
    ("sec04", "SEC-04"),
    ("mem01-idle", "MEM-01"),
])
def test_only_exact_managed_matrix_receives_a_live_case_guard(
    tmp_path, monkeypatch, action, catalog
):
    root = tmp_path / "state"
    app = create_app(data_dir=tmp_path / "store", hil_token=TOKEN, hil_state_dir=root)
    path = "/api/procedures/matrix?expected_plan_sha256=" + "a" * 64
    body = {
        "catalog_id": catalog, "groups": ["C1"], "roles": ["A", "B"],
        "repetitions": 3, "diagnostic_iterations": 1000,
    }
    guards = []

    async def start(_plan, **metadata):
        guard = metadata["_hil_case_guard"]
        guard(50)
        guards.append(guard)
        return {"fixture": True}

    with TestClient(app) as client, exclusive_lock(root, STATE_LOCK):
        monkeypatch.setattr(app.state.host, "start_procedure_matrix", start)
        lease = Transaction(root, "hil", "fixture", "smoke", deadline=monotonic()+120)
        raw = json.dumps(body).encode()
        lease.grant("POST", path, raw)
        assert client.post(path, content=raw, headers=headers(lease)).status_code == 403
        lease.finish()

        lease = Transaction(
            root, "hil", "fixture", action,
            deadline=monotonic() + 120, work_deadline=monotonic() + 90,
        )
        lease.grant("POST", RADIO, b"{}")
        assert client.post(RADIO, content=b"{}", headers=headers(lease)).status_code == 403
        for modification in (
            {"repetitions": 1},
            {"catalog_id": "MEM-01" if catalog == "SEC-04" else "SEC-04"},
            {"transports": ["uart"]},
            {"case_ids": ["one-case"]},
        ):
            wrong = json.dumps(body | modification).encode()
            lease.grant("POST", path, wrong)
            assert client.post(path, content=wrong, headers=headers(lease)).status_code == 403
        lease.grant("POST", path, raw)
        assert client.post(path, content=raw, headers=headers(lease)).status_code == 202
        [guard] = guards
        with pytest.raises(RuntimeError, match=f"no longer permits {catalog}"):
            guard(100)
        lease.finish()
        with pytest.raises(RuntimeError, match=f"no longer permits {catalog}"):
            guard(50)


def test_production_backends_share_lock_and_quarantine(tmp_path):
    root = tmp_path / "state"
    managed = create_app(data_dir=tmp_path / "one", hil_token=TOKEN, hil_state_dir=root)
    manual = create_app(data_dir=tmp_path / "two", exclusive_backend=True, hil_state_dir=root)
    with TestClient(managed), pytest.raises(TimeoutError), TestClient(manual):
        pytest.fail("Second backend should never start")
    with exclusive_lock(root, STATE_LOCK):
        lease = Transaction(root, "hil", "fixture", "deploy")
        lease.uncertain = True
        lease.finish()
    with pytest.raises(RuntimeError, match="Unsettled HIL transaction"), TestClient(manual):
        pytest.fail("Unmanaged backend cannot bypass a quarantined bench")


def test_dead_process_cannot_reuse_grant_during_another_claim(tmp_path):
    root = tmp_path / "state"
    code = """
import os, sys
from pathlib import Path
from lora_testbed.hil_coordination import STATE_LOCK, Transaction, exclusive_lock
root = Path(sys.argv[1])
with exclusive_lock(root, STATE_LOCK):
    lease = Transaction(root, 'hil', 'fixture', 'smoke')
    lease.grant('POST', '/api/radio/runs', b'{}')
    os._exit(0)
"""
    subprocess.run([sys.executable, "-c", code, str(root)], check=True, timeout=10)
    abandoned = bench_state(root)
    assert abandoned["state"] == "active"
    with exclusive_lock(root, STATE_LOCK):
        assert authorized_request(root, TOKEN, TOKEN, abandoned["transaction"]) is None
        with pytest.raises(RuntimeError, match="Unsettled"):
            Transaction(root, "hil", "other", "smoke")
        recovery = Transaction(root, "hil", "recover", "reconcile", reconcile=True)
        recovery.uncertain = False
        recovery.finish()
    assert bench_state(root)["state"] == "idle"


def test_bench_exclusivity_crosses_processes(tmp_path):
    root = tmp_path / "state"
    code = """
import sys
from pathlib import Path
from lora_testbed.hil_coordination import STATE_LOCK, exclusive_lock
try:
    with exclusive_lock(Path(sys.argv[1]), STATE_LOCK):
        sys.exit(1)
except TimeoutError:
    sys.exit(0)
"""
    with exclusive_lock(root, STATE_LOCK):
        subprocess.run([sys.executable, "-c", code, str(root)], check=True, timeout=10)


def test_journal_requires_private_file_mode(tmp_path):
    root = tmp_path / "state"
    with exclusive_lock(root, STATE_LOCK):
        journal = root / "bench.json"
        write_json(journal, {"state": "idle"})
        os.chmod(journal, 0o644)
        with pytest.raises(PermissionError, match="private regular file"):
            bench_state(root)


def test_matched_sec04_requires_exact_single_admission_and_live_immutable_authority(
    tmp_path, monkeypatch
):
    root = tmp_path / "state"
    app = create_app(data_dir=tmp_path / "store", hil_token=TOKEN, hil_state_dir=root)
    prefix = "/api/procedures/matrix?expected_plan_sha256="
    path = prefix + "a" * 64
    guards = []
    body = json.dumps({
        "catalog_id": "SEC-04", "groups": ["C1"], "roles": ["A", "B"],
        "repetitions": 3, "diagnostic_iterations": 1000,
    }).encode()

    async def start(_plan, **metadata):
        guards.append(metadata["_hil_case_guard"])
        return {"id": "6d122390-6c66-4f68-9309-ddefe08acc47"}

    with TestClient(app) as client, exclusive_lock(root, STATE_LOCK):
        monkeypatch.setattr(app.state.host, "start_procedure_matrix", start)
        lease = Transaction(
            root, "hil", "fixture", "sec04",
            deadline=monotonic() + 100, work_deadline=monotonic() + 60,
        )
        h = headers(lease)
        plan = {
            "start_path": path, "start_before_monotonic": monotonic() + 20,
            "schedule_sha256": "b" * 64,
        }
        lease.record["sec04_memory_recovery"] = plan
        for wrong_path in (prefix + "e" * 64, RADIO):
            lease.grant("POST", wrong_path, body)
            assert client.post(wrong_path, content=body, headers=h).status_code == 403
        lease.grant("POST", path, body)
        assert client.post(path, content=body, headers=h).status_code == 202
        [guard] = guards
        assert guard.sec04_plan == plan
        guard(50)
        guard.check_cleanup(90)
        lease.grant("POST", path, body)
        assert client.post(path, content=body, headers=h).status_code == 403
        lease.record["sec04_memory_recovery"] = plan | {"schedule_sha256": "c" * 64}
        write_json(lease.path, lease.record)
        with pytest.raises(RuntimeError, match="no longer permits SEC-04"):
            guard()
        lease.finish()


def test_managed_codec_route_binds_exact_plan_and_consumes_one_start(tmp_path, monkeypatch):
    from lora_testbed.hil_coordination import (
        MEM01_CODEC_CASE_IDS,
        MEM01_CODEC_PLAN_SHA256,
        read_json,
    )

    root = tmp_path / "state"
    app = create_app(data_dir=tmp_path / "store", hil_token=TOKEN, hil_state_dir=root)
    prefix = "/api/procedures/matrix?expected_plan_sha256="
    path = prefix + MEM01_CODEC_PLAN_SHA256
    body = {
        "catalog_id": "MEM-01", "groups": ["C3"], "case_ids": list(MEM01_CODEC_CASE_IDS),
    }
    guards = []
    run_id = "6d122390-6c66-4f68-9309-ddefe08acc47"

    async def start(_, **metadata):
        assert metadata["case_ids"] == list(MEM01_CODEC_CASE_IDS)
        guards.append(metadata["_hil_case_guard"])
        return {"id": run_id}

    with TestClient(app) as client, exclusive_lock(root, STATE_LOCK):
        monkeypatch.setattr(app.state.host, "start_procedure_matrix", start)
        for wrong in (
            {"groups": ["C1"]}, {"case_ids": list(MEM01_CODEC_CASE_IDS)[:-1]},
            {"case_ids": list(reversed(MEM01_CODEC_CASE_IDS))}, {"memory_window_ms": 1000},
        ):
            lease = Transaction(root, "hil", "fixture", "mem01-codec")
            lease.record["mem01_codec_plan"] = {"fixture": True}
            raw = json.dumps(body | wrong).encode()
            lease.grant("POST", path, raw)
            assert client.post(path, headers=headers(lease), content=raw).status_code == 403
            lease.finish()
        lease = Transaction(
            root, "hil", "fixture", "mem01-codec",
            deadline=monotonic() + 1500, work_deadline=monotonic() + 1200,
        )
        lease.record["mem01_codec_plan"] = {"fixture": True}
        raw = json.dumps(body).encode()
        for wrong in (
            prefix + "a" * 64, RADIO, "/api/nodes/A/connection", "/api/procedures/stop",
        ):
            lease.grant("POST", wrong, raw)
            assert client.post(wrong, headers=headers(lease), content=raw).status_code == 403
        lease.grant("POST", path, raw)
        assert client.post(path, headers=headers(lease), content=raw).json()["id"] == run_id
        assert read_json(root / "mem01-codec-started.json") == {
            "transaction": lease.record["transaction"], "id": run_id,
        }
        [guard] = guards
        guard(1020)
        guard.check_cleanup(1400)
        lease.grant("POST", path, raw)
        assert client.post(path, headers=headers(lease), content=raw).status_code == 403
        lease.record["mem01_codec_plan"] = {"different": True}
        write_json(lease.path, lease.record)
        with pytest.raises(RuntimeError, match="no longer permits MEM-01"):
            guard()
        lease.finish()


@pytest.mark.skipif(
    os.environ.get("LORALAB_RUN_FULL_MEM01_CODEC_FIXTURE") != "1",
    reason="Exact 30-second native observations take more than six minutes",
)
def test_managed_codec_runs_real_observers_and_no_capture_playback_or_rf(
    tmp_path, native_library
):
    import asyncio

    from test_memory_matrix import pace_native_clock
    from test_node_control_native import NativeSerial

    from lora_testbed.hil_coordination import (
        MEM01_CODEC_CASE_IDS,
        MEM01_CODEC_PLAN_SHA256,
        ManagedCaseGuard,
    )
    from lora_testbed.host import Host
    from lora_testbed.integration_matrices import MatrixRequest

    async def exercise():
        host = Host(tmp_path)
        names = []
        plan = {}
        try:
            for role, index in (("A", 1), ("B", 2)):
                node = host.physical[role]
                peer = NativeSerial(native_library, device=f"esp-{index:012x}")

                def capture_command(wire, fixture=peer):
                    names.append(json.loads(wire)["name"])
                    return fixture.write_original(wire)

                peer.write_original = peer.write
                peer.write = capture_command
                node.opener = lambda _, fixture=peer: fixture
                await node.connect(f"isolated-codec-observer-{role}")
                pace_native_clock(peer)
                plan[role] = host.adapter.bind(role) | {"port": node.port} | {
                    key: getattr(node.identity, key)
                    for key in ("firmware_build_id", "schema_sha256", "board_manifest_hash")
                }
            spec = MatrixRequest(catalog_id="MEM-01", groups=["C3"])
            cases = list(MEM01_CODEC_CASE_IDS)
            guard = ManagedCaseGuard(lambda _duration, **_: None, mem01_codec_plan=plan)
            preview = host.procedures.matrix_preview(spec, host.radio, case_ids=cases)
            assert preview["ready_case_count"] == 12
            assert preview["sha256"] == MEM01_CODEC_PLAN_SHA256
            run = await host.start_procedure_matrix(
                spec, case_ids=cases, expected_plan_sha256=preview["sha256"],
                _hil_case_guard=guard,
            )
            async with asyncio.timeout(440):
                await host.procedures.task
            saved = host.procedures.get(run["id"])
            assert saved["status"] == "completed", saved["reason"]
            assert saved["assessment"] == "pass"
            assert not saved["hardware_validated"] and not saved["full_procedure_passed"]
            assert [case["id"] for case in saved["cases"]] == cases
            for case in saved["cases"]:
                role = case["role"]
                assert case["cleanup_verified"]
                proof = case["measurements"][role]
                assert proof["target_stage"] == case["variant"]
                assert proof["target_stage_complete"] and proof["sample_count"] == 24000
                assert proof["idle_recovery"]["passed"]
                assert proof["observed_idle_us"] >= 29_800_000
                observed = host.observations.get(proof["evidence_id"])
                assert observed["evidence"]["memory"]["status"]["active"] is False
                assert proof["observation_id"] == case["observation_ids"][role]
            prohibited = {"audio.capture", "audio.play", "run.prepare", "session.open", "run.start"}
            assert not prohibited.intersection(names)
            assert names.count("audio.encode") == 12 and names.count("audio.decode") == 6
        finally:
            await host.close()

    asyncio.run(exercise())


def test_managed_codec_cutoff_fences_original_ports_without_waiting_for_stuck_child(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from lora_testbed import memory_matrix
    from lora_testbed.integration_execution import IntegrationExecution

    async def exercise():
        roles = ("A", "B")
        child_started = asyncio.Event()
        cleanup_started = asyncio.Event()
        ledger = []
        fenced = []
        identities = {
            role: {
                "role": role, "port": f"isolated-{role}", "device_id": f"device-{role}",
                "boot_id": f"boot-{role}", "connection_id": f"connection-{role}",
                "firmware_build_id": "build", "schema_sha256": "schema",
                "board_manifest_hash": "board",
            }
            for role in roles
        }
        run = {
            "id": "fixture-run",
            "physical_bindings": {
                role: {
                    key: plan[key] for key in ("role", "device_id", "boot_id", "connection_id")
                }
                for role, plan in identities.items()
            },
        }
        nodes = {
            role: SimpleNamespace(
                port=plan["port"], identity=SimpleNamespace(**plan), wire_profile="node_control",
                control_transport=lambda: "native_usb", rf_run_id=None,
                fail=lambda reason, *, source, owner=role: fenced.append((owner, reason, source)),
            )
            for role, plan in identities.items()
        }

        async def request(binding, name, **_):
            if name == "memory.status":
                return {"active": False}
            return {
                "state": "idle", "run_id": None, "operation_id": None, "security_ready": False,
                "telemetry_drops": 0, "traffic": {"reply_drops": 0},
                "memory": {
                    "buffers": {"diagnostic": 0, "artifacts_reserved": 0},
                    "allocation_failures": 0,
                },
            }

        async def slow_case(*_):
            child_started.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                cleanup_started.set()
                await asyncio.Future()

        def work_guard(duration=0):
            if child_started.is_set():
                raise RuntimeError("Original work lease expired")

        def cleanup_guard(duration=0):
            if cleanup_started.is_set():
                raise TimeoutError("Absolute cleanup reserve expired")

        adapter = SimpleNamespace(
            current=lambda binding: nodes[binding["role"]], request=request,
        )
        execution = IntegrationExecution(SimpleNamespace(append=lambda *row: ledger.append(row)))
        monkeypatch.setattr(memory_matrix, "local_audio_blockers", lambda *_: [])
        monkeypatch.setattr(execution, "matrix_local_memory_audio", slow_case)
        case = {"id": "case", "role": "A", "variant": "encode"}
        class FixtureDeadline:
            __call__ = staticmethod(work_guard)
            check_cleanup = staticmethod(cleanup_guard)

        guard = FixtureDeadline()
        with pytest.raises(RuntimeError, match="Original work lease expired"):
            async with asyncio.timeout(2):
                await execution.managed_mem01_codec_case(
                    run, case, SimpleNamespace(adapter=adapter), identities, guard,
                )
        assert cleanup_started.is_set()
        assert {role for role, _, _ in fenced} == set(roles)
        assert all(reason == "Absolute cleanup reserve expired" for _, reason, _ in fenced)
        assert not case["cleanup_verified"]
        assert ledger[-1][-1] == {"managed_codec_cleanup_error": "Absolute cleanup reserve expired"}

    asyncio.run(exercise())
