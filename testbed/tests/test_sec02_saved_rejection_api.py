"""Verify saved SEC-02 evidence through the selected-case export."""

import hashlib
import io
import json
from zipfile import ZipFile

from fastapi.testclient import TestClient
from test_sec02_saved_rejection import archived_case

from lora_testbed.app import create_app


def test_sec02_preview_plans_live_cases_and_blocks_only_on_bench_readiness(tmp_path):
    with TestClient(create_app(tmp_path)) as client:
        response = client.post(
            "/api/procedures/matrix/preview",
            json={"catalog_id": "SEC-02", "directions": ["A_TO_B"], "repetitions": 1},
        )
        assert response.status_code == 200, response.text
        plan = response.json()
        assert {case["group"] for case in plan["cases"]} == {"C1", "C2"}
        assert plan["ready_case_count"] == 0  # No nodes are connected in this fixture.
        blockers = " ".join(b for case in plan["cases"] for b in case["blockers"])
        assert blockers and "Review saved case evidence" not in blockers
        refused = client.post(
            "/api/procedures/matrix",
            json={"catalog_id": "SEC-02", "directions": ["A_TO_B"], "repetitions": 1},
        )
        assert refused.status_code in (400, 409), refused.text
        assert client.app.state.host.procedures.current is None


def test_selected_sec02_export_reconciles_only_original_saved_archives(tmp_path, monkeypatch):
    selected, archives = archived_case(group="C2", direction="B_TO_A")
    with ZipFile(io.BytesIO(selected)) as archive:
        run = json.loads(archive.read("procedure.json"))
        row = json.loads(archive.read("evidence.jsonl"))
    run.pop("export_scope")
    run.update(
        created_at="2026-12-11T22:00:00Z",
        finished_at="2026-12-11T22:00:01Z",
        mode="hardware",
        transport="physical USB serial",
        timing_basis="node clock",
    )
    [case] = run["cases"]
    route = f"/api/procedures/runs/{run['id']}"
    endpoint = f"{route}/export/zip"
    review_endpoint = f"{route}/sec02-saved-rejection"
    name = f"case-evidence/{case['id']}/sec02-saved-rejection.json"

    with TestClient(create_app(tmp_path)) as client:
        host = client.app.state.host
        host.procedures.save(run)
        host.procedures.append(run["id"], case["id"], row["document"])
        monkeypatch.setattr(host.radio, "export", archives.__getitem__)
        review = client.get(review_endpoint, params={"case_id": case["id"]})
        assert review.status_code == 200, review.text
        assert client.get(review_endpoint, params={"case_id": "unrelated"}).status_code == 404

        response = client.get(endpoint, params={"case_id": case["id"]})
        assert response.status_code == 200, response.text
        with ZipFile(io.BytesIO(response.content)) as archive:
            raw = archive.read(name)
            report = json.loads(raw)
            assert report == review.json()
            assert report["outcome"] == "pass"
            assert report["hardware_qualified"] is False
            assert set(report["archives"]) == {"before", "fault", "after"}
            assert "procedure_archive_sha256" not in report
            assert "procedure_manifest_sha256" not in report
            assert all("manifest_sha256" in receipt for receipt in report["archives"].values())
            manifest = json.loads(archive.read("manifest.json"))
            assert manifest["sha256"][name] == hashlib.sha256(raw).hexdigest()
            assert report["procedure_members_sha256"] == {
                member: hashlib.sha256(archive.read(member)).hexdigest()
                for member in ("procedure.json", "evidence.jsonl")
            }

        del archives[row["document"]["children"]["fault"]]
        review = client.get(review_endpoint, params={"case_id": case["id"]})
        assert review.json()["outcome"] == "inconclusive"
        response = client.get(endpoint, params={"case_id": case["id"]})
        assert response.status_code == 200, response.text
        with ZipFile(io.BytesIO(response.content)) as archive:
            assert json.loads(archive.read(name))["outcome"] == "inconclusive"
            assert json.loads(archive.read("procedure.json"))["cases"][0]["assessment"] == "pass"

        host.procedures.append(run["id"], case["id"], ["malformed historic ledger entry"])
        review = client.get(review_endpoint, params={"case_id": case["id"]})
        assert review.status_code == 200
        assert review.json()["outcome"] == "inconclusive"
        response = client.get(endpoint, params={"case_id": case["id"]})
        assert response.status_code == 200
        with ZipFile(io.BytesIO(response.content)) as archive:
            assert json.loads(archive.read(name)) == review.json()
