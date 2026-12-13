"""Physical diagnostic checks and durable procedure evidence, including old records."""

import asyncio
import csv
import hashlib
import io
import json
import zipfile
from copy import deepcopy
from uuid import uuid4

from . import control_v2, model_series, rf_sweeps, v2
from .adapters import require_control_compatible
from .integration_execution import IntegrationExecution
from .integration_matrices import matrix_options
from .paths import REPOSITORY_ROOT
from .serial_validation import serial_plan
from .session_keys import require_public_metadata
from .storage import utc_now

TERMINAL = {"completed", "failed", "blocked", "cancelled", "interrupted"}


class ProcedureService:
    def __init__(self, store, nodes):
        self.store, self.db, self.nodes = store, store.db, nodes
        self.task, self.current = None, None
        self.matrices = IntegrationExecution(self)
        sources = (
            "docs/test_procedures.md",
            "docs/testbed_contract_v2.md",
            "testbed/src/lora_testbed/procedure_runs.py",
            "testbed/src/lora_testbed/nodes.py",
            "testbed/src/lora_testbed/serial_validation.py",
            "testbed/src/lora_testbed/host.py",
            "testbed/src/lora_testbed/physical_adapter.py",
            "testbed/src/lora_testbed/diagnostic_jobs.py",
            "testbed/src/lora_testbed/catalog.py",
            "testbed/src/lora_testbed/v2.py",
            "testbed/src/lora_testbed/control_v2.py",
            "testbed/src/lora_testbed/adapters.py",
            "testbed/uv.lock",
        )
        self.source_sha256 = {
            s: hashlib.sha256((REPOSITORY_ROOT / s).read_bytes()).hexdigest() for s in sources
        }
        self.profile_sha256 = hashlib.sha256(
            json.dumps(
                {
                    "sources": self.source_sha256,
                    "schema": v2.schema_digest(),
                    "control_schema": control_v2.schema_digest(),
                },
                sort_keys=True,
            ).encode()
        ).hexdigest()
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS procedure_runs_v2 (
                id TEXT PRIMARY KEY, created_at TEXT NOT NULL, document TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS procedure_evidence_v2 (
                id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL,
                case_id TEXT NOT NULL, received_at TEXT NOT NULL, document TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS procedure_evidence_v2_run
                ON procedure_evidence_v2(run_id,id);
        """)
        for run in self.runs(10000):
            if run.get("model_host_timing_finalization") == "pending":
                run["model_host_timing_finalization"] = "interrupted"
                self.save(run)
            elif run["status"] not in TERMINAL:
                run.pop("time02_reset_operator_action", None)
                for case in run["cases"]:
                    if case["status"] in ("running", "pending"):
                        case.update(
                            status="interrupted", assessment="inconclusive", reason="Host restarted"
                        )
                        if isinstance(
                            reset := (case.get("measurements") or {}).get("time02_reset"), dict
                        ):
                            reset["state"] = "interrupted"
                run.update(
                    status="interrupted",
                    assessment="inconclusive",
                    reason="Host restarted",
                    finished_at=utc_now(),
                    full_procedure_passed=False,
                    active_case=None,
                )
                self.save(run)

    @property
    def busy(self):
        return self.matrices.model_start_pending or (self.task is not None and not self.task.done())

    def get(self, identity):
        row = self.db.execute(
            "SELECT document FROM procedure_runs_v2 WHERE id=?", (identity,)
        ).fetchone()
        return json.loads(row[0]) if row else None

    def runs(self, limit=20):
        return [
            json.loads(row[0])
            for row in self.db.execute(
                "SELECT document FROM procedure_runs_v2 ORDER BY created_at DESC LIMIT ?", (limit,)
            )
        ]

    def save(self, run):
        run["completed_cases"] = sum(c["status"] in TERMINAL for c in run["cases"])
        self.db.execute(
            "INSERT INTO procedure_runs_v2 VALUES (?,?,?) ON CONFLICT(id) "
            "DO UPDATE SET document=excluded.document",
            (run["id"], run["created_at"], json.dumps(run)),
        )
        self.db.commit()

    def snapshot(self):
        return {
            "active_run": deepcopy(self.current) if self.busy else None,
            "matrix_options": matrix_options(),
            "runs": [
                {
                    k: r.get(k)
                    for k in (
                        "id",
                        "catalog_id",
                        "mode",
                        "status",
                        "assessment",
                        "created_at",
                        "finished_at",
                        "scope",
                        "full_procedure_passed",
                        "procedure_revision",
                        "model_host_timing_finalization",
                    )
                }
                for r in self.runs()
            ],
        }

    def append(self, run_id, case_id, document):
        self.db.execute(
            "INSERT INTO procedure_evidence_v2 (run_id,case_id,received_at,document) "
            "VALUES (?,?,?,?)",
            (run_id, case_id, utc_now(), json.dumps(document)),
        )
        self.db.commit()

    def evidence(self, identity, after=0, limit=500, case_id=None):
        sql = "SELECT * FROM procedure_evidence_v2 WHERE run_id=? AND id>?"
        args = [identity, after]
        if case_id:
            sql += " AND case_id=?"
            args.append(case_id)
        return [
            dict(r) | {"document": json.loads(r["document"])}
            for r in self.db.execute(sql + " ORDER BY id LIMIT ?", (*args, limit))
        ]

    def all_evidence(self, identity, *, case_id=None):
        after = 0
        while rows := self.evidence(identity, after, case_id=case_id):
            yield from rows
            after = rows[-1]["id"]

    async def start_serial(self, spec, roles):
        if self.busy:
            raise RuntimeError("A check already owns the bench")
        run = {
            **serial_plan(spec),
            "roles": roles,
            "id": str(uuid4()),
            "created_at": utc_now(),
            "finished_at": None,
            "status": "running",
            "assessment": "not_assessed",
            "reason": None,
            "active_case": None,
            "source_sha256": self.source_sha256,
            "profile_sha256": self.profile_sha256,
            "schema_sha256": v2.schema_digest(),
            "control_schema_sha256": control_v2.schema_digest(),
            "transport": "physical USB serial",
            "timing_basis": "device-local uptime; host timestamps record receipt only",
            "identities": {r: self.nodes[r].identity.model_dump() for r in roles},
            "cases": [
                {
                    "id": str(uuid4()),
                    "role": r,
                    "status": "pending",
                    "assessment": "not_assessed",
                    "assertions": [],
                }
                for r in roles
            ],
            "case_count": len(roles),
        }
        self.current = run
        self.save(run)
        self.task = asyncio.create_task(self.execute(run, spec))
        await asyncio.sleep(0)  # Ensure immediate cancellation reaches the finalizer.
        return deepcopy(run)

    def matrix_preview(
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
        return self.matrices.preview(
            spec,
            radio,
            voice,
            campaigns,
            physical_campaigns,
            case_ids=case_ids,
            rerun_case_ordinals=rerun_case_ordinals,
        )

    async def start_matrix(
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
        return await self.matrices.start(
            spec,
            host,
            expected_plan_sha256,
            case_ids=case_ids,
            rerun_case_ordinals=rerun_case_ordinals,
            _time02_recovery=_time02_recovery,
            _hil_case_guard=_hil_case_guard,
        )

    def time02_recovery_run_id(self, run_id, case_id):
        row = self.db.execute(
            "SELECT id FROM procedure_runs_v2 "
            "WHERE json_extract(document, '$.time02_reset_recovery_from.run_id')=? "
            "AND json_extract(document, '$.time02_reset_recovery_from.case_id')=? LIMIT 1",
            (run_id, case_id),
        ).fetchone()
        return row[0] if row else None

    async def execute(self, run, spec):
        try:
            for case in run["cases"]:
                node = self.nodes[case["role"]]
                run["active_case"] = case["id"]
                case["status"] = "running"
                self.save(run)
                before = node.snapshot()
                self.append(run["id"], case["id"], {"snapshot_before": before})
                try:
                    async with asyncio.timeout(30):

                        def record(document, case_id=case["id"]):
                            self.append(run["id"], case_id, document)

                        hello = v2.Hello.model_validate(
                            await node.request("hello", on_record=record)
                        )
                        require_control_compatible(hello.model_dump())
                        expected = run["identities"][case["role"]]
                        if hello.schema_sha256 != expected["schema_sha256"]:
                            raise ValueError("Node control schema changed during check")
                        if (hello.device_id, hello.boot_id) != (
                            expected["device_id"],
                            expected["boot_id"],
                        ):
                            raise ValueError("Device identity or boot changed")
                        previous = before["health"]["uptime_us"]
                        for _ in range(spec.cycles):
                            await node.request("control.keepalive", on_record=record)
                            health = v2.Health.model_validate(
                                await node.request("status.get", on_record=record)
                            )
                            if (
                                health.node_role != case["role"]
                                or health.state != "idle"
                                or health.run_id is not None
                            ):
                                raise ValueError("Node lost ownership or is not idle")
                            if previous is not None and health.uptime_us <= previous:
                                raise ValueError("Device uptime did not advance")
                            if health.telemetry_drops != before["health"]["telemetry_drops"]:
                                raise ValueError("Node telemetry dropped during check")
                            previous = health.uptime_us
                            await asyncio.sleep(0.1)
                        after = node.snapshot()
                        if not node.connected or after["connection_state"] != "connected":
                            raise ValueError("Node disconnected or health became stale")
                        if (
                            after["event_gaps"] != before["event_gaps"]
                            or after["framing_errors"] != before["framing_errors"]
                        ):
                            raise ValueError("Event gap or malformed serial input during check")
                        if node.health.telemetry_drops != before["health"]["telemetry_drops"]:
                            raise ValueError("Node telemetry dropped during check")
                        self.append(run["id"], case["id"], {"snapshot_after": after})
                        case.update(
                            status="completed",
                            assessment="pass",
                            assertions=[
                                "Hardware identity and boot unchanged",
                                "Ownership retained; node idle",
                                "Status commands completed; uptime advanced",
                                "No new framing faults, event gaps or telemetry drops",
                            ],
                        )
                except Exception as exc:
                    case.update(
                        status="failed",
                        assessment="inconclusive",
                        reason=str(exc) or type(exc).__name__,
                    )
                    self.append(
                        run["id"],
                        case["id"],
                        {"error": case["reason"], "snapshot": node.snapshot()},
                    )
                    run.update(status="failed", assessment="inconclusive", reason=case["reason"])
                    break
                finally:
                    self.save(run)
            else:
                run.update(
                    status="completed",
                    assessment="pass",
                    reason="Diagnostic check completed; full IF-01 qualification remains open",
                )
        except asyncio.CancelledError:
            run.update(
                status="interrupted" if run["reason"] == "Host shutdown" else "cancelled",
                assessment="inconclusive",
            )
        except Exception as exc:
            run.update(status="failed", assessment="inconclusive", reason=str(exc))
        finally:
            for case in run["cases"]:
                if case["status"] in ("pending", "running"):
                    case.update(
                        status="skipped" if case["status"] == "pending" else run["status"],
                        assessment="inconclusive",
                        reason=run["reason"],
                    )
            # Diagnostic checks never arm or transmit. Connections and their leases stay
            # with the bench; disconnect/shutdown performs the normal control release.
            run.update(active_case=None, finished_at=utc_now(), full_procedure_passed=False)
            self.save(run)

    async def stop(self, shutdown=False, *, expected_run_id=None):
        pending = await self.matrices.stop_pending_model_start(
            shutdown=shutdown, expected_run_id=expected_run_id
        )
        if pending is not None:
            return pending
        if expected_run_id is not None and (not self.busy or self.current["id"] != expected_run_id):
            raise RuntimeError("This procedure is no longer active")
        run, task = self.current, self.task
        if task is not None and not task.done():
            if (
                run.get("model_host_timing_finalization") != "pending"
                and not task.cancelling()
            ):
                run["reason"] = "Host shutdown" if shutdown else "Stopped by operator"
                task.cancel()
            await asyncio.shield(task)
        return self.get(expected_run_id) if expected_run_id else deepcopy(run)

    def csv(self, run):
        output = io.StringIO(newline="")
        fields = [
            "run_id",
            "case_id",
            "role",
            "group",
            "variant",
            "repetition",
            "status",
            "assessment",
            "cleanup_verified",
            "reason",
            "assertions_json",
            "direction",
            "message_bytes",
            "host_duration_s",
            "run_ids_json",
            "campaign_ids_json",
            "measurements_json",
            "files_json",
        ]
        writer = csv.DictWriter(output, fieldnames=fields)
        writer.writeheader()
        for case in run["cases"]:
            writer.writerow(
                {
                    "run_id": run["id"],
                    "case_id": case["id"],
                    **{k: case.get(k) for k in fields[2:]},
                    "assertions_json": json.dumps(case.get("assertions", [])),
                    **{
                        f"{key}_json": json.dumps(case.get(key, []))
                        for key in ("run_ids", "campaign_ids", "measurements", "files")
                    },
                }
            )
        return output.getvalue()

    def bundle(
        self,
        run,
        case_id=None,
        *,
        reference_listening=None,
        case_artifacts=None,
        model_comparison=None,
    ):
        export_scope = None
        if case_id is not None:
            selected = [case for case in run["cases"] if case["id"] == case_id]
            if not selected:
                raise ValueError("Procedure case not found")
            source = json.dumps(run, sort_keys=True, separators=(",", ":")).encode()
            export_scope = {
                "source_procedure_sha256": hashlib.sha256(source).hexdigest(),
                "source_case_count": len(run["cases"]),
                "case_id": case_id,
            }
            run = {
                **{
                    key: value
                    for key, value in run.items()
                    if key not in {"sweep_comparison", "model_comparison", "security_comparison"}
                },
                "cases": selected,
                "case_count": 1,
                "export_scope": export_scope,
            }
        output, hashes = io.BytesIO(), {}
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:

            def save(name, content):
                if name in hashes:
                    raise ValueError("Duplicate procedure evidence member")
                archive.writestr(name, content)
                hashes[name] = hashlib.sha256(content).hexdigest()

            save("procedure.json", json.dumps(run, indent=2).encode())
            save("cases.csv", self.csv(run).encode())
            if comparison := run.get("sweep_comparison"):
                save("rf-comparison.csv", rf_sweeps.comparison_csv(comparison).encode())
            if comparison := run.get("model_comparison"):
                comparison = model_comparison if model_comparison is not None else comparison
                save("model-comparison.csv", model_series.comparison_csv(comparison).encode())
                if model_comparison is not None:
                    save("model-comparison.json", json.dumps(comparison, indent=2).encode())
            save(
                "provenance.json",
                json.dumps(
                    {
                        "mode": run["mode"],
                        "hardware_validated": False,
                        "transport": run["transport"],
                        **(
                            {"connection_transports": run["connection_transports"]}
                            if "connection_transports" in run
                            else {}
                        ),
                        "timing_basis": run["timing_basis"],
                        "note": run.get("note", "Historical procedure evidence"),
                    }
                ).encode(),
            )
            digest = hashlib.sha256()
            with archive.open("evidence.jsonl", "w") as stream:
                for row in self.all_evidence(run["id"], case_id=case_id):
                    content = (json.dumps(row) + "\n").encode()
                    digest.update(content)
                    stream.write(content)
            hashes["evidence.jsonl"] = digest.hexdigest()
            for case in run["cases"]:
                if case_artifacts is not None:
                    for name, content in case_artifacts(case):
                        save(f"case-evidence/{case['id']}/{name}", content)
                if observation := (reference_listening or {}).get(case["id"]):
                    require_public_metadata(observation)
                    save(
                        f"case-evidence/{case['id']}/reference-listening.json",
                        json.dumps(observation, indent=2).encode(),
                    )
                for item in case.get("files", []):
                    content = (self.store.root / item["relative_path"]).read_bytes()
                    if hashlib.sha256(content).hexdigest() != item["sha256"]:
                        raise ValueError("Procedure artifact failed its saved SHA-256 check")
                    save(f"case-evidence/{case['id']}/{item['name']}", content)
            archive.writestr(
                "manifest.json",
                json.dumps(
                    {
                        "record_version": 1,
                        "sha256": hashes,
                        **({"scope": export_scope} if export_scope else {}),
                    },
                    indent=2,
                ),
            )
        return output.getvalue()
