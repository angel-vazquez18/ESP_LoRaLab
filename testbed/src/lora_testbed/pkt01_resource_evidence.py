"""Read the saved PKT-01 C3 refusal and recovery evidence."""

import hashlib
import json
import re

from .experiments_v2 import Radio, ldro_enabled

MAX_REFUSAL_TRACE_BYTES = 1024 * 1024
TRANSPORT_BUFFERS = {"serial_rx", "serial_tx_queued"}
WORKLOAD_BUFFERS = {"artifacts_reserved", "diagnostic"}


def _refusal_trace(record, proof, read_content):
    trace = record.get("saved_files", {}).get("wire") or {}
    size, digest = trace.get("length_bytes"), trace.get("sha256")
    if (
        type(size) is not int
        or not 0 < size <= MAX_REFUSAL_TRACE_BYTES
        or not digest
        or not record.get("wire_sha256")
    ):
        return None
    try:
        with read_content(record["id"], "wire").open("rb") as stream:
            data = stream.read(size + 1)
        if len(data) != size or hashlib.sha256(data).hexdigest() != digest:
            return False
        if record.get("wire_sha256") != digest:
            return False
        exchanges = [json.loads(line) for line in data.splitlines()]
        commands = [
            row
            for row in exchanges
            if row["direction"] == "host_to_node" and row["record"].get("kind") != "session.setup"
        ]
        names = [row["record"]["name"] for row in commands]
        if {"run.arm", "run.start"}.intersection(names) or names.count("run.prepare") != 1:
            return False
        [prepare] = [row for row in commands if row["record"]["name"] == "run.prepare"]
        reply = proof["reply"]
        replies = [
            row["record"]
            for row in exchanges[exchanges.index(prepare) + 1 :]
            if row["direction"] == "node_to_host"
            and row["role"] == proof["role"]
            and row["record"]["command_id"] == reply["command_id"]
        ]
        command = prepare["record"]
        return (
            replies == [reply]
            and prepare["role"] == proof["role"]
            and command["command_id"] == reply["command_id"]
            and command["command_seq"] == reply["command_seq"]
            and command["target_boot_id"] == reply["boot_id"]
            and command["run_id"] == record["id"]
            and command["args"]["spec"]["message_bytes"] == proof["requested_message_bytes"]
        )
    except (OSError, ValueError, TypeError, KeyError):
        return None


def _refusal_checks(case, record, proof, expected_bindings, read_content):
    checks = dict.fromkeys(
        (
            "negotiated_max_plus_one_refused",
            "idle_and_configuration_preserved",
            "observed_workload_buffers_preserved",
            "refused_before_arm_or_start",
        )
    )
    role = proof.get("role")
    before, after = (proof.get(field) or {} for field in ("status_before", "status_after"))
    reply = proof.get("reply") or {}
    snapshots = {
        key: status.get("memory", {}).get("buffers")
        for key, status in (("before", before), ("after", after))
    }
    try:
        limits = proof["advertised_limits"]
        target = case.get("target_role")
        cap = case.get("target_message_limit") if target else case["planning_message_limit"]
        binding = expected_bindings[role]
        target_caps = [
            status["capability_availability"]["resource_limits"]["execution_limits"][
                "max_message_bytes"
            ]
            for status in (before, after)
        ]
        checks["negotiated_max_plus_one_refused"] = (
            set(limits) == {"A", "B"}
            and all(type(limit) is int and 1 <= limit <= 65536 for limit in limits.values())
            and (role == target if target else cap == min(limits.values()))
            and target_caps == [cap, cap]
            and limits[role] == cap
            and proof["requested_message_bytes"] == case["message_bytes"] == cap + 1
            and (reply["device_id"], reply["boot_id"]) == (binding["device_id"], binding["boot_id"])
            and reply["ok"] is False
            and reply["error"]["code"] == "RESOURCE_LIMIT"
            and record["physical_bindings"] == expected_bindings
        )
    except (TypeError, ValueError, KeyError):
        pass
    try:
        settings = record["applied_settings"][role]
        checks["idle_and_configuration_preserved"] = (
            before["uptime_us"] <= reply["uptime_us"] <= after["uptime_us"]
            and all(
                status["state"] == "idle"
                and status["node_role"] == role
                and status["run_id"] is None
                and status["operation_id"] is None
                and status["security_ready"] is (case["security"] == "aes128_gcm")
                and all(
                    status[key] == settings[key] for key in ("radio", "link", "config_revision")
                )
                for status in (before, after)
            )
            and all(before[key] == after[key] for key in ("reset_cause", "audio_state"))
        )
    except (TypeError, KeyError):
        pass
    try:
        left, right = snapshots["before"], snapshots["after"]
        if WORKLOAD_BUFFERS <= left.keys() and WORKLOAD_BUFFERS <= right.keys():
            artifact_before, artifact_after = (
                proof[field]["artifacts"] for field in ("artifacts_before", "artifacts_after")
            )
            checks["observed_workload_buffers_preserved"] = (
                {key: count for key, count in left.items() if key not in TRANSPORT_BUFFERS}
                == {key: count for key, count in right.items() if key not in TRANSPORT_BUFFERS}
                and before["memory"]["allocation_failures"]
                == after["memory"]["allocation_failures"]
                and artifact_before == artifact_after
            )
    except (AttributeError, TypeError, KeyError):
        pass
    if reply and all(key in record for key in ("prepared", "events", "verification")):
        checks["refused_before_arm_or_start"] = (
            record["prepared"] == {}
            and record["events"] == []
            and record["verification"] is None
            and not record.get("evidence_error")
            and _refusal_trace(record, proof, read_content)
        )
    return checks, snapshots


def _requested_recovery_settings(case, refusal, recovery):
    try:
        radio, link = case["requested_settings"], case["requested_link"]
        expected = {**radio, "ldro_enabled": ldro_enabled(Radio.model_validate(radio))}
        for record in (refusal, recovery):
            plan, applied = record["plan"], record["applied_settings"]
            if set(applied) != {"A", "B"}:
                return None
            if plan["radio"] != radio or plan["link"] != link:
                return False
            if any(
                value["radio"] != expected or value["link"] != link for value in applied.values()
            ):
                return False
        return True
    except (AttributeError, TypeError, KeyError, ValueError):
        return None


def _recovery_check(case, refusal, recovery, expected_bindings):
    try:
        source = recovery["saved_files"]["source"]
        received = recovery["saved_files"]["recovered"]
        verification = recovery["verification"]
        accounting = recovery["accounting"]
        old_security, fresh_security = refusal["security"], recovery["security"]
        if not verification or not accounting:
            return None
        digest = verification["sha256"]
        plan = recovery["plan"]
        payload_bytes = plan["spec"]["message_bytes"]
        expected_bytes = case.get("control_message_bytes", payload_bytes)
        security = case["security"]
        fresh_keys = (
            old_security["key_set_id"] is fresh_security["key_set_id"] is None
            if security == "none"
            else bool(old_security["key_set_id"] and fresh_security["key_set_id"])
            and old_security["key_set_id"] != fresh_security["key_set_id"]
            and old_security["keys_retired_on_host"]
            is fresh_security["keys_retired_on_host"]
            is True
        )
        return (
            case["run_ids"] == [refusal["id"], recovery["id"]]
            and refusal["id"] != recovery["id"]
            and refusal["status"] == recovery["status"] == "completed"
            and refusal["physical_bindings"] == recovery["physical_bindings"] == expected_bindings
            and f"{refusal['sender']}_TO_{refusal['receiver']}" == case["direction"]
            and (refusal["sender"], refusal["receiver"])
            == (recovery["sender"], recovery["receiver"])
            and refusal["session_id"] != recovery["session_id"]
            and refusal["host_transaction"]["end_ns"] <= recovery["host_transaction"]["start_ns"]
            and refusal["plan"] == plan
            and 0 < payload_bytes == expected_bytes < case["message_bytes"]
            and all(
                refusal["applied_settings"][role][key] == recovery["applied_settings"][role][key]
                for role in ("A", "B")
                for key in ("radio", "link")
            )
            and old_security["profile"] == fresh_security["profile"] == security
            and fresh_keys
            and verification["bytes_equal"] is True
            and accounting["delivered_messages"] == 1
            and accounting["evidence_complete"] is True
            and accounting["verified_delivered_bytes"] == payload_bytes
            and source["length_bytes"]
            == received["length_bytes"]
            == verification["length_bytes"]
            == payload_bytes
            and source["sha256"] == received["sha256"] == digest
            and bool(re.fullmatch(r"[0-9a-f]{64}", digest))
        )
    except (TypeError, KeyError):
        return None


def assess(case, refusal, recovery, read_content, *, expected_bindings):
    """Return a bounded projection while retaining the original records for review."""
    refusal, recovery = refusal or {}, recovery or {}
    proof = refusal.get("resource_refusal") or {}
    checks, snapshots = _refusal_checks(case, refusal, proof, expected_bindings, read_content)
    checks["fresh_matched_recovery_delivery"] = _recovery_check(
        case, refusal, recovery, expected_bindings
    )
    checks["requested_recovery_settings_applied"] = _requested_recovery_settings(
        case, refusal, recovery
    )
    observed = [record for record in (refusal, recovery) if record.get("id")]
    cleanup = (
        bool(observed)
        and case.get("run_ids") == [record["id"] for record in observed]
        and all((record.get("cleanup") or {}).get("confirmed") is True for record in observed)
    )
    checks["both_children_confirmed_cleanup"] = True if cleanup and len(observed) == 2 else None
    outcomes = {True: "pass", False: "fail", None: "inconclusive"}
    return {
        "assessment": "fail"
        if False in checks.values()
        else ("inconclusive" if None in checks.values() else "pass"),
        "cleanup_verified": cleanup,
        "assertions": [
            {"code": code, "outcome": outcomes[result]} for code, result in checks.items()
        ],
        "refused_role": proof.get("role"),
        "target_role": case.get("target_role"),
        "target_message_limit": case.get("target_message_limit"),
        "target_limit_preflight": refusal.get("resource_preflight"),
        "negotiated_limits": proof.get("advertised_limits"),
        "refusal_radio_run_id": refusal.get("id"),
        "recovery_radio_run_id": recovery.get("id"),
        "requested_radio": case.get("requested_settings"),
        "recovery_radio": (recovery.get("plan") or {}).get("radio"),
        "buffer_snapshots": snapshots,
        "buffer_scope": "Retained status snapshots of reported workload and serial occupancy",
        "hardware_validated": False,
    }
