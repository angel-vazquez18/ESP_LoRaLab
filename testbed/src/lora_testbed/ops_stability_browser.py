"""Retain bounded App observations in one owned OPS-01 C6 observation window."""

from copy import deepcopy
from dataclasses import dataclass, field
from itertools import pairwise
from time import monotonic_ns
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import Field, model_validator

from .control_v2 import UUID
from .models import StrictModel
from .storage import utc_now

MAX_OBSERVATIONS = 384
# An admission bound, independent of the measured browser or firmware cadence.
MIN_RECEIPT_SPACING_NS = 1_000_000_000
SCOPE = "committed_dashboard_host_snapshot_arrays"
Count = Annotated[int, Field(ge=0, le=2**32 - 1)]
ClockTick = Annotated[int, Field(ge=0, le=2**53 - 1)]


class NodeBuffers(StrictModel):
    health_samples: Count
    diagnostics: Count
    operation_results: Count


class RetainedArrays(StrictModel):
    node_a: NodeBuffers | None
    node_b: NodeBuffers | None
    procedure_runs: Count
    active_procedure_cases: Count | None
    radio_runs: Count
    voice_runs: Count
    campaign_executions: Count
    artifact_transfers: Count
    audio_operations: Count


class BrowserHeap(StrictModel):
    used_js_heap_bytes: ClockTick
    total_js_heap_bytes: ClockTick | None
    js_heap_limit_bytes: ClockTick | None

    @model_validator(mode="after")
    def ordered(self):
        values = [self.used_js_heap_bytes, self.total_js_heap_bytes, self.js_heap_limit_bytes]
        observed = [value for value in values if value is not None]
        if observed != sorted(observed):
            raise ValueError("Browser heap values are out of order")
        return self


class FrameSample(StrictModel):
    status: Literal["observed", "hidden", "unavailable", "timed_out"]
    first_callback_us: ClockTick | None
    second_callback_us: ClockTick | None

    @model_validator(mode="after")
    def eligible_pair(self):
        first, second = self.first_callback_us, self.second_callback_us
        if self.status == "observed":
            if first is None or second is None or not first < second:
                raise ValueError("An observed frame interval requires two ordered callback times")
        elif second is not None or (first is not None and self.status != "timed_out"):
            raise ValueError("An unavailable frame interval cannot claim a completed callback pair")
        return self


class Observation(StrictModel):
    window_id: UUID
    document_id: UUID
    sequence: Annotated[int, Field(ge=1, le=2**32 - 1)]
    browser_observed_us: ClockTick
    visibility: Literal["visible", "hidden", "unavailable"]
    view: Literal["bench", "experiments", "campaigns", "voice", "results"]
    retained_arrays: RetainedArrays
    js_heap: BrowserHeap | None
    frame_callbacks: FrameSample

    @model_validator(mode="after")
    def frame_scope(self):
        frames = self.frame_callbacks
        if (
            frames.first_callback_us is not None
            and frames.first_callback_us < self.browser_observed_us
        ):
            raise ValueError("Animation callback preceded this browser observation")
        if (frames.status == "hidden" and self.visibility != "hidden") or (
            self.visibility != "visible" and frames.status == "observed"
        ):
            raise ValueError("Animation callback availability differs from the page visibility")
        return self


@dataclass(slots=True)
class _Window:
    run_id: str
    case_id: str
    started_ns: int
    duration_s: int
    bindings: dict
    window_id: str = field(default_factory=lambda: str(uuid4()))
    document_id: str | None = None
    observations: list = field(default_factory=list)
    rejected: dict = field(default_factory=dict)

    @property
    def deadline_ns(self):
        return self.started_ns + self.duration_s * 1_000_000_000

    def target(self):
        return {"run_id": self.run_id, "case_id": self.case_id, "window_id": self.window_id}


def _selected(host):
    procedures = host.procedures
    run = procedures.current
    if (
        not procedures.busy
        or not run
        or run["status"] != "running"
        or run["catalog_id"] != "OPS-01"
        or run["mode"] != "hardware"
    ):
        return None
    case = next((item for item in run["cases"] if item["id"] == run["active_case"]), None)
    if (
        not case
        or case["status"] != "running"
        or case["group"] != "C6"
        or case["driver"] != "ops_stability"
    ):
        return None
    return run, case


def _window(host):
    return getattr(host.procedures, "_ops_stability_browser_window", None)


def _same_active_case(host, window):
    selected = _selected(host)
    return selected is not None and (selected[0]["id"], selected[1]["id"]) == (
        window.run_id,
        window.case_id,
    )


def _bindings_owned(host, run, window):
    if window.bindings != run.get("physical_bindings") or set(window.bindings) != {"A", "B"}:
        return False
    if window.bindings["A"]["device_id"] == window.bindings["B"]["device_id"]:
        return False
    try:
        for binding in window.bindings.values():
            host.adapter.current(binding)
    except (KeyError, RuntimeError, ValueError):
        return False
    return True


def begin(host, run, case, *, started_ns, duration_s):
    """Open the browser observation window after IntegrationExecution records its baseline."""
    selected = _selected(host)
    if (
        selected is None
        or (selected[0]["id"], selected[1]["id"]) != (run["id"], case["id"])
        or type(duration_s) is not int
        or not 5 <= duration_s <= 3600
        or duration_s != case.get("observation_s")
        or type(started_ns) is not int
        or started_ns < 0
        or _window(host) is not None
    ):
        raise ValueError("Browser observation requires the current owned OPS-01 C6 window")
    window = _Window(
        run["id"], case["id"], started_ns, duration_s, deepcopy(run["physical_bindings"])
    )
    if not _bindings_owned(host, run, window):
        raise ValueError("Browser observation requires exact current node ownership")
    host.procedures.append(
        run["id"],
        case["id"],
        {
            "ops_stability_browser_window": {
                **window.target(),
                "scope": SCOPE,
                "host_started_monotonic_ns": window.started_ns,
                "host_deadline_monotonic_ns": window.deadline_ns,
                "retention_capacity": MAX_OBSERVATIONS,
            }
        },
    )
    host.procedures._ops_stability_browser_window = window
    return window.target()


def active_case(host):
    window = _window(host)
    if (
        window is not None
        and _same_active_case(host, window)
        and window.started_ns <= monotonic_ns() < window.deadline_ns
        and _bindings_owned(host, host.procedures.current, window)
    ):
        return window.target()
    return None


def _reject(host, window, reason):
    if reason not in window.rejected:
        host.procedures.append(
            window.run_id,
            window.case_id,
            {
                "ops_stability_browser_rejection": {
                    **window.target(),
                    "reason": reason,
                    "received_at": utc_now(),
                    "host_received_monotonic_ns": monotonic_ns(),
                }
            },
        )
    window.rejected[reason] = window.rejected.get(reason, 0) + 1
    return {"recorded": False, "reason": reason}


def record(host, run_id, case_id, request: Observation):
    """Accept a bounded named observation on the asyncio owner, without visiting hardware."""
    window = _window(host)
    if (
        window is None
        or (run_id, case_id) != (window.run_id, window.case_id)
        or not _same_active_case(host, window)
    ):
        return {"recorded": False, "reason": "no_matching_active_stability_case"}
    now = monotonic_ns()
    if request.window_id != window.window_id:
        return _reject(host, window, "stale_observation_window")
    if not window.started_ns <= now < window.deadline_ns:
        return _reject(host, window, "outside_stability_window")
    if not _bindings_owned(host, host.procedures.current, window):
        return _reject(host, window, "node_ownership_changed")
    if window.document_id is not None and request.document_id != window.document_id:
        return _reject(host, window, "browser_document_changed")
    if len(window.observations) >= MAX_OBSERVATIONS:
        return _reject(host, window, "retention_limit_reached")
    if window.observations:
        previous = window.observations[-1]
        if (
            request.sequence <= previous["sequence"]
            or request.browser_observed_us <= previous["browser_observed_us"]
        ):
            return _reject(host, window, "stale_or_invalid_browser_order")
        if now - previous["host_received_monotonic_ns"] < MIN_RECEIPT_SPACING_NS:
            return _reject(host, window, "receipt_admission_spacing")
    event = {
        **request.model_dump(),
        **window.target(),
        "scope": SCOPE,
        "received_at": utc_now(),
        "host_received_monotonic_ns": now,
    }
    host.procedures.append(run_id, case_id, {"ops_stability_browser_observation": event})
    window.observations.append(event)
    window.document_id = request.document_id
    return {"recorded": True, "window_id": window.window_id}


def _stats(values):
    return (
        {
            "count": len(values),
            "minimum": min(values),
            "maximum": max(values),
            "first": values[0],
            "last": values[-1],
        }
        if values
        else None
    )


def _array_stats(samples):
    names = RetainedArrays.model_fields
    counts = {}
    for name in names:
        values = [row["retained_arrays"][name] for row in samples]
        values = [value for value in values if value is not None]
        counts[name] = (
            {key: _stats([value[key] for value in values]) for key in NodeBuffers.model_fields}
            if name in ("node_a", "node_b")
            else _stats(values)
        )
    return counts


def finish(host, run, case, *, stopped_ns):
    """Summarize observations through the actual stop; no coverage or qualification inference."""
    window = _window(host)
    if window is None or (run["id"], case["id"]) != (window.run_id, window.case_id):
        return {"availability": "missing", "reason": "no_saved_browser_observation_window"}
    host.procedures._ops_stability_browser_window = None
    if type(stopped_ns) is not int or stopped_ns < window.started_ns:
        raise ValueError("The host browser observation stop time precedes its start")
    if not _bindings_owned(host, run, window):
        _reject(host, window, "node_ownership_changed")
    samples = window.observations
    if samples and samples[-1]["host_received_monotonic_ns"] > stopped_ns:
        raise ValueError("The saved browser receipt follows the host observation stop")
    durations = [
        later["browser_observed_us"] - earlier["browser_observed_us"]
        for earlier, later in pairwise(samples)
    ]
    sequence_gaps = (
        samples[0]["sequence"]
        - 1
        + sum(later["sequence"] - earlier["sequence"] - 1 for earlier, later in pairwise(samples))
        if samples
        else None
    )
    frame_statuses = {}
    intervals = []
    for row in samples:
        frame = row["frame_callbacks"]
        status = frame["status"]
        frame_statuses[status] = frame_statuses.get(status, 0) + 1
        if status == "observed":
            intervals.append(frame["second_callback_us"] - frame["first_callback_us"])
    heap = _stats([row["js_heap"]["used_js_heap_bytes"] for row in samples if row["js_heap"]])
    compromised = {"browser_document_changed", "node_ownership_changed"} & set(window.rejected)
    status, reason = "observed", None
    if not samples:
        status, reason = "missing", "no_accepted_browser_samples"
    elif compromised:
        status, reason = "invalid", "browser_document_or_node_ownership_changed"
    elif len(samples) < 2:
        status, reason = "partial", "no_browser_comparison_interval"
    elif window.rejected or sequence_gaps:
        status, reason = "partial", "observation_rejections_or_sequence_gaps"
    return {
        **window.target(),
        "scope": SCOPE,
        "availability": status,
        "reason": reason,
        "document_id": window.document_id,
        "retained_samples": len(samples),
        "retention_capacity": MAX_OBSERVATIONS,
        "rejected": dict(window.rejected),
        "host_started_monotonic_ns": window.started_ns,
        "host_stopped_monotonic_ns": stopped_ns,
        "first_receipt_elapsed_ns": (
            samples[0]["host_received_monotonic_ns"] - window.started_ns if samples else None
        ),
        "last_receipt_elapsed_ns": (
            samples[-1]["host_received_monotonic_ns"] - window.started_ns if samples else None
        ),
        "browser_observation_spacing_us": _stats(durations),
        "browser_sequence_gaps": sequence_gaps,
        "retained_array_lengths": _array_stats(samples),
        "js_heap_used_bytes": heap,
        "js_heap_status": "browser_reported" if heap else "unavailable",
        "animation_callback_intervals_us": _stats(intervals),
        "animation_callback_statuses": frame_statuses,
        "browser_process_cpu": None,
        "hardware_validated": False,
    }
