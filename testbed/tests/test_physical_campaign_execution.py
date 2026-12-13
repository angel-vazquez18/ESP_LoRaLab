"""Campaign ownership and child evidence through the real host/native control seam."""

import asyncio
from uuid import uuid4

from fastapi.testclient import TestClient
from test_node_control_native import NativeSerial
from test_node_control_native import native_library as native_library

from lora_testbed.app import create_app


def wait_terminal(client, identifier):
    async def wait():
        async with asyncio.timeout(8):
            while client.app.state.host.physical_campaigns.busy:
                await asyncio.sleep(0.01)

    client.portal.call(wait)
    response = client.get(f"/api/physical-campaigns/executions/{identifier}")
    assert response.status_code == 200, response.text
    return response.json()


def test_one_node_campaign_executes_actual_diagnostic_and_preserves_immutable_plan(
    native_library, tmp_path
):
    with TestClient(create_app(data_dir=tmp_path)) as client:
        host = client.app.state.host
        serial = NativeSerial(native_library)
        host.physical["B"].opener = lambda _: serial
        client.portal.call(host.physical["B"].connect, "isolated-campaign-node-b")
        plan = client.post(
            "/api/physical-campaigns/plans",
            json={
                "name": "One-node actual diagnostic",
                "templates": [
                    {
                        "label": "memory",
                        "case": {
                            "kind": "memory_probe",
                            "role": "B",
                            "iterations": 1,
                            "payload_bytes": 1024,
                        },
                    }
                ],
            },
        ).json()
        started = client.post("/api/physical-campaigns/executions", json={"plan_id": plan["id"]})
        assert started.status_code == 202, started.text
        saved = wait_terminal(client, started.json()["id"])
        assert saved["status"] == "completed", saved
        assert not saved["hardware_qualified"]
        assert saved["plan_sha256"] == plan["plan_sha256"]
        case = saved["cases"][0]
        assert case["case_id"] == plan["cases"][0]["id"]
        assert case["status"] == "completed"
        assert case["child"]["service"] == "diagnostic"
        child = client.get("/api/diagnostic-runs/" + case["child"]["id"]).json()
        assert (
            child["status"] == "completed"
            and child["node_result"]["result"]["iterations_completed"] == 1
        )
        assert child["cleanup"]["confirmed"] and child["physical_binding"]["role"] == "B"
        assert client.get("/api/physical-campaigns/plans/" + plan["id"]).json() == plan
        assert not client.get("/api/state").json()["bench_busy"]


def wait_for(client, identifier, predicate):
    from time import monotonic

    deadline = monotonic() + 8
    while monotonic() < deadline:
        record = client.get(f"/api/physical-campaigns/executions/{identifier}").json()
        if predicate(record):
            return record
        client.portal.call(asyncio.sleep, 0.01)
    raise AssertionError(f"Campaign did not reach expected state: {record}")


def test_pause_finishes_current_child_holds_ownership_and_resumes_saved_order(
    native_library, tmp_path
):
    with TestClient(create_app(data_dir=tmp_path)) as client:
        host = client.app.state.host
        serial = NativeSerial(native_library)
        host.physical["B"].opener = lambda _: serial
        client.portal.call(host.physical["B"].connect, "isolated-pause-node-b")
        plan = client.post(
            "/api/physical-campaigns/plans",
            json={
                "name": "Saved seeded order",
                "repetitions": 1,
                "order": "randomized",
                "order_seed": 19,
                "templates": [
                    {
                        "label": f"memory-{size}",
                        "case": {
                            "kind": "memory_probe",
                            "role": "B",
                            "iterations": 8,
                            "payload_bytes": size,
                        },
                    }
                    for size in (512, 1024, 2048)
                ],
            },
        ).json()
        started = client.post(
            "/api/physical-campaigns/executions", json={"plan_id": plan["id"]}
        ).json()
        identifier = started["id"]
        wait_for(client, identifier, lambda record: record["cases"][0]["child"] is not None)
        paused = client.post(f"/api/physical-campaigns/executions/{identifier}/pause", json={})
        assert paused.status_code == 202, paused.text
        saved = wait_for(client, identifier, lambda record: record["status"] == "paused")
        assert [case["status"] for case in saved["cases"]] == ["completed", "pending", "pending"]
        assert client.get("/api/state").json()["bench_busy"]
        assert (
            client.post(
                "/api/physical-campaigns/executions", json={"plan_id": plan["id"]}
            ).status_code
            == 409
        )
        assert (
            client.post(
                "/api/nodes/B/memory-probe", json={"iterations": 1, "payload_bytes": 512}
            ).status_code
            == 409
        )
        assert client.post("/api/nodes/B/connection", json={"port": None}).status_code == 409
        assert host.physical["B"].connected
        resumed = client.post(f"/api/physical-campaigns/executions/{identifier}/resume", json={})
        assert resumed.status_code == 202, resumed.text
        saved = wait_terminal(client, identifier)
        assert saved["status"] == "completed", saved
        assert [case["case_id"] for case in saved["cases"]] == [
            case["id"] for case in plan["cases"]
        ]
        assert all(case["status"] == "completed" for case in saved["cases"])
        assert len({case["child"]["id"] for case in saved["cases"]}) == 3

        requests = [
            client.get("/api/diagnostic-runs/" + case["child"]["id"]).json()["arguments"]
            for case in saved["cases"]
        ]
        assert [args["payload_bytes"] for args in requests] == [2048, 512, 1024]


def test_cancel_retains_active_child_and_reason_codes_unstarted_cases(native_library, tmp_path):
    with TestClient(create_app(data_dir=tmp_path)) as client:
        host = client.app.state.host
        serial = NativeSerial(native_library)
        host.physical["B"].opener = lambda _: serial
        client.portal.call(host.physical["B"].connect, "isolated-cancel-node-b")
        plan = client.post(
            "/api/physical-campaigns/plans",
            json={
                "name": "Cancel active child",
                "repetitions": 3,
                "templates": [
                    {
                        "label": "memory",
                        "case": {
                            "kind": "memory_probe",
                            "role": "B",
                            "iterations": 8,
                            "payload_bytes": 4096,
                        },
                    }
                ],
            },
        ).json()
        started = client.post(
            "/api/physical-campaigns/executions", json={"plan_id": plan["id"]}
        ).json()
        identifier = started["id"]
        wait_for(client, identifier, lambda record: record["cases"][0]["child"] is not None)
        response = client.post(
            f"/api/physical-campaigns/executions/{identifier}/cancel",
            json={"reason": "Keep the partial memory result"},
        )
        assert response.status_code == 200, response.text
        saved = response.json()
        assert saved["status"] == "cancelled"
        assert saved["reason"] == "Keep the partial memory result"
        assert [case["status"] for case in saved["cases"]] == ["cancelled", "skipped", "skipped"]
        assert all(case["reason_code"] == "operator_cancel" for case in saved["cases"][1:])
        child = client.get("/api/diagnostic-runs/" + saved["cases"][0]["child"]["id"]).json()
        assert child["status"] == "cancelled" and child["cleanup"]["confirmed"]
        assert child["node_result"]["status"] == "cancelled"
        assert child["node_result"]["result"]["iterations_completed"] < 8
        assert saved["cleanup"]["confirmed"]
        assert not host.busy and host.physical["B"].health.state == "idle"
        following = client.post(
            "/api/nodes/B/memory-probe", json={"iterations": 1, "payload_bytes": 512}
        )
        assert following.status_code == 200, following.text


def test_mixed_one_node_cases_reuse_crypto_serial_and_audio_runners(native_library, tmp_path):
    from test_node_audio_host import AudioSerial

    with TestClient(create_app(data_dir=tmp_path)) as client:
        host = client.app.state.host
        serial = AudioSerial(native_library)
        host.physical["B"].opener = lambda _: serial
        client.portal.call(host.physical["B"].connect, "isolated-mixed-node-b")
        plan = client.post(
            "/api/physical-campaigns/plans",
            json={
                "name": "Mixed local checks",
                "templates": [
                    {
                        "label": "memory",
                        "case": {"kind": "memory_probe", "role": "B", "iterations": 1},
                    },
                    {
                        "label": "crypto",
                        "case": {
                            "kind": "crypto_benchmark",
                            "role": "B",
                            "request": {"iterations": 1, "payload_bytes": 16},
                        },
                    },
                    {"label": "serial", "case": {"kind": "serial_check", "role": "B", "cycles": 1}},
                    {
                        "label": "capture",
                        "case": {
                            "kind": "audio",
                            "role": "B",
                            "action": "capture",
                            "sample_count": 160,
                        },
                    },
                ],
            },
        ).json()
        started = client.post(
            "/api/physical-campaigns/executions", json={"plan_id": plan["id"]}
        ).json()
        saved = wait_terminal(client, started["id"])
        assert saved["status"] == "completed", saved
        assert [case["child"]["service"] for case in saved["cases"]] == [
            "diagnostic",
            "diagnostic",
            "procedure",
            "audio",
        ]
        assert all(case["status"] == "completed" for case in saved["cases"])
        crypto = client.get("/api/diagnostic-runs/" + saved["cases"][1]["child"]["id"]).json()
        assert crypto["node_result"]["result"]["checked_complete"]
        partial_serial = client.get(
            "/api/procedures/runs/" + saved["cases"][2]["child"]["id"]
        ).json()
        assert not partial_serial["full_procedure_passed"]
        audio = client.get("/api/audio/operations/" + saved["cases"][3]["child"]["id"]).json()
        assert audio["node_result"]["result"]["samples_completed"] == 160
        import io
        import wave

        with wave.open(
            io.BytesIO(client.get("/api/audio/operations/" + audio["id"] + "/wav").content)
        ) as wav:
            assert wav.readframes(160) == serial.audio.pcm
        assert not saved["hardware_qualified"]


def test_campaign_runs_known_data_then_secure_voice_through_actual_pair(native_library, tmp_path):
    import contextlib

    from test_artifact_transfers import finished
    from test_voice_workflows import AudioPair

    from lora_testbed.audio import inspect_wav, pcm_wav, save_wav
    from lora_testbed.campaign_plans import CampaignSpec
    from lora_testbed.host import Host

    async def scenario():
        host = Host(tmp_path)
        pair = AudioPair(host, native_library)
        bridge = None
        try:
            await pair.connect()
            wav = pcm_wav(b"\x00\x08" * 160, 160)
            reference = inspect_wav(wav, "short-reference.wav")
            save_wav(tmp_path, reference, wav)
            host.store.save_reference(reference)
            plan = host.campaign_plans.create(
                CampaignSpec.model_validate(
                    {
                        "name": "Actual data and voice",
                        "directions": ["B_TO_A"],
                        "templates": [
                            {
                                "label": "data",
                                "case": {
                                    "kind": "known_data",
                                    "request": {"message_bytes": 97, "source_seed": 17},
                                },
                            },
                            {
                                "label": "voice",
                                "case": {
                                    "kind": "voice",
                                    "request": {
                                        "source": "reference",
                                        "reference_id": reference["id"],
                                        "sample_count": 160,
                                        "include_comparisons": False,
                                    },
                                },
                            },
                        ],
                    }
                )
            )
            bridge = asyncio.create_task(pair.bridge())
            started = await host.start_campaign(plan["id"])
            saved = await finished(host.physical_campaigns, started["id"])
            assert saved["status"] == "completed", saved
            assert [case["child"]["service"] for case in saved["cases"]] == ["radio", "voice"]
            radio = host.radio.get(saved["cases"][0]["child"]["id"])
            assert radio["sender"] == "B" and radio["verification"]["bytes_equal"]
            assert radio["plan"]["spec"]["source_seed"] == 17
            assert len(host.radio.content(radio["id"], "source").read_bytes()) == 97
            assert (
                host.radio.content(radio["id"], "source").read_bytes()
                == host.radio.content(radio["id"], "recovered").read_bytes()
            )
            voice = host.voice.get(saved["cases"][1]["child"]["id"])
            assert (
                voice["sender"] == "B"
                and voice["delivery_verified"]
                and voice["playback_completed"]
            )
            assert saved["cleanup"]["confirmed"] and not saved["hardware_qualified"]
        finally:
            if bridge:
                bridge.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await bridge
            await host.close()

    asyncio.run(scenario())


def test_restart_interrupts_paused_campaign_without_connecting_or_resuming(tmp_path):
    import json
    import subprocess
    import sys
    import textwrap

    import pytest

    from lora_testbed.host import Host

    script = textwrap.dedent("""
        import asyncio, json, os, sys
        from pathlib import Path
        from lora_testbed.host import Host
        from lora_testbed.campaign_plans import CampaignSpec
        async def main():
            host = Host(Path(sys.argv[1]))
            plan = host.campaign_plans.create(CampaignSpec.model_validate({
                "name":"Crash while paused", "repetitions":2,
                "templates":[{"label":"memory", "case":{"kind":"memory_probe"}}]}))
            started = await host.start_campaign(plan["id"])
            host.physical_campaigns.pause(started["id"])
            await asyncio.sleep(0)
            print(json.dumps({
                "execution": started["id"], "plan": plan["id"], "hash": plan["plan_sha256"]
            }), flush=True)
            os._exit(0)
        asyncio.run(main())
    """)
    result = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path)],
        check=True,
        capture_output=True,
        text=True,
        timeout=8,
    )
    identifiers = json.loads(result.stdout)
    host = Host(tmp_path)
    try:
        saved = host.physical_campaigns.get(identifiers["execution"])
        assert saved["status"] == "interrupted"
        assert saved["reason_code"] == "host_restart"
        assert saved["host_instance_id"] != host.physical_campaigns.instance_id
        assert (
            saved["restart_checkpoint"]["status"]
            == saved["restart_checkpoint"]["stage"]
            == "paused"
        )
        assert all(
            case["status"] == "skipped" and case["reason_code"] == "host_restart"
            for case in saved["cases"]
        )
        assert not saved["cleanup"]["confirmed"]
        assert host.campaign_plans.get(identifiers["plan"])["plan_sha256"] == identifiers["hash"]
        assert not host.busy and not any(node.connected for node in host.physical.values())
        with pytest.raises(ValueError, match="not active"):
            host.physical_campaigns.resume(saved["id"])
    finally:
        asyncio.run(host.close())


def test_blocked_full_procedure_cases_remain_present_without_hardware_or_fake_success(tmp_path):
    from lora_testbed.catalog import ROWS

    with TestClient(create_app(data_dir=tmp_path)) as client:
        plan = client.post(
            "/api/physical-campaigns/plans",
            json={
                "name": "All required procedures",
                "templates": [
                    {"label": row[0], "case": {"kind": "procedure", "catalog_id": row[0]}}
                    for row in ROWS
                ],
            },
        ).json()
        assert len(plan["cases"]) == 23
        started = client.post(
            "/api/physical-campaigns/executions", json={"plan_id": plan["id"]}
        ).json()
        saved = wait_terminal(client, started["id"])
        assert saved["status"] == "blocked"
        assert saved["case_counts"] == {"blocked": 23}
        assert all(
            case["child"] is None and case["reason_code"] == "capability_unavailable"
            for case in saved["cases"]
        )
        assert [case["case_id"] for case in saved["cases"]] == [
            case["id"] for case in plan["cases"]
        ]
        assert not any(node["connected"] for node in client.get("/api/state").json()["nodes"])
        assert not saved["hardware_qualified"]


def test_sec04_campaign_executes_full_shared_matrix_and_exports_child_diagnostics(
    native_library, tmp_path
):
    from test_multi_fragment_radio import Pair

    from lora_testbed.campaign_plans import CampaignSpec
    from lora_testbed.host import Host
    from lora_testbed.physical_campaign_evidence import verify_campaign_bundle

    async def scenario():
        host = Host(tmp_path)
        try:
            await Pair(host, native_library).connect()
            plan = host.campaign_plans.create(
                CampaignSpec.model_validate(
                    {
                        "name": "Local crypto benchmark",
                        "templates": [
                            {
                                "label": "Full SEC-04",
                                "case": {
                                    "kind": "procedure",
                                    "catalog_id": "SEC-04",
                                    "roles": ["A", "B"],
                                },
                            }
                        ],
                    }
                )
            )
            intent = plan["cases"][0]
            assert intent["hardware_preflight"]["ready"], intent
            started = await host.start_campaign(plan["id"])
            async with asyncio.timeout(90):
                await host.physical_campaigns.task
            record = host.physical_campaigns.get(started["id"])
            assert record["status"] == "completed" and record["cleanup"]["confirmed"], record
            assert not record["hardware_qualified"]
            [case] = record["cases"]
            assert case["child"]["service"] == "procedure"
            matrix = host.procedures.get(case["child"]["id"])
            assert matrix["full_plan"] and matrix["assessment"] == "pass", matrix
            assert matrix["case_count"] == 24 and not matrix["hardware_validated"]
            assert matrix["sha256"] == case["preflight"]["procedure_plan_sha256"]
            assert len({row["diagnostic_run_id"] for row in matrix["cases"]}) == 24
            archive = await host.campaign_exports.export(started["id"])
            checked = verify_campaign_bundle(archive)
            assert checked["case_count"] == 1 and checked["child_count"] == 25
        finally:
            await host.close()

    asyncio.run(scenario())


def test_numerical_campaign_uses_the_dashboard_api_without_devices(tmp_path, monkeypatch):
    from lora_testbed import app
    from lora_testbed.physical_campaign_evidence import verify_campaign_bundle

    monkeypatch.setattr(app, "discover_ports", lambda: [])
    root = "/api/physical-campaigns"
    with TestClient(create_app(data_dir=tmp_path)) as client:
        response = client.post(
            f"{root}/plans",
            json={
                "name": "MODEL-01 C1",
                "templates": [{"label": "Independent vectors", "case": {"kind": "model_numeric"}}],
            },
        )
        assert response.status_code == 201, response.text
        plan = response.json()
        assert plan["mode"] == "numerical"
        view = client.get(f"{root}/plans/{plan['id']}/view").json()
        assert view["record"]["mode"] == "numerical"
        [intent] = view["cases"]["rows"]
        assert intent["required_nodes"] == 0 and intent["readiness"]["ready"]
        response = client.post(f"{root}/executions", json={"plan_id": plan["id"]})
        assert response.status_code == 202, response.text
        identifier = response.json()["id"]
        saved = wait_terminal(client, identifier)
        assert saved["status"] == "completed" and saved["assessment"] == "pass"
        assert saved["physical_bindings"] == {} and not saved["hardware_qualified"]
        assert saved["cleanup"]["nodes"] == {}
        assert client.app.state.host.radio.task is None
        [case] = saved["cases"]
        assert case["numerical_result"]["verified_vectors"] == 90
        assert case["child_assessment"] == "pass"
        assert case["numerical_result"]["procedure_id"] == case["child"]["id"]
        assert not case["numerical_result"]["full_procedure_passed"]
        exported = client.get(f"{root}/executions/{identifier}/export")
        assert exported.status_code == 200, exported.text
        verified = verify_campaign_bundle(exported.content)
        assert verified["case_count"] == 1 and verified["child_count"] == 1


def test_campaign_start_selects_distinct_cases_in_original_plan_order(tmp_path, monkeypatch):
    from lora_testbed import app
    from lora_testbed.physical_campaign_evidence import verify_campaign_bundle

    monkeypatch.setattr(app, "discover_ports", lambda: [])
    root = "/api/physical-campaigns"
    with TestClient(create_app(data_dir=tmp_path)) as client:
        response = client.post(
            f"{root}/plans",
            json={
                "name": "Independent software windows",
                "templates": [
                    {"label": label, "case": {"kind": "model_numeric"}}
                    for label in ("First", "Omitted", "Third")
                ],
            },
        )
        assert response.status_code == 201, response.text
        plan = response.json()
        first, _, third = [row["id"] for row in plan["cases"]]
        request = {"plan_id": plan["id"]}
        for selection in (None, [], [first, first], [str(uuid4())]):
            rejected = client.post(f"{root}/executions", json=request | {"case_ids": selection})
            assert rejected.status_code in (400, 422), rejected.text
        assert client.get(f"{root}/executions").json()["executions"] == []
        started = client.post(f"{root}/executions", json=request | {"case_ids": [third, first]})
        assert started.status_code == 202, started.text
        identifier = started.json()["id"]
        saved = wait_terminal(client, identifier)
        assert saved["status"] == "completed" and saved["parent_execution_id"] is None
        assert saved["selected_case_ids"] == [first, third]
        assert [row["case_id"] for row in saved["cases"]] == [first, third]
        assert [row["saved_index"] for row in saved["cases"]] == [0, 2]
        assert client.get(f"{root}/plans/{plan['id']}").json()["plan_sha256"] == plan["plan_sha256"]
        exported = client.get(f"{root}/executions/{identifier}/export")
        assert exported.is_success, exported.text
        assert verify_campaign_bundle(exported.content)["case_count"] == 2


def test_rf_child_failure_stops_both_armed_peers_and_skips_following_cases(
    native_library, tmp_path
):
    import json

    from test_artifact_transfers import finished
    from test_radio_runs import FaultSerial, connected_bench

    from lora_testbed.campaign_plans import CampaignSpec

    class FailedArm(FaultSerial):
        def __init__(self, role, **kwargs):
            super().__init__(**kwargs)
            self.role, self.failed = role, False

        def read(self, count):
            wire = super().read(count)
            if not wire:
                return wire
            record = json.loads(wire)
            if (
                self.role == "A"
                and not self.failed
                and self.commands.get(record.get("command_id")) == "run.arm"
                and record.get("ok")
            ):
                self.failed = True
                record.update(
                    ok=False,
                    result=None,
                    error={
                        "code": "IO_ERROR",
                        "message": "Injected arm reply failure",
                        "field": None,
                        "retryable": False,
                    },
                )
                return json.dumps(record).encode() + b"\n"
            return wire

    async def scenario():
        host, _ = await connected_bench(
            tmp_path, native_library, lambda role, **kwargs: FailedArm(role, **kwargs)
        )
        try:
            plan = host.campaign_plans.create(
                CampaignSpec.model_validate(
                    {
                        "name": "Fail after both arms",
                        "directions": ["A_TO_B"],
                        "templates": [
                            {
                                "label": "radio",
                                "case": {"kind": "known_data", "request": {"message_bytes": 64}},
                            },
                            {
                                "label": "following",
                                "case": {"kind": "memory_probe", "iterations": 1},
                            },
                        ],
                    }
                )
            )
            started = await host.start_campaign(plan["id"])
            saved = await finished(host.physical_campaigns, started["id"])
            assert saved["status"] == "failed"
            assert [case["status"] for case in saved["cases"]] == ["failed", "skipped"]
            assert saved["cases"][1]["reason_code"] == "child_failed"
            child = host.radio.get(saved["cases"][0]["child"]["id"])
            assert "Injected arm reply failure" in child["error"]
            assert child["cleanup"]["confirmed"] and saved["cleanup"]["confirmed"]
            assert all(
                node.health.state == "idle"
                and node.rf_run_id is None
                and not node.health.security_ready
                for node in host.physical.values()
            )
            assert not host.busy
        finally:
            await host.close()

    asyncio.run(scenario())


def test_cancel_during_final_cleanup_cannot_leave_a_finished_campaign_cancelling(
    native_library, tmp_path
):
    import json
    import threading
    import time

    entered = threading.Event()

    class FinalCleanupDelay(NativeSerial):
        def __init__(self):
            super().__init__(native_library)
            self.names, self.terminal, self.status_after_terminal = {}, False, 0

        def write(self, wire):
            command = json.loads(wire)
            self.names[command["command_id"]] = command["name"]
            return super().write(wire)

        def read(self, count):
            wire = super().read(count)
            if not wire:
                return wire
            record = json.loads(wire)
            if record.get("name") == "operation.result":
                self.terminal = True
            if self.terminal and self.names.get(record.get("command_id")) == "status.get":
                self.status_after_terminal += 1
                if self.status_after_terminal == 2:
                    entered.set()
                    time.sleep(0.15)  # Actual cleanup is still running while the operator stops.
            return wire

    with TestClient(create_app(data_dir=tmp_path)) as client:
        host = client.app.state.host
        serial = FinalCleanupDelay()
        host.physical["B"].opener = lambda _: serial
        client.portal.call(host.physical["B"].connect, "isolated-final-cleanup")
        plan = client.post(
            "/api/physical-campaigns/plans",
            json={
                "name": "Stop at final cleanup",
                "templates": [
                    {
                        "label": "memory",
                        "case": {"kind": "memory_probe", "role": "B", "iterations": 1},
                    }
                ],
            },
        ).json()
        started = client.post(
            "/api/physical-campaigns/executions", json={"plan_id": plan["id"]}
        ).json()

        async def wait_cleanup():
            async with asyncio.timeout(3):
                while not entered.is_set():
                    await asyncio.sleep(0.002)

        client.portal.call(wait_cleanup)
        saved = client.post(
            f"/api/physical-campaigns/executions/{started['id']}/cancel", json={}
        ).json()
        assert saved["status"] == "completed", saved
        assert saved["finished_at"] and saved["cleanup"]["confirmed"] and not host.busy


def test_paused_campaign_rejects_same_boot_reconnect_and_never_closes_replacement(
    native_library, tmp_path
):
    with TestClient(create_app(data_dir=tmp_path)) as client:
        host = client.app.state.host
        peers = [NativeSerial(native_library), NativeSerial(native_library)]
        host.physical["B"].opener = lambda _: peers.pop(0)
        client.portal.call(host.physical["B"].connect, "isolated-original-b")
        plan = client.post(
            "/api/physical-campaigns/plans",
            json={
                "name": "Freeze enrolled connection",
                "repetitions": 2,
                "templates": [
                    {
                        "label": "memory",
                        "case": {"kind": "memory_probe", "role": "B", "iterations": 8},
                    }
                ],
            },
        ).json()
        started = client.post(
            "/api/physical-campaigns/executions", json={"plan_id": plan["id"]}
        ).json()
        identifier = started["id"]
        wait_for(client, identifier, lambda record: record["cases"][0]["child"] is not None)
        assert (
            client.post(
                f"/api/physical-campaigns/executions/{identifier}/pause", json={}
            ).status_code
            == 202
        )
        wait_for(client, identifier, lambda record: record["status"] == "paused")
        original = host.physical["B"].connection_id
        # Model an external unplug/reconnect; the public connection control already rejects it.
        client.portal.call(host.physical["B"].connect, "isolated-replacement-b")
        assert host.physical["B"].connection_id != original
        assert (
            client.post(
                f"/api/physical-campaigns/executions/{identifier}/resume", json={}
            ).status_code
            == 400
        )
        cancelled = client.post(
            f"/api/physical-campaigns/executions/{identifier}/cancel", json={}
        ).json()
        assert cancelled["status"] == "cancelled" and not cancelled["cleanup"]["confirmed"]
        assert host.physical["B"].connected and not host.busy
        assert cancelled["cases"][1]["status"] == "skipped"


def test_immediate_global_stop_skips_every_case_before_any_diagnostic_command(
    native_library, tmp_path
):
    import json

    from lora_testbed.campaign_plans import CampaignSpec
    from lora_testbed.host import Host

    class RecordedSerial(NativeSerial):
        def __init__(self):
            super().__init__(native_library)
            self.names = []

        def write(self, wire):
            self.names.append(json.loads(wire)["name"])
            return super().write(wire)

    async def scenario():
        host = Host(tmp_path)
        serial = RecordedSerial()
        host.physical["B"].opener = lambda _: serial
        try:
            await host.physical["B"].connect("isolated-immediate-stop")
            plan = host.campaign_plans.create(
                CampaignSpec.model_validate(
                    {
                        "name": "Immediate cancel",
                        "repetitions": 3,
                        "templates": [
                            {
                                "label": "memory",
                                "case": {"kind": "memory_probe", "role": "B", "iterations": 1},
                            }
                        ],
                    }
                )
            )
            started = await host.start_campaign(plan["id"])
            saved = await host.stop()
            assert saved["id"] == started["id"] and saved["status"] == "cancelled"
            assert all(
                case["status"] == "skipped" and case["child"] is None for case in saved["cases"]
            )
            assert "diag.run" not in serial.names and saved["cleanup"]["confirmed"]
            assert not host.busy
        finally:
            await host.close()

    asyncio.run(scenario())


def test_lost_diagnostic_acceptance_keeps_durable_child_link_and_skips_following_work(
    native_library, tmp_path
):
    import json

    class LostAcceptance(NativeSerial):
        def __init__(self):
            super().__init__(native_library)
            self.names = {}

        def write(self, wire):
            command = json.loads(wire)
            self.names[command["command_id"]] = command["name"]
            return super().write(wire)

        def read(self, count):
            wire = super().read(count)
            if wire and self.names.get(json.loads(wire).get("command_id")) == "diag.run":
                return b""  # Lose every acceptance retry; the C operation actually started.
            return wire

    with TestClient(create_app(data_dir=tmp_path)) as client:
        host = client.app.state.host
        serial = LostAcceptance()
        host.physical["B"].opener = lambda _: serial
        client.portal.call(host.physical["B"].connect, "isolated-lost-acceptance")
        plan = client.post(
            "/api/physical-campaigns/plans",
            json={
                "name": "Lost acceptance",
                "repetitions": 2,
                "templates": [
                    {
                        "label": "memory",
                        "case": {"kind": "memory_probe", "role": "B", "iterations": 10000},
                    }
                ],
            },
        ).json()
        started = client.post(
            "/api/physical-campaigns/executions", json={"plan_id": plan["id"]}
        ).json()
        saved = wait_terminal(client, started["id"])
        assert saved["status"] == "interrupted", saved
        assert [case["status"] for case in saved["cases"]] == ["failed", "skipped"]
        reference = saved["cases"][0]["child"]
        assert reference["service"] == "diagnostic"
        evidence = client.get(
            "/api/diagnostic-runs/" + reference["id"] + "/evidence?include_records=true"
        ).json()
        assert evidence["job"]["status"] == "failed"
        assert evidence["job"]["operation_id"] is None  # A missing acceptance is never invented.
        assert not evidence["job"]["cleanup"]["confirmed"] and not saved["cleanup"]["confirmed"]
        assert any(row["record"].get("name") == "diag.run" for row in evidence["wire"])
        assert not host.busy and not host.physical["B"].connected


def test_host_shutdown_during_child_acceptance_joins_campaign_before_store_close(
    native_library, tmp_path
):
    import json
    import threading
    import time

    from lora_testbed.campaign_plans import CampaignSpec
    from lora_testbed.host import Host

    entered = threading.Event()

    class SlowAcceptance(NativeSerial):
        def write(self, wire):
            if json.loads(wire)["name"] == "diag.run":
                entered.set()
                time.sleep(0.15)
            return super().write(wire)

    async def scenario():
        host = Host(tmp_path)
        serial = SlowAcceptance(native_library)
        host.physical["B"].opener = lambda _: serial
        await host.physical["B"].connect("isolated-campaign-shutdown")
        plan = host.campaign_plans.create(
            CampaignSpec.model_validate(
                {
                    "name": "Shutdown during acceptance",
                    "repetitions": 2,
                    "templates": [
                        {
                            "label": "memory",
                            "case": {"kind": "memory_probe", "role": "B", "iterations": 10000},
                        }
                    ],
                }
            )
        )
        started = await host.start_campaign(plan["id"])
        async with asyncio.timeout(2):
            while not entered.is_set():
                await asyncio.sleep(0.002)
        await host.close()
        assert serial.closed and host.physical_campaigns.current is None
        reopened = Host(tmp_path)
        try:
            saved = reopened.physical_campaigns.get(started["id"])
            assert saved["status"] == "interrupted" and saved["reason_code"] == "host_shutdown"
            assert (
                saved["cases"][1]["status"] == "skipped"
                and saved["cases"][1]["reason_code"] == "host_shutdown"
            )
            child = reopened.diagnostics.get(saved["cases"][0]["child"]["id"])
            assert child["status"] == "cancelled" and child["cleanup"]["confirmed"]
            assert child["node_result"] is not None
            assert saved["cleanup"]["confirmed"] and not reopened.busy
        finally:
            await reopened.close()

    asyncio.run(scenario())


class NumberedCampaignFixture:
    """Saved fake radio rows through the actual campaign ownership and evidence store."""

    def __init__(self, host, monkeypatch):
        self.host = host
        self.started = asyncio.Queue()
        self.closed = []
        self.release = {}
        monkeypatch.setattr(host, "campaign_case_preflight", self.preflight)
        host.campaign_plans.preflight = self.preflight
        monkeypatch.setattr(host, "start_radio", self.start)
        monkeypatch.setattr(host.radio, "numbered_session", self.session)
        monkeypatch.setattr(host.radio, "close_numbered", self.close_session)
        monkeypatch.setattr(host.radio, "stop", self.stop)

    @staticmethod
    def preflight(case):
        return {"ready": True, "blockers": [], "authority": "isolated fixture"}

    @staticmethod
    def session(count, *, lab, security):
        from types import SimpleNamespace
        from uuid import uuid4

        assert not lab and security == "none"
        return SimpleNamespace(
            session_id=uuid4().hex[:16], wire_run_id=str(uuid4()), count=count, next_message=1
        )

    async def start(self, request, *, _owner, _numbered):
        from hashlib import sha256
        from uuid import uuid4

        from lora_testbed.radio_runs import PeerMismatchCheck
        from lora_testbed.storage import utc_now

        assert _owner is self.host.physical_campaigns.owner
        identifier = str(uuid4())
        if _numbered is None:
            assert isinstance(request, PeerMismatchCheck)
        trace = b'{"source":"isolated grouped fixture"}\n'
        (self.host.radio.directory / f"{identifier}.ndjson").write_bytes(trace)
        ordinal = _numbered.next_message if _numbered else 1
        result = {
            "id": identifier,
            "created_at": utc_now(),
            "status": "running",
            "stage": "transmitting",
            "plan": request.plan().model_dump(),
            "sender": request.direction[0],
            "receiver": request.direction[-1],
            "transfers": {},
            "readback_manifests": {},
            "verification": None,
            "cleanup": None,
            "wire_sha256": sha256(trace).hexdigest(),
            "wire_bytes": len(trace),
            "session_id": _numbered.session_id if _numbered else uuid4().hex[:16],
            "wire_run_id": _numbered.wire_run_id if _numbered else identifier,
            "numbered_count": _numbered.count if _numbered else None,
            "message_id": ordinal,
        }
        self.host.radio.save(result)
        permit = self.release[identifier] = asyncio.Event()

        async def terminal():
            try:
                await permit.wait()
                if _numbered:
                    result.update(
                        status="completed",
                        verification={"bytes_equal": True},
                        accounting={"evidence_complete": True},
                    )
                    _numbered.next_message += 1
                else:
                    result.update(
                        status="failed",
                        configuration_check="peer_mismatch",
                        error="Applied fixture settings differ",
                    )
            except asyncio.CancelledError:
                result.update(status="cancelled", error="Stopped by isolated campaign")
            finally:
                result["cleanup"] = {"confirmed": True}
                self.host.radio.save(result)

        self.host.radio.task = asyncio.create_task(terminal())
        await self.started.put((identifier, ordinal))
        return result

    async def stop(self, identifier):
        task = self.host.radio.task
        task.cancel()
        await task
        return self.host.radio.get(identifier)

    async def close_session(self, session, remember):
        self.closed.append(session.session_id)
        remember({"kind": "isolated numbered cleanup"})
        return {role: {"confirmed": True} for role in "AB"}

    async def next_member(self, expected):
        async with asyncio.timeout(2):
            identifier, ordinal = await self.started.get()
        assert ordinal == expected
        return identifier


async def start_grouped_fixture(tmp_path, monkeypatch):
    from uuid import uuid4

    from lora_testbed.campaign_plans import CampaignSpec
    from lora_testbed.host import Host

    host = Host(tmp_path)
    fixture = NumberedCampaignFixture(host, monkeypatch)
    procedure = str(uuid4())
    host.procedures.current = {"id": procedure, "catalog_id": "IF-03"}
    host.procedures.task = asyncio.current_task()
    spec = CampaignSpec.model_validate(
        {
            "name": "Isolated two-case group",
            "templates": [{"label": "clear", "case": {"kind": "known_data"}}],
        }
    )
    plan = host.campaign_plans.create_if03(spec, messages_per_case=2, case_budget_s=120)
    return host, fixture, procedure, plan


def test_if03_grouped_pause_waits_for_case_session_and_rerun_uses_fresh_session(
    tmp_path, monkeypatch
):
    from lora_testbed.physical_campaign_evidence import verify_campaign_bundle

    async def scenario():
        host, fixture, procedure, plan = await start_grouped_fixture(tmp_path, monkeypatch)
        campaign = host.physical_campaigns
        try:
            started = await campaign.start(plan["id"], _procedure_id=procedure)
            first = await fixture.next_member(1)
            assert campaign.pause(started["id"])["status"] == "pause_requested"
            fixture.release[first].set()
            second = await fixture.next_member(2)
            assert not fixture.closed
            fixture.release[second].set()
            async with asyncio.timeout(2):
                while campaign.get(started["id"])["status"] != "paused":
                    await asyncio.sleep(0)
            paused = campaign.get(started["id"])
            initial = paused["cases"][0]["grouped_known_data"]
            assert paused["case_counts"] == {"completed": 1, "pending": 1}
            assert fixture.closed == [initial["session_id"]]
            assert all(member["record_sha256"] for member in initial["members"])
            campaign.resume(started["id"])
            for ordinal in (1, 2):
                fixture.release[await fixture.next_member(ordinal)].set()
            await campaign.task
            saved = campaign.get(started["id"])
            assert saved["status"] == "completed", saved
            assert len(set(fixture.closed)) == 2
            export = verify_campaign_bundle(await host.campaign_exports.export(started["id"]))
            assert export["case_count"] == 2 and export["child_count"] == 4

            selected = saved["cases"][0]["case_id"]
            rerun = await campaign.rerun(started["id"], [selected], _procedure_id=procedure)
            for ordinal in (1, 2):
                fixture.release[await fixture.next_member(ordinal)].set()
            await campaign.task
            rerun = campaign.get(rerun["id"])
            assert rerun["parent_execution_id"] == started["id"]
            assert rerun["selected_case_ids"] == [selected]
            assert rerun["cases"][0]["grouped_known_data"]["session_id"] != initial["session_id"]
            assert campaign.get(started["id"]) == saved
        finally:
            host.procedures.current = host.procedures.task = None
            await host.close()

    asyncio.run(scenario())


def test_if03_grouped_stop_retains_partial_radio_and_skips_unstarted_members(tmp_path, monkeypatch):
    from lora_testbed.physical_campaign_evidence import verify_campaign_bundle

    async def scenario():
        host, fixture, procedure, plan = await start_grouped_fixture(tmp_path, monkeypatch)
        campaign = host.physical_campaigns
        try:
            started = await campaign.start(plan["id"], _procedure_id=procedure)
            active = await fixture.next_member(1)
            saved = await campaign.cancel(started["id"])
            assert saved["status"] == "cancelled", saved
            first, second = saved["cases"]
            assert first["status"] == "cancelled" and second["status"] == "skipped"
            series = first["grouped_known_data"]
            assert fixture.closed == [series["session_id"]]
            assert series["cleanup"]["confirmed"]
            [stopped, skipped] = series["members"]
            assert stopped["child"] == {"id": active, "service": "radio"}
            assert stopped["status"] == "cancelled" and stopped["record_sha256"]
            assert skipped["status"] == "skipped" and skipped["child"] is None
            assert all(
                row["status"] == "skipped" for row in second["grouped_known_data"]["members"]
            )
            bundle = verify_campaign_bundle(await host.campaign_exports.export(started["id"]))
            assert bundle["child_count"] == 1 and bundle["file_count"] == 1
        finally:
            host.procedures.current = host.procedures.task = None
            await host.close()

    asyncio.run(scenario())


def test_if03_configuration_probe_halts_without_opening_numbered_session(tmp_path, monkeypatch):
    from lora_testbed.physical_campaign_evidence import verify_campaign_bundle

    async def scenario():
        host, fixture, procedure, plan = await start_grouped_fixture(tmp_path, monkeypatch)
        campaign = host.physical_campaigns
        try:
            started = await campaign.start(
                plan["id"], _procedure_id=procedure, _reject_configuration=True
            )
            fixture.release[await fixture.next_member(1)].set()
            await campaign.task
            saved = campaign.get(started["id"])
            assert saved["status"] == "failed" and not fixture.closed
            first, second = saved["cases"]
            assert second["status"] == "skipped"
            series = first["grouped_known_data"]
            assert series["configuration_probe"] and series["session_id"] is None
            member, skipped = series["members"]
            assert member["status"] == "failed" and skipped["status"] == "skipped"
            assert member["reason"] == "Applied fixture settings differ"
            assert series["cleanup"]["confirmed"]
            bundle = verify_campaign_bundle(await host.campaign_exports.export(started["id"]))
            assert bundle["child_count"] == 1 and bundle["case_count"] == 2
        finally:
            host.procedures.current = host.procedures.task = None
            await host.close()

    asyncio.run(scenario())


def test_if03_grouped_restart_keeps_interrupted_member_and_never_resumes(tmp_path, monkeypatch):
    import shutil
    import sqlite3
    from contextlib import closing
    from pathlib import Path

    import pytest

    from lora_testbed.host import Host
    from lora_testbed.physical_campaign_evidence import verify_campaign_bundle

    async def scenario():
        source, crashed = tmp_path / "source", tmp_path / "crashed"
        host, fixture, procedure, plan = await start_grouped_fixture(source, monkeypatch)
        campaign = host.physical_campaigns
        try:
            started = await campaign.start(
                plan["id"], _procedure_id=procedure, _enforce_batches=True
            )
            fixture.release[await fixture.next_member(1)].set()
            active = await fixture.next_member(2)
            shutil.copytree(host.radio.directory, crashed / "radio_runs")
            db = host.store.db.execute("PRAGMA database_list").fetchone()[2]
            with closing(sqlite3.connect(crashed / Path(db).name)) as db_copy:
                host.store.db.backup(db_copy)

            reopened = Host(crashed)
            try:
                saved = reopened.physical_campaigns.get(started["id"])
                assert not reopened.busy
                assert saved["status"] == "interrupted" and saved["reason_code"] == "host_restart"
                assert saved["restart_checkpoint"]["stage"] == "child"
                [batch] = saved["batch_runtime"]
                assert saved["restart_checkpoint"]["active_batch_id"] == batch["batch_id"]
                assert batch["status"] == "interrupted"
                assert batch["finished_monotonic_ns"] is None and batch["elapsed_ns"] is None
                assert not batch["cleanup"]["confirmed"] and saved["active_batch_id"] is None
                first, second = saved["cases"]
                assert first["status"] == "interrupted" and second["status"] == "skipped"
                series = first["grouped_known_data"]
                assert not series["cleanup"]["confirmed"]
                completed, interrupted = series["members"]
                assert completed["status"] == "completed" and completed["record_sha256"]
                assert interrupted["status"] == "interrupted" and interrupted["record_sha256"]
                assert interrupted["child"]["id"] == active
                assert all(
                    row["status"] == "skipped" for row in second["grouped_known_data"]["members"]
                )
                archive = await reopened.campaign_exports.export(started["id"])
                assert verify_campaign_bundle(archive)["child_count"] == 2
                child = reopened.radio.get(active)
                child["error"] = "changed after recovery"
                reopened.radio.save(child)
                with pytest.raises(ValueError, match="recorded member hash"):
                    await reopened.campaign_exports.export(started["id"])
            finally:
                await reopened.close()
        finally:
            if campaign.busy:
                await campaign.cancel(campaign.current["id"])
            host.procedures.current = host.procedures.task = None
            await host.close()

    asyncio.run(scenario())


async def start_batch_fixture(tmp_path, monkeypatch, *, timeout_ms=1_735_000):
    from lora_testbed import physical_campaigns
    from lora_testbed.campaign_plans import CampaignSpec
    from lora_testbed.host import Host
    from lora_testbed.physical_campaigns import Child
    from lora_testbed.radio_runs import RadioRunRequest

    host = Host(tmp_path)
    fixture = NumberedCampaignFixture(host, monkeypatch)
    campaign = host.physical_campaigns

    # Reuse the saved fake radio child with one ordinal, without entering IF-03.
    async def launch(spec, reserved, *, reject_configuration=False, preflight=None):
        assert not reject_configuration
        request = RadioRunRequest.model_validate(spec["request"])
        synthetic = fixture.session(1, lab=False, security="none")
        result = await host.start_radio(request, _owner=campaign.owner, _numbered=synthetic)
        identifier = result["id"]
        return Child("radio", identifier, host.radio.task, lambda: host.radio.stop(identifier))

    monkeypatch.setattr(campaign, "launch", launch)
    ticks = [10_000.0]
    monkeypatch.setattr(physical_campaigns, "monotonic", lambda: ticks[0])
    spec = CampaignSpec.model_validate(
        {
            "name": "Isolated bounded batch plan",
            "templates": [
                {
                    "label": "known data",
                    "case": {"kind": "known_data", "request": {"timeout_ms": timeout_ms}},
                }
            ],
        }
    )
    plan = host.campaign_plans.create(spec)
    return host, fixture, plan, ticks


def test_campaign_batch_runtime_stops_active_child_and_skips_later_batch(tmp_path, monkeypatch):
    from lora_testbed.campaign_plans import BATCH_SECONDS
    from lora_testbed.physical_campaign_evidence import verify_campaign_bundle
    from lora_testbed.physical_campaigns import BATCH_CLEANUP_RESERVE_SECONDS, NS_PER_SECOND

    async def scenario():
        host, fixture, plan, ticks = await start_batch_fixture(tmp_path, monkeypatch)
        campaign = host.physical_campaigns
        try:
            assert len(plan["batches"]) == 2
            started = await campaign.start(plan["id"], _enforce_batches=True)
            identifier = await fixture.next_member(1)
            active = campaign.get(started["id"])
            first, _ = active["batch_runtime"]
            assert first["case_counts"] == {"running": 1}
            assert first["batch_id"] == active["active_batch_id"]
            assert first["duration_limit_s"] == BATCH_SECONDS
            ticks[0] += BATCH_SECONDS - BATCH_CLEANUP_RESERVE_SECONDS + 1
            campaign.wake.set()
            async with asyncio.timeout(2):
                await campaign.task
            saved = campaign.get(started["id"])
            assert saved["status"] == "failed" and saved["reason_code"] == "batch_timeout", saved
            first, second = saved["batch_runtime"]
            assert first["status"] == "failed" and first["reason_code"] == "batch_timeout"
            assert first["within_limit"] is True and first["cleanup"]["confirmed"]
            assert first["case_counts"] == {"cancelled": 1}
            assert first["elapsed_ns"] == (BATCH_SECONDS - BATCH_CLEANUP_RESERVE_SECONDS + 1) * (
                NS_PER_SECOND
            )
            assert first["started_at"] and first["finished_at"] and saved["active_batch_id"] is None
            assert second["status"] == "skipped" and second["started_monotonic_ns"] is None
            assert second["case_counts"] == {"skipped": 1}
            assert saved["cases"][0]["child"]["id"] == identifier
            assert saved["cases"][1]["child"] is None
            exported = verify_campaign_bundle(await host.campaign_exports.export(started["id"]))
            assert exported["case_count"] == 2 and exported["child_count"] == 1
        finally:
            await host.close()

    asyncio.run(scenario())


def test_campaign_batch_runtime_starts_next_batch_after_observed_idle_cleanup(
    tmp_path, monkeypatch
):
    from lora_testbed.physical_campaigns import NS_PER_SECOND

    async def scenario():
        host, fixture, plan, ticks = await start_batch_fixture(tmp_path, monkeypatch)
        campaign = host.physical_campaigns
        cleanup = campaign.cleanup
        cleanups = []

        async def observed_cleanup(record):
            ticks[0] += 3
            cleanups.append(record["active_batch_id"])
            await cleanup(record)

        monkeypatch.setattr(campaign, "cleanup", observed_cleanup)
        try:
            started = await campaign.start(plan["id"], _enforce_batches=True)
            first = await fixture.next_member(1)
            ticks[0] += 4
            fixture.release[first].set()
            second = await fixture.next_member(1)
            observed_first, active_second = campaign.get(started["id"])["batch_runtime"]
            assert active_second["started_monotonic_ns"] == observed_first["finished_monotonic_ns"]
            assert observed_first["elapsed_ns"] == 7 * NS_PER_SECOND
            assert observed_first["case_counts"] == {"completed": 1}
            assert observed_first["within_limit"] and observed_first["cleanup"]["confirmed"]
            assert cleanups == [observed_first["batch_id"]]
            ticks[0] += 2
            fixture.release[second].set()
            async with asyncio.timeout(2):
                await campaign.task
            saved = campaign.get(started["id"])
            final = saved["batch_runtime"][1]
            assert saved["status"] == "completed" and final["status"] == "completed"
            assert cleanups == [batch["id"] for batch in plan["batches"]]
            assert final["elapsed_ns"] == 5 * NS_PER_SECOND
            assert final["within_limit"] and final["cleanup"]["confirmed"]

            picked = saved["cases"][0]["case_id"]
            rerun = await campaign.rerun(started["id"], [picked])
            fixture.release[await fixture.next_member(1)].set()
            async with asyncio.timeout(2):
                await campaign.task
            repeated = campaign.get(rerun["id"])
            [batch] = repeated["batch_runtime"]
            assert repeated["parent_execution_id"] == started["id"]
            assert batch["case_ids"] == [picked] and batch["status"] == "completed"
            assert campaign.get(started["id"])["batch_runtime"] == saved["batch_runtime"]
        finally:
            await host.close()

    asyncio.run(scenario())


def test_campaign_batch_pause_does_not_allow_expired_batch_to_start_another_case(
    tmp_path, monkeypatch
):
    from lora_testbed.campaign_plans import BATCH_SECONDS

    async def scenario():
        host, fixture, plan, ticks = await start_batch_fixture(
            tmp_path, monkeypatch, timeout_ms=10_000
        )
        campaign = host.physical_campaigns
        try:
            assert len(plan["batches"]) == 1
            started = await campaign.start(plan["id"], _enforce_batches=True)
            first = await fixture.next_member(1)
            campaign.pause(started["id"])
            fixture.release[first].set()
            async with asyncio.timeout(2):
                while campaign.get(started["id"])["status"] != "paused":
                    await asyncio.sleep(0)
                ticks[0] += BATCH_SECONDS + 1
                campaign.wake.set()
                await campaign.task
            saved = campaign.get(started["id"])
            [batch] = saved["batch_runtime"]
            assert saved["reason_code"] == "batch_timeout"
            assert batch["within_limit"] is False
            assert batch["case_counts"] == {"completed": 1, "skipped": 1}
            assert batch["cleanup"]["confirmed"] and fixture.started.empty()
        finally:
            await host.close()

    asyncio.run(scenario())
