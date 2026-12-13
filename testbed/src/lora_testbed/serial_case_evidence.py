"""Verify periodic firmware health retained for an owned IF-01 C1 case."""

from pydantic import ValidationError

from . import v2

PERIOD_US = 1_000_000
MINIMUM_WINDOW_US = 3 * PERIOD_US
MINIMUM_SAMPLES = 3
MINIMUM_GAP_US = PERIOD_US // 2
MAXIMUM_GAP_US = PERIOD_US + MINIMUM_GAP_US


def collect_c1_health(rows, *, binding, after_cursor, start_uptime_us, end_uptime_us):
    """Assess Store health rows between status readbacks on the same live binding.

    The caller brackets the observation with verified status requests and checks
    that the connection is unchanged. The stored wire events carry device and
    boot identity. A three-second C1 window verifies two measured health periods
    and is separate from the 30-second bench preparation.
    """
    identity = (binding["device_id"], binding["boot_id"])
    role = binding["role"]
    selected, times = [], []
    reasons = set()
    previous_row_id, previous_seq, previous_uptime = after_cursor, 0, start_uptime_us
    initial_drops = None
    duration = end_uptime_us - start_uptime_us
    if start_uptime_us < 0 or duration < 0:
        reasons.add("C1 status readbacks do not bracket a valid node-local window")
        duration = None
    for row in rows if duration is not None else ():
        if row["role"] != role or row["id"] <= after_cursor:
            continue
        try:
            event = v2.Event.model_validate(row["document"])
        except ValidationError:
            reasons.add("The C1 observation contains an invalid health event")
            continue
        if event.name != "health":
            continue
        if (event.device_id, event.boot_id) != identity:
            reasons.add("A health event for this role belongs to another device or boot")
            continue
        status = event.data
        taken = status["uptime_us"]
        if not start_uptime_us < taken <= end_uptime_us or event.uptime_us > end_uptime_us:
            continue
        selected.append(row)
        if (
            row["id"] <= previous_row_id
            or event.event_seq <= previous_seq
            or taken <= previous_uptime
            or event.uptime_us < taken
        ):
            reasons.add("C1 health evidence is duplicated or out of node-local sequence")
            continue
        previous_row_id, previous_seq, previous_uptime = row["id"], event.event_seq, taken
        if (
            event.node_role != role
            or status["node_role"] != role
            or status["state"] != "idle"
            or event.run_id is not None
            or status["run_id"] is not None
            or status["operation_id"] is not None
            or status["security_ready"]
        ):
            reasons.add("C1 health did not report the selected role owned, idle and unkeyed")
            continue
        if initial_drops is None:
            initial_drops = status["telemetry_drops"]
        elif status["telemetry_drops"] != initial_drops:
            reasons.add("The firmware telemetry drop counter changed during C1 observation")
        times.append(taken)

    if duration is not None and duration < MINIMUM_WINDOW_US:
        reasons.add("The observed C1 window is shorter than three node-local seconds")
    if len(times) < MINIMUM_SAMPLES:
        reasons.add("C1 requires three retained health events to verify the 1 Hz cadence")
    gaps = [later - earlier for earlier, later in zip(times, times[1:], strict=False)]
    max_gap = None
    if times:
        max_gap = max(times[0] - start_uptime_us, end_uptime_us - times[-1], *gaps)
        if max_gap > MAXIMUM_GAP_US or any(gap < MINIMUM_GAP_US for gap in gaps):
            reasons.add("Retained C1 health events do not cover the window at approximately 1 Hz")
    return {
        "policy": "if01_c1_periodic_health_v1",
        "time_basis": "node_monotonic_us",
        "binding": dict(binding),
        "after_cursor": after_cursor,
        "start_uptime_us": start_uptime_us,
        "end_uptime_us": end_uptime_us,
        "window_us": duration,
        "minimum_window_us": MINIMUM_WINDOW_US,
        "minimum_samples": MINIMUM_SAMPLES,
        "nominal_period_us": PERIOD_US,
        "maximum_gap_us": MAXIMUM_GAP_US,
        "samples": len(times),
        "first_sample_uptime_us": times[0] if times else None,
        "last_sample_uptime_us": times[-1] if times else None,
        "first_to_last_sample_us": times[-1] - times[0] if times else None,
        "max_gap_us": max_gap,
        "rows": selected,
        "complete": not reasons,
        "reasons": sorted(reasons),
    }
