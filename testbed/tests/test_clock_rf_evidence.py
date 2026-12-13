"""Join retained ordinary DATA records by both nodes' original identities and phases."""

import hashlib
from copy import deepcopy
from uuid import uuid4

import pytest

from lora_testbed import clock_analysis, run_protocol_v2
from lora_testbed.clock_rf_evidence import (
    matched_member_observation,
    project_known_data,
    radio_clock_context,
)
from lora_testbed.experiments_v2 import (
    KnownDataPlan,
    KnownDataSpec,
    Link,
    airtime_us,
    known_data,
    ldro_enabled,
)
from lora_testbed.live_clock import LiveClockCollector


def fixture(direction="A_TO_B", *, fragments=2, protected=False):
    sender, receiver = direction[0], direction[-1]
    size = fragments * 32 - 3
    plan = KnownDataPlan(
        link=Link(fragment_payload_bytes=32),
        spec=KnownDataSpec(
            message_count=1,
            message_bytes=size,
            direction=direction,
            security="aes128_gcm" if protected else "none",
        ),
    )
    member = 3
    expected = hashlib.sha256(known_data(plan.spec.source_seed, member, size)).hexdigest()
    wire = str(uuid4())
    session = "0000000000000003"
    identities, applied, captures, summaries = {}, {}, {}, {}
    starts = {"A": 10_000_000, "B": 5_000_000}
    for role in ("A", "B"):
        ident = {"device_id": "node-" + role, "boot_id": role + ":3"}
        captures[role.lower()] = dict(
            identity=dict(ident, capture_id=str(uuid4())), quantum_us=1, edges=[]
        )
        limits = {
            "execution": {
                "profile": run_protocol_v2.EXECUTION_PROFILE,
                "schema_sha256": run_protocol_v2.schema_digest(),
            },
            "execution_limits": {"irq_timestamp_phase": "task_observed_dio1"},
        }
        identities[role] = dict(ident, capabilities={"resource_limits": limits})
        applied[role] = {
            "radio": dict(plan.radio.model_dump(), ldro_enabled=ldro_enabled(plan.radio)),
            "link": plan.link.model_dump(),
            "config_revision": 1,
        }
        summaries[role] = {
            "session_id": session,
            "message_id": member,
            "role": "sender" if role == sender else "receiver",
            "config_revision": 1,
            "telemetry_drops": 0,
        }
    events = []
    sequence = {"A": 0, "B": 0}

    def event(role, name, data, local_us):
        sequence[role] += 1
        events.append(
            dict(
                v=2,
                kind="event",
                role=role,
                node_role=role,
                name=name,
                data=data,
                run_id=wire,
                uptime_us=local_us,
                device_id=identities[role]["device_id"],
                boot_id=identities[role]["boot_id"],
                event_seq=sequence[role],
            )
        )

    for i in range(fragments):
        identity = dict(session_id=session, message_id=member, fragment_index=i, frame_seq=17 + i)
        offset = 50_000 + i * 180_000
        fragment = min(32, size - 32 * i)
        length = 40 + fragment + (16 if protected else 0)
        tx, rx = starts[sender] + offset, starts[receiver] + offset + 90_000
        event(
            sender,
            "tx.attempt",
            dict(
                identity,
                frame_type="data",
                frame_bytes=length,
                attempt_index=1,
                status="completed",
                tx_command_us=tx,
                tx_done_us=tx + 89_000,
            ),
            tx + 89_010,
        )
        event(
            receiver,
            "rx.frame",
            dict(
                identity,
                source_role=sender,
                frame_type="data",
                frame_bytes=length,
                rx_done_us=rx,
                rssi_dbm=-51.5,
                snr_db=6.0,
                crc_ok=True,
            ),
            rx + 10,
        )
        event(
            receiver,
            "rx.accepted",
            dict(identity, source_role=sender, payload_bytes=fragment, accepted_us=rx + 100),
            rx + 110,
        )
    delivery = dict(
        message_id=member,
        status="delivered",
        message_bytes=size,
        sha256=expected,
        fragment_count=fragments,
        missing_count=0,
        missing_parts=0,
        first_fragment_us=starts[receiver] + 140_000,
        complete_us=rx + 500,
    )
    event(receiver, "message.result", delivery, rx + 510)
    rec = dict(
        id=str(uuid4()),
        wire_run_id=wire,
        session_id=session,
        message_id=member,
        numbered_count=6,
        sender=sender,
        receiver=receiver,
        execution_schema_sha256=run_protocol_v2.schema_digest(),
        plan=plan.model_dump(),
        applied_settings=applied,
        identities=identities,
        status="completed",
        evidence_error=None,
        verification={"bytes_equal": True, "length_bytes": size, "sha256": expected},
        events=events,
        summaries=summaries,
    )
    evidence = clock_analysis.ClockEvidence.model_validate(
        {
            **captures,
            "calibration_id": str(uuid4()),
            "pulse_interval_tolerance_us": 50,
            "capture_bounds": {"evidence_sha256": "c" * 64, "skew_us": 10, "drift_ppm": 20},
        }
    )
    context = radio_clock_context(rec)
    collector = LiveClockCollector(context, evidence)
    for i in range(32):
        for role, capture in (("A", evidence.a), ("B", evidence.b)):
            collector.add_edge(
                context,
                role,
                capture.identity,
                {"index": i, "local_us": starts[role] - (31 - i) * 100_000},
            )
    return rec, collector


def select(rec, name, index=0):
    return [ev for ev in rec["events"] if ev["name"] == name][index]


def test_live_single_fragment_requires_both_original_phases_and_current_captures():
    rec, collector = fixture(fragments=1, protected=True)
    raw = collector.snapshot()["raw_capture"]
    clocks = {r: raw[r.lower()]["identity"] for r in "AB"}
    obs = matched_member_observation(rec, clocks)
    assert obs.application_accept_us > obs.rx_done_us
    assert obs.sender_clock.capture_id == clocks["A"]["capture_id"]
    wrong_boot = {**clocks, "B": {**clocks["B"], "boot_id": "B:2"}}
    with pytest.raises(ValueError, match="different device or clock boot"):
        matched_member_observation(rec, wrong_boot)
    rec["events"].remove(select(rec, "message.result"))
    with pytest.raises(ValueError, match="matched RF arrival and application acceptance"):
        matched_member_observation(rec, clocks)


@pytest.mark.parametrize("direction", ["A_TO_B", "B_TO_A"])
@pytest.mark.parametrize("protected", [False, True])
def test_binds_numbered_child_and_two_node_software_phases(direction, protected):
    rec, collector = fixture(direction, protected=protected)
    report = project_known_data(rec, collector, evidence_source="software_fixture")
    assert report["reason"] is None and report["child_run_id"] == rec["id"]
    assert report["context"]["run_id"] == rec["wire_run_id"] and report["message_id"] == 3
    assert report["valid_rx_intervals"] == 2 and report["valid_application_intervals"] == 1
    assert report["hardware_validated"] is False and report["physical_waveform_delay_us"] is None
    assert report["receiver_timestamp_phase"] == "task_observed_dio1"
    first, last = report["observations"]
    assert first["application_phase_reason"] == "fragment_did_not_complete_message"
    assert first["projection"]["tx_command_to_application_accept_us"] is None
    assert last["projection"]["tx_command_to_application_accept_us"] == 90_500
    for row in (first, last):
        assert (
            row["projection"]["valid"] and row["projection"]["tx_command_to_rx_done_us"] == 90_000
        )
        assert row["projection"]["uncertainty_us"] >= 12
        assert (
            row["tx_command_to_tx_done_us"] == 89_000
            and row["rx_done_to_fragment_accept_us"] == 100
        )
        assert row["modeled_airtime_us"] == airtime_us(
            KnownDataPlan.model_validate(rec["plan"]).radio, row["frame_bytes"]
        )
    assert last["event_sequences"]["message.result"] == [select(rec, "message.result")["event_seq"]]


@pytest.mark.parametrize(
    ("mutation", "reason"),
    [
        ("missing_rx", "missing_receive_frame"),
        ("ack_instead", "missing_receive_frame"),
        ("rx_sequence", "receive_frame_identity_length_crc_or_time_mismatch"),
        ("rx_crc", "receive_frame_identity_length_crc_or_time_mismatch"),
        ("ambiguous_tx", "ambiguous_transmissions"),
        ("ambiguous_rx", "ambiguous_receive_frames"),
        ("wire_hash", "wire_hash_mismatch"),
    ],
)
def test_ambiguous_attempts_or_frames_never_produce_a_delay(mutation, reason):
    rec, collector = fixture(fragments=1)
    tx, rx = select(rec, "tx.attempt"), select(rec, "rx.frame")
    if mutation == "missing_rx":
        rec["events"].remove(rx)
    elif mutation == "ack_instead":
        rx["data"]["frame_type"] = "ack"
    elif mutation == "rx_sequence":
        rx["data"]["frame_seq"] += 1
    elif mutation == "rx_crc":
        rx["data"]["crc_ok"] = False
    elif mutation == "wire_hash":
        tx["data"]["wire_sha256"], rx["data"]["wire_sha256"] = "a" * 64, "b" * 64
    else:
        entry = tx if mutation == "ambiguous_tx" else rx
        next_row = deepcopy(entry)
        for ev in rec["events"]:
            if ev["role"] == entry["role"] and ev["event_seq"] > entry["event_seq"]:
                ev["event_seq"] += 1
        next_row["event_seq"] += 1
        rec["events"].insert(rec["events"].index(entry) + 1, next_row)
    output = project_known_data(rec, collector)
    assert output["observations"][0]["projection"]["reason"] == reason
    assert output["valid_rx_intervals"] == 0 and not collector.snapshot()["observations"]


@pytest.mark.parametrize(
    "mutation", ["boot", "wire_run", "node_role", "event_sequence", "event_time", "summary"]
)
def test_copying_events_between_runs_or_boots_is_rejected(mutation):
    rec, collector = fixture()
    rx = select(rec, "rx.accepted")
    if mutation == "summary":
        rec["summaries"][rec["receiver"]]["config_revision"] += 1
    elif mutation == "boot":
        rx["boot_id"] = "other"
    elif mutation == "wire_run":
        rx["run_id"] = rec["id"]
    elif mutation == "node_role":
        rx["node_role"] = rec["sender"]
    elif mutation == "event_time":
        rx["uptime_us"] = 1
    else:
        rx["event_seq"] = 1
    report = project_known_data(rec, collector)
    assert report["reason"] and not report["observations"]
    assert not collector.snapshot()["observations"]


@pytest.mark.parametrize(
    "mutation",
    ["missing_accept", "missing_result", "wrong_digest", "wrong_clock", "readback_mismatch"],
)
def test_fragment_and_verified_app_delivery_are_independent_of_receive_done(mutation):
    rec, collector = fixture(fragments=1)
    if mutation == "missing_accept":
        rec["events"].remove(select(rec, "rx.accepted"))
    elif mutation == "missing_result":
        rec["events"].remove(select(rec, "message.result"))
    elif mutation == "wrong_digest":
        select(rec, "message.result")["data"]["sha256"] = "5" * 64
    elif mutation == "wrong_clock":
        select(rec, "message.result")["data"]["complete_us"] = select(rec, "rx.frame")["data"][
            "rx_done_us"
        ]
    else:
        rec["verification"]["bytes_equal"] = False
    row = project_known_data(rec, collector)["observations"][0]
    assert row["projection"]["tx_command_to_rx_done_us"] == 90_000
    assert row["projection"]["tx_command_to_application_accept_us"] is None
    assert row["application_phase_reason"] == "message_delivery_unverified"


def test_unknown_basis_or_settings_and_missing_mapping_preserve_local_values():
    rec, collector = fixture(fragments=1)
    local = project_known_data(rec)["observations"][0]
    assert (
        local["projection"]["reason"] == "missing_calibration"
        and local["tx_command_to_tx_done_us"] == 89_000
    )
    assert local["fragment_accepted_us"] and local["message_complete_us"]
    rec["applied_settings"]["A"]["config_revision"] = 2
    rec["summaries"]["A"]["config_revision"] = 2
    assert (
        project_known_data(rec, collector)["observations"][0]["projection"]["reason"]
        == "run_session_or_configuration_changed"
    )
    del rec["identities"][rec["receiver"]]["capabilities"]["resource_limits"]["execution_limits"][
        "irq_timestamp_phase"
    ]
    rec["host_transaction"] = {"elapsed_ns": 1}
    assert (
        project_known_data(rec, collector)["observations"][0]["projection"]["reason"]
        == "receiver_observation_phase_unknown"
    )


def test_repeated_saved_analysis_reuses_frame_without_double_count_or_phase_replacement():
    rec, collector = fixture()
    first = project_known_data(rec, collector)
    assert first == project_known_data(rec, collector)
    assert len(collector.snapshot()["observations"]) == 2
    copied = dict(rec, id=str(uuid4()))
    assert project_known_data(copied, collector)["valid_rx_intervals"] == 2
    assert len(collector.snapshot()["observations"]) == 2
    select(rec, "tx.attempt")["data"]["tx_command_us"] -= 1
    conflicting = project_known_data(rec, collector)
    assert (
        conflicting["observations"][0]["projection"]["reason"]
        == "conflicting_saved_frame_projection"
    )
    assert len(collector.snapshot()["observations"]) == 2
    collector.invalidate("capture_overflow")
    assert project_known_data(rec, collector)["valid_rx_intervals"] == 0


def test_rejects_unbound_members_and_oversized_work_before_clock_mutation():
    rec, collector = fixture()
    missing = deepcopy(rec)
    del missing["numbered_count"]
    assert project_known_data(missing, collector)["reason"] == "incomplete_numbered_member_identity"
    rec["plan"]["spec"]["message_bytes"] = 65536
    assert project_known_data(rec, collector)["reason"] == "calibration_observation_limit"
    assert not collector.snapshot()["observations"]
