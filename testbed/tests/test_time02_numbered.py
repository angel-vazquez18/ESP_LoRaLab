"""Exercise the clock/radio rendezvous without devices."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from lora_testbed.clock_analysis import MAX_AGE_US
from lora_testbed.clock_rf_evidence import radio_clock_context
from lora_testbed.experiments_v2 import KnownDataPlan, ldro_enabled
from lora_testbed.integration_matrices import MatrixRequest, compile_matrix
from lora_testbed.time02_numbered import NumberedClockOwner, member_dwell_us, request_for
from lora_testbed.time02_supervisor import Time02Supervisor
from lora_testbed.time02_verified_archive import VerifiedTime02Archive


def test_authored_c1_dwell_reserves_active_message_time_within_clock_age():
    plan = compile_matrix(MatrixRequest(catalog_id="TIME-02", groups=["C1"], repetitions=1))
    assert {case["direction"] for case in plan["cases"]} == {"A_TO_B", "B_TO_A"}
    for case in plan["cases"]:
        assert 0 < member_dwell_us(request_for(case)) == 319_936 < MAX_AGE_US


class PreparedCapture(Time02Supervisor):
    def __init__(self, capture, clock_ready, expired, work):
        self.capture = capture
        self.clock_ready = clock_ready
        self.expired = expired
        self.work = work

    async def execute(
        self, ledger, run, case, adapter, *, finalize_case=True, confirm_rf_uptime=False
    ):
        assert not finalize_case
        assert confirm_rf_uptime
        await self.clock_ready.wait()
        work = asyncio.create_task(self.work(object()))
        expiry = asyncio.create_task(self.expired.wait())
        try:
            done, _ = await asyncio.wait({work, expiry}, return_when=asyncio.FIRST_COMPLETED)
            if expiry in done:
                raise ValueError("calibration expired")
            case["measurements"] = {
                "time02_capture": {
                    "state": "verified",
                    "cleanup": dict.fromkeys("AB", {"confirmed": True, "evidence_complete": True}),
                }
            }
            return Mock(spec=VerifiedTime02Archive)
        finally:
            for task in (work, expiry):
                task.cancel()
            await asyncio.gather(work, expiry, return_exceptions=True)


def setup_owner():
    ready, expired = asyncio.Event(), asyncio.Event()
    plan = KnownDataPlan()
    settings = {
        "radio": {**plan.radio.model_dump(), "ldro_enabled": ldro_enabled(plan.radio)},
        "link": plan.link.model_dump(),
        "config_revision": 1,
    }
    record = {
        "id": str(uuid4()),
        "wire_run_id": str(uuid4()),
        "session_id": "0000000000000001",
        "applied_settings": dict.fromkeys("AB", settings),
    }
    bindings = {role: {"role": role} for role in "AB"}
    capture = SimpleNamespace(
        context=radio_clock_context(record),
        bindings=bindings,
        enable_numbered_rf_pacing=lambda: None,
    )

    def prepare(case, original, *, read_observer, work):
        assert original is record
        return PreparedCapture(capture, ready, expired, work)

    owner = NumberedClockOwner(
        SimpleNamespace(prepare=prepare),
        None,
        {"physical_bindings": bindings},
        {},
        None,
        None,
        None,
    )
    return owner, record, ready, expired


def test_radio_admission_waits_for_clock_then_fences_without_terminal_child():
    async def scenario():
        owner, record, ready, _ = setup_owner()
        admission = asyncio.create_task(owner.ready(record))
        await asyncio.sleep(0)
        assert not admission.done()
        ready.set()
        await asyncio.wait_for(admission, 1)
        assert await asyncio.wait_for(owner.fence(), 1)

    asyncio.run(scenario())


def test_expired_capture_cancels_current_radio_member_and_fails_fence():
    async def scenario():
        owner, record, ready, expired = setup_owner()
        ready.set()
        await asyncio.wait_for(owner.ready(record), 1)
        entered, released = asyncio.Event(), asyncio.Event()

        async def run_child(request, numbered):
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                released.set()

        member = asyncio.create_task(owner.run_child(run_child, None, None))
        await asyncio.wait_for(entered.wait(), 1)
        expired.set()
        with pytest.raises(ValueError, match="clock acquisition ended"):
            await asyncio.wait_for(member, 1)
        assert released.is_set()
        assert await asyncio.wait_for(owner.fence(), 1) is False

    asyncio.run(scenario())


def test_cancelled_fence_waits_for_capture_cleanup():
    async def scenario():
        owner, _, _, _ = setup_owner()
        entered, closed = asyncio.Event(), asyncio.Event()

        async def capture():
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                await asyncio.sleep(0)
                closed.set()

        owner.capture_task = asyncio.create_task(capture())
        await entered.wait()
        fence = asyncio.create_task(owner.fence())
        await asyncio.sleep(0)
        fence.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(fence, 1)
        assert closed.is_set() and owner.capture_task.done()

    asyncio.run(scenario())


def test_wire_prefix_matches_the_exact_original_live_events(tmp_path):
    async def scenario():
        owner, record, _, _ = setup_owner()
        owner.radio = SimpleNamespace(content=lambda identifier, kind: tmp_path / kind)
        for kind in ("source", "recovered"):
            (tmp_path / kind).write_bytes(b"verified")
        event = {"name": "message.result"}
        row = {"direction": "node_event", "role": "B", "record": event}
        wire = (json.dumps(row) + "\n").encode()
        record.update(wire_bytes=len(wire), events=[{"role": "B", **event}])
        (tmp_path / "wire").write_bytes(wire + b'{"later":true}\n')
        assert owner.checkpoint(record, b"verified")[0] == len(wire)
        (tmp_path / "wire").write_bytes(wire.replace(b'"B"', b'"A"'))
        with pytest.raises(ValueError, match="wire events differ"):
            owner.checkpoint(record, b"verified")

    asyncio.run(scenario())
