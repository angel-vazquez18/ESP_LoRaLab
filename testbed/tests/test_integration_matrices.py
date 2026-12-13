"""Integration plan coverage and grouped execution over the shared physical host."""

import asyncio
from collections import Counter

import pytest
from test_multi_fragment_radio import Pair
from test_node_control_native import native_library as native_library

from lora_testbed.host import Host
from lora_testbed.integration_matrices import MatrixRequest, compile_matrix, link_request


def test_full_integration_plans_retain_variants_repetitions_and_transport():
    serial = compile_matrix(MatrixRequest(catalog_id="IF-01", transports=["native_usb", "uart"]))
    assert serial["full_plan"]
    assert {c["transport"] for c in serial["cases"]} == {"native_usb", "uart"}
    assert {
        (c["role"], c["transport"], c["cycles"])
        for c in serial["cases"]
        if c["variant"] == "valid_control_cycles"
    } == {(role, transport, 10) for role in "AB" for transport in ("native_usb", "uart")}
    assert any(c["variant"] == "split_every_boundary" for c in serial["cases"])

    spec = MatrixRequest(catalog_id="IF-02")
    link = compile_matrix(spec)
    assert Counter(c["group"] for c in link["cases"]) == {"C1": 6, "C2": 18, "C3": 6}
    assert sum(c["message_count"] for c in link["cases"] if c["group"] != "C3") == 2400
    assert link["sha256"] == compile_matrix(spec)["sha256"]
    assert {link_request(spec, c, 17).source_seed for c in link["cases"]} == {743, 744, 745}
    short = compile_matrix(MatrixRequest(catalog_id="IF-02", messages_per_case=2))
    assert not short["full_plan"] and short["sha256"] != link["sha256"]

    campaign = compile_matrix(MatrixRequest(catalog_id="IF-03"))
    assert campaign["case_count"] == 25
    assert all(
        c["campaign_cases"] == 6 and c["messages_per_case"] == 100 for c in campaign["cases"]
    )
    assert {c["variant"] for c in campaign["cases"] if c["group"] == "C6"} == {
        "restart_paused",
        "restart_active",
    }


def test_grouped_link_verifies_both_directions_and_recovers_from_peer_mismatch(
    tmp_path, native_library
):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, native_library)
        bridge = None
        try:
            spec = MatrixRequest(catalog_id="IF-02", repetitions=1, messages_per_case=2)
            assert host.procedures.matrix_preview(spec, host.radio)["ready_case_count"] == 0
            await pair.connect()
            bridge = asyncio.create_task(pair.bridge())
            plan = host.procedures.matrix_preview(spec, host.radio)
            assert plan["ready_case_count"] == plan["case_count"] == 10
            started = await host.start_procedure_matrix(spec)
            with pytest.raises(RuntimeError, match="owns"):
                await host.start_lab_trial(None)
            async with asyncio.timeout(20):
                await host.procedures.task
            saved = host.procedures.get(started["id"])
            assert saved["status"] == "completed" and saved["assessment"] == "pass"
            assert not saved["full_procedure_passed"] and not saved["hardware_validated"]
            assert all(c["assessment"] == "pass" for c in saved["cases"])
            children = [host.radio.get(i) for c in saved["cases"] for i in c["run_ids"]]
            assert len({r["session_id"] for r in children}) == 12
            assert (
                sum(bool((r.get("verification") or {}).get("bytes_equal")) for r in children) == 18
            )
            mismatch = [r for r in children if r.get("configuration_check") == "peer_mismatch"]
            assert len(mismatch) == 2
            assert all(r["failure_stage"] == "configuring" and not r["prepared"] for r in mismatch)
            assert len(pair.frames) == 18
            evidence = list(host.procedures.all_evidence(saved["id"]))
            child_evidence = [e["document"] for e in evidence if "child_run_id" in e["document"]]
            assert len(child_evidence) == 20 and all(e["wire_sha256"] for e in child_evidence)
            assert not host.busy
        finally:
            if bridge:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())


def test_if02_continues_after_verified_numbered_non_delivery(tmp_path, native_library, monkeypatch):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, native_library)
        original_start = host.radio.start

        async def start(request, *, numbered=None):
            if numbered and numbered.next_message == 2:
                pair.drop = "data"
            return await original_start(request, numbered=numbered)

        monkeypatch.setattr(host.radio, "start", start)
        await pair.connect()
        bridge = asyncio.create_task(pair.bridge())
        try:
            selected = MatrixRequest(
                catalog_id="IF-02",
                groups=["C1"],
                directions=["B_TO_A"],
                repetitions=1,
                messages_per_case=3,
            )
            launched = await host.start_procedure_matrix(selected)
            async with asyncio.timeout(25):
                await host.procedures.task
            result = host.procedures.get(launched["id"])
            [case] = result["cases"]
            assert case["assessment"] == "pass" and case["cleanup_verified"], case
            metrics = case["measurements"]
            assert metrics["verified_messages"] == 2 and metrics["observed_non_deliveries"] == 1
            assert metrics["unique_original_delivery_ratio"] == 2 / 3
            assert metrics["sender_transfer_window"]["duration_us"] > 0
            children = [host.radio.get(run_id) for run_id in case["run_ids"]]
            assert [row["message_id"] for row in children] == [1, 2, 3]
            assert len({row["session_id"] for row in children}) == 1
            assert children[1]["verification"] is None
            assert children[1]["missing_evidence"]["missing_indexes"] == [0]
            assert not result["hardware_validated"]
        finally:
            bridge.cancel()
            await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())


def test_serial_matrix_uses_one_node_and_preserves_unavailable_cases(tmp_path, native_library):
    async def scenario():
        host = Host(tmp_path)
        try:
            pair = Pair(host, native_library)
            await pair.connect()
            await host.physical["B"].close()
            spec = MatrixRequest(
                catalog_id="IF-01", groups=["C1", "C2"], repetitions=1, valid_cycles=2
            )
            plan = host.procedures.matrix_preview(spec, host.radio)
            assert plan["ready_case_count"] == 5
            started = await host.start_procedure_matrix(spec)
            async with asyncio.timeout(10):
                await host.procedures.task
            result = host.procedures.get(started["id"])
            assert result["status"] == "completed", result
            assert result["assessment"] == "inconclusive"
            assert set(result["physical_bindings"]) == {"A"}
            assert sum(c["status"] == "completed" for c in result["cases"]) == 5
            assert sum(c["status"] == "blocked" for c in result["cases"]) == 5
            rows = [
                row["document"]["record"]
                for row in host.procedures.all_evidence(result["id"])
                if row["document"]["direction"] == "node_to_host"
            ]
            errors = Counter(r["error"]["code"] for r in rows if not r["ok"])
            assert errors == {
                "NOT_OWNER": 2,
                "INVALID_ARGUMENT": 2,
                "UNSUPPORTED_COMMAND": 1,
                "MISSING_CAPABILITY": 1,
            }
            assert host.physical["A"].health.node_role == "A" and not host.busy
        finally:
            await host.close()

    asyncio.run(scenario())


def test_matrix_stop_waits_for_child_cleanup_and_skips_later_cases(
    tmp_path, native_library, monkeypatch
):
    async def scenario():
        host = Host(tmp_path)
        try:
            pair = Pair(host, native_library)
            await pair.connect()
            starting, released = asyncio.Event(), asyncio.Event()
            original_start = host.radio.start

            async def paused_start(request, *, numbered=None):
                result = await original_start(request, numbered=numbered)
                starting.set()
                await released.wait()
                return result

            monkeypatch.setattr(host.radio, "start", paused_start)
            spec = MatrixRequest(
                catalog_id="IF-02", groups=["C1"], repetitions=1, messages_per_case=2
            )
            started = await host.start_procedure_matrix(spec)
            async with asyncio.timeout(10):
                await starting.wait()
                matrix_task = host.procedures.task
                stop = asyncio.create_task(host.stop())
                while not matrix_task.cancelling():
                    await asyncio.sleep(0)
                released.set()
                await stop
            result = host.procedures.get(started["id"])
            assert result["status"] == "cancelled"
            assert [c["status"] for c in result["cases"]] == ["cancelled", "skipped"]
            [child_id] = result["cases"][0]["run_ids"]
            assert host.radio.get(child_id)["cleanup"]["confirmed"]
            assert not host.busy
            assert all(not node.rf_run_id for node in host.physical.values())
        finally:
            await host.close()

    asyncio.run(scenario())


def test_matrix_stop_blocks_a_queued_not_yet_entered_child(tmp_path, native_library, monkeypatch):
    async def scenario():
        host = Host(tmp_path)
        try:
            await Pair(host, native_library).connect()
            stop_tasks = []
            start_attempts = []
            execute_child = host.procedures.matrices.matrix_radio_child
            start_radio = host.radio.start

            async def queue_stop_first(*args, **kwargs):
                # Stop runs before the starter's first turn on the event loop.
                stop_tasks.append(asyncio.create_task(host.stop()))
                return await execute_child(*args, **kwargs)

            async def observe_start(*args, **kwargs):
                start_attempts.append(True)
                return await start_radio(*args, **kwargs)

            monkeypatch.setattr(host.procedures.matrices, "matrix_radio_child", queue_stop_first)
            monkeypatch.setattr(host.radio, "start", observe_start)
            request = MatrixRequest(
                catalog_id="IF-02",
                groups=["C1"],
                directions=["A_TO_B"],
                repetitions=1,
                messages_per_case=2,
            )
            run = await host.start_procedure_matrix(request)
            async with asyncio.timeout(12):
                await host.procedures.task
                await asyncio.gather(*stop_tasks)
            saved = host.procedures.get(run["id"])
            [case] = saved["cases"]
            assert saved["status"] == case["status"] == "cancelled"
            assert saved["reason"] == "Stopped by operator"
            assert case["assessment"] == "inconclusive"
            assert not start_attempts and not case["run_ids"]
            assert not host.radio.busy and not host.radio.snapshot()["runs"]
            assert not any(
                "child_run_id" in row["document"] for row in host.procedures.all_evidence(run["id"])
            )
        finally:
            await host.close()

    asyncio.run(scenario())


def test_campaign_matrix_executes_baseline_pause_resume_and_cancel(tmp_path, native_library):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, native_library)
        bridge = None
        try:
            await pair.connect()
            bridge = asyncio.create_task(pair.bridge())
            spec = MatrixRequest(
                catalog_id="IF-03",
                groups=["C1", "C2", "C3", "C4", "C6", "C7", "C8"],
                repetitions=1,
                messages_per_case=2,
            )
            rerun_ordinals = [4, 2]
            preview = host.procedures.matrix_preview(
                spec, host.radio, rerun_case_ordinals=rerun_ordinals
            )
            started = await host.start_procedure_matrix(
                spec, expected_plan_sha256=preview["sha256"], rerun_case_ordinals=rerun_ordinals
            )
            async with asyncio.timeout(45):
                await host.procedures.task
            saved = host.procedures.get(started["id"])
            assert saved["status"] == "completed", saved
            assert saved["assessment"] == "inconclusive"
            baseline, paused, cancelled, config, blocked_active, blocked_paused, rerun, exported = (
                saved["cases"]
            )
            supported = (baseline, paused, cancelled, config, rerun, exported)
            assert [c["assessment"] for c in supported] == ["pass"] * 6, supported
            assert blocked_active["status"] == blocked_paused["status"] == "blocked"
            failed = host.physical_campaigns.get(config["campaign_ids"][0])
            assert failed["status"] == "failed" and failed["case_counts"]["skipped"] == 5
            selected = host.physical_campaigns.get(rerun["campaign_ids"][1])
            assert selected["parent_execution_id"] == rerun["campaign_ids"][0]
            assert selected["case_counts"] == {"completed": 2}
            original = host.physical_campaigns.get(rerun["campaign_ids"][0])
            assert rerun["rerun_case_ordinals"] == [2, 4]
            assert selected["selected_case_ids"] == [
                original["cases"][ordinal - 1]["case_id"] for ordinal in (2, 4)
            ]
            records = [e["document"] for e in host.procedures.all_evidence(saved["id"])]
            export_record = next(
                row["verified_export"] for row in records if "verified_export" in row
            )
            assert export_record["case_count"] == 6 and export_record["child_count"] == 36
            child = host.physical_campaigns.get(paused["campaign_ids"][0])
            assert child["enclosing_procedure_id"] == saved["id"]
            assert child["case_counts"] == {"completed": 6}
            assert paused["measurements"]["verified_messages"] == 12
            grouped = [row["grouped_known_data"] for row in child["cases"]]
            assert len({row["session_id"] for row in grouped}) == 6
            assert len({row["wire_run_id"] for row in grouped}) == 6
            for group in grouped:
                assert [member["ordinal"] for member in group["members"]] == [1, 2]
                records = [host.radio.get(member["child"]["id"]) for member in group["members"]]
                assert [record["message_id"] for record in records] == [1, 2]
                assert all(record["verification"]["bytes_equal"] for record in records)
                assert len({record["session_id"] for record in records}) == 1
            assert child["pause_count"] == child["resume_count"] == 1
            stopped = host.physical_campaigns.get(cancelled["campaign_ids"][0])
            assert stopped["status"] == "cancelled" and stopped["case_counts"]["skipped"] == 5
            assert not host.busy
        finally:
            if bridge:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())
