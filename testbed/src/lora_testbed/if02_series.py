"""Run and assess one ordinary numbered IF-02 known-data workload."""

import hashlib
from statistics import median

from .experiments_v2 import known_data, ldro_enabled, preview
from .procedure_radio_archives import case_archives as case_archives
from .run_protocol_v2 import ARM_WINDOW_US

SIZES = (1, 64, 159, 160)


def member_budget(request):
    plan = request.plan()
    timing = preview(plan)["timing"]
    return {
        "radio": plan.radio.model_dump(),
        "link": plan.link.model_dump(),
        "security": plan.spec.security,
        "member_timeout_ms": request.timeout_ms,
        "frame_airtime_us": timing["maximum_data_frame_airtime_us"],
        "drain_us": timing["budget"]["drain_us"],
        "processing_budget_us": timing["budget"]["processing_budget_us"],
    }


def _events(child, role, name):
    return [
        event["data"]
        for event in child.get("events", ())
        if event["role"] == role and event["name"] == name
    ]


def _archive_bytes(radio, child, kind, expected):
    try:
        with radio.content(child["id"], kind).open("rb") as stream:
            return stream.read(len(expected) + 1) == expected
    except (OSError, ValueError):
        return None


def _member(radio, request, numbered, ordinal, child):
    expected = known_data(request.source_seed, ordinal, request.message_bytes)
    digest = hashlib.sha256(expected).hexdigest()
    sender, receiver = request.direction.split("_TO_")
    requested = request.plan().model_dump()
    applied = child.get("applied_settings") or {}
    expected_radio = {
        role: {**selected.model_dump(), "ldro_enabled": ldro_enabled(selected)}
        for role in ("A", "B")
        for selected in (request.selected_radio(role),)
    }
    session_bound = (
        child.get("session_id") == numbered.session_id
        and child.get("wire_run_id") == numbered.wire_run_id
        and child.get("numbered_count") == numbered.count
        and child.get("message_id") == ordinal
        and child.get("physical_bindings") == numbered.bindings
        and (child.get("sender"), child.get("receiver")) == (sender, receiver)
    )
    security = child.get("security") or {}
    settings_bound = (
        child.get("plan") == requested
        and security.get("profile") == "none"
        and security.get("key_set_id") is None
        and child.get("receiver_power_dbm") == getattr(request, "receiver_power_dbm", None)
        and all(
            (applied.get(role) or {}).get("radio") == expected_radio[role]
            and (applied.get(role) or {}).get("link") == request.link.model_dump()
            for role in "AB"
        )
    )
    arm_ms = child.get("arm_to_start_reply_ms")
    wire_sha256 = child.get("wire_sha256")
    prepared_hashes = {
        role: ((child.get("prepared") or {}).get(role) or {}).get("sha256") for role in "AB"
    }
    receiver_first = (
        type(arm_ms) in (int, float) and 0 <= arm_ms < ARM_WINDOW_US / 1000 and bool(wire_sha256)
    )
    accounting = child.get("accounting") or {}
    verification = child.get("verification") or {}
    originals = _events(child, sender, "tx.attempt")
    delivery = [
        row for row in _events(child, receiver, "message.result") if row["status"] == "delivered"
    ]
    expected_frame = {
        "session_id": numbered.session_id,
        "message_id": ordinal,
        "frame_seq": ordinal,
        "fragment_index": 0,
        "frame_type": "data",
    }
    original_confirmed = (
        session_bound
        and len(originals) == 1
        and all(
            originals[0].get(key) == value
            for key, value in {
                **expected_frame,
                "attempt_index": 1,
                "status": "completed",
                "frame_bytes": 40 + len(expected),
            }.items()
        )
    )
    signal_samples = [
        {"rssi_dbm": row["rssi_dbm"], "snr_db": row["snr_db"]}
        for row in _events(child, receiver, "rx.frame")
        if row["crc_ok"]
        and row["source_role"] == sender
        and all(row.get(key) == value for key, value in expected_frame.items())
    ]
    archives = (
        {kind: _archive_bytes(radio, child, kind, expected) for kind in ("source", "recovered")}
        if session_bound
        else {}
    )
    specific_failure = session_bound and (
        any(value is False for value in archives.values())
        or len(delivery) > 1
        or any(row.get("message_id") != ordinal or row.get("sha256") != digest for row in delivery)
    )
    cleanup = child.get("cleanup") or {}
    retained_as_planned = bool(cleanup.get("session_retained")) == (ordinal < numbered.count)
    observation_bound = (
        child.get("status") == "completed"
        and session_bound
        and settings_bound
        and receiver_first
        and original_confirmed
        and all(value == digest for value in prepared_hashes.values())
        and not specific_failure
        and archives.get("source") is True
        and accounting.get("evidence_complete") is True
        and accounting.get("data_originals") == accounting.get("data_attempts") == 1
        and cleanup.get("confirmed") is True
        and retained_as_planned
    )
    verified = (
        observation_bound
        and len(delivery) == 1
        and archives == {"source": True, "recovered": True}
        and verification.get("bytes_equal") is True
        and verification.get("sha256") == digest
        and verification.get("length_bytes") == len(expected)
        and accounting.get("accepted_fragments") == accounting.get("delivered_messages") == 1
        and accounting.get("accepted_fragment_bytes")
        == accounting.get("verified_delivered_bytes")
        == len(expected)
    )
    non_delivery = (
        observation_bound
        and accounting.get("observed_delivery_failure") is True
        and accounting.get("accepted_fragments") == accounting.get("delivered_messages") == 0
        and not delivery
        and archives.get("recovered") is None
        and not verification
    )
    return {
        "ordinal": ordinal,
        "run_id": child["id"],
        "session_id": child.get("session_id"),
        "message_id": child.get("message_id"),
        "status": child["status"],
        "assessment": "fail" if specific_failure else "pass" if verified else "inconclusive",
        "reason": child.get("error") or child.get("evidence_error"),
        "session_bound": session_bound,
        "settings_bound": settings_bound,
        "receiver_first": receiver_first,
        "arm_to_start_reply_ms": arm_ms,
        "original_tx_confirmed": original_confirmed,
        "data_attempts_observed": len(originals) if session_bound else None,
        "accepted_fragments_observed": accounting.get("accepted_fragments")
        if session_bound and settings_bound
        else None,
        "delivery_reports": len(delivery) if session_bound else None,
        "source_sha256": digest,
        "prepared_sha256": prepared_hashes,
        "archive_matches": archives,
        "rf_delivery_evidence_complete": verified or non_delivery,
        "observed_non_delivery": non_delivery,
        "missing_evidence": child.get("missing_evidence"),
        "signal_samples": signal_samples if session_bound and settings_bound else [],
        "sender_transfer_window": accounting.get("sender_transfer_window"),
        "wire_sha256": wire_sha256,
        "cleanup_confirmed": cleanup.get("confirmed") is True,
        "retained_as_planned": retained_as_planned,
    }


def _series_metrics(members, count, length):
    verified = sum(row["assessment"] == "pass" for row in members)
    completed = len(members) == count
    originals = sum(row.get("original_tx_confirmed", False) for row in members)
    non_deliveries = sum(row["observed_non_delivery"] for row in members)
    reconciled = completed and all(row["rf_delivery_evidence_complete"] for row in members)
    # The case window uses one sender clock and includes time between numbered messages.
    windows = [row.get("sender_transfer_window") or {} for row in members]
    intervals = [
        (window.get("first_tx_command_us"), window.get("last_tx_done_us")) for window in windows
    ]
    duration = None
    if (
        reconciled
        and all(type(start) is int and type(end) is int and start < end for start, end in intervals)
        and all(left[1] <= right[0] for left, right in zip(intervals, intervals[1:], strict=False))
    ):
        duration = intervals[-1][1] - intervals[0][0]
    useful_bytes = verified * length
    bit_rate = 8_000_000 * useful_bytes / duration if duration else None
    signal_samples = [
        {"ordinal": row["ordinal"], **sample}
        for row in members
        for sample in row.get("signal_samples", ())
    ]
    return {
        "verified_messages": verified,
        "requested_messages": count,
        "recorded_messages": len(members),
        "confirmed_originals_observed": originals,
        "data_attempts_observed": sum(row.get("data_attempts_observed") or 0 for row in members),
        "verified_accepted_fragments": verified,
        "verified_accepted_fragment_bytes": useful_bytes,
        "verified_delivered_bytes": useful_bytes,
        "all_messages_recorded": completed,
        "rf_evidence_complete": reconciled,
        "observed_non_deliveries": non_deliveries,
        "unresolved_messages": count - verified - non_deliveries,
        "sender_timing_complete": duration is not None,
        "unique_original_delivery_ratio": verified / originals if reconciled else None,
        "accepted_fragment_bps": bit_rate,
        "goodput_bps": bit_rate,
        "sender_transfer_window": {
            "basis": "first DATA TX command through final DATA TX done on one sender boot",
            "first_tx_command_us": intervals[0][0] if duration else None,
            "last_tx_done_us": intervals[-1][1] if duration else None,
            "duration_us": duration,
            "unavailable_reason": None
            if duration
            else "Complete ordered sender timing is unavailable",
        },
        "signal_samples": signal_samples,
        "signal_sample_count": len(signal_samples),
        "rssi_dbm_median": median(row["rssi_dbm"] for row in signal_samples)
        if signal_samples
        else None,
        "snr_db_median": median(row["snr_db"] for row in signal_samples)
        if signal_samples
        else None,
    }


async def run_series(radio, request, count, run_child, record):
    """Execute one bounded case through its existing owned radio child callback."""
    if type(count) is not int or not 1 <= count <= 100:
        raise ValueError("IF-02 requires one through 100 numbered messages")
    if request.message_bytes not in SIZES or request.link.fragment_payload_bytes != 160:
        raise ValueError("IF-02 requires an authored single-frame known-data size")
    readiness = radio.numbered_preflight(request)
    if not readiness["ready"]:
        raise ValueError("; ".join(readiness["blockers"]))
    numbered = radio.numbered_session(count, lab=False, security="none", observe_non_delivery=True)
    members, seen = [], set()
    dispatched = 0
    try:
        for ordinal in range(1, count + 1):
            dispatched = ordinal
            child = await run_child(request, numbered)
            member = _member(radio, request, numbered, ordinal, child)
            if member["run_id"] in seen:
                member.update(
                    assessment="inconclusive",
                    rf_delivery_evidence_complete=False,
                    observed_non_delivery=False,
                    reason="The child radio record was reused within the numbered workload",
                )
            seen.add(member["run_id"])
            members.append(member)
            record({"if02_numbered_member": member})
            if not member["rf_delivery_evidence_complete"]:
                break
    finally:
        try:
            cleanup = await radio.close_numbered(numbered, record)
        except (OSError, RuntimeError, ValueError) as exc:
            cleanup = {"error": str(exc) or type(exc).__name__}
        clean = all((cleanup.get(role) or {}).get("confirmed") is True for role in "AB")
        record(
            {
                "numbered_session_cleanup": cleanup,
                "session_id": numbered.session_id,
                "wire_run_id": numbered.wire_run_id,
                "confirmed": clean,
                "unresolved_ordinal": dispatched if dispatched > len(members) else None,
                "undispatched_ordinals": list(range(dispatched + 1, count + 1)),
            }
        )
    if not clean:
        raise ValueError("IF-02 numbered session cleanup was not confirmed")
    metrics = _series_metrics(members, count, request.message_bytes)
    assessment = (
        "pass"
        if metrics["rf_evidence_complete"] and metrics["verified_messages"]
        else "fail"
        if any(row["assessment"] == "fail" for row in members)
        else "inconclusive"
    )
    last = members[-1]
    status = (
        last["status"]
        if last["status"] != "completed"
        else "completed"
        if metrics["all_messages_recorded"]
        else "failed"
    )
    result = {
        "status": status,
        "assessment": assessment,
        "reason": None
        if assessment == "pass"
        else (last["reason"] or "The intended numbered workload or its evidence is incomplete"),
        "cleanup_verified": clean,
        "measurements": {
            **metrics,
            "session_id": numbered.session_id,
            "wire_run_id": numbered.wire_run_id,
            "source_seed": request.source_seed,
            "requested_profile": request.plan().model_dump(),
            "members": members,
        },
        "assertions": [
            {"code": "matched_numbered_workload_and_exact_deliveries", "outcome": assessment},
            {"code": "final_idle_session_cleanup", "outcome": "pass"},
        ],
    }
    record({"if02_numbered_series": result})
    return result
