"""Persist physical campaign intent; execution is a separate bench-owned service."""

import asyncio
import hashlib
import json
from copy import deepcopy
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID, uuid4, uuid5

from pydantic import Field, model_validator

from . import (
    __version__,
    if01_campaign,
    if02_campaign,
    mem01_campaign,
    model_numeric_campaign,
    sec01_campaign,
)
from .artifact_contract_v2 import ArtifactID
from .catalog import ROWS, required_nodes
from .crypto_benchmark_v2 import Request as CryptoRequest
from .evidence_worker import SavedEvidenceWorker
from .experiments_v2 import ContractModel
from .radio_runs import RadioRunRequest
from .session_keys import require_public_metadata
from .storage import utc_now
from .voice_runs import VoiceRunRequest

POLICY = "physical_campaign_plan_v1"
MAX_CASES, BATCH_CASES, BATCH_SECONDS = 4096, 64, 1800
GROUPED_KIND = "if03_known_data"


def campaign_mode(cases):
    return (
        "numerical"
        if all(case["case"]["kind"] == model_numeric_campaign.KIND for case in cases)
        else "hardware"
    )


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


class MemoryCase(ContractModel):
    kind: Literal["memory_probe"]
    role: Literal["A", "B"] = "A"
    iterations: int = Field(default=10, ge=1, le=10000)
    payload_bytes: int = Field(default=4096, ge=1, le=65536)


class RadioCase(ContractModel):
    kind: Literal["known_data"]
    request: RadioRunRequest = Field(default_factory=RadioRunRequest)


class VoiceCase(ContractModel):
    kind: Literal["voice"]
    request: VoiceRunRequest


class CryptoCase(ContractModel):
    kind: Literal["crypto_benchmark"]
    role: Literal["A", "B"] = "A"
    request: CryptoRequest = Field(default_factory=CryptoRequest)


class SerialCase(ContractModel):
    kind: Literal["serial_check"]
    role: Literal["A", "B"] = "A"
    cycles: int = Field(default=3, ge=1, le=10)


class AudioCase(ContractModel):
    kind: Literal["audio"]
    role: Literal["A", "B"] = "A"
    action: Literal["capture", "play", "retrieve", "codec", "decode"]
    artifact_id: ArtifactID | None = None
    sample_count: int | None = Field(default=None, ge=1, le=24000)
    wait_for_ptt: bool = False

    @model_validator(mode="after")
    def source_selection(self):
        if self.action == "capture":
            if self.artifact_id is not None:
                raise ValueError("Capture creates a fresh artifact at execution")
            if self.sample_count is None:
                self.sample_count = 24000
        elif self.artifact_id is None or self.sample_count is not None or self.wait_for_ptt:
            raise ValueError(
                "Use an existing artifact for playback/retrieval/codec; "
                "its manifest defines samples"
            )
        return self


class ProcedureCase(ContractModel):
    kind: Literal["procedure"]
    catalog_id: str
    workload: Literal["default", "local", "rf"] = "default"
    roles: list[Literal["A", "B"]] | None = Field(default=None, min_length=1, max_length=2)
    budget_s: int = Field(default=300, ge=1, le=1800)

    @model_validator(mode="after")
    def requirements(self):
        if self.catalog_id not in {row[0] for row in ROWS}:
            raise ValueError("Unknown CDR procedure")
        count = required_nodes(self.catalog_id, self.workload)
        if self.roles is None:
            self.roles = ["A"] if count == 1 else ["A", "B"]
        allowed_counts = (count, 2) if self.catalog_id == "SEC-04" else (count,)
        if len(self.roles) not in allowed_counts or len(set(self.roles)) != len(self.roles):
            raise ValueError("Procedure roles must match its local/RF node requirement")
        return self


Case = Annotated[
    MemoryCase
    | RadioCase
    | VoiceCase
    | CryptoCase
    | SerialCase
    | AudioCase
    | ProcedureCase
    | if01_campaign.If01Case
    | if01_campaign.If01Preset
    | if02_campaign.If02Case
    | sec01_campaign.Sec01Case
    | mem01_campaign.Mem01Case
    | mem01_campaign.Mem01Preset
    | model_numeric_campaign.ModelNumericCase,
    Field(discriminator="kind"),
]


class Template(ContractModel):
    label: str = Field(min_length=1, max_length=100)
    case: Case


class CampaignSpec(ContractModel):
    name: str = Field(min_length=1, max_length=100)
    templates: list[Template] = Field(min_length=1, max_length=64)
    repetitions: int = Field(default=1, ge=1, le=100)
    directions: list[Literal["A_TO_B", "B_TO_A"]] = Field(
        default_factory=lambda: ["A_TO_B", "B_TO_A"], min_length=1, max_length=2
    )
    order: Literal["sequential", "randomized"] = "sequential"
    order_seed: int = Field(default=743, ge=0, le=2**32 - 1)
    notes: str = Field(default="", max_length=2000)

    @model_validator(mode="after")
    def unique_selection(self):
        if len(set(self.directions)) != len(self.directions):
            raise ValueError("Choose distinct directions")
        labels = [template.label for template in self.templates]
        if len(set(labels)) != len(labels):
            raise ValueError("Give templates distinct labels")
        if self.repetitions != 1 and any(
            isinstance(template.case, (mem01_campaign.Mem01Case, mem01_campaign.Mem01Preset))
            for template in self.templates
        ):
            raise ValueError(
                "MEM-01 templates already declare their individual authored repetitions"
            )
        authored_security = [
            template.case.matrix_case_id
            for template in self.templates
            if isinstance(template.case, sec01_campaign.Sec01Case)
        ]
        if authored_security and (
            self.repetitions != 1 or len(set(authored_security)) != len(authored_security)
        ):
            raise ValueError("SEC-01 campaign intents already pin unique authored repetitions")
        serial_cases = [
            template.case
            for template in self.templates
            if isinstance(template.case, (if01_campaign.If01Case, if01_campaign.If01Preset))
        ]
        serial_sections = {
            (serial_case.role, serial_case.transport) for serial_case in serial_cases
        }
        if serial_cases and (
            len(serial_sections) != 1
            or len(serial_cases) != len(self.templates)
            or self.repetitions != 1
        ):
            raise ValueError("An IF-01 campaign uses one owned role, transport and authored plan")
        return self


def expand(spec, identifier, *, if03=None):
    cases = []
    namespace = UUID(identifier)
    templates = []
    for index, template in enumerate(spec.templates):
        if isinstance(template.case, mem01_campaign.Mem01Preset):
            templates.extend(
                (index, label, case.model_dump())
                for label, case in mem01_campaign.expand_preset(template.case)
            )
        elif isinstance(template.case, if01_campaign.If01Preset):
            templates.extend(
                (index, label, case.model_dump())
                for label, case in if01_campaign.expand_preset(template.case)
            )
        else:
            templates.append((index, template.label, template.case.model_dump()))
    mem01_authored_ids = [
        case["authored_case_id"] for _, _, case in templates if case["kind"] == mem01_campaign.KIND
    ]
    if len(set(mem01_authored_ids)) != len(mem01_authored_ids):
        raise ValueError("A MEM-01 campaign cannot repeat an authored case")
    if01_authored_ids = [
        case["authored_case_id"] for _, _, case in templates if case["kind"] == if01_campaign.KIND
    ]
    if len(set(if01_authored_ids)) != len(if01_authored_ids):
        raise ValueError("An IF-01 campaign cannot repeat an authored case")
    for repetition in range(1, spec.repetitions + 1):
        for template_index, label, document in templates:
            directions = spec.directions if document["kind"] in ("known_data", "voice") else [None]
            for direction in directions:
                case = deepcopy(document)
                duration_basis = "host_timeout_plus_cleanup_reserve_v1"
                matrix = None
                if case["kind"] == if01_campaign.KIND:
                    matrix = if01_campaign.budget(case)
                    if not matrix["schedulable"]:
                        raise ValueError("; ".join(matrix["blockers"]))
                    bound, roles, catalog_id = matrix["duration_bound_s"], matrix["roles"], "IF-01"
                    duration_basis = matrix["duration_basis"]
                elif case["kind"] == if02_campaign.KIND:
                    matrix = if02_campaign.budget(case)
                    bound, roles, catalog_id = matrix["duration_bound_s"], ["A", "B"], "IF-02"
                    duration_basis = matrix["duration_basis"]
                elif case["kind"] == mem01_campaign.KIND:
                    matrix = mem01_campaign.budget(case)
                    bound, roles, catalog_id = matrix["duration_bound_s"], matrix["roles"], "MEM-01"
                    duration_basis = matrix["duration_basis"]
                elif case["kind"] == sec01_campaign.KIND:
                    matrix = sec01_campaign.budget(case)
                    if not matrix["schedulable"]:
                        raise ValueError("; ".join(matrix["blockers"]))
                    bound, roles, catalog_id = matrix["duration_bound_s"], ["A", "B"], "SEC-01"
                    duration_basis = matrix["duration_basis"]
                elif direction:
                    request = case["request"]
                    request["direction"] = direction
                    if case["kind"] == "known_data":
                        request["source_seed"] = (request["source_seed"] + repetition - 1) % 2**32
                        bound = (request["timeout_ms"] + 999) // 1000 + 65
                        catalog_id = "IF-02"
                        if if03:
                            case.update(kind=GROUPED_KIND, message_count=if03["message_count"])
                            bound, catalog_id = if03["case_budget_s"], "IF-03"
                    else:
                        factor = 3 if request["include_comparisons"] else 1
                        bound = (request["timeout_ms"] * factor + 999) // 1000 + 360
                        catalog_id = "VOICE-02"
                    roles = ["A", "B"]
                elif case["kind"] == "procedure":
                    bound, roles, catalog_id = case["budget_s"], case["roles"], case["catalog_id"]
                    duration_basis = "operator_budget_not_measured"
                elif case["kind"] == model_numeric_campaign.KIND:
                    bound = model_numeric_campaign.DURATION_BOUND_S
                    roles, catalog_id = [], "MODEL-01"
                else:
                    bound = 260 if case["kind"] == "audio" else 50
                    roles = [case["role"]]
                    catalog_id = {
                        "memory_probe": "MEM-01",
                        "audio": "VOICE-01",
                        "crypto_benchmark": "SEC-04",
                        "serial_check": "IF-01",
                    }[case["kind"]]
                if len(cases) >= MAX_CASES:
                    raise ValueError(
                        f"A plan is limited to {MAX_CASES} cases; "
                        "split the selected intent explicitly"
                    )
                if bound > BATCH_SECONDS:
                    raise ValueError(
                        "One atomic case exceeds the 30-minute batch budget; reduce its timeout"
                    )
                canonical_index = len(cases)
                cases.append(
                    {
                        "id": str(uuid5(namespace, f"case:{canonical_index}")),
                        "canonical_index": canonical_index,
                        "template_index": template_index,
                        "label": label,
                        "repetition": matrix["repetition"] if matrix else repetition,
                        "direction": matrix["direction"] if matrix else direction,
                        "case": case,
                        "catalog_id": catalog_id,
                        "required_nodes": len(roles),
                        "roles": roles,
                        "duration_bound_s": bound,
                        "duration_basis": duration_basis,
                        **({"work_cutoff_s": matrix["work_cutoff_s"]} if matrix else {}),
                        "run_id": None,
                    }
                )
    if spec.order == "randomized":
        seed = spec.order_seed.to_bytes(4, "big")
        cases.sort(
            key=lambda case: hashlib.sha256(
                seed + case["canonical_index"].to_bytes(4, "big")
            ).digest()
        )
    return [{"index": index, **case} for index, case in enumerate(cases)]


def batches(cases, identifier):
    groups, active, seconds = [], [], 0
    for case in cases:
        if active and (
            len(active) == BATCH_CASES or seconds + case["duration_bound_s"] > BATCH_SECONDS
        ):
            groups.append((active, seconds))
            active, seconds = [], 0
        active.append(case)
        seconds += case["duration_bound_s"]
    if active:
        groups.append((active, seconds))
    ids = [str(uuid5(UUID(identifier), f"batch:{index}")) for index in range(len(groups))]
    result = []
    for index, (group, seconds) in enumerate(groups):
        for case in group:
            case["batch_id"] = ids[index]
        result.append(
            {
                "id": ids[index],
                "parent_plan_id": identifier,
                "index": index,
                "previous_batch_id": ids[index - 1] if index else None,
                "next_batch_id": ids[index + 1] if index + 1 < len(ids) else None,
                "case_ids": [case["id"] for case in group],
                "case_count": len(group),
                "duration_bound_s": seconds,
            }
        )
    return result


def _prepare(spec, if03=None):
    identifier = str(uuid4())
    cases = expand(spec, identifier, if03=if03)
    return identifier, cases, batches(cases, identifier)


class CampaignPlans:
    def __init__(self, store, preflight):
        self.store, self.preflight = store, preflight
        self._planning = SavedEvidenceWorker("Another campaign plan is being prepared")
        store.db.execute(
            "CREATE TABLE IF NOT EXISTS physical_campaign_plans_v1 "
            "(id TEXT PRIMARY KEY, created_at TEXT NOT NULL, document TEXT NOT NULL)"
        )
        store.db.commit()

    def preview(self, spec):
        return self._preview(spec)

    def _preview(self, spec, *, if03=None):
        identifier, cases, grouped = _prepare(spec, if03)
        readiness = {}
        for case in cases:
            key = deepcopy(case["case"])
            if key["kind"] in ("known_data", GROUPED_KIND):
                key["request"].pop("source_seed")
            key = digest(key)
            if key not in readiness:
                readiness[key] = self._observe_preflight(case)
            case["hardware_preflight"] = deepcopy(readiness[key])
        return self._finish_preview(spec, identifier, cases, grouped, if03)

    async def preview_async(self, spec):
        """Prepare static campaign intent off-loop, then observe live readiness on-loop."""
        spec = spec.model_copy(deep=True)
        identifier, cases, grouped = await self._planning.run(_prepare, spec)
        for case in cases:
            self._require_open()
            case["hardware_preflight"] = deepcopy(self._observe_preflight(case))
            await asyncio.sleep(0)
        self._require_open()
        return self._finish_preview(spec, identifier, cases, grouped)

    def _observe_preflight(self, case):
        try:
            observed = self.preflight(case)
        except (OSError, ValueError) as exc:
            observed = {"ready": False, "blockers": [str(exc)]}
        return {
            **observed,
            "checked_at": utc_now(),
            "authority": "cached_capability_snapshot_only",
        }

    @staticmethod
    def _finish_preview(spec, identifier, cases, grouped, if03=None):
        record = {
            "id": identifier,
            "created_at": utc_now(),
            "name": spec.name,
            "policy": POLICY,
            "mode": campaign_mode(cases),
            "status": "planned",
            "execution_available": True,
            "execution_blocker": None,
            "hardware_qualified": False,
            "spec": spec.model_dump(),
            "spec_sha256": digest(spec.model_dump()),
            "order_algorithm": "sha256_seed_and_canonical_index_v1",
            "cases": cases,
            "case_count": len(cases),
            "batches": grouped,
            "batch_count": len(grouped),
            "duration_bound_s": sum(case["duration_bound_s"] for case in cases),
            "duration_basis": "Declared host timeouts plus cleanup reserve; not measured duration",
            "host_version": __version__,
            "planner_source_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            "spec_schema_sha256": digest(CampaignSpec.model_json_schema()),
            "host_sources": {
                name: hashlib.sha256(Path(__file__).with_name(name).read_bytes()).hexdigest()
                for name in (
                    "host.py",
                    "radio_runs.py",
                    "voice_runs.py",
                    "node_audio.py",
                    "diagnostic_jobs.py",
                    "physical_adapter.py",
                    "serial_validation.py",
                    "model_numeric_campaign.py",
                    "if01_campaign.py",
                    "if02_campaign.py",
                    "mem01_campaign.py",
                    "sec01_campaign.py",
                )
            },
        }
        if if03:
            record["if03"] = if03
        record["plan_sha256"] = digest(record)
        if len(json.dumps(record).encode()) > 16 * 1024 * 1024:
            raise ValueError("Physical plan document exceeds 16 MiB")
        require_public_metadata(record)
        return record

    def create(self, spec):
        return self._save(self.preview(spec))

    async def create_async(self, spec):
        return self._save(await self.preview_async(spec))

    def _require_open(self):
        if self._planning.closing:
            raise RuntimeError("Host is shutting down")

    def begin_close(self):
        self._planning.closing = True

    async def close(self):
        await self._planning.close()

    def create_if03(self, spec, *, messages_per_case, case_budget_s, restart_variant=None):
        """Save IF-03's internal grouped plan without expanding the public case union."""
        if not 1 <= messages_per_case <= 100 or not 1 <= case_budget_s <= BATCH_SECONDS:
            raise ValueError("IF-03 requires 1–100 members and a bounded case budget")
        for template in spec.templates:
            definition = template.case
            if not isinstance(definition, RadioCase):
                raise ValueError("IF-03 requires ordinary known-data cases")
            request = definition.request
            if (
                request.security != "none"
                or request.plan().spec.source != "known_data"
                or request.link.ack_mode != "none"
            ):
                raise ValueError("IF-03 requires clear known data with ACK disabled")
        if03 = {"message_count": messages_per_case, "case_budget_s": case_budget_s}
        if restart_variant is not None:
            if restart_variant not in {"restart_active", "restart_paused"}:
                raise ValueError("Unknown IF-03 restart variant")
            if03["restart_variant"] = restart_variant
        record = self._preview(spec, if03=if03)
        return self._save(record)

    def _save(self, record):
        self.store.db.execute(
            "INSERT INTO physical_campaign_plans_v1 VALUES (?,?,?)",
            (record["id"], record["created_at"], json.dumps(record)),
        )
        self.store.db.commit()
        return record

    def list(self, limit=20):
        rows = self.store.db.execute(
            "SELECT id, created_at, json_extract(document,'$.name') AS name, "
            "json_extract(document,'$.case_count') AS case_count, "
            "json_extract(document,'$.batch_count') AS batch_count, "
            "json_extract(document,'$.duration_bound_s') AS duration_bound_s, "
            "json_extract(document,'$.plan_sha256') AS plan_sha256, "
            "json_extract(document,'$.execution_available') AS execution_available "
            "FROM physical_campaign_plans_v1 ORDER BY created_at DESC LIMIT ?",
            (limit,),
        )
        return {
            "plans": [
                {
                    **dict(row),
                    "mode": "hardware",
                    "status": "planned",
                    "execution_available": bool(row["execution_available"]),
                    "current_execution_available": True,
                }
                for row in rows
            ]
        }

    def get(self, identifier):
        row = self.store.db.execute(
            "SELECT document FROM physical_campaign_plans_v1 WHERE id=?", (identifier,)
        ).fetchone()
        if row is None:
            raise ValueError("Unknown physical campaign plan")
        record = json.loads(row[0])
        expected = record.pop("plan_sha256")
        if digest(record) != expected:
            raise ValueError("Saved campaign plan hash differs")
        return {**record, "plan_sha256": expected}
