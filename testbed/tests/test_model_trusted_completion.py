"""Verify the passive MODEL-01 binding against saved radio descriptions."""

import asyncio
from collections import Counter
from uuid import UUID

import pytest
from test_model_host_timing_assessment import saved_retry as saved_retry

from lora_testbed import integration_execution, lab_trials, model_series, procedure_runs
from lora_testbed.experiments_v2 import known_data
from lora_testbed.host import Host
from lora_testbed.integration_matrices import MatrixRequest, compile_matrix
from lora_testbed.model_host_timing_evidence import _target
from lora_testbed.model_timing_evidence import _sha


@pytest.mark.parametrize("difference", ["plan", "retry_policy"])
def test_original_retry_capture_requires_exact_authored_member(saved_retry, difference):
    run, case, records, trial, *_ = saved_retry
    child = records["fault"]
    request, ordinal = _target(run, case, child)
    assert ordinal == 0
    assert request.model_dump() == trial["request"]

    if difference == "plan":
        child["plan"]["spec"]["source_seed"] += 1
        reason = "radio plan differs"
    else:
        child["lab"] = None
        reason = "retry policy"
    with pytest.raises(ValueError, match=reason):
        _target(run, case, child)


def test_authored_model_delivery_sizes_directions_and_repetitions():
    spec = MatrixRequest(catalog_id="MODEL-01", groups=["C3"])
    cases = compile_matrix(spec)["cases"]
    assert Counter((case["policy"], case["message_bytes"]) for case in cases) == {
        (policy, size): 6
        for policy in ("none", "ack", "controlled_retry")
        for size in (64, 160, 1200)
    }
    for case in cases:
        assert case["message_count"] == 10
        if case["policy"] == "controlled_retry":
            for ordinal in range(case["message_count"]):
                member = model_series.message_request(spec, case, ordinal)
                assert member.control().plan() == member.plan()


@pytest.mark.parametrize("size", [64, 160, 1200])
def test_model_dispatch_retains_original_bracketing_controls(
    saved_retry, tmp_path, monkeypatch, size
):
    """Run the owned trial lifecycle over inert child archives."""
    run, case, records, saved_trial, files, *_ = saved_retry
    spec = MatrixRequest(catalog_id="MODEL-01", groups=["C3"], messages_per_case=1)
    selected = next(
        item
        for item in compile_matrix(spec)["cases"]
        if (item["message_bytes"], item["policy"], item["direction"], item["repetition"])
        == (size, "controlled_retry", "A_TO_B", 1)
    )
    case.update(selected, status="pending", run_ids=[], trial_ids=[], ready=True)
    run.update(status="running", model_comparison=None)
    archived_id = UUID(saved_trial["request"]["injection"]["injection_id"])
    monkeypatch.setattr(model_series, "uuid4", lambda: archived_id)
    authored = model_series.message_request(spec, case, 0)
    payload = known_data(authored.source_seed, 1, size)
    receipt = {"length_bytes": size, "sha256": _sha(payload)}
    for stage, record in records.items():
        record["plan"] = authored.plan().model_dump()
        record["verification"]["sha256"] = receipt["sha256"]
        for kind in ("source", "recovered"):
            files[stage, kind].write_bytes(payload)
            record["saved_files"][kind] = receipt

    async def scenario():
        host = Host(tmp_path / "dispatch")
        ledger = host.procedures
        ledger.current, ledger.task = run, asyncio.current_task()
        stages = []

        async def archived_child(trial, stage, request):
            stages.append(stage)
            assert request == (authored if stage == "fault" else authored.control())
            trial["children"][stage] = records[stage]["id"]
            host.lab_trials.save(trial)
            return records[stage]

        def observe(record, request, *, host_trace):
            stage = record["id"]
            assert host_trace == files[stage, "wire"].read_bytes()
            assert request == (authored if stage == "fault" else authored.control())
            return {
                "child_run_id": stage,
                "session_id": record["session_id"],
                "recorded_wire_sha256": _sha(host_trace),
                "owned_bindings": run["physical_bindings"],
                "source_sha256": receipt["sha256"],
                "security": "aes128_gcm",
                "modeled_nominal_sender_us": 100,
                "observed_sender_completion_us": 100,
                "modeled_worst_case_run_us": 200,
                "data_retries": int(stage == "fault"),
                "data_attempts": 1 + int(stage == "fault"),
                "accepted_ack_observations": 1,
                "within_expanded_budget": True,
            }

        trial_times = iter([saved_trial["created_at"], saved_trial["finished_at"]])
        monkeypatch.setattr(lab_trials, "utc_now", lambda: next(trial_times))
        monkeypatch.setattr(procedure_runs, "utc_now", lambda: "2026-12-11T00:00:12Z")
        monkeypatch.setattr(integration_execution, "utc_now", lambda: run["finished_at"])
        monkeypatch.setattr(host.adapter, "bind", run["physical_bindings"].__getitem__)
        monkeypatch.setattr(host.adapter, "current", lambda binding: binding)
        monkeypatch.setattr(host.radio, "preflight", lambda _: {"ready": True})
        monkeypatch.setattr(host.radio, "get", records.__getitem__)
        monkeypatch.setattr(host.radio, "content", lambda child, kind: files[child, kind])
        monkeypatch.setattr(host.lab_trials, "child", archived_child)
        monkeypatch.setattr(
            lab_trials.fault_accounting, "assess", lambda *_: {"outcome": "pass", "checks": []}
        )
        monkeypatch.setattr(model_series, "message_observation", observe)

        try:
            await ledger.matrices.run(run, spec, host)
            saved = ledger.get(run["id"])
            [completed] = saved["cases"]
            [trial_id] = completed["trial_ids"]
            trial = host.lab_trials.get(trial_id)
            assert stages == ["before", "fault", "after"]
            assert completed["run_ids"] == ["fault"]
            assert trial["children"] == dict(zip(stages, stages, strict=True))
            assert trial["enclosing_procedure_id"] == saved["id"]
            report = completed["measurements"]["trusted_host_timing"]
            assert report["verified_retry_members"] == report["verified_control_pairs"] == 1
            assert report["verified_members"] == 0
            assert completed["assessment"] == report["outcome"] == "inconclusive"
            [member] = report["retry_observations"]
            for stage in ("before", "after"):
                control = member["controls"][stage]
                assert control["recorded_wire_sha256"] == _sha(files[stage, "wire"].read_bytes())
                assert files[stage, "source"].read_bytes() == payload
                assert files[stage, "recovered"].read_bytes() == payload
        finally:
            ledger.current = ledger.task = None
            await host.close()

    asyncio.run(scenario())
