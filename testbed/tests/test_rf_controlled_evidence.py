"""Verify immutable, scope-bound RF declarations through the ordinary saved-run API."""

import asyncio
import hashlib
import io
import json
from copy import deepcopy
from datetime import datetime, timedelta
from uuid import uuid4
from zipfile import ZipFile

import pytest
from httpx import ASGITransport, AsyncClient
from test_multi_fragment_radio import Pair
from test_node_control_native import native_library as native_library

from lora_testbed import rf_controlled_evidence
from lora_testbed.app import create_app
from lora_testbed.campaign_plans import digest

CHANGES = dict.fromkeys(("placement", "environment", "antenna", "supply", "control"), "unchanged")


POWER_BOARD = {
    "mapping_status": "confirmed",
    "supported_driver_dbm": [2, 5, 8, 11, 14, 17, 20],
    "mapping_basis": "Fixture documented radio route",
}
POWER = {
    "board_a": POWER_BOARD,
    "board_b": POWER_BOARD,
    "fixture": "Isolated fixture record",
    "antennas": "Fixture connector registration",
    "placement": "Fixture ident",
    "supply": "Fixture reference supply",
    "pa_or_switch_controls": "Fixture path reference",
    "receiver_operating_range": "Fixture receive range reference",
    "receiver_saturation": "observed_unsaturated",
    "receiver_basis": "Synthetic operator statement in an isolated fixture",
}


@pytest.mark.parametrize(
    ("catalog", "case_count"), [("RF-01", 8), ("RF-02", 5), ("RF-03", 6), ("RF-04", 9)]
)
def test_rf_controlled_revisions_bind_real_saved_controls_and_reopened_zip(
    tmp_path, native_library, monkeypatch, catalog, case_count
):
    async def scenario():
        app = create_app(tmp_path)
        async with app.router.lifespan_context(app):
            host = app.state.host
            pair = Pair(host, native_library)
            await pair.connect()
            bridge = asyncio.create_task(pair.bridge())
            try:
                async with AsyncClient(
                    transport=ASGITransport(app=app), base_url="http://127.0.0.1"
                ) as api:
                    request = {
                        "catalog_id": catalog,
                        "directions": ["A_TO_B", "B_TO_A"],
                        "messages_per_case": 1,
                        "repetitions": 1,
                        "rf_security": "none",
                    }

                    async def start(payload):
                        reply = await api.post("/api/procedures/matrix", json=payload)
                        reply.raise_for_status()
                        identity = reply.json()["id"]
                        async with asyncio.timeout(50):
                            await host.procedures.task
                        return host.procedures.get(identity)

                    initial = await start(request)
                    original_id = initial["id"]
                    assert (
                        initial["assessment"] == "pass" and len(initial["cases"]) == 2 * case_count
                    )
                    scope_case = next(
                        row
                        for row in initial["cases"]
                        if row["direction"] == "B_TO_A" and row["group"] == "C3"
                    )
                    first = next(
                        row
                        for row in initial["cases"]
                        if row["direction"] == "B_TO_A" and row["group"] == "C1"
                    )
                    other = next(
                        row
                        for row in initial["cases"]
                        if row["direction"] == "A_TO_B" and row["group"] == "C3"
                    )
                    case_id = scope_case["id"]
                    path = f"/api/procedures/runs/{original_id}"
                    control_path = path + "/rf-controlled-evidence"
                    params = {"case_id": case_id}

                    async def view(case=case_id):
                        result = await api.get(control_path, params={"case_id": case})
                        result.raise_for_status()
                        return result.json()

                    async def pack(scoped):
                        row = await api.get(path + "/export/zip", params=params if scoped else {})
                        row.raise_for_status()
                        assert (
                            row.headers["x-content-sha256"]
                            == hashlib.sha256(row.content).hexdigest()
                        )
                        with ZipFile(io.BytesIO(row.content)) as archive:
                            manifest = json.loads(archive.read("manifest.json"))
                            contents = {name: archive.read(name) for name in manifest["sha256"]}
                        assert {
                            name: hashlib.sha256(value).hexdigest()
                            for name, value in contents.items()
                        } == manifest["sha256"]
                        return contents

                    state = await view()
                    assert (
                        state["availability"] == "missing" and state["latest_record_sha256"] is None
                    )
                    assert state["scope_sha256"] == digest(state["scope"])
                    scope = state["scope"]
                    assert scope["settings_match_status"] == "matched"
                    assert scope["before"]["case_sha256"] == digest(first)
                    assert scope["after"]["child_run_ids"] == scope_case["run_ids"]
                    assert scope["roles"] == {"sender": "B", "receiver": "A"}
                    if catalog == "RF-01":
                        assert "catalog_id" not in scope and "factor" not in scope
                    else:
                        factor, baseline = {
                            "RF-02": ("bandwidth_hz", 125000),
                            "RF-03": ("coding_rate_denominator", 5),
                            "RF-04": ("tx_power_dbm", 2),
                        }[catalog]
                        assert scope["catalog_id"] == catalog and scope["factor"] == factor
                        assert scope["after"]["requested_settings"][factor] == baseline
                        settings = scope["after"]["observed_readbacks"][0]["applied_settings"]
                        assert all(row["radio"][factor] == baseline for row in settings.values())
                        if catalog in ("RF-03", "RF-04"):
                            assert scope["acquisition"]["created_at"] == initial["created_at"]
                            assert scope["acquisition"]["finished_at"] == initial["finished_at"]
                        else:
                            assert "acquisition" not in scope
                    nop = {
                        "expected_scope_sha256": state["scope_sha256"],
                        "operator_label": "Fixture reviewer",
                        "declaration": "stable",
                        "changes": CHANGES,
                    }
                    if catalog == "RF-04":
                        power = scope["power"]
                        assert power["status"] == "matched", power
                        assert power["after_control_idle"]["status"] == "observed"
                        assert power["runtime_receiver_saturation"] == "unavailable"
                        assert power["calibrated_radiated_power_dbm"] is None
                        [first_power, *varied, after_power] = power["cases"]
                        assert (
                            first_power["applied_driver_dbm"]
                            == after_power["applied_driver_dbm"]
                            == {"A": 2, "B": 2}
                        )
                        assert {row["applied_driver_dbm"]["B"] for row in varied} == {
                            2,
                            5,
                            8,
                            11,
                            14,
                            17,
                            20,
                        }
                        assert all(row["applied_driver_dbm"]["A"] == 2 for row in varied)
                        reverse = (await view(other["id"]))["scope"]["power"]
                        assert reverse["status"] == "matched"
                        assert {
                            row["applied_driver_dbm"]["A"] for row in reverse["cases"][1:-1]
                        } == {2, 5, 8, 11, 14, 17, 20}
                        assert all(row["applied_driver_dbm"]["B"] == 2 for row in reverse["cases"])
                        for observation in (
                            {},
                            {"rf04_observation": POWER | {"receiver_basis": None}},
                            {
                                "rf04_observation": POWER
                                | {"receiver_saturation": "suspected_saturation"}
                            },
                            {
                                "rf04_observation": POWER
                                | {"board_b": POWER_BOARD | {"supported_driver_dbm": [2]}}
                            },
                        ):
                            rejected = await api.post(
                                control_path, params=params, json=nop | observation
                            )
                            assert rejected.status_code == 400
                        nop["rf04_observation"] = POWER
                    orig_scoped = await pack(True)
                    orig_whole = await pack(False)
                    filename = f"case-evidence/{case_id}/rf-controlled-evidence.json"
                    assert (
                        json.loads(orig_scoped[filename])
                        == json.loads(orig_whole[filename])
                        == state
                    )
                    assert (
                        await api.get(control_path, params={"case_id": first["id"]})
                    ).status_code == 404
                    bad = await api.post(
                        control_path, params=params, json=nop | {"expected_scope_sha256": "0" * 64}
                    )
                    assert bad.status_code == 409
                    missing_details = await api.post(
                        control_path, params=params, json=nop | {"declaration": "material_change"}
                    )
                    assert missing_details.status_code == 400
                    initial_write = await api.post(control_path, params=params, json=nop)
                    assert initial_write.status_code == 201
                    state = initial_write.json()
                    [stable] = state["revisions"]
                    assert stable["record_sha256"] == digest(
                        {k: v for k, v in stable.items() if k != "record_sha256"}
                    )
                    assert stable["controlled_rerun"]["status"] == "not_required"
                    assert not stable["hardware_qualified"]
                    assert (await view(other["id"]))["availability"] == "missing"
                    assert (
                        await api.post(control_path, params=params, json=nop)
                    ).status_code == 409
                    change = nop | {
                        "previous_record_sha256": stable["record_sha256"],
                        "declaration": "material_change",
                        "reason_code": "observed_change",
                        "note": "Fixture statement: supply setting changed",
                        "changes": CHANGES | {"supply": "changed"},
                    }
                    result = await api.post(control_path, params=params, json=change)
                    result.raise_for_status()
                    missing = result.json()["revisions"][1]
                    assert missing["controlled_rerun"]["status"] == "missing"
                    finish = change | {"previous_record_sha256": missing["record_sha256"]}
                    if catalog == "RF-04":
                        finish["rf04_rerun_observation"] = POWER
                    denied = await api.post(
                        control_path, params=params, json=finish | {"rerun_id": original_id}
                    )
                    assert denied.status_code == 400 and len((await view())["revisions"]) == 2
                    second = await start(request | {"directions": ["B_TO_A"]})
                    bad_run = deepcopy(second)
                    if catalog == "RF-01":
                        bad_run["cases"][-1]["data_source_seed"] += 1
                    else:
                        bad_run["cases"][-1]["message_count"] += 1
                    host.procedures.save(bad_run)
                    rejected = await api.post(
                        control_path, params=params, json=finish | {"rerun_id": second["id"]}
                    )
                    assert rejected.status_code == 400
                    if catalog != "RF-01":
                        for invalid in (
                            {"catalog_id": "RF-01"},
                            {
                                "request": second["request"]
                                | {"seed": second["request"]["seed"] + 1}
                            },
                            {"cases": second["cases"][:-1]},
                            {"cases": [row | {"repetition": 2} for row in second["cases"]]},
                            {"cases": [row | {"direction": "A_TO_B"} for row in second["cases"]]},
                        ):
                            host.procedures.save(second | invalid)
                            rejected = await api.post(
                                control_path,
                                params=params,
                                json=finish | {"rerun_id": second["id"]},
                            )
                            assert rejected.status_code == 400
                        bad_run = deepcopy(second)
                        [entry] = bad_run["cases"][2]["measurements"]["readback_cohort"]["cohorts"]
                        entry["applied_context"]["applied_settings"]["A"]["radio"][factor] = 1
                        entry["id"] = digest(entry["applied_context"])
                        host.procedures.save(bad_run)
                        rejected = await api.post(
                            control_path, params=params, json=finish | {"rerun_id": second["id"]}
                        )
                        assert rejected.status_code == 400
                    host.procedures.save(second)
                    if catalog == "RF-03":
                        evidence_rows = host.procedures.evidence
                        # A foreign receipt cannot become an acquisition by changing parent dates.
                        with monkeypatch.context() as ledger:

                            def wrong_time(run_id, **kwargs):
                                rows = evidence_rows(run_id, **kwargs)
                                if run_id != second["id"]:
                                    return rows
                                return [
                                    row | {"received_at": initial["finished_at"]} for row in rows
                                ]

                            ledger.setattr(host.procedures, "evidence", wrong_time)
                            response = await api.post(
                                control_path,
                                params=params,
                                json=finish | {"rerun_id": second["id"]},
                            )
                            assert response.status_code == 400
                        assert len((await view())["revisions"]) == 2

                        # Shift only the fixture wall-clock frame for the same complete saved block.
                        delta = timedelta(days=1)

                        def shift(at):
                            return (datetime.fromisoformat(at) + delta).isoformat()

                        next_day = second | {
                            field: shift(second[field]) for field in ("created_at", "finished_at")
                        }

                        def next_day_rows(run_id, **kwargs):
                            rows = evidence_rows(run_id, **kwargs)
                            if run_id != second["id"]:
                                return rows
                            return [
                                row | {"received_at": shift(row["received_at"])} for row in rows
                            ]

                        crossed = rf_controlled_evidence._match_rerun(
                            initial, scope_case, next_day, next_day_rows
                        )
                        assert crossed["status"] == "verified"
                        assert crossed["acquisition"]["created_at"] == next_day["created_at"]
                    if catalog == "RF-04":
                        rejected = await api.post(
                            control_path,
                            params=params,
                            json=finish
                            | {"rerun_id": second["id"], "rf04_rerun_observation": None},
                        )
                        assert rejected.status_code == 400
                        bad_run = deepcopy(second)
                        altered = bad_run["cases"][2]["measurements"]["power_setting"]
                        altered["declared_board_front_ends"]["B"]["board_reference_sha256"] = (
                            "0" * 64
                        )
                        host.procedures.save(bad_run)
                        rejected = await api.post(
                            control_path, params=params, json=finish | {"rerun_id": second["id"]}
                        )
                        assert rejected.status_code == 400
                        host.procedures.save(second)
                    found = await api.post(
                        control_path, params=params, json=finish | {"rerun_id": second["id"]}
                    )
                    found.raise_for_status()
                    evidence = found.json()
                    assert evidence == await view() and len(evidence["revisions"]) == 3
                    last = evidence["revisions"][-1]
                    assert last["previous_record_sha256"] == missing["record_sha256"]
                    assert (
                        last["controlled_rerun"]["before_case"]["case_id"]
                        == second["cases"][0]["id"]
                    )
                    assert (
                        last["controlled_rerun"]["after_case"]["case_id"]
                        == second["cases"][-1]["id"]
                    )
                    assert last["controlled_rerun"]["status"] == "verified"
                    if catalog == "RF-04":
                        assert last["declaration"]["rf04_rerun_observation"] == POWER
                        assert (
                            last["controlled_rerun"]["power"]["after_control_idle"]["status"]
                            == "observed"
                        )
                        assert (
                            last["controlled_rerun"]["power"]["calibrated_radiated_power_dbm"]
                            is None
                        )
                    _verify_formal_revision_capacity(tmp_path, monkeypatch, catalog, last)
                    scoped = await pack(True)
                    whole = await pack(False)
                    assert scoped[filename] == whole[filename]
                    assert json.loads(scoped[filename]) == evidence
                    assert all(
                        scoped[key] == data for key, data in orig_scoped.items() if key != filename
                    )
                    assert all(
                        whole[key] == data for key, data in orig_whole.items() if key != filename
                    )
                    assert host.procedures.get(original_id) == initial
            finally:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)

        rebuilt = create_app(tmp_path)
        async with rebuilt.router.lifespan_context(rebuilt):
            async with AsyncClient(
                transport=ASGITransport(app=rebuilt), base_url="http://127.0.0.1"
            ) as api:
                reply = await api.get(control_path, params=params)
                assert reply.json() == evidence
                directory = tmp_path / "private_rf_controlled_evidence"
                [file] = directory.glob("*/03.json")
                corrupt = json.loads(file.read_text())
                corrupt["declaration"]["operator_label"] = "Altered"
                file.write_text(json.dumps(corrupt))
                reply = await api.get(control_path, params=params)
                assert reply.json()["availability"] == "unavailable"
                assert len(reply.json()["revisions"]) == 2
                retry = await api.post(control_path, params=params, json=finish)
                assert retry.status_code == 409
                archive = await api.get(path + "/export/zip", params=params)
                archive.raise_for_status()
                with ZipFile(io.BytesIO(archive.content)) as zipped:
                    assert json.loads(zipped.read(filename))["availability"] == "unavailable"

    asyncio.run(scenario())


@pytest.mark.parametrize("catalog", ["RF-01", "RF-04"])
def test_selected_after_only_accepts_inconclusive_but_not_stable(tmp_path, native_library, catalog):
    async def scenario():
        app = create_app(tmp_path)
        async with app.router.lifespan_context(app):
            host = app.state.host
            pair = Pair(host, native_library)
            await pair.connect()
            bridge = asyncio.create_task(pair.bridge())
            try:
                async with AsyncClient(
                    transport=ASGITransport(app=app), base_url="http://127.0.0.1"
                ) as api:
                    start = await api.post(
                        "/api/procedures/matrix",
                        json={
                            "catalog_id": catalog,
                            "directions": ["A_TO_B"],
                            "groups": ["C3"],
                            "messages_per_case": 1,
                            "repetitions": 1,
                            "rf_security": "none",
                        },
                    )
                    start.raise_for_status()
                    run_id = start.json()["id"]
                    async with asyncio.timeout(15):
                        await host.procedures.task
                    [case] = host.procedures.get(run_id)["cases"]
                    url = f"/api/procedures/runs/{run_id}/rf-controlled-evidence"
                    params = {"case_id": case["id"]}
                    state = (await api.get(url, params=params)).json()
                    assert state["scope"]["before"] is None
                    assert state["scope"]["settings_match_status"] == "unavailable"
                    body = {
                        "expected_scope_sha256": state["scope_sha256"],
                        "operator_label": "Fixture",
                        "declaration": "stable",
                        "changes": CHANGES,
                    }
                    assert (await api.post(url, params=params, json=body)).status_code == 400
                    update = await api.post(
                        url,
                        params=params,
                        json=body
                        | {
                            "declaration": "inconclusive",
                            "reason_code": "missing_comparison",
                            "note": "Only C3 selected. No baseline comparison is available.",
                        },
                    )
                    update.raise_for_status()
                    [record] = update.json()["revisions"]
                    assert record["controlled_rerun"]["status"] == "unresolved"
                    if catalog == "RF-04":
                        assert record["scope"]["power"]["status"] == "unavailable"
                        assert record["declaration"]["rf04_observation"] is None
                        assert record["declaration"]["rf04_rerun_observation"] is None
            finally:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)

    asyncio.run(scenario())


def _verify_formal_revision_capacity(root, monkeypatch, catalog, native_revision):
    # Expand only the link lists of verified Native receipt shapes. This is a storage check.
    per_control = 100 if catalog == "RF-01" else 200

    def expand(record):
        record["child_run_ids"] = [str(uuid4()) for _ in range(per_control)]

    scope = deepcopy(native_revision["scope"])
    verified = deepcopy(native_revision["controlled_rerun"])
    for control in (
        scope["before"],
        scope["after"],
        verified["before_case"],
        verified["after_case"],
    ):
        expand(control)
    rerun = {"id": verified["procedure_id"]}
    long_text = "🙂" * 160
    boards = POWER_BOARD | {"mapping_basis": long_text}
    full_power = {
        name: long_text if isinstance(value, str) and name != "receiver_saturation" else value
        for name, value in POWER.items()
    } | {"board_a": boards, "board_b": boards}
    declaration = rf_controlled_evidence.Declaration(
        expected_scope_sha256=digest(scope),
        operator_label="🙂" * 80,
        declaration="material_change",
        changes=CHANGES | {"placement": "changed"},
        reason_code="observed_change",
        note="🙂" * 500,
        rerun_id=rerun["id"],
        **(
            {"rf04_observation": full_power, "rf04_rerun_observation": full_power}
            if catalog == "RF-04"
            else {}
        ),
    )
    fixture = root / "capacity-only"
    with monkeypatch.context() as storage:
        storage.setattr(rf_controlled_evidence, "scope_for", lambda run, case: scope)
        storage.setattr(rf_controlled_evidence, "_match_rerun", lambda *args: verified)
        result = rf_controlled_evidence.save(
            fixture, {"catalog_id": catalog}, {}, declaration, rerun
        )
        assert result == rf_controlled_evidence.view(fixture, {"catalog_id": catalog}, {})
    [receipt] = result["revisions"]
    assert receipt["scope"] == scope and receipt["controlled_rerun"] == verified
    [file] = fixture.glob("private_rf_controlled_evidence/*/01.json")
    assert 16_384 < file.stat().st_size < rf_controlled_evidence._record_limit(scope)
    if catalog == "RF-04":
        assert file.stat().st_size > rf_controlled_evidence.MAX_RECORD_BYTES
