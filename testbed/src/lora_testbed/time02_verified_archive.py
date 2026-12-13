"""Verify a stopped TIME-02 capture with separate, supervisor-held observer custody."""

import hashlib
from bisect import bisect_right
from copy import deepcopy
from fractions import Fraction
from itertools import pairwise
from math import floor
from typing import Annotated, Literal

from pydantic import Field, TypeAdapter

from . import clock_analysis as clock
from .control_v2 import UUID
from .experiments_v2 import SHA256
from .live_clock import ClockContext, Role, VoiceObservation
from .models import StrictModel
from .time02_acquisition import _canonical, _open, _restore
from .v2 import Counter, Identifier, Reply

ObserverID = Annotated[str, Field(min_length=1, max_length=96, pattern=r"^[A-Za-z0-9_.:-]+$")]
Kind = Literal["rf", "voice"]
RolesUptime = dict[Role, Counter]
ActivationReceiptVersion = Annotated[int, Field(ge=1, le=1)]
_PulseIndex = Annotated[int, Field(ge=0, le=2**32 - 1)]
INSTALL_ACK_FORMAT = "time02_install_acknowledgements_v1"
ACTIVATION_ACK_FORMAT = "time02_install_acknowledgements_v2"
_ACTIVATION_VERSIONS = TypeAdapter(dict[Role, ActivationReceiptVersion])
MAX_COMPANION_BYTES = 2 * 1024 * 1024
_FORMAT = "time02_verified_observer_v1"
_INSTALLED_RF_FORMAT = "time02_verified_observer_v2"
_OBSERVER_ID = TypeAdapter(ObserverID)


class ObserverReceipt(StrictModel):
    """Exact observer origin, persisted by the supervisor outside the capture envelope."""

    kind: Kind
    context: ClockContext
    observation_sha256: SHA256


class VerifiedArchiveCustody(StrictModel):
    """Expected digests and observer receipts from trusted local persistence."""

    acquisition_sha256: SHA256
    companion_sha256: SHA256
    observers: dict[ObserverID, ObserverReceipt] = Field(max_length=clock.MAX_OBSERVATIONS)


class _ObserverLink(StrictModel):
    receipt: ObserverReceipt
    row_index: Annotated[int, Field(ge=0, lt=clock.MAX_OBSERVATIONS)]
    projected_row_sha256: SHA256


class _Coefficient(StrictModel):
    whole: int | str
    fraction: int | str
    denominator: int | str

    def value(self):
        whole, fraction, denominator = (
            self._number(token) for token in (self.whole, self.fraction, self.denominator)
        )
        if not -(2**63) <= whole < 2**63 or not 0 <= fraction < denominator < 2**64:
            raise ValueError("invalid_verified_install_coefficient")
        return Fraction(whole) + Fraction(fraction, denominator)

    @staticmethod
    def _number(token):
        if isinstance(token, str):
            if len(token) > 21:
                raise ValueError("invalid_verified_install_coefficient")
            number = int(token)
            if str(number) != token or abs(number) <= 2**53 - 1:
                raise ValueError("invalid_verified_install_coefficient")
            return number
        if abs(token) > 2**53 - 1:
            raise ValueError("invalid_verified_install_coefficient")
        return token


class _Mapping(StrictModel):
    reference_device_id: Identifier
    reference_boot_id: Identifier
    scale: _Coefficient
    offset_us: _Coefficient
    uncertainty_us: Counter
    pulse_index: Counter
    update_local_us: Counter
    valid_until_us: Counter
    bounds_evidence_sha256: SHA256


class InstallActivation(StrictModel):
    version: ActivationReceiptVersion
    activated_local_us: Counter
    pulse_index: _PulseIndex
    previous_pulse_index: _PulseIndex | None


def validate_install_activation(activation, mapping, previous, *, before_us, reply_us):
    """Verify an observed activation on its own boot's local clock."""
    mapping = _Mapping.model_validate(mapping)
    previous = _Mapping.model_validate(previous) if previous is not None else None
    tick = activation.activated_local_us
    if (
        type(before_us) is not int
        or not mapping.update_local_us <= before_us <= tick <= min(reply_us, mapping.valid_until_us)
        or activation.pulse_index != mapping.pulse_index
        or activation.previous_pulse_index != (previous.pulse_index if previous else None)
        or (previous is not None and tick > previous.valid_until_us)
    ):
        raise ValueError("invalid_install_activation")


class VerifiedInstall(StrictModel):
    pulse_index: Counter
    mappings: dict[Role, _Mapping]
    verified_uptime_us: RolesUptime
    post_verification_uptime_us: RolesUptime
    before_replacement_uptime_us: RolesUptime | None = None


class _MappedReport(StrictModel):
    state: Literal["mapped"]
    capture_state: Literal["active"]
    cleanup_pending: Literal[False]
    input_bound: Literal[True]
    source_bound: bool
    recorded: Counter
    unread: Counter
    rejected_edge: None


class _InstallAck(StrictModel):
    role: Role
    command_id: Identifier
    command_seq: Annotated[int, Field(ge=1, le=2**32 - 1)]
    reply_uptime_us: Counter
    mapping: _Mapping
    report: _MappedReport
    normalized_reply_sha256: SHA256
    reported_firmware: dict[str, str | None]
    paired_lookup_uptime_us: dict[Literal["verified", "post_verification"], Counter]


class _ActivationInstallAck(_InstallAck):
    activation: InstallActivation
    pre_install_uptime_us: Counter
    normalized_reply: dict


class _TerminalEdge(StrictModel):
    pulse_index: Counter
    capture_us: Counter


class _TerminalPage(StrictModel):
    first_retained: Counter
    first_index: Counter
    next_index: Counter
    capture_method: Identifier
    edges: list[_TerminalEdge] = Field(min_length=1, max_length=8)


class _Drain(StrictModel):
    reply_uptime_us: Counter
    page: _TerminalPage


class _StopReport(StrictModel):
    state: Literal["stopped"]
    capture_state: Literal["stopped"]
    cleanup_pending: Literal[False]
    input_bound: Literal[False]
    source_bound: Literal[False]
    recorded: Annotated[int, Field(ge=clock.EXPECTED_PULSES, le=clock.MAX_CAPTURE_EDGES + 64)]
    unread: Counter
    rejected_edge: None


class _Fence(StrictModel):
    stop_reply_uptime_us: Counter
    stop_report: _StopReport
    drain: list[_Drain] = Field(max_length=8)


class _Preparation(StrictModel):
    connection_id: UUID
    config_revision: Annotated[int, Field(ge=1, le=2**32 - 1)]
    deadline_local_us: Counter
    capture_method: Identifier


class _ActiveObservation(StrictModel):
    clock_reply_uptime_us: Counter
    clock_reply_recorded: Annotated[int, Field(ge=clock.EXPECTED_PULSES)]
    health_uptime_us: Counter


class _Companion(StrictModel):
    format: Literal["time02_verified_observer_v1"]
    acquisition_sha256: SHA256
    supplement_sha256: SHA256
    active_uptime_us: RolesUptime
    active_observations: dict[Role, _ActiveObservation]
    preparations: dict[Role, _Preparation]
    fences: dict[Role, _Fence]
    installs: list[VerifiedInstall] = Field(min_length=1, max_length=clock.MAX_CAPTURE_EDGES)
    observers: dict[ObserverID, _ObserverLink] = Field(max_length=clock.MAX_OBSERVATIONS)


class _ActiveLookup(_ActiveObservation):
    clock_lookup_mapping: _Mapping


class _InstalledRFCompanion(_Companion):
    format: Literal["time02_verified_observer_v2"]
    active_observations: dict[Role, _ActiveLookup]


_COMPANION = TypeAdapter(
    Annotated[_Companion | _InstalledRFCompanion, Field(discriminator="format")]
)


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _digest(payload):
    return _sha(_canonical(payload))


def validate_observer_id(observer_id):
    return _OBSERVER_ID.validate_python(observer_id, strict=True)


def make_observer_receipt(kind: Kind, context, observation):
    """Obtain the receipt fields from the supervisor's exact persisted observation."""
    model = clock.Observation if kind == "rf" else VoiceObservation
    obs = model.model_validate(observation)
    return ObserverReceipt(
        kind=kind,
        context=ClockContext.model_validate(context),
        observation_sha256=_digest(obs.model_dump()),
    )


def observer_link(kind, context, obs, row_index, row):
    return _ObserverLink(
        receipt=make_observer_receipt(kind, context, obs),
        row_index=row_index,
        projected_row_sha256=_digest(row),
    )


def mapping_valid_until(role, fitted, update, deadline, drift, scale, offset):
    """The declared install expiry, bounded by A-domain quality and the original local lease."""
    age = clock.MAX_AGE_US
    if drift:
        age = min(
            age, (clock.MAX_UNCERTAINTY_US - fitted["base_uncertainty_us"]) * 1_000_000 // drift
        )
    reference_end = fitted["reference_update_us"] + age
    local_end = reference_end if role == "A" else floor((reference_end - offset) / scale)
    return min(local_end, update + clock.MAX_AGE_US, deadline)


def cadence_deadline(local_us, tolerance_us):
    return local_us + clock.INTERVAL_US + tolerance_us


def verify_active_cadence(capture, role, observation, terminal_ticks):
    """Check the live clock reply against the edge prefix it actually counted."""
    edges = getattr(capture, role.lower()).edges
    count = observation["clock_reply_recorded"]
    tick = observation["clock_reply_uptime_us"]
    if not max(clock.EXPECTED_PULSES, len(edges)) <= count <= len(edges) + len(terminal_ticks):
        raise ValueError("inconsistent_active_clock_edge_count")
    last_edge = (
        edges[-1].local_us if count == len(edges) else terminal_ticks[count - len(edges) - 1]
    )
    if tick < last_edge:
        raise ValueError("active_clock_reply_precedes_recorded_edge")
    if tick > cadence_deadline(last_edge, capture.pulse_interval_tolerance_us):
        raise ValueError("missed_pulse_before_capture_stop")


def _verified_window(collector, installs, index):
    mapping, scale, offset, reason = collector._windows[index]
    installed = installs.get(mapping["last_pulse_index"])
    if reason or installed is None:
        return None
    starts, ends = [], []
    for role in ("A", "B"):
        first = installed.post_verification_uptime_us[role] + 1
        last = installed.mappings[role].valid_until_us
        if replaced := installed.before_replacement_uptime_us:
            last = min(last, replaced[role] - 1)
        starts.append(clock.reference_time(role, first, scale, offset))
        ends.append(clock.reference_time(role, last, scale, offset))
    return max(starts), min(ends), scale, offset


def _phases(obs):
    peer = "B" if obs.sender_role == "A" else "A"
    if isinstance(obs, clock.Observation):
        return (
            (obs.sender_role, obs.sender_clock, obs.tx_command_us),
            (peer, obs.receiver_clock, obs.rx_done_us),
            (peer, obs.receiver_clock, obs.application_accept_us),
        )
    return tuple(
        (role, phase.clock, phase.local_us)
        for role, phase in (
            (obs.sender_role, obs.capture_start),
            (peer, obs.playback_completion),
        )
        if phase is not None
    )


def _installed_rf_index(installs, obs):
    """Choose by the sender's paired verification barrier, independent of later pulse fits."""
    for pulse in reversed(installs):
        if obs.tx_command_us > installs[pulse].post_verification_uptime_us[obs.sender_role]:
            # The sender's verified intervals are disjoint. The paired window check below
            # additionally fences the other role, every receiver phase and both expiries.
            return pulse - clock.EXPECTED_PULSES + 1
    return None


def _projection_issue(collector, context, installs, active_uptime, obs, *, final, rf_index=None):
    phases = [(role, identity, tick) for role, identity, tick in _phases(obs) if tick is not None]
    issue = collector._projection_issue(context, ((role, tick) for role, _, tick in phases))
    if issue:
        return issue
    selected, windows = [], []
    for role, identity, tick in phases:
        if identity.capture_id is None:
            return "missing_capture_identity"
        if identity.model_dump() != collector._captures[role].identity.model_dump():
            return "device_boot_or_capture_changed"
        if rf_index is not None:
            index = rf_index
        elif isinstance(obs, clock.Observation) and selected:
            index = selected[0]
        else:
            index = bisect_right(collector._updates[role], tick) - 1
        if index < 0:
            return "sample_precedes_calibration_update"
        if (window := _verified_window(collector, installs, index)) is None:
            return "mapping_fit_not_verified"
        first, last, scale, offset = window
        endpoint = clock.reference_time(role, tick, scale, offset)
        if endpoint < first:
            return "sample_precedes_verified_mapping"
        if endpoint > last:
            return "sample_outside_verified_mapping"
        if tick > active_uptime[role]:
            return "phase_after_last_active_observation" if final else "phase_uptime_unobserved"
        local_tail = collector._captures[role].edges[-1].local_us
        if tick > cadence_deadline(local_tail, collector._evidence.pulse_interval_tolerance_us):
            return "phase_after_pulse_cadence"
        selected.append(index)
        windows.append(window)
    if isinstance(obs, VoiceObservation) and len(selected) == 2 and selected[0] < selected[1]:
        last = windows[0][1]
        for index in range(selected[0] + 1, selected[1] + 1):
            window = _verified_window(collector, installs, index)
            if window is None or last < window[0]:
                return "discontinuous_verified_mapping_coverage"
            last = window[1]
    return None


def project_verified(
    collector, context, installs, active_uptime, obs, *, final=False, installed_rf_fit=False
):
    """Gate live and replayed projections against the same paired install evidence."""
    use_install = installed_rf_fit and isinstance(obs, clock.Observation)
    rf_index = _installed_rf_index(installs, obs) if use_install else None
    issue = _projection_issue(
        collector, context, installs, active_uptime, obs, final=final, rf_index=rf_index
    )
    if isinstance(obs, clock.Observation):
        if issue or use_install:
            if not issue and rf_index is None:
                issue = "sample_precedes_verified_mapping"
            window = collector._windows[rf_index] if rf_index is not None else None
            result = clock.assess_fit(collector._evidence, obs, window, issue)
            return collector._retain("rf", context, obs, result)
        return collector.project_frame(context, obs)
    if issue:
        return collector._retain(
            "voice",
            context,
            obs,
            {
                "valid": False,
                "reason": issue,
                "capture_start_to_playback_completion_us": None,
                "uncertainty_us": None,
                "phases": {},
            },
        )
    return collector.project_voice(context, obs)


def _require_pair(roles):
    if set(roles) != {"A", "B"}:
        raise ValueError("verified_archive_requires_both_roles")


def _validate_fences(capture, bindings, companion):
    _require_pair(companion.active_uptime_us)
    _require_pair(companion.active_observations)
    _require_pair(companion.preparations)
    _require_pair(companion.fences)
    if len({fence.stop_report.recorded for fence in companion.fences.values()}) != 1:
        raise ValueError("unpaired_terminal_fences")
    for role, fence in companion.fences.items():
        active = companion.active_uptime_us[role]
        latest = fence.stop_reply_uptime_us
        observation = companion.active_observations[role]
        if active != observation.clock_reply_uptime_us:
            raise ValueError("invalid_active_uptime_observation")
        preparation = companion.preparations[role]
        if preparation.connection_id != bindings[role]["connection_id"]:
            raise ValueError("verified_capture_connection_mismatch")
        edges = getattr(capture, role.lower()).edges
        cursor = len(edges)
        recorded = fence.stop_report.recorded
        last_edge = edges[-1].local_us
        terminal_ticks = []
        if (
            not last_edge <= active <= latest
            or cursor > recorded
            or fence.stop_report.unread > recorded
        ):
            raise ValueError("invalid_capture_end_boundary")
        for entry in fence.drain:
            page = entry.page
            if (
                entry.reply_uptime_us < latest
                or page.capture_method != preparation.capture_method
                or not page.first_retained <= page.first_index == cursor
                or page.next_index != cursor + len(page.edges)
                or page.next_index > recorded
                or [edge.pulse_index for edge in page.edges] != list(range(cursor, page.next_index))
            ):
                raise ValueError("invalid_terminal_drain")
            for edge in page.edges:
                if (
                    not last_edge < edge.capture_us <= entry.reply_uptime_us
                    or abs(edge.capture_us - last_edge - clock.INTERVAL_US)
                    > capture.pulse_interval_tolerance_us
                ):
                    raise ValueError("invalid_terminal_drain")
                last_edge = edge.capture_us
                terminal_ticks.append(last_edge)
            latest, cursor = entry.reply_uptime_us, page.next_index
        if cursor != recorded:
            raise ValueError("incomplete_terminal_drain")
        verify_active_cadence(capture, role, observation.model_dump(), terminal_ticks)


def _validate_installs(collector, companion):
    installs = {}
    capture = collector._evidence
    windows = {window[0]["last_pulse_index"]: window for window in collector._windows}
    prior = None
    for install in companion.installs:
        pulse = install.pulse_index
        if pulse not in windows or (prior is not None and prior.pulse_index >= pulse):
            raise ValueError("invalid_verified_install_pulse_order")
        fitted, scale, offset, issue = windows[pulse]
        if issue:
            raise ValueError("invalid_verified_install_fit")
        for roles in (
            install.mappings,
            install.verified_uptime_us,
            install.post_verification_uptime_us,
        ):
            _require_pair(roles)
        replaced = install.before_replacement_uptime_us
        if replaced is not None:
            _require_pair(replaced)
        for role, mapping in install.mappings.items():
            update = getattr(capture, role.lower()).edges[pulse].local_us
            verified, barrier = (
                install.verified_uptime_us[role],
                install.post_verification_uptime_us[role],
            )
            active = companion.active_uptime_us[role]
            end = mapping.valid_until_us
            expected_end = mapping_valid_until(
                role,
                fitted,
                update,
                companion.preparations[role].deadline_local_us,
                capture.capture_bounds.drift_ppm,
                scale,
                offset,
            )
            quality = clock.mapping_quality(
                capture, fitted, clock.reference_time(role, end, scale, offset)
            )
            if (
                not update <= verified <= barrier <= min(active, end)
                or end != expected_end
                or mapping.update_local_us != update
                or mapping.pulse_index != pulse
                or (mapping.reference_device_id, mapping.reference_boot_id)
                != (capture.a.identity.device_id, capture.a.identity.boot_id)
                or mapping.bounds_evidence_sha256 != capture.capture_bounds.evidence_sha256
                or mapping.scale.value() != (Fraction(1) if role == "A" else scale)
                or mapping.offset_us.value() != (Fraction(0) if role == "A" else offset)
                or quality["reason"]
                or mapping.uncertainty_us != quality["uncertainty_us"]
                or (replaced is not None and not barrier <= replaced[role] <= active)
                or (
                    prior is not None
                    and (
                        prior.before_replacement_uptime_us is None
                        or prior.before_replacement_uptime_us[role] > verified
                    )
                )
            ):
                raise ValueError("invalid_verified_install_mapping_or_ticks")
        installs[pulse] = install
        prior = install
    if prior.before_replacement_uptime_us is not None or (
        companion.format == _FORMAT and prior.pulse_index != max(windows)
    ):
        raise ValueError("unverified_final_install_replacement")
    if isinstance(companion, _InstalledRFCompanion):
        for role, observation in companion.active_observations.items():
            mapping = prior.mappings[role]
            if observation.clock_lookup_mapping != mapping:
                raise ValueError("final_installed_mapping_readback_mismatch")
            if observation.clock_reply_uptime_us > mapping.valid_until_us:
                raise ValueError("final_installed_mapping_expired")
    return installs


def seal_verified_companion(
    raw,
    collector,
    bindings,
    *,
    supplement_sha256,
    active_uptime,
    active_observations,
    preparations,
    fences,
    installs,
    observers,
    installed_rf_fit=False,
):
    """Seal stable receipts separately, preserving the compiled legacy acquisition bytes."""
    model = _InstalledRFCompanion if installed_rf_fit else _Companion
    companion = model(
        format=_INSTALLED_RF_FORMAT if installed_rf_fit else _FORMAT,
        acquisition_sha256=_sha(raw),
        supplement_sha256=supplement_sha256,
        active_uptime_us=active_uptime,
        active_observations=active_observations,
        preparations=preparations,
        fences=fences,
        installs=installs,
        observers=observers,
    )
    _validate_fences(collector._evidence, bindings, companion)
    _validate_installs(collector, companion)
    sealed = _canonical(companion.model_dump())
    if len(sealed) > MAX_COMPANION_BYTES:
        raise ValueError("verified_companion_size_exceeded")
    return sealed


def _bracket_quality(collector, role, mapping, lower, upper):
    fitted, scale, offset, _ = collector._windows[mapping.pulse_index - clock.EXPECTED_PULSES + 1]
    if lower < mapping.update_local_us or upper > mapping.valid_until_us:
        return {"reason": "outside_installed_local_domain"}
    start = clock.reference_time(role, lower, scale, offset)
    if start < fitted["reference_update_us"]:
        return {"reason": "bracket_precedes_reference_update"}
    # Positive scales make age monotone, and uncertainty is nondecreasing with age.
    end = clock.reference_time(role, upper, scale, offset)
    return clock.mapping_quality(collector._evidence, fitted, end)


def _review_switch(collector, role, old, new, ack):
    lo = old.before_replacement_uptime_us[role]
    hi = ack.reply_uptime_us
    old_map, new_map = old.mappings[role], new.mappings[role]
    prior_quality = _bracket_quality(collector, role, old_map, lo, hi)
    next_quality = _bracket_quality(collector, role, new_map, lo, hi)
    # The difference of two affine maps is affine. The largest absolute disagreement
    # on the closed local-tick bracket is reached at one of the two endpoints.
    slope = new_map.scale.value() - old_map.scale.value()
    offset = new_map.offset_us.value() - old_map.offset_us.value()
    disagreement = max(abs(slope * tick + offset) for tick in (lo, hi))
    return {
        "role": role,
        "prior_pulse_index": old.pulse_index,
        "next_pulse_index": new.pulse_index,
        "before_replacement_uptime_us": lo,
        "install_reply_uptime_us": hi,
        "command_id": ack.command_id,
        "command_seq": ack.command_seq,
        "lookup_uptime_us": new.verified_uptime_us[role],
        "both_fit_domains_cover_bracket": prior_quality["reason"] is None
        and next_quality["reason"] is None,
        "prior_bracket_quality": prior_quality,
        "next_bracket_quality": next_quality,
        "max_reference_disagreement_us": [disagreement.numerator, disagreement.denominator],
        **(
            {"activation": ack.activation.model_dump()}
            if isinstance(ack, _ActivationInstallAck)
            else {}
        ),
    }


class VerifiedTime02Archive:
    """Read-only projection over the exact observations admitted by custody."""

    def __init__(self, collector, bindings, companion, rows):
        self._collector = collector
        self._companion = companion
        self._context = collector._context
        self._ack_scope = {
            "format": INSTALL_ACK_FORMAT,
            "acquisition_sha256": companion.acquisition_sha256,
            "context": self._context.model_dump(),
            "calibration_id": collector._evidence.calibration_id,
            "bindings": {r: b.model_dump() for r, b in bindings.items()},
            "capture_ids": {r: c.identity.capture_id for r, c in collector._captures.items()},
            "config_revisions": {r: p.config_revision for r, p in companion.preparations.items()},
            "supplement_sha256": companion.supplement_sha256,
        }
        self._rows = rows

    def _project(self, observer_id, kind, observation):
        validate_observer_id(observer_id)
        try:
            expected, row = self._rows[observer_id]
        except KeyError:
            raise ValueError("unknown_supervised_observer") from None
        if expected != make_observer_receipt(kind, self._context, observation):
            raise ValueError("observer_receipt_mismatch")
        if row is None:
            raise ValueError("observer_projection_no_longer_eligible")
        return deepcopy(row)

    def project_frame(self, observer_id, observation):
        return self._project(observer_id, "rf", observation)

    def project_voice(self, observer_id, observation):
        return self._project(observer_id, "voice", observation)

    def project_receiver_window(self, record, status, timing, proof, *, allow_clock_order=True):
        """Use only the stopped archive's paired installed fits for retained RF events."""
        from .time02_acquisition import project_verified_receiver_window

        return project_verified_receiver_window(
            record,
            status,
            timing,
            proof,
            collector=self._collector,
            installs={install.pulse_index: install for install in self._companion.installs},
            active_uptime=self._companion.active_uptime_us,
            verified_window=_verified_window,
            allow_clock_order=allow_clock_order,
        )

    def _join_install_acks(self, receipt, expected_sha256):
        if not isinstance(receipt, dict) or _digest(receipt) != expected_sha256:
            raise ValueError("install_acknowledgements_digest_mismatch")
        scope = {key: value for key, value in receipt.items() if key != "acknowledgements"}
        expected_scope = self._ack_scope
        activation_versions = {}
        if scope.get("format") == ACTIVATION_ACK_FORMAT:
            try:
                activation_versions = _ACTIVATION_VERSIONS.validate_python(
                    scope.get("activation_receipt_versions"), strict=True
                )
            except ValueError:
                raise ValueError("invalid_install_activation_capabilities") from None
            if not activation_versions:
                raise ValueError("invalid_install_activation_capabilities")
            expected_scope = self._ack_scope | {
                "format": ACTIVATION_ACK_FORMAT,
                "activation_receipt_versions": activation_versions,
            }
        if _canonical(scope) != _canonical(expected_scope):
            raise ValueError("install_acknowledgements_epoch_mismatch")
        rows = receipt.get("acknowledgements")
        installs = self._companion.installs
        if not isinstance(rows, list) or len(rows) != 2 * len(installs):
            raise ValueError("incomplete_paired_install_acknowledgements")
        recorded_ticks = {
            role: [edge.local_us for edge in self._collector._captures[role].edges]
            + [edge.capture_us for entry in fence.drain for edge in entry.page.edges]
            for role, fence in self._companion.fences.items()
        }
        joined, last_seq, firmware, commands = {}, {}, {}, set()
        for index, install in enumerate(installs):
            prior = installs[index - 1] if index else None
            for position, role in enumerate(("A", "B")):
                model = _ActivationInstallAck if role in activation_versions else _InstallAck
                ack = model.model_validate(rows[2 * index + position])
                binding = scope["bindings"][role]
                result = {
                    "calibration_id": scope["calibration_id"],
                    "report": ack.report.model_dump(),
                }
                if isinstance(ack, _ActivationInstallAck):
                    result["activation"] = ack.activation.model_dump()
                reply = Reply(
                    command_id=ack.command_id,
                    command_seq=ack.command_seq,
                    device_id=binding["device_id"],
                    boot_id=binding["boot_id"],
                    uptime_us=ack.reply_uptime_us,
                    ok=True,
                    result=result,
                    error=None,
                ).model_dump()
                lookups = {
                    "verified": install.verified_uptime_us[role],
                    "post_verification": install.post_verification_uptime_us[role],
                }
                earliest = install.mappings[role].update_local_us
                if prior is not None:
                    earliest = max(earliest, prior.before_replacement_uptime_us[role])
                if isinstance(ack, _ActivationInstallAck):
                    if (
                        prior is not None
                        and ack.pre_install_uptime_us != prior.before_replacement_uptime_us[role]
                    ):
                        raise ValueError("install_activation_command_bracket_mismatch")
                    validate_install_activation(
                        ack.activation,
                        install.mappings[role],
                        prior.mappings[role] if prior is not None else None,
                        before_us=ack.pre_install_uptime_us,
                        reply_us=ack.reply_uptime_us,
                    )
                    if _canonical(ack.normalized_reply) != _canonical(reply):
                        raise ValueError("install_activation_original_reply_mismatch")
                count = ack.report.recorded
                ticks = recorded_ticks[role]
                if (
                    ack.role != role
                    or ack.mapping != install.mappings[role]
                    or ack.paired_lookup_uptime_us != lookups
                    or not earliest <= ack.reply_uptime_us <= lookups["verified"]
                    or _digest(reply) != ack.normalized_reply_sha256
                    or ack.report.source_bound != (role == "A")
                    or ack.report.unread > count
                    or not install.pulse_index < count <= len(ticks)
                    or ticks[count - 1] > ack.reply_uptime_us
                    or ack.command_seq <= last_seq.get(role, 0)
                    or (role, ack.command_id) in commands
                    or (role in firmware and firmware[role] != ack.reported_firmware)
                ):
                    raise ValueError("install_acknowledgement_readback_mismatch")
                firmware[role] = ack.reported_firmware
                commands.add((role, ack.command_id))
                last_seq[role] = ack.command_seq
                joined[install.pulse_index, role] = ack
        return joined, firmware

    def verify_install_activations(self, acknowledgements, *, expected_sha256):
        """Return the original role-local activation facts admitted by detached custody."""
        joined, _ = self._join_install_acks(acknowledgements, expected_sha256)
        activations = {}
        for (_, role), ack in joined.items():
            if isinstance(ack, _ActivationInstallAck):
                activations.setdefault(role, []).append(ack.activation.model_dump())
        return activations

    def review_voice_handoffs(self, observer_id, observation, *, acknowledgements, expected_sha256):
        """Diagnose an excluded, supervised voice interval with the ledger's install receipt."""
        row = self.project_voice(observer_id, observation)
        if row["reason"] != "discontinuous_verified_mapping_coverage":
            raise ValueError("voice_interval_does_not_have_verified_mapping_gap")
        joined, firmware = self._join_install_acks(acknowledgements, expected_sha256)
        obs = VoiceObservation.model_validate(observation)
        # Both endpoints passed the strict installed-fit check before this exclusion.
        indices = (
            bisect_right(self._collector._updates[role], tick) - 1 for role, _, tick in _phases(obs)
        )
        first, last = (self._collector._windows[i][0]["last_pulse_index"] for i in indices)
        installs = [i for i in self._companion.installs if first <= i.pulse_index <= last]
        transitions = [
            _review_switch(self._collector, role, old, new, joined[new.pulse_index, role])
            for old, new in pairwise(installs)
            for role in ("A", "B")
        ]
        activation_roles = {
            ack.role for ack in joined.values() if isinstance(ack, _ActivationInstallAck)
        }
        return {
            "observer_id": observer_id,
            "install_acknowledgements_sha256": expected_sha256,
            "companion_sha256": _digest(self._companion.model_dump()),
            "scope": deepcopy(
                {key: value for key, value in acknowledgements.items() if key != "acknowledgements"}
            ),
            "bounds_evidence_sha256": self._collector._evidence.capture_bounds.evidence_sha256,
            "first_pulse_index": first,
            "last_pulse_index": last,
            "reported_firmware": deepcopy(firmware),
            "fit_revision_at_each_paired_edge": len(installs) == last - first + 1,
            "transitions": transitions,
            "firmware_semantics": (
                "activation_receipts_verified" if activation_roles == {"A", "B"} else "unattested"
            ),
            "timing_exclusion": row["reason"],
        }


def open_verified_archive(raw, companion, *, custody: VerifiedArchiveCustody | None = None):
    """Open trusted saved files with the supervisor's independent persistence receipts."""
    if not isinstance(custody, VerifiedArchiveCustody):
        raise ValueError("missing_trusted_archive_custody")
    data = _open(raw, custody.acquisition_sha256)
    if not isinstance(companion, bytes) or not 0 < len(companion) <= MAX_COMPANION_BYTES:
        raise ValueError("invalid_verified_companion_size")
    if _sha(companion) != custody.companion_sha256:
        raise ValueError("verified_companion_digest_mismatch")
    try:
        evidence = _COMPANION.validate_json(companion)
    except (ValueError, RecursionError):
        raise ValueError("invalid_verified_companion") from None
    if _canonical(evidence.model_dump()) != companion:
        raise ValueError("invalid_verified_companion_encoding")
    if evidence.acquisition_sha256 != custody.acquisition_sha256:
        raise ValueError("verified_companion_acquisition_mismatch")
    if {key: link.receipt for key, link in evidence.observers.items()} != custody.observers:
        raise ValueError("observer_custody_mismatch")
    collector = _restore(data)
    if data.capture.capture_bounds is None or data.state != "ready" or collector.state != "ready":
        raise ValueError("capture_ineligible_for_verified_archive")
    _validate_fences(
        data.capture,
        {role: binding.model_dump() for role, binding in data.bindings.items()},
        evidence,
    )
    installs = _validate_installs(collector, evidence)
    rows, used = {}, set()
    for key, link in evidence.observers.items():
        if link.row_index in used or link.row_index >= len(data.observations):
            raise ValueError("invalid_observer_archive_index")
        used.add(link.row_index)
        original = data.observations[link.row_index]
        if original.context != data.context or (
            make_observer_receipt(original.kind, original.context, original.raw) != link.receipt
        ):
            raise ValueError("observer_acquisition_mismatch")
        row = project_verified(
            collector,
            data.context,
            installs,
            evidence.active_uptime_us,
            original.raw,
            final=True,
            installed_rf_fit=evidence.format == _INSTALLED_RF_FORMAT,
        )
        # Final paired raw evidence may invalidate or supersede a projection made during live work.
        unchanged = (
            original.valid == row["valid"]
            and original.reason == row["reason"]
            and link.projected_row_sha256 == _digest(row)
        )
        rows[key] = (link.receipt, row if unchanged else None)
    return VerifiedTime02Archive(collector, data.bindings, evidence, rows)
