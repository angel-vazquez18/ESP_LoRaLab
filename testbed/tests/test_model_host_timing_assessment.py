"""Exercise passive retry custody joins from inert local records."""

import asyncio
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from test_model_host_timing_store import START
from test_model_host_timing_store import inputs as inputs

from lora_testbed import model_host_timing_assessment as review
from lora_testbed.experiments_v2 import known_data
from lora_testbed.host import Host
from lora_testbed.integration_matrices import MatrixRequest, compile_matrix
from lora_testbed.model_host_timing_evidence import HostCaptureContext
from lora_testbed.model_host_timing_store import HostTimingStore
from lora_testbed.model_series import message_request
from lora_testbed.model_timing_evidence import _sha


def test_terminal_passive_retry_assessment_is_saved_without_provider(tmp_path, monkeypatch):
    async def scenario():
        host = Host(tmp_path)
        ledger = host.procedures
        case = {
            "id": "C3-saved-retry",
            "driver": "model_message",
            "policy": "controlled_retry",
            "ready": True,
            "status": "pending",
            "message_count": 1,
            "run_ids": [],
            "assertions": [],
        }
        run = {
            "id": "saved-retry-run",
            "created_at": "2026-12-11T00:00:00Z",
            "catalog_id": "MODEL-01",
            "status": "running",
            "cases": [case],
        }

        async def retain_existing_observation(_, selected, *_args):
            selected.update(
                status="completed",
                assessment="pass",
                measurements={"whole_transaction_assessment": "unavailable"},
                assertions=[
                    {"code": "matched_message_evidence_and_budget_containment", "outcome": "pass"},
                ],
            )

        monkeypatch.setattr(
            ledger.matrices, "matrix_model_message_case", retain_existing_observation
        )
        try:
            spec = MatrixRequest(catalog_id="MODEL-01", groups=["C3"], messages_per_case=1)
            await ledger.matrices.run(run, spec, host)
            saved = ledger.get(run["id"])
            assert saved["model_host_timing_finalization"] == "settled"
            assert saved["assessment"] == "inconclusive"
            [completed] = saved["cases"]
            verdict = completed["measurements"]["trusted_host_timing"]
            assert verdict["verified_control_pairs"] == verdict["verified_members"] == 0
            assert completed["measurements"]["whole_transaction_assessment"] == "unavailable"
            assert completed["assertions"] == [
                {"code": "matched_message_evidence_and_budget_containment", "outcome": "pass"},
            ]
        finally:
            await host.close()

    asyncio.run(scenario())


@pytest.fixture
def saved_retry(tmp_path, monkeypatch):
    def timestamp(second):
        return f"2026-12-11T00:00:{second:02}Z"

    spec = MatrixRequest(catalog_id="MODEL-01", groups=["C3"], messages_per_case=1)
    trial_id = "local-trial"
    case = {
        "id": "MODEL-01-003-C3-bytes_64_controlled_retry",
        "group": "C3",
        "driver": "model_message",
        "status": "completed",
        "assessment": "inconclusive",
        "cleanup_verified": True,
        "policy": "controlled_retry",
        "direction": "A_TO_B",
        "repetition": 1,
        "message_bytes": 64,
        "message_count": 1,
        "run_ids": ["fault"],
        "trial_ids": [trial_id],
        "measurements": {
            "matched_measurements": 1,
            "observation_cohort_verified": True,
            "all_within_expanded_budget": True,
        },
        "assertions": [],
    }
    authored = message_request(spec, case, 0)
    payload = known_data(authored.source_seed, 1, authored.message_bytes)
    bindings = {"A": {"device_id": "alpha"}, "B": {"device_id": "beta"}}
    records, content = {}, {}
    for index, stage in enumerate(("before", "fault", "after"), start=1):
        event = {"run_id": stage}
        wire = json.dumps({"direction": "node_event", "role": "A", "record": event}).encode()
        files = {"source": payload, "recovered": payload, "wire": wire}
        saved = {
            kind: {"length_bytes": len(raw), "sha256": _sha(raw)} for kind, raw in files.items()
        }
        for kind, raw in files.items():
            path = tmp_path / f"{stage}.{kind}"
            path.write_bytes(raw)
            content[stage, kind] = path
        records[stage] = {
            "id": stage,
            "session_id": f"session-{stage}",
            "status": "completed",
            "created_at": timestamp(3 * index),
            "finished_at": timestamp(3 * index + 1),
            "host_sources": {"host": "digest"},
            "host_version": "fixture-runtime",
            "saved_files": saved,
            "wire_sha256": _sha(wire),
            "wire_bytes": len(wire),
            "events": [{"role": "A", **event}],
            "lab": {"injection": authored.injection.model_dump()} if stage == "fault" else None,
            "plan": authored.plan().model_dump(),
            "physical_bindings": bindings,
            "identities": {},
            "applied_settings": {},
            "security": {"key_set_id": f"key-label-{stage}"},
            "verification": {"bytes_equal": True, "sha256": _sha(payload)},
            "accounting": {"evidence_complete": True},
            "cleanup": {"confirmed": True},
        }
    target = records["fault"]
    point = {
        "case_id": case["id"],
        "basis": "sender_completion",
        "child_run_id": "fault",
        "session_id": target["session_id"],
        "recorded_wire_sha256": target["wire_sha256"],
        "profile_matched": True,
        "within_expanded_budget": True,
    }
    run = {
        "id": "original-model-run",
        "catalog_id": "MODEL-01",
        "status": "completed",
        "assessment": "inconclusive",
        "cases": [case],
        "request": spec.model_dump(),
        "created_at": timestamp(0),
        "finished_at": timestamp(15),
        "physical_bindings": bindings,
        "model_comparison": {"points": [point]},
    }
    trial = {
        "id": trial_id,
        "enclosing_procedure_id": run["id"],
        "bindings": bindings,
        "created_at": timestamp(1),
        "finished_at": timestamp(11),
        "status": "completed",
        "outcome": "pass",
        "children": {stage: stage for stage in records},
        "request": authored.model_dump(),
    }
    evidence = [
        {
            "run_id": run["id"],
            "case_id": case["id"],
            "received_at": timestamp(12),
            "document": {
                "trial_id": trial_id,
                "status": "completed",
                "outcome": "pass",
                "cleanup_confirmed": True,
                "children": trial["children"].copy(),
                "child_wire_sha256": {
                    stage: child["wire_sha256"] for stage, child in records.items()
                },
            },
        }
    ]

    def observed(child, request, *, host_trace):
        """Stand in for already-tested RF reconciliation, without creating traffic."""
        controlled = child["id"] == "fault"
        assert request.plan().model_dump() == child["plan"]
        assert request == (authored if controlled else authored.control())
        return {
            "child_run_id": child["id"],
            "session_id": child["session_id"],
            "recorded_wire_sha256": _sha(host_trace),
            "data_retries": int(controlled),
            "data_attempts": 1 + int(controlled),
            "accepted_ack_observations": 1,
            "within_expanded_budget": True,
        }

    def trusted_timing(*_, **__):
        """Stand in for the result of the ordinary signed acquisition assessment."""
        return {
            "child_run_id": "fault",
            "session_id": target["session_id"],
            "capture": {"wire_sha256": target["wire_sha256"]},
            "declaration_sha256": "existing-custody-receipt",
            "phases": {},
            "whole": {
                "nominal_assessment": "within_tolerance",
                "budget_containment": "within_budget",
            },
        }

    monkeypatch.setattr(review.model_series, "message_observation", observed)
    monkeypatch.setattr(review, "assess_saved_host_transaction", trusted_timing)
    radio = SimpleNamespace(get=records.__getitem__, content=lambda i, k: content[i, k])
    trials = SimpleNamespace(get={trial_id: trial}.__getitem__)
    provider = SimpleNamespace(load_acquisition=lambda *_: None)
    return run, case, records, trial, content, evidence, radio, trials, provider


def test_retry_review_requires_original_controls_and_signed_timing(saved_retry):
    run, case, _, _, _, evidence, radio, trials, provider = saved_retry
    inputs = {"radio": radio, "store": None, "lab_trials": trials}
    view = review.saved_host_timing_view(run, case, **inputs, evidence=evidence)
    without_timing = view["controlled_retry_assessment"]
    assert without_timing["outcome"] == "inconclusive"
    assert without_timing["verified_control_pairs"] == 1
    assert without_timing["verified_members"] == 0
    [observation] = without_timing["retry_observations"]
    assert observation["control_custody"] == "verified"
    assert observation["signed_timing_verified"] is False
    assert without_timing["assertions"]["matched_message_evidence_and_budget_containment"] == "pass"

    view = review.saved_host_timing_view(run, case, **inputs, provider=provider)
    without_controls = view["controlled_retry_assessment"]
    assert without_controls["outcome"] == "inconclusive"
    assert without_controls["verified_retry_members"] == without_controls["verified_members"] == 1
    assert without_controls["verified_control_pairs"] == 0
    assert without_controls["signed_timing_status"] == "within_declared_bounds"
    [observation] = without_controls["retry_observations"]
    assert observation["control_custody"] == "missing"
    assert observation["signed_timing_verified"] is True

    finalized = review.finalize_saved_host_timing(
        run, **inputs, provider=provider, case_evidence={case["id"]: evidence}.__getitem__
    )
    [saved_case] = finalized["cases"]
    assert run["assessment"] == case["assessment"] == "inconclusive"
    assert finalized["assessment"] == saved_case["assessment"] == "pass"
    assert finalized["status"] == saved_case["status"] == "completed"
    view = review.saved_host_timing_view(
        finalized, saved_case, **inputs, provider=provider, evidence=evidence
    )
    report = view["controlled_retry_assessment"]
    assert (
        report == view["terminal_assessment"] == saved_case["measurements"]["trusted_host_timing"]
    )
    assert report["verified_retry_members"] == report["verified_members"] == 1
    assert report["verified_control_pairs"] == 1
    assert not report["hardware_qualified"]


@pytest.mark.parametrize(
    "altered", ["direction", "order", "ledger", "wire", "payload", "duplicate", "shape"]
)
def test_retry_review_rejects_invalid_control_custody(saved_retry, altered):
    run, case, records, trial, content, evidence, radio, trials, provider = saved_retry
    if altered == "direction":
        trial["request"]["direction"] = "B_TO_A"
    elif altered == "order":
        records["before"]["finished_at"] = records["after"]["finished_at"]
    elif altered == "ledger":
        evidence[0]["document"]["child_wire_sha256"]["after"] = "unrelated-wire"
    elif altered == "wire":
        content["after", "wire"].write_bytes(b"unrelated")
    elif altered == "payload":
        content["after", "recovered"].write_bytes(b"different")
    elif altered == "shape":
        evidence[0]["document"]["children"] = ["unrelated"]
    else:
        evidence.append(evidence[0])
    view = review.saved_host_timing_view(
        run, case, radio=radio, store=None, provider=provider, lab_trials=trials, evidence=evidence
    )
    report = view["controlled_retry_assessment"]
    assert report["verified_retry_members"] == report["verified_members"] == 1
    assert report["verified_control_pairs"] == 0
    assert report["outcome"] == "inconclusive"


@pytest.mark.parametrize("overlap", [None, "trial", "child"])
def test_malformed_link_only_blocks_custody_it_can_claim(saved_retry, overlap):
    run, case, _, trial, _, evidence, radio, trials, provider = saved_retry
    [original] = evidence
    malformed = {
        **original,
        "document": {
            "trial_id": trial["id"] if overlap == "trial" else "different-trial",
            "children": {"unrecognized": original["document"]["children"]["after"]}
            if overlap == "child"
            else ["unusable"],
        },
    }
    report = review.saved_host_timing_view(
        run,
        case,
        radio=radio,
        store=None,
        provider=provider,
        lab_trials=trials,
        evidence=[malformed, original],
    )["controlled_retry_assessment"]
    [observation] = report["retry_observations"]
    assert observation["signed_timing_verified"] is True
    if overlap is None:
        assert observation["control_custody"] == "verified"
        assert report["outcome"] == "pass"
    else:
        assert observation["control_custody"] == "invalid"
        assert report["outcome"] == "inconclusive"
        assert report["verified_retry_members"] == report["verified_members"] == 1


@pytest.mark.parametrize("altered", [None, "source", "recovered", "missing", "receipt"])
def test_ordinary_saved_timing_requires_original_payload_readback(
    tmp_path, inputs, monkeypatch, altered
):
    scope = inputs[0]
    store = HostTimingStore(tmp_path)
    saved = store.record(*inputs)
    spec = MatrixRequest(catalog_id="MODEL-01", groups=["C3"], directions=["B_TO_A"], repetitions=1)
    case = compile_matrix(spec)["cases"][0]
    assert case["id"] == scope.case_id and case["policy"] == "none"
    request = message_request(spec, case, 0)
    payload = known_data(request.source_seed, 1, request.message_bytes)
    child_id, run_id, session_id = str(uuid4()), str(uuid4()), "original-session"
    raw_files = {"source": payload, "recovered": payload, "wire": b"retained wire\n"}
    paths, receipts = {}, {}
    for name, raw in raw_files.items():
        paths[name] = tmp_path / name
        paths[name].write_bytes(raw)
        receipts[name] = {"length_bytes": len(raw), "sha256": _sha(raw)}
    wire_sha256 = receipts["wire"]["sha256"]
    child = {"id": child_id, "saved_files": receipts, "wire_sha256": wire_sha256}
    original = {"outcome": "pass", "verified_members": 1}
    case.update(
        status="completed",
        message_count=1,
        run_ids=[child_id],
        measurements={"trusted_host_timing": original},
    )
    started_at = "2026-12-09T13:00:01Z"
    run = {
        "id": run_id,
        "catalog_id": "MODEL-01",
        "created_at": started_at,
        "status": "completed",
    }
    acquisition = review.TrustedHostTimingAcquisition(
        case_id=scope.case_id,
        member_ordinal=1,
        declaration_id=saved.declaration.declaration_id,
        declaration_sha256=saved.declaration_sha256,
        selected_at_utc=START,
        prediction=saved.declaration.prediction,
        uncertainty=saved.declaration.uncertainty,
        capture=HostCaptureContext(
            procedure_run_id=run_id,
            child_run_id=child_id,
            source_id="original-capture",
            environment=scope.environment,
            transports={role: node.transport for role, node in scope.nodes.items()},
            started_at_utc=started_at,
            finished_at_utc="2026-12-09T13:00:02Z",
            wire_sha256=wire_sha256,
        ),
    )
    monkeypatch.setattr(review, "_target", lambda *_: (request, 0))
    monkeypatch.setattr(review, "_scope", lambda *_: scope)

    def compare(*_, host_trace, **_kwargs):
        assert altered is None and host_trace == raw_files["wire"]
        return {
            "child_run_id": child_id,
            "session_id": session_id,
            "capture": acquisition.capture.model_dump(),
            "phases": {},
            "whole": {
                "nominal_assessment": "within_tolerance",
                "budget_containment": "within_budget",
            },
        }

    monkeypatch.setattr(review, "assess_host_transaction", compare)
    if altered in {"source", "recovered"}:
        paths[altered].write_bytes(bytes([payload[0] ^ 1]) + payload[1:])
    elif altered == "missing":
        paths["recovered"].unlink()
    elif altered == "receipt":
        receipts["recovered"] = {"length_bytes": len(payload), "sha256": "ab" * 32}
    report = review.saved_host_timing_view(
        run,
        case,
        radio=SimpleNamespace(get=lambda _: child, content=lambda _, kind: paths[kind]),
        store=store,
        provider=SimpleNamespace(load_acquisition=lambda *_: acquisition),
    )
    [member] = report["members"]
    assert report["terminal_assessment"] == original
    if altered is None:
        assert member["payload_receipt"] == {"length_bytes": len(payload), "sha256": _sha(payload)}
        assert report["timing_readback"] == {"requested_members": 1, "verified_members": 1}
    else:
        assert member["whole"] is None and "payload" in member["reason"]
        assert "payload_receipt" not in member
        assert report["timing_readback"] == {"requested_members": 1, "verified_members": 0}
