"""Verify numerical campaign dispatch with the shared procedure engine offline."""

import asyncio
import hashlib
import io
import json
import zipfile
from copy import deepcopy

import pytest

from lora_testbed import model_numeric_campaign as numerical
from lora_testbed.host import Host


@pytest.mark.parametrize("unexpected", ({"phase": "C2"}, {"kind": "procedure"}, {"roles": ["A"]}))
def test_typed_numerical_intent_rejects_physical_or_other_phase_inputs(unexpected):
    with pytest.raises(ValueError):
        numerical.ModelNumericCase.model_validate({"kind": "model_numeric", **unexpected})


def test_campaign_numerical_projection_uses_real_matrix_and_hash_verified_evidence(tmp_path):
    async def scenario():
        host = Host(tmp_path)
        try:
            intent = numerical.ModelNumericCase(kind="model_numeric")
            assert intent.model_dump() == {"kind": "model_numeric"}
            readiness = numerical.preflight(host.procedures, host.radio)
            assert readiness["ready"] and not readiness["blockers"]
            assert readiness["required_nodes"] == 0 and readiness["roles"] == []
            assert readiness["planned_vectors"] == 90
            assert not readiness["hardware_validated"]
            expected = readiness["procedure_plan_sha256"]
            started = await host.start_procedure_matrix(
                numerical.matrix_request(), expected_plan_sha256=expected
            )
            async with asyncio.timeout(10):
                await host.procedures.task
            record = host.procedures.get(started["id"])
            result = numerical.child_projection(record, expected)
            assert result["assessment"] == "pass" and result["phase"] == "C1"
            assert result["verified_vectors"] == result["planned_vectors"] == 90
            assert result["failed_vectors"] == result["unresolved_vectors"] == 0
            assert not result["hardware_validated"] and not result["full_procedure_passed"]
            assert record["physical_bindings"] == {} and record["transport"] == "no device"
            assert host.radio.task is None

            with zipfile.ZipFile(io.BytesIO(host.procedures.bundle(record))) as archive:
                manifest = json.loads(archive.read("manifest.json"))["sha256"]
                for name, digest in manifest.items():
                    assert hashlib.sha256(archive.read(name)).hexdigest() == digest
                lines = [json.loads(row) for row in archive.read("evidence.jsonl").splitlines()]
                measured = [row["document"]["model_comparison"] for row in lines]
                assert len(measured) == 90
                worksheet = {
                    row["worksheet_airtime_us"]
                    for row in measured
                    if row["worksheet_airtime_us"] is not None
                }
                assert worksheet == {199936, 343296, 7872512}
                assert all(
                    row["reference_airtime_us"] == row["calculated_airtime_us"]
                    and row["reference_ldro"] == row["calculated_ldro"]
                    for row in measured
                )

            wrong = deepcopy(record)
            wrong["cases"][0]["run_ids"] = ["not-a-numerical-child"]
            with pytest.raises(ValueError, match="exact numerical MODEL-01 C1"):
                numerical.child_projection(wrong, expected)

            with pytest.raises(ValueError, match="exact numerical MODEL-01 C1"):
                numerical.child_projection(record, "0" * 64)

            discrepancy = deepcopy(record)
            discrepancy["cases"][0]["assessment"] = "fail"
            discrepancy["cases"][0]["measurements"]["passed"] = False
            projection = numerical.child_projection(discrepancy, expected)
            assert projection["assessment"] == "fail"
            assert projection["failed_vectors"] == 1

            partial = deepcopy(record)
            partial["cases"][0]["status"] = "interrupted"
            projection = numerical.child_projection(partial, expected)
            assert projection["assessment"] == "inconclusive"
            assert projection["unresolved_vectors"] == 1
        finally:
            await host.close()

    asyncio.run(scenario())
