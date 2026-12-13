"""Matrix inputs and observed timing statistics for echo and local crypto."""

from hashlib import sha256
from math import ceil
from statistics import fmean, median

from . import content_series, crypto_benchmark_v2, echo_accounting, rf_events_v2
from .experiments_v2 import Radio, known_data, ldro_enabled
from .radio_runs import MAX_RADIO_EVENTS, EchoMissingReplyCheck, EchoRadioRunRequest
from .run_protocol_v2 import Accepted, AppliedConfiguration, EchoPlan

MISSING_REPLY_FIXTURE_DURATION_MS = 10000

GROUPS = {
    "TIME-01": {"C1": "matched_echoes", "C2": "controlled_missing_reply"},
    "SEC-04": {"C1": "operation_timing"},
}


def cases(request, groups):
    if request.catalog_id == "SEC-04":
        for role in request.roles:
            for size in (16, 64, 160, 199):
                for repetition in range(1, request.repetitions + 1):
                    yield {
                        "group": "C1",
                        "variant": f"bytes_{size}",
                        "repetition": repetition,
                        "driver": "local_crypto",
                        "role": role,
                        "message_bytes": size,
                        "iterations": request.diagnostic_iterations,
                    }
        return
    for group in groups:
        choices = (
            ((64, "none"),)
            if group == "C2"
            else tuple((size, mode) for size in (16, 64, 160) for mode in ("none", "aes128_gcm"))
        )
        for size, mode in choices:
            for direction in request.directions:
                for repetition in range(1, request.repetitions + 1):
                    case = {
                        "group": group,
                        "variant": f"bytes_{size}_{mode}" if group == "C1" else "missing_reply",
                        "repetition": repetition,
                        "driver": "echo_batch" if group == "C1" else "echo_timeout_fixture",
                        "role": direction,
                        "direction": direction,
                        "message_bytes": size,
                        "security": mode,
                        "message_count": request.messages_per_case if group == "C1" else 1,
                    }
                    case.update(content_series.child_settings(echo_request(request, case)))
                    if group == "C2":
                        case["duration_basis"] = (
                            "The missing-reply fixture waits for the requester deadline. "
                            "The 10-second bound also applies to both intact controls."
                        )
                    yield case


def echo_request(matrix, case):
    return EchoRadioRunRequest(
        direction=case["direction"],
        security=case["security"],
        message_bytes=case["message_bytes"],
        source_seed=(matrix.seed + case["repetition"] - 1) % 2**32,
        radio=Radio(),
        timeout_ms=MISSING_REPLY_FIXTURE_DURATION_MS
        if case["group"] == "C2"
        else content_series.PROCEDURE_MINIMUM_DURATION_MS,
    )


def echo_timeout_request(matrix, case):
    return EchoMissingReplyCheck(**echo_request(matrix, case).model_dump())


def _one(record, role, name):
    rows = [e for e in record["events"] if e["role"] == role and e["name"] == name]
    if len(rows) != 1:
        raise ValueError(f"{role} requires one retained {name}")
    return rows[0]


def _bound_echo(record, plan):
    """Reassess a saved child within its own settings, USB identities and boot clocks."""
    requester, responder = plan.spec.direction.split("_TO_")
    if (record["sender"], record["receiver"]) != (requester, responder) or record[
        "plan"
    ] != plan.model_dump():
        raise ValueError("Echo plan or direction differs from the requested case")
    if (
        record["status"] != "completed"
        or record.get("error")
        or record.get("evidence_error")
        or record.get("saved_integrity_error")
        or record["cleanup"]["confirmed"] is not True
    ):
        raise ValueError("Echo transaction, evidence or cleanup is incomplete")
    if (
        record["security"]["profile"] != plan.spec.security
        or record["saved_files"]["wire"]["sha256"] != record["wire_sha256"]
        or len(record["wire_sha256"]) != 64
        or bytes.fromhex(record["wire_sha256"]).hex() != record["wire_sha256"]
        or record["saved_files"]["wire"]["length_bytes"] != record["wire_bytes"]
    ):
        raise ValueError("Recorded security profile or wire digest differs")
    source_digest = sha256(
        known_data(plan.spec.source_seed, 1, plan.spec.message_bytes)
    ).hexdigest()
    verification = record["verification"]
    if (
        verification["sha256"] != source_digest
        or verification["length_bytes"] != plan.spec.message_bytes
    ):
        raise ValueError("Echo source digest or length differs from the requested recipe")
    if not isinstance(record["events"], list) or len(record["events"]) > MAX_RADIO_EVENTS:
        raise ValueError("Echo event collection exceeds the radio evidence bound")

    bindings = {}
    ranges = {}
    for role in (requester, responder):
        identity, binding = record["identities"][role], record["physical_bindings"][role]
        if (binding["role"], binding["device_id"], binding["boot_id"]) != (
            role,
            identity["device_id"],
            identity["boot_id"],
        ) or not binding["connection_id"]:
            raise ValueError(f"{role} USB identity, boot or connection is unbound")
        bindings[role] = (identity["device_id"], identity["boot_id"], binding["connection_id"])
        summary = record["summaries"][role]
        prepared = rf_events_v2.PreparedData.model_validate(
            _one(record, role, "run.prepared")["data"]
        )
        rf_events_v2.SummaryData.model_validate(summary)
        actual = record["applied_settings"][role]
        applied = AppliedConfiguration.model_validate(actual)
        if (
            actual != applied.model_dump()
            or actual["radio"]
            != {**plan.radio.model_dump(), "ldro_enabled": ldro_enabled(plan.radio)}
            or actual["link"] != plan.link.model_dump()
            or prepared.config_revision != applied.config_revision
            or prepared.source_sha256 != source_digest
            or prepared.source_length_bytes != plan.spec.message_bytes
        ):
            raise ValueError(f"{role} prepared source or applied configuration differs")
        if (
            summary != _one(record, role, "run.summary")["data"]
            or summary["session_id"] != record["session_id"]
            or summary["role"] != ("sender" if role == requester else "receiver")
            or summary["config_revision"] != applied.config_revision
            or summary["telemetry_drops"]
            or summary["validity_reasons"]
            or summary["cleanup_errors"]
            or record["cleanup"]["details"][role]["confirmed"] is not True
        ):
            raise ValueError(f"{role} terminal summary or cleanup does not match the child")
    if (
        bindings[requester][0] == bindings[responder][0]
        or bindings[requester][2] == bindings[responder][2]
    ):
        raise ValueError("Requester and responder require distinct bound devices and connections")

    for row in record["events"]:
        role = row["role"]
        # Health and operation records share the RF event envelope and boot counter.
        event = rf_events_v2.Envelope.model_validate(
            {key: row[key] for key in rf_events_v2.Envelope.model_fields}
        )
        if (event.node_role, event.device_id, event.boot_id, event.run_id) != (
            role,
            *bindings[role][:2],
            record["id"],
        ):
            raise ValueError("Event role, device, boot or run differs from its bound child")
        point = (event.event_seq, event.uptime_us)
        if role in ranges:
            last = ranges[role][1]
            if point[0] <= last[0] or point[1] < last[1]:
                raise ValueError("Echo events are duplicated or out of local clock order")
            ranges[role][1] = point
        else:
            ranges[role] = [point, point]
    timing = echo_accounting.assess(record)
    if any(
        record["timing"][key] != timing[key]
        for key in ("n", "samples", "exclusions", "median_us", "p95_us", "minimum_us", "maximum_us")
    ):
        raise ValueError("Cached RTT statistics differ from the retained requester events")
    return timing, bindings, ranges


def _timeout_window(record, plan, timing):
    requester, responder = record["sender"], record["receiver"]
    if timing["n"] or [e["reason"] for e in timing["exclusions"]] != ["timeout"]:
        raise ValueError("Expected one timeout exclusion and no requester RTT")
    control = record["echo_timeout_control"]
    start = Accepted.model_validate(control["requester_start"])
    stopped = control["responder_idle"]
    if (
        control["responder_stop"]["state"] != "idle"
        or (stopped["node_role"], stopped["state"], stopped["run_id"], stopped["operation_id"])
        != (responder, "idle", None, None)
        or stopped["uptime_us"] < _one(record, responder, "run.summary")["uptime_us"]
        or any(
            stopped[k] != record["applied_settings"][responder][k]
            for k in ("radio", "link", "config_revision")
        )
    ):
        raise ValueError(
            "Stopped responder did not confirm the expected configuration and idle state"
        )
    tx = _one(record, requester, "tx.attempt")
    sent = rf_events_v2.AttemptData.model_validate(tx["data"])
    result = _one(record, requester, "echo.result")
    outcome = rf_events_v2.EchoData.model_validate(result["data"])
    prepared = _one(record, requester, "run.prepared")
    drain = prepared["data"]["budget"]["drain_us"]
    wait_until = start.deadline_us - drain
    requester_summary = record["summaries"][requester]
    peer_summary = record["summaries"][responder]
    completed = [
        e
        for e in record["events"]
        if e["role"] == requester
        and e["name"] == "operation.result"
        and e["data"]["operation_id"] == start.operation_id
    ]
    if (
        len(completed) != 1
        or completed[0]["data"]["status"] != "failed"
        or (completed[0]["data"]["error"] or {}).get("code") != "TIMEOUT"
        or completed[0]["event_seq"] <= result["event_seq"]
    ):
        raise ValueError("Timeout operation does not close the requester's accepted start")
    if (
        any(
            e["name"] == "rx.accepted" or (e["role"] == responder and e["name"] == "tx.attempt")
            for e in record["events"]
        )
        or peer_summary["stop_reason"] != "operator"
        or peer_summary["tx_attempts"] != 0
        or peer_summary["delivered_messages"] != 0
        or requester_summary["stop_reason"] != "timeout"
        or requester_summary["tx_attempts"] != 1
        or record["verification"]["bytes_equal"] is not None
    ):
        raise ValueError("Controlled no-reply counts or outcomes conflict")
    if (
        sent.frame_type != "echo_request"
        or sent.status != "completed"
        or sent.session_id != record["session_id"]
        or sent.frame_seq != outcome.request_frame_seq
        or sent.message_id != 1
        or sent.fragment_index != 0
        or sent.attempt_index != 1
        or sent.frame_bytes
        != 40 + plan.spec.message_bytes + (16 if plan.spec.security == "aes128_gcm" else 0)
        or sent.tx_command_us != outcome.tx_command_us
        or outcome.reply_frame_seq is not None
        or outcome.payload_bytes != plan.spec.message_bytes
        or outcome.payload_sha256 != record["verification"]["sha256"]
        or control["drain_us"] != drain
        or not prepared["uptime_us"]
        <= start.deadline_us - plan.spec.max_duration_ms * 1000
        <= tx["uptime_us"]
        or not sent.tx_done_us
        <= tx["uptime_us"]
        < wait_until
        <= result["uptime_us"]
        <= start.deadline_us
    ):
        raise ValueError("Confirmed request or requester-local timeout window differs")
    return {
        "tx_command_us": sent.tx_command_us,
        "timeout_observed_us": result["uptime_us"],
        "reply_cutoff_us": wait_until,
        "requester_deadline_us": start.deadline_us,
        "request_frame_seq": sent.frame_seq,
    }


def controlled_timeout_report(record):
    report = {
        "verified": False,
        "rtt_us": None,
        "requester": record.get("sender") if isinstance(record, dict) else None,
        "responder": record.get("receiver") if isinstance(record, dict) else None,
        "reason": "controlled_timeout_evidence_incomplete",
    }
    try:
        plan = EchoPlan.model_validate(record["plan"])
        timing, _, _ = _bound_echo(record, plan)
        report.update(verified=True, reason="timeout", **_timeout_window(record, plan, timing))
    except (KeyError, ValueError, TypeError, AttributeError, IndexError) as exc:
        report["detail"] = _reason(exc)
    return report


def _reason(exc):
    # Wire model errors can include entire input records. Expose a bounded reason only.
    return str(exc) if type(exc) is ValueError else "Malformed or missing echo evidence"


def matched_echo_recovery(before, missing, after, request):
    """Require two independently verified replies bracketing one controlled no-reply."""
    records = (before, missing, after)
    report = {"verified": False, "reason": None, "controls": []}
    try:
        plan = request.plan()
        if len({r["id"] for r in records}) != 3 or len({r["session_id"] for r in records}) != 3:
            raise ValueError("Echo recovery requires three fresh run and session identities")
        previous_bindings = previous_ranges = None
        for position, record in zip(("before", "missing", "after"), records, strict=True):
            timing, bindings, ranges = _bound_echo(record, plan)
            if previous_bindings is not None and (
                bindings != previous_bindings
                or any(
                    ranges[role][0][0] <= previous_ranges[role][1][0]
                    or ranges[role][0][1] < previous_ranges[role][1][1]
                    for role in bindings
                )
            ):
                raise ValueError(
                    "Controls must bracket the timeout on the same node boots and connections"
                )
            previous_bindings, previous_ranges = bindings, ranges
            if position == "missing":
                _timeout_window(record, plan, timing)
                continue
            if record.get("echo_timeout_control") or timing["n"] != 1 or timing["exclusions"]:
                raise ValueError("Intact control lacks one exact requester-local reply")
            sample = timing["samples"][0]
            report["controls"].append(
                {
                    "position": position,
                    "requester": record["sender"],
                    "run_id": record["id"],
                    "session_id": record["session_id"],
                    "device_id": sample["device_id"],
                    "boot_id": sample["boot_id"],
                    "request_frame_seq": sample["request_frame_seq"],
                    "reply_frame_seq": sample["reply_frame_seq"],
                    "tx_command_us": sample["tx_command_us"],
                    "reply_accepted_us": sample["reply_accepted_us"],
                    "rtt_us": sample["rtt_us"],
                }
            )
        report["verified"] = True
    except (KeyError, ValueError, TypeError, AttributeError, IndexError) as exc:
        report["reason"] = _reason(exc)
    return report


def crypto_report(records):
    result = crypto_benchmark_v2.assess(records)
    if not result["complete"]:
        return {"complete": False, "reasons": result["reasons"]}
    terminal = next(
        event["data"]["result"] for event in records if event["name"] == "operation.result"
    )
    first = {
        event["data"]["path"]: event["data"]["samples"][0][1] - event["data"]["samples"][0][0]
        for event in records
        if event["name"] == "crypto.benchmark" and event["data"]["phase"] == "first_call"
    }
    payload = terminal["payload_bytes"]
    vectors = {}
    for path, samples in result["timed"].items():
        ordered = sorted(samples)
        vectors[path] = {
            "n": len(samples),
            "first_call_us": first[path],
            "checked_warmups": result["counts"][path]["warmup"],
            "median_us": median(samples),
            "p95_us": ordered[ceil(0.95 * len(samples)) - 1],
            "mean_us": fmean(samples),
            "min_us": ordered[0],
            "max_us": ordered[-1],
            "mean_us_per_payload_byte": fmean(samples) / payload,
            "median_at_timer_resolution": median(samples) <= terminal["timestamp_resolution_us"],
        }
    return {
        "complete": True,
        "checked_samples": result["checked_samples"],
        "distributions": vectors,
        "identification": {
            key: terminal[key]
            for key in (
                "payload_bytes",
                "implementation",
                "timer",
                "timestamp_resolution_us",
                "configured_cpu_frequency_mhz",
                "dynamic_frequency_enabled",
                "hardware_aes_configured",
                "vector_sha256",
                "first_call_scope",
                "copy_baseline",
            )
        },
    }


def crypto_blockers(node):
    if (
        not node.connected
        or node.wire_profile != "node_control"
        or node.identity is None
        or node.health is None
        or node.health.node_role != node.role
        or node.health.state != "idle"
        or node.snapshot()["connection_state"] != "connected"
    ):
        return [f"Node {node.role} needs a healthy owned main-control connection"]
    try:
        crypto_benchmark_v2.require_capability(
            node.identity.capabilities, node.health.capability_availability
        )
    except ValueError:
        return [f"Node {node.role} lacks the exact local crypto benchmark capability"]
    return []
