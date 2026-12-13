"""SEC-03 C2 tests use digest-only saved observations and no radio backend."""

import json
import os
import subprocess
import sys
from hashlib import sha256
from pathlib import Path
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from lora_testbed import run_protocol_v2
from lora_testbed.app import create_app
from lora_testbed.experiments_v2 import KnownDataPlan, KnownDataSpec, known_data, ldro_enabled
from lora_testbed.replay_window_evidence import FORMAT, assess_replay_window

SESSION = "0102030405060708"
RUN = str(UUID(int=1))
SOURCE_REVISION = "0b4201bb7c1dc5b46649a5c4291876baf628a696"


def bundle(*, before=130, reverse=False, inserted_after_rejection=False):
    """Model the saved radio fields without building or transmitting packets."""
    sender, receiver = ("B", "A") if reverse else ("A", "B")
    plan = KnownDataPlan(
        spec=KnownDataSpec(
            direction=f"{sender}_TO_{receiver}", security="aes128_gcm", message_count=1
        )
    )
    bindings = {
        role: {
            "role": role,
            "device_id": f"esp-evidence-{role}",
            "boot_id": f"boot-{role}",
            "connection_id": str(UUID(int=index)),
        }
        for index, role in enumerate("AB", 10)
    }
    identities = {role: {**bindings[role], "firmware_build_id": "a" * 64} for role in "AB"}
    applied = {
        role: {
            "radio": {**plan.radio.model_dump(), "ldro_enabled": ldro_enabled(plan.radio)},
            "link": plan.link.model_dump(),
            "config_revision": index,
        }
        for index, role in enumerate("AB", 1)
    }
    common = {
        "wire_run_id": RUN,
        "session_id": SESSION,
        "sender": sender,
        "receiver": receiver,
        "plan": plan.model_dump(),
        "execution_schema_sha256": run_protocol_v2.schema_digest(),
        "host_source_sha256": "a" * 64,
        "provenance": "simulated",
        "numbered_count": 132,
        "status": "completed",
        "physical_bindings": bindings,
        "identities": identities,
        "applied_settings": applied,
        "security": {
            "profile": "aes128_gcm",
            "key_set_id": str(UUID(int=2)),
            "provisioned": {"A": True, "B": True},
        },
    }
    serials = {"A": 0, "B": 0}
    members, replay = [], []

    def event(role, name, time, data):
        serials[role] += 1
        return {
            "role": role,
            "node_role": role,
            "v": 2,
            "kind": "event",
            "run_id": RUN,
            "event_seq": serials[role],
            "uptime_us": time,
            "device_id": bindings[role]["device_id"],
            "boot_id": bindings[role]["boot_id"],
            "name": name,
            "data": data,
        }

    def data_identity(ordinal):
        return {
            "session_id": SESSION,
            "frame_seq": ordinal,
            "message_id": ordinal,
            "fragment_index": 0,
        }

    def rf_digest(ordinal):
        return sha256(f"fixture digest reference {ordinal}".encode()).hexdigest()

    def rx_record(ordinal, time):
        return {
            **data_identity(ordinal),
            "source_role": sender,
            "frame_type": "data",
            "frame_bytes": 120,
            "crc_ok": True,
            "rx_done_us": time,
            "wire_sha256": rf_digest(ordinal),
            "rssi_dbm": -81.0,
            "snr_db": 7.0,
        }

    def accepted_data(ordinal, time):
        return {
            **data_identity(ordinal),
            "source_role": sender,
            "payload_bytes": 64,
            "accepted_us": time,
        }

    for ordinal in range(1, 133):
        time = ordinal * 100
        payload = sha256(known_data(plan.spec.source_seed, ordinal, 64)).hexdigest()
        saved = [
            event(
                sender,
                "tx.attempt",
                time + 5,
                {
                    **data_identity(ordinal),
                    "frame_type": "data",
                    "frame_bytes": 120,
                    "attempt_index": 1,
                    "tx_command_us": time,
                    "tx_done_us": time + 5,
                    "status": "completed",
                    "wire_sha256": rf_digest(ordinal),
                },
            ),
            event(receiver, "rx.frame", time + 10, rx_record(ordinal, time + 10)),
            event(receiver, "rx.accepted", time + 12, accepted_data(ordinal, time + 12)),
            event(
                receiver,
                "message.result",
                time + 16,
                {
                    "message_id": ordinal,
                    "status": "delivered",
                    "message_bytes": 64,
                    "sha256": payload,
                    "fragment_count": 1,
                    "missing_count": 0,
                    "missing_parts": 0,
                    "first_fragment_us": time + 12,
                    "complete_us": time + 16,
                },
            ),
        ]
        summaries = {
            sender: {
                "original_packets": 1,
                "tx_attempts": 1,
                "useful_source_bytes": 64,
                "radio_observations": 0,
                "first_tx_command_us": time,
                "last_tx_done_us": time + 5,
            },
            receiver: {
                "original_packets": 0,
                "tx_attempts": 0,
                "accepted_fragments": 1,
                "delivered_messages": 1,
                "useful_delivered_bytes": 64,
                "radio_observations": 1,
                "duplicates": 0,
            },
        }
        for role, summary in summaries.items():
            summary.update(
                telemetry_drops=0,
                stop_reason="completed",
                session_id=SESSION,
                config_revision=applied[role]["config_revision"],
            )
        cleanup = {"confirmed": True, "session_retained": ordinal < 132}
        if ordinal == 132:
            cleanup["details"] = {
                role: {
                    "confirmed": True,
                    "error": None,
                    "errors": [],
                    "steps": ["run stopped", "session closed", "idle confirmed"],
                }
                for role in "AB"
            }

        members.append(
            {
                **common,
                "id": str(UUID(int=1_000 + ordinal)),
                "message_id": ordinal,
                "events": saved,
                "summaries": summaries,
                "cleanup": cleanup,
                "verification": {"bytes_equal": True, "length_bytes": 64, "sha256": payload},
            }
        )
        if ordinal == before:
            injection_id = str(UUID(int=3))
            replay += [
                event(
                    sender,
                    "fault.applied",
                    time + 31,
                    {
                        "injection_id": injection_id,
                        "session_id": SESSION,
                        "action": "replay",
                        "stage": "tx_retained",
                        "state": "fired",
                        "target_frame_seq": 1,
                        "message_id": 1,
                        "fragment_index": 0,
                        "attempt_index": 1,
                        "byte_offset": None,
                        "xor_mask": None,
                        "block_size": None,
                        "frame_bytes": 120,
                        "before_sha256": rf_digest(1),
                        "after_sha256": rf_digest(1),
                        "applied_us": time + 31,
                        "target_arrived_us": None,
                    },
                ),
                event(
                    sender,
                    "fault.tx",
                    time + 36,
                    {
                        **data_identity(1),
                        "injection_id": injection_id,
                        "frame_bytes": 120,
                        "status": "completed",
                        "wire_sha256": rf_digest(1),
                        "tx_command_us": time + 30,
                        "tx_done_us": time + 36,
                    },
                ),
                event(receiver, "rx.frame", time + 37, rx_record(1, time + 37)),
                event(
                    receiver,
                    "rx.rejected",
                    time + 37,
                    {
                        **data_identity(1),
                        "source_role": sender,
                        "stage": "replay",
                        "reason": "too_old",
                        "related_injection_id": None,
                        "rx_done_us": time + 37,
                    },
                ),
            ]
            if inserted_after_rejection:
                replay.append(
                    event(receiver, "rx.accepted", time + 38, accepted_data(1, time + 38))
                )
    return {
        "format": FORMAT,
        "status": "completed",
        "source_dirty": True,
        "provenance": "software_fixture",
        "source_revision": SOURCE_REVISION,
        "members": members,
        "replay_events": replay,
    }


@pytest.mark.parametrize("reverse", [False, True])
def test_c2_matches_retained_frame_and_later_recovery(reverse):
    report = assess_replay_window(bundle(reverse=reverse))
    assert report["outcome"] == "pass", report["exclusions"]
    assert report["hardware_qualified"] is False
    assert report["case_identity"]["source_dirty"] is True
    assert report["case_identity"]["provenance"] == "software_fixture"
    assert report["case_identity"]["archive_provenance"] == "simulated"
    assert len(report["originals"]) == 132
    assert report["replay"]["later_sequences_before_replay"] == 129
    assert report["replay"]["first_recovery_message_id"] == 131


@pytest.mark.parametrize("before", [129, 132])
def test_c2_requires_window_advance_and_same_session_recovery(before):
    report = assess_replay_window(bundle(before=before))
    assert report["outcome"] == "inconclusive"
    assert report["exclusions"][0]["code"] == "window_advance_or_recovery"
    assert report["hardware_qualified"] is False


@pytest.mark.parametrize(
    ("defect", "cause"),
    [
        ("hash", "retained_frame"),
        ("reason", "too_old_decision"),
        ("key_set", "member_identity"),
        ("boot", "event_identity"),
        ("unobserved_replay", "replay_observations"),
        ("reorder", "member_identity"),
        ("sequence_gap", "replay_event_gap"),
        ("telemetry_drop", "member_completion"),
        ("incomplete_member", "member_completion"),
        ("abandoned_case", "bundle_completion"),
        ("source_dirty", "source_provenance"),
        ("cleanup", "cleanup"),
        ("payload", "member_content"),
        ("receipt_clock", "member_frame"),
        ("trigger_clock", "retained_frame"),
        ("secret_field", "malformed_evidence"),
    ],
)
def test_c2_excludes_missing_or_inconsistent_evidence(defect, cause):
    evidence = bundle()
    members = evidence["members"]
    if defect == "hash":
        evidence["replay_events"][2]["data"]["wire_sha256"] = "f" * 64
    elif defect == "reason":
        evidence["replay_events"][3]["data"]["reason"] = "replay"
    elif defect == "key_set":
        members[130]["security"] = {**members[130]["security"], "key_set_id": str(UUID(int=7))}
    elif defect == "boot":
        members[25]["events"][2]["boot_id"] = "different-boot"
    elif defect == "unobserved_replay":
        evidence["replay_events"].pop(2)
    elif defect == "reorder":
        members[3], members[4] = members[4], members[3]
    elif defect == "sequence_gap":
        for member in members[130:]:
            for event in member["events"]:
                if event["role"] == "B":
                    event["event_seq"] += 1
    elif defect == "telemetry_drop":
        members[129]["summaries"]["B"]["telemetry_drops"] = 1
    elif defect == "incomplete_member":
        members[99]["status"] = "cancelled"
    elif defect == "abandoned_case":
        evidence["status"] = "interrupted"
    elif defect == "source_dirty":
        evidence["source_dirty"] = "unverified"
    elif defect == "cleanup":
        members[-1]["cleanup"]["details"]["A"]["steps"] = ["idle confirmed"]
    elif defect == "payload":
        members[17]["verification"]["sha256"] = "f" * 64
    elif defect == "receipt_clock":
        members[17]["events"][1]["uptime_us"] -= 1
    elif defect == "trigger_clock":
        evidence["replay_events"][0]["data"]["applied_us"] += 10
    elif defect == "secret_field":
        members[0]["security"]["tx_key_hex"] = "fixture field that must never be echoed"
    report = assess_replay_window(evidence)
    assert report["outcome"] == "inconclusive"
    assert report["exclusions"][0]["code"] == cause
    assert report["hardware_qualified"] is False
    assert "fixture field that must never be echoed" not in json.dumps(report)


def test_c2_observed_second_insertion_fails_assessment():
    report = assess_replay_window(bundle(inserted_after_rejection=True))
    assert report["outcome"] == "fail"
    assert report["exclusions"][0]["code"] == "unexpected_replay_delivery"
    assert report["exclusions"][0]["evidence"][0]["name"] == "rx.accepted"


def test_c2_observed_second_insertion_fails_without_rejection_event():
    evidence = bundle(inserted_after_rejection=True)
    replay = evidence["replay_events"]
    rejected = replay.pop(-2)
    assert rejected["name"] == "rx.rejected"
    replay[-1]["event_seq"] = rejected["event_seq"]
    report = assess_replay_window(evidence)
    assert report["outcome"] == "fail"
    assert report["exclusions"][0]["code"] == "unexpected_replay_delivery"


def test_saved_bundle_command_preserves_digest_and_rejects_invalid_inputs(tmp_path):
    script = Path(__file__).resolve().parents[2] / "scripts/check_replay_window.py"
    path = tmp_path / "bundle.json"
    raw = json.dumps(bundle()).encode()
    path.write_bytes(raw)
    result = subprocess.run(
        [sys.executable, str(script), str(path)], capture_output=True, check=False, timeout=10
    )
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["bundle_sha256"] == sha256(raw).hexdigest()
    assert report["hardware_qualified"] is False
    assert path.read_bytes() == raw

    path.write_text('{"format": 1, "format": 2}')
    invalid = subprocess.run(
        [sys.executable, str(script), str(path)], capture_output=True, check=False, timeout=10
    )
    assert invalid.returncode == 2
    assert b"distinct fields" in invalid.stderr

    pipe = tmp_path / "pipe"
    os.mkfifo(pipe)
    non_regular = subprocess.run(
        [sys.executable, str(script), str(pipe)], capture_output=True, check=False, timeout=10
    )
    assert non_regular.returncode == 2
    assert b"regular, bounded JSON" in non_regular.stderr


def test_saved_browser_review_uses_exact_bytes_and_leaves_hardware_inactive(tmp_path):
    app = create_app(data_dir=tmp_path)
    path = "/api/procedures/sec-03/evaluate-saved"
    original = json.dumps(bundle(reverse=True), indent=1).encode()
    with TestClient(app) as client:
        result = client.post(path, content=original)
        assert result.status_code == 200 and result.headers["cache-control"] == "no-store"
        assert result.json() == {
            "bundle_sha256": sha256(original).hexdigest(),
            **assess_replay_window(json.loads(original)),
        }
        assert result.json()["outcome"] == "pass"
        assert result.json()["hardware_qualified"] is False
        assert client.post(path, content=b'{"format":1,"format":2}').status_code == 422
        limit = 16 * 1024 * 1024
        assert client.post(path, content=b" " * (limit + 1)).status_code == 413
        assert app.state.host.radio.snapshot()["active"] is None
