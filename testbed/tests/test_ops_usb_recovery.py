"""Exercise node interruption evidence through the production serial and radio services."""

import asyncio
import json
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from test_multi_fragment_radio import Pair
from test_node_control_native import NativeSerial
from test_node_control_native import native_library as native_library
from test_nodes import health

from lora_testbed import v2
from lora_testbed.app import create_app
from lora_testbed.integration_matrices import MatrixRequest, USBEvidenceReference, compile_matrix
from lora_testbed.ops_reconnect import assert_stale_boot_trace, assess
from lora_testbed.radio_runs import RadioRunRequest


@pytest.mark.parametrize("group", ["C1", "C2"])
def test_interruption_plan_covers_either_side_in_both_directions_and_three_repetitions(group):
    spec = MatrixRequest(catalog_id="OPS-01", groups=[group])
    cases = compile_matrix(spec)["cases"]
    expected = {
        (target, direction, repetition)
        for target in "AB"
        for direction in spec.directions
        for repetition in range(1, 4)
    }
    assert len(cases) == len(expected) == 12
    assert {(row["target_role"], row["direction"], row["repetition"]) for row in cases} == expected


@pytest.mark.parametrize("direction", ["A_TO_B", "B_TO_A"])
@pytest.mark.parametrize("target", ["A", "B"])
@pytest.mark.parametrize("group", ["C1", "C2"])
def test_interruption_stops_the_peer_and_verifies_recovery_through_the_api(
    tmp_path, native_library, direction, target, group
):
    async def scenario():
        app = create_app(tmp_path)
        async with app.router.lifespan_context(app):
            host = app.state.host
            pair = Pair(host, native_library)
            await pair.connect()
            reset = group == "C2"
            field = "ops_reset_evidence" if reset else "ops_usb_evidence"
            request = RadioRunRequest(
                direction=direction, security="aes128_gcm" if reset else "none"
            )
            faulted = await host.start_radio(request)
            replacement = NativeSerial(
                native_library,
                radio=native_library.native_radio_create(),
                device=faulted["physical_bindings"][target]["device_id"],
                boot=2 if reset else 1,
            )

            def lose_serial(_count):
                raise OSError("isolated USB read failure")

            report_boot = reset and target == "B"
            unexpected_boot = (
                json.dumps(replacement.core.request()).encode() + b"\n" if report_boot else b""
            )
            async with asyncio.timeout(8):
                while host.radio.current["stage"] != "transmitting":
                    await asyncio.sleep(0.005)
                pair.serials[target].read = (
                    (lambda _: unexpected_boot) if report_boot else lose_serial
                )
                await host.radio.task
            old = host.radio.get(faulted["id"])
            assert old["status"] == "interrupted", old
            assert old["connection_failures"][target]["kind"] == (
                "identity_change" if report_boot else "serial_io"
            )
            assert not old["cleanup"]["confirmed"]
            peer = "B" if target == "A" else "A"
            assert old["cleanup"]["details"][peer]["confirmed"]
            assert host.physical[peer].health.state == "idle"
            pair.serials[target] = replacement
            host.physical[target].opener = lambda _: replacement
            await host.physical[target].connect("fixture-reconnected-" + target)
            stale = None
            if reset:
                stale = await host.start_procedure_matrix(
                    MatrixRequest(
                        catalog_id="IF-01",
                        groups=["C5"],
                        repetitions=1,
                        roles=[target],
                    )
                )
                async with asyncio.timeout(12):
                    await host.procedures.task
                [saved_case] = [
                    row
                    for row in host.procedures.get(stale["id"])["cases"]
                    if row["variant"] == "stale_boot"
                ]
                assert saved_case["assessment"] == "pass", saved_case
            bridge = asyncio.create_task(pair.bridge())
            try:
                retry = await host.start_radio(request)
                async with asyncio.timeout(8):
                    await host.radio.task
            finally:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            child = host.radio.get(retry["id"])
            assert child["verification"]["bytes_equal"]
            assert [row["role"] for row in child["events"] if row["name"] == "tx.attempt"] == [
                direction[0]
            ]
            for node in host.physical.values():
                await node.close()
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://127.0.0.1"
            ) as ui:
                endpoint = "/api/procedures/matrix"
                arguments = {"catalog_id": "OPS-01", "groups": [group], "repetitions": 1}
                missing = (await ui.post(f"{endpoint}/preview", json=arguments)).json()
                assert missing["ready_case_count"] == 0 and missing["case_count"] == 4
                reference = {
                    "target_role": target,
                    "direction": direction,
                    "repetition": 1,
                    "interrupted": faulted["id"],
                    "recovery": retry["id"],
                }
                arguments[field] = [reference]
                if reset:
                    reference["stale_boot_procedure"] = str(uuid4())
                    missing_proof = (await ui.post(f"{endpoint}/preview", json=arguments)).json()
                    assert missing_proof["ready_case_count"] == 0
                    reference["stale_boot_procedure"] = stale["id"]
                preview = (await ui.post(f"{endpoint}/preview", json=arguments)).json()
                assert preview["ready_case_count"] == 1
                result = await ui.post(endpoint, json=arguments)
                assert result.status_code == 202, result.json()
                async with asyncio.timeout(5):
                    await host.procedures.task
                saved = host.procedures.get(result.json()["id"])
                [case] = [row for row in saved["cases"] if row["assessment"] == "pass"]
                assert case["run_ids"] == [faulted["id"], retry["id"]]
                assert case["measurements"]["target_role"] == target
                assert 0 < case["measurements"]["fault_to_cleanup_ms"] < 5000
                assert case["measurements"]["peer_cleanup"]["confirmed"]
                assert not case["measurements"]["faulted_cleanup"]["confirmed"]
                if reset:
                    proof = case["measurements"]["reset_proof"]
                    assert proof["procedure_id"] == stale["id"]
                    assert proof["new_boot_id"] != proof["old_boot_id"]
                    assert proof["new_key_set_id"] != proof["old_key_set_id"]
                    assert proof["idle_without_session_or_keys"] and proof["stale_boot_rejected"]
                assert not saved["hardware_validated"] and not saved["full_procedure_passed"]

                if not reset and target == "A" and direction == "A_TO_B":
                    reordered = host.radio.get(faulted["id"])
                    reordered["host_transaction"]["start_ns"] = (
                        reordered["connection_failures"][target]["host_monotonic_ns"] + 1
                    )
                    host.radio.save(reordered)
                    try:
                        with pytest.raises(ValueError, match="host observations are out of order"):
                            assess(host, USBEvidenceReference.model_validate(reference))
                    finally:
                        host.radio.save(old)

                reference["target_role"] = peer
                rejected = await ui.post(endpoint, json=arguments)
                assert rejected.status_code == 202
                async with asyncio.timeout(5):
                    await host.procedures.task
                saved = host.procedures.get(rejected.json()["id"])
                [case] = [row for row in saved["cases"] if row["status"] != "blocked"]
                assert case["assessment"] == "inconclusive"
                assert "selected role" in case["reason"]

    asyncio.run(scenario())


@pytest.fixture
def stale_boot_trace():
    device = "esp-001122334455"
    prior = {
        "role": "B",
        "device_id": device,
        "boot_id": f"{device}:1",
        "connection_id": str(uuid4()),
    }
    fresh = {
        "role": "B",
        "device_id": device,
        "boot_id": f"{device}:2",
        "connection_id": str(uuid4()),
    }
    client = str(uuid4())
    stale = v2.Command(
        command_id=str(uuid4()),
        client_id=client,
        command_seq=21,
        target_boot_id=prior["boot_id"],
        name="diag.run",
        args={"kind": "memory_probe", "iterations": 1, "payload_bytes": 512},
    )
    status = v2.Command(
        command_id=str(uuid4()),
        client_id=client,
        command_seq=24,
        target_boot_id=fresh["boot_id"],
        name="status.get",
    )
    rejection = v2.Reply(
        command_id=stale.command_id,
        command_seq=stale.command_seq,
        device_id=device,
        boot_id=fresh["boot_id"],
        uptime_us=1_000_000,
        ok=False,
        result=None,
        error=v2.NodeError(code="STALE_BOOT", field="target_boot_id", message="Stale boot"),
    )
    idle = v2.Reply(
        command_id=status.command_id,
        command_seq=status.command_seq,
        device_id=device,
        boot_id=fresh["boot_id"],
        uptime_us=1_200_010,
        ok=True,
        result={**health(), "node_role": "B", "uptime_us": 1_200_000},
        error=None,
    )
    assessment = {
        "direction": "host_assessment",
        "observed_error": "STALE_BOOT",
        "outcome": "pass",
        "unexpected_operation_ids": [],
        **{
            direction: {k: value for k, value in binding.items() if k != "role"}
            for direction, binding in (("previous_boot", prior), ("current_boot", fresh))
        },
    }
    return (
        prior,
        fresh,
        [
            {"direction": "host_fixture", "serial_writes": []},
            {"direction": "host_to_node", "record": stale.model_dump()},
            {"direction": "node_to_host", "record": rejection.model_dump()},
            assessment,
            {"direction": "host_to_node", "record": status.model_dump()},
            {"direction": "node_to_host", "record": idle.model_dump()},
        ],
    )


def test_stale_boot_proof_allows_correlated_fresh_id_status_retry(stale_boot_trace):
    prior, fresh, trace = stale_boot_trace
    status_request = trace[4]
    retried = {**status_request["record"], "command_id": str(uuid4()), "command_seq": 23}
    trace.insert(4, {"direction": "host_to_node", "record": retried})
    assert_stale_boot_trace(trace, prior, fresh)


@pytest.mark.parametrize(
    "defect",
    [
        "pre-rejection-status",
        "old-health-uptime",
        "wrong-status-role",
        "wrong-status-target",
        "mismatched-stale-sequence",
        "duplicate-rejection",
        "duplicate-status-reply",
        "reply-to-abandoned-status-request",
        "unexpected-probe-arguments",
        "unsuccessful-host-assessment",
        "different-status-client",
    ],
)
def test_stale_boot_proof_rejects_unattributed_or_unordered_idle_readback(stale_boot_trace, defect):
    prior, fresh, trace = stale_boot_trace
    if defect == "pre-rejection-status":
        trace = trace[:1] + trace[4:] + trace[1:4]
    elif defect == "old-health-uptime":
        trace[-1]["record"]["result"]["uptime_us"] = 999_999
    elif defect == "wrong-status-role":
        trace[-1]["record"]["result"]["node_role"] = "A"
    elif defect == "wrong-status-target":
        trace[4]["record"]["target_boot_id"] = prior["boot_id"]
    elif defect == "mismatched-stale-sequence":
        trace[2]["record"]["command_seq"] += 1
    elif defect == "duplicate-rejection":
        trace.insert(2, trace[2])
    elif defect == "duplicate-status-reply":
        trace.append(trace[-1])
    elif defect == "reply-to-abandoned-status-request":
        retried = {**trace[4]["record"], "command_id": str(uuid4()), "command_seq": 25}
        trace.insert(5, {"direction": "host_to_node", "record": retried})
    elif defect == "unexpected-probe-arguments":
        trace[1]["record"]["args"]["iterations"] = True
    elif defect == "unsuccessful-host-assessment":
        trace[3]["outcome"] = "fail"
    elif defect == "different-status-client":
        trace[4]["record"]["client_id"] = str(uuid4())
    with pytest.raises(ValueError, match="stale-boot"):
        assert_stale_boot_trace(trace, prior, fresh)
