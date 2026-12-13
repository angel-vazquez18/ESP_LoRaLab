"""Check complete authored SEC-01 intent and exact bounded child evidence."""

import asyncio
from collections import Counter
from copy import deepcopy
from uuid import uuid4

import pytest
from pydantic import ValidationError
from test_multi_fragment_radio import Pair
from test_node_control_native import native_library as native_library

from lora_testbed import campaign_plans, sec01_campaign
from lora_testbed.content_series import run_request
from lora_testbed.host import Host
from lora_testbed.integration_matrices import compile_matrix


def test_authored_sec01_preserves_variants_and_explicit_unfit_protection_cohorts():
    request = sec01_campaign.matrix_request()
    plan = compile_matrix(request)
    templates = sec01_campaign.templates()
    assert plan["full_plan"]
    assert len(templates) == len(plan["cases"]) == 60
    assert len({t["case"]["workload_sha256"] for t in templates}) == 60
    coverage = Counter()
    for template, row in zip(templates, plan["cases"], strict=True):
        intent = template["case"]
        assert intent["matrix_case_id"] == row["id"]
        assert (
            intent["matrix_plan_sha256"] == compile_matrix(request, case_ids=[row["id"]])["sha256"]
        )
        estimate = sec01_campaign.budget(intent)
        control = run_request(request, row, 0)
        assert control.timeout_ms == 120000
        assert control.link.ack_mode == "none" and control.link.fragment_payload_bytes == 160
        assert estimate["roles"] == ["A", "B"] and estimate["planned_public_vectors"] == 2
        assert estimate["repetition"] == row["repetition"]
        assert estimate["direction"] == row["direction"]
        assert (
            estimate["work_cutoff_s"] + estimate["cleanup_reserve_s"]
            == estimate["duration_bound_s"]
        )
        if row["group"] in ("C1", "C2"):
            assert row["numbered_protection"] and row["message_count"] == 100
            assert estimate["planned_radio_children"] == 100
            assert estimate["duration_bound_s"] == 17615
            assert not estimate["schedulable"] and estimate["blockers"]
        else:
            wrong_key = row["variant"] == "wrong_key"
            assert estimate["planned_radio_children"] == (3 if wrong_key else 2)
            assert estimate["duration_bound_s"] == (640 if wrong_key else 465)
            assert estimate["schedulable"] and not estimate["blockers"]
            assert estimate["requires_lab_firmware"] is wrong_key
            assert estimate["profile_preflight_only"] is not wrong_key
        coverage[row["group"], row["variant"], row["direction"]] += 1
    assert Counter(c["group"] for c in plan["cases"]) == {"C1": 36, "C2": 12, "C3": 12}
    assert set(coverage.values()) == {3}
    assert sec01_campaign.templates(groups=("C3",)) == templates[48:]
    scheduled = [
        {"id": entry["case"]["matrix_case_id"], **sec01_campaign.budget(entry["case"])}
        for entry in templates[48:]
    ]
    batches = campaign_plans.batches(scheduled, str(uuid4()))
    assert [b["case_count"] for b in batches] == [2, 2, 3, 3, 2]
    assert [b["duration_bound_s"] for b in batches] == [1280, 1280, 1745, 1395, 930]
    assert all(b["case_count"] <= 64 and b["duration_bound_s"] <= 1800 for b in batches)
    with pytest.raises(ValueError, match="authored SEC-01 groups"):
        sec01_campaign.templates(groups=("C4",))


def test_intent_rejects_overrides_and_snapshot_or_workload_drift(monkeypatch):
    intent = sec01_campaign.templates(groups=("C3",))[0]["case"]
    typed = sec01_campaign.Sec01Case.model_validate(intent)
    with pytest.raises(ValidationError, match="frozen"):
        typed.matrix_case_id = "SEC-01-002-C1-bytes_16_aes128_gcm"
    with pytest.raises(ValidationError, match="extra"):
        sec01_campaign.budget(intent | {"timeout_ms": 5000})
    for identity in ("matrix_plan_sha256", "workload_sha256"):
        with pytest.raises(ValueError, match="matrix or its workload has changed"):
            sec01_campaign.budget(intent | {identity: "0" * 64})

    recipe = sec01_campaign.content_series.public_vector_request

    def changed_vector(size):
        return recipe(size).model_copy(update={"iterations": 2})

    monkeypatch.setattr(sec01_campaign.content_series, "public_vector_request", changed_vector)
    with pytest.raises(ValueError, match="matrix or its workload has changed"):
        sec01_campaign.budget(intent)


@pytest.mark.parametrize("direction", ["A_TO_B", "B_TO_A"])
def test_ordinary_native_pair_gates_wrong_key_and_keeps_profile_mismatch_config_only(
    tmp_path, native_library, direction
):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, native_library, lab=False)
        bridge = None
        try:
            await pair.connect()
            bridge = asyncio.create_task(pair.bridge())
            named = [
                t["case"]
                for t in sec01_campaign.templates(groups=("C3",))
                if sec01_campaign.budget(t["case"])["direction"] == direction
            ]
            mismatch = next(
                case for case in named if "peer_profile_mismatch" in case["matrix_case_id"]
            )
            wrong_key = next(case for case in named if "wrong_key" in case["matrix_case_id"])
            hardware_gate = sec01_campaign.preflight(host.procedures, host.radio, wrong_key)
            assert not hardware_gate["ready"]
            assert hardware_gate["requires_lab_firmware"]
            assert any("explicit lab firmware" in reason for reason in hardware_gate["blockers"])
            ordinary = sec01_campaign.preflight(host.procedures, host.radio, mismatch)
            assert ordinary["ready"], ordinary
            assert ordinary["profile_preflight_only"] and not ordinary["requires_lab_firmware"]
            bindings = {r: host.adapter.bind(r) for r in "AB"}
            started = await host.start_procedure_matrix(
                sec01_campaign.matrix_request(mismatch),
                case_ids=[mismatch["matrix_case_id"]],
                expected_plan_sha256=mismatch["matrix_plan_sha256"],
            )
            async with asyncio.timeout(20):
                await host.procedures.task
            result = host.procedures.get(started["id"])
            [case] = result["cases"]
            assert case["assessment"] == "pass", case
            ledger = list(host.procedures.all_evidence(result["id"], case_id=case["id"]))
            projection = sec01_campaign.child_projection(result, mismatch, bindings, ledger)
            assert projection["assessment"] == "pass" and projection["cleanup_verified"]
            assert (
                projection["configuration_only_mismatch"] and not projection["hardware_validated"]
            )
            assert [item["purpose"] for item in projection["completed_radio_links"]] == [
                "intact_before",
                "intact_after",
            ]
            assert {item["role"] for item in projection["public_vectors"]} == {"A", "B"}
            children = [
                host.radio.get(identifier) for identifier in projection["linked_radio_run_ids"]
            ]
            assert len(children) == len(pair.frames) == 2
            assert len({record["session_id"] for record in children}) == 2
            assert all(record["verification"]["bytes_equal"] for record in children)

            with pytest.raises(ValueError, match="pass conflicts"):
                sec01_campaign.child_projection(result, mismatch, bindings, [])
            foreign = deepcopy(ledger)
            foreign[-1]["case_id"] = "another-case"
            with pytest.raises(ValueError, match="different procedure or case"):
                sec01_campaign.child_projection(result, mismatch, bindings, foreign)
            altered = deepcopy(result)
            altered["cases"][0]["measurements"]["profile_preflight"]["verified"] = False
            with pytest.raises(ValueError, match="pass conflicts"):
                sec01_campaign.child_projection(altered, mismatch, bindings, ledger)
            altered = deepcopy(result)
            changed = altered["cases"][0]["measurements"]["profile_preflight"]["idle_after"]["B"]
            changed["security_ready"] = True
            with pytest.raises(ValueError, match="pass conflicts"):
                sec01_campaign.child_projection(altered, mismatch, bindings, ledger)
            altered = deepcopy(result)
            altered["cases"][0]["run_ids"] = altered["cases"][0]["run_ids"][:1]
            altered.update(status="cancelled", assessment="inconclusive")
            altered["cases"][0].update(
                status="cancelled", assessment="inconclusive", cleanup_verified=None
            )
            partial_ledger = [
                row for row in ledger if row["document"].get("purpose") != "intact_after"
            ]
            partial = sec01_campaign.child_projection(altered, mismatch, bindings, partial_ledger)
            assert partial["status"] == "cancelled" and partial["cleanup_verified"] is None
            assert len(partial["completed_radio_links"]) == 1
        finally:
            if bridge:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())


def test_existing_standalone_numbered_positive_retains_one_session_without_campaign_credit(
    tmp_path, native_library
):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, native_library, lab=False)
        bridge = None
        try:
            await pair.connect()
            bridge = asyncio.create_task(pair.bridge())
            selected = next(
                item["case"]
                for item in sec01_campaign.templates(groups=("C1",))
                if item["case"]["matrix_case_id"].endswith("C1-bytes_16_aes128_gcm")
            )
            assert not sec01_campaign.preflight(host.procedures, host.radio, selected)["ready"]
            bindings = {r: host.adapter.bind(r) for r in "AB"}
            request = sec01_campaign.matrix_request(selected)
            started = await host.start_procedure_matrix(
                request,
                case_ids=[selected["matrix_case_id"]],
                expected_plan_sha256=selected["matrix_plan_sha256"],
            )
            async with asyncio.timeout(55):
                await host.procedures.task
            result = host.procedures.get(started["id"])
            [case] = result["cases"]
            assert case["assessment"] == "pass", case
            rows = list(host.procedures.all_evidence(result["id"], case_id=case["id"]))
            projection = sec01_campaign.child_projection(result, selected, bindings, rows)
            assert projection["assessment"] == "pass" and not projection["hardware_validated"]
            assert projection["procedure_assessment"] == "inconclusive"
            assert result["security_comparison"][0]["matched_pairs"] == 0
            assert projection["numbered_session_id"]
            assert len(projection["linked_radio_run_ids"]) == len(pair.frames) == 100
            assert {link["session_id"] for link in projection["completed_radio_links"]} == {
                projection["numbered_session_id"]
            }
            assert [link["message_id"] for link in projection["completed_radio_links"]] == list(
                range(1, 101)
            )
            defector = deepcopy(rows)
            first = next(row["document"] for row in defector if row["document"].get("purpose"))
            first["message_id"] = 2
            with pytest.raises(ValueError, match="pass conflicts"):
                sec01_campaign.child_projection(result, selected, bindings, defector)
        finally:
            if bridge:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())
