"""Check the local MODEL-01 C3 read-only API and selected case export."""

import asyncio
import hashlib
import io
import json
import sqlite3
import zipfile
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient
from test_model_host_timing_config import inputs as inputs
from test_model_host_timing_config import startup as startup
from test_model_host_timing_evidence import completed_cases as completed_cases
from test_multi_fragment_radio import Pair
from test_node_control_native import native_library as native_library
from uvicorn import Config

from lora_testbed.app import create_app
from lora_testbed.integration_execution import IntegrationExecution
from lora_testbed.integration_matrices import MatrixRequest, compile_matrix
from lora_testbed.model_host_timing_provider import LocalHostTimingProvider
from lora_testbed.model_host_timing_store import HostTimingStore


def test_model_timing_startup_rejects_single_manifest_setting(tmp_path, monkeypatch):
    monkeypatch.setenv("LORALAB_MODEL_HOST_TIMING_MANIFEST", "model-timing/manifest.json")
    monkeypatch.delenv("LORALAB_MODEL_HOST_TIMING_MANIFEST_SHA256", raising=False)

    with pytest.raises(ValueError, match="one private manifest and digest pair"):
        with TestClient(create_app(tmp_path)):
            pytest.fail("incomplete startup configuration was accepted")


def test_model_timing_startup_rejects_multiple_authorities(tmp_path, monkeypatch):
    monkeypatch.setenv("LORALAB_MODEL_HOST_TIMING_AUTHORITY_DIR", str(tmp_path))
    monkeypatch.setenv("LORALAB_MODEL_HOST_TIMING_AUTHORITY_PUBLIC_KEY", "a" * 64)
    monkeypatch.setenv("LORALAB_MODEL_HOST_TIMING_MANIFEST", str(tmp_path / "manifest.json"))
    monkeypatch.setenv("LORALAB_MODEL_HOST_TIMING_MANIFEST_SHA256", "b" * 64)
    with pytest.raises(ValueError, match="one private signed authority"):
        with TestClient(create_app(tmp_path)):
            pytest.fail("multiple timing authorities were accepted")


def test_model_timing_startup_loads_the_independently_pinned_provider(
    tmp_path, monkeypatch, startup
):
    store, scope, path, _, digest = startup
    monkeypatch.setenv("LORALAB_MODEL_HOST_TIMING_MANIFEST", str(path))
    monkeypatch.setenv("LORALAB_MODEL_HOST_TIMING_MANIFEST_SHA256", digest)
    app = create_app(
        store.path.parent.parent, exclusive_backend=True, hil_state_dir=tmp_path / "hil"
    )

    async def verify():
        async with app.router.lifespan_context(app):
            provider = app.state.model_host_timing_provider
            assert isinstance(provider, LocalHostTimingProvider)
            assert provider._environment == scope.environment
            assert app.state.host.procedures.matrices._model_host_timing_provider is provider

    loop_factory = Config(app).get_loop_factory()
    with asyncio.Runner(loop_factory=loop_factory) as runner:
        runner.run(verify())


def test_stop_joins_terminal_capture_read_before_host_shutdown():
    async def scenario():
        loop = asyncio.get_running_loop()
        started = asyncio.Event()
        release, finished = Event(), Event()
        ledger, radio = object(), object()

        def finish_run(run, *, procedures, radio):
            assert run["status"] == "completed" and procedures is ledger
            loop.call_soon_threadsafe(started.set)
            assert release.wait(2)
            finished.set()

        execution = IntegrationExecution(ledger)
        provider = SimpleNamespace(finish_run=finish_run)
        task = asyncio.create_task(
            execution.finish_model_host_timing(provider, {"status": "completed"}, radio)
        )
        await asyncio.wait_for(started.wait(), 1)
        try:
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done()
        finally:
            release.set()
        await asyncio.wait_for(task, 1)
        assert finished.is_set()

    asyncio.run(scenario())


def test_cancelled_preselection_joins_worker_before_releasing_the_start_request():
    async def scenario():
        loop = asyncio.get_running_loop()
        entered, release = asyncio.Event(), Event()

        def prepare_run(identity, run):
            assert identity == run["id"]
            loop.call_soon_threadsafe(entered.set)
            assert release.wait(2)
            return 1

        run = {"id": str(uuid4())}
        provider = SimpleNamespace(prepare_run=prepare_run)
        execution = IntegrationExecution(object())
        pending = asyncio.create_task(execution.prepare_model_host_timing(provider, run))
        await asyncio.wait_for(entered.wait(), 1)
        try:
            pending.cancel()
            await asyncio.sleep(0)
            assert not pending.done()
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(pending, 1)

    asyncio.run(scenario())


def test_stop_reports_model_admission_storage_error():
    async def scenario():
        entered, release = asyncio.Event(), asyncio.Event()

        def fail_save(run):
            raise sqlite3.OperationalError("fixture write failure")

        async def prepare(provider, run):
            entered.set()
            await release.wait()

        execution = IntegrationExecution(SimpleNamespace(save=fail_save))
        execution.prepare_model_host_timing = prepare
        run = {"id": str(uuid4()), "cases": []}
        start = asyncio.create_task(execution.prepare_model_start(object(), run))
        await asyncio.wait_for(entered.wait(), 1)
        stop = asyncio.create_task(
            execution.stop_pending_model_start(shutdown=False, expected_run_id=run["id"])
        )
        try:
            await asyncio.sleep(0)
            assert run["status"] == "cancelled"
        finally:
            release.set()
        results = await asyncio.gather(start, stop, return_exceptions=True)
        assert all(isinstance(result, sqlite3.OperationalError) for result in results)

    asyncio.run(scenario())


@pytest.mark.parametrize("stop_path", ["/api/procedures/stop", "/api/runs/stop"])
def test_stop_cancels_model_start_during_private_admission(tmp_path, native_library, stop_path):
    async def scenario():
        loop = asyncio.get_running_loop()
        entered, release = asyncio.Event(), Event()

        def prepare_run(identity, run):
            assert identity == run["id"] and run["created_at"] is None
            loop.call_soon_threadsafe(entered.set)
            assert release.wait(2)
            return 1

        def finish_run(*args, **kwargs):
            pytest.fail("a stopped admission must not dispatch")

        provider = SimpleNamespace(prepare_run=prepare_run, finish_run=finish_run)
        app = create_app(tmp_path, model_host_timing_provider=provider)
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client,
        ):
            host = app.state.host
            pair = Pair(host, native_library)
            await pair.connect()
            spec = MatrixRequest(
                catalog_id="MODEL-01",
                groups=["C3"],
                directions=["A_TO_B"],
                repetitions=1,
                messages_per_case=1,
                subset_sizes=[64],
            )
            case_id = next(
                row["id"] for row in compile_matrix(spec)["cases"] if row["policy"] == "none"
            )
            case_ids = [case_id]
            plan = compile_matrix(spec, case_ids=case_ids)
            start = asyncio.create_task(
                host.start_procedure_matrix(
                    spec, expected_plan_sha256=plan["sha256"], case_ids=case_ids
                )
            )
            await asyncio.wait_for(entered.wait(), 1)
            active = host.procedures.snapshot()["active_run"]
            assert active["status"] == "preparing" and host.busy
            stop = asyncio.create_task(client.post(stop_path))
            try:
                async with asyncio.timeout(1):
                    while host.procedures.matrices._pending_model_start[0]["status"] == "preparing":
                        await asyncio.sleep(0.005)
                assert not stop.done()
                assert host.procedures.matrices._pending_model_start[0]["status"] == "cancelled"
            finally:
                release.set()
            run, response = await asyncio.gather(start, stop)
            assert response.status_code == 200
            assert response.json()["id"] == run["id"]
            assert response.json()["status"] == run["status"] == "cancelled"
            assert response.json()["completed_cases"] == run["completed_cases"] == 0
            assert host.procedures.get(run["id"])["cases"][0]["status"] == "skipped"
            assert host.radio.current is None
            assert not host.procedures.busy

    asyncio.run(scenario())


def test_saved_c3_host_timing_view_and_zip_use_the_server_provider(completed_cases):
    row = next(row for row in completed_cases if row["case"]["policy"] == "none")
    procedure_url = f"/api/procedures/runs/{row['run']['id']}"
    case_id, child_id = row["case"]["id"], row["child"]["id"]
    params = {"case_id": case_id}
    view = f"{procedure_url}/model-timing-evidence"
    export = f"{procedure_url}/export/zip"
    acquisition = row["trusted_acquisition"]
    store = HostTimingStore(row["directory"])
    provider = LocalHostTimingProvider(store, **row["provider_configuration"])
    assert provider.load_acquisition(row["run"]["id"], case_id, child_id) == acquisition
    assert provider.load_acquisition(str(uuid4()), case_id, child_id) is None
    assert provider.load_acquisition(row["run"]["id"], case_id, str(uuid4())) is None
    with TestClient(create_app(row["directory"], model_host_timing_provider=provider)) as client:
        assert client.app.state.host.procedures.matrices._model_host_timing_provider is provider
        result = client.get(view, params=params)
        assert result.status_code == 200, result.text
        report = result.json()
        assert report["provider_configured"] and report["reason"] is None
        terminal_assessment = report["terminal_assessment"]
        assert terminal_assessment["outcome"] == "pass"
        [member] = report["members"]
        assert member["child_run_id"] == child_id and member["status"] == "within_declared_bounds"
        assert member["declaration_sha256"] == acquisition.declaration_sha256
        assert member["whole"]["timing_uncertainty_ns"] == 20
        assert member["whole"]["observed_ns"] == row["child"]["host_transaction"]["elapsed_ns"]
        assert not member["hardware_qualified"]

        # The C2 attachment POST must not accept declarations or authority for C3.
        rejected = client.post(view, params=params, json=acquisition.model_dump())
        assert rejected.status_code == 404
        bundle = client.get(export, params=params)
        assert bundle.status_code == 200, bundle.text

    with zipfile.ZipFile(io.BytesIO(bundle.content)) as archive:
        path = f"case-evidence/{case_id}/host-timing-comparison.json"
        raw = archive.read(path)
        assert json.loads(raw) == report
        assert (
            json.loads(archive.read("manifest.json"))["sha256"][path]
            == hashlib.sha256(raw).hexdigest()
        )
        assert "trace_b64" not in raw.decode()
        assert "manifest_sha256" not in raw.decode()
        assert all("private_model_host_timing" not in name for name in archive.namelist())

    with TestClient(create_app(row["directory"])) as client:
        result = client.get(view, params=params)
        assert result.status_code == 200
        report = result.json()
        assert report == {
            "provider_configured": False,
            "members": [],
            "reason": "No trusted local host timing provider is configured",
            "terminal_assessment": terminal_assessment,
        }
        bundle = client.get(export, params=params)
        assert bundle.status_code == 200
        with zipfile.ZipFile(io.BytesIO(bundle.content)) as archive:
            assert json.loads(archive.read(path)) == report
