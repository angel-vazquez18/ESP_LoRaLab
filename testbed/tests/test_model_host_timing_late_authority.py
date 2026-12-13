"""Verify signed, post-connect MODEL-01 admission and retained acquisition custody."""

import asyncio
from contextlib import closing
from datetime import datetime
from unittest.mock import patch
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient
from test_model_host_timing_evidence import _documents, _pinned_origin, _submission
from test_multi_fragment_radio import Pair
from test_node_control_native import native_library as native_library

from lora_testbed import model_host_timing_config as startup_config
from lora_testbed import model_host_timing_late_authority as late_config
from lora_testbed import model_series
from lora_testbed.app import create_app
from lora_testbed.experiments_v2 import MODEL_VERSION, ldro_enabled
from lora_testbed.integration_matrices import MatrixRequest, compile_matrix
from lora_testbed.model_host_timing_config import measure_model_host_environment
from lora_testbed.model_host_timing_evidence import HostTimingScope
from lora_testbed.model_host_timing_late_authority import LateModelHostTimingAuthority
from lora_testbed.model_host_timing_store import HostTimingStore
from lora_testbed.model_timing_evidence import _json, _sha
from lora_testbed.paths import REPOSITORY_ROOT

_SETTINGS = {"exclusive_backend": False, "managed_hil": False}
_C3_READY = {"catalog_id": "MODEL-01", "cases": [{"group": "C3", "ready": True}]}


def _private_file(path, raw):
    with path.open("xb") as stream:
        stream.write(raw)
    path.chmod(0o600)


def _write_selector(directory, raw):
    temporary = directory / "pending-selector.json"
    _private_file(temporary, raw)
    temporary.replace(directory / "selector.json")


def _signed_selector(key, generation, digest):
    payload = {
        "kind": "model01_late_authority_selector_v1",
        "generation": generation,
        "revision_sha256": digest,
    }
    return _json({**payload, "signature": key.sign(_json(payload)).hex()})


@pytest.fixture
def authority_files(tmp_path, monkeypatch):
    key = Ed25519PrivateKey.generate()
    authority_dir = tmp_path / "authority"
    authority_dir.mkdir(mode=0o700)
    data_dir = tmp_path / "data"
    monkeypatch.setenv("LORALAB_MODEL_HOST_TIMING_AUTHORITY_DIR", str(authority_dir))
    monkeypatch.setenv(
        "LORALAB_MODEL_HOST_TIMING_AUTHORITY_PUBLIC_KEY", key.public_key().public_bytes_raw().hex()
    )
    monkeypatch.delenv("LORALAB_MODEL_HOST_TIMING_MANIFEST", raising=False)
    monkeypatch.delenv("LORALAB_MODEL_HOST_TIMING_MANIFEST_SHA256", raising=False)
    return data_dir, authority_dir, key


def _provision(directory, data_dir, plan, case, spec, nodes, *, wrong_connection=False):
    environment = measure_model_host_environment(data_dir, "late-fixture-host", **_SETTINGS)
    request = model_series.message_request(spec, case, 0)
    scope = HostTimingScope(
        catalog_id="MODEL-01",
        group="C3",
        model_version=MODEL_VERSION,
        procedure_revision=plan["procedure_revision"],
        procedure_source_sha256=_sha((REPOSITORY_ROOT / "docs/test_procedures.md").read_bytes()),
        procedure_plan_sha256=plan["sha256"],
        case_id=case["id"],
        case_repetition=case["repetition"],
        member_ordinal=1,
        case_member_count=case["message_count"],
        policy=case["policy"],
        sender="A",
        receiver="B",
        clock="host_monotonic_ns",
        timing_scope=model_series.HOST_TRANSACTION_SCOPE,
        child_plan=request.plan().model_dump(),
        environment=environment,
        nodes={
            role: {
                "device_id": node.identity.device_id,
                "boot_id": node.identity.boot_id,
                "connection_id": str(uuid4())
                if wrong_connection and role == "B"
                else node.connection_id,
                "transport": node.control_transport(),
                "firmware_build_id": node.identity.firmware_build_id,
                "schema_sha256": node.identity.schema_sha256,
                "applied_radio": {
                    **request.radio.model_dump(),
                    "ldro_enabled": ldro_enabled(request.radio),
                },
                "applied_link": request.link.model_dump(),
            }
            for role, node in nodes.items()
        },
    )
    documents = _documents(scope.model_dump())
    submitted = _submission(*documents)
    saved = HostTimingStore(data_dir).record(scope, submitted, *documents)
    origins = {}
    for kind in ("prediction", "uncertainty"):
        pin, raw = _pinned_origin([getattr(submitted, kind)])
        filename = f"{kind}-{pin.manifest_sha256}.json"
        _private_file(directory / filename, raw)
        origins[kind] = {"filename": filename, "pin": pin.model_dump()}
    revision = _json(
        {
            "kind": "model01_host_startup_v1",
            "host_id": environment.host_id,
            "expected_runtime_configuration_sha256": environment.runtime_configuration_sha256,
            "capture_source_id": "fixture-host-acquisition",
            **origins,
            "nominations": [
                {"scope": scope.model_dump(), "declaration_id": saved.declaration.declaration_id}
            ],
        }
    )
    digest = _sha(revision)
    _private_file(directory / f"revision-{digest}.json", revision)
    return digest, saved.declaration.declaration_id


def test_signed_revision_provisioned_after_startup_and_connection_survives_revocation(
    authority_files, native_library
):
    data_dir, directory, key = authority_files
    with TestClient(create_app(data_dir)) as client:
        host = client.app.state.host
        provider = client.app.state.model_host_timing_provider
        assert type(provider) is LateModelHostTimingAuthority
        assert provider.prepare_run(str(uuid4()), _C3_READY) == 0

        async def run_cases():
            pair = Pair(host, native_library, lab=True)
            await pair.connect()
            bridge = asyncio.create_task(pair.bridge())
            try:
                spec = MatrixRequest(
                    catalog_id="MODEL-01",
                    groups=["C3"],
                    directions=["A_TO_B"],
                    repetitions=1,
                    messages_per_case=1,
                    subset_sizes=[64],
                )
                case = next(row for row in compile_matrix(spec)["cases"] if row["policy"] == "none")
                case_ids = [case["id"]]
                plan = compile_matrix(spec, case_ids=case_ids)

                async def start():
                    return await host.start_procedure_matrix(
                        spec, expected_plan_sha256=plan["sha256"], case_ids=case_ids
                    )

                async def complete(started):
                    async with asyncio.timeout(25):
                        await host.procedures.task
                    run = host.procedures.get(started["id"])
                    assert run["status"] == "completed", run.get("reason")
                    [saved_case] = run["cases"]
                    [child] = saved_case["run_ids"]
                    return run, (run["id"], saved_case["id"], child)

                wrong, _ = _provision(
                    directory, data_dir, plan, case, spec, host.physical, wrong_connection=True
                )
                _write_selector(directory, _signed_selector(key, 1, wrong))
                wrong_run, wrong_member = await complete(await start())
                assert wrong_run["model_host_timing_custody"] == "preselection_unavailable"
                assert provider.load_acquisition(*wrong_member) is None

                right, declaration_id = _provision(
                    directory, data_dir, plan, case, spec, host.physical
                )
                selected = _signed_selector(key, 2, right)
                _write_selector(directory, selected)
                load_revision = provider._read_revision

                def revoke_after_validation(*args):
                    validated = load_revision(*args)
                    _write_selector(directory, _signed_selector(key, 3, None))
                    return validated

                with patch.object(provider, "_read_revision", revoke_after_validation):
                    withdrawn, withdrawn_member = await complete(await start())
                assert withdrawn["model_host_timing_custody"] == "preselection_unavailable"
                assert provider.load_acquisition(*withdrawn_member) is None

                selected = _signed_selector(key, 4, right)
                _write_selector(directory, selected)
                started = await start()
                assert not host.procedures.task.done()
                _write_selector(directory, _signed_selector(key, 5, None))
                original, member = await complete(started)
                saved = provider.load_acquisition(*member)
                assert saved is not None and saved.declaration_id == declaration_id
                assert datetime.fromisoformat(saved.selected_at_utc) < datetime.fromisoformat(
                    original["created_at"]
                )

                assert provider.prepare_run(str(uuid4()), _C3_READY) == 0
                _write_selector(directory, selected)
                with pytest.raises(ValueError, match="late authority is invalid"):
                    provider.prepare_run(str(uuid4()), _C3_READY)
                _reject_rebound_revision(provider, key, member)
                return member, saved, selected
            finally:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)

        member, saved, selected = client.portal.call(run_cases)
        path = f"/api/procedures/runs/{member[0]}/model-timing-evidence"
        report = client.get(path, params={"case_id": member[1]})
        assert report.status_code == 200, report.text
        assert report.json()["members"][0]["declaration_sha256"] == saved.declaration_sha256

    for source in directory.glob("*.json"):
        source.unlink()
    with TestClient(create_app(data_dir)) as client:
        provider = client.app.state.model_host_timing_provider
        assert provider.load_acquisition(*member) == saved
        assert provider.prepare_run(str(uuid4()), _C3_READY) == 0
        _write_selector(directory, selected)
        with pytest.raises(ValueError, match="late authority is invalid"):
            provider.prepare_run(str(uuid4()), _C3_READY)


def _reject_rebound_revision(provider, key, member):
    # A different authentic revision with the same pins and nomination cannot
    # replace the selector independently bound to the original acquisition.
    store = provider._store
    with closing(store._open(create=True)) as db, db:
        original = db.execute(
            "SELECT selector, selector_sha256, revision_sha256 "
            "FROM model_host_timing_authority_runs WHERE run_id=?",
            (member[0],),
        ).fetchone()
        manifest, prediction, uncertainty = db.execute(
            "SELECT manifest, prediction, uncertainty "
            "FROM model_host_timing_authority_revisions WHERE revision_sha256=?",
            (original[2],),
        ).fetchone()
        modified = manifest + b"\n"
        revision = _sha(modified)
        selector = _signed_selector(key, 6, revision)
        db.execute(
            "INSERT INTO model_host_timing_authority_revisions VALUES (?, ?, ?, ?)",
            (revision, modified, prediction, uncertainty),
        )
        db.execute(
            "UPDATE model_host_timing_authority_runs SET selector=?, selector_sha256=?, "
            "revision_sha256=? WHERE run_id=?",
            (selector, _sha(selector), revision, member[0]),
        )
    with pytest.raises(ValueError, match="retained late authority could not be verified"):
        provider.load_acquisition(*member)
    with closing(store._open(create=True)) as db, db:
        db.execute(
            "UPDATE model_host_timing_authority_runs SET selector=?, selector_sha256=?, "
            "revision_sha256=? WHERE run_id=?",
            (*original, member[0]),
        )


def test_invalid_selector_signatures_and_missing_signed_revision_fail_closed(authority_files):
    data_dir, directory, key = authority_files
    with TestClient(create_app(data_dir)) as client:
        provider = client.app.state.model_host_timing_provider
        other = Ed25519PrivateKey.generate()
        _write_selector(directory, _signed_selector(other, 90, None))
        with pytest.raises(ValueError, match="late authority is invalid"):
            provider.prepare_run(str(uuid4()), _C3_READY)

        _write_selector(directory, _signed_selector(key, 1, "0" * 64))
        with pytest.raises(ValueError, match="late authority is invalid"):
            provider.prepare_run(str(uuid4()), _C3_READY)
        _private_file(directory / f"revision-{'0' * 64}.json", b"{}")
        with pytest.raises(ValueError, match="late authority is invalid"):
            provider.prepare_run(str(uuid4()), _C3_READY)

        _write_selector(directory, _signed_selector(key, 2, None))
        assert provider.prepare_run(str(uuid4()), _C3_READY) == 0
        assert provider.load_acquisition(str(uuid4()), "unknown-case", str(uuid4())) is None


def test_source_drift_after_server_startup_blocks_revision_loading(authority_files, monkeypatch):
    data_dir, directory, key = authority_files
    repository = data_dir.parent / "source"
    testbed = repository / "testbed"
    package = testbed / "src/lora_testbed"
    package.mkdir(parents=True)
    (repository / "docs").mkdir()
    (repository / "docs/test_procedures.md").write_text("Fixture procedures")
    (testbed / "uv.lock").write_text("Fixture lock")
    source = package / "radio_runs.py"
    source.write_text("TIMEOUT_SECONDS = 2\n")
    for module in (startup_config, late_config):
        monkeypatch.setattr(module, "REPOSITORY_ROOT", repository)
        monkeypatch.setattr(module, "TESTBED_ROOT", testbed)

    with TestClient(create_app(data_dir)) as client:
        provider = client.app.state.model_host_timing_provider
        source.write_text("TIMEOUT_SECONDS = 3\n")
        _write_selector(directory, _signed_selector(key, 1, "0" * 64))
        monkeypatch.setattr(
            provider, "_read_revision", lambda *_: pytest.fail("Drift admitted a revision")
        )
        with pytest.raises(ValueError, match="late authority is invalid"):
            provider.prepare_run(str(uuid4()), _C3_READY)
