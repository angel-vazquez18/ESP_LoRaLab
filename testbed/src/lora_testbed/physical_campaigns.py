"""Execute immutable physical plans through existing bench-owned child runners."""

import asyncio
import hashlib
import json
from collections import Counter
from collections.abc import Awaitable, Callable
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from time import monotonic
from uuid import uuid4

from . import if01_campaign, if02_campaign, mem01_campaign, model_numeric_campaign, sec01_campaign
from .campaign_known_data import member_matches_session, record_member, series_record, skip_pending
from .campaign_plans import BATCH_CASES, BATCH_SECONDS, GROUPED_KIND, campaign_mode, digest
from .campaign_views import execution_header
from .session_keys import require_public_metadata
from .storage import utc_now


@dataclass
class Child:
    service: str
    identifier: str
    task: asyncio.Task | None
    stop: Callable[[], Awaitable[object]]


class CampaignStopped(Exception):
    pass


class BatchExpired(Exception):
    pass


NS_PER_SECOND = 1_000_000_000
BATCH_CLEANUP_RESERVE_SECONDS = 15
TERMINAL = {"completed", "blocked", "failed", "cancelled", "interrupted"}


class PhysicalCampaigns:
    def __init__(self, host):
        self.host, self.store = host, host.store
        self.current = self.task = None
        self.instance_id = str(uuid4())
        self.wake = asyncio.Event()
        self.owner = object()  # Only internal dispatch can bypass the campaign's own reservation.
        self.store.db.executescript("""
            CREATE TABLE IF NOT EXISTS physical_campaign_executions_v1 (
                id TEXT PRIMARY KEY, created_at TEXT NOT NULL, document TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS physical_campaign_cases_v1 (
                execution_id TEXT NOT NULL, case_id TEXT NOT NULL, position INTEGER NOT NULL,
                document TEXT NOT NULL, PRIMARY KEY(execution_id,case_id));
        """)
        self.interrupt_saved()

    def interrupt_saved(self):
        rows = self.store.db.execute(
            "SELECT document FROM physical_campaign_executions_v1"
        ).fetchall()
        for row in rows:
            record = json.loads(row[0])
            if record["status"] in TERMINAL:
                continue
            cases = self.get(record["id"])["cases"]
            record.setdefault("restart_checkpoint", self.restart_checkpoint(record))
            record.update(
                status="interrupted",
                stage="finished",
                pending_outcome=None,
                reason="Host restarted; no automatic resume",
                reason_code="host_restart",
                active_case_id=None,
                finished_at=utc_now(),
                assessment="inconclusive",
                cleanup={
                    "confirmed": False,
                    "reason": "Previous physical cleanup is unconfirmed",
                    "nodes": {},
                },
            )
            with self.store.db:
                for case in cases:
                    if case["status"] in ("pending", "running"):
                        case.update(
                            status="skipped" if case["status"] == "pending" else "interrupted",
                            reason_code="host_restart",
                            reason=record["reason"],
                            finished_at=utc_now(),
                        )
                    if series := case.get("grouped_known_data"):
                        for member in series["members"]:
                            if member["status"] == "running":
                                record_member(member, self.host.radio)
                        skip_pending(series, record["reason"])
                        if series["cleanup"] is None and series["session_id"] is not None:
                            series["cleanup"] = {"confirmed": False, "reason": record["reason"]}
                        if series["cleanup"] is not None:
                            case["cleanup"] = series["cleanup"]
                    self.save(record, case, commit=False)
                if "batch_runtime" in record:
                    for batch in record["batch_runtime"]:
                        if batch["status"] == "running":
                            batch.update(
                                status="interrupted",
                                interruption_observed_at=record["finished_at"],
                                reason_code="host_restart",
                                cleanup=record["cleanup"],
                            )
                            self.update_batch_counts(batch, cases)
                    self.skip_queued_batches(record, "host_restart", cases)
                    record["active_batch_id"] = None
                record["case_counts"] = dict(Counter(case["status"] for case in cases))
                self.save(record, commit=False)

    @staticmethod
    def restart_checkpoint(record):
        return {
            "status": record["status"],
            "stage": record["stage"],
            "active_case_id": record["active_case_id"],
            "last_saved_at": record["updated_at"],
            "observed_at": utc_now(),
            **({"active_batch_id": record["active_batch_id"]} if "batch_runtime" in record else {}),
        }

    @property
    def busy(self):
        return self.current is not None

    def save(self, record, case=None, *, commit=True):
        require_public_metadata(record)
        record["updated_at"] = utc_now()
        record.pop("document_sha256", None)
        record["document_sha256"] = digest(record)
        self.store.db.execute(
            "INSERT INTO physical_campaign_executions_v1 VALUES (?,?,?) ON CONFLICT(id) "
            "DO UPDATE SET document=excluded.document",
            (record["id"], record["created_at"], json.dumps(record)),
        )
        if case is not None:
            require_public_metadata(case)
            case.pop("document_sha256", None)
            case["document_sha256"] = digest(case)
            self.store.db.execute(
                "INSERT INTO physical_campaign_cases_v1 VALUES (?,?,?,?) "
                "ON CONFLICT(execution_id,case_id) DO UPDATE SET document=excluded.document",
                (record["id"], case["case_id"], case["index"], json.dumps(case)),
            )
        if commit:
            self.store.db.commit()

    def get(self, identifier):
        row = self.store.db.execute(
            "SELECT document FROM physical_campaign_executions_v1 WHERE id=?", (identifier,)
        ).fetchone()
        if row is None:
            raise ValueError("Unknown physical campaign execution")
        record = json.loads(row[0])
        self.verify_document(record)
        record["cases"] = [
            json.loads(row[0])
            for row in self.store.db.execute(
                "SELECT document FROM physical_campaign_cases_v1 "
                "WHERE execution_id=? ORDER BY position",
                (identifier,),
            )
        ]
        for case in record["cases"]:
            self.verify_document(case)
        if len(record["cases"]) != record["case_count"]:
            raise ValueError("Saved campaign case count differs")
        return record

    @staticmethod
    def verify_document(document):
        expected = document.get("document_sha256")
        if (
            expected
            and digest({k: v for k, v in document.items() if k != "document_sha256"}) != expected
        ):
            raise ValueError("Saved campaign document hash differs")

    async def rerun(
        self, identifier, case_ids, *, _procedure_id=None, _attended_if03_restart=False
    ):
        parent = self.get(identifier)
        if parent["status"] not in TERMINAL:
            raise RuntimeError("Finish or interrupt the original campaign before rerunning cases")
        if not case_ids or len(set(case_ids)) != len(case_ids):
            raise ValueError("Select one or more distinct case IDs")
        if set(case_ids) - {case["case_id"] for case in parent["cases"]}:
            raise ValueError("A selected case does not belong to the original execution")
        return await self.start(
            parent["plan_id"],
            _parent=parent,
            _case_ids=set(case_ids),
            _procedure_id=_procedure_id,
            _attended_if03_restart=_attended_if03_restart,
            _enforce_batches="batch_runtime" in parent,
        )

    def snapshot(self):
        rows = self.store.db.execute(
            "SELECT id,created_at,json_extract(document,'$.status') AS status, "
            "json_extract(document,'$.plan_id') AS plan_id "
            "FROM physical_campaign_executions_v1 ORDER BY created_at DESC LIMIT 20"
        )
        return {
            "execution_available": True,
            "active": deepcopy(execution_header(self.current)),
            "executions": [dict(row) for row in rows],
        }

    async def start(
        self,
        plan_id,
        *,
        _parent=None,
        _case_ids=None,
        _procedure_id=None,
        _reject_configuration=False,
        _enforce_batches=False,
        _attended_if03_restart=False,
    ):
        if _reject_configuration and _procedure_id is None:
            raise ValueError("Configuration rejection is reserved for a procedure")
        if _procedure_id:
            if (
                asyncio.current_task() is not self.host.procedures.task
                or not self.host.procedures.current
                or self.host.procedures.current["id"] != _procedure_id
                or self.busy
                or self.host.lab_trials.busy
                or self.host._workload_busy(include_procedure=False)
            ):
                raise RuntimeError("The bound procedure cannot reserve the campaign")
        elif self.host.busy:
            raise RuntimeError("Another run or campaign owns the bench")
        plan = self.host.campaign_plans.get(plan_id)
        if03 = plan.get("if03")
        if _attended_if03_restart and not (if03 or {}).get("restart_variant"):
            raise ValueError("An attended restart requires a saved IF-03 restart trial")
        if if03 is not None and not (
            _attended_if03_restart
            or (_procedure_id is not None and self.host.procedures.current["catalog_id"] == "IF-03")
        ):
            raise ValueError("Grouped known-data campaigns are reserved for IF-03")
        selected_cases = [
            case for case in plan["cases"] if _case_ids is None or case["id"] in _case_ids
        ]
        if not selected_cases or (_case_ids is not None and len(selected_cases) != len(_case_ids)):
            raise ValueError("Selected cases are unavailable in the original saved plan")
        if _parent and _parent["plan_sha256"] != plan["plan_sha256"]:
            raise ValueError("The original execution and saved plan hashes differ")
        enforce_batches = _enforce_batches or any(
            case["case"]["kind"]
            in (if01_campaign.KIND, if02_campaign.KIND, mem01_campaign.KIND, sec01_campaign.KIND)
            for case in selected_cases
        )
        batch_runtime = self.plan_batch_runtime(plan, selected_cases) if enforce_batches else None
        identifier = str(uuid4())
        bindings = {
            role: self.host.adapter.bind(role)
            for role in {r for case in selected_cases for r in case["roles"]}
            if self.host.physical[role].connected
        }
        record = {
            "id": identifier,
            "host_instance_id": self.instance_id,
            "created_at": utc_now(),
            "finished_at": None,
            "plan_id": plan_id,
            "enclosing_procedure_id": _procedure_id,
            "configuration_probe": _reject_configuration,
            "name": plan["name"],
            "plan_sha256": plan["plan_sha256"],
            "parent_execution_id": _parent["id"] if _parent else None,
            "parent_snapshot_sha256": digest(_parent) if _parent else None,
            "selected_case_ids": [case["id"] for case in selected_cases],
            "status": "running",
            "stage": "queued",
            "active_case_id": None,
            "mode": campaign_mode(selected_cases),
            "pause_requested": False,
            "cancel_requested": False,
            "cancel_reason_code": None,
            "pause_count": 0,
            "resume_count": 0,
            "hardware_qualified": False,
            "assessment": "not_assessed",
            "physical_bindings": bindings,
            "case_count": len(selected_cases),
            "case_counts": {"pending": len(selected_cases)},
            "reason": None,
            "policy": "physical_campaign_execution_v1",
            "host_sources": {
                name: hashlib.sha256(Path(__file__).with_name(name).read_bytes()).hexdigest()
                for name in (
                    "physical_campaigns.py",
                    "campaign_plans.py",
                    "host.py",
                    "physical_adapter.py",
                    "nodes.py",
                    "diagnostic_jobs.py",
                    "procedure_runs.py",
                    "radio_runs.py",
                    "voice_runs.py",
                    "node_audio.py",
                    "model_numeric_campaign.py",
                    "if01_campaign.py",
                    "if02_campaign.py",
                    "mem01_campaign.py",
                    "sec01_campaign.py",
                )
            },
        }
        if restart_variant := (if03 or {}).get("restart_variant"):
            record["restart_variant"] = restart_variant
        if batch_runtime is not None:
            record.update(active_batch_id=None, batch_runtime=batch_runtime)
        runtime = [
            {
                "case_id": case["id"],
                "index": index,
                "saved_index": case["index"],
                "parent_execution_id": _parent["id"] if _parent else None,
                "status": "pending",
                "reason_code": None,
                "reason": None,
                "child": None,
                "started_at": None,
                "finished_at": None,
            }
            for index, case in enumerate(selected_cases)
        ]
        batch_ids = {
            case_id: batch["id"] for batch in plan["batches"] for case_id in batch["case_ids"]
        }
        with self.store.db:
            for selected, case in zip(selected_cases, runtime, strict=True):
                if selected["case"]["kind"] == GROUPED_KIND:
                    case["grouped_known_data"] = series_record(selected["case"]["message_count"])
                if selected["case"]["kind"] == if01_campaign.KIND:
                    case["if01_matrix_intent"] = selected["case"]
                elif selected["case"]["kind"] == if02_campaign.KIND:
                    case["if02_matrix_intent"] = selected["case"]
                elif selected["case"]["kind"] == mem01_campaign.KIND:
                    case["mem01_matrix_intent"] = selected["case"]
                elif selected["case"]["kind"] == sec01_campaign.KIND:
                    case["sec01_matrix_intent"] = selected["case"]
                case.update(
                    batch_id=batch_ids[case["case_id"]],
                    label=selected["label"],
                    direction=selected["direction"],
                    repetition=selected["repetition"],
                    canonical_index=selected["canonical_index"],
                )
                self.save(record, case, commit=False)
        self.current = record
        self.task = asyncio.create_task(
            self.run(record, {**plan, "cases": selected_cases}, runtime)
        )
        return self.get(identifier)

    def transition(self, record, runtime, case, status, reason_code=None, reason=None):
        case.update(status=status, reason_code=reason_code, reason=reason)
        if status == "running":
            case["started_at"] = utc_now()
        else:
            case["finished_at"] = utc_now()
        if status != "running" and (series := case.get("grouped_known_data")):
            skip_pending(series, reason or reason_code or status)
        record["case_counts"] = dict(Counter(row["status"] for row in runtime))
        active_batch = next(
            (
                batch
                for batch in record.get("batch_runtime", ())
                if batch["batch_id"] == record["active_batch_id"]
            ),
            None,
        )
        if active_batch is not None:
            self.update_batch_counts(active_batch, runtime)
        self.save(record, case)

    def child_service(self, name):
        return {
            "diagnostic": self.host.diagnostics,
            "procedure": self.host.procedures,
            "audio": self.host.audio,
            "radio": self.host.radio,
            "voice": self.host.voice,
        }[name]

    async def launch(self, spec, reserved, *, reject_configuration=False, preflight=None):
        kind = spec["kind"]
        if kind in ("memory_probe", "crypto_benchmark"):

            def callback(identifier):
                reserved("diagnostic", identifier)

            if kind == "memory_probe":
                accepted = await self.host.memory_probe(
                    spec["role"],
                    spec["iterations"],
                    spec["payload_bytes"],
                    _owner=self.owner,
                    _on_created=callback,
                )
            else:
                accepted = await self.host.crypto_benchmark(
                    spec["role"], **spec["request"], _owner=self.owner, _on_created=callback
                )
            return Child(
                "diagnostic",
                accepted["host_run_id"],
                self.host.diagnostics.task,
                lambda: self.host.diagnostics.stop(accepted["operation_id"]),
            )
        if kind == if02_campaign.KIND:
            result = await self.host.start_procedure_matrix(
                if02_campaign.matrix_request(),
                case_ids=[spec["matrix_case_id"]],
                expected_plan_sha256=preflight["procedure_plan_sha256"],
                _owner=self.owner,
            )
            return Child(
                "procedure", result["id"], self.host.procedures.task, self.host.procedures.stop
            )
        if kind == mem01_campaign.KIND:
            result = await self.host.start_procedure_matrix(
                mem01_campaign.matrix_request(spec),
                case_ids=[spec["matrix_case_id"]],
                expected_plan_sha256=preflight["procedure_plan_sha256"],
                _owner=self.owner,
                _expected_message_limits=spec["message_limits"]
                if spec["local_role"] is None
                else None,
            )
            return Child(
                "procedure",
                result["id"],
                self.host.procedures.task,
                lambda: self.host.procedures.stop(expected_run_id=result["id"]),
            )
        if kind in (if01_campaign.KIND, sec01_campaign.KIND):
            matrix = if01_campaign if kind == if01_campaign.KIND else sec01_campaign
            result = await self.host.start_procedure_matrix(
                matrix.matrix_request(spec),
                case_ids=[spec["matrix_case_id"]],
                expected_plan_sha256=preflight["procedure_plan_sha256"],
                _owner=self.owner,
            )
            return Child(
                "procedure",
                result["id"],
                self.host.procedures.task,
                lambda: self.host.procedures.stop(expected_run_id=result["id"]),
            )
        if kind in ("procedure", model_numeric_campaign.KIND):
            matrix_request = (
                model_numeric_campaign.matrix_request()
                if kind == model_numeric_campaign.KIND
                else self.host.campaign_procedure_request(spec)
            )
            if matrix_request is None:
                raise ValueError("Full procedure matrix execution is unavailable")
            result = await self.host.start_procedure_matrix(
                matrix_request,
                expected_plan_sha256=(preflight or {}).get("procedure_plan_sha256"),
                _owner=self.owner,
            )
            return Child(
                "procedure", result["id"], self.host.procedures.task, self.host.procedures.stop
            )
        if kind == "serial_check":
            from .serial_validation import SerialValidationRequest

            result = await self.host.start_serial(
                SerialValidationRequest(roles=[spec["role"]], cycles=spec["cycles"]),
                _owner=self.owner,
            )
            return Child(
                "procedure", result["id"], self.host.procedures.task, self.host.procedures.stop
            )
        if kind == "audio":
            options = (
                {"artifact_id": spec["artifact_id"]}
                if spec["artifact_id"]
                else {"sample_count": spec["sample_count"], "wait_for_ptt": spec["wait_for_ptt"]}
            )
            result = await self.host.audio_action(
                spec["role"], spec["action"], **options, _owner=self.owner
            )
            return Child(
                "audio",
                result["id"],
                self.host.audio.task,
                lambda: self.host.audio.stop(result["id"]),
            )
        if kind == "known_data":
            from .radio_runs import PeerMismatchCheck, RadioRunRequest

            request = RadioRunRequest.model_validate(spec["request"])
            if reject_configuration:
                request = PeerMismatchCheck.from_control(request)
            result = await self.host.start_radio(request, _owner=self.owner)
            return Child(
                "radio",
                result["id"],
                self.host.radio.task,
                lambda: self.host.radio.stop(result["id"]),
            )
        if kind == "voice":
            from .voice_runs import VoiceRunRequest

            result = await self.host.start_voice(
                VoiceRunRequest.model_validate(spec["request"]), _owner=self.owner
            )
            return Child(
                "voice",
                result["id"],
                self.host.voice.task,
                lambda: self.host.voice.stop(result["id"]),
            )
        raise ValueError("Full procedure matrix execution is unavailable")

    def record_child(self, record, runtime, case):
        result = self.child_service(case["child"]["service"]).get(case["child"]["id"])
        case["cleanup"] = result.get("cleanup_details") or result.get("cleanup")
        case["child_assessment"] = result.get("assessment")
        status = result["status"] if result["status"] in TERMINAL else "failed"
        reason = result.get("error") or result.get("reason")
        if result["status"] not in TERMINAL:
            reason = "Child runner did not preserve a terminal execution outcome"
        if intent := case.get("if02_matrix_intent"):
            try:
                proof = if02_campaign.child_projection(result, intent, record["physical_bindings"])
            except ValueError as exc:
                status, reason = "failed", str(exc)
                case["child_assessment"] = "inconclusive"
            else:
                case["if02_result"] = proof
                case["child_assessment"] = proof["assessment"]
                status = proof["status"] if proof["status"] in TERMINAL else "failed"
                reason = proof["reason"]
        elif (intent := case.get("if01_matrix_intent")) or (
            intent := case.get("sec01_matrix_intent")
        ):
            matrix = if01_campaign if intent["kind"] == if01_campaign.KIND else sec01_campaign
            try:
                evidence = self.host.procedures.all_evidence(
                    result["id"], case_id=intent["matrix_case_id"]
                )
                proof = matrix.child_projection(
                    result, intent, record["physical_bindings"], evidence=evidence
                )
            except ValueError as exc:
                status, reason = "failed", str(exc)
                case["child_assessment"] = "inconclusive"
            else:
                result_key = "if01_result" if matrix is if01_campaign else "sec01_result"
                case[result_key] = proof
                if matrix is if01_campaign:
                    case["cleanup"] = {"confirmed": proof["cleanup_verified"]}
                case["child_assessment"] = proof["assessment"]
                status = proof["status"] if proof["status"] in TERMINAL else "failed"
                if proof["status"] == "skipped" and proof["procedure_status"] in (
                    "cancelled", "interrupted"
                ):
                    status = proof["procedure_status"]
                reason = proof["reason"]
        elif intent := case.get("mem01_matrix_intent"):
            try:
                evidence = self.host.procedures.all_evidence(
                    result["id"], case_id=intent["matrix_case_id"]
                )
                proof = mem01_campaign.child_projection(
                    result, intent, record["physical_bindings"], evidence
                )
            except ValueError as exc:
                status, reason = "failed", str(exc)
                case["child_assessment"] = "inconclusive"
            else:
                case["mem01_result"] = proof
                case["child_assessment"] = proof["assessment"]
                status = proof["status"] if proof["status"] in TERMINAL else "failed"
                reason = proof["reason"]
        if (case.get("preflight") or {}).get("mode") == "numerical":
            try:
                numerical = model_numeric_campaign.child_projection(
                    result, case["preflight"]["procedure_plan_sha256"]
                )
            except ValueError as exc:
                status, reason = "failed", str(exc)
                case["child_assessment"] = "inconclusive"
            else:
                case["numerical_result"] = numerical
                case["child_assessment"] = numerical["assessment"]
        self.transition(record, runtime, case, status, reason=reason)
        return result

    async def run_grouped(self, record, runtime, case, spec, deadline, *, reject_configuration):
        from .radio_runs import PeerMismatchCheck, RadioRunRequest

        radio = self.host.radio
        series = case["grouped_known_data"]
        request = RadioRunRequest.model_validate(spec["request"])
        # Leave time to close the owned numbered session within the planned case bound.
        member_deadline = deadline - min(15.0, max(0, deadline - monotonic()) / 2)
        series["configuration_probe"] = reject_configuration
        numbered = None
        active = None
        timed_out = False
        status = "failed"
        reason = None
        try:
            if reject_configuration:
                request = PeerMismatchCheck.from_control(request)
            else:
                numbered = radio.numbered_session(spec["message_count"], lab=False, security="none")
                series.update(session_id=numbered.session_id, wire_run_id=numbered.wire_run_id)
                self.save(record, case)

            limit = 1 if reject_configuration else spec["message_count"]
            for member in series["members"][:limit]:
                if record["cancel_requested"]:
                    break
                if monotonic() >= member_deadline:
                    timed_out = True
                    break
                result = await self.host.start_radio(request, _owner=self.owner, _numbered=numbered)
                identifier = result["id"]
                member.update(status="running", child={"service": "radio", "id": identifier})
                active = member
                self.save(record, case)
                timed_out = await self.wait_child(
                    record,
                    radio.task,
                    lambda identifier=identifier: radio.stop(identifier),
                    member_deadline,
                )
                result = record_member(member, radio)
                active = None
                self.save(record, case)
                if timed_out or result["status"] != "completed":
                    status = result["status"]
                    reason = member["reason"]
                    break
                if numbered and not member_matches_session(result, series, member["ordinal"]):
                    reason = "Radio member does not match the numbered session"
                    break
                if not (result.get("cleanup") or {}).get("confirmed"):
                    reason = "Radio member cleanup is unconfirmed"
                    break
            else:
                status = "failed" if reject_configuration else "completed"
                if reject_configuration:
                    reason = "The invalid configuration was not rejected"
        finally:
            if active:
                try:
                    await self.stop_reference(active["child"])
                    record_member(active, radio)
                except Exception as exc:
                    series["member_cleanup_error"] = str(exc) or type(exc).__name__
                finally:
                    self.save(record, case)
            if numbered is not None:
                events = []

                def remember(row):
                    events.append(row)
                    series["cleanup"] = {"confirmed": False, "events": events}
                    self.save(record, case)

                try:
                    async with asyncio.timeout(max(0, deadline - monotonic())):
                        details = await radio.close_numbered(numbered, remember)
                except Exception as exc:
                    series["cleanup"] = {
                        "confirmed": False,
                        "error": str(exc) or type(exc).__name__,
                        "events": events,
                    }
                else:
                    series["cleanup"] = {
                        "confirmed": set(details) == {"A", "B"}
                        and all(item["confirmed"] for item in details.values()),
                        "nodes": details,
                        "events": events,
                    }
                finally:
                    self.save(record, case)
            elif reject_configuration and series["members"][0]["record_sha256"]:
                reference = series["members"][0]["child"]
                series["cleanup"] = radio.get(reference["id"]).get("cleanup")
                self.save(record, case)

        cleanup = series["cleanup"] or {}
        if timed_out:
            status, reason = "failed", "Grouped radio case deadline exceeded"
        elif record["cancel_requested"] and status != "interrupted":
            status, reason = "cancelled", record["reason"]
        elif not cleanup.get("confirmed") and status == "completed":
            status, reason = "failed", "Numbered session cleanup is unconfirmed"
        case["cleanup"] = cleanup
        case["child_assessment"] = (
            "pass"
            if status == "completed"
            and all(
                (member["verification"] or {}).get("bytes_equal") and member["evidence_complete"]
                for member in series["members"]
            )
            else "inconclusive"
        )
        self.transition(record, runtime, case, status, reason=reason)
        return {"status": status}, timed_out

    async def wait_child(self, record, task, stop, deadline):
        timed_out = False
        while task and not task.done():
            self.wake.clear()
            if record["cancel_requested"] or monotonic() >= deadline:
                timed_out = not record["cancel_requested"]
                try:
                    await stop()
                except ValueError:
                    if not task.done():
                        raise
                break
            wake = asyncio.create_task(self.wake.wait())
            try:
                await asyncio.wait(
                    {task, wake},
                    timeout=max(0, deadline - monotonic()),
                    return_when=asyncio.FIRST_COMPLETED,
                )
            finally:
                wake.cancel()
                await asyncio.gather(wake, return_exceptions=True)
        if task:
            await asyncio.shield(task)
        return timed_out

    async def cleanup(self, record):
        nodes = {}
        for role, binding in record["physical_bindings"].items():
            try:
                nodes[role] = await self.host.adapter.cleanup(
                    binding,
                    on_record=lambda row, role=role: self.store.append_node_event(role, row),
                )
            except Exception as exc:
                nodes[role] = {"confirmed": False, "error": str(exc) or type(exc).__name__}
                try:
                    await self.host.adapter.current(binding).close(release=False)
                except (ValueError, OSError) as retirement:
                    nodes[role]["retirement_error"] = str(retirement)
        record["cleanup"] = {
            "confirmed": all(item["confirmed"] for item in nodes.values()),
            "nodes": nodes,
        }

    async def stop_reference(self, reference):
        service = self.child_service(reference["service"])
        task = service.task
        if task and not task.done():
            if reference["service"] in ("diagnostic", "procedure"):
                await service.stop()
            else:
                await service.stop(reference["id"])
            await asyncio.shield(task)

    @staticmethod
    def plan_batch_runtime(plan, selected):
        selected_ids = {case["id"] for case in selected}
        runtime = []
        for batch in plan["batches"]:
            case_ids = [value for value in batch["case_ids"] if value in selected_ids]
            if not case_ids:
                continue
            if len(batch["case_ids"]) > BATCH_CASES or batch["duration_bound_s"] > BATCH_SECONDS:
                raise ValueError("Campaign batch exceeds its planned case or time limit")
            runtime.append(
                {
                    "batch_id": batch["id"],
                    "case_ids": case_ids,
                    "case_limit": BATCH_CASES,
                    "duration_limit_s": BATCH_SECONDS,
                    "cleanup_reserve_s": BATCH_CLEANUP_RESERVE_SECONDS,
                    "status": "pending",
                    "started_at": None,
                    "started_monotonic_ns": None,
                    "deadline_monotonic_ns": None,
                    "work_cutoff_monotonic_ns": None,
                    "finished_at": None,
                    "finished_monotonic_ns": None,
                    "elapsed_ns": None,
                    "within_limit": None,
                    "case_counts": {"pending": len(case_ids)},
                    "cleanup": None,
                    "reason_code": None,
                }
            )
        if [value for batch in runtime for value in batch["case_ids"]] != [
            case["id"] for case in selected
        ]:
            raise ValueError("Campaign selected cases differ from the linked batch plan")
        return runtime

    def begin_batch(self, record, batch):
        start = int(monotonic() * NS_PER_SECOND)
        batch.update(
            status="running",
            started_at=utc_now(),
            started_monotonic_ns=start,
            deadline_monotonic_ns=start + BATCH_SECONDS * NS_PER_SECOND,
            work_cutoff_monotonic_ns=(
                start + (BATCH_SECONDS - BATCH_CLEANUP_RESERVE_SECONDS) * NS_PER_SECOND
            ),
        )
        record["active_batch_id"] = batch["batch_id"]
        self.save(record)

    @staticmethod
    def update_batch_counts(batch, runtime):
        identifiers = set(batch["case_ids"])
        batch["case_counts"] = dict(
            Counter(case["status"] for case in runtime if case["case_id"] in identifiers)
        )

    @classmethod
    def skip_queued_batches(cls, record, reason_code, runtime):
        for batch in record.get("batch_runtime", ()):
            if batch["status"] == "pending":
                batch.update(status="skipped", reason_code=reason_code)
                cls.update_batch_counts(batch, runtime)

    def finish_batch(self, record, batch, outcome, runtime, reason_code=None):
        end = int(monotonic() * NS_PER_SECOND)
        elapsed = end - batch["started_monotonic_ns"]
        within_limit = 0 <= elapsed <= BATCH_SECONDS * NS_PER_SECOND
        cleanup = deepcopy(record["cleanup"])
        if outcome == "completed" and (not within_limit or not cleanup["confirmed"]):
            outcome = "failed"
            reason_code = "batch_overrun" if not within_limit else "batch_cleanup_unconfirmed"
        batch.update(
            status=outcome,
            finished_at=utc_now(),
            finished_monotonic_ns=end,
            elapsed_ns=elapsed,
            within_limit=within_limit,
            cleanup=cleanup,
            reason_code=reason_code,
        )
        self.update_batch_counts(batch, runtime)
        record["active_batch_id"] = None
        self.save(record)
        return outcome

    async def hold_pause(self, record, active_batch):
        record.update(status="paused", stage="paused")
        self.save(record)
        while record["pause_requested"] and not record["cancel_requested"]:
            self.wake.clear()
            if active_batch is None:
                await self.wake.wait()
            else:
                cutoff = active_batch["work_cutoff_monotonic_ns"] / NS_PER_SECOND
                try:
                    async with asyncio.timeout(max(0, cutoff - monotonic())):
                        await self.wake.wait()
                except TimeoutError as exc:
                    raise BatchExpired from exc
        if record["cancel_requested"]:
            raise CampaignStopped
        record["status"] = "running"
        self.save(record)

    async def run(self, record, plan, runtime):
        current_case = active_batch = None
        batches = {batch["batch_id"]: batch for batch in record.get("batch_runtime", ())}
        try:
            for selected, case in zip(plan["cases"], runtime, strict=True):
                batch = batches.get(case["batch_id"])
                if active_batch is not None and active_batch is not batch:
                    record["stage"] = "batch_cleanup"
                    self.save(record)
                    await self.cleanup(record)
                    outcome = self.finish_batch(record, active_batch, "completed", runtime)
                    if outcome == "failed":
                        record.update(
                            status="failed",
                            reason="Linked batch time or idle cleanup could not be confirmed",
                            reason_code=active_batch["reason_code"],
                        )
                        active_batch = None
                        break
                    active_batch = None
                current_case = case
                if record["cancel_requested"]:
                    raise CampaignStopped
                if record["pause_requested"]:
                    await self.hold_pause(record, active_batch)
                if batch is not None and active_batch is None:
                    self.begin_batch(record, batch)
                    active_batch = batch
                batch_cutoff = (
                    active_batch["work_cutoff_monotonic_ns"] / NS_PER_SECOND
                    if active_batch is not None
                    else None
                )
                if batch_cutoff is not None and monotonic() >= batch_cutoff:
                    raise BatchExpired
                for role in selected["roles"]:
                    if role in record["physical_bindings"]:
                        self.host.adapter.current(record["physical_bindings"][role])
                readiness = self.host.campaign_case_preflight(selected)
                case["preflight"] = readiness
                if not readiness["ready"]:
                    self.transition(
                        record,
                        runtime,
                        case,
                        "blocked",
                        "capability_unavailable",
                        "; ".join(readiness["blockers"]) or "Campaign child runner unavailable",
                    )
                    await asyncio.sleep(
                        0
                    )  # Cancellation remains responsive for long blocked plans.
                    continue
                now = monotonic()
                if batch_cutoff is not None and now >= batch_cutoff:
                    raise BatchExpired
                record.update(active_case_id=case["case_id"], stage="child")
                self.transition(record, runtime, case, "running")
                deadline = now + selected.get("work_cutoff_s", selected["duration_bound_s"])
                limited_by_batch = batch_cutoff is not None and batch_cutoff <= deadline
                if limited_by_batch:
                    deadline = batch_cutoff
                spec = selected["case"]

                def reserved(service, identifier, case=case):
                    case["child"] = {"service": service, "id": identifier}
                    self.save(record, case)

                reject_configuration = record["configuration_probe"] and case["index"] == 0
                if spec["kind"] == GROUPED_KIND:
                    result, timed_out = await self.run_grouped(
                        record,
                        runtime,
                        case,
                        spec,
                        deadline,
                        reject_configuration=reject_configuration,
                    )
                else:
                    child = await self.launch(
                        spec,
                        reserved,
                        reject_configuration=reject_configuration,
                        preflight=readiness,
                    )
                    reserved(child.service, child.identifier)
                    timed_out = await self.wait_child(record, child.task, child.stop, deadline)
                    result = self.record_child(record, runtime, case)
                record["active_case_id"] = None
                if record["cancel_requested"]:
                    raise CampaignStopped
                if timed_out and limited_by_batch:
                    raise BatchExpired
                if timed_out or case["status"] != "completed":
                    record.update(
                        status="interrupted" if result["status"] == "interrupted" else "failed",
                        reason="Child case deadline exceeded"
                        if timed_out
                        else "A child run did not complete",
                        reason_code="case_timeout" if timed_out else "child_failed",
                    )
                    break
            else:
                record["status"] = (
                    "blocked"
                    if any(case["status"] == "blocked" for case in runtime)
                    else "completed"
                )
        except BatchExpired:
            record.update(
                status="failed",
                reason="Linked batch reached its work cutoff before finishing",
                reason_code="batch_timeout",
            )
        except CampaignStopped:
            record["status"] = (
                "interrupted" if record["cancel_reason_code"] == "host_shutdown" else "cancelled"
            )
        except asyncio.CancelledError:
            record.update(
                status="interrupted",
                reason="Campaign worker interrupted",
                reason_code="worker_interrupted",
            )
        except Exception as exc:
            changed = False
            for binding in record["physical_bindings"].values():
                try:
                    self.host.adapter.current(binding)
                except ValueError:
                    changed = True
            record.update(
                status="interrupted" if changed else "failed",
                reason=str(exc) or type(exc).__name__,
                reason_code="node_changed" if changed else "child_start_failed",
            )
        finally:
            try:
                await self.finish(record, runtime, current_case, active_batch)
            finally:
                self.current = self.task = None

    async def finish(self, record, runtime, current_case, active_batch):
        outcome = record["status"]
        record.update(status="running", stage="cleanup", pending_outcome=outcome)
        self.save(record)
        if current_case and current_case["child"]:
            try:
                await self.stop_reference(current_case["child"])
            except Exception as exc:
                record["child_cleanup_error"] = str(exc) or type(exc).__name__
                if outcome == "completed":
                    outcome = "failed"
                    record.update(
                        reason="Child cleanup did not finish",
                        reason_code="child_cleanup_failed",
                    )
        if current_case and current_case["status"] == "running" and current_case["child"]:
            self.record_child(record, runtime, current_case)
        code = record.get("reason_code") or record["cancel_reason_code"] or "parent_ended"
        for case in runtime:
            if case["status"] in ("pending", "running"):
                self.transition(
                    record,
                    runtime,
                    case,
                    "skipped" if case["status"] == "pending" else outcome,
                    code,
                    record["reason"],
                )
        await self.cleanup(record)
        if active_batch is not None:
            batch_outcome = "completed" if outcome == "blocked" else outcome
            if self.finish_batch(
                record, active_batch, batch_outcome, runtime, record.get("reason_code")
            ) == "failed" and outcome in ("completed", "blocked"):
                outcome = "failed"
                record.update(
                    reason="Linked batch time or idle cleanup could not be confirmed",
                    reason_code=active_batch["reason_code"],
                )
        self.skip_queued_batches(record, record.get("reason_code") or code, runtime)
        if not record["cleanup"]["confirmed"] and outcome in ("completed", "blocked"):
            outcome = "failed"
            record.update(
                reason="Campaign cleanup could not confirm idle",
                reason_code="cleanup_unconfirmed",
            )
        assessment = "not_assessed"
        if record["mode"] == "numerical":
            findings = {case.get("child_assessment") for case in runtime}
            if "fail" in findings:
                assessment = "fail"
            elif outcome == "completed" and findings == {"pass"}:
                assessment = "pass"
            else:
                assessment = "inconclusive"
        record.update(
            status=outcome,
            pending_outcome=None,
            finished_at=utc_now(),
            active_case_id=None,
            assessment=assessment,
            stage="finished",
        )
        self.save(record)

    def active(self, identifier):
        if not self.current or self.current["id"] != identifier:
            raise ValueError("This campaign execution is not active")
        return self.current

    def pause(self, identifier):
        record = self.active(identifier)
        if record.get("restart_variant") and (
            record["restart_variant"] != "restart_paused" or record["parent_execution_id"]
        ):
            raise ValueError("Only the original pause-boundary restart trial permits a pause")
        if (
            record["cancel_requested"]
            or record["status"] in TERMINAL
            or record["stage"] == "cleanup"
        ):
            raise ValueError("Campaign is already cancelling or completing cleanup")
        if not record["pause_requested"]:
            record.update(
                pause_requested=True,
                status="pause_requested",
                pause_count=record["pause_count"] + 1,
            )
            self.save(record)
        return self.get(identifier)

    def resume(self, identifier):
        record = self.active(identifier)
        if record.get("restart_variant"):
            raise ValueError("Restart trials require a fresh host and explicit recovery")
        if record["cancel_requested"] or not record["pause_requested"]:
            raise ValueError("Campaign has no resumable pause")
        for binding in record["physical_bindings"].values():
            self.host.adapter.current(binding)
        record.update(
            pause_requested=False, status="running", resume_count=record["resume_count"] + 1
        )
        self.save(record)
        self.wake.set()
        return self.get(identifier)

    async def cancel(self, identifier, reason="Stopped by operator", code="operator_cancel"):
        if not self.current or self.current["id"] != identifier:
            record = self.get(identifier)
            if record["status"] in TERMINAL:
                return record
            raise ValueError("This campaign execution is not active")
        record, task = self.current, self.task
        if (
            not record["cancel_requested"]
            and record["status"] not in TERMINAL
            and record["stage"] != "cleanup"
        ):
            if code == "host_shutdown":
                record["restart_checkpoint"] = self.restart_checkpoint(record)
            record.update(
                cancel_requested=True,
                cancel_reason_code=code,
                reason_code=code,
                reason=reason,
                status="cancelling",
            )
            self.save(record)
        self.wake.set()
        if task:
            await asyncio.shield(task)
        return self.get(identifier)

    async def close(self):
        if self.current:
            await self.cancel(self.current["id"], "Host shutdown", "host_shutdown")
