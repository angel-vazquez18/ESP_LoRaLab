"""Exercise grouped controlled faults without touching physical USB or radio."""

import asyncio
import io
import json
import zipfile
from collections import Counter
from copy import deepcopy
from hashlib import sha256

import pytest
from test_lab_faults_native import producer_library as producer_library
from test_multi_fragment_radio import Pair
from test_node_control_native import native_library as native_library

from lora_testbed import fault_accounting, fault_matrices
from lora_testbed.experiments_v2 import Radio, known_data, preview
from lora_testbed.host import Host
from lora_testbed.integration_matrices import MatrixRequest, compile_matrix
from lora_testbed.radio_runs import AckStimulusRunRequest, LabRadioRunRequest
from lora_testbed.run_protocol_v2 import ARM_WINDOW_US


def test_fault_plans_preserve_required_variants_and_planned_target():
    for identifier, counts in (
        ("SEC-02", {"C1": 6, "C2": 6}),
        ("SEC-03", {"C1": 6, "C2": 6}),
        ("PKT-02", {"C1": 24, "C2": 24, "C3": 24, "C4": 24}),
        ("PKT-03", {"C1": 24, "C2": 24, "C3": 36, "C4": 24}),
    ):
        spec = MatrixRequest(catalog_id=identifier)
        plan = compile_matrix(spec)
        assert plan["full_plan"]
        assert Counter(case["group"] for case in plan["cases"]) == counts
        if identifier.startswith("PKT"):
            assert all(case["target_ordinal"] == 3 for case in plan["cases"])
            case = next(c for c in plan["cases"] if c["group"] == "C2")
            assert fault_matrices.selected_request(spec, case, 2).injection.message_id == 1
    replay_cases = compile_matrix(MatrixRequest(catalog_id="SEC-03"))["cases"]
    old_window = [case for case in replay_cases if case["group"] == "C2"]
    assert len(old_window) == 6
    assert {case["message_count"] for case in old_window} == {132}
    assert all(case["driver"] == "numbered_replay" for case in old_window)
    assert {case["replay_window"]["barrier_member"] for case in old_window} == {131}
    assert {case["replay_window"]["minimum_later_originals"] for case in old_window} == {129}

    spec = MatrixRequest(catalog_id="SEC-02")
    cases = compile_matrix(spec)["cases"]
    offsets = {
        fault_matrices.selected_request(spec, case, 0).injection.byte_offset for case in cases
    }
    assert offsets == {40, 104}


def test_retry_plan_retains_authored_profile_and_serialized_budget():
    spec = MatrixRequest(catalog_id="PKT-03")
    cases = compile_matrix(spec)["cases"]
    assert len(cases) == 108
    assert {
        (c["direction"], c["repetition"], c["max_retries"], c["action"])
        for c in cases
        if c["group"] == "C3"
    } == {
        (direction, repeat, retries, action)
        for direction in ("A_TO_B", "B_TO_A")
        for repeat in (1, 2, 3)
        for retries in (1, 2)
        for action in ("suppressed_ack", *fault_matrices.ACK_STIMULI)
    }
    for case in cases:
        target = case["group"] != "C1"
        request = fault_matrices.selected_request(spec, case, 2)
        budget = case["retry_budget"]
        assert case["message_count"] == 10
        assert case["repetition"] in (1, 2, 3)
        assert request.message_bytes == 321 and request.link.fragment_payload_bytes == 160
        assert request.security == "aes128_gcm" and request.radio == Radio()
        assert request.timeout_ms == budget["member_max_duration_ms"]
        planned_timing = preview(request.plan())["timing"]
        assert request.timeout_ms == planned_timing["recommended_max_duration_ms"]
        assert budget["receiver_arm_window_us"] == ARM_WINDOW_US
        assert budget["serialized_radio_window_bound_ms"] == (
            request.timeout_ms + ARM_WINDOW_US // 1000
        ) * (12 if target else 10)
        assert budget["maximum_attempts_per_fragment"] == request.link.max_retries + 1
        assert budget["ack_timeout_us"] == (
            20000 + budget["ack_airtime_us"] + 80000 if request.link.ack_mode == "stop_wait" else 0
        )
        if target:
            assert case["target_role"] == request.direction[-1] and case["target_ordinal"] == 3
            assert case["target_fragment_index"] == 1
            if isinstance(request, AckStimulusRunRequest):
                assert case["ack_suppression_scope"] == {
                    "valid_ack_suppression": "not_selected",
                    "invalid_or_wrong_reference_ack": "planned",
                    "effect": request.effect,
                }
            else:
                assert request.injection.fragment_index == 1
                if case["group"] == "C3":
                    assert request.injection.action == "drop_ack"
                    assert case["ack_suppression_scope"] == {
                        "valid_ack_suppression": "planned",
                        "invalid_or_wrong_reference_ack": "unverified",
                    }
        else:
            assert not isinstance(request, fault_matrices.RETRY_FAULT_REQUESTS)


def test_packet_member_profile_is_shared_by_all_fault_families():
    spec = MatrixRequest(catalog_id="PKT-02")
    cases = compile_matrix(spec)["cases"]
    for case in cases:
        for ordinal in (0, 2):
            request = fault_matrices.selected_request(spec, case, ordinal, numbered=True)
            one_message = preview(request.plan())["timing"]
            assert request.plan().spec.message_count == 1
            assert request.radio == Radio()
            assert request.timeout_ms == one_message["recommended_max_duration_ms"] == 120000
            if case["fragment_payload_bytes"] == 160:
                assert one_message["required_max_duration_ms"] == 6069


def assert_immediate_replay_evidence(fault, expected):
    receiver = fault["receiver"]
    indices = {
        name: [
            i
            for i, row in enumerate(fault["events"])
            if row["role"] == receiver and row["name"] == name
        ]
        for name in ("rx.frame", "rx.accepted", "rx.rejected")
    }
    _, replayed = indices["rx.frame"]
    [accepted] = indices["rx.accepted"]
    [rejected] = indices["rx.rejected"]
    assert fault_accounting.assess(fault, expected)["outcome"] == "pass"

    wrong_window = deepcopy(fault)
    wrong_window["events"][rejected]["data"]["reason"] = "too_old"
    missing_insertion = deepcopy(fault)
    del missing_insertion["events"][accepted]
    late_insertion = deepcopy(fault)
    late_insertion["events"][accepted]["data"]["accepted_us"] = fault["events"][replayed]["data"][
        "rx_done_us"
    ]
    extra_arrival = deepcopy(fault)
    extra_arrival["events"].append(deepcopy(fault["events"][replayed]))

    for observed, check in (
        (wrong_window, "expected_receiver_rejection"),
        (missing_insertion, "exactly_one_rejected_replay_after_insertion"),
        (late_insertion, "exactly_one_rejected_replay_after_insertion"),
        (extra_arrival, "exactly_one_rejected_replay_after_insertion"),
    ):
        assessment = fault_accounting.assess(observed, expected)
        assert assessment["outcome"] == "inconclusive", check
        assert any(
            row["code"] == check and row["outcome"] == "inconclusive"
            for row in assessment["checks"]
        )


@pytest.mark.parametrize(
    ("identifier", "group", "direction"),
    [
        ("SEC-03", "C1", "A_TO_B"),
        ("SEC-03", "C1", "B_TO_A"),
        ("SEC-02", "C1", "A_TO_B"),
        ("SEC-02", "C1", "B_TO_A"),
        ("SEC-02", "C2", "A_TO_B"),
        ("SEC-02", "C2", "B_TO_A"),
    ],
)
def test_security_cases_reuse_three_bound_child_runs(
    tmp_path, native_library, identifier, group, direction
):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, native_library, lab=True)
        bridge = None
        try:
            await pair.connect()
            bridge = asyncio.create_task(pair.bridge())
            spec = MatrixRequest(
                catalog_id=identifier, groups=[group], directions=[direction], repetitions=1
            )
            started = await host.start_procedure_matrix(spec)
            with pytest.raises(RuntimeError, match="owns"):
                await host.start_lab_trial(None)
            async with asyncio.timeout(35):
                await host.procedures.task
            saved = host.procedures.get(started["id"])
            assert saved["status"] == "completed", saved
            assert saved["cases"][0]["assessment"] == "pass", saved
            for case in saved["cases"]:
                if not case["ready"]:
                    assert not case.get("trial_ids")
                    continue
                [identifier_] = case["trial_ids"]
                trial = host.lab_trials.get(identifier_)
                assert trial["outcome"] == "pass"
                assert trial["enclosing_procedure_id"] == saved["id"]
                assert set(trial["children"]) == {"before", "fault", "after"}
                children = {
                    name: host.radio.get(run_id) for name, run_id in trial["children"].items()
                }
                assert all(child["cleanup"]["confirmed"] for child in children.values())
                assert len({child["session_id"] for child in children.values()}) == 3
                if identifier == "SEC-03":
                    fault = children["fault"]
                    assert fault_accounting.matched_controls(
                        children["before"], fault, children["after"]
                    )
                    assert_immediate_replay_evidence(fault, known_data(spec.seed, 1, 64))
                if identifier == "SEC-02":
                    checks = {row["code"]: row["outcome"] for row in trial["checks"]}
                    for code in (
                        "matched_before_and_after_controls",
                        "confirmed_target_transmission",
                        "matching_crc_valid_arrival",
                        "expected_receiver_rejection",
                        "changed_wire_digest",
                    ):
                        assert checks[code] == "pass", (code, trial["checks"])
                    receiver = children["fault"]["receiver"]
                    rejected = [
                        e["data"]
                        for e in children["fault"]["events"]
                        if e.get("role") == receiver and e.get("name") == "rx.rejected"
                    ]
                    assert rejected and all(r["stage"] == "authentication" for r in rejected)
                    assert children["fault"]["summaries"][receiver]["delivered_messages"] == 0
                wire = host.radio.content(trial["children"]["fault"], "wire").read_text()
                assert '"tx_key_hex":' not in wire and '"rx_key_hex":' not in wire
            assert not saved["hardware_validated"] and not host.busy
        finally:
            if bridge:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("direction", ["A_TO_B", "B_TO_A"])
def test_intact_packet_retains_exact_archive_and_fragment_lengths(
    tmp_path, native_library, direction
):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, native_library)
        bridge = None
        try:
            await pair.connect()
            bridge = asyncio.create_task(pair.bridge())
            spec = MatrixRequest(
                catalog_id="PKT-02",
                groups=["C1"],
                directions=[direction],
                messages_per_case=1,
                repetitions=1,
            )
            started = await host.start_procedure_matrix(spec)
            async with asyncio.timeout(60):
                await host.procedures.task
            saved = host.procedures.get(started["id"])
            assert saved["assessment"] == "pass", saved
            assert not saved["hardware_validated"]
            assert [
                (
                    row["fragment_payload_bytes"],
                    row["measurements"]["intact_packets"][0]["expected_fragment_lengths"][-1],
                )
                for row in saved["cases"]
            ] == [(16, 16), (64, 48), (160, 80), (199, 6)]

            case = saved["cases"][-1]
            [identifier] = case["run_ids"]
            request = fault_matrices.selected_request(spec, case, 0)
            result = host.radio.get(identifier)
            assert result["cleanup"]["confirmed"]
            assert case["measurements"]["intact_packets"][0]["archive_matches"] == {
                "source": True,
                "recovered": True,
            }
            archive = host.radio.content(identifier, "recovered")
            archive.write_bytes(b"x" * 1200)
            reviewed = fault_matrices.intact_packet_evidence(result, request, host.radio.content)
            assert reviewed["outcome"] == "inconclusive"
        finally:
            if bridge:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())


def test_packet_fault_targets_third_workload_and_preserves_other_deliveries(
    tmp_path, native_library, monkeypatch
):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, native_library, lab=True)
        bridge = None
        try:
            await pair.connect()
            bridge = asyncio.create_task(pair.bridge())
            spec = MatrixRequest(
                catalog_id="PKT-02",
                groups=["C2"],
                directions=["A_TO_B"],
                messages_per_case=4,
                repetitions=1,
            )
            started = await host.start_procedure_matrix(spec)
            async with asyncio.timeout(60):
                await host.procedures.task
            saved = host.procedures.get(started["id"])
            [case] = saved["cases"]
            assert saved["assessment"] == "pass", saved
            measurements = case["measurements"]
            assert measurements["message_outcomes"] == ["pass"] * 4
            assert measurements["target_ordinal"] == 3
            records = [host.radio.get(i) for i in case["run_ids"]]
            assert [r["message_id"] for r in records] == [1, 2, 3, 4]
            assert len({r["wire_run_id"] for r in records}) == 1
            assert len({r["security"]["key_set_id"] for r in records}) == 1
            assert {r["session_id"] for r in records} == {measurements["session_id"]}
            assert len({r["id"] for r in records}) == 4
            assert all(records[i]["verification"]["bytes_equal"] for i in (0, 1, 3))
            assert all(r["cleanup"]["session_retained"] for r in records[:-1])
            assert records[-1]["cleanup"]["confirmed"] and not host.busy
            assert all(not node.rf_run_id for node in host.physical.values())
            fault = records[2]
            assert fault["missing_evidence"]["missing_indexes"] == [4]
            assert fault["summaries"]["B"]["delivered_messages"] == 0
            assert fault["plan"]["spec"]["source_seed"] == spec.seed
            expected = known_data(spec.seed, 3, 1200)
            changed = deepcopy(fault)
            accepted = [event for event in changed["events"] if event["name"] == "rx.accepted"]
            changed["events"].remove(accepted[-1])
            findings = fault_accounting.assess(changed, expected)
            assert findings["outcome"] == "inconclusive"
            assert any(
                check["code"] == "all_other_fragments_inserted_once"
                and check["outcome"] == "inconclusive"
                for check in findings["checks"]
            )
            changed = deepcopy(fault)
            next(event for event in changed["events"] if event["name"] == "message.result")["data"][
                "status"
            ] = "delivered"
            assert fault_accounting.assess(changed, expected)["outcome"] == "fail"

        finally:
            if bridge:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    monkeypatch.setattr(fault_matrices, "PACKET_FRAGMENT_SIZES", (160,))
    asyncio.run(scenario())


@pytest.mark.parametrize(
    "group,expected_check",
    [
        ("C3", "exactly_one_rejected_duplicate_after_insertion"),
        ("C4", "complete_reversed_block"),
    ],
)
def test_same_session_packet_control_preserves_its_own_arrival_evidence(
    tmp_path, native_library, monkeypatch, group, expected_check
):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, native_library, lab=True)
        bridge = None
        try:
            await pair.connect()
            bridge = asyncio.create_task(pair.bridge())
            spec = MatrixRequest(
                catalog_id="PKT-02",
                groups=[group],
                directions=["B_TO_A"],
                messages_per_case=4,
                repetitions=1,
            )
            started = await host.start_procedure_matrix(spec)
            async with asyncio.timeout(60):
                await host.procedures.task
            saved = host.procedures.get(started["id"])
            [case] = saved["cases"]
            assert case["assessment"] == "pass", case
            members = case["measurements"]["members"]
            assert [m["first_frame_seq"] for m in members] == [1, 8, 15, 22]
            assert [m["last_frame_seq"] for m in members] == [7, 14, 21, 28]
            actual = host.procedures.evidence(saved["id"], case_id=case["id"])
            injected = next(row["document"] for row in actual if "packet_fault" in row["document"])
            assert injected["message_id"] == 3
            assert any(
                row["code"] == expected_check and row["outcome"] == "pass"
                for row in injected["packet_fault"]["checks"]
            )
            assert injected["packet_fault"]["delivery"]["archive_matches"] == {
                "source": True,
                "recovered": True,
            }
            measures = case["measurements"]
            assert measures["idle_memory"]["tracked_resources_restored"] is True
            assert measures["members"][3]["assessment"] == "pass"
            target = measures["fragment_members"][2]
            assert target["controlled_fault"] == case["action"]
            assert target["missing_indexes"] == []
            order = [0, 1, 2, 3, 4, 5, 6]
            if group == "C3":
                assert target["arrival_order"] == [0, 1, *order[1:]]
                assert target["accepted_indexes"] == order
            else:
                reversed_block = [0, 4, 3, 2, 1, 5, 6]
                assert target["arrival_order"] == target["accepted_indexes"] == reversed_block
            assert all(not node.rf_run_id for node in host.physical.values())
        finally:
            if bridge:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    monkeypatch.setattr(fault_matrices, "PACKET_FRAGMENT_SIZES", (199,))
    asyncio.run(scenario())


def test_cancellation_between_members_closes_retained_session(
    tmp_path, native_library, monkeypatch
):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, native_library)
        bridge = None
        reached_next = asyncio.Event()
        original_start = host.radio.start

        async def hold_before_next(request, *, numbered=None):
            if numbered and numbered.next_message == 2:
                reached_next.set()
                await asyncio.Event().wait()
            return await original_start(request, numbered=numbered)

        monkeypatch.setattr(host.radio, "start", hold_before_next)
        try:
            await pair.connect()
            bridge = asyncio.create_task(pair.bridge())
            spec = MatrixRequest(
                catalog_id="PKT-02",
                groups=["C1"],
                directions=["A_TO_B"],
                messages_per_case=2,
                repetitions=1,
            )
            started = await host.start_procedure_matrix(spec)
            async with asyncio.timeout(30):
                await reached_next.wait()
                assert all(node.rf_run_id for node in host.physical.values())
                stopped = await host.procedures.stop(expected_run_id=started["id"])
            assert stopped["status"] == "cancelled"
            [case] = stopped["cases"]
            assert len(case["run_ids"]) == 1
            assert all(not node.rf_run_id for node in host.physical.values())
            for role in "AB":
                status = await host.physical[role].request("status.get")
                assert status["state"] == "idle" and not status["security_ready"]
            assert not host.busy
        finally:
            if bridge:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    monkeypatch.setattr(fault_matrices, "PACKET_FRAGMENT_SIZES", (199,))
    asyncio.run(scenario())


@pytest.mark.parametrize("direction,sender", [("A_TO_B", "A"), ("B_TO_A", "B")])
@pytest.mark.parametrize("custody_failure", [None, "readback", "retirement"])
def test_numbered_timeout_retires_only_an_independently_archived_source(
    tmp_path, native_library, monkeypatch, custody_failure, direction, sender
):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, native_library, lab=True)
        suppressed = []
        tx_done = native_library.native_radio_tx_done
        retrieve, command = host.radio.retrieve, host.radio.command

        def complete(*args):
            role, frame = pair.frames[-1]
            target = (int.from_bytes(frame[20:24], "big"), int.from_bytes(frame[24:26], "big"))
            if role == sender and target == (2, 3) and not suppressed:
                suppressed.append(target)
            else:
                tx_done(*args)

        async def read_source(record, role, kind):
            if custody_failure == "readback" and record["message_id"] == 2 and kind == "source":
                raise ValueError("fixture cannot read the source")
            return await retrieve(record, role, kind)

        async def request_command(record, role, name, args=None, **options):
            if (
                custody_failure == "retirement"
                and record["message_id"] == 2
                and name == "artifact.delete"
            ):
                raise ValueError("fixture cannot retire the source")
            return await command(record, role, name, args, **options)

        monkeypatch.setattr(native_library, "native_radio_tx_done", complete)
        monkeypatch.setattr(host.radio, "retrieve", read_source)
        monkeypatch.setattr(host.radio, "command", request_command)
        await pair.connect()
        bridge = asyncio.create_task(pair.bridge())
        try:
            spec = MatrixRequest(
                catalog_id="PKT-02",
                groups=["C4"],
                directions=[direction],
                repetitions=1,
                messages_per_case=4,
            )
            started = await host.start_procedure_matrix(spec)
            async with asyncio.timeout(25):
                await host.procedures.task
            run = host.procedures.get(started["id"])
            [case] = run["cases"]
            assert suppressed == [(2, 3)]
            assert case["assessment"] != "pass"
            assert not host.busy and all(not node.rf_run_id for node in host.physical.values())
            assert len(case["run_ids"]) == 2
            child = host.radio.get(case["run_ids"][-1])
            original = child["prepared"][sender]
            assert child["message_id"] == 2 and child["status"] == "failed"
            assert child["failure_stage"] == "retrieving"
            assert child["error"] == "Node A stopped with timeout"
            recovery = child["timeout_source_recovery"]
            assert recovery["initiating_error"] == child["error"]
            assert recovery["artifact_id"] == original["artifact_id"]
            assert not child.get("verification")
            if custody_failure == "readback":
                assert recovery["status"] == "unavailable"
                assert recovery["error"] == "fixture cannot read the source"
                assert set(child["saved_files"]) == {"wire"}
                assert not child["cleanup"].get("retired_data_artifacts")
            else:
                payload = known_data(spec.seed, 2, 1200)
                assert recovery["status"] == "verified"
                assert recovery["sha256"] == sha256(payload).hexdigest() == original["sha256"]
                assert host.radio.content(child["id"], "source").read_bytes() == payload
                assert set(child["saved_files"]) == {"source", "wire"}
                retirement = child["cleanup"]["retired_data_artifacts"][sender]
                assert retirement["confirmed"] is (custody_failure is None)
                if custody_failure:
                    assert retirement["error"] == "fixture cannot retire the source"
            for role, node in host.physical.items():
                status = await node.request("status.get")
                assert status["state"] == "idle" and not status["security_ready"]
                artifacts = (await node.request("artifact.list"))["artifacts"]
                if role == sender and custody_failure:
                    [remaining] = artifacts
                    assert remaining["artifact_id"] == original["artifact_id"]
                else:
                    assert artifacts == []
            if custody_failure != "retirement":
                memory = case["measurements"]["idle_memory"]
                assert memory["tracked_resources_restored"] is (custody_failure is None)
            logs = host.procedures.evidence(run["id"], case_id=case["id"])
            [link] = [
                row["document"]
                for row in logs
                if row["document"].get("child_run_id") == child["id"]
            ]
            assert link["timeout_source_recovery"] == recovery
            assert link["error"] == child["error"]
        finally:
            bridge.cancel()
            await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    monkeypatch.setattr(fault_matrices, "PACKET_FRAGMENT_SIZES", (199,))
    asyncio.run(scenario())


def test_retry_exhaustion_accounts_for_every_attempt_timeout_and_missing_fragment(
    tmp_path, native_library
):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, native_library, lab=True)
        bridge = None
        try:
            await pair.connect()
            bridge = asyncio.create_task(pair.bridge())
            spec = MatrixRequest(
                catalog_id="PKT-03",
                groups=["C4"],
                directions=["B_TO_A"],
                messages_per_case=1,
                repetitions=1,
            )
            preview = host.procedures.matrix_preview(spec, host.radio)
            assert preview["ready_case_count"] == 4
            started = await host.start_procedure_matrix(spec)
            async with asyncio.timeout(75):
                await host.procedures.task
            saved = host.procedures.get(started["id"])
            assert saved["status"] == "completed" and saved["assessment"] == "pass", saved
            assert not saved["hardware_validated"]
            for case in saved["cases"]:
                [identifier] = case["trial_ids"]
                trial = host.lab_trials.get(identifier)
                assert trial["outcome"] == "pass" and case["cleanup_verified"]
                fault = host.radio.get(trial["children"]["fault"])
                assert fault["summaries"]["A"]["delivered_messages"] == 0
                request = LabRadioRunRequest.model_validate(trial["request"])
                before, after = (
                    host.radio.get(trial["children"][stage]) for stage in ("before", "after")
                )
                member = fault_matrices.retry_member_evidence(
                    fault,
                    request,
                    host.radio.content,
                    ordinal=1,
                    expected_bindings=saved["physical_bindings"],
                    controls=(before, after),
                )
                assert member["outcome"] == "pass", member["checks"]
                assert member["controls"]["verified"] and member["cleanup_verified"]
                assert member["metrics"]["delivered_messages"] == 0
                assert (
                    member["missing_fragment_indexes"]
                    == fault["missing_evidence"]["missing_indexes"]
                )
                assert (
                    0
                    < member["metrics"]["receiver_observation_to_summary_us"]
                    <= (request.timeout_ms * 1000 + ARM_WINDOW_US)
                )
                case_result = fault_matrices.retry_case_evidence(case, [member])
                assert case_result["assessment"] == "pass"
                assert case_result["measurements"]["totals"]["complete_message_ratio"] == 0
                assert all(
                    host.radio.get(trial["children"][name])["verification"]["bytes_equal"]
                    for name in ("before", "after")
                )
                if case["ack_mode"] == "none":
                    assert fault["missing_evidence"]["missing_indexes"] == [1]
                    continue
                assert fault["missing_evidence"]["missing_indexes"] == [1, 2]
                targets = fault["lab"]["exhaustion_targets"]
                count = 1 + case["max_retries"]
                assert len(targets) == fault["lab"]["report"]["count"] == count
                assert [entry["attempt_index"] for entry in targets] == list(range(1, count + 1))
                assert len({entry["injection_id"] for entry in targets}) == count
                assert {entry["state"] for entry in fault["lab"]["report"]["entries"]} == {
                    "applied"
                }
                seq = fault["lab"]["report"]["entries"][0]["target_frame_seq"]
                acks = [
                    event
                    for event in fault["events"]
                    if event["name"] == "ack.result" and event["data"]["acked_frame_seq"] == seq
                ]
                assert [event["data"]["status"] for event in acks] == ["timeout"] * count
                assert [event["data"]["attempt_index"] for event in acks] == list(
                    range(1, count + 1)
                )
                expected = known_data(spec.seed, 1, 321)
                incomplete = deepcopy(fault)
                incomplete["events"].remove(acks[-1])
                assert fault_accounting.assess(incomplete, expected)["outcome"] == "inconclusive"
        finally:
            if bridge:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("direction", ["A_TO_B", "B_TO_A"])
def test_protected_first_drop_binds_exact_retry_ack_and_recovery(
    tmp_path, native_library, direction
):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, native_library, lab=True)
        bridge = None
        try:
            await pair.connect()
            bridge = asyncio.create_task(pair.bridge())
            spec = MatrixRequest(
                catalog_id="PKT-03",
                groups=["C2"],
                directions=[direction],
                messages_per_case=1,
                repetitions=1,
            )
            preview = host.procedures.matrix_preview(spec, host.radio)
            case = next(row for row in preview["cases"] if row["variant"] == "dropped_stop_wait_1")
            case_ids = [case["id"]]
            selected = host.procedures.matrix_preview(spec, host.radio, case_ids=case_ids)
            started = await host.start_procedure_matrix(
                spec, case_ids=case_ids, expected_plan_sha256=selected["sha256"]
            )
            async with asyncio.timeout(30):
                await host.procedures.task
            saved = host.procedures.get(started["id"])
            [case] = saved["cases"]
            [trial_id] = case["trial_ids"]
            trial = host.lab_trials.get(trial_id)
            before, fault, after = (
                host.radio.get(trial["children"][stage]) for stage in ("before", "fault", "after")
            )
            request = LabRadioRunRequest.model_validate(trial["request"])

            def project(record, controls=(before, after)):
                return fault_matrices.retry_member_evidence(
                    record,
                    request,
                    host.radio.content,
                    ordinal=1,
                    expected_bindings=saved["physical_bindings"],
                    controls=controls,
                )

            observed = project(fault)
            assert observed["outcome"] == "pass", observed["checks"]
            expected = {
                "data_originals": 3,
                "data_attempts": 4,
                "data_retries": 1,
                "retry_wire_bytes": 216,
                "ack_successes": 3,
                "ack_timeouts": 1,
                "delivered_messages": 1,
                "receiver_duplicates": 0,
            }
            assert {key: observed["metrics"][key] for key in expected} == expected
            assert observed["controls"]["verified"]
            assert observed["expected_source_sha256"] == fault["verification"]["sha256"]
            entries = list(host.procedures.all_evidence(saved["id"], case_id=case["id"]))
            attachments = dict(
                fault_matrices.retry_case_exports(saved, case, entries, host.radio, host.lab_trials)
            )
            inventory = json.loads(attachments.pop("radio-index.json"))
            assert inventory["case_id"] == case["id"]
            assert [row["stage"] for row in inventory["children"]] == ["before", "fault", "after"]
            for row in inventory["children"]:
                archive = attachments[row["name"]]
                identifier = trial["children"][row["stage"]]
                assert (
                    row["radio_run_id"] == identifier
                    and sha256(archive).hexdigest() == row["sha256"]
                )
                with zipfile.ZipFile(io.BytesIO(archive)) as nested:
                    archived = json.loads(nested.read("run.json"))
                    assert archived["id"] == identifier
                    assert (
                        sha256(nested.read(f"{identifier}.ndjson")).hexdigest()
                        == archived["wire_sha256"]
                    )
                    for kind in ("source", "recovered"):
                        raw = nested.read(f"{identifier}.{kind}.bin")
                        assert raw == known_data(request.source_seed, 1, 321)
            missing = deepcopy(entries)
            link = next(row["document"] for row in missing if row["document"].get("trial_id"))
            link["child_wire_sha256"]["fault"] = "0" * 64
            partial_zip = dict(
                fault_matrices.retry_case_exports(saved, case, missing, host.radio, host.lab_trials)
            )
            partial_index = json.loads(partial_zip["radio-index.json"])["children"]
            assert "unavailable_reason" in partial_index[1]
            assert all(partial_index[index]["name"] in partial_zip for index in (0, 2))
            partial = fault_matrices.retry_case_evidence({**case, "message_count": 10}, [observed])
            assert partial["assessment"] == "inconclusive"
            assert partial["measurements"]["undispatched_ordinals"] == list(range(2, 11))
            assert all(value is None for value in partial["measurements"]["totals"].values())
            [timeout] = [
                row
                for row in fault["events"]
                if row["role"] == fault["sender"]
                and row["name"] == "ack.result"
                and row["data"]["status"] == "timeout"
            ]
            incomplete = deepcopy(fault)
            incomplete["events"].remove(timeout)
            assert project(incomplete)["outcome"] == "inconclusive"
            assert project(fault, (before, None))["outcome"] == "inconclusive"
            mismatched = deepcopy(fault)
            mismatched["applied_settings"][fault["receiver"]]["radio"]["tx_power_dbm"] = 2
            assert project(mismatched)["outcome"] == "inconclusive"
        finally:
            if bridge:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("direction", ["A_TO_B", "B_TO_A"])
def test_suppressed_ack_requires_retry_and_peer_ack_evidence(tmp_path, native_library, direction):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, native_library, lab=True)
        bridge = None
        try:
            await pair.connect()
            bridge = asyncio.create_task(pair.bridge())
            spec = MatrixRequest(
                catalog_id="PKT-03",
                groups=["C3"],
                directions=[direction],
                messages_per_case=1,
                repetitions=1,
            )
            case_ids = [
                row["id"]
                for row in compile_matrix(spec)["cases"]
                if row["action"] == "suppressed_ack"
            ]
            plan = host.procedures.matrix_preview(spec, host.radio, case_ids=case_ids)
            started = await host.start_procedure_matrix(
                spec, expected_plan_sha256=plan["sha256"], case_ids=case_ids
            )
            async with asyncio.timeout(40):
                await host.procedures.task
            saved = host.procedures.get(started["id"])
            assert saved["status"] == "completed" and saved["assessment"] == "pass", saved
            assert not saved["hardware_validated"]
            assert {case["max_retries"] for case in saved["cases"]} == {1, 2}
            for case in saved["cases"]:
                [identifier] = case["trial_ids"]
                trial = host.lab_trials.get(identifier)
                fault = host.radio.get(trial["children"]["fault"])
                [target] = fault["lab"]["report"]["entries"]
                expected = known_data(spec.seed, 1, 321)
                assert fault_accounting.assess(fault, expected)["outcome"] == "pass"
                request = LabRadioRunRequest.model_validate(trial["request"])
                before, after = (
                    host.radio.get(trial["children"][stage]) for stage in ("before", "after")
                )
                member = fault_matrices.retry_member_evidence(
                    fault,
                    request,
                    host.radio.content,
                    ordinal=1,
                    expected_bindings=saved["physical_bindings"],
                    controls=(before, after),
                )
                assert member["outcome"] == "pass", member["checks"]
                assert request.radio == Radio() and member["controls"]["verified"]
                assert member["controlled_action"] == "drop_ack"
                assert (
                    member["receiver_retry_classification"]["classification"] == "retry_duplicate"
                )
                metrics = member["metrics"]
                assert metrics["data_originals"] == metrics["ack_successes"] == 3
                assert metrics["data_attempts"] == 4 and metrics["ack_timeouts"] == 1
                assert metrics["receiver_duplicates"] == metrics["delivered_messages"] == 1
                case_result = fault_matrices.retry_case_evidence(case, [member])
                assert case_result["assessment"] == "pass"
                assert case_result["measurements"]["ack_suppression_scope"] == {
                    "valid_ack_suppression": "verified",
                    "invalid_or_wrong_reference_ack": "unverified",
                }
                entries = host.procedures.all_evidence(saved["id"], case_id=case["id"])
                assets = dict(
                    fault_matrices.retry_case_exports(
                        saved, case, entries, host.radio, host.lab_trials
                    )
                )
                index = json.loads(assets["radio-index.json"])
                assert [row["stage"] for row in index["children"]] == ["before", "fault", "after"]
                for row in index["children"]:
                    raw = assets[row["name"]]
                    assert sha256(raw).hexdigest() == row["sha256"]
                    with zipfile.ZipFile(io.BytesIO(raw)) as bundle:
                        assert bundle.read(f"{row['radio_run_id']}.recovered.bin") == expected
                duplicated = deepcopy(fault)
                [original_delivery] = [
                    row
                    for row in fault["events"]
                    if row["role"] == fault["receiver"] and row["name"] == "message.result"
                ]
                duplicated["events"].append(deepcopy(original_delivery))
                assert fault_accounting.assess(duplicated, expected)["outcome"] == "fail"
                duplicate_before_insertion = deepcopy(fault)
                [insertion] = [
                    row
                    for row in duplicate_before_insertion["events"]
                    if row["role"] == fault["receiver"]
                    and row["name"] == "rx.accepted"
                    and row["data"]["frame_seq"] == target["target_frame_seq"]
                ]
                insertion["event_seq"] += 100
                assert (
                    fault_accounting.assess(duplicate_before_insertion, expected)["outcome"]
                    == "inconclusive"
                )

                [timeout, received] = [
                    row
                    for row in fault["events"]
                    if row["role"] == fault["sender"]
                    and row["name"] == "ack.result"
                    and row["data"]["acked_frame_seq"] == target["target_frame_seq"]
                ]
                ack_sequence = received["data"]["ack_frame_seq"]
                [ack_tx] = [
                    row
                    for row in fault["events"]
                    if row["role"] == fault["receiver"]
                    and row["name"] == "tx.attempt"
                    and row["data"]["frame_type"] == "ack"
                    and row["data"]["frame_seq"] == ack_sequence
                ]
                [ack_rx] = [
                    row
                    for row in fault["events"]
                    if row["role"] == fault["sender"]
                    and row["name"] == "rx.frame"
                    and row["data"]["frame_type"] == "ack"
                    and row["data"]["frame_seq"] == ack_sequence
                ]

                for event, check in (
                    (timeout, "suppressed_ack_attempt_outcomes"),
                    (ack_tx, "matching_peer_ack_after_retry"),
                    (ack_rx, "matching_peer_ack_after_retry"),
                ):
                    incomplete = deepcopy(fault)
                    incomplete["events"].remove(event)
                    assessment = fault_accounting.assess(incomplete, expected)
                    assert assessment["outcome"] == "inconclusive", check
                    assert any(
                        row["code"] == check and row["outcome"] == "inconclusive"
                        for row in assessment["checks"]
                    )
                incomplete = deepcopy(fault)
                incomplete["summaries"][fault["receiver"]]["duplicates"] = 0
                assessment = fault_accounting.assess(incomplete, expected)
                assert assessment["outcome"] == "inconclusive"
                assert any(
                    row["code"] == "duplicate_classification_without_reinsertion"
                    and row["outcome"] == "inconclusive"
                    for row in assessment["checks"]
                )
        finally:
            if bridge:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())


def test_fixed_producer_preflight_requires_exact_fresh_health(tmp_path, native_library):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, native_library, lab=True)
        try:
            await pair.connect()
            host.physical["A"].health.capability_availability.resource_limits["lab_producers"] = {
                "profile": "finite_lab_producers_v1",
                "schema_sha256": "0" * 64,
            }
            for catalog, group, wanted in (
                ("SEC-03", "C2", {"old_window_replay"}),
                ("PKT-03", "C3", set(fault_matrices.ACK_STIMULI)),
            ):
                spec = MatrixRequest(catalog_id=catalog, groups=[group], repetitions=1)
                cases = host.procedures.matrix_preview(spec, host.radio)["cases"]
                assert {case["action"] for case in cases if not case["ready"]} == wanted
                assert all(
                    any("Node A needs the exact lab" in blocker for blocker in case["blockers"])
                    for case in cases
                    if not case["ready"]
                )
            assert not host.busy and all(not node.rf_run_id for node in host.physical.values())
        finally:
            await host.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("direction", ["A_TO_B", "B_TO_A"])
def test_numbered_replay_advances_originals_and_verifies_fresh_delivery(
    tmp_path, producer_library, direction
):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, producer_library, lab=True)
        await pair.connect()
        bridge = asyncio.create_task(pair.bridge())
        try:
            spec = MatrixRequest(
                catalog_id="SEC-03", groups=["C2"], directions=[direction], repetitions=1
            )
            preview = host.procedures.matrix_preview(spec, host.radio)
            [planned] = preview["cases"]
            assert planned["ready"], planned
            started = await host.start_procedure_matrix(spec)
            async with asyncio.timeout(210):
                await host.procedures.task
            saved = host.procedures.get(started["id"])
            [case] = saved["cases"]
            assert case["status"] == "completed" and case["assessment"] == "pass", (
                case["reason"],
                case.get("measurements", {}).get("replay"),
                len(case.get("measurements", {}).get("members", [])),
            )
            evidence = case["measurements"]
            assert len(case["run_ids"]) == 133 and len(evidence["members"]) == 132
            assert [entry["member"] for entry in evidence["members"]] == list(range(1, 133))
            assert len({entry["session_id"] for entry in evidence["members"]}) == 1
            assert len({entry["key_set_id"] for entry in evidence["members"]}) == 1
            assert evidence["replay"]["later_originals"] == 130
            assert evidence["replay"]["outcome"] == "pass"
            assert evidence["fresh_control"]["outcome"] == "pass"
            assert case["cleanup_verified"] and not host.busy
            assert not saved["hardware_validated"]
            for entry in evidence["members"]:
                payload = known_data(spec.seed, entry["member"], 64)
                assert host.radio.content(entry["run_id"], "source").read_bytes() == payload
                assert host.radio.content(entry["run_id"], "recovered").read_bytes() == payload
            target = host.radio.get(case["run_ids"][130])
            wrong = deepcopy(target)
            decision = next(event for event in wrong["events"] if event["name"] == "rx.rejected")
            decision["data"]["reason"] = "replay"
            changed = fault_accounting.numbered_replay_rejection(
                evidence["members"][:131], wrong, 129
            )
            assert changed["outcome"] == "inconclusive"
        finally:
            bridge.cancel()
            await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("direction", "effect", "retries"),
    [
        ("A_TO_B", "ack_bad_tag", 1),
        ("A_TO_B", "ack_wrong_reference", 2),
        ("B_TO_A", "ack_bad_tag", 2),
        ("B_TO_A", "ack_wrong_reference", 1),
    ],
)
def test_fixed_ack_stimulus_preserves_authored_target_and_recovers(
    tmp_path, producer_library, direction, effect, retries
):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, producer_library, lab=True)
        await pair.connect()
        bridge = asyncio.create_task(pair.bridge())
        try:
            spec = MatrixRequest(
                catalog_id="PKT-03",
                groups=["C3"],
                directions=[direction],
                messages_per_case=10,
                repetitions=1,
            )
            [selected] = [
                row["id"]
                for row in compile_matrix(spec)["cases"]
                if row["action"] == effect and row["max_retries"] == retries
            ]
            case_ids = [selected]
            preview = host.procedures.matrix_preview(spec, host.radio, case_ids=case_ids)
            assert preview["cases"][0]["ready"], preview
            started = await host.start_procedure_matrix(
                spec, case_ids=case_ids, expected_plan_sha256=preview["sha256"]
            )
            async with asyncio.timeout(95):
                await host.procedures.task
            run = host.procedures.get(started["id"])
            [case] = run["cases"]
            assert case["assessment"] == "pass", case["measurements"]
            assert case["cleanup_verified"] and not host.busy and not run["hardware_validated"]
            measures = case["measurements"]
            target = measures["members"][2]
            assert len(measures["members"]) == 10
            assert target["ordinal"] == 3 and target["controlled_action"] == effect
            assert all(
                member["ordinal"] == 3 or not member["targeted_drop"]
                for member in measures["members"]
            )
            assert target["controls"]["verified"]
            assert measures["ack_suppression_scope"]["invalid_or_wrong_reference_ack"] == "verified"
            metrics = target["metrics"]
            assert metrics["data_attempts"] == 4 and metrics["data_originals"] == 3
            assert metrics["ack_timeouts"] == 1 and metrics["ack_successes"] == 3
            assert metrics["receiver_duplicates"] == metrics["delivered_messages"] == 1
            fault = host.radio.get(target["run_id"])
            payload = known_data(spec.seed + 2, 1, 321)
            assert host.radio.content(fault["id"], "recovered").read_bytes() == payload
            detached = deepcopy(fault)
            detached["lab_producer"]["status"][direction[0]]["ack"]["sha256"] = "0" * 64
            assert fault_accounting.assess(detached, payload)["outcome"] == "inconclusive"
            entries = host.procedures.all_evidence(run["id"], case_id=case["id"])
            assets = dict(
                fault_matrices.retry_case_exports(run, case, entries, host.radio, host.lab_trials)
            )
            index = json.loads(assets["radio-index.json"])
            fault_index = next(row for row in index["children"] if row["stage"] == "fault")
            assert fault_index["radio_run_id"] == fault["id"]
            raw = assets[fault_index["name"]]
            assert sha256(raw).hexdigest() == fault_index["sha256"]
        finally:
            bridge.cancel()
            await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())
