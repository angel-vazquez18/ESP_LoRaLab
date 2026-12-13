"""Receiver-local PKT-02 bounds and malformed or partial archived child receipts."""

import hashlib
import json
from copy import deepcopy
from uuid import UUID

import pytest

from lora_testbed import packet_loss_timing as timing
from lora_testbed.experiments_v2 import KnownDataPlan, ldro_enabled
from lora_testbed.run_protocol_v2 import schema_digest


def identifier(n):
    return str(UUID(int=n))


@pytest.mark.parametrize(
    ("arm", "budget", "limit_ms", "expected"),
    [
        # Reported arm and prepared budget from the two original native A-to-B children.
        (184864710, 5068608, 317811, 189933318),
        (200549480, 4895712, 300522, 205445192),
        # Synthetic tighter child cap exercises only the portable arithmetic.
        (200549480, 4895712, 1000, 201549480),
    ],
)
def test_declared_floor_uses_receiver_deadline_and_tighter_prepared_limit(
    arm, budget, limit_ms, expected
):
    duration, floor = timing._timeout_floor(arm, budget, limit_ms)
    assert duration == min(budget, limit_ms * 1000) and floor == expected


def partial_inputs():
    plan = KnownDataPlan.model_validate(
        {
            "spec": {
                "direction": "A_TO_B",
                "message_count": 1,
                "message_bytes": 1200,
                "security": "aes128_gcm",
            },
            "link": {"fragment_payload_bytes": 160, "max_retries": 0, "ack_mode": "none"},
        }
    )
    bindings = {
        r: {
            "device_id": "esp-00000000000" + n,
            "boot_id": "esp-00000000000" + n + ":1",
            "role": r,
            "connection_id": identifier(i + 1),
        }
        for i, (r, n) in enumerate((("A", "a"), ("B", "b")))
    }
    ident = {
        r: {
            **b,
            "firmware_build_id": "fixture",
            "capabilities": {"resource_limits": {"execution": {"schema_sha256": schema_digest()}}},
        }
        for r, b in bindings.items()
    }
    record = dict(
        id=identifier(4),
        wire_run_id=identifier(5),
        session_id="0123456789abcdef",
        numbered_count=10,
        sender="A",
        receiver="B",
        message_id=3,
        plan=plan.model_dump(),
        identities=ident,
        physical_bindings=bindings,
        execution_schema_sha256=schema_digest(),
        applied_settings={
            "B": {
                "config_revision": 1,
                "radio": {**plan.radio.model_dump(), "ldro_enabled": ldro_enabled(plan.radio)},
                "link": plan.link.model_dump(),
            }
        },
        events=[],
        lab={
            "role": "B",
            "injection": {
                "injection_id": identifier(6),
                "stage": "rx_before_reassembly",
                "action": "drop",
                "message_id": 3,
                "fragment_index": 4,
                "attempt_index": 1,
                "byte_offset": None,
                "xor_mask": None,
                "block_size": None,
            },
        },
    )
    event = {
        "v": 2,
        "kind": "event",
        "name": "message.missing",
        "device_id": bindings["B"]["device_id"],
        "boot_id": bindings["B"]["boot_id"],
        "node_role": "B",
        "uptime_us": 33000,
        "event_seq": 2,
        "run_id": record["wire_run_id"],
        "data": {"message_id": 3, "part_index": 0, "part_count": 1, "ranges": [[4, 4]]},
    }
    return record, {"direction": "node_event", "role": "B", "record": event}


def bind_file(record, rows):
    wire = b"".join(json.dumps(row, separators=(",", ":")).encode() + b"\n" for row in rows)
    digest = hashlib.sha256(wire).hexdigest()
    record.update(
        wire_bytes=len(wire),
        wire_sha256=digest,
        saved_files={"wire": {"sha256": digest, "length_bytes": len(wire)}},
    )
    return wire


@pytest.mark.parametrize(
    "defect",
    [
        "missing_terminal",
        "hash",
        "foreign_boot",
        "parent_reconnect",
        "wrong_member",
        "stored_event",
        "early_rollover",
        "reported_limit_float",
    ],
)
def test_partial_or_contradictory_receipts_never_verify(defect):
    r, row = partial_inputs()
    parent = deepcopy(r["physical_bindings"]["B"])
    rows = [row]
    if defect == "foreign_boot":
        row["record"]["boot_id"] = "esp-00000000000b:2"
    if defect == "parent_reconnect":
        parent["connection_id"] = identifier(8)
    if defect == "wrong_member":
        r["message_id"] = 3.0
    if defect == "early_rollover":
        second = deepcopy(row)
        second["record"].update(event_seq=3, uptime_us=10)
        rows.append(second)
    r["events"] = [{"role": "B", **deepcopy(x["record"])} for x in rows]
    if defect == "stored_event":
        r["events"][0]["uptime_us"] += 1
    wire = bind_file(r, rows)
    if defect == "hash":
        wire += b" "
    if defect == "reported_limit_float":
        r["saved_files"]["wire"]["length_bytes"] = float(len(wire))
    result = timing.assess_reassembly_deadline(r, wire, expected_receiver_binding=parent)
    assert result["assessment"] == "unavailable" and result["reason"]
    assert result["cessation"] is None and result["hardware_validated"] is False
    if defect in ("missing_terminal", "early_rollover"):
        assert result["observed_wire_reports"] == [
            {"name": "message.missing", "event_seq": 2, "local_us": 33000}
        ]


def test_file_size_bound_precedes_hash_or_child_access(monkeypatch):
    monkeypatch.setattr(timing, "MAX_WIRE_BYTES", 8)
    result = timing.assess_reassembly_deadline({}, b"0" * 9)
    assert result["assessment"] == "unavailable" and result["wire_sha256"] is None
    assert "oversized" in result["reason"]


@pytest.mark.parametrize(
    ("direction", "field"),
    [
        ("host_to_node", "v"),
        ("host_to_node", "kind"),
        ("node_to_host", "v"),
        ("node_to_host", "kind"),
    ],
)
def test_timing_does_not_restore_missing_command_or_reply_envelope_defaults(direction, field):
    record, event = partial_inputs()
    receiver = record["physical_bindings"]["B"]
    command = {
        "v": 2,
        "kind": "command",
        "command_id": identifier(10),
        "command_seq": 1,
        "client_id": identifier(11),
        "target_boot_id": receiver["boot_id"],
        "run_id": record["wire_run_id"],
        "name": "run.arm",
        "args": {"config_revision": 1},
    }
    reply = {
        "v": 2,
        "kind": "reply",
        "command_id": command["command_id"],
        "command_seq": 1,
        "device_id": receiver["device_id"],
        "boot_id": receiver["boot_id"],
        "uptime_us": 40000,
        "ok": True,
        "error": None,
        "result": {"role": "receiver", "receiver_ready": True, "arm_deadline_us": 5040000},
    }
    rows = [
        event,
        {"role": "B", "direction": "host_to_node", "record": command},
        {"role": "B", "direction": "node_to_host", "record": reply},
    ]
    del (command if direction == "host_to_node" else reply)[field]
    record["events"] = [{"role": "B", **event["record"]}]
    result = timing.assess_reassembly_deadline(
        record, bind_file(record, rows), expected_receiver_binding=receiver
    )
    assert result["assessment"] == "unavailable" and "envelope" in result["reason"]
    assert result["timer"] is None and len(result["observed_wire_reports"]) == 1
