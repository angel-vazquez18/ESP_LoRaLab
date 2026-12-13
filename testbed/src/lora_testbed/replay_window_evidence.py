"""Offline SEC-03 C2 assessment from public v7 observations.

A bundle contains format, status, source_revision, numbered radio run records
in members, and a separate replay_events slice. Optional source_dirty and
provenance describe the saved bundle's source. Members use the host's saved radio record
fields. Replay events use its role-tagged v7 event shape. Preserve the intervening
receiver observations between the preceding delivery and fresh receipt in the
replay slice. The final member carries the host's per-node cleanup results.
The current physical C2 runner remains unavailable.
"""

import json
import re
from hashlib import sha256

from . import rf_events_v2, run_protocol_v2
from .experiments_v2 import KnownDataPlan, known_data, ldro_enabled
from .radio_accounting import reconcile
from .session_keys import require_public_metadata
from .v2 import unique_object

FORMAT = "sec03-c2-saved-v1"
MAX_BUNDLE_BYTES = 16 * 1024 * 1024
MIN_ORIGINALS = 132
MAX_ORIGINALS = 256
MIN_ADVANCE = 129
MAX_MEMBER_EVENTS = 64
MAX_REPLAY_EVENTS = 128
PROVENANCE = ("hardware", "simulated", "software_fixture", "native_fixture")
FRAME_FIELDS = ("session_id", "frame_seq", "message_id", "fragment_index")
PUBLIC_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


class EvidenceGap(ValueError):
    def __init__(self, code, explanation, *, outcome="inconclusive", evidence=()):
        super().__init__(explanation)
        self.code = code
        self.outcome = outcome
        self.evidence = list(evidence)


def require(condition, code, explanation, **details):
    if not condition:
        raise EvidenceGap(code, explanation, **details)


def events_for(events, role, name):
    return [event for event in events if event["role"] == role and event["name"] == name]


def ref(event):
    return {key: event[key] for key in ("role", "run_id", "event_seq", "name")}


def frame_identity(data):
    return tuple(data[key] for key in FRAME_FIELDS)


def event_tape(raw, first, limit):
    require(
        isinstance(raw, list) and 0 < len(raw) <= limit,
        "event_count",
        "The saved event slice is absent or exceeds its declared limit.",
    )
    previous = {}
    for record in raw:
        event = rf_events_v2.ADAPTER.validate_python(
            {k: v for k, v in record.items() if k != "role"}
        )
        role = record["role"]
        bound = first["physical_bindings"][role]
        last_sequence, last_time = previous.get(role, (0, 0))
        require(
            event.node_role == role
            and event.run_id == first["wire_run_id"]
            and (event.device_id, event.boot_id) == (bound["device_id"], bound["boot_id"])
            and last_sequence < event.event_seq
            and last_time <= event.uptime_us,
            "event_identity",
            "A role-local event is reordered or belongs to a different run, device or boot.",
            evidence=(ref(record),),
        )
        previous[role] = (event.event_seq, event.uptime_us)
    return raw


def inspect_member(member, first, ordinal, count, plan, schema):
    sender, receiver = first["sender"], first["receiver"]
    member_ref = {"member_id": member["id"], "message_id": ordinal}
    require(
        member["message_id"] == ordinal
        and member["numbered_count"] == count
        and member["execution_schema_sha256"] == schema
        and all(
            member[field] == first[field]
            for field in (
                "wire_run_id",
                "session_id",
                "sender",
                "receiver",
                "physical_bindings",
                "identities",
                "applied_settings",
                "plan",
                "host_source_sha256",
            )
        )
        and member.get("provenance") == first.get("provenance")
        and member["security"]["profile"] == "aes128_gcm"
        and member["security"]["key_set_id"] == first["security"]["key_set_id"]
        and member["security"]["provisioned"] == {"A": True, "B": True},
        "member_identity",
        "A numbered member does not share the pinned run, session, key set, builds or settings.",
        evidence=(member_ref,),
    )
    require(
        member["status"] == "completed"
        and not member.get("evidence_error")
        and member["cleanup"]["confirmed"] is True
        and (member["cleanup"].get("session_retained") is True) == (ordinal < count)
        and all(
            member["summaries"][role]["telemetry_drops"] == 0
            and member["summaries"][role]["stop_reason"] == "completed"
            and not member["summaries"][role].get("cleanup_errors")
            and member["summaries"][role]["session_id"] == first["session_id"]
            and member["summaries"][role]["config_revision"]
            == first["applied_settings"][role]["config_revision"]
            for role in ("A", "B")
        ),
        "member_completion",
        "A numbered member is incomplete, has telemetry loss or lacks session continuity.",
        evidence=(member_ref,),
    )
    expected = known_data(plan.spec.source_seed, ordinal, plan.spec.message_bytes)
    digest = sha256(expected).hexdigest()
    verify = member["verification"]
    require(
        verify["bytes_equal"] is True
        and verify["length_bytes"] == len(expected)
        and verify["sha256"] == digest,
        "member_content",
        "A member lacks verified readback matching its independently derived known-data digest.",
        evidence=(member_ref,),
    )
    events = event_tape(member["events"], first, MAX_MEMBER_EVENTS)
    try:
        accounting = reconcile(member, expected)
    except ValueError:
        raise EvidenceGap(
            "member_accounting",
            "A member's retained DATA and receiver counts do not reconcile.",
            evidence=(member_ref,),
        ) from None
    require(
        accounting["data_originals"] == accounting["data_attempts"] == 1
        and accounting["accepted_fragments"] == accounting["delivered_messages"] == 1,
        "member_accounting",
        "Each numbered member needs one original DATA attempt, insertion and delivery.",
        evidence=(member_ref,),
    )
    (tx,) = events_for(events, sender, "tx.attempt")
    (rx,) = events_for(events, receiver, "rx.frame")
    (inserted,) = events_for(events, receiver, "rx.accepted")
    (delivery,) = events_for(events, receiver, "message.result")
    expected_identity = (first["session_id"], ordinal, ordinal, 0)
    require(
        all(frame_identity(event["data"]) == expected_identity for event in (tx, rx, inserted))
        and tx["data"].get("wire_sha256") == rx["data"].get("wire_sha256") is not None
        and tx["data"]["frame_bytes"] == rx["data"]["frame_bytes"]
        and tx["data"]["tx_done_us"] <= tx["uptime_us"]
        and rx["data"]["rx_done_us"] <= rx["uptime_us"]
        and inserted["data"]["accepted_us"] <= inserted["uptime_us"]
        and delivery["data"]["complete_us"] <= delivery["uptime_us"]
        and rx["event_seq"] < inserted["event_seq"] < delivery["event_seq"]
        and rx["data"]["rx_done_us"]
        <= inserted["data"]["accepted_us"]
        <= delivery["data"]["complete_us"],
        "member_frame",
        "A member lacks an ordered exact original, CRC-valid arrival, insertion and delivery.",
        evidence=map(ref, (tx, rx, inserted, delivery)),
    )
    return tx, rx, delivery


def inspect_replay(first, proofs, member_events, replay_events):
    sender, receiver = first["sender"], first["receiver"]
    events = event_tape(replay_events, first, MAX_REPLAY_EVENTS)
    applied = events_for(events, sender, "fault.applied")
    replay_tx = events_for(events, sender, "fault.tx")
    replay_rx = events_for(events, receiver, "rx.frame")
    rejection = events_for(events, receiver, "rx.rejected")
    require(
        all(len(rows) == 1 for rows in (applied, replay_tx, replay_rx)),
        "replay_observations",
        "Exact retained transmission and its CRC-valid arrival are required.",
        evidence=map(ref, (*applied, *replay_tx, *replay_rx)),
    )
    target, sent, arrival = (rows[0] for rows in (applied, replay_tx, replay_rx))
    original = proofs[0][0]["data"]
    t, tx, rx = (event["data"] for event in (target, sent, arrival))
    digest = original["wire_sha256"]
    require(
        t["session_id"] == first["session_id"]
        and (t["action"], t["stage"], t["state"]) == ("replay", "tx_retained", "fired")
        and (t["target_frame_seq"], t["message_id"], t["fragment_index"], t["attempt_index"])
        == (1, 1, 0, 1)
        and t["injection_id"] == tx["injection_id"]
        and tx["status"] == "completed"
        and tx["tx_command_us"] is not None
        and tx["tx_done_us"] is not None
        and tx["tx_command_us"] <= t["applied_us"] <= tx["tx_done_us"] <= sent["uptime_us"]
        and target["event_seq"] < sent["event_seq"]
        and t["frame_bytes"] == tx["frame_bytes"] == rx["frame_bytes"] == original["frame_bytes"]
        and t["before_sha256"]
        == t["after_sha256"]
        == tx["wire_sha256"]
        == rx["wire_sha256"]
        == digest
        and all(frame_identity(data) == frame_identity(original) for data in (tx, rx))
        and rx["frame_type"] == "data"
        and rx["source_role"] == sender
        and rx["crc_ok"] is True
        and rx["rx_done_us"] <= arrival["uptime_us"],
        "retained_frame",
        "Original, retained transmission and CRC-valid arrival evidence do not match.",
        evidence=map(ref, (target, sent, arrival)),
    )
    before = [p for p in proofs if p[2]["event_seq"] < arrival["event_seq"]]
    if (
        len(before) >= 1 + MIN_ADVANCE
        and before[-1][2]["data"]["complete_us"] < rx["rx_done_us"]
        and before[-1][0]["event_seq"] < target["event_seq"]
        and before[-1][0]["data"]["tx_done_us"] <= tx["tx_command_us"]
    ):
        duplicate = [
            event
            for event in events_for(events, receiver, "rx.accepted")
            if event["event_seq"] == arrival["event_seq"] + 1
            and frame_identity(event["data"]) == frame_identity(original)
            and event["data"]["source_role"] == sender
            and rx["rx_done_us"] <= event["data"]["accepted_us"] <= event["uptime_us"]
        ]
        require(
            not duplicate,
            "unexpected_replay_delivery",
            "The matched old frame was inserted again after the replay window advanced.",
            outcome="fail",
            evidence=map(ref, duplicate),
        )
    require(
        len(rejection) == 1,
        "replay_observations",
        "The matched arrival needs one observed receiver decision.",
        evidence=map(ref, (arrival, *rejection)),
    )
    (decision,) = rejection
    reject = decision["data"]
    require(
        reject["stage"] == "replay"
        and reject["reason"] == "too_old"
        and frame_identity(reject) == frame_identity(original)
        and reject["source_role"] == sender
        and reject["related_injection_id"] in (None, t["injection_id"])
        and reject["rx_done_us"] == rx["rx_done_us"]
        and decision["event_seq"] == arrival["event_seq"] + 1,
        "too_old_decision",
        "The matched receiver arrival lacks its immediately recorded too-old decision.",
        evidence=map(ref, (arrival, decision)),
    )
    after = [p for p in proofs if p[1]["event_seq"] > decision["event_seq"]]
    require(
        len(before) >= 1 + MIN_ADVANCE
        and bool(after)
        and len(before) + len(after) == len(proofs)
        and before[-1][2]["data"]["complete_us"]
        < rx["rx_done_us"]
        < after[0][1]["data"]["rx_done_us"]
        and before[-1][0]["event_seq"]
        < target["event_seq"]
        < sent["event_seq"]
        < after[0][0]["event_seq"]
        and before[-1][0]["data"]["tx_done_us"] <= tx["tx_command_us"]
        and tx["tx_done_us"] <= after[0][0]["data"]["tx_command_us"],
        "window_advance_or_recovery",
        "Prove 129 later deliveries before replay and fresh same-session delivery afterward.",
        evidence=map(ref, (sent, arrival, decision)),
    )
    start = before[-1][2]["event_seq"]
    finish = after[0][1]["event_seq"]
    interval = [
        event
        for event in (*member_events, *events)
        if event["role"] == receiver and start < event["event_seq"] < finish
    ]
    interval.sort(key=lambda event: event["event_seq"])
    receiver_span = [before[-1][2], *interval, after[0][1]]
    require(
        len(interval) == finish - start - 1
        and all(
            right["event_seq"] == left["event_seq"] + 1 and right["uptime_us"] >= left["uptime_us"]
            for left, right in zip(receiver_span, receiver_span[1:], strict=False)
        ),
        "replay_event_gap",
        "Receiver evidence between the preceding delivery and fresh receipt has a gap or overlap.",
        evidence=map(ref, (before[-1][2], arrival, decision, after[0][1])),
    )
    inserted_or_delivered = [
        event
        for event in interval
        if event["name"] == "rx.accepted"
        or (event["name"] == "message.result" and event["data"]["status"] == "delivered")
    ]
    require(
        not inserted_or_delivered,
        "unexpected_replay_delivery",
        "The bound receiver trace recorded an insertion or delivery in the replay interval.",
        outcome="fail",
        evidence=map(ref, inserted_or_delivered),
    )
    return {
        "original_frame_sha256": digest,
        "later_sequences_before_replay": len(before) - 1,
        "first_recovery_message_id": after[0][2]["data"]["message_id"],
        "evidence": list(map(ref, (target, sent, arrival, decision, after[0][2]))),
    }


def assess_replay_window(bundle):
    """Return an offline finding and raw references, with physical qualification unset."""
    report = {
        "outcome": "inconclusive",
        "hardware_qualified": False,
        "originals": [],
        "exclusions": [],
    }
    try:
        require_public_metadata(bundle)
        require(
            bundle["format"] == FORMAT and re.fullmatch(r"[0-9a-f]{40}", bundle["source_revision"]),
            "format",
            "Use a versioned bundle with an exact source revision.",
        )
        require(
            bundle.get("status") == "completed"
            and not bundle.get("error")
            and not bundle.get("evidence_error"),
            "bundle_completion",
            "The source case is unfinished, abandoned or recorded a blocking error.",
        )
        members = bundle["members"]
        require(
            isinstance(members, list) and MIN_ORIGINALS <= len(members) <= MAX_ORIGINALS,
            "member_count",
            "The numbered case needs 132 to 256 independently verified originals.",
        )
        first = members[0]
        require(
            ("source_dirty" not in bundle or type(bundle["source_dirty"]) is bool)
            and ("provenance" not in bundle or bundle["provenance"] in PROVENANCE)
            and ("provenance" not in first or first["provenance"] in PROVENANCE),
            "source_provenance",
            "Source dirty state and declared provenance must use the saved bundle vocabulary.",
        )
        plan = KnownDataPlan.model_validate(first["plan"])
        sender, receiver = first["sender"], first["receiver"]
        schema = run_protocol_v2.schema_digest()
        require(
            (sender, receiver) in (("A", "B"), ("B", "A"))
            and plan.spec.direction == f"{sender}_TO_{receiver}"
            and plan.spec.source == "known_data"
            and plan.spec.security == "aes128_gcm"
            and plan.spec.message_count == 1
            and plan.spec.message_bytes <= plan.link.fragment_payload_bytes
            and plan.link.ack_mode == "none"
            and first["session_id"] != "0000000000000000"
            and re.fullmatch(r"[0-9a-f]{16}", first["session_id"])
            and re.fullmatch(r"[0-9a-f]{64}", first["host_source_sha256"]),
            "case_profile",
            "Use one fixed, protected, ACK-disabled direction with single-frame numbered members.",
        )
        require(
            set(first["physical_bindings"])
            == set(first["identities"])
            == set(first["applied_settings"])
            == {"A", "B"}
            and len({data["device_id"] for data in first["physical_bindings"].values()}) == 2
            and all(
                binding["role"] == role
                and binding["connection_id"]
                and all(
                    binding[key] == first["identities"][role][key]
                    for key in ("device_id", "boot_id")
                )
                and first["identities"][role]["firmware_build_id"]
                for role, binding in first["physical_bindings"].items()
            )
            and all(
                run_protocol_v2.AppliedConfiguration.model_validate(settings).radio.model_dump()
                == {**plan.radio.model_dump(), "ldro_enabled": ldro_enabled(plan.radio)}
                and settings["link"] == plan.link.model_dump()
                for settings in first["applied_settings"].values()
            ),
            "case_binding",
            "The case lacks two distinct bound devices with matching applied settings.",
        )
        require(
            PUBLIC_ID.fullmatch(first["wire_run_id"])
            and PUBLIC_ID.fullmatch(first["security"]["key_set_id"])
            and all(PUBLIC_ID.fullmatch(member["id"]) for member in members)
            and len({member["id"] for member in members}) == len(members),
            "case_identity",
            "A public run and key-set identifier and distinct saved member IDs are required.",
        )
        report["case_identity"] = {
            "source_revision": bundle["source_revision"],
            "execution_schema_sha256": schema,
            "direction": plan.spec.direction,
            "wire_run_id": first["wire_run_id"],
            "session_id": first["session_id"],
            "key_set_id": first["security"]["key_set_id"],
            **{field: bundle[field] for field in ("provenance", "source_dirty") if field in bundle},
            **({"archive_provenance": first["provenance"]} if "provenance" in first else {}),
        }
        proofs = []
        member_events = []
        last_by_role = {}
        for ordinal, member in enumerate(members, 1):
            proof = inspect_member(member, first, ordinal, len(members), plan, schema)
            for event in member["events"]:
                role = event["role"]
                value, timestamp = last_by_role.get(role, (0, 0))
                require(
                    value < event["event_seq"] and timestamp <= event["uptime_us"],
                    "member_event_order",
                    "Role-local event order changed between numbered members.",
                    evidence=(ref(event),),
                )
                last_by_role[role] = (event["event_seq"], event["uptime_us"])
            proofs.append(proof)
            member_events.extend(member["events"])
            report["originals"].append(
                {
                    "member_id": member["id"],
                    "message_id": ordinal,
                    "evidence": list(map(ref, proof)),
                }
            )
        report["replay"] = inspect_replay(first, proofs, member_events, bundle["replay_events"])
        details = members[-1]["cleanup"]["details"]
        require(
            set(details) == {"A", "B"}
            and all(
                item["confirmed"] is True
                and not item["errors"]
                and item["error"] is None
                and {"session closed", "idle confirmed"} <= set(item["steps"])
                for item in details.values()
            ),
            "cleanup",
            "Both final bound nodes must record session close and confirmed idle.",
            evidence=({"member_id": members[-1]["id"], "message_id": len(members)},),
        )
        report["outcome"] = "pass"
    except EvidenceGap as exc:
        report["outcome"] = exc.outcome
        report["exclusions"].append(
            {"code": exc.code, "reason": str(exc), "evidence": exc.evidence}
        )
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        report["exclusions"].append(
            {
                "code": "malformed_evidence",
                "reason": "Public v7 archive fields are missing, invalid or secret-bearing.",
                "evidence": [],
            }
        )
    return report


def assess_json(raw: bytes):
    """Assess a bounded saved bundle and retain the original byte fingerprint."""
    if not 0 < len(raw) <= MAX_BUNDLE_BYTES:
        raise ValueError("Expected a bounded SEC-03 case bundle")
    try:
        bundle = json.loads(raw, object_pairs_hook=unique_object)
        return {
            "bundle_sha256": sha256(raw).hexdigest(),
            **assess_replay_window(bundle),
        }
    except (RecursionError, ValueError):
        raise ValueError("Expected JSON evidence with distinct fields") from None
