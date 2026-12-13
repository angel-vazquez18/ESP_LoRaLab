"""Bind a trusted clock epoch to one protected fixed-rate radio child."""

import asyncio
from copy import deepcopy
from typing import Protocol

from . import sustained_voice, voice03_consumer_v1
from .clock_rf_evidence import radio_clock_context
from .radio_runs import FixedRateRadioRunRequest
from .time02_supervisor import Time02Supervisor
from .time02_verified_archive import VerifiedTime02Archive


class Voice03ClockPreparation(Protocol):
    """Private provider for the reviewed paired wiring, instrument and clock owner."""

    def check_preparation(self, case, bindings) -> None: ...

    def prepare(self, case, record, *, read_observer, work) -> Time02Supervisor: ...


class Voice03ClockOwner:
    """Keep the clock owner attached from protected setup through the terminal wire prefix."""

    def __init__(self, provider: Voice03ClockPreparation, ledger, run, case, host):
        if (
            run["catalog_id"] != "VOICE-03"
            or run["mode"] != "hardware"
            or case["driver"] != "sustained_voice"
            or case["status"] != "running"
            or not any(row is case for row in run["cases"])
        ):
            raise ValueError("The clock owner requires one active authored VOICE-03 case")
        self.provider, self.ledger = provider, ledger
        self.run, self.case, self.host = run, case, host
        self.bindings = deepcopy(run["physical_bindings"])
        self.direction = case["direction"]
        provider.check_preparation(deepcopy(case), deepcopy(self.bindings))
        self.voice_id = self.radio_id = self.radio_plan = None
        self.context = self.supervisor = self.task = self.archive = self.checkpoint = None
        self._ready = asyncio.Event()
        self._finish = asyncio.Event()
        self._fence_task = None

    def bind_voice(self, voice):
        if (
            self.voice_id is not None
            or voice["physical_bindings"] != self.bindings
            or voice["request"] != sustained_voice.request_for(self.case).model_dump()
        ):
            raise ValueError("The voice child differs from the reviewed fixed-rate workload")
        self.voice_id = voice["id"]

    def bind_radio_source(self, request):
        if (
            self.voice_id is None
            or self.radio_plan is not None
            or type(request) is not FixedRateRadioRunRequest
            or request.direction != self.direction
        ):
            raise ValueError("The clock owner requires one staged fixed-rate radio source")
        self.radio_plan = request.plan().model_dump()

    def _check_radio(self, record):
        if (
            self.radio_plan is None
            or record["plan"] != self.radio_plan
            or record["physical_bindings"] != self.bindings
            or record["security"]["profile"] != "aes128_gcm"
            or record["security"]["provisioned"] != {"A": True, "B": True}
            or record["security"]["keys_retired_on_host"] is not True
            or any(field in record for field in ("wire_run_id", "message_id", "numbered_count"))
            or self.direction != f"{record['sender']}_TO_{record['receiver']}"
        ):
            raise ValueError("The protected fixed-rate radio source, owner or profile changed")
        return radio_clock_context(record)

    @staticmethod
    def _read_observer(child_id, observer_id):
        raise ValueError("VOICE-03 admits the complete terminal application inventory")

    async def _clock_work(self, observe):
        self._ready.set()
        await self._finish.wait()

    async def ready(self, record):
        if self.radio_id is not None or self._fence_task is not None:
            raise ValueError("The fixed-rate clock owner is single-use")
        if self.case.get("voice_run_id") != self.voice_id or record["status"] != "running":
            raise ValueError("Clock admission requires the active owned voice and radio children")
        self.context = self._check_radio(record)
        self.radio_id = record["id"]
        self.supervisor = self.provider.prepare(
            deepcopy(self.case),
            record,
            read_observer=self._read_observer,
            work=self._clock_work,
        )
        if not isinstance(self.supervisor, Time02Supervisor):
            raise ValueError("VOICE-03 requires a trusted prepared clock supervisor")
        capture = self.supervisor.capture
        if (
            capture.adapter is not self.host.adapter
            or capture.context != self.context
            or capture.bindings != self.bindings
        ):
            raise ValueError("VOICE-03 clock preparation differs from the protected radio epoch")
        self.task = asyncio.create_task(
            self.supervisor.execute(
                self.ledger,
                self.run,
                self.case,
                self.host.adapter,
                finalize_case=False,
                voice03_fixed_source=True,
            )
        )
        readiness = asyncio.create_task(self._ready.wait())
        try:
            await asyncio.wait({readiness, self.task}, return_when=asyncio.FIRST_COMPLETED)
            if self.task.done():
                self.task.result()
            self.check_active()
        finally:
            readiness.cancel()
            await asyncio.gather(readiness, return_exceptions=True)

    def check_active(self):
        if (
            not self._ready.is_set()
            or self.task is None
            or self.task.done()
            or self._fence_task is not None
        ):
            raise ValueError("The owned VOICE-03 clock epoch is no longer active")
        for binding in self.bindings.values():
            self.host.adapter.current(binding)

    async def arm_receiver_demand(self, radio_service, record):
        self.check_active()
        if record["id"] != self.radio_id or self._check_radio(record) != self.context:
            raise ValueError("Receiver demand differs from the original protected owner")
        receiver = self.host.adapter.current(self.bindings[record["receiver"]])
        if not voice03_consumer_v1.advertised(receiver.identity.capabilities):
            return
        await radio_service.command(record, record["receiver"], "status.get")
        if receiver.receiver_demand_availability()["available"] is not True:
            record["receiver_demand_error"] = "Current receiver demand descriptor is unavailable"
            return
        try:
            record["receiver_demand"] = await sustained_voice.arm_receiver_demand(
                radio_service, record, self.supervisor.capture
            )
        except (TimeoutError, ValueError) as exc:
            self.check_active()
            record["receiver_demand_error"] = str(exc) or type(exc).__name__

    async def read_receiver_demand(self, radio_service, record, *, cleanup=False):
        if record.get("receiver_demand") is not None:
            if record["id"] != self.radio_id or self._check_radio(record) != self.context:
                raise ValueError("Receiver journal differs from the original protected owner")
            receiver = self.host.adapter.current(self.bindings[record["receiver"]])
            if receiver.rf_run_id != self.radio_id:
                raise ValueError("The original receiver no longer owns this journal")
            await sustained_voice.read_receiver_demand(radio_service, record, cleanup=cleanup)

    async def observe_terminal(self, record):
        self.check_active()
        if (
            self.checkpoint is not None
            or record["id"] != self.radio_id
            or self._check_radio(record) != self.context
        ):
            raise ValueError("VOICE-03 terminal scope differs from its protected clock owner")
        checkpoint = await asyncio.to_thread(
            sustained_voice.terminal_checkpoint,
            self.run["id"],
            self.case["id"],
            self.voice_id,
            self.host,
            record,
        )
        self.check_active()
        self.ledger.append(
            self.run["id"], self.case["id"], {"voice03_terminal_checkpoint": checkpoint}
        )
        self.case.setdefault("measurements", {})["voice03_terminal_checkpoint"] = checkpoint
        self.checkpoint = checkpoint

    async def _join_fence(self):
        if self.task is None:
            return True
        if self.checkpoint is None:
            self.task.cancel()
        else:
            self._finish.set()
        try:
            self.archive = await self.task
        except (Exception, asyncio.CancelledError):
            # The supervisor retains the partial epoch and cleanup readbacks.
            self.archive = None
        snapshot = self.supervisor.capture.snapshot()
        cleanup = snapshot["cleanup"]
        return "attached_work" not in cleanup and all(
            cleanup.get(role, {}).get("confirmed") is True
            and cleanup[role].get("evidence_complete") is True
            for role in snapshot["attempted_roles"]
        )

    async def fence(self):
        if self._fence_task is None:
            self._fence_task = asyncio.create_task(self._join_fence())
        return await asyncio.shield(self._fence_task)

    def retain(self):
        """Persist timing eligibility only when the original completed case is durable."""
        if self.checkpoint is None or not isinstance(self.archive, VerifiedTime02Archive):
            return None
        run = self.ledger.get(self.run["id"])
        [case] = [row for row in run["cases"] if row["id"] == self.case["id"]]
        measurement = case["measurements"]
        if (
            case["status"] != "completed"
            or case["voice_run_id"] != self.voice_id
            or measurement["voice03_terminal_checkpoint"] != self.checkpoint
            or measurement["time02_capture"]["state"] != "verified"
        ):
            raise ValueError("The completed case differs from its owned VOICE-03 observation")
        return sustained_voice.retain_receiver_window(
            run,
            case,
            self.host,
            calibration_id=measurement["time02_capture"]["calibration_id"],
            _allow_active_parent=True,
        )
