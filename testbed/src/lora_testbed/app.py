"""Local HTTP interface. Run one worker so one process owns the bench."""

import asyncio
import csv
import hashlib
import io
import json
import math
import os
from contextlib import asynccontextmanager, nullcontext
from functools import partial
from itertools import islice
from pathlib import Path
from tempfile import SpooledTemporaryFile
from time import monotonic
from typing import TYPE_CHECKING, Annotated, Literal
from urllib.parse import quote, urlsplit
from uuid import UUID

from fastapi import (
    FastAPI,
    HTTPException,
    Query,
    Request,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import Field, model_validator
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import (
    audio_contract_v2,
    campaign_browser,
    clock_analysis,
    clock_rf_evidence,
    content_series,
    control_v2,
    crypto_benchmark_v2,
    fault_matrices,
    if01_campaign,
    if02_campaign,
    local_reference_evidence,
    local_voice_evidence,
    local_voice_trace_store,
    memory_observation_v2,
    model_series,
    model_timing_evidence,
    ops_stability_browser,
    procedure_radio_archives,
    replay_window_evidence,
    rf_controlled_evidence,
    rf_events_v2,
    run_protocol_v2,
    sec01_campaign,
    sec02_attended,
    sustained_voice,
    time02_acquisition,
    v2,
    voice_matrix,
    voice_study,
)
from .artifact_transfers import decode_upload
from .audio import MAX_UPLOAD_BYTES, inspect_wav, save_wav
from .campaign_plans import MAX_CASES, CampaignSpec
from .campaign_views import execution_view, plan_view
from .catalog import catalog
from .comparison import campaign_summary, compare
from .experiments_v2 import KnownDataPlan
from .experiments_v2 import preview as preview_known_data
from .hil_coordination import (
    MANAGED_LOCAL_MATRIX_CATALOGS,
    MEM01_CODEC_ACTION,
    MEM01_CODEC_CASE_IDS,
    MEM01_CODEC_PLAN_SHA256,
    TOKEN_HEADER,
    TRANSACTION_HEADER,
    ManagedCaseGuard,
    authorized_request,
    bench_state,
    exclusive_lock,
    read_json,
    state_root,
    write_json,
)
from .host import Host
from .integration_matrices import MatrixRequest
from .models import StrictModel
from .nodes import discover_ports
from .paths import TESTBED_ROOT
from .radio_runs import EchoRadioRunRequest, LabRadioRunRequest, RadioRunRequest
from .reports import campaign_csv, evidence_bundle
from .reports_v2 import campaign_summary as v2_campaign_summary
from .reports_v2 import compare_runs, event_rows, evidence_zip, run_csv
from .serial_validation import SerialValidationRequest, serial_plan
from .session_keys import require_public_metadata
from .voice_quality import Review as VoiceReview
from .voice_quality import review as review_voice_evidence
from .voice_runs import VoiceRunRequest, verify_stage_memory
from .workload_assessment import AssessmentRequest
from .workload_plots import projection

if TYPE_CHECKING:
    from .model_host_timing_assessment import HostTimingProvider
    from .time02_numbered import NumberedClockPreparation
    from .voice04_clock_owner import Voice04ClockPreparation


class WalkieClear(StrictModel):
    roles: Literal["AB", "A", "B"] = "AB"


class PreflightRequest(StrictModel):
    roles: list[Literal["A", "B"]] | None = Field(default=None, min_length=1, max_length=2)
    workload: Literal["default", "local", "rf"] = "default"


class Time02ResetRecoveryRequest(StrictModel):
    case_id: str = Field(min_length=1, max_length=160)
    if01_run_id: control_v2.UUID


class CampaignExecutionRequest(StrictModel):
    plan_id: control_v2.UUID
    case_ids: list[control_v2.UUID] | None = Field(
        default=None, min_length=1, max_length=MAX_CASES
    )

    @model_validator(mode="after")
    def exact_selection(self):
        if "case_ids" in self.model_fields_set and (
            self.case_ids is None or len(set(self.case_ids)) != len(self.case_ids)
        ):
            raise ValueError("Select one or more distinct campaign case IDs")
        return self


class CampaignRerunRequest(StrictModel):
    case_ids: list[control_v2.UUID] = Field(min_length=1, max_length=4096)


class DashboardMatrixRequest(MatrixRequest):
    case_ids: list[Annotated[str, Field(min_length=1, max_length=160)]] | None = Field(
        default=None, min_length=1, max_length=4096
    )
    rerun_case_ordinals: list[Annotated[int, Field(ge=1, le=6)]] | None = Field(
        default=None, min_length=1, max_length=5
    )

    def procedure(self):
        return MatrixRequest.model_validate(
            self.model_dump(exclude={"case_ids", "rerun_case_ordinals"})
        )


class If03RestartChoice(StrictModel):
    variant: Literal["restart_active", "restart_paused"]
    repetition: int = Field(ge=1, le=3)
    seed: int = Field(default=743, ge=0, le=2**32 - 1)
    messages_per_case: int = Field(default=100, ge=1, le=100)


class If03RestartStart(If03RestartChoice):
    digest: str = Field(pattern=r"^[a-f0-9]{64}$")


class CampaignCancelRequest(StrictModel):
    reason: str = Field(default="Stopped by operator", min_length=1, max_length=240)


class PhysicalRunRequest(PreflightRequest):
    catalog_id: str = Field(default="IF-02", min_length=1, max_length=32)


class HardwareConnectionRequest(StrictModel):
    port: str | None = None


class MemoryProbeRequest(StrictModel):
    iterations: int = Field(default=10, ge=1, le=10000)
    payload_bytes: int = Field(default=4096, ge=1, le=65536)


class StopOperationRequest(StrictModel):
    operation_id: str = Field(pattern=r"^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$")


class ArtifactUploadRequest(StrictModel):
    data_b64: str = Field(min_length=1, max_length=174764)
    format: Literal["known_data", "pcm_s16le_8000_mono"] = "known_data"
    kind: Literal["source", "recovered"] = "source"
    name: str = Field(
        default="source.bin", min_length=1, max_length=128, pattern=r"^[^\x00-\x1f\x7f]+$"
    )


class CaptureRequest(StrictModel):
    sample_count: int = Field(default=24000, ge=1, le=24000)


class ListeningRequest(StrictModel):
    heard: Literal["not_checked", "heard", "not_heard"] = "not_checked"
    notes: str = Field(default="", max_length=1000)


class CodecPlaybackRequest(StrictModel):
    operation_id: control_v2.UUID
    stage: Literal["source", "decoded"] = "decoded"


class ComparisonRequest(StrictModel):
    run_ids: list[str] = Field(min_length=1, max_length=4)

    @model_validator(mode="after")
    def unique_ids(self):
        if len(set(self.run_ids)) != len(self.run_ids):
            raise ValueError("Choose distinct runs")
        return self


def create_app(
    data_dir: Path | None = None,
    frontend_dir: Path | None = None,
    *,
    exclusive_backend: bool = False,
    hil_token: str | None = None,
    hil_state_dir: Path | None = None,
    model_host_timing_provider: "HostTimingProvider | None" = None,
    time02_numbered_owner: "NumberedClockPreparation | None" = None,
    voice03_clock_provider: "NumberedClockPreparation | None" = None,
    voice04_clock_provider: "Voice04ClockPreparation | None" = None,
) -> FastAPI:
    if hil_token is not None and (len(hil_token) < 32 or not hil_token.isascii()):
        raise ValueError("Managed HIL requires a private ASCII token of at least 32 characters")
    hil_root = hil_state_dir or state_root()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        lock = (
            exclusive_lock(hil_root, "backend.lock")
            if exclusive_backend or hil_token
            else nullcontext()
        )
        with lock:
            if exclusive_backend and not hil_token and bench_state(hil_root)["state"] != "idle":
                raise RuntimeError(
                    "Unsettled HIL transaction; start the managed backend to reconcile"
                )
            data_root = data_dir or Path(os.environ.get("LORA_DATA_DIR", "data"))
            provider = model_host_timing_provider
            manifest_path = os.environ.get("LORALAB_MODEL_HOST_TIMING_MANIFEST")
            manifest_sha256 = os.environ.get("LORALAB_MODEL_HOST_TIMING_MANIFEST_SHA256")
            authority_dir = os.environ.get("LORALAB_MODEL_HOST_TIMING_AUTHORITY_DIR")
            public_key = os.environ.get("LORALAB_MODEL_HOST_TIMING_AUTHORITY_PUBLIC_KEY")
            static_authority = manifest_path is not None or manifest_sha256 is not None
            late_authority = authority_dir is not None or public_key is not None
            if late_authority:
                if not authority_dir or not public_key or static_authority or provider is not None:
                    raise ValueError("MODEL-01 startup requires one private signed authority")
                from .model_host_timing_late_authority import LateModelHostTimingAuthority

                provider = LateModelHostTimingAuthority(
                    data_root,
                    authority_dir=Path(authority_dir),
                    public_key_hex=public_key,
                    exclusive_backend=exclusive_backend,
                    managed_hil=hil_token is not None,
                )
            elif static_authority:
                if not manifest_path or not manifest_sha256 or provider is not None:
                    raise ValueError(
                        "MODEL-01 startup requires one private manifest and digest pair"
                    )
                from .model_host_timing_config import load_model_host_timing_provider

                provider = load_model_host_timing_provider(
                    data_root,
                    manifest_path=Path(manifest_path),
                    manifest_sha256=manifest_sha256,
                    exclusive_backend=exclusive_backend,
                    managed_hil=hil_token is not None,
                )
            app.state.model_host_timing_provider = provider
            app.state.host = Host(data_root)
            try:
                numbered_clock = time02_numbered_owner
                sustained_clock = voice03_clock_provider
                voice_clock = voice04_clock_provider
                installation = os.environ.get("LORALAB_REVIEWED_CLOCK_INSTALLATION")
                if installation is not None:
                    if any(
                        item is not None
                        for item in (numbered_clock, sustained_clock, voice_clock)
                    ):
                        raise ValueError("Clock startup requires one reviewed provider")
                    from .esp32_clock_provider import ESP32ClockProvider
                    from .time02_clock_bootstrap_v1 import schema_digest as bootstrap_digest
                    from .time02_clock_load_v1 import schema_digest as load_digest
                    from .time02_owned_clock_v1 import schema_digest as clock_digest

                    numbered_clock = ESP32ClockProvider(
                        app.state.host.adapter,
                        app.state.host.radio,
                        Path(installation),
                        bootstrap_schema_sha256=bootstrap_digest(),
                        clock_schema_sha256=clock_digest(),
                        load_schema_sha256=load_digest(),
                    )
                    sustained_clock = voice_clock = numbered_clock
                app.state.host.procedures.matrices.mount_model_host_timing(provider)
                app.state.host.procedures.matrices.mount_time02_numbered(numbered_clock)
                app.state.host.procedures.matrices.mount_voice03_clock(sustained_clock)
                if voice_clock is not None:
                    app.state.host.voice.mount_voice04_clock(voice_clock)
                yield
            finally:
                await app.state.host.close()

    app = FastAPI(title="LoRa Testbed", version="0.1.0", lifespan=lifespan)
    app.add_middleware(
        TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"]
    )

    def local_origin(origin: str | None, server_port: int | None) -> bool:
        if origin is None:
            return True  # Non-browser clients such as the CLI.
        try:
            url = urlsplit(origin)
            return (
                url.scheme == "http"
                and url.hostname in ("127.0.0.1", "localhost")
                and (url.port or 80) in (server_port or 80, 5173)
            )
        except ValueError:
            return False

    @app.middleware("http")
    async def check_origin(request: Request, call_next):
        if not local_origin(request.headers.get("origin"), request.url.port):
            return JSONResponse(status_code=403, content={"detail": "Local clients only"})
        return await call_next(request)

    if hil_token:

        @app.get("/api/hil/guard")
        async def managed_hil():
            return {"managed": True}

        @app.middleware("http")
        async def require_hil_lease(request: Request, call_next):
            probe = request.url.path == "/api/hil/guard"
            if not probe and request.method in ("GET", "HEAD", "OPTIONS"):
                return await call_next(request)
            try:
                supplied = request.headers.get(TOKEN_HEADER, "")
                transaction = request.headers.get(TRANSACTION_HEADER, "")
                lease = authorized_request(hil_root, hil_token, supplied, transaction)
                if lease is not None and probe:
                    return await call_next(request)
                grant = (lease or {}).get("grant") or {}
                path = request.url.path
                if request.url.query:
                    path += "?" + request.url.query
                if (
                    grant.get("id")
                    and grant.get("method") == request.method
                    and grant.get("path") == path
                    and grant.get("sha256") == hashlib.sha256(await request.body()).hexdigest()
                ):
                    # Reading the body can yield to another request or a new executor.
                    current = authorized_request(hil_root, hil_token, supplied, transaction)
                    if current is not None and current.get("grant") == grant:
                        consumed = hil_root / "consumed.json"
                        try:
                            used = read_json(consumed)
                        except FileNotFoundError:
                            used = {}
                        if used.get("id") != grant["id"]:
                            write_json(consumed, {"id": grant["id"]})
                            if (
                                current.get("matched_sec04_enrollment")
                                or current.get("mem01_codec_enrollment")
                            ) and (
                                current.get("action") != "enroll"
                                or path not in (
                                    "/api/nodes/A/connection", "/api/nodes/B/connection"
                                )
                                or (current.get("deadline_monotonic") or 0) <= monotonic()
                            ):
                                return JSONResponse(
                                    status_code=403,
                                    content={"detail": "Outside the approved local enrollment"},
                                )
                            matrix = request.url.path == "/api/procedures/matrix"
                            local_catalog = MANAGED_LOCAL_MATRIX_CATALOGS.get(current.get("action"))
                            sec04_plan = current.get("sec04_memory_recovery")
                            if sec04_plan is not None and (
                                current.get("action") != "sec04" or not isinstance(sec04_plan, dict)
                            ):
                                return JSONResponse(
                                    status_code=403,
                                    content={"detail": "Unexpected matched SEC-04 authority"},
                                )
                            codec_plan = current.get("mem01_codec_plan")
                            if codec_plan is not None and (
                                current.get("action") != MEM01_CODEC_ACTION
                                or not isinstance(codec_plan, dict)
                            ):
                                return JSONResponse(
                                    status_code=403,
                                    content={"detail": "Unexpected MEM-01 codec authority"},
                                )
                            run_id = current.get("run_id")
                            stop_path = f"/api/procedures/stop?expected_run_id={run_id}"
                            allowed_matrix = matrix and (
                                sec04_plan is None or path == sec04_plan.get("start_path")
                            )
                            if current.get("action") == MEM01_CODEC_ACTION and matrix:
                                allowed_matrix = codec_plan is not None and (
                                    path == "/api/procedures/matrix?expected_plan_sha256="
                                    + MEM01_CODEC_PLAN_SHA256
                                )
                            if local_catalog and not (
                                allowed_matrix
                                or path == "/api/procedures/matrix/preview"
                                or (run_id and path == stop_path)
                            ):
                                return JSONResponse(
                                    status_code=403,
                                    content={"detail": "Outside the approved local matrix routes"},
                                )
                            if matrix and local_catalog is None:
                                return JSONResponse(
                                    status_code=403,
                                    content={"detail": "No approved managed matrix action"},
                                )
                            if path == "/api/radio/runs" or matrix:

                                def require_hil_window(duration_s=0, *, cleanup=False):
                                    active = authorized_request(
                                        hil_root, hil_token, supplied, transaction
                                    )
                                    deadline_key = "deadline_monotonic"
                                    if matrix and not cleanup:
                                        deadline_key = "work_deadline_monotonic"
                                    deadline = (active or {}).get(deadline_key)
                                    if (
                                        deadline is None
                                        or active.get("action") != current.get("action")
                                        or active.get("sec04_memory_recovery") != sec04_plan
                                        or active.get("mem01_codec_plan") != codec_plan
                                        or (
                                            codec_plan is not None
                                            and deadline != current.get(deadline_key)
                                        )
                                        or deadline - monotonic() <= duration_s
                                    ):
                                        scope = local_catalog if matrix else "radio"
                                        raise RuntimeError(
                                            f"HIL lease no longer permits {scope} execution"
                                        )

                                request.state.require_hil_window = (
                                    ManagedCaseGuard(
                                        require_hil_window, sec04_plan, mem01_codec_plan=codec_plan
                                    )
                                    if sec04_plan is not None or codec_plan is not None
                                    else require_hil_window
                                )
                            if matrix:
                                if sec04_plan is not None:
                                    start_before = sec04_plan.get("start_before_monotonic")
                                    if (
                                        type(start_before) not in (int, float)
                                        or not math.isfinite(start_before)
                                        or monotonic() >= start_before
                                    ):
                                        return JSONResponse(
                                            status_code=403,
                                            content={"detail": "Matched SEC-04 admission expired"},
                                        )
                                if sec04_plan is not None or codec_plan is not None:
                                    receipt_name, study = (
                                        ("sec04-matched-started.json", "Matched SEC-04")
                                        if sec04_plan is not None else
                                        ("mem01-codec-started.json", "MEM-01 codec")
                                    )
                                    started = hil_root / receipt_name
                                    try:
                                        previous = read_json(started)
                                    except FileNotFoundError:
                                        previous = {}
                                    if previous.get("transaction") == transaction:
                                        return JSONResponse(
                                            status_code=403,
                                            content={"detail": f"{study} was already admitted"},
                                        )
                                    write_json(started, {"transaction": transaction})
                                    request.state.managed_started_path = started
                                    request.state.managed_transaction = transaction
                                request.state.managed_local_action = current.get("action")
                                request.state.managed_local_matrix = local_catalog
                            return await call_next(request)
            except (OSError, ValueError):
                pass
            return JSONResponse(
                status_code=403, content={"detail": "No matching active HIL request grant"}
            )

    @app.exception_handler(RequestValidationError)
    async def private_input_rejection(request: Request, exc: RequestValidationError):
        try:
            if isinstance(exc.body, (dict, list, str)):
                require_public_metadata(exc.body)
        except ValueError:
            return JSONResponse(
                status_code=422,
                content={"detail": "Session key material is not accepted by this API"},
            )
        return await request_validation_exception_handler(request, exc)

    @app.exception_handler(ValueError)
    async def invalid_request(request: Request, exc: ValueError):
        return JSONResponse(status_code=400, content={"detail": str(exc)})

    @app.exception_handler(RuntimeError)
    async def conflict(request: Request, exc: RuntimeError):
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @app.get("/api/state")
    async def state():
        return app.state.host.snapshot()

    @app.post("/api/procedures/runs/{identity}/ops-stability-observation")
    async def record_ops_stability_observation(
        identity: control_v2.UUID,
        body: ops_stability_browser.Observation,
        case_id: str = Query(min_length=1, max_length=160),
    ):
        return ops_stability_browser.record(app.state.host, identity, case_id, body)

    @app.get("/api/protocol/v2")
    async def protocol_v2():
        return {
            "version": 2,
            "contract_version": v2.CONTRACT_VERSION,
            "scope": "diagnostic identity/health; RF/audio commands unavailable",
            "schema_sha256": v2.schema_digest(),
            "schema": v2.schema(),
        }

    @app.get("/api/protocol/v2/control")
    async def control_protocol():
        return {
            "schema": control_v2.schema(),
            "schema_sha256": control_v2.schema_digest(),
            "hardware_validated": False,
        }

    @app.get("/api/walkie")
    async def walkie_status():
        return await app.state.host.walkie_status()

    @app.post("/api/walkie/pair")
    async def walkie_pair():
        return await app.state.host.walkie_pair()

    @app.post("/api/walkie/clear")
    async def walkie_clear(body: WalkieClear):
        return await app.state.host.walkie_clear(body.roles)

    @app.post("/api/voice/preflight")
    async def voice_preflight(body: VoiceRunRequest):
        return app.state.host.voice_preflight(body)

    @app.get("/api/procedures/voice-02/microphone/{direction}")
    async def formal_microphone_voice(direction: Literal["A_TO_B", "B_TO_A"]):
        return voice_matrix.request_for({"group": "C2", "direction": direction})

    @app.get("/api/radio/runs/{identifier}/timing")
    async def saved_radio_timing(identifier: control_v2.UUID):
        host = app.state.host
        return await host.campaign_exports.run(
            clock_rf_evidence.project_known_data, host.radio.get(identifier)
        )

    async def read_timing_archive(request: Request) -> bytes:
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > time02_acquisition.MAX_ARCHIVE_BYTES:
                raise HTTPException(413, "TIME-02 acquisition archive exceeds 8 MiB")
            raw.extend(chunk)
        return bytes(raw)

    @app.post("/api/radio/runs/{identifier}/timing/acquisition")
    async def saved_timing_acquisition(
        identifier: control_v2.UUID,
        request: Request,
        expected_archive_sha256: str | None = Query(None, pattern=r"^[a-f0-9]{64}$"),
    ):
        host = app.state.host
        record = host.radio.get(identifier)
        require_finished(record)
        raw = await read_timing_archive(request)
        project = partial(
            time02_acquisition.project_saved_acquisition,
            expected_archive_sha256=expected_archive_sha256,
        )
        return await host.campaign_exports.run(project, record, raw)

    def voice_delivery_window_case(identity, case_id):
        run = require_procedure(identity)
        require_finished(run)
        case = next((row for row in run["cases"] if row["id"] == case_id), None)
        if run["catalog_id"] != "VOICE-03" or case is None:
            raise HTTPException(404, "Saved VOICE-03 case not found")
        return run, case

    def voice_delivery_window_response(report):
        require_public_metadata(report)
        body = json.dumps(report, indent=2, sort_keys=True, allow_nan=False).encode()
        return Response(
            content=body,
            media_type="application/json",
            headers={
                "Cache-Control": "no-store",
                "X-Content-SHA256": hashlib.sha256(body).hexdigest(),
            },
        )

    @app.get("/api/procedures/runs/{identity}/voice-delivery-window")
    async def trusted_voice_delivery_window(
        identity: control_v2.UUID, case_id: str = Query(min_length=1, max_length=160)
    ):
        host = app.state.host
        run, case = voice_delivery_window_case(identity, case_id)
        report = await host.campaign_exports.run(
            sustained_voice.saved_receiver_window, run, case, host
        )
        return voice_delivery_window_response(report)

    @app.post("/api/procedures/runs/{identity}/voice-delivery-window")
    async def saved_voice_delivery_window(
        identity: control_v2.UUID,
        request: Request,
        case_id: str = Query(min_length=1, max_length=160),
        expected_archive_sha256: str = Query(pattern=r"^[a-f0-9]{64}$"),
    ):
        host = app.state.host
        run, case = voice_delivery_window_case(identity, case_id)
        raw = await read_timing_archive(request)
        report = await host.campaign_exports.run(
            partial(
                sustained_voice.calibrated_receiver_window,
                expected_archive_sha256=expected_archive_sha256,
            ),
            run,
            case,
            host,
            raw,
        )
        return voice_delivery_window_response(report)

    @app.post("/api/voice/runs", status_code=202)
    async def voice_start(body: VoiceRunRequest):
        return await app.state.host.start_voice(body)

    @app.post("/api/voice/review")
    async def voice_review(body: VoiceReview):
        return review_voice_evidence(body, app.state.host.voice.inspect)

    @app.get("/api/voice/studies/references/{identifier}")
    async def voice_study_reference(identifier: control_v2.UUID):
        host = app.state.host
        requested = VoiceRunRequest(source="reference", reference_id=identifier)
        reference, pcm = await host.campaign_exports.run(host.voice.reference, requested)
        return {
            "reference_id": reference["id"],
            "wav_sha256": reference["sha256"],
            "pcm_sha256": hashlib.sha256(pcm).hexdigest(),
            "sample_count": reference["sample_count"],
        }

    @app.post("/api/voice/studies/plan")
    async def voice_study_plan(body: voice_study.StudySpec):
        return voice_study.plan(body)

    @app.post("/api/voice/studies/case/preflight")
    async def voice_study_preflight(body: voice_study.CaseSelection):
        return app.state.host.voice_study_preflight(body)

    @app.post("/api/voice/studies/case/start", status_code=202)
    async def voice_study_start(body: voice_study.CaseSelection):
        return await app.state.host.start_voice_study_case(body)

    @app.post("/api/voice/studies/review")
    async def review_voice_study(body: voice_study.StudyReview):
        host = app.state.host
        return await host.campaign_exports.run(voice_study.review, body, host.voice)

    @app.post("/api/voice/studies/review/export")
    async def export_voice_study(body: voice_study.StudyReview):
        report = await review_voice_study(body)
        content = json.dumps(report, sort_keys=True, separators=(",", ":")).encode()
        return Response(
            content,
            media_type="application/json",
            headers={
                "Content-Disposition": 'attachment; filename="voice-study.json"',
                "X-Content-SHA256": hashlib.sha256(content).hexdigest(),
            },
        )

    @app.get("/api/voice/runs")
    async def voice_runs():
        return app.state.host.voice.snapshot()

    @app.get("/api/voice/runs/{identifier}")
    async def voice_run(identifier: str):
        return app.state.host.voice.get(identifier)

    @app.get("/api/voice/runs/{identifier}/inspection")
    async def voice_inspection(identifier: str):
        return app.state.host.voice.inspect(identifier)

    @app.post("/api/voice/runs/{identifier}/stop")
    async def voice_stop(identifier: str):
        return await app.state.host.voice.stop(identifier)

    @app.get("/api/voice/runs/{identifier}/artifacts/{kind}")
    async def voice_artifact(
        identifier: str,
        kind: Literal["source", "encoded", "recovered", "decoded"],
        as_wav: bool = False,
    ):
        extension = "wav" if as_wav else "pcm" if kind in ("source", "decoded") else "codec2"
        return Response(
            app.state.host.voice.content(identifier, kind, as_wav),
            media_type="audio/wav" if as_wav else "application/octet-stream",
            headers={
                "Content-Disposition": f'attachment; filename="{identifier}-{kind}.{extension}"'
            },
        )

    @app.post("/api/voice/runs/{identifier}/listening")
    async def voice_listening(identifier: str, body: ListeningRequest):
        return app.state.host.voice.listening(identifier, body.heard, body.notes)

    @app.post("/api/echo/preflight")
    async def echo_preflight(body: EchoRadioRunRequest):
        return app.state.host.radio_preflight(body)

    @app.post("/api/echo/runs", status_code=202)
    async def echo_start(body: EchoRadioRunRequest):
        return await app.state.host.start_radio(body)

    @app.post("/api/echo/distribution")
    async def echo_distribution(body: list[control_v2.UUID]):
        return await app.state.host.radio.collect_echo_distribution(body)

    @app.post("/api/lab/preflight")
    async def lab_preflight(body: LabRadioRunRequest):
        return app.state.host.radio_preflight(body)

    @app.post("/api/lab/trials", status_code=202)
    async def lab_start(body: LabRadioRunRequest):
        return await app.state.host.start_lab_trial(body)

    @app.get("/api/lab/trials")
    async def lab_trials():
        return app.state.host.lab_trials.snapshot()

    @app.get("/api/lab/trials/{identifier}")
    async def lab_trial(identifier: control_v2.UUID):
        return app.state.host.lab_trials.get(identifier)

    @app.post("/api/lab/trials/{identifier}/stop")
    async def lab_stop(identifier: control_v2.UUID):
        return await app.state.host.lab_trials.stop(identifier)

    @app.post("/api/radio/preflight")
    async def radio_preflight(body: RadioRunRequest):
        return app.state.host.radio_preflight(body)

    @app.post("/api/radio/runs", status_code=202)
    async def radio_start(body: RadioRunRequest, request: Request):
        if hil_token:
            return await app.state.host.start_radio(
                body, require_hil_window=request.state.require_hil_window
            )
        return await app.state.host.start_radio(body)

    @app.get("/api/radio/runs")
    async def radio_runs():
        return app.state.host.radio.snapshot()

    @app.get("/api/radio/runs/{identifier}")
    async def radio_run(identifier: str):
        return app.state.host.radio.get(identifier)

    @app.post("/api/radio/runs/{identifier}/stop")
    async def radio_stop(identifier: str):
        return await app.state.host.radio.stop(identifier)

    @app.get("/api/radio/runs/{identifier}/content/{kind}")
    async def radio_content(identifier: str, kind: Literal["source", "recovered", "wire"]):
        return FileResponse(
            app.state.host.radio.content(identifier, kind),
            media_type="application/x-ndjson" if kind == "wire" else "application/octet-stream",
        )

    @app.get("/api/radio/runs/{identifier}/export")
    async def radio_export(identifier: str):
        return Response(
            app.state.host.radio.export(identifier),
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="radio-{identifier}.zip"'},
        )

    @app.post("/api/nodes/{role}/memory-probe")
    async def memory_probe(role: Literal["A", "B"], body: MemoryProbeRequest):
        return await app.state.host.memory_probe(role, body.iterations, body.payload_bytes)

    @app.post("/api/nodes/{role}/crypto-benchmark")
    async def crypto_benchmark(role: Literal["A", "B"], body: crypto_benchmark_v2.Request):
        return await app.state.host.crypto_benchmark(role, body.iterations, body.payload_bytes)

    @app.get("/api/nodes/{role}/crypto-benchmark/{operation_id}")
    async def crypto_benchmark_evidence(
        role: Literal["A", "B"], operation_id: control_v2.UUID, include_records: bool = False
    ):
        return app.state.host.crypto_benchmark_evidence(role, operation_id, include_records)

    @app.post("/api/workload-assessments", status_code=201)
    async def workload_assessment(body: AssessmentRequest):
        return app.state.host.observations.save(body)

    @app.get("/api/workload-assessments")
    async def workload_assessments(limit: int = Query(20, ge=1, le=100)):
        return app.state.host.observations.list(limit)

    @app.get("/api/workload-assessments/{identifier}")
    async def workload_assessment_get(identifier: control_v2.UUID):
        return app.state.host.observations.get(identifier)

    @app.get("/api/workload-assessments/{identifier}/plots")
    async def workload_plots(
        identifier: control_v2.UUID,
        max_points: int = Query(480, ge=32, le=960),
        buffer_offset: int = Query(0, ge=0, le=192000),
        stage_offset: int = Query(0, ge=0, le=12000),
    ):
        return projection(
            app.state.host.observations.get(identifier), max_points, buffer_offset, stage_offset
        )

    @app.get("/api/workload-assessments/{identifier}/export")
    async def workload_export(identifier: control_v2.UUID):
        record = app.state.host.observations.get(identifier)
        content = (json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n").encode()
        return Response(
            content,
            media_type="application/json",
            headers={
                "Content-Disposition": f'attachment; filename="workload-{identifier}.json"',
                "X-Content-SHA256": hashlib.sha256(content).hexdigest(),
            },
        )

    @app.post("/api/nodes/{role}/memory-observation")
    async def memory_observation_start(role: Literal["A", "B"], body: memory_observation_v2.Start):
        return await app.state.host.observations.start_memory(role, body.duration_ms)

    @app.post("/api/nodes/{role}/memory-observation/{observation_id}/collect", status_code=201)
    async def memory_observation_collect(
        role: Literal["A", "B"], observation_id: control_v2.UUID, stop: bool = False
    ):
        return await app.state.host.observations.collect_memory(role, observation_id, stop)

    @app.post("/api/nodes/{role}/source-observation/{run_id}/collect", status_code=201)
    async def source_observation_collect(role: Literal["A", "B"], run_id: control_v2.UUID):
        return await app.state.host.observations.collect_source(role, run_id)

    @app.post("/api/physical-campaigns/executions", status_code=202)
    async def physical_campaign_execute(body: CampaignExecutionRequest):
        return await app.state.host.start_campaign(body.plan_id, case_ids=body.case_ids)

    @app.get("/api/physical-campaigns/executions")
    async def physical_campaign_executions():
        return app.state.host.physical_campaigns.snapshot()

    @app.get("/api/physical-campaigns/executions/{identifier}/export")
    async def physical_campaign_export(identifier: control_v2.UUID):
        content = await app.state.host.campaign_exports.export(identifier)
        return Response(
            content,
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="campaign-{identifier}.zip"',
                "X-Content-SHA256": hashlib.sha256(content).hexdigest(),
            },
        )

    @app.post("/api/physical-campaigns/executions/{identifier}/rerun", status_code=202)
    async def physical_campaign_rerun(identifier: control_v2.UUID, body: CampaignRerunRequest):
        return await app.state.host.rerun_campaign(identifier, body.case_ids)

    @app.get("/api/physical-campaigns/executions/{identifier}/view")
    async def physical_campaign_execution_view(
        identifier: control_v2.UUID, offset: int = Query(0, ge=0, le=4096)
    ):
        return execution_view(app.state.host, identifier, offset)

    @app.post("/api/physical-campaigns/executions/{identifier}/view-observation")
    async def observe_campaign_view(
        identifier: control_v2.UUID, body: campaign_browser.Observation
    ):
        return campaign_browser.record(app.state.host, identifier, body)

    @app.get("/api/physical-campaigns/executions/{identifier}")
    async def physical_campaign_execution(identifier: control_v2.UUID):
        return app.state.host.physical_campaigns.get(identifier)

    @app.post("/api/physical-campaigns/executions/{identifier}/pause", status_code=202)
    async def physical_campaign_pause(identifier: control_v2.UUID):
        return app.state.host.physical_campaigns.pause(identifier)

    @app.post("/api/physical-campaigns/executions/{identifier}/resume", status_code=202)
    async def physical_campaign_resume(identifier: control_v2.UUID):
        return app.state.host.physical_campaigns.resume(identifier)

    @app.post("/api/physical-campaigns/executions/{identifier}/cancel")
    async def physical_campaign_cancel(identifier: control_v2.UUID, body: CampaignCancelRequest):
        return await campaign_browser.cancel(app.state.host, identifier, body.reason)

    @app.post("/api/physical-campaigns/plans/preview")
    async def physical_campaign_preview(body: CampaignSpec):
        return await app.state.host.campaign_plans.preview_async(body)

    @app.post("/api/physical-campaigns/plans", status_code=201)
    async def physical_campaign_save(body: CampaignSpec):
        return await app.state.host.campaign_plans.create_async(body)

    @app.post("/api/physical-campaigns/plans/if-01", status_code=201)
    async def save_if01_campaign_plan(
        role: Literal["A", "B"], transport: Literal["native_usb", "uart"]
    ):
        case = if01_campaign.If01Preset(role=role, transport=transport)
        intent = CampaignSpec.model_validate(
            {
                "name": f"IF-01 owned serial cases for {role} on {transport}",
                "templates": [{"label": "IF-01 owned serial cases", "case": case}],
            }
        )
        return await app.state.host.campaign_plans.create_async(intent)

    @app.post("/api/physical-campaigns/plans/if-02", status_code=201)
    async def save_if02_campaign_plan():
        intent = CampaignSpec.model_validate(
            {"name": "IF-02 verified known-data exchange", "templates": if02_campaign.templates()}
        )
        return await app.state.host.campaign_plans.create_async(intent)

    @app.post("/api/physical-campaigns/plans/sec-01", status_code=201)
    async def save_sec01_campaign_plan():
        host = app.state.host
        templates = await host.campaign_exports.run(
            partial(sec01_campaign.templates, groups=("C3",))
        )
        intent = CampaignSpec.model_validate(
            {"name": "SEC-01 negative controls", "templates": templates}
        )
        return await host.campaign_plans.create_async(intent)

    @app.get("/api/physical-campaigns/plans")
    async def physical_campaign_plans(limit: int = Query(20, ge=1, le=100)):
        return app.state.host.campaign_plans.list(limit)

    @app.post("/api/physical-campaigns/plans/mem-01", status_code=201)
    async def save_mem01_campaign_plan(role: Literal["A", "B"] | None = None):
        return await app.state.host.create_mem01_campaign_async(role=role)

    @app.get("/api/physical-campaigns/plans/{plan_id}/view")
    async def physical_campaign_plan_view(
        plan_id: control_v2.UUID, offset: int = Query(0, ge=0, le=4096)
    ):
        return plan_view(app.state.host, plan_id, offset)

    @app.get("/api/physical-campaigns/plans/{plan_id}")
    async def physical_campaign_plan(plan_id: control_v2.UUID):
        return app.state.host.campaign_plans.get(plan_id)

    @app.get("/api/diagnostic-runs/{run_id}")
    async def diagnostic_run(run_id: control_v2.UUID):
        return app.state.host.diagnostics.get(run_id)

    @app.get("/api/diagnostic-runs/{run_id}/evidence")
    async def diagnostic_run_evidence(run_id: control_v2.UUID, include_records: bool = False):
        return app.state.host.diagnostics.evidence(run_id, include_records)

    @app.post("/api/nodes/{role}/operation/stop")
    async def stop_operation(role: Literal["A", "B"], body: StopOperationRequest):
        return await app.state.host.stop_node_operation(role, body.operation_id)

    @app.post("/api/nodes/{role}/audio/capture", status_code=202)
    async def audio_capture(role: Literal["A", "B"], body: CaptureRequest):
        return await app.state.host.audio_action(role, "capture", sample_count=body.sample_count)

    @app.post("/api/nodes/{role}/audio/ptt", status_code=202)
    async def audio_ptt(role: Literal["A", "B"], body: CaptureRequest):
        return await app.state.host.audio_action(
            role, "capture", sample_count=body.sample_count, wait_for_ptt=True
        )

    @app.post("/api/nodes/{role}/audio/play", status_code=202)
    async def audio_play(role: Literal["A", "B"], body: audio_contract_v2.Play):
        return await app.state.host.audio_action(role, "play", artifact_id=body.artifact_id)

    @app.post("/api/nodes/{role}/audio/retrieve", status_code=202)
    async def audio_retrieve(role: Literal["A", "B"], body: audio_contract_v2.Play):
        return await app.state.host.audio_action(role, "retrieve", artifact_id=body.artifact_id)

    @app.post("/api/nodes/{role}/audio/codec", status_code=202)
    async def audio_codec(role: Literal["A", "B"], body: audio_contract_v2.Play):
        return await app.state.host.audio_action(role, "codec", artifact_id=body.artifact_id)

    @app.get("/api/audio/operations/{identifier}/artifacts/{stage}")
    async def codec_artifact(
        identifier: str, stage: Literal["source", "encoded", "decoded"], as_wav: bool = False
    ):
        extension = "wav" if as_wav else "codec2" if stage == "encoded" else "pcm"
        return Response(
            app.state.host.audio.codec_content(identifier, stage, as_wav),
            media_type="audio/wav" if as_wav else "application/octet-stream",
            headers={
                "Content-Disposition": f'attachment; filename="{identifier}-{stage}.{extension}"'
            },
        )

    @app.post("/api/audio/operations/{identifier}/playback")
    async def codec_playback(identifier: str, body: CodecPlaybackRequest):
        return app.state.host.audio.link_playback(identifier, body.operation_id, body.stage)

    @app.get("/api/audio/operations")
    async def audio_operations():
        return app.state.host.audio.snapshot()

    @app.get("/api/audio/operations/{identifier}")
    async def audio_operation(identifier: str):
        return app.state.host.audio.get(identifier)

    @app.post("/api/audio/operations/{identifier}/stop")
    async def audio_stop(identifier: str):
        return await app.state.host.audio.stop(identifier)

    @app.get("/api/audio/operations/{identifier}/wav")
    async def audio_wav(identifier: str):
        return Response(
            app.state.host.audio.wav(identifier),
            media_type="audio/wav",
            headers={"Content-Disposition": f'attachment; filename="{identifier}.wav"'},
        )

    @app.post("/api/audio/operations/{identifier}/listening")
    async def audio_listening(identifier: str, body: ListeningRequest):
        return app.state.host.audio.listening(identifier, body.heard, body.notes)

    @app.get("/api/nodes/{role}/artifacts")
    async def node_artifacts(role: Literal["A", "B"]):
        return await app.state.host.artifact_action("list", role)

    @app.post("/api/nodes/{role}/artifacts", status_code=202)
    async def artifact_upload(role: Literal["A", "B"], request: Request):
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > 196608:
                raise ValueError("File upload request exceeds the bounded JSON limit")
            data.extend(chunk)
        try:
            body = ArtifactUploadRequest.model_validate_json(bytes(data))
        except RecursionError as exc:
            raise ValueError("Invalid file upload JSON") from exc
        return await app.state.host.artifact_action(
            "start_upload",
            role,
            decode_upload(body.data_b64),
            format=body.format,
            kind=body.kind,
            name=body.name,
        )

    @app.delete("/api/nodes/{role}/artifacts/{artifact_id}")
    async def artifact_delete(role: Literal["A", "B"], artifact_id: str):
        return await app.state.host.artifact_action("delete", role, artifact_id)

    @app.post("/api/nodes/{role}/artifacts/{artifact_id}/download", status_code=202)
    async def artifact_download(role: Literal["A", "B"], artifact_id: str):
        return await app.state.host.artifact_action("start_download", role, artifact_id)

    @app.get("/api/artifact-transfers")
    async def artifact_transfers():
        return app.state.host.artifacts.snapshot()

    @app.get("/api/artifact-transfers/{transfer_id}")
    async def artifact_transfer(transfer_id: str):
        return app.state.host.artifacts.get(transfer_id)

    @app.post("/api/artifact-transfers/{transfer_id}/cancel")
    async def artifact_cancel(transfer_id: str):
        return await app.state.host.artifacts.cancel(transfer_id)

    @app.get("/api/artifact-transfers/{transfer_id}/content")
    async def artifact_content(transfer_id: str):
        path = app.state.host.artifacts.content(transfer_id)
        return FileResponse(
            path, media_type="application/octet-stream", filename=f"{transfer_id}.bin"
        )

    @app.get("/api/protocol/v2/known-data")
    async def known_data_protocol():
        return {
            "version": 2,
            "contract_version": v2.CONTRACT_VERSION,
            "scope": "numerical preparation only; physical RF execution pending",
            "execution_available": False,
            "plan_schema": KnownDataPlan.model_json_schema(),
            "event_schema": rf_events_v2.schema(),
            "event_schema_sha256": rf_events_v2.schema_digest(),
        }

    @app.post("/api/experiments/v2/known-data/preview")
    async def known_data_preview(plan: KnownDataPlan):
        return preview_known_data(plan)

    @app.get("/api/protocol/v2/execution")
    async def execution_protocol():
        return {
            "schema": run_protocol_v2.schema(),
            "schema_sha256": run_protocol_v2.schema_digest(),
            "execution_modes": [],
            "reason": "Physical RF execution adapter and firmware support pending",
            "hardware_validated": False,
        }

    @app.get("/api/v2/execution")
    async def execution_state():
        return app.state.host.snapshot()["v2_execution"]

    @app.get("/api/procedures")
    async def procedures():
        return app.state.host.procedures.snapshot()

    @app.post("/api/procedures/matrix/preview")
    async def procedure_matrix_preview(body: DashboardMatrixRequest):
        host = app.state.host
        return host.procedures.matrix_preview(
            body.procedure(),
            host.radio,
            host.voice,
            host.campaign_plans,
            host.physical_campaigns,
            case_ids=body.case_ids,
            rerun_case_ordinals=body.rerun_case_ordinals,
        )

    @app.post("/api/procedures/if-03/restart/preview")
    async def preview_if03_restart(body: If03RestartChoice):
        return app.state.host.preview_if03_restart(**body.model_dump())

    @app.post("/api/procedures/if-03/restart", status_code=202)
    async def start_if03_restart(body: If03RestartStart):
        return await app.state.host.start_if03_restart(**body.model_dump())

    @app.post("/api/procedures/if-03/restart/{identifier}/recover", status_code=202)
    async def recover_if03_restart(identifier: control_v2.UUID):
        return await app.state.host.recover_if03_restart(identifier)

    @app.post("/api/procedures/clock/evaluate")
    async def evaluate_clock_evidence(request: Request):
        evidence = bytearray()
        async for chunk in request.stream():
            if len(evidence) + len(chunk) > clock_analysis.MAX_EVIDENCE_BYTES:
                raise HTTPException(status_code=413, detail="Clock evidence exceeds 1 MiB")
            evidence.extend(chunk)
        try:
            return clock_analysis.assess_json(bytes(evidence))
        except ValueError:
            raise HTTPException(
                status_code=422, detail="The JSON file does not match the TIME-02 evidence format"
            ) from None

    @app.post("/api/procedures/sec-02/evaluate-saved")
    async def evaluate_attended_sec02(
        request: Request,
        expected_bundle_sha256: str | None = Query(None, pattern=r"^[a-f0-9]{64}$"),
    ):
        headers = {"Cache-Control": "no-store"}
        content_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
        if content_type != "application/zip":
            raise HTTPException(415, "Upload the sealed SEC-02 ZIP", headers=headers)
        with SpooledTemporaryFile(max_size=1024 * 1024) as spool:
            upload = UploadFile(spool, size=0)
            size = 0
            async for chunk in request.stream():
                size += len(chunk)
                if size > sec02_attended.MAX_BUNDLE_BYTES:
                    raise HTTPException(413, "SEC-02 bundle exceeds 16 MiB", headers=headers)
                await upload.write(chunk)
            await upload.seek(0)
            raw = await upload.read(sec02_attended.MAX_BUNDLE_BYTES)
        host = app.state.host
        try:
            report = await host.campaign_exports.run(
                partial(
                    sec02_attended.review_bundle,
                    expected_bundle_sha256=expected_bundle_sha256,
                ),
                host.store.root,
                raw,
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc), headers=headers) from None
        content = json.dumps(report, sort_keys=True, separators=(",", ":")).encode()
        return Response(
            content,
            media_type="application/json",
            headers={**headers, "X-Content-SHA256": hashlib.sha256(content).hexdigest()},
        )

    @app.post("/api/procedures/sec-03/evaluate-saved")
    async def evaluate_saved_replay_window(request: Request):
        evidence = bytearray()
        async for chunk in request.stream():
            if len(evidence) + len(chunk) > replay_window_evidence.MAX_BUNDLE_BYTES:
                raise HTTPException(413, "SEC-03 evidence exceeds 16 MiB")
            evidence.extend(chunk)
        try:
            result = await app.state.host.campaign_exports.run(
                replay_window_evidence.assess_json, bytes(evidence)
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @app.post("/api/procedures/matrix", status_code=202)
    async def procedure_matrix_start(
        request: Request,
        body: DashboardMatrixRequest,
        expected_plan_sha256: str | None = Query(None, pattern=r"^[a-f0-9]{64}$"),
    ):
        managed_options = {}
        if getattr(request.state, "managed_local_action", None) == MEM01_CODEC_ACTION:
            exact = MatrixRequest(catalog_id="MEM-01", groups=["C3"])
            if (
                body.procedure() != exact
                or body.case_ids != list(MEM01_CODEC_CASE_IDS)
                or body.rerun_case_ordinals is not None
                or expected_plan_sha256 != MEM01_CODEC_PLAN_SHA256
            ):
                raise HTTPException(403, "Managed MEM-01 requires the exact codec-only C3 subset")
            managed_options["_hil_case_guard"] = request.state.require_hil_window
        elif catalog_id := getattr(request.state, "managed_local_matrix", None):
            if (
                body.catalog_id != catalog_id
                or body.groups != ["C1"]
                or set(body.roles) != {"A", "B"}
                or body.repetitions != 3
                or body.transports != ["native_usb"]
                or body.diagnostic_iterations != 1000
                or body.memory_window_ms != 30000
                or body.case_ids is not None
                or body.rerun_case_ordinals is not None
                or expected_plan_sha256 is None
            ):
                raise HTTPException(
                    403, f"Managed {catalog_id} requires the exact approved C1 matrix"
                )
            managed_options["_hil_case_guard"] = request.state.require_hil_window
        result = await app.state.host.start_procedure_matrix(
            body.procedure(),
            expected_plan_sha256=expected_plan_sha256,
            case_ids=body.case_ids,
            rerun_case_ordinals=body.rerun_case_ordinals,
            **managed_options,
        )
        started = getattr(request.state, "managed_started_path", None)
        if started and read_json(started).get("transaction") == request.state.managed_transaction:
            write_json(
                started,
                {"transaction": request.state.managed_transaction, "id": result["id"]},
            )
        return result

    @app.post("/api/procedures/serial/preview")
    async def preview_serial(body: SerialValidationRequest):
        return serial_plan(body)

    @app.post("/api/procedures/time-02/reset/{identity}/recover", status_code=202)
    async def recover_time02_reset(identity: control_v2.UUID, body: Time02ResetRecoveryRequest):
        return await app.state.host.start_time02_reset_recovery(
            identity, body.case_id, body.if01_run_id
        )

    @app.post("/api/procedures/serial", status_code=201)
    async def start_serial(body: SerialValidationRequest):
        return await app.state.host.start_serial(body)

    @app.post("/api/procedures/stop")
    async def stop_procedure(expected_run_id: control_v2.UUID | None = None):
        return await app.state.host.procedures.stop(expected_run_id=expected_run_id)

    @app.post("/api/experiments/{catalog_id}/preflight")
    async def experiment_preflight(catalog_id: str, body: PreflightRequest):
        return app.state.host.preflight(catalog_id, body.roles, body.workload)

    def require_procedure(identity):
        run = app.state.host.procedures.get(identity)
        if run is None:
            raise HTTPException(404, "Procedure run not found")
        return run

    @app.get("/api/procedures/runs/{identity}")
    async def procedure_detail(identity: str):
        run = require_procedure(identity)
        host = app.state.host
        comparison = run.get("model_comparison")
        if comparison and run.get("finished_at"):
            timing = await host.campaign_exports.run(model_timing_records, run, None, False)
            comparison = model_series.with_timing_evidence(
                comparison, (receipt for entries in timing.values() for receipt, _ in entries)
            )
        reset_case = next(
            (item for item in run["cases"] if item.get("group") == "C5"),
            None,
        ) if run["catalog_id"] == "TIME-02" else None
        return {
            **run,
            **({"model_comparison": comparison} if comparison is not None else {}),
            **(
                {"time02_reset_recovery_run_id": host.procedures.time02_recovery_run_id(
                    identity, reset_case["id"]
                )}
                if reset_case else {}
            ),
            "matches_current_profile": run.get("profile_sha256") == host.procedures.profile_sha256,
        }

    @app.get("/api/procedures/runs/{identity}/evidence")
    async def procedure_evidence(
        identity: str,
        after: int = Query(0, ge=0),
        limit: int = Query(100, ge=1, le=1000),
        case_id: str | None = None,
    ):
        run = require_procedure(identity)
        if case_id and not any(c["id"] == case_id for c in run["cases"]):
            raise HTTPException(404, "Procedure case not found")
        rows = app.state.host.procedures.evidence(identity, after, limit, case_id)
        return {"events": rows, "next_after": rows[-1]["id"] if rows else after}

    def reference_listening(run, case):
        host = app.state.host
        return local_reference_evidence.reference_listening(
            run, case, host.audio, resolve_reference=host.voice.reference
        )

    @app.get("/api/procedures/runs/{identity}/reference-listening")
    async def procedure_reference_listening(
        identity: str, case_id: str = Query(min_length=1, max_length=160)
    ):
        run = require_procedure(identity)
        require_finished(run)
        case = next((case for case in run["cases"] if case["id"] == case_id), None)
        if not case or run["catalog_id"] != "VOICE-01" or case["group"] != "C3":
            raise HTTPException(404, "VOICE-01 reference playback case not found")
        return await app.state.host.campaign_exports.run(reference_listening, run, case)

    def local_audio_case(run, case, *, include_files=False):
        host = app.state.host
        return local_voice_evidence.project(
            host.audio,
            run,
            case,
            evidence=host.procedures.all_evidence(run["id"], case_id=case["id"]),
            include_files=include_files,
        )

    @app.get("/api/procedures/runs/{identity}/audio-evidence")
    async def procedure_audio_evidence(
        identity: str, case_id: str = Query(min_length=1, max_length=160)
    ):
        run, case = find_saved_audio_case(identity, case_id)
        report, _ = await app.state.host.campaign_exports.run(local_audio_case, run, case)
        return report

    def find_saved_audio_case(identity, case_id):
        run = require_procedure(identity)
        require_finished(run)
        case = next((case for case in run["cases"] if case["id"] == case_id), None)
        if not case or run["catalog_id"] != "VOICE-01":
            raise HTTPException(404, "VOICE-01 audio case not found")
        return run, case

    @app.get("/api/procedures/runs/{identity}/instrument-evidence")
    async def saved_audio_instrument_evidence(
        identity: str, case_id: str = Query(min_length=1, max_length=160)
    ):
        run, case = find_saved_audio_case(identity, case_id)
        host = app.state.host

        def view():
            report, _ = local_audio_case(run, case)
            return {
                "targets": local_voice_trace_store.targets(report, host.audio),
                "receipts": [
                    receipt
                    for receipt, _ in local_voice_trace_store.records(
                        host.store.root, run, case, host.audio
                    )
                ],
            }

        return await host.campaign_exports.run(view)

    @app.post("/api/procedures/runs/{identity}/instrument-evidence", status_code=201)
    async def retain_audio_instrument_evidence(
        identity: str,
        request: Request,
        case_id: str = Query(min_length=1, max_length=160),
    ):
        run, case = find_saved_audio_case(identity, case_id)
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > local_voice_trace_store.MAX_UPLOAD_BYTES:
                raise HTTPException(413, "Voice instrument evidence exceeds its upload limit")
            raw.extend(chunk)
        host = app.state.host
        return await host.campaign_exports.run(
            local_voice_trace_store.save, host.store.root, run, case, host.audio, bytes(raw)
        )

    def voice_transfer_case(run, case):
        host = app.state.host
        identifier = case.get("voice_run_id")
        if not identifier:
            return ()
        group = case["group"]
        rows = host.procedures.all_evidence(run["id"], case_id=case["id"])
        matches = [
            row["document"]
            for row in rows
            if (
                group == "C1"
                and row["document"].get("voice_run_id") == identifier
                and "comparison_runs" in row["document"]
            )
            or (
                group == "C2"
                and (row["document"].get("voice_microphone_review") or {}).get("voice_run_id")
                == identifier
            )
        ]
        attachment = {
            "procedure_id": run["id"],
            "case_id": case["id"],
            "voice_run_id": identifier,
        }
        try:
            if len(matches) != 1:
                raise ValueError("The procedure ledger does not contain one exact voice child")
            view = host.voice.inspect(identifier)
            record = view["record"]
            request = record["request"]
            if (
                record["id"] != identifier
                or request["direction"] != case["direction"]
                or request["security"] != "aes128_gcm"
                or record["sample_count"] != case["sample_count"]
            ):
                raise ValueError("The reviewed voice child differs from its saved procedure case")
            if group == "C1" and (
                request["source"] != "reference"
                or request["reference_id"] != case["reference_id"]
                or (record.get("reference") or {}).get("id") != case["reference_id"]
                or record["physical_bindings"] != run["physical_bindings"]
                or matches[0]["radio_run_id"] != record["radio_run_id"]
                or matches[0]["comparison_runs"] != record["comparisons"]
            ):
                raise ValueError("The reference or its bound transfers differ from the case")
            if group == "C2":
                if request["source"] != "microphone" or case["saved_voice_id"] != identifier:
                    raise ValueError("The attached microphone voice child differs from the case")
                actual_ids = [
                    record["radio_run_id"],
                    *(
                        record["comparisons"][basis]["radio_run_id"]
                        for basis in ("equal_encoded_bytes", "standard_64_bytes")
                    ),
                ]
                report = matches[0]["voice_microphone_review"]
                if actual_ids != report["radio_run_ids"] or actual_ids != case["run_ids"]:
                    raise ValueError("The microphone transfer or comparison differs from the case")
            report = voice_matrix.summarize(view, radio=host.radio, audio=host.audio)
            listening, reason = voice_matrix.verified_listening(host.voice, view)
            attachment.update(
                availability="available",
                measurements=report,
                receiver_listening={"observation": listening, "reason": reason},
                stage_memory=verify_stage_memory(record),
            )
        except (KeyError, OSError, RuntimeError, TypeError, ValueError):
            attachment.update(
                availability="unavailable",
                reason="The linked voice, comparison or listening evidence could not be verified",
            )
        require_public_metadata(attachment)
        return (("voice-transfer.json", json.dumps(attachment, indent=2).encode()),)

    def find_rf_controlled_case(identity, case_id):
        run = require_procedure(identity)
        require_finished(run)
        case = next((row for row in run["cases"] if row["id"] == case_id), None)
        if not case or not rf_controlled_evidence.supports_case(run, case):
            raise HTTPException(404, "RF-01 through RF-04 C3 baseline case not found")
        return run, case

    @app.get("/api/procedures/runs/{identity}/rf-controlled-evidence")
    async def rf_controlled_record(
        identity: str, case_id: str = Query(min_length=1, max_length=160)
    ):
        run, case = find_rf_controlled_case(identity, case_id)
        host = app.state.host
        return await host.campaign_exports.run(
            rf_controlled_evidence.view, host.store.root, run, case
        )

    @app.post("/api/procedures/runs/{identity}/rf-controlled-evidence", status_code=201)
    async def retain_rf_controlled_record(
        identity: str,
        body: rf_controlled_evidence.Declaration,
        case_id: str = Query(min_length=1, max_length=160),
    ):
        run, case = find_rf_controlled_case(identity, case_id)
        host = app.state.host
        rerun = require_procedure(body.rerun_id) if body.rerun_id else None
        return await host.campaign_exports.run(
            rf_controlled_evidence.save,
            host.store.root,
            run,
            case,
            body,
            rerun,
            host.procedures.evidence,
        )

    async def read_model_timing_upload(request: Request):
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > model_timing_evidence.MAX_UPLOAD_BYTES:
                raise HTTPException(413, "Frame timing evidence exceeds the upload limit")
            body.extend(chunk)
        return bytes(body)

    @app.post("/api/procedures/model-timing/declarations", status_code=201)
    async def model_timing_declaration(request: Request):
        raw = await read_model_timing_upload(request)
        host = app.state.host
        return await host.campaign_exports.run(model_timing_evidence.declare, host.store.root, raw)

    def model_timing_case(run, case_id):
        case = next((row for row in run["cases"] if row["id"] == case_id), None)
        if run["catalog_id"] != "MODEL-01" or not case or case["group"] != "C2":
            raise HTTPException(404, "MODEL-01 C2 frame case not found")
        return case

    def model_timing_records(run, case_id, include_raw):
        if run["catalog_id"] != "MODEL-01":
            return {}
        host = app.state.host
        return {
            case["id"]: list(
                model_timing_evidence.records(
                    host.store.root, run, case, host.radio, include_raw=include_raw
                )
            )
            for case in run["cases"]
            if case["group"] == "C2" and (case_id is None or case["id"] == case_id)
        }

    def model_host_timing_view(run, case):
        from .model_host_timing_assessment import saved_host_timing_view
        from .model_host_timing_store import HostTimingStore

        host = app.state.host
        return saved_host_timing_view(
            run,
            case,
            radio=host.radio,
            store=HostTimingStore(host.store.root),
            provider=app.state.model_host_timing_provider,
            lab_trials=host.lab_trials,
            evidence=host.procedures.all_evidence(run["id"], case_id=case["id"]),
        )

    @app.get("/api/procedures/runs/{identity}/model-timing-evidence")
    async def model_timing_view(identity: str, case_id: str = Query(min_length=1, max_length=160)):
        run = require_procedure(identity)
        require_finished(run)
        case = next((row for row in run["cases"] if row["id"] == case_id), None)
        if run["catalog_id"] == "MODEL-01" and case and case.get("driver") == "model_message":
            return await app.state.host.campaign_exports.run(model_host_timing_view, run, case)
        case = model_timing_case(run, case_id)
        host = app.state.host

        def review():
            records = model_timing_records(run, case_id, False)
            return {
                "targets": model_timing_evidence.targets(run, case, host.radio),
                "receipts": [receipt for receipt, _ in records[case_id]],
            }

        return await host.campaign_exports.run(review)

    @app.post("/api/procedures/runs/{identity}/model-timing-evidence", status_code=201)
    async def model_timing_attach(
        identity: str, request: Request, case_id: str = Query(min_length=1, max_length=160)
    ):
        run = require_procedure(identity)
        require_finished(run)
        case = model_timing_case(run, case_id)
        raw = await read_model_timing_upload(request)
        host = app.state.host
        return await host.campaign_exports.run(
            model_timing_evidence.attach, host.store.root, run, case, host.radio, raw
        )

    def saved_sec02_review(run, case):
        from .sec02_saved_rejection import assess_case

        host = app.state.host
        service = host.procedures
        saved = {}
        if len(case.get("trial_ids", [])) == 1:
            trial_id = case["trial_ids"][0]
            rows = list(islice(service.all_evidence(run["id"], case_id=case["id"]), 64))
            links = [
                row["document"]
                for row in rows
                if isinstance(row["document"], dict) and row["document"].get("trial_id")
            ]
            if len(rows) < 64 and len(links) == 1 and links[0]["trial_id"] == trial_id:
                children = links[0].get("children")
                if isinstance(children, dict) and set(children) == {"before", "fault", "after"}:
                    for identifier in children.values():
                        if not isinstance(identifier, str):
                            break
                        try:
                            if str(UUID(identifier)) != identifier:
                                break
                            saved[identifier] = host.radio.export(identifier)
                        except (KeyError, OSError, ValueError):
                            break
        report = assess_case(service.bundle(run, case["id"]), saved)
        # The final ZIP includes this report. Pin its original procedure and
        # ledger members instead of the intermediate wrapper or its manifest.
        report.pop("procedure_archive_sha256", None)
        report.pop("procedure_manifest_sha256", None)
        for item in report["archives"].values():
            item.pop("archive_sha256", None)
        require_public_metadata(report)
        return report

    @app.get("/api/procedures/runs/{identity}/sec02-saved-rejection")
    async def sec02_saved_rejection_view(
        identity: str, case_id: str = Query(min_length=1, max_length=160)
    ):
        run = require_procedure(identity)
        require_finished(run)
        case = next((row for row in run["cases"] if row["id"] == case_id), None)
        if (
            run["catalog_id"] != "SEC-02"
            or not case
            or case.get("group") not in ("C1", "C2")
            or case.get("status") != "completed"
        ):
            raise HTTPException(404, "Completed SEC-02 case not found")
        return await app.state.host.campaign_exports.run(saved_sec02_review, run, case)

    def bundle_procedure(
        run, case_id, include_instrument_trace, include_voice03_raw, include_model_timing_trace
    ):
        host = app.state.host
        service = host.procedures
        model_timings = model_timing_records(run, case_id, include_model_timing_trace)
        model_overlay = None
        if case_id is None and (comparison := run.get("model_comparison")) and model_timings:
            model_overlay = model_series.with_timing_evidence(
                comparison,
                (receipt for entries in model_timings.values() for receipt, _ in entries),
            )
        listening = {
            case["id"]: reference_listening(run, case)
            for case in run["cases"]
            if run["catalog_id"] == "VOICE-01"
            and case["group"] == "C3"
            and (case_id is None or case["id"] == case_id)
        }

        def artifacts(case):
            if entries := model_timings.get(case["id"]):
                assets = []
                for ordinal, (receipt, traces) in enumerate(entries, 1):
                    require_public_metadata(receipt)
                    prefix = f"model-timing/{ordinal:02d}/"
                    assets.append((prefix + "receipt.json", json.dumps(receipt, indent=2).encode()))
                    assets.extend((prefix + name, data) for name, data in traces.items())
                return assets
            if (
                case_id is not None
                and run["catalog_id"] == "MODEL-01"
                and case.get("driver") == "model_message"
            ):
                report = model_host_timing_view(run, case)
                require_public_metadata(report)
                return (("host-timing-comparison.json", json.dumps(report, indent=2).encode()),)
            if rf_controlled_evidence.supports_case(run, case):
                report = rf_controlled_evidence.view(host.store.root, run, case)
                return (("rf-controlled-evidence.json", json.dumps(report, indent=2).encode()),)
            if run["catalog_id"] == "VOICE-02":
                return voice_transfer_case(run, case)
            if (
                run["catalog_id"] == "TIME-02"
                and case_id is not None
                and case["group"] == "C2"
            ):
                from .time02_supervisor import loaded_case_exports

                return loaded_case_exports(service.db, run, case)
            if (
                run["catalog_id"] == "TIME-02"
                and case_id is not None
                and case["group"] in {"C3", "C4", "C5"}
            ):
                from .time02_supervisor import expiry_case_exports

                return expiry_case_exports(service.db, run, case)
            if run["catalog_id"] == "VOICE-03":
                return sustained_voice.case_exports(
                    run, case, host, selected=case_id is not None, include_raw=include_voice03_raw
                )
            if run["catalog_id"] == "SEC-01" and case_id is not None:
                return content_series.case_exports(run, case, host)
            if (
                run["catalog_id"] == "SEC-02"
                and case_id is not None
                and case.get("group") in ("C1", "C2")
                and case.get("status") == "completed"
            ):
                report = saved_sec02_review(run, case)
                return (("sec02-saved-rejection.json", json.dumps(report, indent=2).encode()),)
            if (
                run["catalog_id"] == "PKT-03"
                and case_id is not None
                and "retry_budget" in case
            ):
                return fault_matrices.retry_case_exports(
                    run,
                    case,
                    service.all_evidence(run["id"], case_id=case["id"]),
                    host.radio,
                    host.lab_trials,
                )
            archives_supported = (
                run["catalog_id"] in ("IF-02", "TIME-01")
                or (run["catalog_id"] == "PKT-01" and case["group"] in ("C1", "C2"))
                or (
                    run["catalog_id"] == "PKT-02"
                    and procedure_radio_archives.supports_numbered_packet_archive(case)
                )
            )
            if archives_supported and case_id is not None:
                return procedure_radio_archives.case_archives(
                    run,
                    case,
                    service.all_evidence(run["id"], case_id=case["id"]),
                    host.radio,
                )
            if run["catalog_id"] == "VOICE-01" and case.get("group") in ("C1", "C2", "C3", "C4"):
                report, files = local_audio_case(run, case, include_files=True)
                require_public_metadata(report)
                report_bytes = json.dumps(report, indent=2).encode()
                assets = [("audio-evidence.json", report_bytes), *files.items()]
                for receipt, traces in local_voice_trace_store.records(
                    host.store.root, run, case, host.audio, include_raw=include_instrument_trace
                ):
                    prefix = f"instrument/{receipt['evidence_id']}/"
                    assets.append((prefix + "receipt.json", json.dumps(receipt, indent=2).encode()))
                    assets.extend((prefix + name, data) for name, data in traces.items())
                return assets
            return ()

        return service.bundle(
            run,
            case_id,
            reference_listening=listening,
            case_artifacts=artifacts,
            model_comparison=model_overlay,
        )

    @app.get("/api/procedures/runs/{identity}/export/{format}")
    async def procedure_export(
        identity: str,
        format: str,
        case_id: str | None = Query(None, min_length=1, max_length=160),
        include_instrument_trace: bool = False,
        include_voice03_raw: bool = False,
        include_model_timing_trace: bool = False,
    ):
        run = require_procedure(identity)
        require_finished(run)
        service = app.state.host.procedures
        if include_instrument_trace and (
            format != "zip" or case_id is None or run["catalog_id"] != "VOICE-01"
        ):
            raise HTTPException(400, "Private trace export requires one VOICE-01 case ZIP")
        if include_voice03_raw and (
            format != "zip" or case_id is None or run["catalog_id"] != "VOICE-03"
        ):
            raise HTTPException(400, "Raw fixed-source export requires one VOICE-03 case ZIP")
        if include_model_timing_trace:
            if format != "zip" or case_id is None or run["catalog_id"] != "MODEL-01":
                raise HTTPException(
                    400, "Raw frame timing export requires one MODEL-01 C2 case ZIP"
                )
            model_timing_case(run, case_id)
        if case_id is not None:
            if format not in ("jsonl", "zip"):
                raise HTTPException(400, "Case exports use zip or jsonl")
            if not any(case["id"] == case_id for case in run["cases"]):
                raise HTTPException(404, "Procedure case not found")
        if format == "jsonl":
            return StreamingResponse(
                (
                    (json.dumps(row) + "\n").encode()
                    for row in service.all_evidence(identity, case_id=case_id)
                ),
                media_type="application/x-ndjson",
            )
        if format == "json":
            content, media = json.dumps(run, indent=2), "application/json"
        elif format == "csv":
            content, media = service.csv(run), "text/csv"
        elif format == "zip":
            content = await app.state.host.campaign_exports.run(
                bundle_procedure,
                run,
                case_id,
                include_instrument_trace,
                include_voice03_raw,
                include_model_timing_trace,
            )
            media = "application/zip"
        else:
            raise HTTPException(404, "Use json, csv, jsonl or zip")
        filename = f"{identity}-{run['catalog_id']}"
        if case_id:
            filename += f"-{quote(case_id, safe='')}"
        return Response(
            content,
            media_type=media,
            headers={
                "Content-Disposition": f'attachment; filename="{filename}.{format}"',
                **(
                    {"X-Content-SHA256": hashlib.sha256(content).hexdigest()}
                    if format == "zip"
                    else {}
                ),
            },
        )

    @app.post("/api/v2/stop")
    async def stop_v2():
        return await app.state.host.procedures.stop()

    def require_v2_run(identity):
        record = app.state.host.records.run(identity)
        if record is None:
            raise HTTPException(404, "V2 run not found")
        return record

    def require_v2_campaign(identity):
        record = app.state.host.records.campaign(identity)
        if record is None:
            raise HTTPException(404, "V2 campaign not found")
        return record

    def require_finished(record):
        if record and record.get("model_host_timing_finalization") == "pending":
            raise HTTPException(409, "MODEL-01 host timing assessment is still finalizing")
        if not record.get("finished_at") or record["status"] in (
            "preparing",
            "running",
            "paused",
            "stopping",
        ):
            raise HTTPException(409, "Stop or finish before exporting")

    @app.get("/api/v2/runs/{run_id}")
    async def v2_run_detail(run_id: str):
        return require_v2_run(run_id)

    @app.get("/api/v2/runs/{run_id}/events")
    async def v2_run_events(
        run_id: str, after: int = Query(0, ge=0), limit: int = Query(500, ge=1, le=1000)
    ):
        require_v2_run(run_id)
        rows = app.state.host.records.events(run_id, after=after, limit=limit)
        return {"events": rows, "next_after": rows[-1]["id"] if rows else after}

    @app.get("/api/v2/runs/{run_id}/artifacts/{digest}")
    async def v2_artifact(run_id: str, digest: str):
        run = require_v2_run(run_id)
        artifact = next((a for a in run["artifacts"] if a["sha256"] == digest), None)
        if artifact is None:
            raise HTTPException(404, "Artifact not found")
        content = (app.state.host.store.root / artifact["relative_path"]).read_bytes()
        import hashlib

        if hashlib.sha256(content).hexdigest() != digest:
            raise HTTPException(409, "Artifact failed integrity verification")
        return Response(content, media_type="application/octet-stream")

    @app.get("/api/v2/runs/{run_id}/export/{format}")
    async def v2_run_export(run_id: str, format: str):
        run = require_v2_run(run_id)
        require_finished(run)
        records = app.state.host.records
        if format == "json":
            content, media = json.dumps(run, indent=2), "application/json"
        elif format == "csv":
            content, media = run_csv(run), "text/csv"
        elif format == "jsonl":
            return StreamingResponse(
                ((json.dumps(row) + "\n").encode() for row in event_rows(records, run_id)),
                media_type="application/x-ndjson",
            )
        elif format == "zip":
            content, media = evidence_zip(records, [run]), "application/zip"
        else:
            raise HTTPException(404, "Use json, csv, jsonl or zip")
        return Response(
            content,
            media_type=media,
            headers={"Content-Disposition": f'attachment; filename="{run_id}.{format}"'},
        )

    @app.post("/api/v2/comparisons")
    async def v2_comparison(body: ComparisonRequest):
        return compare_runs([require_v2_run(identity) for identity in body.run_ids])

    @app.get("/api/v2/campaigns/{campaign_id}")
    async def v2_campaign_detail(campaign_id: str):
        record = require_v2_campaign(campaign_id)
        return {**record, "summary": v2_campaign_summary(record, app.state.host.records)}

    @app.get("/api/v2/campaigns/{campaign_id}/export/zip")
    async def v2_campaign_export(campaign_id: str):
        record = require_v2_campaign(campaign_id)
        require_finished(record)
        runs = [require_v2_run(c["run_id"]) for c in record["cases"] if c["run_id"]]
        return Response(
            evidence_zip(app.state.host.records, runs, record),
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{campaign_id}-v2.zip"'},
        )

    @app.post("/api/bench/mode")
    @app.post("/api/nodes/connection")
    @app.post("/api/v2/runs")
    @app.post("/api/v2/campaigns")
    @app.post("/api/v2/campaigns/preview")
    @app.post("/api/v2/campaigns/{identity}/rerun")
    @app.post("/api/v2/campaigns/{identity}/pause")
    @app.post("/api/procedures/integration")
    @app.post("/api/procedures/integration/preview")
    @app.post("/api/campaigns")
    @app.post("/api/campaigns/preview")
    @app.post("/api/campaigns/{identity}/rerun")
    @app.post("/api/campaigns/{identity}/pause")
    async def removed_execution():
        raise HTTPException(
            410,
            "Simulated execution was removed. Connect physical nodes individually. "
            "RF/campaign execution requires a physical adapter and supporting firmware.",
        )

    @app.post("/api/nodes/{role}/connection")
    async def node_connection(role: Literal["A", "B"], body: HardwareConnectionRequest):
        return await app.state.host.connect_node(role, body.port)

    @app.get("/api/ports")
    async def ports():
        found = await asyncio.to_thread(discover_ports)
        return {
            "ports": found,
            "hardware_connection_supported": True,
            "reason": "Requires matching v2 diagnostic firmware",
        }

    @app.post("/api/runs", status_code=201)
    async def start(spec: PhysicalRunRequest):
        return await app.state.host.start(spec)

    @app.post("/api/runs/stop")
    async def stop():
        return await app.state.host.stop()

    def require_run(run_id: str) -> dict:
        run = app.state.host.store.run(run_id)
        if run is None:
            raise HTTPException(404, "Run not found")
        return run

    @app.post("/api/analysis/compare")
    async def comparison(body: ComparisonRequest):
        return compare([require_run(run_id) for run_id in body.run_ids])

    def require_campaign(campaign_id: str) -> dict:
        campaign = app.state.host.store.campaign(campaign_id)
        if campaign is None:
            raise HTTPException(404, "Campaign not found")
        return campaign

    def campaign_runs(campaign: dict) -> list[dict]:
        return [require_run(case["run_id"]) for case in campaign["cases"] if case["run_id"]]

    @app.get("/api/campaigns/{campaign_id}")
    async def campaign_detail(campaign_id: str):
        campaign = require_campaign(campaign_id)
        runs = campaign_runs(campaign)
        return {**campaign, "runs": runs, "summary": campaign_summary(campaign, runs)}

    @app.get("/api/campaigns/{campaign_id}/export/{format}")
    async def campaign_export(campaign_id: str, format: str):
        campaign = require_campaign(campaign_id)
        if campaign["status"] in ("running", "paused", "stopping"):
            raise HTTPException(409, "Stop or finish the campaign before exporting")
        runs = campaign_runs(campaign)
        if format == "json":
            content = json.dumps(
                {"campaign": campaign, "runs": runs, "summary": campaign_summary(campaign, runs)},
                indent=2,
            )
            media = "application/json"
        elif format == "csv":
            content, media = campaign_csv(campaign, runs), "text/csv"
        elif format == "zip":
            content = evidence_bundle(
                campaign,
                runs,
                {run["id"]: app.state.host.store.events(run["id"]) for run in runs},
                catalog(),
            )
            media = "application/zip"
        else:
            raise HTTPException(404, "Use json, csv, or zip")
        return Response(
            content,
            media_type=media,
            headers={
                "Content-Disposition": f'attachment; filename="campaign-{campaign_id}.{format}"'
            },
        )

    @app.get("/api/runs/{run_id}")
    async def run_detail(run_id: str):
        return require_run(run_id)

    @app.get("/api/runs/{run_id}/export/{format}")
    async def export(run_id: str, format: str):
        run = require_run(run_id)
        if format == "json":
            content, media = json.dumps(run, indent=2), "application/json"
        elif format == "jsonl":
            content = "".join(json.dumps(row) + "\n" for row in app.state.host.store.events(run_id))
            media = "application/x-ndjson"
        elif format == "csv":
            output = io.StringIO(newline="")
            flat = {
                "run_id": run_id,
                "mode": run["mode"],
                "status": run["status"],
                "created_at": run["created_at"],
                "spec_json": json.dumps(run["spec"]),
                **run["metrics"],
            }
            writer = csv.DictWriter(output, fieldnames=list(flat))
            writer.writeheader()
            writer.writerow(flat)
            content, media = output.getvalue(), "text/csv"
        else:
            raise HTTPException(404, "Use json, jsonl, or csv")
        return Response(
            content,
            media_type=media,
            headers={"Content-Disposition": f'attachment; filename="{run_id}.{format}"'},
        )

    @app.post("/api/audio/references", status_code=201)
    async def upload_reference(request: Request, name: str = "reference.wav"):
        if len(name) > 128:
            raise HTTPException(400, "Filename must be at most 128 characters")
        chunks = bytearray()
        async for chunk in request.stream():
            chunks.extend(chunk)
            if len(chunks) > MAX_UPLOAD_BYTES:
                raise HTTPException(413, "WAV upload exceeds 1 MiB")
        reference = inspect_wav(bytes(chunks), name)
        host = app.state.host
        save_wav(host.store.root, reference, bytes(chunks))
        host.store.save_reference(reference)
        return reference

    @app.get("/api/audio/references/{reference_id}/wav")
    async def reference_wav(reference_id: str):
        reference = next(
            (item for item in app.state.host.store.references() if item["id"] == reference_id), None
        )
        if reference is None:
            raise HTTPException(404, "Reference not found")
        return FileResponse(
            app.state.host.store.root / "audio" / f"{reference_id}.wav", media_type="audio/wav"
        )

    @app.websocket("/api/live")
    async def live(websocket: WebSocket):
        if not local_origin(websocket.headers.get("origin"), websocket.url.port):
            await websocket.close(code=1008)
            return
        await websocket.accept()
        try:
            while True:
                await websocket.send_json(app.state.host.snapshot())
                await asyncio.sleep(0.3)
        except (WebSocketDisconnect, OSError):
            pass

    dist = frontend_dir or TESTBED_ROOT / "frontend" / "dist"
    if dist.is_dir():
        app.mount("/", StaticFiles(directory=dist, html=True), name="dashboard")
    else:

        @app.get("/")
        async def build_instructions():
            return {
                "message": "Build the dashboard: cd frontend && npm install && npm run build",
                "api": "/docs",
            }

    return app
