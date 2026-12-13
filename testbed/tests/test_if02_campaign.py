"""Verify the exact authored IF-02 campaign intents and procedure-child binding."""

import asyncio
from collections import Counter
from copy import deepcopy
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from test_multi_fragment_radio import Pair
from test_node_control_native import native_library as native_library

from lora_testbed import if02_campaign
from lora_testbed.host import Host
from lora_testbed.integration_matrices import compile_matrix, link_request


def test_full_if02_intents_preserve_numbered_sizes_directions_and_repetitions():
    request = if02_campaign.matrix_request()
    canonical = compile_matrix(request)
    templates = if02_campaign.templates()
    assert canonical["full_plan"] and len(templates) == len(canonical["cases"]) == 30
    assert len({entry["label"] for entry in templates}) == 30
    assert [entry["case"]["matrix_case_id"] for entry in templates] == [
        row["id"] for row in canonical["cases"]
    ]
    coverage = Counter()
    for entry, row in zip(templates, canonical["cases"], strict=True):
        case = entry["case"]
        radio = link_request(request, row, 0)
        selected = compile_matrix(request, case_ids=[row["id"]])
        assert case["matrix_plan_sha256"] == selected["sha256"]
        assert radio.radio.model_dump() == {
            "frequency_hz": 915_000_000,
            "bandwidth_hz": 125000,
            "spreading_factor": 7,
            "coding_rate_denominator": 5,
            "tx_power_dbm": 14,
            "preamble_symbols": 8,
            "crc_enabled": True,
            "header_mode": "explicit",
            "iq_inverted": False,
            "ldro_mode": "auto",
            "sync_word": 0x1424,
        }
        assert radio.link.fragment_payload_bytes == 160 and radio.link.ack_mode == "none"
        assert (
            radio.security == "none" and radio.source_seed == request.seed + row["repetition"] - 1
        )
        assert radio.message_bytes == row["message_bytes"]
        assert row["message_count"] == (1 if row["group"] == "C3" else 100)
        bounds = if02_campaign.budget(case)
        assert bounds["direction"] == row["direction"]
        assert bounds["repetition"] == row["repetition"]
        assert bounds["planned_radio_children"] == (2 if row["group"] == "C3" else 100)
        assert bounds["duration_bound_s"] == (45 if row["group"] == "C3" else 1515)
        assert bounds["duration_bound_s"] - bounds["work_cutoff_s"] == bounds["cleanup_reserve_s"]
        assert bounds["cleanup_reserve_s"] == 15
        coverage[(row["group"], row["message_bytes"], row["direction"])] += 1
    assert coverage == {
        (group, size, direction): 3
        for group, size in (("C1", 64), ("C2", 1), ("C2", 159), ("C2", 160), ("C3", 64))
        for direction in ("A_TO_B", "B_TO_A")
    }


def test_campaign_intent_has_no_workload_overrides_and_refuses_a_changed_plan(monkeypatch):
    intent = if02_campaign.templates()[0]["case"]
    typed = if02_campaign.If02Case.model_validate(intent)
    with pytest.raises(ValidationError, match="frozen"):
        typed.matrix_case_id = if02_campaign.templates()[1]["case"]["matrix_case_id"]
    with pytest.raises(ValidationError, match="extra"):
        if02_campaign.If02Case.model_validate({**intent, "message_count": 1})
    with pytest.raises(ValueError, match="matrix plan has changed"):
        if02_campaign.budget({**intent, "matrix_plan_sha256": "0" * 64})

    def changed_radio(request, case, ordinal):
        ordinary = link_request(request, case, ordinal)
        return ordinary.model_copy(
            update={"radio": ordinary.radio.model_copy(update={"tx_power_dbm": 2})}
        )

    monkeypatch.setattr("lora_testbed.integration_matrices.link_request", changed_radio)
    with pytest.raises(ValueError, match="radio workload has changed"):
        if02_campaign.budget(intent)


def test_preflight_uses_only_the_exact_selected_matrix_and_preserves_blockers():
    case = if02_campaign.templates()[0]["case"]
    marker = object()

    def preview(request, radio, *, case_ids):
        assert radio is marker
        assert request == if02_campaign.matrix_request()
        assert case_ids == [case["matrix_case_id"]]
        plan = compile_matrix(request, case_ids=case_ids)
        for row in plan["cases"]:
            row.update(ready=False, blockers=["Node B lacks the exact DATA execution profile"])
        return {**plan, "ready_case_count": 0}

    result = if02_campaign.preflight(SimpleNamespace(matrix_preview=preview), marker, case)
    assert not result["ready"]
    assert result["blockers"] == ["Node B lacks the exact DATA execution profile"]
    assert result["procedure_plan_sha256"] == case["matrix_plan_sha256"]
    assert result["roles"] == ["A", "B"] and result["required_nodes"] == 2

    def wrong_selection(request, radio, *, case_ids):
        return preview(request, radio, case_ids=case_ids) | {"sha256": "0" * 64}

    with pytest.raises(ValueError, match="different IF-02 matrix case"):
        if02_campaign.preflight(SimpleNamespace(matrix_preview=wrong_selection), marker, case)


@pytest.mark.parametrize(("template_index", "count"), [(0, 100), (27, 2)], ids=["C1", "C3"])
def test_exact_campaign_intent_binds_the_existing_native_procedure(
    tmp_path, native_library, template_index, count
):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, native_library)
        bridge = None
        try:
            await pair.connect()
            bridge = asyncio.create_task(pair.bridge())
            selected = if02_campaign.templates()[template_index]["case"]
            checked = if02_campaign.preflight(host.procedures, host.radio, selected)
            assert checked["ready"], checked
            bindings = {role: host.adapter.bind(role) for role in checked["roles"]}
            started = await host.start_procedure_matrix(
                if02_campaign.matrix_request(),
                case_ids=[selected["matrix_case_id"]],
                expected_plan_sha256=checked["procedure_plan_sha256"],
            )
            async with asyncio.timeout(55):
                await host.procedures.task
            result = host.procedures.get(started["id"])
            projected = if02_campaign.child_projection(result, selected, bindings)
            assert projected["status"] == projected["procedure_status"] == "completed"
            assert projected["assessment"] == "pass" and projected["cleanup_verified"]
            assert not projected["hardware_validated"] and not result["full_procedure_passed"]
            ids = projected["linked_radio_run_ids"]
            assert len(ids) == projected["planned_radio_children"] == count
            records = [host.radio.get(identifier) for identifier in ids]
            if count == 100:
                assert projected["direction"] == "A_TO_B"
                assert [record["message_id"] for record in records] == list(range(1, 101))
                assert len({record["wire_run_id"] for record in records}) == 1
                assert len({record["session_id"] for record in records}) == 1
                assert len(pair.frames) == 100
            else:
                assert projected["direction"] == "B_TO_A"
                rejected, recovered = records
                assert rejected["failure_stage"] == "configuring" and not rejected["prepared"]
                assert rejected["configuration_check"] == "peer_mismatch" and not rejected["events"]
                assert recovered["verification"]["bytes_equal"] and len(pair.frames) == 1
                assert recovered["session_id"] != rejected["session_id"]

            mismatched = deepcopy(result)
            mismatched["physical_bindings"]["A"]["boot_id"] = "different-boot"
            with pytest.raises(ValueError, match="case and bindings"):
                if02_campaign.child_projection(mismatched, selected, bindings)
            conflicting = deepcopy(result)
            conflicting["cases"][0]["run_ids"].pop()
            with pytest.raises(ValueError, match="case pass conflicts"):
                if02_campaign.child_projection(conflicting, selected, bindings)
            partial = deepcopy(conflicting)
            partial.update(status="cancelled", assessment="inconclusive", reason="Operator Stop")
            partial["cases"][0].update(
                status="cancelled", assessment="inconclusive", cleanup_verified=None
            )
            preserved = if02_campaign.child_projection(partial, selected, bindings)
            assert preserved["linked_radio_run_ids"] == ids[:-1]
            assert preserved["status"] == "cancelled" and preserved["cleanup_verified"] is None
        finally:
            if bridge:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())
