"""Install a reviewed ESP32 clock source on the existing paired physical owner."""

import hashlib
import json
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from time import monotonic, monotonic_ns
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import Field

from . import clock_analysis as clock
from .clock_rf_evidence import radio_clock_context
from .experiments_v2 import SHA256
from .models import StrictModel
from .time02_acquisition import MAX_INSTRUMENT_BYTES, _canonical
from .time02_clock_bootstrap_v1 import (
    MAX_CAPTURE_US,
    PEER_TTL_US,
    ClockPeerArgs,
    ClockPeerResult,
    ClockPrepareArgs,
    ClockPrepareResult,
)
from .time02_clock_load_v1 import (
    CALLS_PER_BATCH,
    MAX_BATCHES,
    MAX_LATE_US,
    PAYLOAD_BYTES,
    PERIOD_US,
    ClockLoadPage,
    ClockLoadProfile,
    ClockLoadResult,
    profile_digest,
)
from .time02_clock_load_v1 import (
    COMMANDS as LOAD_COMMANDS,
)
from .time02_clock_load_v1 import (
    PAGE_LIMIT as LOAD_PAGE_LIMIT,
)
from .time02_clock_load_v1 import (
    PROFILE as LOAD_PROFILE,
)
from .time02_live_adapter import COMMANDS, ClockAcquisitionError, Time02LiveCapture
from .time02_supervisor import BenchReview, Time02Supervisor, case_sha256, preparation_sha256
from .v2 import Command, Identifier, Reply, unique_object

_MAX_DEPLOYMENT_BYTES = 1_048_576
_MAX_SETUP_PREFIX_BYTES = 131_072
_MAX_REVIEWED_SOURCE_BYTES = 16 * 1_048_576


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _bounded_read(path, maximum):
    with path.open("rb") as stream:
        raw = stream.read(maximum + 1)
    if not 0 < len(raw) <= maximum:
        raise ValueError("Clock source is empty or exceeds its size limit")
    return raw


class _Source(StrictModel):
    path: str = Field(min_length=1, max_length=1024)
    sha256: SHA256

    def read(self, directory):
        relative = Path(self.path)
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("Clock source path must be relative to the reviewed installation")
        raw = _bounded_read(directory / relative, MAX_INSTRUMENT_BYTES)
        if _sha(raw) != self.sha256:
            raise ValueError("Clock source differs from the reviewed digest")
        return raw


class _NodeReview(StrictModel):
    device_id: Identifier
    firmware_build_id: SHA256
    board_manifest_hash: SHA256
    preset_sha256: SHA256
    input_gpio: Annotated[int, Field(ge=0, le=48)]
    source_gpio: Annotated[int, Field(ge=0, le=48)]


class _CaseReview(StrictModel):
    case_sha256: SHA256
    nodes: dict[Literal["A", "B"], _NodeReview]
    wiring: _Source
    instrument: _Source
    load: _Source | None = None
    skew_us: Annotated[int, Field(ge=0, le=clock.MAX_UNCERTAINTY_US)]
    drift_ppm: Annotated[int, Field(ge=0, le=100_000)]
    pulse_interval_tolerance_us: Annotated[int, Field(ge=1, lt=50_000)]


class _Installation(StrictModel):
    format: Literal["esp32_reviewed_clock_installation_v1"]
    reviews: list[_CaseReview] = Field(min_length=1, max_length=256)


@dataclass(frozen=True)
class _ReviewedSources:
    review: _CaseReview
    wiring: bytes
    instrument: bytes
    load: bytes | None


def _parse_record(value, model):
    try:
        result = model.model_validate(value)
        if _canonical(result.model_dump(mode="json")) != _canonical(value):
            raise ValueError
    except (TypeError, ValueError):
        raise ClockAcquisitionError("invalid_original_clock_bootstrap_exchange") from None
    return result


def _verify_exchange(capture, role, name, args, result, exchange):
    try:
        cmd = _parse_record(exchange["host_to_node"], Command)
        reply = _parse_record(exchange["node_to_host"], Reply)
    except KeyError:
        raise ClockAcquisitionError("missing_original_clock_bootstrap_exchange") from None
    binding = capture.bindings[role]
    if (
        (cmd.client_id, cmd.name, cmd.target_boot_id, cmd.run_id)
        != (capture.prepared[role].owner_id, name, binding["boot_id"], capture.context.run_id)
        or _canonical(cmd.args) != _canonical(args)
        or (reply.command_id, reply.command_seq) != (cmd.command_id, cmd.command_seq)
        or (reply.device_id, reply.boot_id) != (binding["device_id"], binding["boot_id"])
        or not reply.ok
        or _canonical(reply.result) != _canonical(result)
    ):
        raise ClockAcquisitionError("unowned_or_uncorrelated_clock_bootstrap_exchange")
    return cmd, reply


class _Bootstrap:
    def __init__(self, provider, sources, session_receipts):
        self.provider = provider
        self.sources = sources
        self.session_receipts = session_receipts
        self.schema = provider.bootstrap_schema_sha256
        self._exchanges = {}

    def supplement(self, node, role):
        return self.provider._check_clock_description(
            node, role, self.sources, loaded=self.sources.load is not None
        )

    def snapshot(self):
        return {"schema_sha256": self.schema, "exchanges": deepcopy(self._exchanges)}

    async def _request(self, capture, role, name, args, *, retained=None, stopping=False):
        binding = capture.bindings[role]
        capture._current(role, stopping=stopping)
        exchange = {}

        def read_original(entry):
            direction = entry["direction"]
            if direction in exchange or direction not in {"host_to_node", "node_to_host"}:
                raise ClockAcquisitionError("clock_bootstrap_exchange_not_unique")
            exchange[direction] = deepcopy(entry["record"])

        result = await capture.adapter.request(
            binding,
            name,
            args,
            run_id=capture.context.run_id,
            on_record=read_original,
            timeout=0.5,
            retries=0,
        )
        capture._current(role, stopping=stopping)
        cmd, reply = _verify_exchange(capture, role, name, args, result, exchange)
        if not (
            capture._last_uptime.get(role, 0) <= reply.uptime_us
            and (stopping or reply.uptime_us < capture.prepared[role].deadline_local_us)
        ):
            raise ClockAcquisitionError("clock_bootstrap_reply_outside_epoch")
        capture._last_uptime[role] = reply.uptime_us
        original = {
            "command_sha256": _sha(_canonical(cmd.model_dump())),
            "reply": reply.model_dump(),
        }
        if retained is None:
            self._exchanges[name + ":" + role] = original
        else:
            retained.append(original)
        return result, reply.uptime_us

    async def prepare(self, capture):
        for role in "BA":
            expected = ClockPrepareArgs.model_validate({"epoch": capture._epoch(role)})
            raw, _ = await self._request(capture, role, "clock.prepare", expected.model_dump())
            result = ClockPrepareResult.model_validate(raw)
            if result.epoch != expected.epoch:
                raise ClockAcquisitionError("clock_bootstrap_prepared_epoch_mismatch")

    async def authorize_peer(self, capture, receipt, exchange, observed_ns):
        args = {"calibration_id": capture.capture.calibration_id}
        cmd, reply = _verify_exchange(capture, "B", "clock.receipt", args, receipt, exchange)
        capture._current("B")
        if not 0 <= monotonic_ns() - observed_ns < PEER_TTL_US * 1_000:
            raise ClockAcquisitionError("peer_clock_arm_receipt_stale")
        peer = ClockPeerArgs.model_validate({"receipt": receipt, "peer_client_id": cmd.client_id})
        self._exchanges["clock.receipt:B"] = {
            "command_sha256": _sha(_canonical(cmd.model_dump())),
            "reply": reply.model_dump(),
        }
        raw, tick = await self._request(capture, "A", "clock.peer", peer.model_dump())
        result = ClockPeerResult.model_validate(raw)
        capture._current("B")
        if (
            result.calibration_id != capture.capture.calibration_id
            or result.peer_capture_id != capture.capture.b.identity.capture_id
            or not tick < result.expires_local_us <= tick + PEER_TTL_US
            or monotonic_ns() - observed_ns >= PEER_TTL_US * 1_000
        ):
            raise ClockAcquisitionError("peer_clock_arm_authority_changed")


class _ProductionLoad:
    """Read the fixed PSA workload's direct, role-local batches under the prepared owner."""

    def __init__(self, profile_sha256):
        self.profile_sha256 = profile_sha256
        self._attempted = set()
        self._started = {}
        self._batches = {"A": [], "B": []}
        self._original = {"A": [], "B": []}
        self._terminal = {}
        self._next_poll = 0.0

    def snapshot(self):
        return {
            "profile_sha256": self.profile_sha256,
            "started_local_us": dict(self._started),
            "terminal_reports": deepcopy(self._terminal),
            "original_exchanges": deepcopy(self._original),
        }

    async def _request(self, capture, role, name, extra=None, *, stopping=False):
        args = {
            "calibration_id": capture.capture.calibration_id,
            "profile_sha256": self.profile_sha256,
            **(extra or {}),
        }
        records = self._original[role]
        if len(records) >= 900:
            raise ClockAcquisitionError("representative_load_exchange_limit")
        raw, tick = await capture.bootstrap._request(
            capture,
            role,
            name,
            args,
            retained=records,
            stopping=stopping,
        )
        model = ClockLoadPage if name == "clock.load.page" else ClockLoadResult
        result = model.model_validate(raw)
        report = result.report
        if (
            result.calibration_id != args["calibration_id"]
            or result.profile_sha256 != self.profile_sha256
            or report.deadline_local_us != capture.prepared[role].deadline_local_us
            or report.started_local_us > tick
            or report.started_local_us >= report.deadline_local_us
            or report.checked_calls != report.recorded * CALLS_PER_BATCH
            or (report.state == "running") != (report.terminal_local_us is None)
            or (
                report.terminal_local_us is not None
                and not report.started_local_us <= report.terminal_local_us <= tick
            )
            or report.cleanup_pending
        ):
            raise ClockAcquisitionError("representative_load_progress_mismatch")
        if role in self._started and report.started_local_us != self._started[role]:
            raise ClockAcquisitionError("representative_load_epoch_changed")
        return result, tick

    async def start(self, capture):
        for role in ("B", "A"):
            self._attempted.add(role)
            result, _ = await self._request(capture, role, "clock.load.start")
            if result.report.state != "running" or result.report.recorded:
                raise ClockAcquisitionError("representative_load_start_unconfirmed")
            self._started[role] = result.report.started_local_us

    async def _page(self, capture, role, *, stopping=False):
        batches = self._batches[role]
        first = len(batches)
        result, tick = await self._request(
            capture,
            role,
            "clock.load.page",
            {"first_index": first, "limit": LOAD_PAGE_LIMIT},
            stopping=stopping,
        )
        if (
            result.first_index != first
            or result.next_index != first + len(result.batches)
            or not result.next_index <= result.report.recorded <= MAX_BATCHES
        ):
            raise ClockAcquisitionError("representative_load_progress_discontinuous")
        start = self._started.setdefault(role, result.report.started_local_us)
        for index, batch in enumerate(result.batches, first):
            expected = start + index * PERIOD_US
            if (
                batch.index != index
                or batch.scheduled_local_us != expected
                or not expected <= batch.started_local_us <= expected + MAX_LATE_US
                or not batch.started_local_us <= batch.finished_local_us <= tick
                or batch.finished_local_us >= expected + PERIOD_US
            ):
                raise ClockAcquisitionError("representative_load_batch_outside_declared_period")
            batches.append(batch)
        if not stopping and result.report.state != "running":
            raise ClockAcquisitionError("representative_load_ended_early")
        return result

    async def poll(self, capture):
        current = monotonic()
        if current >= self._next_poll:
            self._next_poll = current + 0.16
            for role in ("A", "B"):
                await self._page(capture, role)

    async def stop(self, capture):
        cleanup = {}
        for role in ("A", "B"):
            if role not in self._attempted:
                continue
            try:
                result, _ = await self._request(capture, role, "clock.load.stop", stopping=True)
                terminal = result.report
                if terminal.state not in {"stopped", "failed"}:
                    raise ClockAcquisitionError("representative_load_stop_unconfirmed")
                self._terminal[role] = terminal.model_dump()
                for _ in range(4):
                    if len(self._batches[role]) == terminal.recorded:
                        break
                    drained = await self._page(capture, role, stopping=True)
                    if drained.report != terminal:
                        raise ClockAcquisitionError("representative_load_terminal_report_changed")
                if len(self._batches[role]) != terminal.recorded:
                    raise ClockAcquisitionError("representative_load_terminal_progress_incomplete")
                cleanup[role] = {"confirmed": True, "state": terminal.state}
            except (OSError, ValueError, TimeoutError) as exc:
                cleanup[role] = {"confirmed": False, "reason": str(exc)}
        return {"confirmed": all(row["confirmed"] for row in cleanup.values()), "roles": cleanup}

    def audit(self, capture, observations):
        """A matching batch is required in the declared period of every endpoint or pulse."""
        missing = {}
        for role in ("A", "B"):
            terminal = self._terminal.get(role)
            if not terminal or terminal["state"] != "stopped":
                missing[role] = {"reason": "representative_load_terminal_unavailable"}
                continue
            ticks = [edge.local_us for edge in capture._collector._captures[role].edges]
            for obs in observations:
                if obs.sender_role == role:
                    ticks.append(obs.tx_command_us)
                else:
                    ticks.append(obs.rx_done_us)
                    if obs.application_accept_us is not None:
                        ticks.append(obs.application_accept_us)
            start = self._started[role]
            terminal_us = terminal["terminal_local_us"]
            uncovered = [
                tick
                for tick in ticks
                if not start <= tick <= terminal_us
                or (tick - start) // PERIOD_US >= len(self._batches[role])
            ]
            if uncovered:
                missing[role] = {"uncovered_ticks_us": uncovered}
        evidence = self.snapshot()
        return {
            "verified": not missing,
            "profile_sha256": self.profile_sha256,
            "recorded_batches": {role: len(batches) for role, batches in self._batches.items()},
            "original_exchanges_sha256": _sha(_canonical(evidence["original_exchanges"])),
            "exclusions": missing,
        }


def _setup_receipts(radio, record):
    """Read the saved public setup exchanges from the original protected radio child."""
    receipts = {"A": [], "B": []}
    size = record["wire_bytes"]
    if type(size) is not int or size <= 0:
        raise ValueError("Original protected owner wire prefix is unavailable")
    with radio.content(record["id"], "wire").open("rb") as stream:
        raw = stream.read(min(size, _MAX_SETUP_PREFIX_BYTES))
    for line in raw.splitlines(keepends=True):
        if not line.endswith(b"\n"):
            break
        row = json.loads(line, object_pairs_hook=unique_object)
        role, entry = row["role"], row["record"]
        if entry.get("kind") in {"session.setup", "session.setup.result"}:
            receipts[role].append({"direction": row["direction"], "record": entry})
        if all(
            rows and rows[-1]["record"]["kind"] == "session.setup.result"
            for rows in receipts.values()
        ):
            return _canonical(receipts)
    raise ValueError("Original paired protected setup receipts are unavailable")


class ESP32ClockProvider:
    """Trusted local deployment of approved pins, instrument bounds and exact case policies."""

    def __init__(
        self,
        adapter,
        radio,
        path,
        *,
        bootstrap_schema_sha256,
        clock_schema_sha256,
        load_schema_sha256=None,
    ):
        self.adapter = adapter
        self.radio = radio
        self.bootstrap_schema_sha256 = bootstrap_schema_sha256
        self.clock_schema_sha256 = clock_schema_sha256
        self.load_schema_sha256 = load_schema_sha256
        path = Path(path)
        raw = _bounded_read(path, _MAX_DEPLOYMENT_BYTES)
        installation = _Installation.model_validate(
            json.loads(raw, object_pairs_hook=unique_object)
        )
        self._sources = {}
        originals = {}
        source_bytes = 0

        def source_bytes_for(source):
            nonlocal source_bytes
            key = (source.path, source.sha256)
            if key not in originals:
                raw_source = source.read(path.parent)
                source_bytes += len(raw_source)
                if source_bytes > _MAX_REVIEWED_SOURCE_BYTES:
                    raise ValueError("Clock installation exceeds its total source size limit")
                originals[key] = raw_source
            return originals[key]

        for review in installation.reviews:
            if (
                review.case_sha256 in self._sources
                or set(review.nodes) != {"A", "B"}
                or review.nodes["A"].device_id == review.nodes["B"].device_id
                or any(node.input_gpio == node.source_gpio for node in review.nodes.values())
            ):
                raise ValueError(
                    "Clock installation requires distinct reviewed case and pin bindings"
                )
            self._sources[review.case_sha256] = _ReviewedSources(
                review,
                source_bytes_for(review.wiring),
                source_bytes_for(review.instrument),
                source_bytes_for(review.load) if review.load else None,
            )

    def _check_clock_description(self, node, role, sources, *, loaded):
        approved = sources.review.nodes[role]
        expected = {
            "profile": "time02_clock_bootstrap_v1",
            "schema_sha256": self.bootstrap_schema_sha256,
            "commands": ["clock.prepare", "clock.peer"],
            "capture_method": "isr_timestamp",
            "input_gpio": approved.input_gpio,
            "source_gpio": approved.source_gpio,
            "pulse_interval_tolerance_us": sources.review.pulse_interval_tolerance_us,
            "preset_sha256": approved.preset_sha256,
            "max_capture_us": MAX_CAPTURE_US,
            "peer_ttl_us": PEER_TTL_US,
        }
        try:
            description = node.clock_description()
            if description is None:
                raise ValueError
            bootstrap = description.bootstrap
            clock_profile = description.clock
            if (
                bootstrap.model_dump(mode="json") != expected
                or clock_profile.schema_sha256 != self.clock_schema_sha256
                or tuple(clock_profile.commands) != COMMANDS
                or clock_profile.activation_receipt_version != 1
                or node.identity.capabilities.timestamp_resolution_us != 1
                or node.health.capability_availability.timestamp_resolution_us != 1
            ):
                raise ValueError
            if loaded:
                load = description.load
                if (
                    load is None
                    or load.schema_sha256 != self.load_schema_sha256
                    or tuple(load.commands) != LOAD_COMMANDS
                    or (load.period_us, load.maximum_lateness_us, load.payload_bytes)
                    != (PERIOD_US, MAX_LATE_US, PAYLOAD_BYTES)
                ):
                    raise ValueError
        except (AttributeError, ValueError):
            raise ValueError(
                f"Node {role} clock capabilities differ from the reviewed preset"
            ) from None
        return clock_profile

    def _current_reviewed(self, case, bindings):
        sources = self._sources.get(case_sha256(case))
        if sources is None or set(bindings) != {"A", "B"}:
            raise ValueError("Clock case has no reviewed wiring and instrument installation")
        loaded = case.get("condition") == "loaded"
        if loaded:
            declared = case.get("load_profile")
            if (
                case.get("group") != "C2"
                or not self.load_schema_sha256
                or sources.load is None
                or declared
                != {
                    "kind": "processing",
                    "profile_id": LOAD_PROFILE,
                    "profile_sha256": profile_digest(),
                }
            ):
                raise ValueError("TIME-02 representative processing load has no reviewed profile")
            review_profile = json.loads(sources.load, object_pairs_hook=unique_object)
            _parse_record(review_profile, ClockLoadProfile)
            if _sha(_canonical(review_profile)) != profile_digest():
                raise ValueError("TIME-02 processing profile differs from the defined workload")
        elif sources.load is not None:
            raise ValueError("Unloaded clock case has a representative load review")
        nodes = {}
        for role, binding in bindings.items():
            node = self.adapter.current(binding)
            identity, health = node.identity, node.health
            approved = sources.review.nodes[role]
            if (
                node.wire_profile != "node_control"
                or getattr(identity, "provenance", None) != "hardware"
                or health is None
                or node.last_health is None
                or not 0 <= monotonic() - node.last_health <= 3
                or health.state == "faulted"
                or (identity.device_id, identity.firmware_build_id, identity.board_manifest_hash)
                != (approved.device_id, approved.firmware_build_id, approved.board_manifest_hash)
            ):
                raise ValueError(f"Node {role} differs from the approved clock build or connection")
            self._check_clock_description(node, role, sources, loaded=loaded)
            nodes[role] = node
        return sources, nodes

    def check_preparation(self, case, bindings):
        self._current_reviewed(case, bindings)

    def check_representative_load(self, case, bindings):
        if case.get("condition") != "loaded":
            raise ValueError("TIME-02 processing load requires a loaded case")
        self._current_reviewed(case, bindings)

    def _prepare(self, case, record, *, previous, read_observer, work):
        bindings = record["physical_bindings"]
        sources, nodes = self._current_reviewed(case, bindings)
        context = radio_clock_context(record)
        if any(node.rf_run_id != context.run_id for node in nodes.values()):
            raise ValueError("Clock preparation requires the original paired protected child")
        if previous is None:
            peer = _setup_receipts(self.radio, record)
        else:
            if not isinstance(previous.bootstrap, _Bootstrap) or previous.context != context:
                raise ValueError("Recovery lacks the original reviewed paired owner receipts")
            peer = previous.bootstrap.session_receipts
        evidence = {
            "calibration_id": str(uuid4()),
            "pulse_interval_tolerance_us": sources.review.pulse_interval_tolerance_us,
            "capture_bounds": {
                "evidence_sha256": sources.review.instrument.sha256,
                "skew_us": sources.review.skew_us,
                "drift_ppm": sources.review.drift_ppm,
            },
        }
        prepared = {}
        for role, node in nodes.items():
            binding = bindings[role]
            evidence[role.lower()] = {
                "identity": {
                    "device_id": binding["device_id"],
                    "boot_id": binding["boot_id"],
                    "capture_id": str(uuid4()),
                },
                "quantum_us": 1,
                "edges": [],
            }
            prepared[role] = {
                "connection_id": binding["connection_id"],
                "owner_id": node.client_id,
                "config_revision": node.health.config_revision,
                "deadline_local_us": node.health.uptime_us + MAX_CAPTURE_US,
                "capture_method": "isr_timestamp",
            }
        capture = Time02LiveCapture(
            self.adapter,
            context,
            evidence,
            prepared,
            sources.instrument,
            previous=previous,
            expected_schema_sha256=self.clock_schema_sha256,
            bootstrap=_Bootstrap(self, sources, peer),
            representative_load=_ProductionLoad(profile_digest()) if sources.load else None,
        )
        review = BenchReview(
            case_sha256=sources.review.case_sha256,
            preparation_sha256=preparation_sha256(capture),
            board_wiring_sha256=sources.review.wiring.sha256,
            peer_ownership_sha256=_sha(peer),
            instrument_sha256=sources.review.instrument.sha256,
            applied_load_sha256=_sha(sources.load) if sources.load else None,
        )
        return Time02Supervisor(
            capture,
            review=review,
            board_wiring=sources.wiring,
            peer_ownership=peer,
            read_observer=read_observer,
            work=work,
            applied_load=sources.load,
        )

    def prepare(self, case, record, *, read_observer, work):
        return self._prepare(case, record, previous=None, read_observer=read_observer, work=work)

    def prepare_recovery(self, case, record, *, previous, read_observer, work):
        return self._prepare(
            case, record, previous=previous, read_observer=read_observer, work=work
        )
