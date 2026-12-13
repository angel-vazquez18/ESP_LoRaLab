"""Attend TIME-02 C5 in isolated native radio, clock and USB fixtures."""

import asyncio
import io
import json
from contextlib import suppress
from copy import deepcopy
from itertools import product
from zipfile import ZipFile

import pytest
import test_clock_command_wire_native as wire_clock
from httpx import ASGITransport, AsyncClient
from test_time02_c4_live_recovery import TimedPair, TimedSerial, TrustedPreparation
from test_time02_c4_live_recovery import clock_ports as clock_ports
from test_time02_live_adapter import FixtureSerial
from test_time02_live_adapter import native_library as native_library
from time02_scope import restore_time02_scope as restore_time02_scope

from lora_testbed.app import create_app
from lora_testbed.integration_matrices import MatrixRequest
from lora_testbed.time02_reset import validate_reenrollment


class ChangedBootSerial(TimedSerial):
    def __init__(self, pair, role, *, boot):
        FixtureSerial.__init__(
            self,
            pair.lib,
            role=role,
            fixture_pulses=lambda: None,
            advertise=True,
            device=wire_clock.A if role == "A" else wire_clock.B,
            boot=boot,
            radio=pair.lib.native_radio_create(),
        )
        self.lock, self.pair = pair.lock, pair


class ResetPreparation(TrustedPreparation):
    def __init__(self, pair, target):
        super().__init__(pair)
        self.target = target

    def prepare(self, case, record, *, read_observer, work):
        if self.initial is not None:
            peer = "B" if self.target == "A" else "A"
            with self.pair.lock:
                assert self.pair.lib.node_control_unbind_clock(self.pair.serials[peer].core.node)
                self.pair.ports[self.target].reset_wire(int(self.target == "B"))
        return super().prepare(case, record, read_observer=read_observer, work=work)


def _loss(_):
    raise OSError("Isolated TIME-02 USB read detached")


@pytest.mark.parametrize(
    ("target", "direction", "repetition", "exposure"),
    [
        (
            target,
            direction,
            repetition,
            "decoded" if repetition == 2 else "loss",
        )
        for target, direction, repetition in product("AB", ("A_TO_B", "B_TO_A"), range(1, 4))
    ]
    + [
        ("A", "A_TO_B", 1, "stop"),
        ("B", "B_TO_A", 1, "stop_during_close"),
        ("B", "B_TO_A", 1, "same_boot"),
    ],
)
def test_native_reset_handoff_and_fresh_clock(
    tmp_path, native_library, clock_ports, monkeypatch, target, exposure, direction, repetition
):
    async def scenario():
        app = create_app(tmp_path)
        async with app.router.lifespan_context(app):
            host = app.state.host
            pair = TimedPair(host, native_library, clock_ports)
            await pair.connect()
            provider = ResetPreparation(pair, target)
            host.procedures.matrices.mount_time02_numbered(provider)
            spec = MatrixRequest(
                catalog_id="TIME-02",
                groups=["C5"],
                directions=[direction],
                repetitions=repetition,
            )
            plan = host.procedures.matrix_preview(spec, host.radio)
            [selected] = [
                row
                for row in plan["cases"]
                if row["reset_role"] == target and row["repetition"] == repetition
            ]
            assert selected["ready"], selected["blockers"]
            if repetition == 1:
                load = {
                    "kind": "processing",
                    "profile_id": "declared-only",
                    "profile_sha256": "a" * 64,
                }
                loaded = MatrixRequest.model_validate(
                    spec.model_dump() | {"time02_load_condition": load}
                )
                declared = host.procedures.matrix_preview(loaded, host.radio)
                loaded_cases = [row for row in declared["cases"] if row["condition"] == "loaded"]
                assert loaded_cases
                assert all(
                    not row["ready"]
                    and any(
                        "authenticated active-load overlap" in blocker
                        for blocker in row["blockers"]
                    )
                    for row in loaded_cases
                )
            preview = host.procedures.matrix_preview(spec, host.radio, case_ids=[selected["id"]])
            matrix = "/api/procedures/matrix"
            port = "isolated-changed-boot-" + target
            monkeypatch.setattr("lora_testbed.host.discover_ports", lambda: [{"device": port}])
            bridge = asyncio.create_task(pair.bridge())
            close_started, release_close = asyncio.Event(), asyncio.Event()
            if exposure == "stop_during_close":
                close_numbered = host.radio.close_numbered

                async def held_close(numbered, retain):
                    close_started.set()
                    await release_close.wait()
                    return await close_numbered(numbered, retain)

                monkeypatch.setattr(host.radio, "close_numbered", held_close)
            fresh = None
            try:
                async with AsyncClient(
                    transport=ASGITransport(app=app), base_url="http://127.0.0.1"
                ) as ui:
                    launch = await ui.post(
                        matrix,
                        params={"expected_plan_sha256": preview["sha256"]},
                        json=spec.model_dump() | {"case_ids": [selected["id"]]},
                    )
                    assert launch.status_code == 202, launch.text
                    first_id = launch.json()["id"]
                    async with asyncio.timeout(15):
                        while host.procedures.busy and not host.procedures.current.get(
                            "time02_reset_operator_action"
                        ):
                            await asyncio.sleep(0.02)
                    stage = host.procedures.get(first_id)
                    assert stage.get("time02_reset_operator_action", {}).get("role") == target, [
                        (case["status"], case.get("reason")) for case in stage["cases"]
                    ]
                    assert len(pair.frames) == 1
                    connection = f"/api/nodes/{target}/connection"
                    refused = await ui.post(connection, json={"port": port})
                    assert refused.status_code == 409
                    if exposure in ("stop", "stop_during_close"):
                        if exposure == "stop_during_close":
                            pair.serials[target].read = _loss
                            async with asyncio.timeout(8):
                                await close_started.wait()
                        stop_task = asyncio.create_task(
                            ui.post("/api/procedures/stop", params={"expected_run_id": first_id})
                        )
                        try:
                            async with asyncio.timeout(8):
                                while (
                                    not host.procedures.task.cancelling() and not stop_task.done()
                                ):
                                    await asyncio.sleep(0.01)
                        finally:
                            release_close.set()
                        stopped = await stop_task
                        assert stopped.status_code == 200, stopped.text
                        assert len(pair.frames) == 1
                        saved = host.procedures.get(first_id)
                        assert saved["status"] == "cancelled"
                        assert "time02_reset_operator_action" not in saved
                        [cancelled] = saved["cases"]
                        assert cancelled["measurements"]["time02_reset"]["state"] == "cancelled"
                        assert any(
                            "time02_reset_checkpoint" in row["document"]
                            for row in host.procedures.all_evidence(first_id)
                        )
                        [terminal] = [
                            row["document"]["time02_reset_terminal"]
                            for row in host.procedures.all_evidence(first_id)
                            if "time02_reset_terminal" in row["document"]
                        ]
                        assert terminal["rf_cleanup"]["A"]["confirmed"]
                        assert not host.physical["A"].health.security_ready
                        if exposure == "stop":
                            assert terminal["rf_cleanup"]["B"]["confirmed"]
                            assert not host.physical["B"].health.security_ready
                        else:
                            assert terminal["rf_cleanup"]["B"]["confirmed"] is False
                            assert terminal["fault"]["kind"] == "serial_io"
                        return
                    fresh = ChangedBootSerial(
                        pair, target, boot=2**32 - 1 if exposure == "same_boot" else 2
                    )
                    if exposure == "decoded":
                        wrong_boot = json.dumps(fresh.core.request()).encode() + b"\n"
                        pair.serials[target].read = lambda _: wrong_boot
                    else:
                        pair.serials[target].read = _loss
                    async with asyncio.timeout(10):
                        await host.procedures.task
                    before = host.procedures.get(first_id)
                    [case] = before["cases"]
                    handoff = case["measurements"]["time02_reset"]
                    assert handoff["state"] == "awaiting_reenrollment", case["reason"]
                    assert handoff["target_fault"]["kind"] == (
                        "identity_change" if exposure == "decoded" else "serial_io"
                    )
                    assert not case["cleanup_verified"]
                    assert "time02_reset_operator_action" not in before
                    assert len(pair.frames) == 1
                    recover = f"/api/procedures/time-02/reset/{first_id}/recover"
                    invalid = await ui.post(
                        recover, json={"case_id": case["id"], "if01_run_id": first_id}
                    )
                    assert invalid.status_code in (400, 409, 422), invalid.text
                    bridge.cancel()
                    with suppress(asyncio.CancelledError):
                        await bridge
                    bridge = None

                    pair.serials[target] = fresh
                    host.physical[target].opener = lambda _: fresh
                    enrolled = await ui.post(connection, json={"port": port})
                    assert enrolled.status_code == 200, enrolled.text
                    invalid = await ui.post(
                        recover, json={"case_id": case["id"], "if01_run_id": first_id}
                    )
                    assert invalid.status_code in (400, 409, 422), invalid.text
                    if exposure == "same_boot":
                        assert len(pair.frames) == 1
                        assert not host.procedures.busy
                        return
                    proof_spec = MatrixRequest(
                        catalog_id="IF-01", groups=["C5"], repetitions=1, roles=[target]
                    )
                    proof = await ui.post(matrix, json=proof_spec.model_dump())
                    assert proof.status_code == 202, proof.text
                    async with asyncio.timeout(10):
                        await host.procedures.task
                    bridge = asyncio.create_task(pair.bridge())
                    request = {"case_id": case["id"], "if01_run_id": proof.json()["id"]}
                    node = host.physical[target]
                    evidence = node.enrollment_receipt
                    receipt = {
                        "binding": host.adapter.bind(target),
                        "prior_binding": {"role": target, **node.previous_boot_binding},
                        "completed_monotonic_ns": evidence["completed_monotonic_ns"],
                        "trace": evidence["trace"],
                        "if01_procedure_id": request["if01_run_id"],
                    }
                    damaged = deepcopy(case)
                    damaged["measurements"]["time02_reset"]["checkpoint_sha256"] = "0" * 64
                    with pytest.raises(ValueError, match="failed its saved digest check"):
                        validate_reenrollment(
                            host.procedures, host.radio, host.adapter, before, damaged, receipt
                        )
                    wrong_prior = receipt | {"prior_binding": receipt["binding"]}
                    with pytest.raises(ValueError, match="same device on the changed boot"):
                        validate_reenrollment(
                            host.procedures, host.radio, host.adapter, before, case, wrong_prior
                        )
                    recovered = await ui.post(recover, json=request)
                    assert recovered.status_code == 202, recovered.text
                    async with asyncio.timeout(35):
                        await host.procedures.task
                    final = host.procedures.get(recovered.json()["id"])
                    [fresh_case] = final["cases"]
                    assert fresh_case["assessment"] == "pass", fresh_case["reason"]
                    assert fresh_case["cleanup_verified"]
                    assessment = fresh_case["measurements"]["time02_reset"]
                    assert assessment["state"] == "verified"
                    rows = assessment["members"]
                    assert [row["ordinal"] for row in rows] == list(range(1, 11))
                    assert [row["wire_message_id"] for row in rows] == [1] + list(range(1, 10))
                    assert rows[0]["projection"]["valid"] and rows[-1]["projection"]["valid"]
                    for row in rows[1:-1]:
                        projection = row["projection"]
                        assert projection["reason"] == "calibration_invalidated_by_reset"
                        assert not projection["valid"]
                        assert projection["tx_command_to_rx_done_us"] is None
                        assert projection["tx_command_to_application_accept_us"] is None
                    assert len(fresh_case["run_ids"]) == 9
                    assert all(not node.health.security_ready for node in host.physical.values())
                    assert all(not port.port_flags() & 7 for port in clock_ports.values())
                    repeated = await ui.post(recover, json=request)
                    assert repeated.status_code == 409, repeated.text
                    for identifier in (first_id, final["id"]):
                        bundle = await ui.get(
                            f"/api/procedures/runs/{identifier}/export/zip",
                            params={"case_id": case["id"]},
                        )
                        assert bundle.status_code == 200, bundle.text
                        with ZipFile(io.BytesIO(bundle.content)) as files:
                            assert any(
                                path.endswith("/acquisition.json") for path in files.namelist()
                            )
                            if identifier == final["id"]:
                                assert any(
                                    path.endswith("/verified-companion.json")
                                    for path in files.namelist()
                                )
            finally:
                if bridge is not None:
                    bridge.cancel()
                    with suppress(asyncio.CancelledError):
                        await bridge
                if fresh is not None and fresh not in pair.serials.values():
                    fresh.close()

    asyncio.run(scenario())
