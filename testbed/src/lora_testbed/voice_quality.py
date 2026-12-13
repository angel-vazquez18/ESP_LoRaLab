"""Pair listening ratings and node-local stages with saved verified voice clips."""

import hashlib
import json
from collections import Counter
from collections.abc import Callable
from datetime import datetime
from itertools import pairwise, product
from math import ceil
from statistics import median
from typing import Literal

from pydantic import Field, TypeAdapter, ValidationError, model_validator

from . import audio_contract_v2, codec_contract_v2, control_v2, rf_events_v2, run_protocol_v2, v2
from .control_v2 import UUID
from .experiments_v2 import SHA256, Link, Radio, ldro_enabled
from .live_clock import VoiceClock, VoicePhase
from .models import StrictModel
from .v2 import Identifier, unique_object

_JOB_ID = TypeAdapter(UUID)


class Rating(StrictModel):
    listener_id: Identifier
    clip_code: str = Field(pattern=r"^[a-f0-9]{16}$")
    audio_sha256: SHA256
    score: int = Field(ge=1, le=5)
    notes: str = Field(default="", max_length=1000)


Direction = Literal["A_TO_B", "B_TO_A"]


class FixedReference(StrictModel):
    reference_id: UUID
    wav_sha256: SHA256
    pcm_sha256: SHA256
    sample_count: int = Field(ge=1, le=24000)


class ReferenceCase(StrictModel):
    reference_id: UUID
    direction: Direction
    repetition: int = Field(ge=1, le=3)
    run_id: UUID

    def slot(self):
        return self.reference_id, self.direction, self.repetition


class ReferenceCoverage(StrictModel):
    study_id: Identifier
    configuration_id: Identifier
    references: list[FixedReference] = Field(min_length=3, max_length=3)
    radio: Radio
    link: Link
    cases: list[ReferenceCase] = Field(default_factory=list, max_length=18)

    @model_validator(mode="after")
    def unique_reference_cases(self):
        references = {reference.reference_id for reference in self.references}
        if len(references) != 3 or any(
            len({getattr(reference, field) for reference in self.references}) != 3
            for field in ("wav_sha256", "pcm_sha256")
        ):
            raise ValueError("Declare three distinct reference IDs and contents")
        if any(case.reference_id not in references for case in self.cases):
            raise ValueError("A case must select one of the study references")
        if len({case.slot() for case in self.cases}) != len(self.cases):
            raise ValueError("Provide at most one run per reference, direction and repetition")
        if len({case.run_id for case in self.cases}) != len(self.cases):
            raise ValueError("Use a distinct saved run for each reference case")
        return self


class Review(StrictModel):
    run_ids: list[UUID] = Field(default_factory=list, max_length=36)
    seed: int = Field(default=743, ge=0, le=2**32 - 1)
    ratings: list[Rating] = Field(default_factory=list, max_length=216)
    reference_coverage: ReferenceCoverage | None = None

    @model_validator(mode="after")
    def unique_selection(self):
        if len(set(self.run_ids)) != len(self.run_ids):
            raise ValueError("Choose distinct voice runs")
        if not self.run_ids and self.reference_coverage is None:
            raise ValueError("Choose saved voice runs or declare reference coverage")
        if len(self.selected_runs()) > 36:
            raise ValueError("Review at most 36 distinct saved voice runs")
        if len({(r.listener_id, r.clip_code) for r in self.ratings}) != len(self.ratings):
            raise ValueError("Provide one rating per listener and clip")
        return self

    def selected_runs(self):
        cases = self.reference_coverage.cases if self.reference_coverage else ()
        return list(dict.fromkeys([*self.run_ids, *(case.run_id for case in cases)]))


def stage_distributions(runs):
    groups = {}
    for run in runs:
        configuration = json.dumps(run["radio_and_link"], sort_keys=True)
        for stage in run["named_stage_timing"]:
            duration = stage.get("duration_us")
            if (
                stage["status"] != "completed"
                or stage.get("basis") != "node_monotonic_us"
                or type(duration) is not int
                or duration < 0
            ):
                continue
            group = groups.setdefault(
                (run["source"], run["direction"], stage["stage"], stage["role"], configuration),
                {
                    "source": run["source"],
                    "direction": run["direction"],
                    "stage": stage["stage"],
                    "role": stage["role"],
                    "basis": stage["basis"],
                    "radio_and_link": run["radio_and_link"],
                    "samples": [],
                },
            )
            group["samples"].append(
                {
                    "run_id": run["run_id"],
                    "duration_us": duration,
                    "device_id": stage.get("device_id"),
                    "boot_id": stage.get("boot_id"),
                }
            )
    result = []
    for group in groups.values():
        values = sorted(entry["duration_us"] for entry in group["samples"])
        result.append(
            {
                **group,
                "n": len(values),
                "minimum_us": values[0],
                "median_us": median(values),
                "p95_us": values[ceil(0.95 * len(values)) - 1],
                "maximum_us": values[-1],
            }
        )
    return result


def reference_finding(study, reference, case, view):
    record, request = view["record"], view["record"]["request"]
    uploaded = record.get("reference") or {}
    files = view["files"]
    source, decoded = files["source"], files["decoded"]
    radio = view.get("radio") or {}
    radio_spec = (radio.get("plan") or {}).get("spec") or {}
    sender, receiver = case.direction.split("_TO_")
    expected_radio, expected_link = study.radio.model_dump(), study.link.model_dump()
    expected_applied = {**expected_radio, "ldro_enabled": ldro_enabled(study.radio)}
    comparisons = {
        "run_id": (record.get("id"), case.run_id),
        "source_type": (request.get("source"), "reference"),
        "requested_reference": (request.get("reference_id"), reference.reference_id),
        "archived_reference": (uploaded.get("id"), reference.reference_id),
        "wav_sha256": (uploaded.get("sha256"), reference.wav_sha256),
        "pcm_sha256": (source.get("sha256"), reference.pcm_sha256),
        "sample_count": (record.get("sample_count"), reference.sample_count),
        "reference_size": (uploaded.get("sample_count"), reference.sample_count),
        "voice_direction": (request.get("direction"), case.direction),
        "sender": (record.get("sender"), sender),
        "receiver": (record.get("receiver"), receiver),
        "voice_security": (request.get("security"), "aes128_gcm"),
        "radio_run_id": (radio.get("id"), record.get("radio_run_id")),
        "radio_direction": (radio_spec.get("direction"), case.direction),
        "radio_security": (radio_spec.get("security"), "aes128_gcm"),
        "requested_radio": (request.get("radio"), expected_radio),
        "requested_link": (request.get("link"), expected_link),
    }
    for kind in ("encoded", "recovered"):
        manifest = files.get(kind, {}).get("manifest") or {}
        comparisons[f"{kind}_codec"] = (manifest.get("codec"), "codec2_3200_v1")
    for role in ("A", "B"):
        applied = (radio.get("applied_settings") or {}).get(role) or {}
        comparisons[f"{role}_applied_radio"] = (applied.get("radio"), expected_applied)
        comparisons[f"{role}_applied_link"] = (applied.get("link"), expected_link)
    missing = [
        name
        for name, (actual, expected) in comparisons.items()
        if actual is None or expected is None
    ]
    mismatched = [
        name
        for name, (actual, expected) in comparisons.items()
        if actual is not None and expected is not None and actual != expected
    ]
    playback = next((stage for stage in view["stages"] if stage["name"] == "playback"), {})
    playback_job = (record.get("jobs") or {}).get("playback")
    listening = record.get("listening") or {}
    latency = view.get("one_way_latency") or {}
    return {
        "missing_fields": missing,
        "mismatched_fields": mismatched,
        "actual_reference_id": uploaded.get("id"),
        "actual_direction": radio_spec.get("direction"),
        "pcm_sizes_match": (
            source.get("length_bytes") == decoded.get("length_bytes") == 2 * reference.sample_count
        ),
        "playback_command_completed": (
            record.get("playback_completed") is True
            and playback_job is not None
            and playback.get("job_id") == playback_job
            and playback.get("status") == "completed"
            and (playback.get("timing") or {}).get("role") == receiver
        ),
        "bench_heard": listening.get("heard"),
        "bench_listening_recorded": bool(listening.get("recorded_at")),
        "calibrated_one_way_available": latency.get("valid") is True
        and latency.get("value_us") is not None,
    }


def study_report(study, findings, runs, exclusions, rating_exclusions):
    cases = {case.slot(): case for case in study.cases}
    by_run = {run["run_id"]: run for run in runs}
    by_exclusion = {row["run_id"]: row["reason"] for row in exclusions}
    rows = []
    for reference, direction, repetition in product(
        study.references, ("A_TO_B", "B_TO_A"), (1, 2, 3)
    ):
        case = cases.get((reference.reference_id, direction, repetition))
        row = {
            "reference_id": reference.reference_id,
            "direction": direction,
            "repetition": repetition,
            "run_id": case.run_id if case else None,
            "bound": False,
            "calibrated_one_way_available": False,
        }
        if case is None:
            row.update(status="missing", reasons=["No saved run assigned"])
        elif case.run_id not in findings:
            row.update(status="unavailable", reasons=[by_exclusion[case.run_id]])
        else:
            row.update(findings[case.run_id])
            details = by_run.get(case.run_id)
            row["bound"] = not (row["missing_fields"] or row["mismatched_fields"])
            row["audio_verified"] = details is not None and row["pcm_sizes_match"]
            row["paired_listeners"] = details["paired_listeners"] if details else []
            needed = {
                "Saved study binding fields are missing": bool(row["missing_fields"]),
                "Verified encoded and PCM evidence is incomplete": not row["audio_verified"],
                "Receiver playback completion is unavailable": not row[
                    "playback_command_completed"
                ],
                "Receiver hearing is unconfirmed": (
                    row["bench_heard"] != "heard" or not row["bench_listening_recorded"]
                ),
                "No listener rated both clips": not row["paired_listeners"],
            }
            row["reasons"] = [reason for reason, required in needed.items() if required]
            if row["mismatched_fields"]:
                row["status"] = "mismatch"
                row["reasons"].insert(0, "Saved run identity or configuration differs")
            else:
                row["status"] = "incomplete" if row["reasons"] else "reviewed"
        rows.append(row)
    return {
        **study.model_dump(exclude={"cases"}),
        "required_case_count": len(rows),
        "bound_case_count": sum(row["bound"] for row in rows),
        "reviewed_case_count": sum(row["status"] == "reviewed" for row in rows),
        "cases": rows,
        "rating_exclusions": rating_exclusions,
    }


def review(request: Review, inspect: Callable[[str], dict]):
    clips, runs, exclusions = {}, [], []
    coverage = request.reference_coverage
    cases = {case.run_id: case for case in coverage.cases} if coverage else {}
    references = {ref.reference_id: ref for ref in coverage.references} if coverage else {}
    findings, rating_exclusions = {}, []
    for identifier in request.selected_runs():
        try:
            view = inspect(identifier)
        except ValueError as exc:
            exclusions.append({"run_id": identifier, "reason": str(exc)})
            continue
        case = cases.get(identifier)
        if case:
            findings[identifier] = reference_finding(
                coverage, references[case.reference_id], case, view
            )
        record = view["record"]
        files = view["files"]
        if (
            record["status"] != "completed"
            or not view["encoded_integrity"]["verified"]
            or not all(files[kind]["available"] for kind in ("source", "decoded"))
        ):
            exclusions.append({"run_id": identifier, "reason": "Voice or PCM evidence incomplete"})
            continue
        entry = {
            "run_id": identifier,
            "source": record["request"]["source"],
            "direction": record["request"]["direction"],
            "radio_and_link": {
                "radio": record["request"]["radio"],
                "link": record["request"]["link"],
                **(
                    {"security": record["request"]["security"]}
                    if "security" in record["request"]
                    else {}
                ),
            },
            "named_stage_timing": [
                {"stage": stage["name"], "status": stage["status"], **stage["timing"]}
                for stage in view["stages"]
            ],
            "one_way_latency": view["one_way_latency"],
            "playback_command_completed": record["playback_completed"],
            "bench_listening": record["listening"],
            "ratings": {},
        }
        for kind in ("source", "decoded"):
            code = hashlib.sha256(f"{request.seed}:{identifier}:{kind}".encode()).hexdigest()[:16]
            if code in clips:
                raise ValueError("Clip code collision; choose a different order seed")
            clips[code] = {
                "code": code,
                "run_id": identifier,
                "kind": kind,
                "sha256": files[kind]["sha256"],
                "waveform": (files[kind].get("pcm") or {}).get("waveform"),
                "wav": f"/api/voice/runs/{identifier}/artifacts/{kind}?as_wav=true",
            }
            entry["ratings"][kind] = {"clip_code": code, "ratings": [], "score_counts": {}}
        runs.append(entry)

    by_code = {stage["clip_code"]: stage for run in runs for stage in run["ratings"].values()}
    for rating in request.ratings:
        clip = clips.get(rating.clip_code)
        if clip is None or clip["sha256"] != rating.audio_sha256:
            reason = "A rating targets an unknown clip or a changed artifact hash"
            if coverage is None:
                raise ValueError(reason)
            rating_exclusions.append(
                {"clip_code": rating.clip_code, "listener_id": rating.listener_id, "reason": reason}
            )
            continue
        by_code[rating.clip_code]["ratings"].append(rating.model_dump())

    for run in runs:
        for stage in run["ratings"].values():
            stage["score_counts"] = dict(Counter(str(row["score"]) for row in stage["ratings"]))
            stage["listener_count"] = len(stage["ratings"])
        sets = [
            {rating["listener_id"] for rating in stage["ratings"]}
            for stage in run["ratings"].values()
        ]
        run["paired_listeners"] = sorted(sets[0] & sets[1])

    return {
        "policy": "voice_stage_and_listening_review_v1",
        "order_seed": request.seed,
        "hardware_validated": False,
        "presentation_order": [
            {
                "index": index,
                "code": code,
                "wav": clips[code]["wav"],
                "sha256": clips[code]["sha256"],
            }
            for index, code in enumerate(sorted(clips), 1)
        ],
        "clip_key": clips,
        "runs": runs,
        "stage_distributions": stage_distributions(runs),
        "exclusions": exclusions,
        **(
            {
                "reference_coverage": study_report(
                    coverage, findings, runs, exclusions, rating_exclusions
                )
            }
            if coverage
            else {}
        ),
        "rubric": {
            "1": "unintelligible",
            "2": "occasional words",
            "3": "meaning with effort",
            "4": "mostly clear",
            "5": "clear",
        },
    }


def _one(values, description):
    values = iter(values)
    item = next(values, None)
    if item is None or next(values, None) is not None:
        raise ValueError(f"Missing or ambiguous {description}")
    return item


def _phase_envelope(model, row, kind):
    if row.get("kind") != kind or type(row.get("v")) is not int or row["v"] != 2:
        raise ValueError("Phase wire envelope does not identify its expected version and kind")
    return model.model_validate(row)


def _clock_exchanges(lines, names, role, binding, run_id):
    """Select only the saved commands relevant to these phase markers and their replies."""
    calls, replies, requested = {}, {}, {}
    earlier_replies = set()
    command_model = control_v2.Command if role is None else run_protocol_v2.Command
    for line in lines:
        row = json.loads(line, object_pairs_hook=unique_object)
        if role is not None and row.get("role") != role:
            continue
        direction, frame = row["direction"], row["record"]
        name, identifier = frame.get("name"), frame.get("command_id")
        if direction == "host_to_node" and name in names:
            _phase_envelope(command_model, frame, "command")
            if (
                (name in calls and frame != calls[name])
                or requested.get(identifier, name) != name
                or identifier in earlier_replies
                or frame["target_boot_id"] != binding["boot_id"]
                or frame["run_id"] != run_id
            ):
                raise ValueError("Ambiguous, foreign or out-of-order phase command")
            calls[name] = frame
            requested[identifier] = name
        elif direction == "node_to_host" and isinstance(identifier, str):
            if identifier not in requested:
                earlier_replies.add(identifier)
                continue
            _phase_envelope(v2.Reply, frame, "reply")
            name = requested[identifier]
            if (
                (name in replies and frame != replies[name])
                or frame["ok"] is not True
                or frame["command_seq"] != calls[name]["command_seq"]
                or any(frame[k] != binding[k] for k in ("device_id", "boot_id"))
            ):
                raise ValueError("Ambiguous, unsuccessful or foreign phase reply")
            replies[name] = frame
    if set(calls) != names or set(replies) != names:
        raise ValueError("Required phase command or reply is missing")
    if any(a >= b for a, b in pairwise(call["command_seq"] for call in calls.values())):
        raise ValueError("Phase commands do not follow the node command sequence")
    return calls, replies


def _audio_wire_lines(audio, job):
    identifier = _JOB_ID.validate_python(job["id"], strict=True)
    with (audio.directory / f"{identifier}.ndjson").open("rb") as stream:
        raw = stream.read(1048577)
    if (
        len(raw) > 1048576
        or len(raw) != job["wire_bytes"]
        or hashlib.sha256(raw).hexdigest() != job["evidence_sha256"]
    ):
        raise ValueError("Audio wire length or SHA-256 differs")
    return raw.splitlines()


def _audio_terminal_event(lines, binding, terminal):
    observed = _phase_envelope(
        control_v2.Event,
        _one(
            (
                r["record"]
                for line in lines
                if (r := json.loads(line, object_pairs_hook=unique_object))["direction"]
                == "node_event"
                and r["record"].get("name") == "operation.result"
                and r["record"]["data"].get("operation_id") == terminal.operation_id
            ),
            "audio terminal event",
        ),
        "event",
    )
    if (
        observed.node_role != binding["role"]
        or observed.run_id is not None
        or (observed.device_id, observed.boot_id) != (binding["device_id"], binding["boot_id"])
        or observed.data != terminal.model_dump()
    ):
        raise ValueError("Audio terminal event differs from the owned operation")
    return observed


def controller_phase(audio, job, action, binding, manifest):
    """Replay one retained finite PCM operation and return its VOICE-04 endpoint."""
    name = f"audio.{action}"
    terminal = control_v2.OperationResult.model_validate(job["node_result"])
    result = terminal.result or {}
    window = audio_contract_v2.controller_window(result)
    artifact_id = manifest["artifact_id"]
    count = manifest["sample_count"]
    audio_limits = audio_contract_v2.validated_capability(
        job["identity"]["capabilities"]["resource_limits"]["audio_io"]
    )
    if (
        job["physical_binding"] != binding
        or job["role"] != binding["role"]
        or job["action"] != action
        or job["status"] != "completed"
        or (job.get("cleanup_details") or {}).get("confirmed") is not True
        or job.get("evidence_error")
        or job["audio_schema_sha256"] != audio_limits.schema_sha256
        or job["operation_id"] != terminal.operation_id
        or terminal.status != "completed"
        or result.get("kind") != name
        or window is None
        or window[0] == window[1]
        or result.get("artifact_id") != artifact_id
        or job["artifact_id"] != artifact_id
        or job["sample_count"] != count
        or result.get("sample_rate_hz") != audio_contract_v2.SAMPLE_RATE
        or result.get("samples_requested") != count
        or result.get("samples_completed") != count
        or result.get("dma_completed") is not True
        or result.get("underflows") != 0
        or result.get("overflows", 0) != 0
        or (result.get("artifact") if action == "capture" else job["source_manifest"]) != manifest
    ):
        raise ValueError("Saved audio completion does not match its PCM, action and binding")
    lines = _audio_wire_lines(audio, job)
    calls, replies = _clock_exchanges(lines, {name}, None, binding, None)
    call, reply = calls[name], replies[name]
    observed = _audio_terminal_event(lines, binding, terminal)
    arguments = {"artifact_id": artifact_id}
    if action == "capture":
        arguments["sample_count"] = count
    if (
        call["command_id"] != job["workload_command_ids"][name]
        or call["args"] != arguments
        or control_v2.AcceptedOperation.model_validate(reply["result"]).operation_id
        != terminal.operation_id
        or not _ticks(*window, observed.uptime_us)
        or not _ticks(reply["uptime_us"], window[1])
    ):
        raise ValueError("Saved controller timing differs from its accepted audio command")
    phase = VoicePhase(
        clock=VoiceClock(device_id=binding["device_id"], boot_id=binding["boot_id"]),
        operation_id=terminal.operation_id,
        artifact_sha256=manifest["sha256"],
        local_us=window[0 if action == "capture" else 1],
    )
    return phase, {
        "audio_job_id": job["id"],
        "artifact_id": artifact_id,
        "command_id": call["command_id"],
        "wire_sha256": job["evidence_sha256"],
        "event_seq": observed.event_seq,
        "terminal_uptime_us": observed.uptime_us,
        "timing_scope": result["timing_scope"],
    }


def _encode_endpoint(audio, codec, files):
    terminal = control_v2.OperationResult.model_validate(codec["codec_operations"]["encode"])
    result = codec_contract_v2.Result.model_validate(terminal.result)
    encoded = files["encoded"]["manifest"]
    if (
        terminal.status != "completed"
        or result.artifact is None
        or result.artifact.model_dump() != encoded
        or result.source_sha256 != files["source"]["sha256"]
        or result.source_artifact_id != files["source"]["manifest"]["artifact_id"]
    ):
        raise ValueError("Codec terminal differs from the verified source and encoded manifests")
    lines = _audio_wire_lines(audio, codec)
    binding = codec["physical_binding"]
    calls, replies = _clock_exchanges(lines, {"audio.encode"}, None, binding, None)
    call, reply = calls["audio.encode"], replies["audio.encode"]
    accepted = control_v2.AcceptedOperation.model_validate(reply["result"])
    if (
        call["command_id"] != codec["workload_command_ids"]["audio.encode"]
        or call["args"]
        != {"artifact_id": result.artifact_id, "source_artifact_id": result.source_artifact_id}
        or accepted.operation_id != terminal.operation_id
    ):
        raise ValueError("Codec acceptance differs from the owned transform")
    observed = _audio_terminal_event(lines, binding, terminal)
    if not _ticks(result.started_us, result.finished_us, observed.uptime_us) or not _ticks(
        reply["uptime_us"], result.finished_us
    ):
        raise ValueError("Encoder completion is outside the bound terminal event")
    return call["client_id"], {
        "name": "codec_encode_finished",
        "local_us": result.finished_us,
        "event_seq": observed.event_seq,
        "envelope_uptime_us": observed.uptime_us,
        "operation_id": terminal.operation_id,
        "command_id": call["command_id"],
        "codec_job_id": codec["id"],
        "audio_wire_sha256": codec["evidence_sha256"],
    }


def _ticks(*values):
    return all(type(v) is int and 0 <= v <= 2**53 - 1 for v in values) and all(
        a <= b for a, b in pairwise(values)
    )


def _sender_phase_events(events, sender):
    models = {
        "run.prepared": rf_events_v2.RunPrepared,
        "run.summary": rf_events_v2.Summary,
        "operation.result": rf_events_v2.OperationResult,
        "tx.attempt": rf_events_v2.Attempt,
    }
    selected = [
        _phase_envelope(
            models[event["name"]],
            {key: value for key, value in event.items() if key != "role"},
            "event",
        )
        for event in events
        if event["role"] == sender and event["name"] in models
    ]
    if any(a.event_seq >= b.event_seq or a.uptime_us > b.uptime_us for a, b in pairwise(selected)):
        raise ValueError("Ambiguous or out-of-order sender events")
    return selected


def _sender_radio_phases(service, record, run, files, owner):
    from . import voice_matrix
    from .radio_runs import MAX_WIRE_BYTES

    sender, identifier = record["sender"], record["radio_run_id"]
    binding = record["physical_bindings"][sender]
    spec, manifest = run["plan"]["spec"], files["encoded"]["manifest"]
    checksum, size = files["encoded"]["sha256"], files["encoded"]["length_bytes"]
    expected = {
        "artifact_id": manifest["artifact_id"],
        "artifact_state": "committed",
        "sha256": checksum,
        "length_bytes": size,
    }
    if (
        not voice_matrix._radio_bindings_match(record, run)
        or run["id"] != identifier
        or run["status"] != "completed"
        or run["cleanup"]["confirmed"] is not True
        or spec["source"] != "encoded_source"
        or spec["message_count"] != 1
        or spec["direction"] != f"{sender}_TO_{record['receiver']}"
        or spec["direction"] != record["request"]["direction"]
        or spec["security"] != record["request"]["security"]
        or spec["source_artifact_id"] != manifest["artifact_id"]
        or spec["expected_sha256"] != checksum
        or run["prepared"][sender] != expected
        or run["readback_manifests"][sender] != manifest
        or run["readback_manifests"][record["receiver"]] != files["recovered"]["manifest"]
        or not run["session_id"]
        or spec["message_bytes"] != size
        or files["recovered"]["sha256"] != checksum
        or files["recovered"]["length_bytes"] != size
        or run["verification"]["bytes_equal"] is not True
        or run["verification"]["sha256"] != checksum
    ):
        raise ValueError("The encoded radio child, physical binding or artifacts differ")

    requested = Radio.model_validate(record["request"]["radio"])
    modem = {**requested.model_dump(), "ldro_enabled": ldro_enabled(requested)}
    if any(
        applied.get("radio") != modem or applied.get("link") != record["request"]["link"]
        for applied in (run["applied_settings"][r] for r in ("A", "B"))
    ):
        raise ValueError("Applied modem or link differs from the voice configuration")

    wire = (run.get("saved_files") or {}).get("wire") or {}
    if (
        not run.get("wire_sha256")
        or wire.get("sha256") != run["wire_sha256"]
        or not _ticks(1, wire.get("length_bytes"), MAX_WIRE_BYTES)
        or wire["length_bytes"] != run["wire_bytes"]
    ):
        raise ValueError("Radio wire has no bounded matching archived hash and length")
    events = voice_matrix._retained_radio_events(service, run, identifier)
    sender_events = _sender_phase_events(events, sender)
    prepared = _one((ev for ev in sender_events if ev.name == "run.prepared"), "RF prepared event")
    data = prepared.data
    revision = run["applied_settings"][sender]["config_revision"]
    if data.config_revision != revision or (data.source_sha256, data.source_length_bytes) != (
        checksum,
        size,
    ):
        raise ValueError("RF prepared event differs from the applied revision or encoded bytes")
    summary_event = _one((ev for ev in sender_events if ev.name == "run.summary"), "sender summary")
    summary = summary_event.data
    attempts = [
        ev for ev in sender_events if ev.name == "tx.attempt" and ev.data.frame_type == "data"
    ]
    if not attempts:
        raise ValueError("Original DATA evidence is unavailable")
    first = attempts[0]
    tx = first.data
    identities = {(ev.data.frame_seq, ev.data.attempt_index) for ev in attempts}
    if (
        len(identities) != len(attempts)
        or tx.fragment_index != 0
        or tx.attempt_index != 1
        or tx.message_id != (data.message_id if data.message_id is not None else 1)
        or tx.status != "completed"
        or tx.tx_command_us != summary.first_tx_command_us
        or not _ticks(tx.tx_command_us, tx.tx_done_us, first.uptime_us)
        or prepared.event_seq >= first.event_seq
        or any(
            ev.data.session_id != run["session_id"]
            or ev.data.message_id != tx.message_id
            or not _ticks(tx.tx_command_us, ev.data.tx_command_us, ev.uptime_us)
            or ev.event_seq >= summary_event.event_seq
            for ev in attempts
        )
    ):
        raise ValueError("First original DATA command is unconfirmed or inconsistent")
    checksum_wire = hashlib.sha256()

    def checked_lines(stream):
        for line in stream:
            checksum_wire.update(line)
            yield line

    with service.content(identifier, "wire").open("rb") as stream:
        calls, replies = _clock_exchanges(
            checked_lines(stream),
            {"run.prepare", "run.arm", "run.start", "run.summary"},
            sender,
            binding,
            identifier,
        )
    if any(call["client_id"] != owner for call in calls.values()):
        raise ValueError("Sender phase commands belong to different claimed clients")
    if checksum_wire.hexdigest() != run["wire_sha256"]:
        raise ValueError("Radio phase commands differ from the archived wire")
    arm, start, readback = (replies[name] for name in ("run.arm", "run.start", "run.summary"))
    if (
        summary != rf_events_v2.SummaryData.model_validate(readback["result"])
        or summary != rf_events_v2.SummaryData.model_validate(run["summaries"][sender])
        or (summary.role, summary.session_id, summary.config_revision, summary.stop_reason)
        != ("sender", run["session_id"], revision, "completed")
        or summary.cleanup_errors
    ):
        raise ValueError("Sender summary differs from its same-run completed readback")
    prepare_id = run_protocol_v2.Accepted.model_validate(
        replies["run.prepare"]["result"]
    ).operation_id
    arm_metadata = run_protocol_v2.Armed.model_validate(arm["result"])
    start_metadata = run_protocol_v2.Accepted.model_validate(start["result"])
    prepared_result = _one(
        (
            ev
            for ev in sender_events
            if ev.name == "operation.result" and ev.data.operation_id == prepare_id
        ),
        "prepare operation",
    )
    start_result = _one(
        (
            ev
            for ev in sender_events
            if ev.name == "operation.result" and ev.data.operation_id == start_metadata.operation_id
        ),
        "start operation",
    )
    if (
        calls["run.prepare"]["args"]["spec"] != spec
        or prepared_result.data.result != expected
        or prepared_result.data.status != "completed"
        or start_result.data.status != "completed"
        or start_result.data.result != {"kind": "encoded_voice_tx"}
        or not prepared.event_seq < prepared_result.event_seq < first.event_seq
        or not summary_event.event_seq < start_result.event_seq
        or not _ticks(
            replies["run.prepare"]["uptime_us"],
            prepared.uptime_us,
            prepared_result.uptime_us,
            arm["uptime_us"],
        )
        or not _ticks(
            first.uptime_us, summary_event.uptime_us, start_result.uptime_us, readback["uptime_us"]
        )
    ):
        raise ValueError("RF preparation or start terminal is missing its accepted operation")
    # The reply timestamp and first TX command are separate observations during start.
    if (
        any(calls[n]["args"] != {"config_revision": revision} for n in ("run.arm", "run.start"))
        or arm_metadata.role != "sender"
        or not _ticks(arm["uptime_us"], tx.tx_command_us)
        or not _ticks(arm["uptime_us"], start["uptime_us"], start_result.uptime_us)
        or tx.tx_command_us >= arm_metadata.arm_deadline_us
    ):
        raise ValueError(
            "RF arm/start evidence differs from the applied revision or local chronology"
        )
    return [
        {
            "name": "rf_prepared_event",
            "local_us": prepared.uptime_us,
            "event_seq": prepared.event_seq,
            "config_revision": revision,
            "prepare_reply_uptime_us": replies["run.prepare"]["uptime_us"],
            "operation_id": prepare_id,
            "command_id": calls["run.prepare"]["command_id"],
        },
        {
            "name": "sender_arm_reply",
            "local_us": arm["uptime_us"],
            "command_id": calls["run.arm"]["command_id"],
        },
        {
            "name": "first_data_tx_command",
            "local_us": tx.tx_command_us,
            "tx_done_us": tx.tx_done_us,
            "event_seq": first.event_seq,
            "envelope_uptime_us": first.uptime_us,
            "frame_seq": tx.frame_seq,
            "message_id": tx.message_id,
            "fragment_index": tx.fragment_index,
            "attempt_index": tx.attempt_index,
        },
        {
            "name": "sender_start_reply",
            "local_us": start["uptime_us"],
            "command_id": calls["run.start"]["command_id"],
            "operation_id": start_metadata.operation_id,
        },
    ]


def sender_artifact_wait(voice, record, files, encode):
    """Time one finite committed-artifact handoff, retaining each sender-local phase."""
    role = record["sender"]
    timing = {
        "basis": "unavailable",
        "timing_scope": "encoded_completion_to_first_data_tx_command",
        "role": role,
        "duration_us": None,
        "started_us": None,
        "finished_us": None,
        "reason": None,
        "components_us": {},
        "phases": [],
        "device_id": None,
        "boot_id": None,
        "queue_residence_us": None,
        "queue_observation": "Per-message FIFO residence is unavailable.",
    }
    stage = {
        "name": "sender_encoded_artifact_wait",
        "job_id": record.get("radio_run_id"),
        "status": "unavailable",
        "timing": timing,
        "provenance": {
            "verified": False,
            "expected": (record.get("physical_bindings") or {}).get(role),
            "observed": None,
            "reason": None,
        },
        "host_created_at": None,
        "host_finished_at": None,
        "result": None,
        "error": None,
    }
    try:
        if (
            record["status"] != "completed"
            or (record.get("cleanup") or {}).get("confirmed") is not True
            or record.get("delivery_verified") is not True
            or not record.get("radio_run_id")
            or encode["status"] != "completed"
            or not encode["provenance"]["verified"]
            or not all(files[k]["available"] for k in ("source", "encoded", "recovered"))
        ):
            raise ValueError("Completed owned encoded transfer and verified files required")
        for identifier in (encode["job_id"], record["radio_run_id"]):
            _JOB_ID.validate_python(identifier, strict=True)
        codec = voice.audio.get(encode["job_id"])
        run = voice.radio.get(record["radio_run_id"])
        if (
            codec["status"] != "completed"
            or (codec.get("cleanup_details") or {}).get("confirmed") is not True
            or codec["id"] != encode["job_id"]
            or codec["physical_binding"] != record["physical_bindings"][role]
            or encode["job_id"] != record["jobs"]["codec"]
        ):
            raise ValueError("Encoder and finite transfer do not share the sender binding")
        stamps = [
            datetime.fromisoformat(owner[field])
            for owner, field in (
                (record, "created_at"),
                (codec, "created_at"),
                (codec, "finished_at"),
                (run, "created_at"),
                (run, "finished_at"),
                (record, "finished_at"),
            )
        ]
        if not all(t.utcoffset() is not None for t in stamps) or stamps != sorted(stamps):
            raise ValueError("Codec or RF child is outside the ordered saved voice job")
        owner, origin = _encode_endpoint(voice.audio, codec, files)
        timing["phases"].append(origin)
        prepared, armed, tx, started = _sender_radio_phases(voice.radio, record, run, files, owner)
        if not _ticks(
            origin["local_us"],
            origin["envelope_uptime_us"],
            prepared["prepare_reply_uptime_us"],
            prepared["local_us"],
        ) or (
            not _ticks(origin["event_seq"], prepared["event_seq"])
            or origin["event_seq"] == prepared["event_seq"]
        ):
            raise ValueError("RF preparation precedes the bound encoder completion")
        timing.update(
            **record["physical_bindings"][role],
            basis="node_monotonic_us",
            queue_observation="Finite transport borrows the committed artifact without a FIFO.",
            started_us=origin["local_us"],
            finished_us=tx["local_us"],
            duration_us=tx["local_us"] - origin["local_us"],
            phases=[origin, prepared, armed, tx, started],
            components_us={
                "encode_finished_to_rf_prepared_us": prepared["local_us"] - origin["local_us"],
                "rf_prepared_to_arm_reply_us": armed["local_us"] - prepared["local_us"],
                "arm_reply_to_first_tx_command_us": tx["local_us"] - armed["local_us"],
            },
            radio_run_id=run["id"],
            session_id=run["session_id"],
            wire_sha256=run["wire_sha256"],
            artifact_id=files["encoded"]["manifest"]["artifact_id"],
            encoded_sha256=files["encoded"]["sha256"],
            length_bytes=files["encoded"]["length_bytes"],
        )
        stage["status"] = "completed"
        stage["provenance"].update(verified=True, observed=codec["physical_binding"])
    except (AttributeError, KeyError, TypeError, OSError, ValueError) as exc:
        timing["reason"] = stage["error"] = (
            str(exc)
            if isinstance(exc, ValueError) and not isinstance(exc, ValidationError)
            else "Sender phase evidence is unavailable"
        )
    stage["provenance"]["reason"] = stage["error"]
    return stage
