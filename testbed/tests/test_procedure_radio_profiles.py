"""Verify procedure RF requests without connecting any devices."""

import pytest

from lora_testbed import content_series, memory_matrix, timed_series
from lora_testbed.experiments_v2 import Link, Radio, preview
from lora_testbed.integration_matrices import MatrixRequest, compile_matrix
from lora_testbed.radio_runs import EchoRadioRunRequest, RadioRunRequest
from lora_testbed.voice_runs import VoiceRunRequest


def one_case(catalog, group, **options):
    spec = MatrixRequest(
        catalog_id=catalog,
        groups=[group],
        directions=["B_TO_A"],
        repetitions=1,
        **options,
    )
    return spec, compile_matrix(spec)["cases"][0]


def verify_requested_profile(case, child):
    assert child.radio == Radio()
    assert child.radio.tx_power_dbm == 14
    assert case["requested_settings"] == child.radio.model_dump()
    assert case["requested_link"] == child.link.model_dump()
    assert case["requested_child_max_duration_ms"] == child.timeout_ms


@pytest.mark.parametrize("catalog", ["PKT-01", "SEC-01", "MEM-01"])
def test_known_data_procedure_children_use_the_canonical_baseline(catalog):
    group = "C2" if catalog == "MEM-01" else "C1"
    spec, case = one_case(catalog, group)
    child = content_series.run_request(spec, case, 0)
    verify_requested_profile(case, child)
    assert child.link == Link()
    timing = preview(child.plan())["timing"]
    assert child.timeout_ms == child.plan().spec.max_duration_ms == 120000
    assert child.timeout_ms == timing["recommended_max_duration_ms"]
    assert timing["fits_selected_duration"]


def test_large_packet_uses_model_budget_above_common_floor():
    spec, case = one_case("PKT-01", "C2", subset_sizes=[65536], rf_security="aes128_gcm")
    child = content_series.run_request(spec, case, 0)
    verify_requested_profile(case, child)
    timing = preview(child.plan())["timing"]
    assert child.message_bytes == 65536
    assert child.timeout_ms == timing["required_max_duration_ms"] > 120000
    assert case["child_budget"] == timing["budget"]


def test_round_trip_baseline_and_deliberate_timeout_have_matched_profiles():
    spec, case = one_case("TIME-01", "C1")
    baseline = timed_series.echo_request(spec, case)
    verify_requested_profile(case, baseline)
    assert baseline.timeout_ms == preview(baseline.plan())["timing"]["recommended_max_duration_ms"]
    spec, case = one_case("TIME-01", "C2")
    control = timed_series.echo_request(spec, case)
    missing = timed_series.echo_timeout_request(spec, case)
    verify_requested_profile(case, control)
    assert missing.model_dump() == control.model_dump()
    assert missing.timeout_ms == 10000
    assert case["duration_basis"]


def test_paired_memory_audio_declares_formal_rf_profile_without_local_changes():
    spec, _ = one_case("MEM-01", "C3")
    cases = compile_matrix(spec)["cases"]
    paired = [case for case in cases if case["driver"] == "memory_audio_pair"]
    assert {case["variant"] for case in paired} == {"reassembly", "integrated_voice"}
    for case in paired:
        child = memory_matrix.paired_audio_request(case)
        verify_requested_profile(case, child)
        assert child.timeout_ms == 120000
        assert child.link == Link()
        assert not child.include_comparisons
    assert all(
        "requested_settings" not in case for case in cases if case["driver"] == "memory_audio_local"
    )


def test_ad_hoc_radio_and_voice_defaults_stay_distinct():
    for request in (RadioRunRequest(), EchoRadioRunRequest()):
        assert request.radio.tx_power_dbm == 2
        assert request.timeout_ms == 10000
    voice = VoiceRunRequest(source="microphone")
    assert voice.radio.tx_power_dbm == 2
    assert voice.timeout_ms == 30000


@pytest.mark.parametrize(("catalog", "group"), [("PKT-01", "C3"), ("MEM-01", "C4")])
def test_resource_refusal_profiles_describe_the_small_matching_control(catalog, group):
    _, case = one_case(catalog, group)
    control = content_series.resource_control_request(case)
    verify_requested_profile(case, control)
    assert case["message_bytes"] == 65537
    assert case["control_message_bytes"] == control.message_bytes == 64
    assert control.direction == "B_TO_A"
    assert control.timeout_ms == 120000


def test_memory_recovery_plans_keep_their_different_link_policies_and_common_control():
    spec, _ = one_case("MEM-01", "C5")
    plan = compile_matrix(spec)
    assert plan["sha256"] == compile_matrix(spec)["sha256"]
    cases = {case["variant"]: case for case in plan["cases"]}
    cancelled = cases["cancel_and_recover"]
    failed = cases["failure_and_recover"]
    assert cancelled["requested_link"] == Link().model_dump()
    assert failed["requested_link"] == Link(ack_mode="stop_wait", max_retries=0).model_dump()
    for case in cases.values():
        assert case["requested_settings"] == Radio().model_dump()
        assert case["requested_child_max_duration_ms"] == 120000
        control = content_series.resource_control_request(case)
        assert control.security == "none"
        assert case["recovery_control_settings"] == content_series.child_settings(control)
