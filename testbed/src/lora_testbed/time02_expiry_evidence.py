"""Offline evidence for natural expiry of one installed TIME-02 mapping pair."""

import json
from typing import Literal

from pydantic import Field

from . import clock_analysis as clock
from .experiments_v2 import SHA256
from .live_clock import LiveClockCollector, Role
from .models import StrictModel
from .time02_acquisition import MAX_ARCHIVE_BYTES, _canonical, _open, _sha
from .time02_live_adapter import _Page
from .time02_verified_archive import (
    VerifiedInstall,
    VerifiedTime02Archive,
    _ActiveObservation,
    _Drain,
    _Preparation,
    _StopReport,
    _validate_installs,
    cadence_deadline,
    project_verified,
)
from .v2 import Counter, unique_object


class ExpiryEvidenceDigests(StrictModel):
    """Exact hashes from the issuing supervisor's independent procedure ledger."""

    archive_sha256: SHA256
    snapshot_sha256: SHA256
    install_acknowledgements_sha256: SHA256


class _ExpiredReport(_StopReport):
    state: Literal["expired"]


class _ExpiredFence(StrictModel):
    stop_reply_uptime_us: Counter
    stop_report: _ExpiredReport
    drain: list[_Drain] = Field(max_length=8)


class _ExpiredEpoch(StrictModel):
    # Shares install and ACK validation with stopped archives, but cannot be opened as one.
    format: Literal["time02_expired_epoch_v1"] = "time02_expired_epoch_v1"
    acquisition_sha256: SHA256
    supplement_sha256: SHA256
    preparations: dict[Role, _Preparation]
    active_uptime_us: dict[Role, Counter]
    fences: dict[Role, _ExpiredFence]
    installs: list[VerifiedInstall] = Field(min_length=1, max_length=clock.MAX_CAPTURE_EDGES)


def _read(raw, expected):
    if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_ARCHIVE_BYTES or _sha(raw) != expected:
        raise ValueError("expiry_evidence_digest_or_size_mismatch")
    return json.loads(raw, object_pairs_hook=unique_object)


def _fence(snapshot, role, fence_model=_ExpiredFence):
    cleanup = snapshot["cleanup"][role]
    if cleanup.get("confirmed") is not True or cleanup.get("evidence_complete") is not True:
        raise ValueError("expiry_cleanup_unconfirmed")
    return fence_model(
        stop_reply_uptime_us=snapshot["stop_reply_uptime_us"][role],
        stop_report=cleanup["report"],
        drain=[
            _Drain(reply_uptime_us=tick, page=page)
            for tick, page in zip(
                snapshot["terminal_page_reply_uptime_us"][role],
                snapshot["terminal_pages"][role],
                strict=True,
            )
        ],
    )


def _check_arm(data, role, prep, receipt):
    expected_epoch = {
        **data.context.model_dump(),
        "calibration_id": data.capture.calibration_id,
        "role": role,
        "config_revision": prep.config_revision,
        "deadline_local_us": prep.deadline_local_us,
        "a": data.capture.a.identity.model_dump(),
        "b": data.capture.b.identity.model_dump(),
    }
    empty = {
        "state": "armed",
        "capture_state": "active",
        "input_bound": True,
        "source_bound": False,
        "cleanup_pending": False,
        "recorded": 0,
        "unread": 0,
        "rejected_edge": None,
    }
    expected = {
        "epoch": expected_epoch,
        "interval_us": clock.INTERVAL_US,
        "count": 0,
        "report": empty,
    }
    if _canonical(receipt) != _canonical(expected):
        raise ValueError("expiry_arm_receipt_mismatch")


def _terminal_capture(data, epoch, snapshot, *, require_pair=True):
    """Retain both original prefixes and terminal pages without fitting new installed revisions."""
    capture = data.capture.model_copy(deep=True)
    for role in ("A", "B"):
        prep, fence = epoch.preparations[role], epoch.fences[role]
        _check_arm(data, role, prep, snapshot["arm_receipts"][role])
        edges = getattr(capture, role.lower()).edges
        tick = fence.stop_reply_uptime_us
        count = fence.stop_report.recorded
        if (
            prep.connection_id != data.bindings[role].connection_id
            or not edges
            or edges[-1].local_us > tick
            or fence.stop_report.unread > count
            or snapshot["failure"]["next_index"][role] != len(edges)
        ):
            raise ValueError("expiry_capture_boundary_mismatch")
        for entry in fence.drain:
            page = entry.page
            if (
                entry.reply_uptime_us < tick
                or page.capture_method != prep.capture_method
                or not page.first_retained <= page.first_index == len(edges)
                or page.next_index != len(edges) + len(page.edges)
                or page.next_index > count
            ):
                raise ValueError("expiry_terminal_page_mismatch")
            tick = entry.reply_uptime_us
            for edge in page.edges:
                if edge.pulse_index != len(edges) or edge.capture_us > fence.stop_reply_uptime_us:
                    raise ValueError("expiry_terminal_edge_mismatch")
                edges.append(clock.Edge(index=edge.pulse_index, local_us=edge.capture_us))
        if len(edges) != count:
            raise ValueError("expiry_terminal_capture_incomplete")
    if require_pair:
        if reason := clock.capture_problem(capture):
            raise ValueError(reason)
    return capture


def _active_prefix(data, capture, epoch, snapshot):
    seed = data.capture.model_copy(deep=True)
    seed.a.edges, seed.b.edges = [], []
    collector = LiveClockCollector(data.context, seed)
    active_counts = {}
    for role in ("A", "B"):
        observed = snapshot["last_active_observations"][role]
        # A v2 exact lookup additionally names its mapping. Mapped pages carry only the counts.
        if "clock_lookup_mapping" in observed:
            if observed["clock_lookup_mapping"] != epoch.installs[-1].mappings[role].model_dump():
                raise ValueError("expiry_active_mapping_mismatch")
        active = _ActiveObservation.model_validate(
            {k: v for k, v in observed.items() if k != "clock_lookup_mapping"}
        )
        count = active.clock_reply_recorded
        edges = getattr(capture, role.lower()).edges
        tick = active.clock_reply_uptime_us
        if (
            not clock.EXPECTED_PULSES <= count <= len(edges)
            or tick != epoch.active_uptime_us[role]
            or not edges[count - 1].local_us
            <= tick
            <= cadence_deadline(edges[count - 1].local_us, capture.pulse_interval_tolerance_us)
            or tick > epoch.installs[-1].mappings[role].valid_until_us
        ):
            raise ValueError("expiry_last_active_readback_mismatch")
        # Some counted edges can still be queued. A later terminal page cannot
        # introduce fit inputs that the capture owner had never processed live.
        active_counts[role] = min(count, len(getattr(data.capture, role.lower()).edges))
    for index in range(max(active_counts.values())):
        for role, count in active_counts.items():
            if index < count:
                source = getattr(capture, role.lower())
                state = collector.add_edge(data.context, role, source.identity, source.edges[index])
                if state in ("invalid", "expired"):
                    raise ValueError("ineligible_pre_expiry_capture")
    return collector


def _stop_ages(capture, fitted, scale, offset, epoch):
    update = fitted["reference_update_us"]
    maximum = update + clock.MAX_AGE_US
    if clock.mapping_quality(capture, fitted, maximum)["reason"]:
        raise ValueError("expiry_limited_by_uncertainty")
    ages = {}
    for role, fence in epoch.fences.items():
        mapping = epoch.installs[-1].mappings[role]
        expiry = mapping.valid_until_us
        tick = fence.stop_reply_uptime_us
        age = clock.reference_time(role, tick, scale, offset) - update
        last_edge = getattr(capture, role.lower()).edges[-1].local_us
        if (
            not expiry < tick <= epoch.preparations[role].deadline_local_us
            or clock.reference_time(role, expiry + 1, scale, offset) <= maximum
            or age <= clock.MAX_AGE_US
            or expiry + 1 > cadence_deadline(last_edge, capture.pulse_interval_tolerance_us)
        ):
            raise ValueError("age_limited_expiry_not_established")
        ages[role] = {
            "stop_reply_uptime_us": tick,
            "last_fence_reply_uptime_us": fence.drain[-1].reply_uptime_us if fence.drain else tick,
            "stop_reply_reference_age_us": [age.numerator, age.denominator],
            "valid_until_local_us": expiry,
            "terminal_recorded": fence.stop_report.recorded,
            "terminal_page_count": len(fence.drain),
        }
    return ages


def _review(raw, snapshot, acknowledgements, digests):
    data = _open(raw, digests.archive_sha256)
    acq = snapshot["acquisition"]
    if (
        data.state != "expired"
        or data.invalidation.reason != "calibration_expired"
        or data.capture.capture_bounds is None
        or snapshot["failure"]["reason"] != "calibration_expired"
        or snapshot["failure"]["retired"]
        or set(snapshot["cleanup"]) != {"A", "B"}
        or acq["state"] != data.state
        or acq["canonical_capture_sha256"] != data.capture_sha256
        or _sha(_canonical(acq["raw_capture"])) != data.capture_sha256
        or _canonical(acq["context"]) != _canonical(data.context.model_dump())
    ):
        raise ValueError("inconsistent_expired_acquisition")
    epoch = _ExpiredEpoch(
        acquisition_sha256=digests.archive_sha256,
        supplement_sha256=snapshot["supplement_sha256"],
        preparations=snapshot["prepared"],
        active_uptime_us=snapshot["last_active_uptime_us"],
        installs=snapshot["verified_installs"],
        fences={r: _fence(snapshot, r) for r in ("A", "B")},
    )
    for role in ("A", "B"):
        if (
            snapshot["wire_counts"][role]["clock.install"] != len(epoch.installs)
            or snapshot["installed_mappings"][role]
            != epoch.installs[-1].mappings[role].model_dump()
        ):
            raise ValueError("expiry_final_install_mismatch")
    capture = _terminal_capture(data, epoch, snapshot)
    collector = _active_prefix(data, capture, epoch, snapshot)
    if not all(
        ack["report"]["recorded"]
        <= snapshot["last_active_observations"][ack["role"]]["clock_reply_recorded"]
        for ack in acknowledgements["acknowledgements"]
    ):
        raise ValueError("expiry_install_report_after_last_active_readback")
    installs = _validate_installs(collector, epoch)
    reader = VerifiedTime02Archive(collector, data.bindings, epoch, {})
    reader._join_install_acks(acknowledgements, digests.install_acknowledgements_sha256)
    pulse = epoch.installs[-1].pulse_index
    fitted, scale, offset, _ = collector._windows[pulse - clock.EXPECTED_PULSES + 1]
    terminal = _stop_ages(capture, fitted, scale, offset, epoch)
    controls, excluded = [], []
    for original, saved in zip(data.observations, acq["observations"], strict=True):
        if any(
            _canonical(saved[key]) != _canonical(value)
            for key, value in original.model_dump().items()
        ):
            raise ValueError("expiry_observer_source_mismatch")
        if not original.valid:
            excluded.append(original.model_dump())
        elif original.kind == "rf":
            row = project_verified(
                collector,
                data.context,
                installs,
                epoch.active_uptime_us,
                original.raw,
                final=True,
                installed_rf_fit=True,
            )
            if (
                _canonical(row) != _canonical(saved)
                or not row["valid"]
                or row["tx_command_to_application_accept_us"] is None
            ):
                raise ValueError("expiry_control_projection_mismatch")
            controls.append(row)
    return {
        "format": epoch.format,
        "source_sha256": digests.model_dump(),
        "context": data.context.model_dump(),
        "bindings": {r: b.model_dump() for r, b in data.bindings.items()},
        "calibration_id": capture.calibration_id,
        "capture_ids": {r: getattr(capture, r.lower()).identity.capture_id for r in ("A", "B")},
        "config_revisions": {r: p.config_revision for r, p in epoch.preparations.items()},
        "bounds_evidence_sha256": capture.capture_bounds.evidence_sha256,
        "supplement_sha256": epoch.supplement_sha256,
        "installed_pulse_index": pulse,
        "fit": fitted,
        "terminal": terminal,
        "fence_monotonic_ns": snapshot.get("expiry_fence_monotonic_ns"),
        "reprojected_rf_observations_before_expiry": controls,
        "excluded_observations": excluded,
    }


def verify_expired_epoch(
    raw: bytes, snapshot: bytes, acknowledgements: bytes, *, expected_sha256: ExpiryEvidenceDigests
):
    """Verify age-limited expiry at both stop replies and reproject the preceding RF phases.

    The independent supervisor pins each input. A numbered child's separate observer
    custody is needed to credit it with one of the returned phase measurements.
    """
    if not isinstance(expected_sha256, ExpiryEvidenceDigests):
        raise ValueError("missing_expiry_supervisor_digests")
    try:
        return _review(
            raw,
            _read(snapshot, expected_sha256.snapshot_sha256),
            _read(acknowledgements, expected_sha256.install_acknowledgements_sha256),
            expected_sha256,
        )
    except (AttributeError, IndexError, KeyError, TypeError, RecursionError):
        raise ValueError("incomplete_expired_epoch_evidence") from None


def _recovery_origins(data, snapshot, expired):
    bindings = {role: node.model_dump() for role, node in data.bindings.items()}
    if (
        data.state != "ready"
        or expired["context"] != data.context.model_dump()
        or expired["bindings"] != bindings
        or data.capture.calibration_id == expired["calibration_id"]
        or {getattr(data.capture, role.lower()).identity.capture_id for role in "AB"}
        & set(expired["capture_ids"].values())
        or snapshot["supplement_sha256"] != expired["supplement_sha256"]
        or snapshot["recovery_after_local_us"]
        != {role: expired["terminal"][role]["last_fence_reply_uptime_us"] for role in "AB"}
    ):
        raise ValueError("fresh_capture_does_not_match_expired_protected_owner")
    prepared = {role: _Preparation.model_validate(snapshot["prepared"][role]) for role in "AB"}
    arm = snapshot["recovery_arm_timing"]
    emit = snapshot["recovery_emit_timing"]
    if not (
        expired["fence_monotonic_ns"]
        < arm["B"]["arm_reply_monotonic_ns"]
        < arm["A"]["arm_reply_monotonic_ns"]
        < arm["A"]["receipt_reply_monotonic_ns"]
        < arm["B"]["receipt_reply_monotonic_ns"]
        < emit["request_monotonic_ns"]
        <= emit["reply_monotonic_ns"]
    ):
        raise ValueError("fresh_arms_do_not_follow_expired_paired_fence")
    for role in "AB":
        _check_arm(data, role, prepared[role], snapshot["arm_receipts"][role])
        if (
            prepared[role].connection_id != bindings[role]["connection_id"]
            or prepared[role].config_revision != expired["config_revisions"][role]
            or not expired["terminal"][role]["last_fence_reply_uptime_us"]
            < arm[role]["arm_reply_uptime_us"]
            <= arm[role]["receipt_reply_uptime_us"]
        ):
            raise ValueError("fresh_receipt_not_attributed_to_original_boot_and_owner")
    start = {
        "A": emit["reply_uptime_us"],
        "B": arm["B"]["receipt_reply_uptime_us"],
    }
    if start["A"] < arm["A"]["receipt_reply_uptime_us"]:
        raise ValueError("fresh_pulse_emission_precedes_arm")
    return start


def _check_unmapped(data, snapshot, readbacks, earlier):
    if set(readbacks) != {"A", "B"}:
        raise ValueError("paired_armed_unmapped_readback_required")
    ticks = {}
    for role in "AB":
        row = readbacks[role]
        ticks[role] = tick = row["reply_uptime_us"]
        reply = row["reply"]
        report = reply["report"]
        count = report["recorded"]
        page = _Page.model_validate(reply["page"])
        arm_epoch = snapshot["arm_receipts"][role]["epoch"]
        edges = getattr(data.capture, role.lower()).edges
        if (
            set(reply) != {"epoch", "page", "report"}
            or _canonical(reply["epoch"]) != _canonical(arm_epoch)
            or report["state"] != "armed"
            or report["capture_state"] != "active"
            or report["input_bound"] is not True
            or report["source_bound"] is not (role == "A")
            or report["cleanup_pending"] is not False
            or report["rejected_edge"] is not None
            or not 0 <= report["unread"] <= count
            or type(count) is not int
            or not 0 < count <= len(edges)
            or page.capture_method != snapshot["prepared"][role]["capture_method"]
            or not page.first_retained <= page.first_index <= page.next_index == count
            or page.next_index != page.first_index + len(page.edges)
            or any(
                (edge.pulse_index, edge.capture_us) != (saved.index, saved.local_us)
                for edge, saved in zip(
                    page.edges, edges[page.first_index : page.next_index], strict=True
                )
            )
            or type(tick) is not int
            or not earlier[role] <= tick <= arm_epoch["deadline_local_us"]
            or not edges[count - 1].local_us
            <= tick
            <= cadence_deadline(edges[count - 1].local_us, data.capture.pulse_interval_tolerance_us)
        ):
            raise ValueError("invalid_armed_unmapped_cadence_or_scope")
    return ticks


def verify_recovery_window(
    raw, snapshot, expired, members, *, member_sha256, archive_sha256, snapshot_sha256
):
    """Recheck the paired fresh-capture boundaries and the eight original DATA phases."""
    try:
        data = _open(raw, archive_sha256)
        snapshot = _read(snapshot, snapshot_sha256)
        previous = _recovery_origins(data, snapshot, expired)
        if [row["ordinal"] for row in members] != list(range(2, 10)) or len(
            {row["child_run_id"] for row in members}
        ) != 8:
            raise ValueError("exactly_eight_ordered_unmapped_members_required")
        for member in members:
            ordinal = member["ordinal"]
            if _sha(_canonical(member)) != member_sha256.get(ordinal):
                raise ValueError("unmapped_member_digest_mismatch")
            obs = clock.Observation.model_validate(member["raw"])
            before = _check_unmapped(data, snapshot, member["before"], previous)
            after = _check_unmapped(data, snapshot, member["after"], before)
            tx = obs.sender_role
            rx = "B" if tx == "A" else "A"
            if (
                not clock.clock_identities_match(data.capture, obs)
                or not before[tx] <= obs.tx_command_us <= after[tx]
                or obs.application_accept_us is None
                or not before[rx] <= obs.rx_done_us <= obs.application_accept_us <= after[rx]
            ):
                raise ValueError("original_data_phases_outside_unmapped_readbacks")
            previous = after
        first = VerifiedInstall.model_validate(snapshot["verified_installs"][0])
        if first.pulse_index < clock.EXPECTED_PULSES - 1 or any(
            first.verified_uptime_us[role] < previous[role] for role in "AB"
        ):
            raise ValueError("fresh_verified_mapping_precedes_unmapped_workload_end")
        return {
            "calibration_id": data.capture.calibration_id,
            "capture_ids": {
                role: getattr(data.capture, role.lower()).identity.capture_id for role in "AB"
            },
            "archive_sha256": archive_sha256,
            "snapshot_sha256": snapshot_sha256,
            "unmapped_ordinals": list(range(2, 10)),
            "first_verified_pulse_index": first.pulse_index,
        }
    except (AttributeError, IndexError, KeyError, TypeError, RecursionError):
        raise ValueError("incomplete_fresh_recovery_evidence") from None
