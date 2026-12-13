"""Authenticated first rejected-edge evidence for the numbered TIME-02 C3 cases."""

from itertools import pairwise
from typing import Literal

from pydantic import Field

from . import clock_analysis as clock
from .control_v2 import UUID
from .live_clock import ClockContext
from .models import StrictModel
from .time02_acquisition import _canonical, _open, _sha
from .time02_expiry_evidence import (
    ExpiryEvidenceDigests,
    _active_prefix,
    _ExpiredEpoch,
    _fence,
    _read,
    _terminal_capture,
)
from .time02_live_adapter import _Page, _Report
from .time02_verified_archive import (
    VerifiedTime02Archive,
    _Drain,
    _validate_installs,
    project_verified,
)
from .v2 import Counter


class PulseInterventionRequest(StrictModel):
    """One authorized intervention at B while A supplies the independent reference."""

    intervention_id: UUID
    variant: Literal["missing_edge", "extra_edge"]
    affected_role: Literal["B"]
    context: ClockContext
    calibration_id: UUID
    capture_ids: dict[Literal["A", "B"], UUID]
    after_local_us: dict[Literal["A", "B"], Counter]
    requested_monotonic_ns: int = Field(ge=0)


class PulseInterventionReceipt(StrictModel):
    """Trusted instrument provider's observed intervention, expressed in A's clock domain."""

    format: Literal["time02_pulse_intervention_v1"]
    request: PulseInterventionRequest
    pulse_index: Counter
    reference_event_us: Counter
    observed_fault_count: Literal[1]


class _InterventionFence(StrictModel):
    stop_reply_uptime_us: Counter
    stop_report: _Report
    drain: list[_Drain] = Field(max_length=8)


class _InvalidEpoch(_ExpiredEpoch):
    format: Literal["time02_invalid_epoch_v1"] = "time02_invalid_epoch_v1"
    fences: dict[Literal["A", "B"], _InterventionFence]


def _check_rejected_edge(capture, original, snapshot, receipt, fit, epoch):
    a, b = epoch.fences["A"], epoch.fences["B"]
    fault = b.stop_report.rejected_edge
    first = snapshot["invalidity_readback"]
    report = _Report.model_validate(first["report"])
    scope = snapshot["arm_receipts"]["B"]["epoch"]
    tick = first["reply_uptime_us"]
    if (
        a.stop_report.state != "stopped"
        or a.stop_report.capture_state != "stopped"
        or a.stop_report.rejected_edge is not None
        or b.stop_report.state != "input_invalid"
        or b.stop_report.capture_state != "bad_interval"
        or fault is None
        or report.state != "input_invalid"
        or report.capture_state != "bad_interval"
        or report.rejected_edge != fault
        or report.recorded != b.stop_report.recorded
        or _canonical(first["epoch"]) != _canonical(scope)
        or not receipt.request.requested_monotonic_ns
        <= first["reply_monotonic_ns"]
        <= snapshot["expiry_fence_monotonic_ns"]
    ):
        raise ValueError("paired_original_fault_readback_unconfirmed")
    for fence in (a, b):
        stop = fence.stop_report
        if stop.input_bound or stop.source_bound or stop.cleanup_pending:
            raise ValueError("original_edge_capture_fence_unconfirmed")
    page = _Page.model_validate(first["page"])
    edges = original.capture.b.edges
    if (
        page.capture_method != epoch.preparations["B"].capture_method
        or not page.first_retained <= page.first_index <= page.next_index == len(edges)
        or page.next_index != page.first_index + len(page.edges)
        or any(
            (row.pulse_index, row.capture_us) != (edge.index, edge.local_us)
            for row, edge in zip(page.edges, edges[page.first_index :], strict=True)
        )
    ):
        raise ValueError("invalid_rejected_edge_page")
    pulse = receipt.pulse_index
    interval = clock.INTERVAL_US
    tolerance = capture.pulse_interval_tolerance_us
    map_b = epoch.installs[-1].mappings["B"]
    _, scale, offset, _ = fit
    mapped_fault = clock.reference_time("B", fault.capture_us, scale, offset)
    a_edges, b_edges = capture.a.edges, capture.b.edges
    if (
        pulse != len(b_edges)
        or fault.pulse_index != pulse
        or pulse <= epoch.installs[-1].pulse_index
        or len(a_edges) < pulse
        or not receipt.request.after_local_us["A"] <= receipt.reference_event_us
        or not receipt.request.after_local_us["B"]
        < fault.capture_us
        <= tick
        <= b.stop_reply_uptime_us
        or not fault.capture_us <= map_b.valid_until_us
        or not receipt.reference_event_us <= epoch.installs[-1].mappings["A"].valid_until_us
    ):
        raise ValueError("rejected_edge_not_causally_attributed_to_intervention")
    interval_b = fault.capture_us - b_edges[-1].local_us
    # Account for the saved phase uncertainty in the mapped fault-to-reference comparison.
    uncertainty = map_b.uncertainty_us + tolerance
    if receipt.request.variant == "missing_edge":
        if (
            len(a_edges) <= pulse + 1
            or abs(interval_b - 2 * interval) > 2 * tolerance
            or abs(receipt.reference_event_us - a_edges[pulse].local_us) > uncertainty
            or abs(mapped_fault - a_edges[pulse + 1].local_us) > uncertainty
        ):
            raise ValueError("exactly_one_missing_pulse_not_established")
    else:
        since_a = receipt.reference_event_us - a_edges[pulse - 1].local_us
        if (
            not interval // 4 <= interval_b <= 3 * interval // 4
            or not interval // 4 <= since_a <= 3 * interval // 4
            or abs(mapped_fault - receipt.reference_event_us) > uncertainty
        ):
            raise ValueError("exactly_one_extra_pulse_not_established")
    return {
        "role": "B",
        "pulse_index": pulse,
        "local_interval_us": interval_b,
        "rejected_local_us": fault.capture_us,
        "reply_uptime_us": tick,
        "mapped_rejected_reference_us": [mapped_fault.numerator, mapped_fault.denominator],
    }


def verify_invalid_epoch(
    raw,
    snapshot,
    acknowledgements,
    intervention,
    *,
    expected_sha256,
    intervention_sha256,
    request,
):
    """Replay one independently witnessed intervention and the original calibrated control."""
    if not isinstance(expected_sha256, ExpiryEvidenceDigests):
        raise ValueError("missing_invalidity_supervisor_digests")
    try:
        data = _open(raw, expected_sha256.archive_sha256)
        snapshot = _read(snapshot, expected_sha256.snapshot_sha256)
        acks = _read(acknowledgements, expected_sha256.install_acknowledgements_sha256)
        if (
            type(intervention) is not bytes
            or not 0 < len(intervention) <= 8192
            or (_sha(intervention) != intervention_sha256)
        ):
            raise ValueError("intervention_digest_or_size_mismatch")
        receipt = PulseInterventionReceipt.model_validate(_read(intervention, intervention_sha256))
        capture_ids = {
            role: getattr(data.capture, role.lower()).identity.capture_id for role in "AB"
        }
        if (
            data.state != "invalid"
            or data.invalidation.reason != "clock_capture_bad_interval"
            or snapshot["failure"]["reason"] != "clock_capture_bad_interval"
            or snapshot["failure"]["retired"]
            or set(snapshot["cleanup"]) != {"A", "B"}
            or data.capture.capture_bounds is None
            or receipt.request != request
            or request.context != data.context
            or request.calibration_id != data.capture.calibration_id
            or request.capture_ids != capture_ids
        ):
            raise ValueError("invalid_original_intervention_scope")
        epoch = _InvalidEpoch(
            acquisition_sha256=expected_sha256.archive_sha256,
            supplement_sha256=snapshot["supplement_sha256"],
            preparations=snapshot["prepared"],
            active_uptime_us=request.after_local_us,
            installs=snapshot["verified_installs"],
            fences={role: _fence(snapshot, role, _InterventionFence) for role in "AB"},
        )
        for role, fence in epoch.fences.items():
            if (
                snapshot["wire_counts"][role]["clock.install"] != len(epoch.installs)
                or snapshot["installed_mappings"][role]
                != epoch.installs[-1].mappings[role].model_dump()
                or not request.after_local_us[role]
                <= fence.stop_reply_uptime_us
                <= epoch.preparations[role].deadline_local_us
            ):
                raise ValueError("original_intervention_install_or_deadline_mismatch")
        terminal = _terminal_capture(data, epoch, snapshot, require_pair=False)
        for node in (terminal.a, terminal.b):
            if len(node.edges) < clock.EXPECTED_PULSES or any(
                clock.edge_problem(left, right, terminal.pulse_interval_tolerance_us)
                for left, right in pairwise(node.edges)
            ):
                raise ValueError("original_pulse_prefix_is_discontinuous")
        collector = _active_prefix(
            data,
            terminal,
            epoch,
            snapshot | {"last_active_observations": snapshot["intervention_active_observations"]},
        )
        installs = _validate_installs(collector, epoch)
        reader = VerifiedTime02Archive(collector, data.bindings, epoch, {})
        reader._join_install_acks(acks, expected_sha256.install_acknowledgements_sha256)
        fit = collector._windows[epoch.installs[-1].pulse_index - clock.EXPECTED_PULSES + 1]
        rejected = _check_rejected_edge(terminal, data, snapshot, receipt, fit, epoch)
        [original] = data.observations
        [saved] = snapshot["acquisition"]["observations"]
        row = project_verified(
            collector,
            data.context,
            installs,
            epoch.active_uptime_us,
            original.raw,
            final=True,
            installed_rf_fit=True,
        )
        sender = row["sender_role"]
        observation = clock.Observation.model_validate(original.raw)
        receiver = "B" if sender == "A" else "A"
        if (
            original.kind != "rf"
            or not original.valid
            or row != saved
            or not row["valid"]
            or row["tx_command_to_application_accept_us"] is None
            or observation.tx_command_us > request.after_local_us[sender]
            or observation.application_accept_us > request.after_local_us[receiver]
        ):
            raise ValueError("calibrated_control_precedence_not_established")
        return {
            "format": epoch.format,
            "variant": receipt.request.variant,
            "source_sha256": expected_sha256.model_dump(),
            "intervention_sha256": intervention_sha256,
            "intervention": receipt.model_dump(),
            "context": data.context.model_dump(),
            "bindings": {role: binding.model_dump() for role, binding in data.bindings.items()},
            "calibration_id": data.capture.calibration_id,
            "capture_ids": capture_ids,
            "config_revisions": {
                role: prep.config_revision for role, prep in epoch.preparations.items()
            },
            "supplement_sha256": epoch.supplement_sha256,
            "fence_monotonic_ns": snapshot["expiry_fence_monotonic_ns"],
            "terminal": {
                role: {
                    "stop_reply_uptime_us": fence.stop_reply_uptime_us,
                    "last_fence_reply_uptime_us": (
                        fence.drain[-1].reply_uptime_us
                        if fence.drain
                        else fence.stop_reply_uptime_us
                    ),
                }
                for role, fence in epoch.fences.items()
            },
            "rejected_edge": rejected,
            "reprojected_rf_observations_before_invalidation": [row],
            "excluded_observations": [],
        }
    except (AttributeError, IndexError, KeyError, TypeError, RecursionError):
        raise ValueError("incomplete_original_edge_invalidity_evidence") from None
