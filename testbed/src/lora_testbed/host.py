"""One physical bench owner shared by the dashboard and CLI."""

import asyncio
from pathlib import Path

from . import (
    __version__,
    campaign_browser,
    crypto_benchmark_v2,
    if01_campaign,
    if02_campaign,
    mem01_campaign,
    model_numeric_campaign,
    ops_matrix,
    ops_stability_browser,
    sec01_campaign,
    voice_study,
)
from .artifact_transfers import ArtifactTransfers
from .campaign_plans import CampaignPlans, CampaignSpec
from .campaign_plans import digest as campaign_digest
from . import catalog as catalog_module
from .catalog import catalog, required_nodes
from .diagnostic_jobs import DiagnosticJobs
from .integration_matrices import MatrixRequest, compile_matrix
from .lab_trials import LabTrials
from .node_audio import NodeAudio
from .nodes import NodeSession, discover_ports
from .physical_adapter import PhysicalAdapter
from .physical_campaign_evidence import CampaignExports
from .physical_campaigns import PhysicalCampaigns
from .procedure_runs import ProcedureService
from .radio_runs import RadioRuns
from .run_records_v2 import RunRecords
from .storage import Store
from .voice_runs import VoiceRuns
from .walkie_service import WalkieService
from .workload_observations import WorkloadObservations


class Host:
    def __init__(self, data_dir: Path):
        self.store = Store(data_dir)
        self.lock = asyncio.Lock()
        self.mode = "hardware"
        self.physical = {role: NodeSession(role, self.node_event) for role in "AB"}
        self.adapter = PhysicalAdapter(self.physical)
        self.diagnostics = DiagnosticJobs(self.store, self.physical, self.adapter)
        self.records = RunRecords(self.store)  # Retain access to historical evidence.
        self.procedures = ProcedureService(self.store, self.physical)
        self.artifacts = ArtifactTransfers(self.store, self.physical, self.adapter)
        self.audio = NodeAudio(self.store, self.physical, self.artifacts, self.adapter)
        self.observations = WorkloadObservations(self.store, self.adapter)
        self.radio = RadioRuns(
            self.store, self.physical, self.artifacts, self.adapter, self.observations
        )
        self.voice = VoiceRuns(self.store, self.physical, self.artifacts, self.audio, self.radio)
        self.walkie = WalkieService(self.store, self.physical, lambda: self.busy)
        self.campaign_plans = CampaignPlans(self.store, self.campaign_case_preflight)
        self.physical_campaigns = PhysicalCampaigns(self)
        self.lab_trials = LabTrials(self)
        self.campaign_exports = CampaignExports(self)

    def node_event(self, role, event):
        self.store.append_node_event(role, event)
        self.audio.observe(role, event)
        self.radio.observe(role, event)

    @property
    def busy(self) -> bool:
        return self.lab_trials.busy or self.physical_campaigns.busy or self.workload_busy

    @property
    def workload_busy(self) -> bool:
        return self._workload_busy()

    def _workload_busy(self, *, include_procedure=True) -> bool:
        return (
            (include_procedure and self.procedures.busy)
            or self.diagnostics.busy
            or self.voice.busy
            or self.radio.busy
            or self.audio.busy
            or self.artifacts.busy
            or any(n.active_operation is not None for n in self.physical.values())
        )

    def snapshot(self) -> dict:
        nodes = [node.snapshot() for node in self.physical.values()]
        reception = campaign_browser.active_case(self)
        return {
            "version": __version__,
            "mode": "hardware",
            "bench_busy": self.busy,
            "nodes": nodes,
            "hardware_nodes": nodes,
            "connected_node_count": sum(node.connected for node in self.physical.values()),
            "procedures": self.procedures.snapshot(),
            "v2_execution": {
                "active_run": None,
                "active_campaign": None,
                "runs": self.records.runs(),
                "campaigns": self.records.campaigns(),
            },
            "active_run": self.procedures.current if self.busy else None,
            "active_campaign": None,
            "campaigns": self.store.campaigns(),
            "runs": self.store.runs(),
            "catalog": [dict(entry, preflight=self.preflight(entry["id"])) for entry in catalog()],
            "references": self.store.references(),
            "artifact_transfers": self.artifacts.snapshot(),
            "audio_operations": self.audio.snapshot(),
            "radio_runs": self.radio.snapshot(),
            "lab_trials": self.lab_trials.snapshot(),
            "diagnostic_runs": self.diagnostics.snapshot(),
            "voice_runs": self.voice.snapshot(),
            "physical_campaigns": self.physical_campaigns.snapshot(),
            "campaign_view_observation_id": reception[0]["id"] if reception else None,
            "ops_stability_observation": ops_stability_browser.active_case(self),
        }

    def preflight(self, code: str, roles=None, workload="default") -> dict:
        count = required_nodes(code, workload)
        entry = next(item for item in catalog() if item["id"] == code)
        if roles is None:
            connected = [r for r, n in self.physical.items() if n.connected]
            ready = [
                r
                for r in connected
                if (
                    self.physical[r].snapshot()["connection_state"] == "connected"
                    and self.physical[r].health is not None
                    and self.physical[r].health.state == "idle"
                    and self.physical[r].health.node_role == r
                )
            ]
            roles = (ready or connected)[:1] if count == 1 else ["A", "B"]
        if len(roles) != len(set(roles)) or any(r not in self.physical for r in roles):
            raise ValueError("Choose distinct node roles A and/or B")
        blockers = []
        if len(roles) < count:
            blockers.append(
                f"{code} requires {count} physical node(s); select/connect the required nodes"
            )
        identities = set()
        for role in roles:
            node = self.physical[role]
            snapshot = node.snapshot()
            if not node.connected or node.identity is None:
                blockers.append(f"Node {role} is disconnected")
                continue
            if snapshot["connection_state"] != "connected":
                blockers.append(f"Node {role} health is not fresh")
            identity = node.identity
            if identity.provenance != "hardware":
                blockers.append(f"Node {role} is not physical hardware")
            if identity.device_id in identities:
                blockers.append("Each role must identify a different physical device")
            identities.add(identity.device_id)
            if (
                node.health is None
                or node.health.node_role != role
                or node.health.state != "idle"
                or node.health.run_id is not None
            ):
                blockers.append(f"Node {role} must be owned by this role and idle")
            capabilities = entry["required_capabilities"]
            if count == 2 and "radio" not in capabilities:
                capabilities = [*capabilities, "radio"]
            for capability in capabilities:
                if not getattr(identity.capabilities, capability, False) or (
                    node.health is not None
                    and not getattr(node.health.capability_availability, capability, False)
                ):
                    blockers.append(f"Node {role} lacks {capability}")
        if entry["blocker"]:
            blockers.append(entry["blocker"])
        return {
            "catalog_id": code,
            "required_nodes": count,
            "roles": list(roles),
            "workload": workload,
            "ready": not blockers,
            "blockers": blockers,
            "scope": entry["scope"],
        }

    def campaign_case_preflight(self, case):
        selected = case["case"]
        if selected["kind"] == if01_campaign.KIND:
            return if01_campaign.preflight(self.procedures, self.radio, selected)
        if selected["kind"] == if02_campaign.KIND:
            return if02_campaign.preflight(self.procedures, self.radio, selected)
        if selected["kind"] == mem01_campaign.KIND:
            return mem01_campaign.preflight(self.procedures, self.radio, self.voice, selected)
        if selected["kind"] == sec01_campaign.KIND:
            return sec01_campaign.preflight(self.procedures, self.radio, selected)
        if selected["kind"] == model_numeric_campaign.KIND:
            return model_numeric_campaign.preflight(self.procedures, self.radio)
        if selected["kind"] == "procedure":
            if request := self.campaign_procedure_request(selected):
                plan = self.procedures.matrix_preview(request, self.radio)
                blockers = list(
                    dict.fromkeys(reason for row in plan["cases"] for reason in row["blockers"])
                )
                return {
                    "ready": plan["full_plan"] and plan["ready_case_count"] == plan["case_count"],
                    "blockers": blockers,
                    "roles": request.roles,
                    "procedure_plan_sha256": plan["sha256"],
                }
            result = self.preflight(selected["catalog_id"], selected["roles"], selected["workload"])
            result["blockers"].append(
                "Full procedure matrix execution is unavailable; plan reference retained"
            )
            result["ready"] = False
            result["scope"] = "required CDR procedure reference; no qualification claim"
            return result
        if selected["kind"] in ("known_data", "if03_known_data"):
            from .radio_runs import RadioRunRequest

            request = RadioRunRequest.model_validate(selected["request"])
            if selected["kind"] == "if03_known_data":
                return self.radio.numbered_preflight(request)
            return self.radio.preflight(request)
        if selected["kind"] == "voice":
            from .voice_runs import VoiceRunRequest

            return self.voice.preflight(VoiceRunRequest.model_validate(selected["request"]))
        if selected["kind"] == "serial_check":
            return self.preflight("IF-01", [selected["role"]], "local")
        node = self.physical[selected["role"]]
        blockers = []
        if not node.connected or node.identity is None:
            blockers.append(f"Node {selected['role']} is disconnected")
        else:
            if node.snapshot()["connection_state"] != "connected":
                blockers.append("Node health is not fresh")
            if (
                node.wire_profile != "node_control"
                or not node.health
                or node.health.state != "idle"
                or node.health.node_role != selected["role"]
            ):
                blockers.append("Matching owned idle main node is required")
            if selected["kind"] == "memory_probe":
                limits = node.identity.capabilities.resource_limits
                if "memory_probe" not in limits.get("diag_kinds", []):
                    blockers.append("Node memory probe is unavailable")
                if selected["iterations"] > limits.get("diag_max_iterations", 0) or selected[
                    "payload_bytes"
                ] > limits.get("diag_max_payload_bytes", 0):
                    blockers.append("Memory probe exceeds negotiated limits")
            elif selected["kind"] == "crypto_benchmark":
                try:
                    crypto_benchmark_v2.require_capability(
                        node.identity.capabilities,
                        node.health.capability_availability if node.health else None,
                    )
                except ValueError as exc:
                    blockers.append(str(exc))
            elif selected["kind"] == "audio":
                action = selected["action"]
                if action in ("codec", "decode"):
                    support = node.codec_availability()
                    needed = {"audio.decode"} | ({"audio.encode"} if action == "codec" else set())
                elif selected["wait_for_ptt"]:
                    support, needed = node.ptt_availability(), {"ptt.arm"}
                elif action == "retrieve":
                    support, needed = (
                        node.artifact_availability(),
                        {"artifact.list", "artifact.get"},
                    )
                else:
                    support, needed = node.audio_availability(), {f"audio.{action}"}
                if not needed <= set(support["commands"]):
                    blockers.append("Node lacks the required local audio/file commands")

        return {
            "ready": not blockers,
            "blockers": blockers,
            "required_nodes": 1,
            "scope": "local capability workflow; full procedure qualification remains separate",
        }

    async def connect_node(self, role: str, port: str | None):
        async with self.lock:
            if self.busy:
                raise RuntimeError("Stop the active check before changing node connections")
            if role not in self.physical:
                raise ValueError("Node role must be A or B")
            node = self.physical[role]
            if port is None:
                await node.close()
            else:
                ports = await asyncio.to_thread(discover_ports)
                if port not in {item["device"] for item in ports}:
                    raise ValueError("Selected serial port is no longer available; refresh ports")
                others = [n for r, n in self.physical.items() if r != role and n.serial is not None]
                if any(n.port == port for n in others):
                    raise ValueError("This port is already assigned to the other node")
                await node.connect(port)
                if any(
                    n.identity and n.identity.device_id == node.identity.device_id for n in others
                ):
                    await node.close()
                    raise ValueError("This physical device is already assigned to the other role")
            return node.snapshot()

    def require_available_bench(self, owner=None):
        current_campaign = self.physical_campaigns.current or {}
        current_trial = self.lab_trials.current or {}
        procedure = self.procedures.current or {}
        nested_campaign = (
            owner is self.physical_campaigns.owner
            and self.procedures.busy
            and current_campaign.get("enclosing_procedure_id") == procedure["id"]
        )
        nested_trial = (
            owner is self.lab_trials.owner
            and self.procedures.busy
            and current_trial.get("enclosing_procedure_id") == procedure["id"]
        )
        if (
            self._workload_busy(include_procedure=not (nested_campaign or nested_trial))
            or (self.physical_campaigns.busy and owner is not self.physical_campaigns.owner)
            or (self.lab_trials.busy and owner is not self.lab_trials.owner)
        ):
            raise RuntimeError("Another run or campaign owns the bench")

    async def start_lab_trial(self, request):
        async with self.lock:
            return await self.lab_trials.start(request)

    async def start_campaign(self, plan_id, *, case_ids=None):
        async with self.lock:
            return await self.physical_campaigns.start(
                plan_id, _case_ids=set(case_ids) if case_ids is not None else None
            )

    def _mem01_campaign_spec(self, role):
        limits = self.procedures.matrices.message_limits(self.radio) if role is None else None
        if role is None and limits is None:
            raise ValueError("Both node message limits are required to create the full MEM-01 plan")
        return CampaignSpec.model_validate(
            {
                "name": f"MEM-01 stage and buffer memory{' · Node ' + role if role else ''}",
                "templates": [
                    {
                        "label": "Authored MEM-01 cases",
                        "case": {
                            "kind": mem01_campaign.PRESET_KIND,
                            "local_role": role,
                            "message_limits": limits,
                        },
                    }
                ],
            }
        )

    def create_mem01_campaign(self, role=None):
        return self.campaign_plans.create(self._mem01_campaign_spec(role))

    async def create_mem01_campaign_async(self, role=None):
        return await self.campaign_plans.create_async(self._mem01_campaign_spec(role))

    async def rerun_campaign(self, identifier, case_ids):
        async with self.lock:
            return await self.physical_campaigns.rerun(identifier, case_ids)

    def preview_if03_restart(self, variant, repetition, seed, messages_per_case):
        request = MatrixRequest(
            catalog_id="IF-03", groups=["C6"], seed=seed, messages_per_case=messages_per_case
        )
        matrix = compile_matrix(request)
        case = next(
            case
            for case in matrix["cases"]
            if case["variant"] == variant and case["repetition"] == repetition
        )
        planned = case["campaign_request"]
        specification = CampaignSpec.model_validate(planned["spec"])
        sample = specification.templates[0].case.request
        blockers = list(
            dict.fromkeys(
                reason
                for direction in specification.directions
                for reason in self.radio.numbered_preflight(
                    sample.model_copy(update={"direction": direction})
                )["blockers"]
            )
        )
        if self.busy:
            blockers.append("Another run or campaign owns the bench")
        return {
            "catalog_id": "IF-03",
            "case_id": case["id"],
            "variant": variant,
            "repetition": repetition,
            "plan_sha256": campaign_digest({"matrix": matrix["sha256"], "case": case["id"]}),
            "case_count": case["campaign_cases"],
            "messages_per_case": messages_per_case,
            "campaign_request": planned,
            "blockers": blockers,
            "ready": not blockers,
        }

    async def start_if03_restart(self, variant, repetition, seed, messages_per_case, digest):
        async with self.lock:
            self.require_available_bench()
            preview = self.preview_if03_restart(variant, repetition, seed, messages_per_case)
            if preview["plan_sha256"] != digest:
                raise RuntimeError("The restart trial plan changed. Preview it again.")
            if not preview["ready"]:
                raise ValueError("; ".join(preview["blockers"]))
            planned = preview["campaign_request"]
            plan = self.campaign_plans.create_if03(
                CampaignSpec.model_validate(planned["spec"]),
                messages_per_case=messages_per_case,
                case_budget_s=planned["if03"]["case_budget_s"],
                restart_variant=variant,
            )
            return await self.physical_campaigns.start(plan["id"], _attended_if03_restart=True)

    async def recover_if03_restart(self, identifier):
        async with self.lock:
            self.require_available_bench()
            service = self.physical_campaigns
            original = service.get(identifier)
            plan = self.campaign_plans.get(original["plan_id"])
            variant = (plan.get("if03") or {}).get("restart_variant")
            if not variant or original["host_instance_id"] == service.instance_id:
                raise ValueError("Select a saved IF-03 trial from the previous host instance")
            case_id = ops_matrix.interrupted_restart_case(original, variant)
            for role in "AB":
                before = original["physical_bindings"].get(role)
                after = self.adapter.bind(role)
                if (
                    not before
                    or before["device_id"] != after["device_id"]
                    or before["connection_id"] == after["connection_id"]
                ):
                    raise ValueError("Reconnect both original devices before starting recovery")
            row = next(case for case in plan["cases"] if case["id"] == case_id)
            readiness = self.campaign_case_preflight(row)
            if not readiness["ready"]:
                raise ValueError("; ".join(readiness["blockers"]))
            return await service.rerun(identifier, [case_id], _attended_if03_restart=True)

    async def memory_probe(self, role, iterations, payload_bytes, *, _owner=None, _on_created=None):
        async with self.lock:
            self.require_available_bench(_owner)
            node = self.physical[role]
            if not node.connected or node.identity is None:
                raise ValueError("Connect the physical node first")
            limits = node.identity.capabilities.resource_limits
            if node.wire_profile != "node_control" or "memory_probe" not in limits.get(
                "diag_kinds", []
            ):
                raise ValueError("Matching main-node memory_probe firmware is required")
            binding = self.adapter.bind(role)
            status = await self.adapter.request(binding, "status.get")
            if status["state"] != "idle" or status["node_role"] != role:
                raise ValueError("Node must be owned and idle")
            if not 1 <= iterations <= limits.get("diag_max_iterations", 0):
                raise ValueError("Iterations exceed the node's negotiated limit")
            if not 1 <= payload_bytes <= limits.get("diag_max_payload_bytes", 0):
                raise ValueError("Payload exceeds the node's negotiated limit")
            return await self.diagnostics.start(
                role,
                binding,
                {"kind": "memory_probe", "iterations": iterations, "payload_bytes": payload_bytes},
                on_created=_on_created,
            )

    async def crypto_benchmark(
        self, role, iterations, payload_bytes, *, _owner=None, _on_created=None
    ):
        async with self.lock:
            self.require_available_bench(_owner)
            node = self.physical[role]
            if not node.connected or not node.identity or node.wire_profile != "node_control":
                raise ValueError("Connect matching main-node benchmark firmware first")
            binding = self.adapter.bind(role)
            await self.adapter.request(binding, "status.get")
            crypto_benchmark_v2.require_capability(
                node.identity.capabilities, node.health.capability_availability
            )
            if node.health.state != "idle" or node.health.node_role != role:
                raise ValueError("Node must be owned and idle")
            args = crypto_benchmark_v2.Arguments(iterations=iterations, payload_bytes=payload_bytes)
            return await self.diagnostics.start(
                role, binding, args.model_dump(), on_created=_on_created
            )

    def crypto_benchmark_evidence(self, role, operation_id, include_records=False):
        records = self.store.node_operation_records(role, operation_id)
        return {
            "operation_id": operation_id,
            "role": role,
            "assessment": crypto_benchmark_v2.assess(records),
            "records": records if include_records else None,
        }

    async def stop_node_operation(self, role, operation_id):
        async with self.lock:
            if self.procedures.busy or self.audio.busy or self.radio.busy:
                raise RuntimeError("Stop the active procedure/audio job through its own controls")
            if self.diagnostics.current and self.diagnostics.current["role"] == role:
                return await self.diagnostics.stop(operation_id)
            node = self.physical[role]
            if node.wire_profile != "node_control":
                raise ValueError("Matching main-node control firmware is required")
            active = node.active_operation or {}
            binding = active.get("physical_binding") or self.adapter.bind(role)
            original = result = None
            try:
                result = await self.adapter.request(
                    binding,
                    "operation.stop",
                    {"operation_id": operation_id},
                    on_record=lambda record: self.store.append_node_event(role, record),
                )
            except (OSError, ValueError, TimeoutError) as exc:
                original = exc
            cleanup = await self.adapter.cleanup(
                binding,
                operation_id=operation_id,
                on_record=lambda record: self.store.append_node_event(role, record),
            )
            self.store.append_node_event(
                role,
                {
                    "kind": "host_cleanup",
                    "operation_id": operation_id,
                    "physical_binding": binding,
                    "original_error": str(original) if original else None,
                    "cleanup": cleanup,
                },
            )
            if original:
                raise original
            if not cleanup["confirmed"]:
                raise ValueError(f"Operation cleanup unconfirmed: {cleanup['error']}")
            return {**result, "cleanup": cleanup}

    @staticmethod
    def campaign_procedure_request(case):
        if (
            case["catalog_id"] == "SEC-04"
            and case["workload"] in ("default", "local")
            and set(case["roles"]) == {"A", "B"}
        ):
            return MatrixRequest(catalog_id="SEC-04", roles=case["roles"])
        return None

    async def start_procedure_matrix(
        self,
        request,
        *,
        expected_plan_sha256=None,
        case_ids=None,
        rerun_case_ordinals=None,
        _owner=None,
        _expected_message_limits=None,
        _hil_case_guard=None,
    ):
        async with self.lock:
            self.require_available_bench(_owner)
            if (
                _expected_message_limits is not None
                and self.procedures.matrices.message_limits(self.radio) != _expected_message_limits
            ):
                raise ValueError("The original A/B advertised message limits have changed")
            return await self.procedures.start_matrix(
                request,
                self,
                expected_plan_sha256,
                case_ids=case_ids,
                rerun_case_ordinals=rerun_case_ordinals,
                _hil_case_guard=_hil_case_guard,
            )

    async def start_serial(self, request, *, _owner=None):
        async with self.lock:
            self.require_available_bench(_owner)
            readiness = self.preflight("IF-01", request.roles)
            if not readiness["ready"]:
                raise ValueError("; ".join(readiness["blockers"]))
            return await self.procedures.start_serial(request, readiness["roles"])

    async def start_time02_reset_recovery(self, run_id, case_id, if01_run_id):
        catalog_module.require_in_scope("TIME-02")
        async with self.lock:
            self.require_available_bench()
            previous = self.procedures.get(run_id)
            cases = previous["cases"] if previous else []
            case = next((row for row in cases if row["id"] == case_id), None)
            if (
                not previous
                or previous["catalog_id"] != "TIME-02"
                or previous["status"] != "completed"
                or not previous.get("finished_at")
                or not case
                or case["group"] != "C5"
                or (case.get("measurements") or {}).get("time02_reset", {}).get("state")
                != "awaiting_reenrollment"
            ):
                raise ValueError("TIME-02 handoff is not ready for re-enrollment")
            if self.procedures.time02_recovery_run_id(run_id, case_id):
                raise RuntimeError("Recovery was already started for this TIME-02 handoff")
            role = case["reset_role"]
            node = self.physical[role]
            evidence = node.enrollment_receipt
            if not evidence or evidence["connection_id"] != node.connection_id:
                raise ValueError("Re-enroll the identified reset node before starting recovery")
            reenrollment = {
                "binding": self.adapter.bind(role),
                "prior_binding": {"role": role, **(node.previous_boot_binding or {})},
                "completed_monotonic_ns": evidence["completed_monotonic_ns"],
                "trace": evidence["trace"],
                "if01_procedure_id": if01_run_id,
            }
            from .time02_reset import validate_reenrollment

            validate_reenrollment(
                self.procedures, self.radio, self.adapter, previous, case, reenrollment
            )
            spec = MatrixRequest.model_validate(previous["request"])
            return await self.procedures.start_matrix(
                spec,
                self,
                previous["sha256"],
                case_ids=[case_id],
                _time02_recovery=(previous, case, reenrollment),
            )

    async def start(self, spec):
        async with self.lock:
            if self.busy:
                raise RuntimeError("Another check already owns the bench")
            readiness = self.preflight(spec.catalog_id, spec.roles, spec.workload)
            if spec.catalog_id == "IF-01":
                raise ValueError("Use the IF-01 diagnostic check controls")
            raise ValueError("; ".join(readiness["blockers"]))

    def radio_preflight(self, request):
        result = self.radio.preflight(request)
        if self.busy:
            result["blockers"].append("Another check or operation owns the bench")
            result["ready"] = False
        return result

    async def start_radio(self, request, *, _owner=None, _numbered=None, require_hil_window=None):
        async with self.lock:
            self.require_available_bench(_owner)
            if _numbered is not None:
                return await self.radio.start(
                    request, numbered=_numbered, require_hil_window=require_hil_window
                )
            if require_hil_window is not None:
                return await self.radio.start(request, require_hil_window=require_hil_window)
            return await self.radio.start(request)

    def voice_preflight(self, request):
        ready = self.voice.preflight(request)
        if self.busy:
            ready["ready"] = False
            ready["blockers"].append("Another operation owns the bench")
        return ready

    async def start_voice(self, request, *, _owner=None):
        async with self.lock:
            self.require_available_bench(_owner)
            return await self.voice.start(request)

    def voice_study_preflight(self, selection):
        ready = voice_study.preflight(self.voice, selection)
        if self.busy:
            ready["ready"] = False
            ready["blockers"].append("Another operation owns the bench")
        return ready

    async def start_voice_study_case(self, selection):
        async with self.lock:
            self.require_available_bench()
            readiness = self.voice_study_preflight(selection)
            if not readiness["ready"]:
                raise ValueError("; ".join(readiness["blockers"]))
            expected_clock = selection.expected_clock_acquisition
            if (
                expected_clock == "ready"
                and readiness["clock_acquisition"]["status"] != "ready"
            ):
                raise RuntimeError("Clock readiness changed. Check the selected voice case again.")
            request, binding = voice_study.prepare_case(selection)
            return await self.voice.start(
                request, study_binding=binding, _expected_clock_acquisition=expected_clock,
            )

    async def stop(self):
        if self.procedures.busy and (
            not self.physical_campaigns.busy
            or self.physical_campaigns.current.get("enclosing_procedure_id")
        ):
            return await self.procedures.stop()
        if self.lab_trials.busy:
            return await self.lab_trials.stop()
        if self.physical_campaigns.busy:
            return await self.physical_campaigns.cancel(self.physical_campaigns.current["id"])
        async with self.lock:
            if self.procedures.busy:
                return await self.procedures.stop()
            if self.voice.busy:
                return await self.voice.stop()
            if self.radio.busy:
                return await self.radio.stop()
            if self.diagnostics.busy:
                return await self.diagnostics.stop()
            return await self.procedures.stop()

    async def artifact_action(self, action, role, *args, **kwargs):
        async with self.lock:
            if self.busy:
                raise RuntimeError("Another check, operation or file transfer owns the bench")
            return await getattr(self.artifacts, action)(role, *args, **kwargs)

    async def walkie_pair(self):
        async with self.lock:
            self.require_available_bench()
            return await self.walkie.pair()

    async def walkie_clear(self, roles="AB"):
        async with self.lock:
            self.require_available_bench()
            return await self.walkie.clear(roles)

    async def walkie_status(self):
        async with self.lock:
            refreshed = await self.walkie.refresh()
        return self.walkie.snapshot(refreshed)

    async def audio_action(self, role, action, *, _owner=None, **kwargs):
        async with self.lock:
            self.require_available_bench(_owner)
            return await self.audio.start(role, action, **kwargs)

    async def close(self):
        self.campaign_plans.begin_close()
        self.campaign_exports.closing = True
        self.radio.evidence_worker.closing = True
        await self.lab_trials.close()
        if (self.physical_campaigns.current or {}).get("enclosing_procedure_id"):
            await self.procedures.stop(shutdown=True)
        await self.physical_campaigns.close()
        await self.observations.close()
        await self.diagnostics.close()
        await self.voice.close()
        await self.procedures.stop(shutdown=True)
        await self.radio.close()
        await self.audio.close()
        await self.artifacts.close()
        close_errors = []
        for role, node in self.physical.items():
            try:
                await node.close()
            except OSError as exc:
                exc.add_note(f"Closing physical node {role}")
                close_errors.append(exc)
        await self.campaign_exports.close()
        await self.campaign_plans.close()
        self.store.close()
        if len(close_errors) == 1:
            raise close_errors[0]
        if close_errors:
            raise ExceptionGroup("Multiple node ports failed to close", close_errors)
