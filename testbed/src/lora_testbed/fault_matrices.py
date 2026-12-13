"""Plan repeatable cases around the existing matched-control lab trial service."""

import json
from hashlib import sha256
from itertools import islice, product
from uuid import UUID, uuid4

from . import fault_accounting, lab_producers_v2
from .experiments_v2 import (
    KnownDataPlan,
    KnownDataSpec,
    Link,
    Radio,
    known_data,
    ldro_enabled,
    preview,
)
from .fault_protocol_v2 import Injection
from .radio_runs import (
    REPLAY_WINDOW_ORIGINALS,
    AckStimulusRunRequest,
    LabRadioRunRequest,
    RadioRunRequest,
    numbered_replay_airtime_budget_us,
)
from .run_protocol_v2 import ARM_WINDOW_US

GROUPS = {
    "SEC-02": {"C1": "ciphertext_bit", "C2": "tag_bit"},
    "SEC-03": {"C1": "immediate_replay", "C2": "old_window_replay"},
    "PKT-02": {"C1": "intact", "C2": "dropped", "C3": "exact_duplicate", "C4": "reversed_block"},
    "PKT-03": {"C1": "intact", "C2": "dropped", "C3": "suppressed_ack", "C4": "dropped_all"},
}
PACKET_FRAGMENT_SIZES = (16, 64, 160, 199)
ACK_STIMULI = ("ack_bad_tag", "ack_wrong_reference")
RETRY_FAULT_REQUESTS = (LabRadioRunRequest, AckStimulusRunRequest)
ACTIONS = {
    "ciphertext_bit": ("tx_after_protect", "xor_byte"),
    "tag_bit": ("tx_after_protect", "xor_byte"),
    "immediate_replay": ("tx_retained", "replay"),
    "dropped": ("rx_before_reassembly", "drop"),
    "dropped_all": ("rx_before_reassembly", "drop"),
    "suppressed_ack": ("tx_before_radio", "drop_ack"),
    "exact_duplicate": ("tx_schedule", "duplicate"),
    "reversed_block": ("tx_schedule", "reverse_block"),
}


def cases(request, groups):
    if request.catalog_id == "PKT-03":
        yield from retry_cases(request, groups)
        return
    packet = request.catalog_id == "PKT-02"
    fragment_sizes = PACKET_FRAGMENT_SIZES if packet else (160,)
    for group, fragment_bytes, direction, repetition in product(
        groups, fragment_sizes, request.directions, range(1, request.repetitions + 1)
    ):
        variant = GROUPS[request.catalog_id][group]
        count = min(10, request.messages_per_case) if packet else 1
        old_window = variant == "old_window_replay"
        profile = (
            packet_member_profile(direction, fragment_bytes) if packet
            else numbered_replay_profile(direction) if old_window
            else {}
        )
        yield {
            "group": group,
            "variant": f"{variant}_{fragment_bytes}" if packet else variant,
            "repetition": repetition,
            "driver": "numbered_replay" if old_window else "fault_series",
            "role": direction,
            "direction": direction,
            "message_bytes": 1200 if packet else 64,
            "message_count": REPLAY_WINDOW_ORIGINALS if old_window else count,
            "fragment_payload_bytes": fragment_bytes,
            "security": "aes128_gcm",
            "action": variant,
            "target_ordinal": min(3, count) if packet else 1,
            **profile,
            "session_scope": (
                "one retained session spanning at least 129 subsequent originals and fresh recovery"
                if old_window
                else "one protected session for all numbered messages"
                if packet
                else "one finite session per message with separate intact controls"
            ),
        }


def numbered_replay_profile(direction):
    radio, link = Radio(tx_power_dbm=2), Link(fragment_payload_bytes=160)
    model = preview(KnownDataPlan(
        radio=radio,
        link=link,
        spec=KnownDataSpec(
            direction=direction, message_count=1, message_bytes=64, security="aes128_gcm"
        ),
    ))
    extra_us = numbered_replay_airtime_budget_us(radio)
    ordinary_ms = model["timing"]["required_max_duration_ms"]
    member_ms = max(5000, ordinary_ms + (extra_us + 999) // 1000)
    return {
        "requested_settings": radio.model_dump(),
        "requested_link": link.model_dump(),
        "requested_child_max_duration_ms": member_ms,
        "replay_window": {
            "original_messages": REPLAY_WINDOW_ORIGINALS,
            "minimum_later_originals": 129,
            "barrier_member": REPLAY_WINDOW_ORIGINALS - 1,
            "additional_fault_budget_us": extra_us,
            "host_case_timeout_ms": REPLAY_WINDOW_ORIGINALS
            * (member_ms + ARM_WINDOW_US // 1000 + 15_000),
        },
    }


def packet_member_profile(direction, fragment_bytes):
    radio = Radio()
    link = Link(fragment_payload_bytes=fragment_bytes, ack_mode="none", max_retries=0)
    model = preview(
        KnownDataPlan(
            radio=radio,
            link=link,
            spec=KnownDataSpec(
                direction=direction, message_count=1, message_bytes=1200, security="aes128_gcm"
            ),
        )
    )
    return {
        "requested_settings": radio.model_dump(),
        "requested_link": link.model_dump(),
        "requested_child_max_duration_ms": model["timing"]["recommended_max_duration_ms"],
    }


def intact_packet_evidence(run, request, read_content):
    """Recheck both archived artifacts and every uniquely inserted fragment."""
    expected = known_data(request.source_seed, run.get("message_id", 1), request.message_bytes)
    digest = sha256(expected).hexdigest()
    capacity = request.link.fragment_payload_bytes
    count = (len(expected) + capacity - 1) // capacity
    expected_lengths = [min(capacity, len(expected) - index * capacity) for index in range(count)]
    verified = run.get("verification") or {}
    totals = run.get("accounting") or {}
    received = [
        row["data"]
        for row in run["events"]
        if row["role"] == run["receiver"] and row["name"] == "rx.accepted"
    ]
    try:
        matches = {
            kind: read_content(run["id"], kind).read_bytes() == expected
            for kind in ("source", "recovered")
        }
    except (OSError, ValueError):
        matches = {}
    complete = (
        run["status"] == "completed"
        and not run.get("evidence_error")
        and bool((run.get("cleanup") or {}).get("confirmed"))
        and verified.get("bytes_equal") is True
        and verified.get("sha256") == digest
        and totals.get("evidence_complete") is True
        and totals.get("data_originals") == totals.get("data_attempts") == count
        and totals.get("accepted_fragments") == count
        and totals.get("delivered_messages") == 1
        and len(received) == count
        and {row["fragment_index"]: row["payload_bytes"] for row in received}
        == dict(enumerate(expected_lengths))
        and all(row["session_id"] == run["session_id"] for row in received)
        and matches == {"source": True, "recovered": True}
    )
    return {
        "outcome": "pass" if complete else "inconclusive",
        "run_id": run["id"],
        "session_id": run["session_id"],
        "source_seed": request.source_seed,
        "expected_sha256": digest,
        "expected_fragment_lengths": expected_lengths,
        "observed_fragments": [
            {"index": row["fragment_index"], "length_bytes": row["payload_bytes"]}
            for row in received
        ],
        "archive_matches": matches,
    }


def retry_cases(request, groups):
    count = min(10, request.messages_per_case)
    all_policies = (("none", 0), ("stop_wait", 0), ("stop_wait", 1), ("stop_wait", 2))
    variants = [(group, GROUPS["PKT-03"][group]) for group in groups]
    if "C3" in groups:
        variants.extend(("C3", effect) for effect in ACK_STIMULI)
    for (group, variant), direction, repetition in product(
        variants, request.directions, range(1, request.repetitions + 1)
    ):
        policies = all_policies[2:] if group == "C3" else all_policies
        for policy, retries in policies:
            yield {
                "group": group,
                "variant": f"{variant}_{policy}_{retries}",
                "driver": "fault_series",
                "role": direction,
                "direction": direction,
                "repetition": repetition,
                "message_bytes": 321,
                "message_count": count,
                "fragment_payload_bytes": 160,
                "security": "aes128_gcm",
                "action": variant,
                "target_ordinal": min(3, count),
                "ack_mode": policy,
                "max_retries": retries,
                "session_scope": "one finite session per message with separate intact controls",
                **retry_profile(direction, policy, retries, count, variant),
                **(
                    {"ack_suppression_scope": _ack_suppression_scope("planned", effect=variant)}
                    if group == "C3"
                    else {}
                ),
            }


def _ack_suppression_scope(outcome, *, effect):
    if effect in ACK_STIMULI:
        return {
            "valid_ack_suppression": "not_selected",
            "invalid_or_wrong_reference_ack": outcome,
            "effect": effect,
        }
    return {"valid_ack_suppression": outcome, "invalid_or_wrong_reference_ack": "unverified"}


def retry_profile(direction, policy, retries, count, variant):
    radio = Radio()
    link = Link(fragment_payload_bytes=160, ack_mode=policy, max_retries=retries)
    modeled = preview(
        KnownDataPlan(
            radio=radio,
            link=link,
            spec=KnownDataSpec(
                direction=direction, message_count=1, message_bytes=321, security="aes128_gcm"
            ),
        )
    )
    timing = modeled["timing"]
    member_ms = timing["recommended_max_duration_ms"]
    controlled = variant != "intact"
    controls = 2 if controlled else 0
    return {
        "requested_settings": radio.model_dump(),
        "requested_link": link.model_dump(),
        "target_role": direction[-1] if controlled else None,
        "target_fragment_index": 1 if controlled else None,
        "retry_budget": {
            "model_version": timing["model_version"],
            "ack_airtime_us": timing["ack_airtime_us"],
            "ack_turnaround_us": link.ack_turnaround_us,
            "ack_margin_us": link.ack_margin_us,
            "ack_timeout_us": timing["budget"]["ack_timeout_us"],
            "maximum_attempts_per_fragment": 1 + retries,
            "fragment_payload_lengths": [160, 160, 1],
            "modeled_member_worst_case_us": timing["worst_case_duration_us"],
            "member_max_duration_ms": member_ms,
            "receiver_arm_window_us": ARM_WINDOW_US,
            "matched_control_count": controls,
            "serialized_radio_window_bound_ms": (count + controls)
            * (member_ms + ARM_WINDOW_US // 1000),
        },
    }


def selected_request(spec, case, ordinal, *, numbered=False):
    capacity = case["fragment_payload_bytes"]
    size = case["message_bytes"]
    options = {
        "direction": case["direction"],
        "message_bytes": size,
        "security": case["security"],
        "source_seed": (spec.seed + 10 * (case["repetition"] - 1) + (0 if numbered else ordinal))
        % 2**32,
        "link": Link(
            fragment_payload_bytes=capacity,
            ack_mode=case.get("ack_mode", "none"),
            max_retries=case.get("max_retries", 0),
        ),
    }

    if (retry_budget := case.get("retry_budget")) is not None:
        options["radio"] = Radio.model_validate(case["requested_settings"])
        options["timeout_ms"] = retry_budget["member_max_duration_ms"]
    elif "requested_child_max_duration_ms" in case:
        options["radio"] = Radio.model_validate(case["requested_settings"])
        options["timeout_ms"] = case["requested_child_max_duration_ms"]
    else:
        plan = KnownDataPlan(
            radio=Radio(tx_power_dbm=2),
            link=options["link"],
            spec=KnownDataSpec(
                direction=case["direction"],
                message_bytes=size,
                security=case["security"],
            ),
        )
        options["timeout_ms"] = max(
            5000, preview(plan)["timing"]["required_max_duration_ms"] + 3000
        )
    variant = case["action"]
    if ordinal + 1 != case["target_ordinal"]:
        return RadioRunRequest(**options)
    if variant in ACK_STIMULI:
        return AckStimulusRunRequest(**options, effect=variant, injection_id=str(uuid4()))
    if variant not in ACTIONS:
        return RadioRunRequest(**options)
    stage, action = ACTIONS[variant]
    count = (size + capacity - 1) // capacity
    index = {
        "dropped": 1 if "ack_mode" in case else count // 2,
        "dropped_all": 1,
        "suppressed_ack": 1,
        "exact_duplicate": 1,
        "reversed_block": (count - 4) // 2,
    }.get(variant, 0)
    injection = Injection(
        injection_id=str(uuid4()),
        stage=stage,
        action=action,
        message_id=1,
        fragment_index=index,
        attempt_index=1,
        byte_offset={"ciphertext_bit": 40, "tag_bit": 40 + size}.get(variant),
        xor_mask=1 if action == "xor_byte" else None,
        block_size=4 if action == "reverse_block" else None,
    )
    # A rejected or deliberately incomplete transaction still uses a finite deadline.
    exhausting = case.get("ack_mode") == "stop_wait" and (
        variant == "dropped_all" or (variant == "dropped" and not case["max_retries"])
    )
    return LabRadioRunRequest(**options, injection=injection, exhaust_attempts=exhausting)


def _retry_member(run, request, read_content, expected_bindings):
    """Verify exact ordinary/drop evidence without creating an additional radio operation."""
    checks = []

    def check(code, condition, *, outcome="inconclusive"):
        checks.append({"code": code, "outcome": "pass" if condition else outcome})
        return condition

    cleanup = (run.get("cleanup") or {}) if run else {}
    clean = bool(
        cleanup.get("confirmed") is True
        and not cleanup.get("session_retained")
        and set(cleanup.get("details", {})) == {"A", "B"}
        and all(
            child["confirmed"] and "idle confirmed" in child["steps"]
            for child in cleanup["details"].values()
        )
    )
    expected = known_data(request.source_seed, 1, request.message_bytes)
    evidence = {
        "run_id": run["id"] if run else None,
        "session_id": run["session_id"] if run else None,
        "key_set_id": (run.get("security") or {}).get("key_set_id") if run else None,
        "expected_source_sha256": sha256(expected).hexdigest(),
        "source_seed": request.source_seed,
        "applied_settings": run.get("applied_settings") if run else None,
        "cleanup_verified": clean,
        "metrics": None,
        "checks": checks,
    }
    if not check(
        "owned_run_and_idle_cleanup",
        run
        and clean
        and run["status"] == "completed"
        and not run.get("evidence_error")
        and run["physical_bindings"] == expected_bindings
        and set(expected_bindings) == {"A", "B"}
        and len({b["device_id"] for b in expected_bindings.values()}) == 2
        and (run["sender"], run["receiver"]) == tuple(request.direction.split("_TO_"))
        and run["plan"] == request.plan().model_dump()
        and run["security"]["profile"] == "aes128_gcm"
        and run["security"]["provisioned"] == {"A": True, "B": True}
        and run["security"]["keys_retired_on_host"] is True
        and bool(evidence["key_set_id"])
        and all(
            all(run["identities"][role][key] == binding[key] for key in ("device_id", "boot_id"))
            and run["summaries"][role]["session_id"] == run["session_id"]
            and not run["summaries"][role]["telemetry_drops"]
            and not run["summaries"][role]["cleanup_errors"]
            for role, binding in expected_bindings.items()
        ),
    ):
        return evidence

    model = preview(request.plan())
    ack_timeout_us = model["timing"]["budget"]["ack_timeout_us"]
    prepared = [event for event in run["events"] if event["name"] == "run.prepared"]
    requested_radio = {**request.radio.model_dump(), "ldro_enabled": ldro_enabled(request.radio)}
    check(
        "applied_radio_link_and_modeled_ack_budget",
        len(prepared) == 2
        and {e["role"] for e in prepared} == {"A", "B"}
        and all(e["data"]["budget"]["ack_timeout_us"] == ack_timeout_us for e in prepared)
        and all(
            event.get("node_role") == event["role"]
            and event["run_id"] == run["id"]
            and all(
                event[key] == expected_bindings[event["role"]][key]
                for key in ("device_id", "boot_id")
            )
            for event in run["events"]
        )
        and all(
            run["applied_settings"][role]["radio"] == requested_radio
            and run["applied_settings"][role]["link"] == request.link.model_dump()
            for role in "AB"
        ),
    )
    injected = isinstance(request, LabRadioRunRequest)
    ack_stimulus = isinstance(request, AckStimulusRunRequest)
    producer_result = None
    lab = run.get("lab")
    target = request.injection.fragment_index if injected else None
    delivered = not injected or bool(request.link.max_retries and not request.exhaust_attempts)
    suppressed_ack = injected and request.injection.action == "drop_ack"
    confirmed_suppression = False
    if injected:
        if check(
            "exact_receiver_ack_suppression_request"
            if suppressed_ack
            else "exact_receiver_drop_request",
            lab
            and lab["role"] == run["receiver"]
            and request.injection.action in {"drop", "drop_ack"}
            and request.injection.stage
            == ("tx_before_radio" if suppressed_ack else "rx_before_reassembly")
            and request.injection.fragment_index == 1
            and lab["injection"] == request.injection.model_dump()
            and (lab.get("exhaustion_targets") or [lab["injection"]]) == request.injections(),
        ):
            result = fault_accounting.assess(run, expected)
            checks.extend(result["checks"])
            confirmed_suppression = suppressed_ack and result["outcome"] == "pass"
    elif ack_stimulus:
        producer = run.get("lab_producer") or {}
        if check("exact_ack_stimulus_request", _matches_ack_producer(run, request)):
            producer_result = fault_accounting.assess(run, expected)
            checks.extend(producer_result["checks"])
            confirmed_suppression = producer_result["outcome"] == "pass"
        evidence["ack_stimulus"] = producer
    else:
        check("intact_control_has_no_drop", not lab and not run.get("lab_producer"))

    try:
        source_ok = read_content(run["id"], "source").read_bytes() == expected
        recovered_ok = (
            read_content(run["id"], "recovered").read_bytes() == expected if delivered else None
        )
    except (OSError, ValueError):
        source_ok, recovered_ok = False, None
    evidence["archive_matches"] = {"source": source_ok, "recovered": recovered_ok}
    verification = run.get("verification")
    missing = run.get("missing_evidence") or {}
    evidence["missing_fragment_indexes"] = (
        missing["missing_indexes"] if missing.get("ranges_complete") else None
    )
    receiver_summary = run["summaries"][run["receiver"]]
    check(
        "unique_application_delivery",
        receiver_summary["delivered_messages"] <= int(delivered),
        outcome="fail",
    )
    check(
        "exact_artifact_or_explicit_failure",
        source_ok
        and (
            recovered_ok
            and verification
            and verification["bytes_equal"]
            and verification["sha256"] == evidence["expected_source_sha256"]
            and (run.get("accounting") or {}).get("evidence_complete")
            if delivered
            else verification is None
            and receiver_summary["failed_messages"] == 1
            and bool(missing.get("ranges_complete"))
        ),
    )
    target_attempts = len(request.injections()) if injected else 1
    if injected and delivered:
        target_attempts = 2
    metrics = (
        producer_result["metrics"] if producer_result else None
    ) if ack_stimulus else fault_accounting.retry_flow(
        run,
        payload_lengths=[160, 160, 1],
        target=target,
        target_attempts=target_attempts,
        delivered=delivered,
        ack_timeout_us=ack_timeout_us,
        suppressed_ack=suppressed_ack,
    )
    if check("original_retry_and_ack_reference_timeline", metrics is not None):
        evidence["metrics"] = metrics
        if confirmed_suppression:
            evidence["receiver_retry_classification"] = {
                "classification": "retry_duplicate",
                "basis": "correlated_v7_frame_insertion_summary_and_ack_observations",
            }
    return evidence


def _matches_ack_producer(run, request):
    record = run.get("lab_producer") or {}
    return (
        not run.get("lab")
        and record.get("effect") == request.effect
        and record.get("injection_id") == request.injection_id
        and record.get("schema_sha256") == lab_producers_v2.schema_digest()
    )


def _retry_outcome(checks):
    outcomes = {row["outcome"] for row in checks}
    return "fail" if "fail" in outcomes else "pass" if outcomes == {"pass"} else "inconclusive"


def retry_member_evidence(
    child, request, read_content, *, ordinal, expected_bindings, controls=None
):
    member = _retry_member(child, request, read_content, expected_bindings)
    fault = isinstance(request, RETRY_FAULT_REQUESTS)
    if fault:
        before, after = controls or (None, None)
        control = request.control()
        matched = {
            stage: _retry_member(record, control, read_content, expected_bindings)
            for stage, record in (("before", before), ("after", after))
        }
        records = (matched["before"], member, matched["after"])
        fresh = (
            len({record["session_id"] for record in records} - {None}) == 3
            and len({record["key_set_id"] for record in records} - {None}) == 3
        )
        verified = fresh and all(
            _retry_outcome(row["checks"]) == "pass" for row in matched.values()
        )
        member["controls"] = {
            **matched,
            "fresh_sessions_and_key_sets": fresh,
            "verified": verified,
        }
        member["checks"].append(
            {
                "code": "exact_fresh_intact_before_and_after",
                "outcome": "pass" if verified else "inconclusive",
            }
        )
        member["cleanup_verified"] &= all(row["cleanup_verified"] for row in matched.values())
    return {
        "ordinal": ordinal,
        "outcome": _retry_outcome(member["checks"]),
        "targeted_drop": fault,
        **(
            {"controlled_action": request.effect if isinstance(request, AckStimulusRunRequest)
             else request.injection.action}
            if fault
            else {}
        ),
        **member,
    }


def retry_case_evidence(case, members):
    """Aggregate proven workload members, retaining partial evidence and separate controls."""
    expected = case["message_count"]
    targeted = [row["ordinal"] for row in members if row["targeted_drop"]]
    visited = [row["ordinal"] for row in members]
    ordered = (
        visited == list(range(1, expected + 1))
        and targeted == ([] if case["group"] == "C1" else [case["target_ordinal"]])
        and len({row["session_id"] for row in members} - {None}) == expected
        and len({row["key_set_id"] for row in members} - {None}) == expected
    )
    c3 = case["group"] == "C3"
    if c3:
        action = case["action"] if case["action"] in ACK_STIMULI else "drop_ack"
        ordered &= any(
            row.get("controlled_action") == action
            and (row.get("receiver_retry_classification") or {}).get("classification")
            == "retry_duplicate"
            for row in members
        )
    outcomes = {row["outcome"] for row in members}
    clean = bool(members) and all(row["cleanup_verified"] for row in members)
    complete = ordered and clean and outcomes == {"pass"}
    measurement_names = (
        "data_originals",
        "data_attempts",
        "data_retries",
        "retry_wire_bytes",
        "ack_successes",
        "ack_timeouts",
        "delivered_messages",
        "receiver_duplicates",
    )
    totals = {
        key: sum(row["metrics"][key] for row in members) if complete else None
        for key in measurement_names
    }
    sender_windows = [
        row["metrics"]["sender_transfer_window"]["duration_us"] if row["metrics"] else None
        for row in members
    ]
    duration = (
        sum(sender_windows)
        if complete and all(value is not None for value in sender_windows)
        else None
    )
    verdict = "fail" if "fail" in outcomes else "pass" if complete else "inconclusive"
    return {
        "assessment": verdict,
        "cleanup_verified": clean,
        "measurements": {
            "retry_budget": case["retry_budget"],
            "message_outcomes": [row["outcome"] for row in members],
            "target_ordinal": case["target_ordinal"] if case["group"] != "C1" else None,
            "planned_messages": expected,
            "members": members,
            **(
                {
                    "ack_suppression_scope": _ack_suppression_scope(
                        "verified" if complete else "inconclusive", effect=case["action"]
                    )
                }
                if c3
                else {}
            ),
            "undispatched_ordinals": [
                ordinal for ordinal in range(1, expected + 1) if ordinal not in visited
            ],
            "totals": {
                **totals,
                "complete_message_ratio": totals["delivered_messages"] / expected
                if complete
                else None,
                "summed_sender_transfer_duration_us": duration,
                "useful_goodput_bps": (
                    8_000_000 * case["message_bytes"] * totals["delivered_messages"] / duration
                    if duration
                    else None
                ),
            },
        },
        "assertions": [{"code": "complete_matched_retry_series", "outcome": verdict}],
    }


RETRY_EXPORT_LIMIT = 64 * 1024 * 1024
RETRY_TRIAL_STAGES = ("before", "fault", "after")


def _saved_retry_control(run, case, ordinal):
    return RadioRunRequest(
        direction=case["direction"],
        message_bytes=case["message_bytes"],
        security=case["security"],
        source_seed=(run["request"]["seed"] + 10 * (case["repetition"] - 1) + ordinal - 1) % 2**32,
        radio=case["requested_settings"],
        link=case["requested_link"],
        timeout_ms=case["retry_budget"]["member_max_duration_ms"],
    )


def _retry_trial_children(run, case, identifier, document, lab_trials):
    if not identifier or not document:
        return {}, "No finalized receiver-side control trial receipt"
    try:
        trial = lab_trials.get(identifier)
        producer = case["action"] in ACK_STIMULI
        request = (
            AckStimulusRunRequest if producer else LabRadioRunRequest
        ).model_validate(trial["request"])
        children = trial["children"]
        hashes = document["child_wire_sha256"]
        control = _saved_retry_control(run, case, case["target_ordinal"])
        exhaust = control.link.ack_mode == "stop_wait" and (
            case["group"] == "C4" or control.link.max_retries == 0
        )
        stage, action = ACTIONS.get(case["action"], (None, None))
        exact = request.effect == case["action"] if producer else (
            request.exhaust_attempts is exhaust
            and request.injection.action == action
            and request.injection.stage == stage
            and request.injection.fragment_index == 1
        )
        if (
            trial["id"] == document["trial_id"] == identifier
            and trial["enclosing_procedure_id"] == run["id"]
            and trial["bindings"] == run["physical_bindings"]
            and trial["status"] == document["status"] != "running"
            and children == document["children"]
            and list(children) == list(RETRY_TRIAL_STAGES[: len(children)])
            and set(hashes) == set(children)
            and request.control() == control
            and exact
        ):
            return {
                stage: (child, hashes[stage], request) for stage, child in children.items()
            }, None
    except (KeyError, OSError, TypeError, ValueError):
        pass
    return {}, "Receiver-side trial identity, controls or ledger do not match this case"


def _retry_child_archive(run, identifier, wire_hash, request, stage, radio, link):
    from .procedure_radio_archives import _has_saved_wire, _require_child_bindings

    child = radio.get(identifier)
    _require_child_bindings("PKT-03", child)
    lab = child.get("lab") or {}
    expected_fault = stage == "fault"
    producer = isinstance(request, AckStimulusRunRequest)
    if (
        child["id"] != identifier
        or child["status"] not in ("completed", "failed", "interrupted", "cancelled")
        or child["provenance"] != "hardware"
        or child["physical_bindings"] != run["physical_bindings"]
        or child.get("wire_run_id", identifier) != identifier
        or not child.get("session_id")
        or not wire_hash
        or child.get("wire_sha256") != wire_hash
        or (link and any(link.get(key) != child.get(key) for key in ("status", "session_id")))
        or child["plan"] != request.plan().model_dump()
        or (child["sender"], child["receiver"]) != tuple(request.direction.split("_TO_"))
        or child["security"]["profile"] != request.security
        or bool(lab) != (expected_fault and not producer)
        or bool(child.get("lab_producer")) != (expected_fault and producer)
        or (expected_fault and producer and not _matches_ack_producer(child, request))
        or (
            expected_fault and not producer
            and (
                lab["role"] != child["receiver"]
                or lab["injection"] != request.injection.model_dump()
                or (lab.get("exhaustion_targets") or [lab["injection"]]) != request.injections()
            )
        )
    ):
        raise ValueError("Child identity, role, wire hash or workload does not match its receipt")
    if not _has_saved_wire("PKT-03", child):
        raise ValueError("The original wire archive is unavailable")
    length = request.message_bytes
    digest = sha256(known_data(request.source_seed, 1, length)).hexdigest()
    expected_file = {"length_bytes": length, "sha256": digest}
    files = child["saved_files"]
    received = (
        not expected_fault
        or producer
        or bool(request.link.max_retries and not request.exhaust_attempts)
    )
    required = {"source", "recovered"} if received else {"source"}
    if (
        child["status"] == "completed"
        and (not required.issubset(files) or (not received and "recovered" in files))
        or any(files[kind] != expected_file for kind in ("source", "recovered") if kind in files)
    ):
        raise ValueError("The retained source or recovered digest differs from the known bytes")
    return child["status"], radio.export(identifier)


def retry_case_exports(run, case, entries, radio, lab_trials):
    """Export attributable children of one ordinary PKT-03 case, including partial runs."""
    entries = list(islice(entries, 65))
    count, group = case["message_count"], case["group"]
    if (
        run["catalog_id"] != "PKT-03"
        or run.get("mode") != "hardware"
        or run["status"] not in {"completed", "failed", "interrupted", "cancelled"}
        or case not in run["cases"]
        or group not in GROUPS["PKT-03"]
        or "retry_budget" not in case
        or (
            case["action"] != GROUPS["PKT-03"][group]
            and not (group == "C3" and case["action"] in ACK_STIMULI)
        )
        or not 1 <= count <= 10
        or case["target_ordinal"] != min(3, count)
        or len(entries) > 64
    ):
        raise ValueError(
            "Select one finalized ordinary PKT-03 case with its complete bounded ledger"
        )
    target = case["target_ordinal"] if group != "C1" else None
    ordinary_ordinals = [ordinal for ordinal in range(1, count + 1) if ordinal != target]
    children, trials = case["run_ids"], case.get("trial_ids", [])
    all_ids = children + trials
    if (
        len(children) > len(ordinary_ordinals)
        or len(trials) > int(target is not None)
        or len(set(all_ids)) != len(all_ids)
        or any(
            not isinstance(identifier, str) or str(UUID(identifier)) != identifier
            for identifier in all_ids
        )
    ):
        raise ValueError("Invalid PKT-03 child or trial identities")
    indexes = {}
    for row in entries:
        if row["case_id"] != case["id"] or row["run_id"] != run["id"]:
            raise ValueError("PKT-03 radio receipt is outside this procedure or case")
        contents = row["document"]
        identifier = contents.get("child_run_id") or contents.get("trial_id")
        if identifier:
            if identifier not in all_ids or identifier in indexes:
                raise ValueError("PKT-03 radio receipt has a duplicate or unrelated link")
            indexes[identifier] = contents
    inventory, attachments, seen = [], [], set()
    remaining = RETRY_EXPORT_LIMIT - 16 * 1024  # Reserve bounded index space.

    def attach(ordinal, stage, identifier, wire, request, unavailable_reason=None, *, link=None):
        nonlocal remaining
        item = {"ordinal": ordinal, "stage": stage, "radio_run_id": identifier}
        inventory.append(item)
        if not identifier or not wire:
            item["unavailable_reason"] = unavailable_reason or "No finalized child wire receipt"
            return
        if (
            not isinstance(identifier, str)
            or str(UUID(identifier)) != identifier
            or identifier in seen
        ):
            raise ValueError("PKT-03 receipt contains an invalid or duplicate radio identity")
        seen.add(identifier)
        try:
            status, raw = _retry_child_archive(run, identifier, wire, request, stage, radio, link)
        except (KeyError, OSError, TypeError, ValueError):
            item["unavailable_reason"] = (
                "Original child archive is unavailable or does not match its receipt"
            )
            return
        if len(raw) > remaining:
            item["unavailable_reason"] = "Selected case archive exceeds its 64 MiB bound"
            return
        remaining -= len(raw)
        name = f"radio/{identifier}.zip"
        item.update(name=name, sha256=sha256(raw).hexdigest(), status=status)
        attachments.append((name, raw))

    ordinary = dict(zip(ordinary_ordinals, children, strict=False))
    child_positions = {identifier: ordinal for ordinal, identifier in enumerate(children, 1)}
    for ordinal in range(1, count + 1):
        if ordinal == target:
            trial_id = trials[0] if trials else None
            nested, reason = _retry_trial_children(
                run, case, trial_id, indexes.get(trial_id), lab_trials
            )
            for stage in RETRY_TRIAL_STAGES:
                identifier, wire, request = nested.get(stage, (None, None, None))
                if request and stage != "fault":
                    request = request.control()
                attach(ordinal, stage, identifier, wire, request, reason)
        else:
            identifier = ordinary.get(ordinal)
            link = indexes.get(identifier) or {}
            linked = link.get("purpose") == "intact" and link.get("ordinal") == child_positions.get(
                identifier
            )
            attach(
                ordinal,
                "intact",
                identifier,
                link.get("wire_sha256") if linked else None,
                _saved_retry_control(run, case, ordinal),
                link=link,
            )
    index = json.dumps({"case_id": case["id"], "children": inventory}, indent=2).encode()
    if len(index) > 16 * 1024:
        raise ValueError("PKT-03 case archive index exceeds its bound")
    return [*attachments, ("radio-index.json", index)]
