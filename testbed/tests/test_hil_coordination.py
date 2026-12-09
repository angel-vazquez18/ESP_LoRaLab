"""Exercise managed bench ownership using isolated HTTP and process fixtures."""

import os
import subprocess
import sys
from time import monotonic

import pytest
from fastapi.testclient import TestClient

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
