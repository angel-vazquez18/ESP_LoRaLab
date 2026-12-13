"""Exercise reference planning, isolated execution and recorded comparison scope."""

import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from test_node_control_native import native_library as native_library
from test_voice_workflows import AudioPair

from lora_testbed import sustained_voice, voice_matrix
from lora_testbed.app import create_app
from lora_testbed.audio import inspect_wav, pcm_wav, save_wav
from lora_testbed.experiments_v2 import ldro_enabled
from lora_testbed.host import Host
from lora_testbed.integration_matrices import MatrixRequest, compile_matrix
from lora_testbed.voice_runs import VoiceRunRequest, VoiceRuns


def add_reference(host, directory, sample_count):
    content = pcm_wav(b"\x00\x08" * sample_count, sample_count)
    reference = inspect_wav(content, "fixture.wav")
    save_wav(directory, reference, content)
    host.store.save_reference(reference)
    return reference["id"]


def test_voice_plan_retains_reference_identity_direction_and_operator_cases():
    references = [str(uuid4()) for _ in range(3)]
    spec = MatrixRequest(catalog_id="VOICE-02", voice_reference_ids=references)
    plan = compile_matrix(spec)
    assert plan["full_plan"] and plan["case_count"] == 36
    assert {case["reference_id"] for case in plan["cases"] if case["group"] == "C1"} == set(
        references
    )
    prompts = [case for case in plan["cases"] if case["group"] == "C2"]
    assert len(prompts) == 18 and all(
        case["driver"] == "voice_microphone_review" for case in prompts
    )
    assert all(case["comparison_bytes"] == [1200, 64] for case in plan["cases"])


def test_formal_voice_profiles_preserve_the_fixed_rate_producer_bounds():
    reference = str(uuid4())
    clip = compile_matrix(
        MatrixRequest(catalog_id="VOICE-02", repetitions=1, voice_reference_ids=[reference])
    )
    for case in clip["cases"]:
        request = voice_matrix.request_for(case)
        assert request.radio.tx_power_dbm == 14 and request.timeout_ms == 120000
        assert request.include_comparisons
        assert request.source == ("reference" if case["group"] == "C1" else "microphone")
    sustained = compile_matrix(
        MatrixRequest(catalog_id="VOICE-03", repetitions=1, voice_reference_ids=[reference])
    )
    for case in sustained["cases"]:
        request = sustained_voice.request_for(case)
        assert request.radio.tx_power_dbm == 14 and request.timeout_ms == 90000
        assert case["producer_duration_ms"] == 60000 and case["drain_cap_ms"] == 30000
        assert case["queue_max_bytes"] == 4800 and request.link.model_dump() == case["link"]
    assert VoiceRunRequest(source="microphone").radio.tx_power_dbm == 2


def test_sustained_saved_profile_requires_exact_fixed_rate_child_and_readback():
    plan = compile_matrix(MatrixRequest(catalog_id="VOICE-03", voice_reference_ids=[str(uuid4())]))
    case = plan["cases"][0]
    request = sustained_voice.request_for(case)
    child = VoiceRuns.radio_request(request, str(uuid4()), 24000, "a" * 64)
    run_id = str(uuid4())
    voice = {"request": request.model_dump(), "radio_run_id": run_id}
    radio = {
        "id": run_id,
        "plan": child.plan().model_dump(),
        "applied_settings": {
            role: {
                "radio": {**child.radio.model_dump(), "ldro_enabled": ldro_enabled(child.radio)},
                "link": child.link.model_dump(),
            }
            for role in "AB"
        },
    }
    profile_without_archive = sustained_voice.observed_profile(case, voice, radio)
    assert profile_without_archive["checks"]["case_and_readback"]
    assert not profile_without_archive["matched"]
    assert "saved_source_and_receiver_archive" in profile_without_archive["unavailable"]
    radio["applied_settings"]["B"]["radio"]["tx_power_dbm"] = 2
    profile = sustained_voice.observed_profile(case, voice, radio)
    assert not profile["checks"]["case_and_readback"]
    assert not profile["matched"] and profile["applied"]["B"]["radio"]["tx_power_dbm"] == 2
    assert not sustained_voice.observed_profile(case, voice, None)["matched"]


def test_reference_matrix_preserves_independent_comparisons_and_unchecked_listening(
    native_library,
    tmp_path,
):
    async def scenario():
        host = Host(tmp_path)
        pair = AudioPair(host, native_library)
        bridge = None
        try:
            await pair.connect()
            good_id = add_reference(host, tmp_path, 24000)
            wrong_id = add_reference(host, tmp_path, 8000)
            wrong_scope = MatrixRequest(
                catalog_id="VOICE-02",
                groups=["C1"],
                voice_reference_ids=[wrong_id],
                directions=["A_TO_B"],
                repetitions=1,
            )
            preview = host.procedures.matrix_preview(wrong_scope, host.radio, host.voice)
            assert not preview["ready_case_count"]
            assert any("24,000 samples" in text for text in preview["cases"][0]["blockers"])
            spec = MatrixRequest(
                catalog_id="VOICE-02",
                voice_reference_ids=[good_id],
                directions=["A_TO_B"],
                repetitions=1,
            )
            bridge = asyncio.create_task(pair.bridge())
            started = await host.start_procedure_matrix(spec)
            async with asyncio.timeout(40):
                await host.procedures.task
            saved = host.procedures.get(started["id"])
            assert saved["status"] == "completed", saved
            reference, *prompts = saved["cases"]
            assert reference["assessment"] == "pass", reference
            assert all(prompt["status"] == "blocked" for prompt in prompts)
            result = reference["measurements"]
            assert result["reference_id"] == good_id
            assert result["physical_listening"] == "pending" and not saved["hardware_validated"]
            assert all(value["matched"] for value in result["comparison_matches"].values())
            evidence = [
                item["document"]["voice_comparison"]
                for item in host.procedures.all_evidence(saved["id"])
                if "voice_comparison" in item["document"]
            ]
            [report] = evidence
            assert report["physical_listening"]["heard"] == "not_checked"
            assert not report["one_way_latency"]["valid"]
            assert (
                report["artifacts"]["encoded"]["sha256"]
                == report["artifacts"]["recovered"]["sha256"]
            )
            archived = host.voice.get(reference["voice_run_id"])
            assert archived["cleanup"]["confirmed"]
            inspected = host.voice.inspect(archived["id"])
            verified = voice_matrix.summarize(inspected, radio=host.radio, audio=host.audio)
            assert verified["checked_transfer_and_playback"], verified["case_trace"]
            trace = verified["case_trace"]
            assert trace["transport_provenance_verified"]
            transported = trace["links"]["encoded_voice"]
            assert transported["counts"] == {
                "originals": 8,
                "observed_attempts": 8,
                "accepted_fragments": 8,
                "delivered_messages": 1,
                "useful_bytes": 1200,
            }
            assert transported["data_attempt_frame_lengths"] == [216] * 7 + [136]
            assert transported["sender_transfer_window"]["duration_us"] > 0
            assert transported["host_transaction_ns"] > 0
            assert trace["stage_memory"]["receiver_decode"]["snapshots"]["scope"] == (
                "platform_heap_snapshots_not_peak"
            )
            assert trace["stage_memory"]["encode"]["snapshots"] is None
            assert trace["continuous_memory_trace"]["samples"] is None
            assert trace["calibrated_one_way_us"] is trace["physical_acoustic_delay_us"] is None
            assert voice_matrix.verified_listening(host.voice, inspected)[0] is None

            matched_id = archived["comparisons"]["equal_encoded_bytes"]["radio_run_id"]
            matched = host.radio.get(matched_id)
            mismatched = deepcopy(matched)
            mismatched["physical_bindings"]["B"]["connection_id"] = "other-connection"
            host.radio.save(mismatched)
            report = voice_matrix.summarize(
                host.voice.inspect(archived["id"]), radio=host.radio, audio=host.audio
            )
            rejected = report["case_trace"]["links"]["equal_encoded_bytes"]
            assert not report["checked_transfer_and_playback"]
            assert rejected["status"] == "unavailable" and "device binding" in rejected["reason"]
            assert report["case_trace"]["links"]["encoded_voice"]["status"] == "verified"
            unrelated = deepcopy(matched)
            unrelated["created_at"] = "2020-01-01T00:00:00+00:00"
            host.radio.save(unrelated)
            report = voice_matrix.summarize(
                host.voice.inspect(archived["id"]), radio=host.radio, audio=host.audio
            )
            assert (
                "owned voice job window"
                in report["case_trace"]["links"]["equal_encoded_bytes"]["reason"]
            )
            host.radio.save(matched)

            wire = host.radio.content(matched_id, "wire")
            original_wire = wire.read_bytes()
            wire.write_bytes(original_wire + b"altered")
            report = voice_matrix.summarize(
                host.voice.inspect(archived["id"]), radio=host.radio, audio=host.audio
            )
            assert not report["case_trace"]["transport_provenance_verified"]
            assert "integrity" in report["case_trace"]["links"]["equal_encoded_bytes"]["reason"]
            wire.write_bytes(original_wire)

            playback = host.audio.get(archived["jobs"]["playback"])
            playback["identity"]["boot_id"] = "receiver:other-boot"
            host.audio.save(playback)
            inspected = host.voice.inspect(archived["id"])
            [stage] = [row for row in inspected["stages"] if row["name"] == "playback"]
            assert stage["status"] == "unavailable"
            assert not voice_matrix.summarize(inspected)["checked_transfer_and_playback"]
            assert not host.busy
        finally:
            if bridge:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("direction", ["A_TO_B", "B_TO_A"])
def test_saved_microphone_voice_reviews_original_content_and_receiver_listening(
    native_library, tmp_path, direction
):
    async def scenario():
        app = create_app(tmp_path)
        async with app.router.lifespan_context(app):
            host = app.state.host
            pair = AudioPair(host, native_library)
            await pair.connect()
            bridge = asyncio.create_task(pair.bridge())

            async def acquisition(request):
                accepted = await host.start_voice(request)
                async with asyncio.timeout(35):
                    await host.voice.task
                record = host.voice.get(accepted["id"])
                assert record["status"] == "completed" and record["cleanup"]["confirmed"], record
                return record

            try:
                live = await acquisition(
                    voice_matrix.request_for({"group": "C2", "direction": direction})
                )
                lower_power = (
                    await acquisition(VoiceRunRequest(source="microphone", direction=direction))
                    if direction == "A_TO_B"
                    else None
                )
            finally:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            for node in host.physical.values():
                await node.close()
            args = {
                "catalog_id": "VOICE-02",
                "groups": ["C2"],
                "directions": [direction],
                "repetitions": 1,
            }
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://127.0.0.1"
            ) as ui:
                path = "/api/procedures/matrix"
                missing = (await ui.post(f"{path}/preview", json=args)).json()
                assert missing["case_count"] == 3 and missing["ready_case_count"] == 0
                args["voice_microphone_evidence"] = [
                    {
                        "direction": direction,
                        "utterance": 1,
                        "repetition": 1,
                        "voice_run_id": live["id"],
                    }
                ]
                other_direction = "B_TO_A" if direction == "A_TO_B" else "A_TO_B"
                wrong = await ui.post(
                    f"{path}/preview",
                    json={
                        **args,
                        "directions": [other_direction],
                        "voice_microphone_evidence": [
                            {
                                **args["voice_microphone_evidence"][0],
                                "direction": other_direction,
                            }
                        ],
                    },
                )
                assert wrong.json()["ready_case_count"] == 0

                async def review():
                    accepted = await ui.post(path, json=args)
                    assert accepted.status_code == 202, accepted.json()
                    async with asyncio.timeout(5):
                        await host.procedures.task
                    saved = host.procedures.get(accepted.json()["id"])
                    assert not saved["hardware_validated"] and not saved["physical_bindings"]
                    [case] = [row for row in saved["cases"] if row["status"] != "blocked"]
                    return case

                unchecked = await review()
                assert unchecked["assessment"] == "inconclusive", unchecked
                assert "listening" in unchecked["reason"]
                recorded = await ui.post(
                    f"/api/voice/runs/{live['id']}/listening",
                    json={
                        "heard": "heard",
                        "notes": "Isolated fixture",
                    },
                )
                assert recorded.status_code == 200
                case = await review()
                assert case["assessment"] == "pass" and case["cleanup_verified"], case
                result = case["measurements"]
                profile = result["procedure_profile"]
                assert profile["matched"] and profile["requested"]["max_duration_ms"] == 120000
                assert all(
                    child["applied"][role]["radio"]["tx_power_dbm"] == 14
                    for child in profile["children"].values()
                    for role in "AB"
                )
                if lower_power:
                    observed = await ui.post(
                        f"/api/voice/runs/{lower_power['id']}/listening", json={"heard": "heard"}
                    )
                    observed.raise_for_status()
                    args["voice_microphone_evidence"][0]["voice_run_id"] = lower_power["id"]
                    lower_review = await review()
                    args["voice_microphone_evidence"][0]["voice_run_id"] = live["id"]
                    assert lower_review["assessment"] == "inconclusive"
                    assert "declared procedure radio profile" in lower_review["reason"]
                    archived = lower_review["measurements"]
                    assert (
                        archived["checked_transfer"]
                        and not archived["procedure_profile"]["matched"]
                    )
                    assert archived["physical_listening"]["heard"] == "heard"
                    assert archived["procedure_profile"]["requested"]["radio"]["tx_power_dbm"] == 2
                assert result["voice_link"]["verified_delivered_bytes"] == 1200
                assert result["case_trace"]["transport_provenance_verified"]
                assert result["case_trace"]["physical_acoustic_delay_us"] is None
                assert (
                    voice_matrix.verified_listening(host.voice, host.voice.inspect(live["id"]))[0][
                        "heard"
                    ]
                    == "heard"
                )
                assert result["source_capture_id"] == live["jobs"]["source_audio"]
                assert len(set(case["run_ids"])) == 3
                for basis, size in (("equal_encoded_bytes", 1200), ("standard_64_bytes", 64)):
                    comparison = result["comparisons"][basis]["measurements"]
                    assert comparison["verified_delivered_bytes"] == size
                assert not result["one_way_latency"]["valid"]
                assert len((await ui.get(result["encoded_artifact"])).content) == 1200
                assert (await ui.get(result["decoded_wav"])).content[:4] == b"RIFF"
                playback_id = live["jobs"]["playback"]
                decode_id = live["jobs"]["decode"]
                playback = host.audio.get(playback_id)
                decode = host.audio.get(decode_id)
                switched = deepcopy(playback)
                switched["physical_binding"]["connection_id"] = "different-enrollment"
                host.audio.save(switched)
                observation, reason = voice_matrix.verified_listening(
                    host.voice, host.voice.inspect(live["id"])
                )
                assert observation is None and "saved voice connection" in reason
                host.audio.save(playback)
                broken_manifest = deepcopy(playback)
                broken_manifest["source_manifest"]["sha256"] = "f" * 64
                host.audio.save(broken_manifest)
                response = await ui.get(f"/api/voice/runs/{live['id']}/inspection")
                response.raise_for_status()
                view = response.json()
                [stage] = [row for row in view["stages"] if row["name"] == "playback"]
                assert stage["status"] == "unavailable"
                assert view["record"]["listening"] == playback["listening"]
                bad_playback = await review()
                assert host.audio.get(playback_id) == broken_manifest
                assert host.voice.get(live["id"])["listening"] == playback["listening"]
                host.audio.save(playback)

                stale_child = deepcopy(playback)
                stale_child["listening"]["recorded_at"] = None
                host.audio.save(stale_child)
                bad_playback_listening = await review()
                assert host.audio.get(playback_id) == stale_child
                host.audio.save(playback)

                stale_decoder = deepcopy(decode)
                [observation] = stale_decoder["playback_observations"]
                observation["listening"]["heard"] = "not_checked"
                host.audio.save(stale_decoder)
                bad_decoder_listening = await review()
                assert host.audio.get(decode_id) == stale_decoder
                host.audio.save(decode)

                assert bad_playback["assessment"] == "inconclusive", bad_playback
                assert "manifest" in bad_playback["reason"]
                assert bad_playback["run_ids"] == case["run_ids"]
                assert bad_playback["measurements"]["historical_listening"] == playback["listening"]
                for unbound in (bad_playback_listening, bad_decoder_listening):
                    assert unbound["assessment"] == "inconclusive", unbound
                    assert "listening" in unbound["reason"]
                    assert unbound["measurements"]["listening"]["heard"] == "not_checked"
                    assert unbound["measurements"]["historical_listening"] == playback["listening"]

                not_heard = await ui.post(
                    f"/api/voice/runs/{live['id']}/listening", json={"heard": "not_heard"}
                )
                not_heard.raise_for_status()
                assert (await review())["assessment"] == "fail"
                host.radio.content(live["radio_run_id"], "recovered").write_bytes(b"damaged")
                rejected = await review()
                assert (
                    rejected["assessment"] == "inconclusive" and "incomplete" in rejected["reason"]
                )

    asyncio.run(scenario())
