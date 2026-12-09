"""Exercise operator policy and RF reservation without a managed backend or hardware."""

import importlib.util
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

spec = importlib.util.spec_from_file_location(
    "hil", Path(__file__).resolve().parents[1] / "hil.py"
)
hil = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hil)


@pytest.fixture
def policy_data():
    return {
        "policy_id": "usb-and-smoke-pilot",
        "operator": "hil-owner",
        "task_ids": ["approved-task"],
        "expires_at": (datetime.now(UTC) + timedelta(minutes=15)).isoformat(),
        "actions": ["enroll", "serial-check", "smoke"],
        "devices": {
            role: {
                "device_id": f"esp-{index:012x}",
                "variant": "heltec_v4_3_kct8103l",
                "build_ids": ["f" * 64],
            }
            for index, role in enumerate(("A", "B"), 1)
        },
        "max_operation_s": 30,
        "cleanup_s": 5,
        "max_rf_budget_ms": 20000,
        "approved_workspace": str(hil.ROOT),
        "approved_smokes": {"a-to-b": hil.RadioRunRequest().model_dump(mode="json")},
    }


def test_policy_rejects_duplicate_hardware_and_retried_smoke(policy_data):
    policy_data["devices"]["B"] = policy_data["devices"]["A"]
    with pytest.raises(ValidationError, match="two distinct devices"):
        hil.Policy.model_validate_json(json.dumps(policy_data))
    policy_data["devices"]["B"] = {
        **policy_data["devices"]["A"],
        "device_id": "esp-000000000002",
    }
    policy_data["approved_smokes"]["a-to-b"]["link"].update(
        ack_mode="stop_wait", max_retries=2
    )
    with pytest.raises(ValidationError, match="one data frame with ACK disabled"):
        hil.Policy.model_validate_json(json.dumps(policy_data))


def test_rf_budget_stays_charged_across_invocations(policy_data, tmp_path):
    policy = hil.Policy.model_validate_json(json.dumps(policy_data))
    root = tmp_path / "state"
    hil.ensure_state(root)
    assert hil.debit_rf(root, policy, 10000) == 10000
    assert hil.debit_rf(root, policy, 10000) == 20000
    with pytest.raises(RuntimeError, match="budget is exhausted"):
        hil.debit_rf(root, policy, 1)
    assert hil.read_json(root / "rf-budget-usb-and-smoke-pilot.json") == {
        "reserved_ms": 20000
    }


def test_denies_an_unapproved_task_before_any_request(
    policy_data, tmp_path, monkeypatch
):
    root = tmp_path / "state"
    hil.ensure_state(root)
    policy = hil.Policy.model_validate_json(json.dumps(policy_data)).model_dump(
        mode="json"
    )
    hil.write_json(root / "policy.json", policy)
    monkeypatch.setenv(hil.BACKEND_TOKEN_ENV, "fixture" * 8)

    def forbidden(*args):
        pytest.fail("An unapproved task cannot create a backend client")

    monkeypatch.setattr(hil, "Backend", forbidden)
    with pytest.raises(PermissionError, match="task, workspace"):
        hil.authorized_operation(
            SimpleNamespace(command="enroll", actor="hil-owner", task="another-task"),
            root,
        )
    assert hil.bench_state(root) == {"state": "idle"}
