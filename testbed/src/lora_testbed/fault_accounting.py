"""Correlate a controlled bench fault with retained, role-bound observations."""

import hashlib

from .radio_accounting import _accepted_ack_receipts, failed_ranges, transfer_rates
from .run_protocol_v2 import ARM_WINDOW_US


def _data(run, role, name):
    return [row for row in run["events"] if row["role"] == role and row["name"] == name]


def _identity(data):
    return (
        data.get("session_id"),
        data.get("frame_seq"),
        data.get("message_id"),
        data.get("fragment_index"),
    )


def _refs(*rows):
    return [
        {"role": row["role"], "name": row["name"], "event_seq": row["event_seq"]} for row in rows
    ]


def verified_control(run):
    return (
        run["status"] == "completed"
        and bool((run.get("verification") or {}).get("bytes_equal"))
        and bool((run.get("accounting") or {}).get("evidence_complete"))
        and bool((run.get("cleanup") or {}).get("confirmed"))
        and not run.get("evidence_error")
    )


def matched_controls(before, run, after):
    """Require fresh, intact runs on the same connections with the same workload."""

    def settings(value):
        return {
            role: {key: applied[key] for key in ("radio", "link")}
            for role, applied in value["applied_settings"].items()
        }

    return (
        all(verified_control(control) and not control.get("lab") for control in (before, after))
        and len({before["session_id"], run["session_id"], after["session_id"]}) == 3
        and before["plan"] == run["plan"] == after["plan"]
        and before["physical_bindings"] == run["physical_bindings"] == after["physical_bindings"]
        and settings(before) == settings(run) == settings(after)
        and before["verification"]["sha256"] == after["verification"]["sha256"]
    )


def assess_exhaustion(run, targets, require):
    lab = run["lab"]
    sender, receiver = run["sender"], run["receiver"]
    report = lab.get("report") or {}
    planned_attempts = list(range(1, run["plan"]["link"]["max_retries"] + 2))
    target_ids = {target["injection_id"] for target in targets}
    applied = [
        event
        for event in _data(run, receiver, "fault.applied")
        if event["data"]["injection_id"] in target_ids
    ]
    if not require(
        "every_planned_drop_applied",
        lab["role"] == receiver
        and [target["attempt_index"] for target in targets] == planned_attempts
        and len(applied) == len(targets)
        and all(
            all(event["data"][key] == value for key, value in target.items())
            and event["data"]["session_id"] == run["session_id"]
            for event, target in zip(applied, targets, strict=True)
        )
        and report.get("session_id") == run["session_id"]
        and report.get("count") == len(targets)
        and report.get("eof")
        and report.get("entries")
        == [
            {key: value for key, value in event["data"].items() if key != "session_id"}
            for event in applied
        ],
        evidence=_refs(*applied),
    ):
        return

    first = applied[0]["data"]
    sequence, fragment = first["target_frame_seq"], first["fragment_index"]
    identity = (run["session_id"], sequence, first["message_id"], fragment)
    digest = first["before_sha256"]
    attempts = [
        event for event in _data(run, sender, "tx.attempt") if _identity(event["data"]) == identity
    ]
    received = [
        event for event in _data(run, receiver, "rx.frame") if _identity(event["data"]) == identity
    ]
    require(
        "all_attempts_reused_exact_protected_bytes",
        [event["data"]["attempt_index"] for event in attempts] == planned_attempts
        and all(
            event["data"]["status"] == "completed" and event["data"]["wire_sha256"] == digest
            for event in attempts
        ),
        evidence=_refs(*attempts),
    )
    require(
        "all_drops_match_distinct_crc_valid_arrivals",
        len(received) == len(targets)
        and len({event["data"]["rx_done_us"] for event in received}) == len(targets)
        and all(
            event["data"]["source_role"] == sender
            and event["data"]["crc_ok"]
            and event["data"]["wire_sha256"] == digest
            and drop["data"]["target_frame_seq"] == sequence
            and drop["data"]["before_sha256"] == drop["data"]["after_sha256"] == digest
            and drop["data"]["target_arrived_us"] == event["data"]["rx_done_us"]
            for event, drop in zip(received, applied, strict=True)
        ),
        evidence=_refs(*received, *applied),
    )
    responses = [
        event
        for event in _data(run, sender, "ack.result")
        if event["data"]["acked_frame_seq"] == sequence
    ]
    send_summary = run["summaries"][sender]
    receive_summary = run["summaries"][receiver]
    first_tx = send_summary["first_tx_command_us"]
    elapsed = responses[-1]["uptime_us"] - first_tx if responses and first_tx is not None else None
    require(
        "bounded_ack_exhaustion",
        [event["data"]["attempt_index"] for event in responses] == planned_attempts
        and all(event["data"]["status"] == "timeout" for event in responses)
        and send_summary["stop_reason"] == "timeout"
        and send_summary["failed_messages"] == 1
        and elapsed is not None
        and 0 < elapsed <= run["plan"]["spec"]["max_duration_ms"] * 1000,
        evidence=_refs(*responses),
    )
    accepted = _data(run, receiver, "rx.accepted")
    ranges = failed_ranges(run)
    require(
        "exhaustion_no_partial_delivery",
        receive_summary["delivered_messages"] == 0
        and receive_summary["useful_delivered_bytes"] == 0,
        outcome="fail",
    )
    require(
        "exhaustion_failed_message_and_missing_suffix",
        receive_summary["failed_messages"] == 1
        and [event["data"]["fragment_index"] for event in accepted] == list(range(fragment))
        and send_summary["original_packets"] == fragment + 1
        and bool(ranges and ranges.get("ranges_complete"))
        and ranges["missing_indexes"] == list(range(fragment, ranges["fragment_count"])),
        evidence=_refs(*accepted),
    )


def assess_incomplete_drop(run, expected, target, require):
    """Compare the missing report against actual TX and unique receiver insertion."""
    sender, receiver = run["sender"], run["receiver"]
    receive = run["summaries"][receiver]
    sending = run["summaries"][sender]
    capacity = run["plan"]["link"]["fragment_payload_bytes"]
    count = (len(expected) + capacity - 1) // capacity
    sent = _data(run, sender, "tx.attempt")
    inserted = _data(run, receiver, "rx.accepted")
    actual = {row["data"]["fragment_index"]: row["data"] for row in sent}
    wanted = set(range(count)) - {target}
    required = {row["data"]["fragment_index"]: row["data"] for row in inserted}
    observed = {
        (_identity(row["data"]), row["data"].get("wire_sha256"))
        for row in _data(run, receiver, "rx.frame")
        if row["data"]["crc_ok"]
        and row["data"]["frame_type"] == "data"
        and row["data"]["source_role"] == sender
    }
    messages = _data(run, receiver, "message.result")
    require(
        "no_partial_message_result",
        not any(event["data"]["status"] == "delivered" for event in messages),
        evidence=_refs(*messages),
        outcome="fail",
    )
    require(
        "bounded_incomplete_message",
        receive["stop_reason"] == "timeout"
        and receive["failed_messages"] == 1
        and len(messages) == 1
        and messages[0]["data"]["status"] == "failed"
        and messages[0]["data"]["complete_us"] is None
        and messages[0]["data"]["sha256"] is None,
        evidence=_refs(*messages),
    )
    require(
        "all_other_fragments_inserted_once",
        len(sent) == sending["original_packets"] == sending["tx_attempts"] == count
        and set(actual) == set(range(count))
        and len({frame["frame_seq"] for frame in actual.values()}) == count
        and all(
            frame["session_id"] == run["session_id"]
            and frame["message_id"] == run.get("message_id", 1)
            and frame["frame_type"] == "data"
            and frame["attempt_index"] == 1
            and frame["status"] == "completed"
            and frame["frame_bytes"]
            == 40
            + min(capacity, len(expected) - index * capacity)
            + (16 if run["plan"]["spec"]["security"] == "aes128_gcm" else 0)
            and (_identity(frame), frame.get("wire_sha256")) in observed
            for index, frame in actual.items()
        )
        and set(required) == wanted
        and len(inserted) == receive["accepted_fragments"] == len(wanted)
        and all(
            _identity(frame) == _identity(actual[index])
            and frame["source_role"] == sender
            and frame["payload_bytes"] == min(capacity, len(expected) - index * capacity)
            for index, frame in required.items()
        ),
        evidence=_refs(*sent, *inserted),
    )
    require(
        "intact_archived_source",
        (run.get("saved_files") or {}).get("source")
        == {"length_bytes": len(expected), "sha256": hashlib.sha256(expected).hexdigest()},
    )


def assess_suppressed_ack(run, target, attempts, arrivals, accepted, expected, require):
    sender, receiver = run["sender"], run["receiver"]
    session, sequence, message, fragment = target
    responses = [
        event
        for event in _data(run, sender, "ack.result")
        if event["data"]["acked_frame_seq"] == sequence
    ]
    rejected = [
        event for event in _data(run, receiver, "rx.rejected") if _identity(event["data"]) == target
    ]
    # Protected v7 counts this classification and schedules a replacement ACK.
    # Bind the count to the one repeated wire identity and its original insertion.
    require(
        "duplicate_classification_without_reinsertion",
        len(arrivals) == 2
        and len(accepted) == 1
        and not rejected
        and arrivals[0]["event_seq"] < accepted[0]["event_seq"] < arrivals[1]["event_seq"]
        and arrivals[0]["data"]["rx_done_us"]
        <= accepted[0]["data"]["accepted_us"]
        < arrivals[1]["data"]["rx_done_us"]
        and run["summaries"][receiver]["duplicates"] == 1,
        evidence=_refs(*arrivals, *accepted, *rejected),
    )
    if not require(
        "suppressed_ack_attempt_outcomes",
        len(attempts) == 2
        and all(event["data"]["status"] == "completed" for event in attempts)
        and [(event["data"]["attempt_index"], event["data"]["status"]) for event in responses]
        == [(1, "timeout"), (2, "received")]
        and responses[0]["data"]["ack_frame_seq"] is None
        and responses[1]["data"]["ack_frame_seq"] is not None
        and attempts[0]["event_seq"]
        < responses[0]["event_seq"]
        < attempts[1]["event_seq"]
        < responses[1]["event_seq"],
        evidence=_refs(*attempts, *responses),
    ):
        return

    def target_acks(role, name):
        return [
            event
            for event in _data(run, role, name)
            if event["data"]["frame_type"] == "ack"
            and event["data"]["session_id"] == session
            and event["data"]["message_id"] == message
            and event["data"]["fragment_index"] == fragment
        ]

    peer_tx = target_acks(receiver, "tx.attempt")
    sender_rx = target_acks(sender, "rx.frame")
    ack_sequence = responses[1]["data"]["ack_frame_seq"]
    ack_sequences = [
        event["data"]["frame_seq"]
        for event in _data(run, receiver, "tx.attempt")
        if event["data"]["frame_type"] == "ack" and event["data"]["session_id"] == session
    ]
    # Compare each timestamp with observations from the same node.
    require(
        "matching_peer_ack_after_retry",
        len(arrivals) == 2
        and len(peer_tx) == len(sender_rx) == 1
        and peer_tx[0]["data"]["status"] == "completed"
        and peer_tx[0]["data"]["attempt_index"] == 1
        and ack_sequences == sorted(set(ack_sequences))
        and peer_tx[0]["data"]["frame_seq"] == ack_sequence == sender_rx[0]["data"]["frame_seq"]
        and peer_tx[0]["data"]["frame_bytes"] == sender_rx[0]["data"]["frame_bytes"]
        and sender_rx[0]["data"]["source_role"] == receiver
        and sender_rx[0]["data"]["crc_ok"]
        and peer_tx[0]["data"]["tx_command_us"] >= arrivals[1]["data"]["rx_done_us"]
        and sender_rx[0]["data"]["rx_done_us"] >= attempts[1]["data"]["tx_done_us"]
        and attempts[1]["event_seq"] < sender_rx[0]["event_seq"] < responses[1]["event_seq"],
        evidence=_refs(*arrivals, *peer_tx, *sender_rx, *responses),
    )
    results = _data(run, receiver, "message.result")
    require(
        "no_repeat_application_delivery",
        sum(event["data"]["status"] == "delivered" for event in results) <= 1,
        evidence=_refs(*results),
        outcome="fail",
    )
    require(
        "single_exact_application_result_after_insertion",
        len(results) == 1
        and all(
            event["event_seq"] < results[0]["event_seq"]
            for event in _data(run, receiver, "rx.accepted")
        )
        and results[0]["data"]["status"] == "delivered"
        and results[0]["data"]["message_id"] == message
        and results[0]["data"]["message_bytes"] == len(expected)
        and results[0]["data"]["sha256"] == hashlib.sha256(expected).hexdigest()
        and not results[0]["data"]["missing_count"]
        and not results[0]["data"]["missing_parts"],
        evidence=_refs(*results),
    )


def numbered_replay_original(run, intact, ordinal):
    """One verified original in the ongoing fixed numbered replay workload."""
    target = run["session_id"], ordinal, ordinal, 0
    sender, receiver = run["sender"], run["receiver"]
    sent = _data(run, sender, "tx.attempt")
    arrivals = [
        row for row in _data(run, receiver, "rx.frame") if _identity(row["data"]) == target
    ]
    accepted = [
        row for row in _data(run, receiver, "rx.accepted") if _identity(row["data"]) == target
    ]
    delivery = [
        row for row in _data(run, receiver, "message.result")
        if row["data"]["message_id"] == ordinal
    ]
    complete = (
        intact["outcome"] == "pass"
        and len(sent) == len(arrivals) == len(accepted) == len(delivery) == 1
        and run["message_id"] == ordinal
        and _identity(sent[0]["data"]) == target
        and sent[0]["data"]["status"] == "completed"
        and sent[0]["data"]["attempt_index"] == 1
        and sent[0]["data"]["frame_type"] == arrivals[0]["data"]["frame_type"] == "data"
        and sent[0]["data"]["frame_bytes"] == arrivals[0]["data"]["frame_bytes"] == 120
        and sent[0]["data"]["wire_sha256"] == arrivals[0]["data"]["wire_sha256"] is not None
        and arrivals[0]["data"]["source_role"] == accepted[0]["data"]["source_role"] == sender
        and arrivals[0]["data"]["crc_ok"] is True
        and arrivals[0]["event_seq"] < accepted[0]["event_seq"] < delivery[0]["event_seq"]
        and arrivals[0]["data"]["rx_done_us"]
        <= accepted[0]["data"]["accepted_us"]
        <= delivery[0]["data"]["complete_us"]
        and delivery[0]["data"]["status"] == "delivered"
        and delivery[0]["data"]["sha256"] == intact["expected_sha256"]
    )
    return {
        "outcome": "pass" if complete else "inconclusive",
        "member": ordinal,
        "run_id": run["id"],
        "wire_run_id": run["wire_run_id"],
        "session_id": run["session_id"],
        "key_set_id": run["security"]["key_set_id"],
        "archive_matches": intact["archive_matches"],
        "source_sha256": intact["expected_sha256"],
        "child_wire_sha256": run["wire_sha256"],
        "transmission": sent[0] if len(sent) == 1 else None,
        "arrival": arrivals[0] if len(arrivals) == 1 else None,
        "delivery": delivery[0] if len(delivery) == 1 else None,
        "initial_retention": (
            (run.get("lab_producer") or {}).get("status") if ordinal == 1 else None
        ),
    }


def numbered_replay_rejection(proofs, trigger, minimum_advance):
    sender, receiver = trigger["sender"], trigger["receiver"]
    producer = trigger["lab_producer"]
    session, injection = trigger["session_id"], producer["injection_id"]
    target = session, 1, 1, 0
    first, last = proofs[0], proofs[-1]
    report = {"outcome": "inconclusive", "originals_before_replay": len(proofs)}
    if (
        len(proofs) < 1 + minimum_advance
        or any(proof["outcome"] != "pass" for proof in proofs[:-1])
        or len({(p["session_id"], p["key_set_id"], p["wire_run_id"]) for p in proofs}) != 1
        or not first["key_set_id"]
    ):
        return {**report, "reason": "One verified numbered session must advance the window"}
    sent = [
        row for row in _data(trigger, sender, "fault.tx")
        if row["data"]["injection_id"] == injection
    ]
    arrival = [
        row for row in _data(trigger, receiver, "rx.frame")
        if _identity(row["data"]) == target and row["data"]["crc_ok"]
    ]
    rejected = [
        row for row in _data(trigger, receiver, "rx.rejected")
        if _identity(row["data"]) == target
    ]
    inserted = [
        row for row in _data(trigger, receiver, "rx.accepted")
        if _identity(row["data"]) == target
    ]
    report["evidence"] = _refs(*sent, *arrival, *rejected, *inserted)
    original = first["transmission"]["data"]
    retained = (first["initial_retention"] or {}).get(sender) or {}
    barrier = producer.get("barrier") or {}
    fire = producer.get("fire") or {}
    final = producer["status"].get(sender) or {}
    first_receipt = {
        "message_id": 1, "fragment_index": 0, "frame_seq": 1,
        "frame_bytes": original["frame_bytes"], "sha256": original["wire_sha256"],
    }
    if (
        len(sent) != 1
        or len(arrival) != 1
        or retained.get("retained") != first_receipt
        or retained.get("injection_id") != injection
        or barrier.get("status", {}).get("retained") != first_receipt
        or not barrier["status"]["fire_window_open"]
        or fire.get("injection_id") != injection
        or fire.get("sha256") != first_receipt["sha256"]
        or _identity(sent[0]["data"]) != target
        or sent[0]["data"]["status"] != "completed"
        or not (
            sent[0]["data"]["wire_sha256"]
            == arrival[0]["data"]["wire_sha256"]
            == first_receipt["sha256"]
        )
        or sent[0]["data"]["frame_bytes"] != original["frame_bytes"]
        or arrival[0]["data"]["frame_bytes"] != original["frame_bytes"]
        or arrival[0]["data"]["frame_type"] != "data"
        or arrival[0]["data"]["source_role"] != sender
    ):
        return {**report, "reason": "Exact retained transmission and matching arrival are missing"}
    if inserted:
        return {**report, "outcome": "fail", "reason": "The old frame was accepted again"}
    if (
        last["outcome"] != "pass"
        or final.get("state") != "complete"
        or final.get("session_id") != session
        or final.get("injection_id") != injection
        or final.get("retained") != first_receipt
        or barrier["delivery_event_seq"] != last["delivery"]["event_seq"]
        or last["delivery"]["event_seq"] >= arrival[0]["event_seq"]
        or last["delivery"]["data"]["complete_us"] >= arrival[0]["data"]["rx_done_us"]
        or last["transmission"]["event_seq"] >= sent[0]["event_seq"]
        or len(rejected) != 1
        or rejected[0]["event_seq"] != arrival[0]["event_seq"] + 1
        or rejected[0]["data"]["rx_done_us"] != arrival[0]["data"]["rx_done_us"]
        or rejected[0]["data"]["source_role"] != sender
        or rejected[0]["data"]["stage"] != "replay"
        or rejected[0]["data"]["reason"] != "too_old"
    ):
        return {**report, "reason": "The live barrier or too-old rejection is unconfirmed"}
    return {
        **report,
        "outcome": "pass",
        "retained_frame": first_receipt,
        "later_originals": len(proofs) - 1,
        "rejection_event_seq": rejected[0]["event_seq"],
    }


def producer_ack_evidence(run, require):
    """Bind a negotiated ACK stimulus to the original DATA and rejection."""
    producer = run["lab_producer"]
    role, peer = run["sender"], run["receiver"]
    reports = producer.get("status") or {}
    effect = producer["effect"]
    reason = {
        "ack_bad_tag": "authentication_failed",
        "ack_wrong_reference": "wrong_reference",
    }[effect]
    if emitted := (reports.get(peer) or {}).get("ack"):
        bad_accepts = [
            row
            for row in _data(run, role, "ack.result")
            if row["data"]["status"] == "received"
            and row["data"]["ack_frame_seq"] == emitted["frame_seq"]
        ]
        require("stimulus_never_acknowledges_data", not bad_accepts, evidence=_refs(*bad_accepts),
                outcome="fail")
    if not require(
        "bound_ack_stimulus_receipts",
        set(reports) == {role, peer}
        and all(
            report["session_id"] == run["session_id"]
            and report["injection_id"] == producer["injection_id"]
            and report["effect"] == effect
            and report["state"] == "complete"
            and report["ack"] is not None
            for report in reports.values()
        ),
    ):
        return None
    receipt, emitted = (reports[r]["ack"] for r in (role, peer))
    if not require(
        "matching_ack_stimulus_receipts",
        receipt["outcome"] == reason
        and emitted["outcome"] == "transmitted"
        and receipt["attempt_index"] == emitted["attempt_index"] == 1
        and receipt["ack_deadline_us"] is not None
        and emitted["ack_deadline_us"] is None
        and all(
            receipt[field] == emitted[field]
            for field in ("frame_seq", "acked_frame_seq", "outstanding_frame_seq", "sha256")
        ),
    ):
        return None
    originals = {
        row["data"]["fragment_index"]: row
        for row in _data(run, role, "tx.attempt")
        if row["data"]["attempt_index"] == 1
    }
    if not require("original_ack_target_and_prior_reference", set(originals) == {0, 1, 2}):
        return None
    original = originals[1]["data"]
    sequence = original["frame_seq"]
    expected_fragment = 0 if effect == "ack_wrong_reference" else 1
    expected_ref = originals[expected_fragment]["data"]["frame_seq"]
    ack_sequence = receipt["frame_seq"]
    peer_tx = [
        row for row in _data(run, peer, "tx.attempt") if row["data"]["frame_seq"] == ack_sequence
    ]
    sender_rx = [
        row
        for row in _data(run, role, "rx.frame")
        if row["data"]["rx_done_us"] == receipt["observed_us"]
    ]
    rejected = [
        row
        for row in _data(run, role, "rx.rejected")
        if row["data"]["rx_done_us"] == receipt["observed_us"]
    ]
    if not require(
        "stimulus_wire_transmission_and_rejected_arrival",
        len(peer_tx) == len(sender_rx) == len(rejected) == 1
        and emitted["outstanding_frame_seq"] == sequence
        and emitted["acked_frame_seq"] == expected_ref
        and peer_tx[0]["data"]["status"] == "completed"
        and peer_tx[0]["data"]["frame_type"] == "ack"
        and peer_tx[0]["data"]["frame_bytes"] == sender_rx[0]["data"]["frame_bytes"] == 56
        and peer_tx[0]["data"]["session_id"] == run["session_id"]
        and peer_tx[0]["data"]["message_id"] == 1
        and peer_tx[0]["data"]["attempt_index"] == 1
        and peer_tx[0]["data"]["fragment_index"] == expected_fragment
        and peer_tx[0]["data"]["tx_done_us"] == emitted["observed_us"]
        and sender_rx[0]["data"]["crc_ok"] is True
        and sender_rx[0]["data"]["frame_seq"] in (None, ack_sequence)
        and sender_rx[0]["data"]["source_role"] in (None, peer)
        and rejected[0]["data"]["reason"] == reason
        and sender_rx[0]["event_seq"] + 1 == rejected[0]["event_seq"]
        and originals[1]["event_seq"] < sender_rx[0]["event_seq"],
        evidence=_refs(*peer_tx, *sender_rx, *rejected),
    ):
        return None
    replies = [
        row for row in _data(run, role, "ack.result") if row["data"]["acked_frame_seq"] == sequence
    ]
    prepared = _data(run, role, "run.prepared")
    if not require(
        "rejection_precedes_original_deadline_and_retry",
        len(prepared) == 1
        and original["tx_done_us"] is not None
        and original["tx_done_us"] <= receipt["observed_us"] < receipt["ack_deadline_us"]
        and receipt["ack_deadline_us"]
        == original["tx_done_us"] + prepared[0]["data"]["budget"]["ack_timeout_us"]
        and [(row["data"]["attempt_index"], row["data"]["status"]) for row in replies]
        == [(1, "timeout"), (2, "received")]
        and rejected[0]["event_seq"] < replies[0]["event_seq"]
        and receipt["ack_deadline_us"] <= replies[0]["uptime_us"],
        evidence=_refs(*rejected, *replies),
    ):
        return None
    return ack_sequence


def retry_flow(
    run,
    *,
    payload_lengths,
    target,
    target_attempts,
    delivered,
    ack_timeout_us,
    suppressed_ack=False,
    rejected_ack_sequence=None,
):
    """Reconcile legitimate originals, retries and ACK decisions for one retained member."""
    sender, receiver = run["sender"], run["receiver"]
    reliable = run["plan"]["link"]["ack_mode"] == "stop_wait"
    tx, rx = (run["summaries"][role] for role in (sender, receiver))
    sent = _data(run, sender, "tx.attempt")
    arrived = _data(run, receiver, "rx.frame")
    inserted = _data(run, receiver, "rx.accepted")
    replies = _data(run, sender, "ack.result")
    peer_acks = _data(run, receiver, "tx.attempt")
    sender_rx = _data(run, sender, "rx.frame")
    lengths = payload_lengths if delivered or not reliable else payload_lengths[: target + 1]
    expected_attempts = [
        (index, attempt)
        for index in range(len(lengths))
        for attempt in range(1, (target_attempts if index == target else 1) + 1)
    ]
    if (
        [(e["data"]["fragment_index"], e["data"]["attempt_index"]) for e in sent]
        != expected_attempts
        or len(sent) != tx["tx_attempts"]
        or len(lengths) != tx["original_packets"]
        or len(arrived) != len(sent)
        or len(arrived) != rx["radio_observations"]
        or len(sender_rx) != tx["radio_observations"]
        or len(peer_acks) != rx["tx_attempts"]
        or rx["original_packets"] != 0
        or rx["duplicates"] != int(suppressed_ack)
        or rx["delivered_messages"] != int(delivered)
        or rx["useful_delivered_bytes"] != (sum(payload_lengths) if delivered else 0)
        or tx["useful_source_bytes"] != sum(payload_lengths)
        or (not delivered and rx["stop_reason"] != "timeout")
    ):
        return None
    originals, successful = {}, {}
    for sent_event, recv_event in zip(sent, arrived, strict=True):
        frame, arrival = sent_event["data"], recv_event["data"]
        index, attempt = frame["fragment_index"], frame["attempt_index"]
        identity = _identity(frame)
        if attempt == 1:
            originals[index] = (identity, frame["wire_sha256"])
        if (
            originals[index] != (identity, frame["wire_sha256"])
            or identity != _identity(arrival)
            or identity[0] != run["session_id"]
            or identity[2] != run.get("message_id", 1)
            or not frame["wire_sha256"]
            or frame["wire_sha256"] != arrival["wire_sha256"]
            or frame["status"] != "completed"
            or frame["tx_done_us"] is None
            or frame["frame_type"] != "data"
            or arrival["frame_type"] != "data"
            or not (frame["frame_bytes"] == arrival["frame_bytes"] == 56 + lengths[index])
            or not arrival["crc_ok"]
            or arrival["source_role"] != sender
        ):
            return None
        if index != target or (delivered and attempt == (1 if suppressed_ack else target_attempts)):
            successful[index] = recv_event
    if len({identity[1] for identity, _ in originals.values()}) != len(lengths):
        return None
    if (
        len(inserted) != rx["accepted_fragments"]
        or [e["data"]["fragment_index"] for e in inserted] != list(successful)
        or any(
            _identity(event["data"]) != _identity(successful[index]["data"])
            or event["data"]["source_role"] != sender
            or event["data"]["payload_bytes"] != lengths[index]
            or successful[index]["data"]["rx_done_us"] > event["data"]["accepted_us"]
            or successful[index]["event_seq"] >= event["event_seq"]
            for index, event in zip(successful, inserted, strict=True)
        )
    ):
        return None
    if reliable:
        accepted_peer_acks = [
            row for row in peer_acks if row["data"]["frame_seq"] != rejected_ack_sequence
        ]
        if not _ordinary_ack_flow(
            run, sent, replies, accepted_peer_acks, inserted, successful, ack_timeout_us
        ):
            return None
    elif replies or peer_acks or sender_rx:
        return None
    retry_bytes = sum(
        event["data"]["frame_bytes"] for event in sent if event["data"]["attempt_index"] > 1
    )
    duration_limit_us = run["plan"]["spec"]["max_duration_ms"] * 1000
    receiver_bound_us = duration_limit_us + ARM_WINDOW_US
    receiver_terminal = _data(run, receiver, "run.summary")
    if len(receiver_terminal) != 1 or receiver_terminal[0]["data"] != rx:
        return None
    receiver_interval = receiver_terminal[0]["uptime_us"] - arrived[0]["data"]["rx_done_us"]
    if not 0 <= receiver_interval <= receiver_bound_us:
        return None
    rates = transfer_rates(
        run,
        [e["data"] for e in sent],
        sum(lengths[i] for i in successful),
        rx["useful_delivered_bytes"],
    )
    elapsed = None
    if sent:
        terminal = replies[-1]["uptime_us"] if reliable else sent[-1]["data"]["tx_done_us"]
        elapsed = terminal - sent[0]["data"]["tx_command_us"]
    if elapsed is None or not 0 < elapsed <= duration_limit_us:
        return None
    return {
        "data_originals": len(lengths),
        "data_attempts": len(sent),
        "data_retries": len(sent) - len(lengths),
        "retry_wire_bytes": retry_bytes,
        "ack_successes": sum(e["data"]["status"] == "received" for e in replies),
        "ack_timeouts": sum(e["data"]["status"] == "timeout" for e in replies),
        "delivered_messages": rx["delivered_messages"],
        "receiver_duplicates": rx["duplicates"],
        "sender_decision_duration_us": elapsed,
        "receiver_observation_to_summary_us": receiver_interval,
        "receiver_observation_bound_us": receiver_bound_us,
        "evidence": _refs(
            *sent, *arrived, *inserted, *replies, *peer_acks, *sender_rx, *receiver_terminal
        ),
        **rates,
    }


def _ordinary_ack_flow(run, sent, replies, peer_acks, inserted, successful, timeout_us):
    sender = run["sender"]
    if (
        len(sent) != len(replies)
        or len(peer_acks) != len(inserted)
        or any(
            decision["event_seq"] >= next_attempt["event_seq"]
            for decision, next_attempt in zip(replies[:-1], sent[1:], strict=True)
        )
    ):
        return False
    last = {}
    for attempt, decision in zip(sent, replies, strict=True):
        frame, reply = attempt["data"], decision["data"]
        index = frame["fragment_index"]
        last[index] = frame["attempt_index"]
        if (
            reply["acked_frame_seq"] != frame["frame_seq"]
            or reply["attempt_index"] != frame["attempt_index"]
            or decision["event_seq"] <= attempt["event_seq"]
            or decision["uptime_us"] < frame["tx_done_us"]
            or (
                reply["status"] != "received"
                and (
                    reply["status"] != "timeout"
                    or reply["ack_frame_seq"] is not None
                    or decision["uptime_us"] < frame["tx_done_us"] + timeout_us
                )
            )
        ):
            return False
    if any(
        (reply["data"]["status"] == "received")
        != (
            frame["data"]["fragment_index"] in successful
            and frame["data"]["attempt_index"] == last[frame["data"]["fragment_index"]]
        )
        for frame, reply in zip(sent, replies, strict=True)
    ):
        return False

    def invalid(reason):
        raise ValueError(reason)

    try:
        heard = _accepted_ack_receipts(
            [event for event in run["events"] if event["role"] == sender],
            invalid,
        )
    except ValueError:
        return False
    return len(heard) == len(inserted) and all(
        _identity(transmit["data"]) == _identity(receive)
        and receive["source_role"] == run["receiver"]
        and receive["fragment_index"] == inserted_row["data"]["fragment_index"]
        and receive["message_id"] == inserted_row["data"]["message_id"]
        and receive["session_id"] == run["session_id"]
        and transmit["data"]["frame_type"] == "ack"
        and transmit["data"]["status"] == "completed"
        and transmit["data"]["attempt_index"] == 1
        and transmit["data"]["frame_bytes"] == receive["frame_bytes"] == 56
        and transmit["data"]["tx_command_us"] >= inserted_row["data"]["accepted_us"]
        for transmit, receive, inserted_row in zip(peer_acks, heard, inserted, strict=True)
    )


def assess(run, expected):
    checks = []

    def require(code, condition, *, evidence=(), outcome="inconclusive"):
        checks.append(
            {"code": code, "outcome": "pass" if condition else outcome, "evidence": list(evidence)}
        )
        return condition

    def result():
        outcomes = {row["outcome"] for row in checks}
        verdict = (
            "fail"
            if "fail" in outcomes
            else "inconclusive"
            if "inconclusive" in outcomes
            else "pass"
        )
        return {"outcome": verdict, "checks": checks}

    if not require(
        "complete_bound_run",
        run["status"] == "completed"
        and not run.get("evidence_error")
        and (run.get("cleanup") or {}).get("confirmed")
        and len(run["summaries"]) == 2
        and all(not s["telemetry_drops"] for s in run["summaries"].values()),
    ):
        return result()

    producer = run.get("lab_producer") or {}
    if producer.get("effect") in ("ack_bad_tag", "ack_wrong_reference"):
        sequence = producer_ack_evidence(run, require)
        metrics = None
        if sequence is not None:
            timing = _data(run, run["sender"], "run.prepared")[0]["data"]["budget"]
            metrics = retry_flow(
                run,
                payload_lengths=[160, 160, 1],
                target=1,
                target_attempts=2,
                delivered=True,
                ack_timeout_us=timing["ack_timeout_us"],
                suppressed_ack=True,
                rejected_ack_sequence=sequence,
            )
            require("exact_retry_ack_and_delivery", metrics is not None)
            verification = run.get("verification") or {}
            require(
                "verified_recovered_content",
                verification.get("sha256") == hashlib.sha256(expected).hexdigest()
                and verification.get("bytes_equal") is True
                and (run.get("accounting") or {}).get("evidence_complete") is True,
            )
        return {**result(), "metrics": metrics}

    lab = run["lab"]
    if targets := lab.get("exhaustion_targets"):
        assess_exhaustion(run, targets, require)
        return result()
    selected, role = lab["injection"], lab["role"]
    action = selected["action"]
    sender, receiver = run["sender"], run["receiver"]
    applied = [
        row
        for row in _data(run, role, "fault.applied")
        if row["data"]["injection_id"] == selected["injection_id"]
    ]
    report = lab.get("report") or {}
    if not require(
        "exact_applied_target",
        len(applied) == 1
        and applied[0]["data"]["session_id"] == run["session_id"]
        and all(applied[0]["data"][key] == value for key, value in selected.items())
        and report.get("session_id") == run["session_id"]
        and report.get("count") == 1
        and report.get("eof")
        and report.get("entries")
        == [{k: v for k, v in applied[0]["data"].items() if k != "session_id"}],
        evidence=_refs(*applied),
    ):
        return result()

    row = applied[0]["data"]
    target = (run["session_id"], row["target_frame_seq"], row["message_id"], row["fragment_index"])
    attempts = [e for e in _data(run, sender, "tx.attempt") if _identity(e["data"]) == target]
    source_attempt = row["attempt_index"] if role == sender else 1
    originals = [
        e
        for e in attempts
        if e["data"]["attempt_index"] == source_attempt and e["data"]["status"] == "completed"
    ]
    selected_sha = row["after_sha256"]
    require(
        "confirmed_target_transmission",
        len(originals) == 1 and originals[0]["data"]["wire_sha256"] == selected_sha,
        evidence=_refs(*attempts),
    )
    received = [
        e
        for e in _data(run, receiver, "rx.frame")
        if _identity(e["data"]) == target
        and e["data"]["source_role"] == sender
        and e["data"]["crc_ok"]
        and e["data"].get("wire_sha256") == selected_sha
    ]
    rejected = [e for e in _data(run, receiver, "rx.rejected") if _identity(e["data"]) == target]
    accepted = [e for e in _data(run, receiver, "rx.accepted") if _identity(e["data"]) == target]
    extra = action in ("replay", "duplicate")
    arrivals_needed = 2 if extra else 1
    require(
        "matching_crc_valid_arrival", len(received) >= arrivals_needed, evidence=_refs(*received)
    )
    if extra:
        sent = [
            e
            for e in _data(run, sender, "fault.tx")
            if e["data"]["injection_id"] == selected["injection_id"]
        ]
        require(
            "confirmed_exact_extra_transmission",
            len(sent) == 1
            and _identity(sent[0]["data"]) == target
            and sent[0]["data"]["status"] == "completed"
            and sent[0]["data"]["wire_sha256"] == selected_sha == row["before_sha256"],
            evidence=_refs(*sent),
        )
    if action in ("xor_byte", "replay", "duplicate") and len(received) >= arrivals_needed:
        expected_reasons = {
            "xor_byte": {"authentication_failed"},
            "replay": {"replay"},  # The current driver covers immediate SEC-03 C1.
            "duplicate": {"replay", "duplicate"},
        }[action]
        arrival = received[arrivals_needed - 1]["data"]["rx_done_us"]
        stage = "authentication" if action == "xor_byte" else "replay"
        require(
            "expected_receiver_rejection",
            any(
                e["data"]["rx_done_us"] == arrival
                and e["data"]["stage"] == stage
                and e["data"]["reason"] in expected_reasons
                for e in rejected
            ),
            evidence=_refs(*rejected),
        )
        if action == "xor_byte":
            require(
                "changed_wire_digest",
                row["before_sha256"] != selected_sha,
                evidence=_refs(applied[0]),
                outcome="fail",
            )
    if extra:
        require(
            f"exactly_one_rejected_{action}_after_insertion",
            len(received) == 2
            and len(accepted) == len(rejected) == 1
            and received[0]["data"]["rx_done_us"]
            <= accepted[0]["data"]["accepted_us"]
            < received[1]["data"]["rx_done_us"]
            and rejected[0]["data"]["rx_done_us"] == received[1]["data"]["rx_done_us"],
            evidence=_refs(*received, *accepted, *rejected),
        )
    if action in ("drop", "drop_ack"):
        matching = [e for e in received if e["data"]["rx_done_us"] == row["target_arrived_us"]]
        require(
            "exact_receiver_opportunity",
            len(matching) == 1 and row["before_sha256"] == selected_sha,
            evidence=_refs(*matching),
        )
        later = [e for e in received if e["data"]["rx_done_us"] > row["target_arrived_us"]]
        if action == "drop":
            require(
                "drop_did_not_insert",
                all(e["data"]["accepted_us"] > row["applied_us"] for e in accepted)
                and (not accepted or bool(later)),
                evidence=_refs(*accepted),
                outcome="fail",
            )
        else:
            require(
                "ack_suppressed_after_insertion",
                len(accepted) == 1
                and matching
                and row["target_arrived_us"]
                <= accepted[0]["data"]["accepted_us"]
                <= row["applied_us"],
                evidence=_refs(*accepted),
            )
        policy = run["plan"]["link"]
        if policy["ack_mode"] == "stop_wait" and policy["max_retries"]:
            acked = [
                e
                for e in _data(run, sender, "ack.result")
                if e["data"]["acked_frame_seq"] == row["target_frame_seq"]
                and e["data"]["status"] == "received"
            ]
            require(
                "identical_bounded_retry_and_valid_ack",
                len(attempts) == 2
                and [e["data"]["attempt_index"] for e in attempts] == [1, 2]
                and all(
                    e["data"]["status"] == "completed" and e["data"]["wire_sha256"] == selected_sha
                    for e in attempts
                )
                and later
                and len(acked) == 1
                and acked[0]["data"]["attempt_index"] == 2
                and acked[0]["data"]["status"] == "received",
                evidence=_refs(*attempts, *acked),
            )
    if action == "drop_ack":
        assess_suppressed_ack(run, target, attempts, received, accepted, expected, require)
    if action == "reverse_block":
        start, size = row["fragment_index"], row["block_size"]
        capacity = run["plan"]["link"]["fragment_payload_bytes"]
        count = (len(expected) + capacity - 1) // capacity
        expected_order = [
            *range(start),
            *range(start + size - 1, start - 1, -1),
            *range(start + size, count),
        ]
        wires = _data(run, sender, "tx.attempt")
        arrival = [
            e
            for e in _data(run, receiver, "rx.frame")
            if e["data"]["frame_type"] == "data"
            and e["data"]["crc_ok"]
            and e["data"]["source_role"] == sender
        ]
        acceptance = _data(run, receiver, "rx.accepted")
        transmit_ids = [_identity(e["data"]) for e in wires]
        require(
            "complete_reversed_block",
            [e["data"]["fragment_index"] for e in wires] == expected_order
            and transmit_ids == [_identity(e["data"]) for e in arrival]
            and transmit_ids == [_identity(e["data"]) for e in acceptance]
            and all(
                e["data"]["attempt_index"] == 1 and e["data"]["status"] == "completed"
                for e in wires
            )
            and all(
                tx["data"].get("wire_sha256") is not None
                and tx["data"]["wire_sha256"] == rx["data"].get("wire_sha256")
                and rx["data"]["rx_done_us"] <= accepted_row["data"]["accepted_us"]
                for tx, rx, accepted_row in zip(wires, arrival, acceptance, strict=True)
            ),
            evidence=_refs(*wires, *arrival, *acceptance),
        )
    receive_summary = run["summaries"][receiver]
    send_summary = run["summaries"][sender]
    delivered = receive_summary["delivered_messages"]
    should_miss = action == "xor_byte" or (
        action == "drop" and not run["plan"]["link"]["max_retries"]
    )
    if should_miss:
        ranges = failed_ranges(run)
        require(
            "no_partial_delivery",
            delivered == 0 and receive_summary["useful_delivered_bytes"] == 0,
            outcome="fail",
        )
        require(
            "exact_missing_fragment",
            bool(ranges and ranges.get("ranges_complete"))
            and ranges["missing_indexes"] == [row["fragment_index"]]
            and send_summary["original_packets"] == ranges["fragment_count"],
        )
        if action == "drop" and run["plan"]["link"]["ack_mode"] == "none":
            assess_incomplete_drop(run, expected, row["fragment_index"], require)
    else:
        verification = run.get("verification") or {}
        require("single_application_delivery", delivered <= 1, outcome="fail")
        require(
            "verified_recovered_content",
            delivered == 1
            and verification.get("bytes_equal")
            and verification.get("sha256") == hashlib.sha256(expected).hexdigest(),
            outcome="inconclusive",
        )
        if extra:
            require(
                "duplicate_not_inserted_twice",
                len(accepted) <= 1,
                evidence=_refs(*accepted),
                outcome="fail",
            )
    return result()
