"""Verify exact VOICE-03 selected-case evidence through the public ZIP route."""

import asyncio
import io
import json
from hashlib import sha256
from uuid import uuid4
from zipfile import ZipFile

import pytest
from httpx import ASGITransport, AsyncClient
from test_node_control_native import native_library as native_library
from test_sustained_voice import SourcePair
from test_time02_acquisition import fixed_window_capture
from test_voice_receiver_window import pin_verified_epoch, verified_epoch

from lora_testbed.app import create_app
from lora_testbed.audio import inspect_wav, pcm_wav, save_wav
from lora_testbed.experiments_v2 import Radio
from lora_testbed.sustained_voice import retain_receiver_window
from lora_testbed.time02_acquisition import MAX_ARCHIVE_BYTES


def unpack(content, manifest_name):
    with ZipFile(io.BytesIO(content)) as archive:
        manifest = json.loads(archive.read(manifest_name))
        hashes = manifest["sha256"] if manifest_name == "manifest.json" else manifest
        assert set(archive.namelist()) == {*hashes, manifest_name}
        members = {name: archive.read(name) for name in hashes}
        assert {name: sha256(data).hexdigest() for name, data in members.items()} == hashes
    return members, manifest


@pytest.mark.parametrize("direction", ["A_TO_B", "B_TO_A"])
def test_sustained_voice_selected_exports_bind_original_trace_and_radio(
    tmp_path, native_library, monkeypatch, direction
):
    async def scenario():
        app = create_app(tmp_path)
        async with app.router.lifespan_context(app):
            host = app.state.host
            pair = SourcePair(host, native_library)
            await pair.connect(direction[0])
            pair.profile = Radio(bandwidth_hz=500000, spreading_factor=7)
            bridge = asyncio.create_task(pair.bridge())
            try:
                wav = pcm_wav(b"\x00\x08" * 24000, 24000)
                reference = inspect_wav(wav, "fixture-source.wav")
                save_wav(tmp_path, reference, wav)
                host.store.save_reference(reference)
                async with AsyncClient(
                    transport=ASGITransport(app=app), base_url="http://127.0.0.1"
                ) as api:
                    reply = await api.post(
                        "/api/procedures/matrix",
                        json={
                            "catalog_id": "VOICE-03",
                            "groups": ["C1"],
                            "directions": [direction],
                            "voice_reference_ids": [reference["id"]],
                            "repetitions": 1,
                        },
                    )
                    reply.raise_for_status()
                    run_id = reply.json()["id"]
                    async with asyncio.timeout(65):
                        await host.procedures.task
                    run = host.procedures.get(run_id)
                    [case] = run["cases"]
                    assert case["cleanup_verified"] and case["assessment"] == "pass", case
                    assert not run["hardware_validated"]
                    voice = host.voice.get(case["voice_run_id"])
                    radio_id = voice["radio_run_id"]
                    raw = host.observations.get(case["measurements"]["id"])
                    source = raw["evidence"]["source"]
                    zip_url = f"/api/procedures/runs/{run_id}/export/zip"
                    params = {"case_id": case["id"]}
                    opted_in = {**params, "include_voice03_raw": "true"}
                    prefix = f"case-evidence/{case['id']}/"
                    index_name = prefix + "fixed-source-index.json"
                    observer_name = prefix + "source-queue-observer.json"
                    consumer_name = prefix + "sender-consumer-evidence.json"
                    radio_name = prefix + f"radio/{radio_id}.zip"

                    async def export(query=None):
                        result = await api.get(zip_url, params=query)
                        result.raise_for_status()
                        assert (
                            result.headers["x-content-sha256"] == sha256(result.content).hexdigest()
                        )
                        return unpack(result.content, "manifest.json")

                    whole, manifest = await export()
                    assert "scope" not in manifest
                    assert [name for name in whole if name.startswith(prefix)] == [index_name]
                    whole_index = json.loads(whole[index_name])
                    assert whole_index["availability"] == "indexed"
                    assert whole_index["radio_run_id"] == radio_id
                    assert whole_index["source_assessment_id"] == raw["id"]
                    missing_receipt = "missing_trusted_receiver_window_receipt"
                    window_ineligibility = {
                        "assessment_eligible": False,
                        "assessment_ineligibility_reason": missing_receipt,
                    }
                    unretained_window = {
                        "availability": "unavailable",
                        **window_ineligibility,
                        "calibration_provenance": {
                            "source": None,
                            "expected_archive_sha256": None,
                            "archive_verified": False,
                        },
                    }
                    assert whole_index["calibrated_receiver_window"] == unretained_window
                    assert b"archive_b64" not in whole["evidence.jsonl"]
                    assert (
                        await api.get(zip_url, params={"include_voice03_raw": "true"})
                    ).status_code == 400
                    assert (
                        await api.get(zip_url.replace("/zip", "/jsonl"), params=opted_in)
                    ).status_code == 400

                    selected, manifest = await export(params)
                    assert manifest["scope"]["case_id"] == case["id"]
                    assert radio_name not in selected
                    selected_index = json.loads(selected[index_name])
                    observer_bytes = selected[observer_name]
                    observer = json.loads(observer_bytes)
                    assert selected_index["availability"] == "available"
                    assert selected_index["calibrated_receiver_window"] == unretained_window
                    assert (
                        selected_index["source_queue"]["sha256"]
                        == sha256(observer_bytes).hexdigest()
                    )
                    assert observer["source_evidence_sha256"] == raw["evidence_sha256"]
                    consumer = json.loads(selected[consumer_name])
                    assert consumer["procedure_id"] == run_id and consumer["case_id"] == case["id"]
                    assert consumer["source_evidence_sha256"] == observer["source_evidence_sha256"]
                    assert consumer["radio_run_id"] == radio_id
                    assert (
                        selected_index["sender_consumer"]["sha256"]
                        == sha256(selected[consumer_name]).hexdigest()
                    )
                    expected_consumer = case["measurements"]["radio_profile"]["source_trace"][
                        "sender_consumer"
                    ]
                    assert consumer["evidence"] == expected_consumer
                    assert consumer["evidence"]["underflow"]["observed_count"] is None
                    assert b"archive_b64" not in selected[consumer_name]
                    assert observer["assessment_document_sha256"] == raw["document_sha256"]
                    assert (
                        observer["frames"] == source["frames"] and len(observer["frames"]) == 3000
                    )
                    assert observer["queue_samples"] == source["queue_samples"]
                    assert "delivery" not in observer and b"reference_b64" not in observer_bytes

                    selected_raw, _ = await export(opted_in)
                    index = json.loads(selected_raw[index_name])
                    assert index["availability"] == "available", index
                    assert index["calibrated_receiver_window"] == unretained_window
                    assert (
                        index["radio_archive"]["sha256"]
                        == sha256(selected_raw[radio_name]).hexdigest()
                    )
                    assert selected_raw[observer_name] == observer_bytes
                    assert selected_raw[consumer_name] == selected[consumer_name]
                    assert selected_raw["procedure.json"] == selected["procedure.json"]
                    nested, hashes = unpack(selected_raw[radio_name], "sha256.json")
                    assert json.loads(nested["run.json"])["id"] == radio_id
                    assert json.loads(nested["fixed-source-assessment.json"]) == raw
                    assert (
                        hashes[f"{radio_id}.recovered.bin"] == source["delivery"]["archive_sha256"]
                    )
                    assert (
                        hashes[f"{radio_id}.source.bin"]
                        == host.radio.get(radio_id)["saved_files"]["source"]["sha256"]
                    )
                    assert hashes[f"{radio_id}.ndjson"] == host.radio.get(radio_id)["wire_sha256"]

                    # The RF acquisitions are native fixtures. Use synthetic sealed calibration
                    # evidence to exercise the mounted, read-only review without a live instrument.
                    radio = host.radio.get(radio_id)
                    acquisition = fixed_window_capture(
                        radio, offset_a=0, offset_b=0, step_b=100_000, count=1100
                    )
                    original_sha = sha256(acquisition).hexdigest()
                    review_path = f"/api/procedures/runs/{run_id}/voice-delivery-window"
                    review_query = params | {"expected_archive_sha256": original_sha}

                    async def review(data=acquisition, query=review_query):
                        response = await api.post(review_path, params=query, content=data)
                        response.raise_for_status()
                        assert response.headers["cache-control"] == "no-store"
                        assert (
                            response.headers["x-content-sha256"]
                            == sha256(response.content).hexdigest()
                        )
                        return response

                    def assert_offline(report, expected_sha, *, archive_verified):
                        assert {
                            key: report[key] for key in window_ineligibility
                        } == window_ineligibility
                        assert report["calibration_provenance"] == {
                            "source": "operator_supplied_archive",
                            "expected_archive_sha256": expected_sha,
                            "archive_verified": archive_verified,
                        }
                        assert not report["hardware_validated"]
                        assert report["receiver_underflow"] is None
                        assert report["receiver_queue_occupancy"] is None

                    review_response = await review()
                    report = json.loads(review_response.content)
                    assert report["availability"] == "available", report["reason"]
                    assert report["procedure_id"] == run_id and report["case_id"] == case["id"]
                    assert report["archive_sha256"] == original_sha
                    assert report["radio_run_id"] == radio_id
                    assert_offline(report, original_sha, archive_verified=True)
                    assert report["delivery"]["assessment_duration_us"] == 57_000_000
                    assert report["delivery"]["eventual_verified_messages"] == 20
                    assert (
                        report["delivery"]["messages_lower"] <= report["delivery"]["messages_upper"]
                    )
                    assert (await review()).content == review_response.content
                    wrong_pin = (
                        await review(query=params | {"expected_archive_sha256": "0" * 64})
                    ).json()
                    assert wrong_pin["availability"] == "unavailable"
                    assert wrong_pin["reason"] == "invalid_or_unpinned_saved_acquisition"
                    assert wrong_pin["delivery"] is None
                    assert_offline(wrong_pin, "0" * 64, archive_verified=False)
                    malformed = b'{"format":"malformed"}'
                    malformed_sha = sha256(malformed).hexdigest()
                    rejected = (
                        await review(malformed, params | {"expected_archive_sha256": malformed_sha})
                    ).json()
                    assert rejected["availability"] == "unavailable"
                    assert rejected["delivery"] is None
                    assert_offline(rejected, malformed_sha, archive_verified=False)
                    foreign = fixed_window_capture(radio | {"session_id": "0000000000001000"})
                    foreign_sha = sha256(foreign).hexdigest()
                    wrong_session = (
                        await review(
                            data=foreign,
                            query=params | {"expected_archive_sha256": foreign_sha},
                        )
                    ).json()
                    assert wrong_session["availability"] == "unavailable"
                    assert wrong_session["reason"] == "run_session_or_configuration_changed"
                    assert wrong_session["delivery"] is None
                    assert_offline(wrong_session, foreign_sha, archive_verified=True)
                    expired = fixed_window_capture(
                        radio, offset_a=0, offset_b=0, step_b=100_000, count=40
                    )
                    expired_sha = sha256(expired).hexdigest()
                    expired_report = (
                        await review(expired, params | {"expected_archive_sha256": expired_sha})
                    ).json()
                    assert expired_report["availability"] == "unavailable"
                    assert expired_report["reason"] == "calibration_expired"
                    assert expired_report["delivery"] is None
                    assert_offline(expired_report, expired_sha, archive_verified=True)
                    assert (
                        await api.post(review_path, params=params, content=acquisition)
                    ).status_code == 422
                    wrong_case = await api.post(
                        review_path,
                        params=review_query | {"case_id": "unowned-VOICE-03"},
                        content=acquisition,
                    )
                    assert wrong_case.status_code == 404
                    oversized = await api.post(
                        review_path, params=review_query, content=b"x" * (MAX_ARCHIVE_BYTES + 1)
                    )
                    assert oversized.status_code == 413

                    # Review is not a mutation of the ordinary case or its radio export.
                    after_review, _ = await export(params)
                    assert after_review == selected
                    after_raw, _ = await export(opted_in)
                    _, after_radio_hashes = unpack(after_raw[radio_name], "sha256.json")
                    assert after_radio_hashes == hashes

                    with monkeypatch.context() as substitutions:
                        other = {**host.radio.get(radio_id), "id": str(uuid4())}
                        substitutions.setattr(host.radio, "get", lambda _: other)
                        blocked, _ = await export(opted_in)
                    assert set(name for name in blocked if name.startswith(prefix)) == {index_name}
                    assert json.loads(blocked[index_name])["availability"] == "unavailable"

                    wire = host.radio.content(radio_id, "wire")
                    original = wire.read_bytes()
                    try:
                        wire.write_bytes(original + b"\n")
                        partial, _ = await export(opted_in)
                    finally:
                        wire.write_bytes(original)
                    assert radio_name not in partial and partial[observer_name] == observer_bytes
                    assert json.loads(partial[index_name])["availability"] == "partial"

                    changed = {**raw, "id": str(uuid4())}
                    with monkeypatch.context() as substitutions:
                        substitutions.setattr(host.observations, "get", lambda _: changed)
                        blocked, _ = await export(params)
                    assert observer_name not in blocked and consumer_name not in blocked
                    assert json.loads(blocked[index_name])["availability"] == "unavailable"
                    try:
                        save_wav(tmp_path, reference, wav[:-2])
                        blocked, _ = await export(opted_in)
                    finally:
                        save_wav(tmp_path, reference, wav)
                    assert (
                        observer_name not in blocked
                        and consumer_name not in blocked
                        and radio_name not in blocked
                    )
                    assert json.loads(blocked[index_name])["availability"] == "unavailable"
                    assert host.procedures.get(run_id) == run

                    unretained = (await api.get(review_path, params=params)).json()
                    assert unretained["assessment_ineligibility_reason"] == missing_receipt
                    timing = case["measurements"]["radio_profile"]["source_trace"]["rf_local"]
                    owned, companion, _, pins = verified_epoch(
                        radio, through_us=timing["receiver_terminal_uptime_us"], handoff_us=4
                    )
                    with pytest.raises(ValueError, match="missing_verified_time02"):
                        retain_receiver_window(
                            run, case, host, calibration_id=pins["calibration_id"]
                        )
                    pin_verified_epoch(host, run, case, owned, companion, pins)
                    custody = {"calibration_id": pins["calibration_id"]}
                    retained = retain_receiver_window(run, case, host, **custody)
                    assert retain_receiver_window(run, case, host, **custody) == retained
                    assert retained["availability"] == "available", retained
                    assert retained["assessment_eligible"]
                    assert retained["finite_throughput_assessment"]["finding"] == "feasible"
                    assert not retained["coverage"]["continuously_calibrated"]
                    assert retained["delivery"]["rate_in_sender_window_bps"] == 3200
                    assert retained["delivery"]["eventual_verified_messages"] == 20
                    assert not retained["hardware_validated"]
                    assert (
                        retained["receiver_underflow"]
                        is retained["receiver_queue_occupancy"]
                        is None
                    )
                    assert retained["archive_sha256"] == pins["archive_sha256"]
                    assert retained["wire_association"]["wire_sha256"] == radio["wire_sha256"]

                    response = await api.get(review_path, params=params)
                    response.raise_for_status()
                    assert (
                        response.headers["x-content-sha256"] == sha256(response.content).hexdigest()
                    )
                    assert response.json() == retained
                    trust_export, _ = await export(params)
                    window_name = prefix + "calibrated-receiver-window.json"
                    assert json.loads(trust_export[window_name]) == retained
                    assert (
                        json.loads(trust_export[index_name])["calibrated_receiver_window"]
                        == retained
                    )
                    assert (
                        await review(
                            owned, params | {"expected_archive_sha256": sha256(owned).hexdigest()}
                        )
                    ).json()["assessment_eligible"] is False

                    wire = host.radio.content(radio_id, "wire")
                    original = wire.read_bytes()
                    try:
                        wire.write_bytes(original + b"\n")
                        changed = (await api.get(review_path, params=params)).json()
                    finally:
                        wire.write_bytes(original)
                    assert changed["assessment_ineligibility_reason"] == (
                        "trusted_receiver_window_custody_unverified"
                    )
                    assert changed["delivery"] is None
                    assert (await api.get(review_path, params=params)).json() == retained
            finally:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)

    asyncio.run(scenario())
