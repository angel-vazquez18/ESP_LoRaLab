"""Own the attended TIME-02 reset window and its explicitly enrolled continuation."""

import asyncio
import json
from copy import deepcopy
from time import monotonic_ns
from types import SimpleNamespace
from uuid import uuid4

from . import clock_analysis as clock
from . import content_series, ops_reconnect, v2
from .clock_rf_evidence import matched_member_observation, radio_clock_context
from .experiments_v2 import known_data
from .radio_runs import _NumberedRadioLifecycle
from .time02_acquisition import _canonical, _open, _sha
from .time02_expiry_evidence import _active_prefix, _check_arm, _check_unmapped
from .time02_numbered import NumberedClockOwner, request_for
from .time02_supervisor import (
    SourceObservation,
    _custody,
    case_sha256,
    expiry_case_exports,
)
from .time02_verified_archive import (
    VerifiedInstall,
    VerifiedTime02Archive,
    _Fence,
    _Preparation,
    _validate_installs,
    make_observer_receipt,
    open_verified_archive,
    project_verified,
)

_RESET_WINDOW_S = 20
_PROCESS_CLOCK = str(uuid4())
_RESET_EXCLUSION = "calibration_invalidated_by_reset"
_PHASES = ("tx_command_to_rx_done_us", "tx_command_to_application_accept_us")
_CLOCK_FAILURES = {"capture_connection_changed", "device_boot_or_capture_changed"}


def _peer(role):
    return "B" if role == "A" else "A"


def _digest(value):
    return _sha(_canonical(value))


def _target(case):
    target = case["reset_role"]
    if (
        case["group"] != "C5"
        or case["condition"] != "normal"
        or target not in ("A", "B")
        or case["variant"] != f"reset_{target.lower()}"
        or case["message_count"] != 10
        or case["security"] != "aes128_gcm"
        or tuple(case["one_way_phases"]) != _PHASES
    ):
        raise ValueError("TIME-02 reset requires one authored normal-load C5 case")
    return target


def _setup(record):
    return {
        "context": radio_clock_context(record).model_dump(),
        "key_set_id": record["security"]["key_set_id"],
        "applied_settings": record["applied_settings"],
        "bindings": record["physical_bindings"],
    }


def _exchange_pairs(trace, names, binding):
    """Recheck acceptance on this exact owner and boot in retained wire order."""
    commands, replies, pending = [], [], None
    for row in trace:
        if row["direction"] == "host_to_node":
            command = v2.Command.model_validate(row["record"])
            if pending is not None and pending != command:
                raise ValueError("TIME-02 reset exchange retry changed the command")
            pending = command
        elif row["direction"] == "node_to_host" and pending is not None:
            reply = v2.Reply.model_validate(row["record"])
            if (
                not reply.ok
                or (reply.device_id, reply.boot_id) != (binding["device_id"], binding["boot_id"])
                or (reply.command_id, reply.command_seq)
                != (pending.command_id, pending.command_seq)
                or (
                    commands
                    and (
                        pending.client_id != commands[-1].client_id
                        or pending.command_seq <= commands[-1].command_seq
                        or reply.uptime_us < replies[-1].uptime_us
                    )
                )
            ):
                raise ValueError("TIME-02 reset exchange does not prove owned acceptance")
            commands.append(pending)
            replies.append(reply)
            pending = None
        else:
            raise ValueError("TIME-02 reset exchange has an unexpected wire row")
    if pending is not None or [row.name for row in commands] != list(names):
        raise ValueError("TIME-02 reset exchange is incomplete or reordered")
    return commands, replies


def _idle(reply, binding):
    status = v2.Health.model_validate(reply.result)
    if (
        status.node_role != binding["role"]
        or status.state != "idle"
        or status.run_id is not None
        or status.operation_id is not None
        or status.security_ready
    ):
        raise ValueError("TIME-02 reset requires an idle, unkeyed status reply")


def _peer_fence(data, snapshot, rows, *, peer, target, setup, armed_ns, deadline_ns, closed_ns):
    failure = snapshot["failure"]
    faults = failure.get("connection_faults", {})
    fault = faults.get(target, {})
    if (
        data.state != "invalid"
        or data.invalidation.reason != failure["reason"]
        or failure["reason"] not in _CLOCK_FAILURES
        or set(faults) != {target}
        or fault.get("kind") not in {"identity_change", "serial_io"}
        or fault.get("connection_id") != setup["bindings"][target]["connection_id"]
        or not armed_ns < fault["host_monotonic_ns"] <= min(deadline_ns, closed_ns)
        or snapshot["cleanup"][target]["confirmed"] is not False
        or "attached_work" in snapshot["cleanup"]
    ):
        raise ValueError("TIME-02 did not retain the selected role's original reset interruption")
    if fault["kind"] == "identity_change":
        observed = {"device_id": fault["observed_device_id"], "boot_id": fault["observed_boot_id"]}
        if (
            observed["device_id"] != setup["bindings"][target]["device_id"]
            or observed["boot_id"] == setup["bindings"][target]["boot_id"]
            or failure["retired"] != {target: observed}
        ):
            raise ValueError("TIME-02 decoder observed a different device or original boot")
    elif failure["retired"]:
        raise ValueError("TIME-02 serial loss disagrees with the original decoder attribution")
    cleanup = snapshot["cleanup"][peer]
    if cleanup["confirmed"] is not True or cleanup["evidence_complete"] is not True:
        raise ValueError("TIME-02 surviving peer clock fence is incomplete")
    fence = _Fence(
        stop_reply_uptime_us=snapshot["stop_reply_uptime_us"][peer],
        stop_report=cleanup["report"],
        drain=[
            {"reply_uptime_us": tick, "page": page}
            for tick, page in zip(
                snapshot["terminal_page_reply_uptime_us"][peer],
                snapshot["terminal_pages"][peer],
                strict=True,
            )
        ],
    )
    stop_ns = snapshot["stop_reply_monotonic_ns"][peer]
    page_times = snapshot["terminal_page_reply_monotonic_ns"][peer]
    if (
        not fault["host_monotonic_ns"] <= stop_ns <= closed_ns
        or len(page_times) != len(fence.drain)
        or page_times != sorted(page_times)
        or any(not stop_ns <= tick <= closed_ns for tick in page_times)
    ):
        raise ValueError("TIME-02 peer clock stop/drain is outside the original terminal boundary")
    prep = snapshot["prepared"][peer]
    edges = getattr(data.capture, peer.lower()).edges
    tip = edges[-1].local_us
    cursor = len(edges)
    tick = fence.stop_reply_uptime_us
    if tip > tick or fence.stop_report.unread > fence.stop_report.recorded:
        raise ValueError("TIME-02 peer clock stop tick or count is inconsistent")
    for entry in fence.drain:
        page = entry.page
        if (
            entry.reply_uptime_us < tick
            or page.capture_method != prep["capture_method"]
            or not page.first_retained <= page.first_index == cursor
            or page.next_index != cursor + len(page.edges)
        ):
            raise ValueError("TIME-02 peer terminal pages are missing or reordered")
        for edge in page.edges:
            if (
                edge.pulse_index != cursor
                or edge.capture_us > fence.stop_reply_uptime_us
                or abs(edge.capture_us - tip - clock.INTERVAL_US)
                > data.capture.pulse_interval_tolerance_us
            ):
                raise ValueError("TIME-02 peer terminal edge is outside the original capture")
            cursor += 1
            tip = edge.capture_us
        tick = entry.reply_uptime_us
    if cursor != fence.stop_report.recorded:
        raise ValueError("TIME-02 peer terminal page drain is incomplete")
    if (
        not rows
        or rows[0]
        != {
            "wire_run_id": setup["context"]["run_id"],
            "clock_fence": {"confirmed": False, "reason": "clock_fence_unconfirmed"},
        }
        or any(row["role"] != peer for row in rows[1:])
    ):
        raise ValueError("TIME-02 peer RF cleanup is missing original clock-fence ordering")
    commands, replies = _exchange_pairs(
        rows[1:], ("run.stop", "session.close", "status.get"), setup["bindings"][peer]
    )
    if (
        commands[0].run_id != setup["context"]["run_id"]
        or commands[1].run_id != setup["context"]["run_id"]
        or commands[2].run_id is not None
        or any(
            cmd.target_boot_id != setup["bindings"][peer]["boot_id"]
            or _sha(cmd.client_id.encode()) != snapshot["capture_owner_sha256"][peer]
            for cmd in commands
        )
        or replies[0].uptime_us < tick
    ):
        raise ValueError("TIME-02 peer RF stop/close is outside the surviving clock owner")
    _idle(replies[-1], setup["bindings"][peer])
    return fault, tick


def _checked_member(radio, child, setup, wire_id, request, checkpoint, capture, *, wire_count):
    if (
        _setup(child) != setup
        or child["message_id"] != wire_id
        or child["numbered_count"] != wire_count
    ):
        raise ValueError("TIME-02 saved member scope differs from its original admission")
    owner = SimpleNamespace(
        count=child["numbered_count"],
        session_id=setup["context"]["session_id"],
        wire_run_id=setup["context"]["run_id"],
        bindings=setup["bindings"],
        applied_settings=setup["applied_settings"],
        key_set_id=setup["key_set_id"],
    )
    positive = content_series.positive_member(child, request, owner, wire_id, radio.content)
    if positive["exclusions"]:
        raise ValueError("TIME-02 saved DATA failed independent protected delivery checks")
    expected = known_data(request.source_seed, wire_id, request.message_bytes)
    length, digest = NumberedClockOwner.checkpoint(
        SimpleNamespace(radio=radio),
        child,
        expected,
        wire_prefix_bytes=checkpoint["wire_prefix_bytes"],
    )
    if (length, digest) != (checkpoint["wire_prefix_bytes"], checkpoint["wire_prefix_sha256"]):
        raise ValueError("TIME-02 saved DATA differs from its original wire checkpoint")
    clocks = {role: getattr(capture, role.lower()).identity for role in "AB"}
    return matched_member_observation(child, clocks)


def _pre_reset_projection(ledger, radio, run, case, checkpoint):
    original = checkpoint["clock"]
    raw = _canonical(original["acquisition"])
    snapshot = original["snapshot"]
    ack = original["install_acknowledgements"]
    data = _open(raw, _digest(original["acquisition"]))
    setup = checkpoint["setup"]
    member = checkpoint["member"]
    child = radio.get(member["child_run_id"])
    binding = {role: value.model_dump() for role, value in data.bindings.items()}
    if (
        checkpoint["case_sha256"] != case_sha256(case)
        or binding != run["physical_bindings"]
        or setup["bindings"] != binding
        or data.context.model_dump() != setup["context"]
        or data.state != "ready"
        or len(data.observations) != 1
        or child["id"] != case["run_ids"][0]
    ):
        raise ValueError("TIME-02 original control is outside the selected pre-reset case")
    obs = _checked_member(
        radio, child, setup, 1, request_for(case), member, data.capture, wire_count=10
    )
    saved = ledger.db.execute(
        "SELECT source, receipt FROM time02_supervised_observers "
        "WHERE calibration_id=? AND child_id=? AND observer_id=?",
        (data.capture.calibration_id, child["id"], child["id"]),
    ).fetchone()
    source = SourceObservation(
        child_id=child["id"],
        observer_id=child["id"],
        kind="rf",
        context=data.context,
        bindings=data.bindings,
        observation=obs,
    )
    if saved is None or (
        SourceObservation.model_validate_json(saved["source"]) != source
        or _canonical(make_observer_receipt("rf", data.context, obs).model_dump())
        != saved["receipt"]
        or data.observations[0].raw != obs
        or data.observations[0].valid is not True
    ):
        raise ValueError("TIME-02 original pre-reset observer custody is incomplete")
    active = snapshot["last_active_observations"]
    epoch = SimpleNamespace(
        format="time02_reset_active_control_v1",
        acquisition_sha256=_sha(raw),
        supplement_sha256=snapshot["supplement_sha256"],
        preparations={
            role: _Preparation.model_validate(prep) for role, prep in snapshot["prepared"].items()
        },
        active_uptime_us={role: active[role]["clock_reply_uptime_us"] for role in "AB"},
        installs=[VerifiedInstall.model_validate(row) for row in snapshot["verified_installs"]],
        fences={r: SimpleNamespace(drain=[]) for r in "AB"},
    )
    for role in "AB":
        _check_arm(data, role, epoch.preparations[role], snapshot["arm_receipts"][role])
    collector = _active_prefix(data, data.capture, epoch, snapshot)
    installs = _validate_installs(collector, epoch)
    reader = VerifiedTime02Archive(collector, data.bindings, epoch, {})
    reader._join_install_acks(ack, _digest(ack))
    result = project_verified(
        collector,
        data.context,
        installs,
        epoch.active_uptime_us,
        obs,
        final=True,
        installed_rf_fit=True,
    )
    if (
        result != member["live_projection"]
        or not result["valid"]
        or any(result[phase] is None for phase in _PHASES)
    ):
        raise ValueError("TIME-02 original pre-reset phases failed independent replay")
    return data, result


def _read_handoff(ledger, radio, run, case):
    target = _target(case)
    try:
        state = case["measurements"]["time02_reset"]
        if (
            state["state"] != "awaiting_reenrollment"
            or run["status"] != "completed"
            or state["clock_process"] != _PROCESS_CLOCK
        ):
            raise ValueError("TIME-02 reset handoff is unavailable in this host clock process")
        documents = [row["document"] for row in ledger.all_evidence(run["id"], case_id=case["id"])]
        checkpoint, terminal = (
            _pinned(documents, f"time02_reset_{label}", state[f"{label}_sha256"])
            for label in ("checkpoint", "terminal")
        )
        clock_data, control = _pre_reset_projection(ledger, radio, run, case, checkpoint)
        assets = dict(expiry_case_exports(ledger.db, run, case))
        partial = case["measurements"]["time02_capture"]
        raw = assets["time02-epoch-1/acquisition.json"]
        partial_data = _open(raw, partial["archive_sha256"])
        snapshot = json.loads(
            assets["time02-epoch-1/snapshot.json"], object_pairs_hook=v2.unique_object
        )
        if (
            partial_data.context != clock_data.context
            or partial_data.bindings != clock_data.bindings
            or partial_data.capture.calibration_id != clock_data.capture.calibration_id
            or any(
                getattr(partial_data.capture, r.lower()).identity
                != getattr(clock_data.capture, r.lower()).identity
                for r in "AB"
            )
        ):
            raise ValueError("TIME-02 partial clock evidence differs from the pre-reset owner")
        fault, peer_tick = _peer_fence(
            partial_data,
            snapshot,
            terminal["rf_trace"],
            peer=_peer(target),
            target=target,
            setup=checkpoint["setup"],
            armed_ns=checkpoint["armed_monotonic_ns"],
            deadline_ns=checkpoint["deadline_monotonic_ns"],
            closed_ns=terminal["closed_monotonic_ns"],
        )
        if terminal["fault"] != fault:
            raise ValueError("TIME-02 original decoder fault differs from the handoff")
        return {
            "target": target,
            "checkpoint": checkpoint,
            "terminal": terminal,
            "control": control,
            "old_capture_ids": {
                r: getattr(clock_data.capture, r.lower()).identity.capture_id for r in "AB"
            },
            "old_calibration_id": clock_data.capture.calibration_id,
            "supplement_sha256": snapshot["supplement_sha256"],
            "instrument_sha256": clock_data.capture.capture_bounds.evidence_sha256,
            "peer_fence_uptime_us": peer_tick,
        }
    except (AttributeError, IndexError, KeyError, TypeError, RecursionError, OSError) as exc:
        raise ValueError("TIME-02 reset handoff originals are missing or invalid") from exc


def _pinned(documents, field, digest):
    candidates = [document[field] for document in documents if field in document]
    if len(candidates) != 1 or _digest(candidates[0]) != digest:
        raise ValueError(f"TIME-02 original {field} failed its saved digest check")
    return candidates[0]


def validate_reenrollment(ledger, radio, adapter, prior_run, prior_case, reenrollment):
    """Gate recovery without issuing a command or accepting a caller-projected verdict."""
    prior = _read_handoff(ledger, radio, prior_run, prior_case)
    target = prior["target"]
    try:
        old = prior_run["physical_bindings"]
        fresh = {r: adapter.bind(r) for r in "AB"}
        node = adapter.current(fresh[target])
        fault = prior["terminal"]["fault"]
        enrolled = reenrollment["completed_monotonic_ns"]
        if (
            fresh[_peer(target)] != old[_peer(target)]
            or fresh[target]["device_id"] != old[target]["device_id"]
            or fresh[target]["boot_id"] == old[target]["boot_id"]
            or fresh[target]["connection_id"] == old[target]["connection_id"]
            or reenrollment["binding"] != fresh[target]
            or reenrollment["prior_binding"] != old[target]
            or not prior["terminal"]["closed_monotonic_ns"] < enrolled <= monotonic_ns()
            or (
                fault["kind"] == "identity_change"
                and fresh[target]["boot_id"] != fault["observed_boot_id"]
            )
        ):
            raise ValueError(
                "TIME-02 requires re-enrollment of the same device on the changed boot"
            )
        commands, replies = _exchange_pairs(
            reenrollment["trace"], ("hello", "control.claim", "status.get"), fresh[target]
        )
        hello = v2.Hello.model_validate(replies[0].result)
        if (
            hello != node.identity
            or any(cmd.client_id != node.client_id or cmd.run_id is not None for cmd in commands)
            or commands[0].target_boot_id is not None
            or any(cmd.target_boot_id != fresh[target]["boot_id"] for cmd in commands[1:])
            or commands[1].args != {"node_role": target}
        ):
            raise ValueError(
                "TIME-02 fresh hello/claim/status did not establish the selected owner"
            )
        _idle(replies[-1], fresh[target])
        if (
            node.health is None
            or node.health.security_ready
            or node.health.operation_id is not None
            or node.health.state != "idle"
        ):
            raise ValueError("TIME-02 re-enrolled target is no longer idle and unkeyed")
        proof = ledger.get(reenrollment["if01_procedure_id"])
        if (
            not proof
            or proof["catalog_id"] != "IF-01"
            or proof["status"] != "completed"
            or proof["physical_bindings"].get(target) != fresh[target]
            or not prior_run["finished_at"] <= proof["created_at"] <= proof["finished_at"]
        ):
            raise ValueError("TIME-02 recovery requires IF-01 stale-boot proof on this enrollment")
        case = next(
            (
                row
                for row in proof["cases"]
                if row["variant"] == "stale_boot"
                and row["role"] == target
                and row["assessment"] == "pass"
                and row["cleanup_verified"]
            ),
            None,
        )
        if case is None:
            raise ValueError("TIME-02 re-enrolled role lacks a passing IF-01 stale-boot case")
        rows = [row["document"] for row in ledger.all_evidence(proof["id"], case_id=case["id"])]
        ops_reconnect.assert_stale_boot_trace(rows, old[target], fresh[target])
    except (AttributeError, IndexError, KeyError, TypeError, RecursionError) as exc:
        raise ValueError(
            "TIME-02 reset requires original fresh enrollment and IF-01 receipts"
        ) from exc
    return prior | {
        "bindings": fresh,
        "reenrollment": deepcopy(reenrollment),
        "if01_case_id": case["id"],
        "if01_evidence_sha256": _digest(rows),
    }


class _ResetOwner(NumberedClockOwner):
    def __init__(self, provider, execution, run, case, radio, adapter, prior=None):
        super().__init__(provider, execution.ledger, run, case, radio, adapter, request_for(case))
        self.execution = execution
        self.prior = prior
        self.wire_message_count = 9 if prior is not None else 10
        self.setup = None
        self.control_clock = None
        self.unmapped = {}
        self.unmapped_before = {}
        self.rf_trace = []

    def retain(self, row):
        self.ledger.append(self.run["id"], self.case["id"], row)

    def lifecycle(self):
        return _NumberedRadioLifecycle(
            ready=self.ready,
            before_member=self.before_member,
            observe=self.observe,
            fence=self.fence,
            expected_count=self.wire_message_count,
        )

    def check_setup_source(self, record, prepared):
        """Join reviewed setup to the original public trace written by this radio child."""
        with self.radio.content(record["id"], "wire").open("rb") as stream:
            original = stream.read(record["wire_bytes"])
        trace = {role: [] for role in "AB"}
        for line in original.splitlines():
            value = json.loads(line, object_pairs_hook=v2.unique_object)
            wire = value["record"]
            if wire["kind"] in ("session.setup", "session.setup.result"):
                trace[value["role"]].append({"direction": value["direction"], "record": wire})
        retained = json.loads(prepared.peer_ownership, object_pairs_hook=v2.unique_object)
        if (
            len(original) != record["wire_bytes"]
            or trace != retained
            or any(
                not trace[role]
                or trace[role][0]["record"]["key_set_id"] != self.setup["key_set_id"]
                for role in "AB"
            )
        ):
            raise ValueError("TIME-02 reviewed protected setup differs from its original wire")

    async def ready(self, record):
        self.setup = _setup(record)
        if self.prior is not None:
            old = self.prior["checkpoint"]["setup"]
            if (
                self.setup["bindings"] != self.prior["bindings"]
                or any(
                    self.setup["context"][key] == old["context"][key]
                    for key in ("run_id", "session_id")
                )
                or not self.setup["key_set_id"]
                or self.setup["key_set_id"] == old["key_set_id"]
            ):
                raise ValueError("TIME-02 reset recovery requires a fresh protected RF scope")
        prepared = self.provider.prepare(
            self.case, record, read_observer=self.read_observer, work=self.capture_work
        )
        self.check_setup_source(record, prepared)
        capture = prepared.capture
        capture.enable_reset_custody()
        if self.prior is not None:
            identities = {r: capture._identity(r).capture_id for r in "AB"}
            if (
                set(identities.values()) & set(self.prior["old_capture_ids"].values())
                or capture.capture.calibration_id == self.prior["old_calibration_id"]
                or capture.schema != self.prior["supplement_sha256"]
                or capture.capture.capture_bounds is None
                or capture.capture.capture_bounds.evidence_sha256 != self.prior["instrument_sha256"]
            ):
                raise ValueError("TIME-02 reset recovery requires new captures and original bounds")
            capture.defer_reset_mapping(
                peer_role=_peer(self.prior["target"]),
                peer_fence_uptime_us=self.prior["peer_fence_uptime_us"],
            )
        await self.activate(record, prepared, numbered_reset_case=True)

    async def before_member(self, record):
        wire_id = record["message_id"]
        if wire_id != len(self.members) + 1 or self.excluded:
            raise ValueError("TIME-02 reset members are incomplete or out of order")
        if self.prior is None:
            await super().before_member(record)
            return
        capture = self.supervisor.capture
        if radio_clock_context(record) != capture.context:
            raise ValueError("TIME-02 reset member is outside the fresh protected owner")
        if wire_id == 9:
            capture.release_recovery_mapping()
            await super().before_member(record)
        else:
            before = await capture.unmapped_readbacks()
            self.unmapped_before[wire_id] = before
            self.retain(
                {
                    "time02_reset_unmapped_admission": {
                        "ordinal": wire_id + 1,
                        "wire_message_id": wire_id,
                        "child_run_id": record["id"],
                        "before": before,
                    }
                }
            )

    async def project_member(self, record, observation):
        capture = self.supervisor.capture
        wire_id = record["message_id"]
        if self.prior is not None and wire_id < 9:
            row = {
                "ordinal": wire_id + 1,
                "wire_message_id": wire_id,
                "child_run_id": record["id"],
                "raw": observation.model_dump(),
                "before": self.unmapped_before[wire_id],
                "after": await capture.unmapped_readbacks(),
            }
            digest = _digest(row)
            self.retain({"time02_reset_unmapped_member": row, "sha256": digest})
            self.unmapped[wire_id] = digest
            return {"raw": row["raw"], "valid": False, "reason": _RESET_EXCLUSION} | dict.fromkeys(
                _PHASES
            )
        result = await super().project_member(record, observation)
        if not result["valid"] or any(result[phase] is None for phase in _PHASES):
            raise ValueError("TIME-02 reset calibrated control needs both original one-way phases")
        if self.prior is None:
            raw, snapshot, ack = await capture.checkpoint_reset_control()
            self.control_clock = {
                "acquisition": json.loads(raw),
                "snapshot": snapshot,
                "install_acknowledgements": json.loads(ack),
            }
        return result

    async def member(self, numbered):
        async def child(request, owner):
            return await self.execution.matrix_radio_child(
                self.run,
                self.case,
                request,
                self.radio,
                self.adapter,
                "time02_c5_fresh_member" if self.prior else "time02_c5_pre_reset_control",
                numbered=owner,
            )

        record = await self.run_child(child, self.request, numbered)
        if record["message_id"] not in self.members or self.excluded:
            failure = next(iter(self.excluded.values()), None)
            raise ValueError(failure or "TIME-02 reset member did not retain timing evidence")
        return record

    def record_rf(self, row):
        self.rf_trace.append(row)
        self.retain({"time02_reset_rf_fence": row})

    async def close(self, numbered):
        task = asyncio.create_task(self.radio.close_numbered(numbered, self.record_rf))
        cancelled = False
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                cancelled = True
        return task.result(), cancelled


def _settle(case, state, reason, *, cleanup=False):
    passed = state == "verified"
    case.update(
        status="completed",
        assessment="pass" if passed else "inconclusive",
        reason=reason,
        cleanup_verified=cleanup,
        assertions=[
            {
                "code": "reset_concurrent_clock_exclusion_and_fresh_calibration",
                "outcome": "pass" if passed else "inconclusive",
            }
        ],
    )
    case["measurements"]["time02_reset"]["state"] = state


async def run_before_reset(provider, execution, run, case, radio, adapter):
    """Checkpoint valid original DATA, watch for the selected operator reset, then release."""
    target = _target(case)
    owner = _ResetOwner(provider, execution, run, case, radio, adapter)
    state = {
        "state": "checkpointing",
        "role": target,
        "clock_process": _PROCESS_CLOCK,
        "case_sha256": case_sha256(case),
        "first_excluded_ordinal": 2,
    }
    case.setdefault("measurements", {})["time02_reset"] = state
    numbered = radio.numbered_session(
        owner.wire_message_count,
        lab=False,
        security=owner.request.security,
        _lifecycle=owner.lifecycle(),
    )
    checkpoint = None
    failure_reason = None
    try:
        await owner.member(numbered)
        checkpoint = {
            "case_sha256": state["case_sha256"],
            "setup": owner.setup,
            "member": owner.members[1],
            "clock": owner.control_clock,
            "last_old_ordinal": 1,
            "first_excluded_ordinal": 2,
            "undispatched_ordinals": list(range(2, 11)),
        }
        # Replay and commit the valid original before any operator-facing instruction.
        _pre_reset_projection(execution.ledger, radio, run, case, checkpoint)
        armed = monotonic_ns()
        deadline = armed + _RESET_WINDOW_S * 1_000_000_000
        checkpoint.update(armed_monotonic_ns=armed, deadline_monotonic_ns=deadline)
        owner.retain({"time02_reset_checkpoint": checkpoint})
        state.update(state="awaiting_reset", checkpoint_sha256=_digest(checkpoint))
        run["time02_reset_operator_action"] = {
            "role": target,
            "phase": "reset",
            "expires_monotonic_ns": deadline,
        }
        execution.ledger.save(run)
        try:
            remaining = (deadline - monotonic_ns()) / 1_000_000_000
            async with asyncio.timeout(max(0, remaining)):
                await asyncio.shield(owner.capture_task)
        except TimeoutError:
            failure_reason = "The attended reset window ended without an attributable reset"
        except (OSError, ValueError) as exc:
            failure_reason = str(exc)
    except asyncio.CancelledError:
        state["state"] = "cancelled"
        raise
    except (OSError, ValueError) as exc:
        failure_reason = str(exc)
    finally:
        run.pop("time02_reset_operator_action", None)
        try:
            execution.ledger.save(run)
        finally:
            cleanup, cancelled_during_close = await owner.close(numbered)
        closed = monotonic_ns()
        receipt = case.get("measurements", {}).get("time02_capture", {})
        terminal = {
            "closed_monotonic_ns": closed,
            "rf_trace": owner.rf_trace,
            "rf_cleanup": cleanup,
            "clock_calibration_id": receipt.get("calibration_id"),
            "failure": receipt.get("failure"),
            "fault": ((receipt.get("failure") or {}).get("connection_faults") or {}).get(target),
        }
        owner.retain({"time02_reset_terminal": terminal})
        state["terminal_sha256"] = _digest(terminal)
        state["target_fault"] = terminal["fault"]
        if cancelled_during_close:
            state["state"] = "cancelled"
            execution.ledger.save(run)
            raise asyncio.CancelledError
    full_cleanup = (
        all(row["confirmed"] for row in cleanup.values())
        and (numbered._lifecycle.fence_result or {}).get("confirmed") is True
    )
    if checkpoint is None or not terminal["fault"]:
        _settle(
            case,
            "inconclusive",
            failure_reason or "Selected reset was not observed",
            cleanup=full_cleanup,
        )
        return
    state["state"] = "awaiting_reenrollment"
    try:
        _read_handoff(execution.ledger, radio, run | {"status": "completed"}, case)
    except (OSError, ValueError) as exc:
        _settle(case, "inconclusive", str(exc), cleanup=full_cleanup)
    else:
        _settle(case, "awaiting_reenrollment", "Re-enroll the selected reset role and verify IF-01")


def _review_recovery(owner, state, closed_ns):
    case, prior = owner.case, owner.prior
    assets = dict(expiry_case_exports(owner.ledger.db, owner.run, case))
    receipt = case["measurements"]["time02_capture"]
    raw = assets["time02-epoch-1/acquisition.json"]
    snapshot = json.loads(
        assets["time02-epoch-1/snapshot.json"], object_pairs_hook=v2.unique_object
    )
    data = _open(raw, receipt["archive_sha256"])
    reader = open_verified_archive(
        raw,
        assets["time02-epoch-1/verified-companion.json"],
        custody=_custody(
            owner.ledger.db,
            receipt["calibration_id"],
            receipt["archive_sha256"],
            receipt["companion_sha256"],
        ),
    )
    ack = json.loads(assets["time02-epoch-1/install-acknowledgements.json"])
    reader._join_install_acks(ack, receipt["install_acknowledgements_sha256"])
    arm, emit = snapshot["recovery_arm_timing"], snapshot["recovery_emit_timing"]
    peer, target = _peer(prior["target"]), prior["target"]
    if not (
        prior["terminal"]["closed_monotonic_ns"]
        < prior["reenrollment"]["completed_monotonic_ns"]
        < arm["B"]["arm_reply_monotonic_ns"]
        < arm["A"]["arm_reply_monotonic_ns"]
        < arm["A"]["receipt_reply_monotonic_ns"]
        < arm["B"]["receipt_reply_monotonic_ns"]
        < emit["request_monotonic_ns"]
        <= emit["reply_monotonic_ns"]
        < closed_ns
        and snapshot["recovery_after_local_us"]
        == {peer: prior["peer_fence_uptime_us"], target: None}
        and arm[peer]["arm_reply_uptime_us"] > prior["peer_fence_uptime_us"]
        and emit["reply_uptime_us"] >= arm["A"]["receipt_reply_uptime_us"]
    ):
        raise ValueError(
            "TIME-02 fresh arms/emission did not follow original fence and re-enrollment"
        )
    binding = {role: value.model_dump() for role, value in data.bindings.items()}
    if (
        binding != prior["bindings"]
        or data.context.model_dump() != owner.setup["context"]
        or data.capture.calibration_id == prior["old_calibration_id"]
        or len(case["run_ids"]) != 9
    ):
        raise ValueError(
            "TIME-02 recovery did not retain the fresh protected owner and nine members"
        )
    retained = [
        row["document"] for row in owner.ledger.all_evidence(owner.run["id"], case_id=case["id"])
    ]
    unmapped = [
        row["time02_reset_unmapped_member"]
        for row in retained
        if "time02_reset_unmapped_member" in row
    ]
    if [row["ordinal"] for row in unmapped] != list(range(2, 10)):
        raise ValueError("TIME-02 recovery requires eight original unmapped members")
    previous = {"A": emit["reply_uptime_us"], "B": arm["B"]["receipt_reply_uptime_us"]}
    for wire_id, identifier in enumerate(case["run_ids"], 1):
        member = owner.members[wire_id]
        child = owner.radio.get(identifier)
        obs = _checked_member(
            owner.radio,
            child,
            owner.setup,
            wire_id,
            owner.request,
            member,
            data.capture,
            wire_count=9,
        )
        public_member = member | {"ordinal": wire_id + 1, "wire_message_id": wire_id}
        if identifier != member["child_run_id"]:
            raise ValueError("TIME-02 recovery member order differs from the procedure")
        if wire_id < 9:
            row = unmapped[wire_id - 1]
            if (
                _digest(row) != owner.unmapped.get(wire_id)
                or row["child_run_id"] != identifier
                or row["wire_message_id"] != wire_id
                or row["raw"] != obs.model_dump()
            ):
                raise ValueError("TIME-02 reset unmapped member differs from the original DATA")
            before = _check_unmapped(data, snapshot, row["before"], previous)
            after = _check_unmapped(data, snapshot, row["after"], before)
            tx, rx = obs.sender_role, _peer(obs.sender_role)
            if (
                not before[tx] <= obs.tx_command_us <= after[tx]
                or obs.application_accept_us is None
                or not before[rx] <= obs.rx_done_us <= obs.application_accept_us <= after[rx]
            ):
                raise ValueError("TIME-02 reset phases are outside the paired unmapped readbacks")
            previous = after
            public_member["projection"] = member["live_projection"]
        else:
            first = VerifiedInstall.model_validate(snapshot["verified_installs"][0])
            if first.pulse_index < clock.EXPECTED_PULSES - 1 or any(
                first.verified_uptime_us[role] < previous[role] for role in "AB"
            ):
                raise ValueError(
                    "TIME-02 fresh verified fit precedes the intended exclusion window"
                )
            public_member["projection"] = reader.project_frame(identifier, obs)
            if not public_member["projection"]["valid"] or any(
                public_member["projection"][phase] is None for phase in _PHASES
            ):
                raise ValueError(
                    "TIME-02 reset recovery failed to verify both fresh one-way phases"
                )
        state["members"].append(public_member)
    state["fresh_capture_ids"] = {
        role: getattr(data.capture, role.lower()).identity.capture_id for role in "AB"
    }
    state["fresh_calibration_id"] = data.capture.calibration_id


async def run_after_reset(
    provider, execution, run, case, radio, adapter, *, prior_run, prior_case, reenrollment
):
    """Explicitly start the fresh protected owner after validating the saved first stage."""
    if _target(case) != _target(prior_case) or case_sha256(case) != case_sha256(prior_case):
        raise ValueError("TIME-02 reset recovery differs from the selected original case")
    prior = validate_reenrollment(
        execution.ledger, radio, adapter, prior_run, prior_case, reenrollment
    )
    if prior["bindings"] != run["physical_bindings"]:
        raise ValueError("TIME-02 recovery enrollment differs from its new procedure bindings")
    owner = _ResetOwner(provider, execution, run, case, radio, adapter, prior)
    pin = {
        "procedure_id": prior_run["id"],
        "case_id": prior_case["id"],
        "state": prior_case["measurements"]["time02_reset"],
        "fresh_enrollment": prior["reenrollment"],
        "if01_case_id": prior["if01_case_id"],
        "if01_evidence_sha256": prior["if01_evidence_sha256"],
        "original_capture_ids": prior["old_capture_ids"],
        "original_calibration_id": prior["old_calibration_id"],
    }
    owner.retain({"time02_reset_recovery_origin": pin, "sha256": _digest(pin)})
    state = {
        "state": "recovering",
        "role": prior["target"],
        "origin_sha256": _digest(pin),
        "previous_run_id": prior_run["id"],
        "previous_case_id": prior_case["id"],
        "members": [
            prior["checkpoint"]["member"] | {"wire_message_id": 1, "projection": prior["control"]}
        ],
    }
    case.setdefault("measurements", {})["time02_reset"] = state
    numbered = radio.numbered_session(
        owner.wire_message_count,
        lab=False,
        security=owner.request.security,
        _lifecycle=owner.lifecycle(),
    )
    failure_reason = None
    try:
        for _ in range(9):
            await owner.member(numbered)
    except asyncio.CancelledError:
        state["state"] = "cancelled"
        raise
    except (OSError, ValueError) as exc:
        failure_reason = str(exc)
    finally:
        cleanup, cancelled_during_close = await owner.close(numbered)
        state["fresh_rf_cleanup"] = cleanup
        state["fresh_setup"] = owner.setup
        state["unmapped_member_sha256"] = owner.unmapped
        state["partial_members"] = [
            row | {"ordinal": wire_id + 1, "wire_message_id": wire_id}
            for wire_id, row in owner.members.items()
        ]
        state["unobserved_ordinals"] = [i for i in range(2, 11) if i - 1 not in owner.members]
        state["member_errors"] = {wire_id + 1: reason for wire_id, reason in owner.excluded.items()}
        if cancelled_during_close:
            state["state"] = "cancelled"
        execution.ledger.save(run)
        if cancelled_during_close:
            raise asyncio.CancelledError
    full_cleanup = (
        all(row["confirmed"] for row in cleanup.values())
        and (numbered._lifecycle.fence_result or {}).get("confirmed") is True
    )
    if not full_cleanup or failure_reason:
        _settle(
            case,
            "inconclusive",
            failure_reason or "Fresh clock/RF cleanup is incomplete",
            cleanup=full_cleanup,
        )
        return
    try:
        _review_recovery(owner, state, monotonic_ns())
    except (AttributeError, IndexError, KeyError, OSError, TypeError, ValueError) as exc:
        _settle(
            case, "inconclusive", f"Fresh clock recovery could not be verified: {exc}", cleanup=True
        )
    else:
        state.pop("partial_members")
        _settle(case, "verified", None, cleanup=True)
