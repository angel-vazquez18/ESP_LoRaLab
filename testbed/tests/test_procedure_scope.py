"""Descoped procedures stay visible but every execution entry point refuses them."""

from uuid import uuid4

from fastapi.testclient import TestClient

from lora_testbed.app import create_app
from lora_testbed.catalog import DESCOPED


def test_time02_is_visible_descoped_and_refused_everywhere(tmp_path):
    reason = DESCOPED["TIME-02"]
    with TestClient(create_app(tmp_path)) as client:
        catalog = {row["id"]: row for row in client.get("/api/state").json()["catalog"]}
        assert len(catalog) == 23
        assert catalog["TIME-02"]["descoped"] and catalog["TIME-02"]["descope_reason"] == reason
        assert not catalog["TIME-01"]["descoped"]
        body = {"catalog_id": "TIME-02", "directions": ["A_TO_B"], "repetitions": 1}
        plan = client.post("/api/procedures/matrix/preview", json=body).json()
        assert plan["cases"] and plan["ready_case_count"] == 0
        assert all(case["blockers"] == [reason] for case in plan["cases"])
        refused = client.post("/api/procedures/matrix", json=body)
        assert refused.status_code == 400 and refused.json()["detail"] == reason
        recovery = client.post(
            f"/api/procedures/time-02/reset/{uuid4()}/recover",
            json={"case_id": "TIME-02-001-C5", "if01_run_id": str(uuid4())},
        )
        assert recovery.status_code == 400 and recovery.json()["detail"] == reason
        assert client.app.state.host.procedures.current is None
