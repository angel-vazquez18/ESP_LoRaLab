"""Check the supplemental IF-02 receive timeout through the production procedure runner."""

import asyncio
import hashlib
import io
import json
from zipfile import ZipFile

import pytest
from httpx import ASGITransport, AsyncClient
from test_multi_fragment_radio import Pair
from test_node_control_native import native_library as native_library

from lora_testbed.app import create_app
from lora_testbed.experiments_v2 import Link, known_data
from lora_testbed.host import Host
from lora_testbed.integration_matrices import MatrixRequest, compile_matrix, matrix_options
from lora_testbed.radio_runs import RadioRunRequest

GROUP = "receive-timeout"


def test_receive_timeout_is_opt_in_and_preserves_the_cdr_plan():
    ordinary = compile_matrix(MatrixRequest(catalog_id="IF-02"))
    assert ordinary["full_plan"] and ordinary["case_count"] == 30
    assert {case["group"] for case in ordinary["cases"]} == {"C1", "C2", "C3"}
    supplemental = compile_matrix(MatrixRequest(catalog_id="IF-02", groups=[GROUP]))
    assert not supplemental["full_plan"] and supplemental["case_count"] == 6
    assert {case["direction"] for case in supplemental["cases"]} == {"A_TO_B", "B_TO_A"}
    assert all(
        case["message_count"] == 1 and case["recovery_message_count"] == 1
        for case in supplemental["cases"]
    )
    assert GROUP in matrix_options()["IF-02"]["groups"]
    with pytest.raises(ValueError, match="require both hardware roles"):
        MatrixRequest(catalog_id="IF-02", groups=[GROUP], roles=["A"])


def test_receiver_runs_to_timeout_without_any_tx_then_recovers(tmp_path, native_library):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, native_library)
        await pair.connect()
        bridge = asyncio.create_task(pair.bridge())
        try:
            spec = MatrixRequest(catalog_id="IF-02", groups=[GROUP], repetitions=1)
            started = await host.start_procedure_matrix(spec)
            async with asyncio.timeout(45):
                await host.procedures.task
            result = host.procedures.get(started["id"])
            assert result["status"] == "completed" and result["assessment"] == "pass", result
            assert not result["full_plan"] and not result["hardware_validated"]
            assert not result["full_procedure_passed"]
            assert [role for role, _ in pair.frames] == ["A", "B"]
            for case in result["cases"]:
                timeout_id, recovery_id = case["run_ids"]
                timeout, recovery = (host.radio.get(key) for key in (timeout_id, recovery_id))
                assert timeout["status"] == "completed" and timeout["cleanup"]["confirmed"]
                assert timeout["verification"] is None
                assert host.radio.content(timeout_id, "source").read_bytes() == known_data(
                    743, 1, 64
                )
                summary = timeout["summaries"]
                receiver, sender = timeout["receiver"], timeout["sender"]
                assert summary[receiver]["role"] == "receiver"
                assert summary[receiver]["stop_reason"] == "timeout"
                assert summary[receiver]["failed_messages"] == 1
                assert summary[receiver]["delivered_messages"] == 0
                assert summary[receiver]["radio_observations"] == 0
                assert summary[sender]["started_messages"] == 0
                assert all(
                    x["tx_attempts"] == 0 and x["first_tx_command_us"] is None
                    for x in summary.values()
                )
                assert timeout["missing_evidence"]["missing_indexes"] == [0]
                assert timeout["rf_window_closed_at"]
                proof = timeout["receive_timeout_control"]
                assert proof["receiver_arm"]["receiver_ready"]
                assert proof["receiver_timeout_event_us"] >= proof["minimum_receiver_timeout_us"]
                assert not proof["receiver_artifact_ids_after_timeout"]
                assert recovery["status"] == "completed" and recovery["verification"]["bytes_equal"]
                assert timeout["session_id"] != recovery["session_id"]
                assert timeout["physical_bindings"] == recovery["physical_bindings"]
                assert recovery["cleanup"]["confirmed"]
                assert host.radio.content(recovery_id, "recovered").read_bytes() == known_data(
                    743, 1, 64
                )
                with ZipFile(io.BytesIO(host.radio.export(timeout_id))) as archive:
                    hashes = json.loads(archive.read("sha256.json"))
                    assert all(
                        hashlib.sha256(archive.read(p)).hexdigest() == h for p, h in hashes.items()
                    )
                    assert not any(name.endswith(".recovered.bin") for name in hashes)
                    rows = [
                        json.loads(line)
                        for line in archive.read(f"{timeout_id}.ndjson").splitlines()
                    ]
                commands = [
                    (row["role"], row["record"]["name"])
                    for row in rows
                    if row["direction"] == "host_to_node"
                ]
                assert [entry for entry in commands if entry[1] == "run.arm"] == [
                    (receiver, "run.arm")
                ]
                assert not any(name == "run.start" for _, name in commands)
            assert not host.busy
        finally:
            bridge.cancel()
            await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())


def test_operator_stop_during_receive_wait_does_not_start_recovery(tmp_path, native_library):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, native_library)
        await pair.connect()
        bridge = asyncio.create_task(pair.bridge())
        try:
            spec = MatrixRequest(
                catalog_id="IF-02", groups=[GROUP], directions=["A_TO_B"], repetitions=1
            )
            started = await host.start_procedure_matrix(spec)
            async with asyncio.timeout(8):
                while (
                    not (host.radio.current or {})
                    .get("receive_timeout_control", {})
                    .get("receiver_arm")
                ):
                    await asyncio.sleep(0.01)
                await host.stop()
                await host.procedures.task
            result = host.procedures.get(started["id"])
            assert result["status"] == "cancelled" and result["assessment"] == "inconclusive"
            [case] = result["cases"]
            [identifier] = case["run_ids"]
            trial = host.radio.get(identifier)
            assert trial["status"] == "cancelled" and trial["verification"] is None
            assert trial["cleanup"]["confirmed"] and not host.busy
            assert not pair.frames
            for node in host.physical.values():
                assert not (await node.request("artifact.list"))["artifacts"]
        finally:
            bridge.cancel()
            await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())


def test_missing_empty_result_keeps_timeout_inconclusive_without_recovery(tmp_path, native_library):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, native_library, event_loss=("B", "message.result"))
        await pair.connect()
        bridge = asyncio.create_task(pair.bridge())
        try:
            spec = MatrixRequest(
                catalog_id="IF-02", groups=[GROUP], directions=["A_TO_B"], repetitions=1
            )
            started = await host.start_procedure_matrix(spec)
            async with asyncio.timeout(24):
                await host.procedures.task
            result = host.procedures.get(started["id"])
            assert result["status"] == "completed" and result["assessment"] == "inconclusive"
            [case] = result["cases"]
            [identifier] = case["run_ids"]
            trial = host.radio.get(identifier)
            assert (
                trial["status"] == "failed" and trial["summaries"]["B"]["stop_reason"] == "timeout"
            )
            assert trial["missing_evidence"]["ranges_complete"] is False
            assert trial["cleanup"]["confirmed"] and not host.busy and not pair.frames
        finally:
            bridge.cancel()
            await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("direction", "drop_summary"),
    [("A_TO_B", False), ("B_TO_A", False), ("A_TO_B", True)],
    ids=["forward", "reverse", "missing-terminal-evidence"],
)
def test_public_active_stop_after_first_tx_and_explicit_fresh_recovery(
    tmp_path, native_library, direction, drop_summary
):
    async def scenario():
        host = Host(tmp_path)
        app = create_app()
        app.state.host = host
        sender, receiver = direction[0], direction[-1]
        pair = Pair(
            host, native_library, event_loss=(sender, "run.summary") if drop_summary else None
        )
        await pair.connect()
        bridge = asyncio.create_task(pair.bridge())
        request = RadioRunRequest(
            direction=direction, message_bytes=321, link=Link(guard_us=1_000_000)
        )
        try:
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://testserver"
            ) as client:
                preview = await client.post("/api/radio/preflight", json=request.model_dump())
                assert preview.status_code == 200 and preview.json()["ready"]
                bound_us = preview.json()["active_stop"]["stop_bound_us"]
                started = await client.post("/api/radio/runs", json=request.model_dump())
                assert started.status_code == 202
                identifier = started.json()["id"]
                async with asyncio.timeout(8):
                    while not any(
                        e["role"] == sender
                        and e["name"] == "tx.attempt"
                        and e["data"]["status"] == "completed"
                        for e in (host.radio.current or {}).get("events", ())
                    ):
                        await asyncio.sleep(0.005)
                    response = await client.post(f"/api/radio/runs/{identifier}/stop")
                assert response.status_code == 200
                cancelled = response.json()
                assert cancelled["status"] == "cancelled" and not cancelled["hardware_qualified"]
                assert cancelled["failure_stage"] == "transmitting"
                assert cancelled["cleanup"]["confirmed"] and not host.busy
                assert cancelled["verification"] is None
                assert [role for role, _ in pair.frames] == [sender]
                for role in "AB":
                    assert {"run stopped", "session closed", "idle confirmed"} <= set(
                        cancelled["cleanup"]["details"][role]["steps"]
                    )
                proof = cancelled["active_stop"]
                assert proof["sender_idle_elapsed_us"] <= proof["stop_bound_us"] == bound_us
                if drop_summary:
                    assert proof["assessment"] == "inconclusive", proof
                    assert sender not in proof["terminal_summaries"] and not pair.frames[1:]
                    return
                assert proof["assessment"] == "pass", proof
                assert (
                    proof["requested_host_monotonic_ns"]
                    >= cancelled["host_transaction"]["start_ns"]
                )
                assert proof["terminal_summaries"][sender]["tx_attempts"] == 1
                assert proof["terminal_summaries"][receiver]["delivered_messages"] == 0
                with ZipFile(io.BytesIO(host.radio.export(identifier))) as archive:
                    hashes = json.loads(archive.read("sha256.json"))
                    assert all(
                        hashlib.sha256(archive.read(name)).hexdigest() == sha
                        for name, sha in hashes.items()
                    )
                    assert not any(name.endswith(".recovered.bin") for name in hashes)
                    rows = [
                        json.loads(line)
                        for line in archive.read(f"{identifier}.ndjson").splitlines()
                    ]
                attempted = [row for row in rows if row["record"].get("name") == "tx.attempt"]
                assert len(attempted) == 1
                assert attempted[0]["record"]["event_seq"] == proof["first_completed_tx_event_seq"]
                assert attempted[0]["host_monotonic_ns"] <= proof["requested_host_monotonic_ns"]
                stops = [
                    row["role"]
                    for row in rows
                    if row["direction"] == "host_to_node"
                    and row["record"].get("name") == "run.stop"
                ]
                assert stops == [sender, receiver]
                duplicate = await client.post(f"/api/radio/runs/{identifier}/stop")
                assert duplicate.json()["active_stop"] == proof
                assert [role for role, _ in pair.frames] == [sender]

                # Recovery is a separate public action after the cancelled run is terminal.
                recovery = await client.post("/api/radio/runs", json=request.model_dump())
                assert recovery.status_code == 202
                async with asyncio.timeout(12):
                    await host.radio.task
                saved = host.radio.get(recovery.json()["id"])
                assert saved["status"] == "completed" and saved["verification"]["bytes_equal"]
                assert saved["session_id"] != cancelled["session_id"]
                assert saved["physical_bindings"] == cancelled["physical_bindings"]
                assert saved["plan"] == cancelled["plan"]
                assert saved["cleanup"]["confirmed"]
                assert host.radio.content(saved["id"], "recovered").read_bytes() == known_data(
                    743, 1, 321
                )
                assert [role for role, _ in pair.frames] == [sender] * 4
        finally:
            bridge.cancel()
            await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())
