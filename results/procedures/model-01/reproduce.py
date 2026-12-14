"""Execute the checkout's canonical offline MODEL-01 C1 procedure."""
import asyncio
import csv
import hashlib
import io
import json
import platform
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

from lora_testbed import model_numeric_campaign as numerical
from lora_testbed.host import Host


def read_archive(bundle):
    with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
        assert archive.testzip() is None
        manifest = json.loads(archive.read("manifest.json"))["sha256"]
        assert set(manifest) == (set(archive.namelist()) - {"manifest.json"})
        for name, digest in manifest.items():
            assert hashlib.sha256(archive.read(name)).hexdigest() == digest, name
        plans = {case["id"]: case for case in json.loads(archive.read("procedure.json"))["cases"]}
        rows = []
        for line in archive.read("evidence.jsonl").splitlines():
            evidence = json.loads(line)
            document = evidence["document"]
            case_id = evidence["case_id"]
            case = plans[case_id]
            row = {
                "case_id": case_id,
                "spreading_factor": case["radio"]["spreading_factor"],
                "bandwidth_hz": case["radio"]["bandwidth_hz"],
                "coding_rate_denominator": case["radio"]["coding_rate_denominator"],
                "message_bytes": case["message_bytes"],
                "frame_bytes": case["expected_frame_bytes"],
                "security": case["security"],
                **document["model_comparison"],
            }
            row["signed_residual_us"] = row["calculated_airtime_us"] - row["reference_airtime_us"]
            rows.append(row)

    return manifest, rows


async def run(output):
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="loralab-model-c1-") as store:
        host = Host(Path(store))
        try:
            readiness = numerical.preflight(host.procedures, host.radio)
            assert readiness["ready"] and readiness["required_nodes"] == 0
            assert readiness["roles"] == []
            assert not readiness["hardware_validated"]
            request = numerical.matrix_request()
            expected = readiness["procedure_plan_sha256"]
            started = await host.start_procedure_matrix(request, expected_plan_sha256=expected)
            async with asyncio.timeout(30):
                await host.procedures.task
            record = host.procedures.get(started["id"])
            result = numerical.child_projection(record, expected)
            assert record["physical_bindings"] == {} and record["transport"] == "no device"
            assert host.radio.task is None
            bundle = host.procedures.bundle(record)
        finally:
            await host.close()

    manifest, rows = read_archive(bundle)
    assert len(rows) == readiness["planned_vectors"] == 90
    assert len({row["case_id"] for row in rows}) == 90
    residual = max(abs(row["signed_residual_us"]) for row in rows)
    ldro_mismatches = sum(row["reference_ldro"] != row["calculated_ldro"] for row in rows)
    worksheet_values = sorted(row["worksheet_airtime_us"] for row in rows if row["worksheet_airtime_us"] is not None)
    (output / "model-01-c1-evidence.zip").write_bytes(bundle)
    with (output / "model-01-c1-vectors.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)
    summary = {
        "repository_commit": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
        "python_version": platform.python_version(),
        "platform": platform.platform(),
        "procedure_id": record["id"],
        "request": request.model_dump(mode="json"),
        "execution_status": record["status"],
        "evidence_provenance": "software_only_original_numerical_vectors",
        "assessment": result,
        "maximum_absolute_residual_us": residual,
        "ldro_mismatches": ldro_mismatches,
        "worksheet_values_us": worksheet_values,
        "bundle_sha256": hashlib.sha256(bundle).hexdigest(),
        "verified_bundle_members": manifest,
    }
    (output / "model-01-c1-summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    assert residual == ldro_mismatches == 0
    assert worksheet_values == [199936, 343296, 7872512]
    assert result["assessment"] == "pass" and result["verified_vectors"] == 90
    assert not result["hardware_validated"] and not result["full_procedure_passed"]
    print(f"{result['verified_vectors']} vectors passed; max residual {residual} us; archive {summary['bundle_sha256']}")


if __name__ == "__main__":
    asyncio.run(run(Path(sys.argv[1])))
