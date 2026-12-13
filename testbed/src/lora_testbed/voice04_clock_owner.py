"""Own one authored microphone clip inside its paired protected clock scope."""

import asyncio
from copy import deepcopy
from typing import Protocol

from . import voice_study
from .clock_rf_evidence import radio_clock_context
from .time02_supervisor import Time02Supervisor
from .time02_verified_archive import VerifiedTime02Archive
from .voice_runs import VoiceRunRequest


class Voice04ClockPreparation(Protocol):
    def check_preparation(self, case, bindings) -> None: ...

    def prepare(self, case, record, *, read_observer, work) -> Time02Supervisor: ...


def reviewed_case(study, request):
    if (
        type(request) is not VoiceRunRequest
        or request.source != "microphone"
        or study["case"]["source"] != request.source
        or study["case"]["case_id"] != study["case_id"]
        or study["case"]["direction"] != request.direction
        or any(getattr(request, key) != value for key, value in voice_study.ACQUISITION.items())
    ):
        raise ValueError("Continuous clocks require one authored VOICE-04 microphone clip")
    return {
        "id": study["case_id"],
        "driver": "voice04_microphone",
        "source": request.source,
        "direction": request.direction,
        "sample_count": request.sample_count,
        "message_bytes": 1200,
        "plan_sha256": study["plan_sha256"],
        "requested_settings": request.radio.model_dump(),
        "requested_link": request.link.model_dump(),
    }


class Voice04ClockOwner:
    def __init__(self, provider: Voice04ClockPreparation, voice, record, request):
        self.voice, self.record, self.request, self.provider = voice, record, request, provider
        self.voice_id = record["id"]
        self.bindings = deepcopy(record["physical_bindings"])
        self.case = reviewed_case(record["voice_study"], request)
        self.run = {
            "id": self.voice_id,
            "catalog_id": "VOICE-04",
            "mode": "hardware",
            "physical_bindings": self.bindings,
            "cases": [self.case],
        }
        provider.check_preparation(deepcopy(self.case), deepcopy(self.bindings))
        self.radio_id = self.context = self.applied = None
        self.supervisor = self.task = self._fence_task = None
        self.local = self.encoded = self.committed = self.retirement = None
        self._ready, self._terminal = asyncio.Event(), asyncio.Event()
        self._observed = False

    @property
    def db(self):
        return self.voice.store.db

    def append(self, voice_id, case_id, document):
        if (
            (voice_id, case_id) != (self.voice_id, self.case["id"])
            or set(document) != {"time02_acquisition"}
            or "voice04_clock" in self.record
        ):
            raise ValueError("Clock receipt must belong to the original continuous voice run")
        self.record["voice04_clock"] = deepcopy(document["time02_acquisition"])
        self.voice.save(self.record)

    def check_reservation(self, request, radio):
        if (
            radio is not self.voice.radio
            or self.voice.current is not self.record
            or self.radio_id is not None
            or request.direction != self.request.direction
            or request.radio != self.request.radio
            or request.link != self.request.link
            or request.timeout_ms != self.request.timeout_ms
            or request.sample_count != self.case["sample_count"]
            or request.message_bytes != self.case["message_bytes"]
            or request.security != self.request.security
        ):
            raise ValueError("RF reservation differs from the original authored voice geometry")
        self.voice.check_bindings(self.record)

    async def _work(self, observe):
        self._ready.set()
        await self._terminal.wait()
        await observe(self.radio_id, self.voice_id)
        self._observed = True

    def _read_observer(self, child_id, observer_id):
        if (child_id, observer_id) != (self.radio_id, self.voice_id) or self.retirement is None:
            raise ValueError("VOICE-04 observation is outside the original unkeyed voice session")
        observation = voice_study.read_continuous_observation(self.voice, self.voice_id, child_id)
        capture = self.supervisor.capture.capture
        for phase, role in (
            (observation.capture_start, self.record["sender"]),
            (observation.playback_completion, self.record["receiver"]),
        ):
            identity = getattr(capture, role.lower()).identity
            if (phase.clock.device_id, phase.clock.boot_id) != (
                identity.device_id,
                identity.boot_id,
            ):
                raise ValueError("Audio clocks differ from the prepared capture epoch")
            phase.clock.capture_id = identity.capture_id
        return {
            "child_id": child_id,
            "observer_id": observer_id,
            "kind": "voice",
            "context": self.context,
            "bindings": self.bindings,
            "observation": observation,
        }

    async def ready(self, record):
        if (
            self.radio_id is not None
            or self._fence_task is not None
            or self.record["radio_run_id"] != record["id"]
            or record["physical_bindings"] != self.bindings
            or record["security"]["profile"] != "aes128_gcm"
            or record["security"]["provisioned"] != {"A": True, "B": True}
            or record["security"]["keys_retired_on_host"] is not True
        ):
            raise ValueError("Continuous capture requires the original protected radio owner")
        self.radio_id, self.context = record["id"], radio_clock_context(record)
        self.applied = deepcopy(record["applied_settings"])
        self.supervisor = self.provider.prepare(
            deepcopy(self.case),
            record,
            read_observer=self._read_observer,
            work=self._work,
        )
        if not isinstance(self.supervisor, Time02Supervisor):
            raise ValueError("VOICE-04 requires a trusted prepared clock supervisor")
        capture = self.supervisor.capture
        if (
            capture.adapter is not self.voice.adapter
            or capture.context != self.context
            or capture.bindings != self.bindings
        ):
            raise ValueError("VOICE-04 clock preparation differs from the protected radio epoch")
        self.task = asyncio.create_task(
            self.supervisor.execute(
                self,
                self.run,
                self.case,
                self.voice.adapter,
                finalize_case=False,
                voice04_continuous=True,
            )
        )
        ready = asyncio.create_task(self._ready.wait())
        try:
            await asyncio.wait({ready, self.task}, return_when=asyncio.FIRST_COMPLETED)
            if self.task.done():
                self.task.result()
            self.check_active()
        finally:
            ready.cancel()
            await asyncio.gather(ready, return_exceptions=True)

    def check_active(self):
        if (
            not self._ready.is_set()
            or self.task is None
            or self.task.done()
            or self._fence_task is not None
        ):
            raise ValueError("The owned VOICE-04 clock is no longer active")
        for role, binding in self.bindings.items():
            node = self.voice.adapter.current(binding)
            if (
                node.rf_run_id != self.radio_id
                or node.health is None
                or node.health.config_revision != self.applied[role]["config_revision"]
            ):
                raise ValueError(f"Node {role} lost the owned VOICE-04 clock session")

    def audio_scope(self, role):
        from .physical_adapter import RetainedRadioIdle

        self.check_active()
        return RetainedRadioIdle(
            run_id=self.radio_id,
            config_revision=self.applied[role]["config_revision"],
            security_ready=self.retirement is None,
        )

    async def encoded_source(self):
        self.check_active()
        self.local, self.encoded = await self.voice.prepare_source(
            self.record,
            self.request,
            None,
            radio_scope=self.audio_scope,
        )
        self.check_active()
        self.voice.audio.codec_content(self.local["id"], "encoded")
        self.record["stage"] = "transferring"
        self.voice.save(self.record)
        self.committed = self.voice.radio_request(
            self.request,
            self.encoded["artifact_id"],
            self.encoded["sample_count"],
            self.encoded["sha256"],
        )
        return self.committed

    async def retire_keys(self, stop_radio):
        self.check_active()
        self.retirement = await self.supervisor.capture.retire_protected_radio(stop_radio)
        self.check_active()

    async def playback(self, record):
        self.check_active()
        if self.retirement is None or radio_clock_context(record) != self.context:
            raise ValueError("Playback requires the same verified unkeyed radio session")
        self.voice.check_radio_child(self.record, record, self.committed)
        await self.voice.receive_encoded(
            self.record,
            self.request,
            record,
            self.local,
            self.encoded,
            radio_scope=self.audio_scope,
        )
        self.check_active()
        self._terminal.set()

    async def _stop_audio(self):
        audio = self.voice.audio
        if audio.record is None:
            return True
        identifier = audio.record["id"]
        if identifier not in self.record["jobs"].values():
            return False
        try:
            stopped = await audio.stop(identifier)
        except Exception:
            return False
        return (stopped.get("cleanup_details") or {}).get("confirmed") is True or stopped.get(
            "error"
        ) == "Host stopped before audio start"

    async def _join_fence(self):
        if self.task is None:
            return {
                "confirmed": await self._stop_audio() and self.radio_id is None,
                "terminal_observation": "unavailable",
            }
        if not self._terminal.is_set():
            self.task.cancel()
        audio_stop = asyncio.create_task(self._stop_audio())
        archive = failure = None
        try:
            archive = await self.task
        except (Exception, asyncio.CancelledError) as exc:
            failure = str(exc) or type(exc).__name__
        snapshot = self.supervisor.capture.snapshot()
        cleanup = snapshot["cleanup"]
        confirmed = (
            await audio_stop
            and "attached_work" not in cleanup
            and all(
                cleanup.get(role, {}).get("confirmed") is True
                and cleanup[role].get("evidence_complete") is True
                for role in snapshot["attempted_roles"]
            )
        )
        observed = self._observed and isinstance(archive, VerifiedTime02Archive)
        return {
            "confirmed": confirmed,
            "terminal_observation": "retained"
            if observed
            else "unconfirmed"
            if self._terminal.is_set()
            else "unavailable",
            **({"terminal_error": failure} if self._terminal.is_set() and failure else {}),
        }

    async def fence(self):
        if self._fence_task is None:
            self._fence_task = asyncio.create_task(self._join_fence())
        return await asyncio.shield(self._fence_task)
