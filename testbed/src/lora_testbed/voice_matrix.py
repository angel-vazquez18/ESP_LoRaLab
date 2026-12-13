"""Plan fixed-reference and attended microphone voice comparisons."""

import json
from datetime import datetime
from hashlib import sha256
from itertools import product

from .experiments_v2 import KnownDataSpec, Link, Radio, known_data, ldro_enabled
from .packet_reassembly_evidence import assess_reassembly
from .radio_accounting import reconcile
from .voice_runs import VoiceRunRequest

GROUPS = {"VOICE-02": {"C1": "reference", "C2": "microphone"}}
EXPECTED_SAMPLES = 24000
EXPECTED_ENCODED_BYTES = 1200
PROCEDURE_DURATION_MS = KnownDataSpec().max_duration_ms


def cases(request, groups):
    microphones = {
        (row.utterance, row.direction, row.repetition): row.voice_run_id
        for row in request.voice_microphone_evidence or ()
    }
    for group in groups:
        source = GROUPS["VOICE-02"][group]
        references = request.voice_reference_ids if source == "reference" else None
        clips = references or [None] * 3
        for (ordinal, reference), direction, repetition in product(
            enumerate(clips, start=1), request.directions, range(1, request.repetitions + 1)
        ):
            yield {
                "group": group,
                "variant": f"{source}_{ordinal}",
                "repetition": repetition,
                "driver": "voice_reference" if source == "reference" else "voice_microphone_review",
                "role": direction,
                "direction": direction,
                "reference_id": reference,
                "sample_count": EXPECTED_SAMPLES,
                "message_bytes": EXPECTED_ENCODED_BYTES,
                "comparison_bytes": [EXPECTED_ENCODED_BYTES, 64],
                "requested_settings": Radio().model_dump(),
                "requested_link": Link().model_dump(),
                "requested_child_max_duration_ms": PROCEDURE_DURATION_MS,
                **(
                    {"saved_voice_id": microphones[(ordinal, direction, repetition)]}
                    if source == "microphone" and (ordinal, direction, repetition) in microphones
                    else {}
                ),
            }


def request_for(case):
    return VoiceRunRequest(
        source=GROUPS["VOICE-02"][case["group"]],
        direction=case["direction"],
        reference_id=case.get("reference_id"),
        radio=Radio(),
        link=Link(),
        timeout_ms=PROCEDURE_DURATION_MS,
    )


def blockers(voice, case):
    if case["driver"] == "voice_microphone_review":
        if not (identifier := case.get("saved_voice_id")):
            return ["Attach a saved microphone-origin voice run"]
        if voice is None:
            return ["Saved voice evidence is unavailable"]
        try:
            require_microphone_record(voice.get(identifier), case)
        except ValueError as exc:
            return [str(exc)]
        return []
    if not case["reference_id"]:
        return ["Select a saved three-second reference"]
    if voice is None:
        return ["Voice preflight is unavailable"]
    estimate = voice.preflight(request_for(case))
    reasons = list(estimate["blockers"])
    if estimate["sample_count"] != EXPECTED_SAMPLES:
        reasons.append("The selected reference must contain exactly 24,000 samples")
    return reasons


def _receiver_playback(view):
    record = view["record"]
    playback_id = (record.get("jobs") or {}).get("playback")
    stages = [stage for stage in view["stages"] if stage["name"] == "playback"]
    reason = "Linked receiver playback evidence is unavailable"
    if record.get("playback_completed") is True and playback_id and len(stages) == 1:
        stage = stages[0]
        provenance = stage.get("provenance") or {}
        # Inspection already verifies the operation, receiver identity and decoded artifact link.
        if stage.get("job_id") == playback_id:
            if stage.get("status") == "completed" and provenance.get("verified") is True:
                reason = None
            else:
                reason = provenance.get("reason") or reason
    return {"verified": reason is None, "job_id": playback_id, "reason": reason}


def _receiver_listening(voice, record, playback_id):
    listening = record.get("listening") or {}
    if listening.get("heard") not in ("heard", "not_heard"):
        return None, "Record the operator listening result on the voice run"
    if not isinstance(listening.get("recorded_at"), str) or not listening["recorded_at"]:
        return None, "The receiver listening record has no recorded time"
    playback = voice.audio.get(playback_id)
    decode = voice.audio.get(record["jobs"]["decode"])
    receiver_binding = (record.get("physical_bindings") or {}).get(record["receiver"])
    if not receiver_binding or any(
        child.get("physical_binding") != receiver_binding for child in (playback, decode)
    ):
        return None, "Receiver audio operations do not match the saved voice connection"
    observations = [
        entry
        for entry in decode.get("playback_observations", [])
        if entry.get("stage") == "decoded"
        and entry.get("operation_id") == playback_id
        and entry.get("artifact_id") == playback.get("artifact_id")
        and entry.get("node_result") == playback.get("node_result")
    ]
    if (
        playback.get("listening") != listening
        or len(observations) != 1
        or observations[0].get("listening") != listening
    ):
        return None, "The saved listening record does not match the linked receiver playback"
    return listening, None


def verified_listening(voice, view):
    """Return only the observation bound to verified receiver playback."""
    playback = _receiver_playback(view)
    if not playback["verified"]:
        return None, playback["reason"]
    try:
        return _receiver_listening(voice, view["record"], playback["job_id"])
    except (KeyError, TypeError, OSError, ValueError):
        return None, "The exact saved receiver playback listening evidence is unavailable"


def _applied_settings(run):
    applied = run.get("applied_settings") or {}
    return {
        role: {field: (applied.get(role) or {}).get(field) for field in ("radio", "link")}
        for role in "AB"
    }


def _procedure_profile(record, voice_link, comparisons):
    radio, link = Radio(), Link()
    expected = {
        "radio": radio.model_dump(),
        "link": link.model_dump(),
        "max_duration_ms": PROCEDURE_DURATION_MS,
    }
    expected_applied = {
        "radio": {**expected["radio"], "ldro_enabled": ldro_enabled(radio)},
        "link": expected["link"],
    }
    voice_request = record["request"]
    requested = {
        "radio": voice_request.get("radio"),
        "link": voice_request.get("link"),
        "max_duration_ms": voice_request.get("timeout_ms"),
    }
    runs = {
        "encoded_voice": voice_link,
        **{
            basis: (comparisons.get(basis) or {}).get("run") or {}
            for basis in ("equal_encoded_bytes", "standard_64_bytes")
        },
    }
    children = {}
    for basis, run in runs.items():
        plan = run.get("plan") or {}
        spec = plan.get("spec") or {}
        child_request = {
            "radio": plan.get("radio"),
            "link": plan.get("link"),
            "max_duration_ms": spec.get("max_duration_ms"),
        }
        applied = _applied_settings(run)
        children[basis] = {
            "radio_run_id": run.get("id"),
            "requested": child_request,
            "applied": applied,
            "matched": (
                child_request == expected
                and spec.get("security") == "aes128_gcm"
                and spec.get("direction") == voice_request["direction"]
                and all(settings == expected_applied for settings in applied.values())
            ),
        }
    return {
        "expected": expected,
        "requested": requested,
        "children": children,
        "matched": requested == expected and all(row["matched"] for row in children.values()),
    }


def _radio_bindings_match(record, run):
    roles = {record["sender"], record["receiver"]}
    if roles != {"A", "B"} or record.get("physical_bindings") != run.get("physical_bindings"):
        return False
    bindings = record.get("physical_bindings") or {}
    if set(bindings) != roles:
        return False
    for role, binding in bindings.items():
        if (
            binding.get("role") != role
            or not all(binding.get(key) for key in ("device_id", "boot_id", "connection_id"))
            or any(
                identity.get(role, {}).get(key) != binding[key]
                for identity in (record.get("identities") or {}, run.get("identities") or {})
                for key in ("device_id", "boot_id")
            )
        ):
            return False
    return len({binding["device_id"] for binding in bindings.values()}) == 2 and (
        run["sender"],
        run["receiver"],
    ) == (record["sender"], record["receiver"])


def _retained_radio_events(radio, run, identifier):
    if (run.get("saved_files") or {}).get("wire", {}).get("sha256") != run["wire_sha256"]:
        raise ValueError("The saved radio wire hash has no matching archived file record")
    bound = run["physical_bindings"]
    records = iter(run["events"])
    with radio.content(identifier, "wire").open("rb") as stream:
        for line in stream:
            wire = json.loads(line)
            if wire["direction"] != "node_event":
                continue
            event = wire["record"]
            role = wire["role"]
            if (
                {"role": role, **event} != next(records, None)
                or event.get("node_role") != role
                or event.get("run_id") != identifier
                or any(event.get(key) != bound[role][key] for key in ("device_id", "boot_id"))
            ):
                raise ValueError("A radio event differs from the exact wire and device binding")
    if next(records, None) is not None:
        raise ValueError("A retained radio event has no matching wire record")
    return run["events"]


def _saved_radio_trace(radio, record, basis, identifier, size, files):
    if not identifier:
        raise ValueError("The expected radio child identifier is unavailable")
    run = radio.get(identifier)
    spec = run["plan"]["spec"]
    voice = basis == "encoded_voice"
    if (
        run["id"] != identifier
        or run["status"] != "completed"
        or (run.get("cleanup") or {}).get("confirmed") is not True
        or not run.get("session_id")
        or not run.get("wire_sha256")
        or not _radio_bindings_match(record, run)
        or spec["direction"] != record["request"]["direction"]
        or spec["security"] != record["request"]["security"]
        or spec["source"] != ("encoded_source" if voice else "known_data")
        or spec["message_count"] != 1
        or spec["message_bytes"] != size
    ):
        raise ValueError(
            "Saved radio child does not match the exact voice run, workload or device binding"
        )
    parent_start, child_start, child_end, parent_end = (
        datetime.fromisoformat(owner[key])
        for owner, key in (
            (record, "created_at"),
            (run, "created_at"),
            (run, "finished_at"),
            (record, "finished_at"),
        )
    )
    if not (
        all(
            stamp.utcoffset() is not None
            for stamp in (parent_start, child_start, child_end, parent_end)
        )
        and parent_start <= child_start <= child_end <= parent_end
    ):
        raise ValueError("The saved radio child is outside the owned voice job window")
    with radio.content(identifier, "source").open("rb") as handle:
        source = handle.read(size + 1)
    with radio.content(identifier, "recovered").open("rb") as handle:
        recovered = handle.read(size + 1)
    checksum = sha256(source).hexdigest()
    if (
        len(source) != size
        or source != recovered
        or (run.get("verification") or {}).get("sha256") != checksum
        or (run.get("verification") or {}).get("bytes_equal") is not True
    ):
        raise ValueError("Exact source and recovered archives differ or cannot verify")
    if voice:
        manifests = run["readback_manifests"]
        encoded, received = files["encoded"]["manifest"], files["recovered"]["manifest"]
        if (
            manifests.get(run["sender"]) != encoded
            or manifests.get(run["receiver"]) != received
            or spec["source_artifact_id"] != encoded["artifact_id"]
            or spec["expected_sha256"] != checksum
            or any(
                manifest.get("sha256") != checksum
                or manifest.get("sample_count") != EXPECTED_SAMPLES
                or manifest.get("frame_count") != EXPECTED_SAMPLES // 160
                for manifest in (encoded, received)
            )
        ):
            raise ValueError("Encoded source and recovered fragment manifest attribution differs")
    elif source != known_data(spec["source_seed"], 1, size):
        raise ValueError("Comparison bytes differ from the independent known-data recipe")

    actual_events = _retained_radio_events(radio, run, identifier)
    result = reconcile(run, source)
    if result != run.get("accounting"):
        raise ValueError("Retained radio accounting differs from the exact bytes and events")
    # Compare the completed burst, not the host/readback interval or a cross-node time delta.
    transaction = run.get("host_transaction") or {}
    start, end, elapsed = (transaction.get(k) for k in ("start_ns", "end_ns", "elapsed_ns"))
    host_elapsed = (
        elapsed
        if all(type(value) is int for value in (start, end, elapsed))
        and end > start
        and end - start == elapsed
        else None
    )
    counts = {
        "originals": result["data_originals"],
        "observed_attempts": result["data_attempts"],
        "accepted_fragments": result["accepted_fragments"],
        "delivered_messages": result["delivered_messages"],
        "useful_bytes": result["verified_delivered_bytes"],
    }
    return {
        "status": "verified",
        "radio_run_id": identifier,
        "session_id": run["session_id"],
        "wire_sha256": run["wire_sha256"],
        "source_and_recovered_sha256": checksum,
        "counts": counts,
        "data_attempt_frame_lengths": [
            event["data"]["frame_bytes"]
            for event in actual_events
            if event["name"] == "tx.attempt" and event["role"] == run["sender"]
        ],
        "receiver_reassembly": assess_reassembly(
            run, source, recovered, encoded_source=files["encoded"] if voice else None
        ),
        "sender_transfer_window": result["sender_transfer_window"],
        "useful_goodput_bps": result["goodput_bps"],
        "host_transaction_ns": host_elapsed,
        "host_transaction_scope": transaction.get("scope") if host_elapsed is not None else None,
        "signal": run.get("signal"),
    }


def _stage_memory(view, audio):
    record = view["record"]
    source = view["stages"]
    profiles = {"sender_decode_check", "receiver_decode"}
    rows = {}
    for stage in source:
        name = stage["name"]
        observed = None
        reason = "No stage-bound memory observation was retained"
        if name in profiles and audio is not None and stage.get("job_id"):
            try:
                job = audio.get(stage["job_id"])
                role = stage["provenance"]["expected"]["role"]
                terminal = (job.get("codec_operations") or {}).get("decode") or {}
                result = terminal.get("result") or {}
                if (
                    stage["status"] == "completed"
                    and stage["provenance"]["verified"] is True
                    and job["physical_binding"] == record["physical_bindings"][role]
                    and result == stage["result"]
                    and (result.get("memory") or {}).get("scope")
                    == "platform_heap_snapshots_not_peak"
                ):
                    observed, reason = result["memory"], None
            except (KeyError, TypeError, OSError, ValueError):
                pass
        rows[name] = {"snapshots": observed, "reason": reason}
    return rows


def _case_trace(view, radio, audio):
    record = view["record"]
    comparisons = record.get("comparisons") or {}
    links = {
        "encoded_voice": (record.get("radio_run_id"), EXPECTED_ENCODED_BYTES),
        **{
            key: ((comparisons.get(key) or {}).get("radio_run_id"), size)
            for key, size in (
                ("equal_encoded_bytes", EXPECTED_ENCODED_BYTES),
                ("standard_64_bytes", 64),
            )
        },
    }
    traces = {}
    for basis, (identifier, size) in links.items():
        result = {
            "status": "unavailable",
            "radio_run_id": identifier,
            "reason": "Read-only saved radio records were not supplied",
        }
        if radio is not None:
            try:
                result = _saved_radio_trace(radio, record, basis, identifier, size, view["files"])
            except (KeyError, TypeError, OSError, ValueError) as exc:
                result["reason"] = str(exc) or "Saved radio evidence is incomplete"
        traces[basis] = result
    verified = [row for row in traces.values() if row["status"] == "verified"]
    return {
        "transport_provenance_verified": len(verified) == len(links)
        and len({row["radio_run_id"] for row in verified}) == len(links)
        and len({row["session_id"] for row in verified}) == len(links),
        "links": traces,
        "stage_memory": _stage_memory(view, audio),
        "continuous_memory_trace": {
            "samples": None,
            "reason": "No bound per-stage memory observation was retained along the voice pipeline",
        },
        "calibrated_one_way_us": None,
        "physical_acoustic_delay_us": None,
        "hardware_qualified": False,
    }


def summarize(view, *, radio=None, audio=None):
    record = view["record"]
    files = view["files"]
    voice_link = view["radio"] or {}
    comparisons = view["comparisons"]

    def byte_match(link, size):
        if not link:
            return False
        checked = link.get("verification") or {}
        return (
            link["status"] == "completed"
            and checked.get("bytes_equal")
            and checked["length_bytes"] == size
            and (link.get("accounting") or {}).get("evidence_complete")
        )

    def measurements(link):
        accounting = link["accounting"]
        return {
            "unique_original_delivery_ratio": accounting.get("unique_original_delivery_ratio"),
            "verified_delivered_bytes": accounting.get("verified_delivered_bytes"),
            "goodput_bps": accounting.get("goodput_bps"),
            "sender_transfer_window": accounting.get("sender_transfer_window"),
        }

    baselines = {}
    for basis, size in (("equal_encoded_bytes", EXPECTED_ENCODED_BYTES), ("standard_64_bytes", 64)):
        entry = comparisons.get(basis) or {}
        data = entry.get("run")
        baselines[basis] = {
            "expected_bytes": size,
            "radio_run_id": entry.get("radio_run_id"),
            "matched": bool(
                entry.get("message_bytes") == size
                and byte_match(data, size)
                and byte_match(voice_link, EXPECTED_ENCODED_BYTES)
                and _applied_settings(data) == _applied_settings(voice_link)
                and data["session_id"] != voice_link["session_id"]
                and data["plan"]["spec"]["security"] == voice_link["plan"]["spec"]["security"]
                and data["plan"]["spec"]["direction"] == voice_link["plan"]["spec"]["direction"]
            ),
        }
        if baselines[basis]["matched"]:
            baselines[basis]["measurements"] = measurements(data)
    transfer_complete = (
        record["status"] == "completed"
        and record["sample_count"] == EXPECTED_SAMPLES
        and view["encoded_integrity"]["verified"]
        and files["source"].get("length_bytes") == EXPECTED_SAMPLES * 2
        and files["decoded"].get("length_bytes") == EXPECTED_SAMPLES * 2
        and byte_match(voice_link, EXPECTED_ENCODED_BYTES)
        and all(x["matched"] for x in baselines.values())
        and len(
            {
                voice_link["session_id"],
                *(entry["run"]["session_id"] for entry in comparisons.values()),
            }
        )
        == 3
    )
    trace = _case_trace(view, radio, audio)
    if radio is not None:
        transfer_complete = transfer_complete and trace["transport_provenance_verified"]
    playback = _receiver_playback(view)
    profile = _procedure_profile(record, voice_link, comparisons)
    return {
        "checked_transfer": bool(transfer_complete),
        "checked_transfer_and_playback": bool(
            transfer_complete and playback["verified"] and profile["matched"]
        ),
        "procedure_profile": profile,
        "case_trace": trace,
        "receiver_playback": playback,
        "physical_listening": {"heard": "not_checked", "notes": "", "recorded_at": None},
        "historical_listening": record.get("listening"),
        "one_way_latency": view["one_way_latency"],
        "stages": view["stages"],
        "artifacts": files,
        "comparisons": baselines,
        "voice_link": measurements(voice_link)
        if byte_match(voice_link, EXPECTED_ENCODED_BYTES)
        else None,
    }


def require_microphone_record(record, case):
    if (
        record["status"] != "completed"
        or record["request"]["source"] != "microphone"
        or record["request"]["direction"] != case["direction"]
        or record["request"]["security"] != "aes128_gcm"
        or record["sample_count"] != EXPECTED_SAMPLES
        or not (record.get("cleanup") or {}).get("confirmed")
        or not record["jobs"].get("source_audio")
    ):
        raise ValueError("Use a complete protected microphone run in the selected direction")


def review_microphone(voice, case):
    identifier = case["saved_voice_id"]
    view = voice.inspect(identifier)
    record = view["record"]
    require_microphone_record(record, case)
    report = summarize(view, radio=voice.radio, audio=voice.audio)
    source, encoded = view["files"]["source"], view["files"]["encoded"]
    capture = voice.audio.get(record["jobs"]["source_audio"])
    if (
        not source.get("available")
        or not view["files"]["decoded"].get("available")
        or (encoded.get("manifest") or {}).get("frame_count") != 150
        or capture["action"] != "capture"
        or capture["role"] != record["sender"]
        or capture["status"] != "completed"
        or (capture.get("clip") or {}).get("pcm_sha256") != source["sha256"]
        or capture["identity"]["boot_id"] != record["identities"][record["sender"]]["boot_id"]
    ):
        raise ValueError(
            "Capture provenance, codec bytes, playback or matched data evidence is incomplete"
        )
    voice.audio.wav(capture["id"])
    playback = report["receiver_playback"]
    observation, listening_reason = verified_listening(voice, view)
    if not playback["verified"]:
        outcome, reason = "inconclusive", playback["reason"]
    elif not report["checked_transfer"]:
        outcome, reason = (
            "inconclusive",
            "Matched saved radio sessions or artifact provenance is incomplete",
        )
    elif not report["procedure_profile"]["matched"]:
        outcome = "inconclusive"
        reason = (
            "The saved voice workload or controls differ from the declared procedure radio profile"
        )
    elif source["pcm"]["near_silence"]:
        outcome, reason = "inconclusive", "The original microphone recording is near silence"
    elif observation is None:
        outcome, reason = "inconclusive", listening_reason
    elif observation["heard"] == "not_heard":
        outcome, reason = "fail", "The operator heard no receiver playback"
    else:
        outcome, reason = "pass", None
    listening = observation or report["physical_listening"]
    return {
        **report,
        "outcome": outcome,
        "reason": reason,
        "voice_run_id": identifier,
        "source_capture_id": capture["id"],
        "voice_inspection": f"/api/voice/runs/{identifier}/inspection",
        "capture_wav": f"/api/voice/runs/{identifier}/artifacts/source?as_wav=true",
        "decoded_wav": f"/api/voice/runs/{identifier}/artifacts/decoded?as_wav=true",
        "encoded_artifact": f"/api/voice/runs/{identifier}/artifacts/recovered",
        "physical_listening": listening,
        "listening": listening,
        "listening_evidence": {"verified": observation is not None, "reason": listening_reason},
        "radio_run_ids": [
            record["radio_run_id"],
            *(item["radio_run_id"] for item in report["comparisons"].values()),
        ],
    }
