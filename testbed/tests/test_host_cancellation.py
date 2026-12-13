"""Stopping a parent must end nested work without holding its launch lock."""

import asyncio
from threading import Event
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient
from test_nodes import FirmwarePeer

from lora_testbed import host as host_module
from lora_testbed.app import create_app
from lora_testbed.host import Host
from lora_testbed.integration_execution import IntegrationExecution
from lora_testbed.procedure_runs import ProcedureService


def isolated_host():
    """Use the real stop paths without a store, serial port or firmware fixture."""
    host = Host.__new__(Host)
    host.lock = asyncio.Lock()
    host.physical_campaigns = SimpleNamespace(busy=False, current=None)
    host.procedures = ProcedureService.__new__(ProcedureService)
    host.procedures.matrices = IntegrationExecution(host.procedures)
    host.procedures.current = {"id": "procedure", "status": "running", "reason": None}
    return host


def test_shutdown_closes_other_node_and_store_after_serial_close_failure(tmp_path, monkeypatch):
    async def scenario():
        host = Host(tmp_path)
        operations = []
        close_store = host.store.close

        async def first_close():
            operations.append("A")
            raise OSError("fixture port close failed")

        async def peer_close():
            operations.append("B")

        def close_storage():
            operations.append("store")
            close_store()

        monkeypatch.setattr(host.physical["A"], "close", first_close)
        monkeypatch.setattr(host.physical["B"], "close", peer_close)
        monkeypatch.setattr(host.store, "close", close_storage)
        try:
            with pytest.raises(OSError, match="fixture port close failed"):
                await host.close()
            assert operations == ["A", "B", "store"]
        finally:
            if "store" not in operations:
                close_store()

    asyncio.run(scenario())


def test_global_stop_cancels_parent_before_another_nested_trial_starts():
    async def scenario():
        host = isolated_host()
        entered, trial_stopped = asyncio.Event(), asyncio.Event()
        launches = []

        async def stop_trial():
            trial_stopped.set()
            return {"status": "cancelled"}

        host.lab_trials = SimpleNamespace(busy=True, stop=stop_trial)

        async def procedure():
            try:
                for ordinal in range(2):
                    launches.append(ordinal)
                    entered.set()
                    await trial_stopped.wait()
            except asyncio.CancelledError:
                await host.lab_trials.stop()
                host.procedures.current["status"] = "cancelled"

        host.procedures.task = asyncio.create_task(procedure())
        await entered.wait()
        result = await host.stop()
        await host.procedures.task
        assert result["status"] == "cancelled"
        assert launches == [0]
        assert not host.procedures.busy
        assert trial_stopped.is_set()

    asyncio.run(scenario())


@pytest.mark.parametrize("endpoint", ["/api/procedures/stop", "/api/v2/stop"])
def test_procedure_stop_endpoint_allows_nested_launch_to_finish_cleanup(endpoint):
    async def scenario():
        host = isolated_host()
        launch_gate, entered = asyncio.Event(), asyncio.Event()
        launched = []

        async def start_radio(request):
            launched.append(request)
            return {"id": "child"}

        host.require_available_bench = lambda owner: None
        host.radio = SimpleNamespace(start=start_radio)

        async def nested_child():
            await launch_gate.wait()
            await host.start_radio("isolated-child")

        async def procedure():
            child = asyncio.create_task(nested_child())
            entered.set()
            try:
                await asyncio.shield(child)
            except asyncio.CancelledError:
                # The nested runner must finish its pending launch and cleanup.
                launch_gate.set()
                await child
                host.procedures.current["status"] = "cancelled"

        host.procedures.task = asyncio.create_task(procedure())
        await entered.wait()
        app = create_app()
        app.state.host = host
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://127.0.0.1"
        ) as client:
            stopped = asyncio.create_task(client.post(endpoint))
            try:
                done, _ = await asyncio.wait({stopped}, timeout=1)
                assert done, "Stop held the bench lock needed by nested cleanup"
                response = stopped.result()
                assert response.status_code == 200
                assert response.json()["status"] == "cancelled"
                assert launched == ["isolated-child"]
                assert not host.lock.locked()
                assert not host.procedures.busy
            finally:
                if not stopped.done():
                    stopped.cancel()
                await asyncio.gather(stopped, host.procedures.task, return_exceptions=True)

    asyncio.run(scenario())


def test_repeated_stop_and_cancelled_caller_preserve_procedure_cleanup():
    async def scenario():
        host = isolated_host()
        entered, cleaning, finish_cleanup = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def procedure():
            try:
                entered.set()
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cleaning.set()
                await finish_cleanup.wait()
                host.procedures.current["status"] = "cancelled"

        host.procedures.task = asyncio.create_task(procedure())
        await entered.wait()
        first = asyncio.create_task(host.procedures.stop())
        await cleaning.wait()
        second = asyncio.create_task(host.procedures.stop())
        await asyncio.sleep(0)
        first.cancel()
        try:
            await asyncio.gather(first, return_exceptions=True)
            assert not host.procedures.task.done()
            assert host.procedures.task.cancelling() == 1
            finish_cleanup.set()
            result = await second
            assert result["status"] == "cancelled"
            assert not host.procedures.busy
        finally:
            finish_cleanup.set()
            await asyncio.gather(first, second, host.procedures.task, return_exceptions=True)

    asyncio.run(scenario())


@pytest.mark.parametrize("target", [None, "replacement-port"])
def test_cancelled_disconnect_settles_before_same_port_reassignment(tmp_path, monkeypatch, target):
    async def scenario():
        loop = asyncio.get_running_loop()
        closing = asyncio.Event()
        finish_close = Event()

        class ClosingPeer(FirmwarePeer):
            def close(self):
                loop.call_soon_threadsafe(closing.set)
                assert finish_close.wait(timeout=3)
                super().close()

        host = Host(tmp_path)
        old, new = ClosingPeer(), FirmwarePeer()
        opened = []

        def reopen(port):
            assert old.closed
            opened.append(port)
            return new

        monkeypatch.setattr(
            host_module,
            "discover_ports",
            lambda: [{"device": "old-port"}, {"device": "replacement-port"}],
        )
        host.physical["A"].opener = lambda port: old if port == "old-port" else reopen(port)
        host.physical["B"].opener = reopen
        await host.connect_node("A", "old-port")
        pending = asyncio.create_task(host.connect_node("A", target))
        try:
            async with asyncio.timeout(3):
                await closing.wait()
                pending.cancel()
                await asyncio.sleep(0)
                pending.cancel()
                await asyncio.sleep(0)
                assert host.lock.locked() and not pending.done()
                assert not opened
                finish_close.set()
                with pytest.raises(asyncio.CancelledError):
                    await pending
                assert old.closed and host.physical["A"].serial is None and not opened
                recovered = await host.connect_node("B", "old-port")
                assert recovered["connected"] and recovered["health"]["node_role"] == "B"
                assert opened == ["old-port"]
        finally:
            finish_close.set()
            await asyncio.gather(pending, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())


def test_failed_close_reserves_same_port_until_explicit_retry(tmp_path, monkeypatch):
    async def scenario():
        class FaultedPeer(FirmwarePeer):
            can_close = False

            def close(self):
                if not self.can_close:
                    raise OSError("fixture close failed")
                super().close()

        host = Host(tmp_path)
        old, new = FaultedPeer(), FirmwarePeer()
        opened = []

        def reopen(port):
            opened.append(port)
            return new

        monkeypatch.setattr(host_module, "discover_ports", lambda: [{"device": "owned-port"}])
        host.physical["A"].opener = lambda _: old
        host.physical["B"].opener = reopen
        try:
            await host.connect_node("A", "owned-port")
            with pytest.raises(OSError, match="fixture close failed"):
                await host.connect_node("A", None)
            assert not old.closed and not host.physical["A"].connected
            with pytest.raises(ValueError, match="already assigned"):
                await host.connect_node("B", "owned-port")
            assert not opened
            assert host.physical["A"].snapshot()["connection_state"] == "error"

            old.can_close = True
            released = await host.connect_node("A", None)
            assert old.closed and released["connection_state"] == "disconnected"
            recovered = await host.connect_node("B", "owned-port")
            assert recovered["connected"] and opened == ["owned-port"]
        finally:
            old.can_close = True
            await host.close()

    asyncio.run(scenario())
