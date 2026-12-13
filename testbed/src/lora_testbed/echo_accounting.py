"""Reconcile echo evidence before reporting requester-local timing distributions."""

import hashlib
import json
import math
from statistics import median

from .experiments_v2 import Link, Radio, known_data, ldro_enabled
from .rf_events_v2 import EchoData
from .run_protocol_v2 import AppliedConfiguration

_PROFILE_FIELDS = {
    "applied_settings",
    "physical_bindings",
    "execution_schema_sha256",
    "receiver_power_dbm",
}
_LOCAL_EVENT_TIMESTAMPS = {
    "rx.accepted": "accepted_us",
    "rx.frame": "rx_done_us",
    "tx.attempt": "tx_done_us",
    "echo.result": "reply_accepted_us",
}


class _Excluded(ValueError):
    def __init__(self, reason, detail=None):
        self.reason, self.detail = reason, detail
        super().__init__(reason)


def _distribution(samples):
    ordered = sorted(sample["rtt_us"] for sample in samples)
    return {
        "n": len(ordered),
        "median_us": median(ordered) if ordered else None,
        "p95_us": ordered[math.ceil(0.95 * len(ordered)) - 1] if ordered else None,
        "minimum_us": ordered[0] if ordered else None,
        "maximum_us": ordered[-1] if ordered else None,
    }


def _bound_profile(record, source, peer, one):
    if not _PROFILE_FIELDS.intersection(record):
        return {"status": "unavailable", "policy": "legacy", "reason": "legacy_profile_unavailable"}
    try:
        plan = record["plan"]
        radio = Radio.model_validate(plan["radio"])
        link = Link.model_validate(plan["link"])
        if (
            {source, peer} != {"A", "B"}
            or plan["spec"]["direction"] != f"{source}_TO_{peer}"
            or radio.model_dump() != plan["radio"]
            or link.model_dump() != plan["link"]
        ):
            raise _Excluded("requested_profile_mismatch")
        asymmetric = "receiver_power_dbm" in record
        power = record.get("receiver_power_dbm")
        if asymmetric and (type(power) is not int or not 2 <= power <= 20):
            raise _Excluded("requested_profile_mismatch", "Invalid responder power request")

        roles = {}
        for role in (source, peer):
            identity, binding = record["identities"][role], record["physical_bindings"][role]
            if (binding["role"], binding["device_id"], binding["boot_id"]) != (
                role,
                identity["device_id"],
                identity["boot_id"],
            ) or not binding["connection_id"]:
                raise _Excluded("role_binding_mismatch", role)
            resolution = (identity.get("capabilities") or {}).get("timestamp_resolution_us")
            if type(resolution) is not int or resolution <= 0:
                raise _Excluded("timestamp_resolution_unavailable", role)
            raw = record["applied_settings"][role]
            applied = AppliedConfiguration.model_validate(raw)
            selected = radio.model_dump()
            if asymmetric and role == peer:
                selected["tx_power_dbm"] = power
            if (
                raw != applied.model_dump()
                or raw["radio"] != {**selected, "ldro_enabled": ldro_enabled(radio)}
                or raw["link"] != plan["link"]
            ):
                raise _Excluded("applied_profile_mismatch", role)
            prepared = one(role, "run.prepared")
            summary = one(role, "run.summary")
            if (
                prepared["config_revision"] != applied.config_revision
                or summary["config_revision"] != applied.config_revision
                or summary["session_id"] != record["session_id"]
                or summary["role"] != ("sender" if role == source else "receiver")
                or summary != record["summaries"][role]
                or prepared["source_sha256"] != record["verification"]["sha256"]
                or prepared["source_length_bytes"] != plan["spec"]["message_bytes"]
            ):
                raise _Excluded("prepared_or_summary_profile_mismatch", role)
            roles[role] = {
                "device_id": identity["device_id"],
                "boot_id": identity["boot_id"],
                "connection_id": binding["connection_id"],
                "timestamp_resolution_us": resolution,
                "applied_settings": raw,
            }
        if any(roles[source][key] == roles[peer][key] for key in ("device_id", "connection_id")):
            raise _Excluded("role_binding_mismatch", "Both roles must have distinct bindings")
    except _Excluded:
        raise
    except (AttributeError, KeyError, TypeError, ValueError):
        raise _Excluded("profile_provenance_unavailable") from None
    return {
        "status": "verified",
        "policy": "asymmetric_power" if asymmetric else "matched",
        "roles": roles,
    }


def _check_local_event_order(events):
    last = {"A": (0, 0), "B": (0, 0)}
    prepared = {}
    for event in events:
        role, seq, uptime = event["role"], event["event_seq"], event["uptime_us"]
        if (
            event["node_role"] != role
            or type(seq) is not int
            or type(uptime) is not int
            or seq <= last[role][0]
            or uptime < last[role][1]
        ):
            raise _Excluded("echo_event_order_or_role_mismatch", role)
        last[role] = (seq, uptime)
        if event["name"] == "run.prepared":
            prepared[role] = uptime
        stamp = event["data"].get(_LOCAL_EVENT_TIMESTAMPS.get(event["name"]))
        stamps = [stamp]
        if event["name"] == "tx.attempt":
            stamps.append(event["data"].get("tx_command_us"))
        if any(
            type(point) is not int or role not in prepared or not prepared[role] <= point <= uptime
            for point in stamps
            if point is not None
        ):
            raise _Excluded("local_timestamp_mismatch", role)


def assess(record):
    samples, exclusions = [], []
    profile = {"status": "unavailable", "reason": "profile_provenance_unavailable"}
    phases = None
    rejected = [
        {"role": event["role"], **event["data"]}
        for event in record.get("events", [])
        if event.get("name") == "rx.rejected"
    ]

    def exclude(reason, detail=None):
        raise _Excluded(reason, detail)

    try:
        source, peer = record["sender"], record["receiver"]
        if record["plan"]["spec"]["source"] != "echo":
            exclude("not_echo")
        if record["status"] != "completed":
            exclude("execution_" + record["status"], record.get("error"))
        if record.get("saved_integrity_error"):
            exclude("saved_evidence_unverified", record["saved_integrity_error"])
        if record.get("evidence_error"):
            exclude("incomplete_telemetry", record["evidence_error"])
        if not record.get("cleanup", {}).get("confirmed"):
            exclude("cleanup_unconfirmed")
        events = record["events"]
        for event in events:
            identity = record["identities"][event["role"]]
            if (event.get("device_id"), event.get("boot_id"), event.get("run_id")) != (
                identity["device_id"],
                identity["boot_id"],
                record["id"],
            ):
                exclude("clock_or_run_mismatch")
        for role in (source, peer):
            summary = record["summaries"][role]
            if summary.get("telemetry_drops") or summary.get("validity_reasons"):
                exclude("incomplete_telemetry")

        def rows(role, name):
            return [
                event["data"] for event in events if event["role"] == role and event["name"] == name
            ]

        def one(role, name):
            found = rows(role, name)
            if len(found) != 1:
                exclude("missing_or_multiple_" + name.replace(".", "_"))
            return found[0]

        try:
            profile = _bound_profile(record, source, peer, one)
            if profile["status"] == "verified":
                _check_local_event_order(events)
        except _Excluded as exc:
            profile = {"status": "unavailable", "reason": exc.reason}
            raise
        result = EchoData.model_validate(one(source, "echo.result")).model_dump()
        summary = EchoData.model_validate(record["summaries"][source]["echo"]).model_dump()
        if result != summary or result["session_id"] != record["session_id"]:
            exclude("result_summary_mismatch")
        if not result["valid"]:
            exclude(result["reason"])
        spec = record["plan"]["spec"]
        expected = known_data(spec["source_seed"], 1, spec["message_bytes"])
        digest = hashlib.sha256(expected).hexdigest()
        verification = record.get("verification") or {}
        if (
            bytes.fromhex(result["reply_hex"] or "") != expected
            or result["payload_bytes"] != len(expected)
            or result["payload_sha256"] != digest
            or not verification.get("bytes_equal")
            or (
                profile["status"] == "verified"
                and (verification.get("sha256"), verification.get("length_bytes"))
                != (digest, len(expected))
            )
        ):
            exclude("content_mismatch")
        request_tx, reply_tx = one(source, "tx.attempt"), one(peer, "tx.attempt")
        request_rx, reply_rx = one(peer, "rx.accepted"), one(source, "rx.accepted")
        frame_size = 40 + len(expected) + (16 if spec["security"] == "aes128_gcm" else 0)
        for role, tx, rx, origin, sequence, kind in (
            (peer, request_tx, request_rx, source, result["request_frame_seq"], "echo_request"),
            (source, reply_tx, reply_rx, peer, result["reply_frame_seq"], "echo_reply"),
        ):
            if (
                tx["session_id"] != record["session_id"]
                or tx["frame_seq"] != sequence
                or tx["message_id"] != 1
                or tx["fragment_index"] != 0
                or tx["frame_type"] != kind
                or tx["frame_bytes"] != frame_size
                or tx["status"] != "completed"
                or tx["attempt_index"] != 1
                or tx["tx_command_us"] is None
                or tx["tx_done_us"] is None
                or tx["tx_done_us"] < tx["tx_command_us"]
                or rx["session_id"] != record["session_id"]
                or rx["frame_seq"] != sequence
                or rx["source_role"] != origin
                or rx["message_id"] != 1
                or rx["fragment_index"] != 0
                or rx["payload_bytes"] != len(expected)
            ):
                exclude("unmatched_request_or_reply")
            observed = [
                row
                for row in rows(role, "rx.frame")
                if (
                    row["session_id"] == record["session_id"]
                    and row["frame_seq"] == sequence
                    and row["source_role"] == origin
                    and row["frame_type"] == kind
                    and row["message_id"] == 1
                    and row["fragment_index"] == 0
                    and row["frame_bytes"] == frame_size
                    and row["crc_ok"]
                    and row["rx_done_us"] <= rx["accepted_us"]
                )
            ]
            if not observed:
                exclude("missing_receive_observation")
        if (
            result["tx_command_us"] != request_tx["tx_command_us"]
            or result["reply_accepted_us"] != reply_rx["accepted_us"]
            or reply_rx["accepted_us"] < request_tx["tx_done_us"]
            or reply_tx["tx_command_us"] < request_rx["accepted_us"]
        ):
            exclude("local_timestamp_mismatch")
        if profile["status"] == "verified":
            for role, tx in ((source, request_tx), (peer, reply_tx)):
                terminal = record["summaries"][role]
                if (terminal.get("first_tx_command_us"), terminal.get("last_tx_done_us")) != (
                    tx["tx_command_us"],
                    tx["tx_done_us"],
                ):
                    exclude("local_tx_summary_mismatch", role)
        host = record.get("host_transaction") or {}
        samples.append(
            {
                "run_id": record["id"],
                "requester": source,
                "device_id": record["identities"][source]["device_id"],
                "boot_id": record["identities"][source]["boot_id"],
                **result,
                "host_transaction_ns": host.get("elapsed_ns"),
            }
        )
        if profile["status"] == "verified":
            phases = {
                "run_id": record["id"],
                "requester": {
                    "role": source,
                    "tx_command_us": request_tx["tx_command_us"],
                    "tx_done_us": request_tx["tx_done_us"],
                    "tx_command_to_done_us": request_tx["tx_done_us"] - request_tx["tx_command_us"],
                },
                "responder": {
                    "role": peer,
                    "request_accepted_us": request_rx["accepted_us"],
                    "reply_tx_command_us": reply_tx["tx_command_us"],
                    "reply_tx_done_us": reply_tx["tx_done_us"],
                    "accepted_request_to_reply_command_us": reply_tx["tx_command_us"]
                    - request_rx["accepted_us"],
                    "reply_tx_command_to_done_us": reply_tx["tx_done_us"]
                    - reply_tx["tx_command_us"],
                },
            }
    except (ValueError, KeyError, TypeError) as exc:
        reason = exc.reason if isinstance(exc, _Excluded) else "malformed_evidence"
        detail = exc.detail if isinstance(exc, _Excluded) else str(exc)[:240]
        exclusions.append(
            {
                "run_id": record.get("id"),
                "reason": reason or "malformed_evidence",
                "detail": detail or None,
            }
        )
    return {
        **_distribution(samples),
        "samples": samples,
        "exclusions": exclusions,
        "rejections": rejected[:128],
        "rejection_count": len(rejected),
        "rejections_truncated": len(rejected) > 128,
        "clock_scope": "requester_device_and_boot",
        "phase": "confirmed_request_tx_command_to_verified_reply_acceptance",
        "profile_provenance": profile,
        "observed_local_phases": phases,
        "hardware_qualified": False,
    }


def distributions(records):
    seen, groups = set(), {}
    for record in records:
        if len(seen) >= 1000:
            raise ValueError("Select at most 1000 echo runs")
        if record["id"] in seen:
            raise ValueError("Select distinct runs; duplicate run ID")
        seen.add(record["id"])
        source, peer = record["sender"], record["receiver"]
        spec = record["plan"]["spec"]
        result = assess(record)
        profile = result["profile_provenance"]
        cohort_profile = {key: profile[key] for key in ("status", "policy") if key in profile}
        if profile["status"] == "verified":
            cohort_profile["roles"] = {
                role: {
                    "timestamp_resolution_us": data["timestamp_resolution_us"],
                    **{key: data["applied_settings"][key] for key in ("radio", "link")},
                }
                for role, data in profile["roles"].items()
            }
        cohort = {
            "requester": source,
            "responder": peer,
            "requester_identity": {
                key: record["identities"][source][key] for key in ("device_id", "boot_id")
            },
            "responder_identity": {
                key: record["identities"][peer][key] for key in ("device_id", "boot_id")
            },
            "radio": record["plan"]["radio"],
            "link": record["plan"]["link"],
            "security": spec["security"],
            "message_bytes": spec["message_bytes"],
            "source_seed": spec["source_seed"],
            "timeout_ms": spec.get("max_duration_ms"),
            "execution_schema_sha256": record.get("execution_schema_sha256"),
            "profile_provenance": cohort_profile,
        }
        key = json.dumps(cohort, sort_keys=True, separators=(",", ":"))
        group = groups.setdefault(
            key,
            {
                "cohort": cohort,
                "samples": [],
                "exclusions": [],
                "rejections": [],
                "rejection_count": 0,
                "observed_local_phases": [],
            },
        )
        for name in ("samples", "exclusions"):
            group[name].extend(result[name])
        if result["observed_local_phases"] is not None:
            group["observed_local_phases"].append(result["observed_local_phases"])
        group["rejections"].extend(
            {"run_id": record["id"], **row}
            for row in result["rejections"][: max(0, 128 - len(group["rejections"]))]
        )
        group["rejection_count"] += result["rejection_count"]
    for group in groups.values():
        group.update(_distribution(group["samples"]))
        group["rejections_truncated"] = group["rejection_count"] > len(group["rejections"])
    return {
        "groups": list(groups.values()),
        "selected_runs": len(seen),
        "hardware_qualified": False,
    }
