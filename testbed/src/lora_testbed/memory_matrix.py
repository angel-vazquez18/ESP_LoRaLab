"""Case plans and named observer evidence for idle and known-data memory usage."""

import asyncio
import hashlib
from uuid import uuid4

from . import artifact_contract_v2, content_series, memory_observation_v2
from .experiments_v2 import Link, Radio, known_data
from .fault_protocol_v2 import Injection
from .radio_runs import LabRadioRunRequest, PreparedCancellationCheck, RadioRunRequest
from .voice_runs import VoiceReassemblyRequest, VoiceRunRequest

GROUPS = {
    "MEM-01": {
        "C1": ("idle_baseline",),
        "C2": ("known_data",),
        "C3": ("capture", "encode", "reassembly", "decode", "playback", "integrated_voice"),
        "C4": ("allocation_above_limit",),
        "C5": ("cancel_and_recover", "failure_and_recover"),
    },
}
LOCAL_AUDIO = {"capture": "capture", "encode": "encode", "decode": "decode", "playback": "play"}
AUDIO_SAMPLES = 24000
PCM_FIXTURE = bytes(2 * AUDIO_SAMPLES)
PAIRED_AUDIO = frozenset(("reassembly", "integrated_voice"))
ENCODED_BYTES = 1200

FIXED_SIZES = (64, 160, 321, 1200, 48000)
RECOVERY_BAND_BYTES = {"internal": 8192, "psram": 4096}


def cases(request, groups, limit, *, message_limits=None):
    if message_limits is not None:
        if set(message_limits) != {"A", "B"} or any(
            type(value) is not int or not 1 <= value <= 65536 for value in message_limits.values()
        ):
            raise ValueError("MEM-01 needs an advertised limit from 1 through 65536 for each node")
        limit = min(message_limits.values())
    limits = message_limits or dict.fromkeys(("A", "B"), limit)
    for group in groups:
        for variant in GROUPS["MEM-01"][group]:
            paired = group == "C3" and variant in PAIRED_AUDIO
            roles = request.directions if group in ("C2", "C4", "C5") or paired else request.roles
            for role in roles:
                sizes = (None,)
                if group == "C2":
                    sizes = tuple(dict.fromkeys((*FIXED_SIZES, limit)))
                    if request.subset_sizes is not None:
                        sizes = tuple(n for n in sizes if n in request.subset_sizes)
                if group == "C4":
                    target = role[-1]
                    sizes = (limits[target] + 1,)
                for size in sizes:
                    for repetition in range(1, request.repetitions + 1):
                        case = {
                            "group": group,
                            "variant": f"bytes_{size}" if group == "C2" else variant,
                            "repetition": repetition,
                            "driver": (
                                "memory_audio_local"
                                if group == "C3" and variant in LOCAL_AUDIO
                                else "memory_audio_pair"
                                if paired
                                else {
                                    "C1": "memory_idle",
                                    "C2": "memory_link",
                                    "C4": "resource_refusal",
                                    "C5": "memory_recovery",
                                }[group]
                            ),
                            "role": role,
                            "observation_ms": request.memory_window_ms,
                        }
                        if paired or group == "C5":
                            case["direction"] = role
                        if group == "C3":
                            case.update(
                                sample_count=AUDIO_SAMPLES,
                                observation_period_us=memory_observation_v2.PERIOD_US,
                                recovery_band_bytes=RECOVERY_BAND_BYTES.copy(),
                            )
                        if group == "C5":
                            case["recovery_band_bytes"] = RECOVERY_BAND_BYTES.copy()
                        if size is not None:
                            case.update(
                                message_bytes=size,
                                direction=role,
                                security="none",
                                planning_message_limit=limit,
                            )
                        if group == "C2":
                            case.update(
                                content_series.child_settings(link_request(request, case)),
                                observation_period_us=memory_observation_v2.PERIOD_US,
                                recovery_band_bytes=RECOVERY_BAND_BYTES.copy(),
                            )
                        elif paired:
                            case.update(content_series.child_settings(paired_audio_request(case)))
                        elif group == "C4":
                            control = content_series.resource_control_request(case)
                            case.update(
                                content_series.child_settings(control),
                                control_message_bytes=control.message_bytes,
                                target_role=target,
                                target_message_limit=limits[target],
                                recovery_band_bytes=RECOVERY_BAND_BYTES.copy(),
                            )
                        elif group == "C5":
                            case.update(content_series.child_settings(_recovery_workload(case)))
                            case["recovery_control_settings"] = content_series.child_settings(
                                content_series.resource_control_request(case)
                            )
                        yield case


def refusal_memory_observation(refusal, band):
    """Compare only the target's two bound idle snapshots around prepare refusal."""
    before, after = (refusal.get(key) or {} for key in ("status_before", "status_after"))
    return {
        "scope": "target_idle_before_and_after_prepare_refusal",
        "target_role": refusal.get("role"),
        "declared_tolerance_bytes": band,
        "active_workload_samples": None,
        "post_recovery_heap_samples": None,
        **_idle_heap_comparison(before, after, band),
    }


def _idle_heap_comparison(before, after, band):
    report = {
        "heap_within_band": None,
        "regions": {},
        "reason": "Complete, bound target idle heap snapshots are unavailable",
    }
    prior, current = (row.get("memory") or {} for row in (before, after))
    if not all(isinstance(item, dict) for item in (prior, current)):
        return report
    fields = ("free_bytes", "largest_free_bytes")
    within = True
    for region, tolerance in band.items():
        left, right = prior.get(region), current.get(region)
        if region == "psram" and left is None and right is None:
            report["regions"][region] = None
            continue
        if not all(
            isinstance(heap, dict)
            and all(type(heap.get(key)) is int and heap[key] >= 0 for key in fields)
            for heap in (left, right)
        ):
            return report
        floor = {key: max(0, left[key] - tolerance) for key in fields}
        observed = {key: right[key] for key in fields}
        report["regions"][region] = {
            "before": {key: left[key] for key in fields},
            "after": observed,
            "lower_bounds": floor,
        }
        within &= all(observed[key] >= floor[key] for key in fields)
    report.update(
        heap_within_band=within,
        reason=None if within else "Target idle heap fell below the declared recovery band",
    )
    return report


def post_control_memory_observation(refusal, recovery, binding, status, band, reason):
    """Compare one same-boot idle recovery readback with the pre-refusal baseline."""
    role = binding["role"]
    before = refusal.get("status_before") or {}
    report = {
        "scope": "target_idle_after_verified_small_recovery",
        "binding": binding,
        "recovery_run_id": (recovery or {}).get("id"),
        "baseline_uptime_us": before.get("uptime_us"),
        "baseline_config_revision": before.get("config_revision"),
        "status": status,
        "declared_tolerance_bytes": band,
        "heap_within_band": None,
        "regions": {},
        "continuous_coverage": False,
        "peaks_observed": False,
        "reason": reason,
    }
    if status is None or recovery is None:
        return report
    try:
        [terminal] = [
            row
            for row in recovery["events"]
            if row["role"] == role and row["name"] == "run.summary"
        ]
        applied = recovery["applied_settings"][role]
        times = (
            before["uptime_us"],
            refusal["status_after"]["uptime_us"],
            terminal["uptime_us"],
            status["uptime_us"],
        )
        valid = (
            refusal["role"]
            == before["node_role"]
            == status["node_role"]
            == terminal["node_role"]
            == role
            and recovery["physical_bindings"][role] == binding
            and recovery["cleanup"]["confirmed"] is True
            and (terminal["device_id"], terminal["boot_id"], terminal["run_id"])
            == (binding["device_id"], binding["boot_id"], recovery["id"])
            and terminal["data"]["stop_reason"] == "completed"
            and type(applied["config_revision"]) is int
            and terminal["data"]["config_revision"] == applied["config_revision"]
            and all(type(value) is int and value >= 0 for value in times)
            and all(left <= right for left, right in zip(times[:-1], times[1:], strict=True))
            and status["state"] == "idle"
            and status["run_id"] is None
            and status["operation_id"] is None
            and status["security_ready"] is False
            and before["reset_cause"] == status["reset_cause"]
            and all(status[key] == applied[key] for key in ("config_revision", "radio", "link"))
        )
    except (KeyError, TypeError, ValueError):
        valid = False
    if not valid:
        return {**report, "reason": "Post-control status differs from the bound idle recovery"}
    return {**report, **_idle_heap_comparison(before, status, band)}


def role_blockers(node, role):
    state = node.snapshot()
    if (
        state["connection_state"] != "connected"
        or not node.health
        or node.health.node_role != role
        or node.health.state != "idle"
    ):
        return [f"Node {role} needs a healthy owned idle connection"]
    if not state["memory_support"]["commands"]:
        return [f"Node {role} lacks the exact memory observation profile"]
    return []


def link_request(spec, case):
    return content_series.run_request(spec, case, 0)


def link_payload_evidence(result, request, bindings, content):
    """Bind both archived readbacks to the exact planned known-data workload."""
    radio_id = result["id"] if result else None
    size = request.message_bytes
    expected = known_data(request.source_seed, 1, size)
    digest = hashlib.sha256(expected).hexdigest()
    report = {
        "passed": False,
        "radio_run_id": radio_id,
        "expected_sha256": digest,
        "message_bytes": size,
        "readbacks": {},
        "export": f"/api/radio/runs/{radio_id}/export" if radio_id else None,
    }
    if not result or (
        result["status"] != "completed"
        or result.get("physical_bindings") != bindings
        or set(bindings) != {"A", "B"}
        or bindings["A"]["device_id"] == bindings["B"]["device_id"]
        or bindings["A"]["connection_id"] == bindings["B"]["connection_id"]
        or result["sender"] != request.direction[0]
        or result["receiver"] != request.direction[-1]
        or result.get("plan") != request.plan().model_dump()
        or not (result.get("cleanup") or {}).get("confirmed")
        or not (result.get("accounting") or {}).get("evidence_complete")
    ):
        return {**report, "reason": "The paired known-data child or its terminal evidence differs"}

    manifests = result.get("readback_manifests") or {}
    saved = result.get("saved_files") or {}
    verification = result.get("verification") or {}
    for kind, role in (("source", result["sender"]), ("recovered", result["receiver"])):
        manifest = manifests.get(role) or {}
        file = saved.get(kind) or {}
        prepared = (result.get("prepared") or {}).get(role) or {}
        artifact_id = prepared.get("artifact_id")
        try:
            path = content(radio_id, kind)
            with path.open("rb") as stream:
                actual = stream.read(size + 1)
        except (OSError, ValueError):
            actual = None
        exact = bool(
            actual == expected
            and artifact_id
            and manifest.get("artifact_id") == artifact_id
            and manifest.get("kind") == kind
            and manifest.get("format") == "known_data"
            and manifest.get("length_bytes") == file.get("length_bytes") == size
            and manifest.get("sha256") == file.get("sha256") == digest
            and (result.get("transfers") or {}).get(role)
        )
        report["readbacks"][role] = {
            "kind": kind,
            "binding": bindings[role],
            "artifact_id": artifact_id,
            "transfer_id": (result.get("transfers") or {}).get(role),
            "verified": exact,
            "sha256": hashlib.sha256(actual).hexdigest() if actual is not None else None,
            "length_bytes": len(actual) if actual is not None else None,
        }
    passed = (
        all(readback["verified"] for readback in report["readbacks"].values())
        and verification.get("bytes_equal") is True
        and verification.get("length_bytes") == size
        and verification.get("sha256") == digest
    )
    return {
        **report,
        "passed": passed,
        "reason": None
        if passed
        else "Saved source and recovered bytes lack exact bound recipe proof",
    }


def _recovery_workload(case):
    failure = case["variant"] == "failure_and_recover"
    return RadioRunRequest(
        direction=case["direction"],
        message_bytes=1200,
        timeout_ms=content_series.PROCEDURE_MINIMUM_DURATION_MS,
        radio=Radio(),
        security="aes128_gcm" if failure else "none",
        link=Link(ack_mode="stop_wait" if failure else "none", max_retries=0),
    )


def recovery_request(case):
    request = _recovery_workload(case)
    if case["variant"] == "cancel_and_recover":
        return PreparedCancellationCheck(**request.model_dump())
    return LabRadioRunRequest(
        **request.model_dump(),
        injection=Injection(
            injection_id=str(uuid4()),
            stage="rx_before_reassembly",
            action="drop",
            message_id=1,
            fragment_index=3,
            attempt_index=1,
            byte_offset=None,
            xor_mask=None,
            block_size=None,
        ),
        exhaust_attempts=True,
    )


def recovery_summary(record, duration_ms, linked_run_id, band, cleanup_uptime_us):
    report = summary(record, duration_ms, linked_run_id)

    def unavailable(reason):
        return {
            **report,
            "passed": False,
            "reasons": [*report["reasons"], reason],
            "recovery": None,
        }

    events = [row["data"] for row in record["evidence"]["memory"]["events"]]
    tracked = [index for index, event in enumerate(events) if event["workload_id"] == linked_run_id]
    if not tracked or tracked[0] == 0:
        return unavailable("The controlled workload and its preceding idle baseline are required")
    if any(
        event["workload_id"] != linked_run_id
        and (event["workload_id"] is not None or event["stage"] != "idle")
        for event in events
    ):
        return unavailable("The observer recorded activity outside the controlled workload")
    if not report["passed"]:
        return unavailable("The observer did not retain a complete idle recovery window")
    if cleanup_uptime_us is None:
        return unavailable("The node-local cleanup confirmation time is unavailable")
    if events[tracked[-1]]["finished_us"] > cleanup_uptime_us:
        return unavailable("A controlled workload sample extends past the cleanup confirmation")

    baseline = events[0]  # The observation starts before an RF session exists.
    idle = [event for event in events[tracked[-1] + 1 :] if event["taken_us"] >= cleanup_uptime_us]
    if not idle or idle[-1]["finished_us"] - idle[0]["taken_us"] < (
        duration_ms * 1000 - 2 * memory_observation_v2.PERIOD_US
    ):
        return unavailable("The post-cleanup idle samples do not cover the requested window")
    regions = {}
    within_band = True
    for region, tolerance in band.items():
        prior = baseline["memory"][region]
        after = [event["memory"][region] for event in idle]
        if prior is None and all(heap is None for heap in after):
            regions[region] = None
            continue
        if prior is None or any(heap is None for heap in after):
            return unavailable(f"Memory region {region} is unavailable for the complete comparison")
        fields = ("free_bytes", "largest_free_bytes")
        floor = {key: max(0, prior[key] - tolerance) for key in fields}
        observed = {key: min(heap[key] for heap in after) for key in fields}
        regions[region] = {"baseline": prior, "lower_bounds": floor, "observed_min": observed}
        within_band &= all(observed[key] >= floor[key] for key in fields)

    def inventory(event):
        return {
            (item["name"], item["region"], item["requested_bytes"])
            for item in event["known_buffers"]
        }

    buffers_restored = all(inventory(event) == inventory(baseline) for event in idle)
    failures_unchanged = all(
        event["memory"]["allocation_failures"] == baseline["memory"]["allocation_failures"]
        for event in idle
    )
    return {
        **report,
        "recovery": {
            "baseline_sample_index": baseline["sample_index"],
            "cleanup_confirmed_uptime_us": cleanup_uptime_us,
            "first_idle_sample_index": idle[0]["sample_index"],
            "last_idle_sample_index": idle[-1]["sample_index"],
            "declared_tolerance_bytes": band,
            "regions": regions,
            "heap_within_band": within_band,
            "named_buffers_restored": buffers_restored,
            "allocation_failures_unchanged": failures_unchanged,
            "passed": within_band and buffers_restored and failures_unchanged,
        },
    }


async def wait_for_idle_observation(
    adapter, binding, observation_id, duration_ms, *, case_guard=None
):
    async with asyncio.timeout(duration_ms / 1000 + 5):
        while True:
            if case_guard is not None:
                case_guard()
            status = await adapter.request(binding, "memory.status")
            if status["observation_id"] != observation_id:
                raise ValueError("The bound memory observation changed")
            if not status["active"]:
                return
            await asyncio.sleep(min(1, duration_ms / 3000))


def idle_baseline_projection(record, duration_ms):
    """Select an actual idle sample from each start-anchored one-second window."""
    evidence = record["evidence"]["memory"]
    assessment = record["assessments"]["memory"]
    status = evidence["status"]
    start, stop = status["started_us"], status["stopped_us"]
    period_us = 1_000_000
    window_us = duration_ms * 1000
    count = (window_us + period_us - 1) // period_us
    end = start + window_us if start is not None else None
    provenance = record.get("provenance") or {}
    binding = provenance.get("binding")
    expected = (binding["device_id"], binding["boot_id"], binding["role"]) if binding else None
    reasons = list(assessment["reasons"])
    if start is None:
        reasons.append("The observation has no node-local start")
    if status["deadline_us"] != end:
        reasons.append("The observer deadline differs from the requested baseline window")
    if (
        status["active"]
        or status["stop_reason"] != "deadline"
        or stop is None
        or (end is not None and stop < end)
    ):
        reasons.append("The observation did not reach its requested idle deadline")
    selected = {}
    foreign = False
    for row in evidence["events"]:
        data = row["data"]
        identity = (row["device_id"], row["boot_id"], row["node_role"])
        if expected is None:
            expected = identity
        if identity != expected or data["observation_id"] != status["observation_id"]:
            foreign = True
            continue
        taken = data["taken_us"]
        if (
            start is None
            or not start <= taken < end
            or data["reason"] not in ("start", "periodic")
            or data["stage"] != "idle"
            or data["workload_id"] is not None
        ):
            continue
        slot = (taken - start) // period_us
        prior = selected.get(slot)
        if prior is None or (taken, data["sample_index"]) < (
            prior["taken_us"],
            prior["sample_index"],
        ):
            selected[slot] = {
                "device_id": row["device_id"],
                "boot_id": row["boot_id"],
                "role": row["node_role"],
                "event_seq": row["event_seq"],
                **{
                    key: data[key]
                    for key in (
                        "observation_id",
                        "sample_index",
                        "taken_us",
                        "finished_us",
                        "reason",
                        "memory",
                        "known_buffers",
                        "samples_dropped",
                        "missed_periods",
                    )
                },
            }
    if foreign:
        reasons.append("Some observation rows belong to another device, boot, role or observer")
    if any(
        row["data"]["stage"] != "idle" or row["data"]["workload_id"] is not None
        for row in evidence["events"]
    ):
        reasons.append("The raw observation includes non-idle work")
    missing = [index for index in range(count) if index not in selected]
    if missing:
        reasons.append("One or more intervals have no retained idle sample")
    samples = [selected[index] for index in sorted(selected)]
    first, last = (samples[0]["taken_us"], samples[-1]["taken_us"]) if samples else (None, None)
    return {
        "policy": "mem01_idle_baseline_1hz_v1",
        "time_basis": "node_monotonic_us",
        "raw_period_us": memory_observation_v2.PERIOD_US,
        "nominal_period_us": period_us,
        "selection": "Earliest retained idle sample in each half-open interval",
        "requested_duration_ms": duration_ms,
        "prescribed_30_second_window": duration_ms == 30_000,
        "origin": record.get("origin"),
        "binding": binding,
        "nominal_start_us": start,
        "nominal_end_us": end,
        "observed_terminal_us": stop,
        "first_sample_us": first,
        "last_sample_us": last,
        "first_to_last_sample_us": last - first if samples else None,
        "expected_sample_count": count,
        "selected_sample_count": len(samples),
        "raw_sample_count": len(evidence["events"]),
        "raw_status_counters": {
            key: status[key] for key in ("samples_taken", "samples_dropped", "missed_periods")
        },
        "missing_intervals": missing,
        "slots": [
            {
                "index": index,
                "start_us": start + index * period_us if start is not None else None,
                "end_us": min(start + (index + 1) * period_us, end) if start is not None else None,
                "sample": selected.get(index),
                "missing_reason": "No retained matching idle sample" if index in missing else None,
            }
            for index in range(count)
        ],
        "heap_sample_counts": {
            region: sum(sample["memory"][region] is not None for sample in samples)
            for region in ("internal", "psram")
        },
        "complete": assessment["assessment"] == "consistent" and not reasons,
        "reasons": list(dict.fromkeys(reasons)),
        "hardware_qualified": False,
    }


def summary(record, duration_ms, linked_run_id=None, *, workload_ids=(), idle_baseline=False):
    assessment = record["assessments"]["memory"]
    events = [event["data"] for event in record["evidence"]["memory"]["events"]]
    status = record["evidence"]["memory"]["status"]
    phases = assessment["stages"]
    ready = assessment["assessment"] == "consistent" and not status["active"]

    def idle(event):
        return event["stage"] == "idle" and event["workload_id"] is None

    tracked = set(workload_ids)
    if linked_run_id:
        tracked.add(linked_run_id)
    if not tracked:
        clean_window = bool(events and all(idle(event) for event in events))
        complete_span = status["stop_reason"] == "deadline"
        idle_span = (
            status["stopped_us"] - status["started_us"]
            if clean_window and not status["active"]
            else None
        )
    else:
        work = [i for i, event in enumerate(events) if event["workload_id"] in tracked]
        post = events[work[-1] + 1 :] if work else []
        pre = events[: work[0]] if work else []
        clean_window = bool(pre and post and idle(pre[0]) and all(idle(event) for event in post))
        complete_span = status["stop_reason"] == "stop"
        idle_span = post[-1]["finished_us"] - post[0]["taken_us"] if clean_window else None
    minimum_span = duration_ms * 1000 - 2 * memory_observation_v2.PERIOD_US
    enough_idle = idle_span is not None and idle_span >= minimum_span
    report = {
        "assessment": assessment["assessment"],
        "reasons": assessment["reasons"],
        "passed": bool(ready and clean_window and complete_span and enough_idle),
        "observed_idle_us": idle_span,
        "observed": assessment["observed"],
        "sampled_stages": [stage["stage"] for stage in phases],
        "linked_run_id": linked_run_id,
        "observation_id": status["observation_id"],
        "stop_reason": status["stop_reason"],
        "evidence_id": record["id"],
        "evidence_sha256": record["evidence_sha256"],
        "evidence": f"/api/workload-assessments/{record['id']}/export",
    }
    if idle_baseline:
        if tracked:
            raise ValueError("A linked workload cannot be an idle baseline")
        projection = idle_baseline_projection(record, duration_ms)
        report["idle_baseline_1hz"] = projection
        report["passed"] &= projection["complete"]
        report["reasons"] = projection["reasons"]
    return report


def local_audio_blockers(node, role, variant):
    blockers = role_blockers(node, role)
    action = LOCAL_AUDIO[variant]
    commands = set(node.artifact_availability()["commands"])
    required = {"artifact.list", "artifact.get", "artifact.delete"}
    if action != "capture":
        required.update(artifact_contract_v2.ARGUMENTS)
    if not required <= commands:
        blockers.append("The stage requires verified artifact storage and readback")
    if action in ("encode", "decode"):
        codec_commands = {"audio.encode"}
        if action == "decode":
            codec_commands.add("audio.decode")
        if not codec_commands <= set(node.codec_availability()["commands"]):
            blockers.append(
                "The stage requires Codec 2 encode"
                if action == "encode"
                else "The stage requires Codec 2 decode and encode to prepare its input"
            )
    elif f"audio.{action}" not in node.audio_availability()["commands"]:
        blockers.append(f"Node {role} lacks audio.{action}")
    return blockers


async def execute_local_audio(host, case, binding, emit):
    adapter, audio, transfers = host.adapter, host.audio, host.artifacts
    role = binding["role"]
    action = LOCAL_AUDIO[case["variant"]]
    before = (await adapter.request(binding, "artifact.list"))["artifacts"]
    preexisting = {entry["artifact_id"] for entry in before}
    owned = set()
    uploaded = None
    clean = False
    cleanup_error = None
    idle_status = None

    async def run_audio(stage, source, *, preparation=False):
        started = await audio.start(role, stage, artifact_id=source, sample_count=AUDIO_SAMPLES)
        if stage == "capture":
            owned.add(started["artifact_id"])
        task = audio.task
        emit({"audio_preparation_id" if preparation else "audio_operation_id": started["id"]})
        try:
            await asyncio.shield(task)
        finally:
            if not task.done():
                await audio.stop(started["id"])
            saved = audio.get(started["id"])
            owned.update(saved.get("planned_output_ids", {}).values())
            emit(
                {
                    "audio_preparation_child_id" if preparation else "audio_child_id": saved["id"],
                    "audio_action": stage,
                    "audio_status": saved["status"],
                    "workload_command_ids": saved.get("workload_command_ids", {}),
                    "audio_cleanup": saved.get("cleanup_details"),
                    "audio_error": saved.get("error"),
                }
            )
        if saved["status"] != "completed" or saved["sample_count"] != AUDIO_SAMPLES:
            raise ValueError(f"Memory audio {stage} failed: {saved.get('error')}")
        return saved

    try:
        if action != "capture":
            started = await transfers.start_upload(
                role, PCM_FIXTURE, format="pcm_s16le_8000_mono", name="mem01-silence.pcm"
            )
            uploaded = started["artifact_id"]
            owned.add(uploaded)
            task = transfers.task
            emit(
                {
                    "audio_input_transfer_id": started["id"],
                    "pcm_sha256": hashlib.sha256(PCM_FIXTURE).hexdigest(),
                }
            )
            try:
                await asyncio.shield(task)
            finally:
                if not task.done():
                    await transfers.cancel(started["id"])
            transfer = transfers.get(started["id"])
            if transfer["status"] != "completed":
                raise ValueError(f"Memory audio input did not verify: {transfer.get('error')}")
        preparation = None
        if action == "decode":
            prepared = await run_audio("encode", uploaded, preparation=True)
            encoded = prepared["codec_artifacts"].get("encoded") or {}
            manifest = encoded.get("manifest") or {}
            if (
                not prepared["verified_codec_stage"]
                or not encoded.get("verified")
                or manifest.get("format") != "codec2_3200_v1"
                or manifest.get("sample_count") != AUDIO_SAMPLES
                or manifest.get("length_bytes") != ENCODED_BYTES
                or manifest.get("artifact_id") not in owned
            ):
                raise ValueError("Verified 24,000-sample Codec 2 decode input is unavailable")
            preparation = {
                "audio_operation_id": prepared["id"],
                "workload_command_ids": prepared["workload_command_ids"],
                "encoded_sha256": manifest["sha256"],
            }
            emit({"decode_input_preparation": preparation})
            # Measure decode against its committed encoded input, after the PCM recipe is retired.
            await adapter.request(binding, "artifact.delete", {"artifact_id": uploaded})
            uploaded = manifest["artifact_id"]
        result = await run_audio(action, uploaded)
    finally:
        try:
            live = (await adapter.request(binding, "artifact.list"))["artifacts"]
            for entry in live:
                identifier = entry["artifact_id"]
                if identifier in owned and identifier not in preexisting:
                    await adapter.request(binding, "artifact.delete", {"artifact_id": identifier})
            after = (await adapter.request(binding, "artifact.list"))["artifacts"]
            status = await adapter.request(binding, "status.get")
            clean = (
                before == after
                and status["state"] == "idle"
                and status["operation_id"] is None
                and status["run_id"] is None
                and status["security_ready"] is False
            )
            if clean:
                idle_status = status
        except (OSError, ValueError) as exc:
            cleanup_error = str(exc)
        emit(
            {
                "audio_artifacts_restored": clean,
                "audio_artifact_cleanup_error": cleanup_error,
                "audio_idle_status": idle_status,
            }
        )
    if not clean:
        raise ValueError("Memory audio artifact cleanup is unconfirmed")
    return {**result, "decode_input_preparation": preparation}


async def wait_for_audio_recovery_window(
    adapter, binding, observation_id, duration_ms, cleanup_status
):
    """Keep the original observer live through the post-cleanup device interval."""
    await asyncio.sleep(duration_ms / 1000)
    if cleanup_status is None:
        return
    target_us = cleanup_status["uptime_us"] + duration_ms * 1000
    try:
        # A host sleep can expire before enough time has elapsed on the bound node.
        # Limit the extra wait; the final assessment still requires actual samples.
        async with asyncio.timeout(5):
            while True:
                observer = await adapter.request(binding, "memory.status", retries=0, timeout=2)
                if observer["observation_id"] != observation_id:
                    raise ValueError("The bound memory observation changed")
                if not observer["active"]:
                    return
                status = await adapter.request(binding, "status.get", retries=0, timeout=2)
                if status["uptime_us"] >= target_us:
                    return
                await asyncio.sleep(0.25)
    except TimeoutError:
        # The caller stops and collects the original observer, even with partial coverage.
        return


def audio_stage_memory(events, sequences):
    selected = set(sequences)
    observed = [row for row in events if row["event_seq"] in selected]
    if not observed:
        return None
    first = observed[0]
    preceding = [row for row in events if row["event_seq"] < first["event_seq"]]
    workload = first["data"]["workload_id"]
    # Preparing entry precedes reservation. Its exit already includes the new buffers.
    baseline = next(
        (
            row
            for row in reversed(preceding)
            if row["data"]["workload_id"] == workload
            and row["data"]["stage"] == "preparing"
            and row["data"]["reason"] == "stage_entry"
        ),
        None,
    )
    basis = "workload_preparing_entry"
    if baseline is None and preceding:
        previous = preceding[-1]
        if previous["data"]["stage"] == "idle" and previous["data"]["workload_id"] is None:
            baseline, basis = previous, "preceding_idle_sample"
    baseline_data = baseline["data"] if baseline else None
    measured = [row["data"] for row in observed]
    edges = {
        edge: [row["event_seq"] for row in observed if row["data"]["reason"] == edge]
        for edge in ("stage_entry", "stage_exit")
    }
    regions = {}
    for region in ("internal", "psram"):
        heaps = [row["memory"][region] for row in measured]
        previous = baseline_data["memory"][region] if baseline_data else None
        if any(heap is None for heap in heaps):
            regions[region] = None
            continue
        minimum = min(heap["free_bytes"] for heap in heaps)
        regions[region] = {
            "baseline_free_bytes": previous["free_bytes"] if previous else None,
            "sampled_min_free_bytes": minimum,
            "baseline_minus_stage_min_free_bytes": previous["free_bytes"] - minimum
            if previous
            else None,
            "sampled_min_largest_free_block_bytes": min(
                heap["largest_free_bytes"] for heap in heaps
            ),
            "boot_minimum_free_bytes": min(heap["minimum_free_bytes"] for heap in heaps),
            "sampled_max_known_requested_bytes": max(
                row["known_requested_bytes"][region] for row in measured
            ),
        }
    most_named = max(observed, key=lambda row: len(row["data"]["known_buffers"]))
    return {
        "sample_count": len(observed),
        "baseline_sample_sequence": baseline["event_seq"] if baseline else None,
        "baseline_basis": basis if baseline else None,
        "baseline_live_buffers": baseline_data["known_buffers"] if baseline_data else None,
        "observed_stage_edges": edges,
        "coobserved_named_buffers": {
            "sample_sequence": most_named["event_seq"],
            "sample_uptime_us": most_named["data"]["taken_us"],
            "buffers": most_named["data"]["known_buffers"],
        },
        "true_peak_bytes": None,
        **regions,
    }


def _bound_idle_recovery(record, duration_ms, workloads, cleanup_status):
    events = record["evidence"]["memory"]["events"]
    status = record["evidence"]["memory"]["status"]
    work = [row for row in events if row["data"]["workload_id"] in workloads]
    baseline = events[0] if events else None
    known = {
        "passed": False,
        "basis": "Same-boot idle memory after confirmed cleanup versus pre-workload idle",
        "declared_tolerance_bytes": RECOVERY_BAND_BYTES.copy(),
        "cleanup_confirmed_uptime_us": None,
        "idle_sample_count": 0,
    }

    def unavailable(reason):
        return {**known, "reason": reason}

    if (
        not baseline
        or not work
        or baseline["data"]["workload_id"] is not None
        or baseline["data"]["stage"] != "idle"
        or baseline["data"]["reason"] != "start"
        or baseline["event_seq"] >= work[0]["event_seq"]
    ):
        return unavailable("No pre-workload idle baseline is retained")
    if cleanup_status is None or (
        cleanup_status["state"] != "idle"
        or cleanup_status["run_id"] is not None
        or cleanup_status["operation_id"] is not None
        or cleanup_status["security_ready"]
        or type(cleanup_status["uptime_us"]) is not int
    ):
        return unavailable("Same-boot idle cleanup readback is unavailable")
    cleanup_us = cleanup_status["uptime_us"]
    known["cleanup_confirmed_uptime_us"] = cleanup_us
    if (
        status["stop_reason"] != "stop"
        or cleanup_us < work[-1]["data"]["finished_us"]
        or any(
            row["data"]["workload_id"] not in workloads
            and (row["data"]["workload_id"] is not None or row["data"]["stage"] != "idle")
            for row in events
        )
    ):
        return unavailable("Observation contains unbound work or lacks an ordered cleanup")
    idle = [row for row in events if row["data"]["taken_us"] >= cleanup_us]
    if not idle:
        return unavailable("No samples followed confirmed cleanup")
    span = idle[-1]["data"]["finished_us"] - idle[0]["data"]["taken_us"]
    known.update(
        idle_sample_count=len(idle),
        idle_span_us=span,
        baseline_sample_sequence=baseline["event_seq"],
        first_idle_sample_sequence=idle[0]["event_seq"],
        last_idle_sample_sequence=idle[-1]["event_seq"],
    )
    if span < duration_ms * 1000 - 2 * memory_observation_v2.PERIOD_US:
        return unavailable("Samples after confirmed cleanup do not cover the requested idle window")

    before = baseline["data"]
    comparisons = [_idle_heap_comparison(before, row["data"], RECOVERY_BAND_BYTES) for row in idle]

    def inventory(data):
        return {
            (item["name"], item["region"], item["requested_bytes"])
            for item in data["known_buffers"]
        }

    baseline_inventory = inventory(before)
    restored = all(inventory(row["data"]) == baseline_inventory for row in idle)
    no_new_failure = all(
        row["data"]["memory"]["allocation_failures"] == before["memory"]["allocation_failures"]
        for row in idle
    )
    heap_recovered = all(comparison["heap_within_band"] for comparison in comparisons)
    reasons = []
    if not heap_recovered:
        reasons.append("Post-cleanup heap observations are missing or exceed the recovery band")
    if not restored:
        reasons.append("Post-cleanup named buffers differ from the original idle inventory")
    if not no_new_failure:
        reasons.append("The retained allocation-failure counter changed")
    return {
        **known,
        "passed": not reasons,
        "reason": "; ".join(reasons) if reasons else None,
        "heap_within_band": heap_recovered,
        "named_buffers_restored": restored,
        "allocation_failures_unchanged": no_new_failure,
        "first_idle_heap": comparisons[0],
        "final_idle_heap": comparisons[-1],
    }


def _link_stage_report(events, assessment, linked, role, message_bytes):
    observed = [row for row in events if linked and row["data"]["workload_id"] == linked]
    stages = [stage for stage in assessment["stages"] if linked and stage["workload_id"] == linked]
    edges = {
        edge: [
            {"stage": row["data"]["stage"], "sample_sequence": row["event_seq"]}
            for row in observed
            if row["data"]["reason"] == edge
        ]
        for edge in ("stage_entry", "stage_exit")
    }
    first_inventory = {
        (buffer["name"], buffer["generation"])
        for buffer in (events[0]["data"]["known_buffers"] if events else ())
    }
    observed_inventory = {
        (buffer["name"], buffer["generation"])
        for row in observed
        for buffer in row["data"]["known_buffers"]
    }
    lifetimes = [
        {
            **buffer,
            "observed_before_workload": (buffer["name"], buffer["generation"]) in first_inventory,
        }
        for buffer in assessment["buffer_lifetimes"]
        if (buffer["name"], buffer["generation"]) in observed_inventory
    ]
    buffers = [buffer for buffer in lifetimes if not buffer["observed_before_workload"]]
    names = {buffer["name"] for buffer in buffers}
    linked_artifact = any(
        buf["name"].startswith("artifact_slot_") and buf["requested_bytes"] == message_bytes
        for buf in buffers
    )
    required_buffer = "rf_generated" if role == "sender" else "rf_reassembled"
    sized_buffer = any(
        buf["name"] == required_buffer and buf["requested_bytes"] == message_bytes
        for buf in buffers
    )
    rf_structure = "rf_sender" if role == "sender" else "rf_reassembly"
    paired_edges = {item["stage"] for item in edges["stage_entry"]} & {
        item["stage"] for item in edges["stage_exit"]
    }
    return {
        "passed": bool(paired_edges and linked_artifact and sized_buffer and rf_structure in names),
        "node_workload_role": role,
        "bound_sample_count": len(observed),
        "period_us": memory_observation_v2.PERIOD_US,
        "observed_periodic_count": sum(row["data"]["reason"] == "periodic" for row in observed),
        "observed_stage_edges": edges,
        "stages": stages,
        "named_buffer_lifetimes": lifetimes,
        "coverage": {
            "source_allocation": "observed" if "rf_generated" in names else "unobserved",
            "rf_structure": "observed" if rf_structure in names else "unobserved",
            "reassembled_payload": "observed" if "rf_reassembled" in names else "unobserved",
            "size_matched_artifact": "observed" if linked_artifact else "unobserved",
            "queue_allocation": "observed" if "source_queue" in names else "unobserved",
        },
        "lifetime_basis": "First and last retained sample plus observed absence, where available",
    }


def link_summary(
    record, duration_ms, result, binding, *, baseline_status=None, cleanup_status=None
):
    """Associate a saved observer with one bound DATA child and an ordered idle readback."""
    events = record["evidence"]["memory"]["events"]
    role = binding["role"]
    scope = (record.get("provenance") or {}).get("binding")
    exact = bool(
        result
        and record.get("origin") == "physical_readback"
        and scope == binding == (result.get("physical_bindings") or {}).get(role)
        and all(
            (event["node_role"], event["device_id"], event["boot_id"])
            == (role, binding["device_id"], binding["boot_id"])
            for event in events
        )
    )
    linked = result["id"] if exact else None
    report = summary(record, duration_ms, linked)
    assessment = record["assessments"]["memory"]
    stage = _link_stage_report(
        events,
        assessment,
        linked,
        "sender" if exact and result["sender"] == role else "receiver" if exact else None,
        result["plan"]["spec"]["message_bytes"] if exact else None,
    )

    def idle_readback(status):
        return bool(
            status
            and status.get("node_role") == role
            and status.get("state") == "idle"
            and status.get("run_id") is None
            and status.get("operation_id") is None
            and status.get("security_ready") is False
            and type(status.get("uptime_us")) is int
            and status["uptime_us"] >= 0
            and status.get("reset_cause")
        )

    baseline_valid = bool(
        exact
        and events
        and idle_readback(baseline_status)
        and baseline_status["uptime_us"] <= events[0]["data"]["taken_us"]
    )
    applied = (result.get("applied_settings") or {}).get(role) if exact else None
    cleanup_valid = bool(
        baseline_valid
        and idle_readback(cleanup_status)
        and cleanup_status["reset_cause"] == baseline_status["reset_cause"]
        and applied
        and all(
            cleanup_status.get(key) == applied[key] for key in ("config_revision", "radio", "link")
        )
        and (result.get("cleanup") or {}).get("confirmed")
    )
    recovery = _bound_idle_recovery(
        record,
        duration_ms,
        {linked} if linked else set(),
        cleanup_status if cleanup_valid else None,
    )
    facts = (
        "node_role",
        "uptime_us",
        "reset_cause",
        "state",
        "run_id",
        "operation_id",
        "security_ready",
        "config_revision",
    )
    reasons = list(report["reasons"])
    if not exact:
        reasons.append("Memory evidence does not match the child role, device, boot and connection")
    if not stage["passed"]:
        reasons.append("Bound DATA stage edges or named allocations are unavailable")
    if not recovery["passed"]:
        reasons.append(recovery["reason"])
    return {
        **report,
        "passed": bool(exact and report["passed"] and stage["passed"] and recovery["passed"]),
        "reasons": reasons,
        "binding": scope,
        "baseline_readback": {key: baseline_status.get(key) for key in facts}
        if baseline_status
        else None,
        "cleanup_readback": {key: cleanup_status.get(key) for key in facts}
        if cleanup_status
        else None,
        "data_stage": stage,
        "idle_recovery": recovery,
        "true_peak": assessment["true_peak"],
    }


def local_audio_summary(record, duration_ms, child, variant, *, cleanup_status=None):
    expected = LOCAL_AUDIO[variant]
    binding = (record.get("provenance") or {}).get("binding")
    exact_child = bool(
        child
        and binding
        and child["physical_binding"] == binding
        and child["sample_count"] == AUDIO_SAMPLES
        and child["action"] == expected
    )
    commands = child["workload_command_ids"] if exact_child else {}
    preparation = (
        child.get("decode_input_preparation") if exact_child and variant == "decode" else None
    )
    workloads = {
        *commands.values(),
        *(preparation["workload_command_ids"].values() if preparation else ()),
    }
    report = summary(record, duration_ms, workload_ids=workloads)
    workload = commands.get(f"audio.{expected}")
    events = record["evidence"]["memory"]["events"]
    samples = (
        [
            row["event_seq"]
            for row in events
            if row["data"]["workload_id"] == workload and row["data"]["stage"] == expected
        ]
        if workload
        else []
    )
    metrics = audio_stage_memory(events, samples)
    recovery = _bound_idle_recovery(record, duration_ms, workloads, cleanup_status)
    stage_complete = bool(
        exact_child
        and child["status"] == "completed"
        and set(commands) == {f"audio.{expected}"}
        and _complete_audio_stage(metrics)
        and (expected not in ("encode", "decode") or child.get("verified_codec_stage"))
        and (
            expected != "decode"
            or (
                preparation
                and set(preparation["workload_command_ids"]) == {"audio.encode"}
                and preparation["workload_command_ids"]["audio.encode"] != workload
                and preparation["encoded_sha256"] == child["source_manifest"]["sha256"]
            )
        )
    )
    reasons = list(report["reasons"])
    if not stage_complete:
        reasons.append("The exact local audio operation and its timing boundaries are incomplete")
    if not recovery["passed"]:
        reasons.append(recovery["reason"])
    return {
        **report,
        "audio_operation_id": child["id"] if child else None,
        "target_stage": expected,
        "target_workload_id": workload,
        "target_sample_sequences": samples,
        "target_stage_memory": metrics,
        "target_stage_complete": stage_complete,
        "sample_count": child["sample_count"] if exact_child else None,
        "decode_input_preparation": preparation,
        "idle_recovery": recovery,
        "true_peak": record["assessments"]["memory"]["true_peak"],
        "reasons": reasons,
        "passed": bool(report["passed"] and stage_complete and recovery["passed"]),
    }


def _complete_audio_stage(metrics):
    return bool(
        metrics
        and metrics["baseline_sample_sequence"] is not None
        and all(metrics["observed_stage_edges"].values())
    )


def paired_audio_request(case):
    model = VoiceReassemblyRequest if case["variant"] == "reassembly" else VoiceRunRequest
    return model(
        source="microphone",
        direction=case["direction"],
        sample_count=AUDIO_SAMPLES,
        include_comparisons=False,
        radio=Radio(),
        timeout_ms=content_series.PROCEDURE_MINIMUM_DURATION_MS,
    )


def paired_audio_summary(voice, audio, role, record, duration_ms, variant, *, cleanup_status=None):
    binding = (record.get("provenance") or {}).get("binding")
    expected_workload = "voice_playback" if variant == "integrated_voice" else "encoded_reassembly"
    exact_voice = bool(
        voice
        and binding
        and voice["physical_bindings"].get(role) == binding
        and voice["sample_count"] == AUDIO_SAMPLES
        and voice["workload"] == expected_workload
    )
    radio_id = voice.get("radio_run_id") if exact_voice else None
    jobs = {}
    if exact_voice:
        for name, identifier in voice["jobs"].items():
            if name != "source_upload":
                child = audio.get(identifier)
                if child["role"] == role and child["physical_binding"] == binding:
                    jobs.update(child.get("workload_command_ids", {}))
    workloads = set(jobs.values())
    if radio_id:
        workloads.add(radio_id)
    report = summary(record, duration_ms, radio_id, workload_ids=workloads)
    events = record["evidence"]["memory"]["events"]
    audio_samples = {
        stage: [
            event["event_seq"]
            for event in events
            if event["data"]["workload_id"] == identifier and event["data"]["stage"] == stage
        ]
        for command, identifier in jobs.items()
        if (stage := command.removeprefix("audio.")) in {"capture", "encode", "decode", "play"}
    }
    receiver = exact_voice and role == voice["receiver"]
    transfer = (
        [
            event["event_seq"]
            for event in events
            if event["data"]["workload_id"] == radio_id
            and any(
                (buf["name"] == "rf_reassembled" and buf["requested_bytes"] == ENCODED_BYTES)
                if receiver
                else buf["name"] == "rf_sender"
                for buf in event["data"]["known_buffers"]
            )
        ]
        if radio_id
        else []
    )
    transfer_memory = audio_stage_memory(events, transfer)
    audio_memory = {
        stage: audio_stage_memory(events, samples) for stage, samples in audio_samples.items()
    }
    required = ()
    if variant == "integrated_voice":
        required = ("decode", "play") if receiver else ("capture", "encode")
    recovery = _bound_idle_recovery(record, duration_ms, workloads, cleanup_status)
    stage_complete = bool(
        transfer_memory
        and transfer_memory["baseline_sample_sequence"] is not None
        and all(_complete_audio_stage(audio_memory.get(stage)) for stage in required)
    )
    passed = exact_voice and report["passed"] and recovery["passed"] and stage_complete
    reasons = list(report["reasons"])
    if not stage_complete:
        reasons.append(
            "The exact paired transfer or required audio timing boundaries are incomplete"
        )
    if not recovery["passed"]:
        reasons.append(recovery["reason"])
    return {
        **report,
        "passed": bool(passed),
        "sample_count": voice["sample_count"] if exact_voice else None,
        "transfer_role": "receiver" if receiver else "sender" if exact_voice else None,
        "transfer_sample_sequences": transfer,
        "transfer_memory": transfer_memory,
        "audio_stage_samples": audio_samples,
        "reassembly_sample_sequences": transfer if receiver else [],
        "audio_stage_memory": audio_memory,
        "reassembly_memory": transfer_memory if receiver else None,
        "idle_recovery": recovery,
        "true_peak": record["assessments"]["memory"]["true_peak"],
        "reasons": reasons,
    }
