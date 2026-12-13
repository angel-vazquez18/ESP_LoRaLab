"""Validate saved paired pulses and project explicit one-way timing phases."""

import hashlib
import json
from bisect import bisect_right
from fractions import Fraction
from itertools import pairwise
from math import ceil, lcm
from typing import Literal

from pydantic import Field

from .control_v2 import UUID
from .experiments_v2 import SHA256
from .models import StrictModel
from .v2 import Counter, Identifier, unique_object

EXPECTED_PULSES = 32
INTERVAL_US = 100_000
# Initial fit plus 120 seconds of rolling updates at 10 Hz.
MAX_CAPTURE_EDGES = EXPECTED_PULSES + 1200
MAX_AGE_US = 2_000_000
MAX_UNCERTAINTY_US = 1000
MAX_EVIDENCE_BYTES = 1_048_576
MAX_OBSERVATIONS = 600


class ClockIdentity(StrictModel):
    device_id: Identifier
    boot_id: Identifier
    capture_id: UUID


class Edge(StrictModel):
    index: Counter
    local_us: Counter


class Capture(StrictModel):
    identity: ClockIdentity
    quantum_us: int = Field(ge=1, le=1000)
    edges: list[Edge] = Field(max_length=MAX_CAPTURE_EDGES)


class CaptureBounds(StrictModel):
    evidence_sha256: SHA256
    skew_us: int = Field(ge=0, le=1_000_000)
    drift_ppm: int = Field(ge=0, le=100_000)


class Observation(StrictModel):
    frame_id: Identifier
    sender_role: Literal["A", "B"]
    sender_clock: ClockIdentity
    receiver_clock: ClockIdentity
    tx_command_us: Counter
    rx_done_us: Counter
    application_accept_us: Counter | None = None


class ClockEvidence(StrictModel):
    calibration_id: UUID
    a: Capture
    b: Capture
    pulse_interval_tolerance_us: int = Field(ge=1, lt=50_000)
    capture_bounds: CaptureBounds | None = None
    observations: list[Observation] = Field(default_factory=list, max_length=MAX_OBSERVATIONS)


def edge_problem(previous, edge, tolerance_us):
    if edge.index != previous.index + 1:
        return "missing_duplicate_or_reordered_pulse"
    if abs(edge.local_us - previous.local_us - INTERVAL_US) > tolerance_us:
        return "pulse_interval_outside_declared_tolerance"
    return None


def capture_problem(evidence):
    if evidence.a.identity.device_id == evidence.b.identity.device_id:
        return "capture_requires_distinct_devices"
    if len(evidence.a.edges) != len(evidence.b.edges) or len(evidence.a.edges) < EXPECTED_PULSES:
        return "incorrect_pulse_count"
    for capture in (evidence.a, evidence.b):
        for left, right in pairwise(capture.edges):
            problem = edge_problem(left, right, evidence.pulse_interval_tolerance_us)
            if problem:
                return problem
    if [edge.index for edge in evidence.a.edges] != [edge.index for edge in evidence.b.edges]:
        return "peer_pulse_indices_differ"
    return None


def fit_window(evidence, end):
    start = end - EXPECTED_PULSES + 1
    a, b = (
        [edge.local_us for edge in capture.edges[start : end + 1]]
        for capture in (evidence.a, evidence.b)
    )
    n = EXPECTED_PULSES
    x = [value - b[0] for value in b]
    y = [value - a[0] for value in a]
    sum_x, sum_y = sum(x), sum(y)
    scale = Fraction(
        n * sum(s * t for s, t in zip(x, y, strict=True)) - sum_x * sum_y,
        n * sum(s * s for s in x) - sum_x * sum_x,
    )
    offset = Fraction(sum_y, n) - scale * Fraction(sum_x, n) + a[0] - scale * b[0]
    # Compare all 32 residuals in the same exact unit, rounding only the maximum.
    denominator = lcm(scale.denominator, offset.denominator)
    slope_units = scale.numerator * (denominator // scale.denominator)
    offset_units = offset.numerator * (denominator // offset.denominator)
    maximum_error = max(
        abs(target * denominator - (slope_units * source + offset_units))
        for source, target in zip(b, a, strict=True)
    )
    residual = ceil(Fraction(maximum_error, denominator))
    quantization = ceil(evidence.a.quantum_us + scale * evidence.b.quantum_us)
    bounds = evidence.capture_bounds
    uncertainty = residual + quantization + bounds.skew_us if bounds is not None else None
    mapping = {
        "scale": [scale.numerator, scale.denominator],
        "offset_us": [offset.numerator, offset.denominator],
        "residual_us": residual,
        "quantization_us": quantization,
        "capture_skew_us": bounds.skew_us if bounds else None,
        "base_uncertainty_us": uncertainty,
        "reference_update_us": a[-1],
        "first_pulse_index": evidence.a.edges[start].index,
        "last_pulse_index": evidence.a.edges[end].index,
    }
    problem = None
    if bounds is None:
        problem = "missing_instrument_bounds"
    elif uncertainty > MAX_UNCERTAINTY_US:
        problem = "uncertainty_exceeds_limit"
    return mapping, scale, offset, problem


def clock_identities_match(evidence, observation):
    identities = (
        (evidence.a.identity, evidence.b.identity)
        if observation.sender_role == "A"
        else (evidence.b.identity, evidence.a.identity)
    )
    return (observation.sender_clock, observation.receiver_clock) == identities


def reference_time(role, local_us, scale, offset):
    return Fraction(local_us) if role == "A" else scale * local_us + offset


def mapping_quality(evidence, mapping, reference_us):
    """Bound extrapolation from one update in the A clock domain."""
    age_us = ceil(reference_us - mapping["reference_update_us"])
    if age_us > MAX_AGE_US:
        return {"reason": "calibration_expired", "age_us": age_us}
    assert evidence.capture_bounds is not None
    uncertainty = mapping["base_uncertainty_us"] + ceil(
        Fraction(age_us * evidence.capture_bounds.drift_ppm, 1_000_000)
    )
    if uncertainty > MAX_UNCERTAINTY_US:
        return {"reason": "uncertainty_exceeds_limit", "uncertainty_us": uncertainty}
    return {"reason": None, "age_us": age_us, "uncertainty_us": uncertainty}


def project_observation(evidence, observation, mapping, scale, offset):
    if (
        observation.application_accept_us is not None
        and observation.application_accept_us < observation.rx_done_us
    ):
        return {"reason": "application_acceptance_precedes_receive"}

    receiver_role = "B" if observation.sender_role == "A" else "A"
    tx = reference_time(observation.sender_role, observation.tx_command_us, scale, offset)
    rx = reference_time(receiver_role, observation.rx_done_us, scale, offset)
    accept = (
        reference_time(receiver_role, observation.application_accept_us, scale, offset)
        if observation.application_accept_us is not None
        else None
    )
    if tx < mapping["reference_update_us"]:
        return {"reason": "sample_precedes_calibration_update"}
    quality = mapping_quality(evidence, mapping, max(tx, rx, accept if accept is not None else rx))
    if quality["reason"]:
        return quality
    if rx < tx:
        return {
            "reason": "mapped_receive_precedes_transmit",
            "uncertainty_us": quality["uncertainty_us"],
        }
    return {
        **quality,
        "tx_command_to_rx_done_us": float(rx - tx),
        "tx_command_to_application_accept_us": float(accept - tx) if accept is not None else None,
    }


def assess_observation(evidence, obs, windows, updates, capture_error=None):
    selected = bisect_right(updates[obs.sender_role], obs.tx_command_us) - 1
    if capture_error is not None:
        issue = capture_error
    elif not clock_identities_match(evidence, obs):
        issue = "device_boot_or_capture_changed"
    elif selected < 0:
        issue = "sample_precedes_calibration_update"
    else:
        return assess_fit(evidence, obs, windows[selected])
    return assess_fit(evidence, obs, None, issue)


def assess_fit(evidence, obs, window, issue=None):
    """Project every RF phase using one chosen affine fit and its uncertainty."""
    index = None
    if issue is not None:
        result = {"reason": issue}
    else:
        update, scale, offset, window_error = window
        index = update["last_pulse_index"]
        result = (
            {"reason": window_error}
            if window_error
            else project_observation(evidence, obs, update, scale, offset)
        )
    return {
        "frame_id": obs.frame_id,
        "sender_role": obs.sender_role,
        "calibration_update_pulse_index": index,
        "valid": result["reason"] is None,
        "tx_command_to_rx_done_us": None,
        "tx_command_to_application_accept_us": None,
        **result,
    }


def assess(evidence):
    capture_error = capture_problem(evidence)
    mapping = None
    windows = []
    problem = capture_error
    if capture_error is None:
        windows = [
            fit_window(evidence, end) for end in range(EXPECTED_PULSES - 1, len(evidence.a.edges))
        ]
        mapping, _, _, problem = windows[-1]
    updates = {
        role: [edge.local_us for edge in capture.edges[EXPECTED_PULSES - 1 :]]
        for role, capture in (("A", evidence.a), ("B", evidence.b))
    }
    rows = [
        assess_observation(evidence, obs, windows, updates, capture_error)
        for obs in evidence.observations
    ]
    return {
        "calibration_id": evidence.calibration_id,
        "scope": "offline assessment of supplied pulse and frame evidence",
        "hardware_validated": False,
        "capture_complete": mapping is not None,
        "eligible": problem is None,
        "reason": problem,
        "mapping": mapping,
        "mapping_updates": [
            {**update, "eligible": issue is None, "reason": issue}
            for update, _, _, issue in windows
        ],
        "observations": rows,
        "raw": evidence.model_dump(),
    }


def assess_json(raw: bytes):
    if len(raw) > MAX_EVIDENCE_BYTES:
        raise ValueError("Clock evidence exceeds 1 MiB")
    document = ClockEvidence.model_validate(json.loads(raw, object_pairs_hook=unique_object))
    return {**assess(document), "input_sha256": hashlib.sha256(raw).hexdigest()}
