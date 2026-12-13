"""Verify terminal C3 assessments from signed ordinary native acquisitions."""

import asyncio
import io
import json
import zipfile

import pytest
import test_model_host_timing_late_authority as authority_fixture
from fastapi.testclient import TestClient
from test_model_host_timing_evidence import _documents
from test_model_host_timing_late_authority import authority_files as authority_files
from test_multi_fragment_radio import Pair
from test_node_control_native import native_library as native_library

from lora_testbed.app import create_app
from lora_testbed.integration_matrices import MatrixRequest, compile_matrix
from lora_testbed.model_timing_evidence import _sha


@pytest.mark.parametrize(
    "policy,count,expected,nominal,budget",
    [
        ("none", 1, "pass", "pass", "pass"),
        ("ack", 1, "fail", "pass", "fail"),
        ("ack", 2, "inconclusive", "inconclusive", "inconclusive"),
    ],
    ids=["complete-cohort", "budget-discrepancy", "missing-acquisition"],
)
def test_terminal_c3_verdict_uses_signed_retained_members(
    authority_files, native_library, monkeypatch, policy, count, expected, nominal, budget
):
    data_dir, directory, key = authority_files
    if expected == "fail":
        monkeypatch.setattr(
            authority_fixture, "_documents", lambda scope: _documents(scope, discrepancy=True)
        )

    async def acquire(host):
        pair = Pair(host, native_library)
        await pair.connect()
        bridge = asyncio.create_task(pair.bridge())
        try:
            spec = MatrixRequest(
                catalog_id="MODEL-01",
                groups=["C3"],
                directions=["A_TO_B"],
                repetitions=1,
                messages_per_case=count,
                subset_sizes=[64],
            )
            case = next(row for row in compile_matrix(spec)["cases"] if row["policy"] == policy)
            case_ids = [case["id"]]
            plan = compile_matrix(spec, case_ids=case_ids)
            revision, declaration = publish(host, plan, case, spec)
            started = await host.start_procedure_matrix(
                spec, expected_plan_sha256=plan["sha256"], case_ids=case_ids
            )
            async with asyncio.timeout(25):
                await host.procedures.task
            return host.procedures.get(started["id"]), declaration, revision
        finally:
            bridge.cancel()
            await asyncio.gather(bridge, return_exceptions=True)

    def publish(host, plan, case, spec):
        revision, declaration = authority_fixture._provision(
            directory, data_dir, plan, case, spec, host.physical
        )
        signed = authority_fixture._signed_selector(key, 1, revision)
        authority_fixture._write_selector(directory, signed)
        return revision, declaration

    with TestClient(create_app(data_dir)) as client:
        run, declaration, revision = client.portal.call(acquire, client.app.state.host)
        [case] = run["cases"]
        assert run["status"] == case["status"] == "completed"
        assert run["assessment"] == case["assessment"] == expected
        assert not run["full_procedure_passed"]
        assert case["cleanup_verified"]
        assert len(set(case["run_ids"])) == count
        report = case["measurements"]["trusted_host_timing"]
        assert report["outcome"] == expected
        assert report["requested_members"] == count
        assert report["verified_members"] == 1
        assert not report["hardware_qualified"]
        assertions = {row["code"]: row["outcome"] for row in case["assertions"]}
        assert assertions["matched_message_evidence_and_budget_containment"] == "pass"
        assert assertions["matched_host_nominal_agreement"] == nominal
        assert assertions["matched_host_expanded_budget_containment"] == budget
        assert assertions["matched_whole_transaction_comparison"] == expected
        child_id = case["run_ids"][0]
        radio = client.app.state.host.radio
        child = radio.get(child_id)
        assert not child["hardware_qualified"]
        provider = client.app.state.model_host_timing_provider
        receipt = provider.load_acquisition(run["id"], case["id"], child_id)
        assert receipt.declaration_id == declaration
        assert report["member_receipts"] == [
            {
                "child_run_id": child_id,
                "session_id": child["session_id"],
                "wire_sha256": _sha(radio.content(child_id, "wire").read_bytes()),
                "declaration_sha256": receipt.declaration_sha256,
            }
        ]
        assert _sha((directory / f"revision-{revision}.json").read_bytes()) == revision
        assert child["accounting"]["data_retries"] == 0
        assert child["accounting"]["ack_transmissions"] == int(policy == "ack")

    for source in directory.glob("*.json"):
        source.unlink()
    path = f"/api/procedures/runs/{run['id']}"
    params = {"case_id": case["id"]}
    with TestClient(create_app(data_dir)) as client:
        view = client.get(f"{path}/model-timing-evidence", params=params)
        assert view.status_code == 200, view.text
        saved = view.json()
        assert saved["terminal_assessment"] == report
        assert saved["members"][0]["session_id"] == child["session_id"]
        if count == 2:
            assert saved["members"][1]["whole"] is None
        export = client.get(f"{path}/export/zip", params=params)
        assert export.status_code == 200, export.text
        with zipfile.ZipFile(io.BytesIO(export.content)) as archive:
            name = f"case-evidence/{case['id']}/host-timing-comparison.json"
            raw = archive.read(name)
            assert json.loads(raw) == saved
            assert json.loads(archive.read("manifest.json"))["sha256"][name] == _sha(raw)
            assert json.loads(archive.read("procedure.json"))["cases"] == [case]
