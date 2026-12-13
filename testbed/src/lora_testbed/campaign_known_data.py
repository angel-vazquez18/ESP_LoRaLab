"""Saved member evidence for one internal IF-03 known-data campaign case."""

from .campaign_plans import digest

MEMBER_TERMINAL = {"completed", "blocked", "failed", "cancelled", "interrupted", "skipped"}


def series_record(count):
    return {
        "message_count": count,
        "session_id": None,
        "wire_run_id": None,
        "configuration_probe": False,
        "members": [
            {
                "ordinal": ordinal,
                "status": "pending",
                "child": None,
                "record_sha256": None,
                "wire_sha256": None,
                "verification": None,
                "evidence_complete": None,
                "reason": None,
            }
            for ordinal in range(1, count + 1)
        ],
        "cleanup": None,
    }


def child_digest(record):
    # Radio get() adds filesystem availability to the persisted record.
    return digest({key: value for key, value in record.items() if key != "available_content"})


def record_member(member, radio):
    record = radio.get(member["child"]["id"])
    if record["status"] not in MEMBER_TERMINAL - {"skipped"}:
        raise ValueError("Grouped radio member did not retain a terminal outcome")
    member.update(
        status=record["status"],
        record_sha256=child_digest(record),
        wire_sha256=record.get("wire_sha256"),
        verification=record.get("verification"),
        evidence_complete=(record.get("accounting") or {}).get("evidence_complete"),
        reason=record.get("error") or record.get("reason"),
    )
    return record


def skip_pending(series, reason):
    for member in series["members"]:
        if member["status"] == "pending":
            member.update(status="skipped", reason=reason)


def member_matches_session(saved, series, ordinal):
    return (
        saved.get("session_id") == series["session_id"]
        and saved.get("wire_run_id") == series["wire_run_id"]
        and saved.get("numbered_count") == series["message_count"]
        and saved.get("message_id") == ordinal
    )


def verify_series(case, planned, children):
    """Bind terminal member records to one saved case, without a live runner."""
    series = case["grouped_known_data"]
    members = series["members"]
    if (
        case["child"] is not None
        or series["message_count"] != planned["message_count"]
        or [row["ordinal"] for row in members] != list(range(1, planned["message_count"] + 1))
        or any(member["status"] not in MEMBER_TERMINAL for member in members)
    ):
        raise ValueError("Grouped campaign message count or outcomes differ")
    seen = set()
    for member in members:
        child = member["child"]
        if child is None:
            if member["record_sha256"] is not None or member["status"] == "completed":
                raise ValueError("Grouped campaign member evidence is missing")
            continue
        identifier = child["id"]
        if child["service"] != "radio" or identifier in seen:
            raise ValueError("Grouped campaign member identity differs")
        seen.add(identifier)
        saved = children[identifier]
        if (
            saved["id"] != identifier
            or child_digest(saved) != member["record_sha256"]
            or saved["status"] != member["status"]
            or saved.get("wire_sha256") != member["wire_sha256"]
            or saved.get("verification") != member["verification"]
            or (saved.get("accounting") or {}).get("evidence_complete")
            != member["evidence_complete"]
        ):
            raise ValueError("Grouped campaign recorded member hash or outcome differs")
        # C4's single pre-arm refusal runs outside the numbered session.
        spec = saved["plan"]["spec"]
        expected = planned["request"]
        if (
            spec["direction"] != expected["direction"]
            or spec["message_bytes"] != expected["message_bytes"]
            or spec["source_seed"] != expected["source_seed"]
            or spec["security"] != "none"
            or spec["source"] != "known_data"
            or spec["max_duration_ms"] != expected["timeout_ms"]
            or saved["plan"]["radio"] != expected["radio"]
            or saved["plan"]["link"] != expected["link"]
            or series["session_id"] is not None
            and (
                not member_matches_session(saved, series, member["ordinal"])
                or len(seen) != member["ordinal"]
            )
            or series["session_id"] is None
            and (member["ordinal"] != 1 or not series["configuration_probe"])
        ):
            raise ValueError("Grouped campaign radio request or session differs")
    if case["status"] == "completed" and (
        not series["session_id"]
        or not (series["cleanup"] or {}).get("confirmed")
        or any(member["status"] != "completed" for member in members)
    ):
        raise ValueError("Completed grouped campaign lacks member/session cleanup evidence")
