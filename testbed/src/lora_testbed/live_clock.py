"""Host-side collection of attributed node-clock records. Transport and pin setup are separate."""

import hashlib
import json
from bisect import bisect_right
from copy import deepcopy
from typing import Literal

from pydantic import TypeAdapter

from . import clock_analysis as clock
from .control_v2 import UUID
from .experiments_v2 import SHA256
from .models import StrictModel
from .rf_events_v2 import SessionID
from .v2 import Counter, Identifier

Role = Literal["A", "B"]
_NODE_TIME = TypeAdapter(Counter)
_REASON = TypeAdapter(Identifier)


class ClockContext(StrictModel):
    run_id: UUID
    session_id: SessionID
    configuration_sha256: SHA256


class VoiceClock(clock.ClockIdentity):
    # A local audio operation can have a node clock even without pulse capture.
    capture_id: UUID | None = None


class VoicePhase(StrictModel):
    clock: VoiceClock
    operation_id: UUID
    artifact_sha256: SHA256
    local_us: Counter


class VoiceObservation(StrictModel):
    clip_id: Identifier
    sender_role: Role
    capture_start: VoicePhase | None = None
    playback_completion: VoicePhase | None = None


class LiveClockCollector:
    """One serialized capture epoch, bounded to the offline evidence and observation limits.

    Supply empty captures with both arming identities and timer resolutions. Feed actual
    node-local edges (the firmware starts at index zero) and explicit loss/stop notifications.
    A mapping is available only after both streams have supplied a full valid window.
    """

    def __init__(self, context: ClockContext, calibration: clock.ClockEvidence):
        self._context = ClockContext.model_validate(context).model_copy(deep=True)
        self._evidence = clock.ClockEvidence.model_validate(calibration).model_copy(deep=True)
        a, b = self._evidence.a, self._evidence.b
        if a.edges or b.edges or self._evidence.observations:
            raise ValueError("A new capture requires empty edge and observation lists")
        if a.identity.device_id == b.identity.device_id:
            raise ValueError("Capture requires distinct devices")
        self._captures = {"A": a, "B": b}
        self._updates = {"A": [], "B": []}
        self._windows = []
        self._coverage_gaps = []
        self._rows = []
        self._failure = None

    @property
    def state(self):
        if self._failure:
            return "expired" if self._failure["reason"] == "calibration_expired" else "invalid"
        if len(self._evidence.a.edges) != len(self._evidence.b.edges):
            return "waiting_for_pair"
        return "ready" if self._windows else "collecting"

    def _fail(self, reason, **record):
        if self._failure is None:
            self._failure = {"reason": reason, **record}
        return self.state

    def invalidate(self, reason: Identifier):
        """Record the first reported device, capture, configuration or transport failure."""
        return self._fail(_REASON.validate_python(reason, strict=True))

    def recapture(self, context, calibration):
        """Start a distinct epoch and keep the previous collector available for archival."""
        new = LiveClockCollector(context, calibration)
        if self._evidence.calibration_id == new._evidence.calibration_id:
            raise ValueError("Recapture requires a fresh calibration ID")
        failure = self._failure or {}
        for role, previous in self._captures.items():
            old_id = previous.identity
            new_id = new._captures[role].identity
            if old_id.capture_id == new_id.capture_id:
                raise ValueError("Recapture requires fresh capture IDs on both roles")
            same_boot = (old_id.device_id, old_id.boot_id) == (new_id.device_id, new_id.boot_id)
            if not same_boot and self._context.session_id == new._context.session_id:
                raise ValueError("A device or boot change requires a fresh RF session")
            if same_boot and failure.get("role") == role and "identity" in failure:
                observed = failure["identity"]
                if (
                    failure["reason"] == "device_boot_or_capture_changed"
                    and observed["device_id"] == old_id.device_id
                    and observed["boot_id"] != old_id.boot_id
                ):
                    raise ValueError("Recapture cannot reuse the boot retired by a reset")
        self.invalidate("capture_replaced")
        return new

    def _attribution(self, context, role, identity):
        if role not in self._captures:
            raise ValueError("Clock role must be A or B")
        if ClockContext.model_validate(context) != self._context:
            return "run_session_or_configuration_changed"
        if clock.ClockIdentity.model_validate(identity) != self._captures[role].identity:
            return "device_boot_or_capture_changed"
        return None

    def add_edge(self, context, role: Role, identity: clock.ClockIdentity, edge: clock.Edge):
        if self._failure:
            return self.state
        issue = self._attribution(context, role, identity)
        edge = clock.Edge.model_validate(edge).model_copy(deep=True)
        edges = self._captures[role].edges
        if issue is None:
            if len(edges) == clock.MAX_CAPTURE_EDGES:
                issue = "capture_edge_limit"
            elif not edges and edge.index != 0:
                issue = "missing_duplicate_or_reordered_pulse"
            elif edges:
                issue = clock.edge_problem(
                    edges[-1], edge, self._evidence.pulse_interval_tolerance_us
                )
        if issue:
            return self._fail(
                issue,
                role=role,
                context=ClockContext.model_validate(context).model_dump(),
                identity=clock.ClockIdentity.model_validate(identity).model_dump(),
                edge=edge.model_dump(),
            )
        edges.append(edge)
        paired = min(len(self._evidence.a.edges), len(self._evidence.b.edges))
        if paired >= clock.EXPECTED_PULSES and paired - clock.EXPECTED_PULSES == len(self._windows):
            end = paired - 1
            fit = clock.fit_window(self._evidence, end)
            if self._windows:
                previous = self._windows[-1][0]
                # Check through the last A-clock tick before the new update. Two individually
                # good endpoints can still straddle a period outside the uncertainty budget.
                coverage = clock.mapping_quality(
                    self._evidence, previous, self._evidence.a.edges[end].local_us - 1
                )
                if coverage["reason"]:
                    self._coverage_gaps.append(
                        {
                            **coverage,
                            "next_update_pulse_index": fit[0]["last_pulse_index"],
                            "prior_update_pulse_index": previous["last_pulse_index"],
                        }
                    )
            self._windows.append(fit)
            for name, capture in self._captures.items():
                self._updates[name].append(capture.edges[end].local_us)
            if fit[3]:
                return self._fail(fit[3], last_pulse_index=fit[0]["last_pulse_index"])
        return self.state

    def expire_if_stale(self, context, role: Role, identity, local_us):
        """Check elapsed time from a current reading of the named node clock."""
        if self._failure:
            return self.state
        issue = self._attribution(context, role, identity)
        local_us = _NODE_TIME.validate_python(local_us, strict=True)
        if issue:
            return self._fail(
                issue,
                role=role,
                local_us=local_us,
                context=ClockContext.model_validate(context).model_dump(),
                identity=clock.ClockIdentity.model_validate(identity).model_dump(),
            )
        if self._windows:
            mapping, scale, offset, _ = self._windows[-1]
            if local_us < self._updates[role][-1]:
                raise ValueError("Current node time precedes the latest capture update")
            now = clock.reference_time(role, local_us, scale, offset)
            quality = clock.mapping_quality(
                self._evidence, mapping, max(now, mapping["reference_update_us"])
            )
            if quality["reason"]:
                return self._fail(**quality, role=role, local_us=local_us)
        return self.state

    def _projection_issue(self, context, times):
        if len(self._rows) >= clock.MAX_OBSERVATIONS:
            raise ValueError("Clock observation limit reached")
        if ClockContext.model_validate(context) != self._context:
            return "run_session_or_configuration_changed"
        if self._failure:
            return self._failure["reason"]
        if self.state == "waiting_for_pair":
            paired = min(len(capture.edges) for capture in self._captures.values())
            for role, local_us in times:
                edges = self._captures[role].edges
                if len(edges) > paired:
                    boundary = edges[paired].local_us
                elif paired:
                    # Only the peer has delivered the next edge. Use the earliest next
                    # locally admissible tick until this reader confirms its actual edge.
                    boundary = edges[-1].local_us + (
                        clock.INTERVAL_US - self._evidence.pulse_interval_tolerance_us
                    )
                else:
                    return "unpaired_capture_edges"
                if local_us >= boundary:
                    return "unpaired_capture_edges"
        if not self._windows:
            return "incorrect_pulse_count"
        return None

    def _retain(self, kind, context, observation, result):
        row = {
            "kind": kind,
            "calibration_id": self._evidence.calibration_id,
            "context": ClockContext.model_validate(context).model_dump(),
            "raw": observation.model_dump(),
            **result,
        }
        self._rows.append(row)
        return deepcopy(row)

    def project_frame(self, context, observation: clock.Observation):
        obs = clock.Observation.model_validate(observation)
        peer = "B" if obs.sender_role == "A" else "A"
        last_receive_phase = (
            obs.application_accept_us if obs.application_accept_us is not None else obs.rx_done_us
        )
        issue = self._projection_issue(
            context, ((obs.sender_role, obs.tx_command_us), (peer, last_receive_phase))
        )
        result = clock.assess_observation(self._evidence, obs, self._windows, self._updates, issue)
        return self._retain("rf", context, obs, result)

    def project_voice(self, context, observation: VoiceObservation):
        """Project capture start and playback completion with continuous coverage on one epoch."""
        obs = VoiceObservation.model_validate(observation)
        phases = {}
        mapped = []
        other = "B" if obs.sender_role == "A" else "A"
        endpoints = (
            ("capture_start", obs.sender_role, obs.capture_start),
            ("playback_completion", other, obs.playback_completion),
        )
        issue = self._projection_issue(
            context, ((role, phase.local_us) for _, role, phase in endpoints if phase is not None)
        )
        for name, role, phase in endpoints:
            if issue:
                break
            if phase is None:
                issue = "missing_" + name
                break
            if phase.clock.capture_id is None:
                issue = "missing_capture_identity"
                break
            issue = self._attribution(context, role, phase.clock.model_dump())
            if issue:
                break
            index = bisect_right(self._updates[role], phase.local_us) - 1
            if index < 0:
                issue = "sample_precedes_calibration_update"
                break
            mapping, scale, offset, _ = self._windows[index]
            value = clock.reference_time(role, phase.local_us, scale, offset)
            if value < mapping["reference_update_us"]:
                issue = "sample_precedes_calibration_update"
                break
            quality = clock.mapping_quality(self._evidence, mapping, value)
            phases[name] = {**quality, "update_pulse_index": mapping["last_pulse_index"]}
            issue = quality["reason"]
            mapped.append(value)
        if not issue:
            first = phases["capture_start"]["update_pulse_index"]
            last = phases["playback_completion"]["update_pulse_index"]
            if mapped[1] < mapped[0] or last < first:
                issue = "playback_completion_precedes_capture_start"
            elif any(first < gap["next_update_pulse_index"] <= last for gap in self._coverage_gaps):
                issue = "discontinuous_calibration_coverage"
        # Only the B endpoint is transformed. Each shared fit bound already includes
        # both timers' quantization; keep the larger eligible endpoint bound.
        result = {
            "valid": issue is None,
            "reason": issue,
            "capture_start_to_playback_completion_us": None
            if issue
            else float(mapped[1] - mapped[0]),
            "uncertainty_us": None
            if issue
            else max(phase["uncertainty_us"] for phase in phases.values()),
            "phases": phases,
        }
        return self._retain("voice", context, obs, result)

    def snapshot(self):
        capture = self._evidence.model_dump(exclude={"observations"})
        canonical = json.dumps(capture, sort_keys=True, separators=(",", ":")).encode()
        return {
            "context": self._context.model_dump(),
            "state": self.state,
            "hardware_validated": False,
            "raw_capture": capture,
            "canonical_capture_sha256": hashlib.sha256(canonical).hexdigest(),
            "coverage_gaps": deepcopy(self._coverage_gaps),
            "mapping_updates": [
                deepcopy({**mapping, "reason": issue}) for mapping, _, _, issue in self._windows
            ],
            "invalidation": deepcopy(self._failure),
            "observations": deepcopy(self._rows),
        }


def project_voice_timing(
    context, observation: VoiceObservation, collector: LiveClockCollector | None = None
):
    """Retain attributed local stages even when there is no calibrated capture session."""
    if collector is not None and context is not None:
        return collector.project_voice(context, observation)
    return {
        "kind": "voice",
        "context": None if context is None else ClockContext.model_validate(context).model_dump(),
        "calibration_id": None,
        "raw": VoiceObservation.model_validate(observation).model_dump(),
        "valid": False,
        "reason": "missing_calibration"
        if collector is None
        else "missing_run_session_or_configuration",
        "capture_start_to_playback_completion_us": None,
        "uncertainty_us": None,
        "phases": {},
    }
