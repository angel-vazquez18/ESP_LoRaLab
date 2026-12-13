"""Attribute ordinary known-DATA timing from retained node events, without issuing commands."""

import hashlib
import json
from collections import defaultdict

from pydantic import TypeAdapter, ValidationError

from . import clock_analysis as clock
from . import rf_events_v2 as rf
from .experiments_v2 import KnownDataPlan, airtime_us, known_data, ldro_enabled
from .live_clock import ClockContext, LiveClockCollector
from .run_protocol_v2 import EXECUTION_PROFILE, AppliedConfiguration, schema_digest

_TYPES = {
    "tx.attempt": rf.Attempt,
    "rx.frame": rf.Received,
    "rx.accepted": rf.Accepted,
    "message.result": rf.MessageResult,
}
_RUN = TypeAdapter(rf.RunID)
_MEMBER = TypeAdapter(rf.CohortMessage)


class _Issue(ValueError):
    pass


def radio_clock_context(record):
    """Canonical SHA-256 covers both complete applied radio/link readbacks and revisions."""
    applied = {}
    for role in ("A", "B"):
        raw = record["applied_settings"][role]
        value = AppliedConfiguration.model_validate(raw)
        if (
            not value.config_revision
            or value.model_dump() != raw
            or value.radio.ldro_enabled != ldro_enabled(value.radio)
        ):
            raise _Issue("incomplete_or_inconsistent_applied_settings")
        applied[role] = value.model_dump()
    packed = json.dumps(applied, sort_keys=True, separators=(",", ":")).encode()
    return ClockContext(
        run_id=record.get("wire_run_id", record["id"]),
        session_id=record["session_id"],
        configuration_sha256=hashlib.sha256(packed).hexdigest(),
    )


def _events(record, context, sender, receiver, member, count):
    from .radio_runs import MAX_RADIO_EVENTS

    rows = record["events"]
    if not isinstance(rows, list) or len(rows) > MAX_RADIO_EVENTS:
        raise _Issue("event_input_limit_or_shape")
    previous = {"A": (0, 0), "B": (0, 0)}
    groups = defaultdict(list)
    unrelated = 0
    for raw in rows:
        name = raw["name"]
        if name not in _TYPES:
            continue
        role = raw["role"]
        event = _TYPES[name].model_validate({k: v for k, v in raw.items() if k != "role"})
        if role not in previous or event.node_role != role:
            raise _Issue("event_role_mismatch")
        identity = record["identities"][role]
        if (event.device_id, event.boot_id) != (identity["device_id"], identity["boot_id"]):
            raise _Issue("event_device_or_boot_mismatch")
        sequence, uptime_us = previous[role]
        if (
            event.run_id != context.run_id
            or event.event_seq <= sequence
            or event.uptime_us < uptime_us
        ):
            raise _Issue("event_run_or_order_mismatch")
        previous[role] = event.event_seq, event.uptime_us
        data = event.data
        if name == "message.result":
            if role != receiver or data.message_id != member:
                raise _Issue("delivery_member_or_role_mismatch")
            groups[(name, None)].append(event)
            continue
        if name == "rx.frame":
            if (
                role != receiver
                or data.frame_type != "data"
                or data.source_role != sender
                or data.session_id != context.session_id
                or data.message_id != member
            ):
                unrelated += 1
                continue
        elif name == "tx.attempt" and data.frame_type == "ack" and role == receiver:
            continue
        elif (
            (name == "tx.attempt" and (role != sender or data.frame_type != "data"))
            or (name == "rx.accepted" and (role != receiver or data.source_role != sender))
            or data.session_id != context.session_id
            or data.message_id != member
        ):
            raise _Issue("frame_session_member_type_or_role_mismatch")
        if data.fragment_index is None or data.fragment_index >= count:
            raise _Issue("fragment_index_outside_message")
        groups[(name, data.fragment_index)].append(event)
    return groups, unrelated


def _match_fragment(groups, index, body, tag, radio):
    txs = groups[("tx.attempt", index)]
    rxs = groups[("rx.frame", index)]
    accepts = groups[("rx.accepted", index)]
    wire_length = 40 + body + tag
    row = {
        "fragment_index": index,
        "frame_seq": None,
        "frame_bytes": wire_length,
        "modeled_airtime_us": airtime_us(radio, wire_length),
        "tx_command_us": None,
        "tx_done_us": None,
        "tx_command_to_tx_done_us": None,
        "rx_done_us": None,
        "fragment_accepted_us": None,
        "rx_done_to_fragment_accept_us": None,
        "message_complete_us": None,
        "application_phase_reason": "message_delivery_unverified",
        "event_sequences": {
            name: [e.event_seq for e in events]
            for name, events in (("tx.attempt", txs), ("rx.frame", rxs), ("rx.accepted", accepts))
        },
        "frame_reason": None,
        "fragment_acceptance_reason": "frame_pair_unavailable",
        "wire_sha256_verified": False,
        "receive_match_basis": None,
    }
    if len(txs) != 1:
        row["frame_reason"] = "ambiguous_transmissions" if txs else "missing_transmission"
        return row
    tx = txs[0].data
    row["frame_seq"] = tx.frame_seq
    if (
        tx.attempt_index != 1
        or tx.status != "completed"
        or tx.frame_bytes != wire_length
        or tx.tx_done_us > txs[0].uptime_us
    ):
        row["frame_reason"] = "unconfirmed_or_inconsistent_transmission"
        return row
    row.update(
        tx_command_us=tx.tx_command_us,
        tx_done_us=tx.tx_done_us,
        tx_command_to_tx_done_us=tx.tx_done_us - tx.tx_command_us,
    )
    if len(rxs) != 1:
        row["frame_reason"] = "ambiguous_receive_frames" if rxs else "missing_receive_frame"
        return row
    rx = rxs[0].data
    if (
        not rx.crc_ok
        or rx.frame_seq != tx.frame_seq
        or rx.frame_bytes != wire_length
        or rx.rx_done_us > rxs[0].uptime_us
    ):
        row["frame_reason"] = "receive_frame_identity_length_crc_or_time_mismatch"
        return row
    if tx.wire_sha256 and rx.wire_sha256:
        if tx.wire_sha256 != rx.wire_sha256:
            row["frame_reason"] = "wire_hash_mismatch"
            return row
        row["wire_sha256_verified"] = True
    row["receive_match_basis"] = (
        "frame_identity_length_and_wire_sha256"
        if row["wire_sha256_verified"]
        else "frame_identity_and_length"
    )
    row["rx_done_us"] = rx.rx_done_us
    if len(accepts) != 1:
        row["fragment_acceptance_reason"] = (
            "ambiguous_fragment_acceptance" if accepts else "missing_fragment_acceptance"
        )
    else:
        accepted = accepts[0]
        if (
            accepted.data.frame_seq != tx.frame_seq
            or accepted.data.payload_bytes != body
            or accepted.event_seq <= rxs[0].event_seq
            or not rx.rx_done_us <= accepted.data.accepted_us <= accepted.uptime_us
        ):
            row["fragment_acceptance_reason"] = "fragment_acceptance_does_not_match_receive"
        else:
            row.update(
                fragment_accepted_us=accepted.data.accepted_us,
                rx_done_to_fragment_accept_us=accepted.data.accepted_us - rx.rx_done_us,
                fragment_acceptance_reason=None,
            )
    return row


def _delivery(record, plan, member, groups, rows):
    """Only the final accepted insertion causes full application delivery in rf_execution.c."""
    if any(r["frame_reason"] or r["fragment_acceptance_reason"] for r in rows):
        return
    messages = groups[("message.result", None)]
    if len(messages) != 1:
        return
    event = messages[0]
    msg = event.data
    expected = hashlib.sha256(
        known_data(plan.spec.source_seed, member, plan.spec.message_bytes)
    ).hexdigest()
    verified = record.get("verification") or {}
    final = max(rows, key=lambda row: row["event_sequences"]["rx.accepted"][0])
    if (
        msg.status != "delivered"
        or msg.sha256 != expected
        or msg.message_bytes != plan.spec.message_bytes
        or msg.fragment_count != len(rows)
        or msg.first_fragment_us != min(row["rx_done_us"] for row in rows)
        or not final["fragment_accepted_us"] <= msg.complete_us <= event.uptime_us
        or event.event_seq <= final["event_sequences"]["rx.accepted"][0]
        or verified.get("bytes_equal") is not True
        or verified.get("length_bytes") != msg.message_bytes
        or verified.get("sha256") != expected
    ):
        return
    for row in rows:
        row["application_phase_reason"] = "fragment_did_not_complete_message"
    final.update(message_complete_us=msg.complete_us, application_phase_reason=None)
    final["event_sequences"]["message.result"] = [event.event_seq]


def project_known_data(
    record, collector: LiveClockCollector | None = None, *, evidence_source="saved_record"
):
    """Project one full RadioRuns document (one member for grouped sessions). No host timestamps.

    Unattributed or ambiguous records remain excluded. RX-done is the named firmware
    observation phase; physical waveform arrival needs separately synchronized instrumentation.
    """
    if evidence_source not in ("saved_record", "software_fixture"):
        raise ValueError("Unknown RF timing evidence source")
    report = {
        "evidence_source": evidence_source,
        "hardware_validated": False,
        "physical_waveform_delay_us": None,
        "reason": None,
        "observations": [],
        "valid_rx_intervals": 0,
        "valid_application_intervals": 0,
    }
    try:
        child = _RUN.validate_python(record["id"], strict=True)
        context = radio_clock_context(record)
        member = _MEMBER.validate_python(record.get("message_id", 1), strict=True)
        group = {"wire_run_id", "message_id", "numbered_count"}
        if group.intersection(record):
            if not group.issubset(record) or member > _MEMBER.validate_python(
                record["numbered_count"], strict=True
            ):
                raise _Issue("incomplete_numbered_member_identity")
        report.update(
            child_run_id=child,
            context=context.model_dump(),
            message_id=member,
            numbered_count=record.get("numbered_count"),
        )
        sender, receiver = record["sender"], record["receiver"]
        plan = KnownDataPlan.model_validate(record["plan"])
        if (
            record.get("lab")
            or (record.get("security") or {}).get("controlled_receiver_key_mismatch")
            or plan.spec.source != "known_data"
            or plan.spec.message_count != 1
            or record["plan"].get("spec", {}).get("source") != "known_data"
            or (sender, receiver) != (plan.spec.direction[0], plan.spec.direction[-1])
        ):
            raise _Issue("requires_ordinary_known_data_member")
        if record.get("evidence_error"):
            raise _Issue("run_reported_evidence_error")
        expected_radio = {**plan.radio.model_dump(), "ldro_enabled": ldro_enabled(plan.radio)}
        binding_issue = None
        for role in (sender, receiver):
            applied = record["applied_settings"][role]
            limits = record["identities"][role].get("capabilities", {}).get("resource_limits", {})
            profile = limits.get("execution", {})
            if (
                record.get("execution_schema_sha256") != schema_digest()
                or profile.get("profile") != EXECUTION_PROFILE
                or profile.get("schema_sha256") != schema_digest()
            ):
                binding_issue = "unknown_execution_profile"
            summary = (record.get("summaries") or {}).get(role)
            if summary is None:
                binding_issue = "missing_run_summary"
            elif (
                summary.get("session_id") != context.session_id
                or summary.get("message_id", 1) != member
                or summary.get("role") != ("sender" if role == sender else "receiver")
                or summary.get("config_revision") != applied["config_revision"]
            ):
                raise _Issue("run_summary_identity_or_revision_mismatch")
            elif summary.get("telemetry_drops") != 0:
                binding_issue = "incomplete_run_telemetry"
            expected = dict(expected_radio)
            if role == receiver and "receiver_power_dbm" in record:
                expected["tx_power_dbm"] = record["receiver_power_dbm"]
            if applied["radio"] != expected or applied["link"] != plan.link.model_dump():
                raise _Issue("applied_settings_differ_from_plan")
        identifiers = {
            role: {key: record["identities"][role][key] for key in ("device_id", "boot_id")}
            for role in (sender, receiver)
        }
        if identifiers[sender]["device_id"] == identifiers[receiver]["device_id"]:
            raise _Issue("requires_distinct_node_identities")
        report.update(sender=sender, receiver=receiver, identities=identifiers)
        capacity = plan.link.fragment_payload_bytes
        if plan.spec.security == "aes128_gcm" and capacity > 199:
            raise _Issue("protected_fragment_capacity_exceeded")
        count = (plan.spec.message_bytes + capacity - 1) // capacity
        if count > clock.MAX_OBSERVATIONS:
            raise _Issue("calibration_observation_limit")
        groups, unrelated = _events(record, context, sender, receiver, member, count)
        report["unrelated_receive_records"] = unrelated
        tag = 16 if plan.spec.security == "aes128_gcm" else 0
        rows = [
            _match_fragment(
                groups, i, min(capacity, plan.spec.message_bytes - i * capacity), tag, plan.radio
            )
            for i in range(count)
        ]
        bases = {
            row["frame_seq"] - row["fragment_index"] for row in rows if row["frame_seq"] is not None
        }
        if len(bases) > 1:
            for row in rows:
                row["frame_reason"] = "inconsistent_frame_sequence_range"
        _delivery(record, plan, member, groups, rows)
        report["observations"] = rows
        phase = (
            record["identities"][receiver]
            .get("capabilities", {})
            .get("resource_limits", {})
            .get("execution_limits", {})
            .get("irq_timestamp_phase")
        )
        report["receiver_timestamp_phase"] = phase
        report["tx_timestamp_phase"] = "node_clock_before_radio_tx_command"
        report["sender_completion_timestamp_phase"] = (
            record["identities"][sender]
            .get("capabilities", {})
            .get("resource_limits", {})
            .get("execution_limits", {})
            .get("irq_timestamp_phase")
        )
        report["source_scope_reason"] = binding_issue
        _project_rows(report, collector, context)
    except _Issue as exc:
        report["reason"] = str(exc)
    except (KeyError, TypeError, AttributeError, ValidationError):
        report["reason"] = "incomplete_or_malformed_run_record"
    return report


def _excluded(reason):
    return {
        "valid": False,
        "reason": reason,
        "tx_command_to_rx_done_us": None,
        "tx_command_to_application_accept_us": None,
        "uncertainty_us": None,
    }


def _frame_observation(report, row, clocks):
    sender, receiver = report["sender"], report["receiver"]
    context = report["context"]
    frame_id = (
        f"{context['run_id']}/{context['session_id']}/{sender}/"
        f"{report['message_id']}/{row['fragment_index']}/{row['frame_seq']}"
    )
    return clock.Observation(
        frame_id=frame_id,
        sender_role=sender,
        sender_clock=clocks[sender],
        receiver_clock=clocks[receiver],
        tx_command_us=row["tx_command_us"],
        rx_done_us=row["rx_done_us"],
        application_accept_us=row["message_complete_us"],
    )


def matched_member_observation(record, clocks):
    """Read both original timestamp phases of one verified ordinary DATA fragment."""
    report = project_known_data(record)
    rows = report["observations"]
    if (
        report["reason"]
        or report.get("source_scope_reason")
        or report.get("receiver_timestamp_phase") != "task_observed_dio1"
        or len(rows) != 1
        or rows[0]["frame_reason"]
        or rows[0]["message_complete_us"] is None
    ):
        raise ValueError("A matched RF arrival and application acceptance are required")
    obs = _frame_observation(report, rows[0], clocks)
    for role, identity in (
        (report["sender"], obs.sender_clock),
        (report["receiver"], obs.receiver_clock),
    ):
        expected = report["identities"][role]
        if (identity.device_id, identity.boot_id) != (expected["device_id"], expected["boot_id"]):
            raise ValueError("RF delivery belongs to a different device or clock boot")
    return obs


def _project_rows(report, collector, context):
    rows = report["observations"]
    sender, receiver = report["sender"], report["receiver"]
    issue = report["source_scope_reason"]
    archived = defaultdict(list)
    if report["receiver_timestamp_phase"] != "task_observed_dio1":
        issue = issue or "receiver_observation_phase_unknown"
    elif collector is None:
        issue = issue or "missing_calibration"
    else:
        snapshot = collector.snapshot()
        if snapshot["context"] != context.model_dump():
            issue = issue or "run_session_or_configuration_changed"
        clocks = {
            role: snapshot["raw_capture"][role.lower()]["identity"] for role in (sender, receiver)
        }
        if any(
            any(clocks[r][key] != value for key, value in ident.items())
            for r, ident in report["identities"].items()
        ):
            issue = issue or "device_boot_or_capture_changed"
        if snapshot["invalidation"]:
            issue = issue or snapshot["invalidation"]["reason"]
        for prior in snapshot["observations"]:
            if prior["kind"] == "rf":
                archived[prior["frame_id"]].append(prior)
    new = []
    for row in rows:
        reason = row["frame_reason"] or issue
        if reason:
            row["projection"] = _excluded(reason)
            continue
        obs = _frame_observation(report, row, clocks)
        matches = archived.get(obs.frame_id, [])
        if matches:
            row["projection"] = (
                matches[0]
                if len(matches) == 1 and matches[0]["raw"] == obs.model_dump()
                else _excluded("conflicting_saved_frame_projection")
            )
        else:
            new.append((row, obs))
    if new:
        remaining = clock.MAX_OBSERVATIONS - len(snapshot["observations"])
        for row, obs in new:
            row["projection"] = (
                collector.project_frame(context, obs)
                if len(new) <= remaining
                else _excluded("calibration_observation_limit")
            )
    report["valid_rx_intervals"] = sum(row["projection"]["valid"] for row in rows)
    report["valid_application_intervals"] = sum(
        row["projection"]["tx_command_to_application_accept_us"] is not None for row in rows
    )
