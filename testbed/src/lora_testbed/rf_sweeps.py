"""Seeded one-factor RF settings and a bounded per-child measurement projection."""

import csv
import hashlib
import io
import json
from itertools import pairwise
from math import ceil, isfinite
from statistics import median

from .experiments_v2 import (
    KnownDataPlan,
    KnownDataSpec,
    Link,
    Radio,
    airtime_us,
    ldro_enabled,
    preview,
)
from .radio_runs import (
    EchoRadioRunRequest,
    RadioRunRequest,
    SweepRadioRunRequest,
    TransmitterPowerEchoRunRequest,
    TransmitterPowerRunRequest,
)
from .run_protocol_v2 import ARM_WINDOW_US, EchoPlan, EchoSpec
from .v2 import Memory

FACTORS = {
    "RF-01": ("spreading_factor", (7, 8, 9, 10, 11, 12), 7),
    "RF-02": ("bandwidth_hz", (125000, 250000, 500000), 125000),
    "RF-03": ("coding_rate_denominator", (5, 6, 7, 8), 5),
    "RF-04": ("tx_power_dbm", (2, 5, 8, 11, 14, 17, 20), 2),
}
GROUPS = {
    identifier: {"C1": "before_control", "C2": "factor_sweep", "C3": "after_control"}
    for identifier in FACTORS
}


NUMBERED_DATA_SERIES = {"RF-01", "RF-02", "RF-03", "RF-04"}
VERIFIED_COMPANIONS = {"RF-02": "matched", "RF-03": "matched", "RF-04": "asymmetric_power"}
DEFAULT_ECHO_SERIES = {"RF-02", "RF-03", "RF-04"}
PRESCRIBED_MESSAGES = 100
PROCEDURE_MINIMUM_DURATION_MS = 120_000
HOST_RADIO_TRANSACTION_ALLOWANCE_MS = 45_000
HOST_CLEANUP_ALLOWANCE_MS = 10_000
HOST_CASE_EVIDENCE_ALLOWANCE_MS = 15_000


def echo_count(request):
    if request.rf_echoes_per_case is not None:
        return request.rf_echoes_per_case
    if (
        request.catalog_id in DEFAULT_ECHO_SERIES
        and request.messages_per_case == PRESCRIBED_MESSAGES
    ):
        return PRESCRIBED_MESSAGES
    return 0


def cases(request, groups):
    field, values, baseline = FACTORS[request.catalog_id]
    for direction in request.directions:
        for repetition in range(1, request.repetitions + 1):
            order_key = f"{request.seed}:{request.catalog_id}:{repetition}:"
            randomized = sorted(
                values,
                key=lambda value: hashlib.sha256(f"{order_key}{value}".encode()).digest(),
            )
            sequence = (
                ("C1", baseline),
                *[("C2", value) for value in randomized],
                ("C3", baseline),
            )
            for group, value in sequence:
                if group not in groups:
                    continue
                case = {
                    "group": group,
                    "variant": GROUPS[request.catalog_id][group],
                    "repetition": repetition,
                    "driver": "rf_sweep",
                    "factor": field,
                    "value": value,
                    "role": direction,
                    "direction": direction,
                    "message_bytes": 64,
                    "message_count": request.messages_per_case,
                    "echo_count": echo_count(request),
                }
                child = sweep_request(request, case, 0)
                if request.catalog_id in NUMBERED_DATA_SERIES:
                    case.update(numbered_data=True, data_source_seed=child.source_seed)
                timing = preview(child.plan())["timing"]
                yield {
                    **case,
                    "requested_settings": child.radio.model_dump(),
                    "child_budget": timing["budget"],
                    "required_child_window_ms": timing["required_max_duration_ms"],
                    "receiver_requested_power_dbm": (
                        child.receiver_power_dbm
                        if isinstance(child, TransmitterPowerRunRequest)
                        else child.radio.tx_power_dbm
                    ),
                    "cohort_budget": cohort_budget(case, child, timing),
                }


def _settings(matrix, case, ordinal):
    if matrix.catalog_id in NUMBERED_DATA_SERIES:
        ordinal = 0  # Each original has its own message ID within a fixed source recipe.
    seed = (matrix.seed + (case["repetition"] - 1) * PRESCRIBED_MESSAGES + ordinal) % 2**32
    return {
        "direction": case["direction"],
        "message_bytes": case["message_bytes"],
        "source_seed": seed,
        "security": matrix.rf_security,
        "radio": Radio(**{case["factor"]: case["value"]}),
    }


def _finite_timeout_ms(plan):
    return preview(plan)["timing"]["required_max_duration_ms"]


def sweep_request(matrix, case, ordinal):
    args = _settings(matrix, case, ordinal)
    spec = KnownDataSpec(message_count=1, **{k: v for k, v in args.items() if k != "radio"})
    args["timeout_ms"] = _finite_timeout_ms(KnownDataPlan(radio=args["radio"], spec=spec))
    if matrix.catalog_id == "RF-04":
        return TransmitterPowerRunRequest(**args, receiver_power_dbm=2)
    return SweepRadioRunRequest(**args)


def numbered_data_request(matrix, case):
    request = sweep_request(matrix, case, 0)
    if isinstance(request, TransmitterPowerRunRequest):
        return request
    return RadioRunRequest(**request.model_dump())


def _echo_for(data):
    plan = data.plan()
    spec = EchoSpec(**plan.spec.model_dump(exclude={"catalog_id", "source", "max_duration_ms"}))
    timing = _finite_timeout_ms(EchoPlan(radio=plan.radio, link=plan.link, spec=spec))
    options = data.model_dump() | {"timeout_ms": timing}
    if isinstance(data, TransmitterPowerRunRequest):
        return TransmitterPowerEchoRunRequest(**options)
    return EchoRadioRunRequest(**options)


def echo_request(matrix, case):
    return _echo_for(sweep_request(matrix, case, 0))


def cohort_budget(case, data, child_timing):
    """Separate the finite RF model from this serialized host transaction plan."""
    count, echoes = case["message_count"], case["echo_count"]
    child_plan = data.plan()
    floor_ms = PROCEDURE_MINIMUM_DURATION_MS if count == PRESCRIBED_MESSAGES else None
    cohort_spec = child_plan.spec.model_copy(
        update={"message_count": count, "max_duration_ms": floor_ms or data.timeout_ms}
    )
    model = preview(KnownDataPlan(radio=child_plan.radio, link=child_plan.link, spec=cohort_spec))
    required_ms = model["timing"]["required_max_duration_ms"]
    selected_ms = max(required_ms, floor_ms or 0)
    echo = _echo_for(data) if echoes else None
    echo_timing = preview(echo.plan())["timing"] if echo else None
    echo_timeout_ms = echo.timeout_ms if echo else 0
    local_windows_ms = count * data.timeout_ms + echoes * echo_timeout_ms
    host_allowance_ms = HOST_RADIO_TRANSACTION_ALLOWANCE_MS + HOST_CLEANUP_ALLOWANCE_MS
    return {
        "model_version": model["timing"]["model_version"],
        "scope": "planned_host_budget_unverified_on_hardware",
        "workload": "prescribed_message_count" if floor_ms else "reduced_message_count_smoke",
        "hardware_validated": False,
        "data_messages": count,
        "matched_echoes": echoes,
        "data_frame_bytes": model["fragmentation"]["last_fragment_frame_bytes"],
        "predicted_ldro_enabled": model["timing"]["predicted_ldro_enabled"],
        "modeled_data_airtime_us": count * model["timing"]["maximum_data_frame_airtime_us"],
        "modeled_echo_airtime_us": (
            echoes * 2 * echo_timing["maximum_data_frame_airtime_us"] if echo_timing else 0
        ),
        "finite_data_model": {
            "scope": "contiguous_data_model_with_inter_message_guards_and_one_final_drain",
            "worst_case_us": model["timing"]["worst_case_duration_us"],
            "required_ms": required_ms,
            "guard_us_between_data_attempts": child_plan.link.guard_us,
            "processing_budget_us": model["timing"]["budget"]["processing_budget_us"],
            "final_drain_us": model["timing"]["budget"]["drain_us"],
            "procedure_floor_ms": floor_ms,
            "selected_ms": selected_ms,
            "expanded_beyond_floor": floor_ms is not None and required_ms > floor_ms,
        },
        "data_child_timeout_ms": data.timeout_ms,
        "echo_child_timeout_ms": echo_timeout_ms if echo else None,
        "data_receiver_reassembly_timeout_us": child_timing["budget"]["reassembly_timeout_us"],
        "echo_receiver_reassembly_timeout_us": (
            echo_timing["budget"]["reassembly_timeout_us"] if echo_timing else None
        ),
        "receiver_arm_window_us": ARM_WINDOW_US,
        "serialized_local_windows_ms": local_windows_ms,
        "host_radio_transaction_allowance_per_child_ms": HOST_RADIO_TRANSACTION_ALLOWANCE_MS,
        "host_cleanup_allowance_per_child_ms": HOST_CLEANUP_ALLOWANCE_MS,
        "host_evidence_allowance_per_case_ms": HOST_CASE_EVIDENCE_ALLOWANCE_MS,
        "host_case_timeout_ms": max(selected_ms, local_windows_ms)
        + (count + echoes) * host_allowance_ms
        + HOST_CASE_EVIDENCE_ALLOWANCE_MS,
        "window_semantics": [
            "The contiguous DATA model is a planning comparison with the procedure floor.",
            "Each DATA or ECHO child has its own firmware window, drain and host transaction.",
            *(
                ["Numbered DATA children share one session, applied configuration and source seed."]
                if case.get("numbered_data")
                else []
            ),
            "The host deadline bounds scheduled work. Protective cleanup follows cancellation.",
            "A missing DATA frame can finish by its receiver's bounded arm and reassembly wait.",
            "Observed timing uses retained sender timestamps and separately matched ECHO records.",
        ],
    }


def applied_context(record):
    """Project the actual applied pair, apart from per-child revisions and key IDs."""
    try:
        sender, receiver = record["sender"], record["receiver"]
        security = record["security"]
        profile = security["profile"]
        provisioned = security["provisioned"]
        if (
            {sender, receiver} != {"A", "B"}
            or profile not in ("none", "aes128_gcm")
            or profile != record["plan"]["spec"]["security"]
            or set(provisioned) != {"A", "B"}
            or any(provisioned[role] is not True for role in "AB")
        ):
            return None
        bindings, settings = {}, {}
        for role in "AB":
            binding = record["physical_bindings"][role]
            applied = record["applied_settings"][role]
            radio, link = dict(applied["radio"]), dict(applied["link"])
            ldro = radio.pop("ldro_enabled")
            node = {key: binding[key] for key in ("role", "device_id", "boot_id", "connection_id")}
            if (
                node["role"] != role
                or any(not isinstance(value, str) or not value for value in node.values())
                or set(radio) != Radio.model_fields.keys()
                or set(link) != Link.model_fields.keys()
                or type(ldro) is not bool
            ):
                return None
            Radio.model_validate(radio)
            Link.model_validate(link)
            bindings[role] = node
            settings[role] = {"radio": {**radio, "ldro_enabled": ldro}, "link": link}
        if bindings["A"]["device_id"] == bindings["B"]["device_id"]:
            return None
    except (KeyError, TypeError, ValueError):
        return None
    return {
        "sender": sender,
        "receiver": receiver,
        "security": profile,
        "physical_bindings": bindings,
        "applied_settings": settings,
    }


def matched_echo(data, echo, *, request=None):
    observed = applied_context(data)
    return (
        observed is not None
        and observed == applied_context(echo)
        and data.get("identities") == echo.get("identities")
        and (
            request is None
            or (
                echo.get("plan") == request.plan().model_dump()
                and echo.get("receiver_power_dbm") == getattr(request, "receiver_power_dbm", None)
            )
        )
    )


def echo_report(distribution, requested, *, required_policy=None):
    [group] = distribution["groups"] if len(distribution["groups"]) == 1 else [None]
    if required_policy is not None and group:
        profile = group["cohort"].get("profile_provenance") or {}
        if (
            profile.get("status") != "verified"
            or profile.get("policy") != required_policy
            or len(group["observed_local_phases"]) != group["n"]
        ):
            group = None
    verified = group["n"] if group else 0
    timeouts = sum(row["reason"] == "timeout" for row in group["exclusions"]) if group else 0
    return {
        "requested": requested,
        "verified": verified,
        "timeouts": timeouts,
        "unresolved": requested - verified - timeouts,
        "median_us": group["median_us"] if group else None,
        "p95_us": group["p95_us"] if group else None,
        "clock_scope": "requester_device_and_boot",
        **(
            {
                "phase_basis": "Bound requester RTT and node-local TX/receive/reply phases",
                "profile_verified": group is not None,
                "required_policy": required_policy,
            }
            if required_policy is not None
            else {}
        ),
    }


def power_setting_evidence(case, record, measurements, after_control):
    """Distinguish commanded SX1262 power and packet observations from bench measurements."""
    sender, receiver = case["direction"].split("_TO_")
    requested = {sender: case["value"], receiver: case["receiver_requested_power_dbm"]}
    context = applied_context(record) if record else None
    if context:
        applied = {
            role: settings["radio"]["tx_power_dbm"]
            for role, settings in context["applied_settings"].items()
        }
        declarations = {
            role: {
                key: identity["capabilities"].get("radio_limits", {}).get(key)
                for key in ("selected_board_variant", "board_reference_sha256")
            }
            for role, identity in record["identities"].items()
        }
    else:
        applied, declarations = None, None
    idle = None
    if case["group"] == "C3":
        observed = bool(
            context
            and all(
                after_control.get(role, {}).get("binding") == context["physical_bindings"][role]
                and all(
                    after_control[role].get(field) == context["applied_settings"][role][field]
                    for field in ("radio", "link")
                )
                for role in ("A", "B")
            )
        )
        idle = {"status": "observed" if observed else "unavailable", "nodes": after_control}
    return {
        "requested_driver_dbm": requested,
        "applied_driver_dbm": applied,
        "after_control_idle": idle,
        "matched_driver_settings": bool(
            context
            and (context["sender"], context["receiver"]) == (sender, receiver)
            and applied == requested
        ),
        "declared_board_front_ends": declarations,
        "physical_mapping": "unavailable",
        "calibrated_radiated_power_dbm": None,
        "receiver_saturation": {
            "status": "unavailable",
            "reason": "RX signal reports contain RSSI and SNR without a saturation indicator",
            "rssi_samples": measurements["signal_availability"]["rssi_samples"],
            "snr_samples": measurements["signal_availability"]["snr_samples"],
        },
    }


def idle_radio_snapshot(binding, status):
    """Retain exact radio and link settings from the same owned, unkeyed idle role."""
    if (
        status["node_role"] != binding["role"]
        or status["state"] != "idle"
        or status["run_id"] is not None
        or status["operation_id"] is not None
        or status["security_ready"]
    ):
        raise ValueError("Owned idle readback is unavailable")
    return {
        "binding": binding,
        "uptime_us": status["uptime_us"],
        "reset_cause": status["reset_cause"],
        "config_revision": status["config_revision"],
        "radio": status["radio"],
        "link": status["link"],
    }


def idle_memory_snapshot(binding, status):
    snapshot = idle_radio_snapshot(binding, status)
    if not status["capability_availability"]["memory_stats"]:
        raise ValueError("Owned idle memory readback is unavailable")
    return {**snapshot, "memory": Memory.model_validate(status["memory"]).model_dump()}


def idle_memory_recovery(before, after, request):
    """Pair point observations without assuming a heap tolerance or a peak measurement."""
    settings = {**request.radio.model_dump(), "ldro_enabled": ldro_enabled(request.radio)}
    link = request.link.model_dump()
    roles = {}
    for role in ("A", "B"):
        start, end = before.get(role), after.get(role)
        view = roles[role] = {
            "before": start,
            "after": end,
            "status": "unavailable",
            "reason": "An ordered same-boot idle pair with final requested settings is required",
        }
        if (
            not start
            or not end
            or "error" in start
            or "error" in end
            or start["binding"] != end["binding"]
            or start["reset_cause"] != end["reset_cause"]
            or start["uptime_us"] >= end["uptime_us"]
            or end["radio"] != settings
            or end["link"] != link
        ):
            continue
        initial, final = start["memory"], end["memory"]
        initial_reserved = initial["buffers"].get("artifacts_reserved")
        final_reserved = final["buffers"].get("artifacts_reserved")
        view.update(
            status="observed",
            reason=None,
            free_bytes_delta={
                region: final[region]["free_bytes"] - initial[region]["free_bytes"]
                if initial[region] is not None and final[region] is not None
                else None
                for region in ("internal", "psram")
            },
            artifact_reservation_restored=(
                initial_reserved == final_reserved
                if initial_reserved is not None and final_reserved is not None
                else None
            ),
            allocation_failures_delta=final["allocation_failures"] - initial["allocation_failures"],
        )
    observed = all(row["status"] == "observed" for row in roles.values())
    return {
        "basis": "Same-boot unkeyed idle snapshots around the case with final requested readback",
        "status": "observed" if observed else "unavailable",
        "tracked_resources_restored": all(
            row["artifact_reservation_restored"] is True and row["allocation_failures_delta"] == 0
            for row in roles.values()
        )
        if observed
        else None,
        "roles": roles,
    }


def _same_bound_event(event, record, binding):
    return (
        event.get("role") == event.get("node_role") == binding["role"]
        and event.get("device_id") == binding["device_id"]
        and event.get("boot_id") == binding["boot_id"]
        and event.get("run_id") == record.get("wire_run_id", record["id"])
    )


def observation(record):
    """Project only reconciled sender and receiver events with a bound frame identity."""
    accounting = record.get("accounting") or {}
    if (
        record["status"] != "completed"
        or not accounting.get("evidence_complete")
        or not (record.get("cleanup") or {}).get("confirmed")
        or record.get("evidence_error")
    ):
        return None
    failed_delivery = accounting.get("observed_delivery_failure", False)
    if not failed_delivery and not (record.get("verification") or {}).get("bytes_equal"):
        return None
    context = applied_context(record)
    if context is None:
        return None
    sender, receiver = record["sender"], record["receiver"]
    bindings = context["physical_bindings"]
    observed = [
        event
        for event in record["events"]
        if event["role"] == sender
        and event["name"] == "tx.attempt"
        and event["data"]["status"] == "completed"
        and event["data"]["frame_type"] == "data"
    ]
    if len(observed) != 1 or not _same_bound_event(observed[0], record, bindings[sender]):
        return None
    attempt = observed[0]["data"]
    start, done = attempt["tx_command_us"], attempt["tx_done_us"]
    if (
        attempt["session_id"] != record["session_id"]
        or attempt["message_id"] != record.get("message_id", 1)
        or type(start) is not int
        or type(done) is not int
        or done <= start
    ):
        return None
    candidates = [
        event
        for event in record["events"]
        if event["role"] == receiver
        and event["name"] == "rx.frame"
        and event["data"]["crc_ok"]
        and event["data"]["frame_type"] == "data"
        and all(event["data"][key] == attempt[key] for key in ("session_id", "frame_seq"))
    ]
    if len(candidates) > 1 or (not candidates and not failed_delivery):
        return None
    received = candidates[0]["data"] if candidates else None
    if received is not None and (
        not _same_bound_event(candidates[0], record, bindings[receiver])
        or received["source_role"] != sender
        or any(
            received[key] != attempt[key] for key in ("message_id", "fragment_index", "frame_bytes")
        )
        or received.get("wire_sha256") != attempt.get("wire_sha256")
    ):
        return None
    reported = context["applied_settings"][sender]["radio"]
    settings = Radio.model_validate({k: v for k, v in reported.items() if k != "ldro_enabled"})
    if ldro_enabled(settings) != reported["ldro_enabled"]:
        return None
    predicted = airtime_us(settings, attempt["frame_bytes"])
    duration = done - start
    return {
        "frame_bytes": attempt["frame_bytes"],
        "applied_context": context,
        "tx_command_to_done_us": duration,
        "predicted_airtime_us": predicted,
        "tx_model_residual_us": duration - predicted,
        "delivered_messages": accounting["delivered_messages"],
        "delivery_observation": "confirmed_non_delivery"
        if failed_delivery
        else "verified_delivery",
        "signal_observation": "matched_receiver_frame"
        if received is not None
        else "no_receiver_frame",
        "useful_delivered_bytes": record["summaries"][receiver]["useful_delivered_bytes"],
        "accepted_fragment_bytes": accounting.get("accepted_fragment_bytes"),
        "sender_transfer_window": accounting.get("sender_transfer_window"),
        "sender_clock": {
            key: bindings[sender][key] for key in ("device_id", "boot_id", "connection_id")
        },
        "whole_transaction_ns": (record.get("host_transaction") or {}).get("elapsed_ns"),
        "rssi_dbm": received.get("rssi_dbm") if received is not None else None,
        "snr_db": received.get("snr_db") if received is not None else None,
    }


def sender_cohort_window(rows, requested):
    if len(rows) != requested or not rows:
        return None, "One or more finite child transfer windows are unverified"
    clock = rows[0].get("sender_clock")
    if not clock or any(row.get("sender_clock") != clock for row in rows):
        return None, "The sender device, boot or connection changed within the cohort"
    windows = [row.get("sender_transfer_window") or {} for row in rows]
    first = [window.get("first_tx_command_us") for window in windows]
    last = [window.get("last_tx_done_us") for window in windows]
    if any(
        type(start) is not int
        or type(end) is not int
        or end <= start
        or window.get("duration_us") != end - start
        for start, end, window in zip(first, last, windows, strict=True)
    ):
        return None, "One or more sender windows are incomplete"
    if any(last[left] > first[right] for left, right in pairwise(range(len(rows)))):
        return None, "The retained sender windows overlap or are out of order"
    return {
        "basis": "sender first DATA TX command through final DATA TX done across linked children",
        "sender_clock": clock,
        "first_tx_command_us": first[0],
        "last_tx_done_us": last[-1],
        "duration_us": last[-1] - first[0],
        "summed_active_child_windows_us": sum(b - a for a, b in zip(first, last, strict=True)),
    }, None


def _context_digest(context):
    raw = json.dumps(context, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()


def _readback_cohort(rows):
    cohorts = {}
    missing = 0
    for row in rows:
        context = row.get("applied_context")
        if context is None:
            missing += 1
            continue
        identifier = _context_digest(context)
        cohort = cohorts.setdefault(
            identifier, {"id": identifier, "observations": 0, "applied_context": context}
        )
        cohort["observations"] += 1
    if len(cohorts) > 1:
        status = "mixed"
        reason = "Applied settings, the owned node binding, or provisioned security changed"
    elif missing or not cohorts:
        status = "unavailable"
        reason = "Exact two-node applied readback is missing for one or more observations"
    else:
        status, reason = "observed", None
    return {
        "status": status,
        "reason": reason,
        "missing": missing,
        "cohorts": list(cohorts.values()),
    }


DISTRIBUTION_METRICS = (
    "rssi_dbm",
    "snr_db",
    "frame_bytes",
    "tx_command_to_done_us",
    "predicted_airtime_us",
    "tx_model_residual_us",
)


def _distribution(values, requested, unavailable, empty):
    if not values:
        status, reason = ("unavailable", unavailable) if unavailable else empty
        return {
            "n": 0,
            "samples": [],
            "min": None,
            "median": None,
            "p95": None,
            "max": None,
            "status": status,
            "reason": reason,
        }
    ordered = sorted(values)
    return {
        "n": len(values),
        "samples": values,
        "min": ordered[0],
        "median": median(ordered),
        "p95": ordered[ceil(len(values) * 0.95) - 1],
        "max": ordered[-1],
        "status": "observed" if len(values) == requested else "partial",
        "reason": None if len(values) == requested else "Fewer samples than planned members",
    }


def _sampled_measurements(rows, requested, readback):
    confirmed_missing = sum(
        row.get("delivery_observation") == "confirmed_non_delivery"
        and row.get("signal_observation") == "no_receiver_frame"
        for row in rows
    )
    unavailable = readback["reason"] if readback["status"] != "observed" else None
    if unavailable is None:
        context = readback["cohorts"][0]["applied_context"]
        binding = context["physical_bindings"][context["sender"]]
        clock = {key: binding[key] for key in ("device_id", "boot_id", "connection_id")}
        if any(row.get("sender_clock") != clock for row in rows):
            unavailable = (
                "Sender clock evidence does not match the applied device, boot and connection"
            )
    empty = ("unavailable", "No attributable sample was retained")
    no_receiver = ("not_observed", "Confirmed non-delivery without an observed receiver frame")
    sampled = {}
    for metric in DISTRIBUTION_METRICS:
        values = [
            row[metric]
            for row in rows
            if type(row.get(metric)) in (int, float) and isfinite(row[metric])
        ]
        sampled[metric] = _distribution(
            [] if unavailable else values,
            requested,
            unavailable,
            no_receiver
            if metric in ("rssi_dbm", "snr_db") and confirmed_missing == requested
            else empty,
        )
    return sampled, {
        "rssi_samples": sampled["rssi_dbm"]["n"],
        "snr_samples": sampled["snr_db"]["n"],
        "confirmed_non_deliveries": sum(
            row.get("delivery_observation") == "confirmed_non_delivery" for row in rows
        ),
        "confirmed_losses_without_receiver_frame": confirmed_missing,
        "unresolved_members": max(0, requested - len(rows)),
    }


def report(rows, requested):
    readback = _readback_cohort(rows)
    comparable = readback["status"] == "observed"
    complete = len(rows) == requested and comparable
    delivered = sum(row["delivered_messages"] for row in rows)
    seconds = sum(row["tx_command_to_done_us"] for row in rows) / 1_000_000
    useful_bytes = sum(row["useful_delivered_bytes"] for row in rows)
    accepted = [row.get("accepted_fragment_bytes") for row in rows]
    cohort, timing_reason = (
        sender_cohort_window(rows, requested) if comparable else (None, readback["reason"])
    )
    total_us = cohort["duration_us"] if cohort else None
    host_times = [row.get("whole_transaction_ns") for row in rows]
    sampled, signal = _sampled_measurements(rows, requested, readback)
    return {
        "sample_count": len(rows),
        "requested_messages": requested,
        "complete_observation_cohort": complete,
        "readback_cohort": readback,
        "delivered_messages": delivered,
        "observed_non_deliveries": len(rows) - delivered,
        "unresolved_messages": requested - len(rows),
        "unique_original_delivery_ratio": delivered / requested if complete else None,
        "complete_message_ratio": delivered / requested if complete else None,
        "sender_cohort_window": cohort,
        "summed_sender_transfer_us": cohort["summed_active_child_windows_us"] if cohort else None,
        "accepted_fragment_bps": 8_000_000 * sum(accepted) / total_us
        if total_us and all(n is not None for n in accepted)
        else None,
        "goodput_bps": 8_000_000 * useful_bytes / total_us if total_us else None,
        "whole_transaction_ns_median": median(host_times)
        if complete and all(value is not None and value > 0 for value in host_times)
        else None,
        "transfer_rate_unavailable_reason": timing_reason,
        "useful_bits_per_active_tx_second": 8 * useful_bytes / seconds
        if complete and seconds
        else None,
        "signal_sample_count": signal["rssi_samples"],
        "signal_availability": signal,
        "sampled_distributions": sampled,
        "measured_airtime_basis": "sender-local transmit command to completion",
        "tx_model_residual_basis": "sender command-to-done proxy minus modeled airtime",
        "rssi_dbm_median": sampled["rssi_dbm"]["median"],
        "snr_db_median": sampled["snr_db"]["median"],
        "tx_command_to_done_us_median": sampled["tx_command_to_done_us"]["median"],
        "predicted_airtime_us_median": sampled["predicted_airtime_us"]["median"],
    }


COMPARISON_METRICS = {
    "delivery_percent": ("Delivery (%)", "unique_original_delivery_ratio", 100),
    "accepted_fragment_bps": (
        "Accepted fragment rate (bit/s)",
        "accepted_fragment_bps",
        1,
    ),
    "goodput_bps": ("Verified application goodput (bit/s)", "goodput_bps", 1),
    "host_transaction_ms": (
        "Host transaction (ms)",
        "whole_transaction_ns_median",
        1 / 1_000_000,
    ),
    "useful_bits_per_tx_second": (
        "Useful bitrate during TX (bit/s)",
        "useful_bits_per_active_tx_second",
        1,
    ),
    "rssi_dbm": ("RSSI (dBm)", "rssi_dbm_median", 1),
    "snr_db": ("SNR (dB)", "snr_db_median", 1),
    "tx_duration_us": ("Observed TX duration (µs)", "tx_command_to_done_us_median", 1),
    "airtime_us": ("Modeled airtime (µs)", "predicted_airtime_us_median", 1),
}


RTT_METRICS = {
    "rtt_median_us": ("Median RTT (µs)", "median_us", 1),
    "rtt_p95_us": ("p95 RTT (µs)", "p95_us", 1),
}


def case_measurements(case, metrics):
    measurements = case.get("measurements") or {}
    complete = case["status"] == "completed" and measurements.get("complete_observation_cohort")
    values = {}
    timing = measurements.get("matched_rtt") or {}
    for metric, (_, field, ratio) in metrics.items():
        if metric in RTT_METRICS:
            value = timing.get(field) if timing.get("unresolved") == 0 else None
        else:
            value = measurements.get(field) if complete else None
        values[metric] = value * ratio if type(value) in (int, float) and isfinite(value) else None
    return {
        "case_id": case["id"],
        "repetition": case["repetition"],
        "status": case["status"],
        "observations": measurements.get("sample_count", 0),
        "planned_messages": case["message_count"],
        "rtt_requested": case.get("echo_count", 0),
        "rtt_verified": timing.get("verified", 0),
        "rtt_timeouts": timing.get("timeouts", 0),
        "sampled_distributions": measurements.get("sampled_distributions"),
        "signal_availability": measurements.get("signal_availability"),
        "values": values,
    }


def _case_context(case):
    measurements = case.get("measurements") or {}
    readback = measurements.get("readback_cohort")
    if readback is None:
        if case["status"] == "completed" and measurements:
            return "historical_unknown", None, "Saved case has no applied readback cohort"
        return "unavailable", None, "No complete applied readback is available for this case"
    status = readback.get("status")
    if status == "observed":
        entries = readback.get("cohorts") or []
        if len(entries) == 1 and not readback.get("missing"):
            [entry] = entries
            context = entry.get("applied_context")
            if (
                context
                and entry.get("id") == _context_digest(context)
                and entry.get("observations") == measurements.get("sample_count")
            ):
                direction = f"{context.get('sender')}_TO_{context.get('receiver')}"
                if direction != case["direction"]:
                    return "unavailable", None, "The readback belongs to a different direction"
                return status, context, None
    elif status in ("mixed", "unavailable"):
        return status, None, readback.get("reason")
    return "unavailable", None, "The saved readback cohort is incomplete"


def _baseline_match(before, after):
    if not before or not after:
        return "unavailable", "Both before and after controls are required"
    first_status, first, first_reason = _case_context(before)
    last_status, last, last_reason = _case_context(after)
    if first is None or last is None:
        return (first_status, first_reason) if first is None else (last_status, last_reason)
    if any(
        before.get(key) != after.get(key)
        for key in (
            "value",
            "requested_settings",
            "receiver_requested_power_dbm",
            "message_bytes",
            "message_count",
        )
    ) or before.get("echo_count", 0) != after.get("echo_count", 0):
        return "different", "The prescribed control settings or workloads differ"
    if first != last:
        return "different", "The applied readbacks, node bindings, or security profiles differ"
    if any(
        case["status"] != "completed"
        or not (case.get("measurements") or {}).get("complete_observation_cohort")
        for case in (before, after)
    ):
        return "unavailable", "At least one control observation cohort is incomplete"
    return "matched", None


def compare_saved_cases(run):
    factor = FACTORS[run["catalog_id"]][0]
    include_rtt = any(case.get("echo_count") for case in run["cases"])
    metrics = {**COMPARISON_METRICS, **RTT_METRICS} if include_rtt else COMPARISON_METRICS
    cohorts, controls = {}, {}
    for case in run["cases"]:
        direction = case["direction"]
        if case["group"] == "C2":
            status, context, reason = _case_context(case)
            identifier = _context_digest(context) if context else status
            key = (direction, case["value"], identifier)
            cohort = cohorts.setdefault(
                key,
                {
                    "direction": direction,
                    "value": case["value"],
                    "cohort_id": identifier,
                    "cohort_status": status,
                    "cohort_reason": reason,
                    "applied_context": context,
                    "applied_value": (
                        context["applied_settings"][context["sender"]]["radio"].get(factor)
                        if context
                        else None
                    ),
                    "applied_security": context["security"] if context else None,
                    "repetitions": [],
                },
            )
            cohort["repetitions"].append(case_measurements(case, metrics))
        else:
            controls.setdefault((direction, case["repetition"]), {})[case["group"]] = case
    comparisons = []
    for _, cohort in sorted(cohorts.items()):
        trials = cohort["repetitions"]
        bands = {}
        for key in metrics:
            values = [trial["values"][key] for trial in trials if trial["values"][key] is not None]
            bands[key] = (
                {
                    "count": len(values),
                    "min": min(values),
                    "median": median(values),
                    "max": max(values),
                }
                if values and cohort["cohort_status"] == "observed"
                else None
            )
        comparisons.append({**cohort, "ranges": bands})
    baselines = []
    for (direction, repetition), phases in sorted(controls.items()):
        before, after = (phases.get(group) for group in ("C1", "C3"))
        first = case_measurements(before, metrics) if before else None
        last = case_measurements(after, metrics) if after else None
        match_status, match_reason = _baseline_match(before, after)
        matched = match_status == "matched"
        changes = {}
        for key in metrics:
            initial = first["values"][key] if first else None
            final = last["values"][key] if last else None
            changes[key] = {
                "before": initial,
                "after": final,
                "delta": final - initial
                if matched and initial is not None and final is not None
                else None,
            }
        baselines.append(
            {
                "direction": direction,
                "repetition": repetition,
                "settings_matched": matched,
                "settings_match_status": match_status,
                "settings_match_reason": match_reason,
                "before_case_id": first["case_id"] if first else None,
                "after_case_id": last["case_id"] if last else None,
                "sampled_control_distributions": {
                    "before": first["sampled_distributions"] if first else None,
                    "after": last["sampled_distributions"] if last else None,
                },
                "changes": changes,
            }
        )
    return {
        "factor": factor,
        "security": run["request"]["rf_security"],
        "metrics": {key: info[0] for key, info in metrics.items()},
        "rtt_metrics": list(RTT_METRICS) if include_rtt else [],
        "settings": comparisons,
        "baselines": baselines,
    }


def comparison_csv(report):
    output = io.StringIO(newline="")
    writer = csv.DictWriter(
        output,
        fieldnames=[
            "direction",
            "factor",
            "setting",
            "security",
            "cohort_id",
            "cohort_status",
            "cohort_reason",
            "applied_security",
            "applied_setting",
            "applied_context_json",
            "repetition",
            "case_id",
            "status",
            "observations",
            "planned_messages",
            "rtt_requested",
            "rtt_verified",
            "rtt_timeouts",
            "sampled_distributions_json",
            "signal_availability_json",
            *report["metrics"],
        ],
    )
    writer.writeheader()
    for setting in report["settings"]:
        context = setting.get("applied_context")
        for trial in setting["repetitions"]:
            writer.writerow(
                {
                    "direction": setting["direction"],
                    "factor": report["factor"],
                    "setting": setting["value"],
                    "security": report["security"],
                    "cohort_id": setting.get("cohort_id"),
                    "cohort_status": setting.get("cohort_status", "historical_unknown"),
                    "cohort_reason": setting.get("cohort_reason"),
                    "applied_security": context["security"] if context else None,
                    "applied_setting": setting.get("applied_value"),
                    "applied_context_json": json.dumps(context, sort_keys=True)
                    if context
                    else None,
                    **{
                        name + "_json": json.dumps(trial[name], sort_keys=True)
                        if trial.get(name) is not None
                        else None
                        for name in ("sampled_distributions", "signal_availability")
                    },
                    **{
                        key: value
                        for key, value in trial.items()
                        if key not in ("values", "sampled_distributions", "signal_availability")
                    },
                    **trial["values"],
                }
            )
    return output.getvalue()
