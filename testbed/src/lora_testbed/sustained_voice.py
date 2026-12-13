"""Fixed-rate voice procedure cases and bound source/archive assessments."""

import io
import json
import sqlite3
from base64 import b64decode
from bisect import bisect_right
from contextlib import closing
from hashlib import sha256
from itertools import pairwise, product
from math import ceil, floor
from uuid import UUID
from zipfile import BadZipFile, ZipFile

from . import clock_analysis, run_protocol_v2, time02_acquisition
from . import voice03_consumer_v1 as consumer
from .campaign_plans import digest
from .clock_rf_evidence import radio_clock_context
from .experiments_v2 import Link, Radio, ldro_enabled
from .rf_events_v2 import SummaryData
from .session_keys import require_public_metadata
from .source_demand_evidence import assess_sender_demand
from .source_protocol_v2 import (
    DEMAND_COMMAND,
    DEMAND_PROFILE,
    DEMAND_UPPER_UNKNOWN,
    POLICY,
    DemandPage,
    DemandQuery,
    Query,
    Report,
    Status,
    check_demand_page,
    demand_schema_digest,
)
from .v2 import unique_object
from .voice_runs import SustainedVoiceRequest
from .workload_assessment import AssessmentRequest, assess_source

GROUPS = {
    "VOICE-03": {
        "C1": "wide_band_unacknowledged",
        "C2": "wide_band_stop_and_wait",
        "C3": "slow_profile_overload_check",
    }
}
_DEMAND_PERIOD_US = 3_000_000
_DEMAND_PLAYOUT_OFFSET_US = 1_500_000
_DEMAND_SLACK_US = 200_000
_DEMAND_SOURCE_QUERY = Query().model_dump()


def _receiver_source_status(raw) -> Status:
    report = Report.model_validate(raw)
    source = report.status
    if (
        source is None
        or report.view != "status"
        or report.offset != 0
        or report.next_offset != 0
        or report.eof is not True
        or report.delivered_message_ids
        or report.archive_artifact_id is not None
        or report.archive_sha256 is not None
        or report.frames
        or report.samples
        or source.phase != 1  # The fixed producer is generating on its original boot.
        or not source.consistent
        or source.started_us <= 0
        or source.production_end_us - source.started_us != POLICY["source_duration_us"]
    ):
        raise ValueError("Missing original live VOICE-03 sender origin")
    return source


def _demand_arm_args(session_id, calibration_id, receiver_origin_us):
    start, end = POLICY["assessment_interval_us"]
    due = (
        receiver_origin_us + elapsed + _DEMAND_PLAYOUT_OFFSET_US
        for elapsed in range(start, end, _DEMAND_PERIOD_US)
    )
    return consumer.ConsumerArmArgs(
        session_id=session_id,
        calibration_id=calibration_id,
        window_start_us=receiver_origin_us + start,
        window_end_us=receiver_origin_us + end,
        deadlines=[
            consumer.ConsumerDeadline(
                message_id=message_id, due_us=tick, latest_us=tick + _DEMAND_SLACK_US
            )
            for message_id, tick in enumerate(due, 1)
        ],
    )


def _demand_reply_scope(arm):
    return arm.model_dump(exclude={"deadlines"}) | {"total_rows": len(arm.deadlines)}


def _nominal_receiver_origin(install, sender, receiver, tick):
    sender_fit, receiver_fit = (install.mappings[role] for role in (sender, receiver))
    if not sender_fit.update_local_us <= tick <= sender_fit.valid_until_us:
        raise ValueError("The selected live fit did not cover the original sender start")
    reference = sender_fit.scale.value() * tick + sender_fit.offset_us.value()
    return ceil((reference - receiver_fit.offset_us.value()) / receiver_fit.scale.value())


async def arm_receiver_demand(radio_service, record, capture):
    """Arm an independent receiver-local demand schedule on the existing RF owner."""
    sender, receiver = record["sender"], record["receiver"]
    if (
        capture.context != radio_clock_context(record)
        or capture.bindings != record["physical_bindings"]
    ):
        raise ValueError("Receiver demand and clock capture have different original owners")
    origin = await radio_service.command(record, sender, "run.source", _DEMAND_SOURCE_QUERY)
    source = _receiver_source_status(origin)
    async with capture._lock:
        ticks = await capture._lookup_pair(capture._last_maps)
        install = next(
            (
                saved
                for saved in reversed(capture._install_history)
                if saved.mappings[sender].update_local_us
                <= source.started_us
                <= saved.mappings[sender].valid_until_us
            ),
            None,
        )
        if install is None or source.started_us > ticks[sender]:
            raise ValueError("The live clock did not cover the original sender start")
        receiver_origin = _nominal_receiver_origin(install, sender, receiver, source.started_us)
        arm = _demand_arm_args(
            record["session_id"], capture.capture.calibration_id, receiver_origin
        )
        if (
            ticks[receiver] >= arm.deadlines[0].due_us
            or arm.window_end_us >= capture.prepared[receiver].deadline_local_us
        ):
            raise ValueError("The receiver schedule is outside its original live clock reservation")
    request = arm.model_dump()
    result = consumer.ConsumerArmResult.model_validate(
        await radio_service.command(record, receiver, consumer.ARM, request)
    )
    if result.model_dump(exclude={"state"}) != _demand_reply_scope(arm):
        raise ValueError("The receiver did not confirm the original demand schedule")
    return {
        "schema_sha256": consumer.schema_digest(),
        "sender_origin": origin,
        "schedule_fit_pulse_index": install.pulse_index,
        "receiver_origin_us": receiver_origin,
        "arm_request": request,
        "arm_result": result.model_dump(),
        "pages": [],
    }


def _check_receiver_demand_page(arm, query, page):
    rows = arm.deadlines[query.offset : query.offset + query.limit]
    if (
        page.state == "active"
        or page.model_dump(include=_demand_reply_scope(arm).keys()) != _demand_reply_scope(arm)
        or page.offset != query.offset
        or page.next_offset != query.offset + len(rows)
        or [row.model_dump(include={"message_id", "due_us", "latest_us"}) for row in page.rows]
        != [deadline.model_dump() for deadline in rows]
    ):
        raise ValueError("Receiver demand readback differs from the original terminal schedule")


async def read_receiver_demand(radio_service, record, *, cleanup=False):
    """Collect the bounded terminal journal before the original protected session closes."""
    proof = record["receiver_demand"]
    arm = consumer.ConsumerArmArgs.model_validate(proof["arm_request"])
    for offset in range(0, len(arm.deadlines), consumer.MAX_PAGE_ROWS):
        query = consumer.ConsumerPageArgs(
            session_id=arm.session_id, offset=offset, limit=consumer.MAX_PAGE_ROWS
        )
        raw = await radio_service.command(
            record, record["receiver"], consumer.PAGE, query.model_dump(), cleanup=cleanup
        )
        proof["pages"].append({"request": query.model_dump(), "result": raw})
        _check_receiver_demand_page(arm, query, consumer.ConsumerPageResult.model_validate(raw))


def _check_receiver_demand_wire(radio_service, radio, proof, checkpoint):
    """Rejoin the demand schedule and journal to the original attributed RF wire."""
    sender, receiver = radio["sender"], radio["receiver"]
    pages = proof["pages"]
    exchanges = [
        (sender, "run.source", _DEMAND_SOURCE_QUERY, proof["sender_origin"]),
        (receiver, consumer.ARM, proof["arm_request"], proof["arm_result"]),
        *[(receiver, consumer.PAGE, page["request"], page["result"]) for page in pages],
    ]
    retained = []
    pending = None
    terminal_us = start_command = None
    started = closed = False
    remaining = checkpoint["wire_prefix_bytes"]
    source = _receiver_source_status(proof["sender_origin"])
    first_due = proof["arm_request"]["deadlines"][0]["due_us"]
    cursor = 0
    limit = 64 * 1024
    with radio_service.content(radio["id"], "wire").open("rb") as stream:
        while remaining:
            line = stream.readline(min(remaining, limit + 1))
            if not line or len(line) > limit or not line.endswith(b"\n"):
                raise ValueError("The receiver demand wire prefix is incomplete")
            remaining -= len(line)
            row = json.loads(line, object_pairs_hook=unique_object)
            record, role, direction = row["record"], row.get("role"), row["direction"]
            name = record.get("name")
            if role == sender and name == "run.start" and direction == "host_to_node":
                start_command = record["command_id"]
            if (
                role == sender
                and direction == "node_to_host"
                and start_command
                and record.get("command_id") == start_command
            ):
                started = record["ok"] is True
            if role == receiver and name == "run.summary" and direction == "node_event":
                terminal_us = record["uptime_us"]
            if role == receiver and name == "session.close" and direction == "host_to_node":
                closed = True
            if direction == "host_to_node" and (
                name in (consumer.ARM, consumer.PAGE)
                or (name == "run.source" and role == sender and cursor == 0)
            ):
                if pending or cursor == len(exchanges):
                    raise ValueError("Duplicate receiver demand wire command")
                expected_role, expected_name, request, _ = exchanges[cursor]
                if (
                    (role, name, record["args"]) != (expected_role, expected_name, request)
                    or record["run_id"] != radio["id"]
                    or record["target_boot_id"] != radio["physical_bindings"][role]["boot_id"]
                    or not started
                    or closed
                    or (name == consumer.PAGE) != (terminal_us is not None)
                ):
                    raise ValueError("Receiver demand command differs from its original scope")
                pending = record
            elif (
                pending
                and direction == "node_to_host"
                and record.get("command_id") == pending["command_id"]
            ):
                expected_role, name, _, result = exchanges[cursor]
                binding = radio["physical_bindings"][expected_role]
                if (
                    role != expected_role
                    or record["command_seq"] != pending["command_seq"]
                    or (record["device_id"], record["boot_id"])
                    != (binding["device_id"], binding["boot_id"])
                    or record["ok"] is not True
                    or record["result"] != result
                    or (
                        name == "run.source"
                        and not source.started_us <= record["uptime_us"] < source.production_end_us
                    )
                    or (name == consumer.ARM and record["uptime_us"] >= first_due)
                    or (name == consumer.PAGE and record["uptime_us"] < terminal_us)
                ):
                    raise ValueError("Receiver demand reply differs from its original scope")
                retained.append(
                    {
                        "command_id": record["command_id"],
                        "command_seq": record["command_seq"],
                        "role": role,
                        "node_uptime_us": record["uptime_us"],
                    }
                )
                pending = None
                cursor += 1
    if pending or cursor != len(exchanges):
        raise ValueError("Original receiver demand wire exchanges are incomplete")
    return retained


def _demand_inventory(radio, proof, status, timing):
    """Verify the schedule, pagination, and each observed ready-slot inventory."""
    if proof["schema_sha256"] != consumer.schema_digest():
        raise ValueError("Receiver demand schema digest changed")
    origin = _receiver_source_status(proof["sender_origin"])
    if (origin.started_us, origin.production_end_us, origin.drain_deadline_us) != (
        status.started_us,
        status.production_end_us,
        status.drain_deadline_us,
    ):
        raise ValueError("Live and terminal sender source scopes differ")
    arm = consumer.ConsumerArmArgs.model_validate(proof["arm_request"])
    expected = _demand_arm_args(
        radio["session_id"], arm.calibration_id, proof["receiver_origin_us"]
    )
    confirmed = consumer.ConsumerArmResult.model_validate(proof["arm_result"])
    if arm != expected or confirmed.model_dump(exclude={"state"}) != _demand_reply_scope(arm):
        raise ValueError("Receiver demand scope differs from the fixed producer policy")
    rows = []
    terminal_states = set()
    if not 1 <= len(proof["pages"]) <= ceil(len(arm.deadlines) / consumer.MAX_PAGE_ROWS):
        raise ValueError("Receiver demand terminal page count differs from the original schedule")
    for entry in proof["pages"]:
        query = consumer.ConsumerPageArgs.model_validate(entry["request"])
        page = consumer.ConsumerPageResult.model_validate(entry["result"])
        if (
            query.session_id != arm.session_id
            or query.offset != len(rows)
            or query.limit != consumer.MAX_PAGE_ROWS
        ):
            raise ValueError("Receiver demand terminal pages are out of order")
        _check_receiver_demand_page(arm, query, page)
        rows.extend(page.rows)
        terminal_states.add(page.state)
    if len(rows) != len(arm.deadlines) or len(terminal_states) != 1:
        raise ValueError("Receiver demand terminal journal is incomplete")

    published = timing["eventual_deliveries"]
    digest = radio["plan"]["spec"]["expected_sha256"]
    state = terminal_states.pop()
    consumed, last_tick = 0, 0
    unobserved = False
    for row in rows:
        tick, mask = row.observed_us, row.ready_slots
        if tick is None:
            unobserved = True
        elif unobserved or not last_tick <= tick <= timing["receiver_terminal_uptime_us"]:
            raise ValueError("Receiver demand ticks are outside the original terminal order")
        else:
            last_tick = tick
        if row.result in ("unobserved", "missed_deadline"):
            if (
                mask is not None
                or row.sha256 is not None
                or (tick is None) != (row.result == "unobserved")
            ):
                raise ValueError("An unserved demand cannot supply a queue observation")
            if tick is not None and tick <= row.latest_us:
                raise ValueError("A missed receiver deadline needs a later observed tick")
            if state == "complete" and tick is None:
                raise ValueError("A completed receiver demand journal contains an unobserved slot")
            continue
        if tick is None or mask is None or not row.due_us <= tick <= row.latest_us:
            raise ValueError("Receiver demand read is outside the original local deadline")
        required, allowed = 0, 0
        for item in published:
            bit = 1 << (item["message_id"] - 1)
            if item["receiver_uptime_us"] < tick:
                required |= bit
            if item["receiver_uptime_us"] <= tick:
                allowed |= bit
        slot = 1 << (row.message_id - 1)
        if (
            required & ~consumed & ~mask
            or mask & (~allowed | consumed)
            or bool(mask & slot) != (row.result in ("consumed", "invalid_payload"))
            or row.sha256 != (digest if row.result == "consumed" else None)
        ):
            raise ValueError("Receiver demand read disagrees with the original published slots")
        if row.result == "consumed":
            consumed |= slot
    return arm, state, rows


def _activated_reference_bounds(role, tick, mapping, evidence, fits):
    fit, scale, offset, issue = fits[mapping.pulse_index]
    reference = clock_analysis.reference_time(role, tick, scale, offset)
    quality = clock_analysis.mapping_quality(evidence, fit, reference)
    if (
        issue
        or quality["reason"]
        or reference < fit["reference_update_us"]
        or not mapping.update_local_us <= tick <= mapping.valid_until_us
    ):
        raise ValueError("Receiver demand tick is outside the original valid clock fit")
    bound = quality["uncertainty_us"] if role == "B" else 0
    return reference - bound, reference + bound, mapping.pulse_index


def _receiver_activation_bounds(reader, acknowledgements, expected_sha):
    activations = reader.verify_install_activations(acknowledgements, expected_sha256=expected_sha)
    # The archive verifies each activation against the original wire and preceding map.
    evidence = reader._collector._evidence
    installs = reader._companion.installs
    active = reader._companion.active_uptime_us
    if set(activations) != {"A", "B"} or any(
        len(chain) != len(installs) for chain in activations.values()
    ):
        raise ValueError("Receiver demand requires both verified clock activation chains")
    ticks = {role: [row["activated_local_us"] for row in activations[role]] for role in ("A", "B")}
    fits = {fit[0]["last_pulse_index"]: fit for fit in reader._collector._windows}
    for role in ("A", "B"):
        if any(first >= last for first, last in pairwise(ticks[role])):
            raise ValueError("Receiver demand clock activations are out of local order")
        for (before, after), tick in zip(pairwise(installs), ticks[role][1:], strict=True):
            prev_low, prev_high, _ = _activated_reference_bounds(
                role, tick, before.mappings[role], evidence, fits
            )
            next_low, next_high, _ = _activated_reference_bounds(
                role, tick, after.mappings[role], evidence, fits
            )
            if max(prev_low, next_low) > min(prev_high, next_high):
                raise ValueError("Receiver demand clock fits disagree at an original activation")

    def bounds(tick, role):
        index = bisect_right(ticks[role], tick) - 1
        if index < 0 or tick > active[role]:
            raise ValueError("Receiver demand tick is outside the verified activation chain")
        return _activated_reference_bounds(
            role, tick, installs[index].mappings[role], evidence, fits
        )

    return bounds


def _receiver_demand_assessment(reader, acknowledgements, expected_sha, radio, proof, status, rows):
    bounds = _receiver_activation_bounds(reader, acknowledgements, expected_sha)
    sender, receiver = radio["sender"], radio["receiver"]
    chosen = next(
        install
        for install in reader._companion.installs
        if install.pulse_index == proof["schedule_fit_pulse_index"]
    )
    if (
        _nominal_receiver_origin(chosen, sender, receiver, status.started_us)
        != proof["receiver_origin_us"]
    ):
        raise ValueError("The replayed clock fit differs from the original schedule anchor")

    start_offset, _ = POLICY["assessment_interval_us"]
    _, start_upper, _ = bounds(status.started_us + start_offset, sender)
    end_lower, _, _ = bounds(status.production_end_us, sender)
    confirmed_underflows = 0
    demand_rows = []
    for row in rows:
        demand = row.model_dump() | {"in_sender_window": None, "clock_bounds": None}
        demand_rows.append(demand)
        if row.result not in ("consumed", "underflow"):
            continue
        try:
            due_lower, _, _ = bounds(row.due_us, receiver)
            _, latest_upper, _ = bounds(row.latest_us, receiver)
            observed_lower, observed_upper, pulse_index = bounds(row.observed_us, receiver)
        except ValueError:
            continue
        if not (
            start_upper
            <= min(due_lower, observed_lower)
            <= max(latest_upper, observed_upper)
            < end_lower
        ):
            continue
        demand.update(
            in_sender_window=True,
            clock_bounds={
                "reference_role": "A",
                "lower_us": floor(observed_lower),
                "upper_us": ceil(observed_upper),
                "fit_pulse_index": pulse_index,
            },
        )
        confirmed_underflows += row.result == "underflow"
    return demand_rows, confirmed_underflows, bounds


def _activated_receiver_window(radio, source, timing, proof, bounds):
    """Recheck delivery using mappings active at the original node ticks."""
    sender, receiver, window = time02_acquisition._window_times(radio, source, timing)
    rows = timing["eventual_deliveries"]
    if (
        proof["receiver_arm_confirmed_before_source_start"] is not True
        or proof["receiver_inventory_complete"] is not True
        or proof["receiver_arm_reply_uptime_us"] > window["receiver_terminal_us"]
        or any(row["receiver_uptime_us"] < proof["receiver_arm_reply_uptime_us"] for row in rows)
    ):
        raise ValueError("The original receiver was not ready for this delivery inventory")
    bounds(proof["receiver_arm_reply_uptime_us"], receiver)
    production_lower, _, _ = bounds(window["production_start_us"], sender)
    start_lower, start_upper, start_pulse = bounds(window["assessment_start_us"], sender)
    end_lower, end_upper, end_pulse = bounds(window["assessment_end_us"], sender)
    terminal_lower, _, terminal_pulse = bounds(window["receiver_terminal_us"], receiver)
    drain_lower, drain_upper, _ = bounds(
        min(window["sender_drain_terminal_us"], window["source_drain_deadline_us"]), sender
    )
    if terminal_lower < end_upper or start_upper >= end_lower:
        raise ValueError("The verified receiver did not cover the complete sender window")
    bounds_at_start = {
        "start": (start_lower, start_upper),
        "end": (end_lower, end_upper),
        "drain": (drain_lower, drain_upper),
    }
    arrivals = []
    for row in rows:
        lower, upper, pulse = bounds(row["receiver_uptime_us"], receiver)
        if upper < production_lower:
            raise ValueError("An activated receiver delivery preceded source production")
        arrivals.append(
            {
                **row,
                "classification": _classify_activated_arrival(lower, upper, bounds_at_start),
                "classification_basis": "verified_local_clock_activation",
                "calibration_update_pulse_index": pulse,
                "uncertainty_us": ceil((upper - lower) / 2),
                "reference_uptime_lower_us": floor(lower),
                "reference_uptime_upper_us": ceil(upper),
            }
        )
    return {
        "availability": "available",
        "reason": None,
        "evidence_source": "verified_activation_receiver_window",
        "measurement_basis": "Receiver application completions and sender window in the A clock",
        "window": window,
        "arrivals": arrivals,
        "delivery": time02_acquisition._delivery_bounds(arrivals, window),
        "coverage": {
            "continuously_calibrated": True,
            "reference_role": "A",
            "uncovered_reference_intervals_us": [],
            "endpoint_install_pulse_indexes": {
                "assessment_start_us": start_pulse,
                "assessment_end_us": end_pulse,
                "receiver_terminal_us": terminal_pulse,
            },
            "receiver_inventory_complete": True,
        },
    }


def _classify_activated_arrival(lower, upper, window_bounds):
    start_lower, start_upper = window_bounds["start"]
    end_lower, end_upper = window_bounds["end"]
    drain_lower, drain_upper = window_bounds["drain"]
    if upper < start_lower:
        return "startup"
    if lower >= start_upper and upper < end_lower:
        return "within_sender_window"
    if lower < end_upper:
        return "assessment_boundary_ambiguous"
    if lower >= drain_upper:
        return "after_sender_drain"
    if upper < drain_lower:
        return "after_window_during_drain"
    return "drain_boundary_ambiguous"


def cases(request, groups):
    for group, direction, repetition in product(
        groups, request.directions, range(1, request.repetitions + 1)
    ):
        yield {
            "group": group,
            "variant": GROUPS["VOICE-03"][group],
            "repetition": repetition,
            "driver": "sustained_voice",
            "role": direction,
            "direction": direction,
            "reference_id": next(iter(request.voice_reference_ids or ()), None),
            "message_bytes": 1200,
            "message_count": 20,
            "producer_duration_ms": 60_000,
            "drain_cap_ms": 30_000,
            "requested_child_max_duration_ms": 90_000,
            "source_frame_rate_hz": 50,
            "queue_observation_hz": 5,
            "queue_max_bytes": 4800,
            "radio": Radio(
                bandwidth_hz=125_000 if group == "C3" else 500_000,
                spreading_factor=12 if group == "C3" else 7,
            ).model_dump(),
            "link": Link(
                ack_mode="stop_wait" if group == "C2" else "none",
                max_retries=2 if group == "C2" else 0,
            ).model_dump(),
        }


def request_for(case):
    return SustainedVoiceRequest(
        direction=case["direction"],
        reference_id=case["reference_id"],
        radio=Radio.model_validate(case["radio"]),
        link=Link.model_validate(case["link"]),
    )


def blockers(voice, case):
    if not case["reference_id"]:
        return ["Select one saved three-second reference"]
    if voice is None:
        return ["Voice preflight is unavailable"]
    return voice.preflight(request_for(case))["blockers"]


def _owned_roles(voice, radio, sender, receiver):
    bindings = radio["physical_bindings"]
    return (
        set(bindings) == {"A", "B"}
        and bindings == voice["physical_bindings"]
        and (radio["sender"], radio["receiver"]) == (sender, receiver)
        and (voice["sender"], voice["receiver"]) == (sender, receiver)
        and all(
            bindings[role]["role"] == role
            and bindings[role]["connection_id"]
            and all(
                bindings[role][field]
                and bindings[role][field] == radio["identities"][role][field]
                and bindings[role][field] == voice["identities"][role][field]
                for field in ("device_id", "boot_id")
            )
            for role in ("A", "B")
        )
        and all(
            bindings["A"][field] != bindings["B"][field]
            for field in ("device_id", "boot_id", "connection_id")
        )
    )


def _staged_reference(request, voice, radio, sender, receiver, reference, pcm_hash):
    spec = radio["plan"]["spec"]
    source, archive = (radio["readback_manifests"][role] for role in (sender, receiver))
    owned = voice["owned"]
    pcm = owned[sender][source["source_artifact_id"]]["manifest"]
    return (
        bool(reference)
        and reference == voice["reference"]
        and reference["id"] == request.reference_id
        and reference["sample_count"] == voice["sample_count"] == spec["sample_count"] == 24_000
        and pcm["sha256"] == pcm_hash
        and pcm["format"] == "pcm_s16le_8000_mono"
        and pcm["length_bytes"] == 48_000
        and pcm["artifact_id"] == source["source_artifact_id"]
        and source["format"] == "codec2_3200_v1"
        and source["length_bytes"] == spec["message_bytes"]
        and source["sha256"] == spec["expected_sha256"]
        and source["artifact_id"] == spec["source_artifact_id"]
        and archive["format"] == "known_data"
        and archive["length_bytes"] == spec["message_bytes"] * spec["message_count"]
        and all(
            manifest["state"] == "committed"
            and owned[role][manifest["artifact_id"]]["manifest"] == manifest
            and radio["prepared"][role]["artifact_id"] == manifest["artifact_id"]
            and radio["prepared"][role]["sha256"] == source["sha256"]
            and radio["saved_files"][name]
            == {key: manifest[key] for key in ("sha256", "length_bytes")}
            for role, manifest, name in (
                (sender, source, "source"),
                (receiver, archive, "recovered"),
            )
        )
    )


def _completed_children(voice, radio, receiver):
    security = radio["security"]
    return (
        voice["status"] == radio["status"] == "completed"
        and voice["workload"] == "fixed_rate_encoded"
        and voice["delivery_verified"] is True
        and all(voice["jobs"].get(job) for job in ("source_upload", "codec"))
        and voice["cleanup"]["confirmed"] is True
        and radio["cleanup"]["confirmed"] is True
        and set(voice["cleanup"]["nodes"]) == {"A", "B"}
        and all(radio["cleanup"]["details"][role]["confirmed"] is True for role in ("A", "B"))
        and all(
            item["retired"] is True
            for artifacts in voice["owned"].values()
            for item in artifacts.values()
        )
        and radio["cleanup"]["retired_data_artifacts"][receiver]
        == {
            "confirmed": True,
            "artifact_id": radio["prepared"][receiver]["artifact_id"],
        }
        and security["profile"] == "aes128_gcm"
        and security["provisioned"] == {"A": True, "B": True}
        and security["keys_retired_on_host"] is True
    )


def _bound_rf_timing(radio, sender, receiver, source, message_bytes):
    summaries = radio["summaries"]
    summaries_at = {}
    deliveries = []
    for event in radio["events"]:
        if event["name"] not in ("run.summary", "message.result"):
            continue
        role = event["role"]
        binding = radio["physical_bindings"][role]
        if (
            event["run_id"] != radio["id"]
            or event["node_role"] != role
            or any(event[key] != binding[key] for key in ("device_id", "boot_id"))
        ):
            return None
        data = event["data"]
        if event["name"] == "run.summary":
            if role in summaries_at or data != summaries[role]:
                return None
            summaries_at[role] = event["uptime_us"]
        elif role == receiver and data["status"] == "delivered":
            if (
                data["sha256"] != radio["plan"]["spec"]["expected_sha256"]
                or data["message_bytes"] != message_bytes
                or not 0 <= data["complete_us"] <= event["uptime_us"]
            ):
                return None
            deliveries.append(
                {"message_id": data["message_id"], "receiver_uptime_us": data["complete_us"]}
            )
    if (
        set(summaries_at) != {sender, receiver}
        or sorted(row["message_id"] for row in deliveries) != source.delivery.message_ids
        or summaries[receiver]["useful_delivered_bytes"] != len(deliveries) * message_bytes
        or any(row["receiver_uptime_us"] > summaries_at[receiver] for row in deliveries)
        or summaries_at[sender] < source.status.production_end_us
    ):
        return None
    return {
        "sender_terminal_uptime_us": summaries_at[sender],
        "production_end_to_sender_terminal_us": summaries_at[sender]
        - source.status.production_end_us,
        "receiver_terminal_uptime_us": summaries_at[receiver],
        "eventual_deliveries": deliveries,
        "sender_data_attempts": summaries[sender]["tx_attempts"],
        "sender_original_data_packets": summaries[sender]["original_packets"],
        "receiver_ack_attempts": summaries[receiver]["tx_attempts"],
    }


def _sender_consumer(source):
    start, end = POLICY["assessment_interval_us"]
    phases = {"startup": [], "assessment": [], "drain_and_terminal": []}
    for sample in source.queue_samples:
        elapsed = sample.actual_elapsed_us
        phase = (
            "startup"
            if elapsed < start
            else "assessment"
            if elapsed < end
            else "drain_and_terminal"
        )
        phases[phase].append(sample)

    observations = {}
    for phase, samples in phases.items():
        ready = sum(row.status.ready_messages > 0 for row in samples)
        active_without_ready = sum(
            row.status.ready_messages == 0 and row.status.active_bytes > 0 for row in samples
        )
        observations[phase] = {
            "samples": len(samples),
            "ready_message_present": ready,
            "no_ready_message_with_active_payload": active_without_ready,
            "no_ready_message_or_active_payload": len(samples) - ready - active_without_ready,
            "first_observed_elapsed_us": samples[0].actual_elapsed_us if samples else None,
            "last_observed_elapsed_us": samples[-1].actual_elapsed_us if samples else None,
        }
    status = source.status
    return {
        "scope": "opportunistic_rf_sender_consumer",
        "basis": "Actual sender queue snapshots and successful-take terminal accounting",
        "sample_counts_by_phase": observations,
        "successful_queue_takes": status.taken_messages,
        "sender_completed_messages": status.sent_messages,
        "sender_failed_messages": status.failed_messages,
        "sender_discarded_bytes": status.consumer_discarded_bytes,
        "underflow": {
            "availability": "unavailable",
            "observed_count": None,
            "reason": (
                "The event-driven sender records successful takes. It has no independent "
                "scheduled demand or retained empty-pull outcomes."
            ),
        },
    }


def _sender_starvation(proof, source, radio, sender):
    binding = radio["physical_bindings"][sender]
    if (
        proof["binding"] != binding
        or proof["run_id"] != radio["id"]
        or proof["profile"] != DEMAND_PROFILE
        or proof["schema_sha256"] != demand_schema_digest()
    ):
        raise ValueError("Sender demand journal differs from its radio and ownership")
    pages, wire = proof["pages"], proof["wire"]
    terminal = proof["complete"] is True and proof["error"] is None
    if terminal and (not pages or not pages[-1]["eof"] or len(wire) != 2 * len(pages)):
        raise ValueError("Sender demand journal lacks its terminal wire pages")
    total = pages[-1]["next_offset"] if pages else 0
    normalized = []
    offset, sequence, last_uptime = 0, 0, source.status.started_us
    for index, page in enumerate(pages):
        request, reply = wire[2 * index : 2 * index + 2]
        command, received = request["record"], reply["record"]
        query = DemandQuery.model_validate(command["args"])
        parsed = DemandPage.model_validate(page)
        check_demand_page(parsed, query)
        uptime = received["uptime_us"]
        elapsed = uptime - source.status.started_us
        if (
            request["direction"] != "host_to_node"
            or reply["direction"] != "node_to_host"
            or command["name"] != DEMAND_COMMAND
            or command["run_id"] != radio["id"]
            or command["target_boot_id"] != binding["boot_id"]
            or query.offset != offset
            or (parsed.eof and index != len(pages) - 1)
            or command["command_seq"] <= sequence
            or received["command_id"] != command["command_id"]
            or received["command_seq"] != command["command_seq"]
            or received["boot_id"] != binding["boot_id"]
            or received["device_id"] != binding["device_id"]
            or received["ok"] is not True
            or received["result"] != page
            or uptime < last_uptime
            or any(
                row.earliest_elapsed_us > elapsed
                or (
                    row.latest_elapsed_us != DEMAND_UPPER_UNKNOWN
                    and row.latest_elapsed_us > elapsed
                )
                for row in parsed.rows
            )
        ):
            raise ValueError("Sender demand page differs from its original attributed reply")
        offset, sequence, last_uptime = parsed.next_offset, command["command_seq"], uptime
        normalized.append(
            {
                "offset": page["offset"],
                "total": total,
                "rows": [
                    {
                        **{key: value for key, value in row.items() if key != "ordinal"},
                        "index": row["ordinal"],
                    }
                    for row in page["rows"]
                ],
            }
        )
    return assess_sender_demand(
        normalized,
        taken_messages=source.status.taken_messages,
        drain_us=source.status.drain_deadline_us - source.status.production_end_us,
        trace_complete=terminal,
    )


def _source_archive(case, voice, radio, sender, receiver, record):
    raw = record["evidence"]
    provenance = record["provenance"]
    reported = provenance["delivery"]["status_reply"]
    source = AssessmentRequest.model_validate(raw).source
    assessment = assess_source(source)
    link = voice["source_observation"]
    manifest = radio["readback_manifests"][receiver]
    delivered = source.delivery
    if not (
        record["origin"] == "physical_readback"
        and record["document_sha256"]
        == digest({key: value for key, value in record.items() if key != "document_sha256"})
        and record["id"] == link["id"]
        and record["evidence_sha256"] == link["sha256"] == digest(raw)
        and record["assessments"]["source"] == assessment
        and raw["parent_run_id"] == provenance["run_id"] == radio["id"]
        and provenance["binding"] == radio["physical_bindings"][sender]
        and provenance["delivery"]["binding"] == radio["physical_bindings"][receiver]
        and provenance["delivery"]["archive_manifest"] == manifest
        and provenance["source_policy"] == POLICY
        and provenance["execution_schema_sha256"] == radio["execution_schema_sha256"]
        and link == radio["source_observation"]
        and source.execution_status == "completed"
        and link["accounting"] == assessment["accounting"]["status"] == "consistent"
        and link["capacity"] == assessment["capacity"]
        and link["delivery"] == assessment["delivery"]
        and assessment["delivery"]["assessment"] == "verified"
        and assessment["queue_audit"]["assessment"] == "consistent"
        and source.status.frames_produced
        == case["producer_duration_ms"] * case["source_frame_rate_hz"] // 1000
        and source.status.peak_occupancy_bytes <= case["queue_max_bytes"]
        and source.status.phase == 3
        and not source.status.cancel_requested
        and source.status.occupancy_bytes == 0
        and reported["status"] is None
        and reported["archive_artifact_id"] == manifest["artifact_id"]
        and reported["archive_sha256"] == manifest["sha256"] == delivered.archive_sha256
        and reported["delivered_message_ids"] == delivered.message_ids
        and len(delivered.message_ids) == radio["summaries"][receiver]["delivered_messages"]
        and sha256(b64decode(delivered.reference_b64, validate=True)).hexdigest()
        == radio["plan"]["spec"]["expected_sha256"]
    ):
        return None
    timing = _bound_rf_timing(radio, sender, receiver, source, case["message_bytes"])
    if timing is None:
        return None
    consumer = _sender_consumer(source)
    if provenance.get("sender_demand") is not None:
        consumer["observed_starvation"] = _saved_check(
            _sender_starvation, provenance["sender_demand"], source, radio, sender
        )
    return {
        "id": record["id"],
        "sha256": record["evidence_sha256"],
        "intervals": assessment["intervals"],
        "totals": assessment["accounting"]["totals"],
        "queue_audit": assessment["queue_audit"],
        "capacity": assessment["capacity"],
        "delivery": assessment["delivery"],
        "rf_local": timing,
        "sender_consumer": consumer,
    }


def _saved_check(check, *args):
    try:
        return check(*args)
    except (AttributeError, KeyError, TypeError, ValueError):
        return None


def observed_profile(
    case, voice, radio, *, source_evidence=None, reference=None, reference_pcm_sha256=None
):
    """Bind a fixed-rate assessment to the exact child operations and saved observations."""
    request = request_for(case)
    radio = radio or {}
    plan = radio.get("plan") or {}
    spec = plan.get("spec") or {}
    applied = radio.get("applied_settings") or {}
    expected_link = request.link.model_dump()
    expected_radio = request.radio.model_dump()
    expected_settings = {
        "radio": {**expected_radio, "ldro_enabled": ldro_enabled(request.radio)},
        "link": expected_link,
    }
    expected_workload = {
        "source": "fixed_rate_encoded",
        "direction": request.direction,
        "security": request.security,
        "source_duration_ms": case["producer_duration_ms"],
        "max_duration_ms": request.timeout_ms,
        "message_count": case["message_count"],
        "message_bytes": case["message_bytes"],
    }
    sender, receiver = request.direction.split("_TO_")
    trace = _saved_check(_source_archive, case, voice, radio, sender, receiver, source_evidence)
    checks = {
        "case_and_readback": (
            bool(radio)
            and radio.get("id") == voice.get("radio_run_id")
            and voice.get("request") == request.model_dump()
            and plan.get("radio") == expected_radio
            and plan.get("link") == expected_link
            and all(spec.get(key) == value for key, value in expected_workload.items())
            and all(
                {key: (applied.get(role) or {}).get(key) for key in expected_settings}
                == expected_settings
                for role in ("A", "B")
            )
        ),
        "owned_roles": _saved_check(_owned_roles, voice, radio, sender, receiver),
        "staged_reference": _saved_check(
            _staged_reference,
            request,
            voice,
            radio,
            sender,
            receiver,
            reference,
            reference_pcm_sha256,
        ),
        "completed_children": _saved_check(_completed_children, voice, radio, receiver),
        "saved_source_and_receiver_archive": trace is not None,
    }
    return {
        "expected_request": request.model_dump(),
        "recorded_request": voice.get("request"),
        "recorded_radio_plan": plan,
        "applied": applied,
        "checks": {name: bool(result) for name, result in checks.items()},
        "unavailable": [name for name, result in checks.items() if not result],
        "source_trace": trace,
        "matched": all(checks.values()),
    }


# The authored source codec and queue trace are fixed-size. Bound the linked ordinary ZIP as well.
CASE_RADIO_LIMIT = 32 * 1024 * 1024
CASE_LEDGER_LIMIT = 16


def _uuid(identifier):
    if not isinstance(identifier, str) or str(UUID(identifier)) != identifier:
        raise ValueError("The saved child identity is invalid")
    return identifier


def _case_ledger(run, case, service):
    voice_id = _uuid(case["voice_run_id"])
    measurement = case["measurements"]
    expected = measurement["radio_profile"]
    rows = service.evidence(run["id"], limit=CASE_LEDGER_LIMIT + 1, case_id=case["id"])
    if len(rows) > CASE_LEDGER_LIMIT or any(
        row["run_id"] != run["id"] or row["case_id"] != case["id"] for row in rows
    ):
        raise ValueError("Saved VOICE-03 case evidence has invalid scope or size")
    docs = [row["document"] for row in rows]
    [link] = [doc for doc in docs if "voice_run_id" in doc]
    [profile_entry] = [doc["radio_profile"] for doc in docs if "radio_profile" in doc]
    _uuid(link["radio_run_id"])
    _uuid(measurement["id"])
    if (
        run["mode"] != "hardware"
        or case["driver"] != "sustained_voice"
        or case["reference_id"] not in run["request"]["voice_reference_ids"]
        or link["voice_run_id"] != voice_id
        or link["status"] != "completed"
        or not link["cleanup_confirmed"]
        or not case["cleanup_verified"]
        or profile_entry != expected
        or not link["source_observation"]
        or any(measurement.get(key) != value for key, value in link["source_observation"].items())
    ):
        raise ValueError("Saved VOICE-03 case and finalized child ledger differ")

    checkpoints = [
        doc["voice03_terminal_checkpoint"] for doc in docs if "voice03_terminal_checkpoint" in doc
    ]
    if checkpoints != (
        [measurement["voice03_terminal_checkpoint"]]
        if "voice03_terminal_checkpoint" in measurement
        else []
    ):
        raise ValueError("Saved VOICE-03 terminal checkpoint differs from its ledger")

    return link


def _checked_inputs(run, case, link, voice_service, radio_service, observations):
    voice_id, radio_id = link["voice_run_id"], link["radio_run_id"]
    assessment_id = case["measurements"]["id"]
    voice = voice_service.get(voice_id)
    radio = radio_service.get(radio_id)
    source = observations.get(assessment_id)
    reference, pcm = voice_service.reference(request_for(case))
    if (
        voice["id"] != voice_id
        or voice["radio_run_id"] != radio_id
        or radio["id"] != radio_id
        or radio["physical_bindings"] != run["physical_bindings"]
        or link["source_observation"] != voice["source_observation"]
        or source["id"] != assessment_id
        or reference is None
        or pcm is None
    ):
        raise ValueError("Saved VOICE-03 source, reference, or receiver binding has changed")
    profile = observed_profile(
        case,
        voice,
        radio,
        source_evidence=source,
        reference=reference,
        reference_pcm_sha256=sha256(pcm).hexdigest(),
    )
    expected = case["measurements"]["radio_profile"]
    if not profile["matched"]:
        raise ValueError("Saved VOICE-03 profile or source association did not verify")
    checked = profile
    if "sender_consumer" not in (expected.get("source_trace") or {}):
        # This additive projection was not present in historical immutable case profiles.
        original_trace = {
            key: value for key, value in profile["source_trace"].items() if key != "sender_consumer"
        }
        checked = {**profile, "source_trace": original_trace}
    if checked != expected:
        raise ValueError("Saved VOICE-03 profile or source association did not verify")
    return radio, source, profile


def _radio_file_receipts(radio):
    files = radio["saved_files"]
    wire = files["wire"]
    if (
        wire["sha256"] != radio["wire_sha256"]
        or wire["length_bytes"] != radio["wire_bytes"]
        or wire.get("fingerprint_scope") == "retained_after_host_restart"
        or any(
            not 0 < files[kind]["length_bytes"] <= CASE_RADIO_LIMIT
            for kind in ("source", "recovered", "wire")
        )
    ):
        raise ValueError("Original VOICE-03 radio content receipts are unavailable")
    return files


def _checked_radio_export(radio_service, radio, source):
    identifier = radio["id"]
    filenames = {
        "source": f"{identifier}.source.bin",
        "recovered": f"{identifier}.recovered.bin",
        "wire": f"{identifier}.ndjson",
    }
    files = _radio_file_receipts(radio)
    data = radio_service.export(identifier)
    if len(data) > CASE_RADIO_LIMIT:
        raise ValueError("Linked VOICE-03 radio ZIP exceeds 32 MiB")
    with ZipFile(io.BytesIO(data)) as archive:
        entries = archive.infolist()
        names = {entry.filename for entry in entries}
        if len(names) != len(entries) or sum(e.file_size for e in entries) > CASE_RADIO_LIMIT:
            raise ValueError("Linked VOICE-03 radio ZIP has invalid or oversized members")
        manifest = json.loads(archive.read("sha256.json"))
        if names != set(manifest) | {"sha256.json"}:
            raise ValueError("Linked VOICE-03 radio ZIP manifest membership differs")
        for name, expected in manifest.items():
            with archive.open(name) as member:
                if sha256(member.read()).hexdigest() != expected:
                    raise ValueError("Linked VOICE-03 radio ZIP member failed its hash check")
        if (
            json.loads(archive.read("run.json")) != radio
            or json.loads(archive.read("fixed-source-assessment.json")) != source
            or any(
                manifest.get(name) != files[kind]["sha256"]
                or archive.getinfo(name).file_size != files[kind]["length_bytes"]
                for kind, name in filenames.items()
            )
        ):
            raise ValueError("Linked VOICE-03 radio ZIP source or receiver bytes differ")
    return data


def _voice03_wire_observations(radio_service, radio, source_report):
    """Verify receiver readiness, the original application inventory and terminal readbacks."""
    sender, receiver = radio["sender"], radio["receiver"]
    exchanges = {
        (receiver, "run.arm"),
        (sender, "run.start"),
        (sender, "run.summary"),
        (receiver, "run.summary"),
        (receiver, "run.source"),
    }
    commands, replies, by_id = {}, {}, {}
    events, terminals = [], set()
    start_operation = None
    receipt_wire_end = 0
    last_event_seq = {"A": 0, "B": 0}
    limit = 64 * 1024
    consumed = 0
    path = radio_service.content(radio["id"], "wire")
    with path.open("rb") as stream:
        raw_sha = sha256()
        while line := stream.readline(limit + 1):
            consumed += len(line)
            if len(line) > limit or consumed > radio["wire_bytes"]:
                raise ValueError("VOICE-03 wire record exceeds its bound")
            raw_sha.update(line)
            row = json.loads(line, object_pairs_hook=unique_object)
            record = row["record"]
            role, direction = row.get("role"), row["direction"]
            name = record.get("name")
            key = (role, name)
            if direction == "node_event" and name in ("message.result", "run.summary"):
                if (
                    len(events) >= 42
                    or role in terminals
                    or (sender, "run.start") not in commands
                    or record["event_seq"] <= last_event_seq[role]
                ):
                    raise ValueError("Invalid VOICE-03 terminal evidence order or size")
                last_event_seq[role] = record["event_seq"]
                events.append({"role": role, **record})
                receipt_wire_end = consumed
                if name == "run.summary":
                    terminals.add(role)
            elif (
                direction == "node_event"
                and role == sender
                and name == "operation.result"
                and (sender, "run.start") in replies
                and record["data"]["operation_id"]
                == replies[sender, "run.start"]["record"]["result"]["operation_id"]
            ):
                binding = radio["physical_bindings"][sender]
                if (
                    start_operation is not None
                    or record["run_id"] != radio["id"]
                    or record["node_role"] != sender
                    or any(record[field] != binding[field] for field in ("device_id", "boot_id"))
                    or record["data"]["status"] != "completed"
                    or record["data"]["result"] != {"kind": "encoded_voice_tx"}
                ):
                    raise ValueError("Invalid VOICE-03 sender start completion")
                start_operation = record
                receipt_wire_end = consumed
            elif direction == "host_to_node" and key in exchanges:
                binding = radio["physical_bindings"][role]
                if (
                    key in commands
                    or record["run_id"] != radio["id"]
                    or record["target_boot_id"] != binding["boot_id"]
                    or (role, record["command_id"]) in by_id
                    or (
                        name in ("run.arm", "run.start")
                        and record["args"]["config_revision"]
                        != radio["applied_settings"][role]["config_revision"]
                    )
                    or (name == "run.start" and (receiver, "run.arm") not in replies)
                    or (name == "run.summary" and role not in terminals)
                    or (name == "run.source" and (receiver, "run.summary") not in replies)
                ):
                    raise ValueError("Invalid VOICE-03 command scope or order")
                commands[key] = row
                by_id[role, record["command_id"]] = key
            elif (
                direction == "host_to_node"
                and role == receiver
                and name in ("run.stop", "session.close")
                and (receiver, "run.arm") in replies
                and receiver not in terminals
            ):
                raise ValueError("VOICE-03 receiver stopped before the original terminal")
            elif (
                direction == "node_to_host"
                and (key := by_id.get((role, record.get("command_id")))) is not None
            ):
                binding = radio["physical_bindings"][role]
                if (
                    key in replies
                    or record["command_seq"] != commands[key]["record"]["command_seq"]
                    or record["device_id"] != binding["device_id"]
                    or record["boot_id"] != binding["boot_id"]
                    or record["ok"] is not True
                ):
                    raise ValueError("VOICE-03 original command reply was not confirmed")
                replies[key] = row
                receipt_wire_end = consumed

    expected = [
        event for event in radio["events"] if event["name"] in ("message.result", "run.summary")
    ]
    if (
        consumed != radio["wire_bytes"]
        or raw_sha.hexdigest() != radio["wire_sha256"]
        or events != expected
        or set(replies) != exchanges
        or terminals != {"A", "B"}
        or any(
            SummaryData.model_validate(
                replies[role, "run.summary"]["record"]["result"]
            ).model_dump()
            != radio["summaries"][role]
            for role in (sender, receiver)
        )
        or replies[receiver, "run.source"]["record"]["result"] != source_report
    ):
        raise ValueError("VOICE-03 saved terminal observations differ from the original wire")
    arm = replies[receiver, "run.arm"]
    start = replies[sender, "run.start"]
    ready = run_protocol_v2.Armed.model_validate(arm["record"]["result"])
    accepted = run_protocol_v2.Accepted.model_validate(start["record"]["result"])
    arm_to_start_ns = (
        start["host_monotonic_ns"] - commands[receiver, "run.arm"]["host_monotonic_ns"]
    )
    if (
        ready.role != "receiver"
        or not ready.receiver_ready
        or ready.arm_deadline_us <= arm["record"]["uptime_us"]
        or start_operation is None
        or accepted.operation_id != start_operation["data"]["operation_id"]
        or not 0 <= arm_to_start_ns < run_protocol_v2.ARM_WINDOW_US * 1_000
    ):
        raise ValueError("VOICE-03 source start lacks a valid preceding receiver arm")
    return {
        "receiver_arm_command_id": arm["record"]["command_id"],
        "receiver_arm_reply_uptime_us": arm["record"]["uptime_us"],
        "receiver_arm_deadline_us": ready.arm_deadline_us,
        "receiver_arm_confirmed_before_source_start": True,
        "sender_start_command_id": start["record"]["command_id"],
        "sender_start_operation_id": accepted.operation_id,
        "receiver_terminal_command_id": replies[receiver, "run.summary"]["record"]["command_id"],
        "receiver_archive_command_id": replies[receiver, "run.source"]["record"]["command_id"],
        "receiver_inventory_complete": True,
        "terminal_receipt_wire_end_bytes": receipt_wire_end,
        "wire_sha256": radio["wire_sha256"],
    }


def _verify_window_evidence(radio_service, radio, assessment):
    files = _radio_file_receipts(radio)
    if radio.get("evidence_error") or any(
        summary["session_id"] != radio["session_id"]
        or summary["config_revision"] != radio["applied_settings"][role]["config_revision"]
        or summary["role"] != ("receiver" if role == radio["receiver"] else "sender")
        or summary["stop_reason"] != "completed"
        or summary["telemetry_drops"]
        or summary["cleanup_errors"]
        or summary["validity_reasons"]
        for role, summary in radio["summaries"].items()
    ):
        raise ValueError("VOICE-03 terminal receiver observation is incomplete")
    source = AssessmentRequest.model_validate(assessment["evidence"]).source
    if source.telemetry_gaps or source.collection_errors:
        raise ValueError("VOICE-03 original telemetry has an observation gap")
    spec = radio["plan"]["spec"]
    for kind, encoded, size in (
        ("source", source.delivery.reference_b64, spec["message_bytes"]),
        ("recovered", source.delivery.archive_b64, spec["message_bytes"] * spec["message_count"]),
    ):
        if files[kind]["length_bytes"] != size:
            raise ValueError("VOICE-03 original payload length differs from its receipt")
        with radio_service.content(radio["id"], kind).open("rb") as stream:
            actual = stream.read(size + 1)
        if sha256(actual).hexdigest() != files[kind]["sha256"] or actual != b64decode(
            encoded, validate=True
        ):
            raise ValueError(
                "VOICE-03 original payload differs from the recorded source or archive"
            )
    return source.status, _voice03_wire_observations(
        radio_service, radio, assessment["provenance"]["delivery"]["status_reply"]
    )


def _wire_prefix_sha256(path, length):
    digest = sha256()
    with path.open("rb") as stream:
        while length:
            block = stream.read(min(length, 256 * 1024))
            if not block:
                raise ValueError("The original VOICE-03 wire prefix is truncated")
            digest.update(block)
            length -= len(block)
    return digest.hexdigest()


def terminal_checkpoint(procedure_id, case_id, voice_id, host, radio, *, prefix_bytes=None):
    """Pin the original receiver/source inventory and wire before protected teardown."""
    radio_id = _uuid(radio["id"])
    prefix_bytes = radio["wire_bytes"] if prefix_bytes is None else prefix_bytes
    if (
        type(prefix_bytes) is not int
        or not 0 < prefix_bytes <= min(CASE_RADIO_LIMIT, radio["wire_bytes"])
        or radio["status"] != "completed"
        or radio["evidence_error"]
        or not radio["accounting"]["evidence_complete"]
    ):
        raise ValueError("The original VOICE-03 terminal is incomplete")
    receiver, sender = radio["receiver"], radio["sender"]
    link = radio["source_observation"]
    source = host.observations.get(_uuid(link["id"]))
    evidence = source["evidence"]
    observed = AssessmentRequest.model_validate(evidence).source
    timing = _bound_rf_timing(radio, sender, receiver, observed, POLICY["message_bytes"])
    if (
        source["id"] != link["id"]
        or source["document_sha256"]
        != digest({key: value for key, value in source.items() if key != "document_sha256"})
        or not source["evidence_sha256"] == link["sha256"] == digest(evidence)
        or source["provenance"]["run_id"] != radio_id
        or source["provenance"]["binding"] != radio["physical_bindings"][sender]
        or source["provenance"]["delivery"]["binding"] != radio["physical_bindings"][receiver]
        or observed.telemetry_gaps
        or observed.collection_errors
        or timing is None
    ):
        raise ValueError("The original VOICE-03 source and terminal differ")
    content = {}
    for kind, encoded in (
        ("source", observed.delivery.reference_b64),
        ("recovered", observed.delivery.archive_b64),
    ):
        expected = b64decode(encoded, validate=True)
        path = host.radio.directory / f"{radio_id}.{kind}.bin"
        with path.open("rb") as stream:
            if stream.read(len(expected) + 1) != expected:
                raise ValueError("The original VOICE-03 terminal payload differs")
        content[kind] = {"length_bytes": len(expected), "sha256": sha256(expected).hexdigest()}
    return {
        "format": "voice03_terminal_checkpoint_v1",
        "procedure_id": procedure_id,
        "case_id": case_id,
        "voice_run_id": voice_id,
        "radio_run_id": radio_id,
        "context": radio_clock_context(radio).model_dump(),
        "bindings": radio["physical_bindings"],
        "source_assessment_id": source["id"],
        "source_assessment_sha256": source["document_sha256"],
        "wire_prefix_bytes": prefix_bytes,
        "wire_prefix_sha256": _wire_prefix_sha256(
            host.radio.directory / f"{radio_id}.ndjson", prefix_bytes
        ),
        "payloads": content,
        "receiver_timing": timing,
    }


def _receiver_window_custody(*, source=None, expected_archive_sha256=None):
    return {
        "assessment_eligible": False,
        "assessment_ineligibility_reason": "missing_trusted_receiver_window_receipt",
        "calibration_provenance": {
            "source": source,
            "expected_archive_sha256": expected_archive_sha256,
            "archive_verified": False,
        },
    }


def calibrated_receiver_window(run, case, host, raw: bytes, *, expected_archive_sha256: str):
    """Review an operator-supplied calibration alongside retained case observations."""
    custody = _receiver_window_custody(
        source="operator_supplied_archive", expected_archive_sha256=expected_archive_sha256
    )
    result = {
        **custody,
        "availability": "unavailable",
        "reason": "invalid_or_unmatched_saved_voice_evidence",
        "procedure_id": run.get("id"),
        "case_id": case.get("id"),
        "hardware_validated": False,
        "window": None,
        "arrivals": [],
        "delivery": None,
        "receiver_underflow": None,
        "receiver_queue_occupancy": None,
    }
    try:
        link, radio, source, trace, status, proof = _checked_window_case(run, case, host)
        timing = trace["rf_local"]
    except (AttributeError, KeyError, OSError, TypeError, ValueError):
        return result
    result.update(
        voice_run_id=link["voice_run_id"],
        radio_run_id=radio["id"],
        source_assessment_id=source["id"],
        source_assessment_sha256=source["document_sha256"],
        radio_content_receipts=radio["saved_files"],
        wire_association=proof,
    )
    try:
        calibrated = time02_acquisition.project_saved_receiver_window(
            radio, raw, status, timing, expected_archive_sha256=expected_archive_sha256
        )
    except (AttributeError, KeyError, TypeError, ValueError):
        return {**result, "reason": "invalid_or_unpinned_saved_acquisition"}
    # Successful replay verifies the supplied archive and pin. Run binding and coverage
    # are reported by the projection. Assessment custody requires a trusted window receipt.
    custody["calibration_provenance"]["archive_verified"] = True
    return {**result, **calibrated, **custody}


_RECEIVER_WINDOW_RECEIPT_V1 = "voice03_trusted_receiver_window_v1"
_RECEIVER_WINDOW_RECEIPT = "voice03_trusted_receiver_window_v2"
_RECEIVER_DEMAND_RECEIPT = "voice03_trusted_receiver_window_v3"


def _checked_window_case(run, case, host, *, allow_active_parent=False):
    if (
        run["catalog_id"] != "VOICE-03"
        or not (
            run.get("finished_at")
            or (
                allow_active_parent and run["status"] == "running" and case["status"] == "completed"
            )
        )
        or sum(row == case for row in run["cases"] if row["id"] == case["id"]) != 1
    ):
        raise ValueError("The finalized VOICE-03 case is unavailable")
    link = _case_ledger(run, case, host.procedures)
    radio, source, profile = _checked_inputs(
        run, case, link, host.voice, host.radio, host.observations
    )
    status, proof = _verify_window_evidence(host.radio, radio, source)
    return link, radio, source, profile["source_trace"], status, proof


def _window_finding(report, trace):
    """Credit finite application delivery only with complete source and receiver evidence."""
    capacity = trace["capacity"]
    production = trace["intervals"]["production"]
    source_rate = capacity["cohort_source_rate_bps"]
    growth = capacity["whole_backlog_growth_bytes"]
    reason = report["reason"]
    rate = (report.get("delivery") or {}).get("rate_in_sender_window_bps")
    finding = "inconclusive"
    if report["availability"] != "available":
        reason = reason or "receiver_window_unavailable"
    elif rate is None:
        reason = "assessment_boundary_ambiguous"
    elif capacity["assessment"] != "consistent" or source_rate != 3200 or growth is None:
        reason = "sender_production_or_queue_evidence_incomplete"
    elif rate < source_rate or capacity["finding"] == "unsustainable":
        finding = "infeasible"
    elif growth > 0:
        reason = "sender_sampled_backlog_grew"
    else:
        finding = "feasible"
    return {
        "assessment_eligible": reason is None,
        "assessment_ineligibility_reason": reason,
        "finite_throughput_assessment": {
            "finding": finding,
            "nominal_sender_rate_bps": source_rate,
            "sender_actual_bytes_in_window": production["actual_bytes_in_interval"],
            "sender_whole_backlog_growth_bytes": growth,
            "sender_overflow_messages": capacity["cohort_overflow_messages"],
            "receiver_application_delivery_bps": rate,
        },
    }


def _owned_receiver_demand(
    host,
    db,
    case,
    radio,
    source,
    timing,
    checkpoint,
    reader,
    calibration_id,
    *,
    wire_proof=None,
):
    from .time02_supervisor import load_install_acknowledgements

    proof = radio.get("receiver_demand")
    demand = {
        "state": "unavailable",
        "reason": radio.get("receiver_demand_error") or "missing_original_receiver_demand",
        "confirmed_underflows_lower_bound": None,
        "observations": [],
    }
    if not proof or checkpoint is None:
        return {"receiver_demand": demand}
    try:
        arm, state, rows = _demand_inventory(radio, proof, source, timing)
        if arm.calibration_id != calibration_id:
            raise ValueError("Receiver demand belongs to a different original clock epoch")
        exchanges = _check_receiver_demand_wire(host.radio, radio, proof, checkpoint)
    except (KeyError, OSError, TypeError, ValueError):
        demand["reason"] = "original_receiver_demand_journal_unverified"
        return {"receiver_demand": demand}
    demand.update(
        state="partial",
        reason="receiver_demand_clock_coverage_incomplete",
        schedule=arm.model_dump(),
        schedule_policy={
            "cadence_us": _DEMAND_PERIOD_US,
            "playout_offset_us": _DEMAND_PLAYOUT_OFFSET_US,
            "deadline_slack_us": _DEMAND_SLACK_US,
            "clock": "receiver_monotonic_us",
        },
        terminal_state=state,
        receiver_role=radio["receiver"],
        receiver_binding=radio["physical_bindings"][radio["receiver"]],
        journal_sha256=sha256(_window_receipt_bytes(proof)).hexdigest(),
        wire_exchanges=exchanges,
        observations=[row.model_dump() for row in rows],
    )
    try:
        expected_sha = case["measurements"]["time02_capture"]["install_acknowledgements_sha256"]
        acknowledgements = load_install_acknowledgements(
            db, arm.calibration_id, expected_sha256=expected_sha
        )
        observations, underflows, bounds = _receiver_demand_assessment(
            reader, acknowledgements, expected_sha, radio, proof, source, rows
        )
    except (KeyError, StopIteration, TypeError, ValueError, sqlite3.Error):
        return {"receiver_demand": demand}
    demand.update(
        install_acknowledgements_sha256=expected_sha,
        observations=observations,
        confirmed_underflows_lower_bound=underflows,
    )
    result = {"receiver_demand": demand}
    if wire_proof is not None:
        try:
            result.update(_activated_receiver_window(radio, source, timing, wire_proof, bounds))
        except (KeyError, TypeError, ValueError):
            # Retain the exact live demand result when the application window is incomplete.
            pass
    if state != "complete" or not all(row["in_sender_window"] is True for row in observations):
        if state != "complete":
            demand["reason"] = "receiver_demand_did_not_finish"
        return result
    demand.update(state="verified", reason=None)
    return {
        **result,
        "receiver_underflow": underflows,
        "receiver_queue_occupancy": [
            {
                "message_id": row["message_id"],
                "receiver_uptime_us": row["observed_us"],
                "ready_messages": row["ready_slots"].bit_count(),
                "ready_bytes": row["ready_slots"].bit_count() * POLICY["message_bytes"],
            }
            for row in observations
        ],
    }


def _owned_window_document(
    run,
    case,
    host,
    calibration_id,
    *,
    custody_db=None,
    allow_active_parent=False,
    receipt_format=None,
):
    from .time02_supervisor import load_voice_receiver_epoch

    link, radio, source, trace, status, proof = _checked_window_case(
        run, case, host, allow_active_parent=allow_active_parent
    )
    if receipt_format is None:
        receipt_format = (
            _RECEIVER_DEMAND_RECEIPT
            if "receiver_demand" in radio or "receiver_demand_error" in radio
            else _RECEIVER_WINDOW_RECEIPT
        )
    checkpoint = case["measurements"].get("voice03_terminal_checkpoint")
    if checkpoint is not None and (
        radio.get("clock_fence") != {"confirmed": True, "terminal_observation": "retained"}
        or checkpoint["wire_prefix_bytes"] < proof["terminal_receipt_wire_end_bytes"]
        or terminal_checkpoint(
            run["id"],
            case["id"],
            link["voice_run_id"],
            host,
            radio,
            prefix_bytes=checkpoint["wire_prefix_bytes"],
        )
        != checkpoint
    ):
        raise ValueError("The finalized radio does not match its pre-fence terminal checkpoint")
    if checkpoint is None:
        # Preserve the original canonical receipts issued before live prefix custody existed.
        proof.pop("terminal_receipt_wire_end_bytes")
    db = host.procedures.db if custody_db is None else custody_db
    reader, custody = load_voice_receiver_epoch(
        db,
        procedure_id=run["id"],
        case_id=case["id"],
        calibration_id=_uuid(calibration_id),
        context=radio_clock_context(radio),
        bindings=radio["physical_bindings"],
    )
    report = reader.project_receiver_window(
        radio,
        status,
        trace["rf_local"],
        proof,
        allow_clock_order=receipt_format != _RECEIVER_WINDOW_RECEIPT_V1,
    )
    demand = (
        _owned_receiver_demand(
            host,
            db,
            case,
            radio,
            status,
            trace["rf_local"],
            checkpoint,
            reader,
            calibration_id,
            wire_proof=proof if report["availability"] == "unavailable" else None,
        )
        if receipt_format == _RECEIVER_DEMAND_RECEIPT
        else {}
    )
    return {
        "format": receipt_format,
        "procedure_id": run["id"],
        "case_id": case["id"],
        "voice_run_id": link["voice_run_id"],
        "radio_run_id": radio["id"],
        "source_assessment_id": source["id"],
        "source_assessment_sha256": source["document_sha256"],
        "radio_content_receipts": radio["saved_files"],
        "wire_association": proof,
        **({"terminal_checkpoint": checkpoint} if checkpoint is not None else {}),
        **report,
        **demand,
        "archive_sha256": custody["archive_sha256"],
        "calibration_provenance": {
            "source": "owned_verified_clock_epoch",
            "expected_archive_sha256": custody["archive_sha256"],
            "archive_verified": True,
            "custody": custody,
        },
        **_window_finding(report | demand, trace),
    }


def _window_receipt_bytes(document):
    require_public_metadata(document)
    return json.dumps(document, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def retain_receiver_window(run, case, host, *, calibration_id, _allow_active_parent=False):
    """Private procedure-owner entry point after radio and clock custody are finalized."""
    if _allow_active_parent and (
        "voice03_terminal_checkpoint" not in (case.get("measurements") or {})
        or host.procedures.get(run["id"]) != run
    ):
        raise ValueError("The live owner requires a durable original terminal checkpoint")
    database = host.store.root / "testbed.sqlite3"
    with closing(sqlite3.connect(database, timeout=2)) as db, db:
        document = _owned_window_document(
            run,
            case,
            host,
            calibration_id,
            custody_db=db,
            allow_active_parent=_allow_active_parent,
        )
        raw = _window_receipt_bytes(document)
        receipt_sha = sha256(raw).hexdigest()
        db.execute(
            "CREATE TABLE IF NOT EXISTS voice03_receiver_windows ("
            "procedure_id TEXT NOT NULL, case_id TEXT NOT NULL, calibration_id TEXT NOT NULL, "
            "receipt BLOB NOT NULL, receipt_sha256 TEXT NOT NULL, "
            "PRIMARY KEY(procedure_id, case_id))"
        )
        db.execute(
            "INSERT INTO voice03_receiver_windows VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT (procedure_id, case_id) DO NOTHING",
            (run["id"], case["id"], calibration_id, raw, receipt_sha),
        )
        retained = db.execute(
            "SELECT calibration_id, receipt, receipt_sha256 FROM voice03_receiver_windows "
            "WHERE procedure_id=? AND case_id=?",
            (run["id"], case["id"]),
        ).fetchone()
        if tuple(retained) != (calibration_id, raw, receipt_sha):
            raise ValueError("An original VOICE-03 receiver-window receipt already exists")
    return {**document, "receiver_window_receipt_sha256": receipt_sha}


def saved_receiver_window(run, case, host):
    """Replay the local receipt against the independent originals without accepting uploads."""
    unavailable = {
        "procedure_id": run.get("id"),
        "case_id": case.get("id"),
        "availability": "unavailable",
        "reason": "missing_trusted_receiver_window_receipt",
        "hardware_validated": False,
        "arrivals": [],
        "delivery": None,
        "receiver_underflow": None,
        "receiver_queue_occupancy": None,
        **_receiver_window_custody(),
    }
    uri = (host.store.root.resolve() / "testbed.sqlite3").as_uri() + "?mode=ro"
    try:
        with closing(sqlite3.connect(uri, uri=True, timeout=2)) as db:
            row = db.execute(
                "SELECT calibration_id, receipt, receipt_sha256 FROM voice03_receiver_windows "
                "WHERE procedure_id=? AND case_id=?",
                (run["id"], case["id"]),
            ).fetchone()
            if row is None:
                return unavailable
            calibration_id, raw, receipt_sha = row
            if (
                not isinstance(raw, bytes)
                or len(raw) > 1_048_576
                or sha256(raw).hexdigest() != receipt_sha
            ):
                raise ValueError("Invalid local receiver-window receipt")
            receipt_format = json.loads(raw)["format"]
            if receipt_format not in (
                _RECEIVER_WINDOW_RECEIPT_V1,
                _RECEIVER_WINDOW_RECEIPT,
                _RECEIVER_DEMAND_RECEIPT,
            ):
                raise ValueError("Unknown trusted receiver-window receipt format")
            document = _owned_window_document(
                run, case, host, calibration_id, custody_db=db, receipt_format=receipt_format
            )
            if _window_receipt_bytes(document) != raw:
                raise ValueError("The independently replayed receiver-window receipt changed")
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc):
            return unavailable
        return {
            **unavailable,
            "reason": "trusted_receiver_window_custody_unreadable",
            "assessment_ineligibility_reason": "trusted_receiver_window_custody_unreadable",
        }
    except (AttributeError, KeyError, OSError, TypeError, ValueError, sqlite3.Error):
        return {
            **unavailable,
            "reason": "trusted_receiver_window_custody_unverified",
            "assessment_ineligibility_reason": "trusted_receiver_window_custody_unverified",
        }
    return {**document, "receiver_window_receipt_sha256": receipt_sha}


def _attachment(name, document):
    require_public_metadata(document)
    return name, json.dumps(document, indent=2).encode()


def case_exports(run, case, host, *, selected, include_raw):
    """Index a saved observation; verify and include evidence only for the selected case."""
    measure = case.get("measurements") or {}
    index = {
        "procedure_id": run["id"],
        "case_id": case["id"],
        "voice_run_id": case.get("voice_run_id"),
        "reference_id": case.get("reference_id"),
        "direction": case["direction"],
        "source_assessment_id": measure.get("id"),
        "source_evidence_sha256": measure.get("sha256"),
        "radio_run_id": None,
        "availability": "indexed",
        "reason": None,
        "source_queue": None,
        "radio_archive": None,
        "calibrated_receiver_window": {"availability": "unavailable", **_receiver_window_custody()},
        "raw_requested": include_raw,
    }
    profile = measure.get("radio_profile") or {}
    if not profile.get("matched"):
        index.update(
            availability="partial", reason="No complete source and receiver binding was saved"
        )
        return (_attachment("fixed-source-index.json", index),)

    try:
        link = _case_ledger(run, case, host.procedures)
        index["radio_run_id"] = link["radio_run_id"]
        if not selected:
            index["reason"] = (
                "Select this case for verified source/queue evidence and optional raw radio ZIP"
            )
            return (_attachment("fixed-source-index.json", index),)
        radio, source, verified_profile = _checked_inputs(
            run, case, link, host.voice, host.radio, host.observations
        )
    except (AttributeError, KeyError, TypeError, ValueError, OSError):
        index.update(
            availability="unavailable",
            reason="Saved reference, child ledger, or source evidence could not be verified",
        )
        return (_attachment("fixed-source-index.json", index),)

    observed = source["evidence"]["source"]
    observer = _attachment(
        "source-queue-observer.json",
        {
            "source_assessment_id": source["id"],
            "source_evidence_sha256": source["evidence_sha256"],
            "assessment_document_sha256": source["document_sha256"],
            "radio_run_id": radio["id"],
            "binding": source["provenance"]["binding"],
            "source_policy": source["provenance"]["source_policy"],
            "timing_basis": "Sender and receiver timestamps retain separate node clocks",
            "receiver_timing": verified_profile["source_trace"]["rf_local"],
            **{
                key: observed[key]
                for key in (
                    "status",
                    "frames",
                    "queue_samples",
                    "execution_status",
                    "telemetry_gaps",
                    "collection_errors",
                )
            },
        },
    )
    consumer = _attachment(
        "sender-consumer-evidence.json",
        {
            "procedure_id": run["id"],
            "case_id": case["id"],
            "radio_run_id": radio["id"],
            "source_assessment_id": source["id"],
            "source_evidence_sha256": source["evidence_sha256"],
            "assessment_document_sha256": source["document_sha256"],
            "sender_binding": source["provenance"]["binding"],
            "evidence": verified_profile["source_trace"]["sender_consumer"],
        },
    )
    index.update(
        availability="available",
        radio_run_id=radio["id"],
        source_queue={"name": observer[0], "sha256": sha256(observer[1]).hexdigest()},
        sender_consumer={"name": consumer[0], "sha256": sha256(consumer[1]).hexdigest()},
    )
    payloads = [observer, consumer]
    window = saved_receiver_window(run, case, host)
    if window.get("reason") != "missing_trusted_receiver_window_receipt":
        index["calibrated_receiver_window"] = window
    if "receiver_window_receipt_sha256" in window:
        payloads.append(_attachment("calibrated-receiver-window.json", window))
    if include_raw:
        try:
            data = _checked_radio_export(host.radio, radio, source)
        except (BadZipFile, KeyError, TypeError, ValueError, OSError):
            index.update(
                availability="partial",
                reason="The exact linked raw radio archive could not be verified",
            )
        else:
            name = f"radio/{radio['id']}.zip"
            index["radio_archive"] = {"name": name, "sha256": sha256(data).hexdigest()}
            payloads.append((name, data))
    else:
        index["reason"] = (
            "Raw source, recovered bytes and wire evidence require an explicit case ZIP request"
        )
    return (_attachment("fixed-source-index.json", index), *payloads)
