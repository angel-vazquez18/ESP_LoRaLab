"""Authored TIME-02 workload and prerequisites. Planning performs no acquisition or I/O."""

from collections.abc import Mapping
from itertools import product
from typing import Literal

from pydantic import Field, TypeAdapter, ValidationError

from . import clock_analysis as clock
from .control_v2 import UUID, BootID
from .experiments_v2 import SHA256, KnownDataPlan, KnownDataSpec, preview
from .models import StrictModel

GROUPS = {
    "TIME-02": {
        "C1": ("normal",),
        "C2": ("representative_load",),
        "C3": ("missing_edge", "extra_edge"),
        "C4": ("expired_mapping",),
        "C5": ("reset_a", "reset_b"),
    }
}

_EXPOSURES = {
    "missing_edge": "One missing indexed rising edge",
    "extra_edge": "One additional rising edge in the declared capture",
    "expired_mapping": "An observation later than the maximum age of the last usable fit",
    "reset_a": "An observed replacement of A's boot and capture identity",
    "reset_b": "An observed replacement of B's boot and capture identity",
}
_DIRECTIONS = {"A_TO_B", "B_TO_A"}
_CONNECTION = TypeAdapter(UUID)
_BOOT = TypeAdapter(BootID)
_SHA256 = TypeAdapter(SHA256)


class LoadCondition(StrictModel):
    """A reference to the actual representative load definition, never an applied-load receipt."""

    kind: Literal["audio", "processing"]
    profile_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,95}$")
    profile_sha256: SHA256


def _interventions(variant, loaded):
    stages = [
        {
            "stage": "fixture_review",
            "requires": (
                "Reviewed board source, capture and marker wiring with 3.3 V and common ground"
            ),
        },
        {
            "stage": "instrument_bounds",
            "requires": (
                "Raw trace, instrument resolution and measured "
                "marker latency/skew for this condition"
            ),
        },
    ]
    if loaded:
        stages.append(
            {
                "stage": "representative_load",
                "requires": (
                    "Identified load, active-load evidence during "
                    "capture/RF and matched instrument bounds"
                ),
            }
        )
    if variant in _EXPOSURES and variant != "expired_mapping":
        stages.append({"stage": "invalidation", "requires": _EXPOSURES[variant]})
    if variant in ("reset_a", "reset_b"):
        stages.append(
            {
                "stage": "reenrollment",
                "requires": (
                    "Reacquired owner, both current identities, "
                    "applied configuration and a fresh RF session"
                ),
            }
        )
    return stages


def _case(request, group, variant, direction, repetition, loaded, load):
    negative = variant in _EXPOSURES
    count = 10 if negative else 100
    spec = KnownDataSpec(
        direction=direction,
        security="aes128_gcm",
        message_count=count,
        source_seed=(request.seed + repetition - 1) % 2**32,
    )
    model = KnownDataPlan(spec=spec)
    timing = preview(model)["timing"]
    # A matched comparison uses the same message IDs/seed across directions and loads.
    # The procedure sets 10 messages per fault condition but does not apportion its probes.
    stages = (
        [
            {"stage": "calibrated_control", "first_ordinal": 1, "last_ordinal": 1},
            {"stage": "dependent_observations_excluded", "first_ordinal": 2, "last_ordinal": 9},
            {"stage": "fresh_calibrated_control", "first_ordinal": 10, "last_ordinal": 10},
        ]
        if negative
        else [
            {"stage": "matched_calibrated_observations", "first_ordinal": 1, "last_ordinal": count}
        ]
    )
    return {
        "group": group,
        "variant": (variant + "_loaded") if negative and loaded else variant,
        "repetition": repetition,
        "driver": "time02_acquisition",
        "role": direction,
        "direction": direction,
        "condition": "loaded" if loaded else "normal",
        "load_profile": load.model_dump() if loaded and load else None,
        "session_scope": (
            "one numbered workload with a fresh RF session after observed reset"
            if group == "C5"
            else "one numbered known-data cohort in this direction and repetition"
        ),
        "message_count": count,
        "message_bytes": spec.message_bytes,
        "security": spec.security,
        "source_seed": spec.source_seed,
        "requested_settings": model.radio.model_dump(),
        "requested_link": model.link.model_dump(),
        "cohort_max_duration_ms": timing["recommended_max_duration_ms"],
        "modeled_rf_worst_case_us": timing["worst_case_duration_us"],
        "deadline_scope": "finite RF cohort, excluding attended setup and recapture",
        "matched_rf_observations_required": 0 if negative else count,
        "invalidation_condition": variant if negative else None,
        "reset_role": variant[-1].upper() if group == "C5" else None,
        "expiry_requires_age_greater_than_us": clock.MAX_AGE_US if group == "C4" else None,
        "dependent_sample_expectation": "null_one_way_with_reason"
        if negative
        else "matched_one_way_with_uncertainty",
        "message_phases": stages,
        "ordinal_scope": "logical case order across session-scoped wire message IDs",
        "requires_new_session_after_reset": group == "C5",
        "calibration": {
            "source_role": "A",
            "capture_roles": ["A", "B"],
            "emission_requires_both_arms": True,
            "continuous_during_rf": True,
            "edge": "rising",
            "interval_us": clock.INTERVAL_US,
            "initial_paired_edges": clock.EXPECTED_PULSES,
            "pairing": "identical contiguous indices; no index shift after loss",
            "mapping": "time_A = scale * time_B + offset_us",
            "rolling_window_edges": clock.EXPECTED_PULSES,
            "max_edges_per_capture": clock.MAX_CAPTURE_EDGES,
            "initial_window_span_us": (clock.EXPECTED_PULSES - 1) * clock.INTERVAL_US,
            "remaining_capture_span_us": (clock.MAX_CAPTURE_EDGES - clock.EXPECTED_PULSES)
            * clock.INTERVAL_US,
            "reference_role": "A",
            "max_update_age_us": clock.MAX_AGE_US,
            "max_total_uncertainty_us": clock.MAX_UNCERTAINTY_US,
            "fresh_pair_after_invalidation": negative,
        },
        "one_way_phases": ["tx_command_to_rx_done_us", "tx_command_to_application_accept_us"],
        "independent_timebases": ["requester_local_rtt_when_observed", "host_transaction_elapsed"],
        "short_matched_cohort": "retain_all_observations_and_reasons_incomplete",
        "evidence_required": [
            "saved_execution_order_and_workload_seed",
            "role_device_boot_connection_capture_and_applied_settings",
            "load_condition_and_attributed_raw_instrument_trace",
            "continuous_pair_indices_and_raw_local_ticks",
            "mapping_revision_scale_offset_residual_skew_quantization_drift_age",
            "matched_frame_id_source_and_recovered_bytes",
            "raw_node_phase_endpoints_validity_uncertainty_and_exclusion_reasons",
            "capture_stop_mapping_retirement_and_session_cleanup",
        ]
        + (["invalidated_and_fresh_capture_ids_reasons_and_recovery"] if negative else []),
        "stages": [
            "verify_owned_roles_fixture_and_condition",
            "bind_instrument_trace_and_bounds",
            "arm_both_capture_inputs_before_starting_shared_pulses",
            "fit_and_check_initial_paired_window",
            "install_mapping_and_check_readback",
            "collect_matched_rf_phases_while_updating_rolling_fit",
        ]
        + (
            [
                *(["hold_member_one_mapping_until_natural_expiry"] if group == "C4" else []),
                "observe_declared_invalidation_and_retire_prior_mapping",
                *(
                    ["pause_rf_and_rearm_fresh_capture_in_original_session"]
                    if group == "C4"
                    else []
                ),
                *(["re_enroll_reset_role_and_replace_session"] if group == "C5" else []),
                "retain_invalid_dependent_phases_and_independent_local_timings",
                "reacquire_fresh_paired_window_and_verify_eligible_recovery",
            ]
            if negative
            else []
        )
        + [
            "stop_source_and_capture_both_terminal_pages",
            "expire_mappings_close_sessions_and_retain_evidence",
        ],
        "attended_stages": _interventions(variant, loaded),
    }


def cases(request, groups):
    """Yield unnumbered candidates for the shared matrix compiler's indexing and selection."""
    if request.catalog_id != "TIME-02":
        raise ValueError("Timing cases require TIME-02")
    known = GROUPS["TIME-02"]
    if not groups or len(set(groups)) != len(groups) or not set(groups) <= known.keys():
        raise ValueError("Choose each authored TIME-02 group once")
    directions = request.directions
    if (
        not directions
        or len(set(directions)) != len(directions)
        or not set(directions) <= _DIRECTIONS
    ):
        raise ValueError("Choose each supported RF direction once")
    if type(request.repetitions) is not int or not 1 <= request.repetitions <= 3:
        raise ValueError("Choose one to three repetitions")
    if type(request.seed) is not int or not 0 <= request.seed < 2**32:
        raise ValueError("Invalid workload seed")
    messages = getattr(request, "messages_per_case", 100)
    if type(messages) is not int or messages != 100:
        raise ValueError("TIME-02 uses the authored 100-observation and ten-message cohorts")
    declaration = getattr(request, "time02_load_condition", None)
    load = LoadCondition.model_validate(declaration) if declaration is not None else None
    for group in groups:
        for variant in known[group]:
            # A named supported load adds the equivalent invalidity conditions. C2 remains
            # visible when selected without a declaration so its unmet prerequisite is retained.
            conditions = [group == "C2"]
            if variant in _EXPOSURES and load:
                conditions.append(True)
            for loaded, direction, repetition in product(
                conditions, directions, range(1, request.repetitions + 1)
            ):
                yield _case(request, group, variant, direction, repetition, loaded, load)


def _node_status(snapshot, role, prepared_run=None):
    if not isinstance(snapshot, Mapping) or snapshot.get("id") != role:
        return None, [f"Node {role} has no enrolled snapshot"]
    identity = snapshot.get("identity") or {}
    health = snapshot.get("health") or {}
    if not isinstance(identity, Mapping) or not isinstance(health, Mapping):
        return None, [f"Node {role} has incomplete enrollment or health"]
    if not (
        snapshot.get("connected") is True
        and snapshot.get("connection_state") == "connected"
        and snapshot.get("wire_profile") == "node_control"
        and {"run_id", "operation_id"} <= health.keys()
        and health.get("node_role") == role
        and health.get("state") == "idle"
        and health.get("run_id") in (None, prepared_run)
        and health.get("operation_id") is None
    ):
        return None, [f"Node {role} needs a current idle owned main-control connection"]
    try:
        conn = _CONNECTION.validate_python(snapshot.get("connection_id"), strict=True)
        boot = _BOOT.validate_python(identity.get("boot_id"), strict=True)
    except ValidationError:
        return None, [f"Node {role} lacks an exact connection and boot identity"]
    if identity.get("device_id") != boot.partition(":")[0]:
        return None, [f"Node {role} boot differs from its enrolled device"]
    enrolled, current = identity.get("capabilities"), health.get("capability_availability")
    binding = {
        "role": role,
        "device_id": identity["device_id"],
        "boot_id": boot,
        "connection_id": conn,
    }
    if not all(isinstance(caps, Mapping) for caps in (enrolled, current)):
        return binding, [f"Node {role} lacks enrollment or current capability declarations"]
    blockers = []
    for flag in ("radio", "security_gcm", "clock_sync"):
        if not all(caps.get(flag) is True for caps in (enrolled, current)):
            blockers.append(f"Node {role} lacks {flag} at enrollment or in current health")
    if enrolled.get("clock_sync") is True and current.get("clock_sync") is True:
        declarations = []
        for caps in (enrolled, current):
            limits = caps.get("resource_limits")
            supplemental = limits.get("time02_clock") if isinstance(limits, Mapping) else None
            declarations.append(supplemental if isinstance(supplemental, Mapping) else {})
        identities = [(value.get("profile"), value.get("schema_sha256")) for value in declarations]
        try:
            for profile, digest in identities:
                if not isinstance(profile, str) or not profile:
                    raise ValueError
                _SHA256.validate_python(digest, strict=True)
            if identities[0] != identities[1]:
                raise ValueError
        except ValueError:
            blockers.append(f"Node {role} lacks a consistent clock supplement identity")
        resolution = enrolled.get("timestamp_resolution_us")
        if not (
            type(resolution) is int
            and 1 <= resolution <= clock.MAX_UNCERTAINTY_US
            and type(current.get("timestamp_resolution_us")) is int
            and current["timestamp_resolution_us"] == resolution
        ):
            blockers.append(f"Node {role} lacks a consistent local timer resolution")
    return binding, blockers


def preflight(case, node_snapshots=None, *, supervisor=None, custody_db=None, numbered_owner=None):
    """Report current preflight limits from snapshots only. Saved evaluations stay independent.

    Stock boards do not expose a trusted capture port. Even two matching capability flags
    cannot attest the board wiring, load-specific instrument bounds or a prepared supervisor.
    """
    nodes = {} if node_snapshots is None else node_snapshots
    if not isinstance(nodes, Mapping):
        raise ValueError("Expected role-keyed node snapshots")
    blockers, bindings = [], {}
    for role in ("A", "B"):
        binding, problems = _node_status(
            nodes.get(role), role, supervisor.capture.context.run_id if supervisor else None
        )
        if binding:
            bindings[role] = binding
        blockers.extend(problems)
    if len(bindings) == 2 and any(
        bindings["A"][key] == bindings["B"][key] for key in ("device_id", "connection_id")
    ):
        blockers.append("TIME-02 requires distinct enrolled devices and connections")
    if case["condition"] == "loaded" and not case["load_profile"]:
        blockers.append(
            "Declare the representative audio or processing load and its profile digest"
        )
    admissions = {
        "reviewed_board_fixture": "unavailable",
        "condition_specific_instrument_validation": "unavailable",
        "owned_acquisition_supervisor": "unavailable",
    }
    if (
        numbered_owner is not None
        and case["group"] in ("C1", "C2", "C3", "C4", "C5")
        and supervisor is None
    ):
        if case["group"] == "C2" and not callable(
            getattr(numbered_owner, "check_representative_load", None)
        ):
            blockers.append("TIME-02 requires authenticated active-load overlap")
        if case["group"] in ("C3", "C4", "C5") and case["condition"] != "normal":
            blockers.append("TIME-02 requires authenticated active-load overlap")
        if case["group"] in ("C3", "C4"):
            if not callable(getattr(numbered_owner, "prepare_recovery", None)):
                blockers.append(
                    "TIME-02 requires a trusted fresh clock preparation on the same owner"
                )
        if case["group"] == "C3" and not callable(getattr(numbered_owner, "intervene_pulse", None)):
            blockers.append("TIME-02 requires a trusted observed pulse intervention source")
        if not blockers:
            try:
                if case["group"] == "C2":
                    numbered_owner.check_representative_load(case, bindings)
                else:
                    numbered_owner.check_preparation(case, bindings)
            except (OSError, ValueError) as exc:
                blockers.append(str(exc) or "Trusted numbered TIME-02 preparation is unavailable")
            else:
                admissions = {
                    "reviewed_board_fixture": "prepared",
                    "condition_specific_instrument_validation": "prepared",
                    "owned_acquisition_supervisor": "awaiting_numbered_epoch",
                }
    elif supervisor is None:
        blockers.extend(
            [
                "Reviewed board capture/marker wiring and a validated pulse fixture "
                "are unavailable",
                "Condition-specific instrument validation is unavailable for this fixture",
                "Owned live capture and independent clock supplement negotiation are unavailable",
            ]
        )
    else:
        try:
            supervisor.check_preparation(case, bindings, custody_db=custody_db)
        except ValueError as exc:
            blockers.append(str(exc))
        else:
            admissions = dict.fromkeys(admissions, "prepared")
    return {
        "ready": not blockers,
        "blockers": blockers,
        "bindings": bindings,
        "attended_stages": case["attended_stages"],
        "live_admissions": admissions,
        "saved_assessment_supported": True,
    }
