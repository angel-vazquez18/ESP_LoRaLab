"""Bounded TIME-02 acquisition on two prepared, already-owned physical connections."""

import asyncio
import hashlib
import json
from copy import deepcopy
from fractions import Fraction
from time import monotonic, monotonic_ns
from typing import Annotated, Literal

from pydantic import Field, field_validator

from . import clock_analysis as clock
from .control_v2 import UUID
from .experiments_v2 import SHA256
from .live_clock import ClockContext, LiveClockCollector, VoiceObservation
from .models import StrictModel
from .physical_adapter import PhysicalAdapter
from .rf_events_v2 import SummaryData
from .time02_acquisition import _canonical, seal_acquisition
from .time02_verified_archive import (
    ACTIVATION_ACK_FORMAT,
    INSTALL_ACK_FORMAT,
    ActivationReceiptVersion,
    InstallActivation,
    VerifiedInstall,
    cadence_deadline,
    mapping_valid_until,
    observer_link,
    project_verified,
    seal_verified_companion,
    validate_install_activation,
    validate_observer_id,
    verify_active_cadence,
)
from .v2 import Command, Counter, Health, Identifier, Reply, unique_object

COMMANDS = (
    "clock.arm",
    "clock.receipt",
    "clock.emit",
    "clock.page",
    "clock.install",
    "clock.lookup",
    "clock.stop",
)
PAGE_LIMIT = 8
CAPTURE_METHODS = frozenset(("hardware_latch", "isr_timestamp"))
_U32 = Annotated[int, Field(ge=0, le=2**32 - 1)]
_SAFE = 2**53 - 1
_RETIREMENT_LIMIT = 32 * 1024
_RETIREMENT_EXCHANGES = tuple(
    (role, name) for name in ("run.summary", "run.stop", "status.get") for role in ("A", "B")
)


class PreparedClockNode(StrictModel):
    """Supervisor-provided preparation. The claimed client UUID stays out of saved evidence."""

    connection_id: UUID
    owner_id: UUID = Field(repr=False, exclude=True)
    config_revision: Annotated[int, Field(ge=1, le=2**32 - 1)]
    deadline_local_us: Counter
    capture_method: Identifier


class _WireEdge(StrictModel):
    pulse_index: _U32
    capture_us: Annotated[int, Field(ge=-_SAFE, le=_SAFE)]


class _Report(StrictModel):
    state: Literal[
        "unarmed",
        "armed",
        "mapped",
        "expired",
        "input_invalid",
        "mapping_invalid",
        "owner_lost",
        "stopped",
        "platform_error",
    ]
    cleanup_pending: bool
    input_bound: bool
    source_bound: bool
    capture_state: Literal[
        "idle",
        "active",
        "burst_ready",
        "stopped",
        "short_burst",
        "extra_edge",
        "bad_timestamp",
        "bad_interval",
        "overflow",
        "index_exhausted",
    ]
    recorded: _U32
    unread: _U32
    rejected_edge: _WireEdge | None


class _Page(StrictModel):
    first_retained: _U32
    first_index: _U32
    next_index: _U32
    capture_method: Identifier
    edges: list[_WireEdge] = Field(max_length=PAGE_LIMIT)


class _Supplement(StrictModel):
    profile: Literal["time02_owned_clock_v1"]
    schema_sha256: SHA256
    commands: list[str] = Field(min_length=len(COMMANDS), max_length=len(COMMANDS))
    max_page_edges: Annotated[int, Field(ge=PAGE_LIMIT, le=PAGE_LIMIT)]
    activation_receipt_version: ActivationReceiptVersion | None = None

    @field_validator("activation_receipt_version")
    @classmethod
    def _present_version(cls, value):
        if value is None:
            raise ValueError("activation_receipt_version must be omitted or equal to 1")
        return value


class ClockAcquisitionError(ValueError):
    """A stable acquisition failure reason suitable for a retained partial capture."""


def _exact(left, right):
    # JSON equality here must distinguish false/0, 1.0/1 and decimal strings/integers.
    return json.dumps(left, sort_keys=True, allow_nan=False) == json.dumps(
        right, sort_keys=True, allow_nan=False
    )


def _coefficient(value):
    whole, fraction = divmod(value.numerator, value.denominator)
    if not -(2**63) <= whole < 2**63 or value.denominator >= 2**64:
        raise ClockAcquisitionError("unrepresentable_clock_coefficient")

    def token(n):
        return n if abs(n) <= _SAFE else str(n)

    return {
        "whole": token(whole),
        "fraction": token(fraction),
        "denominator": token(value.denominator),
    }


class Time02LiveCapture:
    """Single-use capture following RF session setup, preparation and instrument review.

    Optional async work receives the capture after both mappings read back. It can use
    project_frame/project_voice while polling continues. The snapshot and archive survive
    errors or cancellation. A new instance with previous= enforces the restart rules.
    """

    def __init__(
        self,
        adapter: PhysicalAdapter,
        context,
        calibration,
        prepared,
        instrument: bytes,
        *,
        expected_schema_sha256: str | None,
        previous=None,
        bootstrap=None,
        representative_load=None,
    ):
        self.adapter = adapter
        self.bootstrap = bootstrap
        self.representative_load = representative_load
        self.context = ClockContext.model_validate(context).model_copy(deep=True)
        self.capture = clock.ClockEvidence.model_validate(calibration).model_copy(deep=True)
        if set(prepared) != {"A", "B"}:
            raise ClockAcquisitionError("both_prepared_nodes_required")
        self.prepared = {
            r: PreparedClockNode.model_validate(p).model_copy(deep=True)
            for r, p in prepared.items()
        }
        self.bindings = {}
        for role, saved in self.prepared.items():
            identity = self._identity(role)
            self.bindings[role] = {
                "role": role,
                "device_id": identity.device_id,
                "boot_id": identity.boot_id,
                "connection_id": saved.connection_id,
            }
        if previous is not None:
            if not previous._finished:
                raise ClockAcquisitionError("prior_capture_still_active")
            for role in previous._retired:
                old, new = previous._identity(role), self._identity(role)
                if (old.device_id, old.boot_id) == (new.device_id, new.boot_id):
                    raise ClockAcquisitionError("cannot_reuse_retired_boot")
            if previous._pending_work is not None and not previous._pending_work.done():
                raise ClockAcquisitionError("prior_work_still_pending")
            for role in ("A", "B"):
                status = previous.cleanup.get(role)
                old, new = previous._identity(role), self._identity(role)
                if (
                    status
                    and (not status["confirmed"] or not status.get("evidence_complete"))
                    and (old.device_id, old.boot_id) == (new.device_id, new.boot_id)
                ):
                    raise ClockAcquisitionError("prior_clock_cleanup_unconfirmed")
            # recapture() retires its receiver; the previously sealed source must stay immutable.
            self._collector = deepcopy(previous._collector).recapture(self.context, self.capture)
        else:
            self._collector = LiveClockCollector(self.context, self.capture)
        self.instrument = instrument
        self.schema = expected_schema_sha256
        self.next_index = {"A": 0, "B": 0}
        self._latest_install = -1
        self._attempted = set()
        self._lock = asyncio.Lock()
        self._started = self._active = self._finished = False
        self._protected_settings = None
        self._post_radio_scope = None
        self._radio_retirement = None
        self._retired = {}
        self._reset_custody = False
        self._connection_faults = {}
        self.failure = None
        self._install_history = []
        self._install_acks = []
        self._activation_modes = {}
        self._observer_links = {}
        self._closed_active_observations = None
        self._active_boundary_error = None
        self._installed_rf_fit = False
        self._rf_member_fit = None
        self._hold_installs = False
        self._recovery_after = None
        self._arm_timing = {}
        self._emit_timing = None
        self._expiry_fence_monotonic_ns = None
        self._invalidity_readback = None
        self._intervention_active_observations = None
        self._stop_reply_uptime = {}
        self._stop_reply_monotonic = {}
        self._terminal_page_monotonic = {r: [] for r in "AB"}
        self._terminal_page_uptime = {"A": [], "B": []}
        self._successful = False
        self._verified_installs = {}
        self._pending_work = None
        self._last_uptime = {}
        self._mapped_readbacks = {}
        self._receipts = {}
        self._last_report = {}
        self._terminal_pages = {"A": [], "B": []}
        self._last_maps = {}
        self._command_errors = []
        self._counts = {r: dict.fromkeys(COMMANDS, 0) for r in ("A", "B")}
        self.cleanup = {}

    def _identity(self, role):
        return getattr(self.capture, role.lower()).identity

    def enable_numbered_rf_pacing(self):
        if self._started:
            raise ClockAcquisitionError("numbered_rf_pacing_requires_fresh_capture")
        self._installed_rf_fit = True

    def freeze_numbered_mapping(self):
        if (
            not self._active
            or self._rf_member_fit != self._latest_install
            or self._latest_install < 0
        ):
            raise ClockAcquisitionError("original_rf_mapping_not_held")
        self._hold_installs = True

    async def pulse_intervention_boundary(self):
        """Establish a causal barrier on the frozen mapping before the trusted fixture acts."""
        async with self._lock:
            if not self._active or not self._hold_installs or not self._last_maps:
                raise ClockAcquisitionError("pulse_intervention_requires_original_mapping")
            boundary = await self._lookup_pair(self._last_maps)
            self._intervention_active_observations = deepcopy(self._active_observations())
            return boundary

    def defer_recovery_mapping(self, previous, *, previous_terminal=("expired", "expired")):
        """Preserve the radio owner and keep the newly armed capture unmapped."""
        if (
            self._started
            or not previous._finished
            or self.adapter is not previous.adapter
            or self.context != previous.context
            or self.bindings != previous.bindings
            or self.schema != previous.schema
            or self.capture.calibration_id == previous.capture.calibration_id
            or {self._identity(r).capture_id for r in "AB"}
            & {previous._identity(r).capture_id for r in "AB"}
            or set(previous.cleanup) != {"A", "B"}
        ):
            raise ClockAcquisitionError("recovery_clock_epoch_or_owner_mismatch")
        after = {}
        for role, terminal in zip("AB", previous_terminal, strict=True):
            old = previous.prepared[role]
            new = self.prepared[role]
            fence = previous.cleanup[role]
            if (
                (new.owner_id, new.config_revision, new.capture_method)
                != (old.owner_id, old.config_revision, old.capture_method)
                or fence.get("confirmed") is not True
                or fence.get("evidence_complete") is not True
                or fence["report"]["state"] != terminal
            ):
                raise ClockAcquisitionError("recovery_clock_fence_or_owner_mismatch")
            after[role] = previous._last_uptime[role]
        self._recovery_after = after
        self._hold_installs = True

    def enable_reset_custody(self):
        if self._started:
            raise ClockAcquisitionError("reset_custody_requires_fresh_capture")
        self._reset_custody = True

    def defer_reset_mapping(self, *, peer_role, peer_fence_uptime_us):
        if self._started or self._recovery_after is not None or peer_role not in ("A", "B"):
            raise ClockAcquisitionError("reset_recovery_requires_fresh_capture")
        # Only the surviving peer has a comparable old local clock.
        self._recovery_after = dict.fromkeys("AB", None)
        self._recovery_after[peer_role] = peer_fence_uptime_us
        self._hold_installs = True

    async def checkpoint_reset_control(self):
        """Preserve original mapped readback and fits while both old owners still respond."""
        async with self._lock:
            if (
                not self._active
                or self._rf_member_fit != self._latest_install
                or self._collector.state != "ready"
            ):
                raise ClockAcquisitionError("reset_control_not_in_original_mapped_owner")
            await self._lookup_pair(self._last_maps)
            active = self._active_observations()
            # A fresh lookup can count edges still queued on the device. The
            # checkpoint must contain every counted edge before it is replayed.
            for role, readback in active.items():
                recorded = readback["clock_reply_recorded"]
                for _ in range(8):
                    if self.next_index[role] >= recorded:
                        break
                    if not await self._page(role):
                        break
                if self.next_index[role] < recorded:
                    raise ClockAcquisitionError("original_reset_readback_pages_incomplete")
            raw = self.archive()
            snapshot = self.snapshot()
            snapshot["last_active_observations"] = active
            snapshot["last_active_uptime_us"] = self._uptimes(active)
            return raw, snapshot, self.install_acknowledgements(raw)

    async def unmapped_readbacks(self):
        """Read both active controllers and retain their exact scoped replies."""
        while True:
            async with self._lock:
                if (
                    not self._active
                    or self._recovery_after is None
                    or not self._hold_installs
                    or self._latest_install >= 0
                ):
                    raise ClockAcquisitionError("unmapped_recovery_window_unavailable")
                rows = {}
                for role in "AB":
                    # The firmware exposes unmapped active input via clock.page. Its
                    # lookup only succeeds after an install has made the state mapped.
                    page, report = await self._read_page(role)
                    self._retain_page(role, page, report)
                    if report.state != "armed":
                        raise ClockAcquisitionError("unexpected_mapping_during_expiry_window")
                    rows[role] = {
                        "reply_uptime_us": self._last_uptime[role],
                        "reply": {
                            "epoch": self._epoch(role),
                            "page": page.model_dump(),
                            "report": report.model_dump(),
                        },
                    }
                    if report.recorded and self.next_index[role] == report.recorded:
                        tail = self._collector._captures[role].edges[-1].local_us
                        limit = cadence_deadline(tail, self.capture.pulse_interval_tolerance_us)
                        if self._last_uptime[role] > limit:
                            raise ClockAcquisitionError("missed_pulse_in_unmapped_expiry_window")
                if all(
                    0 < row["reply"]["report"]["recorded"] == self.next_index[role]
                    for role, row in rows.items()
                ):
                    return rows
            await asyncio.sleep(0.05)

    def release_recovery_mapping(self):
        if not self._active or self._recovery_after is None or not self._hold_installs:
            raise ClockAcquisitionError("recovery_install_release_unavailable")
        self._hold_installs = False

    async def begin_rf_member(self, reserve_us):
        """Hold one confirmed pair of mappings while the radio runs one ordinary member."""
        if type(reserve_us) is not int or not 0 < reserve_us < clock.MAX_AGE_US:
            raise ValueError("RF member needs a bounded clock dwell")
        while self._active:
            async with self._lock:
                if not self._active:
                    break
                if (
                    not self._installed_rf_fit
                    or self._protected_settings is None
                    or self._rf_member_fit is not None
                ):
                    raise ClockAcquisitionError("numbered_rf_dwell_unavailable")
                if self._latest_install >= 0:
                    readbacks = await self._lookup_pair(self._last_maps)
                    if not self._active:
                        break
                    if all(
                        readbacks[role] + reserve_us < self._last_maps[role]["valid_until_us"]
                        for role in ("A", "B")
                    ):
                        self._rf_member_fit = self._latest_install
                        return
            # The capture task continues paging edges and installing newer verified fits.
            await asyncio.sleep(0.05)
        raise ClockAcquisitionError("no_active_verified_mapping")

    def end_rf_member(self):
        self._rf_member_fit = None

    def _current(self, role, *, stopping=False, confirming_retirement=False):
        binding = self.bindings[role]
        try:
            node = self.adapter.current(binding)
        except ValueError:
            seen = self.adapter.nodes[role]
            fault = seen.connection_failure if self._reset_custody else None
            if fault and fault["connection_id"] == binding["connection_id"]:
                self._connection_faults.setdefault(role, deepcopy(fault))
                if fault["kind"] == "identity_change":
                    self._retired[role] = {
                        "device_id": fault["observed_device_id"],
                        "boot_id": fault["observed_boot_id"],
                    }
            if seen.connected and seen.identity is not None:
                observed = {"device_id": seen.identity.device_id, "boot_id": seen.identity.boot_id}
                if any(observed[k] != binding[k] for k in observed):
                    self._retired[role] = observed
                    raise ClockAcquisitionError("device_boot_or_capture_changed") from None
            raise ClockAcquisitionError("capture_connection_changed") from None
        saved = self.prepared[role]
        if (
            node.role != role
            or node.client_id != saved.owner_id
            or node.rf_run_id != self.context.run_id
            or node.health is None
            or node.health.node_role != role
            or node.health.run_id not in (None, self.context.run_id)
            or node.health.config_revision != saved.config_revision
        ):
            raise ClockAcquisitionError("owner_role_run_or_configuration_changed")
        if stopping:
            return
        if self._protected_settings is not None:
            retired = self._radio_retirement
            expect_keys = retired is None and not confirming_retirement
            if (
                node.health.security_ready != expect_keys
                or not _exact([node.health.radio, node.health.link], self._protected_settings[role])
                or (
                    retired is not None
                    and (
                        node.health.run_id is not None
                        or node.health.uptime_us < retired["roles"][role]["health_uptime_us"]
                    )
                )
            ):
                raise ClockAcquisitionError("reviewed_protected_workload_changed")
        if (
            node.wire_profile != "node_control"
            or node.connection_state != "connected"
            or node.health.state == "faulted"
            or node.last_health is None
            or not 0 <= monotonic() - node.last_health <= 3
        ):
            raise ClockAcquisitionError("missing_fresh_node_health")
        versions = []
        for caps in (node.identity.capabilities, node.health.capability_availability):
            if not self.schema or not caps.clock_sync:
                raise ClockAcquisitionError("clock_supplement_unavailable")
            try:
                supp = (
                    self.bootstrap.supplement(node, role) if self.bootstrap is not None
                    else _Supplement.model_validate(caps.resource_limits.get("time02_clock"))
                )
            except ValueError:
                raise ClockAcquisitionError("clock_supplement_mismatch") from None
            if (
                supp.schema_sha256 != self.schema
                or set(supp.commands) != set(COMMANDS)
                or saved.capture_method not in CAPTURE_METHODS
                or caps.timestamp_resolution_us != getattr(self.capture, role.lower()).quantum_us
            ):
                raise ClockAcquisitionError("clock_supplement_mismatch")
            versions.append(supp.activation_receipt_version)
        if (
            versions[0] != versions[1]
            or self._activation_modes.setdefault(role, versions[0]) != versions[0]
        ):
            raise ClockAcquisitionError("clock_activation_capability_mismatch")
        return node

    def _epoch(self, role):
        return {
            "run_id": self.context.run_id,
            "session_id": self.context.session_id,
            "calibration_id": self.capture.calibration_id,
            "role": role,
            "configuration_sha256": self.context.configuration_sha256,
            "config_revision": self.prepared[role].config_revision,
            "deadline_local_us": self.prepared[role].deadline_local_us,
            "a": self.capture.a.identity.model_dump(),
            "b": self.capture.b.identity.model_dump(),
        }

    async def _request(self, role, name, args=None, *, terminal=False, record_exchange=None):
        stopping = name == "clock.stop" or (terminal and name == "clock.page")
        self._current(role, stopping=stopping)
        tick = None
        install_exchange = {}
        request_args = {"calibration_id": self.capture.calibration_id, **(args or {})}
        is_install = name == "clock.install"
        before_us = self._last_uptime.get(role)
        version = self._activation_modes.get(role) if is_install else None
        if version is not None:
            request_args["activation_receipt_version"] = version

        def observed(item):
            nonlocal tick
            record = item["record"]
            if record_exchange is not None:
                direction = item["direction"]
                if direction in record_exchange or direction not in (
                    "host_to_node", "node_to_host"
                ):
                    raise ClockAcquisitionError("clock_receipt_exchange_not_unique")
                record_exchange[direction] = deepcopy(record)
                if direction == "node_to_host":
                    record_exchange["observed_monotonic_ns"] = monotonic_ns()
            if is_install:
                direction = item["direction"]
                if direction in install_exchange or direction not in (
                    "host_to_node",
                    "node_to_host",
                ):
                    raise ClockAcquisitionError("install_exchange_not_unique")
                install_exchange[direction] = deepcopy(record)
            if item["direction"] == "node_to_host" and record.get("kind") == "reply":
                if (record.get("device_id"), record.get("boot_id")) != (
                    self._identity(role).device_id,
                    self._identity(role).boot_id,
                ):
                    raise ClockAcquisitionError("device_or_boot_changed")
                tick = record["uptime_us"]
                if record.get("ok") is False and isinstance(record.get("error"), dict):
                    self._command_errors.append(
                        {
                            "role": role,
                            "command": name,
                            "uptime_us": tick,
                            "error_code": record["error"].get("code"),
                        }
                    )

        self._counts[role][name] += 1
        try:
            result = await self.adapter.request(
                self.bindings[role],
                name,
                request_args,
                run_id=self.context.run_id,
                on_record=observed,
                retries=0,
                timeout=0.75,
            )
        except (ValueError, OSError, TimeoutError):
            self._current(role, stopping=stopping)
            raise
        self._current(role, stopping=stopping)
        if type(tick) is not int or not self._last_uptime.get(role, 0) <= tick <= _SAFE:
            raise ClockAcquisitionError("missing_or_regressing_node_uptime")
        self._last_uptime[role] = tick
        if not isinstance(result, dict):
            raise ClockAcquisitionError("malformed_clock_reply")
        extras = {
            "clock.receipt": {"epoch", "count", "interval_us"},
            "clock.page": {"epoch", "page"},
            "clock.lookup": {"epoch", "mapping"},
        }.get(name, {"calibration_id"})
        if version is not None:
            extras.add("activation")
        if set(result) != extras | {"report"}:
            raise ClockAcquisitionError("malformed_clock_reply")
        if "epoch" in extras:
            if not _exact(result["epoch"], self._epoch(role)):
                raise ClockAcquisitionError("wrong_clock_epoch")
        elif result["calibration_id"] != self.capture.calibration_id:
            raise ClockAcquisitionError("wrong_calibration_id")
        report = _Report.model_validate(result["report"])
        self._last_report[role] = report.model_dump()
        if report.unread > report.recorded:
            raise ClockAcquisitionError("inconsistent_capture_report")
        if is_install:
            self._record_install_ack(
                role, request_args, result, report, install_exchange, before_us=before_us
            )
        return result, report

    def _record_install_ack(self, role, request_args, result, report, exchange, *, before_us):
        try:
            command = Command.model_validate(exchange["host_to_node"])
            reply = Reply.model_validate(exchange["node_to_host"])
        except (ValueError, KeyError):
            raise ClockAcquisitionError("missing_correlated_install_exchange") from None
        b = self.bindings[role]
        if (
            not _exact(command.model_dump(), exchange["host_to_node"])
            or not _exact(reply.model_dump(), exchange["node_to_host"])
            or command.client_id != self.prepared[role].owner_id
            or command.name != "clock.install"
            or command.target_boot_id != b["boot_id"]
            or command.run_id != self.context.run_id
            or not _exact(command.args, request_args)
            or (reply.command_id, reply.command_seq) != (command.command_id, command.command_seq)
            or (reply.device_id, reply.boot_id) != (b["device_id"], b["boot_id"])
            or not reply.ok
            or not _exact(reply.result, result)
        ):
            raise ClockAcquisitionError("unowned_or_uncorrelated_install_exchange")
        self._active_report(report, role == "A")
        if report.state != "mapped":
            raise ClockAcquisitionError("mapping_install_unconfirmed")
        mapping = {
            key: val
            for key, val in request_args.items()
            if key not in {"calibration_id", "activation_receipt_version"}
        }
        activation_fields = {}
        if "activation_receipt_version" in request_args:
            try:
                activation = InstallActivation.model_validate(result["activation"])
                validate_install_activation(
                    activation,
                    mapping,
                    self._last_maps.get(role),
                    before_us=before_us,
                    reply_us=reply.uptime_us,
                )
            except ValueError:
                raise ClockAcquisitionError("invalid_install_activation") from None
            activation_fields = {
                "activation": activation.model_dump(),
                "pre_install_uptime_us": before_us,
                "normalized_reply": deepcopy(exchange["node_to_host"]),
            }
        identity = self._current(role).identity
        if len(self._install_acks) >= 2 * (clock.MAX_CAPTURE_EDGES - clock.EXPECTED_PULSES + 1):
            raise ClockAcquisitionError("install_acknowledgement_limit_reached")
        self._install_acks.append(
            {
                "role": role,
                "command_id": command.command_id,
                "command_seq": command.command_seq,
                "reply_uptime_us": reply.uptime_us,
                "mapping": deepcopy(mapping),
                "report": report.model_dump(),
                **activation_fields,
                "normalized_reply_sha256": hashlib.sha256(
                    _canonical(reply.model_dump())
                ).hexdigest(),
                "reported_firmware": identity.model_dump(
                    include={
                        "firmware_build_id",
                        "firmware_commit",
                        "firmware_version",
                        "board_model",
                        "board_revision",
                        "board_manifest_hash",
                        "schema_sha256",
                    }
                ),
            }
        )

    @staticmethod
    def _active_report(report, source):
        if report.state == "expired":
            raise ClockAcquisitionError("calibration_expired")
        if report.state not in ("armed", "mapped") or report.capture_state != "active":
            raise ClockAcquisitionError("clock_capture_" + report.capture_state)
        if (
            report.cleanup_pending
            or not report.input_bound
            or report.source_bound != source
            or report.rejected_edge
        ):
            raise ClockAcquisitionError("inconsistent_active_clock_report")

    def bind_protected_workload(self, *, post_radio_scope=None):
        """Freeze the applied settings and enable only a reviewed post-radio transition."""
        if self._started:
            raise ClockAcquisitionError("capture_already_started")
        self._protected_settings = {}
        self._post_radio_scope = post_radio_scope
        for role, binding in self.bindings.items():
            health = self.adapter.current(binding).health
            self._protected_settings[role] = deepcopy([health.radio, health.link])

    @property
    def radio_retirement(self):
        return deepcopy(self._radio_retirement)

    def _retirement_replies(self, wire, started_ns):
        """Read the original owned request/reply pairs within this local transition."""
        if (
            type(wire) is not bytes
            or not 0 < len(wire) <= _RETIREMENT_LIMIT
            or not wire.endswith(b"\n")
        ):
            raise ValueError("invalid retirement wire size or framing")
        lines = wire.splitlines()
        if len(lines) != 2 * len(_RETIREMENT_EXCHANGES):
            raise ValueError("incomplete radio retirement exchange")
        finished_ns = monotonic_ns()
        last_ns = started_ns
        last_uptime = dict(self._last_uptime)
        last_seq, command_ids, exchanges = {}, set(), {}
        for (role, name), outgoing, incoming in zip(
            _RETIREMENT_EXCHANGES, lines[::2], lines[1::2], strict=True
        ):
            records = []
            for line, direction in ((outgoing, "host_to_node"), (incoming, "node_to_host")):
                row = json.loads(line, object_pairs_hook=unique_object)
                if (
                    set(row) != {"recorded_at", "host_monotonic_ns", "direction", "role", "record"}
                    or type(row["host_monotonic_ns"]) is not int
                    or not last_ns <= row["host_monotonic_ns"] <= finished_ns
                    or not isinstance(row["recorded_at"], str)
                    or not row["recorded_at"]
                    or row["direction"] != direction
                    or row["role"] != role
                ):
                    raise ValueError("radio retirement trace order or scope changed")
                last_ns = row["host_monotonic_ns"]
                records.append(row["record"])
            command = Command.model_validate(records[0])
            reply = Reply.model_validate(records[1])
            binding = self.bindings[role]
            if (
                not _exact(command.model_dump(), records[0])
                or not _exact(reply.model_dump(), records[1])
                or command.client_id != self.prepared[role].owner_id
                or command.name != name
                or command.target_boot_id != binding["boot_id"]
                or command.run_id != (self.context.run_id if name != "status.get" else None)
                or command.args != ({"reason": "operator"} if name == "run.stop" else {})
                or command.command_seq <= last_seq.get(role, 0)
                or command.command_id in command_ids
                or (reply.command_id, reply.command_seq)
                != (command.command_id, command.command_seq)
                or (reply.device_id, reply.boot_id) != (binding["device_id"], binding["boot_id"])
                or reply.uptime_us < last_uptime[role]
                or not reply.ok
            ):
                raise ValueError("radio retirement unowned or uncorrelated")
            last_uptime[role] = reply.uptime_us
            last_seq[role] = command.command_seq
            command_ids.add(command.command_id)
            exchanges[role, name] = reply
        return exchanges

    def _retirement_role(self, role, exchanges):
        sender, message_bytes = self._post_radio_scope
        terminal, stop, status = (
            exchanges[role, name] for name in ("run.summary", "run.stop", "status.get")
        )
        summary = SummaryData.model_validate(terminal.result)
        health = Health.model_validate(status.result)
        node = self._current(role, confirming_retirement=True)
        if (
            summary.session_id != self.context.session_id
            or summary.config_revision != self.prepared[role].config_revision
            or summary.role != ("sender" if role == sender else "receiver")
            or summary.stop_reason != "completed"
            or summary.echo is not None
            or summary.message_id is not None
            or summary.cleanup_errors
            or summary.validity_reasons
            or summary.telemetry_drops
            or (summary.intended_messages, summary.started_messages, summary.finished_messages)
            != (1, 1, 1)
            or summary.failed_messages
            or (
                summary.useful_source_bytes != message_bytes
                if role == sender
                else (summary.delivered_messages, summary.useful_delivered_bytes)
                != (1, message_bytes)
            )
            or stop.result != {"state": "idle"}
            or health.node_role != role
            or health.state != "idle"
            or health.run_id is not None
            or health.operation_id is not None
            or health.security_ready
            or health.config_revision != self.prepared[role].config_revision
            or not _exact([health.radio, health.link], self._protected_settings[role])
            or not stop.uptime_us <= health.uptime_us <= status.uptime_us
            or node.health.uptime_us < health.uptime_us
            or node.health.state != "idle"
            or node.health.run_id is not None
            or node.health.operation_id is not None
        ):
            raise ValueError("radio retirement lacks finite terminal or unkeyed idle proof")
        return {
            "terminal_command_id": terminal.command_id,
            "terminal_reply_uptime_us": terminal.uptime_us,
            "stop_command_id": stop.command_id,
            "stop_reply_uptime_us": stop.uptime_us,
            "status_command_id": status.command_id,
            "status_reply_uptime_us": status.uptime_us,
            "health_uptime_us": health.uptime_us,
        }

    async def retire_protected_radio(self, stop_radio):
        """Confirm an owned RF terminal and keep the original clock epoch after key retirement."""
        async with self._lock:
            if (
                self._post_radio_scope is None
                or self._radio_retirement is not None
                or not self._active
                or self._latest_install < 0
            ):
                raise ClockAcquisitionError("radio_retirement_outside_reviewed_clock_scope")
            for role in ("A", "B"):
                self._current(role)
            started_ns = monotonic_ns()
            raw = await stop_radio()
            try:
                replies = self._retirement_replies(raw, started_ns)
                roles = {role: self._retirement_role(role, replies) for role in ("A", "B")}
            except (KeyError, TypeError, ValueError, RecursionError):
                raise ClockAcquisitionError("unverified_protected_radio_retirement") from None
            self._radio_retirement = {
                "format": "time02_protected_radio_retirement_v1",
                "wire_sha256": hashlib.sha256(raw).hexdigest(),
                "wire_length_bytes": len(raw),
                "calibration_id": self.capture.calibration_id,
                "run_id": self.context.run_id,
                "session_id": self.context.session_id,
                "pulse_index": self._latest_install,
                "roles": roles,
            }
            try:
                lookup = await self._lookup_pair(self._last_maps)
                for role, tick in lookup.items():
                    if not roles[role]["status_reply_uptime_us"] <= tick <= self._last_maps[role][
                        "valid_until_us"
                    ]:
                        raise ClockAcquisitionError("post_radio_clock_bracket_mismatch")
                    roles[role]["clock_lookup_uptime_us"] = tick
            except (Exception, asyncio.CancelledError):
                self._radio_retirement = None
                raise
            return self.radio_retirement

    def check_preparation(self):
        """Recheck the prepared epoch and both local owners without issuing a command."""
        if self._started:
            raise ClockAcquisitionError("capture_already_started")
        self._check_inputs()

    def _check_inputs(self):
        if self.capture.capture_bounds is None:
            raise ClockAcquisitionError("missing_instrument_bounds")
        try:
            self.archive()  # Verify original instrument bytes/hash and bindings before arming.
        except ValueError as exc:
            raise ClockAcquisitionError("invalid_instrument_or_capture_binding") from exc
        for role in ("A", "B"):
            self._current(role)
            if (
                self.adapter.current(self.bindings[role]).health.uptime_us
                >= self.prepared[role].deadline_local_us
            ):
                raise ClockAcquisitionError("prepared_clock_deadline_expired")

    async def _start(self):
        self._check_inputs()
        if self.bootstrap is not None:
            await self.bootstrap.prepare(self)
        if self.representative_load is not None:
            await self.representative_load.start(self)
        burst = {"count": 0, "interval_us": clock.INTERVAL_US}
        for role in ("B", "A"):
            self._attempted.add(role)  # A lost arm reply can still leave an input running.
            _, report = await self._request(role, "clock.arm", burst)
            self._active_report(report, False)
            if report.state != "armed" or report.recorded:
                raise ClockAcquisitionError("arm_did_not_start_empty")
            if self._recovery_after is not None:
                tick = self._last_uptime[role]
                prior_tick = self._recovery_after[role]
                if prior_tick is not None and tick <= prior_tick:
                    raise ClockAcquisitionError("fresh_arm_did_not_follow_expired_fence")
                self._arm_timing[role] = {
                    "arm_reply_uptime_us": tick,
                    "arm_reply_monotonic_ns": monotonic_ns(),
                }
        peer_exchange = {} if self.bootstrap is not None else None
        for role in ("A", "B"):
            result, report = await self._request(
                role, "clock.receipt", record_exchange=peer_exchange if role == "B" else None
            )
            self._active_report(report, False)
            if (
                report.recorded
                or report.state != "armed"
                or not _exact({k: result[k] for k in burst}, burst)
            ):
                raise ClockAcquisitionError("receiver_not_freshly_armed")
            self._receipts[role] = deepcopy(result)
            if self._recovery_after is not None:
                self._arm_timing[role].update(
                    receipt_reply_uptime_us=self._last_uptime[role],
                    receipt_reply_monotonic_ns=monotonic_ns(),
                )
        if peer_exchange is not None:
            await self.bootstrap.authorize_peer(
                self, self._receipts["B"], peer_exchange,
                peer_exchange.pop("observed_monotonic_ns"),
            )
        requested = monotonic_ns()
        _, report = await self._request("A", "clock.emit", burst)
        self._active_report(report, True)
        if self._recovery_after is not None:
            self._emit_timing = {
                "request_monotonic_ns": requested,
                "reply_monotonic_ns": monotonic_ns(),
                "reply_uptime_us": self._last_uptime["A"],
            }

    async def _read_page(self, role, *, terminal=False):
        first = self.next_index[role]
        result, report = await self._request(
            role, "clock.page", {"first_index": first, "limit": PAGE_LIMIT}, terminal=terminal
        )
        page = _Page.model_validate(result["page"])
        if (
            page.first_index != first
            or page.first_retained > first
            or page.next_index != first + len(page.edges)
            or page.next_index > report.recorded
            or page.capture_method != self.prepared[role].capture_method
        ):
            raise ClockAcquisitionError("discontinuous_or_foreign_clock_page")
        for i, edge in enumerate(page.edges, first):
            if edge.pulse_index != i or not 0 <= edge.capture_us <= self._last_uptime[role]:
                raise ClockAcquisitionError("invalid_capture_endpoint")
        return page, report

    async def _page(self, role):
        page, report = await self._read_page(role)
        if (
            self._hold_installs
            and self._recovery_after is None
            and report.state == "input_invalid"
            and self._invalidity_readback is None
        ):
            self._invalidity_readback = {
                "epoch": self._epoch(role),
                "reply_uptime_us": self._last_uptime[role],
                "reply_monotonic_ns": monotonic_ns(),
                "report": report.model_dump(),
                "page": page.model_dump(),
            }
        self._retain_page(role, page, report)
        return len(page.edges)

    def _retain_page(self, role, page, report):
        # Preserve a valid prefix even if the firmware subsequently rejected an edge.
        for edge in page.edges:
            state = self._collector.add_edge(
                self.context,
                role,
                self._identity(role),
                {"index": edge.pulse_index, "local_us": edge.capture_us},
            )
            if state in ("invalid", "expired"):
                raise ClockAcquisitionError(self._collector.snapshot()["invalidation"]["reason"])
            self.next_index[role] += 1
        self._active_report(report, role == "A")
        if report.state == "mapped":
            self._remember_mapped_readback(role, report)

    def _mapping(self, role, fitted, update):
        scale, offset = Fraction(*fitted["scale"]), Fraction(*fitted["offset_us"])
        if scale <= 0:
            raise ClockAcquisitionError("nonpositive_clock_scale")
        valid_until = mapping_valid_until(
            role,
            fitted,
            update,
            self.prepared[role].deadline_local_us,
            self.capture.capture_bounds.drift_ppm,
            scale,
            offset,
        )
        if valid_until < max(update, self._last_uptime[role]):
            raise ClockAcquisitionError("calibration_expired")
        last_reference = clock.reference_time(role, valid_until, scale, offset)
        quality = clock.mapping_quality(
            self.capture, fitted, max(last_reference, fitted["reference_update_us"])
        )
        if quality["reason"]:
            raise ClockAcquisitionError(quality["reason"])
        return {
            "reference_device_id": self.capture.a.identity.device_id,
            "reference_boot_id": self.capture.a.identity.boot_id,
            "scale": _coefficient(Fraction(1) if role == "A" else scale),
            "offset_us": _coefficient(Fraction(0) if role == "A" else offset),
            "uncertainty_us": quality["uncertainty_us"],
            "pulse_index": fitted["last_pulse_index"],
            "update_local_us": update,
            "valid_until_us": valid_until,
            "bounds_evidence_sha256": self.capture.capture_bounds.evidence_sha256,
        }

    async def _refresh(self):
        async with self._lock:
            count = 0
            for role in ("A", "B"):
                count += await self._page(role)
            paired = min(self.next_index.values())
            if (
                not self._hold_installs
                and self._rf_member_fit is None
                and paired >= clock.EXPECTED_PULSES
                and paired - 1 > self._latest_install
            ):
                snapshot = self._collector.snapshot()
                fitted = snapshot["mapping_updates"][-1]
                if fitted["last_pulse_index"] != paired - 1 or fitted["reason"]:
                    raise ClockAcquisitionError("missing_valid_paired_fit")
                maps = {}
                if self._install_history:
                    # These paired reads predate the first mutation of either old map.
                    self._install_history[-1].before_replacement_uptime_us = dict(self._last_uptime)
                for role in ("A", "B"):
                    update = snapshot["raw_capture"][role.lower()]["edges"][paired - 1]["local_us"]
                    maps[role] = self._mapping(role, fitted, update)
                    await self._request(role, "clock.install", maps[role])
                verified = await self._lookup_pair(maps)
                # A post-verification tick on each original clock bounds both-role eligibility.
                barrier = await self._lookup_pair(maps)
                self._latest_install = paired - 1
                self._last_maps = maps
                installed = VerifiedInstall(
                    pulse_index=paired - 1,
                    mappings=maps,
                    verified_uptime_us=verified,
                    post_verification_uptime_us=barrier,
                )
                self._install_history.append(installed)
                self._verified_installs[paired - 1] = installed
            if self._latest_install >= 0:
                for role in ("A", "B"):
                    if self._last_uptime[role] > self._last_maps[role]["valid_until_us"]:
                        raise ClockAcquisitionError("calibration_expired")
                    state = self._collector.expire_if_stale(
                        self.context, role, self._identity(role), self._last_uptime[role]
                    )
                    if state in ("expired", "invalid"):
                        raise ClockAcquisitionError(
                            self._collector.snapshot()["invalidation"]["reason"]
                        )
            if self.representative_load is not None:
                await self.representative_load.poll(self)
        return count

    async def _lookup_pair(self, maps):
        for role in ("A", "B"):
            result, report = await self._request(role, "clock.lookup")
            self._active_report(report, role == "A")
            if report.state != "mapped" or not _exact(result["mapping"], maps[role]):
                raise ClockAcquisitionError("mapping_readback_mismatch")
            self._remember_mapped_readback(role, report)
            if self._installed_rf_fit:
                self._mapped_readbacks[role]["clock_lookup_mapping"] = deepcopy(result["mapping"])
        return dict(self._last_uptime)

    def _remember_mapped_readback(self, role, report):
        self._mapped_readbacks[role] = {
            "clock_reply_uptime_us": self._last_uptime[role],
            "clock_reply_recorded": report.recorded,
        }

    async def _stop(self):
        for role in ("A", "B"):
            if role not in self._attempted:
                continue
            try:
                async with asyncio.timeout(1.5):
                    _, report = await self._request(role, "clock.stop")
                    if (
                        report.input_bound
                        or report.source_bound
                        or report.cleanup_pending
                        or report.state in ("armed", "mapped")
                    ):
                        raise ClockAcquisitionError("clock_cleanup_pending")
            except (ValueError, OSError, TimeoutError) as exc:
                self.cleanup[role] = {
                    "confirmed": False,
                    "reason": str(exc)
                    if isinstance(exc, ClockAcquisitionError)
                    else type(exc).__name__,
                }
            else:
                self.cleanup[role] = {"confirmed": True, "report": report.model_dump()}
                self._stop_reply_uptime[role] = self._last_uptime[role]
                self._stop_reply_monotonic[role] = monotonic_ns()
        # Fence both inputs before draining. Terminal samples stay separate from live fits.
        for role, result in self.cleanup.items():
            if not result["confirmed"]:
                continue
            end = result["report"]["recorded"]
            try:
                async with asyncio.timeout(1.5):
                    for _ in range(8):  # 32 retained history entries plus 32 unread input slots.
                        if self.next_index[role] >= end:
                            break
                        page, report = await self._read_page(role, terminal=True)
                        if (
                            report.input_bound
                            or report.source_bound
                            or report.cleanup_pending
                            or report.recorded != end
                            or not page.edges
                        ):
                            raise ClockAcquisitionError("unstable_terminal_page")
                        self._terminal_pages[role].append(page.model_dump())
                        self._terminal_page_uptime[role].append(self._last_uptime[role])
                        self._terminal_page_monotonic[role].append(monotonic_ns())
                        self.next_index[role] = page.next_index
            except (ValueError, OSError, TimeoutError) as exc:
                result["drain_error"] = (
                    str(exc) if isinstance(exc, ClockAcquisitionError) else type(exc).__name__
                )
            result["evidence_complete"] = self.next_index[role] == end
        if self._hold_installs and self._recovery_after is None:
            self._expiry_fence_monotonic_ns = monotonic_ns()

    def _failure(self, reason):
        if self.failure is not None:
            return
        self._collector.invalidate(reason)
        self.failure = {
            "reason": reason,
            "reports": deepcopy(self._last_report),
            "next_index": dict(self.next_index),
            "retired": deepcopy(self._retired),
            **({"connection_faults": deepcopy(self._connection_faults)}
               if self._connection_faults else {}),
        }

    @staticmethod
    def _work_finished(task):
        if not task.cancelled():
            task.exception()

    async def _fence_and_join(self, work):
        try:
            await self._stop()
        finally:
            if self.representative_load is not None:
                self.cleanup["representative_load"] = await self.representative_load.stop(self)
            for role in self._attempted:
                self.cleanup.setdefault(
                    role, {"confirmed": False, "reason": "clock_cleanup_unconfirmed"}
                )
            if work is not None:
                done, _ = await asyncio.wait({work}, timeout=1.5)
                if work in done:
                    self._work_finished(work)
                else:
                    self._pending_work = work
                    self.cleanup["attached_work"] = {
                        "confirmed": False,
                        "reason": "cancellation_pending",
                    }
                    work.add_done_callback(self._work_finished)

    async def run(self, while_ready=None, *, timeout_s=10):
        if self._started or type(timeout_s) not in (int, float) or not 0 < timeout_s <= 125:
            raise ValueError("Clock acquisition requires a fresh instance and 0–125 second bound")
        self._started = True
        work = None
        try:
            async with asyncio.timeout(timeout_s):
                await self._start()
                while self._latest_install < 0 and not self._hold_installs:
                    if not await self._refresh():
                        await asyncio.sleep(0.05)
                self._active = True
                if while_ready is not None:
                    work = asyncio.create_task(while_ready(self))
                    while not work.done():
                        if not await self._refresh():
                            await asyncio.sleep(0.05)
                    await work
                # Sequential original readbacks can straddle one physical edge.
                # Give the peer a bounded opportunity to catch up before sealing;
                # retain every observed edge and fail closed if pairing never settles.
                for _ in range(10):
                    captured = self._collector.snapshot()["raw_capture"]
                    if len(captured["a"]["edges"]) == len(captured["b"]["edges"]):
                        break
                    await asyncio.sleep(0.01)
                    await self._refresh()
                if self._latest_install < 0:
                    raise ClockAcquisitionError("capture_ended_before_recovery_mapping")
                if self._installed_rf_fit:
                    async with self._lock:
                        await self._lookup_pair(self._last_maps)
                if self._collector.state in ("invalid", "expired"):
                    raise ClockAcquisitionError(
                        self._collector.snapshot()["invalidation"]["reason"]
                    )
        except (Exception, asyncio.CancelledError) as exc:
            reason = (
                str(exc)
                if isinstance(exc, ClockAcquisitionError)
                else "acquisition_cancelled"
                if isinstance(exc, asyncio.CancelledError)
                else "acquisition_timeout"
                if isinstance(exc, TimeoutError)
                else "clock_acquisition_failed"
            )
            self._failure(reason)
            raise
        finally:
            if self._active and self._latest_install >= 0:
                try:
                    self._closed_active_observations = self._active_observations()
                except ClockAcquisitionError as exc:
                    self._active_boundary_error = str(exc)
            self._active = False
            if work is not None:
                work.cancel()
            # Stop the source and receiver even if the attached RF work needs time to settle.
            cleanup = asyncio.create_task(self._fence_and_join(work))
            cancelled = False
            try:
                while not cleanup.done():
                    try:
                        await asyncio.shield(cleanup)
                    except asyncio.CancelledError:
                        cancelled = True
                cleanup.result()
            except Exception:
                self._failure("clock_cleanup_failed")
                raise
            finally:
                self._finished = True
            if cancelled:
                self._failure("acquisition_cancelled")
                raise asyncio.CancelledError
        if any(
            not v["confirmed"] or v.get("evidence_complete") is False for v in self.cleanup.values()
        ):
            self._failure("clock_cleanup_unconfirmed")
            raise ClockAcquisitionError("clock_cleanup_unconfirmed")
        for role in ("A", "B"):
            report = self.cleanup[role]["report"]
            if report["state"] == "expired":
                self._failure("calibration_expired")
                raise ClockAcquisitionError("calibration_expired")
            if (
                report["state"] != "stopped"
                or report["capture_state"] != "stopped"
                or report["rejected_edge"]
            ):
                self._failure("clock_capture_" + report["capture_state"])
                raise ClockAcquisitionError(self.failure["reason"])
        if self._collector.state != "ready" or self.next_index["A"] != self.next_index["B"]:
            self._failure("unpaired_capture_edges_at_seal")
            raise ClockAcquisitionError("unpaired_capture_edges_at_seal")
        if self._closed_active_observations is None:
            reason = self._active_boundary_error or "missing_mapped_clock_readback"
            self._failure(reason)
            raise ClockAcquisitionError(reason)
        try:
            for role, observation in self._closed_active_observations.items():
                terminal_ticks = [
                    edge["capture_us"]
                    for page in self._terminal_pages[role]
                    for edge in page["edges"]
                ]
                verify_active_cadence(self._collector._evidence, role, observation, terminal_ticks)
        except ValueError as exc:
            self._failure(str(exc))
            raise ClockAcquisitionError(str(exc)) from exc
        raw = self.archive()
        self._successful = True
        return raw

    async def project_frame(self, observation, *, observer_id=None, confirm_uptime=False):
        return await self._project(
            "rf", clock.Observation, observation, observer_id, confirm_uptime=confirm_uptime
        )

    async def project_voice(self, observation, *, observer_id=None, confirm_uptime=False):
        return await self._project(
            "voice", VoiceObservation, observation, observer_id, confirm_uptime=confirm_uptime
        )

    def _active_observations(self):
        return {
            role: {
                **self._mapped_readbacks[role],
                "health_uptime_us": self._current(role).health.uptime_us,
            }
            for role in ("A", "B")
        }

    @staticmethod
    def _uptimes(observations):
        if observations is None:
            return None
        return {role: times["clock_reply_uptime_us"] for role, times in observations.items()}

    def _active_uptime(self):
        return self._uptimes(self._active_observations())

    def _rf_pages_behind(self, latest_phase):
        tolerance = self.capture.pulse_interval_tolerance_us
        return self.next_index["A"] != self.next_index["B"] or any(
            tick > cadence_deadline(self._collector._captures[role].edges[-1].local_us, tolerance)
            for role, tick in latest_phase.items()
        )

    async def _confirm_rf_phases(self, obs):
        receiver = "B" if obs.sender_role == "A" else "A"
        latest_phase = {
            obs.sender_role: obs.tx_command_us,
            receiver: max(obs.rx_done_us, obs.application_accept_us or 0),
        }
        if self._rf_member_fit is not None and self._rf_pages_behind(latest_phase):
            # The observer holds the same lock as the periodic reader. Consume only
            # original pages, without entering _refresh or replacing the held map.
            for _ in range(8):  # At most 32 history plus 32 unread edges per role.
                read_a = await self._page("A")
                read_b = await self._page("B")
                if not (read_a or read_b) or not self._rf_pages_behind(latest_phase):
                    break
            await self._lookup_pair(self._last_maps)
        else:
            active = self._active_uptime()
            if any(tick > active[role] for role, tick in latest_phase.items()):
                await self._lookup_pair(self._last_maps)

    async def _project(self, kind, model, observation, observer_id, *, confirm_uptime=False):
        async with self._lock:
            obs = model.model_validate(observation)
            if not self._active or self._latest_install < 0:
                raise ClockAcquisitionError("no_active_verified_mapping")
            if observer_id is not None:
                validate_observer_id(observer_id)
                if observer_id in self._observer_links:
                    raise ClockAcquisitionError("duplicate_supervised_observer")
            if confirm_uptime:
                if kind == "rf":
                    await self._confirm_rf_phases(obs)
                else:
                    await self._lookup_pair(self._last_maps)
            row_index = len(self._collector._rows)
            row = project_verified(
                self._collector,
                self.context,
                self._verified_installs,
                self._active_uptime(),
                obs,
                **({"installed_rf_fit": True} if self._installed_rf_fit else {}),
            )
            if observer_id is not None:
                self._observer_links[observer_id] = observer_link(
                    kind, self.context, obs, row_index, row
                )
            return row

    def verified_archive(self):
        """Return the completed source archive and private detached verification companion."""
        if not self._successful or self._closed_active_observations is None:
            raise ClockAcquisitionError("verified_archive_requires_completed_active_capture")
        raw = self.archive()
        companion = seal_verified_companion(
            raw,
            self._collector,
            self.bindings,
            supplement_sha256=self.schema,
            active_uptime=self._uptimes(self._closed_active_observations),
            active_observations=self._closed_active_observations,
            preparations={
                role: preparation.model_dump() for role, preparation in self.prepared.items()
            },
            fences={
                role: {
                    "stop_reply_uptime_us": self._stop_reply_uptime[role],
                    "stop_report": self.cleanup[role]["report"],
                    "drain": [
                        {"reply_uptime_us": tick, "page": page}
                        for tick, page in zip(
                            self._terminal_page_uptime[role],
                            self._terminal_pages[role],
                            strict=True,
                        )
                    ],
                }
                for role in ("A", "B")
            },
            installs=self._install_history,
            observers=self._observer_links,
            **({"installed_rf_fit": True} if self._installed_rf_fit else {}),
        )
        return raw, companion

    @property
    def activation_receipt_versions(self):
        return {
            role: version for role, version in self._activation_modes.items() if version is not None
        }

    def install_acknowledgements(self, raw):
        """Seal reply facts, preserving negotiated activation and its original reply."""
        versions = self.activation_receipt_versions
        receipt_format = (
            {"format": ACTIVATION_ACK_FORMAT, "activation_receipt_versions": versions}
            if versions
            else {"format": INSTALL_ACK_FORMAT}
        )
        rows = deepcopy(self._install_acks)
        for row in rows:
            role = row["role"]
            install = self._verified_installs.get(row["mapping"]["pulse_index"])
            row["paired_lookup_uptime_us"] = (
                None
                if install is None
                else {
                    "verified": install.verified_uptime_us[role],
                    "post_verification": install.post_verification_uptime_us[role],
                }
            )
        return _canonical(
            {
                **receipt_format,
                "acquisition_sha256": hashlib.sha256(raw).hexdigest() if raw is not None else None,
                "context": self.context.model_dump(),
                "calibration_id": self.capture.calibration_id,
                "bindings": self.bindings,
                "capture_ids": {r: self._identity(r).capture_id for r in ("A", "B")},
                "config_revisions": {r: p.config_revision for r, p in self.prepared.items()},
                "supplement_sha256": self.schema,
                "acknowledgements": rows,
            }
        )

    def snapshot(self):
        return {
            "acquisition": self._collector.snapshot(),
            "prepared": {r: p.model_dump() for r, p in self.prepared.items()},
            "supplement_sha256": self.schema,
            "attempted_roles": sorted(self._attempted),
            "wire_counts": deepcopy(self._counts),
            "wire_errors": deepcopy(self._command_errors),
            **(
                {"protected_radio_retirement": self.radio_retirement}
                if self._radio_retirement is not None
                else {}
            ),
            "last_reply_uptime_us": dict(self._last_uptime),
            "arm_receipts": deepcopy(self._receipts),
            **(
                {"clock_bootstrap": self.bootstrap.snapshot()} if self.bootstrap is not None else {}
            ),
            **(
                {
                    "intervention_active_observations": deepcopy(
                        self._intervention_active_observations
                    )
                }
                if self._intervention_active_observations is not None
                else {}
            ),
            **(
                {"invalidity_readback": deepcopy(self._invalidity_readback)}
                if self._invalidity_readback is not None
                else {}
            ),
            **(
                {"expiry_fence_monotonic_ns": self._expiry_fence_monotonic_ns}
                if self._expiry_fence_monotonic_ns is not None
                else {}
            ),
            **(
                {
                    "recovery_after_local_us": dict(self._recovery_after),
                    "recovery_arm_timing": deepcopy(self._arm_timing),
                    "recovery_emit_timing": deepcopy(self._emit_timing),
                }
                if self._recovery_after is not None
                else {}
            ),
            **(
                {"representative_load": self.representative_load.snapshot()}
                if self.representative_load is not None else {}
            ),
            "last_reports": deepcopy(self._last_report),
            "terminal_pages": deepcopy(self._terminal_pages),
            "installed_mappings": deepcopy(self._last_maps),
            "cleanup": deepcopy(self.cleanup),
            "verified_installs": [
                row.model_dump(exclude_none=True) for row in self._install_history
            ],
            "last_active_uptime_us": self._uptimes(self._closed_active_observations),
            "last_active_observations": deepcopy(self._closed_active_observations),
            "active_boundary_error": self._active_boundary_error,
            "stop_reply_uptime_us": dict(self._stop_reply_uptime),
            **(
                {
                    "capture_owner_sha256": {
                        r: hashlib.sha256(p.owner_id.encode()).hexdigest()
                        for r, p in self.prepared.items()
                    },
                    "stop_reply_monotonic_ns": dict(self._stop_reply_monotonic),
                    "terminal_page_reply_monotonic_ns": deepcopy(self._terminal_page_monotonic),
                }
                if self._reset_custody else {}
            ),
            "terminal_page_reply_uptime_us": deepcopy(self._terminal_page_uptime),
            "failure": deepcopy(self.failure),
        }

    def archive(self):
        return seal_acquisition(self._collector, self.bindings, self.instrument)
