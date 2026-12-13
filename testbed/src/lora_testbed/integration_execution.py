"""Execute grouped integration cases through the shared physical services."""

import asyncio
import hashlib
import sqlite3
from copy import deepcopy
from functools import partial
from time import monotonic, monotonic_ns
from uuid import uuid4

from . import (
    campaign_browser,
    catalog,
    content_series,
    crypto_benchmark_v2,
    fault_accounting,
    fault_matrices,
    if02_series,
    local_audio_validation,
    local_voice,
    memory_matrix,
    memory_observation_v2,
    model_series,
    ops_matrix,
    ops_reconnect,
    ops_stability_browser,
    packet_loss_timing,
    packet_reassembly_evidence,
    pkt01_resource_evidence,
    rf_sweeps,
    sec04_memory_recovery,
    serial_case_evidence,
    serial_compatibility,
    serial_framing,
    serial_replies,
    sustained_voice,
    time02_matrix,
    timed_series,
    v2,
    voice_matrix,
)
from .diagnostic_jobs import WAIT_SECONDS as LOCAL_DIAGNOSTIC_WAIT_SECONDS
from .experiments_v2 import known_data
from .hil_coordination import (
    MEM01_CODEC_CASE_BUDGET_S,
    MEM01_CODEC_CASE_IDS,
    MEM01_CODEC_PCM_SHA256,
    MEM01_CODEC_PLAN_SHA256,
    exact_mem01_codec_cases,
)
from .integration_matrices import campaign_intent, compile_matrix, link_request
from .nodes import NodeSession
from .paths import REPOSITORY_ROOT
from .physical_campaign_evidence import verify_campaign_bundle
from .radio_runs import (
    MAX_WIRE_BYTES,
    REPLAY_WINDOW_FIRE_MEMBER,
    KeyMismatchRunRequest,
    LabRadioRunRequest,
    PeerMismatchCheck,
    PeerProfileMismatchCheck,
    PrepareLimitCheck,
    RadioRunRequest,
    ReceiveEvidenceGapCheck,
    ReceiveTimeoutRunRequest,
)
from .storage import utc_now

SERIAL_ERROR_CASES = {
    "invalid_argument": ("status.get", {"unrecognized_parameter": True}, "INVALID_ARGUMENT"),
    "unknown_command": ("validation.unsupported", {}, "UNSUPPORTED_COMMAND"),
    "known_unavailable": ("clock.arm", {}, "MISSING_CAPABILITY"),
}


def _retained_radio_wire(radio, result):
    wire = (result.get("saved_files") or {}).get("wire") or {}
    length = wire.get("length_bytes")
    if type(length) is not int or not 0 < length <= MAX_WIRE_BYTES:
        return None
    try:
        with radio.content(result["id"], "wire").open("rb") as stream:
            return stream.read(length + 1)
    except (OSError, ValueError):
        return None


class IntegrationExecution:
    def __init__(self, ledger):
        self.ledger = ledger
        self._time02_supervisor = None
        self._time02_numbered_owner = None
        self._voice03_clock_provider = None
        self._model_host_timing_provider = None
        self._pending_model_start = None

    def mount_model_host_timing(self, provider):
        """Connect the optional private MODEL-01 acquisition lifecycle."""
        if self.ledger.busy:
            raise RuntimeError("Cannot replace MODEL-01 timing custody during a procedure")
        lifecycle = ("prepare_run", "finish_run")
        self._model_host_timing_provider = (
            provider if all(callable(getattr(provider, name, None)) for name in lifecycle) else None
        )

    async def prepare_model_host_timing(self, provider, run):
        work = asyncio.create_task(
            asyncio.to_thread(provider.prepare_run, run["id"], deepcopy(run))
        )
        try:
            return await asyncio.shield(work)
        except asyncio.CancelledError:
            # Joining keeps a cancelled request's worker inside the original
            # start lock. It cannot install authority for a later request.
            while not work.done():
                try:
                    await asyncio.wait({work})
                except asyncio.CancelledError:
                    continue
            if not work.cancelled():
                work.exception()
            raise

    @property
    def model_start_pending(self):
        return self._pending_model_start is not None

    async def stop_pending_model_start(self, *, shutdown, expected_run_id):
        if self._pending_model_start is None:
            return None
        run, settled = self._pending_model_start
        if expected_run_id is not None and expected_run_id != run["id"]:
            return None
        if run["status"] == "preparing":
            run["status"] = "interrupted" if shutdown else "cancelled"
            run["reason"] = "Host shutdown" if shutdown else "Stopped by operator"
        return await asyncio.shield(settled)

    async def prepare_model_start(self, provider, run):
        run.update(status="preparing", created_at=None, completed_cases=0)
        settled = asyncio.get_running_loop().create_future()
        self._pending_model_start = (run, settled)
        self.ledger.current = run
        try:
            await self.prepare_model_host_timing(provider, run)
        except asyncio.CancelledError:
            if run["status"] == "preparing":
                run.update(status="cancelled", reason="Start request cancelled")
            raise
        except (OSError, RuntimeError, ValueError, sqlite3.Error):
            run["model_host_timing_custody"] = "preselection_unavailable"
        finally:
            self._pending_model_start = None
            run["created_at"] = utc_now()
            stopped = run["status"] in {"cancelled", "interrupted"}
            if stopped:
                run.update(finished_at=run["created_at"], assessment="inconclusive")
                for case in run["cases"]:
                    case.update(status="skipped", assessment="inconclusive", reason=run["reason"])
            else:
                run["status"] = "running"
            try:
                if stopped:
                    self.ledger.save(run)
            except Exception as exc:
                settled.set_exception(exc)
                settled.exception()
                raise
            else:
                settled.set_result(deepcopy(run))

    async def finish_model_host_timing(self, provider, run, radio):
        # A stop can arrive after the radio is idle. Keep the host store alive until
        # the private archive reader has finished, and preserve the terminal RF result.
        await self._join_model_timing_io(
            provider.finish_run, deepcopy(run), procedures=self.ledger, radio=radio
        )

    @staticmethod
    async def _join_model_timing_io(operation, *args, **kwargs):
        work = asyncio.create_task(asyncio.to_thread(operation, *args, **kwargs))
        while not work.done():
            try:
                await asyncio.shield(work)
            except asyncio.CancelledError:
                continue
        return work.result()

    def mount_time02(self, supervisor):
        """Install or remove the trusted in-process capture owner while the procedure is idle."""
        from .time02_supervisor import Time02Supervisor

        if self.ledger.busy:
            raise RuntimeError("Cannot replace the TIME-02 supervisor during a procedure")
        if supervisor is not None and not isinstance(supervisor, Time02Supervisor):
            raise TypeError("TIME-02 requires a trusted capture supervisor")
        self._time02_supervisor = supervisor

    def time02_readiness(self, case, radio):
        readiness = time02_matrix.preflight(
            case,
            {role: node.snapshot() for role, node in self.ledger.nodes.items()},
            supervisor=self._time02_supervisor,
            custody_db=self.ledger.db if self._time02_supervisor else None,
            numbered_owner=self._time02_numbered_owner,
        )
        if self._time02_numbered_owner and not self._time02_supervisor and readiness["ready"]:
            from .time02_numbered import request_for

            radio_readiness = content_series.protection_preflight(radio, request_for(case))
            readiness["blockers"].extend(radio_readiness["blockers"])
            readiness["ready"] = radio_readiness["ready"]
        return readiness

    def mount_time02_numbered(self, owner):
        """Install the trusted normal-load provider before it binds a numbered RF epoch."""
        if self.ledger.busy:
            raise RuntimeError("Cannot replace the TIME-02 numbered owner during a procedure")
        if owner is not None and not all(
            callable(getattr(owner, method, None)) for method in ("check_preparation", "prepare")
        ):
            raise TypeError("TIME-02 requires a trusted numbered preparation provider")
        self._time02_numbered_owner = owner

    def mount_voice03_clock(self, provider):
        """Mount local fixed-source clock preparation without accepting a request-side owner."""
        if self.ledger.busy:
            raise RuntimeError("Cannot replace VOICE-03 clock preparation during a procedure")
        if provider is not None and not all(
            callable(getattr(provider, method, None)) for method in ("check_preparation", "prepare")
        ):
            raise TypeError("VOICE-03 requires trusted fixed-source clock preparation")
        self._voice03_clock_provider = provider

    @staticmethod
    def message_limits(radio):
        values = {}
        for role, node in radio.nodes.items():
            if not node.connected or node.health is None:
                return None
            limits = node.health.capability_availability.resource_limits.get("execution_limits", {})
            maximum = limits.get("max_message_bytes")
            if type(maximum) is not int or not 1 <= maximum <= 65536:
                return None
            values[role] = maximum
        return values if set(values) == {"A", "B"} else None

    def preview(
        self,
        spec,
        radio,
        voice=None,
        campaigns=None,
        physical_campaigns=None,
        *,
        case_ids=None,
        rerun_case_ordinals=None,
    ):
        limits = self.message_limits(radio) if spec.catalog_id in ("PKT-01", "MEM-01") else None
        limit = min(limits.values()) if limits is not None else None
        plan = compile_matrix(
            spec,
            message_limit=limit or 65536,
            message_limits=limits,
            case_ids=case_ids,
            rerun_case_ordinals=rerun_case_ordinals,
        )
        rows = []
        for case in plan["cases"]:
            if spec.catalog_id in catalog.DESCOPED:
                blockers = [catalog.DESCOPED[spec.catalog_id]]
            elif case["driver"] == "known_data_batch":
                blockers = radio.numbered_preflight(link_request(spec, case, 0))["blockers"]
            elif case.get("numbered_protection"):
                request = content_series.run_request(spec, case, 0)
                blockers = content_series.protection_preflight(radio, request)["blockers"]
            elif case["driver"] in (
                "peer_mismatch",
                "rf_sweep",
                "content_series",
            ):
                request = link_request(spec, case, 0)
                readiness = (
                    content_series.protection_preflight(radio, request)
                    if case.get("numbered_data")
                    else radio.preflight(request)
                )
                blockers = readiness["blockers"]
                if spec.catalog_id == "RF-03" and case["driver"] == "rf_sweep":
                    for role, node in self.ledger.nodes.items():
                        if node.health and not node.health.capability_availability.memory_stats:
                            blockers.append(f"Node {role} must report idle memory statistics")
                if case.get("echo_count"):
                    case["echo_blockers"] = radio.preflight(rf_sweeps.echo_request(spec, case))[
                        "blockers"
                    ]
            elif case["driver"] == "receive_timeout":
                control = link_request(spec, case, 0)
                blockers = radio.preflight(ReceiveTimeoutRunRequest(**control.model_dump()))[
                    "blockers"
                ]
            elif case["driver"] == "campaign_matrix":
                request = campaign_intent(spec, case).templates[0].case.request
                blockers = radio.numbered_preflight(request)["blockers"]
            elif case["driver"] == "content_negative":
                control = content_series.run_request(spec, case, 0)
                request = (
                    KeyMismatchRunRequest(**control.model_dump())
                    if case["variant"] == "wrong_key"
                    else control
                )
                blockers = radio.preflight(request)["blockers"]
            elif case["driver"] == "ops_campaign":
                blockers = ops_matrix.ready_blockers(spec, case, campaigns)
            elif case["driver"] == "ops_control_recovery":
                request = ops_matrix.known_data_request(case, spec.seed)
                blockers = radio.preflight(request)["blockers"]
                node = self.ledger.nodes[case["direction"][0]]
                if case["variant"] == "invalid_configuration":
                    if error := node.configuration_probe_blocker():
                        blockers.append(error)
                elif node.health is None or "memory_probe" not in (
                    node.health.capability_availability.resource_limits.get("diag_kinds", ())
                ):
                    blockers.append(
                        "The controlled reply timeout requires the bounded memory probe"
                    )
            elif case["driver"] == "ops_telemetry_gap":
                request = ops_matrix.known_data_request(case, spec.seed)
                blockers = radio.preflight(request)["blockers"]
            elif case["driver"] in ("ops_restart_recovery", "campaign_restart_review"):
                blockers = ops_matrix.restart_blockers(
                    physical_campaigns, ops_matrix.restart_reference(spec, case)
                )
            elif case["driver"] in ("ops_usb_recovery", "ops_reset_recovery"):
                blockers = ops_reconnect.blockers(
                    radio, ops_reconnect.reference(spec, case), self.ledger
                )
            elif case["driver"] == "ops_stability":
                blockers = ops_matrix.stability_role_blockers(self.ledger.nodes)
                if case["radio_load_period_s"]:
                    request = ops_matrix.known_data_request(case, spec.seed)
                    blockers.extend(radio.preflight(request)["blockers"])
            elif case["driver"] in (
                "local_voice_reference",
                "local_voice_capture_review",
            ):
                blockers = local_voice.blockers(voice, case)
            elif case["driver"] == "local_audio_negative":
                blockers = local_audio_validation.blockers(voice, case["role"])
            elif case["driver"] in ("voice_reference", "voice_microphone_review"):
                blockers = voice_matrix.blockers(voice, case)
            elif case["driver"] == "sustained_voice":
                blockers = sustained_voice.blockers(voice, case)
                if not blockers and self._voice03_clock_provider is not None:
                    try:
                        bindings = {role: radio.adapter.bind(role) for role in ("A", "B")}
                        self._voice03_clock_provider.check_preparation(case, bindings)
                    except (OSError, RuntimeError, ValueError) as exc:
                        blockers.append(str(exc) or "Trusted VOICE-03 preparation is unavailable")
            elif case["driver"] == "time02_acquisition":
                readiness = self.time02_readiness(case, radio)
                blockers = readiness["blockers"]
                if set(spec.roles) != {"A", "B"}:
                    blockers.append("TIME-02 requires both owned roles")
            elif case["driver"] == "numbered_replay":
                request = fault_matrices.selected_request(spec, case, 0, numbered=True)
                blockers = radio.preflight(request, require_numbered_replay=True)["blockers"]
            elif case["driver"] == "fault_series":
                request = fault_matrices.selected_request(spec, case, case["target_ordinal"] - 1)
                blockers = radio.preflight(request)["blockers"]
            elif case["driver"] == "model_reference":
                blockers = []
            elif case["driver"] == "model_frame":
                blockers = radio.preflight(model_series.link_request(spec, case, 0))["blockers"]
            elif case["driver"] == "model_message":
                blockers = radio.preflight(model_series.message_request(spec, case, 0))["blockers"]
            elif case["driver"] == "memory_audio_pair":
                blockers = [
                    blocker
                    for role in ("A", "B")
                    for blocker in memory_matrix.role_blockers(self.ledger.nodes[role], role)
                ]
                if set(spec.roles) != {"A", "B"}:
                    blockers.append("Select both roles for paired audio memory")
                elif voice is None:
                    blockers.append("Paired audio preflight is unavailable")
                else:
                    blockers.extend(
                        voice.preflight(memory_matrix.paired_audio_request(case))["blockers"]
                    )
            elif case["driver"] == "memory_audio_local":
                role = case["role"]
                blockers = memory_matrix.local_audio_blockers(
                    self.ledger.nodes[role], role, case["variant"]
                )
            elif case["driver"] == "resource_refusal":
                if limit is None:
                    blockers = ["Connect both nodes to establish the negotiated message limit"]
                elif spec.catalog_id == "MEM-01" and set(spec.roles) != {"A", "B"}:
                    blockers = ["Select both roles for the paired memory refusal and recovery"]
                else:
                    control = self.resource_control_request(case)
                    request = self.resource_refusal_request(case, control)
                    blockers = radio.preflight(request)["blockers"]
            elif case["driver"] == "memory_recovery":
                blockers = [
                    blocker
                    for role in ("A", "B")
                    for blocker in memory_matrix.role_blockers(self.ledger.nodes[role], role)
                ]
                blockers.extend(radio.preflight(memory_matrix.recovery_request(case))["blockers"])
            elif case["driver"] == "memory_idle":
                role = case["role"]
                blockers = memory_matrix.role_blockers(self.ledger.nodes[role], role)
            elif case["driver"] == "memory_link":
                blockers = [
                    blocker
                    for role in ("A", "B")
                    for blocker in memory_matrix.role_blockers(self.ledger.nodes[role], role)
                ]
                if limit is None:
                    blockers.append("Connect both nodes to establish the negotiated memory limit")
                else:
                    blockers.extend(
                        radio.preflight(memory_matrix.link_request(spec, case))["blockers"]
                    )
            elif case["driver"] == "echo_batch":
                blockers = radio.preflight(timed_series.echo_request(spec, case))["blockers"]
            elif case["driver"] == "echo_timeout_fixture":
                blockers = radio.preflight(timed_series.echo_timeout_request(spec, case))[
                    "blockers"
                ]
            elif case["driver"] == "local_crypto":
                blockers = timed_series.crypto_blockers(self.ledger.nodes[case["role"]])
            elif case["driver"] == "serial_matrix":
                blockers = []
                node = self.ledger.nodes[case["role"]]
                if node.connected and case["transport"] != node.control_transport():
                    blockers.append(
                        f"Node {case['role']} must advertise transport {case['transport']}"
                    )
                if case["variant"] not in {
                    "valid_control_cycles",
                    "configuration_unchanged",
                    "competing_claim",
                    "lease_recovery",
                    "health_silence",
                    "conflicting_identity",
                    "stale_boot",
                    *serial_replies.VARIANTS,
                    *serial_compatibility.INCOMPATIBILITIES,
                    *SERIAL_ERROR_CASES,
                    *serial_framing.VARIANTS,
                }:
                    blockers.append("The required framing or serial fault fixture is unavailable")
                if (
                    not node.connected
                    or node.wire_profile != "node_control"
                    or not node.health
                    or node.health.node_role != case["role"]
                    or node.health.state != "idle"
                    or node.snapshot()["connection_state"] != "connected"
                ):
                    blockers.append(
                        f"Node {case['role']} needs a healthy owned main-control connection"
                    )
                if case["variant"] == "configuration_unchanged" and (
                    blocker := node.configuration_probe_blocker()
                ):
                    blockers.append(blocker)
                if case["variant"] in serial_replies.VARIANTS and (
                    not node.health
                    or "memory_probe"
                    not in node.health.capability_availability.resource_limits.get("diag_kinds", ())
                ):
                    blockers.append("Reply perturbation requires the bounded memory probe")
                if case["variant"] == "stale_boot" and not node.observed_boot_transition():
                    blockers.append("Connect the same device before and after a reset")
            elif case["group"] in ("C1", "C2", "C3", "C4", "C5", "C7", "C8"):
                blockers = radio.preflight(
                    link_request(
                        spec, {"direction": "A_TO_B", "message_bytes": 64, "repetition": 1}, 0
                    )
                )["blockers"]
            else:
                blockers = ["The selected campaign fixture or operator action is unavailable"]
            if case.get("public_vector_bytes") is not None:
                blockers = [
                    *blockers,
                    *(
                        blocker
                        for role in ("A", "B")
                        for blocker in timed_series.crypto_blockers(self.ledger.nodes[role])
                    ),
                ]
            if spec.catalog_id == "IF-02":
                case["known_data_budget"] = if02_series.member_budget(link_request(spec, case, 0))
            rows.append({**case, "blockers": blockers, "ready": not blockers})
        return {
            **plan,
            "cases": rows,
            "ready_case_count": sum(case["ready"] for case in rows),
            "scope": "grouped integration cases; qualification is a separate review",
            "hardware_validated": False,
        }

    async def start(
        self,
        spec,
        host,
        expected_plan_sha256=None,
        *,
        case_ids=None,
        rerun_case_ordinals=None,
        _time02_recovery=None,
        _hil_case_guard=None,
    ):
        radio, adapter = host.radio, host.adapter
        if self.ledger.busy:
            raise RuntimeError("Another procedure owns the bench")
        if (
            case_ids is not None or rerun_case_ordinals is not None
        ) and expected_plan_sha256 is None:
            raise ValueError("Preview the selected cases before starting the matrix")
        catalog.require_in_scope(spec.catalog_id)
        planned = self.preview(
            spec,
            radio,
            host.voice,
            host.campaign_plans,
            host.physical_campaigns,
            case_ids=case_ids,
            rerun_case_ordinals=rerun_case_ordinals,
        )
        if expected_plan_sha256 is not None and planned["sha256"] != expected_plan_sha256:
            raise RuntimeError("The matrix plan changed. Preview the cases again.")
        if not planned["ready_case_count"]:
            raise ValueError("No selected matrix cases can run on this bench")
        ready_cases = [case for case in planned["cases"] if case["ready"]]
        codec_plan = getattr(_hil_case_guard, "mem01_codec_plan", None)
        if codec_plan is not None:
            if (
                spec.catalog_id != "MEM-01"
                or planned["sha256"] != MEM01_CODEC_PLAN_SHA256
                or len(ready_cases) != len(planned["cases"])
                or not exact_mem01_codec_cases(ready_cases)
                or hashlib.sha256(memory_matrix.PCM_FIXTURE).hexdigest() != MEM01_CODEC_PCM_SHA256
            ):
                raise ValueError("Managed execution requires the exact ready MEM-01 C3 codec plan")
            _hil_case_guard(len(MEM01_CODEC_CASE_IDS) * MEM01_CODEC_CASE_BUDGET_S)
        elif _hil_case_guard is not None:
            expected_count, driver, duration = {
                "SEC-04": (24, "local_crypto", LOCAL_DIAGNOSTIC_WAIT_SECONDS + 15),
                "MEM-01": (6, "memory_idle", 45),
            }.get(spec.catalog_id, (0, None, 0))
            if (
                len(ready_cases) != len(planned["cases"])
                or len(ready_cases) != expected_count
                or any(case["group"] != "C1" or case["driver"] != driver for case in ready_cases)
                or (driver == "local_crypto" and not planned["full_plan"])
                or (driver == "memory_idle" and spec.memory_window_ms != 30000)
            ):
                raise ValueError("Managed execution requires the exact approved local C1 matrix")
            _hil_case_guard(duration)
        sec04_plan = getattr(_hil_case_guard, "sec04_plan", None)
        if sec04_plan is not None:
            if spec.catalog_id != "SEC-04":
                raise ValueError("Matched recovery requires the exact SEC-04 matrix")
            _hil_case_guard(sec04_memory_recovery.MINIMUM_COLLECTION_S)
        reset_cases = [
            case for case in ready_cases if spec.catalog_id == "TIME-02" and case["group"] == "C5"
        ]
        if reset_cases and (len(planned["cases"]) != 1 or case_ids is None):
            raise ValueError("Select and preview exactly one attended TIME-02 reset case")
        if _time02_recovery and len(reset_cases) != 1:
            raise ValueError("Recovery must select the original TIME-02 reset case")
        local_drivers = {
            "serial_matrix",
            "local_crypto",
            "memory_idle",
            "memory_audio_local",
            "model_reference",
            "local_voice_reference",
            "local_voice_capture_review",
            "voice_microphone_review",
            "local_audio_negative",
            "ops_restart_recovery",
            "campaign_restart_review",
            "ops_usb_recovery",
            "ops_reset_recovery",
        }
        local_only = all(case["driver"] in local_drivers for case in ready_cases)
        numerical_only = all(case["driver"] == "model_reference" for case in ready_cases)
        required = (
            {
                case["role"]
                for case in ready_cases
                if case["role"] in ("A", "B") and case["driver"] != "local_voice_capture_review"
            }
            if local_only
            else set(spec.roles)
        )
        transports = {
            role: self.ledger.nodes[role].control_transport() for role in sorted(required)
        }
        if _hil_case_guard is not None and transports != dict.fromkeys(("A", "B"), "native_usb"):
            raise ValueError("Managed local procedures require both native USB transports")
        labels = {"native_usb": "native USB Serial/JTAG", "uart": "UART0 115200 8N1"}
        transport = (
            " and ".join(
                sorted({labels.get(value, "physical serial") for value in transports.values()})
            )
            if transports
            else "no device"
        )
        if not local_only:
            transport += " and owned radio runs"
        run = {
            **planned,
            "id": str(uuid4()),
            "mode": "numerical" if numerical_only else "hardware",
            "status": "running",
            "assessment": "not_assessed",
            "created_at": utc_now(),
            "finished_at": None,
            "reason": None,
            "active_case": None,
            "roles": spec.roles,
            "source_sha256": {
                source: hashlib.sha256((REPOSITORY_ROOT / source).read_bytes()).hexdigest()
                for source in (
                    "docs/test_procedures.md",
                    "testbed/src/lora_testbed/integration_matrices.py",
                    "testbed/src/lora_testbed/integration_execution.py",
                    "testbed/src/lora_testbed/if02_series.py",
                    "testbed/src/lora_testbed/procedure_radio_archives.py",
                    "testbed/src/lora_testbed/rf_sweeps.py",
                    "testbed/src/lora_testbed/content_series.py",
                    "testbed/src/lora_testbed/pkt01_resource_evidence.py",
                    "testbed/src/lora_testbed/timed_series.py",
                    "testbed/src/lora_testbed/memory_matrix.py",
                    "testbed/src/lora_testbed/model_series.py",
                    "testbed/src/lora_testbed/fault_matrices.py",
                    "testbed/src/lora_testbed/fault_accounting.py",
                    "testbed/src/lora_testbed/lab_trials.py",
                    "testbed/src/lora_testbed/voice_matrix.py",
                    "testbed/src/lora_testbed/local_voice.py",
                    "testbed/src/lora_testbed/local_voice_evidence.py",
                    "testbed/src/lora_testbed/local_voice_instrument.py",
                    "testbed/src/lora_testbed/serial_case_evidence.py",
                    "testbed/src/lora_testbed/local_audio_validation.py",
                    "testbed/src/lora_testbed/node_audio.py",
                    "testbed/src/lora_testbed/voice_runs.py",
                    "testbed/src/lora_testbed/ops_matrix.py",
                    "testbed/src/lora_testbed/ops_reconnect.py",
                    "testbed/src/lora_testbed/experiments_v2.py",
                    "testbed/src/lora_testbed/workload_observations.py",
                    "testbed/src/lora_testbed/workload_assessment.py",
                    "testbed/src/lora_testbed/echo_accounting.py",
                    "testbed/src/lora_testbed/crypto_benchmark_v2.py",
                    "testbed/src/lora_testbed/procedure_runs.py",
                    "testbed/src/lora_testbed/radio_runs.py",
                    "testbed/src/lora_testbed/nodes.py",
                    "testbed/src/lora_testbed/serial_case_evidence.py",
                    "testbed/src/lora_testbed/serial_compatibility.py",
                    "testbed/src/lora_testbed/serial_framing.py",
                    "testbed/src/lora_testbed/serial_replies.py",
                    "testbed/src/lora_testbed/campaign_plans.py",
                    "testbed/src/lora_testbed/campaign_browser.py",
                    "testbed/src/lora_testbed/physical_campaigns.py",
                )
            },
            "transport": transport,
            "connection_transports": transports,
            "timing_basis": "exact rational arithmetic in microseconds"
            if numerical_only
            else "per-child node-local and host-monotonic observations",
            "physical_bindings": {role: adapter.bind(role) for role in sorted(required)},
            "full_procedure_passed": False,
        }
        if spec.catalog_id == "TIME-02":
            for module in (
                "time02_matrix",
                "time02_live_adapter",
                "time02_numbered",
                "time02_supervisor",
                "time02_acquisition",
                "time02_verified_archive",
                "live_clock",
                "clock_analysis",
                "time02_reset",
            ):
                path = f"testbed/src/lora_testbed/{module}.py"
                run["source_sha256"][path] = hashlib.sha256(
                    (REPOSITORY_ROOT / path).read_bytes()
                ).hexdigest()
        if _time02_recovery:
            previous_run, previous_case, _ = _time02_recovery
            run["time02_reset_recovery_from"] = {
                "run_id": previous_run["id"],
                "case_id": previous_case["id"],
            }
        if codec_plan is not None:
            self.check_mem01_codec_bindings(run, adapter, codec_plan, _hil_case_guard)
            run["managed_mem01_codec"] = {"known_pcm_sha256": MEM01_CODEC_PCM_SHA256}
        if sec04_plan is not None:
            source = "testbed/src/lora_testbed/sec04_memory_recovery.py"
            run["source_sha256"][source] = hashlib.sha256(
                (REPOSITORY_ROOT / source).read_bytes()
            ).hexdigest()
            study = sec04_memory_recovery.Study(
                self.ledger, run, adapter, _hil_case_guard, sec04_plan
            )
        else:
            study = None
        for case in run["cases"]:
            case.update(status="pending", assessment="not_assessed", run_ids=[], assertions=[])
        provider = self._model_host_timing_provider
        if provider and spec.catalog_id == "MODEL-01" and any(
            case["ready"] and case["driver"] == "model_message" for case in run["cases"]
        ):
            # The parent host holds its start lock. Private disk and database
            # checks may wait, so leave the node event loop available.
            await self.prepare_model_start(provider, run)
            if run["status"] != "running":
                return deepcopy(run)
            for binding in run["physical_bindings"].values():
                adapter.current(binding)
        self.ledger.save(run)
        self.ledger.current = run
        self.ledger.task = asyncio.create_task(
            self.run(
                run, spec, host, _time02_recovery=_time02_recovery,
                _hil_case_guard=_hil_case_guard, _sec04_study=study,
            )
        )
        await asyncio.sleep(0)
        return deepcopy(run)

    @staticmethod
    async def configuration_refusal(adapter, binding, record):
        baseline = await adapter.request(binding, "status.get", on_record=record)
        reply = await adapter.current(binding).exercise_configuration_rejection(record)
        after = await adapter.request(binding, "status.get", on_record=record)
        keys = ("radio", "link", "config_revision")
        prior = {key: baseline[key] for key in keys}
        latest = {key: after[key] for key in keys}
        error = reply.error.code if reply.error else None
        passed = error == "INVALID_ARGUMENT" and latest == prior
        assessed = {
            "direction": "host_assessment",
            "configuration_before": prior,
            "configuration_after": latest,
            "expected_error": "INVALID_ARGUMENT",
            "observed_error": error,
            "outcome": "pass" if passed else "fail",
        }
        record(assessed)
        return after, assessed

    async def matrix_serial_case(self, run, case, adapter):
        role = case["role"]
        binding = run.get("serial_recovered_bindings", {}).get(role, run["physical_bindings"][role])
        node = adapter.current(binding)
        if node.control_transport() != case["transport"]:
            raise ValueError("Selected serial transport changed before the case")
        before = node.snapshot()

        def record(document):
            self.ledger.append(run["id"], case["id"], document)

        variant = case["variant"]
        if variant == "health_silence":
            await self.matrix_health_silence(run, case, adapter, node, binding, record)
            return
        assessed = None
        status = None
        health_evidence = None
        async with asyncio.timeout(60):
            if variant in serial_framing.VARIANTS:
                baseline = await adapter.request(binding, "status.get", on_record=record)
                adapter.current(binding)
                status, boundaries = await node.exercise_serial_framing(variant, record)
                adapter.current(binding)
                assessed = serial_framing.assess_counters(variant, baseline, status)
                if (
                    boundaries
                    and boundaries["checked_boundaries"] != boundaries["expected_boundaries"]
                ):
                    assessed["outcome"] = "fail"
                record({"direction": "host_fixture", "counter_assessment": assessed})
            elif variant == "configuration_unchanged":
                status, assessed = await self.configuration_refusal(adapter, binding, record)
            elif variant in serial_compatibility.INCOMPATIBILITIES:
                identity = await adapter.request(binding, "hello", on_record=record)
                assessed = await self.check_incompatible_hello(node.role, identity, variant)
                record(assessed)
            elif variant in serial_replies.VARIANTS:
                assessed = await node.exercise_reply_recovery(variant, record)
                record(assessed)
            elif variant == "stale_boot":
                if not node.observed_boot_transition():
                    raise ValueError("Connect the same device and transport before and after reset")
                assessed = await node.exercise_stale_boot(record)
                record(assessed)
            elif variant == "conflicting_identity":
                await node.exercise_reply_conflict(record)
            elif variant == "competing_claim":
                await adapter.request(binding, "control.keepalive", on_record=record)
                adapter.current(binding)
                await node.exercise_competing_claim(record)
            elif variant == "lease_recovery":
                await node.exercise_lease_recovery(record)
            elif variant == "valid_control_cycles":
                for _ in range(case["cycles"]):
                    adapter.current(binding)
                    await node.exercise_control_cycle(record)
                cursor = self.ledger.store.node_observation_cursor()
                start = await adapter.request(binding, "status.get", on_record=record)
                status = start
                waits = (3.25, 0.5, 0.5) if case["cycles"] == 10 else (0,)
                for delay in waits:
                    if delay:
                        await asyncio.sleep(delay)
                        status = await adapter.request(binding, "status.get", on_record=record)
                    adapter.current(binding)
                    health_evidence = serial_case_evidence.collect_c1_health(
                        self.ledger.store.node_health_after(cursor),
                        binding=binding,
                        after_cursor=cursor,
                        start_uptime_us=start["uptime_us"],
                        end_uptime_us=status["uptime_us"],
                    )
                    if health_evidence["complete"]:
                        break
                record({"direction": "host_assessment", "periodic_health": health_evidence})
            else:
                command, arguments, expected = SERIAL_ERROR_CASES[case["variant"]]
                try:
                    await adapter.request(binding, command, arguments, on_record=record)
                except ValueError as exc:
                    if not str(exc).startswith(expected + ":"):
                        raise
                else:
                    raise ValueError("The invalid request unexpectedly succeeded")
            if status is None:
                status = await adapter.request(binding, "status.get", on_record=record)
        after = node.snapshot()
        if (
            status["state"] != "idle"
            or status["node_role"] != case["role"]
            or after["framing_errors"] != before["framing_errors"]
            or after["event_gaps"] != before["event_gaps"]
            or status["telemetry_drops"] != before["health"]["telemetry_drops"]
        ):
            raise ValueError("Serial case did not restore idle control with complete telemetry")
        outcome = assessed["outcome"] if assessed is not None else "pass"
        assertions = [{"code": variant, "outcome": outcome}]
        if health_evidence is not None:
            timing_outcome = "pass" if health_evidence["complete"] else "inconclusive"
            assertions.append({"code": "periodic_health_cadence", "outcome": timing_outcome})
            case["measurements"] = {
                "serial_health": {
                    name: value for name, value in health_evidence.items() if name != "rows"
                }
            }
            if case["cycles"] == 10:
                outcome = timing_outcome
        case.update(
            status="completed",
            assessment=outcome,
            cleanup_verified=True,
            assertions=assertions,
        )

    async def matrix_health_silence(self, run, case, adapter, node, binding, record):
        port = node.port
        assessment = await node.exercise_health_silence(record)
        record(assessment)
        await node.connect(port)
        restored = adapter.bind(node.role)
        status = await adapter.request(restored, "status.get", on_record=record)
        if (
            restored["connection_id"] == binding["connection_id"]
            or restored["device_id"] != binding["device_id"]
            or restored["boot_id"] != binding["boot_id"]
            or node.control_transport() != case["transport"]
            or status["state"] != "idle"
            or status["node_role"] != node.role
        ):
            await node.close()
            raise ValueError(
                "Health-silence recovery did not restore the same idle device and boot"
            )
        record(
            {
                "direction": "host_assessment",
                "previous_binding": binding,
                "recovered_binding": restored,
            }
        )
        run.setdefault("serial_recovered_bindings", {})[node.role] = restored
        outcome = assessment["outcome"]
        case.update(
            status="completed",
            assessment=outcome,
            cleanup_verified=True,
            assertions=[{"code": case["variant"], "outcome": outcome}],
        )

    @staticmethod
    async def check_incompatible_hello(role, identity, variant):
        fixture = serial_compatibility.IdentityFixture(v2.Hello.model_validate(identity), variant)
        candidate = NodeSession(role, lambda *_: None, opener=lambda _: fixture)
        try:
            try:
                await candidate.connect("isolated-compatibility-fixture")
            except ValueError as exc:
                error = str(exc)
            else:
                error = None
            closed = fixture.closed and not candidate.connected and candidate.serial is None
            only_hello = [command["name"] for command in fixture.commands] == ["hello"]
            passed = (
                error == f"Node {role}: UNSUPPORTED_VERSION: {fixture.expected_error}"
                and closed
                and only_hello
                and not candidate.tasks
                and not candidate.pending
                and candidate.wire_profile is None
            )
            return {
                "direction": "host_fixture",
                "scope": "isolated bootstrap hello fixture based on an observed node identity",
                "modified_field": fixture.field,
                "commands": fixture.commands,
                "reply": fixture.reply.model_dump() if fixture.reply else None,
                "expected_error": fixture.expected_error,
                "connection_error": error,
                "port_closed": closed,
                "outcome": "pass" if passed else "fail",
            }
        finally:
            if candidate.serial is not None or candidate.tasks:
                await candidate.close(release=False)

    async def matrix_radio_child(
        self, run, case, request, radio, adapter, purpose, *, numbered=None
    ):
        for binding in run["physical_bindings"].values():
            adapter.current(binding)
        previous_task = radio.task
        parent = asyncio.current_task()

        async def start_child():
            if parent.cancelling():
                raise asyncio.CancelledError
            return await (
                radio.start(request, numbered=numbered) if numbered else radio.start(request)
            )

        start = asyncio.create_task(start_child())
        cancelled = False
        try:
            child = await asyncio.shield(start)
        except asyncio.CancelledError:
            # RadioRuns.start registers the child and its task without suspending.
            # A delayed start can be cancelled before it registers. After that
            # point keep its ID so the case can stop it and record cleanup.
            if not start.done() and radio.task is previous_task:
                start.cancel()
            child = await start
            cancelled = True
        identifier = child["id"]
        task = radio.task
        try:
            case["run_ids"].append(identifier)
            self.ledger.save(run)
            if cancelled:
                raise asyncio.CancelledError
            await asyncio.shield(task)
        finally:
            if not task.done():
                await radio.stop(identifier)
            result = radio.get(identifier)
            cleanup = bool((result.get("cleanup") or {}).get("confirmed"))
            self.ledger.append(
                run["id"],
                case["id"],
                {
                    "ordinal": len(case["run_ids"]),
                    "purpose": purpose,
                    "child_run_id": identifier,
                    "session_id": result["session_id"],
                    **({"message_id": result["message_id"]} if numbered else {}),
                    "status": result["status"],
                    "applied_settings": result["applied_settings"],
                    "configuration_check": result.get("configuration_check"),
                    **(
                        {"resource_refusal": result["resource_refusal"]}
                        if "resource_refusal" in result
                        else {}
                    ),
                    **(
                        {
                            "receive_timeout_control": result["receive_timeout_control"],
                            "terminal_summaries": result["summaries"],
                            "missing_evidence": result.get("missing_evidence"),
                        }
                        if "receive_timeout_control" in result
                        else {}
                    ),
                    "verification": result.get("verification"),
                    "accounting": result.get("accounting"),
                    **(
                        {"lab_producer": result["lab_producer"]}
                        if "lab_producer" in result
                        else {}
                    ),
                    **(
                        {
                            "timeout_source_recovery": result["timeout_source_recovery"],
                            "retired_data_artifacts": result["cleanup"].get(
                                "retired_data_artifacts", {}
                            ),
                        }
                        if "timeout_source_recovery" in result
                        else {}
                    ),
                    **(
                        {"protection_observation": content_series.protection_observation(result)}
                        if run["catalog_id"] == "SEC-01" and case["driver"] == "content_series"
                        else {}
                    ),
                    "cleanup_confirmed": cleanup,
                    "wire_sha256": result.get("wire_sha256"),
                    "error": result.get("error"),
                    "export": f"/api/radio/runs/{identifier}/export",
                },
            )
        if not cleanup:
            raise ValueError("A child left bench cleanup unconfirmed")
        return result

    @staticmethod
    def verified_link_child(result):
        return (
            result["status"] == "completed"
            and (result.get("verification") or {}).get("bytes_equal")
            and (result.get("accounting") or {}).get("evidence_complete")
        )

    async def matrix_mismatch_case(self, run, case, spec, radio, adapter):
        control = link_request(spec, case, 0)
        request = PeerMismatchCheck.from_control(control)
        rejection = await self.matrix_radio_child(
            run, case, request, radio, adapter, "configuration_mismatch"
        )
        expected = (
            rejection["status"] == "failed"
            and rejection.get("configuration_check") == "peer_mismatch"
            and rejection["failure_stage"] == "configuring"
            and not rejection["prepared"]
            and not rejection["events"]
            and len(rejection["applied_settings"]) == 2
            and rejection["applied_settings"]["A"]["radio"]
            != rejection["applied_settings"]["B"]["radio"]
        )
        valid = await self.matrix_radio_child(
            run, case, control, radio, adapter, "restored_configuration"
        )
        recovered = self.verified_link_child(valid)
        case.update(
            status="completed",
            assessment="pass" if expected and recovered else "inconclusive",
            cleanup_verified=True,
            assertions=[
                {
                    "code": "confirmed_mismatch_rejected_before_arming",
                    "outcome": "pass" if expected else "inconclusive",
                },
                {
                    "code": "matched_settings_recovered_delivery",
                    "outcome": "pass" if recovered else "inconclusive",
                },
            ],
        )

    async def matrix_receive_timeout(self, run, case, spec, radio, adapter):
        control = link_request(spec, case, 0)
        trial = await self.matrix_radio_child(
            run,
            case,
            ReceiveTimeoutRunRequest(**control.model_dump()),
            radio,
            adapter,
            "receiver_armed_sender_not_started",
        )
        observed = (
            trial["status"] == "completed"
            and (trial["accounting"] or {}).get("evidence_complete") is True
        )
        recovered = False
        if observed:
            valid = await self.matrix_radio_child(
                run, case, control, radio, adapter, "fresh_matched_delivery"
            )
            recovered = (
                self.verified_link_child(valid)
                and valid["session_id"] != trial["session_id"]
                and valid["physical_bindings"] == trial["physical_bindings"]
                and all(
                    valid["applied_settings"][role][key] == trial["applied_settings"][role][key]
                    for role in "AB"
                    for key in ("radio", "link")
                )
            )
        case.update(
            status="completed",
            assessment="pass" if observed and recovered else "inconclusive",
            cleanup_verified=True,
            assertions=[
                {
                    "code": "receiver_timeout_without_transmission_or_delivery",
                    "outcome": "pass" if observed else "inconclusive",
                },
                {
                    "code": "fresh_session_matched_settings_recovered_delivery",
                    "outcome": "pass" if recovered else "inconclusive",
                },
            ],
        )

    async def sec01_public_vectors(self, run, host):
        service = host.diagnostics
        run["public_vector_checks"] = []
        required = {case["public_vector_bytes"] for case in run["cases"] if case["ready"]}
        for payload_bytes in sorted(required):
            for role in ("A", "B"):
                binding = run["physical_bindings"][role]
                node = host.adapter.current(binding)
                if blockers := timed_series.crypto_blockers(node):
                    raise ValueError(blockers[0])
                diagnostic_id = task = None

                def registered(identifier):
                    nonlocal diagnostic_id
                    diagnostic_id = identifier
                    run["active_public_vector_diagnostic_id"] = identifier
                    self.ledger.save(run)

                try:
                    args = content_series.public_vector_request(payload_bytes)
                    await service.start(role, binding, args.model_dump(), on_created=registered)
                    task = service.task
                    await asyncio.shield(task)
                finally:
                    if task is not None and not task.done():
                        await service.stop()
                    if diagnostic_id:
                        evidence = service.evidence(diagnostic_id, include_records=True)
                        receipt = content_series.public_vector_receipt(
                            run["id"], binding, payload_bytes, evidence
                        )
                        run["public_vector_checks"].append(receipt)
                        run["active_public_vector_diagnostic_id"] = None
                        self.ledger.save(run)
                if not evidence["job"]["cleanup"]["confirmed"]:
                    raise ValueError("SEC-01 public-vector cleanup is unconfirmed")
                host.adapter.current(binding)

    async def sec01_idle_readbacks(self, bindings, adapter):
        return {
            role: content_series.security_idle_state(
                binding, await adapter.request(binding, "status.get", timeout=0.75, retries=0)
            )
            for role, binding in bindings.items()
        }

    async def matrix_security_case(self, run, case, spec, radio, adapter):
        control = content_series.run_request(spec, case, 0)
        bindings = run["physical_bindings"]
        before = await self.matrix_radio_child(run, case, control, radio, adapter, "intact_before")
        baseline = self.verified_link_child(before)
        trial = preflight = None
        observed = False
        if baseline and case["variant"] == "wrong_key":
            trial = await self.matrix_radio_child(
                run,
                case,
                KeyMismatchRunRequest(**control.model_dump()),
                radio,
                adapter,
                "controlled_wrong_receiver_key",
            )
            observed = content_series.matched_auth_rejection(trial, control, bindings)
        elif baseline:
            mismatched = PeerProfileMismatchCheck(**control.model_dump(), peer_security="none")
            starting = await self.sec01_idle_readbacks(bindings, adapter)
            links = {"before": list(case["run_ids"])}
            result = radio.preflight(mismatched)
            ending = await self.sec01_idle_readbacks(bindings, adapter)
            links["after"] = list(case["run_ids"])
            preflight = content_series.peer_profile_preflight_evidence(
                bindings, control, result, starting, ending, links
            )
            self.ledger.append(run["id"], case["id"], {"security_profile_preflight": preflight})
            observed = preflight["verified"]
        after = await self.matrix_radio_child(run, case, control, radio, adapter, "intact_after")
        recovery = content_series.security_control_evidence(
            before, after, trial, control, bindings, radio.content
        )
        idle = await self.sec01_idle_readbacks(bindings, adapter)
        recovered = recovery["verified"] and all(
            content_series.unkeyed_idle(idle[role], binding) for role, binding in bindings.items()
        )
        assessment = {
            "before_after_controls": recovery,
            "idle_after_recovery": idle,
            "wrong_key": (
                {
                    "radio_run_id": trial["id"],
                    "verified": observed,
                    "auth_rejected": 1 if observed else None,
                }
                if case["variant"] == "wrong_key" and trial
                else None
            ),
            "profile_preflight": preflight,
        }
        self.ledger.append(run["id"], case["id"], {"security_negative_evidence": assessment})
        case.update(
            status="completed",
            assessment="pass" if observed and recovered else "inconclusive",
            cleanup_verified=True,
            measurements=assessment,
            assertions=[
                {"code": case["variant"], "outcome": "pass" if observed else "inconclusive"},
                {
                    "code": "matched_intact_controls",
                    "outcome": "pass" if recovered else "inconclusive",
                },
            ],
        )

    async def matrix_sweep_echoes(self, run, case, spec, radio, adapter, reference):
        requested = case["echo_count"]
        policy = rf_sweeps.VERIFIED_COMPANIONS.get(spec.catalog_id)
        matched, excluded = [], []
        if not case["echo_blockers"]:
            request = rf_sweeps.echo_request(spec, case)
            for _ in range(requested):
                echo = await self.matrix_radio_child(
                    run, case, request, radio, adapter, "matched_rtt"
                )
                if rf_sweeps.matched_echo(
                    reference, echo, request=request if policy is not None else None
                ):
                    matched.append(echo["id"])
                elif policy is not None:
                    excluded.append(
                        {"run_id": echo["id"], "reason": "request_or_readback_mismatch"}
                    )
        distribution = await radio.collect_echo_distribution(matched) if matched else {"groups": []}
        report = rf_sweeps.echo_report(distribution, requested, required_policy=policy)
        if policy is not None:
            report["blocked_or_excluded"] = {"blockers": case["echo_blockers"], "runs": excluded}
        self.ledger.append(
            run["id"],
            case["id"],
            {
                "matched_rtt": report,
                "echo_run_ids": matched,
                "round_trip_distribution": distribution,
            },
        )
        return report

    async def matrix_link_case(self, run, case, spec, host):
        radio, adapter = host.radio, host.adapter
        if case["driver"] == "known_data_batch" or case.get("numbered_protection"):
            request = link_request(spec, case, 0)

            async def run_child(child_request, numbered):
                return await self.matrix_radio_child(
                    run, case, child_request, radio, adapter, "known_data", numbered=numbered
                )

            runner = (
                content_series.run_protection_series
                if case.get("numbered_protection")
                else if02_series.run_series
            )
            case.update(
                await runner(
                    radio,
                    request,
                    case["message_count"],
                    run_child,
                    lambda document: self.ledger.append(run["id"], case["id"], document),
                )
            )
            return
        if case["driver"] == "rf_sweep":
            await self.matrix_rf_cohort(run, case, spec, radio, adapter)
            return
        if case["driver"] != "content_series":
            raise ValueError("The selected link workload has no registered runner")
        verified = 0
        packets = []
        for ordinal in range(case["message_count"]):
            request = link_request(spec, case, ordinal)
            if run["catalog_id"] == "PKT-01":
                result, packet = await self.matrix_packet_member(
                    run, case, host, request, sample_memory=ordinal == 0
                )
                packets.append(packet)
            else:
                result = await self.matrix_radio_child(
                    run, case, request, radio, adapter, "known_data"
                )
            verified += int(bool(self.verified_link_child(result)))
        outcome = "pass" if verified == case["message_count"] else "inconclusive"
        case.update(
            status="completed",
            assessment=outcome,
            measurements={
                "verified_messages": verified,
                "requested_messages": case["message_count"],
            },
            cleanup_verified=True,
            assertions=[{"code": "complete_independent_readbacks", "outcome": outcome}],
        )
        if packets:
            measured = [
                packet["reassembly_duration_us"]
                for packet in packets
                if packet["assessment"] == "verified"
            ]
            receiver_evidence = len(measured) == case["message_count"]
            case["assertions"].append(
                {
                    "code": "exact_receiver_fragment_and_reassembly_evidence",
                    "outcome": "pass" if receiver_evidence else "inconclusive",
                }
            )
            if not receiver_evidence:
                case["assessment"] = "inconclusive"
                case["reason"] = "Independent fragment or reassembly evidence is incomplete"
            case["measurements"]["packet_reassembly"] = (
                packet_reassembly_evidence.summarize_positive_case(
                    packets,
                    planned_members=case["message_count"],
                    fragments_per_member=case["fragment_count"],
                )
            )

    async def matrix_packet_member(self, run, case, host, request, *, sample_memory):
        receiver = case["direction"][-1]
        observed = None
        saved = None
        try:
            if sample_memory and not memory_matrix.role_blockers(
                self.ledger.nodes[receiver], receiver
            ):
                host.adapter.current(run["physical_bindings"][receiver])
                duration = min(request.timeout_ms + 20000, 300000)
                start = asyncio.create_task(host.observations.start_memory(receiver, duration))
                try:
                    observed = await asyncio.shield(start)
                except asyncio.CancelledError:
                    observed = await start
                    raise
                case["observation_ids"] = {receiver: observed["observation_id"]}
                self.ledger.save(run)
            result = await self.matrix_radio_child(
                run, case, request, host.radio, host.adapter, "known_data"
            )
        finally:
            if observed:
                host.adapter.current(run["physical_bindings"][receiver])
                saved = await host.observations.collect_memory(
                    receiver, observed["observation_id"], stop=True
                )
                memory = saved["evidence"]["memory"]
                self.ledger.append(
                    run["id"],
                    case["id"],
                    {
                        "packet_receiver_memory": {
                            "role": receiver,
                            "evidence_id": saved["id"],
                            "evidence_sha256": saved["evidence_sha256"],
                            "export": f"/api/workload-assessments/{saved['id']}/export",
                            "status": memory["status"],
                        }
                    },
                )
                if memory["status"]["active"]:
                    raise ValueError("Packet receiver memory observation is still active")

        readback = {}
        for kind in ("source", "recovered"):
            try:
                readback[kind] = host.radio.content(result["id"], kind).read_bytes()
            except (OSError, ValueError):
                readback[kind] = None
        packet = packet_reassembly_evidence.assess_reassembly(
            result, readback["source"], readback["recovered"], memory_assessment=saved
        )
        self.ledger.append(
            run["id"], case["id"], {"radio_run_id": result["id"], "packet_reassembly": packet}
        )
        return result, packet

    async def matrix_numbered_rf_data(self, run, case, spec, radio, adapter, samples, session):
        request = link_request(spec, case, 0)
        count = case["message_count"]
        clear = request.security == "none"
        latest = reference = None
        session.update(
            source_seed=request.source_seed, requested_messages=count, recorded_members=0
        )

        async def run_child(child_request, numbered):
            nonlocal latest
            latest = await self.matrix_radio_child(
                run, case, child_request, radio, adapter, "known_data", numbered=numbered
            )
            return latest

        def record(document):
            nonlocal reference
            member = (
                document.get("if02_numbered_member")
                if clear
                else (document if document.get("protection_cohort_member") else None)
            )
            if member is not None:
                identifier = member["run_id" if clear else "child_run_id"]
                session["recorded_members"] += 1
                exact = (
                    member["rf_delivery_evidence_complete"] if clear else not member["exclusions"]
                )
                if latest is not None and latest["id"] == identifier and exact:
                    if (sample := rf_sweeps.observation(latest)) is not None:
                        samples.append(sample)
                        reference = latest
                        document = {**document, "radio_run_id": identifier, "observation": sample}
                if "observation" not in document:
                    session.setdefault("unresolved_ordinal", member["ordinal"])
            if "numbered_session_cleanup" in document or "protection_session_cleanup" in document:
                session.update(
                    session_id=document["session_id"],
                    wire_run_id=document["wire_run_id"],
                    cleanup_verified=document["confirmed" if clear else "cleanup_confirmed"],
                    unresolved_ordinal=session.get("unresolved_ordinal")
                    or document.get("unresolved_ordinal"),
                    undispatched_ordinals=document["undispatched_ordinals"],
                )
            self.ledger.append(run["id"], case["id"], document)

        if clear:
            outcome = await if02_series.run_series(radio, request, count, run_child, record)
        else:
            outcome = await content_series.run_protection_series(
                radio, request, count, run_child, record, observe_non_delivery=True
            )
        session.update(
            status=outcome["status"], reason=outcome["reason"] if len(samples) < count else None
        )
        return reference

    async def rf_idle_readback(self, run, case, adapter, phase, evidence_key, project):
        observed = {}
        for role, binding in run["physical_bindings"].items():
            try:
                async with asyncio.timeout(3):
                    status = await adapter.request(binding, "status.get")
                observed[role] = project(binding, status)
            except (KeyError, OSError, TypeError, ValueError, TimeoutError) as exc:
                observed[role] = {"binding": binding, "error": str(exc) or type(exc).__name__}
        self.ledger.append(
            run["id"], case["id"], {evidence_key: {"phase": phase, "nodes": observed}}
        )
        return observed

    async def matrix_rf_cohort(self, run, case, spec, radio, adapter):
        verified = 0
        observations = []
        result = timing = measurements = None
        session = {} if case.get("numbered_data") else None
        if session is not None:
            case["measurements"] = {"numbered_data_session": session}
        timeout_ms = case["cohort_budget"]["host_case_timeout_ms"]
        loop = asyncio.get_running_loop()
        started = loop.time()
        timed_out = False
        policy = rf_sweeps.VERIFIED_COMPANIONS.get(spec.catalog_id)
        recovery_request = link_request(spec, case, 0) if spec.catalog_id == "RF-03" else None
        before = after = after_power = {}
        try:
            async with asyncio.timeout(timeout_ms / 1000):
                if recovery_request is not None:
                    before = await self.rf_idle_readback(
                        run,
                        case,
                        adapter,
                        "before_data",
                        "rf_idle_memory",
                        rf_sweeps.idle_memory_snapshot,
                    )
                if session is not None:
                    result = await self.matrix_numbered_rf_data(
                        run, case, spec, radio, adapter, observations, session
                    )
                else:
                    for ordinal in range(case["message_count"]):
                        result = await self.matrix_radio_child(
                            run,
                            case,
                            link_request(spec, case, ordinal),
                            radio,
                            adapter,
                            "known_data",
                        )
                        verified += int(bool(self.verified_link_child(result)))
                        if (sample := rf_sweeps.observation(result)) is not None:
                            observations.append(sample)
                            self.ledger.append(
                                run["id"],
                                case["id"],
                                {"radio_run_id": result["id"], "observation": sample},
                            )
                if case.get("echo_count") and result is not None:
                    measurements = rf_sweeps.report(observations, case["message_count"])
                    if policy is None or (
                        session["cleanup_verified"] and measurements["complete_observation_cohort"]
                    ):
                        timing = await self.matrix_sweep_echoes(
                            run, case, spec, radio, adapter, result
                        )
                if recovery_request is not None and session.get("cleanup_verified"):
                    after = await self.rf_idle_readback(
                        run,
                        case,
                        adapter,
                        "after_cleanup",
                        "rf_idle_memory",
                        rf_sweeps.idle_memory_snapshot,
                    )
                if (
                    spec.catalog_id == "RF-04"
                    and case["group"] == "C3"
                    and session.get("cleanup_verified")
                ):
                    after_power = await self.rf_idle_readback(
                        run,
                        case,
                        adapter,
                        "after_cleanup",
                        "rf04_idle_power",
                        rf_sweeps.idle_radio_snapshot,
                    )
        except TimeoutError:
            timed_out = True
        if timed_out and case["run_ids"]:
            last = radio.get(case["run_ids"][-1])
            if not (last.get("cleanup") or {}).get("confirmed") or (
                session is not None and not session.get("cleanup_verified")
            ):
                raise ValueError("RF cohort deadline left child cleanup unconfirmed")
        elapsed_ms = (loop.time() - started) * 1000
        deadline = {
            "scheduled_work_limit_ms": timeout_ms,
            "host_elapsed_ms_including_cleanup": elapsed_ms,
            "deadline_reached": timed_out,
            "retained_children": len(case["run_ids"]),
        }
        self.ledger.append(run["id"], case["id"], {"host_cohort_window": deadline})
        if measurements is None:
            measurements = rf_sweeps.report(observations, case["message_count"])
        if session is not None:
            verified = measurements["delivered_messages"]
        complete = measurements["complete_observation_cohort"]
        if policy is not None and case.get("echo_count") and timing is None:
            timing = rf_sweeps.echo_report(
                {"groups": []}, case["echo_count"], required_policy=policy
            )
            timing["blocked_or_excluded"] = {
                "blockers": [
                    "The scheduled-work deadline was reached"
                    if timed_out
                    else "The numbered DATA cohort lacks complete matched evidence and cleanup"
                ],
                "runs": [],
            }
        matched_complete = not case.get("echo_count") or (
            timing is not None and timing["unresolved"] == 0
        )
        recovery = (
            rf_sweeps.idle_memory_recovery(before, after, recovery_request)
            if recovery_request is not None
            else None
        )
        recovery_recorded = recovery is None or recovery["tracked_resources_restored"] is True
        power = (
            rf_sweeps.power_setting_evidence(case, result, measurements, after_power)
            if spec.catalog_id == "RF-04"
            else None
        )
        power_readback = power is None or (
            power["matched_driver_settings"]
            and (case["group"] != "C3" or power["after_control_idle"]["status"] == "observed")
        )
        case.update(
            status="failed" if timed_out else "completed",
            reason="The RF cohort scheduled-work deadline was reached"
            if timed_out
            else session.get("reason")
            if session is not None and not complete
            else None,
            assessment="pass"
            if complete
            and matched_complete
            and recovery_recorded
            and power_readback
            and not timed_out
            else "inconclusive",
            measurements={
                "verified_messages": verified,
                "host_cohort_window": deadline,
                **measurements,
                **({"numbered_data_session": session} if session is not None else {}),
                **({"matched_rtt": timing} if timing is not None else {}),
                **({"idle_memory": recovery} if recovery is not None else {}),
                **({"power_setting": power} if power is not None else {}),
            },
            cleanup_verified=True,
            assertions=[
                {
                    "code": "complete_rf_observation_cohort",
                    "outcome": "pass" if complete else "inconclusive",
                },
            ],
        )
        if power is not None:
            self.ledger.append(run["id"], case["id"], {"power_setting": power})
            case["assertions"].append(
                {
                    "code": "requested_transmitter_power_and_fixed_receiver_readback",
                    "outcome": "pass" if power_readback else "inconclusive",
                }
            )
        if recovery is not None:
            case["assertions"].append(
                {
                    "code": "same_boot_idle_tracked_resources",
                    "outcome": "pass" if recovery_recorded else "inconclusive",
                }
            )
        if case.get("echo_count"):
            case["assertions"].append(
                {
                    "code": "matched_requester_clock_echo_cohort",
                    "outcome": "pass" if matched_complete else "inconclusive",
                }
            )

    async def matrix_echo_case(self, run, case, spec, radio, adapter):
        request = timed_series.echo_request(spec, case)
        for _ in range(case["message_count"]):
            await self.matrix_radio_child(run, case, request, radio, adapter, "matched_echo")
        distribution = await radio.collect_echo_distribution(case["run_ids"])
        groups = distribution["groups"]
        expected = request.plan()
        complete = False
        if len(groups) == 1:
            [group] = groups
            cohort = group["cohort"]
            profile = cohort.get("profile_provenance") or {}
            complete = (
                group["n"] == len(group.get("observed_local_phases", [])) == case["message_count"]
                and not group["exclusions"]
                and profile.get("status") == "verified"
                and profile.get("policy") == "matched"
                and cohort["radio"] == expected.radio.model_dump()
                and cohort["link"] == expected.link.model_dump()
                and cohort["security"] == expected.spec.security
                and cohort["message_bytes"] == expected.spec.message_bytes
                and cohort["source_seed"] == expected.spec.source_seed
                and cohort["timeout_ms"] == expected.spec.max_duration_ms
                and f"{cohort['requester']}_TO_{cohort['responder']}" == expected.spec.direction
            )
        self.ledger.append(run["id"], case["id"], {"round_trip_distribution": distribution})
        case.update(
            status="completed",
            assessment="pass" if complete else "inconclusive",
            measurements={
                "requested_echoes": case["message_count"],
                "verified_echoes": sum(group["n"] for group in groups),
                "distribution_count": len(groups),
                "requester_rtt_groups": [
                    {
                        "requester": group["cohort"]["requester"],
                        "requester_identity": group["cohort"]["requester_identity"],
                        "n": group["n"],
                        "median_us": group["median_us"],
                        "p95_us": group["p95_us"],
                        "samples_us": [sample["rtt_us"] for sample in group["samples"]],
                        "excluded_count": len(group["exclusions"]),
                        "exclusions": group["exclusions"],
                        "profile_provenance": group["cohort"].get("profile_provenance"),
                        "observed_local_phases": group.get("observed_local_phases", []),
                        "host_transactions": [
                            {
                                "run_id": sample["run_id"],
                                "elapsed_ns": sample["host_transaction_ns"],
                            }
                            for sample in group["samples"]
                        ],
                    }
                    for group in groups
                ],
            },
            cleanup_verified=True,
            assertions=[
                {
                    "code": "requester_local_exact_echo_distribution",
                    "outcome": "pass" if complete else "inconclusive",
                }
            ],
        )

    async def matrix_echo_timeout(self, run, case, spec, radio, adapter):
        control = timed_series.echo_request(spec, case)
        trial = timed_series.echo_timeout_request(spec, case)
        before = await self.matrix_radio_child(
            run, case, control, radio, adapter, "intact_echo_before"
        )
        missing = await self.matrix_radio_child(
            run, case, trial, radio, adapter, "responder_stopped"
        )
        after = await self.matrix_radio_child(
            run, case, control, radio, adapter, "intact_echo_after"
        )
        report = timed_series.controlled_timeout_report(missing)
        recovery = timed_series.matched_echo_recovery(before, missing, after, control)
        recovered = recovery["verified"]
        self.ledger.append(
            run["id"],
            case["id"],
            {"controlled_echo_timeout": report, "echo_recovery": recovery},
        )
        case.update(
            status="completed",
            assessment="pass" if report["verified"] and recovered else "inconclusive",
            cleanup_verified=True,
            measurements={**report, "matched_controls": recovered, "echo_recovery": recovery},
            assertions=[
                {
                    "code": "bounded_requester_timeout_keeps_rtt_null",
                    "outcome": "pass" if report["verified"] else "inconclusive",
                },
                {
                    "code": "exact_rtt_before_and_after",
                    "outcome": "pass" if recovered else "inconclusive",
                },
            ],
        )

    async def matrix_crypto_case(self, run, case, host, *, study=None):
        role = case["role"]
        binding = run["physical_bindings"][role]
        node = host.adapter.current(binding)
        if study is None:
            before = await host.adapter.request(binding, "status.get")
        else:
            before_pair = await study.before(case)
            before = before_pair[role]["status"]
        if blockers := timed_series.crypto_blockers(node):
            raise ValueError(blockers[0])
        args = crypto_benchmark_v2.Arguments(
            iterations=case["iterations"], payload_bytes=case["message_bytes"]
        )
        service = host.diagnostics
        task = None
        clean = False
        primary = None

        def on_created(identifier):
            case["diagnostic_run_id"] = identifier
            self.ledger.save(run)

        cutoff = sec04_memory_recovery.CASE_CUTOFF_S if study is not None else None
        if study is not None:
            started_ns = study.clock()
        try:
            async with asyncio.timeout(cutoff):
                options = {"single_dispatch": True} if study is not None else {}
                await service.start(
                    role, binding, args.model_dump(), on_created=on_created, **options
                )
                task = service.task
                if study is None:
                    await asyncio.shield(task)
                else:
                    await study.supervise(task)
            if study is not None:
                terminal_ns = study.clock()
        except (Exception, asyncio.CancelledError) as exc:
            primary = exc
            if study is not None and isinstance(exc, TimeoutError):
                raise TimeoutError("SEC-04 active diagnostic reached the 30-second cutoff") from exc
            raise
        finally:
            try:
                if task is not None and not task.done():
                    await service.stop()
                if identifier := case.get("diagnostic_run_id"):
                    job = service.get(identifier)
                    cleanup = job.get("cleanup") or {}
                    clean = cleanup.get("confirmed") is True
                    if study is not None:
                        case["cleanup_verified"] = clean
                    self.ledger.append(
                        run["id"],
                        case["id"],
                        {
                            "diagnostic_run_id": identifier,
                            "identity": job["identity"],
                            "status": job["status"],
                            "cleanup_confirmed": clean,
                            "cleanup": cleanup,
                            "wire_sha256": job.get("wire_sha256"),
                            "error": job.get("error"),
                            "evidence": (
                                f"/api/diagnostic-runs/{identifier}/evidence?include_records=true"
                            ),
                        },
                    )
            except (Exception, asyncio.CancelledError) as exc:
                if primary is None:
                    raise
                self.ledger.append(
                    run["id"], case["id"],
                    {"diagnostic_cleanup_error": str(exc) or type(exc).__name__},
                )
        if not clean:
            raise ValueError("Local benchmark cleanup is unconfirmed")
        if study is None:
            after = await host.adapter.request(binding, "status.get")
        else:
            immediate = await study.sample(
                "active_recovery", 0, terminal_ns, case["id"],
                completed_role=role if job["status"] == "completed" else None,
            )
            after = immediate[role]["status"]
        evidence = service.evidence(identifier, include_records=True)
        if study is not None:
            case["diagnostic_operations_sha256"] = sec04_memory_recovery.verify_timing_custody(
                evidence, binding, identifier, study.diagnostic_ids
            )
            study.diagnostic_ids.add(identifier)
            study.record(
                case["id"], diagnostic_run_id=identifier,
                operation_events_sha256=case["diagnostic_operations_sha256"],
                active_start_host_monotonic_ns=started_ns,
                active_terminal_host_monotonic_ns=terminal_ns,
            )
        report = timed_series.crypto_report(evidence["operation_events"] or [])
        complete = (
            job["status"] == "completed"
            and report["complete"]
            and report["identification"]["payload_bytes"] == case["message_bytes"]
            and all(path["n"] == case["iterations"] for path in report["distributions"].values())
            and before["telemetry_drops"] == after["telemetry_drops"]
        )
        self.ledger.append(
            run["id"], case["id"], {"crypto_timing": report, "before": before, "after": after}
        )
        if study is not None:
            case["timing_assessment"] = "pass" if complete else "inconclusive"
            case["measurements"] = report
            self.ledger.save(run)
            if not complete:
                raise ValueError("SEC-04 timing records are incomplete or invalid")
            await study.after(case, before_pair, terminal_ns, immediate)
        case.update(
            status="completed",
            assessment="pass" if complete else "inconclusive",
            measurements=report,
            cleanup_verified=True,
            assertions=[
                {
                    "code": "complete_public_vector_timing_samples",
                    "outcome": "pass" if complete else "inconclusive",
                }
            ],
        )

    async def matrix_ops_control_recovery(self, run, case, spec, host):
        adapter, radio = host.adapter, host.radio
        request = ops_matrix.known_data_request(case, spec.seed + case["repetition"] - 1)
        target = case["direction"][0]
        binding = run["physical_bindings"][target]

        def record(document):
            self.ledger.append(
                run["id"],
                case["id"],
                {"target_role": target, "host_monotonic_ns": monotonic_ns(), **document},
            )

        before = await self.matrix_radio_child(run, case, request, radio, adapter, "before_control")
        initial_ok = bool(self.verified_link_child(before))
        assessed = {"outcome": "inconclusive"}
        if initial_ok:
            try:
                if case["variant"] == "invalid_configuration":
                    status, assessed = await self.configuration_refusal(adapter, binding, record)
                else:
                    baseline = await adapter.request(binding, "status.get", on_record=record)
                    assessed = await adapter.current(binding).exercise_reply_recovery(
                        "lost_reply", record
                    )
                    status = await adapter.request(binding, "status.get", on_record=record)
                    keys = ("radio", "link", "config_revision")
                    if not assessed["timed_out"] or any(
                        baseline[key] != status[key] for key in keys
                    ):
                        assessed["outcome"] = "fail"
                    record(assessed)
                if not ops_matrix.idle_status(status):
                    raise ValueError("Controlled interruption did not leave the target idle")
            except (Exception, asyncio.CancelledError):
                cleanup = await adapter.cleanup(binding, local_work=True, on_record=record)
                case["cleanup_verified"] = cleanup["confirmed"]
                record({"controlled_operation_cleanup": cleanup})
                raise

        restored = await self.matrix_radio_child(
            run, case, request, radio, adapter, "after_control"
        )
        controls = ops_matrix.assess_control_series(
            radio, run["physical_bindings"], request, before, restored
        )
        matched_controls = controls["verified"]
        record({"verified_control_series": controls})
        assertions = [
            {"code": case["variant"], "outcome": assessed["outcome"]},
            {
                "code": "verified_data_before_and_after_control",
                "outcome": "pass" if matched_controls else "inconclusive",
            },
        ]
        outcomes = {row["outcome"] for row in assertions}
        case.update(
            status="completed",
            assessment="fail"
            if "fail" in outcomes
            else "pass"
            if outcomes == {"pass"}
            else "inconclusive",
            cleanup_verified=True,
            measurements={
                "target_role": target,
                "control": assessed,
                "verified_control_series": controls,
                "recovered": matched_controls,
            },
            assertions=assertions,
        )

    async def matrix_ops_telemetry_gap(self, run, case, spec, host):
        adapter, radio = host.adapter, host.radio
        control = ops_matrix.known_data_request(case, spec.seed + case["repetition"] - 1)
        before = await self.matrix_radio_child(run, case, control, radio, adapter, "before_gap")
        probe = ReceiveEvidenceGapCheck(**control.model_dump())
        trial = await self.matrix_radio_child(run, case, probe, radio, adapter, "omitted_rx_frame")
        after = await self.matrix_radio_child(run, case, control, radio, adapter, "after_gap")
        gap = ops_matrix.receive_gap_report(trial)
        controls = ops_matrix.assess_control_series(
            radio, run["physical_bindings"], control, before, trial, after
        )
        proved, recovered = gap["verified"], controls["verified"]
        evidence = {
            "fixture": trial.get("receive_evidence_gap"),
            "excluded_from_rf_loss_analysis": proved,
            "verified_recovery": recovered,
            "retained_readback": trial.get("verification"),
            "gap_assessment": gap,
            "verified_control_series": controls,
        }
        self.ledger.append(run["id"], case["id"], {"telemetry_gap_assessment": evidence})
        case.update(
            status="completed",
            assessment="pass" if proved and recovered else "inconclusive",
            cleanup_verified=True,
            measurements=evidence,
            assertions=[
                {
                    "code": "observed_gap_excludes_rf_loss_inference",
                    "outcome": "pass" if proved else "inconclusive",
                },
                {
                    "code": "verified_data_in_fresh_session_after_gap",
                    "outcome": "pass" if recovered else "inconclusive",
                },
            ],
        )

    async def matrix_ops_connection_evidence(self, run, case, spec, host):
        restart = case["driver"] in ("ops_restart_recovery", "campaign_restart_review")
        if restart:
            reference = ops_matrix.restart_reference(spec, case)
            assessor = partial(
                ops_matrix.restart_assessment, expected_campaign=case.get("campaign_request")
            )
        else:
            reference = ops_reconnect.reference(spec, case)
            assessor = ops_reconnect.assess
        try:
            measurements = await host.campaign_exports.run(assessor, host, reference)
        except (OSError, RuntimeError, ValueError) as exc:
            reason = str(exc) or type(exc).__name__
            self.ledger.append(
                run["id"],
                case["id"],
                {"reference": reference.model_dump(), "reason": reason},
            )
            case.update(status="completed", assessment="inconclusive", reason=reason)
            return
        if restart:
            case["campaign_ids"] = [reference.interrupted, reference.recovery]
            run_ids = (
                measurements["interrupted_member_ids"] + measurements["recovery_member_ids"]
                if "recovery_member_ids" in measurements
                else [measurements["interrupted_radio_id"], measurements["recovery_radio_id"]]
            )
            original_assertion = "host_restart_preserved_interrupted_campaign"
        else:
            run_ids = [reference.interrupted, reference.recovery]
            original_assertion = (
                "reset_and_stale_boot_rejection"
                if case["driver"] == "ops_reset_recovery"
                else "usb_loss_and_bounded_peer_stop"
            )
        self.ledger.append(run["id"], case["id"], {"connection_recovery": measurements})
        case.update(
            status="completed",
            assessment="pass",
            cleanup_verified=True,
            run_ids=run_ids,
            measurements=measurements,
            assertions=[
                {"code": original_assertion, "outcome": "pass"},
                {"code": "explicit_reconnect_and_verified_fresh_session", "outcome": "pass"},
            ],
        )

    async def matrix_ops_stability(self, run, case, spec, host):
        adapter = host.adapter
        bindings = run["physical_bindings"]
        baseline = {}
        for role, binding in bindings.items():
            baseline[role] = await adapter.request(binding, "status.get")
            if not ops_matrix.idle_status(baseline[role]):
                raise ValueError(f"Node {role} changed state before stability observation")
        cursor = host.store.node_observation_cursor()
        windows = {
            role: ops_matrix.HealthWindow(binding, adapter.current(binding), baseline[role])
            for role, binding in bindings.items()
        }
        loop = asyncio.get_running_loop()
        started = loop.time()
        duration = case["observation_s"]
        deadline = started + duration
        period = case["radio_load_period_s"]
        planned_loads = (duration + period - 1) // period if period else 0
        load = None
        verified = 0
        scheduled = 0
        resources = ops_matrix.observed_host_resources(self.ledger.nodes)

        def append(record):
            self.ledger.append(run["id"], case["id"], record)

        def collect_health():
            nonlocal cursor
            events = []
            for row in host.store.node_health_after(cursor):
                cursor = row["id"]
                role = row["role"]
                event = row["document"]
                if role not in windows:
                    continue
                windows[role].observe(event)
                events.append(row)
            if events:
                append({"periodic_health": events})

        append(
            {
                "baseline_status": baseline,
                "baseline_identities": {
                    role: adapter.current(binding).identity.model_dump()
                    for role, binding in bindings.items()
                },
                "start_node_observation_cursor": cursor,
                "host_monotonic_s": started,
                **resources,
            }
        )
        ops_stability_browser.begin(host, run, case, started_ns=monotonic_ns(), duration_s=duration)
        try:
            while loop.time() < deadline:
                for binding in bindings.values():
                    node = adapter.current(binding)
                    if node.last_health is None or monotonic() - node.last_health > 3:
                        raise ValueError(f"Node {binding['role']} health is no longer fresh")
                if load is not None and load.done():
                    verified += int(bool(self.verified_link_child(load.result())))
                    load = None
                if (
                    load is None
                    and scheduled < planned_loads
                    and loop.time() >= started + scheduled * period
                ):
                    request = ops_matrix.known_data_request(case, spec.seed, scheduled)
                    append(
                        {
                            "load_scheduled_s": scheduled * period,
                            "load_started_s": loop.time() - started,
                        }
                    )
                    load = asyncio.create_task(
                        self.matrix_radio_child(
                            run, case, request, host.radio, adapter, "stability_known_data"
                        )
                    )
                    scheduled += 1
                collect_health()
                append(
                    {
                        "host_elapsed_s": loop.time() - started,
                        **ops_matrix.observed_host_resources(self.ledger.nodes),
                    }
                )
                await asyncio.sleep(max(0, min(1, deadline - loop.time())))
            if load is not None and load.done():
                verified += int(bool(self.verified_link_child(load.result())))
                load = None
        finally:
            stopped = loop.time()
            try:
                browser_observation = ops_stability_browser.finish(
                    host, run, case, stopped_ns=monotonic_ns()
                )
            except Exception as exc:
                browser_observation = {
                    "availability": "invalid",
                    "reason": str(exc) or type(exc).__name__,
                }
            health_error = None
            try:
                collect_health()
            except Exception as exc:
                health_error = str(exc) or type(exc).__name__
            if load is not None:
                load.cancel()
                await asyncio.gather(load, return_exceptions=True)
            final, final_readbacks = {}, {}
            final_nodes = {}
            cleanup_errors = {}
            for role, binding in bindings.items():
                try:
                    status = await adapter.request(binding, "status.get", timeout=0.75, retries=0)
                    final_readbacks[role] = status
                    if not ops_matrix.idle_status(status):
                        raise ValueError(
                            "The node did not confirm idle after stability observation"
                        )
                    final_nodes[role] = adapter.current(binding)
                    final[role] = status
                except (OSError, RuntimeError, ValueError, TimeoutError) as exc:
                    cleanup_errors[role] = str(exc) or type(exc).__name__
            reports = {
                role: window.finish(final_nodes.get(role), final.get(role), loaded=bool(period))
                for role, window in windows.items()
            }
            measurements = {
                "requested_seconds": duration,
                "observed_host_seconds": stopped - started,
                "full_observation_window": stopped >= deadline,
                "health_collection_error": health_error,
                "browser_observation": browser_observation,
                "scheduled_loads": scheduled,
                "planned_loads": planned_loads,
                "verified_loads": verified,
                "health": reports,
                "host_resources_before": resources,
                "host_resources_after": ops_matrix.observed_host_resources(self.ledger.nodes),
            }
            case["measurements"] = measurements
            case["cleanup_verified"] = not cleanup_errors
            append(
                {
                    "final_status": final_readbacks,
                    "cleanup_errors": cleanup_errors,
                    "last_node_observation_cursor": cursor,
                    "stability_observation": measurements,
                }
            )

        if cleanup_errors:
            raise ValueError("Stability observation cleanup could not confirm both nodes idle")
        health_complete = health_error is None and all(
            not report["reasons"] for report in reports.values()
        )
        loads_complete = verified == planned_loads
        case.update(
            status="completed",
            assessment="pass" if health_complete and loads_complete else "inconclusive",
            assertions=[
                {
                    "code": "bound_periodic_health_with_no_telemetry_loss",
                    "outcome": "pass" if health_complete else "inconclusive",
                },
                {
                    "code": "all_scheduled_stability_transfers_verified",
                    "outcome": "pass" if loads_complete else "inconclusive",
                },
            ],
        )

    async def run_ops_campaign(self, run, case, host, plan, phase):
        service = host.physical_campaigns
        launched = await service.start(plan["id"], _procedure_id=run["id"], _enforce_batches=True)
        identifier, task = launched["id"], service.task
        try:
            case["ops_campaign_phase"] = phase
            case["ops_campaigns"][phase] = identifier
            case["campaign_ids"].append(identifier)
            self.ledger.save(run)
            await asyncio.shield(task)
        finally:
            if not task.done():
                await service.cancel(identifier, "Recovery matrix stopped")
            result = service.get(identifier)
            self.ledger.append(
                run["id"],
                case["id"],
                {
                    "ops_campaign_phase": phase,
                    "campaign_id": identifier,
                    "plan_id": plan["id"],
                    "plan_sha256": plan["plan_sha256"],
                    "status": result["status"],
                    "case_counts": result["case_counts"],
                    "batch_runtime": result["batch_runtime"],
                    "cleanup": result["cleanup"],
                    "export": f"/api/physical-campaigns/executions/{identifier}/export",
                },
            )
        checked = None
        try:
            archive = await host.campaign_exports.export(identifier)
            checked = await asyncio.to_thread(verify_campaign_bundle, archive)
        except (OSError, RuntimeError, ValueError) as exc:
            self.ledger.append(
                run["id"],
                case["id"],
                {"campaign_id": identifier, "export_error": str(exc) or type(exc).__name__},
            )
        else:
            self.ledger.append(
                run["id"], case["id"], {"campaign_id": identifier, "checked_export": checked}
            )
        return result, checked

    async def matrix_ops_case(self, run, case, spec, host):
        for binding in run["physical_bindings"].values():
            host.adapter.current(binding)
        plan = host.campaign_plans.create(ops_matrix.campaign_request(spec, case))
        expected = case["planned_campaign_cases"]
        if not ops_matrix.verified_batches(plan, expected):
            raise ValueError("Campaign batch linkage or case count differs from the OPS plan")
        case.update(ops_campaigns={}, campaign_ids=[])
        result, checked = await self.run_ops_campaign(run, case, host, plan, "baseline")
        clean = bool(result["cleanup"]["confirmed"])
        if not clean:
            raise ValueError("OPS campaign cleanup is unconfirmed")
        planned_order = [entry["id"] for entry in plan["cases"]]
        actual_order = [entry["case_id"] for entry in result["cases"]]
        expected_radio_cases = expected - expected // 5
        expected_children = expected + 2 * expected_radio_cases
        radio_cases = [
            host.radio.get(entry["child"]["id"])
            for entry in result["cases"]
            if entry["child"] and entry["child"]["service"] == "radio"
        ]
        verified_radio_cases = sum(bool(self.verified_link_child(child)) for child in radio_cases)
        baseline_ok = (
            result["status"] == "completed"
            and result["case_counts"] == {"completed": expected}
            and actual_order == planned_order
            and result["physical_bindings"] == run["physical_bindings"]
            and ops_matrix.verified_batch_runtime(plan, result, complete=True)
            and verified_radio_cases == expected_radio_cases
            and checked is not None
            and checked["case_count"] == expected
            and checked["child_count"] == expected_children
        )
        navigation = campaign_browser.assess(
            result,
            campaign_browser.observations(self.ledger, run["id"], case["id"]),
            require_refresh=False,
        )
        if not navigation["verified_in_same_tab"]:
            navigation["reason"] = "No matched away-and-back navigation was observed in one tab"
        stop = {"verified": False, "reason": "The baseline was incomplete"}
        stop_export = None
        if baseline_ok:
            for binding in run["physical_bindings"].values():
                host.adapter.current(binding)
            control_plan = host.campaign_plans.create(ops_matrix.stop_control_request(spec))
            if not ops_matrix.verified_batches(control_plan, 2):
                raise ValueError("Stop control must retain two bounded, linked cases")
            if all(entry["hardware_preflight"]["ready"] for entry in control_plan["cases"]):
                control, stop_export = await self.run_ops_campaign(
                    run, case, host, control_plan, "stop_control"
                )
                if not control["cleanup"]["confirmed"]:
                    raise ValueError("OPS Stop control cleanup is unconfirmed")
                stop = ops_matrix.assess_stop_control(
                    host.radio,
                    control_plan,
                    control,
                    campaign_browser.stop_observations(self.ledger, run["id"], case["id"]),
                )
                if (
                    stop_export is None
                    or control["physical_bindings"] != result["physical_bindings"]
                ):
                    stop["verified"] = False
                    stop["reason"] = "The Stop control needs its own verified archive and bindings"
            else:
                stop = {
                    "verified": False,
                    "reason": "Stop control is blocked by its own preflight",
                    "plan_id": control_plan["id"],
                    "blockers": list(
                        dict.fromkeys(
                            blocker
                            for entry in control_plan["cases"]
                            for blocker in entry["hardware_preflight"]["blockers"]
                        )
                    ),
                }
        assertions = {
            "bounded_linkage_and_complete_archive": baseline_ok,
            "prescribed_100_baseline_cases": expected == 100 and baseline_ok,
            "same_tab_navigation": navigation["verified_in_same_tab"],
            "observed_bounded_operator_stop": stop["verified"],
        }
        case.update(
            status="completed",
            assessment="pass" if all(assertions.values()) else "inconclusive",
            cleanup_verified=True,
            ops_campaign_phase="finished",
            measurements={
                "planned_cases": expected,
                "completed_cases": result["case_counts"].get("completed", 0),
                "verified_radio_cases": verified_radio_cases,
                "batches": plan["batch_count"],
                "batch_runtime": result["batch_runtime"],
                "verified_export": checked,
                "navigation": navigation,
                "stop_control": stop,
                "stop_control_export": stop_export,
            },
            assertions=[
                {"code": code, "outcome": "pass" if passed else "inconclusive"}
                for code, passed in assertions.items()
            ],
        )
        self.ledger.append(
            run["id"], case["id"], {"ops_campaign_observations": case["measurements"]}
        )

    async def matrix_local_voice_case(self, run, case, host):
        def emit(document):
            if jobs := document.get("local_audio_jobs"):
                case["audio_jobs"] = jobs
                self.ledger.save(run)
            if "local_audio_cleanup_confirmed" in document:
                case["cleanup_verified"] = document["local_audio_cleanup_confirmed"]
            self.ledger.append(run["id"], case["id"], document)

        binding = run["physical_bindings"][case["role"]]
        if case["driver"] == "local_audio_negative":
            report = await local_audio_validation.case(host, binding, emit)
            evidence_kind = "local_negative_report"
            assertion = "confirmed_audio_rejections_and_cancel_recovery"
        else:
            report = await local_voice.execute(host, case, binding, emit)
            evidence_kind = "local_reference_report"
            assertion = "verified_reference_codec_and_playback_command"
        self.ledger.append(run["id"], case["id"], {evidence_kind: report})
        case.update(
            status="completed",
            assessment="pass",
            cleanup_verified=True,
            measurements=report,
            assertions=[{"code": assertion, "outcome": "pass"}],
        )

    async def matrix_local_capture_review(self, run, case, host):
        try:
            report = await host.campaign_exports.run(local_voice.review_capture, host.audio, case)
        except (OSError, RuntimeError, ValueError) as exc:
            reason = str(exc) or type(exc).__name__
            self.ledger.append(run["id"], case["id"], {"capture_evidence_error": reason})
            case.update(status="completed", assessment="inconclusive", reason=reason)
            return
        self.ledger.append(run["id"], case["id"], {"local_capture_review": report})
        case.update(
            status="completed",
            assessment=report["outcome"],
            reason=report["reason"],
            audio_jobs=report["jobs"],
            cleanup_verified=True,
            measurements=report,
            assertions=[
                {"code": "verified_capture_artifact_and_playback_completion", "outcome": "pass"},
                {
                    "code": "operator_listening_and_microphone_response",
                    "outcome": report["outcome"],
                },
            ],
        )

    async def matrix_voice_case(self, run, case, host):
        for binding in run["physical_bindings"].values():
            host.adapter.current(binding)
        service = host.voice
        fixed_rate = case["driver"] == "sustained_voice"
        request = (
            sustained_voice.request_for(case) if fixed_rate else voice_matrix.request_for(case)
        )
        clock_owner = None
        if fixed_rate and self._voice03_clock_provider is not None:
            from .voice03_clock_owner import Voice03ClockOwner

            clock_owner = Voice03ClockOwner(
                self._voice03_clock_provider, self.ledger, run, case, host
            )
            started = await service.start(request, _fixed_source_clock_owner=clock_owner)
        else:
            started = await service.start(request)
        identifier, task = started["id"], service.task
        try:
            case["voice_run_id"] = identifier
            self.ledger.save(run)
            await asyncio.shield(task)
        finally:
            if not task.done():
                await service.stop(identifier)
            result = service.get(identifier)
            clean = bool((result.get("cleanup") or {}).get("confirmed"))
            self.ledger.append(
                run["id"],
                case["id"],
                {
                    "voice_run_id": identifier,
                    "radio_run_id": result["radio_run_id"],
                    "comparison_runs": result["comparisons"],
                    "status": result["status"],
                    "error": result["error"],
                    "cleanup_confirmed": clean,
                    "voice_evidence": f"/api/voice/runs/{identifier}/inspection",
                    **(
                        {"source_observation": result.get("source_observation")}
                        if fixed_rate
                        else {}
                    ),
                },
            )
        if not clean:
            raise ValueError("Voice child cleanup is unconfirmed")
        if fixed_rate:
            assessment = result.get("source_observation") or {}
            radio_child = host.radio.get(result["radio_run_id"]) if result["radio_run_id"] else None
            source_record = reference = reference_pcm_sha256 = None
            try:
                if assessment_id := assessment.get("id"):
                    source_record = host.observations.get(assessment_id)
                reference, pcm = service.reference(request)
                if pcm is not None:
                    reference_pcm_sha256 = hashlib.sha256(pcm).hexdigest()
            except (OSError, ValueError) as exc:
                self.ledger.append(run["id"], case["id"], {"source_trace_readback_error": str(exc)})
            profile = sustained_voice.observed_profile(
                case,
                result,
                radio_child,
                source_evidence=source_record,
                reference=reference,
                reference_pcm_sha256=reference_pcm_sha256,
            )
            self.ledger.append(run["id"], case["id"], {"radio_profile": profile})
            complete = (
                result["status"] == "completed"
                and profile["matched"]
                and assessment.get("accounting") == "consistent"
                and assessment.get("delivery", {}).get("assessment") == "verified"
            )
            verdict = "pass" if complete else "inconclusive"
            case.update(
                status="completed",
                assessment=verdict,
                measurements={
                    **case.get("measurements", {}),
                    **assessment,
                    "radio_profile": profile,
                },
                cleanup_verified=True,
                assertions=[
                    {"code": "fixed_source_accounting_and_receiver_archive", "outcome": verdict}
                ],
            )
            window = None
            if clock_owner is not None:
                self.ledger.save(run)
                try:
                    window = await host.campaign_exports.run(clock_owner.retain)
                except (KeyError, OSError, RuntimeError, ValueError, sqlite3.Error):
                    window = None
                eligible = bool(window and window["assessment_eligible"])
                case["assertions"].append(
                    {
                        "code": "trusted_receiver_delivery_window",
                        "outcome": "pass" if eligible else "inconclusive",
                    }
                )
                if not eligible:
                    case.update(
                        assessment="inconclusive",
                        reason="Trusted receiver delivery-window evidence is unavailable",
                    )
                if window is not None:
                    case["measurements"]["receiver_window_receipt_sha256"] = window[
                        "receiver_window_receipt_sha256"
                    ]
            if case["group"] == "C2":
                demand = (window or {}).get("receiver_demand", {})
                observed = demand.get("state") == "verified"
                case["assertions"].append(
                    {
                        "code": "independent_receiver_demand_observations",
                        "outcome": "pass" if observed else "inconclusive",
                    }
                )
                case["measurements"]["receiver_demand"] = demand or {
                    "state": "unavailable",
                    "reason": "missing_original_receiver_demand",
                }
                case["measurements"]["receiver_underflow"] = (window or {}).get(
                    "receiver_underflow"
                )
                if not observed:
                    case.update(
                        assessment="inconclusive",
                        reason="Independent receiver demand observations are unavailable",
                    )
            return
        evidence = service.inspect(identifier)
        report = voice_matrix.summarize(evidence, radio=service.radio, audio=service.audio)
        passed = report["checked_transfer_and_playback"]
        self.ledger.append(run["id"], case["id"], {"voice_comparison": report})
        case.update(
            status="completed",
            assessment="pass" if passed else "inconclusive",
            cleanup_verified=True,
            measurements={
                "reference_id": case["reference_id"],
                "checked_transfer_and_playback": passed,
                "comparison_matches": report["comparisons"],
                "case_trace": report["case_trace"],
                "physical_listening": "pending",
            },
            assertions=[
                {
                    "code": "exact_encoded_readback_and_two_matched_controls",
                    "outcome": "pass" if passed else "inconclusive",
                }
            ],
        )

    async def matrix_voice_microphone_review(self, run, case, host):
        case["voice_run_id"] = case["saved_voice_id"]
        try:
            report = await host.campaign_exports.run(
                voice_matrix.review_microphone, host.voice, case
            )
        except (OSError, RuntimeError, ValueError) as exc:
            reason = str(exc) or type(exc).__name__
            self.ledger.append(
                run["id"],
                case["id"],
                {"voice_run_id": case["voice_run_id"], "evidence_error": reason},
            )
            case.update(status="completed", assessment="inconclusive", reason=reason)
            return
        self.ledger.append(run["id"], case["id"], {"voice_microphone_review": report})
        case.update(
            status="completed",
            assessment=report["outcome"],
            reason=report["reason"],
            run_ids=report["radio_run_ids"],
            cleanup_verified=True,
            measurements=report,
            assertions=[
                {
                    "code": "verified_microphone_delivery_and_matched_known_data",
                    "outcome": "pass" if report["checked_transfer"] else "inconclusive",
                },
                {"code": "receiver_listening", "outcome": report["outcome"]},
            ],
        )

    async def matrix_fault_child(self, run, case, request, host):
        for binding in run["physical_bindings"].values():
            host.adapter.current(binding)
        service = host.lab_trials
        started = await service.start(request, _procedure_id=run["id"])
        identifier, task = started["id"], service.task
        try:
            case.setdefault("trial_ids", []).append(identifier)
            self.ledger.save(run)
            await asyncio.shield(task)
        finally:
            if not task.done():
                await service.stop(identifier)
            record = service.get(identifier)
            children = {stage: host.radio.get(i) for stage, i in record["children"].items()}
            clean = all(
                (entry.get("cleanup") or {}).get("confirmed") for entry in children.values()
            )
            self.ledger.append(
                run["id"],
                case["id"],
                {
                    "trial_id": identifier,
                    "children": record["children"],
                    "child_wire_sha256": {
                        stage: entry["wire_sha256"] for stage, entry in children.items()
                    },
                    "status": record["status"],
                    "outcome": record["outcome"],
                    "reason": record["reason"],
                    "checks": record["checks"],
                    "cleanup_confirmed": clean,
                    "evidence": f"/api/lab-trials/{identifier}",
                },
            )
        if not clean:
            raise ValueError("Nested lab trial cleanup is unconfirmed")
        return record

    async def matrix_numbered_packet_case(self, run, case, spec, host):
        radio, adapter = host.radio, host.adapter
        numbered = radio.numbered_session(
            case["message_count"], lab=case["group"] != "C1", recover_timeout_source=True
        )
        outcomes, members, intact = [], [], []
        fragment_members = []
        recovery_request = fault_matrices.selected_request(spec, case, 0)
        before = after = {}
        deadline_observation = None

        def record(value):
            self.ledger.append(run["id"], case["id"], value)

        try:
            before = await self.rf_idle_readback(
                run, case, adapter, "before_data", "packet_idle_memory",
                rf_sweeps.idle_memory_snapshot,
            )
            for ordinal in range(case["message_count"]):
                request = fault_matrices.selected_request(spec, case, ordinal, numbered=True)
                fault = isinstance(request, LabRadioRunRequest)
                child = await self.matrix_radio_child(
                    run,
                    case,
                    request,
                    radio,
                    adapter,
                    "targeted_fault" if fault else "intact",
                    numbered=numbered,
                )
                originals = sorted(
                    event["data"]["frame_seq"]
                    for event in child["events"]
                    if event["role"] == child["sender"]
                    and event["name"] == "tx.attempt"
                    and event["data"]["frame_type"] == "data"
                    and event["data"]["status"] == "completed"
                    and event["data"]["attempt_index"] == 1
                )
                member = {
                    "first_frame_seq": originals[0] if originals else None,
                    "last_frame_seq": originals[-1] if originals else None,
                    "originals_contiguous": bool(originals)
                    and len(set(originals)) == len(originals) == originals[-1] - originals[0] + 1,
                    "run_id": child["id"],
                    "message_id": child["message_id"],
                    "session_id": child["session_id"],
                    "key_set_id": child["security"]["key_set_id"],
                }
                if fault:
                    expected = known_data(
                        request.source_seed, child["message_id"], request.message_bytes
                    )
                    finding = fault_accounting.assess(child, expected)
                    if case["group"] == "C2":
                        deadline_observation = packet_loss_timing.assess_reassembly_deadline(
                            child,
                            _retained_radio_wire(radio, child),
                            expected_receiver_binding=run["physical_bindings"][child["receiver"]],
                        )
                        record({
                            "radio_run_id": child["id"], "packet_deadline": deadline_observation,
                        })
                        checked = deadline_observation["assessment"]
                        if checked != "verified":
                            finding["outcome"] = (
                                "fail" if checked == "failed" or finding["outcome"] == "fail"
                                else "inconclusive"
                            )
                    if case["group"] in ("C3", "C4"):
                        delivery = fault_matrices.intact_packet_evidence(
                            child, request, radio.content
                        )
                        finding["delivery"] = delivery
                        if finding["outcome"] == "pass":
                            finding["outcome"] = delivery["outcome"]
                    record({"packet_fault": finding, **member})
                else:
                    finding = fault_matrices.intact_packet_evidence(child, request, radio.content)
                    intact.append(finding)
                    record({"intact_packet": finding})
                observed = {"rx.frame": [], "rx.accepted": []}
                for event in child["events"]:
                    data = event["data"]
                    if (
                        event["name"] in observed
                        and event["role"] == child["receiver"]
                        and data["session_id"] == child["session_id"]
                        and data["message_id"] == child["message_id"]
                        and data["source_role"] == child["sender"]
                        and data.get("frame_type", "data") == "data"
                        and data["fragment_index"] is not None
                        and data.get("crc_ok", True)
                    ):
                        observed[event["name"]].append(data["fragment_index"])
                missing = child.get("missing_evidence") or {}
                fragment_members.append(
                    {
                        "message_id": member["message_id"],
                        "run_id": child["id"],
                        "controlled_receiver_drop": fault and case["group"] == "C2",
                        "controlled_fault": case["action"] if fault else None,
                        "arrival_order": observed["rx.frame"],
                        "accepted_indexes": observed["rx.accepted"],
                        "missing_indexes": (
                            missing["missing_indexes"] if missing.get("ranges_complete")
                            else [] if (child.get("verification") or {}).get("bytes_equal")
                            else None
                        ),
                    }
                )
                members.append({**member, "assessment": finding["outcome"]})
                outcomes.append(finding["outcome"])
                if child["status"] != "completed":
                    break
        finally:
            cleanup = await radio.close_numbered(numbered, record)
            record({"numbered_session_cleanup": cleanup, "session_id": numbered.session_id})
            case["cleanup_verified"] = all(detail["confirmed"] for detail in cleanup.values())

        clean = case["cleanup_verified"]
        if clean:
            after = await self.rf_idle_readback(
                run, case, adapter, "after_cleanup", "packet_idle_memory",
                rf_sweeps.idle_memory_snapshot,
            )
        memory = rf_sweeps.idle_memory_recovery(before, after, recovery_request)
        restored = memory["tracked_resources_restored"] is True
        bound = (
            [member["message_id"] for member in members]
            == list(range(1, case["message_count"] + 1))
            and {member["session_id"] for member in members} == {numbered.session_id}
            and {member["key_set_id"] for member in members} == {numbered.key_set_id}
            and numbered.key_set_id is not None
            and members[0]["first_frame_seq"] == 1
            and all(member["originals_contiguous"] for member in members)
            and all(
                left["last_frame_seq"] + 1 == right["first_frame_seq"]
                for left, right in zip(members, members[1:], strict=False)
            )
        )
        recovery = case["group"] == "C1" or any(
            member["message_id"] > case["target_ordinal"] and member["assessment"] == "pass"
            for member in members
        )
        verdict = (
            "fail"
            if "fail" in outcomes
            else "pass"
            if clean and bound and recovery and restored and set(outcomes) == {"pass"}
            else "inconclusive"
        )
        case.update(
            status="completed",
            assessment=verdict,
            cleanup_verified=clean,
            measurements={
                "message_outcomes": outcomes,
                "target_ordinal": case["target_ordinal"],
                "session_id": numbered.session_id,
                "members": members,
                "intact_packets": intact,
                "idle_memory": memory,
                **({"packet_deadline": deadline_observation} if deadline_observation else {}),
                "fragment_members": fragment_members,
            },
            assertions=[
                {"code": "same_session_complete_series", "outcome": verdict},
                {"code": "intact_follow_up", "outcome": "pass" if recovery else "inconclusive"},
                {
                    "code": "same_boot_idle_memory_recovery",
                    "outcome": "pass" if restored else "inconclusive",
                },
            ],
        )

    async def matrix_replay_window(self, run, case, spec, host):
        radio, adapter = host.radio, host.adapter
        request = fault_matrices.selected_request(spec, case, 0, numbered=True)
        window = case["replay_window"]
        numbered = radio.numbered_session(
            window["original_messages"], lab=False,
            replay_retention_ms=window["host_case_timeout_ms"],
        )
        proofs = []
        trigger = None
        measurements = case["measurements"] = {"members": proofs, "replay": None}
        completed = False

        def record(value):
            self.ledger.append(run["id"], case["id"], value)

        try:
            async with asyncio.timeout(window["host_case_timeout_ms"] / 1000):
                for ordinal in range(1, numbered.count + 1):
                    child = await self.matrix_radio_child(
                        run, case, request, radio, adapter, "replay_window_original",
                        numbered=numbered,
                    )
                    intact = fault_matrices.intact_packet_evidence(child, request, radio.content)
                    proof = fault_accounting.numbered_replay_original(child, intact, ordinal)
                    proofs.append(proof)
                    record({"numbered_replay_original": proof})
                    if ordinal == REPLAY_WINDOW_FIRE_MEMBER:
                        trigger = child
                        finding = fault_accounting.numbered_replay_rejection(
                            proofs, trigger, window["minimum_later_originals"]
                        )
                        measurements["replay"] = finding
                        record({"numbered_replay_rejection": finding})
                    if proof["outcome"] != "pass" or (
                        measurements["replay"] and measurements["replay"]["outcome"] != "pass"
                    ):
                        break
                completed = len(proofs) == numbered.count and all(
                    proof["outcome"] == "pass" for proof in proofs
                )
        except TimeoutError as exc:
            case["reason"] = str(exc) or "Numbered replay exceeded its serialized case deadline"
        finally:
            cleanup = await radio.close_numbered(numbered, record)
            record({"numbered_session_cleanup": cleanup, "session_id": numbered.session_id})
            case["cleanup_verified"] = bool(cleanup) and all(
                detail["confirmed"] for detail in cleanup.values()
            )
        if not case["cleanup_verified"]:
            raise ValueError("Numbered replay cleanup is unconfirmed")
        if completed:
            control = await self.matrix_radio_child(
                run, case, request, radio, adapter, "fresh_unkeyed_recovery_control"
            )
            fresh = fault_matrices.intact_packet_evidence(control, request, radio.content)
            fresh["outcome"] = (
                "pass"
                if fresh["outcome"] == "pass"
                and control["session_id"] != numbered.session_id
                and control["security"]["key_set_id"] not in (None, numbered.key_set_id)
                else "inconclusive"
            )
            measurements["fresh_control"] = fresh
            record({"fresh_control_after_replay": fresh})
        replay = measurements["replay"] or {}
        proof_order = (
            completed
            and {proof["session_id"] for proof in proofs} == {numbered.session_id}
            and {proof["key_set_id"] for proof in proofs} == {numbered.key_set_id}
            and numbered.key_set_id is not None
            and replay.get("rejection_event_seq") is not None
            and replay["rejection_event_seq"] < proofs[-1]["arrival"]["event_seq"]
        )
        verdict = (
            "fail" if replay.get("outcome") == "fail"
            else "pass" if (
                proof_order
                and replay.get("outcome") == "pass"
                and (measurements.get("fresh_control") or {}).get("outcome") == "pass"
            ) else "inconclusive"
        )
        case.update(
            status="completed", assessment=verdict,
            assertions=[{"code": "old_replay_rejection_and_fresh_delivery", "outcome": verdict}],
        )

    async def matrix_retry_case(self, run, case, spec, host):
        radio = host.radio
        members = []
        completed = False
        active_ordinal = None
        active_list, registered_before = "run_ids", 0
        try:
            for index in range(case["message_count"]):
                request = fault_matrices.selected_request(spec, case, index)
                fault = isinstance(request, fault_matrices.RETRY_FAULT_REQUESTS)
                active_ordinal = index + 1
                active_list = "trial_ids" if fault else "run_ids"
                registered_before = len(case.get(active_list, ()))
                child, controls = None, None
                if fault:
                    trial = await self.matrix_fault_child(run, case, request, host)
                    linked = {
                        stage: radio.get(identifier)
                        for stage, identifier in trial["children"].items()
                    }
                    child = linked.get("fault")
                    controls = linked.get("before"), linked.get("after")
                else:
                    child = await self.matrix_radio_child(
                        run, case, request, radio, host.adapter, "intact"
                    )
                member = fault_matrices.retry_member_evidence(
                    child, request, radio.content, ordinal=index + 1,
                    expected_bindings=run["physical_bindings"], controls=controls,
                )
                members.append(member)
                self.ledger.append(run["id"], case["id"], {"retry_member": member})
                active_ordinal = None
            completed = True
        finally:
            case.update(**fault_matrices.retry_case_evidence(case, members))
            if not completed:
                # The runner retains any last child separately from the settled cohort.
                case["cleanup_verified"] = False
                measurements = case["measurements"]
                if (
                    active_ordinal in measurements["undispatched_ordinals"]
                    and len(case.get(active_list, ())) > registered_before
                ):
                    measurements["undispatched_ordinals"].remove(active_ordinal)
                    measurements["dispatched_unsettled_ordinals"] = [active_ordinal]
        case["status"] = "completed"

    async def matrix_fault_case(self, run, case, spec, host):
        if run["catalog_id"] == "PKT-02":
            await self.matrix_numbered_packet_case(run, case, spec, host)
            return
        if run["catalog_id"] == "PKT-03" and "retry_budget" in case:
            await self.matrix_retry_case(run, case, spec, host)
            return
        radio, adapter = host.radio, host.adapter
        outcomes = []
        for ordinal in range(case["message_count"]):
            request = fault_matrices.selected_request(spec, case, ordinal)
            if isinstance(request, LabRadioRunRequest):
                trial = await self.matrix_fault_child(run, case, request, host)
                outcomes.append(trial["outcome"])
            else:
                child = await self.matrix_radio_child(run, case, request, radio, adapter, "intact")
                outcomes.append("pass" if self.verified_link_child(child) else "inconclusive")
        verdict = (
            "fail"
            if "fail" in outcomes
            else "inconclusive"
            if "inconclusive" in outcomes
            else "pass"
        )
        case.update(
            status="completed",
            assessment=verdict,
            cleanup_verified=True,
            measurements={
                "message_outcomes": outcomes,
                "target_ordinal": case["target_ordinal"],
            },
            assertions=[{"code": "complete_matched_series", "outcome": verdict}],
        )

    async def matrix_model_case(self, run, case, spec, radio, adapter):
        reference = model_series.reference_result(case)
        numerical = case["driver"] == "model_reference"
        if numerical:
            measurements = reference
            complete = reference["passed"]
        else:
            rows = []
            for ordinal in range(case["message_count"]):
                request = model_series.link_request(spec, case, ordinal)
                result = await self.matrix_radio_child(
                    run,
                    case,
                    request,
                    radio,
                    adapter,
                    "isolated_frame",
                )
                sample = model_series.frame_observation(result, request, reference)
                if sample is not None:
                    rows.append(sample)
                    self.ledger.append(run["id"], case["id"], {"frame_observation": sample})
            measurements = model_series.observed_result(reference, rows, case["message_count"])
            complete = reference["passed"] and measurements["observation_cohort_verified"]
        self.ledger.append(run["id"], case["id"], {"model_comparison": measurements})
        outcome = "pass" if complete else "fail" if not reference["passed"] else "inconclusive"
        case.update(
            status="completed",
            assessment=outcome,
            measurements=measurements,
            cleanup_verified=True,
            assertions=[
                {
                    "code": "independent_reference_match"
                    if numerical
                    else "matched_frame_observations",
                    "outcome": outcome,
                }
            ],
        )

    async def matrix_model_message_case(self, run, case, spec, host):
        radio, adapter = host.radio, host.adapter
        rows = []
        for ordinal in range(case["message_count"]):
            request = model_series.message_request(spec, case, ordinal)
            trial = None
            if case["policy"] == "controlled_retry":
                trial = await self.matrix_fault_child(run, case, request, host)
                identifier = trial["children"].get("fault")
                if identifier is None:
                    break
                case["run_ids"].append(identifier)
                self.ledger.save(run)
                result = radio.get(identifier)
            else:
                result = await self.matrix_radio_child(
                    run, case, request, radio, adapter, "delivery_model"
                )
            host_trace = _retained_radio_wire(radio, result)
            sample = model_series.message_observation(result, request, host_trace=host_trace)
            if sample is not None:
                rows.append(sample)
                self.ledger.append(run["id"], case["id"], {"message_observation": sample})
            if trial is not None and trial["status"] != "completed":
                break
        measurements = model_series.message_result(rows, case["message_count"])
        contained = measurements["all_within_expanded_budget"]
        case.update(
            status="completed",
            assessment="inconclusive",
            reason="Whole-transaction comparison requires independent host timing bounds",
            measurements=measurements,
            cleanup_verified=True,
            assertions=[
                {
                    "code": "matched_message_evidence_and_budget_containment",
                    "outcome": "pass" if contained else "inconclusive",
                },
                {"code": "matched_whole_transaction_comparison", "outcome": "inconclusive"},
            ],
        )

    @staticmethod
    def resource_control_request(case):
        return content_series.resource_control_request(case)

    @staticmethod
    def resource_refusal_request(case, control):
        target = case.get("target_role")
        if target not in ("A", "B") or case["message_bytes"] != case["target_message_limit"] + 1:
            raise ValueError("The resource check must match the receiver's advertised limit")
        return PrepareLimitCheck(
            **control.model_dump(), attempted_bytes=case["message_bytes"], target_role=target
        )

    async def matrix_resource_refusal(self, run, case, radio, adapter):
        control = self.resource_control_request(case)
        probe = self.resource_refusal_request(case, control)
        refusal = await self.matrix_radio_child(
            run, case, probe, radio, adapter, "device_prepare_resource_refusal"
        )
        recovery = None
        if refusal["status"] == "completed":
            recovery = await self.matrix_radio_child(
                run, case, control, radio, adapter, "intact_after_resource_refusal"
            )
        projection = pkt01_resource_evidence.assess(
            case, refusal, recovery, radio.content, expected_bindings=run["physical_bindings"]
        )
        assessment, assertions = projection["assessment"], list(projection["assertions"])
        proof = refusal.get("resource_refusal") or {}
        evidence = {"resource_check": projection}
        if run["catalog_id"] == "MEM-01":
            outcomes = {item["code"]: item["outcome"] for item in assertions}
            snapshots_bound = all(
                outcomes[code] == "pass"
                for code in (
                    "negotiated_max_plus_one_refused",
                    "idle_and_configuration_preserved",
                    "refused_before_arm_or_start",
                )
            )
            observation = memory_matrix.refusal_memory_observation(
                proof if snapshots_bound else {}, case["recovery_band_bytes"]
            )
            evidence["refusal_memory"] = observation
            binding = run["physical_bindings"][case["target_role"]]
            status, reason = None, "Verified refusal and small-workload cleanup are required"
            # Retain confirmed child cleanup and the refusal snapshot if the readback is cancelled.
            case.update(
                cleanup_verified=projection["cleanup_verified"], measurements={**proof, **evidence}
            )
            if assessment == "pass":
                try:
                    status = await adapter.request(binding, "status.get", timeout=0.75, retries=0)
                    reason = None if status is not None else "Post-control status was unavailable"
                except (TimeoutError, OSError, RuntimeError, ValueError) as exc:
                    reason = str(exc) or "Post-control status was unavailable"
            post_control = memory_matrix.post_control_memory_observation(
                proof, recovery, binding, status, case["recovery_band_bytes"], reason
            )
            evidence["post_control_memory"] = post_control
            for code, memory in (
                ("target_idle_heap_within_declared_band", observation),
                ("target_post_recovery_heap_within_declared_band", post_control),
            ):
                outcome = {True: "pass", False: "fail", None: "inconclusive"}[
                    memory["heap_within_band"]
                ]
                assertions.append({"code": code, "outcome": outcome})
                if outcome == "fail" or (outcome == "inconclusive" and assessment == "pass"):
                    assessment = outcome
        case.update(
            status="completed" if recovery is not None else refusal["status"],
            reason=None if recovery is not None else refusal.get("error"),
            assessment=assessment,
            cleanup_verified=projection["cleanup_verified"],
            measurements={**proof, **evidence},
            assertions=assertions,
        )
        self.ledger.append(run["id"], case["id"], evidence)
        if recovery is None:
            raise ValueError(
                refusal.get("error") or f"{run['catalog_id']} resource refusal was not observed"
            )

    async def matrix_paired_memory_audio(self, run, case, host):
        observations, voice = host.observations, host.voice
        window = case["observation_ms"]
        request = memory_matrix.paired_audio_request(case)
        observation_budget = window + request.timeout_ms + 90000
        bindings = run["physical_bindings"]
        claims, reports, errors, idle_status = {}, {}, {}, {}
        child = None

        try:
            for role in ("A", "B"):
                host.adapter.current(bindings[role])
                observer = asyncio.create_task(observations.start_memory(role, observation_budget))
                try:
                    started = await asyncio.shield(observer)
                except asyncio.CancelledError:
                    claims[role] = (await observer)["observation_id"]
                    raise
                claims[role] = started["observation_id"]
                case["observation_ids"] = dict(claims)
                self.ledger.save(run)
            await asyncio.sleep(2 * memory_observation_v2.PERIOD_US / 1_000_000)
            started = await voice.start(request)
            identifier, task = started["id"], voice.task
            try:
                case["voice_run_id"] = identifier
                self.ledger.save(run)
                await asyncio.shield(task)
            finally:
                if not task.done():
                    await voice.stop(identifier)
                child = voice.get(identifier)
                self.ledger.append(
                    run["id"],
                    case["id"],
                    {
                        "voice_run_id": child["id"],
                        "radio_run_id": child["radio_run_id"],
                        "audio_jobs": child["jobs"],
                        "status": child["status"],
                        "error": child["error"],
                        "cleanup": child["cleanup"],
                    },
                )
            if child["cleanup"]["confirmed"]:
                for role in claims:
                    try:
                        idle_status[role] = await host.adapter.request(bindings[role], "status.get")
                    except (OSError, ValueError) as exc:
                        self.ledger.append(
                            run["id"],
                            case["id"],
                            {"role": role, "audio_idle_readback_error": str(exc)},
                        )
            await asyncio.sleep(window / 1000)
        finally:
            for role, identifier in claims.items():
                try:
                    host.adapter.current(bindings[role])
                    record = await observations.collect_memory(role, identifier, stop=True)
                    result = memory_matrix.paired_audio_summary(
                        child,
                        host.audio,
                        role,
                        record,
                        window,
                        case["variant"],
                        cleanup_status=idle_status.get(role),
                    )
                    result["observer_stopped"] = not record["evidence"]["memory"]["status"][
                        "active"
                    ]
                    reports[role] = result
                    self.ledger.append(run["id"], case["id"], {"role": role, "memory": result})
                except (OSError, ValueError) as exc:
                    errors[role] = str(exc)
            if errors:
                self.ledger.append(run["id"], case["id"], {"memory_collection_errors": errors})
            case["cleanup_verified"] = bool(
                child
                and child["cleanup"]["confirmed"]
                and len(reports) == 2
                and all(report["observer_stopped"] for report in reports.values())
            )
        if not case["cleanup_verified"]:
            raise ValueError("Paired audio and memory cleanup is unconfirmed")
        completed = child["status"] == "completed" and child["delivery_verified"]
        playback_ok = child["playback_completed"] == (case["variant"] == "integrated_voice")
        verdict = (
            "pass"
            if completed and playback_ok and all(report["passed"] for report in reports.values())
            else "inconclusive"
        )
        case.update(
            status="completed",
            assessment=verdict,
            measurements=reports,
            assertions=[{"code": "bound_voice_reassembly_and_idle_recovery", "outcome": verdict}],
        )

    @staticmethod
    def check_mem01_codec_bindings(run, adapter, plan, guard, *, cleanup=False):
        if cleanup:
            guard.check_cleanup()
        else:
            guard()
        if set(plan) != {"A", "B"} or set(run["physical_bindings"]) != {"A", "B"}:
            raise ValueError("MEM-01 codec needs both originally bound nodes")
        for role, binding in run["physical_bindings"].items():
            node = adapter.current(binding)
            expected = plan[role]
            if (
                any(expected[key] != value for key, value in binding.items())
                or node.port != expected["port"]
                or node.wire_profile != "node_control"
                or node.control_transport() != "native_usb"
                or node.rf_run_id is not None
                or any(getattr(node.identity, key) != expected[key] for key in (
                    "firmware_build_id", "schema_sha256", "board_manifest_hash",
                ))
            ):
                raise ValueError(f"MEM-01 codec node {role} identity or USB ownership changed")

    @staticmethod
    async def wait_for_mem01_codec_cleanup(task, guard, *, limit_s=None):
        end = monotonic() + limit_s if limit_s is not None else None
        while not task.done():
            interval = 0.25 if end is None else min(0.25, end - monotonic())
            if interval <= 0:
                raise TimeoutError("MEM-01 codec idle readback timed out")
            guard.check_cleanup(interval)
            await asyncio.wait({task}, timeout=interval)
        guard.check_cleanup()

    @staticmethod
    def fence_mem01_codec_connections(run, adapter, reason):
        for binding in run["physical_bindings"].values():
            try:
                node = adapter.current(binding)
            except ValueError:
                continue
            # This immediately blocks new writes. The read loop owns port close.
            node.fail(reason, source="managed_mem01_codec_cleanup")

    async def managed_mem01_codec_case(self, run, case, host, plan, guard):
        adapter = host.adapter

        async def read_idle(phase, *, cleanup=False):
            self.check_mem01_codec_bindings(run, adapter, plan, guard, cleanup=cleanup)
            statuses = {}
            for role, binding in run["physical_bindings"].items():
                status = await adapter.request(binding, "status.get", retries=0, timeout=2)
                observation = await adapter.request(binding, "memory.status", retries=0, timeout=2)
                self.ledger.append(run["id"], case["id"], {
                    "managed_codec_phase": phase, "role": role,
                    "host_monotonic_ns": monotonic_ns(), "binding": binding,
                    "status": status, "memory_observer": observation,
                })
                buffers = status["memory"]["buffers"]
                if (
                    status["state"] != "idle"
                    or status["run_id"] is not None
                    or status["operation_id"] is not None
                    or status["security_ready"] is not False
                    or status["telemetry_drops"] != 0
                    or status["traffic"].get("reply_drops") != 0
                    or observation.get("active") is not False
                    or buffers.get("diagnostic") != 0
                    or buffers.get("artifacts_reserved") != 0
                ):
                    raise ValueError(f"MEM-01 codec node {role} idle cleanup or drops unconfirmed")
                statuses[role] = status
            return statuses

        if blockers := memory_matrix.local_audio_blockers(
            adapter.current(run["physical_bindings"][case["role"]]), case["role"], case["variant"]
        ):
            raise ValueError(blockers[0])
        guard(MEM01_CODEC_CASE_BUDGET_S)
        before = await read_idle("before")
        guard(MEM01_CODEC_CASE_BUDGET_S)
        task = asyncio.create_task(self.matrix_local_memory_audio(run, case, host))
        primary = None
        try:
            async with asyncio.timeout(MEM01_CODEC_CASE_BUDGET_S):
                while not task.done():
                    self.check_mem01_codec_bindings(run, adapter, plan, guard)
                    await asyncio.wait({task}, timeout=0.25)
                task.result()
        except (Exception, asyncio.CancelledError) as exc:
            primary = exc
            if isinstance(exc, TimeoutError):
                raise TimeoutError("MEM-01 codec case reached its 85-second budget") from exc
            raise
        finally:
            unsettled = None
            confirmed_idle = False
            try:
                if not task.done():
                    unsettled = task
                    task.cancel()
                    await self.wait_for_mem01_codec_cleanup(task, guard)
                    if not task.cancelled() and (cleanup_error := task.exception()) is not None:
                        raise cleanup_error
                    unsettled = None
                guard.check_cleanup()
                idle = asyncio.create_task(read_idle("after", cleanup=True))
                unsettled = idle
                await self.wait_for_mem01_codec_cleanup(idle, guard, limit_s=10)
                after = idle.result()
                confirmed_idle = True
                unsettled = None
                if any(
                    after[role]["memory"]["allocation_failures"]
                    != before[role]["memory"]["allocation_failures"]
                    for role in before
                ):
                    raise ValueError("MEM-01 codec observed new allocation failures")
            except (Exception, asyncio.CancelledError) as exc:
                case["cleanup_verified"] = False
                reason = str(exc) or type(exc).__name__
                if not confirmed_idle:
                    self.fence_mem01_codec_connections(run, adapter, reason)
                if unsettled is not None:
                    if not unsettled.done():
                        unsettled.cancel()
                    unsettled.add_done_callback(self.consume_mem01_codec_cleanup)
                self.ledger.append(
                    run["id"], case["id"], {"managed_codec_cleanup_error": reason}
                )
                if primary is None:
                    case.update(status="failed", assessment="inconclusive", reason=reason)
                    raise

    @staticmethod
    def consume_mem01_codec_cleanup(task):
        if not task.cancelled():
            task.exception()

    async def matrix_local_memory_audio(self, run, case, host):
        role, window = case["role"], case["observation_ms"]
        binding = run["physical_bindings"][role]
        observations = host.observations
        started = child = report = idle_status = None
        restored = False

        def emit(document):
            nonlocal restored, idle_status
            if identifier := document.get("audio_operation_id"):
                case["audio_operation_id"] = identifier
                self.ledger.save(run)
            if "audio_artifacts_restored" in document:
                restored = document["audio_artifacts_restored"]
                idle_status = document.get("audio_idle_status") if restored else None
            self.ledger.append(run["id"], case["id"], document)

        observer = asyncio.create_task(observations.start_memory(role, window + 45000))
        try:
            try:
                started = await asyncio.shield(observer)
            except asyncio.CancelledError:
                started = await observer
                raise
            case["observation_ids"] = {role: started["observation_id"]}
            self.ledger.save(run)
            await asyncio.sleep(2 * memory_observation_v2.PERIOD_US / 1_000_000)
            child = await memory_matrix.execute_local_audio(host, case, binding, emit)
            await memory_matrix.wait_for_audio_recovery_window(
                host.adapter, binding, started["observation_id"], window, idle_status
            )
        finally:
            if started:
                try:
                    host.adapter.current(binding)
                    record = await observations.collect_memory(
                        role, started["observation_id"], stop=True
                    )
                    if child is None and (child_id := case.get("audio_operation_id")):
                        child = host.audio.get(child_id)
                    report = memory_matrix.local_audio_summary(
                        record, window, child, case["variant"], cleanup_status=idle_status
                    )
                    stopped = not record["evidence"]["memory"]["status"]["active"]
                    case["cleanup_verified"] = bool(restored and stopped)
                    emit({"role": role, "memory": report, "observer_stopped": stopped})
                except (OSError, ValueError) as exc:
                    emit({"memory_collection_error": str(exc)})
        if not case.get("cleanup_verified"):
            raise ValueError("Memory audio cleanup or readback is unconfirmed")
        verdict = "pass" if report["passed"] else "inconclusive"
        case.update(
            status="completed",
            assessment=verdict,
            measurements={role: report},
            assertions=[{"code": "bound_audio_stage_and_idle_recovery", "outcome": verdict}],
        )

    async def matrix_memory_case(self, run, case, spec, host, *, case_guard=None):
        adapter, observations = host.adapter, host.observations
        recovery = case["driver"] == "memory_recovery"
        data_link = case["driver"] == "memory_link"
        request = (
            memory_matrix.recovery_request(case)
            if recovery
            else memory_matrix.link_request(spec, case)
            if data_link
            else None
        )
        roles = ("A", "B") if request else (case["role"],)
        window = case["observation_ms"]
        duration = request.timeout_ms + window + 20000 if request else window
        claims, reports, errors = {}, {}, {}
        cleanup_uptimes = {}
        idle_readbacks = {}
        data_baselines, data_cleanup = {}, {}
        result = None
        payload = None

        def claim(role, started):
            claims[role] = started["observation_id"]
            case["observation_ids"] = dict(claims)
            self.ledger.save(run)

        async def read_data_status(binding, phase):
            readback = {"role": binding["role"], "binding": binding, "phase": phase}
            try:
                status = await adapter.request(binding, "status.get")
            except (OSError, ValueError) as exc:
                self.ledger.append(
                    run["id"], case["id"], {"memory_data_status": {**readback, "error": str(exc)}}
                )
                return None
            self.ledger.append(
                run["id"], case["id"], {"memory_data_status": {**readback, "status": status}}
            )
            return status

        if recovery:
            self.ledger.append(
                run["id"], case["id"], {"declared_recovery_band_bytes": case["recovery_band_bytes"]}
            )

        try:
            for role in roles:
                binding = run["physical_bindings"][role]
                adapter.current(binding)
                if case["driver"] == "memory_idle":
                    health = await adapter.request(binding, "status.get")
                    if health["state"] != "idle" or health["run_id"] is not None:
                        raise ValueError(f"Node {role} is not idle at memory baseline start")
                    idle_readback = {
                        "binding": binding,
                        "uptime_us": health["uptime_us"],
                        "reset_cause": health["reset_cause"],
                        "state": health["state"],
                    }
                    idle_readbacks[role] = idle_readback
                    self.ledger.append(
                        run["id"], case["id"], {"baseline_status_readback": idle_readback}
                    )
                if data_link:
                    data_baselines[role] = await read_data_status(binding, "before_observer")
                started = asyncio.create_task(observations.start_memory(role, duration))
                try:
                    claim(role, await asyncio.shield(started))
                except asyncio.CancelledError:
                    claim(role, await started)
                    raise
            if request:
                if recovery or data_link:
                    await asyncio.sleep(2 * memory_observation_v2.PERIOD_US / 1_000_000)
                result = await self.matrix_radio_child(
                    run,
                    case,
                    request,
                    host.radio,
                    adapter,
                    case["variant"] if recovery else "sampled_known_data",
                )
                if recovery:
                    for role in roles:
                        status = await adapter.request(run["physical_bindings"][role], "status.get")
                        if status["state"] != "idle" or status["run_id"] is not None:
                            raise ValueError(f"Node {role} is not idle after controlled cleanup")
                        cleanup_uptimes[role] = status["uptime_us"]
                if data_link:
                    for role in roles:
                        data_cleanup[role] = await read_data_status(
                            run["physical_bindings"][role], "after_radio_cleanup"
                        )
                    payload = memory_matrix.link_payload_evidence(
                        result, request, run["physical_bindings"], host.radio.content
                    )
                    self.ledger.append(run["id"], case["id"], {"memory_data_payload": payload})
                await asyncio.sleep(window / 1000)
            else:
                await memory_matrix.wait_for_idle_observation(
                    adapter, run["physical_bindings"][roles[0]], claims[roles[0]], window,
                    case_guard=case_guard,
                )
        finally:
            for role, identifier in claims.items():
                try:
                    adapter.current(run["physical_bindings"][role])
                    record = await observations.collect_memory(role, identifier, stop=True)
                    linked = case["run_ids"][0] if case["run_ids"] else None
                    if recovery and linked:
                        report = memory_matrix.recovery_summary(
                            record,
                            window,
                            linked,
                            case["recovery_band_bytes"],
                            cleanup_uptimes.get(role),
                        )
                    elif data_link:
                        report = memory_matrix.link_summary(
                            record,
                            window,
                            result,
                            run["physical_bindings"][role],
                            baseline_status=data_baselines.get(role),
                            cleanup_status=data_cleanup.get(role),
                        )
                    else:
                        report = memory_matrix.summary(
                            record, window, linked, idle_baseline=case["driver"] == "memory_idle"
                        )
                        if role in idle_readbacks:
                            report["idle_baseline_1hz"]["baseline_status_readback"] = (
                                idle_readbacks[role]
                            )
                    report["cleanup_confirmed"] = not record["evidence"]["memory"]["status"][
                        "active"
                    ]
                    reports[role] = report
                    self.ledger.append(run["id"], case["id"], {"role": role, "memory": report})
                except Exception as exc:
                    errors[role] = str(exc) or type(exc).__name__
            if errors:
                self.ledger.append(run["id"], case["id"], {"memory_collection_errors": errors})
            case["cleanup_verified"] = len(reports) == len(roles) and all(
                report["cleanup_confirmed"] for report in reports.values()
            )
        if not case["cleanup_verified"]:
            raise ValueError("Memory observation cleanup or readback is unconfirmed")
        if recovery:
            await self.finish_memory_recovery(run, case, host, request, result, reports)
            return
        passed = all(report["passed"] for report in reports.values())
        if data_link:
            passed = passed and bool(payload and payload["passed"])
            reports["data_payload"] = payload
        case.update(
            status="completed",
            assessment="pass" if passed else "inconclusive",
            measurements=reports,
            assertions=[
                {
                    "code": "linked_stage_samples_and_idle_recovery" if request else "idle_samples",
                    "outcome": "pass" if passed else "inconclusive",
                }
            ],
        )

    async def finish_memory_recovery(self, run, case, host, request, child, reports):
        if case["variant"] == "cancel_and_recover":
            control = child.get("prepared_cancellation")
            if control:
                case["controlled_cancel"] = control
                self.ledger.append(run["id"], case["id"], control)
            forced = bool(control and set(control["stop_replies"]) == {"A", "B"})
            disruption = "pass" if forced and child["status"] == "cancelled" else "inconclusive"
        else:
            expected = known_data(request.source_seed, 1, request.message_bytes)
            fault = fault_accounting.assess(child, expected)
            self.ledger.append(run["id"], case["id"], {"failed_workload_evidence": fault})
            disruption = fault["outcome"]

        recovery = await self.matrix_radio_child(
            run,
            case,
            self.resource_control_request(case),
            host.radio,
            host.adapter,
            "intact_after_memory_recovery",
        )
        complete = all(report.get("recovery") is not None for report in reports.values())
        recovered = (
            all(report["recovery"]["passed"] for report in reports.values()) if complete else False
        )
        band = "pass" if recovered else "fail" if complete else "inconclusive"
        delivery = "pass" if self.verified_link_child(recovery) else "inconclusive"
        assertions = [
            {"code": "controlled_workload_interruption", "outcome": disruption},
            {"code": "sampled_idle_memory_within_declared_band", "outcome": band},
            {"code": "fresh_small_known_data_delivered", "outcome": delivery},
        ]
        outcomes = {row["outcome"] for row in assertions}
        case.update(
            status="completed",
            assessment="fail"
            if "fail" in outcomes
            else "pass"
            if outcomes == {"pass"}
            else "inconclusive",
            measurements=reports,
            assertions=assertions,
        )

    async def matrix_campaign_case(self, run, case, spec, host):
        service = host.physical_campaigns
        for binding in run["physical_bindings"].values():
            host.adapter.current(binding)
        plan = host.campaign_plans.create_if03(
            campaign_intent(spec, case),
            messages_per_case=case["messages_per_case"],
            case_budget_s=case["campaign_case_budget_s"],
        )
        group = case["group"]
        launched = await service.start(
            plan["id"], _procedure_id=run["id"], _reject_configuration=group == "C4"
        )
        identifier, task = launched["id"], service.task
        pause_record = None
        concurrent_start_rejected = False
        try:
            case.setdefault("campaign_ids", []).append(identifier)
            self.ledger.save(run)
            if group in ("C2", "C3", "C8"):
                async with asyncio.timeout(case["campaign_case_budget_s"] + 5):
                    while service.current and service.current["active_case_id"] is None:
                        await asyncio.sleep(0.01)
                    if not service.current:
                        raise ValueError("Campaign finished before its control case was exercised")
                    if group == "C2":
                        service.pause(identifier)
                        while service.current and service.current["status"] != "paused":
                            await asyncio.sleep(0.01)
                        pause_record = service.get(identifier)
                        if pause_record["status"] != "paused":
                            raise ValueError("Campaign did not settle at a case boundary")
                        service.resume(identifier)
                    elif group == "C3":
                        while service.current and (
                            host.radio.current is None
                            or host.radio.current["stage"] != "transmitting"
                        ):
                            await asyncio.sleep(0.005)
                        if not service.current or host.radio.current is None:
                            raise ValueError("No active transfer was observed for cancellation")
                        await service.cancel(identifier, "Controlled procedure cancellation")
                    else:
                        try:
                            await host.start_radio(RadioRunRequest())
                        except RuntimeError as exc:
                            concurrent_start_rejected = "owns the bench" in str(exc)
            await asyncio.shield(task)
        finally:
            if not task.done():
                await service.cancel(identifier, "Matrix stopped")
            result = service.get(identifier)
            self.ledger.append(
                run["id"],
                case["id"],
                {
                    "campaign_id": identifier,
                    "plan_sha256": plan["plan_sha256"],
                    "status": result["status"],
                    "case_counts": result["case_counts"],
                    "cleanup": result["cleanup"],
                    "paused_case_counts": pause_record["case_counts"] if pause_record else None,
                    "export": f"/api/physical-campaigns/executions/{identifier}/export",
                },
            )
        by_case = self.campaign_radio_children(host, result)
        observed = [child for members in by_case.values() for child in members]
        verified = sum(bool(self.verified_link_child(child)) for child in observed)
        expected_count = case["campaign_cases"]
        expected_messages = case["messages_per_case"] * expected_count
        linked = (
            len(result["cases"]) == expected_count
            and [c["case_id"] for c in result["cases"]] == [c["id"] for c in plan["cases"]]
            and self.grouped_campaign_matches(
                plan["cases"], result["cases"], by_case, allow_prearm_rejection=group == "C4"
            )
        )
        if group in ("C3", "C4"):
            accepted = (
                result["status"] == ("cancelled" if group == "C3" else "failed")
                and 1 <= len(observed) <= case["messages_per_case"]
                and result["case_counts"].get("skipped", 0) == expected_count - 1
            )
            if accepted and group == "C4":
                rejected = observed[0]
                accepted = (
                    rejected["failure_stage"] == "configuring"
                    and rejected.get("configuration_check") == "peer_mismatch"
                    and not rejected["prepared"]
                    and not rejected["events"]
                )
        else:
            accepted = result["status"] == "completed" and verified == expected_messages
            if group == "C2":
                accepted = (
                    accepted
                    and pause_record is not None
                    and pause_record["case_counts"].get("completed") == 1
                    and pause_record["case_counts"].get("pending") == expected_count - 1
                    and result["pause_count"] == result["resume_count"] == 1
                )
        measurements = {
            "verified_messages": verified,
            "planned_messages": expected_messages,
            "planned_campaign_cases": expected_count,
            "messages_per_case": case["messages_per_case"],
        }
        clean = bool(result["cleanup"]["confirmed"])
        if group == "C5":
            browser = campaign_browser.assess(
                result, campaign_browser.observations(self.ledger, run["id"], case["id"])
            )
            measurements["browser_continuity"] = browser
            accepted = (
                accepted
                and browser["verified_in_same_tab"]
                and result["pause_count"] == result["resume_count"] == 0
            )
            self.ledger.append(run["id"], case["id"], {"browser_continuity": browser})
            if not browser["verified_in_same_tab"]:
                case["reason"] = "Record both navigation and refresh in one tab during the campaign"
            elif not accepted:
                case["reason"] = result["reason"] or "Campaign results did not verify continuity"
        if accepted and linked and clean:
            if group == "C7":
                accepted = await self.matrix_campaign_rerun(run, case, host, result, plan, by_case)
            if group == "C8":
                exported = await host.campaign_exports.export(identifier)
                verified_export = await asyncio.to_thread(verify_campaign_bundle, exported)
                transfer_ids = {i for child in observed for i in child["transfers"].values()}
                self.ledger.append(
                    run["id"],
                    case["id"],
                    {
                        "verified_export": verified_export,
                        "concurrent_start_rejected": concurrent_start_rejected,
                    },
                )
                accepted = (
                    concurrent_start_rejected
                    and verified_export["case_count"] == expected_count
                    and verified_export["child_count"] == expected_messages + len(transfer_ids)
                )
        passed = bool(accepted and linked and clean)
        case.update(
            status="completed",
            assessment="pass" if passed else "inconclusive",
            cleanup_verified=clean,
            measurements=measurements,
            assertions=[{"code": case["variant"], "outcome": "pass" if passed else "inconclusive"}],
        )
        if not clean:
            raise ValueError("Nested campaign cleanup is unconfirmed")

    @staticmethod
    def campaign_radio_children(host, execution):
        return {
            row["case_id"]: [
                host.radio.get(member["child"]["id"])
                for member in (row.get("grouped_known_data") or {}).get("members", ())
                if member.get("child") and member["child"]["service"] == "radio"
            ]
            for row in execution["cases"]
        }

    @staticmethod
    def grouped_campaign_matches(planned, rows, by_case, *, allow_prearm_rejection=False):
        sessions, wire_runs = set(), set()
        for selected, runtime in zip(planned, rows, strict=True):
            group = runtime.get("grouped_known_data") or {}
            children = by_case[runtime["case_id"]]
            expected = selected["case"]
            if not children:
                if runtime["status"] == "completed":
                    return False
                continue
            planned_count = expected["message_count"]
            if runtime["status"] == "completed" and len(children) != planned_count:
                return False
            request = RadioRunRequest.model_validate(expected["request"]).plan().model_dump()
            if any(child["plan"] != request for child in children):
                return False
            if allow_prearm_rejection and runtime["index"] == 0:
                if len(children) != 1 or children[0].get("numbered_count") is not None:
                    return False
                continue
            session, wire_run = group.get("session_id"), group.get("wire_run_id")
            if not session or not wire_run or session in sessions or wire_run in wire_runs:
                return False
            if any(
                (child["session_id"], child.get("wire_run_id"), child.get("message_id"))
                != (session, wire_run, ordinal)
                or child.get("numbered_count") != planned_count
                for ordinal, child in enumerate(children, 1)
            ):
                return False
            sessions.add(session)
            wire_runs.add(wire_run)
        return True

    async def matrix_campaign_rerun(self, run, case, host, original, plan, sources):
        service = host.physical_campaigns
        ordinals = case.get("rerun_case_ordinals", (1, len(original["cases"])))
        indexes = [ordinal - 1 for ordinal in ordinals]
        selected = [original["cases"][i]["case_id"] for i in indexes]
        launched = await service.rerun(original["id"], selected, _procedure_id=run["id"])
        identifier, task = launched["id"], service.task
        try:
            case["campaign_ids"].append(identifier)
            self.ledger.save(run)
            await asyncio.shield(task)
        finally:
            if not task.done():
                await service.cancel(identifier, "Matrix stopped")
            result = service.get(identifier)
            self.ledger.append(
                run["id"],
                case["id"],
                {
                    "rerun_id": identifier,
                    "parent_id": original["id"],
                    "selected_case_ids": selected,
                    "status": result["status"],
                    "cleanup": result["cleanup"],
                    "export": f"/api/physical-campaigns/executions/{identifier}/export",
                },
            )
        if not result["cleanup"]["confirmed"]:
            raise ValueError("Selected rerun cleanup is unconfirmed")
        children = self.campaign_radio_children(host, result)
        expected = [plan["cases"][index] for index in indexes]
        return (
            result["status"] == "completed"
            and result["parent_execution_id"] == original["id"]
            and result["plan_sha256"] == original["plan_sha256"]
            and [c["case_id"] for c in result["cases"]] == selected
            and self.grouped_campaign_matches(expected, result["cases"], children)
            and all(
                all(self.verified_link_child(child) for child in children[case_id])
                and children[case_id][0]["session_id"] != sources[case_id][0]["session_id"]
                for case_id in selected
            )
        )

    async def run(
        self, run, spec, host, *, _time02_recovery=None, _hil_case_guard=None, _sec04_study=None
    ):
        radio, adapter = host.radio, host.adapter
        try:
            if _sec04_study is not None:
                await _sec04_study.baseline()
            if spec.catalog_id == "SEC-01":
                await self.sec01_public_vectors(run, host)
            for case in run["cases"]:
                if not case["ready"]:
                    case.update(
                        status="blocked",
                        assessment="inconclusive",
                        reason="; ".join(case["blockers"]),
                    )
                    self.ledger.save(run)
                    continue
                if spec.catalog_id == "SEC-01":
                    public_vectors = content_series.sec_case_vector_receipts(run, case)
                    self.ledger.append(
                        run["id"], case["id"], {"public_vector_checks": public_vectors}
                    )
                    if {row["binding"]["role"] for row in public_vectors if row["verified"]} != {
                        "A",
                        "B",
                    }:
                        case.update(
                            status="blocked",
                            assessment="inconclusive",
                            reason="Both owned nodes need verified SEC-01 public vector evidence",
                        )
                        self.ledger.save(run)
                        continue
                run["active_case"] = case["id"]
                case["status"] = "running"
                self.ledger.save(run)
                if case["driver"] == "serial_matrix":
                    await self.matrix_serial_case(run, case, adapter)
                elif case["driver"] == "time02_acquisition":
                    readiness = self.time02_readiness(case, radio)
                    if not readiness["ready"] or readiness["bindings"] != run["physical_bindings"]:
                        case.update(
                            status="blocked",
                            assessment="inconclusive",
                            reason="; ".join(readiness["blockers"]) or "Timing bindings changed",
                        )
                    elif case["group"] == "C5":
                        from .time02_reset import run_after_reset, run_before_reset

                        if _time02_recovery:
                            prior_run, prior_case, reenrollment = _time02_recovery
                            await run_after_reset(
                                self._time02_numbered_owner,
                                self,
                                run,
                                case,
                                radio,
                                adapter,
                                prior_run=prior_run,
                                prior_case=prior_case,
                                reenrollment=reenrollment,
                            )
                        else:
                            await run_before_reset(
                                self._time02_numbered_owner, self, run, case, radio, adapter
                            )
                    elif self._time02_supervisor:
                        await self._time02_supervisor.execute(self.ledger, run, case, adapter)
                    elif case["group"] == "C2":
                        from .time02_numbered import run_c2

                        await run_c2(self._time02_numbered_owner, self, run, case, radio, adapter)
                    elif case["group"] == "C3":
                        from .time02_numbered import run_c3

                        await run_c3(self._time02_numbered_owner, self, run, case, radio, adapter)
                    elif case["group"] == "C4":
                        from .time02_numbered import run_c4

                        await run_c4(self._time02_numbered_owner, self, run, case, radio, adapter)
                    else:
                        from .time02_numbered import run_c1

                        await run_c1(self._time02_numbered_owner, self, run, case, radio, adapter)
                elif case["driver"] == "campaign_matrix":
                    await self.matrix_campaign_case(run, case, spec, host)
                elif case["driver"] == "peer_mismatch":
                    await self.matrix_mismatch_case(run, case, spec, radio, adapter)
                elif case["driver"] == "receive_timeout":
                    await self.matrix_receive_timeout(run, case, spec, radio, adapter)
                elif case["driver"] == "content_negative":
                    await self.matrix_security_case(run, case, spec, radio, adapter)
                elif case["driver"] == "echo_batch":
                    await self.matrix_echo_case(run, case, spec, radio, adapter)
                elif case["driver"] == "echo_timeout_fixture":
                    await self.matrix_echo_timeout(run, case, spec, radio, adapter)
                elif case["driver"] == "local_crypto":
                    if _hil_case_guard is not None and _sec04_study is None:
                        _hil_case_guard(LOCAL_DIAGNOSTIC_WAIT_SECONDS + 15)
                    if _sec04_study is None:
                        await self.matrix_crypto_case(run, case, host)
                    else:
                        await self.matrix_crypto_case(run, case, host, study=_sec04_study)
                elif case["driver"] == "resource_refusal":
                    await self.matrix_resource_refusal(run, case, radio, adapter)
                elif case["driver"] == "memory_audio_pair":
                    await self.matrix_paired_memory_audio(run, case, host)
                elif case["driver"] == "memory_audio_local":
                    if codec_plan := getattr(_hil_case_guard, "mem01_codec_plan", None):
                        await self.managed_mem01_codec_case(
                            run, case, host, codec_plan, _hil_case_guard
                        )
                    else:
                        await self.matrix_local_memory_audio(run, case, host)
                elif case["driver"] in ("memory_idle", "memory_link", "memory_recovery"):
                    if _hil_case_guard is not None:
                        _hil_case_guard(case["observation_ms"] / 1000 + 15)
                    await self.matrix_memory_case(run, case, spec, host, case_guard=_hil_case_guard)
                elif case["driver"] in ("model_reference", "model_frame"):
                    await self.matrix_model_case(run, case, spec, radio, adapter)
                elif case["driver"] == "model_message":
                    await self.matrix_model_message_case(run, case, spec, host)
                elif case["driver"] == "fault_series":
                    await self.matrix_fault_case(run, case, spec, host)
                elif case["driver"] == "numbered_replay":
                    await self.matrix_replay_window(run, case, spec, host)
                elif case["driver"] in ("voice_reference", "sustained_voice"):
                    await self.matrix_voice_case(run, case, host)
                elif case["driver"] == "voice_microphone_review":
                    await self.matrix_voice_microphone_review(run, case, host)
                elif case["driver"] in ("local_voice_reference", "local_audio_negative"):
                    await self.matrix_local_voice_case(run, case, host)
                elif case["driver"] == "local_voice_capture_review":
                    await self.matrix_local_capture_review(run, case, host)
                elif case["driver"] == "ops_campaign":
                    await self.matrix_ops_case(run, case, spec, host)
                elif case["driver"] == "ops_stability":
                    await self.matrix_ops_stability(run, case, spec, host)
                elif case["driver"] == "ops_control_recovery":
                    await self.matrix_ops_control_recovery(run, case, spec, host)
                elif case["driver"] == "ops_telemetry_gap":
                    await self.matrix_ops_telemetry_gap(run, case, spec, host)
                elif case["driver"] in (
                    "ops_restart_recovery",
                    "campaign_restart_review",
                    "ops_usb_recovery",
                    "ops_reset_recovery",
                ):
                    await self.matrix_ops_connection_evidence(run, case, spec, host)
                else:
                    await self.matrix_link_case(run, case, spec, host)
                self.ledger.save(run)
            if _sec04_study is not None:
                await _sec04_study.final()
            assessments = {case["assessment"] for case in run["cases"]}
            outcome = (
                "fail"
                if "fail" in assessments
                else "pass"
                if assessments == {"pass"}
                else "inconclusive"
            )
            run.update(status="completed", assessment=outcome)
        except asyncio.CancelledError:
            run.update(
                status="interrupted" if run["reason"] == "Host shutdown" else "cancelled",
                assessment="inconclusive",
            )
        except Exception as exc:
            run.update(
                status="failed", assessment="inconclusive",
                reason=sec04_memory_recovery.describe_error(exc) if _sec04_study else str(exc),
            )
        finally:
            if _sec04_study is not None:
                run["timing_assessment"] = (
                    "pass"
                    if all(case.get("timing_assessment") == "pass" for case in run["cases"])
                    else "inconclusive"
                )
                await _sec04_study.closeout()
                if run["status"] == "completed" and not _sec04_study.state["cleanup"]["confirmed"]:
                    run.update(
                        status="failed", assessment="inconclusive",
                        reason="Matched SEC-04 cleanup is unconfirmed",
                    )
            if _sec04_study is not None and run["status"] != "completed":
                _sec04_study.state.update(
                    status=run["status"], assessment="inconclusive", reason=run["reason"]
                )
            for case in run["cases"]:
                if case["status"] in ("pending", "running"):
                    case.update(
                        status=run["status"] if case["status"] == "running" else "skipped",
                        assessment="inconclusive",
                        reason=run["reason"],
                    )
            if spec.catalog_id in rf_sweeps.FACTORS:
                run["sweep_comparison"] = rf_sweeps.compare_saved_cases(run)
            if spec.catalog_id == "MODEL-01":
                comparison = model_series.observed_comparison(
                    run, self.ledger.all_evidence(run["id"])
                )
                if comparison["points"]:
                    run["model_comparison"] = comparison
            if spec.catalog_id == "SEC-01":
                run["security_comparison"] = content_series.compare_protection(
                    run["cases"],
                    lambda case_id: {
                        row["document"]["ordinal"]: row["document"]
                        for row in self.ledger.evidence(
                            run["id"], limit=2 * spec.messages_per_case + 16, case_id=case_id
                        )
                        if "protection_observation" in row["document"]
                    },
                )
                if run["assessment"] == "pass" and any(
                    row["status"] != "complete" for row in run["security_comparison"]
                ):
                    run["assessment"] = "inconclusive"
            provider = self._model_host_timing_provider
            assess_model = (
                spec.catalog_id == "MODEL-01"
                and run["status"] == "completed"
                and any(
                    case["driver"] == "model_message"
                    and case["status"] == "completed"
                    and (provider is not None or case.get("policy") == "controlled_retry")
                    for case in run["cases"]
                )
            )
            run.update(active_case=None, finished_at=utc_now())
            if assess_model:
                run["model_host_timing_finalization"] = "pending"
            self.ledger.save(run)
            if assess_model:
                if provider is not None:
                    try:
                        await self.finish_model_host_timing(provider, run, radio)
                    except (OSError, RuntimeError, ValueError, sqlite3.Error):
                        for case in run["cases"]:
                            if case["driver"] == "model_message":
                                self.ledger.append(
                                    run["id"],
                                    case["id"],
                                    {"model_host_timing_custody": "incomplete"},
                                )
                try:
                    from .model_host_timing_assessment import finalize_saved_host_timing
                    from .model_host_timing_store import HostTimingStore

                    enriched = await self._join_model_timing_io(
                        finalize_saved_host_timing,
                        deepcopy(run),
                        radio=radio,
                        store=HostTimingStore(host.store.root),
                        provider=provider,
                        lab_trials=host.lab_trials,
                        case_evidence=lambda case_id: self.ledger.all_evidence(
                            run["id"], case_id=case_id
                        ),
                    )
                    enriched["model_host_timing_finalization"] = "settled"
                    self.ledger.save(enriched)
                    run.update(enriched)
                except (OSError, RuntimeError, ValueError, sqlite3.Error):
                    # The original RF result remains available even if optional custody fails.
                    for case in run["cases"]:
                        if case["driver"] == "model_message":
                            self.ledger.append(
                                run["id"], case["id"], {"model_host_timing_custody": "unavailable"}
                            )
                    run["model_host_timing_finalization"] = "unavailable"
                    self.ledger.save(run)
