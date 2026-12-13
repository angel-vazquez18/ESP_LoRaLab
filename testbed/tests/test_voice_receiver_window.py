"""Exercise receiver-window admission with original clock custody and covered event phases."""

from hashlib import sha256

import pytest
from test_time02_acquisition import fixed_window_capture, window_inputs

from lora_testbed import clock_analysis as clock
from lora_testbed.sustained_voice import _window_finding
from lora_testbed.time02_acquisition import _open, _restore
from lora_testbed.time02_supervisor import _schema
from lora_testbed.time02_verified_archive import (
    VerifiedArchiveCustody,
    open_verified_archive,
    seal_verified_companion,
)


def verified_epoch(record, *, through_us, offset_b=0, handoff_us=400):
    """Build both independently pinned archive files from explicitly synthetic pulses."""
    count = max(clock.EXPECTED_PULSES, through_us // clock.INTERVAL_US + 2)
    raw = fixed_window_capture(
        record, offset_a=0, offset_b=offset_b, step_b=clock.INTERVAL_US, count=count
    )
    raw_sha = sha256(raw).hexdigest()
    data = _open(raw, raw_sha)
    collector = _restore(data)
    bindings = record["physical_bindings"]
    active = {}
    preparations = {}
    for role, binding in bindings.items():
        edge = collector._captures[role].edges[-1]
        active[role] = edge.local_us + 10_000
        preparations[role] = {
            "connection_id": binding["connection_id"],
            "config_revision": record["applied_settings"][role]["config_revision"],
            "deadline_local_us": active[role] + clock.MAX_AGE_US,
            "capture_method": "fixture",
        }

    def coefficient(whole):
        return {"whole": whole, "fraction": 0, "denominator": 1}

    # Install every 1 s with an explicit paired handoff.
    pulses = sorted({*range(clock.EXPECTED_PULSES - 1, count, 10), count - 1})
    installs = []
    for pos, pulse in enumerate(pulses):
        mappings, lookup, barrier = {}, {}, {}
        replacement = {} if pos + 1 < len(pulses) else None
        for role, capture in collector._captures.items():
            update = capture.edges[pulse].local_us
            mappings[role] = {
                "reference_device_id": bindings["A"]["device_id"],
                "reference_boot_id": bindings["A"]["boot_id"],
                "scale": coefficient(1),
                "offset_us": coefficient(-offset_b if role == "B" else 0),
                "uncertainty_us": 19,  # 7 us skew + 2 us quantization + 10 us drift.
                "pulse_index": pulse,
                "update_local_us": update,
                "valid_until_us": update + clock.MAX_AGE_US,
                "bounds_evidence_sha256": data.capture.capture_bounds.evidence_sha256,
            }
            lookup[role] = update + handoff_us
            barrier[role] = update + handoff_us * 3 // 2
            if replacement is not None:
                replacement[role] = capture.edges[pulses[pos + 1]].local_us - handoff_us
        installs.append(
            {
                "pulse_index": pulse,
                "mappings": mappings,
                "verified_uptime_us": lookup,
                "post_verification_uptime_us": barrier,
                "before_replacement_uptime_us": replacement,
            }
        )
    companion = seal_verified_companion(
        raw,
        collector,
        bindings,
        supplement_sha256=sha256(b"Isolated receiver-window fixture").hexdigest(),
        active_uptime=active,
        active_observations={
            role: {
                "clock_reply_uptime_us": tick,
                "clock_reply_recorded": count,
                "health_uptime_us": tick,
            }
            for role, tick in active.items()
        },
        preparations=preparations,
        fences={
            role: {
                "stop_reply_uptime_us": tick + 1,
                "stop_report": {
                    "state": "stopped",
                    "capture_state": "stopped",
                    "cleanup_pending": False,
                    "input_bound": False,
                    "source_bound": False,
                    "recorded": count,
                    "unread": 0,
                    "rejected_edge": None,
                },
                "drain": [],
            }
            for role, tick in active.items()
        },
        installs=installs,
        observers={},
    )
    custody = VerifiedArchiveCustody(
        acquisition_sha256=raw_sha, companion_sha256=sha256(companion).hexdigest(), observers={}
    )
    pins = {
        "state": "verified",
        "calibration_id": data.capture.calibration_id,
        "archive_sha256": custody.acquisition_sha256,
        "companion_sha256": custody.companion_sha256,
    }
    return raw, companion, custody, pins


def pin_verified_epoch(host, run, case, raw, companion, pins):
    """Fixture only. Represent the state retained by the independent clock owner."""
    db = host.procedures.db
    _schema(db)
    with db:
        db.execute(
            "INSERT INTO time02_supervised_captures ("
            "calibration_id, procedure_id, case_id, review, wiring, peer, state, "
            "raw, companion, raw_sha256, companion_sha256) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                pins["calibration_id"],
                run["id"],
                case["id"],
                b"fixture",
                b"fixture",
                b"fixture",
                pins["state"],
                raw,
                companion,
                pins["archive_sha256"],
                pins["companion_sha256"],
            ),
        )
    case["measurements"]["time02_capture"] = pins
    host.procedures.save(run)


@pytest.mark.parametrize("direction", ["A_TO_B", "B_TO_A"])
def test_verified_window_counts_complete_events_and_retains_gaps(direction):
    sender, receiver = direction.split("_TO_")
    record, source, timing = window_inputs(direction)
    b_offset = 20_000
    receiver_offset = b_offset if receiver == "B" else 0
    sender_offset = b_offset if sender == "B" else 0
    source.started_us += sender_offset
    source.production_end_us += sender_offset
    source.drain_deadline_us += sender_offset
    timing["sender_terminal_uptime_us"] = 80_000_000 + sender_offset
    timing["receiver_terminal_uptime_us"] = 80_000_000 + receiver_offset
    timing["eventual_deliveries"] = [
        {"message_id": 1, "receiver_uptime_us": 12_900_000 + receiver_offset},
        {"message_id": 2, "receiver_uptime_us": 16_000_000 + receiver_offset},
        {"message_id": 3, "receiver_uptime_us": 71_000_000 + receiver_offset},
    ]
    proof = {
        "receiver_inventory_complete": True,
        "receiver_arm_confirmed_before_source_start": True,
        "receiver_arm_reply_uptime_us": 9_000_000 + receiver_offset,
    }
    raw, companion, custody, _ = verified_epoch(
        record, through_us=timing["receiver_terminal_uptime_us"], offset_b=b_offset
    )
    reader = open_verified_archive(raw, companion, custody=custody)
    result = reader.project_receiver_window(record, source, timing, proof)
    assert result["availability"] == "available", result
    assert [row["classification"] for row in result["arrivals"]] == [
        "startup",
        "within_sender_window",
        "after_window_during_drain",
    ]
    assert not result["coverage"]["continuously_calibrated"]
    assert len(result["coverage"]["uncovered_reference_intervals_us"]) == 57
    assert result["delivery"]["messages_lower"] == result["delivery"]["messages_upper"] == 1
    assert result["receiver_underflow"] is result["receiver_queue_occupancy"] is None

    timing["eventual_deliveries"][1]["receiver_uptime_us"] = 16_100_000 + receiver_offset
    unavailable = reader.project_receiver_window(record, source, timing, proof)
    assert unavailable["reason"] == "message_2:phase_outside_verified_installed_mapping"
    assert unavailable["delivery"] is None
    assert (
        unavailable["coverage"]["uncovered_reference_intervals_us"]
        == (result["coverage"]["uncovered_reference_intervals_us"])
    )

    bracketed = reader.project_receiver_window(
        record,
        source,
        {
            **timing,
            "eventual_deliveries": [
                timing["eventual_deliveries"][0],
                {"message_id": 4, "receiver_uptime_us": 15_000_000 + receiver_offset},
                timing["eventual_deliveries"][1],
                {"message_id": 5, "receiver_uptime_us": 17_000_000 + receiver_offset},
                timing["eventual_deliveries"][2],
            ],
        },
        proof,
    )
    assert bracketed["availability"] == "available"
    assert bracketed["delivery"]["messages_lower"] == bracketed["delivery"]["messages_upper"] == 3
    gap = bracketed["arrivals"][2]
    assert gap["classification_basis"] == "same_receiver_clock_order"
    assert gap["bracketing_message_ids"] == [4, 5]
    assert gap["estimated_sender_uptime_us"] is gap["uncertainty_us"] is None

    timing["eventual_deliveries"][1]["receiver_uptime_us"] = 13_000_000 + receiver_offset
    ambiguous = reader.project_receiver_window(record, source, timing, proof)
    assert ambiguous["availability"] == "available"
    assert ambiguous["arrivals"][1]["classification"] == "assessment_boundary_ambiguous"
    assert ambiguous["delivery"]["rate_in_sender_window_bps"] is None

    trace = {
        "capacity": {
            "assessment": "consistent",
            "cohort_source_rate_bps": 3200,
            "whole_backlog_growth_bytes": 0,
            "finding": "no_overload_observed",
            "cohort_overflow_messages": 0,
        },
        "intervals": {"production": {"actual_bytes_in_interval": 22_800}},
    }
    finding = _window_finding(result, trace)
    assert finding["assessment_eligible"]
    assert finding["finite_throughput_assessment"]["finding"] == "infeasible"
    finding = _window_finding(ambiguous, trace)
    assert not finding["assessment_eligible"]
    assert finding["assessment_ineligibility_reason"] == "assessment_boundary_ambiguous"

    changed = reader.project_receiver_window(
        record | {"session_id": "000000000000000f"}, source, timing, proof
    )
    assert changed["reason"] == "run_session_or_configuration_changed"

    timing["eventual_deliveries"] = []
    none = reader.project_receiver_window(record, source, timing, proof)
    assert none["delivery"]["rate_in_sender_window_bps"] == 0
    timing["receiver_terminal_uptime_us"] = 69_000_000 + receiver_offset
    early = reader.project_receiver_window(record, source, timing, proof)
    assert early["reason"] == "receiver_coverage_ends_before_sender_window"
    assert early["delivery"] is None

    proof["receiver_inventory_complete"] = False
    unavailable = reader.project_receiver_window(record, source, timing, proof)
    assert unavailable["reason"] == "incomplete_or_inconsistent_receiver_inventory"
    assert unavailable["delivery"] is None
