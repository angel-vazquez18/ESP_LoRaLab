"""Exercise browser resource receipts against the ordinary saved case ledger."""

import asyncio
from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError

from lora_testbed import ops_stability_browser as browser
from lora_testbed.host import Host

SECOND = 1_000_000_000


@pytest.fixture
def owned(tmp_path, monkeypatch):
    host = Host(tmp_path)
    clock = SimpleNamespace(now=100 * SECOND, owned=True)
    bindings = {
        role: {
            "role": role,
            "boot_id": "boot-" + role,
            "device_id": "isolated-node-" + role,
            "connection_id": str(uuid4()),
        }
        for role in ("A", "B")
    }
    case = {
        "id": "OPS-01-C6-browser-fixture",
        "status": "running",
        "group": "C6",
        "driver": "ops_stability",
        "observation_s": 3600,
    }
    run = {
        "id": str(uuid4()),
        "catalog_id": "OPS-01",
        "mode": "hardware",
        "status": "running",
        "created_at": "2026-12-11T18:00:00+00:00",
        "active_case": case["id"],
        "physical_bindings": deepcopy(bindings),
        "cases": [case],
    }

    def current(binding):
        if not clock.owned or binding != bindings[binding["role"]]:
            raise ValueError("Fixture ownership changed")
        return binding

    host.procedures.current = run
    host.procedures.task = SimpleNamespace(done=lambda: False)
    host.procedures.save(run)
    monkeypatch.setattr(host.adapter, "current", current)
    monkeypatch.setattr(browser, "monotonic_ns", lambda: clock.now)
    yield host, run, case, clock
    host.procedures.task = None
    asyncio.run(host.close())


def fields(window_id, document_id, *, sequence=1, observed_us=5_000_000):
    return {
        "window_id": window_id,
        "document_id": document_id,
        "sequence": sequence,
        "browser_observed_us": observed_us,
        "visibility": "visible",
        "view": "bench",
        "retained_arrays": {
            "node_a": {"health_samples": 10, "diagnostics": 1, "operation_results": 0},
            "node_b": None,
            "procedure_runs": 5,
            "active_procedure_cases": 4,
            "radio_runs": 2,
            "voice_runs": 3,
            "campaign_executions": 7,
            "artifact_transfers": 0,
            "audio_operations": 2,
        },
        "js_heap": None,
        "frame_callbacks": {
            "status": "observed",
            "first_callback_us": observed_us + 3300,
            "second_callback_us": observed_us + 19_967,
        },
    }


def accepted(host, target, payload):
    return browser.record(
        host, target["run_id"], target["case_id"], browser.Observation.model_validate(payload)
    )


def test_browser_c6_preserves_actual_clocks_arrays_heap_and_optional_frames(owned):
    host, run, case, clock = owned
    start = clock.now
    target = browser.begin(host, run, case, started_ns=start, duration_s=3600)
    assert browser.active_case(host) == target
    document = str(uuid4())
    first = fields(target["window_id"], document)
    clock.now += 173_000_000
    assert accepted(host, target, first)["recorded"]
    clock.now += 10_200_000_000
    second = fields(target["window_id"], document, sequence=2, observed_us=15_300_000)
    second["view"] = "results"
    second["visibility"] = "hidden"
    second["frame_callbacks"] = {
        "status": "hidden",
        "first_callback_us": None,
        "second_callback_us": None,
    }
    second["retained_arrays"]["node_a"]["health_samples"] = 14
    second["js_heap"] = {
        "used_js_heap_bytes": 140,
        "total_js_heap_bytes": 212,
        "js_heap_limit_bytes": None,
    }
    assert accepted(host, target, second)["recorded"]
    clock.now = start + 3600 * SECOND
    assert browser.active_case(host) is None
    report = browser.finish(host, run, case, stopped_ns=clock.now)
    assert report["availability"] == "observed"
    assert report["hardware_validated"] is False and report["browser_process_cpu"] is None
    assert report["retained_samples"] == 2 and report["document_id"] == document
    assert report["first_receipt_elapsed_ns"] == 173_000_000
    assert report["last_receipt_elapsed_ns"] == 10_373_000_000
    assert report["browser_observation_spacing_us"]["minimum"] == 10_300_000
    assert report["retained_array_lengths"]["node_a"]["health_samples"]["maximum"] == 14
    assert report["retained_array_lengths"]["node_b"]["health_samples"] is None
    assert report["retained_array_lengths"]["campaign_executions"]["last"] == 7
    assert report["js_heap_used_bytes"]["maximum"] == 140
    assert report["animation_callback_intervals_us"]["minimum"] == 16_667
    assert report["animation_callback_statuses"] == {"observed": 1, "hidden": 1}
    assert report["browser_sequence_gaps"] == 0
    rows = [row["document"] for row in host.procedures.evidence(run["id"], case_id=case["id"])]
    assert len(rows) == 3
    assert rows[0]["ops_stability_browser_window"]["host_deadline_monotonic_ns"] == clock.now
    assert rows[1]["ops_stability_browser_observation"]["document_id"] == document
    assert (
        rows[2]["ops_stability_browser_observation"]["retained_arrays"] == second["retained_arrays"]
    )
    assert not accepted(host, target, second)["recorded"]


def test_foreign_stale_and_duplicate_receipts_cannot_replace_the_first_document(owned):
    host, run, case, clock = owned
    target = browser.begin(host, run, case, started_ns=clock.now, duration_s=3600)
    document = str(uuid4())
    first = fields(target["window_id"], document)
    foreign_scope = target | {"case_id": "wrong-case"}
    assert accepted(host, foreign_scope, first)["reason"] == "no_matching_active_stability_case"
    assert accepted(host, target, first | {"window_id": str(uuid4())})["reason"] == (
        "stale_observation_window"
    )
    assert accepted(host, target, first)["recorded"]
    assert accepted(host, target, first)["reason"] == "stale_or_invalid_browser_order"
    second = fields(target["window_id"], document, sequence=3, observed_us=17_000_000)
    assert accepted(host, target, second)["reason"] == "receipt_admission_spacing"
    clock.now += 11 * SECOND
    assert accepted(host, target, second)["recorded"]
    other = second | {"document_id": str(uuid4())}
    assert accepted(host, target, other)["reason"] == "browser_document_changed"
    assert accepted(host, target, other)["reason"] == "browser_document_changed"
    clock.now += SECOND
    report = browser.finish(host, run, case, stopped_ns=clock.now)
    assert report["availability"] == "invalid" and report["document_id"] == document
    assert report["retained_samples"] == 2 and report["browser_sequence_gaps"] == 1
    assert report["rejected"]["browser_document_changed"] == 2
    rows = host.procedures.evidence(run["id"], case_id=case["id"])
    rebound = [
        row["document"]["ops_stability_browser_rejection"]
        for row in rows
        if row["document"].get("ops_stability_browser_rejection", {}).get("reason")
        == "browser_document_changed"
    ]
    assert len(rebound) == 1 and "document_id" not in rebound[0]


def test_missing_partial_and_admission_limit_are_explicit(owned, monkeypatch):
    host, run, case, clock = owned
    monkeypatch.setattr(browser, "MAX_OBSERVATIONS", 1)
    first = browser.begin(host, run, case, started_ns=clock.now, duration_s=3600)
    assert (
        browser.finish(host, run, case, stopped_ns=clock.now)["reason"]
        == "no_accepted_browser_samples"
    )
    target = browser.begin(host, run, case, started_ns=clock.now, duration_s=3600)
    assert first["window_id"] != target["window_id"]
    document = str(uuid4())
    assert accepted(host, target, fields(first["window_id"], document))["reason"] == (
        "stale_observation_window"
    )
    assert accepted(host, target, fields(target["window_id"], document))["recorded"]
    clock.now += 11 * SECOND
    result = accepted(host, target, fields(target["window_id"], document, sequence=2))
    assert result["reason"] == "retention_limit_reached"
    report = browser.finish(host, run, case, stopped_ns=clock.now)
    assert report["availability"] == "partial"
    assert report["reason"] == "no_browser_comparison_interval"
    assert report["js_heap_status"] == "unavailable" and report["js_heap_used_bytes"] is None
    assert report["browser_observation_spacing_us"] is None and report["retained_samples"] == 1


def test_ownership_transition_invalidates_scope_without_acquiring_devices(owned):
    host, run, case, clock = owned
    target = browser.begin(host, run, case, started_ns=clock.now, duration_s=3600)
    document = str(uuid4())
    assert accepted(host, target, fields(target["window_id"], document))["recorded"]
    clock.owned = False
    assert browser.active_case(host) is None
    result = accepted(host, target, fields(target["window_id"], document))
    assert result["reason"] == "node_ownership_changed"
    assert browser.finish(host, run, case, stopped_ns=clock.now)["availability"] == "invalid"
    with pytest.raises(ValueError, match="exact current node ownership"):
        browser.begin(host, run, case, started_ns=clock.now, duration_s=3600)


def test_browser_schema_rejects_unobserved_metrics_or_foreign_content(owned):
    host, run, case, clock = owned
    target = browser.begin(host, run, case, started_ns=clock.now, duration_s=3600)
    body = fields(target["window_id"], str(uuid4()))
    with pytest.raises(ValidationError, match="extra"):
        browser.Observation.model_validate(body | {"retained_device_payload": "fixture"})
    with pytest.raises(ValidationError, match="callback preceded"):
        browser.Observation.model_validate(body | {"browser_observed_us": 5_018_000})
    with pytest.raises(ValidationError, match="heap values are out of order"):
        browser.Observation.model_validate(
            body
            | {
                "js_heap": {
                    "used_js_heap_bytes": 100,
                    "total_js_heap_bytes": 10,
                    "js_heap_limit_bytes": 1,
                }
            }
        )
    body["frame_callbacks"]["status"] = "unavailable"
    with pytest.raises(ValidationError, match="cannot claim"):
        browser.Observation.model_validate(body)
