"""Seal one host capture epoch and attribute a saved RF child to its node clocks."""

import base64
import hashlib
import json
from bisect import bisect_right
from fractions import Fraction
from math import ceil, floor
from typing import Literal

from pydantic import Field, ValidationError

from . import clock_analysis as clock
from .clock_rf_evidence import project_known_data, radio_clock_context
from .control_v2 import UUID
from .experiments_v2 import SHA256
from .live_clock import ClockContext, LiveClockCollector, Role, VoiceObservation
from .models import StrictModel
from .source_protocol_v2 import POLICY, Status
from .v2 import Counter, Identifier, unique_object

# Includes base64 overhead for the instrument file, raw edges and retained observations.
MAX_ARCHIVE_BYTES = 8 * 1024 * 1024
MAX_INSTRUMENT_BYTES = 4 * 1024 * 1024
_FORMAT = "time02_saved_acquisition_v1"


class _Binding(StrictModel):
    role: Role
    device_id: Identifier
    boot_id: Identifier
    connection_id: UUID


class _Invalidation(StrictModel):
    reason: Identifier
    role: Role | None = None
    context: ClockContext | None = None
    identity: clock.ClockIdentity | None = None
    edge: clock.Edge | None = None
    last_pulse_index: Counter | None = None
    local_us: Counter | None = None
    age_us: Counter | None = None
    uncertainty_us: Counter | None = None


class _Observation(StrictModel):
    kind: Literal["rf", "voice"]
    context: ClockContext
    calibration_id: UUID
    raw: clock.Observation | VoiceObservation
    valid: bool
    reason: Identifier | None


class _Acquisition(StrictModel):
    context: ClockContext
    bindings: dict[Role, _Binding]
    capture: clock.ClockEvidence
    capture_sha256: SHA256
    state: Literal["collecting", "waiting_for_pair", "ready", "invalid", "expired"]
    invalidation: _Invalidation | None
    observations: list[_Observation] = Field(max_length=clock.MAX_OBSERVATIONS)
    instrument_base64: str = Field(max_length=4 * ((MAX_INSTRUMENT_BYTES + 2) // 3))


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _validate(payload):
    try:
        data = _Acquisition.model_validate(payload)
    except ValidationError:
        raise ValueError("Malformed saved acquisition fields") from None
    if set(data.bindings) != {"A", "B"}:
        raise ValueError("Both capture connection bindings are required")
    if data.bindings["A"].connection_id == data.bindings["B"].connection_id:
        raise ValueError("Capture requires distinct connections")
    for role, binding in data.bindings.items():
        identity = getattr(data.capture, role.lower()).identity
        if (binding.role, binding.device_id, binding.boot_id) != (
            role,
            identity.device_id,
            identity.boot_id,
        ):
            raise ValueError("Capture identity differs from its connection binding")
    capture_bytes = _canonical(data.capture.model_dump(exclude={"observations"}))
    if (
        data.capture.observations
        or len(capture_bytes) > clock.MAX_EVIDENCE_BYTES
        or _sha(capture_bytes) != data.capture_sha256
    ):
        raise ValueError("Invalid raw capture or capture SHA-256")
    for row in data.observations:
        if (
            (row.kind == "rf") != isinstance(row.raw, clock.Observation)
            or row.calibration_id != data.capture.calibration_id
            or row.valid != (row.reason is None)
            or (row.valid and row.context != data.context)
        ):
            raise ValueError("Inconsistent recorded observation")
    failure = data.invalidation
    if (failure is not None) != (data.state in {"invalid", "expired"}) or (
        failure and (data.state == "expired") != (failure.reason == "calibration_expired")
    ):
        raise ValueError("Inconsistent capture invalidation")
    try:
        instrument = base64.b64decode(data.instrument_base64, validate=True)
    except (ValueError, UnicodeError):
        raise ValueError("Invalid instrument evidence encoding") from None
    bounds = data.capture.capture_bounds
    if (
        len(instrument) > MAX_INSTRUMENT_BYTES
        or base64.b64encode(instrument).decode() != data.instrument_base64
        or bool(instrument) != (bounds is not None)
        or (bounds is not None and _sha(instrument) != bounds.evidence_sha256)
    ):
        raise ValueError("Instrument bytes differ from the capture bounds evidence")
    return data


def seal_acquisition(
    collector: LiveClockCollector, capture_bindings: dict, instrument_evidence: bytes
) -> bytes:
    """Bundle the capture owner's original bindings and the file used for the declared bounds."""
    if (
        not isinstance(instrument_evidence, bytes)
        or len(instrument_evidence) > MAX_INSTRUMENT_BYTES
    ):
        raise ValueError("Invalid instrument evidence size")
    snapshot = collector.snapshot()
    payload = {
        "context": snapshot["context"],
        "bindings": capture_bindings,
        "capture": snapshot["raw_capture"],
        "capture_sha256": snapshot["canonical_capture_sha256"],
        "state": snapshot["state"],
        "invalidation": snapshot["invalidation"],
        "observations": [
            {
                key: row[key]
                for key in ("kind", "context", "calibration_id", "raw", "valid", "reason")
            }
            for row in snapshot["observations"]
        ],
        "instrument_base64": base64.b64encode(instrument_evidence).decode(),
    }
    _validate(payload)
    raw = _canonical(
        {"format": _FORMAT, "payload": payload, "payload_sha256": _sha(_canonical(payload))}
    )
    if len(raw) > MAX_ARCHIVE_BYTES:
        raise ValueError("Saved acquisition exceeds archive size limit")
    return raw


def _open(raw, expected):
    if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_ARCHIVE_BYTES:
        raise ValueError("Invalid saved acquisition size")
    if expected is not None and expected != _sha(raw):
        raise ValueError("Saved acquisition differs from expected archive SHA-256")
    try:
        bundle = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object)
        if (
            not isinstance(bundle, dict)
            or set(bundle) != {"format", "payload", "payload_sha256"}
            or bundle["format"] != _FORMAT
            or _sha(_canonical(bundle["payload"])) != bundle["payload_sha256"]
        ):
            raise ValueError
        return _validate(bundle["payload"])
    except (RecursionError, UnicodeError, ValueError) as exc:
        raise ValueError("Invalid saved acquisition archive") from exc


def _restore(data):
    """Replay raw edges through the collector. A recorded terminal loss stays terminal."""
    seed = data.capture.model_copy(deep=True)
    seed.a.edges, seed.b.edges = [], []
    collector = LiveClockCollector(data.context, seed)
    captures = (("A", data.capture.a), ("B", data.capture.b))
    for index in range(max(len(c.edges) for _, c in captures)):
        for role, capture in captures:
            if index < len(capture.edges):
                collector.add_edge(data.context, role, capture.identity, capture.edges[index])
    snapshot = collector.snapshot()
    if data.invalidation:
        # Either role may already have delivered a longer tail when the first failure arrived.
        # Keep both original streams and the rejected edge/event, with no eligible projection.
        if (
            snapshot["invalidation"]
            and snapshot["invalidation"]["reason"] != data.invalidation.reason
        ):
            raise ValueError("Recorded invalidation contradicts the paired capture")
        collector.invalidate(data.invalidation.reason)
    elif (
        collector.state != data.state or snapshot["canonical_capture_sha256"] != data.capture_sha256
    ):
        raise ValueError("Recorded epoch state contradicts the replayed capture")
    return collector


def _run_issue(record, data):
    try:
        if radio_clock_context(record) != data.context:
            return "run_session_or_configuration_changed"
        for role, binding in data.bindings.items():
            if record["physical_bindings"][role] != binding.model_dump():
                return "capture_connection_binding_changed"
            identity = record["identities"][role]
            if (identity["device_id"], identity["boot_id"]) != (binding.device_id, binding.boot_id):
                return "device_boot_or_capture_changed"
        if record.get("status") != "completed":
            return "incomplete_saved_radio_run"
        if (record.get("cleanup") or {}).get("confirmed") is not True:
            return "missing_saved_run_cleanup"
    except (AttributeError, KeyError, TypeError, ValueError):
        return "missing_run_context_or_binding"
    if data.invalidation:
        return data.invalidation.reason
    if data.state == "waiting_for_pair":
        return "unpaired_capture_edges_at_seal"
    if data.state != "ready":
        return "incorrect_pulse_count"
    return None


def _open_for_radio(record, raw, expected_archive_sha256):
    data = _open(raw, expected_archive_sha256)
    collector = _restore(data)
    issue = _run_issue(record, data)
    return data, collector, issue


def project_saved_acquisition(
    record: dict, raw: bytes, *, expected_archive_sha256: str | None = None
) -> dict:
    """Project saved node event phases with bounds linked to the supplied instrument file."""
    data, collector, issue = _open_for_radio(record, raw, expected_archive_sha256)
    if issue:
        collector.invalidate(issue)
    # Restore the epoch's observation budget and duplicate checks using the existing projector.
    # A frame excluded at collection must remain excluded even if later edges filled its window.
    original_exclusions = {}
    for row in data.observations:
        if row.kind == "rf":
            collector.project_frame(row.context, row.raw)
            if not row.valid:
                original_exclusions[row.raw.frame_id] = row.reason
        else:
            collector.project_voice(row.context, row.raw)
    radio = project_known_data(record, collector)
    for row in radio["observations"]:
        projection = row["projection"]
        prior_reason = original_exclusions.get(projection.get("frame_id"))
        if projection["valid"] and prior_reason:
            row["projection"] = {
                "valid": False,
                "reason": prior_reason,
                "uncertainty_us": None,
                "tx_command_to_rx_done_us": None,
                "tx_command_to_application_accept_us": None,
            }
            radio["valid_rx_intervals"] -= 1
            radio["valid_application_intervals"] -= (
                projection["tx_command_to_application_accept_us"] is not None
            )
    issue = issue or radio["reason"] or radio.get("source_scope_reason")
    if not issue and not radio["valid_rx_intervals"]:
        reasons = {row["projection"]["reason"] for row in radio["observations"]}
        issue = reasons.pop() if len(reasons) == 1 else "no_eligible_rf_observations"
    snapshot = collector.snapshot()
    return {
        "evidence_source": "saved_acquisition",
        "hardware_validated": False,
        "archive_sha256": _sha(raw),
        "capture_sha256": data.capture_sha256,
        "instrument_evidence_sha256": data.capture.capture_bounds.evidence_sha256
        if data.capture.capture_bounds
        else None,
        "context": data.context.model_dump(),
        "capture_bindings": {k: v.model_dump() for k, v in data.bindings.items()},
        "capture_state": data.state,
        "instrument_evidence_assessment": "file_hash_matches_declared_bounds"
        if data.capture.capture_bounds
        else "missing",
        "invalidation": data.invalidation.model_dump(exclude_none=True)
        if data.invalidation
        else None,
        "raw_capture": data.capture.model_dump(exclude={"observations"}),
        "recorded_observations": [v.model_dump() for v in data.observations],
        "mapping_updates": snapshot["mapping_updates"],
        "coverage_gaps": snapshot["coverage_gaps"],
        "reason": issue,
        "radio_timing": radio,
    }


class _WindowUnavailable(ValueError):
    pass


def _window_times(record, source, timing):
    spec = record["plan"]["spec"]
    sender, receiver = record["sender"], record["receiver"]
    start, end = POLICY["assessment_interval_us"]
    if (
        spec["source"] != "fixed_rate_encoded"
        or spec.get("catalog_id") != "VOICE-03"
        or spec.get("security") != "aes128_gcm"
        or spec.get("source_duration_ms") != 60_000
        or spec.get("max_duration_ms") != 90_000
        or any(field in record for field in ("wire_run_id", "message_id", "numbered_count"))
        or spec["direction"] != f"{sender}_TO_{receiver}"
        or {sender, receiver} != {"A", "B"}
        or spec["message_bytes"] != POLICY["message_bytes"]
        or spec["message_count"] != 20
        or source.phase != 3
        or source.production_end_us != source.started_us + end
        or not 0
        <= source.drain_deadline_us - source.production_end_us
        <= POLICY["maximum_drain_us"]
    ):
        raise _WindowUnavailable("not_a_completed_fixed_rate_source_window")
    rows = timing["eventual_deliveries"]
    sender_end, receiver_end = (
        timing[f"{role}_terminal_uptime_us"] for role in ("sender", "receiver")
    )
    if (
        not source.production_end_us <= sender_end
        or type(receiver_end) is not int
        or receiver_end <= 0
        or not isinstance(rows, list)
        or not 0 <= len(rows) <= spec["message_count"]
    ):
        raise _WindowUnavailable("invalid_terminal_or_delivery_inventory")
    ids = set()
    last = 0
    for row in rows:
        identity, local = row["message_id"], row["receiver_uptime_us"]
        if (
            type(identity) is not int
            or not 1 <= identity <= spec["message_count"]
            or identity in ids
            or type(local) is not int
            or not last <= local <= receiver_end
        ):
            raise _WindowUnavailable("invalid_receiver_delivery_observation")
        ids.add(identity)
        last = local
    return (
        sender,
        receiver,
        {
            "production_start_us": source.started_us,
            "assessment_start_us": source.started_us + start,
            "assessment_end_us": source.production_end_us,
            "sender_drain_terminal_us": sender_end,
            "source_drain_deadline_us": source.drain_deadline_us,
            "receiver_terminal_us": receiver_end,
        },
    )


def _map_local(capture, maps, ticks, role, local_us):
    index = bisect_right(ticks[role], local_us) - 1
    if index < 0:
        raise _WindowUnavailable("sample_precedes_calibration_update")
    mapping = maps[index]
    if mapping["reason"]:
        raise _WindowUnavailable(mapping["reason"])
    scale = Fraction(*mapping["scale"])
    offset = Fraction(*mapping["offset_us"])
    if scale <= 0:
        raise _WindowUnavailable("invalid_rolling_map_scale")
    ref = clock.reference_time(role, local_us, scale, offset)
    if ref < mapping["reference_update_us"]:
        raise _WindowUnavailable("sample_precedes_calibration_update")
    quality = clock.mapping_quality(capture, mapping, ref)
    if quality["reason"]:
        raise _WindowUnavailable(quality["reason"])
    return ref, scale, offset, mapping["last_pulse_index"], quality["uncertainty_us"]


def _arrival_band(lower, upper, window):
    start, end = window["assessment_start_us"], window["assessment_end_us"]
    drain_end = min(window["sender_drain_terminal_us"], window["source_drain_deadline_us"])
    if upper < window["production_start_us"]:
        raise _WindowUnavailable("mapped_delivery_precedes_source_production")
    if upper < start:
        return "startup"
    if lower >= start and upper < end:
        return "within_sender_window"
    if lower < end:
        return "assessment_boundary_ambiguous"
    if lower >= drain_end:
        return "after_sender_drain"
    if upper < drain_end:
        return "after_window_during_drain"
    return "drain_boundary_ambiguous"


def _arrival_bounds(row, mapped, sender, window):
    reference, scale, offset, pulse, uncertainty = mapped
    sender_value = reference if sender == "A" else (reference - offset) / scale
    if sender == "B":
        uncertainty = ceil(Fraction(uncertainty) / scale)
    if uncertainty > clock.MAX_UNCERTAINTY_US:
        raise _WindowUnavailable("uncertainty_exceeds_sender_clock_limit")
    lower, upper = floor(sender_value - uncertainty), ceil(sender_value + uncertainty)
    return {
        **row,
        "estimated_sender_uptime_us": float(sender_value),
        "sender_uptime_lower_us": lower,
        "sender_uptime_upper_us": upper,
        "uncertainty_us": uncertainty,
        "calibration_update_pulse_index": pulse,
        "classification": _arrival_band(lower, upper, window),
    }


def _delivery_bounds(arrivals, window):
    window_us = window["assessment_end_us"] - window["assessment_start_us"]
    minimum = sum(row["classification"] == "within_sender_window" for row in arrivals)
    maximum = minimum + sum(
        row["classification"] == "assessment_boundary_ambiguous" for row in arrivals
    )
    width = POLICY["message_bytes"]
    byte_bounds = (minimum * width, maximum * width)
    rates = tuple(length * 8 * 1_000_000 / window_us for length in byte_bounds)
    return {
        "assessment_duration_us": window_us,
        "eventual_verified_messages": len(arrivals),
        "messages_lower": minimum,
        "messages_upper": maximum,
        "useful_bytes_lower": byte_bounds[0],
        "useful_bytes_upper": byte_bounds[1],
        "rate_lower_bps": rates[0],
        "rate_upper_bps": rates[1],
        "rate_in_sender_window_bps": rates[0] if minimum == maximum else None,
    }


def _verified_window_phase(collector, windows, active_uptime, role, tick):
    capture = collector._evidence
    cadence_end = (
        collector._captures[role].edges[-1].local_us
        + clock.INTERVAL_US
        + capture.pulse_interval_tolerance_us
    )
    if tick > min(active_uptime[role], cadence_end):
        raise _WindowUnavailable("phase_after_last_verified_active_coverage")
    for install, index, (first, last, scale, offset) in reversed(windows):
        # Test ownership in the phase's own clock before applying any cross-clock fit.
        if tick <= install.post_verification_uptime_us[role]:
            continue
        if tick > install.mappings[role].valid_until_us or (
            install.before_replacement_uptime_us
            and tick >= install.before_replacement_uptime_us[role]
        ):
            break
        ref = clock.reference_time(role, tick, scale, offset)
        mapping = collector._windows[index][0]
        if ref < mapping["reference_update_us"]:
            break
        quality = clock.mapping_quality(capture, mapping, ref)
        if quality["reason"]:
            raise _WindowUnavailable(quality["reason"])
        uncertainty = quality["uncertainty_us"]
        reference_error = uncertainty if role == "B" else 0
        if first <= ref - reference_error <= ref + reference_error <= last:
            return ref, scale, offset, install.pulse_index, uncertainty
        break
    raise _WindowUnavailable("phase_outside_verified_installed_mapping")


def _reference_bounds(phase, role):
    ref, _, _, _, uncertainty = phase
    error = uncertainty if role == "B" else 0
    return ref - error, ref + error


def _uncovered_reference_intervals(windows, start, end):
    """List ranges between verified intervals in the A clock, rounded outward."""
    cursor = start
    gaps = []
    for first, last in sorted((window[0], window[1]) for _, _, window in windows):
        if first > end:
            break
        if last < cursor:
            continue
        if cursor < first:
            gaps.append([floor(cursor), ceil(first)])
        cursor = max(cursor, last)
        if cursor >= end:
            break
    if cursor < end:
        gaps.append([floor(cursor), ceil(end)])
    return gaps


def _verified_receiver_arrivals(
    rows, *, collector, windows, active_uptime, receiver, sender, window, allow_clock_order
):
    arrivals = []
    in_window = []
    unresolved = {}
    for index, row in enumerate(rows):
        try:
            mapped = _verified_window_phase(
                collector, windows, active_uptime, receiver, row["receiver_uptime_us"]
            )
        except _WindowUnavailable as exc:
            if not allow_clock_order or str(exc) != "phase_outside_verified_installed_mapping":
                raise _WindowUnavailable(f"message_{row['message_id']}:{exc}") from exc
            unresolved[index] = str(exc)
            arrivals.append(row)
        else:
            try:
                arrival = _arrival_bounds(row, mapped, sender, window)
            except _WindowUnavailable as exc:
                raise _WindowUnavailable(f"message_{row['message_id']}:{exc}") from exc
            arrivals.append(arrival)
            if arrival["classification"] == "within_sender_window":
                in_window.append(arrival)

    # Same-boot receiver ticks preserve event order through a mapping handoff.
    # Two independently mapped in-window arrivals can prove membership for an
    # intervening event without supplying any cross-clock timestamp for it.
    for index, reason in unresolved.items():
        row = arrivals[index]
        tick = row["receiver_uptime_us"]
        before = next(
            (anchor for anchor in reversed(in_window) if anchor["receiver_uptime_us"] < tick), None
        )
        after = next((anchor for anchor in in_window if tick < anchor["receiver_uptime_us"]), None)
        if before is None or after is None:
            raise _WindowUnavailable(f"message_{row['message_id']}:{reason}")
        arrivals[index] = {
            **row,
            "classification": "within_sender_window",
            "classification_basis": "same_receiver_clock_order",
            "bracketing_message_ids": [before["message_id"], after["message_id"]],
            "estimated_sender_uptime_us": None,
            "sender_uptime_lower_us": None,
            "sender_uptime_upper_us": None,
            "uncertainty_us": None,
            "calibration_update_pulse_index": None,
        }
    return arrivals


def project_verified_receiver_window(
    record,
    source,
    timing,
    proof,
    *,
    collector,
    installs,
    active_uptime,
    verified_window,
    allow_clock_order=True,
):
    """Count an exhaustive set of independently retained application deliveries.

    Receiver activity comes from the scoped arm/terminal wire exchange and complete
    inventory. Unmapped arrivals may use independently mapped in-window anchors
    in the same receiver clock. No timestamps are projected through a handoff.
    """
    result = {
        "availability": "unavailable",
        "reason": None,
        "evidence_source": "verified_installed_receiver_window",
        "measurement_basis": "Receiver application completions in the sender assessment window",
        "hardware_validated": False,
        "window": None,
        "arrivals": [],
        "delivery": None,
        "receiver_underflow": None,
        "receiver_queue_occupancy": None,
    }
    try:
        if radio_clock_context(record) != collector._context:
            raise _WindowUnavailable("run_session_or_configuration_changed")
        for role, capture in collector._captures.items():
            identity = record["identities"][role]
            if (identity["device_id"], identity["boot_id"]) != (
                capture.identity.device_id,
                capture.identity.boot_id,
            ):
                raise _WindowUnavailable("device_boot_or_capture_changed")
        sender, receiver, window = _window_times(record, source, timing)
        result["window"] = window
        if (
            proof["receiver_arm_confirmed_before_source_start"] is not True
            or proof["receiver_inventory_complete"] is not True
            or proof["receiver_arm_reply_uptime_us"] > window["receiver_terminal_us"]
            or any(
                row["receiver_uptime_us"] < proof["receiver_arm_reply_uptime_us"]
                for row in timing["eventual_deliveries"]
            )
        ):
            raise _WindowUnavailable("incomplete_or_inconsistent_receiver_inventory")
        windows = []
        for pulse, install in installs.items():
            index = pulse - clock.EXPECTED_PULSES + 1
            verified = verified_window(collector, installs, index)
            if verified is not None and verified[0] <= verified[1]:
                windows.append((install, index, verified))
        phases = {}
        for role, marker in (
            (sender, "assessment_start_us"),
            (sender, "assessment_end_us"),
            (receiver, "receiver_terminal_us"),
        ):
            try:
                phases[marker] = _verified_window_phase(
                    collector, windows, active_uptime, role, window[marker]
                )
            except _WindowUnavailable as exc:
                raise _WindowUnavailable(f"{marker}:{exc}") from exc
        source_end = _reference_bounds(phases["assessment_end_us"], sender)[1]
        terminal = _reference_bounds(phases["receiver_terminal_us"], receiver)[0]
        if terminal < source_end:
            raise _WindowUnavailable("receiver_coverage_ends_before_sender_window")
        source_start = _reference_bounds(phases["assessment_start_us"], sender)[0]
        gaps = _uncovered_reference_intervals(windows, source_start, source_end)
        result["coverage"] = {
            "continuously_calibrated": not gaps,
            "reference_role": "A",
            "uncovered_reference_intervals_us": gaps,
            "endpoint_install_pulse_indexes": {name: phase[3] for name, phase in phases.items()},
            "receiver_inventory_complete": True,
        }
        arrivals = _verified_receiver_arrivals(
            timing["eventual_deliveries"],
            collector=collector,
            windows=windows,
            active_uptime=active_uptime,
            receiver=receiver,
            sender=sender,
            window=window,
            allow_clock_order=allow_clock_order,
        )
    except _WindowUnavailable as exc:
        result["reason"] = str(exc)
        return result
    result.update(
        availability="available",
        arrivals=arrivals,
        delivery=_delivery_bounds(arrivals, window),
    )
    return result


def project_saved_receiver_window(
    record, raw: bytes, source: Status, timing: dict, *, expected_archive_sha256: str
):
    """Project already verified fixed-source application deliveries through a sealed epoch."""
    if not expected_archive_sha256:
        raise ValueError("VOICE-03 timing requires the exact acquisition archive SHA-256")
    data, collector, issue = _open_for_radio(record, raw, expected_archive_sha256)
    snapshot = collector.snapshot()
    result = {
        "availability": "unavailable",
        "reason": issue,
        "evidence_source": "saved_acquisition",
        "measurement_basis": "Receiver application completion projected into sender-local uptime",
        "hardware_validated": False,
        "archive_sha256": _sha(raw),
        "capture_sha256": data.capture_sha256,
        "calibration_id": data.capture.calibration_id,
        "context": data.context.model_dump(),
        "capture_bindings": {role: binding.model_dump() for role, binding in data.bindings.items()},
        "instrument_evidence_sha256": (
            data.capture.capture_bounds.evidence_sha256 if data.capture.capture_bounds else None
        ),
        "window": None,
        "arrivals": [],
        "delivery": None,
        "receiver_underflow": None,
        "receiver_queue_occupancy": None,
    }
    if issue:
        return result
    try:
        sender, receiver, window = _window_times(record, source, timing)
        result["window"] = window
        maps = snapshot["mapping_updates"]
        ticks = {
            role: [edge.local_us for edge in capture.edges[clock.EXPECTED_PULSES - 1 :]]
            for role, capture in (("A", data.capture.a), ("B", data.capture.b))
        }
        phases = [
            _map_local(data.capture, maps, ticks, role, window[phase])
            for role, phase in (
                (sender, "assessment_start_us"),
                (sender, "assessment_end_us"),
                (sender, "sender_drain_terminal_us"),
                (receiver, "receiver_terminal_us"),
            )
        ]
        source_end, terminal = phases[1], phases[3]
        latest_required = source_end[0] + (source_end[4] if sender == "B" else 0)
        earliest_receiver_end = terminal[0] - (terminal[4] if receiver == "B" else 0)
        if earliest_receiver_end < latest_required:
            raise _WindowUnavailable("receiver_coverage_ends_before_sender_window")
        arrivals = []
        for row in timing["eventual_deliveries"]:
            mapped = _map_local(data.capture, maps, ticks, receiver, row["receiver_uptime_us"])
            phases.append(mapped)
            arrivals.append(_arrival_bounds(row, mapped, sender, window))
        pulses = [phase[3] for phase in phases]
        if any(
            min(pulses) < gap["next_update_pulse_index"] <= max(pulses)
            for gap in snapshot["coverage_gaps"]
        ):
            raise _WindowUnavailable("discontinuous_calibration_coverage")
    except _WindowUnavailable as exc:
        result["reason"] = str(exc)
        return result
    except (AttributeError, KeyError, TypeError, ValueError, ZeroDivisionError):
        result["reason"] = "invalid_saved_receiver_timing_inputs"
        return result

    result.update(
        availability="available",
        reason=None,
        arrivals=arrivals,
        delivery=_delivery_bounds(arrivals, window),
    )
    return result


def project_activated_voice(data, observation, *, installs, activations, active_uptime):
    """Project an original VOICE-04 interval through both verified local activation chains."""
    if set(activations) != {"A", "B"} or set(active_uptime) != {"A", "B"}:
        raise ValueError("missing_paired_voice_mapping_activations")
    evidence = data.capture
    obs = VoiceObservation.model_validate(observation)
    sender = obs.sender_role
    receiver = "B" if sender == "A" else "A"
    fits = {
        install.pulse_index: clock.fit_window(evidence, install.pulse_index) for install in installs
    }

    def phase(role, installed, tick):
        if not installed.update_local_us <= tick <= installed.valid_until_us:
            raise ValueError("voice_phase_outside_activated_mapping")
        fitted, scale, offset, problem = fits[installed.pulse_index]
        ref = clock.reference_time(role, tick, scale, offset)
        quality = clock.mapping_quality(evidence, fitted, ref)
        if problem or quality["reason"] or ref < fitted["reference_update_us"]:
            raise ValueError("voice_phase_outside_activated_fit")
        return ref, quality | {"update_pulse_index": installed.pulse_index}

    starts, ends, local_ticks, changes = {}, {}, {}, []
    for role in ("A", "B"):
        rows = activations[role]
        if not installs or len(rows) != len(installs):
            raise ValueError("incomplete_voice_mapping_activations")
        ticks = local_ticks[role] = []
        previous = None
        for install, activation in zip(installs, rows, strict=True):
            tick = activation["activated_local_us"]
            current = install.mappings[role]
            previous_pulse = previous.pulse_index if previous else None
            if (
                activation["pulse_index"] != current.pulse_index
                or activation["previous_pulse_index"] != previous_pulse
                or (ticks and tick <= ticks[-1])
            ):
                raise ValueError("discontinuous_voice_mapping_activation_chain")
            value, quality = phase(role, current, tick)
            if previous is not None:
                prior_value, prior_quality = phase(role, previous, tick)
                delta = abs(value - prior_value)
                bound = quality["uncertainty_us"] + prior_quality["uncertainty_us"]
                if delta > bound:
                    raise ValueError("voice_mapping_transition_outside_combined_bounds")
                changes.append({
                    "role": role,
                    "activated_local_us": tick,
                    "previous_pulse_index": previous.pulse_index,
                    "pulse_index": current.pulse_index,
                    "reference_disagreement_us": float(delta),
                    "combined_bound_us": bound,
                })
            else:
                starts[role] = value + quality["uncertainty_us"]
            ticks.append(tick)
            previous = current
        tick = active_uptime[role]
        if tick < ticks[-1]:
            raise ValueError("voice_active_readback_precedes_last_activation")
        value, quality = phase(role, previous, tick)
        ends[role] = value - quality["uncertainty_us"]

    phases, values = {}, []
    for name, role, original in (
        ("capture_start", sender, obs.capture_start),
        ("playback_completion", receiver, obs.playback_completion),
    ):
        expected = getattr(evidence, role.lower()).identity
        if original is None or original.clock.model_dump() != expected.model_dump():
            raise ValueError("voice_phase_identity_differs_from_activation_chain")
        tick = original.local_us
        index = bisect_right(local_ticks[role], tick) - 1
        if index < 0 or tick > active_uptime[role]:
            raise ValueError("voice_phase_outside_activation_readback")
        value, quality = phase(role, installs[index].mappings[role], tick)
        phases[name] = quality
        values.append(value)
    start, end = values
    start_bound = phases["capture_start"]["uncertainty_us"]
    end_bound = phases["playback_completion"]["uncertainty_us"]
    if (
        start - start_bound < starts[receiver]
        or end + end_bound > ends[sender]
        or end < start
    ):
        raise ValueError("voice_original_interval_outside_paired_activation_coverage")
    # A is the reference domain. The B endpoint is the only affine transformation,
    # and its fit uncertainty already includes both timestamps' quantization.
    return {
        "valid": True,
        "reason": None,
        "capture_start_to_playback_completion_us": float(end - start),
        "uncertainty_us": max(start_bound, end_bound),
        "phases": phases,
        "handoff_review": {
            "status": "verified",
            "firmware_semantics": "activation_receipts_verified",
            "transition_count": len(changes),
            "transitions": changes,
        },
    }
