"""Exercise saved-only calibration and RF event joins with attributed, isolated inputs."""

import hashlib
import json
from copy import deepcopy
from fractions import Fraction
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_clock_rf_evidence import fixture

from lora_testbed import clock_analysis as clock
from lora_testbed import time02_acquisition as acquisition
from lora_testbed.app import create_app
from lora_testbed.clock_rf_evidence import project_known_data, radio_clock_context
from lora_testbed.live_clock import LiveClockCollector
from lora_testbed.source_protocol_v2 import Status


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def setup_epoch(direction="A_TO_B", *, count=32, instrument=b"isolated measurement fixture"):
    record, baseline = fixture(direction)
    snap = baseline.snapshot()["raw_capture"]
    if instrument:
        snap["capture_bounds"]["evidence_sha256"] = digest(instrument)
    else:
        snap["capture_bounds"] = None
    edges = {role: snap[role.lower()].pop("edges") for role in ("A", "B")}
    for role in ("A", "B"):
        snap[role.lower()]["edges"] = []
    context = radio_clock_context(record)
    collector = LiveClockCollector(context, clock.ClockEvidence.model_validate(snap))
    bindings = {
        role: {
            **{k: record["identities"][role][k] for k in ("device_id", "boot_id")},
            "role": role,
            "connection_id": str(uuid4()),
        }
        for role in ("A", "B")
    }
    record["physical_bindings"] = deepcopy(bindings)
    record["cleanup"] = {"confirmed": True, "session_retained": True}
    for i in range(count):
        for role in ("A", "B"):
            collector.add_edge(context, role, snap[role.lower()]["identity"], edges[role][i])
    return record, collector, bindings, instrument, edges


def test_dashboard_api_accepts_exact_saved_acquisition_and_rejects_wrong_hash(
    tmp_path, monkeypatch
):
    record, collector, bindings, instrument, _ = setup_epoch()
    record["finished_at"] = "2026-12-11T14:00:00+00:00"
    raw = acquisition.seal_acquisition(collector, bindings, instrument)
    with TestClient(create_app(data_dir=tmp_path)) as client:
        monkeypatch.setattr(client.app.state.host.radio, "get", lambda _: record)
        path = f"/api/radio/runs/{record['id']}/timing/acquisition"
        reply = client.post(path, content=raw, params={"expected_archive_sha256": digest(raw)})
        assert reply.status_code == 200, reply.text
        assert reply.json()["radio_timing"]["valid_rx_intervals"] == 2
        assert reply.json()["hardware_validated"] is False
        assert (
            client.post(path, content=raw, params={"expected_archive_sha256": "0" * 64}).status_code
            == 400
        )
        assert (
            client.post(path, content=b"x" * (acquisition.MAX_ARCHIVE_BYTES + 1)).status_code == 413
        )


@pytest.mark.parametrize("direction", ["A_TO_B", "B_TO_A"])
def test_bound_archive_replays_existing_event_phases_in_both_directions(direction):
    record, collector, bindings, instrument, _ = setup_epoch(direction)
    original = project_known_data(record, collector)
    before = collector.snapshot()
    raw = acquisition.seal_acquisition(collector, bindings, instrument)
    assert raw == acquisition.seal_acquisition(collector, bindings, instrument)
    report = acquisition.project_saved_acquisition(record, raw, expected_archive_sha256=digest(raw))
    assert report["capture_sha256"] == before["canonical_capture_sha256"]
    assert report["instrument_evidence_sha256"] == digest(instrument)
    assert report["archive_sha256"] == digest(raw)
    assert report["capture_bindings"] == bindings and report["hardware_validated"] is False
    assert report["raw_capture"] == before["raw_capture"]
    assert report["mapping_updates"] == before["mapping_updates"]
    assert report["recorded_observations"][0]["raw"] == before["observations"][0]["raw"]
    assert report["radio_timing"] == original
    assert before == collector.snapshot()
    assert original["valid_rx_intervals"] == 2 and original["valid_application_intervals"] == 1
    assert original["physical_waveform_delay_us"] is None


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ("boot", "device_boot_or_capture_changed"),
        ("connection", "capture_connection_binding_changed"),
        ("session", "run_session_or_configuration_changed"),
        ("settings", "run_session_or_configuration_changed"),
        ("missing", "missing_run_context_or_binding"),
        ("running", "incomplete_saved_radio_run"),
        ("unclosed", "missing_saved_run_cleanup"),
    ],
)
def test_changed_owner_or_incomplete_run_excludes_all_delays(change, reason):
    record, collector, bindings, instrument, _ = setup_epoch()
    raw = acquisition.seal_acquisition(collector, bindings, instrument)
    if change == "boot":
        record["identities"]["A"]["boot_id"] = "another-boot"
    elif change == "connection":
        record["physical_bindings"]["A"]["connection_id"] = str(uuid4())
    elif change == "settings":
        record["applied_settings"]["A"]["config_revision"] += 1
    elif change == "session":
        record["session_id"] = "0000000000000004"
    elif change == "missing":
        del record["physical_bindings"]
    elif change == "running":
        record["status"] = "running"
    else:
        record["cleanup"]["confirmed"] = False
    report = acquisition.project_saved_acquisition(record, raw)
    assert report["reason"] == reason
    assert report["radio_timing"]["valid_rx_intervals"] == 0
    assert report["radio_timing"]["valid_application_intervals"] == 0
    assert len(report["raw_capture"]["a"]["edges"]) == 32


@pytest.mark.parametrize("condition", ["extra", "expired", "reset", "unpaired", "partial"])
def test_failed_and_partial_epochs_keep_raw_inputs_and_never_recover_an_old_fit(condition):
    record, collector, bindings, instrument, edges = setup_epoch(
        count=10 if condition == "partial" else 32
    )
    raw_capture = collector.snapshot()["raw_capture"]
    capture = raw_capture["a"]["identity"]
    context = radio_clock_context(record)
    last = edges["A"][-1]
    if condition == "extra":
        collector.add_edge(context, "A", capture, last)
        reason = "missing_duplicate_or_reordered_pulse"
    elif condition == "expired":
        collector.expire_if_stale(context, "A", capture, last["local_us"] + clock.MAX_AGE_US + 1)
        reason = "calibration_expired"
    elif condition == "reset":
        collector.add_edge(context, "A", dict(capture, boot_id="new-boot"), last)
        reason = "device_boot_or_capture_changed"
    elif condition == "unpaired":
        collector.add_edge(
            context, "A", capture, {"index": 32, "local_us": last["local_us"] + 100_000}
        )
        reason = "unpaired_capture_edges_at_seal"
    else:
        reason = "incorrect_pulse_count"
    snapshot = collector.snapshot()
    report = acquisition.project_saved_acquisition(
        record, acquisition.seal_acquisition(collector, bindings, instrument)
    )
    assert report["capture_state"] == collector.state
    assert report["invalidation"] == snapshot["invalidation"]
    assert report["raw_capture"] == snapshot["raw_capture"]
    assert report["reason"] == reason
    assert report["radio_timing"]["valid_rx_intervals"] == 0
    for row in report["radio_timing"]["observations"]:
        assert row["tx_command_us"] is not None
        assert row["projection"]["tx_command_to_rx_done_us"] is None


def test_no_trace_allows_saving_incomplete_raw_capture_only():
    record, collector, bindings, _, _ = setup_epoch(count=8, instrument=b"")
    report = acquisition.project_saved_acquisition(
        record, acquisition.seal_acquisition(collector, bindings, b"")
    )
    assert report["instrument_evidence_sha256"] is None
    assert report["reason"] == "incorrect_pulse_count"


def test_prior_exclusion_at_collection_is_not_made_valid_by_later_edges():
    record, collector, bindings, instrument, edges = setup_epoch(count=31)
    original = project_known_data(record, collector)
    assert original["valid_rx_intervals"] == 0
    for role in ("A", "B"):
        ident = collector.snapshot()["raw_capture"][role.lower()]["identity"]
        collector.add_edge(radio_clock_context(record), role, ident, edges[role][-1])
    report = acquisition.project_saved_acquisition(
        record, acquisition.seal_acquisition(collector, bindings, instrument)
    )
    assert report["capture_state"] == "ready"
    assert report["radio_timing"]["valid_rx_intervals"] == 0
    assert {r["projection"]["reason"] for r in report["radio_timing"]["observations"]} == {
        "incorrect_pulse_count"
    }


def test_reject_wrong_source_binding_wrong_file_and_size_limits():
    _, collector, bindings, instrument, _ = setup_epoch()
    wrong = deepcopy(bindings)
    wrong["A"]["device_id"] = wrong["B"]["device_id"]
    with pytest.raises(ValueError, match="binding"):
        acquisition.seal_acquisition(collector, wrong, instrument)
    with pytest.raises(ValueError, match="Instrument bytes"):
        acquisition.seal_acquisition(collector, bindings, instrument + b"x")
    with pytest.raises(ValueError, match="size"):
        acquisition.seal_acquisition(
            collector, bindings, b"x" * (acquisition.MAX_INSTRUMENT_BYTES + 1)
        )
    with pytest.raises(ValueError, match="size"):
        acquisition.project_saved_acquisition({}, b" " * (acquisition.MAX_ARCHIVE_BYTES + 1))


@pytest.mark.parametrize(
    "bad",
    [
        "format",
        "payload_digest",
        "instrument",
        "capture_digest",
        "fit",
        "state",
        "physical",
        "duplicate",
        "malformed",
        "nan",
    ],
)
def test_reject_corrupt_or_unrecognized_archives_even_without_external_digest(bad):
    record, collector, bindings, instrument, _ = setup_epoch()
    raw = acquisition.seal_acquisition(collector, bindings, instrument)
    with pytest.raises(ValueError, match="expected archive"):
        acquisition.project_saved_acquisition(record, raw, expected_archive_sha256="0" * 64)
    bundle = json.loads(raw)
    payload = bundle["payload"]
    if bad == "format":
        bundle["format"] = "clock.sample"
    elif bad == "capture_digest":
        payload["capture"]["a"]["edges"][0]["local_us"] += 1
    elif bad == "instrument":
        payload["instrument_base64"] = "YmFk"
    elif bad == "fit":
        payload["mapping_updates"] = []
    elif bad == "state":
        payload["state"] = "collecting"
    elif bad == "physical":
        payload["hardware_validated"] = True
    packed = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    bundle["payload_sha256"] = digest(packed) if bad != "payload_digest" else "0" * 64
    corrupted = json.dumps(bundle).encode()
    if bad == "duplicate":
        corrupted = b'{"payload":0,' + corrupted[1:]
    elif bad == "malformed":
        corrupted = b"{"
    elif bad == "nan":
        corrupted = b'{"format":NaN}'
    with pytest.raises(ValueError):
        acquisition.project_saved_acquisition(record, corrupted)


def test_archived_observations_count_towards_the_epoch_limit():
    record, collector, bindings, instrument, _ = setup_epoch()
    context = radio_clock_context(record)
    for i in range(clock.MAX_OBSERVATIONS):
        collector.project_voice(context, {"clip_id": f"local-{i}", "sender_role": "A"})
    raw = acquisition.seal_acquisition(collector, bindings, instrument)
    report = acquisition.project_saved_acquisition(record, raw)
    assert len(report["recorded_observations"]) == clock.MAX_OBSERVATIONS
    assert report["radio_timing"]["valid_rx_intervals"] == 0
    assert report["reason"] == "calibration_observation_limit"


def test_archived_conflicting_frame_inputs_do_not_replace_saved_rf_events():
    record, collector, bindings, instrument, _ = setup_epoch()
    validated = project_known_data(record, collector)
    conflict = deepcopy(validated["observations"][0]["projection"]["raw"])
    conflict["tx_command_us"] += 10
    collector.project_frame(radio_clock_context(record), conflict)
    report = acquisition.project_saved_acquisition(
        record, acquisition.seal_acquisition(collector, bindings, instrument)
    )
    rows = report["radio_timing"]["observations"]
    assert rows[0]["projection"]["reason"] == "conflicting_saved_frame_projection"
    assert rows[1]["projection"]["valid"] and report["radio_timing"]["valid_rx_intervals"] == 1


def test_exact_maximum_instrument_file_with_full_capture_horizon():
    instrument = b"z" * acquisition.MAX_INSTRUMENT_BYTES
    record, collector, bindings, _, edges = setup_epoch(instrument=instrument)
    context, capture = radio_clock_context(record), collector.snapshot()["raw_capture"]
    for i in range(32, clock.MAX_CAPTURE_EDGES):
        for role in ("A", "B"):
            collector.add_edge(
                context,
                role,
                capture[role.lower()]["identity"],
                {
                    "index": i,
                    "local_us": edges[role][-1]["local_us"] + (i - 31) * clock.INTERVAL_US,
                },
            )
    raw = acquisition.seal_acquisition(collector, bindings, instrument)
    assert len(raw) <= acquisition.MAX_ARCHIVE_BYTES
    report = acquisition.project_saved_acquisition(record, raw)
    assert report["capture_state"] == "ready"
    assert len(report["mapping_updates"]) == clock.MAX_CAPTURE_EDGES - 31
    assert report["reason"] is None and report["radio_timing"]["valid_rx_intervals"] == 2


def fixed_window_capture(
    record,
    *,
    offset_a=100_000,
    offset_b=1_100_000,
    step_b=100_001,
    count=800,
    skipped=False,
    skew_us=7,
):
    instrument = b"Synthetic isolated fixture affine capture bounds"
    capture = clock.ClockEvidence(
        calibration_id=str(uuid4()),
        **{
            role.lower(): {
                "identity": {
                    **{key: record["identities"][role][key] for key in ("device_id", "boot_id")},
                    "capture_id": str(uuid4()),
                },
                "quantum_us": 1,
                "edges": [],
            }
            for role in "AB"
        },
        pulse_interval_tolerance_us=100,
        capture_bounds={"evidence_sha256": digest(instrument), "skew_us": skew_us, "drift_ppm": 5},
    )
    context = radio_clock_context(record)
    collector = LiveClockCollector(context, capture)
    for index in range(count):
        for role, offset, step in (("A", offset_a, 100_000), ("B", offset_b, step_b)):
            collector.add_edge(
                context,
                role,
                getattr(capture, role.lower()).identity,
                {
                    "index": index + (1 if skipped and index == 35 and role == "A" else 0),
                    "local_us": offset + step * index,
                },
            )
    return acquisition.seal_acquisition(collector, record["physical_bindings"], instrument)


def window_inputs(direction):
    record, _, _, _, _ = setup_epoch(direction, count=0)
    for field in ("wire_run_id", "message_id", "numbered_count"):
        record.pop(field, None)
    record["plan"]["spec"].update(
        catalog_id="VOICE-03",
        source="fixed_rate_encoded",
        security="aes128_gcm",
        source_duration_ms=60_000,
        max_duration_ms=90_000,
        message_bytes=1200,
        message_count=20,
    )
    start = 10_000_000
    source = Status.model_validate(
        {
            **{
                key: False if field.annotation is bool else 0
                for key, field in Status.model_fields.items()
            },
            "phase": 3,
            "started_us": start,
            "production_end_us": start + 60_000_000,
            "drain_deadline_us": start + 90_000_000,
        }
    )

    def receive_at(sender_us):
        scale = Fraction(100_000, 100_001)
        if direction == "A_TO_B":
            return round((sender_us - 100_000) / scale + 1_100_000)
        return round((sender_us - 1_100_000) * scale + 100_000)

    offsets = (2_999_000, 3_000_000, 4_000_000, 60_000_000, 61_000_000, 63_010_000)
    timing = {
        "sender_terminal_uptime_us": start + 63_000_000,
        "receiver_terminal_uptime_us": receive_at(start + 65_000_000),
        "eventual_deliveries": [
            {"message_id": index + 1, "receiver_uptime_us": receive_at(start + offset)}
            for index, offset in enumerate(offsets)
        ],
    }
    return record, source, timing


@pytest.mark.parametrize("direction", ["A_TO_B", "B_TO_A"])
def test_fixed_rate_receiver_window_uses_rolling_maps_and_bounds_both_edges(direction):
    record, source, timing = window_inputs(direction)
    raw = fixed_window_capture(record)
    report = acquisition.project_saved_receiver_window(
        record,
        raw,
        source,
        timing,
        expected_archive_sha256=digest(raw),
    )
    assert report["availability"] == "available", report
    assert report["hardware_validated"] is False and report["receiver_underflow"] is None
    assert [row["classification"] for row in report["arrivals"]] == [
        "startup",
        "assessment_boundary_ambiguous",
        "within_sender_window",
        "assessment_boundary_ambiguous",
        "after_window_during_drain",
        "after_sender_drain",
    ]
    assert len({row["calibration_update_pulse_index"] for row in report["arrivals"]}) >= 5
    assert all(7 <= row["uncertainty_us"] <= 12 for row in report["arrivals"])
    assert report["delivery"] == {
        "assessment_duration_us": 57_000_000,
        "eventual_verified_messages": 6,
        "messages_lower": 1,
        "messages_upper": 3,
        "useful_bytes_lower": 1200,
        "useful_bytes_upper": 3600,
        "rate_lower_bps": 1200 * 8 / 57,
        "rate_upper_bps": 3600 * 8 / 57,
        "rate_in_sender_window_bps": None,
    }


@pytest.mark.parametrize(
    ("condition", "reason"),
    [
        ("expiry", "calibration_expired"),
        ("unpaired", "missing_duplicate_or_reordered_pulse"),
        ("unbounded", "uncertainty_exceeds_limit"),
        ("session", "run_session_or_configuration_changed"),
        ("configuration", "run_session_or_configuration_changed"),
        ("connection", "capture_connection_binding_changed"),
        ("early_receiver", "receiver_coverage_ends_before_sender_window"),
    ],
)
def test_fixed_rate_ineligible_window_never_infers_zero_received(condition, reason):
    record, source, timing = window_inputs("A_TO_B")
    raw = fixed_window_capture(
        record,
        count=40 if condition == "expiry" else 800,
        skipped=condition == "unpaired",
        skew_us=2000 if condition == "unbounded" else 7,
    )
    match condition:
        case "session":
            record["session_id"] = "0000000000000010"
        case "configuration":
            record["applied_settings"]["A"]["config_revision"] += 1
        case "connection":
            record["physical_bindings"]["A"]["connection_id"] = str(uuid4())
        case "early_receiver":
            timing["receiver_terminal_uptime_us"] = 50_000_000
    timing["eventual_deliveries"] = []
    report = acquisition.project_saved_receiver_window(
        record,
        raw,
        source,
        timing,
        expected_archive_sha256=digest(raw),
    )
    assert report["availability"] == "unavailable"
    assert report["reason"] == reason and report["delivery"] is None
    assert report["arrivals"] == []


def test_exact_empty_receiver_inventory_gets_zero_if_window_is_eligible():
    record, source, timing = window_inputs("A_TO_B")
    raw = fixed_window_capture(record)
    timing["eventual_deliveries"] = []
    available = acquisition.project_saved_receiver_window(
        record, raw, source, timing, expected_archive_sha256=digest(raw)
    )
    assert available["availability"] == "available" and available["arrivals"] == []
    assert available["delivery"]["eventual_verified_messages"] == 0
    assert available["delivery"]["rate_in_sender_window_bps"] == 0
