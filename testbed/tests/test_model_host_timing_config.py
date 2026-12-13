"""Verify the explicit private server trust configuration without opening a bench."""

import json
import os
from uuid import uuid4

import pytest
from test_model_host_timing_evidence import _documents, _pinned_origin, _register, _sha
from test_model_host_timing_store import REGISTERED
from test_model_host_timing_store import inputs as inputs

from lora_testbed import model_host_timing_config as configuration
from lora_testbed.integration_matrices import MatrixRequest, compile_matrix
from lora_testbed.model_host_timing_store import HostTimingStore
from lora_testbed.model_timing_evidence import MAX_UPLOAD_BYTES

_SETTINGS = {"exclusive_backend": True, "managed_hil": False}


def _write_private(path, raw):
    path.write_bytes(raw)
    path.chmod(0o600)
    return _sha(raw)


def _startup_manifest(tmp_path, inputs):
    data_dir = tmp_path / "data"
    data_dir.mkdir(mode=0o700)
    private = tmp_path / "private_configuration"
    private.mkdir(mode=0o700)
    path = private / "startup.json"
    store = HostTimingStore(data_dir)
    scope, submission, *_ = inputs
    environment = configuration.measure_model_host_environment(
        data_dir, scope.environment.host_id, **_SETTINGS
    )
    scope = scope.model_copy(update={"environment": environment})
    documents = _documents(scope.model_dump())
    origins = {}
    registrations = {}
    for name, raw in zip(("prediction", "uncertainty"), documents, strict=True):
        receipt = _register(raw).model_copy(update={"registered_at_utc": REGISTERED})
        filename = f"{name}.json"
        pin, manifest = _pinned_origin([receipt])
        _write_private(private / filename, manifest)
        registrations[name] = receipt
        origins[name] = {"filename": filename, "pin": pin.model_dump()}
    declaration = store.record(scope, submission.model_copy(update=registrations), *documents)
    manifest = {
        "kind": "model01_host_startup_v1",
        "host_id": environment.host_id,
        "expected_runtime_configuration_sha256": environment.runtime_configuration_sha256,
        "capture_source_id": "fixture-host-acquisition",
        **origins,
        "nominations": [
            {"scope": scope.model_dump(), "declaration_id": declaration.declaration.declaration_id}
        ],
    }
    digest = _write_private(path, json.dumps(manifest).encode())
    return store, scope, path, manifest, digest


@pytest.fixture
def startup(tmp_path, inputs):
    return _startup_manifest(tmp_path, inputs)


def _load(startup, *, digest=None, settings=None):
    store, _, path, _, pinned = startup
    return configuration.load_model_host_timing_provider(
        store.path.parent.parent,
        manifest_path=path,
        manifest_sha256=pinned if digest is None else digest,
        **(_SETTINGS if settings is None else settings),
    )


def test_startup_verifies_then_selects_only_the_exact_nominated_member(startup):
    store, scope, _, manifest, _ = startup
    original = store.path.read_bytes()
    provider = _load(startup)
    assert store.path.read_bytes() == original

    procedure_id = str(uuid4())
    spec = MatrixRequest(catalog_id="MODEL-01", groups=["C3"], directions=["B_TO_A"], repetitions=1)
    plan = compile_matrix(spec)
    plan.update(
        id=procedure_id,
        created_at=None,
        request=spec.model_dump(),
        source_sha256={"docs/test_procedures.md": scope.procedure_source_sha256},
        connection_transports={role: node.transport for role, node in scope.nodes.items()},
        physical_bindings={role: node.model_dump() for role, node in scope.nodes.items()},
    )
    assert plan["sha256"] == scope.procedure_plan_sha256
    for case in plan["cases"]:
        case["ready"] = True
    assert provider.prepare_run(procedure_id, dict(plan, sha256="0" * 64)) == 0
    assert store._read_acquisition("selection", procedure_id, scope.case_id, ordinal=1) is None
    assert provider.prepare_run(procedure_id, plan) == 1
    selection = store._read_acquisition("selection", procedure_id, scope.case_id, ordinal=1)
    assert json.loads(selection)["declaration_id"] == manifest["nominations"][0]["declaration_id"]
    assert store._read_acquisition("selection", procedure_id, scope.case_id, ordinal=2) is None


def test_independent_startup_digest_rejects_modified_manifest(startup):
    _, _, path, _, _ = startup
    _write_private(path, path.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="private startup configuration"):
        _load(startup)


@pytest.mark.parametrize("origin", ["prediction", "uncertainty"])
def test_each_origin_manifest_has_its_own_exact_pin(startup, origin):
    _, _, path, manifest, _ = startup
    origin_path = path.parent / manifest[origin]["filename"]
    _write_private(origin_path, origin_path.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="origin or nomination authorization"):
        _load(startup)


def test_valid_origin_pin_does_not_authorize_an_unregistered_declaration(startup):
    _, _, path, manifest, _ = startup
    origin = manifest["prediction"]
    origin_path = path.parent / origin["filename"]
    registry = json.loads(origin_path.read_bytes())
    registry["registrations"][0]["reference_id"] = "a-distinct-reference"
    origin["pin"]["manifest_sha256"] = _write_private(origin_path, json.dumps(registry).encode())
    digest = _write_private(path, json.dumps(manifest).encode())
    with pytest.raises(ValueError, match="origin or nomination authorization"):
        _load(startup, digest=digest)


@pytest.mark.parametrize(
    "wrong_nomination", ["missing_declaration", "different_scope", "duplicate"]
)
def test_nominations_require_committed_exact_scope(startup, wrong_nomination):
    _, _, path, manifest, _ = startup
    [nominee] = manifest["nominations"]
    if wrong_nomination == "missing_declaration":
        nominee["declaration_id"] = str(uuid4())
    elif wrong_nomination == "different_scope":
        nominee["scope"]["member_ordinal"] = 2
    else:
        manifest["nominations"].append(nominee)
    digest = _write_private(path, json.dumps(manifest).encode())
    with pytest.raises(ValueError, match="origin or nomination authorization"):
        _load(startup, digest=digest)


@pytest.mark.parametrize("setting", ["exclusive_backend", "managed_hil"])
def test_effective_startup_settings_are_measured(startup, setting):
    with pytest.raises(ValueError, match="runtime differs"):
        _load(startup, settings={**_SETTINGS, setting: not _SETTINGS[setting]})


def test_source_bytes_change_the_measured_runtime(tmp_path, inputs, monkeypatch):
    repo = tmp_path / "checkout"
    testbed = repo / "testbed"
    package = testbed / "src/lora_testbed"
    package.mkdir(parents=True)
    (repo / "docs").mkdir()
    (repo / "docs/test_procedures.md").write_text("Fixture procedures")
    (testbed / "uv.lock").write_text("Fixture lock")
    source = package / "radio_runs.py"
    source.write_text("TIMEOUT_SECONDS = 2\n")
    monkeypatch.setattr(configuration, "TESTBED_ROOT", testbed)
    monkeypatch.setattr(configuration, "REPOSITORY_ROOT", repo)

    startup = _startup_manifest(tmp_path, inputs)
    _load(startup)
    source.write_text("TIMEOUT_SECONDS = 3\n")
    with pytest.raises(ValueError, match="runtime differs"):
        _load(startup)


@pytest.mark.parametrize("dependency", ["pyserial", "uvicorn"])
def test_installed_runtime_versions_change_the_measured_runtime(startup, monkeypatch, dependency):
    actual = configuration.version
    monkeypatch.setattr(
        configuration, "version", lambda name: "0.0.0" if name == dependency else actual(name)
    )
    with pytest.raises(ValueError, match="runtime differs"):
        _load(startup)


def test_active_event_loop_changes_the_measured_runtime(startup, monkeypatch):
    class DifferentLoop:
        pass

    monkeypatch.setattr(configuration.asyncio, "get_running_loop", DifferentLoop)
    with pytest.raises(ValueError, match="runtime differs"):
        _load(startup)


def test_arbitrary_runtime_digest_cannot_authorize_an_otherwise_valid_manifest(startup):
    _, _, path, manifest, _ = startup
    manifest["expected_runtime_configuration_sha256"] = "f" * 64
    digest = _write_private(path, json.dumps(manifest).encode())
    with pytest.raises(ValueError, match="runtime differs"):
        _load(startup, digest=digest)


@pytest.mark.parametrize("invalid", ["mode", "symlink", "fifo", "oversize", "traversal"])
def test_private_origin_inputs_are_bounded_and_confined(startup, invalid):
    _, _, path, manifest, _ = startup
    origin = path.parent / "uncertainty.json"
    if invalid == "mode":
        origin.chmod(0o644)
    elif invalid == "symlink":
        moved = origin.with_suffix(".old")
        origin.rename(moved)
        origin.symlink_to(moved)
    elif invalid == "fifo":
        origin.unlink()
        os.mkfifo(origin, mode=0o600)
    elif invalid == "oversize":
        _write_private(origin, b" " * (MAX_UPLOAD_BYTES + 1))
    else:
        manifest["uncertainty"]["filename"] = "../uncertainty.json"
    digest = _write_private(path, json.dumps(manifest).encode())
    with pytest.raises(ValueError, match="private startup configuration"):
        _load(startup, digest=digest)


def test_startup_errors_exclude_private_values_and_paths(startup):
    _, _, path, manifest, _ = startup
    manifest["unexpected"] = "private-value-kept-out-of-server-logs"
    digest = _write_private(path, json.dumps(manifest).encode())
    with pytest.raises(ValueError, match="private startup configuration") as error:
        _load(startup, digest=digest)
    assert error.value.__suppress_context__
    assert manifest["unexpected"] not in str(error.value)
    assert str(path) not in str(error.value)
