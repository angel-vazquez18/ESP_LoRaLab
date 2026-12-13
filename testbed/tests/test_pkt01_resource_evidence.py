"""Exercise PKT-01 C3 assessment against saved observation shapes."""

import hashlib
import json
from copy import deepcopy

import pytest

from lora_testbed.pkt01_resource_evidence import assess


def saved_pair(tmp_path, security="none"):
    def status(uptime_us):
        return {
            "state": "idle",
            "node_role": "B",
            "run_id": None,
            "operation_id": None,
            "audio_state": "idle",
            "security_ready": security == "aes128_gcm",
            "reset_cause": "power_on",
            "uptime_us": uptime_us,
            "radio": applied_radio,
            "link": link,
            "config_revision": 3,
            "memory": {
                "buffers": {"artifacts_reserved": 0, "serial_rx": 226, "diagnostic": 0},
                "allocation_failures": 0,
            },
            "capability_availability": {
                "resource_limits": {"execution_limits": {"max_message_bytes": 1024}}
            },
        }

    radio = {"frequency_hz": 915_000_000, "tx_power_dbm": 14}
    applied_radio = {**radio, "ldro_enabled": False}
    link = {"fragment_payload_bytes": 160, "ack_mode": "none"}
    bindings = {
        role: {
            "role": role,
            "device_id": f"device-{role}",
            "boot_id": f"boot-{role}",
            "connection_id": f"connection-{role}",
        }
        for role in ("A", "B")
    }
    reply = {
        "command_id": "prepare-result",
        "command_seq": 4,
        "device_id": "device-B",
        "boot_id": "boot-B",
        "uptime_us": 20,
        "ok": False,
        "result": None,
        "error": {"code": "RESOURCE_LIMIT"},
    }
    case = {
        "direction": "A_TO_B",
        "security": security,
        "message_bytes": 1025,
        "planning_message_limit": 1024,
        "requested_settings": radio,
        "requested_link": link,
        "control_message_bytes": 64,
        "run_ids": ["refusal-id", "recovery-id"],
    }
    shared = {
        "sender": "A",
        "receiver": "B",
        "status": "completed",
        "physical_bindings": bindings,
        "plan": {"radio": radio, "link": link, "spec": {"message_bytes": 64}},
        "applied_settings": {
            role: {"config_revision": 3, "radio": applied_radio, "link": link} for role in bindings
        },
        "cleanup": {"confirmed": True},
    }
    refusal = {
        **deepcopy(shared),
        "id": "refusal-id",
        "session_id": "refusal-session",
        "host_transaction": {"end_ns": 40},
        "verification": None,
        "prepared": {},
        "events": [],
        "security": {
            "profile": security,
            "key_set_id": "archived-id" if security == "aes128_gcm" else None,
            "keys_retired_on_host": True,
        },
        "resource_refusal": {
            "role": "B",
            "advertised_limits": {"A": 1024, "B": 1024},
            "requested_message_bytes": 1025,
            "status_before": status(10),
            "status_after": status(30),
            "artifacts_before": {"artifacts": []},
            "artifacts_after": {"artifacts": []},
            "reply": reply,
            "preserved": {"artifacts_and_allocations": True},
        },
    }
    digest = "a" * 64
    recovery = {
        **deepcopy(shared),
        "id": "recovery-id",
        "session_id": "recovery-session",
        "host_transaction": {"start_ns": 41},
        "security": {
            "profile": security,
            "key_set_id": "recovery-key-id" if security == "aes128_gcm" else None,
            "keys_retired_on_host": True,
        },
        "verification": {"bytes_equal": True, "length_bytes": 64, "sha256": digest},
        "accounting": {
            "delivered_messages": 1,
            "evidence_complete": True,
            "verified_delivered_bytes": 64,
        },
        "saved_files": {
            kind: {"length_bytes": 64, "sha256": digest} for kind in ("source", "recovered")
        },
    }
    # Historical exchange metadata only. The evaluator never executes a command.
    trace = [
        {
            "role": "B",
            "direction": "host_to_node",
            "record": {
                "command_id": "prepare-result",
                "command_seq": 4,
                "target_boot_id": "boot-B",
                "name": "run.prepare",
                "run_id": "refusal-id",
                "args": {"spec": {"message_bytes": 1025}},
            },
        },
        {"role": "B", "direction": "node_to_host", "record": reply},
    ]
    path = tmp_path / "retained-refusal.ndjson"

    def save_trace():
        data = "".join(json.dumps(row) + "\n" for row in trace).encode()
        path.write_bytes(data)
        fingerprint = hashlib.sha256(data).hexdigest()
        refusal["saved_files"] = {"wire": {"length_bytes": len(data), "sha256": fingerprint}}
        refusal["wire_sha256"] = fingerprint

    def read_content(identifier, kind):
        assert identifier == refusal["id"] and kind == "wire"
        return path

    def assess_pair():
        save_trace()
        result = assess(case, refusal, recovery, read_content, expected_bindings=bindings)
        assert result["hardware_validated"] is False
        return result, {row["code"]: row["outcome"] for row in result["assertions"]}

    return case, refusal, recovery, trace, assess_pair


@pytest.mark.parametrize("security", ["none", "aes128_gcm"])
def test_exact_refusal_and_fresh_recovery_preserve_workload_buffers(tmp_path, security):
    _, refusal, _, _, verify = saved_pair(tmp_path, security)
    refusal["resource_refusal"]["status_after"]["memory"]["buffers"]["serial_rx"] = 227
    result, outcomes = verify()
    assert result["assessment"] == "pass" and result["cleanup_verified"]
    assert set(outcomes.values()) == {"pass"}
    assert result["refused_role"] == "B"
    assert result["buffer_snapshots"]["after"]["serial_rx"] == 227


def test_changed_workload_buffer_excludes_legacy_positive_summary(tmp_path):
    _, refusal, _, _, verify = saved_pair(tmp_path)
    refusal["resource_refusal"]["status_after"]["memory"]["buffers"]["diagnostic"] = 16
    result, outcomes = verify()
    assert result["assessment"] == "fail"
    assert outcomes["observed_workload_buffers_preserved"] == "fail"
    assert outcomes["fresh_matched_recovery_delivery"] == "pass"


def test_executed_recovery_stays_separate_from_authored_profile(tmp_path):
    case, _, _, _, verify = saved_pair(tmp_path)
    case["requested_settings"] = {**case["requested_settings"], "tx_power_dbm": 2}
    result, outcomes = verify()
    assert result["assessment"] == "fail"
    assert outcomes["fresh_matched_recovery_delivery"] == "pass"
    assert outcomes["requested_recovery_settings_applied"] == "fail"
    assert result["requested_radio"]["tx_power_dbm"] == 2
    assert result["recovery_radio"]["tx_power_dbm"] == 14
    case.pop("requested_settings")
    result, outcomes = verify()
    assert result["assessment"] == "inconclusive"
    assert outcomes["fresh_matched_recovery_delivery"] == "pass"
    assert outcomes["requested_recovery_settings_applied"] == "inconclusive"


def test_no_arm_evidence_requires_exact_exchange(tmp_path):
    _, _, _, trace, verify = saved_pair(tmp_path)
    trace[0]["record"]["command_seq"] += 1
    result, outcomes = verify()
    assert result["assessment"] == "fail"
    assert outcomes["refused_before_arm_or_start"] == "fail"


def test_refusal_requires_the_negotiated_boundary(tmp_path):
    case, refusal, _, trace, verify = saved_pair(tmp_path)
    case["message_bytes"] = 1026
    refusal["resource_refusal"]["requested_message_bytes"] = 1026
    trace[0]["record"]["args"]["spec"]["message_bytes"] = 1026
    result, outcomes = verify()
    assert result["assessment"] == "fail"
    assert outcomes["negotiated_max_plus_one_refused"] == "fail"
    assert outcomes["refused_before_arm_or_start"] == "pass"


def test_saved_refusal_binds_explicit_target_above_pair_limit(tmp_path):
    case, refusal, _, _, verify = saved_pair(tmp_path)
    case.update(target_role="B", target_message_limit=1024, planning_message_limit=512)
    refusal["resource_refusal"]["advertised_limits"]["A"] = 512
    result, outcomes = verify()
    assert result["assessment"] == "pass"
    assert outcomes["negotiated_max_plus_one_refused"] == "pass"
    assert result["target_role"] == result["refused_role"] == "B"
    assert result["target_message_limit"] == 1024
    case["target_role"] = "A"
    result, outcomes = verify()
    assert result["assessment"] == "fail"
    assert outcomes["negotiated_max_plus_one_refused"] == "fail"


@pytest.mark.parametrize("mismatch", ["session", "connection", "key-set", "hash"])
def test_recovery_requires_fresh_bound_verified_delivery(tmp_path, mismatch):
    _, refusal, recovery, _, verify = saved_pair(tmp_path, "aes128_gcm")
    if mismatch == "session":
        recovery["session_id"] = refusal["session_id"]
    elif mismatch == "connection":
        recovery["physical_bindings"]["B"]["connection_id"] = "different-connection"
    elif mismatch == "key-set":
        recovery["security"]["key_set_id"] = refusal["security"]["key_set_id"]
    else:
        recovery["saved_files"]["recovered"]["sha256"] = "b" * 64
    result, outcomes = verify()
    assert result["assessment"] == "fail"
    assert outcomes["fresh_matched_recovery_delivery"] == "fail"


def test_incomplete_recovery_keeps_a_verified_refusal(tmp_path):
    case, _, recovery, _, verify = saved_pair(tmp_path)
    recovery["saved_files"].pop("recovered")
    recovery["cleanup"]["confirmed"] = False
    result, outcomes = verify()
    assert result["assessment"] == "inconclusive" and not result["cleanup_verified"]
    assert outcomes["negotiated_max_plus_one_refused"] == "pass"
    assert outcomes["fresh_matched_recovery_delivery"] == "inconclusive"
    assert outcomes["both_children_confirmed_cleanup"] == "inconclusive"
    assert result["recovery_radio_run_id"] == case["run_ids"][1]
