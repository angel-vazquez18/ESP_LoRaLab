"""Exercise a conditional host timing comparison with isolated native evidence."""

import asyncio
import base64
import hashlib
import json
from copy import deepcopy
from datetime import datetime
from uuid import uuid4

import pytest
from test_multi_fragment_radio import Pair
from test_node_control_native import native_library as native_library

from lora_testbed import __version__, model_series
from lora_testbed.experiments_v2 import MODEL_VERSION, ldro_enabled
from lora_testbed.host import Host
from lora_testbed.integration_matrices import MatrixRequest, compile_matrix
from lora_testbed.model_host_timing_assessment import assess_saved_host_transaction
from lora_testbed.model_host_timing_evidence import (
    PHASES,
    HostCaptureContext,
    HostEnvironment,
    HostTimingScope,
    PersistedDeclaration,
    RegisteredIndependentEvidence,
    _compare,
    assess_host_transaction,
)
from lora_testbed.model_host_timing_provider import (
    HostTimingNomination,
    LocalHostTimingProvider,
    OriginRegistrationManifest,
    OriginRegistrationPin,
)
from lora_testbed.model_host_timing_store import HostTimingStore, SupervisorDeclaration
from lora_testbed.paths import REPOSITORY_ROOT
from lora_testbed.storage import utc_now

MARKERS = [
    "host_transaction.start_ns",
    "sender run.start request",
    "first terminal run.summary request",
    "first verified owned artifact.delete request",
    "host_transaction.end_ns",
]
ENVIRONMENT = HostEnvironment(
    host_id="isolated-test-host",
    host_version=__version__,
    runtime_configuration_sha256=hashlib.sha256(b"test fixture runtime").hexdigest(),
)


def _raw(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def _sha(value):
    return hashlib.sha256(value).hexdigest()


def _documents(scope, *, discrepancy=False):
    """Produce fixed independent fixture inputs without access to target observations."""
    result = []
    for kind, source, trace in (
        ("prediction", "fixture-budget-worksheet", b"Independent phase budget fixture"),
        (
            "uncertainty",
            "fixture-clock-calibration",
            b"Independent phase capture uncertainty fixture",
        ),
    ):
        rows = {}
        for name, start, end in zip(PHASES, MARKERS[:-1], MARKERS[1:], strict=True):
            rows[name] = {
                "start_boundary": start,
                "end_boundary": end,
                **(
                    {
                        "nominal_ns": 10 if discrepancy else 100_000_000,
                        "worst_case_ns": 20 if discrepancy else 10_000_000_000,
                    }
                    if kind == "prediction"
                    else {"bound_ns": 5}
                ),
            }
        result.append(
            {
                "kind": f"model01_host_phase_{kind}_v1",
                "source_id": source,
                "reference_id": source + "-source-01",
                "method": "Independent values fixed before the software fixture acquisition",
                "started_at_utc": "2026-12-09T12:00:00Z",
                "finished_at_utc": "2026-12-09T12:10:00Z",
                "trace_b64": base64.b64encode(trace).decode(),
                "trace_sha256": _sha(trace),
                "scope": scope,
                "phases": rows,
            }
        )
    return tuple(map(_raw, result))


def _register(raw):
    # The fixture plays the role of the independent trust registry before the run starts.
    record = json.loads(raw)
    fields = ("source_id", "reference_id", "trace_sha256", "started_at_utc", "finished_at_utc")
    return RegisteredIndependentEvidence(
        **{field: record[field] for field in fields},
        document_sha256=_sha(raw),
        registered_at_utc=utc_now(),
    )


def _submission(prediction, uncertainty):
    return SupervisorDeclaration(
        prediction=_register(prediction),
        uncertainty=_register(uncertainty),
        phase_tolerances_ns=dict.fromkeys(PHASES, 6_000_000_000),
        whole_tolerance_ns=24_000_000_000,
        tolerance_reference="Fixed bounds for this isolated software proof",
    )


def _pinned_origin(receipts):
    manifest = OriginRegistrationManifest(registrations=receipts)
    raw = _raw(manifest.model_dump())
    return OriginRegistrationPin(source_id=receipts[0].source_id, manifest_sha256=_sha(raw)), raw


def _capture(run, child):
    return HostCaptureContext(
        procedure_run_id=run["id"],
        child_run_id=child["id"],
        source_id="fixture-host-acquisition",
        environment=ENVIRONMENT,
        transports=run["connection_transports"],
        started_at_utc=child["created_at"],
        finished_at_utc=child["finished_at"],
        wire_sha256=child["wire_sha256"],
    )


@pytest.fixture(scope="module")
def completed_cases(tmp_path_factory, native_library):
    async def scenario():
        directory = tmp_path_factory.mktemp("model-host-timing-independent")
        host = Host(directory)
        evidence_dir = directory / "predeclared"
        evidence_dir.mkdir()
        store = HostTimingStore(directory)
        pair = Pair(host, native_library, lab=True)
        bridge = None
        try:
            await pair.connect()
            bridge = asyncio.create_task(pair.bridge())
            spec = MatrixRequest(
                catalog_id="MODEL-01",
                groups=["C3"],
                directions=["A_TO_B", "B_TO_A"],
                repetitions=1,
                messages_per_case=1,
                subset_sizes=[64],
            )
            selected = [
                case
                for case in compile_matrix(spec)["cases"]
                if (case["policy"], case["direction"])
                in {("none", "A_TO_B"), ("ack", "A_TO_B"), ("controlled_retry", "B_TO_A")}
            ]
            case_ids = [case["id"] for case in selected]
            plan = compile_matrix(spec, case_ids=case_ids)
            explicitly_predicted = {}
            trusted_selections = {}
            for case in selected:
                request = model_series.message_request(spec, case, 0)
                direction = case["direction"].split("_TO_")
                scope = {
                    "catalog_id": "MODEL-01",
                    "group": "C3",
                    "model_version": MODEL_VERSION,
                    "procedure_revision": plan["procedure_revision"],
                    "procedure_source_sha256": _sha(
                        (REPOSITORY_ROOT / "docs/test_procedures.md").read_bytes()
                    ),
                    "procedure_plan_sha256": plan["sha256"],
                    "case_id": case["id"],
                    "case_repetition": case["repetition"],
                    "member_ordinal": 1,
                    "case_member_count": case["message_count"],
                    "policy": case["policy"],
                    "sender": direction[0],
                    "receiver": direction[1],
                    "clock": "host_monotonic_ns",
                    "timing_scope": model_series.HOST_TRANSACTION_SCOPE,
                    "child_plan": request.plan().model_dump(),
                    "environment": ENVIRONMENT.model_dump(),
                    "nodes": {},
                }
                for role in ("A", "B"):
                    node = host.adapter.nodes[role]
                    scope["nodes"][role] = {
                        "device_id": node.identity.device_id,
                        "boot_id": node.identity.boot_id,
                        "connection_id": node.connection_id,
                        "transport": node.control_transport(),
                        "firmware_build_id": node.identity.firmware_build_id,
                        "schema_sha256": node.identity.schema_sha256,
                        "applied_radio": {
                            **request.radio.model_dump(),
                            "ldro_enabled": ldro_enabled(request.radio),
                        },
                        "applied_link": request.link.model_dump(),
                    }
                controls = []
                for discrepancy in (False, True):
                    prediction, uncertainty = _documents(scope, discrepancy=discrepancy)
                    submission = _submission(prediction, uncertainty)
                    custody = store.record(
                        HostTimingScope.model_validate(scope), submission, prediction, uncertainty
                    )
                    declaration = custody.declaration
                    if discrepancy == (case["policy"] == "controlled_retry"):
                        trusted_selections[case["id"]] = {
                            "scope": HostTimingScope.model_validate(scope),
                            "declaration_id": declaration.declaration_id,
                            "prediction": submission.prediction,
                            "uncertainty": submission.uncertainty,
                        }
                    ref = evidence_dir / declaration.declaration_id
                    ref.mkdir()
                    (ref / "prediction.json").write_bytes(prediction)
                    (ref / "uncertainty.json").write_bytes(uncertainty)
                    (ref / "declaration.json").write_text(declaration.model_dump_json())
                    controls.append(ref)
                explicitly_predicted[case["id"]] = controls
            configuration = {
                "prediction": _pinned_origin(
                    [s["prediction"] for s in trusted_selections.values()]
                ),
                "uncertainty": _pinned_origin(
                    [s["uncertainty"] for s in trusted_selections.values()]
                ),
                "capture_source_id": "fixture-host-acquisition",
                "environment": ENVIRONMENT,
                "nominations": tuple(
                    HostTimingNomination(
                        scope=trusted_selections[case["id"]]["scope"],
                        declaration_id=trusted_selections[case["id"]]["declaration_id"],
                    )
                    for case in selected
                    if case["policy"] != "ack"
                ),
            }
            provider = LocalHostTimingProvider(store, **configuration)
            host.procedures.matrices.mount_model_host_timing(provider)
            started = await host.start_procedure_matrix(
                spec, expected_plan_sha256=plan["sha256"], case_ids=case_ids
            )
            async with asyncio.timeout(25):
                await host.procedures.task
            run = host.procedures.get(started["id"])
            assert run["status"] == "completed", run.get("reason")
            outcomes = []
            for case in run["cases"]:
                [child_id] = case["run_ids"]
                member = (run["id"], case["id"], child_id)
                if case["policy"] == "ack":
                    selection = trusted_selections[case["id"]]
                    provider.select(run["id"], selection["scope"], selection["declaration_id"])
                    with pytest.raises(ValueError, match="must precede procedure acquisition"):
                        provider.record_capture(
                            *member, procedures=host.procedures, radio=host.radio
                        )
                    assert provider.load_acquisition(*member) is None
                    continue
                acquired = provider.load_acquisition(*member)
                assert acquired is not None
                assert datetime.fromisoformat(acquired.selected_at_utc) < datetime.fromisoformat(
                    run["created_at"]
                )
                provider.record_capture(*member, procedures=host.procedures, radio=host.radio)
                reopened = LocalHostTimingProvider(store, **configuration)
                with pytest.raises(ValueError, match="different acquisition runtime"):
                    reopened.record_capture(*member, procedures=host.procedures, radio=host.radio)
                foreign = next(other for other in run["cases"] if other["id"] != case["id"])
                with pytest.raises(ValueError, match="uniquely owned"):
                    provider.record_capture(
                        run["id"],
                        foreign["id"],
                        child_id,
                        procedures=host.procedures,
                        radio=host.radio,
                    )
                child = host.radio.get(child_id)
                capture = _capture(run, child)
                host_trace = host.radio.content(child_id, "wire").read_bytes()
                outcomes.append(
                    {
                        "run": run,
                        "case": case,
                        "child": child,
                        "host_trace": host_trace,
                        "capture_context": capture,
                        "directory": directory,
                        "trusted_acquisition": acquired,
                        "provider_configuration": configuration,
                        "variants": [
                            {
                                "prediction_raw": (ref / "prediction.json").read_bytes(),
                                "uncertainty_raw": (ref / "uncertainty.json").read_bytes(),
                                "declaration": PersistedDeclaration.model_validate_json(
                                    (ref / "declaration.json").read_bytes()
                                ),
                            }
                            for ref in explicitly_predicted[case["id"]]
                        ],
                    }
                )
            return outcomes
        finally:
            if bridge is not None:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    return asyncio.run(scenario())


def _assess(row, *, variant=0, **overrides):
    fields = {key: row[key] for key in ("run", "case", "child", "host_trace", "capture_context")}
    return assess_host_transaction(**{**fields, **row["variants"][variant], **overrides})


def test_predeclared_native_controls_preserve_matched_phases_and_retry(completed_cases):
    results = [_assess(row) for row in completed_cases]
    assert [result["status"] for result in results] == ["within_declared_bounds"] * 2, [
        result["reason"] for result in results
    ]
    assert {
        (r["case_scope"]["sender"], r["data_attempts"], r["data_retries"]) for r in results
    } == {
        ("A", 1, 0),
        ("B", 2, 1),
    }
    for result, row in zip(results, completed_cases, strict=True):
        whole = result["whole"]
        assert whole["observed_ns"] == row["child"]["host_transaction"]["elapsed_ns"]
        assert whole["predicted_ns"] == 400_000_000
        assert whole["worst_case_ns"] == 40_000_000_000
        assert whole["timing_uncertainty_ns"] == 20
        assert whole["residual_ns"] == whole["observed_ns"] - whole["predicted_ns"]
        assert all(
            value["nominal_assessment"] == "within_tolerance"
            and value["budget_containment"] == "within_budget"
            for value in result["phases"].values()
        )
        assert tuple(result["phases"]) == PHASES
        assert not result["hardware_qualified"]
        result = _assess(row, variant=1)
        assert result["status"] == "discrepancy"
        assert result["whole"]["budget_containment"] == "exceeds_budget"


@pytest.mark.parametrize(
    "scenario,reason",
    [
        ("missing_declaration", "No trusted preacquisition"),
        ("untrusted_declaration", "No trusted preacquisition"),
        ("missing_runtime", "No trusted actual host"),
        ("late_declaration", "persisted before"),
        ("late_independent_trace", "exact prior four-phase"),
        ("duplicate_source", "distinct evidence origins"),
        ("spoofed_registered_origin", "does not match its trusted origin registration"),
        ("reused_wire_digest", "distinct evidence origins"),
        ("corrupt_trace", "size or SHA-256"),
        ("altered_raw", "persisted declaration"),
        ("missing_tolerance", "tolerance for each"),
        ("changed_marker", "phase markers differ"),
        ("changed_transport", "Host capture provenance differs"),
        ("changed_environment", "exact prior four-phase"),
        ("different_node", "exact prior four-phase"),
        ("different_case", "exact prior four-phase"),
        ("other_config", "exact prior four-phase"),
        ("corrupt_wire", "All four host phases"),
        ("missing_verified_exchange", "All four host phases"),
        ("duplicate_member_owner", "uniquely owned"),
    ],
)
def test_missing_foreign_or_retroactive_evidence_is_inconclusive(completed_cases, scenario, reason):
    original = completed_cases[0]
    row = deepcopy(original)
    fixture = row["variants"][0]
    declaration = fixture["declaration"]
    overrides = {}
    if scenario == "missing_declaration":
        overrides["declaration"] = None
    elif scenario == "untrusted_declaration":
        overrides["declaration"] = declaration.model_dump()
    elif scenario == "missing_runtime":
        overrides["capture_context"] = None
    elif scenario == "late_declaration":
        overrides["declaration"] = declaration.model_copy(
            update={"recorded_at_utc": row["run"]["created_at"]}
        )
    elif scenario == "altered_raw":
        overrides["prediction_raw"] = fixture["prediction_raw"] + b" "
    elif scenario == "missing_tolerance":
        overrides["declaration"] = declaration.model_copy(
            update={"phase_tolerances_ns": {"setup": 5}}
        )
    elif scenario in ("changed_transport", "changed_environment"):
        capture = row["capture_context"]
        override = (
            {"transports": {**capture.transports, "A": "uart"}}
            if scenario == "changed_transport"
            else {"environment": ENVIRONMENT.model_copy(update={"host_id": "other-host"})}
        )
        overrides["capture_context"] = capture.model_copy(update=override)
    elif scenario == "corrupt_wire":
        overrides["host_trace"] = row["host_trace"] + b"\n"
    elif scenario == "missing_verified_exchange":
        host = model_series.host_transaction_observation(row["child"], row["host_trace"])
        summary = host["boundaries"]["first_terminal_summary"]
        lines = row["host_trace"].splitlines(keepends=True)
        missing = b"".join(
            line
            for line in lines
            if not (
                (entry := json.loads(line))["direction"] == "node_to_host"
                and entry["role"] == summary["role"]
                and entry["record"]["command_id"] == summary["command_id"]
            )
        )
        modified = row["child"]
        checksum = _sha(missing)
        modified["wire_sha256"] = checksum
        modified["wire_bytes"] = len(missing)
        modified["saved_files"]["wire"].update(sha256=checksum, length_bytes=len(missing))
        row["capture_context"] = row["capture_context"].model_copy(update={"wire_sha256": checksum})
        row["host_trace"] = missing
        partial = model_series.host_transaction_observation(modified, missing)
        assert partial["wire_observation"]["status"] == "verified"
        assert partial["phases"]["setup"]["duration_ns"] is not None
        assert partial["phases"]["run_wait"]["duration_ns"] is None
    elif scenario == "duplicate_member_owner":
        row["run"]["cases"][1]["run_ids"].append(row["child"]["id"])
    else:
        prediction = json.loads(fixture["prediction_raw"])
        if scenario == "late_independent_trace":
            prediction["finished_at_utc"] = row["run"]["created_at"]
        elif scenario == "duplicate_source":
            prediction["source_id"] = row["capture_context"].source_id
        elif scenario == "spoofed_registered_origin":
            prediction["source_id"] = "self-asserted-source"
        elif scenario == "reused_wire_digest":
            prediction["trace_sha256"] = row["child"]["wire_sha256"]
        elif scenario == "corrupt_trace":
            prediction["trace_b64"] = base64.b64encode(b"changed trace").decode()
        elif scenario == "changed_marker":
            prediction["phases"]["setup"]["end_boundary"] = "A sender ACK"
        elif scenario == "different_node":
            prediction["scope"]["nodes"]["A"]["connection_id"] = str(uuid4())
        elif scenario == "different_case":
            prediction["scope"]["procedure_plan_sha256"] = "44" * 32
        elif scenario == "other_config":
            prediction["scope"]["nodes"]["A"]["applied_radio"]["bandwidth_hz"] = 250000
        raw = _raw(prediction)
        registered = declaration.prediction.model_copy(update={"document_sha256": _sha(raw)})
        if scenario == "late_independent_trace":
            registered = registered.model_copy(
                update={"finished_at_utc": prediction["finished_at_utc"]}
            )
        overrides.update(
            prediction_raw=raw,
            declaration=declaration.model_copy(update={"prediction": registered}),
        )
    result = _assess(row, **overrides)
    assert result["status"] == "inconclusive" and reason in result["reason"], result
    assert not result["hardware_qualified"] and result["whole"] is None and not result["phases"]


def test_uncertainty_overlap_and_nominal_tolerance_are_distinct_from_budget():
    result = _compare(99, 100, 100, 2, 5)
    assert result["residual_interval_ns"] == [-3, 1]
    assert result["nominal_assessment"] == "within_tolerance"
    assert result["budget_containment"] == "inconclusive"
    result = _compare(107, 100, 120, 3, 5)
    assert result["nominal_assessment"] == "inconclusive"
    assert result["budget_containment"] == "within_budget"
    result = _compare(107, 100, 104, 2, 4)
    assert result["nominal_assessment"] == "discrepancy"
    assert result["budget_containment"] == "exceeds_budget"


class _LocalProvider:
    def __init__(self, acquisition):
        self.acquisition = acquisition
        self.lookups = []

    def load_acquisition(self, procedure_run_id, case_id, child_run_id):
        self.lookups.append((procedure_run_id, case_id, child_run_id))
        return self.acquisition


def _assess_saved(row, provider, *, case=None, store_root=None):
    # Reopen the host after the native acquisition. All assessed bytes are from disk.
    host = Host(row["directory"])
    try:
        run = host.procedures.get(row["run"]["id"])
        if case is None:
            case = next(case for case in run["cases"] if case["id"] == row["case"]["id"])
        return assess_saved_host_transaction(
            run,
            case,
            row["child"]["id"],
            radio=host.radio,
            store=HostTimingStore(store_root or host.store.root),
            provider=provider,
        )
    finally:
        asyncio.run(host.close())


def test_trusted_saved_caller_reopens_both_owned_c3_members(completed_cases):
    results = {}
    for row in completed_cases:
        acquisition = row["trusted_acquisition"]
        provider = _LocalProvider(acquisition)
        result = _assess_saved(row, provider)
        assert provider.lookups == [(row["run"]["id"], row["case"]["id"], row["child"]["id"])]
        assert result["whole"]["observed_ns"] == row["child"]["host_transaction"]["elapsed_ns"]
        assert result["whole"]["timing_uncertainty_ns"] == 20
        assert result["declaration_sha256"] == acquisition.declaration_sha256
        assert result["selected_at_utc"] == acquisition.selected_at_utc
        assert result["capture"]["wire_sha256"] == row["child"]["wire_sha256"]
        assert tuple(result["phases"]) == PHASES
        assert not result["hardware_qualified"]
        results[row["case"]["policy"]] = (result["status"], result["data_retries"])

    assert results == {
        "none": ("within_declared_bounds", 0),
        "controlled_retry": ("discrepancy", 1),
    }


@pytest.mark.parametrize(
    "scenario, reason",
    [
        ("unconfigured", "No trusted local"),
        ("missing", "preselected host capture"),
        ("untyped", "preselected host capture"),
        ("late_selection", "preselected host capture"),
        ("selection_during_parent", "preselected host capture"),
        ("wrong_member", "preselected host capture"),
        ("wrong_capture", "preselected host capture"),
        ("wrong_case", "original completed C3 member"),
        ("missing_custody", "immutable declaration"),
        ("different_declaration_hash", "immutable declaration"),
        ("unregistered_prediction", "immutable declaration"),
        ("unregistered_calibration", "immutable declaration"),
        ("wrong_environment", "immutable declaration"),
    ],
)
def test_saved_caller_requires_selection_origins_and_runtime(
    completed_cases, tmp_path, scenario, reason
):
    row = completed_cases[0]
    selected = row["trusted_acquisition"]
    case, store_root = None, None
    if scenario == "missing":
        selected = None
    elif scenario == "untyped":
        selected = selected.model_dump()
    elif scenario == "late_selection":
        selected = selected.model_copy(update={"selected_at_utc": row["child"]["created_at"]})
    elif scenario == "selection_during_parent":
        parent_started = datetime.fromisoformat(row["run"]["created_at"])
        child_started = datetime.fromisoformat(row["child"]["created_at"])
        during_parent = parent_started + (child_started - parent_started) / 2
        assert parent_started < during_parent < child_started
        selected = selected.model_copy(update={"selected_at_utc": during_parent.isoformat()})
    elif scenario == "wrong_member":
        selected = selected.model_copy(update={"member_ordinal": 2})
    elif scenario == "wrong_capture":
        capture = selected.capture.model_copy(update={"wire_sha256": "bb" * 32})
        selected = selected.model_copy(update={"capture": capture})
    elif scenario == "wrong_case":
        case = completed_cases[1]["case"]
    elif scenario == "missing_custody":
        store_root = tmp_path
    elif scenario == "different_declaration_hash":
        selected = selected.model_copy(update={"declaration_sha256": "ff" * 32})
    elif scenario in ("unregistered_prediction", "unregistered_calibration"):
        field = "prediction" if scenario == "unregistered_prediction" else "uncertainty"
        origin = getattr(selected, field).model_copy(update={"source_id": "other-registry-origin"})
        selected = selected.model_copy(update={field: origin})
    elif scenario == "wrong_environment":
        environment = ENVIRONMENT.model_copy(update={"runtime_configuration_sha256": "22" * 32})
        capture = selected.capture.model_copy(update={"environment": environment})
        selected = selected.model_copy(update={"capture": capture})
    provider = None if scenario == "unconfigured" else _LocalProvider(selected)
    result = _assess_saved(row, provider, case=case, store_root=store_root)
    assert result["status"] == "inconclusive" and reason in result["reason"], result
    assert result["whole"] is None and not result["phases"] and not result["hardware_qualified"]
    assert not (tmp_path / "private_model_host_timing").exists()


def test_saved_caller_rejects_changed_original_wire(completed_cases):
    row = completed_cases[0]
    host = Host(row["directory"])
    try:
        wire = host.radio.content(row["child"]["id"], "wire")
    finally:
        asyncio.run(host.close())
    original = wire.read_bytes()
    try:
        wire.write_bytes(original + b"\n")
        result = _assess_saved(row, _LocalProvider(row["trusted_acquisition"]))
    finally:
        wire.write_bytes(original)
    assert result["status"] == "inconclusive"
    assert result["whole"] is None
    assert "original host wire trace is unavailable" in result["reason"]
