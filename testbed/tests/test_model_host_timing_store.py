import copy
import json
import sqlite3
from uuid import uuid4

import pytest
from test_model_host_timing_evidence import ENVIRONMENT, _documents, _pinned_origin, _register, _sha

from lora_testbed import model_host_timing_provider, model_host_timing_store, model_series
from lora_testbed.experiments_v2 import MODEL_VERSION, ldro_enabled
from lora_testbed.integration_matrices import MatrixRequest, compile_matrix
from lora_testbed.model_host_timing_evidence import PHASES, HostTimingScope
from lora_testbed.model_host_timing_provider import LocalHostTimingProvider
from lora_testbed.model_host_timing_store import HostTimingStore, SupervisorDeclaration

NOW = "2026-12-09T13:00:00.123456Z"
START = "2026-12-09T08:00:00.123457-05:00"
REGISTERED = "2026-12-09T12:30:00Z"


@pytest.fixture
def inputs(monkeypatch):
    monkeypatch.setattr(model_host_timing_store, "utc_now", lambda: NOW)
    spec = MatrixRequest(catalog_id="MODEL-01", groups=["C3"], directions=["B_TO_A"], repetitions=1)
    plan = compile_matrix(spec)
    case = plan["cases"][0]
    request = model_series.message_request(spec, case, 0)
    scope = HostTimingScope(
        catalog_id="MODEL-01",
        group="C3",
        model_version=MODEL_VERSION,
        procedure_revision=plan["procedure_revision"],
        procedure_source_sha256=_sha(b"procedure fixture"),
        procedure_plan_sha256=plan["sha256"],
        case_id=case["id"],
        case_repetition=case["repetition"],
        member_ordinal=1,
        case_member_count=case["message_count"],
        policy=case["policy"],
        sender="B",
        receiver="A",
        clock="host_monotonic_ns",
        timing_scope=model_series.HOST_TRANSACTION_SCOPE,
        child_plan=request.plan().model_dump(),
        environment=ENVIRONMENT,
        nodes={
            role: {
                "device_id": f"fixture-{role}",
                "boot_id": f"fixture-{role}-boot",
                "connection_id": str(uuid4()),
                "transport": transport,
                "firmware_build_id": f"fixture-{role}-firmware",
                "schema_sha256": _sha(b"schema fixture"),
                "applied_radio": {
                    **request.radio.model_dump(),
                    "ldro_enabled": ldro_enabled(request.radio),
                },
                "applied_link": request.link.model_dump(),
            }
            for role, transport in {"A": "native_usb", "B": "uart"}.items()
        },
    )
    prediction, uncertainty = _documents(scope.model_dump())
    authorities = [
        _register(raw).model_copy(update={"registered_at_utc": REGISTERED})
        for raw in (prediction, uncertainty)
    ]
    submitted = SupervisorDeclaration(
        prediction=authorities[0],
        uncertainty=authorities[1],
        phase_tolerances_ns=dict.fromkeys(PHASES, 100),
        whole_tolerance_ns=400,
        tolerance_reference="Isolated custody fixture",
    )
    return scope, submitted, prediction, uncertainty


def test_custody_survives_reopen_and_uses_exact_bytes(tmp_path, inputs):
    store = HostTimingStore(tmp_path)
    saved = store.record(*inputs)
    assert saved.authority == "independent_authority_unavailable"
    assert saved.declaration.recorded_at_utc == NOW
    assert (saved.prediction_raw, saved.uncertainty_raw) == inputs[2:]
    assert store.path.stat().st_mode & 0o777 == 0o600
    assert store.path.parent.stat().st_mode & 0o777 == 0o700
    assert (
        HostTimingStore(tmp_path).load_predeclared(
            saved.declaration.declaration_id,
            scope=inputs[0],
            acquisition_started_at_utc=START,
        )
        == saved
    )
    with sqlite3.connect(store.path) as db:
        (raw,) = db.execute("SELECT declaration FROM predeclarations").fetchone()
    assert _sha(raw) == saved.declaration_sha256
    assert json.loads(raw) == saved.declaration.model_dump()


def test_absent_id_does_not_create_storage(tmp_path, inputs):
    store = HostTimingStore(tmp_path)
    assert (
        store.load_predeclared(str(uuid4()), scope=inputs[0], acquisition_started_at_utc=START)
        is None
    )
    assert not store.path.parent.exists()
    store.record(*inputs)
    assert (
        store.load_predeclared(str(uuid4()), scope=inputs[0], acquisition_started_at_utc=START)
        is None
    )


def _provider(store, configured_prediction, configured_uncertainty):
    return LocalHostTimingProvider(
        store,
        prediction=configured_prediction,
        uncertainty=configured_uncertainty,
        capture_source_id="fixture-host-acquisition",
        environment=ENVIRONMENT,
    )


@pytest.mark.parametrize("changed_origin", ["prediction", "uncertainty"])
def test_each_origin_requires_its_own_exact_registration(tmp_path, inputs, changed_origin):
    scope, submission, *_ = inputs
    store = HostTimingStore(tmp_path)
    saved = store.record(*inputs)
    registrations = {
        "prediction": submission.prediction,
        "uncertainty": submission.uncertainty,
    }
    registrations[changed_origin] = registrations[changed_origin].model_copy(
        update={"registered_at_utc": "2026-12-09T12:31:00Z"}
    )
    provider = _provider(store, *(_pinned_origin([value]) for value in registrations.values()))
    procedure_run_id = str(uuid4())
    with pytest.raises(ValueError, match="registration is not independently authorized"):
        provider.select(procedure_run_id, scope, saved.declaration.declaration_id)
    assert (
        store._read_acquisition(
            "selection", procedure_run_id, scope.case_id, ordinal=scope.member_ordinal
        )
        is None
    )


def test_origin_pin_authenticates_exact_manifest_bytes_and_issuer(tmp_path, inputs):
    store = HostTimingStore(tmp_path)
    _, submission, *_ = inputs
    pin, raw = _pinned_origin([submission.prediction])
    uncertainty = _pinned_origin([submission.uncertainty])
    with pytest.raises(ValueError, match="authorized digest"):
        _provider(store, (pin, raw + b"\n"), uncertainty)
    with pytest.raises(ValueError, match="foreign or duplicate registrations"):
        _provider(store, (pin.model_copy(update={"source_id": "foreign"}), raw), uncertainty)
    with pytest.raises(ValueError, match="require separate origins"):
        _provider(store, (pin, raw), (pin, raw))
    assert not store.path.exists()


def test_selection_confirms_only_committed_visibility_and_preserves_first_choice(
    tmp_path, inputs, monkeypatch
):
    store = HostTimingStore(tmp_path)
    scope, submission, *_ = inputs
    selected = store.record(*inputs)
    alternative = store.record(*inputs)
    procedure_run_id = str(uuid4())
    provider = _provider(
        store, _pinned_origin([submission.prediction]), _pinned_origin([submission.uncertainty])
    )
    observations = []

    def now():
        observations.append(
            HostTimingStore(tmp_path)._read_acquisition(
                "selection", procedure_run_id, scope.case_id, ordinal=scope.member_ordinal
            )
        )
        return START

    monkeypatch.setattr(model_host_timing_provider, "utc_now", now)
    assert provider.select(procedure_run_id, scope, selected.declaration.declaration_id) == START
    assert observations[0] is None and observations[1] is not None
    assert provider.select(procedure_run_id, scope, selected.declaration.declaration_id) == START
    with pytest.raises(ValueError, match="different declaration was already selected"):
        provider.select(procedure_run_id, scope, alternative.declaration.declaration_id)
    with sqlite3.connect(store.path) as db:
        assert db.execute("SELECT COUNT(*) FROM acquisition_custody").fetchone() == (2,)
        for statement in (
            "UPDATE acquisition_custody SET document_sha256='replacement'",
            "DELETE FROM acquisition_custody",
            "INSERT OR REPLACE INTO acquisition_custody SELECT * FROM acquisition_custody",
        ):
            with pytest.raises(sqlite3.IntegrityError, match="custody is immutable"):
                db.execute(statement)


@pytest.mark.parametrize("stamp", [NOW, "2026-12-09T12:59:00Z", "2026-12-09T13:00:01"])
def test_rejects_coincident_late_or_timezone_free_record(tmp_path, inputs, stamp):
    store = HostTimingStore(tmp_path)
    saved = store.record(*inputs)
    with pytest.raises(ValueError):
        store.load_predeclared(
            saved.declaration.declaration_id, scope=inputs[0], acquisition_started_at_utc=stamp
        )


@pytest.mark.parametrize(
    "field,value",
    [
        ("member_ordinal", 2),
        ("environment.runtime_configuration_sha256", "1" * 64),
        ("nodes.A.boot_id", "other-boot"),
        ("nodes.B.connection_id", "00000000-0000-0000-0000-000000000005"),
        ("nodes.A.applied_radio.tx_power_dbm", 7),
        ("procedure_plan_sha256", "4" * 64),
    ],
)
def test_rejects_other_scope_on_write_and_reopen(tmp_path, inputs, field, value):
    scope, *payload = inputs
    saved = HostTimingStore(tmp_path).record(*inputs)
    data = scope.model_dump()
    keys = field.split(".")
    parent = data
    for node in keys[:-1]:
        parent = parent[node]
    assert keys[-1] in parent
    parent[keys[-1]] = value
    foreign = HostTimingScope.model_validate(data)
    store = HostTimingStore(tmp_path)
    with pytest.raises(ValueError, match="scope or digest"):
        store.record(foreign, *payload)
    with pytest.raises(ValueError, match="scope or digest"):
        store.load_predeclared(
            saved.declaration.declaration_id, scope=foreign, acquisition_started_at_utc=START
        )


@pytest.mark.parametrize(
    "scenario,match",
    [
        ("raw_digest", "scope or digest"),
        ("trace_digest", "SHA-256"),
        ("future_registry", "timestamps"),
        ("wrong_clock_window", "timestamps"),
        ("same_source", "distinct origins"),
        ("foreign_markers", "same host phase"),
        ("missing_phase", "four host phase tolerances"),
    ],
)
def test_rejects_unbound_origins_instead_of_retaining_receipt(tmp_path, inputs, scenario, match):
    scope, submission, prediction, uncertainty = inputs
    submission = copy.deepcopy(submission)
    if scenario == "raw_digest":
        prediction += b"\n"
    elif scenario == "future_registry":
        submission.prediction.registered_at_utc = START
    elif scenario == "wrong_clock_window":
        submission.uncertainty.finished_at_utc = "2026-12-09T12:10:00.000001Z"
    elif scenario == "missing_phase":
        submission.phase_tolerances_ns.pop(PHASES[0])
    else:
        document = json.loads(uncertainty)
        if scenario == "trace_digest":
            document["trace_b64"] = json.loads(prediction)["trace_b64"]
        elif scenario == "same_source":
            document["source_id"] = submission.prediction.source_id
            submission.uncertainty.source_id = document["source_id"]
        else:
            document["phases"][PHASES[0]]["end_boundary"] = "foreign marker"
        uncertainty = json.dumps(document).encode()
        submission.uncertainty.document_sha256 = _sha(uncertainty)
    store = HostTimingStore(tmp_path)
    with pytest.raises(ValueError, match=match):
        store.record(scope, submission, prediction, uncertainty)
    assert not store.path.exists()


def test_dict_submission_cannot_enter_local_store(tmp_path, inputs):
    scope, submitted, *raw = inputs
    with pytest.raises(TypeError, match="typed local supervisor"):
        HostTimingStore(tmp_path).record(scope, submitted.model_dump(), *raw)


def test_immutable_rows_and_reopen_detect_tampering(tmp_path, inputs):
    store = HostTimingStore(tmp_path)
    saved = store.record(*inputs)
    with sqlite3.connect(store.path) as db:
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            db.execute("UPDATE predeclarations SET prediction=X'01'")
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            db.execute("DELETE FROM predeclarations")
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            db.execute(
                "INSERT OR REPLACE INTO predeclarations "
                "SELECT id, declaration, declaration_sha256, X'01', uncertainty "
                "FROM predeclarations"
            )
        # Model external corruption independently of the normal append-only write path.
        db.execute("DROP TRIGGER predeclarations_no_update")
        db.execute("UPDATE predeclarations SET prediction=?", (saved.prediction_raw + b"\n",))
    with pytest.raises(ValueError, match="scope or digest"):
        store.load_predeclared(
            saved.declaration.declaration_id,
            scope=inputs[0],
            acquisition_started_at_utc=START,
        )


def test_rejects_symlink_instead_of_opening_other_store(tmp_path, inputs):
    store = HostTimingStore(tmp_path)
    destination = tmp_path / "target"
    destination.mkdir()
    store.path.parent.symlink_to(destination)
    with pytest.raises(ValueError, match="evidence path"):
        store.record(*inputs)
    assert not list(destination.iterdir())


def test_rejects_insecure_database_permissions(tmp_path, inputs):
    store = HostTimingStore(tmp_path)
    saved = store.record(*inputs)
    store.path.chmod(0o644)
    with pytest.raises(ValueError, match="private directory and regular file"):
        store.load_predeclared(
            saved.declaration.declaration_id,
            scope=inputs[0],
            acquisition_started_at_utc=START,
        )
