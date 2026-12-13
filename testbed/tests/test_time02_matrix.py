"""Pure TIME-02 procedure planning. These inputs neither acquire nor qualify hardware."""

import json
from collections import Counter
from copy import deepcopy
from itertools import product
from types import SimpleNamespace
from uuid import UUID

import pytest

from lora_testbed import clock_analysis as clock
from lora_testbed import time02_matrix as matrix
from lora_testbed.experiments_v2 import KnownDataPlan, KnownDataSpec, preview

GROUPS = list(matrix.GROUPS["TIME-02"])
LOAD = {"kind": "audio", "profile_id": "codec2-3200-8khz", "profile_sha256": "c" * 64}


def request(**changes):
    values = dict(
        catalog_id="TIME-02",
        directions=["A_TO_B", "B_TO_A"],
        repetitions=3,
        seed=743,
        messages_per_case=100,
    )
    return SimpleNamespace(**(values | changes))


def snapshot(role, *, clock_sync):
    digit = 1 if role == "A" else 2
    device = f"esp-{digit:012x}"
    caps = {
        "radio": True,
        "security_gcm": True,
        "clock_sync": clock_sync,
        "timestamp_resolution_us": 1,
        "resource_limits": {"time02_clock": {"profile": "fixture", "schema_sha256": "a" * 64}},
    }
    return {
        "id": role,
        "connected": True,
        "connection_state": "connected",
        "wire_profile": "node_control",
        "connection_id": str(UUID(int=digit)),
        "identity": {"device_id": device, "boot_id": device + ":1", "capabilities": caps},
        "health": {
            "node_role": role,
            "state": "idle",
            "operation_id": None,
            "run_id": None,
            "capability_availability": deepcopy(caps),
        },
    }


def test_authored_families_directions_and_repetitions_are_preserved():
    rows = list(matrix.cases(request(time02_load_condition=LOAD), GROUPS))
    assert {c["driver"] for c in rows} == {"time02_acquisition"}
    expected_variants = {
        "C1": ("normal",),
        "C2": ("representative_load",),
        "C3": ("missing_edge", "extra_edge", "missing_edge_loaded", "extra_edge_loaded"),
        "C4": ("expired_mapping", "expired_mapping_loaded"),
        "C5": ("reset_a", "reset_b", "reset_a_loaded", "reset_b_loaded"),
    }
    expected = {
        (g, variant, d, rep)
        for g, variants in expected_variants.items()
        for variant, d, rep in product(variants, ("A_TO_B", "B_TO_A"), (1, 2, 3))
    }
    assert len(rows) == len(expected) == 72
    assert {(c["group"], c["variant"], c["direction"], c["repetition"]) for c in rows} == expected
    assert all(
        c["role"] == c["direction"] and c["source_seed"] == 742 + c["repetition"] for c in rows
    )
    assert sum(x["matched_rf_observations_required"] for x in rows) == 1200
    assert sum(x["message_count"] for x in rows if x["invalidation_condition"]) == 600
    assert len(rows) < sum(c["message_count"] for c in rows)


def test_no_load_is_assumed_and_selected_c2_remains_explicitly_blocked():
    rows = list(matrix.cases(request(), GROUPS))
    assert Counter(c["group"] for c in rows) == {"C1": 6, "C2": 6, "C3": 12, "C4": 6, "C5": 12}
    assert all(x["load_profile"] is None for x in rows)
    assert all(x["condition"] == "normal" for x in rows if x["group"] != "C2")
    for row in (c for c in rows if c["group"] == "C2"):
        assert row["condition"] == "loaded" and row["matched_rf_observations_required"] == 100
        result = matrix.preflight(row)
        assert not result["ready"] and any(
            "Declare the representative" in b for b in result["blockers"]
        )
    [only] = matrix.cases(
        request(repetitions=1, directions=["B_TO_A"], time02_load_condition=LOAD), ["C2"]
    )
    assert only["load_profile"] == LOAD and only["condition"] == "loaded"
    assert "representative_load" in {s["stage"] for s in only["attended_stages"]}
    assert not any("Declare the representative" in b for b in matrix.preflight(only)["blockers"])


@pytest.mark.parametrize("group", GROUPS)
def test_rf_workload_bounds_reference_unchanged_clocks_and_real_common_settings(group):
    rows = list(matrix.cases(request(seed=2**32 - 1, time02_load_condition=LOAD), [group]))
    for row in rows:
        negative = group in {"C3", "C4", "C5"}
        n = 10 if negative else 100
        assert row["message_count"] == n and row["matched_rf_observations_required"] == (
            0 if negative else 100
        )
        assert row["source_seed"] == (2**32 - 1 + row["repetition"] - 1) % 2**32
        assert row["requested_settings"]["tx_power_dbm"] == 14 and row["message_bytes"] == 64
        assert (
            row["requested_link"]["ack_mode"] == "none"
            and row["requested_link"]["max_retries"] == 0
        )
        m = KnownDataPlan(
            spec=KnownDataSpec(
                direction=row["direction"],
                source_seed=row["source_seed"],
                message_count=n,
                security="aes128_gcm",
            )
        )
        timing = preview(m)["timing"]
        assert (
            row["requested_settings"] == m.radio.model_dump()
            and row["requested_link"] == m.link.model_dump()
        )
        assert row["modeled_rf_worst_case_us"] == timing["worst_case_duration_us"]
        assert row["cohort_max_duration_ms"] == timing["recommended_max_duration_ms"] == 120000
        c = row["calibration"]
        assert (
            c["source_role"] == "A"
            and c["capture_roles"] == ["A", "B"]
            and c["emission_requires_both_arms"] is True
        )
        assert c["initial_paired_edges"] == c["rolling_window_edges"] == clock.EXPECTED_PULSES == 32
        assert c["interval_us"] == clock.INTERVAL_US == 100000 and c["continuous_during_rf"] is True
        assert c["max_update_age_us"] == clock.MAX_AGE_US == 2000000
        assert c["max_total_uncertainty_us"] == clock.MAX_UNCERTAINTY_US == 1000
        assert c["max_edges_per_capture"] == clock.MAX_CAPTURE_EDGES
        assert row["one_way_phases"] == [
            "tx_command_to_rx_done_us",
            "tx_command_to_application_accept_us",
        ]
        assert {
            v
            for stage in row["message_phases"]
            for v in range(stage["first_ordinal"], stage["last_ordinal"] + 1)
        } == set(range(1, n + 1))
        assert (
            sum(
                stage["last_ordinal"] - stage["first_ordinal"] + 1
                for stage in row["message_phases"]
            )
            == n
        )
        assert row["calibration"]["fresh_pair_after_invalidation"] is negative
        assert row["requires_new_session_after_reset"] is (group == "C5")
        if negative:
            assert [s["stage"] for s in row["message_phases"]] == [
                "calibrated_control",
                "dependent_observations_excluded",
                "fresh_calibrated_control",
            ]
            assert "reacquire_fresh_paired_window_and_verify_eligible_recovery" in row["stages"]
        if group == "C4":
            assert row["expiry_requires_age_greater_than_us"] == 2000000
            assert "invalidation" not in [s["stage"] for s in row["attended_stages"]]
        if group == "C5":
            assert row["reset_role"] == row["invalidation_condition"][-1].upper()
            steps = row["stages"]
            assert steps.index("re_enroll_reset_role_and_replace_session") < steps.index(
                "retain_invalid_dependent_phases_and_independent_local_timings"
            )


def test_planning_does_not_evaluate_or_invent_samples_and_is_serializable():
    q = request(repetitions=1, directions=["A_TO_B"], time02_load_condition=LOAD)
    before = deepcopy(q)
    rows = list(matrix.cases(q, GROUPS))
    assert json.loads(json.dumps(rows)) == rows and q == before
    assert rows == list(matrix.cases(q, GROUPS))
    rows[0]["calibration"]["capture_roles"].reverse()
    assert rows[1]["calibration"]["capture_roles"] == ["A", "B"]
    assert all(
        not {
            "ready",
            "outcome",
            "passed",
            "observations",
            "edges",
            "commands",
            "calibration_id",
            "session_id",
        }
        & r.keys()
        for r in rows
    )
    assert matrix.preflight(rows[0])["saved_assessment_supported"] is True


@pytest.mark.parametrize(
    ("changes", "groups"),
    [
        ({"catalog_id": "TIME-01"}, ["C1"]),
        ({}, []),
        ({}, ["C3", "C3"]),
        ({}, ["C0"]),
        ({"directions": ["A_TO_B", "A_TO_B"]}, ["C2"]),
        ({"directions": ["A_TO_A"]}, ["C5"]),
        ({"repetitions": 4}, ["C3"]),
        ({"repetitions": True}, ["C3"]),
        ({"seed": -1}, ["C2"]),
        ({"messages_per_case": 10}, ["C1"]),
        ({"messages_per_case": 100.0}, ["C1"]),
        ({"time02_load_condition": {"kind": "audio", "profile_id": "unused"}}, ["C2"]),
        ({"time02_load_condition": LOAD | {"kind": "normal"}}, ["C2"]),
        ({"time02_load_condition": LOAD | {"profile_sha256": "x" * 64}}, ["C3"]),
    ],
)
def test_reject_unsupported_selection_or_undeclared_workload(changes, groups):
    with pytest.raises(ValueError):
        list(matrix.cases(request(**changes), groups))


@pytest.mark.parametrize(
    "change",
    [
        "stock",
        "stale",
        "foreign_boot",
        "foreign_role",
        "overlap",
        "missing_capture_enrollment",
        "missing_capture_health",
        "missing_security",
        "nominal",
        "different_supplement",
        "missing_supplement",
        "missing_resolution",
    ],
)
def test_preflight_keeps_unavailable_device_and_bench_admissions_distinct(change):
    [case] = matrix.cases(request(repetitions=1, directions=["A_TO_B"]), ["C1"])
    nodes = {r: snapshot(r, clock_sync=change != "stock") for r in "AB"}
    if change == "stale":
        nodes["A"]["connection_state"] = "stale"
    if change == "foreign_boot":
        nodes["A"]["identity"]["boot_id"] = nodes["B"]["identity"]["boot_id"]
    if change == "foreign_role":
        nodes["A"]["health"]["node_role"] = "B"
    if change == "overlap":
        nodes["A"]["connection_id"] = nodes["B"]["connection_id"]
    if change == "missing_capture_enrollment":
        nodes["B"]["identity"]["capabilities"]["clock_sync"] = False
    if change == "missing_capture_health":
        nodes["B"]["health"]["capability_availability"]["clock_sync"] = 1
    if change == "missing_security":
        nodes["A"]["health"]["capability_availability"]["security_gcm"] = False
    if change == "different_supplement":
        nodes["B"]["health"]["capability_availability"]["resource_limits"]["time02_clock"][
            "schema_sha256"
        ] = "0" * 64
    if change == "missing_supplement":
        del nodes["B"]["identity"]["capabilities"]["resource_limits"]
    if change == "missing_resolution":
        nodes["A"]["health"]["capability_availability"]["timestamp_resolution_us"] = True
    original = deepcopy(nodes)
    result = matrix.preflight(case, nodes)
    assert original == nodes and result["ready"] is False and result["saved_assessment_supported"]
    assert set(result["live_admissions"].values()) == {"unavailable"}
    if change == "nominal":
        assert len(result["blockers"]) == 3 and set(result["bindings"]) == {"A", "B"}
    else:
        assert len(result["blockers"]) > 3
    if change == "stock":
        assert sum("clock_sync" in b for b in result["blockers"]) == 2
    if change in ("stale", "foreign_boot", "foreign_role"):
        assert "A" not in result["bindings"]
    if change == "overlap":
        assert any("distinct" in b for b in result["blockers"])
