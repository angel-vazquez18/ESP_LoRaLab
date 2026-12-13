"""Exercise the pin-independent collector with explicit, isolated node-clock inputs."""

from copy import deepcopy
from uuid import uuid4

import pytest

from lora_testbed import clock_analysis as clock
from lora_testbed.live_clock import ClockContext, LiveClockCollector, project_voice_timing


def calibration(*, bounds=True):
    def capture(role):
        return {
            "identity": {
                "device_id": f"node-{role}",
                "boot_id": f"{role}:1",
                "capture_id": str(uuid4()),
            },
            "quantum_us": 1,
            "edges": [],
        }

    return clock.ClockEvidence.model_validate(
        {
            "calibration_id": str(uuid4()),
            "a": capture("A"),
            "b": capture("B"),
            "pulse_interval_tolerance_us": 100,
            "capture_bounds": {"evidence_sha256": "c" * 64, "skew_us": 10, "drift_ppm": 100}
            if bounds
            else None,
        }
    )


@pytest.fixture
def setup():
    config = ClockContext(
        run_id=str(uuid4()), session_id="123456789abcdef0", configuration_sha256="a" * 64
    )
    evidence = calibration()
    return config, evidence, LiveClockCollector(config, evidence)


def local_time(role, index):
    return 9_000_000 + index * 100010 if role == "A" else 4_000_000 + index * 100000


def add(collector, config, evidence, role, index):
    capture = evidence.a if role == "A" else evidence.b
    return collector.add_edge(
        config, role, capture.identity, {"index": index, "local_us": local_time(role, index)}
    )


def fill(setup, start=0, end=32):
    config, evidence, collector = setup
    for index in range(start, end):
        for role in ("B", "A"):
            add(collector, config, evidence, role, index)


def frame(evidence, role="A", index=31):
    peer = "B" if role == "A" else "A"
    source, target = (evidence.a, evidence.b) if role == "A" else (evidence.b, evidence.a)
    return clock.Observation(
        frame_id=f"{role}-{index}",
        sender_role=role,
        sender_clock=source.identity,
        receiver_clock=target.identity,
        tx_command_us=local_time(role, index) + 20000,
        rx_done_us=local_time(peer, index) + 40000,
        application_accept_us=local_time(peer, index) + 40100,
    )


@pytest.mark.parametrize("role", ["A", "B"])
def test_rolling_frame_results_match_saved_assessment_and_bind_exact_window(setup, role):
    config, evidence, collector = setup
    fill(setup, end=64)
    observations = [frame(evidence, role, index) for index in (31, 44, 63)]
    captured = collector.snapshot()["raw_capture"]
    saved = clock.assess(
        clock.ClockEvidence.model_validate(
            {**captured, "observations": [obs.model_dump() for obs in observations]}
        )
    )
    for obs, expected in zip(observations, saved["observations"], strict=True):
        actual = collector.project_frame(config, obs)
        assert {key: actual[key] for key in expected} == expected
        assert actual["valid"] and actual["raw"] == obs.model_dump()
        assert actual["calibration_id"] == evidence.calibration_id
    report = collector.snapshot()
    assert report["state"] == "ready" and report["hardware_validated"] is False
    assert [m["last_pulse_index"] for m in report["mapping_updates"]] == list(range(31, 64))
    report["mapping_updates"][0]["scale"][0] = -123
    assert collector.snapshot()["mapping_updates"][0]["scale"] == [10001, 10000]


def test_unpaired_arrival_is_retained_and_bad_index_latches_first_observation(setup):
    config, evidence, collector = setup
    # Separate USB readers need not deliver the matching pair side by side.
    for index in range(35):
        add(collector, config, evidence, "B", index)
    for index in range(32):
        add(collector, config, evidence, "A", index)
    assert collector.state == "waiting_for_pair"
    assert collector.project_frame(config, frame(evidence, index=31))["valid"]
    assert (
        collector.project_frame(config, frame(evidence, index=32))["reason"]
        == "unpaired_capture_edges"
    )
    for index in (32, 33, 34):
        add(collector, config, evidence, "A", index)
    assert collector.state == "ready"
    assert add(collector, config, evidence, "A", 36) == "invalid"
    assert add(collector, config, evidence, "A", 35) == "invalid"
    assert collector.invalidate("capture_stopped") == "invalid"
    failure = collector.snapshot()["invalidation"]
    assert failure["reason"] == "missing_duplicate_or_reordered_pulse"
    assert (
        failure["edge"]["index"] == 36 and failure["identity"] == evidence.a.identity.model_dump()
    )
    assert collector.project_frame(config, frame(evidence))["tx_command_to_rx_done_us"] is None
    assert len(collector.snapshot()["raw_capture"]["a"]["edges"]) == 35


@pytest.mark.parametrize(
    "mutation,reason",
    [
        ("boot", "device_boot_or_capture_changed"),
        ("capture", "device_boot_or_capture_changed"),
        ("configuration", "run_session_or_configuration_changed"),
        ("session", "run_session_or_configuration_changed"),
        ("backward_us", "pulse_interval_outside_declared_tolerance"),
        ("duplicate", "missing_duplicate_or_reordered_pulse"),
    ],
)
def test_clock_configuration_or_stream_damage_cannot_stitch_captures(setup, mutation, reason):
    config, evidence, collector = setup
    fill(setup)
    identity = evidence.a.identity.model_dump()
    scope = config.model_dump()
    edge = {"index": 32, "local_us": local_time("A", 32)}
    if mutation == "boot":
        identity["boot_id"] = "A:2"
    elif mutation == "capture":
        identity["capture_id"] = str(uuid4())
    elif mutation == "configuration":
        scope["configuration_sha256"] = "b" * 64
    elif mutation == "session":
        scope["session_id"] = "0000000000000002"
    elif mutation == "backward_us":
        edge["local_us"] = 2
    else:
        edge["index"] = 31
    assert collector.add_edge(scope, "A", identity, edge) == "invalid"
    assert collector.snapshot()["invalidation"]["reason"] == reason


def test_expiry_uses_node_time_and_recapture_requires_both_fresh_streams(setup):
    config, evidence, collector = setup
    fill(setup)
    now = local_time("A", 31)
    assert (
        collector.expire_if_stale(config, "A", evidence.a.identity, now + clock.MAX_AGE_US)
        == "ready"
    )
    assert (
        collector.expire_if_stale(config, "A", evidence.a.identity, now + clock.MAX_AGE_US + 1)
        == "expired"
    )
    assert collector.snapshot()["invalidation"]["age_us"] == clock.MAX_AGE_US + 1
    assert collector.project_frame(config, frame(evidence))["reason"] == "calibration_expired"
    same = calibration()
    same.b.identity.capture_id = evidence.b.identity.capture_id
    with pytest.raises(ValueError, match="fresh"):
        collector.recapture(config, same)
    new_evidence = calibration()
    fresh = collector.recapture(config, new_evidence)
    assert fresh.state == "collecting" and collector.state == "expired"
    fill((config, new_evidence, fresh), end=31)
    assert fresh.project_frame(config, frame(new_evidence))["valid"] is False
    fill((config, new_evidence, fresh), 31, 32)
    assert (
        fresh.project_frame(config, frame(evidence))["reason"] == "device_boot_or_capture_changed"
    )
    assert fresh.project_frame(config, frame(new_evidence))["valid"] is True


def test_absent_instrument_or_unusable_new_fit_is_latched(setup):
    config, _, _ = setup
    bare = calibration(bounds=False)
    collector = LiveClockCollector(config, bare)
    fill((config, bare, collector))
    assert collector.snapshot()["invalidation"]["reason"] == "missing_instrument_bounds"

    evidence = calibration()
    evidence.capture_bounds.skew_us = 997  # First fit is exactly 1,000 us.
    collector = LiveClockCollector(config, evidence)
    fill((config, evidence, collector))
    assert collector.state == "ready"
    assert add(collector, config, evidence, "A", 32) == "waiting_for_pair"
    assert (
        collector.add_edge(
            config, "B", evidence.b.identity, {"index": 32, "local_us": local_time("B", 32) + 80}
        )
        == "invalid"
    )
    assert collector.snapshot()["invalidation"]["reason"] == "uncertainty_exceeds_limit"
    assert collector.project_frame(config, frame(evidence, index=32))["valid"] is False


def voice(evidence, role, start=31, end=80):
    peer = "B" if role == "A" else "A"

    def phase(role, index):
        return {
            "clock": (evidence.a if role == "A" else evidence.b).identity.model_dump(),
            "local_us": local_time(role, index),
            "operation_id": str(uuid4()),
            "artifact_sha256": role.lower() * 64,
        }

    return {
        "clip_id": "clip-1",
        "sender_role": role,
        "capture_start": phase(role, start),
        "playback_completion": phase(peer, end),
    }


@pytest.mark.parametrize("role", ["A", "B"])
def test_voice_uses_contemporaneous_mapping_for_each_named_endpoint(setup, role):
    config, evidence, collector = setup
    fill(setup, end=81)
    obs = voice(evidence, role)
    result = project_voice_timing(config, obs, collector)
    assert result["valid"] and result["raw"] == obs
    assert result["capture_start_to_playback_completion_us"] == 49 * 100010
    assert result["phases"]["capture_start"]["update_pulse_index"] == 31
    assert result["phases"]["playback_completion"]["update_pulse_index"] == 80
    assert result["uncertainty_us"] == 13
    assert result["context"] == config.model_dump()

    missing = deepcopy(obs)
    missing["playback_completion"] = None
    assert collector.project_voice(config, missing)["reason"] == "missing_playback_completion"
    changed = deepcopy(obs)
    changed["playback_completion"]["clock"]["boot_id"] += ":2"
    assert collector.project_voice(config, changed)["reason"] == "device_boot_or_capture_changed"
    late = voice(evidence, role, end=110)
    assert collector.project_voice(config, late)["reason"] == "calibration_expired"
    reversed_phases = voice(evidence, role, start=80, end=40)
    assert (
        collector.project_voice(config, reversed_phases)["reason"]
        == "playback_completion_precedes_capture_start"
    )
    unavailable = project_voice_timing(config, obs)
    assert unavailable["raw"] == obs and unavailable["reason"] == "missing_calibration"
    assert (
        unavailable["capture_start_to_playback_completion_us"] is None
        and unavailable["uncertainty_us"] is None
    )


def test_capture_and_projection_resource_limits_keep_prior_evidence(setup):
    config, evidence, collector = setup
    fill(setup, end=clock.MAX_CAPTURE_EDGES)
    assert collector.state == "ready"
    obs = frame(evidence, index=clock.MAX_CAPTURE_EDGES - 1)
    for _ in range(600):
        assert collector.project_frame(config, obs)["valid"]
    with pytest.raises(ValueError, match="observation limit"):
        collector.project_frame(config, obs)
    assert add(collector, config, evidence, "A", clock.MAX_CAPTURE_EDGES) == "invalid"
    report = collector.snapshot()
    assert report["invalidation"]["reason"] == "capture_edge_limit"
    assert len(report["observations"]) == 600 and len(report["mapping_updates"]) == 1201


def test_voice_preserves_local_clocks_without_named_pulse_capture_or_rf_session(setup):
    config, evidence, collector = setup
    fill(setup, end=81)
    obs = voice(evidence, "A")
    del obs["capture_start"]["clock"]["capture_id"]
    local = project_voice_timing(None, obs)
    assert local["context"] is None and local["raw"]["capture_start"]["local_us"] == local_time(
        "A", 31
    )
    assert local["raw"]["capture_start"]["clock"]["capture_id"] is None
    assert local["capture_start_to_playback_completion_us"] is None
    assert project_voice_timing(config, obs, collector)["reason"] == "missing_capture_identity"
    assert (
        project_voice_timing(None, obs, collector)["reason"]
        == "missing_run_session_or_configuration"
    )


def test_voice_requires_continuous_uncertainty_coverage_between_eligible_endpoints(setup):
    config, evidence, _ = setup
    evidence.capture_bounds.skew_us = 990
    evidence.capture_bounds.drift_ppm = 1000
    collector = LiveClockCollector(config, evidence)
    fill((config, evidence, collector), end=36)
    obs = voice(evidence, "A", start=31, end=35)
    result = collector.project_voice(config, obs)
    assert collector.state == "ready" and result["reason"] == "discontinuous_calibration_coverage"
    assert result["capture_start_to_playback_completion_us"] is None
    assert all(phase["uncertainty_us"] == 993 for phase in result["phases"].values())
    gap = collector.snapshot()["coverage_gaps"][0]
    assert (gap["prior_update_pulse_index"], gap["next_update_pulse_index"]) == (31, 32)
    assert gap["reason"] == "uncertainty_exceeds_limit"


@pytest.mark.parametrize("leading_role", ["A", "B"])
def test_unpaired_pulse_covers_receive_phase_on_lagging_stream(setup, leading_role):
    config, evidence, collector = setup
    fill(setup)
    assert add(collector, config, evidence, leading_role, 32) == "waiting_for_pair"
    peer = "B" if leading_role == "A" else "A"
    obs = frame(evidence, leading_role)
    obs.rx_done_us = local_time(peer, 32) + 100
    obs.application_accept_us = obs.rx_done_us + 25

    delayed = collector.project_frame(config, obs)
    assert delayed["reason"] == "unpaired_capture_edges"
    assert delayed["tx_command_to_rx_done_us"] is None
    assert delayed["tx_command_to_application_accept_us"] is None
    assert delayed["raw"] == obs.model_dump()
    assert collector.project_frame(config, frame(evidence, leading_role))["valid"]
    assert add(collector, config, evidence, peer, 32) == "ready"
    assert collector.project_frame(config, obs)["valid"]
    assert collector.snapshot()["observations"][0] == delayed


@pytest.mark.parametrize("reset_role", ["A", "B"])
def test_reset_recapture_requires_new_binding_and_session_on_either_node(setup, reset_role):
    config, evidence, collector = setup
    fill(setup)
    previous = getattr(evidence, reset_role.lower()).identity
    rebooted = previous.model_copy(update={"boot_id": reset_role + ":2"})
    assert collector.expire_if_stale(config, reset_role, rebooted, 5) == "invalid"
    invalid = collector.snapshot()["invalidation"]
    assert invalid["role"] == reset_role and invalid["identity"] == rebooted.model_dump()
    assert collector.project_frame(config, frame(evidence))["reason"] == invalid["reason"]
    replacement = calibration()
    next_context = config.model_copy(
        update={"run_id": str(uuid4()), "session_id": "0000000000000004"}
    )
    with pytest.raises(ValueError, match="reset"):
        collector.recapture(next_context, replacement)

    getattr(replacement, reset_role.lower()).identity.boot_id = rebooted.boot_id
    with pytest.raises(ValueError, match="session"):
        collector.recapture(config, replacement)
    fresh = collector.recapture(next_context, replacement)
    fill((next_context, replacement, fresh), end=31)
    assert not fresh.project_frame(next_context, frame(replacement))["valid"]
    fill((next_context, replacement, fresh), start=31, end=32)
    for sender in ("A", "B"):
        assert fresh.project_frame(next_context, frame(replacement, sender))["valid"]
    assert collector.snapshot()["invalidation"] == invalid
