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


@pytest.mark.parametrize("action", ["sec04", "mem01-idle"])
def test_local_matrix_cannot_share_rf_or_deployment_approval(policy_data, action):
    policy_data["actions"].append(action)
    with pytest.raises(ValidationError, match="dedicated USB-only policy"):
        hil.Policy.model_validate_json(json.dumps(policy_data))


@pytest.mark.parametrize(
    "condition", ["complete", "foreign_driver", "interrupted", "missing_job"]
)
def test_sec04_reserves_one_exact_local_matrix(
    policy_data, tmp_path, monkeypatch, condition
):
    policy_data.update(
        actions=["enroll", "sec04"], max_rf_budget_ms=0, approved_smokes={}
    )
    policy = hil.Policy.model_validate_json(json.dumps(policy_data))
    rows = [
        {
            "role": role,
            "message_bytes": size,
            "repetition": repetition,
            "iterations": 1000,
            "driver": "local_crypto",
            "assessment": "pass",
            "diagnostic_run_id": f"fixture-{role}-{size}-{repetition}",
            "cleanup_verified": True,
        }
        for role, size, repetition in hil.product(
            ("A", "B"), (16, 64, 160, 199), range(1, 4)
        )
    ]
    digest = "7" * 64
    detail = {
        "catalog_id": "SEC-04",
        "full_plan": True,
        "ready_case_count": 24,
        "cases": rows,
        "sha256": digest,
    }
    if condition == "foreign_driver":
        rows[0]["driver"] = "radio"
    seen = []

    def request(path, body=None, *, deadline):
        seen.append((path, body))
        return (
            detail
            if body is not None
            else {
                "hardware_nodes": [
                    {"id": role, "health": {"security_ready": False}}
                    for role in ("A", "B")
                ],
            }
        )

    def run_case(
        client,
        policy,
        transaction,
        start,
        prefix,
        body,
        deadline,
        *,
        radio,
        roles,
        absolute_cleanup_deadline,
    ):
        assert condition != "foreign_driver" and not radio and roles == ("A", "B")
        assert deadline == 965
        assert absolute_cleanup_deadline == 970
        assert start == f"/api/procedures/matrix?expected_plan_sha256={digest}"
        assert prefix == "/api/procedures/runs"
        assert body == seen[-1][1]
        if condition == "interrupted":
            transaction.uncertain = (
                False  # Generic idle readback alone cannot certify SEC-04.
            )
            raise TimeoutError("fixture deadline")
        cases = [dict(row) for row in rows]
        if condition == "missing_job":
            cases[0].pop("diagnostic_run_id")
        return detail | {
            "id": "saved-run",
            "status": "completed",
            "assessment": "pass",
            "cases": cases,
        }

    monkeypatch.setattr(hil, "monotonic", lambda: 1)
    monkeypatch.setattr(
        hil, "verify_idle", lambda *_: {"A": {"boot_id": "A"}, "B": {"boot_id": "B"}}
    )
    monkeypatch.setattr(hil, "run_case", run_case)
    client = SimpleNamespace(request=request)
    transaction = SimpleNamespace(uncertain=False)
    if condition == "foreign_driver":
        with pytest.raises(RuntimeError, match="exact local SEC-04 plan"):
            hil.run_sec04(client, tmp_path, policy, transaction, 970)
        assert not list(tmp_path.iterdir())
    elif condition == "interrupted":
        with pytest.raises(TimeoutError, match="fixture deadline"):
            hil.run_sec04(client, tmp_path, policy, transaction, 970)
        assert transaction.uncertain
    elif condition == "missing_job":
        with pytest.raises(RuntimeError, match="24 distinct confirmed diagnostics"):
            hil.run_sec04(client, tmp_path, policy, transaction, 970)
        assert transaction.uncertain
    else:
        result = hil.run_sec04(client, tmp_path, policy, transaction, 970)
        assert result["ok"] and result["passed_cases"] == 24
        assert not transaction.uncertain
        with pytest.raises(PermissionError, match="already reserved"):
            hil.run_sec04(client, tmp_path, policy, transaction, 970)


@pytest.mark.parametrize("connection_changed", [False, True])
def test_mem01_idle_pins_all_six_cases_and_same_connections(
    policy_data, tmp_path, monkeypatch, connection_changed
):
    policy_data.update(
        actions=["enroll", "mem01-idle"], max_rf_budget_ms=0, approved_smokes={}
    )
    policy = hil.Policy.model_validate_json(json.dumps(policy_data))
    bindings = {
        role: {
            "role": role,
            "device_id": policy.devices[role].device_id,
            "boot_id": role,
            "connection_id": role,
        }
        for role in ("A", "B")
    }
    rows = [
        {
            "role": role,
            "group": "C1",
            "repetition": repetition,
            "driver": "memory_idle",
            "observation_ms": 30000,
            "status": "completed",
            "assessment": "pass",
            "cleanup_verified": True,
            "observation_ids": {role: f"observation-{role}-{repetition}"},
        }
        for role, repetition in hil.product(("A", "B"), range(1, 4))
    ]
    digest = "7" * 64
    preview = {
        "catalog_id": "MEM-01",
        "cases": rows,
        "ready_case_count": 6,
        "sha256": digest,
    }
    seen = []

    def request(path, body=None, *, deadline):
        seen.append(path)
        assert deadline in (965, 970)
        if body is not None:
            assert body["groups"] == ["C1"] and body["memory_window_ms"] == 30000
            return preview
        suffix = "-changed" if connection_changed and len(seen) > 1 else ""
        return {
            "hardware_nodes": [
                {
                    "id": role,
                    "health": {"security_ready": False},
                    "connection_id": role + suffix,
                    "control_transport": "native_usb",
                    "port": bindings[role]["device_id"],
                }
                for role in bindings
            ]
        }

    def run_case(
        _client, _policy, _transaction, start, prefix, body, deadline, **limits
    ):
        assert start.endswith(digest) and prefix == "/api/procedures/runs"
        assert body["catalog_id"] == "MEM-01" and deadline == 965
        assert limits == {
            "radio": False,
            "roles": ("A", "B"),
            "absolute_cleanup_deadline": 970,
        }
        return preview | {
            "id": "saved-run",
            "status": "completed",
            "assessment": "pass",
            "physical_bindings": bindings,
        }

    monkeypatch.setattr(hil, "monotonic", lambda: 1)
    monkeypatch.setattr(hil, "verify_idle", lambda *_: bindings)
    monkeypatch.setattr(
        hil, "verified_port", lambda _client, device, _deadline: device.device_id
    )
    monkeypatch.setattr(hil, "run_case", run_case)
    client = SimpleNamespace(request=request)
    transaction = SimpleNamespace(uncertain=False)
    if connection_changed:
        with pytest.raises(RuntimeError, match="cleanup is unconfirmed"):
            hil.run_mem01_idle(client, tmp_path, policy, transaction, 970)
        assert transaction.uncertain
    else:
        result = hil.run_mem01_idle(client, tmp_path, policy, transaction, 970)
        assert (
            result["ok"] and result["passed_cases"] == 6 and not transaction.uncertain
        )
    with pytest.raises(PermissionError, match="already reserved"):
        hil.run_mem01_idle(client, tmp_path, policy, transaction, 970)


def test_exact_previous_profile_is_allowed_only_for_migration(policy_data):
    old_hash = "a" * 64
    target_hash = "b" * 64
    old_variant = "heltec_v4_3_kct8103l"
    target_variant = "heltec_v4_2_gc1109"
    policy_data["actions"].append("deploy")
    for device in policy_data["devices"].values():
        device.update(
            variant=target_variant,
            build_ids=[target_hash],
            previous_profiles={old_hash: old_variant},
        )
    policy = hil.Policy.model_validate_json(json.dumps(policy_data))
    a, b = (
        {
            "id": role,
            "connected": True,
            "connection_state": "connected",
            "identity": {"device_id": device.device_id, "firmware_build_id": old_hash},
            "radio_support": {"board_variant": old_variant, "ready": True},
            "health": {"state": "idle"},
        }
        for role, device in policy.devices.items()
    )
    snapshot = {"bench_busy": False, "hardware_nodes": [a, b]}
    hil.verify_idle(snapshot, policy, allow_previous=True)
    with pytest.raises(RuntimeError, match="Node A"):
        hil.verify_idle(snapshot, policy, allow_previous=True, radio=True)
    a["identity"]["firmware_build_id"] = target_hash
    a["radio_support"]["board_variant"] = target_variant
    hil.verify_idle(snapshot, policy, allow_previous=True)
    with pytest.raises(RuntimeError, match="Node B"):
        hil.verify_idle(snapshot, policy, radio=True)
    b["identity"]["firmware_build_id"] = "c" * 64
    with pytest.raises(RuntimeError, match="Node B"):
        hil.verify_idle(snapshot, policy, allow_previous=True)
    b["identity"]["firmware_build_id"] = target_hash
    b["radio_support"]["board_variant"] = target_variant
    hil.verify_idle(snapshot, policy, radio=True)


@pytest.mark.parametrize(
    "change",
    [
        {},
        {"cleanup_s": 599},
        {"max_operation_s": 4499},
        {"max_rf_budget_ms": 1},
        {"actions": ["sec04", "smoke"]},
    ],
)
def test_matched_sec04_extends_only_the_exact_usb_policy(policy_data, change):
    policy_data.update(
        actions=["enroll", "sec04"],
        max_rf_budget_ms=0,
        approved_smokes={},
        max_operation_s=4500,
        cleanup_s=600,
        expires_at="2026-12-12T01:15:00+00:00",
        sec04_matched_source={
            "approved_start_at": "2026-12-12T00:00:00+00:00",
            "schedule_sha256": "1" * 64,
            "evidence_index_sha256": "2" * 64,
        },
    )
    policy_data.update(change)
    if change:
        with pytest.raises(ValueError):
            hil.Policy.model_validate_json(json.dumps(policy_data))
    else:
        policy = hil.Policy.model_validate_json(json.dumps(policy_data))
        assert policy.sec04_matched_source is not None
        assert policy.cleanup_s == 600
        del policy_data["sec04_matched_source"]
        with pytest.raises(ValueError, match="Only matched SEC-04"):
            hil.Policy.model_validate_json(json.dumps(policy_data))


def test_one_enrollment_attempt_is_reserved_before_mutation(tmp_path, monkeypatch):
    tx = SimpleNamespace(uncertain=False, record={})
    source = SimpleNamespace(model_dump=lambda **_: {"schedule_sha256": "a" * 64})
    policy = SimpleNamespace(policy_id="matched", sec04_matched_source=source)
    path = tmp_path / "sec04-matched-enrollment.json"

    def bad_enrollment(*_):
        assert tx.record["matched_sec04_enrollment"] is True
        assert hil.read_json(path)["status"] == "reserved"
        raise TimeoutError("Isolated USB enrollment deadline")

    monkeypatch.setattr(hil, "enroll", bad_enrollment)
    with pytest.raises(TimeoutError, match="Isolated USB"):
        hil.matched_sec04_enrollment(None, tmp_path, policy, tx, 5)
    assert tx.uncertain
    with pytest.raises(PermissionError, match="already reserved"):
        hil.matched_sec04_enrollment(None, tmp_path, policy, tx, 5)


@pytest.mark.parametrize("correlated", [True, False])
def test_matched_start_response_loss_preserves_primary_and_cleanup_errors(
    tmp_path, correlated
):
    run_id = "6d122390-6c66-4f68-9309-ddefe08acc47"
    policy = SimpleNamespace(cleanup_s=600)
    lease = hil.Transaction(tmp_path, "fixture", "fixture", "sec04")
    lease.record["sec04_memory_recovery"] = {"fixture": True}
    hil.write_json(
        tmp_path / "sec04-matched-started.json",
        {
            "transaction": lease.record["transaction"] if correlated else "foreign",
            "id": run_id,
        },
    )
    prefix = "/api/procedures/runs"
    calls = []

    def request(path, payload=None, *, deadline):
        calls.append((path, payload))
        if path == "/start":
            raise TimeoutError("Lost original POST response")
        assert path == f"{prefix}/{run_id}"
        raise TimeoutError("Lost closeout response")

    with pytest.raises(TimeoutError, match="Lost original"):
        hil.run_case(
            SimpleNamespace(request=request),
            policy,
            lease,
            "/start",
            prefix,
            {},
            hil.monotonic() + 10,
            radio=False,
            roles=("A", "B"),
        )
    assert lease.record["sec04_initiating_error"] == "Lost original POST response"
    assert lease.uncertain
    if correlated:
        assert lease.record["run_id"] == run_id
        assert lease.record["sec04_cleanup_error"] == "Lost closeout response"
        assert calls == [("/start", {}), (f"{prefix}/{run_id}", None)]
    else:
        assert "run_id" not in lease.record
        assert calls == [("/start", {})]


def mem01_codec_policy(policy_data):
    policy_data.update(
        actions=["mem01-codec"],
        max_rf_budget_ms=0,
        approved_smokes={},
        max_operation_s=1500,
        cleanup_s=300,
        expires_at="2026-12-12T03:25:00+00:00",
        mem01_codec_start_at="2026-12-12T03:00:00+00:00",
    )
    return policy_data


@pytest.mark.parametrize(
    "change",
    [
        {},
        {"max_operation_s": 1499},
        {"max_rf_budget_ms": 1},
        {"cleanup_s": 299},
        {"mem01_codec_start_at": None},
        {"actions": ["mem01-codec", "smoke"]},
    ],
)
def test_mem01_codec_policy_has_exact_usb_only_window(policy_data, change):
    policy_data = mem01_codec_policy(policy_data) | change
    if change:
        with pytest.raises(ValidationError):
            hil.Policy.model_validate_json(json.dumps(policy_data))
    else:
        policy = hil.Policy.model_validate_json(json.dumps(policy_data))
        assert policy.cleanup_s == 300
        assert policy.expires_at - policy.mem01_codec_start_at == timedelta(minutes=25)


@pytest.mark.parametrize("mode", ["completed", "wrong-order", "lost-connection"])
def test_mem01_codec_executor_reserves_one_exact_ready_matrix(
    mode, policy_data, tmp_path, monkeypatch
):
    from lora_testbed.integration_matrices import MatrixRequest, compile_matrix

    policy = hil.Policy.model_validate_json(json.dumps(mem01_codec_policy(policy_data)))
    roles = ("A", "B")
    devices = {
        role: {
            "device_id": policy.devices[role].device_id,
            "boot_id": f"boot-{role}",
            "port": f"fixture-{role}",
            "firmware_build_id": "f" * 64,
            "board_manifest_hash": "e" * 64,
            "schema_sha256": "d" * 64,
        }
        for role in roles
    }
    snapshot = {
        "hardware_nodes": [
            {
                "id": role,
                "port": devices[role]["port"],
                "connection_id": f"connection-{role}",
                "control_transport": "native_usb",
                "wire_profile": "node_control",
                "health": {
                    "security_ready": False,
                    "memory": {"buffers": {"diagnostic": 0, "artifacts_reserved": 0}},
                },
            }
            for role in roles
        ],
    }
    spec = MatrixRequest(catalog_id="MEM-01", groups=["C3"])
    plan = compile_matrix(spec, case_ids=list(hil.MEM01_CODEC_CASE_IDS))
    assert hil.MEM01_CODEC_PLAN_SHA256 == plan["sha256"]
    submitted = []

    def request(path, body=None, *, deadline):
        if path == "/api/state":
            return snapshot
        assert path == "/api/procedures/matrix/preview"
        assert body["case_ids"] == list(hil.MEM01_CODEC_CASE_IDS)
        return plan | {
            "ready_case_count": 12,
            "cases": (
                list(reversed(plan["cases"]))
                if mode == "wrong-order"
                else plan["cases"]
            ),
        }

    def run_case(client, policy, transaction, path, prefix, body, deadline, **options):
        submitted.append(path)
        assert options["absolute_cleanup_deadline"] - deadline == 300
        assert body["case_ids"] == list(hil.MEM01_CODEC_CASE_IDS)
        if mode == "lost-connection":
            snapshot["hardware_nodes"][0]["connection_id"] = "foreign"
        return plan | {
            "id": "fixture",
            "status": "completed",
            "assessment": "pass",
            "physical_bindings": {
                role: {
                    "role": role,
                    "device_id": devices[role]["device_id"],
                    "boot_id": devices[role]["boot_id"],
                    "connection_id": f"connection-{role}",
                }
                for role in roles
            },
            "cases": [
                case
                | {
                    "status": "completed",
                    "assessment": "pass",
                    "cleanup_verified": True,
                    "observation_ids": {case["role"]: f"observer-{index}"},
                    "audio_operation_id": f"operation-{index}",
                }
                for index, case in enumerate(plan["cases"])
            ],
        }

    monkeypatch.setattr(hil, "monotonic", lambda: 100)
    monkeypatch.setattr(hil, "verify_idle", lambda *_: devices)
    monkeypatch.setattr(
        hil,
        "verified_port",
        lambda client, device, until: next(
            node["port"]
            for node in devices.values()
            if node["device_id"] == device.device_id
        ),
    )
    monkeypatch.setattr(hil, "run_case", run_case)
    tx = SimpleNamespace(record={}, uncertain=False)
    client = SimpleNamespace(request=request)
    if mode == "completed":
        result = hil.run_mem01_codec(client, tmp_path, policy, tx, 1600)
        assert result["ok"] and result["passed_cases"] == 12 and not tx.uncertain
        with pytest.raises(PermissionError, match="already reserved"):
            hil.run_mem01_codec(client, tmp_path, policy, tx, 1600)
        assert len(submitted) == 1
    elif mode == "wrong-order":
        with pytest.raises(RuntimeError, match="exact MEM-01 C3"):
            hil.run_mem01_codec(client, tmp_path, policy, tx, 1600)
        assert submitted == []
    else:
        with pytest.raises(RuntimeError, match="cleanup is unconfirmed"):
            hil.run_mem01_codec(client, tmp_path, policy, tx, 1600)
        assert tx.uncertain and len(submitted) == 1


@pytest.mark.parametrize(
    "audio_profile", ["audio_io_homar_c5_v2", "audio_io_homar_c5_v3", "audio_io_homar_c5_v4"]
)
def test_c5_enrollment_requires_independent_carrier_approval(policy_data, audio_profile):
    for device in policy_data["devices"].values():
        device["variant"] = "heltec_v4_3_kct8103l"
    policy = hil.Policy.model_validate_json(json.dumps(policy_data))
    rows = []
    for role, device in policy.devices.items():
        rows.append(
            {
                "id": role,
                "connected": True,
                "connection_state": "connected",
                "identity": {
                    "device_id": device.device_id,
                    "firmware_build_id": next(iter(device.build_ids)),
                    "board_manifest_hash": "c" * 64,
                    "capabilities": {
                        "resource_limits": {
                            "audio_io": {"profile": audio_profile}
                        }
                    },
                },
                "radio_support": {"board_variant": device.variant, "ready": True},
                "health": {"state": "idle"},
            }
        )
    snapshot = {"bench_busy": False, "hardware_nodes": rows}
    with pytest.raises(RuntimeError, match="Node A"):
        hil.verify_idle(snapshot, policy)
    for device in policy.devices.values():
        device.board_manifest_sha256 = "c" * 64
    assert hil.verify_idle(snapshot, policy)["A"]["board_manifest_hash"] == "c" * 64
    rows[0]["identity"]["board_manifest_hash"] = "d" * 64
    with pytest.raises(RuntimeError, match="Node A"):
        hil.verify_idle(snapshot, policy)
