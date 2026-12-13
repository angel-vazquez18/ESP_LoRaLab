"""Plan and inspect the bounded, linked bench-recovery campaign."""

from collections import Counter
from itertools import product
from resource import RUSAGE_SELF, getrusage
from sys import platform

from .campaign_known_data import verify_series
from .campaign_plans import (
    BATCH_CASES,
    BATCH_SECONDS,
    CampaignSpec,
    MemoryCase,
    RadioCase,
    Template,
    digest,
)
from .ops_reconnect import archived_radio, verify_saved_known_data
from .radio_runs import RadioRunRequest

STABILITY_SECONDS = 3600
LOAD_PERIOD_SECONDS = 60
HEALTH_GAP_US = 2_000_000

GROUPS = {
    "OPS-01": {
        "C1": ("usb_unplug",),
        "C2": ("reset",),
        "C3": ("restart_active", "restart_paused"),
        "C4": ("invalid_configuration", "command_timeout"),
        "C5": ("telemetry_gap",),
        "C6": ("idle_observation", "loaded_observation"),
        "C7": ("linked_campaign",),
    },
}


def cases(request, groups):
    for group in groups:
        if group == "C7":
            yield {
                "group": group,
                "variant": "linked_campaign",
                "repetition": 1,
                "driver": "ops_campaign",
                "role": "A ↔ B",
                "planned_campaign_cases": 10 * min(request.messages_per_case, 10),
                "campaign_repetitions": min(request.messages_per_case, 10),
            }
            continue
        for variant, direction, repetition, target in product(
            GROUPS["OPS-01"][group],
            request.directions,
            range(1, 2 if group == "C6" else request.repetitions + 1),
            ("A", "B") if group in ("C1", "C2") else (None,),
        ):
            yield {
                "group": group,
                "variant": variant,
                "repetition": repetition,
                "driver": {
                    "C1": "ops_usb_recovery",
                    "C2": "ops_reset_recovery",
                    "C3": "ops_restart_recovery",
                    "C4": "ops_control_recovery",
                    "C5": "ops_telemetry_gap",
                    "C6": "ops_stability",
                }[group],
                "role": direction,
                "direction": direction,
                **({"target_role": target} if target else {}),
                **(
                    {
                        "observation_s": request.ops_observation_s,
                        "firmware_health_hz": 1,
                        "radio_load_period_s": LOAD_PERIOD_SECONDS
                        if variant == "loaded_observation"
                        else None,
                    }
                    if group == "C6"
                    else {}
                ),
            }


def known_data_request(case, seed, ordinal=0):
    return RadioRunRequest(direction=case["direction"], source_seed=(seed + ordinal) % 2**32)


def assess_control_series(radio, bindings, request, *children):
    """Check archived source and recovery bytes across one exact owned workload."""
    report = {
        "verified": False,
        "reason": None,
        "child_run_ids": [child["id"] for child in children],
        "source_sha256": None,
        "sessions": [child.get("session_id") for child in children],
    }
    try:
        if len(children) not in (2, 3):
            raise ValueError(
                "The control series requires before and after data and an optional gap"
            )
        if (
            any(not isinstance(item, str) or not item for item in report["sessions"])
            or len(set(report["sessions"])) != len(children)
            or len(set(report["child_run_ids"])) != len(children)
        ):
            raise ValueError("Each control and recovery requires a fresh run session")
        before, after = children[0], children[-1]
        if any(
            child["status"] != "completed"
            or (child.get("accounting") or {}).get("evidence_complete") is not True
            for child in (before, after)
        ):
            raise ValueError("A verified transfer before and after the control is required")
        sender, receiver = request.direction.split("_TO_")
        expected_plan = request.plan().model_dump()
        previous_end = None
        sources = set()
        applied = None
        for child in children:
            plan = child["plan"]
            if (
                child["physical_bindings"] != bindings
                or (child["sender"], child["receiver"]) != (sender, receiver)
                or any(plan[key] != expected_plan[key] for key in ("radio", "link", "spec"))
                or child["security"]["profile"] != request.security
                or child["cleanup"]["confirmed"] is not True
                or child["verification"]["bytes_equal"] is not True
            ):
                raise ValueError("The retained transfer differs from the owned recovery workload")
            settings = {
                role: {key: child["applied_settings"][role][key] for key in ("radio", "link")}
                for role in (sender, receiver)
            }
            if applied is None:
                applied = settings
            elif applied != settings:
                raise ValueError("Applied radio or link settings changed across the control series")
            time = child["host_transaction"]
            start, end = time["start_ns"], time["end_ns"]
            if (
                type(start) is not int
                or type(end) is not int
                or not 0 <= start <= end
                or previous_end is not None
                and start < previous_end
            ):
                raise ValueError("The saved transfer and cleanup chronology is incomplete")
            previous_end = end
            archived_radio(radio, child)
            source_sha256 = verify_saved_known_data(radio, child)
            if child["verification"]["sha256"] != source_sha256:
                raise ValueError("The recorded digest differs from the independent source bytes")
            sources.add(source_sha256)
        if len(sources) != 1:
            raise ValueError("Saved controls disagree on the exact readback digest")
        report.update(verified=True, source_sha256=next(iter(sources)))
    except (KeyError, TypeError, ValueError, OSError) as exc:
        report["reason"] = str(exc) or type(exc).__name__
    return report


def restart_reference(spec, case):
    selected = (
        spec.campaign_restart_evidence if spec.catalog_id == "IF-03" else spec.ops_restart_evidence
    )
    return next(
        (
            reference
            for reference in selected or ()
            if (reference.variant, getattr(reference, "direction", None), reference.repetition)
            == (case["variant"], case.get("direction"), case["repetition"])
        ),
        None,
    )


def restart_blockers(campaigns, reference):
    if not reference:
        return ["Attach the interrupted and explicit recovery campaign executions"]
    if campaigns is None:
        return ["Saved campaign evidence is unavailable"]
    try:
        original, recovery = (
            campaigns.get(identifier) for identifier in (reference.interrupted, reference.recovery)
        )
    except ValueError as exc:
        return [str(exc)]
    if (original["status"], recovery["status"]) != ("interrupted", "completed"):
        return ["Provide an interrupted original and a completed recovery campaign"]
    return []


def interrupted_restart_case(original, variant):
    checkpoint = original.get("restart_checkpoint") or {}
    paused = variant == "restart_paused"
    original_case_id = checkpoint.get("active_case_id")
    if paused:
        original_case_id = next(
            (row["case_id"] for row in original["cases"] if row["status"] == "completed"), None
        )
    if (
        original["status"] != "interrupted"
        or original["reason_code"] not in {"host_shutdown", "host_restart"}
        or checkpoint.get("status") != ("paused" if paused else "running")
        or checkpoint.get("stage") != ("paused" if paused else "child")
        or original_case_id is None
        or any(row["status"] in {"running", "pending"} for row in original["cases"])
        or paused
        and not any(row["status"] == "skipped" for row in original["cases"])
    ):
        raise ValueError("The saved campaign does not prove an interrupted active or paused case")
    return original_case_id


def restart_assessment(host, reference, expected_campaign=None):
    campaigns, radio = host.physical_campaigns, host.radio
    original, recovery = (campaigns.get(i) for i in (reference.interrupted, reference.recovery))
    original_case_id = interrupted_restart_case(original, reference.variant)
    checkpoint = original["restart_checkpoint"]
    paused = reference.variant == "restart_paused"
    if (
        recovery["status"] != "completed"
        or recovery["parent_execution_id"] != original["id"]
        or recovery["parent_snapshot_sha256"] != digest(original)
        or recovery["plan_sha256"] != original["plan_sha256"]
        or recovery["selected_case_ids"] != [original_case_id]
        or not original.get("host_instance_id")
        or not recovery.get("host_instance_id")
        or original["host_instance_id"] == recovery["host_instance_id"]
    ):
        raise ValueError("Run the selected case explicitly after restarting the host")
    for role in "AB":
        before = original["physical_bindings"].get(role)
        after = recovery["physical_bindings"].get(role)
        if (
            not before
            or not after
            or before["device_id"] != after["device_id"]
            or before["connection_id"] == after["connection_id"]
        ):
            raise ValueError("Fresh ownership of the original devices is unconfirmed")
    [old_case] = [row for row in original["cases"] if row["case_id"] == original_case_id]
    [new_case] = recovery["cases"]
    campaign_details = {}
    if expected_campaign:
        plan = host.campaign_plans.get(original["plan_id"])
        campaign_details = verify_campaign_restart_plan(plan, expected_campaign, original, paused)
        intended = next(row["case"] for row in plan["cases"] if row["id"] == original_case_id)
        old, new, provenance = verify_if03_restart_members(
            radio, intended, old_case, new_case, paused
        )
        campaign_details.update(provenance)
    else:
        old, new = [
            restart_radio_child(radio, row, getattr(reference, "direction", None))
            for row in (old_case, new_case)
        ]
    if (
        (paused and old["status"] != "completed")
        or (
            not paused
            and (
                old["status"] not in {"cancelled", "interrupted"}
                or old["failure_stage"] != "transmitting"
            )
        )
        or new["status"] != "completed"
        or old["session_id"] == new["session_id"]
        or old["plan"] != new["plan"]
        or not recovery["cleanup"]["confirmed"]
        or not new["cleanup"]["confirmed"]
        or not (new.get("verification") or {}).get("bytes_equal")
        or not (new.get("accounting") or {}).get("evidence_complete")
    ):
        raise ValueError("The original work and a verified fresh radio session are required")
    verify_saved_known_data(radio, new)
    return {
        "original": {
            key: original.get(key)
            for key in (
                "id",
                "status",
                "reason_code",
                "reason",
                "cleanup",
                "finished_at",
                "host_instance_id",
            )
        },
        "checkpoint": checkpoint,
        "plan_sha256": original["plan_sha256"],
        "interrupted_radio_id": old["id"],
        "interrupted_wire_sha256": old["wire_sha256"],
        "recovery": {
            key: recovery[key]
            for key in (
                "id",
                "status",
                "created_at",
                "cleanup",
                "host_instance_id",
            )
        },
        "recovery_radio_id": new["id"],
        "recovery_wire_sha256": new["wire_sha256"],
        "verification": new["verification"],
        **campaign_details,
    }


def restart_radio_child(radio, case, direction):
    link = case["child"] or {}
    if link.get("service") != "radio" or not (case.get("preflight") or {}).get("ready"):
        raise ValueError("A fresh paired preflight and linked radio child are required")
    child = radio.get(link["id"])
    if child["plan"]["spec"]["direction"] != (direction or case["direction"]):
        raise ValueError("The radio direction does not match the selected case")
    archived_radio(radio, child)
    return child


def verify_if03_restart_members(radio, intended, original, recovery, paused):
    groups = []
    for row in (original, recovery):
        series = row.get("grouped_known_data")
        if not series or not (row.get("preflight") or {}).get("ready"):
            raise ValueError("The restart evidence lacks a paired numbered campaign case")
        children = {
            member["child"]["id"]: radio.get(member["child"]["id"])
            for member in series["members"]
            if member["child"]
        }
        verify_series(row, intended, children)
        groups.append(list(children.values()))
        for child in children.values():
            archived_radio(radio, child)
            if child["status"] == "completed":
                if not (child.get("accounting") or {}).get("evidence_complete"):
                    raise ValueError("A completed campaign member has incomplete RF observations")
                verify_saved_known_data(radio, child)
    old, new = groups
    if not old or recovery["status"] != "completed" or len(new) != intended["message_count"]:
        raise ValueError("The interrupted case and complete fresh numbered case are required")
    if any(child["status"] != "completed" for child in old[:-1]):
        raise ValueError("The original member statuses do not preserve the interruption")
    if paused and (original["status"] != "completed" or len(old) != intended["message_count"]):
        raise ValueError("The pause requires a completed numbered case")
    return (
        old[-1],
        new[-1],
        {
            "interrupted_member_ids": [child["id"] for child in old],
            "recovery_member_ids": [child["id"] for child in new],
            "messages_per_case": intended["message_count"],
        },
    )


def verify_campaign_restart_plan(plan, expected, original, paused):
    ordered_ids = [row["id"] for row in plan["cases"]]
    cases = original["cases"]
    if (
        plan["spec"] != expected["spec"]
        or plan.get("if03") != expected["if03"]
        or len(cases) != 6
        or plan["plan_sha256"] != original["plan_sha256"]
        or original["parent_execution_id"] is not None
        or original["selected_case_ids"] != ordered_ids
        or [row["case_id"] for row in cases] != ordered_ids
    ):
        raise ValueError("The interrupted execution must use the complete prescribed campaign")
    states = [row["status"] for row in cases]
    completed = states.count("completed")
    if paused:
        ordered = 0 < completed < len(states)
        suffix = ["skipped"] * (len(states) - completed)
    else:
        active_case = original["restart_checkpoint"]["active_case_id"]
        interrupted = [row["status"] for row in cases if row["case_id"] == active_case]
        ordered = interrupted in (["interrupted"], ["cancelled"])
        suffix = interrupted + ["skipped"] * (len(states) - completed - 1)
    if not ordered or states != ["completed"] * completed + suffix:
        raise ValueError("Completed, interrupted and skipped trials do not match the saved order")
    return {
        "campaign_trials": len(cases),
        "campaign_case_counts": original["case_counts"],
        "campaign_repetitions": len(cases) // 2,
    }


GAP_DEPENDENT_METRICS = (
    "unique_original_delivery_ratio",
    "accepted_fragment_bps",
    "goodput_bps",
    "sender_transfer_window",
)


def receive_gap_report(trial):
    """Keep an exact omitted receive observation separate from RF outcome metrics."""
    report = {
        "verified": False,
        "reason": None,
        "omitted_event_seq": None,
        "next_acceptance_event_seq": None,
        "dependent_metrics": dict.fromkeys(GAP_DEPENDENT_METRICS),
    }
    try:
        _bind_receive_gap(trial, report)
        report["verified"] = True
    except (KeyError, TypeError, ValueError) as exc:
        report["reason"] = str(exc) or type(exc).__name__
    return report


def _bind_receive_gap(trial, report):
    fixture = trial.get("receive_evidence_gap") or {}
    omitted = fixture.get("omitted_event") or {}
    receiver, sender = trial["receiver"], trial["sender"]
    accounting = trial.get("accounting") or {}
    if (
        trial["status"] != "failed"
        or trial["failure_stage"] != "retrieving"
        or accounting.get("reason_code") != "telemetry_gap"
        or trial["cleanup"]["confirmed"] is not True
        or (trial.get("verification") or {}).get("bytes_equal") is not True
        or accounting.get("evidence_complete") is not False
        or any(accounting.get(name) is not None for name in GAP_DEPENDENT_METRICS)
    ):
        raise ValueError(
            "The telemetry-gap child lacks verified bytes or reports dependent RF metrics"
        )
    if fixture.get("deltas") != {
        sender: {"event_gaps": 0, "framing_errors": 0, "telemetry_drops": 0},
        receiver: {"event_gaps": 1, "framing_errors": 0, "telemetry_drops": 0},
    }:
        raise ValueError("The host did not observe exactly one receiver gap without node drops")
    bound = trial["physical_bindings"][receiver]

    def is_bound(event):
        return (
            event.get("node_role") == receiver
            and event.get("device_id") == bound["device_id"]
            and event.get("boot_id") == bound["boot_id"]
            and event.get("run_id") == trial["id"]
        )

    frame = omitted.get("data") or {}
    if (
        fixture.get("role") != receiver
        or not is_bound(omitted)
        or omitted.get("name") != "rx.frame"
        or frame.get("frame_type") != "data"
        or frame.get("crc_ok") is not True
        or frame.get("source_role") != sender
        or frame.get("session_id") != trial["session_id"]
    ):
        raise ValueError("The omitted CRC-valid receive observation differs from the bound session")
    receiver_events = [event for event in trial["events"] if event["role"] == receiver]
    if any(
        event["name"] == "rx.frame" or event["event_seq"] == omitted["event_seq"]
        for event in receiver_events
    ):
        raise ValueError("The omitted receive observation overlaps the retained receiver trace")
    accepted = [event for event in receiver_events if event["name"] == "rx.accepted"]
    if len(accepted) != 1:
        raise ValueError("The single independently accepted fragment is unavailable")
    [acceptance] = accepted
    if (
        not is_bound(acceptance)
        or not omitted["event_seq"] < acceptance["event_seq"]
        or not frame["rx_done_us"] <= omitted["uptime_us"] <= acceptance["uptime_us"]
        or any(
            frame[field] != acceptance["data"][field]
            for field in ("session_id", "source_role", "frame_seq", "message_id", "fragment_index")
        )
    ):
        raise ValueError("The omitted observation does not precede its accepted fragment")
    report.update(
        omitted_event_seq=omitted["event_seq"], next_acceptance_event_seq=acceptance["event_seq"]
    )


def verified_receive_gap(trial):
    return receive_gap_report(trial)["verified"]


def stability_role_blockers(nodes):
    blockers = []
    for role in ("A", "B"):
        node = nodes[role]
        if (
            node.wire_profile != "node_control"
            or node.identity is None
            or node.snapshot()["connection_state"] != "connected"
            or node.health is None
            or node.health.node_role != role
            or not idle_status(node.health.model_dump())
            or node.rf_run_id
        ):
            blockers.append(
                f"Node {role} needs compatible, owned and idle unkeyed health telemetry"
            )
    if not blockers and nodes["A"].identity.device_id == nodes["B"].identity.device_id:
        blockers.append("Stability observation requires two distinct devices")
    return blockers


def idle_status(status):
    return (
        status["state"] == "idle"
        and status["run_id"] is None
        and status["operation_id"] is None
        and not status["security_ready"]
    )


def observed_host_resources(nodes):
    reported_peak = getrusage(RUSAGE_SELF).ru_maxrss
    return {
        "host_peak_rss_bytes": reported_peak if platform == "darwin" else 1024 * reported_peak,
        "live_health_buffers": {
            role: {"size": len(node.samples), "capacity": node.samples.maxlen}
            for role, node in nodes.items()
        },
        "host_command_pending": {role: len(node.pending) for role, node in nodes.items()},
        "host_retained_node_buffers": {
            role: {
                key: {"size": len(buffer), "capacity": buffer.maxlen}
                for key, buffer in (
                    ("diagnostics", node.diagnostics),
                    ("operations", node.operation_results),
                    ("memory_observations", node.memory_samples),
                    ("recent_radio_runs", node.rf_runs),
                )
            }
            for role, node in nodes.items()
        },
        "browser_heap_bytes": None,
    }


OBSERVED_NODE_MEMORY = ("serial_rx", "serial_tx_queued", "diagnostic", "artifacts_reserved")


class HealthWindow:
    def __init__(self, binding, node, status):
        self.binding = binding
        self.start_us = self.last_us = status["uptime_us"]
        self.allocation_failures = status["memory"]["allocation_failures"]
        self.last_event_seq = node.event_seq
        self.start_faults = self.faults(node, status)
        self.samples = 0
        self.max_gap_us = 0
        self.minimum_internal_free = status["memory"]["internal"]["free_bytes"]
        self.non_idle_samples = 0
        self.reasons = set()
        self.resources = {}
        limits = node.identity.capabilities.resource_limits if node.identity is not None else {}
        self.queue_limits = {
            name: limits.get(name) for name in ("reply_queue_records", "telemetry_queue_records")
        }
        self.record_resources(status)

    @staticmethod
    def faults(node, status):
        return {
            "event_gaps": node.event_gaps,
            "framing_errors": node.framing_errors,
            "node_telemetry_drops": status["telemetry_drops"],
            "node_reply_drops": status.get("traffic", {}).get("reply_drops"),
        }

    def record_resources(self, status):
        memory = status["memory"]
        values = {name: memory.get("buffers", {}).get(name) for name in OBSERVED_NODE_MEMORY}
        for region in ("internal", "psram"):
            heap = memory.get(region) or {}
            for metric in ("free_bytes", "largest_free_bytes"):
                values[f"{region}_{metric}"] = heap.get(metric)
        values["rx_backpressure_counter"] = status.get("traffic", {}).get("rx_backpressure")
        for name, value in values.items():
            if value is None:
                continue
            observation = self.resources.setdefault(
                name, {"samples": 0, "first": value, "minimum": value, "maximum": value}
            )
            observation["samples"] += 1
            observation["minimum"] = min(observation["minimum"], value)
            observation["maximum"] = max(observation["maximum"], value)
            observation["last"] = value

    def observe(self, event):
        if (event["device_id"], event["boot_id"], event["node_role"]) != (
            self.binding["device_id"],
            self.binding["boot_id"],
            self.binding["role"],
        ):
            self.reasons.add("Health event belongs to a different device, boot or role")
            return
        status = event["data"]
        uptime = status["uptime_us"]
        if uptime <= self.last_us or event["event_seq"] <= self.last_event_seq:
            self.reasons.add("Health event uptime or sequence did not advance")
            return
        self.samples += 1
        self.max_gap_us = max(self.max_gap_us, uptime - self.last_us)
        self.last_us = uptime
        self.last_event_seq = event["event_seq"]
        self.minimum_internal_free = min(
            self.minimum_internal_free, status["memory"]["internal"]["free_bytes"]
        )
        self.non_idle_samples += not idle_status(status)
        self.record_resources(status)
        if status["memory"]["allocation_failures"] != self.allocation_failures:
            self.reasons.add("Node reported allocation failures during observation")
        if status["telemetry_drops"] != self.start_faults["node_telemetry_drops"]:
            self.reasons.add("Node reported telemetry drops during observation")
        replies = status.get("traffic", {}).get("reply_drops")
        initial = self.start_faults["node_reply_drops"]
        if replies is not None and initial is not None and replies != initial:
            self.reasons.add("Node reported reply drops during observation")

    def finish(self, node, status, *, loaded):
        final_faults = (
            self.faults(node, status) if node is not None and status is not None else None
        )
        after = status["uptime_us"] if status is not None else None
        max_gap = self.max_gap_us
        if after is None:
            self.reasons.add("Final owned status readback is unavailable")
        else:
            max_gap = max(max_gap, after - self.last_us)
            if after >= self.last_us:
                self.record_resources(status)
            if status["memory"]["allocation_failures"] != self.allocation_failures:
                self.reasons.add("Node reported allocation failures during observation")
            if not idle_status(status):
                self.reasons.add("Final status did not confirm an idle unkeyed node")
        if final_faults is not None and self.start_faults != final_faults:
            self.reasons.add("Serial framing or telemetry counters changed")
        if (
            not self.samples
            or (after is not None and after < self.last_us)
            or max_gap >= HEALTH_GAP_US
        ):
            self.reasons.add("A periodic health observation is missing or out of order")
        if not loaded and self.non_idle_samples:
            self.reasons.add("Node reported activity during the idle case")
        return {
            "samples": self.samples,
            "max_gap_us": max_gap,
            "start_uptime_us": self.start_us,
            "end_uptime_us": after,
            "minimum_internal_free_bytes": self.minimum_internal_free,
            "non_idle_samples": self.non_idle_samples,
            "baseline_counters": self.start_faults,
            "final_counters": final_faults,
            "node_resources": {
                "basis": "Retained periodic health and timestamp-ordered bracket status readbacks",
                "measurements": self.resources,
                "queue_capacities_records": self.queue_limits,
                "node_allocation_failures": {
                    "before": self.allocation_failures,
                    "after": status["memory"]["allocation_failures"]
                    if status is not None
                    else None,
                },
            },
            "reasons": sorted(self.reasons),
        }


def campaign_request(matrix, case):
    local = [
        Template(
            label=f"Memory smoke check {role}",
            case=MemoryCase(kind="memory_probe", role=role, iterations=1, payload_bytes=4096),
        )
        for role in ("A", "B")
    ]
    transfers = [
        Template(
            label=f"Known data {size} bytes",
            case=RadioCase(
                kind="known_data",
                request=RadioRunRequest(
                    message_bytes=size, source_seed=(matrix.seed + offset * 10) % 2**32
                ),
            ),
        )
        for offset, size in enumerate((32, 64, 160, 321))
    ]
    return CampaignSpec(
        name="OPS-01 C7 linked bench campaign",
        templates=[*local, *transfers],
        repetitions=case["campaign_repetitions"],
        order="randomized",
        order_seed=matrix.seed,
    )


def stop_control_request(matrix):
    return CampaignSpec(
        name="OPS-01 C7 operator Stop control",
        templates=[
            Template(
                label="Bounded Stop target",
                case=RadioCase(
                    kind="known_data",
                    request=RadioRunRequest(
                        message_bytes=1200, timeout_ms=15000, source_seed=matrix.seed
                    ),
                ),
            )
        ],
        repetitions=2,
        directions=matrix.directions[:1],
    )


def verified_batches(plan, expected):
    cases = [case["id"] for case in plan["cases"]]
    if len(cases) != expected or len(set(cases)) != expected:
        return False
    batches = plan["batches"]
    if [identifier for batch in batches for identifier in batch["case_ids"]] != cases:
        return False
    return all(
        batch["parent_plan_id"] == plan["id"]
        and batch["case_count"] == len(batch["case_ids"]) <= BATCH_CASES
        and batch["duration_bound_s"] <= BATCH_SECONDS
        and batch["previous_batch_id"] == (batches[i - 1]["id"] if i else None)
        and batch["next_batch_id"] == (batches[i + 1]["id"] if i + 1 < len(batches) else None)
        for i, batch in enumerate(batches)
    )


def verified_batch_runtime(plan, execution, *, complete):
    """Check saved wall bounds through cleanup and the exact linked plan order."""
    observed = execution.get("batch_runtime", ())
    intended = plan["batches"]
    if (
        execution.get("active_batch_id") is not None
        or len(observed) != len(intended)
        or not observed
    ):
        return False
    previous_end = None
    status_by_case = {case["case_id"]: case["status"] for case in execution["cases"]}
    for actual, expected in zip(observed, intended, strict=True):
        if (
            actual["batch_id"] != expected["id"]
            or actual["case_ids"] != expected["case_ids"]
            or actual["case_limit"] != BATCH_CASES
            or actual["duration_limit_s"] != BATCH_SECONDS
            or len(actual["case_ids"]) > BATCH_CASES
        ):
            return False
        statuses = [status_by_case.get(identifier) for identifier in actual["case_ids"]]
        counts = dict(Counter(statuses))
        if None in counts or actual["case_counts"] != counts:
            return False
        if actual["status"] == "skipped" and not complete:
            if any(status != "skipped" for status in statuses) or actual["started_at"] is not None:
                return False
            continue
        begin, end = actual["started_monotonic_ns"], actual["finished_monotonic_ns"]
        if (
            actual["status"] not in ({"completed"} if complete else {"completed", "cancelled"})
            or not actual["started_at"]
            or not actual["finished_at"]
            or type(begin) is not int
            or type(end) is not int
            or not 0 <= begin <= end
            or (previous_end is not None and begin < previous_end)
            or actual["deadline_monotonic_ns"] != begin + BATCH_SECONDS * 1_000_000_000
            or actual["elapsed_ns"] != end - begin
            or end > actual["deadline_monotonic_ns"]
            or actual["within_limit"] is not True
            or not (actual.get("cleanup") or {}).get("confirmed")
        ):
            return False
        previous_end = end
    return complete or previous_end is not None


def assess_stop_control(radio, plan, execution, recorded):
    result = {"verified": False, "observations": len(recorded)}
    if len(recorded) != 1:
        return result | {
            "reason": "One actual Stop request during a transmitting child is required"
        }
    event = recorded[0]
    cases = execution["cases"]
    active = next((case for case in cases if case["case_id"] == event["campaign_case_id"]), None)
    if (
        execution["status"] != "cancelled"
        or execution["reason_code"] != "operator_cancel"
        or not execution["cleanup"]["confirmed"]
        or not verified_batch_runtime(plan, execution, complete=False)
        or not active
        or active["status"] != "cancelled"
        or active["child"] != {"service": "radio", "id": event["radio_run_id"]}
        or any(case["status"] != "completed" for case in cases[: active["index"]])
        or any(case["status"] != "skipped" for case in cases[active["index"] + 1 :])
        or (event["source"], event["radio_stage"]) != ("campaign_cancel_request", "transmitting")
        or (event["campaign_id"], event["plan_sha256"], event["host_instance_id"])
        != (execution["id"], execution["plan_sha256"], execution["host_instance_id"])
    ):
        return result | {"reason": "The Stop request does not match a bounded cancelled radio case"}
    child = radio.get(event["radio_run_id"])
    timing = child.get("host_transaction") or {}
    times = (timing.get("start_ns"), event.get("requested_monotonic_ns"), timing.get("end_ns"))
    if (
        child["status"] != "cancelled"
        or child["failure_stage"] != "transmitting"
        or not child["cleanup"]["confirmed"]
        or any(type(value) is not int for value in times)
        or not 0 <= times[0] <= times[1] <= times[2]
    ):
        return result | {"reason": "The linked radio child lacks confirmed transmitting-stage Stop"}
    try:
        archived_radio(radio, child)
    except (OSError, ValueError) as exc:
        return result | {"reason": str(exc)}
    return result | {
        "verified": True,
        "request": event,
        "radio_run_id": child["id"],
        "wire_sha256": child["wire_sha256"],
        "request_to_terminal_ns": times[2] - times[1],
    }


def ready_blockers(matrix, case, planner):
    if planner is None:
        return ["The campaign capability preview is unavailable"]
    plan = planner.preview(campaign_request(matrix, case))
    return list(
        dict.fromkeys(
            blocker
            for entry in plan["cases"]
            for blocker in entry["hardware_preflight"]["blockers"]
        )
    )
