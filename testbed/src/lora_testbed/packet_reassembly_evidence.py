"""Verify receiver-local reassembly of known data or a bound encoded voice artifact."""

from hashlib import sha256
from math import ceil
from statistics import median

from pydantic import TypeAdapter, ValidationError

from . import memory_observation_v2 as memory
from . import rf_events_v2 as rf
from .artifact_contract_v2 import Manifest
from .experiments_v2 import KnownDataPlan, known_data, ldro_enabled
from .frames_v2 import HEADER
from .radio_accounting import failed_ranges, reconcile
from .radio_runs import MAX_RADIO_EVENTS, EncodedMessagePlan
from .run_protocol_v2 import AppliedConfiguration
from .workload_assessment import MemoryEvidence, assess_memory

_RUN = TypeAdapter(rf.RunID)


def _context(record, result, encoded):
    plan_type = EncodedMessagePlan if encoded else KnownDataPlan
    plan = plan_type.model_validate(record["plan"])
    raw_spec = record["plan"]["spec"]
    if (
        not {"direction", "source", "source_seed", "message_count", "message_bytes", "security"}
        <= raw_spec.keys()
        or record.get("lab")
        or record["security"].get("controlled_receiver_key_mismatch")
        or record["security"]["profile"] != plan.spec.security
    ):
        raise ValueError("Expected an ordinary message plan with explicit source and security")
    sender, receiver = plan.spec.direction.split("_TO_")
    if (sender, receiver) != (record["sender"], record["receiver"]) or plan.spec.message_count != 1:
        raise ValueError("Expected one message in the recorded direction")
    grouped = ("wire_run_id", "message_id", "numbered_count")
    member = record.get("message_id", 1)
    if any(key in record for key in grouped) and not (
        all(key in record for key in grouped)
        and type(member) is int
        and type(record["numbered_count"]) is int
        and 1 <= member <= record["numbered_count"] <= 256
    ):
        raise ValueError("Numbered child identity or cohort size is incomplete")
    size, capacity = plan.spec.message_bytes, plan.link.fragment_payload_bytes
    context = {
        "child_id": _RUN.validate_python(record["id"], strict=True),
        "wire_run_id": record.get("wire_run_id", record["id"]),
        "session_id": record["session_id"],
        "message_id": member,
        "numbered_count": record.get("numbered_count"),
        "sender": sender,
        "receiver": receiver,
        "nodes": {},
    }
    result.update(
        context=context,
        message_bytes=size,
        fragment_capacity_bytes=capacity,
        expected_fragment_count=(size + capacity - 1) // capacity,
        expected_final_fragment_bytes=(size - 1) % capacity + 1,
    )
    bindings = record.get("physical_bindings") or {}
    if bindings and set(bindings) != {sender, receiver}:
        raise ValueError("Saved physical bindings do not cover both radio roles")
    for role in (sender, receiver):
        identity = record["identities"][role]
        binding = bindings.get(role)
        if binding is not None and (binding["role"], binding["device_id"], binding["boot_id"]) != (
            role,
            identity["device_id"],
            identity["boot_id"],
        ):
            raise ValueError(f"{role} saved physical binding differs from the run identity")
        connection = (binding or {}).get("connection_id")
        if encoded or bindings:
            _RUN.validate_python(connection, strict=True)
        applied = record["applied_settings"][role]
        settings = AppliedConfiguration.model_validate(applied)
        wanted = plan.radio.model_dump() | {"ldro_enabled": ldro_enabled(plan.radio)}
        if role == receiver and "receiver_power_dbm" in record:
            wanted["tx_power_dbm"] = record["receiver_power_dbm"]
        if (
            settings.model_dump() != applied
            or applied["radio"] != wanted
            or applied["link"] != plan.link.model_dump()
        ):
            raise ValueError(f"{role} applied settings differ from the planned configuration")
        context["nodes"][role] = {
            "device_id": identity["device_id"],
            "boot_id": identity["boot_id"],
            "config_revision": settings.config_revision,
            "connection_id": connection,
        }
    if context["nodes"][sender]["device_id"] == context["nodes"][receiver]["device_id"]:
        raise ValueError("Sender and receiver use the same device identity")
    if (
        bindings
        and context["nodes"][sender]["connection_id"] == context["nodes"][receiver]["connection_id"]
    ):
        raise ValueError("Sender and receiver use the same connection identity")
    return plan


def _bound_events(record, result, digest, summaries):
    context = result["context"]
    receiver, member = context["receiver"], context["message_id"]
    if not isinstance(record["events"], list) or len(record["events"]) > MAX_RADIO_EVENTS:
        raise ValueError("Retained radio event list exceeds the host evidence bound")
    previous = {}
    prepared = set()
    wire_member = member if context["numbered_count"] is not None else None
    names = {
        "run.prepared",
        "run.summary",
        "run.state",
        "tx.attempt",
        "rx.frame",
        "rx.rejected",
        "rx.accepted",
        "ack.result",
        "message.result",
        "message.missing",
    }
    for raw in record["events"]:
        if raw["name"].startswith("fault."):
            raise ValueError("Positive reassembly assessment requires ordinary transfer events")
        if raw["name"] not in names:
            continue
        role = raw["role"]
        event = rf.ADAPTER.validate_python({key: val for key, val in raw.items() if key != "role"})
        node = context["nodes"][role]
        if (event.node_role, event.device_id, event.boot_id, event.run_id) != (
            role,
            node["device_id"],
            node["boot_id"],
            context["wire_run_id"],
        ):
            raise ValueError(f"{role} RF event role, device, boot or wire run differs")
        seq, uptime = previous.get(role, (0, 0))
        if event.event_seq <= seq or event.uptime_us < uptime:
            raise ValueError(f"{role} RF event sequence or local uptime moved backwards")
        previous[role] = event.event_seq, event.uptime_us
        data = event.data
        if event.name in {"run.prepared", "run.summary", "run.state"}:
            if data.config_revision != node["config_revision"]:
                raise ValueError(f"{role} RF event applied revision differs")
        if event.name == "run.prepared":
            if (
                role in prepared
                or data.message_id != wire_member
                or data.source_length_bytes != result["message_bytes"]
                or data.source_sha256 != digest
            ):
                raise ValueError(f"{role} preparation does not identify this exact member")
            prepared.add(role)
        elif event.name == "run.summary":
            if (
                role in summaries
                or role not in prepared
                or data.message_id != wire_member
                or data.session_id != context["session_id"]
                or data.role != ("receiver" if role == receiver else "sender")
                or rf.SummaryData.model_validate(record["summaries"][role]) != data
            ):
                raise ValueError(f"{role} terminal summary differs from its recorded transaction")
            summaries[role] = data
        elif event.name != "run.state" and (role not in prepared or role in summaries):
            raise ValueError(f"{role} RF evidence is outside its prepared transaction")
        yield event


def _receipts(record, result, plan, digest):
    context = result["context"]
    sender, receiver, member = context["sender"], context["receiver"], context["message_id"]
    summaries = {}
    delivery = latest_rx = None
    indexes = set()
    wire_overhead = HEADER.size + (16 if plan.spec.security == "aes128_gcm" else 0)
    for event in _bound_events(record, result, digest, summaries):
        data = event.data
        if event.node_role != receiver:
            if event.name in {"message.result", "message.missing", "rx.accepted"}:
                raise ValueError("Receiver insertion evidence was attached to the sender")
            continue
        if event.name == "rx.frame":
            latest_rx = event
        elif event.name == "rx.rejected":
            latest_rx = None
        elif event.name == "rx.accepted":
            index = data.fragment_index
            expected = min(
                plan.link.fragment_payload_bytes,
                result["message_bytes"] - index * plan.link.fragment_payload_bytes,
            )
            if (
                data.session_id != context["session_id"]
                or data.message_id != member
                or data.source_role != sender
                or data.payload_bytes != expected
                or index in indexes
                or delivery is not None
            ):
                raise ValueError("Duplicate, late or mismatched fragment acceptance")
            if latest_rx is None:
                raise ValueError("Acceptance has no preceding DATA receipt")
            frame = latest_rx.data
            if (
                not frame.crc_ok
                or frame.frame_type != "data"
                or frame.frame_bytes != wire_overhead + expected
                or (
                    frame.session_id,
                    frame.message_id,
                    frame.source_role,
                    frame.fragment_index,
                    frame.frame_seq,
                )
                != (data.session_id, member, sender, index, data.frame_seq)
                or not frame.rx_done_us
                <= latest_rx.uptime_us
                <= data.accepted_us
                <= event.uptime_us
            ):
                raise ValueError("Accepted fragment lacks its matching receiver-local DATA frame")
            indexes.add(index)
            result["accepted_fragments"].append(
                {
                    "fragment_index": index,
                    "payload_bytes": expected,
                    "frame_seq": data.frame_seq,
                    "frame_event_seq": latest_rx.event_seq,
                    "accepted_event_seq": event.event_seq,
                    "accepted_event_uptime_us": event.uptime_us,
                    "rx_done_us": frame.rx_done_us,
                    "accepted_us": data.accepted_us,
                }
            )
            latest_rx = None
        elif event.name in {"message.result", "message.missing"}:
            if data.message_id != member:
                raise ValueError("Receiver message evidence belongs to another member")
            if event.name == "message.missing":
                result["missing_range_parts"].append(
                    {"event_seq": event.event_seq, **data.model_dump()}
                )
            elif delivery is not None:
                raise ValueError("Multiple receiver message results")
            else:
                delivery = event
                result["receiver_message_result"] = {
                    "event_seq": event.event_seq,
                    **data.model_dump(),
                }

    if set(summaries) != {sender, receiver}:
        raise ValueError("Both bound terminal summaries are required")
    result["missing_ranges"] = failed_ranges(record)
    missing = result["missing_ranges"]
    if (
        missing
        and missing["ranges_complete"]
        and (
            indexes & set(missing["missing_indexes"])
            or len(indexes) != missing["accepted_fragments"]
        )
    ):
        result["missing_ranges"] = {
            "ranges_complete": False,
            "reason": "Missing indexes conflict with retained acceptances",
        }
    if any(
        s.stop_reason != "completed"
        or (s.intended_messages, s.started_messages, s.finished_messages) != (1, 1, 1)
        or s.telemetry_drops
        or s.failed_messages
        or s.validity_reasons
        or s.cleanup_errors
        for s in summaries.values()
    ):
        raise ValueError("Node summary reports failed delivery, incomplete telemetry or cleanup")
    return delivery


def _readbacks(record, expected, source_bytes, recovered_bytes, digest, encoded=None):
    if not all(
        isinstance(item, bytes) and item == expected for item in (source_bytes, recovered_bytes)
    ):
        raise ValueError(
            "Exact source and recovered readback bytes must match the expected message"
        )
    size = len(expected)
    verification = record["verification"] or {}
    if (
        verification.get("bytes_equal") is not True
        or verification.get("length_bytes") != size
        or verification.get("sha256") != digest
    ):
        raise ValueError("Current terminal byte-verification result differs from the readback")
    for role, kind in ((record["sender"], "source"), (record["receiver"], "recovered")):
        prepared = record["prepared"][role]
        manifest = Manifest.model_validate(record["readback_manifests"][role])
        saved = record.get("saved_files", {}).get(kind)
        if saved is not None and (saved["sha256"] != digest or saved["length_bytes"] != size):
            raise ValueError(f"{role} saved readback hash or length differs")
        if (
            prepared["artifact_state"] != ("committed" if kind == "source" else "reserved")
            or manifest.artifact_id != prepared["artifact_id"]
            or manifest.kind != kind
            or manifest.state != "committed"
            or manifest.format != ("codec2_3200_v1" if encoded else "known_data")
            or manifest.sha256 != digest
            or prepared["sha256"] != digest
            or manifest.length_bytes != size
            or prepared["length_bytes"] != size
        ):
            raise ValueError(f"{role} prepared artifact and committed readback disagree")
        if encoded and (
            manifest.sample_count != encoded.sample_count
            or (kind == "source" and manifest != encoded)
            or (kind == "recovered" and manifest.source_artifact_id != encoded.artifact_id)
        ):
            raise ValueError(f"{role} codec artifact lineage differs from the selected source")


def _bound_memory_assessment(document, record, role):
    from .campaign_plans import digest

    provenance = document["provenance"]
    binding = provenance["binding"]
    raw = document["evidence"]
    identifier = _RUN.validate_python(document["id"], strict=True)
    if (
        document["origin"] != "physical_readback"
        or document["hardware_qualified"] is not False
        or binding != record["physical_bindings"][role]
        or provenance["observer_profile"] != memory.PROFILE
        or provenance["observer_schema_sha256"] != memory.schema_digest()
        or document["evidence_sha256"] != digest(raw)
        or not isinstance(raw["memory"], dict)
    ):
        raise ValueError(
            "The saved memory assessment differs from the exact receiver binding or evidence"
        )
    return raw["memory"], {
        "id": identifier,
        "sha256": document["evidence_sha256"],
        "export": f"/api/workload-assessments/{identifier}/export",
        "binding": binding,
    }


def _memory_snapshot(event):
    data = event.data
    # Older diagnostic models default an omitted counter to zero.
    count = (
        data.memory.allocation_failures
        if "allocation_failures" in data.memory.model_fields_set
        else None
    )
    return {
        "observation_id": data.observation_id,
        "sample_index": data.sample_index,
        "event_seq": event.event_seq,
        "taken_us": data.taken_us,
        "finished_us": data.finished_us,
        "reported_allocation_failures": count,
        "inventory_truncated": data.inventory_truncated,
        "overlap_detected": data.overlap_detected,
        "named_reassembly_buffers": [
            b.model_dump()
            for b in data.known_buffers
            if b.name in {"rf_reassembly", "rf_reassembled"}
        ],
    }


def _sampled_memory(record, raw, context, first, delivery, document=None):
    role = context["receiver"]
    node = context["nodes"][role]
    lower, upper = first["accepted_event_seq"], delivery.event_seq
    start, end = first["accepted_us"], delivery.data.complete_us
    report = {
        "samples": [],
        "reason": None,
        "true_peak_bytes": None,
        "observer_evidence": None,
        "connection_binding_verified": False,
        "complete_collection_verified": False,
        "excluded_same_timestamp_boundary_samples": 0,
        "raw_observer_sample_count": None,
        "pre_insertion_stage_receipt": None,
    }
    try:
        if document is not None:
            observed, evidence = _bound_memory_assessment(document, record, role)
            if raw is not None and raw != observed:
                raise ValueError("The supplied memory samples differ from the saved bound observer")
            raw = observed
            report.update(observer_evidence=evidence, connection_binding_verified=True)
        # RF and memory records use the same per-boot event sequence. The child
        # can retain individual workload-tagged snapshots without a full observer file.
        retained = [
            e for e in record["events"] if e["role"] == role and lower < e["event_seq"] < upper
        ]
        in_interval = {e["event_seq"]: e for e in retained}
        if [e["event_seq"] for e in retained] != sorted(in_interval):
            raise ValueError("Receiver interval contains an out-of-order or duplicated event")
        embedded = {
            seq: memory.Event.model_validate({k: v for k, v in e.items() if k != "role"})
            for seq, e in in_interval.items()
            if e["name"] == "memory.sample"
        }
        if raw is None:
            observations = list(embedded.values())
        else:
            evidence = MemoryEvidence.model_validate(raw)
            # An unverified remote counter cannot size a host allocation.
            if evidence.status.samples_taken != len(evidence.events):
                raise ValueError("Memory status sample count differs from retained events")
            assessment = assess_memory(evidence)
            if assessment["assessment"] != "consistent":
                raise ValueError(assessment["reasons"][0])
            observations = evidence.events
        rows, prepared = [], []
        previous = 0
        for event in observations:
            data = event.data
            if (event.device_id, event.boot_id, event.node_role) != (
                node["device_id"],
                node["boot_id"],
                role,
            ) or event.event_seq <= previous:
                raise ValueError(
                    "Memory samples do not follow the same receiver, boot and sequence"
                )
            previous = event.event_seq
            if (
                report["connection_binding_verified"]
                and event.run_id == context["wire_run_id"] == data.workload_id
                and event.event_seq < lower
                and data.stage == "prepared"
                and data.reason == "stage_entry"
                and data.finished_us <= event.uptime_us <= first["accepted_event_uptime_us"]
                and data.finished_us <= start
                and not data.inventory_truncated
                and not data.overlap_detected
                and any(
                    b.name == "rf_reassembled" and b.requested_bytes == delivery.data.message_bytes
                    for b in data.known_buffers
                )
            ):
                prepared.append(event)
            if (
                data.workload_id != context["wire_run_id"]
                or not start <= data.taken_us <= data.finished_us <= end
            ):
                continue
            if event.run_id != context["wire_run_id"]:
                raise ValueError(
                    "Memory snapshot conflicts with this member's run or event interval"
                )
            # Event order disambiguates an instantaneous snapshot when the clock ties
            # with an endpoint, for example the cleanup snapshot after delivery.
            if (
                event.event_seq < lower
                and data.taken_us == data.finished_us == start
                and event.uptime_us <= first["accepted_event_uptime_us"]
            ) or (
                event.event_seq > upper
                and data.taken_us == data.finished_us == end
                and event.uptime_us >= delivery.uptime_us
            ):
                report["excluded_same_timestamp_boundary_samples"] += 1
                continue
            if (
                data.taken_us < first["accepted_event_uptime_us"]
                or not lower < event.event_seq < upper
                or not data.finished_us <= event.uptime_us <= delivery.uptime_us
                or (event.event_seq in in_interval and embedded.get(event.event_seq) != event)
            ):
                raise ValueError(
                    "Memory snapshot conflicts with this member's run or event interval"
                )
            rows.append(_memory_snapshot(event))
        if len(prepared) == 1:
            [receipt] = prepared
            radio_event = next(
                (
                    event
                    for event in record["events"]
                    if event["role"] == role and event["event_seq"] == receipt.event_seq
                ),
                None,
            )
            if (
                radio_event is not None
                and memory.Event.model_validate(
                    {key: value for key, value in radio_event.items() if key != "role"}
                )
                != receipt
            ):
                raise ValueError(
                    "The pre-insertion memory receipt differs from the saved radio trace"
                )
            report["pre_insertion_stage_receipt"] = {
                **_memory_snapshot(receipt),
                "stage": "prepared",
                "reason": "stage_entry",
            }
        if raw is not None:
            report["complete_collection_verified"] = True
            report["raw_observer_sample_count"] = len(observations)
        if not rows:
            raise ValueError("No workload-tagged memory snapshot inside the receiver interval")
        return {
            **report,
            "samples": rows,
            "scope": "Requested buffer sizes and cumulative counters at observed snapshots",
        }
    except (ValidationError, KeyError, TypeError):
        return {**report, "reason": "Invalid receiver memory observation"}
    except ValueError as exc:
        return {**report, "reason": str(exc)}


def _snapshot_ranges(snapshots):
    sizes = {}
    for snapshot in snapshots:
        if snapshot["inventory_truncated"] or snapshot["overlap_detected"]:
            continue
        for item in snapshot["named_reassembly_buffers"]:
            key = (item["name"], item["region"])
            sizes.setdefault(key, []).append(item["requested_bytes"])
    failures = [
        snapshot["reported_allocation_failures"]
        for snapshot in snapshots
        if snapshot["reported_allocation_failures"] is not None
    ]
    return {
        "sample_count": len(snapshots),
        "ranges": [
            {
                "name": name,
                "region": region,
                "minimum_bytes": min(values),
                "maximum_bytes": max(values),
                "sample_count": len(values),
            }
            for (name, region), values in sorted(sizes.items())
        ],
        "allocation_failure_counter": {
            "reported_samples": len(failures),
            "minimum": min(failures, default=None),
            "maximum": max(failures, default=None),
        },
    }


def summarize_positive_case(packets, *, planned_members, fragments_per_member):
    """Project completed and partial PKT-01 member evidence without redefining the verdict."""
    verified = [packet for packet in packets if packet["assessment"] == "verified"]
    durations = sorted(
        packet["reassembly_duration_us"]
        for packet in verified
        if packet["reassembly_duration_us"] is not None
    )
    med = median(durations) if durations else None
    rates = []
    for packet in verified:
        delivery = packet.get("delivery_accounting") or {}
        window = (delivery.get("sender_transfer_window") or {}).get("duration_us")
        if type(window) is int and window > 0:
            rates.append((delivery["verified_delivered_bytes"], window))
    delivered_bytes = sum(value[0] for value in rates)
    sender_window_us = sum(value[1] for value in rates)
    memories = [packet["memory"] for packet in packets]
    receipts = [
        memory["pre_insertion_stage_receipt"]
        for memory in memories
        if memory.get("pre_insertion_stage_receipt") is not None
    ]
    snapshots = [snapshot for memory in memories for snapshot in memory["samples"]]
    with_samples = sum(bool(memory["samples"]) for memory in memories)
    observer_exports = {
        entry["id"]: entry["export"]
        for memory in memories
        if (entry := memory.get("observer_evidence")) is not None
    }
    observer_sample_counts = [
        memory["raw_observer_sample_count"]
        for memory in memories
        if memory.get("raw_observer_sample_count") is not None
    ]
    verified_fragments = sum(len(packet["accepted_fragments"]) for packet in verified)
    all_members_verified = bool(verified) and len(verified) == len(packets) == planned_members
    observed_originals = sum(packet["delivery_accounting"]["data_originals"] for packet in verified)
    return {
        "timing_samples": len(durations),
        "total_members": len(packets),
        "median_us": med,
        "phase": "Receiver fragment acceptance through verified message completion",
        "members_with_memory_samples": with_samples,
        "coverage": {
            "planned_members": planned_members,
            "recorded_members": len(packets),
            "verified_deliveries": len(verified),
            "planned_fragments": planned_members * fragments_per_member,
            "verified_original_fragments": observed_originals,
            "verified_received_fragments": verified_fragments,
            "expected_fragments_per_member": fragments_per_member,
            "original_delivery_ratio": (
                verified_fragments / observed_originals if all_members_verified else None
            ),
            "complete_message_ratio": 1.0 if all_members_verified else None,
        },
        "receiver_duration": {
            "clock_domain": "receiver_boot_uptime_us",
            "samples_us": durations,
            "min_us": durations[0] if durations else None,
            "median_us": med,
            "p95_us": durations[ceil(0.95 * len(durations)) - 1] if durations else None,
            "max_us": durations[-1] if durations else None,
        },
        "sender_goodput": {
            "measured_members": len(rates),
            "verified_bytes": delivered_bytes if rates else None,
            "summed_window_us": sender_window_us if rates else None,
            "bits_per_second": 8_000_000 * delivered_bytes / sender_window_us if rates else None,
            "basis": (
                "Sum of verified sender windows from first DATA TX command "
                "through final DATA TX done"
            ),
        },
        "receiver_memory": {
            "verified_collections": sum(
                memory.get("complete_collection_verified") is True for memory in memories
            ),
            "observer_members": sum(
                memory.get("observer_evidence") is not None for memory in memories
            ),
            "raw_observer_samples": sum(observer_sample_counts) if observer_sample_counts else None,
            "in_phase_members": with_samples,
            "before_insertion_members": len(receipts),
            "during_reassembly": _snapshot_ranges(snapshots),
            "before_insertion": _snapshot_ranges(receipts),
            "observer_exports": [
                {"id": identifier, "export": url} for identifier, url in observer_exports.items()
            ],
            "excluded_same_timestamp_boundary_samples": sum(
                memory.get("excluded_same_timestamp_boundary_samples", 0) for memory in memories
            ),
            "true_peak_bytes": None,
        },
    }


def assess_reassembly(
    record,
    source_bytes,
    recovered_bytes,
    *,
    memory_record=None,
    memory_assessment=None,
    encoded_source=None,
):
    """Assess a single member from its raw radio record and exact artifact readbacks.

    The phase starts at receiver insertion and ends at successful publication in the
    same boot. Partial range reports and snapshot observations retain their identities.
    An encoded_source is the separate codec output file inspection with its measured
    hash, length and manifest. Otherwise the independent known-data recipe applies.
    memory_assessment can bind the saved observer to the receiver connection.
    memory_record accepts raw MemoryEvidence for historical comparisons.
    """
    result = {
        "assessment": "inconclusive",
        "hardware_qualified": False,
        "reason": None,
        "context": None,
        "accepted_fragments": [],
        "missing_range_parts": [],
        "missing_ranges": None,
        "receiver_message_result": None,
        "expected_sha256": None,
        "verified_sha256": None,
        "delivery_accounting": None,
        "reassembly_duration_us": None,
        "phase": None,
        "memory": {
            "samples": [],
            "reason": "No verified reassembly interval",
            "true_peak_bytes": None,
            "observer_evidence": None,
            "connection_binding_verified": False,
            "complete_collection_verified": False,
            "excluded_same_timestamp_boundary_samples": 0,
            "raw_observer_sample_count": None,
            "pre_insertion_stage_receipt": None,
        },
    }
    try:
        plan = _context(record, result, encoded=encoded_source is not None)
        encoded = None
        if encoded_source is None:
            expected = known_data(
                plan.spec.source_seed, result["context"]["message_id"], plan.spec.message_bytes
            )
        else:
            encoded = Manifest.model_validate(encoded_source["manifest"])
            if (
                encoded_source.get("available") is not True
                or encoded_source["sha256"] != encoded.sha256
                or type(encoded_source["length_bytes"]) is not int
                or encoded_source["length_bytes"] != encoded.length_bytes
                or encoded.artifact_id != plan.spec.source_artifact_id
                or encoded.sha256 != plan.spec.expected_sha256
                or encoded.length_bytes != plan.spec.message_bytes
                or encoded.sample_count != plan.spec.sample_count
                or not isinstance(source_bytes, bytes)
                or len(source_bytes) != encoded.length_bytes
                or sha256(source_bytes).hexdigest() != encoded.sha256
            ):
                raise ValueError(
                    "Encoded source bytes or manifest differ from the selected codec output"
                )
            expected = source_bytes
            result["context"]["encoded_artifact_id"] = encoded.artifact_id
        digest = sha256(expected).hexdigest()
        result["expected_sha256"] = digest
        delivery = _receipts(record, result, plan, digest)
        if record["status"] != "completed" or record.get("error") or record.get("evidence_error"):
            raise ValueError("RF child did not complete with intact terminal evidence")
        _readbacks(record, expected, source_bytes, recovered_bytes, digest, encoded)
        accounting = reconcile(record, expected)
        receipts = result["accepted_fragments"]
        if delivery is None or not receipts:
            raise ValueError("Receiver acceptance or terminal message result is absent")
        first, last, message = receipts[0], receipts[-1], delivery.data
        if (
            message.first_fragment_us != first["rx_done_us"]
            or not last["accepted_event_uptime_us"] <= message.complete_us <= delivery.uptime_us
        ):
            raise ValueError("Receiver message result does not bracket the retained acceptances")
        start, end = first["accepted_us"], message.complete_us
        result.update(
            assessment="verified",
            verified_sha256=digest,
            delivery_accounting=accounting,
            missing_ranges=[],
            reassembly_duration_us=end - start,
            phase={
                "clock_domain": "receiver_boot_uptime_us",
                "start_event": "rx.accepted",
                "start_field": "accepted_us",
                "start_event_seq": first["accepted_event_seq"],
                "start_us": start,
                "end_event": "message.result",
                "end_field": "complete_us",
                "end_event_seq": delivery.event_seq,
                "end_us": end,
            },
            memory=_sampled_memory(
                record, memory_record, result["context"], first, delivery, memory_assessment
            ),
        )
    except ValidationError:
        result["reason"] = "Invalid message plan, artifact, applied settings or RF event schema"
    except (KeyError, TypeError, AttributeError, IndexError):
        result["reason"] = "Incomplete or malformed terminal RF evidence"
    except ValueError as exc:
        result["reason"] = str(exc)
    return result
