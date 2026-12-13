"""Archived documents only. Every observation is inert and all digests are fixtures."""

import io
import json
from hashlib import sha256
from uuid import UUID
from zipfile import ZipFile

import pytest

from lora_testbed import run_protocol_v2
from lora_testbed.experiments_v2 import (
    Budget,
    KnownDataPlan,
    KnownDataSpec,
    Link,
    known_data,
    ldro_enabled,
)
from lora_testbed.sec02_saved_rejection import assess_case


def uid(number):
    return str(UUID(int=number))


def digest(data):
    return sha256(data).hexdigest()


def packed(document):
    return json.dumps(document).encode()


def zip_export(files, manifest_name, scope=None, *, invalid_member=None):
    hashes = {name: digest(content) for name, content in files.items()}
    if invalid_member:
        hashes[invalid_member] = "0" * 64
    manifest = {"record_version": 1, "scope": scope, "sha256": hashes} if scope else hashes
    buffer = io.BytesIO()
    with ZipFile(buffer, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
        archive.writestr(manifest_name, packed(manifest))
    return buffer.getvalue()


def radio_document(index, plan, nodes, group, issue):
    identifier = uid(index)
    session_id = f"{index:016x}"
    sender, receiver = plan.spec.direction.split("_TO_")
    source = known_data(plan.spec.source_seed, 1, plan.spec.message_bytes)
    source_hash = digest(source)
    negative = index == 2
    unexpected = negative and issue == "unexpected_delivery"
    delivered = not negative or unexpected
    settings = {
        "config_revision": index,
        "radio": plan.radio.model_dump() | {"ldro_enabled": ldro_enabled(plan.radio)},
        "link": plan.link.model_dump(),
    }
    child_events = []
    sequences = {"A": 0, "B": 0}

    def event(role, name, tick, data):
        sequences[role] += 1
        child_events.append(
            {
                "role": role,
                "v": 2,
                "kind": "event",
                "name": name,
                "node_role": role,
                "run_id": identifier,
                "event_seq": sequences[role],
                "uptime_us": tick,
                "device_id": nodes[role]["device_id"],
                "boot_id": nodes[role]["boot_id"],
                "data": data,
            }
        )

    for role in "AB":
        event(
            role,
            "run.prepared",
            10,
            {
                "config_revision": index,
                "budget": Budget(
                    ack_timeout_us=100,
                    reassembly_timeout_us=100,
                    processing_budget_us=0,
                    drain_us=0,
                ).model_dump(),
                "source_length_bytes": 64,
                "source_sha256": source_hash,
            },
        )
    frame = {
        "session_id": session_id,
        "frame_seq": 1,
        "message_id": 1,
        "fragment_index": 0,
    }
    wire_hash = ("b" if negative else "c") * 64
    if negative:
        # These are historical receipt fields. The test has no RF frame bytes.
        injection = {
            "injection_id": uid(19),
            "action": "xor_byte",
            "stage": "tx_after_protect",
            "message_id": 1,
            "fragment_index": 0,
            "attempt_index": 1,
            "byte_offset": 40 if group == "C1" else 104,
            "xor_mask": 1,
            "block_size": None,
        }
        applied = {
            **injection,
            "state": "applied",
            "target_frame_seq": 1,
            "frame_bytes": 120,
            "before_sha256": "a" * 64,
            "after_sha256": wire_hash,
            "applied_us": 20,
            "target_arrived_us": None,
        }
        event(sender, "fault.applied", 21, applied | {"session_id": session_id})
    event(
        sender,
        "tx.attempt",
        40,
        frame
        | {
            "attempt_index": 1,
            "status": "completed",
            "frame_type": "data",
            "frame_bytes": 120,
            "tx_command_us": 22,
            "tx_done_us": 39,
            "wire_sha256": wire_hash,
        },
    )
    event(
        receiver,
        "rx.frame",
        51,
        frame
        | {
            "source_role": sender,
            "frame_type": "data",
            "frame_bytes": 120,
            "rx_done_us": 50,
            "rssi_dbm": -35,
            "snr_db": 9,
            "crc_ok": not (negative and issue == "rf_crc"),
            "wire_sha256": wire_hash,
        },
    )
    if negative and issue != "missing_decision":
        event(
            receiver,
            "rx.rejected",
            52,
            frame
            | {
                "source_role": sender,
                "stage": "authentication",
                "reason": "authentication_failed",
                "related_injection_id": None,
                "rx_done_us": 49 if issue == "unbound_decision" else 50,
            },
        )
    if delivered:
        event(
            receiver,
            "rx.accepted",
            53,
            frame | {"source_role": sender, "payload_bytes": 64, "accepted_us": 53},
        )
    event(
        receiver,
        "message.result",
        55,
        {
            "message_id": 1,
            "status": "delivered" if delivered else "failed",
            "message_bytes": 64,
            "sha256": source_hash if delivered else None,
            "fragment_count": 1,
            "missing_count": int(not delivered),
            "missing_parts": int(not delivered),
            "first_fragment_us": 50 if delivered else None,
            "complete_us": 54 if delivered else None,
        },
    )
    if not delivered:
        event(
            receiver,
            "message.missing",
            56,
            {"message_id": 1, "part_index": 0, "part_count": 1, "ranges": [[0, 0]]},
        )
    summaries = {}
    for role in "AB":
        sending = role == sender
        summaries[role] = {
            "role": "sender" if sending else "receiver",
            "session_id": session_id,
            "config_revision": index,
            "intended_messages": 1,
            "started_messages": 1,
            "finished_messages": 1,
            "original_packets": int(sending),
            "tx_attempts": int(sending),
            "radio_observations": int(not sending),
            "accepted_fragments": int(delivered and not sending),
            "duplicates": 0,
            "delivered_messages": int(delivered and not sending),
            "failed_messages": int(not delivered and not sending),
            "useful_source_bytes": 64 if sending else 0,
            "useful_delivered_bytes": 64 if delivered and not sending else 0,
            "first_tx_command_us": 22 if sending else None,
            "last_tx_done_us": 39 if sending else None,
            "first_rx_us": None if sending else 50,
            "last_rx_us": None if sending else 50,
            "stop_reason": "timeout" if not delivered and not sending else "completed",
            "telemetry_drops": int(negative and issue == "telemetry_gap" and not sending),
            "validity_reasons": [],
            "cleanup_errors": [],
        }
        event(role, "run.summary", 60, summaries[role])
    wire_events = child_events.copy()
    if negative and issue == "event_differs_from_wire":
        child_events = [e for e in child_events if e["name"] != "rx.rejected"]
    wire = b"".join(
        packed(
            {
                "role": e["role"],
                "direction": "node_event",
                "record": {k: v for k, v in e.items() if k != "role"},
            }
        )
        + b"\n"
        for e in wire_events
    )
    contents = {
        "source": b"wrong bytes" if index == 3 and issue == "wrong_after_source" else source,
        "wire": wire,
    }
    if delivered:
        contents["recovered"] = (
            b"unverified" if index == 3 and issue == "wrong_recovery_artifact" else source
        )
    manifests, prepared = {}, {}
    for role in "AB":
        kind = "source" if role == sender else "recovered"
        artifact_id = uid(index * 10 + 3 + int(role == "B"))
        prepared[role] = {
            "artifact_id": artifact_id,
            "artifact_state": "committed" if kind == "source" else "reserved",
            "sha256": source_hash,
            "length_bytes": 64,
        }
        manifests[role] = {
            "kind": kind,
            "artifact_id": artifact_id,
            "state": "committed",
            "sha256": source_hash,
            "length_bytes": 64,
            "format": "known_data",
            "next_offset": 64,
            "in_use": False,
            "codec": None,
            "sample_rate_hz": None,
            "sample_count": None,
            "frame_count": None,
            "source_artifact_id": None,
        }
    source_code_hash = "d" * 64
    record = {
        "id": identifier,
        "status": "completed",
        "sender": sender,
        "receiver": receiver,
        "plan": plan.model_dump(),
        "session_id": session_id,
        "physical_bindings": nodes,
        "identities": {
            role: {**node, "firmware_build_id": "fixture"} for role, node in nodes.items()
        },
        "host_transaction": {"start_ns": 100 * index, "end_ns": 100 * index + 40, "elapsed_ns": 40},
        "host_source_sha256": source_code_hash,
        "host_sources": {"radio_runs.py": source_code_hash},
        "execution_schema_sha256": run_protocol_v2.schema_digest(),
        "applied_settings": {role: settings for role in "AB"},
        "verification": (
            {"bytes_equal": True, "sha256": source_hash, "length_bytes": 64} if delivered else None
        ),
        "security": {
            "profile": "aes128_gcm",
            "provisioned": {"A": True, "B": True},
            "keys_retired_on_host": True,
            "key_set_id": uid(3 if issue == "reused_key_set" else index + 3),
        },
        "lab": {
            "role": sender,
            "injection": injection,
            "report": {"session_id": session_id, "count": 1, "eof": True, "entries": [applied]},
        }
        if negative
        else None,
        "prepared": prepared,
        "accounting": {"evidence_complete": True},
        "readback_manifests": manifests,
        "summaries": summaries,
        "events": child_events,
        "cleanup": {"confirmed": True},
        "available_content": list(contents),
        "saved_files": {
            kind: {"length_bytes": len(raw), "sha256": digest(raw)}
            for kind, raw in contents.items()
        },
        "wire_sha256": digest(wire),
        "wire_bytes": len(wire),
    }
    files = {
        f"{identifier}.{'ndjson' if kind == 'wire' else kind + '.bin'}": raw
        for kind, raw in contents.items()
    }
    files["run.json"] = packed(record)
    return record, files


def archived_case(issue=None, *, group="C1", direction="A_TO_B"):
    variant = "ciphertext_bit" if group == "C1" else "tag_bit"
    scope = {
        "case_id": f"SEC-02-001-{group}-{variant}",
        "source_procedure_sha256": "0" * 64,
        "source_case_count": 12,
    }
    case = {
        "id": scope["case_id"],
        "group": group,
        "variant": variant,
        "action": variant,
        "direction": direction,
        "status": "completed",
        "driver": "fault_series",
        "trial_ids": [uid(21)],
        "cleanup_verified": True,
        "security": "aes128_gcm",
        "message_count": 1,
        "target_ordinal": 1,
        "message_bytes": 64,
        "fragment_payload_bytes": 160,
        "assessment": "pass",
    }
    nodes = {
        role: {
            "device_id": f"fixture-{role}",
            "boot_id": "boot",
            "role": role,
            "connection_id": uid(24 + i),
        }
        for i, role in enumerate("AB")
    }
    procedure = {
        "id": uid(23),
        "catalog_id": "SEC-02",
        "status": "completed",
        "cases": [case],
        "case_count": 1,
        "export_scope": scope,
        "physical_bindings": nodes,
        "source_sha256": {"testbed/src/lora_testbed/radio_runs.py": "d" * 64},
    }
    plan = KnownDataPlan(
        link=Link(ack_mode="none"),
        spec=KnownDataSpec(direction=direction, message_count=1, security="aes128_gcm"),
    )
    trial = {
        "trial_id": uid(21),
        "children": {},
        "child_wire_sha256": {},
        "status": "completed",
        "cleanup_confirmed": True,
    }
    archives = {}
    for index, stage in enumerate(("before", "fault", "after"), 1):
        record, files = radio_document(index, plan, nodes, group, issue)
        identifier = record["id"]
        trial["children"][stage] = identifier
        trial["child_wire_sha256"][stage] = (
            "8" * 64 if stage == "fault" and issue == "wire_substitution" else record["wire_sha256"]
        )
        archives[identifier] = zip_export(
            files,
            "sha256.json",
            invalid_member="run.json"
            if stage == "after" and issue == "bad_child_manifest"
            else None,
        )
    ledger = {
        "id": 1,
        "run_id": procedure["id"],
        "case_id": case["id"],
        "document": trial,
    }
    files = {"procedure.json": packed(procedure), "evidence.jsonl": packed(ledger) + b"\n"}
    return zip_export(
        files,
        "manifest.json",
        scope,
        invalid_member="evidence.jsonl" if issue == "bad_case_manifest" else None,
    ), archives


@pytest.mark.parametrize(("group", "direction"), [("C1", "A_TO_B"), ("C2", "B_TO_A")])
def test_verified_archive_assessment_is_sanitized(group, direction):
    procedure, archives = archived_case(group=group, direction=direction)
    report = assess_case(procedure, archives)
    assert report["outcome"] == "pass", report
    assert report["hardware_qualified"] is False
    assert report["receiver"]["rejection_stage"] == "authentication"
    assert report["receiver"]["summary_application_deliveries"] == 0
    assert report["controls"] == {
        "before": {"verified_delivery": True},
        "after": {"verified_delivery": True},
    }
    assert report["procedure_archive_sha256"] == digest(procedure)
    assert report["archives"]["fault"]["archive_sha256"] == digest(archives[uid(2)])
    assert not {"xor_mask", "byte_offset", "fault.applied", "injection_id"} & set(
        packed(report).decode().replace('"', " ").split()
    )


@pytest.mark.parametrize(
    ("issue", "outcome", "finding"),
    [
        ("rf_crc", "inconclusive", "matched_authentication_rejection"),
        ("missing_decision", "inconclusive", "retained_receiver_decision"),
        ("unbound_decision", "inconclusive", "matched_authentication_rejection"),
        ("telemetry_gap", "inconclusive", "reconciled_rejection_totals"),
        ("event_differs_from_wire", "inconclusive", "radio_event_binding"),
        ("unexpected_delivery", "fail", "unexpected_receiver_acceptance_or_delivery"),
        ("wrong_after_source", "inconclusive", "matched_radio_workload"),
        ("wrong_recovery_artifact", "inconclusive", "positive_control_payload_and_delivery"),
        ("reused_key_set", "inconclusive", "fresh_ordered_controls"),
        ("wire_substitution", "inconclusive", "original_radio_files"),
        ("bad_child_manifest", "inconclusive", "radio_manifest"),
        ("bad_case_manifest", "inconclusive", "procedure_manifest"),
    ],
)
def test_saved_status_cannot_override_conflicting_or_incomplete_evidence(issue, outcome, finding):
    report = assess_case(*archived_case(issue))
    assert (report["outcome"], report["finding"]) == (outcome, finding)
    assert report["hardware_qualified"] is False


def test_all_three_original_archives_are_required():
    procedure, archives = archived_case()
    del archives[uid(3)]
    report = assess_case(procedure, archives)
    assert report["outcome"] == "inconclusive"
    assert report["finding"] == "three_linked_radio_archives"
