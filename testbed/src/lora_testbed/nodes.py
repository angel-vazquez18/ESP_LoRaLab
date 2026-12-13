"""Independent physical node sessions; all serial I/O stays outside the event loop."""

import asyncio
import hashlib
from collections import deque
from contextlib import suppress
from time import monotonic, monotonic_ns
from uuid import uuid4

import serial
from pydantic import ValidationError
from serial.tools.list_ports import comports

from . import (
    artifact_contract_v2,
    audio_contract_v2,
    codec_contract_v2,
    control_v2,
    crypto_benchmark_v2,
    lab_producers_v2,
    memory_observation_v2,
    oled_status_v2,
    physical_wire_v2,
    ptt_contract_v2,
    run_protocol_v2,
    serial_framing,
    serial_replies,
    source_protocol_v2,
    time02_clock_bootstrap_v1,
    time02_clock_describe_v1,
    v2,
    voice03_consumer_v1,
    walkie_contract_v2,
)
from .adapters import (
    NodeFailure,
    health_freshness,
    require_artifact_compatible,
    require_control_compatible,
    require_execution_compatible,
)
from .session_keys import require_public_metadata, setup_facts, setup_reply
from .storage import utc_now


def discover_ports() -> list[dict]:
    return [
        {
            "device": p.device,
            "description": p.description,
            "serial_number": p.serial_number,
            "vid": p.vid,
            "pid": p.pid,
        }
        for p in comports()
    ]


def open_serial(port):
    connection = serial.Serial(
        port=None, baudrate=115200, timeout=0.1, write_timeout=1, exclusive=True
    )
    connection.dtr = False
    connection.rts = False
    connection.port = port
    connection.open()
    return connection


async def _settle_io(task):
    """Wait until resource ownership is settled before propagating caller cancellation."""
    cancelled = False
    while True:
        try:
            result = await asyncio.shield(task)
            break
        except asyncio.CancelledError:
            if task.cancelled():
                raise
            cancelled = True
    if cancelled:
        raise asyncio.CancelledError
    return result


class NodeSession:
    def __init__(self, role: str, on_event, opener=open_serial):
        self.role, self.on_event, self.opener = role, on_event, opener
        self.port = None
        self.serial = None
        self.identity: v2.Hello | None = None
        self.health: v2.Health | None = None
        self.client_id = str(uuid4())
        self.sequence = 0
        self.event_seq = 0
        self.event_gaps = 0
        self.framing_errors = 0
        self.startup_records = 0
        self.last_health = None
        self.connected = False
        self.connection_state = "disconnected"
        self.connection_id = None
        self.connection_failure = None
        self.enrollment_receipt = None
        self._clock_description_receipt = None
        self._consumer_description_receipt = None
        self.clock_description_error = None
        self.last_boot_binding = self.previous_boot_binding = None
        self.last_boot_transport = self.previous_boot_transport = None
        self.active_operation = None
        self.error = None
        self.samples = deque(maxlen=90)
        self.diagnostics = deque(maxlen=100)
        self.tasks = []
        self.pending = {}
        self._reply_probe = None
        self._health_probe = None
        self._receive_observation_omission = None
        self.command_lock = asyncio.Lock()
        self.serial_io_lock = asyncio.Lock()
        self.close_lock = asyncio.Lock()
        self.control_cycle_active = False
        self.rf_run_id = None
        self.rf_runs = deque(maxlen=8)
        self.wire_profile = None
        self.active_operation = None
        self.operation_results = deque(maxlen=16)
        self.memory_samples = deque(maxlen=512)
        self.memory_retention_drops = 0
        self.last_memory = None

    def accept_health(self, data):
        self.health = v2.Health.model_validate(data)
        self.last_health = monotonic()
        if (
            self.active_operation
            and self.health.uptime_us >= self.active_operation["accepted_at_us"]
            and self.health.operation_id is None
        ):
            self.active_operation = None

    def note(self, code, message):
        self.diagnostics.append({"at": monotonic(), "code": code, "message": message})

    def audio_availability(self):
        commands, blocked, limits = [], {}, None
        for name in audio_contract_v2.ARGUMENTS:
            try:
                if (
                    not self.connected
                    or self.connection_state != "connected"
                    or self.last_health is None
                    or health_freshness(monotonic() - self.last_health) in ("stale", "unresponsive")
                ) or self.wire_profile != "node_control":
                    raise ValueError("Connect a node with fresh audio health")
                limits = audio_contract_v2.require_capability(
                    self.identity.capabilities if self.identity else None,
                    self.health.capability_availability if self.health else None,
                    name,
                ).model_dump()
                commands.append(name)
            except ValueError as exc:
                blocked[name] = str(exc)
        return {"commands": commands, "blocked": blocked, "limits": limits}

    def display_observation(self):
        value = (
            self.health.capability_availability.resource_limits.get("oled") if self.health else None
        )
        if value is None:
            return {"configured": False, "state": "not_advertised", "ready": False}
        try:
            observed = oled_status_v2.Status.model_validate(value)
            if observed.schema_sha256 != oled_status_v2.schema_digest():
                raise ValueError("OLED observation fingerprint does not match")
            fresh = (
                self.connected
                and self.connection_state == "connected"
                and self.last_health is not None
                and health_freshness(monotonic() - self.last_health)
                not in ("stale", "unresponsive")
            )
            return {
                **observed.model_dump(),
                "configured": True,
                "fresh": fresh,
                "ready": fresh and observed.state == "ready",
            }
        except ValueError as exc:
            return {"configured": True, "state": "incompatible", "ready": False, "error": str(exc)}

    def walkie_availability(self):
        try:
            if self.wire_profile != "node_control" or not self.connected:
                raise ValueError("Connect matching main-node firmware")
            marker = walkie_contract_v2.availability(
                self.health.capability_availability if self.health else None
            )
            if marker is None:
                raise ValueError("This firmware image has no walkie mode")
            return {
                "commands": list(walkie_contract_v2.COMMANDS),
                "marker": marker.model_dump(),
                "blocked": {},
            }
        except (ValueError, ValidationError) as exc:
            reason = (
                str(exc) if isinstance(exc, ValueError) else "Walkie status differs from walkie_v1"
            )
            return {
                "commands": [],
                "marker": None,
                "blocked": {name: reason for name in walkie_contract_v2.COMMANDS},
            }

    def ptt_availability(self):
        try:
            audio = self.audio_availability()
            if "audio.capture" not in audio["commands"]:
                raise ValueError(audio["blocked"].get("audio.capture", "Capture is unavailable"))
            limits = ptt_contract_v2.require_capability(
                self.identity.capabilities, self.health.capability_availability
            )
            return {
                "commands": ["ptt.arm"],
                "limits": {
                    **limits.model_dump(),
                    **ptt_contract_v2.policy(limits.profile),
                },
                "blocked": {},
            }
        except ValueError as exc:
            return {"commands": [], "limits": None, "blocked": {"ptt.arm": str(exc)}}

    def clock_description(self):
        if (
            not self.connected
            or self.connection_state != "connected"
            or self.identity is None
            or self.health is None
            or self.last_health is None
            or monotonic() - self.last_health > 3
            or self.health.node_role != self.role
        ):
            raise ValueError("Clock descriptor requires the current connection and fresh health")
        enrolled = time02_clock_describe_v1.enrollment(self.identity.capabilities)
        current = time02_clock_describe_v1.enrollment(self.health.capability_availability)
        receipt = self._clock_description_receipt
        binding = (self.identity.device_id, self.identity.boot_id, self.connection_id)
        if (
            enrolled != current
            or receipt is None
            or receipt["binding"] != binding
            or receipt["marker"] != enrolled.model_dump()
        ):
            raise ValueError("Clock descriptor does not bind the current enrollment")
        return time02_clock_describe_v1.validate_description(receipt["description"])

    def clock_availability(self):
        try:
            description = self.clock_description()
            return {"ready": True, "descriptor": description.model_dump(mode="json"), "error": None}
        except ValueError:
            return {
                "ready": False,
                "descriptor": None,
                "error": self.clock_description_error or "Reviewed clock descriptor is unavailable",
            }

    def memory_availability(self):
        try:
            if (
                not self.connected
                or self.connection_state != "connected"
                or self.wire_profile != "node_control"
                or self.last_health is None
                or health_freshness(monotonic() - self.last_health) in ("stale", "unresponsive")
            ):
                raise ValueError("Connect a node with fresh memory observation health")
            limits = memory_observation_v2.require_capability(
                self.identity.capabilities if self.identity else None,
                self.health.capability_availability if self.health else None,
            )
            return {
                "commands": list(memory_observation_v2.ARGUMENTS),
                "limits": {**limits.model_dump(), **memory_observation_v2.POLICY},
                "blocked": {},
            }
        except ValueError as exc:
            return {
                "commands": [],
                "limits": None,
                "blocked": {name: str(exc) for name in memory_observation_v2.ARGUMENTS},
            }

    def memory_observation(self):
        return {
            "fresh": bool(
                self.memory_availability()["commands"]
                and self.last_memory is not None
                and monotonic() - self.last_memory <= 1
            ),
            "last_sample": self.memory_samples[-1] if self.memory_samples else None,
            "retained_samples": len(self.memory_samples),
            "retained_limit": self.memory_samples.maxlen,
            "retention_drops": self.memory_retention_drops,
        }

    def codec_availability(self):
        commands, blocked, limits = [], {}, None
        for name in codec_contract_v2.ARGUMENTS:
            try:
                if (
                    not self.connected
                    or self.connection_state != "connected"
                    or self.last_health is None
                    or health_freshness(monotonic() - self.last_health) in ("stale", "unresponsive")
                    or self.wire_profile != "node_control"
                ):
                    raise ValueError("Connect a node with fresh codec health")
                limits = codec_contract_v2.require_capability(
                    self.identity.capabilities if self.identity else None,
                    self.health.capability_availability if self.health else None,
                    name,
                ).model_dump()
                commands.append(name)
            except ValueError as exc:
                blocked[name] = str(exc)
        return {"commands": commands, "blocked": blocked, "limits": limits}

    def artifact_availability(self):
        commands, blocked, limits = [], {}, None
        for name in artifact_contract_v2.ARGUMENTS:
            try:
                if not self.connected or self.identity is None:
                    raise ValueError("Connect the node to use its files")
                value = require_artifact_compatible(
                    self.identity.model_dump(),
                    name,
                    self.health.capability_availability.model_dump() if self.health else None,
                )
                commands.append(name)
                limits = value.model_dump()
            except ValueError as exc:
                blocked[name] = str(exc)
        return {"commands": commands, "blocked": blocked, "limits": limits}

    def control_transport(self):
        if not self.identity:
            return None
        declared = self.identity.capabilities.resource_limits.get("control_transport", "native_usb")
        return declared if declared in ("native_usb", "uart") else None

    def observed_boot_transition(self):
        prior, current = self.previous_boot_binding, self.last_boot_binding
        if not (self.connected and self.identity and self.connection_id and prior and current):
            return None
        transport = self.identity.capabilities.resource_limits.get("control_transport")
        if (
            self.identity.device_id != prior["device_id"]
            or self.identity.device_id != current["device_id"]
            or self.identity.boot_id != current["boot_id"]
            or prior["boot_id"] == current["boot_id"]
            or self.connection_id != current["connection_id"]
            or transport not in ("native_usb", "uart")
            or self.last_boot_transport != transport
            or self.previous_boot_transport != transport
        ):
            return None
        return {
            "device_id": current["device_id"],
            "previous_boot_id": prior["boot_id"],
            "current_boot_id": current["boot_id"],
        }

    def radio_support(self, age):
        enrolled = self.identity.capabilities if self.identity else None
        current = self.health.capability_availability if self.health else None
        limits = enrolled.radio_limits if enrolled else {}
        latest = current.radio_limits if current else limits
        profile = enrolled.resource_limits.get("execution") if enrolled else None
        result = {
            "ready": False,
            "reason": None,
            "message": None,
            "board_variant": limits.get("selected_board_variant"),
            "driver_error": latest.get("initialization_error"),
            "startup_step": latest.get("initialization_step"),
            "execution_profile": profile.get("profile") if isinstance(profile, dict) else None,
        }
        if not self.connected or self.identity is None:
            return {**result, "reason": "disconnected", "message": "Connect the node over USB"}
        if health_freshness(age) != "fresh" or current is None:
            return {
                **result,
                "reason": "health_unavailable",
                "message": "Waiting for fresh node health",
            }
        try:
            require_execution_compatible(
                self.identity.model_dump(), "config.set", current.model_dump()
            )
        except NodeFailure as exc:
            return {**result, "reason": exc.reason or exc.code.lower(), "message": exc.message}
        return {**result, "ready": True, "message": "Ready for radio configuration"}

    def snapshot(self):
        age = monotonic() - self.last_health if self.last_health is not None else None
        return {
            "id": self.role,
            "wire_profile": self.wire_profile,
            "control_transport": self.control_transport(),
            "serial_boot_transition": self.observed_boot_transition(),
            "artifact_support": self.artifact_availability(),
            "audio_support": self.audio_availability(),
            "radio_support": self.radio_support(age),
            "ptt_support": self.ptt_availability(),
            "walkie_support": self.walkie_availability(),
            "clock_support": self.clock_availability(),
            "memory_support": self.memory_availability(),
            "memory_observation": self.memory_observation(),
            "display": self.display_observation(),
            "codec_support": self.codec_availability(),
            "active_operation": self.active_operation,
            "operation_results": list(self.operation_results),
            "connected": self.connected,
            "connection_id": self.connection_id,
            "port": self.port,
            "connection_state": health_freshness(age)
            if self.connected and health_freshness(age) in ("stale", "unresponsive")
            else self.connection_state,
            "identity": self.identity.model_dump() if self.identity else None,
            "health": self.health.model_dump() if self.health else None,
            "last_seen_age_s": round(age, 1) if age is not None else None,
            "error": self.error,
            "event_gaps": self.event_gaps,
            "framing_errors": self.framing_errors,
            "startup_records": self.startup_records,
            "samples": list(self.samples),
            "diagnostics": list(self.diagnostics),
        }

    async def connect(self, port):
        await self.close()
        self.port, self.error = port, None
        self.connection_failure = None
        self.enrollment_receipt = None
        self._clock_description_receipt = None
        self._consumer_description_receipt = None
        self.clock_description_error = None
        self.identity, self.health = None, None
        self.last_health = None
        self.event_seq = self.event_gaps = self.framing_errors = 0
        self.startup_records = 0
        self.rf_run_id = None
        self.rf_runs = deque(maxlen=8)
        self._receive_observation_omission = None
        self.wire_profile = None
        self.active_operation = None
        self.operation_results.clear()
        self.memory_samples.clear()
        self.memory_retention_drops = 0
        self.last_memory = None
        self.samples.clear()
        self.diagnostics.clear()
        self.connection_state = "connecting"
        self.connection_id = str(uuid4())
        opening = asyncio.create_task(asyncio.to_thread(self.opener, port))
        claim_attempted = False
        try:
            self.serial = await asyncio.shield(opening)
            self.connected = True
            self.tasks = [asyncio.create_task(self.read_loop())]
            trace = []
            hello = await self.request("hello", on_record=trace.append)
            self.identity = v2.Hello.model_validate(hello)
            self.wire_profile = require_control_compatible(self.identity.model_dump())
            claim_attempted = True
            await self.request("control.claim", {"node_role": self.role}, on_record=trace.append)
            self.health = v2.Health.model_validate(
                await self.request("status.get", on_record=trace.append)
            )
            self.last_health = monotonic()
            self.connection_state = "connected"
            self.record_connected_boot()
            marker = self.identity.capabilities.resource_limits.get("time02_clock")
            if (
                isinstance(marker, dict)
                and marker.get("profile") == time02_clock_describe_v1.PROFILE
            ):
                try:
                    await self.request(time02_clock_describe_v1.COMMAND, on_record=trace.append)
                except (OSError, TimeoutError, ValueError):
                    self.clock_description_error = "Clock descriptor is unavailable or incompatible"
                    self.note("clock_description_unavailable", self.clock_description_error)
            if voice03_consumer_v1.advertised(self.identity.capabilities):
                try:
                    await self.request(voice03_consumer_v1.DESCRIBE, on_record=trace.append)
                except (OSError, TimeoutError, ValueError):
                    self.note("consumer_description_unavailable", "Receiver demand is unavailable")
            self.enrollment_receipt = {
                "connection_id": self.connection_id,
                "completed_monotonic_ns": monotonic_ns(),
                "trace": trace,
            }
            self.note("connected", f"Identified {self.identity.device_id}")
            self.tasks.append(asyncio.create_task(self.keepalive_loop()))
        except asyncio.CancelledError:
            cleanup = asyncio.create_task(self._cancel_enrollment(opening, claim_attempted))
            while not cleanup.done():
                with suppress(asyncio.CancelledError):
                    await asyncio.shield(cleanup)
            cleanup.result()
            raise
        except Exception as exc:
            self.error = str(exc)
            try:
                await self.close(release=claim_attempted)
            except OSError as close_error:
                raise ValueError(f"Node {self.role}: {exc}; close failed: {close_error}") from exc
            finally:
                self.connection_state = "error"
            raise ValueError(f"Node {self.role}: {exc}") from exc

    async def _cancel_enrollment(self, opening, claim_attempted):
        # A cancelled await cannot interrupt an opener already running in a thread.
        if self.serial is None:
            with suppress(Exception):
                self.serial = await opening
        await self.close(release=claim_attempted)

    def record_connected_boot(self):
        current = {
            "device_id": self.identity.device_id,
            "boot_id": self.identity.boot_id,
            "connection_id": self.connection_id,
        }
        prior = self.last_boot_binding
        if prior and prior["device_id"] == current["device_id"]:
            if prior["boot_id"] != current["boot_id"]:
                self.previous_boot_binding = prior
                self.previous_boot_transport = self.last_boot_transport
        else:
            self.previous_boot_binding = None
            self.previous_boot_transport = None
        self.last_boot_binding = current
        self.last_boot_transport = self.identity.capabilities.resource_limits.get(
            "control_transport"
        )

    def receiver_demand_availability(self):
        if not self.connected or self.identity is None or self.health is None:
            return {"available": False, "reason": "Receiver is disconnected"}
        binding = (self.identity.device_id, self.identity.boot_id, self.connection_id)
        available = self._consumer_description_receipt == binding and all(
            voice03_consumer_v1.advertised(caps)
            for caps in (self.identity.capabilities, self.health.capability_availability)
        )
        return {
            "available": available,
            "profile": voice03_consumer_v1.PROFILE if available else None,
            "schema_sha256": voice03_consumer_v1.schema_digest() if available else None,
            "reason": None if available else "Current receiver demand descriptor is unavailable",
        }

    async def write_wire(self, wire):
        async with self.serial_io_lock:
            if not self.connected or self.serial is None:
                raise ValueError("Node is disconnected")
            return await _settle_io(asyncio.create_task(asyncio.to_thread(self.serial.write, wire)))

    def _next_command(self, name, args=None, run_id=None):
        self.sequence += 1
        return v2.Command(
            command_id=str(uuid4()),
            client_id=self.client_id,
            command_seq=self.sequence,
            target_boot_id=self.identity.boot_id if self.identity else None,
            name=name,
            run_id=run_id,
            args=args or {},
        )

    async def request(
        self,
        name,
        args=None,
        timeout=2.0,
        retries=2,
        on_record=None,
        run_id=None,
        key_set_id=None,
        *,
        _reply_probe=None,
    ):
        async with self.command_lock:
            if _reply_probe is not None and name != "diag.run":
                raise ValueError("Reply perturbation is limited to the fixed diagnostic case")
            if not self.connected or self.serial is None:
                raise ValueError("Node is disconnected")
            execution_command = name in run_protocol_v2.EXECUTION_COMMANDS
            demand_command = name == source_protocol_v2.DEMAND_COMMAND
            lab_command = name in lab_producers_v2.ARGUMENTS
            bootstrap_command = name in time02_clock_bootstrap_v1.ARGUMENTS
            describe_command = name == time02_clock_describe_v1.COMMAND
            consumer_command = name in voice03_consumer_v1.ARGUMENTS
            if consumer_command:
                if (
                    self.wire_profile != "node_control"
                    or self.identity is None
                    or self.health is None
                ):
                    raise ValueError("Receiver demand requires an owned main-control connection")
                for caps in (self.identity.capabilities, self.health.capability_availability):
                    if not voice03_consumer_v1.advertised(caps):
                        raise ValueError("Independent receiver demand capability is unavailable")
                binding = (self.identity.device_id, self.identity.boot_id, self.connection_id)
                if name == voice03_consumer_v1.DESCRIBE:
                    if run_id is not None:
                        raise ValueError("Receiver demand descriptor requires null run scope")
                elif (
                    run_id is None
                    or run_id != self.rf_run_id
                    or self._consumer_description_receipt != binding
                ):
                    raise ValueError("Receiver demand requires the described current RF owner")
                if name != voice03_consumer_v1.PAGE and (
                    self.last_health is None or not 0 <= monotonic() - self.last_health <= 3
                ):
                    raise ValueError("Receiver demand requires current health")
                args = voice03_consumer_v1.ARGUMENTS[name].model_validate(args or {}).model_dump()
                retries = 0
            if describe_command:
                if (
                    self.wire_profile != "node_control"
                    or self.identity is None
                    or self.health is None
                ):
                    raise ValueError("Clock descriptor requires the owned main-control connection")
                if (
                    run_id is not None
                    or self.last_health is None
                    or monotonic() - self.last_health > 3
                ):
                    raise ValueError("Clock descriptor requires fresh idle-scope health")
                enrolled = time02_clock_describe_v1.enrollment(self.identity.capabilities)
                current = time02_clock_describe_v1.enrollment(self.health.capability_availability)
                if enrolled != current:
                    raise ValueError("Clock descriptor markers differ")
                args = time02_clock_describe_v1.ClockDescribeArgs.model_validate(
                    args or {}
                ).model_dump()
                retries = 0
            if bootstrap_command:
                if (
                    self.wire_profile != "node_control"
                    or self.identity is None
                    or self.health is None
                ):
                    raise ValueError("Clock bootstrap requires the owned main-control connection")
                if run_id is None or run_id != self.rf_run_id or not self.health.security_ready:
                    raise ValueError("Clock bootstrap requires the current protected RF session")
                if self.last_health is None or monotonic() - self.last_health > 3:
                    raise ValueError("Clock bootstrap requires fresh health")
                clock_marker = self.identity.capabilities.resource_limits.get("time02_clock")
                described = (
                    isinstance(clock_marker, dict)
                    and clock_marker.get("profile") == time02_clock_describe_v1.PROFILE
                )
                time02_clock_bootstrap_v1.require_capability(
                    self.identity.capabilities,
                    self.health.capability_availability,
                    self.clock_description() if described else None,
                )
                parsed_bootstrap = time02_clock_bootstrap_v1.ARGUMENTS[name].model_validate(
                    args or {}
                )
                if name == "clock.prepare":
                    epoch = parsed_bootstrap.epoch
                    local = epoch.a if self.role == "A" else epoch.b
                    if (
                        epoch.run_id != run_id
                        or epoch.role != self.role
                        or local.device_id != self.identity.device_id
                        or local.boot_id != self.identity.boot_id
                        or epoch.config_revision != self.health.config_revision
                    ):
                        raise ValueError("Clock bootstrap epoch differs from the owned node")
                elif self.role != "A" or parsed_bootstrap.receipt.epoch.role != "B":
                    raise ValueError("Clock peer relay requires A and an original B receipt")
                args = parsed_bootstrap.model_dump()
                retries = 0
            if lab_command:
                if self.wire_profile != "node_control":
                    raise ValueError("Fixed laboratory commands require main-node control")
                if self.identity is None or self.health is None:
                    raise ValueError("MISSING_CAPABILITY: Laboratory identity/health unavailable")
                if run_id is None or run_id != self.rf_run_id:
                    raise ValueError("Laboratory commands require the currently owned RF session")
                if name != lab_producers_v2.STATUS and (
                    self.last_health is None or monotonic() - self.last_health > 3
                ):
                    raise ValueError("MISSING_CAPABILITY: Laboratory command needs fresh health")
                lab_producers_v2.require_capability(
                    self.identity.capabilities, self.health.capability_availability, name
                )
                args = lab_producers_v2.ARGUMENTS[name].model_validate(args or {}).model_dump()
                if name == lab_producers_v2.FIRE:
                    retries = 0
            if demand_command:
                if (
                    self.identity is None
                    or self.health is None
                    or not source_protocol_v2.can_query_demand(self.health.capability_availability)
                ):
                    raise ValueError("MISSING_CAPABILITY: Sender demand readback is unavailable")
                if run_id is None or run_id != self.rf_run_id:
                    raise ValueError("Sender demand requires the currently owned RF session")
                args = source_protocol_v2.DemandQuery.model_validate(args or {}).model_dump()
            if execution_command:
                if self.identity is None or self.health is None:
                    raise ValueError("MISSING_CAPABILITY: Execution identity/health unavailable")
                if name not in run_protocol_v2.CLEANUP_COMMANDS and (
                    self.last_health is None or monotonic() - self.last_health > 3
                ):
                    raise ValueError("MISSING_CAPABILITY: Execution needs fresh health")
                require_execution_compatible(
                    self.identity.model_dump(),
                    name,
                    self.health.capability_availability.model_dump(),
                )
                try:
                    args = run_protocol_v2.ARGUMENTS[name].model_validate(args or {}).model_dump()
                except ValidationError:
                    if name == "session.open":
                        # Pydantic errors can echo rejected key values.
                        raise ValueError(
                            "INVALID_ARGUMENT: Invalid session.open arguments"
                        ) from None
                    raise
                if name == "session.open" and args["security"] != "none":
                    if not all(
                        caps.security_gcm
                        for caps in (
                            self.identity.capabilities,
                            self.health.capability_availability,
                        )
                    ):
                        raise ValueError(
                            "MISSING_CAPABILITY: Protected node support is unavailable"
                        )
                    key_set_id = key_set_id or str(uuid4())
                    try:
                        from uuid import UUID

                        if str(UUID(key_set_id)) != key_set_id:
                            raise ValueError()
                    except (ValueError, TypeError, AttributeError):
                        raise ValueError("Invalid key set identity") from None
                if name.startswith(("run.", "session.", "fault.")) and run_id is None:
                    raise ValueError("INVALID_ARGUMENT: Execution requires run_id")
            if name in memory_observation_v2.ARGUMENTS:
                available = self.memory_availability()
                if name not in available["commands"]:
                    raise ValueError(available["blocked"][name])
                if run_id is not None:
                    raise ValueError("Memory observation commands require null run_id")
                args = memory_observation_v2.ARGUMENTS[name].model_validate(args or {}).model_dump()
            if name in codec_contract_v2.ARGUMENTS:
                availability = self.codec_availability()
                if name not in availability["commands"]:
                    raise ValueError(
                        availability["blocked"].get(name, "Codec command is unavailable")
                    )
                args = codec_contract_v2.ARGUMENTS[name].model_validate(args).model_dump()
            artifact_limits = None
            if name in artifact_contract_v2.ARGUMENTS:
                if self.identity is None:
                    raise ValueError("MISSING_CAPABILITY: Artifact identity is not available")
                availability = (
                    self.health.capability_availability.model_dump() if self.health else None
                )
                artifact_limits = require_artifact_compatible(
                    self.identity.model_dump(), name, availability
                )
                args = artifact_contract_v2.validate_arguments(
                    name, {} if args is None else args, artifact_limits
                ).model_dump()
            if name in walkie_contract_v2.ARGUMENTS:
                availability = self.walkie_availability()
                if name not in availability["commands"]:
                    raise ValueError(f"MISSING_CAPABILITY: {availability['blocked'][name]}")
                try:
                    model = walkie_contract_v2.ARGUMENTS[name]
                    args = model.model_validate(args or {}).model_dump()
                except ValidationError:
                    # Pydantic errors can echo a rejected key.
                    raise ValueError("INVALID_ARGUMENT: Invalid walkie arguments") from None
            if name in ptt_contract_v2.ARGUMENTS:
                availability = self.ptt_availability()
                if name not in availability["commands"]:
                    raise ValueError(availability["blocked"][name])
                args = ptt_contract_v2.ARGUMENTS[name].model_validate(args or {}).model_dump()
            if name in audio_contract_v2.ARGUMENTS:
                if (
                    self.wire_profile != "node_control"
                    or self.identity is None
                    or self.health is None
                ):
                    raise ValueError(
                        "MISSING_CAPABILITY: Audio control identity/health is unavailable"
                    )
                audio_contract_v2.require_capability(
                    self.identity.capabilities, self.health.capability_availability, name
                )
                args = audio_contract_v2.ARGUMENTS[name].model_validate(args or {}).model_dump()
            if name == "diag.run" and (args or {}).get("kind") == "crypto_benchmark":
                if self.wire_profile != "node_control" or not self.identity or not self.health:
                    raise ValueError("Matching main-node benchmark identity and health required")
                crypto_benchmark_v2.require_capability(
                    self.identity.capabilities, self.health.capability_availability
                )
                args = crypto_benchmark_v2.Arguments.model_validate(args).model_dump()
            protected_setup = (
                name == "session.open" and (args or {}).get("security") == "aes128_gcm"
            )
            command = self._next_command(name, args, run_id)
            if execution_command:
                run_protocol_v2.Command.model_validate(command.model_dump())
            if name == "session.open":
                if self.rf_run_id and self.rf_run_id != run_id:
                    raise ValueError("Close the existing RF session before opening another")
                # Track attempted ownership before writing; a lost reply may still mean open.
                self.rf_run_id = run_id
                self.rf_runs.append(run_id)
            future = asyncio.get_running_loop().create_future()
            self.pending[command.command_id] = (command.command_seq, future)
            if _reply_probe:
                self._reply_probe = (command.command_id, _reply_probe)
            try:
                for attempt in range(retries + 1):
                    wire = v2.encode(command)
                    if on_record:
                        snapshot = (
                            setup_facts(command, self.role, key_set_id)
                            if protected_setup
                            else command.model_dump()
                        )
                        if name == walkie_contract_v2.PAIR:
                            snapshot["args"] = {**snapshot["args"], "walkie_key_hex": None}
                        require_public_metadata(snapshot)
                        on_record({"direction": "host_to_node", "record": snapshot})
                    try:
                        written = await self.write_wire(wire)
                    except Exception:
                        if protected_setup:
                            raise ValueError(
                                "Protected session write failed; cleanup is required"
                            ) from None
                        raise
                    if written != len(wire):
                        raise ValueError("Incomplete serial write")
                    try:
                        reply = await asyncio.wait_for(asyncio.shield(future), timeout)
                        safe_reply = (
                            setup_reply(command, reply, self.role, key_set_id)
                            if protected_setup
                            else reply.model_dump()
                        )
                        if on_record:
                            require_public_metadata(safe_reply)
                            on_record({"direction": "node_to_host", "record": safe_reply})
                        if not reply.ok:
                            if protected_setup:
                                raise ValueError(
                                    f"{safe_reply['error']['code']}: "
                                    "Protected session setup rejected"
                                ) from None
                            raise ValueError(f"{reply.error.code}: {reply.error.message}")
                        if name == "status.get":
                            self.accept_health(reply.result)
                        if (
                            name == "diag.run"
                            or name in audio_contract_v2.ARGUMENTS
                            or name in ptt_contract_v2.ARGUMENTS
                            or name in codec_contract_v2.ARGUMENTS
                        ):
                            operation = control_v2.AcceptedOperation.model_validate(
                                reply.result
                            ).model_dump()
                            if not any(
                                r["operation_id"] == operation.get("operation_id")
                                for r in self.operation_results
                            ):
                                self.active_operation = {
                                    **operation,
                                    "accepted_at_us": reply.uptime_us,
                                    "physical_binding": {
                                        "role": self.role,
                                        "device_id": self.identity.device_id,
                                        "boot_id": self.identity.boot_id,
                                        "connection_id": self.connection_id,
                                    },
                                }
                        elif name == "operation.stop":
                            self.active_operation = None
                        if artifact_limits is not None:
                            return artifact_contract_v2.validate_result(
                                name, command.args, reply.result, artifact_limits
                            ).model_dump()
                        if name == "session.close":
                            self.rf_run_id = None
                        if demand_command:
                            page = source_protocol_v2.DemandPage.model_validate(reply.result)
                            source_protocol_v2.check_demand_page(
                                page, source_protocol_v2.DemandQuery.model_validate(args)
                            )
                            return page.model_dump()
                        if lab_command:
                            result = lab_producers_v2.RESULTS[name].model_validate(reply.result)
                            return result.model_dump()
                        if bootstrap_command:
                            result = time02_clock_bootstrap_v1.RESULTS[name].model_validate(
                                reply.result
                            )
                            if name == "clock.prepare" and result.epoch != parsed_bootstrap.epoch:
                                raise ValueError(
                                    "Clock prepare receipt differs from the original epoch"
                                )
                            if name == "clock.peer" and (
                                result.calibration_id
                                != parsed_bootstrap.receipt.epoch.calibration_id
                                or result.peer_capture_id
                                != parsed_bootstrap.receipt.epoch.b.capture_id
                                or not reply.uptime_us
                                < result.expires_local_us
                                <= reply.uptime_us + time02_clock_bootstrap_v1.PEER_TTL_US
                            ):
                                raise ValueError("Clock peer receipt differs or has expired")
                            return result.model_dump()
                        if consumer_command:
                            result = voice03_consumer_v1.RESULTS[name].model_validate(reply.result)
                            if name == voice03_consumer_v1.DESCRIBE:
                                if result.schema_sha256 != voice03_consumer_v1.schema_digest():
                                    raise ValueError(
                                        "Receiver demand descriptor fingerprint differs"
                                    )
                                self._consumer_description_receipt = binding
                            elif result.session_id != command.args["session_id"]:
                                raise ValueError("Receiver demand result session differs")
                            elif name == voice03_consumer_v1.ARM and any(
                                getattr(result, key) != command.args[key]
                                for key in ("calibration_id", "window_start_us", "window_end_us")
                            ):
                                raise ValueError("Receiver demand arm receipt differs")
                            elif name == voice03_consumer_v1.PAGE and (
                                result.offset != command.args["offset"]
                                or len(result.rows) > command.args["limit"]
                            ):
                                raise ValueError("Receiver demand page differs from the request")
                            return result.model_dump()
                        if describe_command:
                            result = time02_clock_describe_v1.validate_description(reply.result)
                            if (reply.device_id, reply.boot_id) != (
                                self.identity.device_id,
                                self.identity.boot_id,
                            ):
                                raise ValueError("Clock descriptor reply changed the enrolled boot")
                            self._clock_description_receipt = {
                                "binding": (
                                    self.identity.device_id,
                                    self.identity.boot_id,
                                    self.connection_id,
                                ),
                                "marker": enrolled.model_dump(),
                                "description": result.model_dump(mode="json"),
                                "command_id": command.command_id,
                                "command_seq": command.command_seq,
                                "reply_uptime_us": reply.uptime_us,
                            }
                            self.clock_description_error = None
                            return result.model_dump(mode="json")
                        if name in memory_observation_v2.RESULTS:
                            return (
                                memory_observation_v2.RESULTS[name]
                                .model_validate(reply.result)
                                .model_dump()
                            )
                        if name in walkie_contract_v2.RESULTS:
                            return (
                                walkie_contract_v2.RESULTS[name]
                                .model_validate(reply.result)
                                .model_dump()
                            )
                        if execution_command:
                            return (
                                run_protocol_v2.RESULTS[name]
                                .model_validate(reply.result)
                                .model_dump()
                            )
                        return reply.result
                    except TimeoutError:
                        if attempt == retries:
                            raise ValueError(
                                f"No v2 reply to {name}; compatible firmware is required"
                            ) from None
                        if name in (
                            "hello",
                            "status.get",
                            "run.summary",
                            "run.source",
                            "fault.status",
                            "artifact.list",
                            "artifact.get",
                        ):
                            self.pending.pop(command.command_id, None)
                            future.cancel()
                            self.sequence += 1
                            command = command.model_copy(
                                update={"command_id": str(uuid4()), "command_seq": self.sequence}
                            )
                            future = asyncio.get_running_loop().create_future()
                            self.pending[command.command_id] = (command.command_seq, future)
            finally:
                if _reply_probe:
                    self._reply_probe = None
                    _reply_probe.close()
                self.pending.pop(command.command_id, None)
                if not future.done():
                    future.cancel()

    async def read_loop(self):
        decoder = v2.Decoder(adapter=physical_wire_v2.ADAPTER)
        try:
            while self.connected:
                try:
                    data = await _settle_io(
                        asyncio.create_task(asyncio.to_thread(self.serial.read, 1024))
                    )
                except OSError as exc:
                    self.fail(str(exc), source="serial_read", io_error=True)
                    break
                if not self.connected:
                    break
                records, errors = decoder.feed(data)
                if self.identity:
                    self.framing_errors += len(errors)
                else:
                    self.startup_records += len(errors)
                    if errors and not self.diagnostics:
                        self.note(
                            "startup_input", "Startup text discarded before identity handshake"
                        )
                if (
                    self.identity
                    and errors
                    and (not self.diagnostics or self.diagnostics[-1]["code"] != "framing")
                ):
                    self.note("framing", "Non-protocol or malformed serial input discarded")
                for record in records:
                    if isinstance(record, v2.Command):
                        self.note(
                            "unexpected_command", "Node sent a command instead of a reply/event"
                        )
                        continue
                    if self.identity and (
                        record.boot_id != self.identity.boot_id
                        or record.device_id != self.identity.device_id
                    ):
                        self.fail(
                            "Device reset or identity changed; reconnect for a new session",
                            source="serial_decoder",
                            observed=(record.device_id, record.boot_id),
                        )
                        break
                    if isinstance(record, v2.Reply):
                        entry = self.pending.get(record.command_id)
                        if entry and entry[0] == record.command_seq and not entry[1].done():
                            if self._reply_probe and self._reply_probe[0] == record.command_id:
                                if self._reply_probe[1].intercept(record, entry[1]):
                                    continue
                            entry[1].set_result(record)
                    elif self.identity:
                        if record.name == "memory.sample":
                            if self.wire_profile != "node_control" or not self.health:
                                raise ValueError(
                                    "Memory observation outside negotiated main profile"
                                )
                            memory_observation_v2.require_capability(
                                self.identity.capabilities, self.health.capability_availability
                            )
                        elif record.name == "crypto.benchmark":
                            if self.wire_profile != "node_control" or not self.health:
                                raise ValueError("Benchmark event outside negotiated main profile")
                            crypto_benchmark_v2.require_capability(
                                self.identity.capabilities, self.health.capability_availability
                            )
                        elif record.name not in ("health", "diagnostic", "operation.result"):
                            require_execution_compatible(
                                self.identity.model_dump(),
                                "fault.status"
                                if record.name.startswith("fault.")
                                else "run.summary",
                                self.health.capability_availability.model_dump()
                                if self.health
                                else None,
                            )
                            if record.run_id not in self.rf_runs:
                                raise ValueError("RF event belongs to another run")
                        if (
                            record.name == "operation.result"
                            and self.wire_profile != "node_control"
                        ):
                            raise ValueError("Operation event outside negotiated diagnostic schema")
                        if record.event_seq <= self.event_seq:
                            continue
                        if self.omit_matching_receive_observation(record):
                            continue
                        if self.event_seq:
                            self.event_gaps += record.event_seq - self.event_seq - 1
                        self.event_seq = record.event_seq
                        if record.name == "memory.sample":
                            if len(self.memory_samples) == self.memory_samples.maxlen:
                                self.memory_retention_drops += 1
                            self.memory_samples.append(record.data.model_dump())
                            self.last_memory = monotonic()
                        elif record.name == "health":
                            if self._health_probe is not None:
                                value = record.model_dump()
                                self._health_probe["suppressed_events"].append(value)
                                self.on_event(self.role, value)
                                continue
                            self.accept_health(record.data)
                            self.samples.append(
                                {
                                    "uptime_us": self.health.uptime_us,
                                    **self.health.memory.internal.model_dump(),
                                }
                            )
                        elif record.name == "operation.result":
                            self.operation_results.append(record.model_dump()["data"])
                            if (
                                self.active_operation
                                and self.active_operation["operation_id"]
                                == record.data["operation_id"]
                            ):
                                self.active_operation = None
                        self.on_event(self.role, record.model_dump())
        except Exception as exc:
            self.fail(str(exc), source="serial_decoder")
        finally:
            if not self.connected and not self.close_lock.locked():
                with suppress(OSError):
                    await _settle_io(asyncio.create_task(self._close_port()))

    async def _close_port(self):
        async with self.serial_io_lock:
            if self.serial is None:
                return
            try:
                await asyncio.to_thread(self.serial.close)
            except OSError as exc:
                self.connection_state = "error"
                self.error = self.error or str(exc)
                self.note("serial_close_failed", str(exc))
                raise
            self.serial = None

    def fail(self, reason, *, source="connection", io_error=False, observed=None):
        if not self.connected:
            return
        self.connection_failure = {
            "connection_id": self.connection_id,
            "source": source,
            "kind": "serial_io" if io_error else "control_connection",
            "reason": reason,
            "at": utc_now(),
            "host_monotonic_ns": monotonic_ns(),
        }
        if observed:
            self.connection_failure.update(
                kind="identity_change", observed_device_id=observed[0], observed_boot_id=observed[1]
            )
        self.error = reason
        self.connection_state = "error"
        self.connected = False
        self.note("connection_lost", reason)
        self.active_operation = None
        for _, future in self.pending.values():
            if not future.done():
                future.set_exception(ValueError(reason))

    async def exercise_serial_framing(self, variant, on_record):
        if variant not in serial_framing.VARIANTS:
            raise ValueError("Unknown serial framing case")
        async with self.command_lock:
            if not self.connected or not self.identity or self.wire_profile != "node_control":
                raise ValueError("Framing cases require a compatible connected node")
            commands = [
                self._next_command("status.get")
                for _ in range(serial_framing.STATUS_COUNTS.get(variant, 1))
            ]
            batches = serial_framing.batches(variant, [v2.encode(cmd) for cmd in commands])
            start = 0
            replies = []
            for chunks, count in batches:
                selected = commands[start : start + count]
                for reply in await self._fixed_serial_exchange(chunks, selected, on_record):
                    if not reply.ok:
                        raise ValueError(f"{reply.error.code}: {reply.error.message}")
                    replies.append(reply)
                start += count
        result = replies[-1].result
        if variant == "split_every_boundary":
            checked = await asyncio.to_thread(serial_framing.exercise_decoder, replies[-1])
            on_record({"direction": "host_fixture", "framing_boundaries": checked})
        else:
            checked = None
        return result, checked

    def set_receive_observation_omission(self, run_id, on_omit):
        if self.rf_run_id != run_id or not run_id or self._receive_observation_omission:
            raise ValueError("Receive observation omission requires the exact owned radio run")
        self._receive_observation_omission = (run_id, on_omit)

    def clear_receive_observation_omission(self, run_id):
        if self._receive_observation_omission and self._receive_observation_omission[0] == run_id:
            self._receive_observation_omission = None

    def omit_matching_receive_observation(self, record):
        omission = self._receive_observation_omission
        if (
            omission is None
            or record.run_id != omission[0]
            or self.rf_run_id != omission[0]
            or record.name != "rx.frame"
            or record.data.frame_type != "data"
            or not record.data.crc_ok
        ):
            return False
        self._receive_observation_omission = None
        omission[1](record.model_dump())
        return True

    def configuration_probe_blocker(self):
        if not self.connected or not self.identity or not self.health:
            return "Configuration rejection needs a connected radio node"
        try:
            require_execution_compatible(
                self.identity.model_dump(),
                "config.set",
                self.health.capability_availability.model_dump(),
            )
        except ValueError as exc:
            return str(exc)
        return None

    async def exercise_configuration_rejection(self, on_record):
        async with self.command_lock:
            if blocker := self.configuration_probe_blocker():
                raise ValueError(blocker)
            args = run_protocol_v2.Configuration(
                radio=run_protocol_v2.Radio(), link=run_protocol_v2.Link()
            ).model_dump()
            # The procedure sends only this fixed, out-of-band frequency.
            args["radio"]["frequency_hz"] = 0
            command = self._next_command("config.set", args)
            [reply] = await self._fixed_serial_exchange([v2.encode(command)], [command], on_record)
        return reply

    async def exercise_prepare_limit(self, args, run_id, message_bytes, on_record):
        async with self.command_lock:
            if not self.connected or not self.identity or not self.health:
                raise ValueError("Resource refusal needs a compatible connected node")
            if not run_id or self.rf_run_id != run_id or self.health.state != "idle":
                raise ValueError("Resource refusal requires the probe's own idle session")
            availability = self.health.capability_availability
            require_execution_compatible(
                self.identity.model_dump(), "run.prepare", availability.model_dump()
            )
            limits = availability.resource_limits.get("execution_limits", {})
            limit = limits.get("max_message_bytes")
            if type(limit) is not int or not 1 <= limit <= 65536 or message_bytes != limit + 1:
                raise ValueError("The probe must be exactly one byte above the current node limit")
            payload = run_protocol_v2.Prepare.model_validate(args).model_dump()
            if payload["spec"]["source"] != "known_data":
                raise ValueError("Resource refusal uses only prepared known data")
            if self.health.security_ready != (payload["spec"]["security"] == "aes128_gcm"):
                raise ValueError("Resource refusal requires the selected owned security profile")
            payload["spec"]["message_bytes"] = message_bytes
            command = self._next_command("run.prepare", payload, run_id)
            [reply] = await self._fixed_serial_exchange([v2.encode(command)], [command], on_record)
            return reply

    async def _fixed_serial_exchange(self, chunks, commands, on_record):
        futures = [asyncio.get_running_loop().create_future() for _ in commands]
        for cmd, future in zip(commands, futures, strict=True):
            self.pending[cmd.command_id] = (cmd.command_seq, future)
        replies = []
        try:
            on_record(
                {
                    "direction": "host_fixture",
                    "serial_writes": [
                        {"bytes": len(chunk), "sha256": hashlib.sha256(chunk).hexdigest()}
                        for chunk in chunks
                    ],
                }
            )
            for cmd in commands:
                on_record({"direction": "host_to_node", "record": cmd.model_dump()})
            try:
                for chunk in chunks:
                    if await self.write_wire(chunk) != len(chunk):
                        raise ValueError("Incomplete serial procedure write")
                    if not chunk.endswith(b"\n"):
                        await asyncio.sleep(0.03)
            except (Exception, asyncio.CancelledError):
                # Interrupted multi-write input may leave the receiver inside a record.
                await self.close(release=False)
                raise
            async with asyncio.timeout(2):
                for command, future in zip(commands, futures, strict=True):
                    reply = await asyncio.shield(future)
                    data = reply.model_dump()
                    require_public_metadata(data)
                    on_record({"direction": "node_to_host", "record": data})
                    if reply.ok and command.name == "status.get":
                        self.accept_health(reply.result)
                    replies.append(reply)
        finally:
            for cmd, future in zip(commands, futures, strict=True):
                self.pending.pop(cmd.command_id, None)
                if future.done() and not future.cancelled():
                    future.exception()
                else:
                    future.cancel()
        return replies

    async def exercise_audio_rejection(self, variant, artifact_id, on_record):
        args = artifact_contract_v2.ArtifactReference(artifact_id=artifact_id).model_dump()
        async with self.command_lock:
            if not self.connected or not self.identity or not self.health:
                raise ValueError("Audio refusal needs an owned control connection")
            if variant == "oversized_capture":
                name = "audio.capture"
                limits = audio_contract_v2.require_capability(
                    self.identity.capabilities, self.health.capability_availability, name
                )
                args["sample_count"] = limits.max_samples + 1
            elif variant == "bad_chunk_crc":
                name = "artifact.put"
                require_artifact_compatible(
                    self.identity.model_dump(),
                    name,
                    self.health.capability_availability.model_dump(),
                )
                args.update(offset=0, data_b64="AA==", crc32="00000000")
            else:
                raise ValueError("Unknown local audio refusal case")
            command = self._next_command(name, args)
            [reply] = await self._fixed_serial_exchange([v2.encode(command)], [command], on_record)
            return reply

    async def exercise_reply_recovery(self, variant, on_record):
        if variant not in serial_replies.VARIANTS:
            raise ValueError("Unknown reply perturbation case")
        probe = serial_replies.ReplyProbe(variant, on_record)
        before = {result["operation_id"] for result in self.operation_results}
        accepted = None
        timed_out = False
        try:
            accepted = await self.request(
                "diag.run",
                {"kind": "memory_probe", "iterations": 1, "payload_bytes": 512},
                timeout=serial_replies.REPLY_TIMEOUT_S,
                retries=probe.retries,
                on_record=probe.record_exchange,
                _reply_probe=probe,
            )
        except ValueError as exc:
            if probe.retries or not str(exc).startswith("No v2 reply to diag.run;"):
                raise
            timed_out = True
        if not probe.first or not probe.first.ok:
            raise ValueError("The fixture did not observe an accepted diagnostic reply")
        operation = control_v2.AcceptedOperation.model_validate(probe.first.result)
        async with asyncio.timeout(2):
            while not any(
                r["operation_id"] == operation.operation_id for r in self.operation_results
            ):
                await asyncio.sleep(0.01)
        results = [r for r in self.operation_results if r["operation_id"] not in before]
        single_result = (
            len(results) == 1
            and results[0]["operation_id"] == operation.operation_id
            and results[0]["status"] == "completed"
            and results[0]["result"]["iterations_completed"] == 1
        )
        same_wire = (
            len(probe.write_sha256) == probe.retries + 1 and len(set(probe.write_sha256)) == 1
        )
        expected_reply = timed_out if probe.retries == 0 else accepted == probe.first.result
        passed = (
            single_result
            and same_wire
            and expected_reply
            and (variant != "delayed_reply" or probe.delivered_delayed)
        )
        return {
            "direction": "host_assessment",
            "reply_recovery": variant,
            "timed_out": timed_out,
            "delayed_reply_delivered": probe.delivered_delayed,
            "write_sha256": probe.write_sha256,
            "operation_id": operation.operation_id,
            "operation_results": results,
            "outcome": "pass" if passed else "fail",
        }

    async def exercise_stale_boot(self, on_record):
        async with self.command_lock:
            prior = self.previous_boot_binding
            current = self.last_boot_binding
            if not prior or not current or not self.identity or not self.connected:
                raise ValueError("Observe the same node on two boots before the stale-boot probe")
            if (
                self.identity.device_id != prior["device_id"]
                or self.identity.boot_id == prior["boot_id"]
                or current["connection_id"] != self.connection_id
            ):
                raise ValueError("The prior boot does not match the selected device transition")
            existing_operations = {r["operation_id"] for r in self.operation_results}
            command = self._next_command(
                "diag.run", {"kind": "memory_probe", "iterations": 1, "payload_bytes": 512}
            ).model_copy(update={"target_boot_id": prior["boot_id"]})
            [reply] = await self._fixed_serial_exchange([v2.encode(command)], [command], on_record)
        # Give the event reader time to record any unexpected one-iteration result.
        await asyncio.sleep(0.10)
        new_operations = [
            r["operation_id"]
            for r in self.operation_results
            if r["operation_id"] not in existing_operations
        ]
        passed = (
            not reply.ok
            and reply.error.code == "STALE_BOOT"
            and reply.error.field == "target_boot_id"
            and not new_operations
        )
        return {
            "direction": "host_assessment",
            "previous_boot": prior,
            "current_boot": current,
            "observed_error": reply.error.code if reply.error else None,
            "unexpected_operation_ids": new_operations,
            "outcome": "pass" if passed else "fail",
        }

    async def exercise_reply_conflict(self, on_record):
        async with self.command_lock:
            command = self._next_command("control.keepalive")
            [prior] = await self._fixed_serial_exchange([v2.encode(command)], [command], on_record)
            if not prior.ok:
                raise ValueError(f"Original keepalive failed: {prior.error.code}")
            changed = command.model_copy(update={"args": {"unrecognized_parameter": True}})
            [reply] = await self._fixed_serial_exchange([v2.encode(changed)], [changed], on_record)
        if reply.ok or reply.error.code != "COMMAND_CONFLICT":
            raise ValueError(
                "Reused command identity with changed bytes did not return COMMAND_CONFLICT"
            )

    async def exercise_competing_claim(self, on_record):
        async with self.command_lock:
            command = self._next_command("control.claim", {"node_role": self.role}).model_copy(
                update={"client_id": str(uuid4()), "command_seq": 1}
            )
            [reply] = await self._fixed_serial_exchange([v2.encode(command)], [command], on_record)
            if reply.ok:
                await self.close(release=False)
                raise ValueError("The competing client unexpectedly acquired ownership")
            if reply.error.code != "BUSY":
                raise ValueError(f"Unexpected competing claim reply: {reply.error.code}")

    async def exercise_health_silence(self, on_record):
        await self.request("status.get", on_record=on_record, timeout=0.75, retries=0)
        if self._health_probe is not None or self.last_health is None:
            raise ValueError("A fresh connection is required for the health-silence probe")
        self._health_probe = probe = {"suppressed_events": [], "unresponsive_at_age_s": None}
        started = self.last_health
        stale_age = None
        try:
            async with asyncio.timeout(7):
                while self.connected:
                    age = monotonic() - started
                    if stale_age is None and self.snapshot()["connection_state"] == "stale":
                        stale_age = age
                    await asyncio.sleep(0.025)
            disconnected_age = monotonic() - started
            expected_error = "Node health telemetry timed out; reconnect to recover"
            unresponsive_age = probe["unresponsive_at_age_s"]
            passed = (
                probe["suppressed_events"]
                and stale_age is not None
                and 3 < stale_age <= 3.5
                and unresponsive_age is not None
                and 5 < unresponsive_age <= disconnected_age <= 6.5
                and self.error == expected_error
            )
            return {
                "direction": "host_assessment",
                "health_silence": True,
                **probe,
                "stale_at_age_s": stale_age,
                "disconnected_at_age_s": disconnected_age,
                "connection_error": self.error,
                "outcome": "pass" if passed else "fail",
            }
        finally:
            self._health_probe = None
            if self.connected:
                try:
                    await self.request("status.get", timeout=0.75, retries=0)
                except (OSError, ValueError, TimeoutError):
                    await self.close(release=False)

    async def exercise_lease_recovery(self, on_record):
        if self.control_cycle_active or not self.identity or not self.connected:
            raise ValueError("A connected node with exclusive control is required")
        identity = (self.connection_id, self.identity.device_id, self.identity.boot_id)
        options = {"on_record": on_record, "timeout": 0.75, "retries": 0}
        self.control_cycle_active = True
        try:
            lease = await self.request("control.keepalive", **options)
            expiry = run_protocol_v2.Lease.model_validate(lease).lease_expires_us
            async with asyncio.timeout(7):
                while self.connected:
                    observed = self.health
                    if observed.uptime_us >= expiry and observed.node_role is None:
                        break
                    await asyncio.sleep(0.025)
                else:
                    raise ValueError("Connection closed before lease expiry was observed")
            if observed.state != "idle" or observed.run_id or observed.operation_id:
                raise ValueError("Lease expiry did not leave the node idle")
            on_record(
                {
                    "direction": "host_assessment",
                    "lease_expires_us": expiry,
                    "expired_health": observed.model_dump(),
                    "observed_after_us": observed.uptime_us - expiry,
                }
            )
            try:
                await self.request("status.get", **options)
            except ValueError as exc:
                if not str(exc).startswith("NOT_OWNER:"):
                    raise
            else:
                raise ValueError("The expired claim remained usable")
            await self.request("control.claim", {"node_role": self.role}, **options)
        except (Exception, asyncio.CancelledError):
            await self._recover_control_after_probe(identity)
            raise
        finally:
            self.control_cycle_active = False

    async def _recover_control_after_probe(self, identity):
        if (
            self.connected
            and self.identity
            and (self.connection_id, self.identity.device_id, self.identity.boot_id) == identity
        ):
            try:
                await self.request(
                    "control.claim", {"node_role": self.role}, timeout=0.5, retries=0
                )
            except (OSError, ValueError, TimeoutError):
                await self.close(release=False)

    async def exercise_control_cycle(self, on_record):
        if self.control_cycle_active or not self.identity or not self.connected:
            raise ValueError("A connected node with exclusive control is required")
        identity = (self.connection_id, self.identity.device_id, self.identity.boot_id)
        options = {"on_record": on_record, "timeout": 0.75, "retries": 0}
        self.control_cycle_active = True
        try:
            hello = v2.Hello.model_validate(await self.request("hello", **options))
            require_control_compatible(hello.model_dump())
            if (hello.device_id, hello.boot_id) != identity[1:]:
                raise ValueError("Node identity changed during the control cycle")
            before = await self.request("status.get", **options)
            if before["node_role"] != self.role or before["state"] != "idle":
                raise ValueError("Control cycle requires an owned idle node")
            await self.request("control.keepalive", **options)
            await self.request("control.release", **options)
            try:
                await self.request("status.get", **options)
            except ValueError as exc:
                if not str(exc).startswith("NOT_OWNER:"):
                    raise
            else:
                raise ValueError("Status unexpectedly remained available to the released client")
            await self.request("control.claim", {"node_role": self.role}, **options)
            after = await self.request("status.get", **options)
            if (
                not self.identity
                or (self.connection_id, self.identity.device_id, self.identity.boot_id) != identity
                or after["node_role"] != self.role
                or after["state"] != "idle"
                or after["uptime_us"] <= before["uptime_us"]
                or after["telemetry_drops"] != before["telemetry_drops"]
            ):
                raise ValueError("Control cycle did not restore the same healthy idle node")
        except (Exception, asyncio.CancelledError):
            await self._recover_control_after_probe(identity)
            raise
        finally:
            self.control_cycle_active = False

    async def keepalive_loop(self):
        try:
            while self.connected:
                await asyncio.sleep(1)
                if self.control_cycle_active:
                    continue
                age = monotonic() - self.last_health if self.last_health is not None else None
                if health_freshness(age) == "unresponsive":
                    if self._health_probe is not None:
                        self._health_probe["unresponsive_at_age_s"] = age
                    raise ValueError("Node health telemetry timed out; reconnect to recover")
                await self.request("control.keepalive")
        except (OSError, ValueError) as exc:
            self.fail(str(exc), source="keepalive")

    async def close(self, release=True):
        async with self.close_lock:
            await _settle_io(asyncio.create_task(self._disconnect(release)))

    async def _disconnect(self, release):
        if release and self.connected and self.identity:
            if self.rf_run_id:
                with suppress(OSError, ValueError):
                    await self.request(
                        "run.stop",
                        {"reason": "host_shutdown"},
                        run_id=self.rf_run_id,
                        timeout=0.5,
                        retries=0,
                    )
                with suppress(OSError, ValueError):
                    await self.request(
                        "session.close", run_id=self.rf_run_id, timeout=0.5, retries=0
                    )
            if self.active_operation:
                with suppress(OSError, ValueError):
                    await self.request(
                        "operation.stop",
                        {"operation_id": self.active_operation["operation_id"]},
                        timeout=0.5,
                        retries=0,
                    )
            with suppress(OSError, ValueError):
                await self.request("control.release", timeout=0.5, retries=0)
        self.connected = False
        for task in self.tasks:
            task.cancel()
        for task in self.tasks:
            with suppress(asyncio.CancelledError):
                await task
        self.tasks.clear()
        self.pending.clear()
        self.active_operation = None
        await self._close_port()
        self.connection_state = "disconnected"
