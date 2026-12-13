"""Finite secure clips composed from the shared audio, artifact and radio owners."""

import asyncio
import hashlib
import io
import json
import wave
from pathlib import Path
from time import monotonic_ns
from typing import Literal
from uuid import uuid4

from pydantic import Field, model_validator

from . import __version__, audio_contract_v2, codec_contract_v2, ptt_contract_v2, v2, voice_quality
from .artifact_contract_v2 import ArtifactID
from .audio import inspect_pcm
from .experiments_v2 import Link, Radio
from .models import StrictModel
from .radio_runs import EncodedRadioRunRequest, FixedRateRadioRunRequest, RadioRunRequest
from .session_keys import require_public_metadata
from .storage import utc_now

MEMORY_BOUNDARY_TIMEOUT_S = 0.75
STAGE_MEMORY_SCOPE = "owned_voice_idle_boundary_status_v1"
VOICE_HOST_SCOPE = "host_voice_start_request_through_terminal_cleanup"
HANDOFF_SCOPE = "host_verified_encoded_source_to_radio_reservation"
AUDIO_ACTIONS = {
    "source_audio": "capture",
    "codec": "codec",
    "decode": "decode",
    "playback": "play",
}


def _finish_host_transaction(record):
    transaction = record["host_transaction"]
    end = monotonic_ns()
    transaction.update(end_ns=end, elapsed_ns=end - transaction["start_ns"])


def _voice_host_window(record):
    raw = record.get("host_transaction") or {}
    window = {
        "scope": VOICE_HOST_SCOPE,
        "voice_run_id": record["id"],
        "start_ns": None,
        "end_ns": None,
        "elapsed_ns": None,
        "reason": "No attributed host voice transaction was recorded",
    }
    if not isinstance(raw, dict) or (raw.get("scope"), raw.get("voice_run_id")) != (
        VOICE_HOST_SCOPE,
        record["id"],
    ):
        return window
    start, end, elapsed = (raw.get(key) for key in ("start_ns", "end_ns", "elapsed_ns"))
    if type(start) is int and start >= 0:
        window["start_ns"] = start
        if end is None and elapsed is None:
            return {**window, "reason": "The starting host process did not record a terminal tick"}
        if (
            type(end) is int
            and type(elapsed) is int
            and end >= start
            and elapsed == end - start
            and record.get("status") in {"completed", "failed", "interrupted", "cancelled"}
            and isinstance(record.get("cleanup"), dict)
        ):
            return {**window, "end_ns": end, "elapsed_ns": elapsed, "reason": None}
    return {**window, "reason": "The terminal status or host monotonic endpoints are inconsistent"}


def _encoded_handoff(record, window, radio, encoded_file, encode_stage):
    result = {
        "scope": HANDOFF_SCOPE,
        "elapsed_ns": None,
        "reason": "The host voice window, encoded source or radio reservation is unavailable",
    }
    if window["elapsed_ns"] is None or not radio or not encoded_file.get("available"):
        return result
    ready = (record.get("host_transaction") or {}).get("encoded_ready")
    if not isinstance(ready, dict):
        return result
    spec = (radio.get("plan") or {}).get("spec") or {}
    manifest = encoded_file.get("manifest") or {}
    bindings = record.get("physical_bindings") or {}
    artifact, digest = manifest.get("artifact_id"), encoded_file.get("sha256")
    if (
        not artifact
        or not digest
        or not ready.get("codec_job_id")
        or ready["codec_job_id"] != record["jobs"].get("codec")
        or encode_stage["status"] != "completed"
        or not encode_stage["provenance"]["verified"]
        or (ready.get("artifact_id"), ready.get("sha256")) != (artifact, digest)
        or (spec.get("source_artifact_id"), spec.get("expected_sha256")) != (artifact, digest)
        or not radio.get("id")
        or radio["id"] != record.get("radio_run_id")
        or not radio.get("session_id")
        or set(bindings) != {"A", "B"}
        or radio.get("physical_bindings") != bindings
    ):
        return {
            **result,
            "reason": "The encoded artifact or radio reservation has a different owner",
        }
    transaction = radio.get("host_transaction") or {}
    if not isinstance(transaction, dict):
        return result
    first, last = ready.get("observed_ns"), transaction.get("start_ns")
    if (
        type(first) is not int
        or type(last) is not int
        or not window["start_ns"] <= first <= last <= window["end_ns"]
        or transaction.get("scope") != "host_configuration_through_readback_and_cleanup"
    ):
        return {**result, "reason": "The host handoff endpoints fall outside the bound transaction"}
    return {
        **result,
        "ready_ns": first,
        "reserved_ns": last,
        "elapsed_ns": last - first,
        "reason": None,
        "codec_job_id": ready["codec_job_id"],
        "artifact_id": artifact,
        "encoded_sha256": digest,
        "radio_run_id": radio["id"],
        "session_id": radio["session_id"],
    }


def _stage_memory_digest(projection):
    data = {key: value for key, value in projection.items() if key != "sha256"}
    canonical = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(canonical).hexdigest()


def verify_stage_memory(record):
    """Return the sealed idle-boundary projection for this saved voice run, if valid."""
    projection = record.get("stage_memory")
    if (
        not isinstance(projection, dict)
        or projection.get("scope") != STAGE_MEMORY_SCOPE
        or not isinstance(record.get("id"), str)
        or projection.get("run_id") != record["id"]
        or projection.get("continuous_coverage") is not False
        or projection.get("peaks_observed") is not False
        or not isinstance(projection.get("boundaries"), dict)
    ):
        return None
    try:
        if projection.get("sha256") == _stage_memory_digest(projection):
            return projection
    except (TypeError, ValueError):
        pass
    return None


def _seal_stage_memory(projection):
    projection["sha256"] = _stage_memory_digest(projection)
    return projection


def _stage_memory_plan(record):
    sender, receiver = record["sender"], record["receiver"]
    roles = {
        ("capture" if record["request"]["source"] == "microphone" else "reference_upload"): (
            sender,
        ),
        "sender_codec": (sender,),
        "encoded_transfer": ("A", "B"),
        "receiver_decode": (receiver,),
        "receiver_playback": (receiver,),
        **(
            {"equal_encoded_bytes": ("A", "B"), "standard_64_bytes": ("A", "B")}
            if record["request"]["include_comparisons"]
            else {}
        ),
    }
    return _seal_stage_memory(
        {
            "scope": STAGE_MEMORY_SCOPE,
            "run_id": record["id"],
            "capture_applicable": record["request"]["source"] == "microphone",
            "continuous_coverage": False,
            "peaks_observed": False,
            "active_workload_sampling": "unavailable; no stage-interior samples were acquired",
            "boundaries": {
                stage: {
                    edge: {
                        role: {
                            "status": "unavailable",
                            "reason": "The planned idle boundary was not reached",
                            "memory": None,
                        }
                        for role in bound_roles
                    }
                    for edge in ("before", "after")
                }
                for stage, bound_roles in roles.items()
            },
        }
    )


class VoiceRunRequest(StrictModel):
    source: Literal["reference", "microphone"]
    # "ptt": the sender's button press starts the microphone capture.
    trigger: Literal["host", "ptt"] = "host"
    reference_id: ArtifactID | None = None
    sample_count: int = Field(default=24000, ge=1, le=24000)
    direction: Literal["A_TO_B", "B_TO_A"] = "A_TO_B"
    security: Literal["aes128_gcm"] = "aes128_gcm"
    timeout_ms: int = Field(default=30000, ge=1000, le=3600000)
    radio: Radio = Field(default_factory=lambda: Radio(tx_power_dbm=2))
    link: Link = Field(default_factory=Link)
    include_comparisons: bool = True

    @model_validator(mode="after")
    def reference_selection(self):
        if (self.source == "reference") != (self.reference_id is not None):
            raise ValueError("Reference sources require a reference ID; microphones do not")
        if self.trigger == "ptt" and self.source != "microphone":
            raise ValueError("Push-to-talk starts only a microphone capture")
        return self


class VoiceReassemblyRequest(VoiceRunRequest):
    """Internal encoded-transfer workload which ends at verified reassembly."""

    include_comparisons: Literal[False] = False


class SustainedVoiceRequest(VoiceReassemblyRequest):
    source: Literal["reference"] = "reference"
    sample_count: Literal[24000] = 24000
    timeout_ms: Literal[90000] = 90000


class VoiceRuns:
    def __init__(self, store, nodes, artifacts, audio, radio):
        self.store, self.nodes = store, nodes
        self.artifacts, self.audio, self.radio = artifacts, audio, radio
        self.adapter = radio.adapter
        self.current = self.task = None
        self.cleaning_up = self.shutting_down = False
        self._voice04_clock_provider = None
        self.stop_lock = asyncio.Lock()
        self.directory = store.root / "voice_runs"
        self.directory.mkdir(exist_ok=True)
        store.db.execute(
            "CREATE TABLE IF NOT EXISTS voice_runs_v1 "
            "(id TEXT PRIMARY KEY, created_at TEXT NOT NULL, document TEXT NOT NULL)"
        )
        store.db.commit()
        for row in store.db.execute("SELECT document FROM voice_runs_v1").fetchall():
            record = json.loads(row[0])
            if record["status"] == "running":
                record.update(
                    status="interrupted",
                    finished_at=utc_now(),
                    error="Host restarted; voice work is not resumed",
                    cleanup={
                        "confirmed": False,
                        "reason": "Previous ownership/resources unconfirmed",
                    },
                )
                self.save_terminal(record)

    @property
    def busy(self):
        return self.current is not None

    def save(self, record):
        require_public_metadata(record)
        record["updated_at"] = utc_now()
        self.store.db.execute(
            "INSERT INTO voice_runs_v1 VALUES (?,?,?) ON CONFLICT(id) "
            "DO UPDATE SET document=excluded.document",
            (record["id"], record["created_at"], json.dumps(record)),
        )
        self.store.db.commit()

    def mount_voice04_clock(self, provider):
        """Mount reviewed local preparation through the host process, outside the HTTP model."""
        if self.busy or self.radio.busy:
            raise RuntimeError("Cannot replace VOICE-04 clock preparation during bench work")
        if provider is not None and not all(
            callable(getattr(provider, name, None)) for name in ("check_preparation", "prepare")
        ):
            raise TypeError("VOICE-04 requires a trusted paired clock preparation")
        self._voice04_clock_provider = provider

    def save_terminal(self, record):
        if record.get("voice_study_timing_required") or "voice_study_timing" in record:
            from .voice_study import retain_terminal_timing

            record["voice_study_timing"] = retain_terminal_timing(self, record)
        self.save(record)

    def get(self, identifier):
        row = self.store.db.execute(
            "SELECT document FROM voice_runs_v1 WHERE id=?", (identifier,)
        ).fetchone()
        if not row:
            raise ValueError("Unknown voice run")
        return json.loads(row[0])

    def snapshot(self):
        fields = (
            "id",
            "created_at",
            "finished_at",
            "status",
            "stage",
            "sender",
            "receiver",
            "request",
            "voice_study",
            "sample_count",
            "radio_run_id",
            "jobs",
            "comparisons",
            "delivery_verified",
            "source_observation",
            "playback_completed",
            "listening",
            "hardware_qualified",
            "cleanup",
            "error",
        )
        rows = self.store.db.execute(
            "SELECT document FROM voice_runs_v1 ORDER BY created_at DESC LIMIT 20"
        ).fetchall()
        return {
            "active_id": self.current["id"] if self.current else None,
            "runs": [
                {key: record.get(key) for key in fields}
                for row in rows
                for record in [json.loads(row[0])]
            ],
        }

    def reference(self, request):
        if request.source != "reference":
            return None, None
        reference = next(
            (value for value in self.store.references() if value["id"] == request.reference_id),
            None,
        )
        if reference is None:
            raise ValueError("Choose an uploaded reference")
        path = self.store.root / "audio" / f"{reference['id']}.wav"
        try:
            with path.open("rb") as source:
                content = source.read(1048577)
            if len(content) > 1048576 or hashlib.sha256(content).hexdigest() != reference["sha256"]:
                raise ValueError("Saved reference failed integrity verification")
            with wave.open(io.BytesIO(content), "rb") as wav:
                if (
                    wav.getnchannels(),
                    wav.getsampwidth(),
                    wav.getframerate(),
                    wav.getnframes(),
                ) != (1, 2, 8000, reference["sample_count"]):
                    raise ValueError("Reference must retain its 8 kHz mono PCM format/count")
                pcm = wav.readframes(wav.getnframes())
            if len(pcm) != reference["sample_count"] * 2:
                raise ValueError("Reference PCM is truncated")
        except (OSError, wave.Error, EOFError) as exc:
            raise ValueError("Uploaded reference file is unavailable/invalid") from exc
        return reference, pcm

    @staticmethod
    def radio_request(request, artifact_id, samples, expected_sha256):
        selected = (
            FixedRateRadioRunRequest
            if isinstance(request, SustainedVoiceRequest)
            else EncodedRadioRunRequest
        )
        return selected(
            direction=request.direction,
            radio=request.radio,
            link=request.link,
            timeout_ms=request.timeout_ms,
            message_bytes=((samples + 159) // 160) * 8,
            source_artifact_id=artifact_id,
            sample_count=samples,
            expected_sha256=expected_sha256,
        )

    def preflight(self, request):
        blockers = []
        try:
            reference, _ = self.reference(request)
            samples = reference["sample_count"] if reference else request.sample_count
            transport = self.radio_request(
                request, "00000000-0000-0000-0000-000000000000", samples, "0" * 64
            )
            blockers.extend(self.radio.preflight(transport)["blockers"])
        except ValueError as exc:
            blockers.append(str(exc))
            samples = request.sample_count
        sender, receiver = ("A", "B") if request.direction == "A_TO_B" else ("B", "A")
        reassembly_only = isinstance(request, VoiceReassemblyRequest)
        targets = [(sender, ("audio.encode", "audio.decode"))]
        if not reassembly_only:
            targets.append((receiver, ("audio.decode",)))
        for role, commands in targets:
            node = self.nodes[role]
            try:
                for name in commands:
                    codec_contract_v2.require_capability(
                        node.identity.capabilities if node.identity else None,
                        node.health.capability_availability if node.health else None,
                        name,
                    )
                if role == receiver or request.source == "microphone":
                    audio_contract_v2.require_capability(
                        node.identity.capabilities,
                        node.health.capability_availability,
                        "audio.play" if role == receiver else "audio.capture",
                    )
                if role == sender and request.trigger == "ptt":
                    ptt_contract_v2.require_capability(
                        node.identity.capabilities, node.health.capability_availability
                    )
            except (ValueError, AttributeError) as exc:
                purpose = (
                    "receiver decode/playback"
                    if role == receiver
                    else "source codec/push-to-talk capture"
                    if request.trigger == "ptt"
                    else "source codec/capture"
                    if request.source == "microphone"
                    else "source codec"
                )
                blockers.append(f"Node {role} ({purpose}): {exc}")
        return {
            "ready": not blockers,
            "blockers": list(dict.fromkeys(blockers)),
            "sample_count": samples,
            "encoded_bytes": ((samples + 159) // 160) * 8,
            "hardware_qualified": False,
        }

    async def start(
        self,
        request,
        *,
        study_binding=None,
        _fixed_source_clock_owner=None,
        _expected_clock_acquisition=None,
    ):
        if _expected_clock_acquisition not in (None, "ready", "unavailable", "not_applicable"):
            raise ValueError("Unknown VOICE-04 clock acquisition selection")
        if _expected_clock_acquisition == "not_applicable" and request.source != "reference":
            raise ValueError("Microphone acquisition requires a reviewed clock selection")
        if _fixed_source_clock_owner is not None:
            from .voice03_clock_owner import Voice03ClockOwner

            if type(request) is not SustainedVoiceRequest or not isinstance(
                _fixed_source_clock_owner, Voice03ClockOwner
            ):
                raise ValueError("The private clock owner requires the fixed-rate voice workload")
        if self.busy:
            raise RuntimeError("Another voice job owns the bench")
        started_ns = monotonic_ns()
        for node in self.nodes.values():
            if node.connected:
                await node.request("status.get")
        ready = self.preflight(request)
        if not ready["ready"]:
            raise ValueError("; ".join(ready["blockers"]))
        reference, pcm = self.reference(request)
        bindings = {role: self.adapter.bind(role) for role in self.nodes}
        before = {}
        for role, binding in bindings.items():
            inventory = await self.adapter.request(binding, "artifact.list")
            before[role] = [file["artifact_id"] for file in inventory["artifacts"]]
        identities = {
            role: self.adapter.current(binding).identity.model_dump()
            for role, binding in bindings.items()
        }
        sender, receiver = ("A", "B") if request.direction == "A_TO_B" else ("B", "A")
        identifier = str(uuid4())
        record = {
            "id": identifier,
            "host_transaction": {
                "scope": VOICE_HOST_SCOPE,
                "voice_run_id": identifier,
                "start_ns": started_ns,
                "end_ns": None,
                "elapsed_ns": None,
                "encoded_ready": None,
            },
            "created_at": utc_now(),
            "finished_at": None,
            "status": "running",
            "stage": "source",
            "request": request.model_dump(),
            "workload": "fixed_rate_encoded"
            if isinstance(request, SustainedVoiceRequest)
            else "encoded_reassembly"
            if isinstance(request, VoiceReassemblyRequest)
            else "voice_playback",
            "reference": reference,
            "sample_count": ready["sample_count"],
            "sender": sender,
            "receiver": receiver,
            "identities": identities,
            "physical_bindings": bindings,
            "before_artifacts": before,
            "owned": {role: {} for role in self.nodes},
            "host_version": __version__,
            "host_source_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            "jobs": {},
            "radio_run_id": None,
            "comparisons": {},
            "delivery_verified": False,
            "playback_completed": False,
            "listening": {"heard": "not_checked", "notes": "", "recorded_at": None},
            "hardware_qualified": False,
            "cleanup": None,
            "error": None,
            "failure_stage": None,
            "wire_bytes": 0,
        }
        if type(request) is VoiceRunRequest:
            record["stage_memory"] = _stage_memory_plan(record)
        if study_binding is not None:
            record["voice_study"] = study_binding
            if request.source == "microphone":
                record["voice_study_timing_required"] = True
                record["voice_study_timing"] = None
        if _fixed_source_clock_owner is not None:
            _fixed_source_clock_owner.bind_voice(record)
        clock_owner = None
        if (
            record.get("voice_study_timing_required")
            and _expected_clock_acquisition != "unavailable"
        ):
            from .voice04_clock_owner import Voice04ClockOwner
            from .voice_study import clock_acquisition

            selected_clock = clock_acquisition(self, request, study_binding, bindings=bindings)
            if selected_clock["status"] == "ready":
                clock_owner = Voice04ClockOwner(self._voice04_clock_provider, self, record, request)
                record["voice04_clock_requested"] = True
        if _expected_clock_acquisition == "ready" and clock_owner is None:
            raise ValueError("Reviewed VOICE-04 clock preparation changed. Check the case again.")
        self.current = record
        self.cleaning_up = False
        self.save(record)
        options = {}
        if _fixed_source_clock_owner is not None:
            options["_fixed_source_clock_owner"] = _fixed_source_clock_owner
        if clock_owner is not None:
            options["_voice_clock_owner"] = clock_owner
        self.task = asyncio.create_task(self.run(record, request, pcm, **options))
        return record.copy()

    def wire(self, record, role, value):
        require_public_metadata(value)
        content = (
            json.dumps({"recorded_at": utc_now(), "role": role, **value}, separators=(",", ":"))
            + "\n"
        ).encode()
        if record["wire_bytes"] + len(content) > 1048576:
            raise ValueError("Voice control evidence exceeds 1 MiB")
        with (self.directory / f"{record['id']}.ndjson").open("ab") as output:
            output.write(content)
        record["wire_bytes"] += len(content)

    async def command(self, record, role, name, args=None):
        return await self.adapter.request(
            record["physical_bindings"][role],
            name,
            args,
            on_record=lambda value: self.wire(record, role, value),
        )

    def retain_memory_status(self, record, stage, edge, role, status, *, child_id=None):
        projection = record.get("stage_memory")
        if projection is None:
            return
        binding = record["physical_bindings"][role]
        target = projection["boundaries"][stage][edge]
        try:
            if (
                not status
                or status["node_role"] != role
                or status["state"] != "idle"
                or status["operation_id"] is not None
                or status["run_id"] is not None
                or status["security_ready"]
                or type(status["uptime_us"]) is not int
                or status["uptime_us"] < 0
            ):
                raise ValueError("Readback did not confirm the expected idle boundary")
            observed = v2.Memory.model_validate(status["memory"]).model_dump()
            before = projection["boundaries"][stage]["before"][role]
            if (
                edge == "after"
                and before["status"] == "observed"
                and (status["uptime_us"] < before["node_uptime_us"])
            ):
                raise ValueError("Node uptime regressed within the stage")
        except (KeyError, TypeError, ValueError):
            target[role] = {
                "status": "unavailable",
                "physical_binding": binding,
                "child_id": child_id,
                "reason": "An attributable idle status/memory readback was unavailable",
                "memory": None,
            }
        else:
            target[role] = {
                "status": "observed",
                "physical_binding": binding,
                "node_uptime_us": status["uptime_us"],
                "child_id": child_id,
                "reason": None,
                "memory": observed,
            }
        _seal_stage_memory(projection)

    async def sample_memory_boundary(self, record, stage, edge, child_id=None):
        projection = record.get("stage_memory")
        if projection is None:
            return
        for role in projection["boundaries"][stage][edge]:
            observed = None
            if not (self.radio.busy or self.audio.busy or self.artifacts.busy):
                try:
                    async with asyncio.timeout(MEMORY_BOUNDARY_TIMEOUT_S):
                        observed = await self.adapter.request(
                            record["physical_bindings"][role],
                            "status.get",
                            timeout=MEMORY_BOUNDARY_TIMEOUT_S,
                            retries=0,
                        )
                except (OSError, TimeoutError, ValueError):
                    pass
            self.retain_memory_status(record, stage, edge, role, observed, child_id=child_id)

    async def wait(self, record, service, identifier):
        while True:
            self.check_bindings(record)
            child = service.get(identifier)
            if child["status"] != "running" and not service.busy:
                if child["status"] != "completed":
                    raise ValueError(
                        f"Voice stage {record['stage']} {child['status']}: {child.get('error')}"
                    )
                return child
            await asyncio.sleep(0.01)

    def check_bindings(self, record):
        for binding in record["physical_bindings"].values():
            self.adapter.current(binding)

    async def audio_child(self, record, job, *, expected_manifest=None, radio_scope=None):
        action = AUDIO_ACTIONS[job]
        role = record["receiver"] if job in ("decode", "playback") else record["sender"]
        self.check_bindings(record)
        options = {"_retained_radio_idle": radio_scope(role)} if radio_scope is not None else {}
        if expected_manifest is None:
            ptt = record["request"].get("trigger") == "ptt"
            child = await self.audio.start(
                role, action, sample_count=record["sample_count"], wait_for_ptt=ptt, **options
            )
        else:
            child = await self.audio.start(
                role, action, artifact_id=expected_manifest["artifact_id"], **options
            )
        identifier = child["id"]
        record["jobs"][job] = identifier
        self.save(record)

        def check(child):
            _, provenance = self._saved_audio_stage(record, job, child=child)
            if not provenance["verified"]:
                raise ValueError(provenance["reason"])
            if expected_manifest is None and child.get("sample_count") != record["sample_count"]:
                raise ValueError("The owned capture differs from the requested sample count")
            if expected_manifest is not None and (
                child.get("source_manifest") != expected_manifest
                or child.get("sample_count") != expected_manifest["sample_count"]
            ):
                raise ValueError(f"The owned {action} input differs from its verified manifest")

        # The child task has not been dispatched when its start method returns.
        self.check_bindings(record)
        check(child)
        child = await self.wait(record, self.audio, identifier)
        check(child)
        return child

    @staticmethod
    def check_radio_child(record, child, request):
        if (
            child["id"] != record["radio_run_id"]
            or child["physical_bindings"] != record["physical_bindings"]
            or (child["sender"], child["receiver"]) != (record["sender"], record["receiver"])
            or child["plan"] != request.plan().model_dump()
            or child["security"]["profile"] != request.security
        ):
            raise ValueError("Protected transport differs from the owned voice source or bindings")

    @staticmethod
    def check_reference_upload(record, child):
        sender = record["sender"]
        if (
            child["id"] != record["jobs"]["source_upload"]
            or child["role"] != sender
            or child["direction"] != "upload"
            or child["physical_binding"] != record["physical_bindings"][sender]
        ):
            raise ValueError("Reference upload differs from the owned sender binding")

    def own(self, record, role, identifier, manifest=None):
        if identifier and identifier not in record["before_artifacts"][role]:
            entry = record["owned"][role].setdefault(
                identifier, {"manifest": None, "retired": False}
            )
            if manifest is not None:
                entry["manifest"] = manifest

    def collect_local_job(self, record, name, identifier):
        if name == "source_upload":
            child = self.artifacts.get(identifier)
            self.check_reference_upload(record, child)
            self.own(record, record["sender"], child["artifact_id"], child.get("manifest"))
            return
        child, provenance = self._saved_audio_stage(record, name)
        if not provenance["verified"]:
            raise ValueError(provenance["reason"])
        role = child["role"]
        if child["action"] == "capture":
            self.own(
                record,
                role,
                child["artifact_id"],
                ((child.get("node_result") or {}).get("result") or {}).get("artifact"),
            )
        for entry in child.get("codec_artifacts", {}).values():
            self.own(record, role, entry["manifest"]["artifact_id"], entry["manifest"])
        for output_id in child.get("planned_output_ids", {}).values():
            self.own(record, role, output_id)

    def collect(self, record):
        unavailable = []
        for name, identifier in record["jobs"].items():
            try:
                self.collect_local_job(record, name, identifier)
            except Exception as exc:
                unavailable.append(f"{name} custody unconfirmed ({exc})")
        radio_jobs = [("encoded RF", record["radio_run_id"])]
        radio_jobs.extend(
            (name, value["radio_run_id"]) for name, value in record["comparisons"].items()
        )
        for name, identifier in radio_jobs:
            if identifier is None:
                continue
            try:
                child = self.radio.get(identifier)
                if (
                    child["id"] != identifier
                    or child["physical_bindings"] != record["physical_bindings"]
                ):
                    raise ValueError("Radio artifacts differ from the owned voice bindings")
                for role, prepared in child["prepared"].items():
                    self.own(record, role, prepared["artifact_id"])
                for role, manifest in child["readback_manifests"].items():
                    self.own(record, role, manifest["artifact_id"], manifest)
            except Exception as exc:
                unavailable.append(f"{name} custody unconfirmed ({exc})")
        self.save(record)
        if unavailable:
            raise ValueError(". ".join(unavailable))

    async def retire(self, record, role, identifiers=None):
        files = (await self.command(record, role, "artifact.list"))["artifacts"]
        current = {file["artifact_id"]: file for file in files}
        for identifier, entry in record["owned"][role].items():
            if entry["retired"] or (identifiers is not None and identifier not in identifiers):
                continue
            actual, expected = current.get(identifier), entry["manifest"]
            if actual is not None:
                if actual["in_use"] or (
                    expected
                    and any(
                        actual[key] != expected[key] for key in ("sha256", "length_bytes", "format")
                    )
                ):
                    raise ValueError(
                        "Owned node artifact changed or is still in use; retirement is unconfirmed"
                    )
                await self.command(record, role, "artifact.delete", {"artifact_id": identifier})
            entry["retired"] = True
        self.save(record)

    async def disconnect_for_cleanup(self, record, role):
        try:
            node = self.adapter.current(record["physical_bindings"][role])
            await node.close(release=False)
        except (OSError, ValueError, TimeoutError) as exc:
            return f"Disconnect unconfirmed: {exc}"
        return "Connection closed"

    async def cleanup(self, record):
        notes, confirmed = {}, True
        radio_ids = {record["radio_run_id"]} | {
            comparison["radio_run_id"] for comparison in record["comparisons"].values()
        }
        for name, active_id, owned_ids, stop in (
            (
                "radio",
                lambda: self.radio.current["id"] if self.radio.busy else None,
                radio_ids,
                self.radio.stop,
            ),
            (
                "audio",
                lambda: self.audio.record["id"] if self.audio.busy else None,
                record["jobs"].values(),
                self.audio.stop,
            ),
            (
                "transfer",
                lambda: self.artifacts.active,
                (record["jobs"].get("source_upload"),),
                self.artifacts.cancel,
            ),
        ):
            identifier = active_id()
            if identifier is None:
                continue
            try:
                if identifier not in owned_ids:
                    raise ValueError("Active child is outside this voice run")
                await stop(identifier)
            except Exception as exc:
                confirmed = False
                notes[name] = str(exc)
        try:
            self.collect(record)
        except Exception as exc:
            confirmed = False
            notes["children"] = str(exc)
        if self.radio.busy or self.audio.busy or self.artifacts.busy:
            return {"confirmed": False, "nodes": notes}
        for role in self.nodes:
            try:
                status = await self.command(record, role, "status.get")
                if status["state"] != "idle" or status["run_id"] or status["security_ready"]:
                    raise ValueError("Node did not confirm idle with retired session keys")
                await self.retire(record, role)
                notes[role] = "idle; keys retired; job-owned artifacts retired"
            except (ValueError, TimeoutError, OSError) as exc:
                confirmed = False
                disconnected = await self.disconnect_for_cleanup(record, role)
                notes[role] = f"Unconfirmed: {exc}. {disconnected}"
        if confirmed:
            for name, identifier in record["jobs"].items():
                if name != "source_upload":
                    child = self.audio.get(identifier)
                    child["node_artifacts_retired"] = True
                    self.audio.save(child)
        return {"confirmed": confirmed, "nodes": notes}

    async def prepare_source(self, record, request, pcm, *, radio_scope=None):
        sender = record["sender"]
        record["stage"] = "source"
        source_stage = "reference_upload" if request.source == "reference" else "capture"
        await self.sample_memory_boundary(record, source_stage, "before")
        if request.source == "reference":
            self.check_bindings(record)
            child = await self.artifacts.start_upload(
                sender, pcm, format="pcm_s16le_8000_mono", name=record["reference"]["name"]
            )
            record["jobs"]["source_upload"] = child["id"]
            self.save(record)
            self.check_bindings(record)
            self.check_reference_upload(record, child)
            child = await self.wait(record, self.artifacts, child["id"])
            self.check_reference_upload(record, child)
            source_manifest = child["manifest"]
        else:
            if request.trigger == "ptt":
                record["stage"] = "waiting_ptt"
                self.save(record)
            child = await self.audio_child(record, "source_audio", radio_scope=radio_scope)
            record["stage"] = "source"
            source_manifest = child["node_result"]["result"]["artifact"]
        await self.sample_memory_boundary(record, source_stage, "after", child["id"])
        record["stage"] = "encoding"
        await self.sample_memory_boundary(record, "sender_codec", "before")
        local = await self.audio_child(
            record, "codec", expected_manifest=source_manifest, radio_scope=radio_scope
        )
        await self.sample_memory_boundary(record, "sender_codec", "after", local["id"])
        if not local["verified_roundtrip"]:
            raise ValueError("Local codec files were not independently verified")
        encoded = local["codec_artifacts"]["encoded"]["manifest"]
        record["host_transaction"]["encoded_ready"] = {
            "observed_ns": monotonic_ns(),
            "codec_job_id": local["id"],
            "artifact_id": encoded["artifact_id"],
            "sha256": encoded["sha256"],
        }
        self.collect(record)
        await self.retire(
            record, sender, {local["codec_artifacts"]["decoded"]["manifest"]["artifact_id"]}
        )
        return local, encoded

    async def receive_encoded(
        self, record, request, transported, local, encoded, *, radio_scope=None
    ):
        receiver = record["receiver"]
        if (
            not transported["verification"]["bytes_equal"]
            or transported["verification"]["sha256"] != encoded["sha256"]
        ):
            raise ValueError("Complete encoded byte verification is required before decoding")
        recovered = transported["readback_manifests"][receiver]
        with self.radio.content(transported["id"], "recovered").open("rb") as content:
            recovered_bytes = content.read(encoded["length_bytes"] + 1)
        if (
            recovered["sha256"] != encoded["sha256"]
            or recovered["length_bytes"] != encoded["length_bytes"]
            or recovered["sample_count"] != encoded["sample_count"]
            or recovered["source_artifact_id"] != encoded["artifact_id"]
            or recovered_bytes != self.audio.codec_content(local["id"], "encoded")
        ):
            raise ValueError("Retained RF bytes and manifest differ from the encoded source")
        record["delivery_verified"] = True
        self.collect(record)
        await self.sample_memory_boundary(record, "encoded_transfer", "after", transported["id"])
        if not isinstance(request, VoiceReassemblyRequest):
            record["stage"] = "decoding"
            await self.sample_memory_boundary(record, "receiver_decode", "before")
            decoded = await self.audio_child(
                record,
                "decode",
                expected_manifest=recovered,
                radio_scope=radio_scope,
            )
            await self.sample_memory_boundary(record, "receiver_decode", "after", decoded["id"])
            if not decoded["verified_codec_stage"]:
                raise ValueError("Receiver PCM did not pass decode/readback verification")
            self.audio.codec_content(decoded["id"], "decoded")
            record["stage"] = "playing"
            await self.sample_memory_boundary(record, "receiver_playback", "before")
            played = await self.audio_child(
                record,
                "playback",
                expected_manifest=decoded["codec_artifacts"]["decoded"]["manifest"],
                radio_scope=radio_scope,
            )
            self.audio.link_playback(decoded["id"], played["id"])
            record["playback_completed"] = True
            self.collect(record)
            await self.sample_memory_boundary(record, "receiver_playback", "after", played["id"])

    async def run(
        self, record, request, pcm, *, _fixed_source_clock_owner=None, _voice_clock_owner=None
    ):
        outcome = "failed"
        try:
            self.check_bindings(record)
            async with asyncio.timeout(
                request.timeout_ms / 1000 * (3 if request.include_comparisons else 1) + 300
            ):
                if _voice_clock_owner is not None:
                    reserved = self.radio_request(
                        request,
                        "00000000-0000-0000-0000-000000000000",
                        record["sample_count"],
                        "0" * 64,
                    )
                    record["stage"] = "clock_readiness"
                    child = await self.radio.start(reserved, _voice_clock_owner=_voice_clock_owner)
                    record["radio_run_id"] = child["id"]
                    self.save(record)
                    await self.wait(record, self.radio, child["id"])
                    outcome = "completed"
                    return
                local, encoded = await self.prepare_source(record, request, pcm)
                record["stage"] = "transferring"
                for role in self.nodes:
                    status = await self.command(record, role, "status.get")
                    self.retain_memory_status(record, "encoded_transfer", "before", role, status)
                radio_request = self.radio_request(
                    request, encoded["artifact_id"], encoded["sample_count"], encoded["sha256"]
                )
                clock_options = {}
                if _fixed_source_clock_owner is not None:
                    _fixed_source_clock_owner.bind_radio_source(radio_request)
                    clock_options["_fixed_source_clock_owner"] = _fixed_source_clock_owner
                self.check_bindings(record)
                child = await self.radio.start(radio_request, **clock_options)
                record["radio_run_id"] = child["id"]
                self.save(record)
                self.check_radio_child(record, child, radio_request)
                transported = await self.wait(record, self.radio, child["id"])
                self.check_radio_child(record, transported, radio_request)
                if isinstance(request, SustainedVoiceRequest):
                    record["source_observation"] = transported["source_observation"]
                    record["delivery_verified"] = (
                        record["source_observation"]["delivery"]["assessment"] == "verified"
                    )
                    self.collect(record)
                    outcome = "completed"
                    return
                await self.receive_encoded(record, request, transported, local, encoded)
                if request.include_comparisons:
                    record["stage"] = "comparisons"
                    for basis, length in (
                        ("equal_encoded_bytes", encoded["length_bytes"]),
                        ("standard_64_bytes", 64),
                    ):
                        for role in self.nodes:
                            status = await self.command(record, role, "status.get")
                            self.retain_memory_status(record, basis, "before", role, status)
                        self.check_bindings(record)
                        child = await self.radio.start(
                            RadioRunRequest(
                                security="aes128_gcm",
                                direction=request.direction,
                                message_bytes=length,
                                timeout_ms=request.timeout_ms,
                                radio=request.radio,
                                link=request.link,
                            )
                        )
                        record["comparisons"][basis] = {
                            "basis": basis,
                            "message_bytes": length,
                            "radio_run_id": child["id"],
                        }
                        self.save(record)
                        compared = await self.wait(record, self.radio, child["id"])
                        await self.sample_memory_boundary(record, basis, "after", child["id"])
                        self.collect(record)
                        for role, manifest in compared["readback_manifests"].items():
                            await self.retire(record, role, {manifest["artifact_id"]})
                outcome = "completed"
        except asyncio.CancelledError:
            outcome = "interrupted" if self.shutting_down else "cancelled"
            record.update(
                error="Host stopped voice work",
                failure_stage=record["stage"],
            )
        except Exception as exc:
            try:
                self.check_bindings(record)
            except ValueError:
                outcome = "interrupted"
            record.update(
                error=str(exc) or type(exc).__name__,
                failure_stage=record["stage"],
            )
        finally:
            self.cleaning_up = True
            try:
                record["cleanup"] = await asyncio.wait_for(self.cleanup(record), 30)
                if (_fixed_source_clock_owner or _voice_clock_owner) and record["radio_run_id"]:
                    child = self.radio.get(record["radio_run_id"])
                    fence = child.get("clock_fence") or {"confirmed": False}
                    record["cleanup"]["clock_fence"] = fence
                    if fence["confirmed"] is not True:
                        record["cleanup"]["confirmed"] = False
            except (Exception, asyncio.CancelledError) as exc:
                notes = {}
                for role in self.nodes:
                    notes[role] = await self.disconnect_for_cleanup(record, role)
                record["cleanup"] = {
                    "confirmed": False,
                    "reason": str(exc) or type(exc).__name__,
                    "nodes": notes,
                }
            record["status"] = outcome
            record["stage"] = "finished"
            if not record["cleanup"]["confirmed"] and record["status"] == "completed":
                record.update(
                    status="failed", error="Voice cleanup did not confirm resource retirement"
                )
            record["finished_at"] = utc_now()
            _finish_host_transaction(record)
            self.save_terminal(record)
            self.current = self.task = None
            self.cleaning_up = False

    def content(self, identifier, kind, as_wav=False):
        return self._content(self.get(identifier), kind, as_wav)

    def _content(self, record, kind, as_wav=False):
        if kind in ("source", "encoded"):
            if "codec" not in record["jobs"]:
                raise ValueError("Voice source/encoded files are not verified")
            return self.audio.codec_content(record["jobs"]["codec"], kind, as_wav)
        if kind == "decoded":
            if "decode" not in record["jobs"]:
                raise ValueError("Receiver PCM is not verified")
            return self.audio.codec_content(record["jobs"]["decode"], "decoded", as_wav)
        if kind == "recovered" and not as_wav and record["radio_run_id"]:
            radio = self.radio.get(record["radio_run_id"])
            if not (radio.get("verification") or {}).get("bytes_equal"):
                raise ValueError("Recovered encoded content is not verified")
            data = self.radio.content(radio["id"], "recovered").read_bytes()
            if (
                len(data) != radio["verification"]["length_bytes"]
                or hashlib.sha256(data).hexdigest() != radio["verification"]["sha256"]
            ):
                raise ValueError("Saved recovered voice file failed integrity verification")
            return data
        raise ValueError(
            "Choose a verified source/encoded/recovered/decoded file; WAV requires PCM"
        )

    def _saved_audio_stage(self, record, job, *, child=None):
        """Resolve the saved audio child and check which voice-stage clock it belongs to."""
        role = record["receiver"] if job in ("decode", "playback") else record["sender"]
        expected = (record.get("identities") or {}).get(role) or {}
        identity_fields = ("device_id", "boot_id")
        expected = {
            "role": role,
            "action": AUDIO_ACTIONS[job],
            **{key: expected.get(key) for key in identity_fields},
        }
        child_id = record["jobs"].get(job)
        observed = reason = None
        if child_id:
            try:
                if child is None:
                    child = self.audio.get(child_id)
            except ValueError:
                reason = "Linked audio operation is unavailable"
            else:
                identity = child.get("identity")
                identity = identity if isinstance(identity, dict) else {}
                observed = {
                    "role": child.get("role"),
                    "action": child.get("action"),
                    **{key: identity.get(key) for key in identity_fields},
                }
                if child.get("id") != child_id:
                    reason = "Linked audio operation identity does not match this voice stage"
                elif observed["role"] != role:
                    reason = "Saved audio role does not match this voice stage"
                elif observed["action"] != expected["action"]:
                    reason = "Saved audio action does not match this voice stage"
                elif not all(
                    isinstance(binding[key], str) and binding[key]
                    for binding in (expected, observed)
                    for key in identity_fields
                ):
                    reason = "Saved audio device or boot identity is unavailable"
                elif observed != expected:
                    reason = "Saved audio device or boot differs from this voice stage"
                else:
                    bound = (record.get("physical_bindings") or {}).get(role) or {}
                    actual = child.get("physical_binding") or {}
                    connection = bound.get("connection_id")
                    if not isinstance(connection, str) or not connection:
                        reason = "Saved voice connection identity is unavailable"
                    elif actual != bound or any(
                        bound.get(key) != expected[key] for key in ("role", "device_id", "boot_id")
                    ):
                        reason = "Audio operation differs from the saved voice connection"
        return child, {
            "verified": child is not None and reason is None,
            "expected": expected,
            "observed": observed,
            "reason": reason,
        }

    def _saved_playback_link_reason(self, voice, playback):
        decode, provenance = self._saved_audio_stage(voice, "decode")
        if not provenance["verified"]:
            return provenance["reason"] or "Linked receiver decode is unavailable"
        try:
            decoded, _, _ = self.audio.verify_playback_link(decode["id"], playback["id"])
        except (RuntimeError, ValueError) as exc:
            return str(exc)
        except KeyError:
            return "Saved receiver playback link is missing required evidence"
        if not any(
            observation.get("stage") == "decoded"
            and observation.get("operation_id") == playback["id"]
            and observation.get("artifact_id") == playback["artifact_id"]
            and observation.get("node_result") == playback.get("node_result")
            for observation in decoded["playback_observations"]
        ):
            return "Receiver playback has no matching saved decode observation"
        return None

    def inspect(self, identifier):
        return self._inspect_record(self.get(identifier))

    def _inspect_record(self, record):
        files = {}
        for kind in ("source", "encoded", "recovered", "decoded"):
            try:
                content = self._content(record, kind)
                if kind == "recovered":
                    manifest = self.radio.get(record["radio_run_id"])["readback_manifests"][
                        record["receiver"]
                    ]
                else:
                    job = record["jobs"]["decode" if kind == "decoded" else "codec"]
                    manifest = self.audio.get(job)["codec_artifacts"][kind]["manifest"]
                files[kind] = {
                    "manifest": manifest,
                    "available": True,
                    "length_bytes": len(content),
                    "sha256": hashlib.sha256(content).hexdigest(),
                    "pcm": inspect_pcm(content, record["sample_count"])
                    if kind in ("source", "decoded")
                    else None,
                }
            except (ValueError, OSError) as exc:
                files[kind] = {"available": False, "error": str(exc)}

        stages = []
        for name, job, transform in (
            ("capture", "source_audio", None),
            ("encode", "codec", "encode"),
            ("sender_decode_check", "codec", "decode"),
            ("receiver_decode", "decode", "decode"),
            ("playback", "playback", None),
        ):
            child_id = record["jobs"].get(job)
            child, provenance = self._saved_audio_stage(record, job)
            if job == "playback" and provenance["verified"] and child["status"] == "completed":
                reason = self._saved_playback_link_reason(record, child)
                provenance.update(verified=reason is None, reason=reason)
            terminal = (
                child.get("codec_operations", {}).get(transform)
                if transform and child
                else child.get("node_result")
                if child
                else None
            ) or {}
            result = terminal.get("result") or {}
            observed_status = (
                terminal.get("status") or child["status"]
                if child and (not transform or terminal)
                else "not_started"
            )
            error = child.get("error") if child and observed_status != "completed" else None
            provenance.update(
                observed_status=observed_status if child else None, observed_error=error
            )
            reason = provenance["reason"]
            identity = provenance["expected"] if reason is None else {}
            timing = result if provenance["verified"] else {}
            timing_scope = timing.get("timing_scope")
            started, finished = timing.get("started_us"), timing.get("finished_us")
            if job in ("source_audio", "playback") and (
                audio_contract_v2.controller_window(timing) is None
            ):
                started, finished, timing_scope = None, None, None
            stages.append(
                {
                    "name": name,
                    "job_id": child_id,
                    "status": "unavailable" if reason else observed_status,
                    "error": reason or error,
                    "result": result or None,
                    "provenance": provenance,
                    "timing": {
                        "basis": "node_monotonic_us" if "duration_us" in timing else "unavailable",
                        "role": provenance["expected"]["role"],
                        "device_id": identity.get("device_id"),
                        "boot_id": identity.get("boot_id"),
                        "started_us": started,
                        "finished_us": finished,
                        "timing_scope": timing_scope,
                        "duration_us": timing.get("duration_us"),
                        "components_us": {
                            key: timing[key]
                            for key in ("setup_us", "conversion_us", "codec_us", "finalize_us")
                            if key in timing
                        },
                        "reason": reason,
                    },
                    "host_created_at": child.get("created_at") if child else None,
                    "host_finished_at": child.get("finished_at") if child else None,
                }
            )

        def radio_view(run_id):
            if not run_id:
                return None
            run = self.radio.get(run_id)
            return {
                key: run.get(key)
                for key in (
                    "id",
                    "session_id",
                    "status",
                    "stage",
                    "plan",
                    "verification",
                    "accounting",
                    "physical_bindings",
                    "host_transaction",
                    "security",
                    "summaries",
                    "signal",
                    "applied_settings",
                    "error",
                    "cleanup",
                    "rf_window_closed_at",
                )
            }

        radio_error = None
        try:
            radio = radio_view(record["radio_run_id"])
        except ValueError as exc:
            radio, radio_error = None, str(exc)
        window = _voice_host_window(record)
        encode_stage = next(stage for stage in stages if stage["name"] == "encode")
        if record.get("workload", "voice_playback") == "voice_playback":
            stages.append(voice_quality.sender_artifact_wait(self, record, files, encode_stage))
        return {
            "record": record,
            "files": files,
            "stages": stages,
            "radio": radio,
            "radio_error": radio_error,
            "host_timing": {
                "clock": "host_monotonic_ns",
                "voice_transaction": window,
                "encoded_radio_handoff": _encoded_handoff(
                    record, window, radio, files["encoded"], encode_stage
                ),
            },
            "comparisons": {
                basis: {**entry, "run": radio_view(entry["radio_run_id"])}
                for basis, entry in record["comparisons"].items()
            },
            "encoded_integrity": {
                "verified": bool(
                    record["delivery_verified"]
                    and files["encoded"]["available"]
                    and files["recovered"]["available"]
                    and files["encoded"]["sha256"] == files["recovered"]["sha256"]
                    and files["encoded"]["length_bytes"] == files["recovered"]["length_bytes"]
                ),
                "basis": "historical_exact_readback_and_current_saved_file_hashes",
            },
            "one_way_latency": {
                "valid": False,
                "value_us": None,
                "reason": "Valid cross-node clock calibration is not available for this workflow",
            },
        }

    def listening(self, identifier, heard, notes):
        record = self.get(identifier)
        if record["status"] == "running":
            raise RuntimeError("Record listening after voice work finishes")
        if not record["playback_completed"] or "playback" not in record["jobs"]:
            raise ValueError("There is no completed receiver playback to annotate")
        playback, playback_provenance = self._saved_audio_stage(record, "playback")
        decode, decode_provenance = self._saved_audio_stage(record, "decode")
        for provenance in (playback_provenance, decode_provenance):
            if not provenance["verified"]:
                raise ValueError(provenance["reason"] or "Linked receiver audio is unavailable")
        self.audio.verify_playback_link(decode["id"], playback["id"])
        played = self.audio.listening(playback["id"], heard, notes)
        self.audio.link_playback(decode["id"], played["id"])
        record["listening"] = played["listening"]
        self.save(record)
        return record

    async def stop(self, identifier=None):
        async with self.stop_lock:
            if not self.busy:
                return self.get(identifier) if identifier else None
            if identifier is not None and identifier != self.current["id"]:
                raise ValueError("This voice run is not active")
            identifier, task = self.current["id"], self.task
            if not self.cleaning_up:
                task.cancel()
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                if not task.cancelled():
                    raise
                record = self.current
                if record:
                    record.update(
                        status="interrupted" if self.shutting_down else "cancelled",
                        error="Host stopped before voice start",
                        finished_at=utc_now(),
                        cleanup={"confirmed": True, "reason": "No child work started"},
                    )
                    _finish_host_transaction(record)
                    self.save_terminal(record)
                    self.current = self.task = None
            return self.get(identifier)

    async def close(self):
        self.shutting_down = True
        if self.busy:
            await self.stop()
