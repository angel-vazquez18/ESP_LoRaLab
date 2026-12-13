"""Receiver-local message observations from ordinary in-memory firmware transactions."""

import asyncio
from copy import deepcopy
from hashlib import sha256
from uuid import uuid4

import pytest
from test_multi_fragment_radio import Pair
from test_node_control_native import native_library as native_library
from test_voice_workflows import AudioPair

from lora_testbed import memory_observation_v2
from lora_testbed.campaign_plans import digest
from lora_testbed.experiments_v2 import Link
from lora_testbed.host import Host
from lora_testbed.packet_reassembly_evidence import assess_reassembly, summarize_positive_case
from lora_testbed.radio_runs import RadioRunRequest
from lora_testbed.voice_runs import VoiceRunRequest


@pytest.fixture(scope="module")
def saved_pair(tmp_path_factory, native_library):
    async def run():
        host = Host(tmp_path_factory.mktemp("pkt-child"))
        pair = Pair(host, native_library)
        bridge = None
        saved = {}
        try:
            await pair.connect()
            bridge = asyncio.create_task(pair.bridge())
            for direction, size, security, ack in (
                ("A_TO_B", 321, "none", "none"),
                ("B_TO_A", 160, "aes128_gcm", "stop_wait"),
            ):
                child = await host.start_radio(
                    RadioRunRequest(
                        direction=direction,
                        message_bytes=size,
                        security=security,
                        link=Link(guard_us=0, ack_mode=ack),
                    )
                )
                async with asyncio.timeout(15):
                    while host.radio.busy:
                        await asyncio.sleep(0.01)
                identifier = child["id"]
                record = host.radio.get(identifier)
                assert record["status"] == "completed", record.get("error")
                saved[direction] = (
                    record,
                    host.radio.content(identifier, "source").read_bytes(),
                    host.radio.content(identifier, "recovered").read_bytes(),
                )
        finally:
            if bridge is not None:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()
        return saved

    return asyncio.run(run())


def events(record, name, role=None):
    return [
        e
        for e in record["events"]
        if e["name"] == name and e["role"] == (role or record["receiver"])
    ]


@pytest.mark.parametrize(("direction", "sizes"), [("A_TO_B", [160, 160, 1]), ("B_TO_A", [160])])
def test_receiver_local_commit_and_distinct_insertions(saved_pair, direction, sizes):
    record, source, recovered = saved_pair[direction]
    result = assess_reassembly(record, source, recovered)
    assert result["assessment"] == "verified", result
    assert result["verified_sha256"] == sha256(source).hexdigest()
    assert result["context"]["receiver"] == record["receiver"]
    assert (
        result["context"]["nodes"][record["receiver"]]["boot_id"]
        == record["identities"][record["receiver"]]["boot_id"]
    )
    assert [r["payload_bytes"] for r in result["accepted_fragments"]] == sizes
    assert [r["fragment_index"] for r in result["accepted_fragments"]] == list(range(len(sizes)))
    assert result["expected_final_fragment_bytes"] == sizes[-1]
    assert result["missing_ranges"] == [] and result["missing_range_parts"] == []
    accounting = result["delivery_accounting"]
    assert accounting == record["accounting"]
    assert accounting["delivered_messages"] == 1
    assert accounting["data_originals"] == accounting["accepted_fragments"] == len(sizes)
    assert accounting["unique_original_delivery_ratio"] == 1.0
    active = accounting["sender_transfer_window"]["duration_us"]
    assert active > 0 and accounting["goodput_bps"] == 8_000_000 * len(source) / active
    first = events(record, "rx.accepted")[0]
    result_event = events(record, "message.result")[0]
    assert result["phase"]["start_us"] == first["data"]["accepted_us"]
    assert result["phase"]["end_event_seq"] == result_event["event_seq"]
    assert (
        result["reassembly_duration_us"]
        == result_event["data"]["complete_us"] - first["data"]["accepted_us"]
    )
    assert result["memory"]["samples"] == [] and result["memory"]["reason"]
    assert result["memory"]["true_peak_bytes"] is None


@pytest.mark.parametrize(
    ("name", "location", "field", "value"),
    [
        ("rx.accepted", "data", "session_id", "0000000000000001"),
        ("rx.accepted", "data", "message_id", 2),
        ("rx.accepted", "data", "fragment_index", 1),
        ("rx.accepted", "data", "payload_bytes", 159),
        ("rx.accepted", "data", "accepted_us", 1),
        ("rx.frame", "data", "frame_bytes", 201),
        ("rx.frame", "data", "frame_seq", 100),
        ("rx.frame", "data", "crc_ok", False),
        ("rx.frame", "envelope", "boot_id", "previous-boot"),
        ("rx.frame", "envelope", "node_role", "A"),
        ("rx.frame", "envelope", "device_id", "another-device"),
        ("rx.frame", "envelope", "run_id", "77777777-7777-4777-8777-777777777777"),
        ("rx.frame", "envelope", "event_seq", 1),
        ("run.prepared", "data", "config_revision", 100),
        ("message.result", "data", "sha256", "0" * 64),
        ("message.result", "data", "first_fragment_us", 0),
        ("message.result", "data", "complete_us", 2**48),
    ],
)
def test_conflicting_saved_evidence_has_no_receiver_duration(
    saved_pair, name, location, field, value
):
    record, source, recovered = deepcopy(saved_pair["A_TO_B"])
    target = events(record, name)[0]
    (target["data"] if location == "data" else target)[field] = value
    result = assess_reassembly(record, source, recovered)
    assert result["assessment"] == "inconclusive" and result["reason"]
    assert result["reassembly_duration_us"] is None and result["phase"] is None


@pytest.mark.parametrize(
    "changed",
    [
        "source",
        "recovered",
        "claimed_digest",
        "wrong_artifact",
        "applied_link",
        "partial_numbered",
        "stale_member",
        "missing_receipt",
        "duplicate_receipt",
        "duplicated_result",
    ],
)
def test_current_child_and_independent_bytes_are_required(saved_pair, changed):
    record, source, recovered = deepcopy(saved_pair["A_TO_B"])
    rx = record["receiver"]
    if changed == "source":
        source = None
    elif changed == "recovered":
        recovered = source[:-1] + bytes([source[-1] ^ 1])
    elif changed == "claimed_digest":
        record["verification"]["sha256"] = "f" * 64
    elif changed == "wrong_artifact":
        record["readback_manifests"][rx]["artifact_id"] = str(uuid4())
    elif changed == "applied_link":
        record["applied_settings"][rx]["link"]["fragment_payload_bytes"] = 80
    elif changed == "partial_numbered":
        record["message_id"] = 1
    elif changed == "stale_member":
        record.update(wire_run_id=record["id"], numbered_count=5, message_id=2)
    elif changed == "missing_receipt":
        record["events"].remove(events(record, "rx.accepted")[1])
    else:
        name = "rx.accepted" if changed == "duplicate_receipt" else "message.result"
        event = events(record, name)[0]
        record["events"].insert(record["events"].index(event), deepcopy(event))
    result = assess_reassembly(record, source, recovered)
    assert result["assessment"] == "inconclusive" and result["reason"]
    assert result["reassembly_duration_us"] is None and result["verified_sha256"] is None


def test_partial_report_retains_observed_range_parts_without_filling_absences(saved_pair):
    record, source, _ = deepcopy(saved_pair["A_TO_B"])
    rx = record["receiver"]
    for event in events(record, "rx.accepted")[1:]:
        record["events"].remove(event)
    terminal = events(record, "message.result")[0]
    terminal["data"].update(
        status="failed", sha256=None, complete_us=None, missing_count=2, missing_parts=2
    )
    summary = events(record, "run.summary")[0]["data"]
    summary.update(
        stop_reason="timeout",
        failed_messages=1,
        delivered_messages=0,
        accepted_fragments=1,
        useful_delivered_bytes=0,
    )
    record["summaries"][rx] = deepcopy(summary)
    record.update(status="failed", error="receiver timeout")
    for event in record["events"]:
        if event["role"] == rx and event["event_seq"] > terminal["event_seq"]:
            event["event_seq"] += 1
    part = {
        **terminal,
        "event_seq": terminal["event_seq"] + 1,
        "name": "message.missing",
        "data": {"message_id": 1, "part_index": 1, "part_count": 2, "ranges": [[2, 2]]},
    }
    record["events"].insert(record["events"].index(terminal) + 1, part)
    result = assess_reassembly(record, source, None)
    assert result["assessment"] == "inconclusive" and result["phase"] is None
    assert result["missing_range_parts"] == [{"event_seq": part["event_seq"], **part["data"]}]
    assert result["receiver_message_result"]["missing_parts"] == 2
    assert result["expected_sha256"] == sha256(source).hexdigest()
    assert result["verified_sha256"] is None
    assert result["missing_ranges"]["ranges_complete"] is False
    assert "missing_indexes" not in result["missing_ranges"]
    assert [f["fragment_index"] for f in result["accepted_fragments"]] == [0]


def memory_document(record):
    rx = record["receiver"]
    identity = record["identities"][rx]
    first = events(record, "rx.accepted")[0]
    start = first["uptime_us"] + 1
    for event in record["events"]:
        if event["role"] == rx and event["event_seq"] > first["event_seq"]:
            event["event_seq"] += 2
    run = record["id"]
    identifier = str(uuid4())
    minimum = {"internal_free_bytes": 1000, "psram_free_bytes": None}
    rows = []
    for i, reason in enumerate(["start", "stop"]):
        when = start + i * 4
        rows.append(
            {
                "v": 2,
                "kind": "event",
                "device_id": identity["device_id"],
                "boot_id": identity["boot_id"],
                "node_role": rx,
                "event_seq": first["event_seq"] + 1 + i,
                "uptime_us": when + 2,
                "run_id": run,
                "name": "memory.sample",
                "data": {
                    "observation_id": identifier,
                    "sample_index": i,
                    "taken_us": when,
                    "finished_us": when + 1,
                    "stage": "rf_running",
                    "reason": reason,
                    "workload_id": run,
                    "memory": {
                        "internal": {
                            "free_bytes": 1000,
                            "minimum_free_bytes": 900,
                            "largest_free_bytes": 800,
                        },
                        "psram": None,
                        "allocation_failures": 4,
                    },
                    "known_buffers": [
                        {
                            "name": "rf_reassembled",
                            "region": "internal",
                            "requested_bytes": 321,
                            "first_observed_us": start,
                            "generation": 1,
                        }
                    ],
                    "known_requested_bytes": {"internal": 321, "psram": 0, "unknown": 0},
                    "aliases_omitted": 0,
                    "inventory_truncated": False,
                    "overlap_detected": False,
                    "untracked_allocations": True,
                    "measurement_minimum": minimum,
                    "workload_minimum": None,
                    "samples_dropped": 0,
                    "missed_periods": 0,
                },
            }
        )
    return {
        "events": rows,
        "status": {
            "active": False,
            "observation_id": identifier,
            "started_us": start,
            "stopped_us": start + 5,
            "deadline_us": start + 1000000,
            "stop_reason": "stop",
            "deadline_overrun_us": 0,
            "samples_taken": len(rows),
            "samples_dropped": 0,
            "missed_periods": 0,
            "measurement_minimum": minimum,
            "workload_minimum": None,
        },
    }


@pytest.mark.parametrize(
    "changed",
    [
        "none",
        "older_boot",
        "foreign_sequence",
        "embedded_only",
        "unbound_envelope",
        "other_workload",
        "later_member",
        "missing_failure_counter",
        "oversized_count",
    ],
)
def test_memory_is_bound_to_receiver_workload_and_specific_member_interval(saved_pair, changed):
    record, source, recovered = deepcopy(saved_pair["A_TO_B"])
    observation = memory_document(record)
    end = events(record, "message.result")[0]["data"]["complete_us"]
    if changed == "oversized_count":
        observation["status"]["samples_taken"] = 2**52
    for event in observation["events"]:
        if changed == "older_boot":
            event["boot_id"] = "previous-boot"
        elif changed == "foreign_sequence":
            event["event_seq"] += 5000
        elif changed == "unbound_envelope":
            event["run_id"] = None
        elif changed == "other_workload":
            event["data"]["workload_id"] = str(uuid4())
        elif changed == "later_member":
            event["data"]["taken_us"] += end
            event["data"]["finished_us"] += end
            event["uptime_us"] += end
        elif changed == "missing_failure_counter":
            del event["data"]["memory"]["allocation_failures"]
    if changed == "later_member":
        observation["status"]["started_us"] += end
        observation["status"]["stopped_us"] += end
        observation["status"]["deadline_us"] += end
    if changed == "embedded_only":
        position = record["events"].index(events(record, "rx.accepted")[0]) + 1
        record["events"][position:position] = [
            {"role": record["receiver"], **event} for event in observation["events"]
        ]
        observation = None
    result = assess_reassembly(record, source, recovered, memory_record=observation)
    assert result["assessment"] == "verified"
    memory = result["memory"]
    assert not memory["connection_binding_verified"] and memory["true_peak_bytes"] is None
    if changed in {"none", "missing_failure_counter", "embedded_only"}:
        assert memory["complete_collection_verified"] == (changed != "embedded_only")
        assert memory["reason"] is None and len(memory["samples"]) == 2
        assert memory["samples"][0]["named_reassembly_buffers"][0]["requested_bytes"] == 321
        assert memory["samples"][0]["reported_allocation_failures"] == (
            None if changed == "missing_failure_counter" else 4
        )
    else:
        assert memory["samples"] == [] and memory["reason"]


@pytest.mark.parametrize(
    "change",
    ["none", "different_connection", "import", "changed_bytes", "no_memory", "different_profile"],
)
def test_observer_receipt_requires_original_receiver_connection_and_evidence(saved_pair, change):
    record, source, recovered = saved_pair["A_TO_B"]
    raw = {"source": None, "memory": memory_document(record), "parent_run_id": None}
    if change == "no_memory":
        raw["memory"] = None
    receipt = {
        "id": str(uuid4()),
        "origin": "physical_readback",
        "hardware_qualified": False,
        "evidence": raw,
        "evidence_sha256": digest(raw),
        "provenance": {
            "binding": deepcopy(record["physical_bindings"][record["receiver"]]),
            "observer_profile": memory_observation_v2.PROFILE,
            "observer_schema_sha256": memory_observation_v2.schema_digest(),
        },
    }
    if change == "different_connection":
        receipt["provenance"]["binding"]["connection_id"] = str(uuid4())
    elif change == "import":
        receipt["origin"] = "imported_unverified"
    elif change == "changed_bytes":
        raw["memory"]["events"][0]["data"]["memory"]["allocation_failures"] += 1
    elif change == "different_profile":
        receipt["provenance"]["observer_schema_sha256"] = "f" * 64
    result = assess_reassembly(record, source, recovered, memory_assessment=receipt)
    assert result["assessment"] == "verified"
    observed = result["memory"]
    assert observed["true_peak_bytes"] is None
    if change == "none":
        assert observed["connection_binding_verified"]
        assert observed["complete_collection_verified"]
        assert len(observed["samples"]) == 2
        assert observed["observer_evidence"]["id"] == receipt["id"]
        assert observed["observer_evidence"]["sha256"] == receipt["evidence_sha256"]
        assert observed["raw_observer_sample_count"] == 2
    else:
        assert not observed["connection_binding_verified"]
        assert observed["observer_evidence"] is None and not observed["samples"]
        assert "exact receiver binding or evidence" in observed["reason"]


def test_case_summary_keeps_verified_coverage_and_sender_window_separate(saved_pair):
    record, source, recovered = deepcopy(saved_pair["A_TO_B"])
    packet = assess_reassembly(record, source, recovered)
    assert packet["assessment"] == "verified"
    # Same-boot clocks may give both endpoints exactly the same tick.
    packet["reassembly_duration_us"] = 0
    summary = summarize_positive_case([packet], planned_members=2, fragments_per_member=3)
    assert summary["coverage"] == {
        "planned_members": 2,
        "recorded_members": 1,
        "verified_deliveries": 1,
        "planned_fragments": 6,
        "verified_original_fragments": 3,
        "verified_received_fragments": 3,
        "expected_fragments_per_member": 3,
        "original_delivery_ratio": None,
        "complete_message_ratio": None,
    }
    assert summary["receiver_duration"] == {
        "clock_domain": "receiver_boot_uptime_us",
        "samples_us": [0],
        "min_us": 0,
        "median_us": 0,
        "p95_us": 0,
        "max_us": 0,
    }
    sender = summary["sender_goodput"]
    assert sender["verified_bytes"] == len(recovered)
    assert (
        sender["summed_window_us"] == record["accounting"]["sender_transfer_window"]["duration_us"]
    )
    assert sender["bits_per_second"] == record["accounting"]["goodput_bps"]
    observed = summary["receiver_memory"]
    assert observed["raw_observer_samples"] is None and observed["true_peak_bytes"] is None
    assert observed["before_insertion_members"] == observed["in_phase_members"] == 0


def test_case_summary_uses_observed_memory_ranges_and_preserves_absent_counters(saved_pair):
    record, source, recovered = deepcopy(saved_pair["A_TO_B"])
    observation = memory_document(record)
    del observation["events"][0]["data"]["memory"]["allocation_failures"]
    observation["events"][1]["data"]["memory"]["allocation_failures"] = 0
    packet = assess_reassembly(record, source, recovered, memory_record=observation)
    assert packet["assessment"] == "verified"
    result = summarize_positive_case([packet], planned_members=1, fragments_per_member=3)
    assert result["coverage"]["original_delivery_ratio"] == 1
    assert result["coverage"]["complete_message_ratio"] == 1
    observed = result["receiver_memory"]
    assert observed["raw_observer_samples"] == 2 and observed["in_phase_members"] == 1
    assert observed["before_insertion_members"] == 0
    assert observed["during_reassembly"] == {
        "sample_count": 2,
        "ranges": [
            {
                "name": "rf_reassembled",
                "region": "internal",
                "minimum_bytes": 321,
                "maximum_bytes": 321,
                "sample_count": 2,
            }
        ],
        "allocation_failure_counter": {"reported_samples": 1, "minimum": 0, "maximum": 0},
    }


def test_shared_connection_cannot_report_independent_receiver_interval(saved_pair):
    record, source, recovered = deepcopy(saved_pair["A_TO_B"])
    record["physical_bindings"]["B"]["connection_id"] = record["physical_bindings"]["A"][
        "connection_id"
    ]
    result = assess_reassembly(record, source, recovered)
    assert result["assessment"] == "inconclusive"
    assert result["reason"] == "Sender and receiver use the same connection identity"
    assert result["phase"] is None and result["delivery_accounting"] is None


def test_cleanup_snapshot_at_same_clock_tick_preserves_interior_samples(saved_pair):
    record, source, recovered = saved_pair["A_TO_B"]
    observation = memory_document(record)
    interior = [row["event_seq"] for row in observation["events"]]
    delivered = events(record, "message.result")[0]
    end = delivered["data"]["complete_us"]
    late = deepcopy(observation["events"][-1])
    observation["events"][-1]["data"]["reason"] = "periodic"
    late["event_seq"] = delivered["event_seq"] + 1
    late["uptime_us"] = delivered["uptime_us"]
    late["data"].update(
        sample_index=len(interior),
        taken_us=end,
        finished_us=end,
    )
    observation["events"].append(late)
    observation["status"].update(stopped_us=end, samples_taken=len(interior) + 1)
    result = assess_reassembly(record, source, recovered, memory_record=observation)
    assert result["assessment"] == "verified"
    assert result["memory"]["reason"] is None
    assert result["memory"]["excluded_same_timestamp_boundary_samples"] == 1
    assert [sample["event_seq"] for sample in result["memory"]["samples"]] == interior


def test_member_one_needs_explicit_numbered_preparation_and_summary(saved_pair):
    record, source, recovered = deepcopy(saved_pair["A_TO_B"])
    record.update(numbered_count=3, message_id=1, wire_run_id=record["id"], id=str(uuid4()))
    assert assess_reassembly(record, source, recovered)["reassembly_duration_us"] is None
    for role in "AB":
        for name in ("run.prepared", "run.summary"):
            events(record, name, role)[0]["data"]["message_id"] = 1
        record["summaries"][role]["message_id"] = 1
    result = assess_reassembly(record, source, recovered)
    assert result["assessment"] == "verified" and result["context"]["numbered_count"] == 3


def test_phase_uses_first_actual_acceptance_even_if_index_zero_arrived_second(saved_pair):
    record, source, recovered = deepcopy(saved_pair["A_TO_B"])
    for event in record["events"]:
        data = event["data"]
        if (
            event["name"] in {"tx.attempt", "rx.frame", "rx.accepted"}
            and data["fragment_index"] < 2
        ):
            data["fragment_index"] = 1 - data["fragment_index"]
    result = assess_reassembly(record, source, recovered)
    assert result["assessment"] == "verified"
    assert [f["fragment_index"] for f in result["accepted_fragments"]] == [1, 0, 2]
    assert result["phase"]["start_us"] == events(record, "rx.accepted")[0]["data"]["accepted_us"]


@pytest.fixture(scope="module")
def saved_encoded(tmp_path_factory, native_library):
    async def run():
        host = Host(tmp_path_factory.mktemp("encoded-child"))
        pair = AudioPair(host, native_library)
        bridge = None
        try:
            await pair.connect()
            bridge = asyncio.create_task(pair.bridge())
            parent = await host.start_voice(
                VoiceRunRequest(source="microphone", sample_count=4800, include_comparisons=False)
            )
            async with asyncio.timeout(25):
                await host.voice.task
            view = host.voice.inspect(parent["id"])
            identifier = view["record"]["radio_run_id"]
            return (
                host.radio.get(identifier),
                host.radio.content(identifier, "source").read_bytes(),
                host.radio.content(identifier, "recovered").read_bytes(),
                view["files"]["encoded"],
            )
        finally:
            if bridge is not None:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    return asyncio.run(run())


@pytest.mark.parametrize(
    "changed",
    [
        "none",
        "missing_codec_output",
        "different_codec_digest",
        "different_codec_size",
        "different_source_id",
        "different_recovered_parent",
        "different_readback",
        "missing_connection",
        "foreign_event_boot",
        "backwards_publication",
    ],
)
def test_encoded_phase_requires_bound_codec_output_and_local_events(saved_encoded, changed):
    record, source, recovered, codec = deepcopy(saved_encoded)
    rx = record["receiver"]
    if changed == "missing_codec_output":
        codec = None
    elif changed == "different_codec_digest":
        codec["sha256"] = "0" * 64
    elif changed == "different_codec_size":
        codec["length_bytes"] += 1
    elif changed == "different_source_id":
        codec["manifest"]["artifact_id"] = str(uuid4())
    elif changed == "different_recovered_parent":
        record["readback_manifests"][rx]["source_artifact_id"] = str(uuid4())
    elif changed == "different_readback":
        recovered = recovered[:-1]
    elif changed == "missing_connection":
        del record["physical_bindings"][rx]["connection_id"]
    elif changed == "foreign_event_boot":
        events(record, "rx.accepted")[0]["boot_id"] = "foreign-boot"
    elif changed == "backwards_publication":
        events(record, "message.result")[0]["data"]["complete_us"] = 1
    result = assess_reassembly(record, source, recovered, encoded_source=codec)
    if changed == "none":
        assert result["assessment"] == "verified", result["reason"]
        assert result["reassembly_duration_us"] >= 0
        assert result["verified_sha256"] == sha256(source).hexdigest()
        assert [row["payload_bytes"] for row in result["accepted_fragments"]] == [160, 80]
    else:
        assert result["assessment"] == "inconclusive" and result["reason"]
        assert result["reassembly_duration_us"] is None and result["phase"] is None
        assert result["verified_sha256"] is None
