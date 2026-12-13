"""Check the airtime model and retain source-local residual observations."""

import csv
import hashlib
import io
import json
from collections import Counter
from copy import deepcopy
from fractions import Fraction
from itertools import product
from math import ceil
from statistics import median
from uuid import uuid4

from . import fault_accounting, radio_accounting, rf_events_v2, rf_sweeps
from .experiments_v2 import (
    MODEL_VERSION,
    KnownDataPlan,
    KnownDataSpec,
    Link,
    Radio,
    airtime_us,
    known_data,
    ldro_enabled,
    preview,
)
from .fault_protocol_v2 import Injection
from .radio_runs import MAX_WIRE_BYTES, LabRadioRunRequest, RadioRunRequest

GROUPS = {
    "MODEL-01": {
        "C1": "independent_numerical_vectors",
        "C2": "isolated_frame_comparison",
        "C3": "delivery_duration_comparison",
    }
}
REFERENCE = (
    "https://github.com/Lora-net/LoRaMac-node/blob/"
    "cf779a46f52f9b22395a207c6853f3efb47f0e5b/src/radio/sx126x/radio.c#L917-L1010"
)
PROCEDURE_DURATION_MS = KnownDataSpec().max_duration_ms
HOST_TRANSACTION_SCOPE = "host_configuration_through_readback_and_cleanup"
HOST_STAGE_COMMANDS = frozenset(("config.set", "run.start", "run.summary", "artifact.delete"))
HOST_PHASE_COLUMNS = {
    "host_setup_ns": "setup",
    "host_run_wait_ns": "run_wait",
    "host_readback_reconciliation_ns": "readback_and_reconciliation",
    "host_cleanup_fingerprinting_ns": "cleanup_and_fingerprinting",
}
SPREADING = (7, 9, 12)
BANDWIDTH = (125000, 250000, 500000)
CODING = (5, 8)
FRAME_PROFILES = (
    (64, "none"),
    (64, "aes128_gcm"),
    (160, "none"),
    (160, "aes128_gcm"),
    (199, "aes128_gcm"),
)
WORKSHEET_US = {
    (7, 125000, 5, 120): 199936,
    (7, 125000, 5, 216): 343296,
    (12, 125000, 5, 216): 7872512,
}


def cases(request, groups):
    count = min(request.messages_per_case, 10)
    for group in groups:
        if group == "C3":
            for size, policy, direction, repetition in product(
                (64, 160, 1200),
                ("none", "ack", "controlled_retry"),
                request.directions,
                range(1, request.repetitions + 1),
            ):
                if request.subset_sizes is not None and size not in request.subset_sizes:
                    continue
                radio, link, timeout_ms = _message_profile(policy)
                yield {
                    "group": group,
                    "variant": f"bytes_{size}_{policy}",
                    "repetition": repetition,
                    "driver": "model_message",
                    "role": direction,
                    "direction": direction,
                    "message_bytes": size,
                    "message_count": count,
                    "policy": policy,
                    "requested_settings": radio.model_dump(),
                    "requested_link": link.model_dump(),
                    "requested_child_max_duration_ms": timeout_ms,
                    "profile_scope": "existing_controlled_retry"
                    if policy == "controlled_retry"
                    else "procedure_baseline",
                }
            continue
        roles = ("reference",) if group == "C1" else request.directions
        repetitions = (1,) if group == "C1" else range(1, request.repetitions + 1)
        for sf, bandwidth, coding, (size, security), role, repetition in product(
            SPREADING, BANDWIDTH, CODING, FRAME_PROFILES, roles, repetitions
        ):
            if request.subset_sizes is not None and size not in request.subset_sizes:
                continue
            frame_bytes = 40 + size + (16 if security == "aes128_gcm" else 0)
            case = {
                "group": group,
                "variant": f"sf{sf}_{bandwidth // 1000}khz_cr{coding}_{frame_bytes}",
                "driver": "model_reference" if group == "C1" else "model_frame",
                "repetition": repetition,
                "role": role,
                "direction": role if group != "C1" else None,
                "radio": Radio(
                    spreading_factor=sf,
                    bandwidth_hz=bandwidth,
                    coding_rate_denominator=coding,
                ).model_dump(),
                "message_bytes": size,
                "message_count": 1 if group == "C1" else count,
                "security": security,
                "expected_frame_bytes": frame_bytes,
            }
            if group == "C2":
                case.update(
                    requested_settings=case["radio"],
                    requested_link=_frame_link(case).model_dump(),
                    requested_child_max_duration_ms=PROCEDURE_DURATION_MS,
                    profile_scope="procedure_baseline",
                )
            yield case


def reference_result(case):
    settings = Radio.model_validate(case["radio"])
    length = case["expected_frame_bytes"]
    sf, bandwidth, coding = (
        settings.spreading_factor,
        settings.bandwidth_hz,
        settings.coding_rate_denominator,
    )
    # The pinned reference uses an explicit modem/bandwidth table for this domain.
    reference_ldro = (sf in (11, 12) and bandwidth == 125000) or (sf == 12 and bandwidth == 250000)
    header_and_crc_bits = 20 + 16
    encoded_octets = length * 8
    interleaver_blocks = ceil(
        Fraction(
            max(0, encoded_octets + header_and_crc_bits + 8 - 4 * sf), 4 * (sf - 2 * reference_ldro)
        )
    )
    total_symbols = settings.preamble_symbols + 12 + Fraction(1, 4) + coding * interleaver_blocks
    microseconds_per_symbol = Fraction(2**sf * 10**6, bandwidth)
    expected = ceil(total_symbols * microseconds_per_symbol)
    actual = airtime_us(settings, length)
    golden = WORKSHEET_US.get((sf, bandwidth, coding, length))
    return {
        "model_version": MODEL_VERSION,
        "reference": REFERENCE,
        "reference_airtime_us": expected,
        "calculated_airtime_us": actual,
        "worksheet_airtime_us": golden,
        "reference_ldro": reference_ldro,
        "calculated_ldro": ldro_enabled(settings),
        "passed": expected == actual
        and (golden is None or golden == actual)
        and reference_ldro == ldro_enabled(settings),
    }


def _frame_link(case):
    return Link(fragment_payload_bytes=max(160, case["message_bytes"]))


def link_request(spec, case, ordinal):
    radio = Radio.model_validate(case["radio"])
    return RadioRunRequest(
        direction=case["direction"],
        radio=radio,
        security=case["security"],
        link=_frame_link(case),
        message_bytes=case["message_bytes"],
        source_seed=(spec.seed + 10 * (case["repetition"] - 1) + ordinal) % 2**32,
        timeout_ms=PROCEDURE_DURATION_MS,
    )


def observed_profile(record, request):
    requested = request.plan().model_dump()
    applied = {
        role: {
            key: ((record.get("applied_settings") or {}).get(role) or {}).get(key)
            for key in ("radio", "link")
        }
        for role in "AB"
    }
    expected = {
        "radio": {**request.radio.model_dump(), "ldro_enabled": ldro_enabled(request.radio)},
        "link": request.link.model_dump(),
    }
    return {
        "requested": requested,
        "recorded_plan": record.get("plan"),
        "applied": applied,
        "matched": record.get("plan") == requested
        and all(settings == expected for settings in applied.values()),
    }


def observed_comparison(run, ledger_rows):
    cases = {case["id"]: case for case in run["cases"]}
    owners = Counter(
        identifier for case in cases.values() for identifier in case.get("run_ids", ())
    )
    points = []
    seen = set()
    for evidence in ledger_rows:
        doc = evidence["document"]
        case = cases.get(evidence["case_id"])
        if case is None:
            continue
        if "frame_observation" in doc and case["group"] == "C2":
            observed = doc["frame_observation"]
            identifier = observed["child_run_id"]
            if identifier not in case.get("run_ids", ()):
                continue
            basis = "isolated_frame"
            predicted = observed["predicted_airtime_us"]
            measured = observed["tx_command_to_done_us"]
            expanded = None
        elif "message_observation" in doc and case["group"] == "C3":
            observed = doc["message_observation"]
            basis = "sender_completion"
            identifier = observed["child_run_id"]
            if identifier not in case.get("run_ids", ()):
                continue
            predicted = observed["modeled_nominal_sender_us"]
            measured = observed["observed_sender_completion_us"]
            expanded = observed["modeled_worst_case_run_us"]
        else:
            continue
        if owners[identifier] != 1 or identifier in seen:
            continue
        profile = observed.get("radio_profile") or {}
        if profile and profile.get("matched") is not True:
            continue
        requested = profile.get("requested") or {}
        applied = profile.get("applied") or {}
        host = observed.get("host_transaction_observation")
        host_fields = (
            {
                "host_transaction_assessment": host["assessment"],
                **{
                    column: host["phases"].get(phase, {}).get("duration_ns")
                    for column, phase in HOST_PHASE_COLUMNS.items()
                },
            }
            if host
            else {}
        )
        seen.add(identifier)
        points.append(
            {
                "basis": basis,
                "direction": case["direction"],
                "configuration": case["variant"],
                "repetition": case["repetition"],
                "case_id": case["id"],
                "child_run_id": identifier,
                "session_id": observed.get("session_id"),
                "source_sha256": observed.get("source_sha256"),
                "recorded_wire_sha256": observed.get("recorded_wire_sha256"),
                "message_bytes": case["message_bytes"],
                "frame_bytes": observed.get("frame_bytes"),
                "security": case["security"] if basis == "isolated_frame" else observed["security"],
                "requested_tx_power_dbm": (requested.get("radio") or {}).get("tx_power_dbm"),
                "applied_tx_power_a_dbm": ((applied.get("A") or {}).get("radio") or {}).get(
                    "tx_power_dbm"
                ),
                "applied_tx_power_b_dbm": ((applied.get("B") or {}).get("radio") or {}).get(
                    "tx_power_dbm"
                ),
                "requested_max_duration_ms": (requested.get("spec") or {}).get("max_duration_ms"),
                "profile_scope": case.get("profile_scope"),
                "profile_matched": profile.get("matched"),
                "predicted_us": predicted,
                "measured_us": measured,
                "residual_us": measured - predicted,
                "expanded_run_budget_us": expanded,
                "within_expanded_budget": observed.get("within_expanded_budget"),
                "timing_basis": observed.get("measurement_basis")
                or observed.get("observed_sender_scope"),
                "timing_uncertainty_us": (observed.get("timing_uncertainty") or {}).get("bound_us"),
                "expanded_sender_budget_us": observed.get("modeled_worst_case_sender_us"),
                "attempt_conditioned_sender_prediction_us": observed.get(
                    "modeled_sender_with_observed_retries_us"
                ),
                "attempt_conditioned_residual_us": observed.get("attempt_conditioned_residual_us"),
                "host_transaction_ns": observed.get("whole_transaction_ns"),
                "comparison_scope": observed.get("comparison_scope"),
                **host_fields,
            }
        )
    return {"points": points, "physical_agreement_assessed": False}


def comparison_csv(comparison):
    output = io.StringIO(newline="")
    fields = (
        "basis",
        "direction",
        "configuration",
        "repetition",
        "case_id",
        "child_run_id",
        "session_id",
        "source_sha256",
        "recorded_wire_sha256",
        "message_bytes",
        "frame_bytes",
        "security",
        "requested_tx_power_dbm",
        "applied_tx_power_a_dbm",
        "applied_tx_power_b_dbm",
        "requested_max_duration_ms",
        "profile_scope",
        "profile_matched",
        "predicted_us",
        "measured_us",
        "residual_us",
        "expanded_run_budget_us",
        "within_expanded_budget",
        "timing_basis",
        "timing_uncertainty_us",
        "expanded_sender_budget_us",
        "attempt_conditioned_sender_prediction_us",
        "attempt_conditioned_residual_us",
        "host_transaction_ns",
        "comparison_scope",
    )
    if any("timing_assessment" in row for row in comparison["points"]):
        fields += (
            "timing_assessment",
            "capture_id",
            "instrument_id",
            "declaration_id",
            "trace_sha256",
            "marker_csv_sha256",
            "tolerance_us",
            "residual_lower_ns",
            "residual_upper_ns",
        )
    if any("host_transaction_assessment" in row for row in comparison["points"]):
        fields += ("host_transaction_assessment", *HOST_PHASE_COLUMNS)
    writer = csv.DictWriter(output, fieldnames=fields)
    writer.writeheader()
    writer.writerows(comparison["points"])
    return output.getvalue()


def observed_result(reference, rows, requested):
    return {
        **reference,
        "sample_count": len(rows),
        "requested_samples": requested,
        "residual_us_median": median(row["duration_minus_prediction_us"] for row in rows)
        if rows
        else None,
        "measurement_basis": "node-local TX command through TX done; includes radio and IRQ delay",
        "observation_cohort_verified": _same_cohort(rows, requested),
        "on_air_marker_available": False,
        "timing_uncertainty": _uncertainty(),
        "physical_agreement_assessed": False,
    }


def _message_profile(policy):
    controlled = policy == "controlled_retry"
    # The controlled retry keeps its existing lab configuration and matched controls.
    return (
        Radio(tx_power_dbm=2) if controlled else Radio(),
        Link(ack_mode="none" if policy == "none" else "stop_wait", max_retries=int(controlled)),
        30000 if controlled else PROCEDURE_DURATION_MS,
    )


def message_request(spec, case, ordinal):
    policy = case["policy"]
    radio, link, timeout_ms = _message_profile(policy)
    values = {
        "direction": case["direction"],
        "radio": radio,
        "security": "aes128_gcm",
        "link": link,
        "message_bytes": case["message_bytes"],
        "source_seed": (spec.seed + 10 * (case["repetition"] - 1) + ordinal) % 2**32,
        "timeout_ms": timeout_ms,
    }
    if policy == "controlled_retry":
        injection = Injection(
            injection_id=str(uuid4()),
            stage="rx_before_reassembly",
            action="drop",
            message_id=1,
            fragment_index=0,
            attempt_index=1,
            xor_mask=None,
            byte_offset=None,
            block_size=None,
        )
        return LabRadioRunRequest(**values, injection=injection)
    return RadioRunRequest(**values)


def _uncertainty():
    return {
        "bound_us": None,
        "on_air_marker_available": False,
        "unmeasured_components": [
            "radio command transfer",
            "radio ramp",
            "DIO/ISR capture latency",
        ],
        "assessment": "No calibrated marker trace or documented capture bound is attached",
    }


def _same_cohort(rows, requested):
    if not rows or len(rows) != requested:
        return False
    binding = rows[0].get("owned_bindings")
    return (
        bool(binding)
        and len({row["child_run_id"] for row in rows}) == requested
        and len({row["session_id"] for row in rows}) == requested
        and all(row.get("owned_bindings") == binding for row in rows)
    )


def _owned_observation(record, request):
    profile = observed_profile(record, request)
    if not profile["matched"] or not fault_accounting.verified_control(record):
        return None
    try:
        bindings = record["physical_bindings"]
        roles = tuple(request.direction.split("_TO_"))
        if (record["sender"], record["receiver"]) != roles or set(bindings) != {"A", "B"}:
            return None
        for role, binding in bindings.items():
            if (
                binding["role"] != role
                or any(
                    not binding[key] or binding[key] != record["identities"][role][key]
                    for key in ("device_id", "boot_id")
                )
                or not binding["connection_id"]
            ):
                return None
        if any(bindings["A"][key] == bindings["B"][key] for key in ("device_id", "connection_id")):
            return None
        for event in record["events"]:
            binding = bindings[event["role"]]
            if (event["node_role"], event["device_id"], event["boot_id"], event["run_id"]) != (
                binding["role"],
                binding["device_id"],
                binding["boot_id"],
                record["id"],
            ):
                return None
        expected = known_data(request.source_seed, 1, request.message_bytes)
        verification = record["verification"]
        if verification["sha256"] != hashlib.sha256(expected).hexdigest() or verification[
            "length_bytes"
        ] != len(expected):
            return None
        accounting = radio_accounting.reconcile(record, expected)
        if accounting != record["accounting"]:
            return None
    except (KeyError, TypeError, ValueError):
        return None
    return (
        {
            "child_run_id": record["id"],
            "session_id": record["session_id"],
            "recorded_wire_sha256": record.get("wire_sha256"),
            "source_sha256": verification["sha256"],
            "owned_bindings": bindings,
            "radio_profile": profile,
            "timing_uncertainty": _uncertainty(),
        },
        expected,
        accounting,
    )


def _frame_attempts(record, request):
    tag = 16 if request.security == "aes128_gcm" else 0
    capacity = request.link.fragment_payload_bytes
    rows = []
    for event in record["events"]:
        if event["name"] != "tx.attempt":
            continue
        data = event["data"]
        frame_type = data["frame_type"]
        payload = (
            min(capacity, request.message_bytes - data["fragment_index"] * capacity)
            if frame_type == "data"
            else 0
        )
        start, end = data["tx_command_us"], data["tx_done_us"]
        if (
            data["status"] != "completed"
            or type(start) is not int
            or type(end) is not int
            or end <= start
            or data["frame_bytes"] != 40 + payload + tag
        ):
            return None
        rows.append(
            {
                "role": event["role"],
                "event_seq": event["event_seq"],
                **{
                    key: data[key]
                    for key in (
                        "frame_type",
                        "frame_seq",
                        "fragment_index",
                        "attempt_index",
                        "frame_bytes",
                        "wire_sha256",
                    )
                },
                "header_bytes": 40,
                "body_bytes": payload,
                "tag_bytes": tag,
                "tx_command_us": start,
                "tx_done_us": end,
                "observed_command_to_done_us": end - start,
                "predicted_airtime_us": airtime_us(request.radio, data["frame_bytes"]),
            }
        )
    return rows


def frame_observation(record, request, reference):
    """Bind one isolated DATA timing proxy to an independently reconciled child."""
    owned = _owned_observation(record, request)
    if owned is None:
        return None
    evidence, _, accounting = owned
    rows = _frame_attempts(record, request)
    sample = rf_sweeps.observation(record)
    prediction = reference["calculated_airtime_us"]
    if (
        sample is None
        or not rows
        or len(rows) != 1
        or accounting["data_retries"]
        or accounting["ack_transmissions"]
        or sample["predicted_airtime_us"] != prediction
        or rows[0]["predicted_airtime_us"] != prediction
        or rows[0]["observed_command_to_done_us"] != sample["tx_command_to_done_us"]
        or not all(
            setting["radio"]["ldro_enabled"] == reference["reference_ldro"]
            for setting in evidence["radio_profile"]["applied"].values()
        )
    ):
        return None
    return {
        **sample,
        **evidence,
        "frame_attempts": rows,
        "duration_minus_prediction_us": sample["tx_command_to_done_us"] - prediction,
        "measurement_basis": "node-local DATA TX command through DIO TX done",
        "comparison_scope": "software proxy residual; on-air agreement unavailable",
    }


def _host_exchanges(record, host_trace, start, end):
    receipt = (record.get("saved_files") or {}).get("wire") or {}
    digest = record.get("wire_sha256")
    if (
        not isinstance(host_trace, bytes)
        or not 0 < len(host_trace) <= MAX_WIRE_BYTES
        or receipt.get("length_bytes") != len(host_trace)
        or receipt.get("sha256") != digest
        or hashlib.sha256(host_trace).hexdigest() != digest
    ):
        raise ValueError("Saved wire length or hash does not match the original radio child")
    requests = {}
    previous = start
    for line in io.BytesIO(host_trace):
        row = json.loads(line)
        if not isinstance(row, dict):
            raise ValueError("A saved wire row is not an object")
        tick = row["host_monotonic_ns"]
        if type(tick) is not int or not previous <= tick <= end:
            raise ValueError("Saved wire records do not follow the host transaction clock")
        previous = tick
        direction = row["direction"]
        if direction not in ("host_to_node", "node_to_host"):
            continue
        role, wire = row["role"], row["record"]
        if not isinstance(wire, dict):
            raise ValueError("A saved control exchange is not an object")
        binding = record["physical_bindings"][role]
        key = role, wire["command_id"]
        if direction == "host_to_node" and wire.get("name") in HOST_STAGE_COMMANDS:
            valid = (
                wire.get("kind") == "command"
                and wire.get("target_boot_id") == binding["boot_id"]
                and (
                    wire.get("run_id") == record["id"]
                    if wire["name"].startswith("run.")
                    else wire.get("run_id") is None
                )
            )
            item = requests.setdefault(
                key,
                {
                    "role": role,
                    "command": wire,
                    "request_ns": tick,
                    "requests_seen": 0,
                    "reply": None,
                    "valid": valid,
                },
            )
            item["requests_seen"] += 1
            if wire != item["command"] or item["reply"] is not None or not valid:
                item["valid"] = False
        elif direction == "node_to_host" and key in requests:
            item = requests[key]
            if (
                wire.get("kind") != "reply"
                or wire.get("device_id") != binding["device_id"]
                or wire.get("boot_id") != binding["boot_id"]
                or wire.get("command_seq") != item["command"]["command_seq"]
                or wire.get("ok") is not True
                or not isinstance(wire.get("result"), dict)
                or item["reply"] is not None
            ):
                item["valid"] = False
            item.update(reply=wire.get("result"), reply_ns=tick)
    return list(requests.values())


def _exchange(rows, role, name, *, args=None, result=None):
    matches = [row for row in rows if row["role"] == role and row["command"]["name"] == name]
    if len(matches) != 1:
        return None
    [row] = matches
    if (
        not row["valid"]
        or row["reply"] is None
        or (args is not None and row["command"].get("args") != args)
    ):
        return None
    reply = row["reply"]
    if name == "run.start" and reply.get("state") != "accepted":
        return None
    if name == "run.summary":
        try:
            reply = rf_events_v2.SummaryData.model_validate(reply).model_dump()
        except ValueError:
            return None
    if result is not None and reply != result:
        return None
    return {
        "role": role,
        "command": name,
        "command_id": row["command"]["command_id"],
        "request_ns": row["request_ns"],
        "requests_seen": row["requests_seen"],
        "reply_ns": row["reply_ns"],
        "request_to_reply_ns": row["reply_ns"] - row["request_ns"],
    }


def _paired_first(exchanges):
    if any(exchange is None for exchange in exchanges):
        return None
    return min(exchanges, key=lambda exchange: exchange["request_ns"])


def _host_readbacks(record):
    transfers = record.get("transfers") or {}
    manifests = record.get("readback_manifests") or {}
    status = record.get("verification") or {}
    verified = {}
    for role, identifier in transfers.items():
        manifest = manifests.get(role) or {}
        expected = (record.get("prepared", {}).get(role) or {}).get("artifact_id")
        if (
            role in ("A", "B")
            and isinstance(identifier, str)
            and identifier
            and expected
            and manifest.get("artifact_id") == expected
            and manifest.get("length_bytes") == status.get("length_bytes")
            and manifest.get("sha256") == status.get("sha256")
            and status.get("bytes_equal") is True
        ):
            verified[role] = {
                "transfer_id": identifier,
                "artifact_id": expected,
                "length_bytes": manifest["length_bytes"],
                "sha256": manifest["sha256"],
                "inspection": f"/api/artifact-transfers/{identifier}",
            }
    return verified


def _host_phase(start, end, *, start_boundary, end_boundary):
    duration = end - start if start is not None and end is not None and start < end else None
    return {
        "start_boundary": start_boundary,
        "end_boundary": end_boundary,
        "start_ns": start,
        "end_ns": end,
        "duration_ns": duration,
    }


def host_transaction_observation(record, host_trace=None):
    """Observe only the host clock and the exact saved wire's attributable exchanges."""
    transaction = record.get("host_transaction") or {}
    start, end, elapsed = (transaction.get(name) for name in ("start_ns", "end_ns", "elapsed_ns"))
    valid = (
        transaction.get("scope") == HOST_TRANSACTION_SCOPE
        and all(type(value) is int for value in (start, end, elapsed))
        and 0 <= start < end
        and elapsed == end - start
    )
    result = {
        "basis": HOST_TRANSACTION_SCOPE,
        "clock": "host_monotonic_ns",
        "start_ns": start if valid else None,
        "end_ns": end if valid else None,
        "observed_ns": elapsed if valid else None,
        "predicted_ns": None,
        "residual_ns": None,
        "timing_uncertainty_ns": None,
        "usb_only_duration_ns": None,
        "assessment": "unavailable",
        "prediction_blocker": (
            "No independent predeclared prediction and capture uncertainty cover this host scope"
        ),
        "wire_observation": {"status": "unavailable", "reason": "No saved wire trace supplied"},
        "configuration_exchanges": {},
        "verified_readbacks": _host_readbacks(record),
        "phases": {},
    }
    if not valid:
        result["wire_observation"]["reason"] = (
            "The exact host clock bounds or scope are unavailable"
        )
        return result
    if host_trace is None:
        return result
    try:
        exchanges = _host_exchanges(record, host_trace, start, end)
    except (KeyError, TypeError, ValueError) as exc:
        result["wire_observation"] = {"status": "invalid", "reason": str(exc) or type(exc).__name__}
        return result

    configurations, summaries, deletions = {}, [], []
    plan = record.get("plan") or {}
    applied_settings = record.get("applied_settings") or {}
    for role in "AB":
        applied = applied_settings.get(role) or {}
        if applied.keys() >= {"radio", "link", "config_revision"} and plan.keys() >= {
            "radio",
            "link",
        }:
            configurations[role] = _exchange(
                exchanges,
                role,
                "config.set",
                args={key: plan[key] for key in ("radio", "link")},
                result=applied,
            )
        summary = (record.get("summaries") or {}).get(role)
        summaries.append(
            _exchange(exchanges, role, "run.summary", result=summary) if summary else None
        )
        retired = ((record.get("cleanup") or {}).get("retired_data_artifacts") or {}).get(
            role
        ) or {}
        artifact = retired.get("artifact_id")
        deletions.append(
            _exchange(
                exchanges,
                role,
                "artifact.delete",
                args={"artifact_id": artifact},
                result={"artifact_id": artifact, "deleted": True},
            )
            if artifact and retired.get("confirmed") is True
            else None
        )
    sender = record.get("sender")
    sender_revision = (applied_settings.get(sender) or {}).get("config_revision")
    started = (
        _exchange(exchanges, sender, "run.start", args={"config_revision": sender_revision})
        if sender_revision is not None
        else None
    )
    run_start = started["request_ns"] if started else None
    summary_start = _paired_first(summaries)
    retirement_start = _paired_first(deletions)
    readback = summary_start["request_ns"] if summary_start else None
    cleanup = retirement_start["request_ns"] if retirement_start else None
    phases = {
        "setup": _host_phase(
            start,
            run_start,
            start_boundary="host_transaction.start_ns",
            end_boundary="sender run.start request",
        ),
        "run_wait": _host_phase(
            run_start,
            readback,
            start_boundary="sender run.start request",
            end_boundary="first terminal run.summary request",
        ),
        "readback_and_reconciliation": _host_phase(
            readback if set(result["verified_readbacks"]) == {"A", "B"} else None,
            cleanup,
            start_boundary="first terminal run.summary request",
            end_boundary="first verified owned artifact.delete request",
        ),
        "cleanup_and_fingerprinting": _host_phase(
            cleanup,
            end,
            start_boundary="first verified owned artifact.delete request",
            end_boundary="host_transaction.end_ns",
        ),
    }
    result.update(
        wire_observation={"status": "verified", "sha256": record["wire_sha256"]},
        configuration_exchanges=configurations,
        boundaries={
            "sender_start": started,
            "first_terminal_summary": summary_start,
            "first_artifact_retirement": retirement_start,
        },
        phases=phases,
        command_capture_basis="Host request-to-reply capture includes transport and processing",
        partition_complete=all(phase["duration_ns"] is not None for phase in phases.values()),
    )
    return result


def message_observation(record, request, *, host_trace=None):
    owned = _owned_observation(record, request)
    if owned is None:
        return None
    evidence, expected, accounting = owned
    controlled = isinstance(request, LabRadioRunRequest)
    if controlled != bool(record.get("lab")):
        return None
    if controlled and record["lab"].get("injection") != request.injection.model_dump():
        return None
    fault = fault_accounting.assess(record, expected) if controlled else None
    if fault and fault["outcome"] != "pass":
        return None
    rows = _frame_attempts(record, request)
    if accounting["data_retries"] != int(controlled) or not rows:
        return None
    sender = record["sender"]
    window = accounting["sender_transfer_window"]
    first_tx, last_tx = window["first_tx_command_us"], window["last_tx_done_us"]
    if window["duration_us"] is None:
        return None
    acks = [
        event
        for event in record["events"]
        if event["role"] == sender
        and event["name"] == "ack.result"
        and event["data"]["status"] == "received"
    ]
    if len(acks) != accounting["valid_ack_observations"]:
        return None
    last_ack = max((event["uptime_us"] for event in acks), default=None)
    if last_ack is not None and last_ack < last_tx:
        return None
    model = preview(KnownDataPlan(radio=request.radio, link=request.link, spec=request.plan().spec))
    timing = model["timing"]
    budget = timing["budget"]
    drain = budget["drain_us"]
    nominal_sender = timing["nominal_duration_us"] - drain
    worst_sender = timing["worst_case_duration_us"] - drain
    retry_frames = [
        frame for frame in rows if frame["frame_type"] == "data" and frame["attempt_index"] > 1
    ]
    if len(retry_frames) != accounting["data_retries"]:
        return None
    predicted_with_retries = nominal_sender + sum(
        frame["predicted_airtime_us"] + budget["ack_timeout_us"] + request.link.guard_us + 10000
        for frame in retry_frames
    )
    completion = last_ack if last_ack is not None else last_tx
    observed_us = completion - first_tx
    host = host_transaction_observation(record, host_trace)
    return {
        **evidence,
        "security": request.security,
        "fragmentation": model["fragmentation"],
        "frame_attempts": rows,
        "modeled_nominal_run_us": timing["nominal_duration_us"],
        "modeled_nominal_sender_us": nominal_sender,
        "modeled_worst_case_run_us": timing["worst_case_duration_us"],
        "modeled_worst_case_sender_us": worst_sender,
        "modeled_sender_with_observed_retries_us": predicted_with_retries,
        "attempt_conditioned_residual_us": observed_us - predicted_with_retries,
        "modeled_frame_airtime_total_us": sum(frame["predicted_airtime_us"] for frame in rows),
        "modeled_budget_components": budget,
        "modeled_budget_fits_requested_timeout": timing["fits_selected_duration"],
        "observed_sender_completion_us": observed_us,
        "observed_sender_scope": (
            "same sender boot, first DATA TX command through final TX done or accepted ACK event"
        ),
        "comparison_scope": (
            "provisional sender completion budget; physical timing uncertainty unavailable"
        ),
        "whole_transaction_ns": host["observed_ns"],
        "whole_transaction_scope": (record.get("host_transaction") or {}).get("scope"),
        "whole_transaction_comparison": f"Unavailable. {host['prediction_blocker']}",
        "host_transaction_observation": host,
        "first_tx_command_us": first_tx,
        "last_tx_done_us": last_tx,
        "last_accepted_ack_event_us": last_ack,
        "original_data_frames": accounting["data_originals"],
        "data_attempts": accounting["data_attempts"],
        "data_retries": accounting["data_retries"],
        "confirmed_ack_transmissions": accounting["ack_transmissions"],
        "accepted_ack_observations": len(acks),
        "controlled_retry_checks": fault["checks"] if fault else [],
        "injected_extra_frames": sum(event["name"] == "fault.tx" for event in record["events"]),
        "within_expanded_budget": timing["fits_selected_duration"] and observed_us <= worst_sender,
        "physical_agreement_assessed": False,
    }


def message_result(rows, requested):
    """Summarize only one complete cohort with unchanged physical bindings."""
    contained = sum(row["within_expanded_budget"] for row in rows)
    complete = _same_cohort(rows, requested)
    return {
        "requested_messages": requested,
        "matched_measurements": len(rows),
        "contained_in_budget": contained,
        "observation_cohort_verified": complete,
        "all_within_expanded_budget": complete and contained == requested,
        "host_transactions_observed": sum(
            row.get("whole_transaction_ns") is not None for row in rows
        ),
        "host_transaction_partitions_observed": sum(
            bool((row.get("host_transaction_observation") or {}).get("partition_complete"))
            for row in rows
        ),
        "whole_transaction_assessment": "unavailable",
        "physical_agreement_assessed": False,
        "timing_uncertainty": _uncertainty(),
    }


def message_host_timing_result(run, case, members):
    """Assess C3 from the verified host members and their exact sender model points."""
    requested = case["message_count"]
    verified = [member for member in members if member["whole"] is not None]
    sessions = {member["session_id"] for member in verified}
    complete = (
        len(verified) == len(members) == len(sessions) == requested
        and [member["child_run_id"] for member in members] == case["run_ids"]
    )
    comparisons = [
        comparison
        for member in verified
        for comparison in (*member["phases"].values(), member["whole"])
    ]
    nominal = _timing_check(
        comparisons, complete, "nominal_assessment", "within_tolerance", "discrepancy"
    )
    budget = _timing_check(
        comparisons, complete, "budget_containment", "within_budget", "exceeds_budget"
    )
    whole = (
        "discrepancy"
        if "fail" in (nominal, budget)
        else "within_declared_bounds"
        if nominal == budget == "pass"
        else "inconclusive"
        if verified
        else "unavailable"
    )
    sender = _matched_sender_budget(run, case, verified)
    if whole == "discrepancy":
        assessment = "fail"
        reason = (
            "A verified host phase or whole transaction exceeded a declared tolerance or budget"
        )
    elif whole == "within_declared_bounds" and sender:
        assessment, reason = "pass", None
    elif not complete:
        assessment, reason = (
            "inconclusive",
            "The exact C3 cohort lacks complete verified host timing",
        )
    elif whole == "inconclusive":
        assessment, reason = "inconclusive", "Host capture uncertainty overlaps a declared bound"
    else:
        assessment, reason = (
            "inconclusive",
            "The matched sender model cohort does not verify budget containment",
        )

    return {
        "outcome": assessment,
        "reason": reason,
        "status": whole,
        "requested_members": requested,
        "verified_members": len(verified),
        "member_receipts": [
            {
                "child_run_id": member["child_run_id"],
                "session_id": member["session_id"],
                "wire_sha256": member["capture"]["wire_sha256"],
                "declaration_sha256": member["declaration_sha256"],
            }
            for member in verified
        ],
        "assertions": {
            "matched_message_evidence_and_budget_containment": "pass" if sender else "inconclusive",
            "matched_host_nominal_agreement": nominal,
            "matched_host_expanded_budget_containment": budget,
            "matched_whole_transaction_comparison": (
                "fail"
                if whole == "discrepancy"
                else "pass"
                if whole == "within_declared_bounds"
                else "inconclusive"
            ),
        },
        "hardware_qualified": False,
    }


def _timing_check(comparisons, complete, field, passing, failing):
    outcomes = {row[field] for row in comparisons}
    if failing in outcomes:
        return "fail"
    return "pass" if complete and outcomes == {passing} else "inconclusive"


def _matched_sender_budget(run, case, members):
    measurements = case["measurements"]
    if not (
        measurements.get("observation_cohort_verified") is True
        and measurements.get("all_within_expanded_budget") is True
        and measurements.get("matched_measurements") == case["message_count"]
    ):
        return False
    points = [
        point
        for point in (run.get("model_comparison") or {}).get("points", ())
        if point["case_id"] == case["id"] and point["basis"] == "sender_completion"
    ]
    if len(points) != case["message_count"]:
        return False
    by_child = {point["child_run_id"]: point for point in points}
    if set(by_child) != set(case["run_ids"]) or not all(
        point.get("profile_matched") is True and point.get("within_expanded_budget") is True
        for point in points
    ):
        return False
    return all(
        by_child[member["child_run_id"]]["recorded_wire_sha256"] == member["capture"]["wire_sha256"]
        and by_child[member["child_run_id"]]["session_id"] == member["session_id"]
        for member in members
    )


def timing_target(run, case, radio, identifier):
    """Recover a single completed C2 target from the archived transaction and wire."""
    from .integration_matrices import MatrixRequest
    from .local_voice_instrument import _utc
    from .procedure_radio_archives import _has_saved_wire

    if (
        run.get("catalog_id") != "MODEL-01"
        or not run.get("finished_at")
        or case.get("group") != "C2"
        or case.get("driver") != "model_frame"
        or case.get("cleanup_verified") is not True
        or not case.get("run_ids")
        or len(case["run_ids"]) > 10
        or [item for item in run["cases"] if item["id"] == case["id"]] != [case]
        or case["run_ids"].count(identifier) != 1
        or sum(item.get("run_ids", []).count(identifier) for item in run["cases"]) != 1
    ):
        raise ValueError("Select a uniquely owned, cleaned up MODEL-01 C2 frame child")
    record = radio.get(identifier)
    request = link_request(
        MatrixRequest.model_validate(run["request"]), case, case["run_ids"].index(identifier)
    )
    reference = reference_result(case)
    if not (
        record["id"] == identifier
        and record["status"] == "completed"
        and record.get("cleanup", {}).get("confirmed") is True
        and _utc(run["created_at"])
        <= _utc(record["created_at"])
        <= _utc(record["finished_at"])
        <= _utc(run["finished_at"])
        and record["physical_bindings"] == run.get("physical_bindings")
        and reference["passed"]
        and all(
            (case.get("measurements") or {}).get(key) == reference[key]
            for key in ("model_version", "reference_airtime_us", "reference_ldro")
        )
        and _has_saved_wire("MODEL-01", record)
    ):
        raise ValueError("The current frame, model domain, node bindings or wire receipt differ")
    sample = frame_observation(record, request, reference)
    if sample is None:
        raise ValueError("The exact isolated frame observation could not be verified")
    points = [
        row
        for row in (run.get("model_comparison") or {}).get("points", [])
        if row.get("basis") == "isolated_frame" and row.get("child_run_id") == identifier
    ]
    if len(points) != 1 or any(
        points[0].get(key) != value
        for key, value in {
            "case_id": case["id"],
            "session_id": sample["session_id"],
            "frame_bytes": sample["frame_bytes"],
            "source_sha256": sample["source_sha256"],
            "recorded_wire_sha256": sample["recorded_wire_sha256"],
            "predicted_us": reference["calculated_airtime_us"],
            "measured_us": sample["tx_command_to_done_us"],
        }.items()
    ):
        raise ValueError("The frame differs from its case's retained measured comparison point")
    archive_events = iter(record["events"])
    with radio.content(identifier, "wire").open("rb") as stream:
        for line in stream:
            wire = json.loads(line)
            if wire["direction"] == "node_event" and {
                "role": wire["role"],
                **wire["record"],
            } != next(archive_events, None):
                raise ValueError("Retained child events differ from the hashed wire trace")
    if next(archive_events, None) is not None:
        raise ValueError("An observed child event is absent from the hashed wire trace")
    expected = known_data(request.source_seed, 1, request.message_bytes)
    for kind in ("source", "recovered"):
        with radio.content(identifier, kind).open("rb") as stream:
            if stream.read(len(expected) + 1) != expected:
                raise ValueError("Source or recovered bytes differ from the expected frame")
    attempt = sample["frame_attempts"][0]
    role = record["sender"]
    return {
        "target": {
            "run_id": run["id"],
            "case_id": case["id"],
            "child_run_id": identifier,
            "session_id": record["session_id"],
            "sender_binding": record["physical_bindings"][role],
            "receiver_binding": record["physical_bindings"][record["receiver"]],
            "direction": case["direction"],
            "security": case["security"],
            "config_revision": record["applied_settings"][role]["config_revision"],
            "header_bytes": attempt["header_bytes"],
            "body_bytes": attempt["body_bytes"],
            "tag_bytes": attempt["tag_bytes"],
            "applied_radio": record["applied_settings"][role]["radio"],
            "recorded_wire_sha256": record["wire_sha256"],
            "source_sha256": sample["source_sha256"],
            "event_seq": attempt["event_seq"],
            "frame_seq": attempt["frame_seq"],
            "frame_bytes": attempt["frame_bytes"],
            "frame_wire_sha256": attempt["wire_sha256"],
        },
        "child_start_utc": record["created_at"],
        "child_end_utc": record["finished_at"],
        "tx_command_us": attempt["tx_command_us"],
        "tx_done_us": attempt["tx_done_us"],
        "predicted_airtime_us": reference["calculated_airtime_us"],
        "model_version": reference["model_version"],
    }


def with_timing_evidence(comparison, receipts):
    """Project checked sidecars alongside their original proxy points, without changing the run."""
    points = deepcopy(comparison["points"])
    isolated = {row["child_run_id"]: row for row in points if row["basis"] == "isolated_frame"}
    seen, assessed, exclusions = set(), set(), []
    outcomes = Counter()
    for receipt in receipts:
        if receipt.get("status") == "unavailable":
            exclusions.append(
                {"child_run_id": receipt.get("child_run_id"), "reason": receipt["reason"]}
            )
            continue
        target = receipt["target"]
        child = target["child_run_id"]
        prior = isolated.get(child)
        key = (child, receipt["basis"])
        if (
            prior is None
            or key in seen
            or any(
                prior.get(field) != target[field]
                for field in (
                    "case_id",
                    "frame_bytes",
                    "recorded_wire_sha256",
                    "source_sha256",
                    "session_id",
                )
            )
            or prior["predicted_us"] != receipt["predicted_us"]
        ):
            exclusions.append(
                {"child_run_id": child, "reason": "No unique matching saved frame comparison"}
            )
            continue
        seen.add(key)
        assessed.add(child)
        outcomes[receipt["status"]] += 1
        declaration = receipt["declaration"]
        points.append(
            {
                **prior,
                "basis": "isolated_frame_on_air"
                if receipt["on_air_markers_observed"]
                else "isolated_frame_bounded_proxy",
                "measured_us": receipt["observed_ns"] / 1000,
                "residual_us": receipt["residual_ns"] / 1000,
                "timing_basis": f"{receipt['start_marker']} through {receipt['end_marker']}",
                "timing_uncertainty_us": declaration["calibration"]["uncertainty_us"],
                "comparison_scope": "frame-specific imported timing evidence",
                "timing_assessment": receipt["status"],
                "capture_id": receipt["capture_id"],
                "instrument_id": receipt["instrument_id"],
                "declaration_id": declaration["declaration_id"],
                "trace_sha256": receipt["trace_sha256"],
                "marker_csv_sha256": receipt["marker_csv_sha256"],
                "tolerance_us": declaration["tolerance_us"],
                "residual_lower_ns": receipt["residual_interval_ns"][0],
                "residual_upper_ns": receipt["residual_interval_ns"][1],
            }
        )
    return {
        **comparison,
        "points": points,
        "timing_evidence_summary": {
            "isolated_frames": len(isolated),
            "frames_with_evidence": len(assessed),
            "frames_without_evidence": len(isolated) - len(assessed),
            "exclusions": exclusions,
            "within_tolerance": outcomes["within_tolerance"],
            "discrepancies": outcomes["discrepancy"],
            "inconclusive": outcomes["inconclusive"],
            "model_qualified_preview_blocked": bool(outcomes["discrepancy"]),
        },
    }
