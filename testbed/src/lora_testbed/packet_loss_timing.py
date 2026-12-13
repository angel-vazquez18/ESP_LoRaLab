"""Read the receiver clock of one archived PKT-02 missing-middle child."""

import hashlib
import io
import json
from collections import defaultdict

from pydantic import TypeAdapter

from . import control_v2, fault_accounting, fault_protocol_v2, v2
from . import rf_events_v2 as rf
from . import run_protocol_v2 as execution
from .experiments_v2 import KnownDataPlan, known_data, ldro_enabled
from .radio_accounting import failed_ranges
from .radio_runs import MAX_RADIO_EVENTS, MAX_WIRE_BYTES

_ID = TypeAdapter(rf.RunID)
# The finite receiver adds this sender-start allowance in rf_execution_apply(RF_ARM).
_ARM_WINDOW_US = 5_000_000
_PHASE_COMMANDS = {"run.prepare", "run.arm", "run.summary", "fault.status", "status.get"}


class _Incomplete(ValueError):
    """Only these fixed reasons may be surfaced from untrusted archived input."""


def _require(condition, reason):
    if not condition:
        raise _Incomplete(reason)


def _one(rows, name):
    it = iter(rows)
    row = next(it, None)
    _require(row is not None and next(it, None) is None, f"Missing or ambiguous {name}")
    return row


def _same(left, right):
    return json.dumps(left, sort_keys=True, allow_nan=False) == json.dumps(
        right, sort_keys=True, allow_nan=False
    )


def _context(record, result):
    plan = KnownDataPlan.model_validate(record["plan"])
    sender, receiver = plan.spec.direction.split("_TO_")
    cap = plan.link.fragment_payload_bytes
    count = (1200 + cap - 1) // cap
    lab = record["lab"]
    target = fault_protocol_v2.Injection.model_validate(lab["injection"])
    _require(
        plan.spec.source == "known_data"
        and plan.spec.security == "aes128_gcm"
        and plan.spec.message_bytes == 1200
        and plan.spec.message_count == 1
        and plan.link.ack_mode == "none"
        and plan.link.max_retries == 0
        and cap in (16, 64, 160, 199)
        and (record["sender"], record["receiver"], lab["role"]) == (sender, receiver, receiver)
        and target.action == "drop"
        and target.stage == "rx_before_reassembly"
        and target.attempt_index == 1
        and target.fragment_index == count // 2
        and type(record["message_id"]) is int
        and type(record["numbered_count"]) is int
        and target.message_id == record["message_id"] == 3
        and 4 <= record["numbered_count"] <= 10,
        "Child lacks the numbered PKT-02 middle drop and room for a recovery member",
    )
    bindings = record["physical_bindings"]
    _require(set(bindings) == {"A", "B"}, "Both physical connection bindings are required")
    for role, binding in bindings.items():
        _require(
            set(binding) == {"role", "device_id", "boot_id", "connection_id"},
            "Invalid receiver or sender connection binding",
        )
        _ID.validate_python(binding["connection_id"], strict=True)
        boot = TypeAdapter(control_v2.BootID).validate_python(binding["boot_id"], strict=True)
        _require(
            boot.split(":")[0] == binding["device_id"],
            "Boot identity differs from the enrolled device",
        )
        _require(
            binding["role"] == role
            and all(binding[k] == record["identities"][role][k] for k in ("device_id", "boot_id")),
            "Physical binding differs from the enrolled identity",
        )
    _require(
        all(bindings["A"][k] != bindings["B"][k] for k in ("device_id", "connection_id")),
        "Physical connections and devices must be distinct",
    )
    applied = execution.AppliedConfiguration.model_validate(record["applied_settings"][receiver])
    _require(
        applied.radio.model_dump()
        == {**plan.radio.model_dump(), "ldro_enabled": ldro_enabled(plan.radio)}
        and applied.link == plan.link,
        "Receiver applied settings differ from the declared child",
    )
    identity = record["identities"][receiver]
    descriptor = identity["capabilities"]["resource_limits"]["execution"]
    _require(
        descriptor["schema_sha256"]
        == record["execution_schema_sha256"]
        == execution.schema_digest(),
        "Receiver execution contract differs from the declared timer producer",
    )
    context = {
        "child_id": _ID.validate_python(record["id"], strict=True),
        "wire_run_id": _ID.validate_python(record["wire_run_id"], strict=True),
        "session_id": TypeAdapter(rf.SessionID).validate_python(record["session_id"], strict=True),
        "message_id": 3,
        "numbered_count": record["numbered_count"],
        "formal_workload": record["numbered_count"] == 10,
        "target_fragment": target.fragment_index,
        "fragment_payload_bytes": cap,
        "injection_id": target.injection_id,
        "receiver": dict(bindings[receiver]),
        "config_revision": applied.config_revision,
        "execution_schema_sha256": record["execution_schema_sha256"],
        "firmware_build_id": identity["firmware_build_id"],
    }
    result["context"] = context
    return plan, context


def _wire(record, raw, context, observed):
    receiver = record["receiver"]
    retained = iter(record["events"])
    _require(len(record["events"]) <= MAX_RADIO_EVENTS, "Child has too many retained events")
    previous, replies = {}, {}
    events, exchanges, commands = defaultdict(list), defaultdict(list), {}
    for line_no, line in enumerate(io.BytesIO(raw)):
        row = json.loads(line, object_pairs_hook=v2.unique_object)
        role, direction, frame = row["role"], row["direction"], row["record"]
        name, identifier = frame.get("name"), frame.get("command_id")
        if direction == "node_event":
            binding = record["physical_bindings"][role]
            _require(
                frame["kind"] == "event"
                and type(frame["v"]) is int
                and frame["v"] == 2
                and "role" not in frame
                and _same({"role": role, **frame}, next(retained, None))
                and frame["run_id"] == context["wire_run_id"]
                and frame["node_role"] == role
                and all(frame[k] == binding[k] for k in ("device_id", "boot_id")),
                "Radio event differs from the exact wire or bound child",
            )
            seq, uptime = frame["event_seq"], frame["uptime_us"]
            last_seq, last_time = previous.get(role, (0, 0))
            _require(
                type(seq) is int
                and last_seq < seq
                and type(uptime) is int
                and last_time <= uptime <= 2**53 - 1,
                "Event sequence or local uptime is invalid",
            )
            previous[role] = seq, uptime
            if role == receiver:
                events[name].append((line_no, frame))
                if name in ("message.missing", "message.result", "run.summary") or (
                    name == "run.state" and frame["data"].get("state") == "idle"
                ):
                    observed.append({"name": name, "event_seq": seq, "local_us": uptime})
        elif role == receiver and direction == "host_to_node" and name in _PHASE_COMMANDS:
            _require(
                type(frame.get("v")) is int and frame["v"] == 2 and frame.get("kind") == "command",
                "Receiver command envelope is incomplete",
            )
            c = control_v2.Command.model_validate(frame)
            _require(
                c.target_boot_id == context["receiver"]["boot_id"]
                and c.run_id
                in (
                    (None, context["wire_run_id"])
                    if name == "status.get"
                    else (context["wire_run_id"],)
                ),
                "Receiver command targets a different run or boot",
            )
            if identifier in commands:
                _require(commands[identifier][1] == c, "Conflicting repeated receiver command")
            else:
                commands[identifier] = (line_no, c)
        elif role == receiver and direction == "node_to_host" and identifier in commands:
            sent, c = commands[identifier]
            _require(
                type(frame.get("v")) is int and frame["v"] == 2 and frame.get("kind") == "reply",
                "Receiver reply envelope is incomplete",
            )
            reply = v2.Reply.model_validate(frame)
            _require(
                (reply.device_id, reply.boot_id, reply.command_seq)
                == (
                    context["receiver"]["device_id"],
                    context["receiver"]["boot_id"],
                    c.command_seq,
                ),
                "Receiver reply does not match its command or enrolled boot",
            )
            entries = exchanges[c.name]
            if identifier in replies:
                _require(
                    _same(replies[identifier].model_dump(), reply.model_dump()),
                    "Conflicting repeated receiver reply",
                )
            else:
                replies[identifier] = reply
                entries.append((sent, line_no, c, reply))
    _require(
        all(i in replies for i, (_, c) in commands.items() if c.name in ("run.prepare", "run.arm")),
        "Uncorrelated receiver preparation or arm",
    )
    _require(next(retained, None) is None, "A retained event is absent from the wire")
    return events, exchanges


def _timeout_floor(arm_deadline_us, reassembly_timeout_us, child_duration_ms):
    # Finite known messages use the tighter of the two declared limits after the arm window.
    effective = min(reassembly_timeout_us, child_duration_ms * 1000)
    return effective, arm_deadline_us + effective


def _measure(record, plan, context, events, exchanges, result):
    member, revision = context["message_id"], context["config_revision"]
    begin_i, ready = _one(events["run.prepared"], "receiver prepared event")
    prepared = rf.PreparedData.model_validate(ready["data"])
    _, pre_i, prepare, accepted = _one(exchanges["run.prepare"], "receiver preparation")
    arm_sent, arm_i, arm, receipt = _one(exchanges["run.arm"], "receiver arm")
    _require(accepted.ok and receipt.ok, "Receiver preparation or arming was rejected")
    params = execution.Prepare.model_validate(prepare.args)
    accepted_op = execution.Accepted.model_validate(accepted.result)
    armed = execution.Armed.model_validate(receipt.result)
    source = known_data(plan.spec.source_seed, member, 1200)
    _require(
        _same(params.spec.model_dump(), plan.spec.model_dump())
        and params.budget == prepared.budget
        and params.message_id == prepared.message_id == member
        and prepared.config_revision == revision
        and (prepared.source_sha256, prepared.source_length_bytes)
        == (hashlib.sha256(source).hexdigest(), 1200)
        and _same(arm.args, {"config_revision": revision})
        and arm.client_id == prepare.client_id
        and armed.role == "receiver"
        and armed.receiver_ready,
        "Prepared source, workload, timer or arm owner differs",
    )
    op_i, op = _one(
        (
            x
            for x in events["operation.result"]
            if x[1]["data"].get("operation_id") == accepted_op.operation_id
        ),
        "owned receiver preparation result",
    )
    _require(
        op["data"]["status"] == "completed"
        and op["data"]["result"] == record["prepared"][record["receiver"]]
        and op["data"]["result"]["artifact_state"] == "reserved"
        and op["data"]["result"]["sha256"] == prepared.source_sha256
        and op["data"]["result"]["length_bytes"] == prepared.source_length_bytes
        and pre_i < begin_i < op_i < arm_sent < arm_i
        and op["uptime_us"] <= armed.arm_deadline_us - _ARM_WINDOW_US <= receipt.uptime_us
        and armed.arm_deadline_us >= receipt.uptime_us,
        "Preparation terminal or arm chronology differs",
    )
    effective, floor = _timeout_floor(
        armed.arm_deadline_us, prepared.budget.reassembly_timeout_us, params.spec.max_duration_ms
    )
    _require(floor <= 2**53 - 1, "Reported receiver deadline exceeds the clock range")
    result["timer"] = {
        "prepared_reassembly_timeout_us": prepared.budget.reassembly_timeout_us,
        "child_max_duration_us": params.spec.max_duration_ms * 1000,
        "effective_duration_us": effective,
        "reported_arm_deadline_us": armed.arm_deadline_us,
        "sender_start_allowance_us": _ARM_WINDOW_US,
        "arm_reply_uptime_us": receipt.uptime_us,
        "arm_command_id": arm.command_id,
        "prepare_command_id": prepare.command_id,
        "prepare_operation_id": accepted_op.operation_id,
        "minimum_failure_report_us": floor,
        "internal_expiry_us": None,
        "permitted_reporting_delay_us": None,
    }
    # Reuse the existing controlled-arrival, missing-range and no-partial-delivery assertions.
    outcome = fault_accounting.assess(record, source)
    _require(
        outcome["outcome"] == "pass",
        "Controlled receiver drop or reconstruction evidence is incomplete",
    )
    event_i, applied = _one(events["fault.applied"], "applied receiver fault")
    hit = fault_protocol_v2.Applied.model_validate(applied["data"])
    _require(
        hit.injection_id == context["injection_id"]
        and hit.session_id == context["session_id"]
        and arm_i < event_i,
        "Applied drop is outside the owned receiver arm",
    )
    _, status_i, query, report = _one(
        (
            x
            for x in exchanges["fault.status"]
            if x[3].ok and _same(x[3].result, record["lab"]["report"])
        ),
        "observed fault status",
    )
    _require(
        query.client_id == arm.client_id
        and event_i < status_i
        and report.uptime_us >= applied["uptime_us"] >= hit.applied_us,
        "Fault status owner or time differs",
    )
    verdict = failed_ranges(record)
    _require(
        verdict
        and verdict["ranges_complete"]
        and verdict["missing_indexes"] == [context["target_fragment"]],
        "Missing indexes differ from the controlled target",
    )
    missing_i, missing = _one(events["message.missing"], "receiver missing-range part")
    fail_i, failed = _one(events["message.result"], "failed receiver message")
    summary_i, final = _one(events["run.summary"], "receiver timeout summary")
    idle_i, idle = _one(
        (x for x in events["run.state"] if x[1]["data"].get("state") == "idle"),
        "receiver idle event",
    )
    part = rf.MissingData.model_validate(missing["data"])
    msg = rf.MessageData.model_validate(failed["data"])
    summary = rf.SummaryData.model_validate(final["data"])
    idle_state = rf.StateData.model_validate(idle["data"])
    _require(
        part.message_id == msg.message_id == summary.message_id == member
        and msg.status == "failed"
        and msg.complete_us is None
        and summary.role == "receiver"
        and summary.stop_reason == "timeout"
        and summary.session_id == context["session_id"]
        and summary.config_revision == idle_state.config_revision == revision
        and _same(final["data"], record["summaries"][record["receiver"]])
        and event_i < missing_i < fail_i < summary_i < idle_i,
        "Missing report, failed message, summary or idle differs",
    )
    result["failure_reports"] = {
        "missing_indexes": verdict["missing_indexes"],
        "missing_event_seq": missing["event_seq"],
        "missing_report_us": missing["uptime_us"],
        "failed_event_seq": failed["event_seq"],
        "failed_report_us": failed["uptime_us"],
        "failed_report_minus_floor_us": failed["uptime_us"] - floor,
        "early_report": min(failed["uptime_us"], missing["uptime_us"]) < floor,
    }
    _, readback_i, summary_command, readback = _one(
        exchanges["run.summary"], "receiver summary readback"
    )
    _require(
        readback.ok
        and summary_command.client_id == arm.client_id
        and summary_i < readback_i
        and final["uptime_us"] <= readback.uptime_us
        and rf.SummaryData.model_validate(readback.result) == summary,
        "Receiver summary readback differs from the observed timeout",
    )
    # The report envelope predates application of the arm. There is no observed
    # timestamp for the internal expiry transition or an independent lateness tolerance.
    arrivals = []
    for idx, event in events["rx.frame"]:
        frame = rf.ReceivedData.model_validate(event["data"])
        _require(
            arm_i < idx < missing_i and receipt.uptime_us <= frame.rx_done_us <= event["uptime_us"],
            "Receiver RF activity is outside its armed reporting window",
        )
        arrivals.append(frame.rx_done_us)
    _require(
        arrivals
        and (min(arrivals), max(arrivals)) == (summary.first_rx_us, summary.last_rx_us)
        and summary.telemetry_drops == 0
        and not summary.cleanup_errors
        and not summary.validity_reasons
        and all(i < missing_i for i, _ in events["rx.accepted"])
        and all(i <= idle_i for i, _ in events["run.state"]),
        "Receiver observations do not corroborate timeout cessation",
    )
    result["failure_reports"].update(first_rx_done_us=min(arrivals), last_rx_done_us=max(arrivals))
    seen = []
    for sent, _, command, reply in exchanges["status.get"]:
        if sent <= idle_i:
            continue
        _require(
            reply.ok and command.client_id == arm.client_id,
            "Post-timeout status is unconfirmed or belongs to another owner",
        )
        health = v2.Health.model_validate(reply.result)
        _require(
            health.state == "idle"
            and health.node_role == record["receiver"]
            and health.run_id is None
            and health.operation_id is None
            and health.config_revision == revision
            and _same(health.radio, record["applied_settings"][record["receiver"]]["radio"])
            and _same(health.link, record["applied_settings"][record["receiver"]]["link"])
            and idle["uptime_us"] <= health.uptime_us <= reply.uptime_us,
            "Post-timeout status does not confirm the bound idle receiver",
        )
        seen.append((health.uptime_us, reply.uptime_us, command.command_id))
    _require(seen, "Missing post-timeout idle receipt from the bound receiver")
    _require(
        seen == sorted(seen, key=lambda item: item[0]),
        "Post-timeout receiver status moved backwards",
    )
    first, reply_tick, command_id = seen[0]
    result["cessation"] = {
        "scope": "observed_receiver_execution_idle",
        "summary_event_seq": final["event_seq"],
        "timeout_summary_us": final["uptime_us"],
        "idle_event_seq": idle["event_seq"],
        "idle_event_us": idle["uptime_us"],
        "idle_status_us": first,
        "idle_status_reply_us": reply_tick,
        "idle_command_id": command_id,
        "idle_confirmed_by_us": first,
        "last_idle_status_us": seen[-1][0],
        "post_timeout_idle_receipts": len(seen),
    }


def assess_reassembly_deadline(child_record, wire_bytes, *, expected_receiver_binding=None):
    """Assess the named C2 child using its original NDJSON and the independent parent binding."""
    result = {
        "assessment": "unavailable",
        "reason": None,
        "clock_domain": "receiver_boot_uptime_us",
        "scope": "finite_receiver_reported_timeout_floor_and_observed_cessation",
        "observed_wire_reports": [],
        "context": None,
        "wire_sha256": None,
        "timer": None,
        "failure_reports": None,
        "cessation": None,
        "hardware_validated": False,
    }
    try:
        _require(
            isinstance(wire_bytes, bytes) and 0 < len(wire_bytes) <= MAX_WIRE_BYTES,
            "Missing or oversized receiver wire evidence",
        )
        digest = hashlib.sha256(wire_bytes).hexdigest()
        archived = child_record["saved_files"]["wire"]
        _require(
            digest == archived["sha256"] == child_record["wire_sha256"]
            and type(archived["length_bytes"]) is int
            and type(child_record["wire_bytes"]) is int
            and len(wire_bytes) == archived["length_bytes"] == child_record["wire_bytes"],
            "Archived wire hash or length differs",
        )
        result["wire_sha256"] = digest
        plan, ctx = _context(child_record, result)
        _require(
            expected_receiver_binding is None or _same(ctx["receiver"], expected_receiver_binding),
            "Independent parent receiver connection binding differs",
        )
        events, exchanges = _wire(child_record, wire_bytes, ctx, result["observed_wire_reports"])
        _measure(child_record, plan, ctx, events, exchanges, result)
        _require(
            expected_receiver_binding is not None
            and _same(ctx["receiver"], expected_receiver_binding),
            "Independent parent receiver connection binding is missing or differs",
        )
        if result["failure_reports"]["early_report"]:
            result.update(
                assessment="failed",
                reason="Receiver reported the missing message before its declared lower bound",
            )
        else:
            result.update(assessment="verified")
    except _Incomplete as exc:
        result["reason"] = str(exc)
    except (
        KeyError,
        TypeError,
        ValueError,
        IndexError,
        AttributeError,
        RecursionError,
        OverflowError,
    ):
        result["reason"] = "Invalid or incomplete archived receiver evidence"
    return result
