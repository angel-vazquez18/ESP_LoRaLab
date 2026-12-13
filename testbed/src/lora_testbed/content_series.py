"""Known-data workload matrices for boundary sizes and matched protection modes."""

import json
from collections import Counter
from hashlib import sha256
from uuid import UUID

from . import crypto_benchmark_v2
from .experiments_v2 import (
    KnownDataPlan,
    KnownDataSpec,
    Link,
    Radio,
    known_data,
    ldro_enabled,
    preview,
)
from .fault_matrices import intact_packet_evidence
from .radio_accounting import reconcile_sweep_loss
from .radio_runs import RadioRunRequest, TransmitterPowerRunRequest
from .run_protocol_v2 import ARM_WINDOW_US
from .session_keys import require_public_metadata

PROCEDURE_MINIMUM_DURATION_MS = 120000
BOUNDARIES = (1, 159, 160, 161, 319, 320, 321, 1200, 48000)
GROUPS = {
    "PKT-01": {"C1": "fragment_boundaries", "C2": "advertised_limits", "C3": "oversize"},
    "SEC-01": {"C1": "paired_single_frame", "C2": "paired_fragmented", "C3": "negative"},
}


def cases(request, groups, message_limit, *, message_limits=None):
    if request.catalog_id == "PKT-01":
        if message_limits is not None:
            if set(message_limits) != {"A", "B"} or any(
                type(limit) is not int or not 1 <= limit <= 65536
                for limit in message_limits.values()
            ):
                raise ValueError(
                    "PKT-01 needs an advertised limit from 1 through 65536 for each node"
                )
            message_limit = min(message_limits.values())
        limits = message_limits or dict.fromkeys(("A", "B"), message_limit)
        edge_sizes = tuple(
            n for n in (message_limit - 1, message_limit) if n > 0 and n not in BOUNDARIES
        )
        variants = {
            "C1": tuple((f"bytes_{n}", n, request.rf_security) for n in BOUNDARIES),
            "C2": tuple((f"bytes_{n}", n, request.rf_security) for n in edge_sizes),
            "C3": (("above_advertised_limit", message_limit + 1, request.rf_security),),
        }
    else:
        modes = ("none", "aes128_gcm")
        variants = {
            "C1": tuple((f"bytes_{n}_{mode}", n, mode) for n in (16, 64, 160) for mode in modes),
            "C2": tuple((f"fragmented_{mode}", 321, mode) for mode in modes),
            "C3": (("wrong_key", 64, "aes128_gcm"), ("peer_profile_mismatch", 64, "aes128_gcm")),
        }
    for group in groups:
        for variant, size, mode in variants[group]:
            for direction in request.directions:
                per_node_refusal = request.catalog_id == "PKT-01" and group == "C3"
                target = direction[-1]
                message_bytes = limits[target] + 1 if per_node_refusal else size
                if request.subset_sizes is not None and message_bytes not in request.subset_sizes:
                    continue
                for repetition in range(1, request.repetitions + 1):
                    case = {
                        "group": group,
                        "variant": variant,
                        "repetition": repetition,
                        "driver": (
                            "content_series"
                            if group != "C3"
                            else "resource_refusal"
                            if request.catalog_id == "PKT-01"
                            else "content_negative"
                        ),
                        "role": direction,
                        "direction": direction,
                        "message_bytes": message_bytes,
                        "message_count": request.messages_per_case if group != "C3" else 1,
                        "security": mode,
                        "fragment_count": (message_bytes + 159) // 160,
                        "final_fragment_bytes": (message_bytes - 1) % 160 + 1,
                        "planning_message_limit": message_limit,
                    }
                    if request.catalog_id == "SEC-01":
                        if group in ("C1", "C2"):
                            case["numbered_protection"] = True
                        # The fragmented workload sends 160-byte full fragments plus the tail.
                        case["public_vector_bytes"] = min(message_bytes, 160)
                    if case["driver"] == "resource_refusal":
                        control = resource_control_request(case)
                        case.update(
                            child_settings(control),
                            control_message_bytes=control.message_bytes,
                            target_role=target,
                            target_message_limit=limits[target],
                        )
                    else:
                        child = run_request(request, case, 0)
                        case.update(child_settings(child))
                        timing = preview(child.plan())["timing"]
                        case["child_budget"] = timing["budget"]
                        if request.catalog_id == "PKT-01":
                            count = case["message_count"]
                            case["packet_workload_budget"] = {
                                "serialized_sessions": count,
                                "planned_original_fragments": count * case["fragment_count"],
                                "total_payload_bytes": count * message_bytes,
                                "payload_bytes_per_session": message_bytes,
                                "negotiated_payload_limit_bytes": message_limit,
                                "within_payload_limit": message_bytes <= message_limit,
                                "member_window_ms": child.timeout_ms,
                                "total_rf_windows_ms": count * child.timeout_ms,
                                "modeled_worst_case_us": count * timing["worst_case_duration_us"],
                            }
                    yield case


def run_request(matrix, case, ordinal):
    repetition = case["repetition"] - 1
    offset = repetition if case.get("numbered_protection") else repetition * 100 + ordinal
    seed = (matrix.seed + offset) % 2**32
    link = Link(fragment_payload_bytes=160, ack_mode="none", max_retries=0)
    radio = Radio()
    size, mode, direction = case["message_bytes"], case["security"], case["direction"]
    timing = preview(
        KnownDataPlan(
            radio=radio,
            link=link,
            spec=KnownDataSpec(
                direction=direction,
                message_bytes=size,
                message_count=1,
                security=mode,
                source_seed=seed,
            ),
        )
    )["timing"]
    duration_ms = timing["recommended_max_duration_ms"]
    if duration_ms is None:
        raise ValueError("Split the procedure workload to fit the supported RF duration")
    return RadioRunRequest(
        direction=direction,
        security=mode,
        message_bytes=size,
        source_seed=seed,
        timeout_ms=duration_ms,
        radio=radio,
        link=link,
    )


def resource_control_request(case):
    """Build the small baseline for an oversized prepare or memory recovery check."""
    return RadioRunRequest(
        direction=case["direction"],
        security=case.get("security", "none"),
        radio=Radio(),
        timeout_ms=PROCEDURE_MINIMUM_DURATION_MS,
    )


def child_settings(request):
    """Record the planned RF settings and deadline separately from applied readback."""
    return {
        "requested_settings": request.radio.model_dump(),
        "requested_link": request.link.model_dump(),
        "requested_child_max_duration_ms": request.timeout_ms,
    }


def protection_preflight(radio, request):
    if (
        type(request) not in (RadioRunRequest, TransmitterPowerRunRequest)
        or request.message_bytes not in (16, 64, 160, 321)
        or request.link.fragment_payload_bytes != 160
        or request.link.ack_mode != "none"
    ):
        raise ValueError("Select an authored SEC-01 positive known-data workload")
    if isinstance(request, TransmitterPowerRunRequest):
        radio.require_numbered_power_case(request)
    if request.security == "none":
        return radio.numbered_preflight(request)
    return radio.preflight(request)


async def run_protection_series(
    radio, request, count, run_child, record, *, observe_non_delivery=False, _lifecycle=None
):
    """Run one independently keyed cohort; only the RF sweep opts into confirmed loss."""
    if type(count) is not int or not 1 <= count <= 100:
        raise ValueError("A positive protection cohort needs 1 through 100 messages")
    ready = protection_preflight(radio, request)
    if not ready["ready"]:
        raise ValueError("; ".join(ready["blockers"]))
    if observe_non_delivery and (request.security != "aes128_gcm" or request.message_bytes != 64):
        raise ValueError("RF sweep loss requires ordinary protected 64-byte DATA")
    numbered = radio.numbered_session(
        count,
        lab=False,
        security=request.security,
        **({"observe_non_delivery": True} if observe_non_delivery else {}),
        **({"_lifecycle": _lifecycle} if _lifecycle is not None else {}),
    )
    members = []
    dispatched = 0
    try:
        for ordinal in range(1, count + 1):
            dispatched = ordinal
            child = await run_child(request, numbered)
            if observe_non_delivery and (child.get("accounting") or {}).get(
                "observed_delivery_failure"
            ):
                evidence = protected_loss_member(child, request, numbered, ordinal, radio.content)
            else:
                evidence = positive_member(child, request, numbered, ordinal, radio.content)
            record(evidence)
            members.append(
                {
                    key: evidence[key]
                    for key in (
                        "ordinal",
                        "child_run_id",
                        "status",
                        "exclusions",
                        "observed_non_delivery",
                    )
                    if key in evidence
                }
            )
            if (
                child["status"] != "completed"
                or "expected_session_retention" in evidence["exclusions"]
                or (observe_non_delivery and evidence["exclusions"])
            ):
                break
    finally:
        cleanup = await radio.close_numbered(numbered, record)
        clean = set(cleanup) == {"A", "B"} and all(node["confirmed"] for node in cleanup.values())
        unresolved = next((member["ordinal"] for member in members if member["exclusions"]), None)
        record(
            {
                "protection_session_cleanup": cleanup,
                "session_id": numbered.session_id,
                "wire_run_id": numbered.wire_run_id,
                "key_set_id": numbered.key_set_id,
                "requested_messages": count,
                "dispatched_messages": dispatched,
                "assessed_ordinals": [member["ordinal"] for member in members],
                "undispatched_ordinals": list(range(dispatched + 1, count + 1)),
                "cleanup_confirmed": clean,
                **(
                    {"unresolved_ordinal": dispatched if dispatched > len(members) else unresolved}
                    if observe_non_delivery
                    else {}
                ),
            }
        )

    if not clean:
        raise ValueError("Positive protection cohort cleanup is unconfirmed")
    verified = sum(
        not member["exclusions"] and not member.get("observed_non_delivery") for member in members
    )
    observed_losses = sum(member.get("observed_non_delivery", False) for member in members)
    complete = verified + observed_losses == count
    return {
        "status": "completed",
        "assessment": "pass" if complete else "inconclusive",
        "reason": None
        if complete
        else "Protected sweep has unresolved DATA evidence"
        if observe_non_delivery
        else "Positive protection cohort is missing verified delivery evidence",
        "cleanup_verified": clean,
        "measurements": {
            "session_id": numbered.session_id,
            "wire_run_id": numbered.wire_run_id,
            "key_set_id": numbered.key_set_id,
            "source_seed": request.source_seed,
            "requested_messages": count,
            "verified_messages": verified,
            **({"observed_non_deliveries": observed_losses} if observe_non_delivery else {}),
            "members": members,
            "undispatched_ordinals": list(range(dispatched + 1, count + 1)),
        },
        "assertions": [
            {
                "code": "numbered_sweep_observations"
                if observe_non_delivery
                else "numbered_positive_delivery",
                "outcome": "pass" if complete else "inconclusive",
            },
            {
                "code": "numbered_sessions_closed_and_idle",
                "outcome": "pass",
            },
        ],
    }


def protected_loss_member(child, request, numbered, ordinal, read_content):
    evidence = {
        "protection_cohort_member": True,
        "ordinal": ordinal,
        "status": child["status"],
        "child_run_id": child["id"],
        "session_id": child.get("session_id"),
        "wire_run_id": child.get("wire_run_id"),
        "observed_non_delivery": False,
        "exclusions": ["unverified_protected_non_delivery"],
    }
    expected = known_data(request.source_seed, ordinal, request.message_bytes)
    cleanup = child.get("cleanup") or {}
    try:
        if (
            child["status"] != "completed"
            or child.get("evidence_error")
            or (child.get("saved_files") or {}).get("recovered")
            or child["message_id"] != ordinal
            or child["numbered_count"] != numbered.count
            or child["session_id"] != numbered.session_id
            or child["wire_run_id"] != numbered.wire_run_id
            or child["physical_bindings"] != numbered.bindings
            or child["applied_settings"] != numbered.applied_settings
            or child.get("receiver_power_dbm") != getattr(request, "receiver_power_dbm", None)
            or child["plan"] != request.plan().model_dump()
            or not numbered.key_set_id
            or child["security"]["key_set_id"] != numbered.key_set_id
            or cleanup.get("confirmed") is not True
            or bool(cleanup.get("session_retained")) != (ordinal < numbered.count)
        ):
            raise ValueError("Protected non-delivery is not bound to the retained numbered session")
        with read_content(child["id"], "source").open("rb") as source:
            if source.read(len(expected) + 1) != expected:
                raise ValueError("Protected non-delivery source archive differs")
        read_content(child["id"], "wire")  # Verify the saved wire hash in the normal readback API.
        loss = reconcile_sweep_loss(child, expected)
        if child["accounting"] != loss:
            raise ValueError("Protected non-delivery evidence differs from saved accounting")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        evidence["reason"] = child.get("error") or str(exc)
        return evidence
    return {**evidence, "observed_non_delivery": True, "exclusions": [], "accounting": loss}


def positive_member(child, request, numbered, ordinal, read_content):
    sender, receiver = ("A", "B") if request.direction == "A_TO_B" else ("B", "A")
    intact = intact_packet_evidence(child, request, read_content)
    protected = request.security == "aes128_gcm"
    sizes = intact["expected_fragment_lengths"]
    expected_radio = {
        role: {**selected.model_dump(), "ldro_enabled": ldro_enabled(selected)}
        for role in ("A", "B")
        for selected in (request.selected_radio(role),)
    }
    observation = protection_observation(child)
    security = child.get("security") or {}
    security_assessment = security.get("assessment") or {}
    applied = child.get("applied_settings") or {}
    cleanup = child.get("cleanup") or {}
    arm_ms = child.get("arm_to_start_reply_ms")
    frames = observation["frames"]
    first = (ordinal - 1) * len(sizes) + 1
    tag = 16 if protected else 0
    expected_wire_lengths = [40 + size + tag for size in sizes]
    checks = {
        "exact_archived_payload_and_delivery": intact["outcome"] == "pass",
        "numbered_run_binding": child.get("message_id") == ordinal
        and child.get("numbered_count") == numbered.count
        and child.get("session_id") == numbered.session_id
        and child.get("wire_run_id") == numbered.wire_run_id
        and child.get("physical_bindings") == numbered.bindings
        and child.get("plan") == request.plan().model_dump()
        and (child.get("sender"), child.get("receiver")) == (sender, receiver),
        "matched_applied_settings": set(applied) == {"A", "B"}
        and applied == numbered.applied_settings
        and child.get("receiver_power_dbm") == getattr(request, "receiver_power_dbm", None)
        and all(
            value["radio"] == expected_radio[role] and value["link"] == request.link.model_dump()
            for role, value in applied.items()
        ),
        "receiver_armed_before_sender_start": type(arm_ms) in (int, float)
        and 0 <= arm_ms < ARM_WINDOW_US / 1000,
        "ordered_frame_lengths_and_sequences": observation["frame_bytes"] == expected_wire_lengths
        and [row["fragment_index"] for row in frames] == list(range(len(sizes)))
        and [row["frame_seq"] for row in frames] == list(range(first, first + len(sizes))),
        "positive_security_evidence": security.get("profile") == request.security
        and security.get("key_set_id") == numbered.key_set_id
        and bool(numbered.key_set_id) == protected
        and security.get("provisioned") == {"A": True, "B": True}
        and security.get("keys_retired_on_host") is True
        and security_assessment.get("classification")
        == ("verified_delivery" if protected else "unprotected")
        and security_assessment.get("node_reported_authenticated_fragments")
        == (len(sizes) if protected else 0)
        and security_assessment.get("authentication_rejections") == 0,
        "expected_session_retention": cleanup.get("confirmed") is True
        and bool(cleanup.get("session_retained")) == (ordinal < numbered.count),
    }
    return {
        "protection_cohort_member": True,
        "exclusions": [name for name, passed in checks.items() if not passed],
        "ordinal": ordinal,
        "status": child["status"],
        "child_run_id": child["id"],
        "session_id": child.get("session_id"),
        "wire_run_id": child.get("wire_run_id"),
        "key_set_id": security.get("key_set_id"),
        "applied_settings": applied,
        "protection_observation": observation,
        "verification": child.get("verification"),
        "accounting": child.get("accounting"),
        "cleanup_confirmed": cleanup.get("confirmed") is True,
        "source_and_recovered": intact,
        "authentication_rejections": security_assessment.get("authentication_rejections"),
        "authenticated_fragments": security_assessment.get("node_reported_authenticated_fragments"),
        "arm_to_start_reply_ms": arm_ms,
        "export": f"/api/radio/runs/{child['id']}/export",
    }


def public_vector_request(payload_bytes):
    return crypto_benchmark_v2.Arguments(iterations=1, payload_bytes=payload_bytes)


def _sha_json(document):
    return sha256(json.dumps(document, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def public_vector_receipt(run_id, binding, payload_bytes, evidence):
    """Bind the existing independently checked public-vector output to the exact owned role."""
    job, records = evidence["job"], evidence["operation_events"] or []
    identity = job["identity"]
    assessed = crypto_benchmark_v2.assess(records)
    terminal = next((row for row in records if row.get("name") == "operation.result"), None)
    timer = terminal["data"]["result"] if assessed["complete"] else {}
    build = {
        key: identity.get(key) for key in ("firmware_build_id", "firmware_commit", "schema_sha256")
    }
    complete = (
        job["status"] == "completed"
        and (job.get("cleanup") or {}).get("confirmed") is True
        and bool(job.get("wire_sha256"))
        and job["role"] == binding["role"]
        and job["physical_binding"] == binding
        and all(identity[key] == binding[key] for key in ("device_id", "boot_id"))
        and bool(build["firmware_build_id"] and build["schema_sha256"])
        and job["arguments"] == public_vector_request(payload_bytes).model_dump()
        and assessed["complete"]
        and (terminal["node_role"], terminal["device_id"], terminal["boot_id"])
        == (binding["role"], binding["device_id"], binding["boot_id"])
        and terminal["data"]["operation_id"] == job["operation_id"]
        and terminal["data"] == job["node_result"]
        and timer["iterations_requested"] == 1
        and timer["payload_bytes"] == payload_bytes
    )
    receipt = {
        "procedure_run_id": run_id,
        "binding": binding,
        "implementation_build": build,
        "diagnostic_run_id": job["id"],
        "operation_id": job["operation_id"],
        "diagnostic_wire_sha256": job.get("wire_sha256"),
        "operation_events_sha256": _sha_json(records),
        "vector": {
            "suite_sha256": crypto_benchmark_v2.vector_digest(),
            "payload_bytes": payload_bytes,
        },
        "implementation": timer.get("implementation"),
        "timer": timer.get("timer"),
        "timestamp_resolution_us": timer.get("timestamp_resolution_us"),
        "checked_counts": assessed.get("counts"),
        "timed_us": assessed["timed"] if complete else {},
        "verified": bool(complete),
        "reasons": []
        if complete
        else assessed["reasons"] or ["Incomplete owned diagnostic evidence"],
    }

    require_public_metadata(receipt)
    return receipt


def sec_case_vector_receipts(run, case):
    return [
        receipt
        for receipt in run.get("public_vector_checks", [])
        if receipt["vector"]["payload_bytes"] == case.get("public_vector_bytes")
    ]


def security_idle_state(binding, status):
    return {
        "binding": binding,
        **{
            key: status[key]
            for key in (
                "node_role",
                "state",
                "run_id",
                "operation_id",
                "security_ready",
                "uptime_us",
                "config_revision",
                "radio",
                "link",
                "telemetry_drops",
            )
        },
    }


def unkeyed_idle(row, binding):
    return (
        row["binding"] == binding
        and row["node_role"] == binding["role"]
        and row["state"] == "idle"
        and row["run_id"] is None
        and row["operation_id"] is None
        and row["security_ready"] is False
    )


def peer_profile_preflight_evidence(bindings, control, result, before, after, child_ids):
    retained = {
        "requested_profiles": {
            control.direction[0]: control.security,
            control.direction[-1]: "none",
        },
        "blockers": result["blockers"],
        "idle_before": before,
        "idle_after": after,
        "child_ids_before_and_after": child_ids,
        "verification": "owned status readbacks around host preflight",
    }
    retained["verified"] = (
        not result["ready"]
        and result["blockers"] == ["Peer security profile mismatch"]
        and child_ids["before"] == child_ids["after"]
        and all(
            unkeyed_idle(before[role], bindings[role])
            and unkeyed_idle(after[role], bindings[role])
            and before[role]["uptime_us"] <= after[role]["uptime_us"]
            and all(
                before[role][key] == after[role][key]
                for key in ("radio", "link", "config_revision", "telemetry_drops")
            )
            for role in ("A", "B")
        )
    )
    return retained


def _bound_security_child(record, request, bindings):
    return (
        record["physical_bindings"] == bindings
        and record["plan"] == request.plan().model_dump()
        and (record["sender"], record["receiver"]) == tuple(request.direction.split("_TO_"))
        and record["status"] == "completed"
        and not record.get("evidence_error")
        and (record.get("cleanup") or {}).get("confirmed") is True
        and record["security"]["profile"] == request.security
        and record["security"]["provisioned"] == {"A": True, "B": True}
        and record["security"]["keys_retired_on_host"] is True
        and bool(record["security"]["key_set_id"])
        and all(
            all(
                record["identities"][role][key] == bindings[role][key]
                for key in ("device_id", "boot_id")
            )
            and record["applied_settings"][role]["radio"]
            == {
                **request.radio.model_dump(),
                "ldro_enabled": ldro_enabled(request.radio),
            }
            and record["applied_settings"][role]["link"] == request.link.model_dump()
            for role in ("A", "B")
        )
    )


def security_control_evidence(before, after, trial, request, bindings, read_content):
    intact = [
        _bound_security_child(child, request, bindings)
        and intact_packet_evidence(child, request, read_content)["outcome"] == "pass"
        and child["security"]["assessment"]["classification"] == "verified_delivery"
        for child in (before, after)
    ]
    children = (before, trial, after) if trial else (before, after)
    sessions = [child["session_id"] for child in children]
    key_scopes = [child["security"]["key_set_id"] for child in children]
    if trial:
        key_scopes.append(trial["security"].get("receiver_alternate_key_set_id"))
    fresh = (
        all(sessions)
        and len(set(sessions)) == len(sessions)
        and all(key_scopes)
        and len(set(key_scopes)) == len(key_scopes)
    )
    return {
        "verified": all(intact) and bool(fresh),
        "before_run_id": before["id"],
        "after_run_id": after["id"],
        "verified_readbacks": {"before": intact[0], "after": intact[1]},
        "fresh_distinct_sessions_and_key_sets": bool(fresh),
        "payload_sha256": sha256(
            known_data(request.source_seed, 1, request.message_bytes)
        ).hexdigest(),
    }


def matched_auth_rejection(record, request, bindings):
    """Check the existing defensive wrong-key record and its zero-delivery outcome."""
    sender, receiver = record["sender"], record["receiver"]
    summary = record["summaries"].get(receiver) or {}
    security = record["security"]
    if (
        not _bound_security_child(record, request, bindings)
        or record["verification"] is not None
        or not security.get("controlled_receiver_key_mismatch")
        or not security.get("receiver_alternate_key_set_id")
        or security["key_set_id"] == security["receiver_alternate_key_set_id"]
        or summary.get("delivered_messages") != 0
        or summary.get("accepted_fragments") != 0
        or summary.get("useful_delivered_bytes") != 0
        or summary.get("telemetry_drops") != 0
    ):
        return False

    def observed(role, name):
        return [row for row in record["events"] if row["role"] == role and row["name"] == name]

    attempts = observed(sender, "tx.attempt")
    arrivals = observed(receiver, "rx.frame")
    rejections = observed(receiver, "rx.rejected")
    if (
        len(attempts) != 1
        or len(arrivals) != 1
        or len(rejections) != 1
        or observed(receiver, "rx.accepted")
        or any(row["data"]["status"] == "delivered" for row in observed(receiver, "message.result"))
    ):
        return False
    for row in (*attempts, *arrivals, *rejections):
        binding = bindings[row["role"]]
        if (
            row["node_role"] != binding["role"]
            or row["device_id"] != binding["device_id"]
            or row["boot_id"] != binding["boot_id"]
            or row["run_id"] != record["id"]
        ):
            return False
    tx, received, rejected = (row["data"] for row in (*attempts, *arrivals, *rejections))
    return (
        tx["status"] == "completed"
        and tx["frame_type"] == received["frame_type"] == "data"
        and tx["session_id"] == record["session_id"]
        and tx["message_id"] == 1
        and tx["fragment_index"] == 0
        and tx["attempt_index"] == 1
        and tx["frame_bytes"] == received["frame_bytes"] == request.message_bytes + 56
        and received["crc_ok"] is True
        and received["source_role"] == sender
        and bool(tx.get("wire_sha256"))
        and tx["wire_sha256"] == received["wire_sha256"]
        and rejected["stage"] == "authentication"
        and rejected["reason"] == "authentication_failed"
        and received["rx_done_us"] == rejected["rx_done_us"]
        and all(
            tx[key] == received[key] == rejected[key]
            for key in ("session_id", "frame_seq", "message_id", "fragment_index")
        )
    )


def protection_observation(record):
    spec = record["plan"]["spec"]
    frames = sorted(
        (
            row["data"]
            for row in record["events"]
            if row["role"] == record["sender"]
            and row["name"] == "tx.attempt"
            and row["data"]["frame_type"] == "data"
            and row["data"]["status"] == "completed"
        ),
        key=lambda row: row["fragment_index"],
    )
    return {
        "security": spec["security"],
        "source_seed": spec["source_seed"],
        "physical_bindings": record["physical_bindings"],
        "frame_bytes": [row["frame_bytes"] for row in frames],
        "frames": [
            {key: row[key] for key in ("fragment_index", "frame_seq", "frame_bytes")}
            for row in frames
        ],
    }


def matched_protection_observations(unprotected, protected, payload_bytes):
    if not unprotected or not protected:
        return False
    source, target = unprotected["protection_observation"], protected["protection_observation"]
    plain_sizes, secure_sizes = source["frame_bytes"], target["frame_bytes"]
    verified_hash = (unprotected.get("verification") or {}).get("sha256")
    settings = []
    for case in (unprotected, protected):
        verification, accounting = case.get("verification") or {}, case.get("accounting") or {}
        if (
            case["status"] != "completed"
            or not case["cleanup_confirmed"]
            or verification.get("bytes_equal") is not True
            or verification["sha256"] != verified_hash
            or verification["length_bytes"] != payload_bytes
            or accounting.get("evidence_complete") is not True
            or accounting["data_attempts"] != accounting["data_originals"]
            or accounting["verified_delivered_bytes"] != payload_bytes
            or set(case["applied_settings"]) != {"A", "B"}
        ):
            return False
        settings.append(
            [(v["radio"], v["link"]) for _, v in sorted(case["applied_settings"].items())]
        )
    return (
        unprotected["session_id"] != protected["session_id"]
        and [source["security"], target["security"]] == ["none", "aes128_gcm"]
        and source["physical_bindings"] == target["physical_bindings"]
        and source["source_seed"] == target["source_seed"]
        and settings[0] == settings[1]
        and len(plain_sizes) == unprotected["accounting"]["data_originals"]
        and len(secure_sizes) == protected["accounting"]["data_originals"]
        and secure_sizes == [length + 16 for length in plain_sizes]
    )


def metric_totals(matched, mode_index, *, timed):
    data = [pair[mode_index] for pair in matched]
    wire = sum(sum(row["protection_observation"]["frame_bytes"]) for row in data)
    delivered = sum(row["accounting"]["verified_delivered_bytes"] for row in data)
    total_frames = sum(row["accounting"]["data_originals"] for row in data)
    accepted_frames = sum(row["accounting"]["accepted_fragments"] for row in data)
    duration = (
        sum(row["accounting"]["sender_transfer_window"]["duration_us"] for row in data)
        if timed
        else None
    )
    return {
        "wire_bytes": wire,
        "framing_bytes": wire - delivered,
        "delivered_bytes": delivered,
        "verified_delivered_messages": len(data),
        "unique_original_delivery_ratio": accepted_frames / total_frames,
        "sender_transfer_duration_us": duration,
        "goodput_bps": delivered * 8_000_000 / duration if duration else None,
    }


def numbered_protection_archive(case, archive):
    measurements = case.get("measurements") or {}
    members = {
        member["ordinal"]: member
        for member in measurements.get("members", ())
        if not member["exclusions"]
    }
    return {
        ordinal: row
        for ordinal, row in archive.items()
        if ordinal in members
        and row.get("protection_cohort_member") is True
        and row.get("exclusions") == []
        and row.get("child_run_id") == members[ordinal]["child_run_id"]
        and row.get("session_id") == measurements.get("session_id")
        and row.get("wire_run_id") == measurements.get("wire_run_id")
        and row.get("key_set_id") == measurements.get("key_set_id")
        and row["protection_observation"]["source_seed"] == measurements.get("source_seed")
    }


def compare_protection(cases, observations):
    groups = {}
    for case in cases:
        if case["driver"] == "content_series":
            key = (case["group"], case["direction"], case["message_bytes"], case["repetition"])
            groups.setdefault(key, {})[case["security"]] = case
    rows = []
    for (group, direction, size, repetition), modes in groups.items():
        expected = next(iter(modes.values()))["message_count"]
        archives = [
            observations(modes[security]["id"]) if security in modes else {}
            for security in ("none", "aes128_gcm")
        ]
        numbered = any(mode.get("numbered_protection") for mode in modes.values())
        clean = True
        if numbered:
            archives = [
                numbered_protection_archive(case, archive)
                if case.get("numbered_protection")
                else {}
                for case, archive in zip(
                    (modes.get(mode, {}) for mode in ("none", "aes128_gcm")), archives, strict=True
                )
            ]
            clean = len(modes) == 2 and all(
                case["message_count"] == expected and case.get("cleanup_verified") is True
                for case in modes.values()
            )
        skipped = Counter()
        matched = []
        for ordinal in range(1, expected + 1):
            plain, secure = (archive.get(ordinal) for archive in archives)
            if matched_protection_observations(plain, secure, size):
                matched.append((plain, secure))
            else:
                skipped[
                    "missing_observation" if not plain or not secure else "mismatched_pair"
                ] += 1
        timed = sum(
            all(
                type(row["accounting"]["sender_transfer_window"]["duration_us"]) is int
                and row["accounting"]["sender_transfer_window"]["duration_us"] > 0
                for row in pair
            )
            for pair in matched
        )
        row = {
            "group": group,
            "direction": direction,
            "message_bytes": size,
            "repetition": repetition,
            "expected_pairs": expected,
            "matched_pairs": len(matched),
            "timed_pairs": timed,
            "unmatched": dict(skipped),
            "status": "complete" if clean and timed == len(matched) == expected else "inconclusive",
        }
        if numbered:
            row.update(
                cleanup_verified=clean,
                tag_bytes_per_protected_frame=16,
                timing_scope="sum of matched sender-local DATA transfer windows",
            )
        if len(matched) == expected:
            plain, secure = (metric_totals(matched, n, timed=timed == expected) for n in (0, 1))
            row.update(
                unprotected=plain,
                protected=secure,
                overhead_bytes=secure["wire_bytes"] - plain["wire_bytes"],
            )
        rows.append(row)
    return rows


SEC_CASE_EXPORT_BYTES = 64 * 1024 * 1024


def _sec_attachment(name, payload):
    require_public_metadata(payload)
    return name, json.dumps(payload, indent=2, sort_keys=True).encode()


def _sec_child_archive_binding(run, case, child, ledger, ordinal, purpose, session):
    child_id = case["run_ids"][ordinal - 1]
    binding = run["physical_bindings"]
    record_plan = child["plan"]
    spec = record_plan["spec"]
    numbered = case.get("numbered_protection") is True
    seed = (run["request"]["seed"] + (case["repetition"] - 1) * (1 if numbered else 100)) % 2**32
    if (
        ledger["child_run_id"] != child_id
        or child["id"] != child_id
        or ledger["ordinal"] != ordinal
        or ledger["purpose"] != purpose
        or any(ledger[key] != child[key] for key in ("status", "session_id", "wire_sha256"))
        or child["physical_bindings"] != binding
        or f"{child['sender']}_TO_{child['receiver']}" != case["direction"]
        or any(
            child["identities"][role][key] != binding[role][key]
            for role in ("A", "B")
            for key in ("device_id", "boot_id")
        )
        or record_plan["radio"] != case["requested_settings"]
        or record_plan["link"] != case["requested_link"]
        or spec["source"] != "known_data"
        or spec["message_count"] != 1
        or spec["direction"] != case["direction"]
        or spec["max_duration_ms"] != case["requested_child_max_duration_ms"]
        or spec["message_bytes"] != case["message_bytes"]
        or spec["source_seed"] != seed
        or spec["security"] != case["security"]
        or child["security"]["profile"] != case["security"]
    ):
        raise ValueError("SEC-01 child is not bound to the exact selected case")
    if numbered:
        if (
            child.get("message_id") != ordinal
            or ledger.get("message_id") != ordinal
            or child.get("numbered_count") != case["message_count"]
            or any(child.get(key) != session.get(key) for key in ("session_id", "wire_run_id"))
            or child["security"]["key_set_id"] != session["key_set_id"]
        ):
            raise ValueError("SEC-01 numbered child is outside the retained case session")
    elif child.get("message_id") is not None or bool(
        child["security"].get("controlled_receiver_key_mismatch")
    ) != (purpose == "controlled_wrong_receiver_key"):
        raise ValueError("SEC-01 child differs from the expected intact or rejection control")
    child_wire = child["saved_files"]["wire"]
    if (
        not child.get("wire_sha256")
        or child_wire["sha256"] != child["wire_sha256"]
        or child_wire["length_bytes"] != child["wire_bytes"]
        or child_wire.get("fingerprint_scope") == "retained_after_host_restart"
    ):
        raise ValueError("SEC-01 original wire fingerprint is unavailable")


def case_exports(run, case, host):
    """Verify the selected procedure's public-vector and radio archives independently."""
    if (
        run["catalog_id"] != "SEC-01"
        or run.get("mode") != "hardware"
        or case["id"] not in {entry["id"] for entry in run["cases"]}
    ):
        raise ValueError("Select one authored SEC-01 case")
    children = case["run_ids"]
    numbered = case.get("numbered_protection") is True
    if numbered and case["group"] in ("C1", "C2") and 1 <= case["message_count"] <= 100:
        purposes = ("known_data",) * case["message_count"]
    elif case["group"] == "C3" and case["variant"] == "wrong_key":
        purposes = ("intact_before", "controlled_wrong_receiver_key", "intact_after")
    elif case["group"] == "C3" and case["variant"] == "peer_profile_mismatch":
        purposes = ("intact_before", "intact_after")
    else:
        purposes = ()
    if (
        len(children) > len(purposes)
        or any(not isinstance(child, str) or str(UUID(child)) != child for child in children)
        or len(set(children)) != len(children)
    ):
        raise ValueError("Invalid SEC-01 case radio links")

    rows = host.procedures.evidence(run["id"], case_id=case["id"], limit=256)
    if len(rows) == 256:
        raise ValueError("SEC-01 selected case evidence exceeds its bounded ledger")
    documents = []
    for row in rows:
        if row["run_id"] != run["id"] or row["case_id"] != case["id"]:
            raise ValueError("SEC-01 procedure or case binding differs")
        documents.append(row["document"])
    indexes = {
        row["child_run_id"]: row for row in documents if "child_run_id" in row and "purpose" in row
    }
    sessions = [row for row in documents if "protection_session_cleanup" in row]
    if len(sessions) > 1:
        raise ValueError("SEC-01 retained session receipts are duplicated")
    session = sessions[0] if sessions else {}
    if len(indexes) != sum("child_run_id" in row and "purpose" in row for row in documents) or set(
        indexes
    ) - set(children):
        raise ValueError("SEC-01 child links are duplicated or outside the selected case")

    budget = SEC_CASE_EXPORT_BYTES
    attachments, child_index, public_index = [], [], []
    for ordinal, (identifier, purpose) in enumerate(zip(children, purposes, strict=False), 1):
        entry = {"ordinal": ordinal, "radio_run_id": identifier, "purpose": purpose}
        child_index.append(entry)
        try:
            if identifier not in indexes:
                raise ValueError("Finalized SEC-01 radio ledger link is unavailable")
            child = host.radio.get(identifier)
            _sec_child_archive_binding(
                run, case, child, indexes[identifier], ordinal, purpose, session
            )
            archive = host.radio.export(identifier)
            if len(archive) > budget:
                raise ValueError("SEC-01 selected-case archive exceeds 64 MiB")
        except (OSError, KeyError, TypeError, ValueError) as exc:
            entry["unavailable_reason"] = str(exc)
            continue
        budget -= len(archive)
        name = f"radio/{identifier}.zip"
        entry.update(name=name, sha256=sha256(archive).hexdigest())
        attachments.append((name, archive))

    receipts = sec_case_vector_receipts(run, case)
    if len(receipts) > 2 or len({row["binding"]["role"] for row in receipts}) != len(receipts):
        raise ValueError("SEC-01 public-vector links are duplicated")
    for receipt in receipts:
        role, identifier = receipt["binding"]["role"], receipt["diagnostic_run_id"]
        item = {"role": role, "diagnostic_run_id": identifier}
        public_index.append(item)
        try:
            if role not in ("A", "B") or str(UUID(identifier)) != identifier:
                raise ValueError("Invalid public-vector case identity")
            diagnostic = host.diagnostics.evidence(identifier, include_records=True)
            current = public_vector_receipt(
                run["id"], run["physical_bindings"][role], case["public_vector_bytes"], diagnostic
            )
            related = [
                row["public_vector_checks"] for row in documents if "public_vector_checks" in row
            ]
            stopped_before_case = (
                not related
                and run["status"] in ("cancelled", "interrupted", "failed")
                and case["status"] == "skipped"
            )
            if current != receipt or (
                not stopped_before_case and (not current["verified"] or related != [receipts])
            ):
                raise ValueError("SEC-01 saved public-vector receipt differs")
            name, raw = _sec_attachment(
                f"public-vectors/{role}.json", {"receipt": current, "diagnostic": diagnostic}
            )
            if len(raw) > budget:
                raise ValueError("SEC-01 selected-case archive exceeds 64 MiB")
        except (OSError, KeyError, TypeError, ValueError) as exc:
            item["unavailable_reason"] = str(exc)
            continue
        budget -= len(raw)
        item.update(name=name, sha256=sha256(raw).hexdigest())
        if not current["verified"]:
            item["verified"] = False
        attachments.append((name, raw))
    return (
        _sec_attachment(
            "protection-index.json",
            {
                "procedure_run_id": run["id"],
                "case_id": case["id"],
                "planned_radio_children": len(purposes),
                "children": child_index,
                "public_vectors": public_index,
            },
        ),
        *attachments,
    )
