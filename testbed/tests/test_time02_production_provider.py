"""The installed provider over two isolated main-node serial controllers."""

import asyncio
import ctypes as C
import json
import subprocess
from hashlib import sha256
from itertools import product
from time import monotonic_ns

import pytest
from test_artifact_transfers import finished
from test_fixed_source_rf_native import Producer
from test_node_audio_host import AutoAudio
from test_node_control_native import NativeNode, NativeSerial, Platform, build_native_library
from test_node_control_native import native_library as native_library
from test_voice_runs import ContinuousVoicePair, ContinuousVoiceSerial, _selection, wire_clock
from time02_scope import restore_time02_scope as restore_time02_scope

from lora_testbed import audio_contract_v2, voice_study
from lora_testbed.esp32_clock_provider import ESP32ClockProvider
from lora_testbed.host import Host
from lora_testbed.integration_matrices import MatrixRequest
from lora_testbed.time02_clock_bootstrap_v1 import schema_digest as bootstrap_digest
from lora_testbed.time02_clock_describe_v1 import schema_digest as describe_digest
from lora_testbed.time02_clock_load_v1 import PROFILE as PROCESSING_PROFILE
from lora_testbed.time02_clock_load_v1 import profile_digest, review_profile
from lora_testbed.time02_clock_load_v1 import schema_digest as load_digest
from lora_testbed.time02_owned_clock_v1 import schema_digest as clock_digest
from lora_testbed.time02_supervisor import case_sha256, loaded_case_exports
from lora_testbed.v2 import MAX_LINE_BYTES, Health, Hello, Reply
from lora_testbed.voice04_clock_owner import reviewed_case

_OWNED = C.CFUNCTYPE(C.c_bool, C.c_void_p, C.c_void_p)
_PROVISION = C.CFUNCTYPE(C.c_void_p, _OWNED, C.c_void_p)
_PRESET = sha256(b"isolated provider pin preset").hexdigest()


class _Provider(C.Structure):
    _fields_ = [
        ("controller", _PROVISION),
        ("clock_sha256", C.c_char_p),
        ("bootstrap_sha256", C.c_char_p),
        ("preset_sha256", C.c_char_p),
        ("describe_sha256", C.c_char_p),
        ("input_gpio", C.c_uint),
        ("source_gpio", C.c_uint),
        ("tolerance_us", C.c_uint),
    ]


@pytest.fixture
def production_ports(tmp_path_factory, monkeypatch):
    # Simulated rising edges enter the real clock core on independent clocks.
    # Provisioning, capability advertisement and all wire operations use node_control.
    monkeypatch.setattr(
        wire_clock,
        "HARNESS",
        wire_clock.HARNESS
        + r"""
        API void set_clock(int64_t now, bool edge) {
            local = now;
            if (edge && input) clock_capture_record(input, local);
        }
        API clock_control *production_controller(
            bool (*is_owner)(void *, const clock_control_scope *), void *context)
        {
            ctrl.port.owned = is_owner;
            ctrl.port.context = context;
            ctrl.port.method = CLOCK_EDGE_ISR_TIMESTAMP;
            return &ctrl;
        }
        """,
    )
    ports = {role: wire_clock.library.__wrapped__(tmp_path_factory) for role in "AB"}
    for role, port in ports.items():
        port.reset_wire(int(role == "B"))
        port.set_clock.argtypes = [C.c_int64, C.c_bool]
    return ports


class _ProductionSerial(ContinuousVoiceSerial):
    def __init__(self, pair, role):
        super().__init__(pair, role)
        self._provider = _Provider(
            C.cast(pair.ports[role].production_controller, _PROVISION),
            clock_digest().encode(),
            bootstrap_digest().encode(),
            _PRESET.encode(),
            describe_digest().encode(),
            15,
            16,
            100,
        )
        install = pair.lib.node_control_install_clock
        install.argtypes = [C.c_void_p, C.POINTER(_Provider)]
        install.restype = C.c_bool
        assert install(self.core.node, C.byref(self._provider))

    def _pump(self):
        self.pair.tick()
        NativeSerial._pump(self)


class _ProductionPair(ContinuousVoicePair):
    async def connect(self):
        for role in "AB":
            serial = _ProductionSerial(self, role)
            self.serials[role] = serial
            node = self.host.physical[role]
            node.opener = lambda _, current=serial: current
            await node.connect("isolated-production-clock-" + role)


class _ProcessingPair(_ProductionPair):
    def __init__(self, host, lib, ports):
        super().__init__(host, lib, ports)
        self._real_tick_ns = monotonic_ns()

    def tick(self):
        # Native CPU and serial share a desktop process. Limit a fixture thread
        # deschedule to 10 ms of device-local clock progress, as independent clock
        # and execution scheduling on the target are tested separately.
        current = monotonic_ns()
        self.origin += max(0, current - self._real_tick_ns - 10_000_000)
        self._real_tick_ns = current
        super().tick()


def _reviewed_installation(directory, host, case, *, loaded=False):
    nodes = {}
    for role, node in host.physical.items():
        identity = node.identity
        nodes[role] = {
            "device_id": identity.device_id,
            "firmware_build_id": identity.firmware_build_id,
            "board_manifest_hash": identity.board_manifest_hash,
            "preset_sha256": _PRESET,
            "input_gpio": 15,
            "source_gpio": 16,
        }

    def source(name):
        raw = ("Original isolated software observation, " + name).encode()
        (directory / name).write_bytes(raw)
        return {"path": name, "sha256": sha256(raw).hexdigest()}

    load = None
    if loaded:
        raw = json.dumps(review_profile(), indent=2).encode() + b"\n"
        (directory / "load.json").write_bytes(raw)
        load = {"path": "load.json", "sha256": sha256(raw).hexdigest()}
    path = directory / "review.json"
    path.write_text(
        json.dumps(
            {
                "format": "esp32_reviewed_clock_installation_v1",
                "reviews": [
                    {
                        "case_sha256": case_sha256(case),
                        "nodes": nodes,
                        "wiring": source("wiring.bin"),
                        "instrument": source("instrument.bin"),
                        "load": load,
                        "skew_us": 8,
                        "drift_ppm": 100,
                        "pulse_interval_tolerance_us": 100,
                    }
                ],
            }
        )
    )
    return path


@pytest.mark.parametrize("direction", ["A_TO_B", "B_TO_A"])
def test_production_provider_voice_activates_through_original_serial_receipts(
    native_library,
    production_ports,
    tmp_path,
    direction,
):
    async def scenario():
        host = Host(tmp_path)
        pair = _ProductionPair(host, native_library, production_ports)
        bridge = None
        try:
            await pair.connect()
            selection = _selection(host, direction)
            assert host.voice_study_preflight(selection)["clock_acquisition"]["status"] == (
                "unavailable"
            )
            request, binding = voice_study.prepare_case(selection)
            case = reviewed_case(binding, request)
            install = _reviewed_installation(tmp_path, host, case)
            provider = ESP32ClockProvider(
                host.adapter,
                host.radio,
                install,
                bootstrap_schema_sha256=bootstrap_digest(),
                clock_schema_sha256=clock_digest(),
            )
            host.voice.mount_voice04_clock(provider)
            ready = host.voice_study_preflight(selection)["clock_acquisition"]
            assert ready["status"] == "ready", ready
            bridge = asyncio.create_task(pair.bridge())
            started = await host.start_voice_study_case(selection)
            record = await asyncio.wait_for(finished(host.voice, started["id"]), 30)
            assert record["status"] == "completed", record["error"]
            assert all(port.port_flags() & 3 == 0 for port in production_ports.values())
            for role, serial in pair.serials.items():
                history = serial.history
                assert history.index("session.open") < history.index("clock.prepare")
                assert history.index("clock.prepare") < history.index("clock.arm")
                assert history.index("clock.arm") < history.index("clock.receipt")
                assert history.index("clock.stop") < history.index("session.close")
                if role == "A":
                    assert history.index("clock.peer") < history.index("clock.emit")
            receipt = record["voice04_clock"]
            assert receipt["voice04_activation_chain_version"] == 1
            review_request = voice_study.StudyReview(
                study=selection.study,
                plan_sha256=selection.plan_sha256,
                runs=[voice_study.CaseRun(case_id=selection.case_id, run_id=record["id"])],
            )

            def latency():
                review = voice_study.review(review_request, host.voice)
                [row] = [row for row in review["cases"] if row.get("run_id") == record["id"]]
                return row["one_way_latency"]

            result = latency()
            assert result["valid"], result
            assert result["value_us"] > 0
            handoff = result["evidence"]["handoff_review"]
            assert handoff["firmware_semantics"] == "activation_receipts_verified"
            assert handoff["transition_count"] >= 2
            assert set(item["role"] for item in handoff["transitions"]) == {"A", "B"}
            assert (
                handoff["install_acknowledgements_sha256"]
                == receipt["install_acknowledgements_sha256"]
            )
            db = host.voice.store.db
            key = receipt["calibration_id"]
            update = "UPDATE time02_install_acknowledgements SET receipt=? WHERE calibration_id=?"
            [original] = db.execute(
                "SELECT receipt FROM time02_install_acknowledgements WHERE calibration_id=?",
                (key,),
            ).fetchone()
            with db:
                db.execute(update, (b"{}", key))
            try:
                altered = latency()
                assert not altered["valid"] and altered["value_us"] is None
            finally:
                with db:
                    db.execute(update, (original, key))
        finally:
            if bridge is not None:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())


@pytest.fixture
def native_with_processing_load(tmp_path, monkeypatch, request):
    run = subprocess.run

    def compile_with_load(arguments, *args, **kwargs):
        source = next(
            (item for item in arguments if str(item).endswith("/control/node_control.c")),
            None,
        )
        if source and "-shared" in arguments:
            load = str(source).replace("/control/node_control.c", "/timing/clock_load.c")
            probe = tmp_path / "native_control_probe.c"
            probe.write_text(
                '#include "control/node_control.c"\n'
                """
                void native_large_control_counters(node_control *n) {
                    n->rx_records = UINT32_MAX;
                    n->oversized = UINT32_MAX;
                    n->rejected_json = UINT32_MAX;
                    n->rejected_envelope = UINT32_MAX;
                    n->backpressure = UINT32_MAX;
                    n->reply_drops = UINT32_MAX;
                    n->telemetry_drops = UINT32_MAX;
                }
                """
            )
            arguments = [str(probe) if i == source else i for i in arguments] + [load]
        return run(arguments, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(subprocess, "run", compile_with_load)
        flags = ["-DLORALAB_CLOCK_LOAD_ENABLED=1"]
        if getattr(request, "param", False):
            flags += [
                "-DCONFIG_LORALAB_BOARD_HOMAR_C5=1",
                "-DCONFIG_LORALAB_LAB_PRODUCERS=1",
            ]
        return build_native_library(tmp_path, *flags)


@pytest.mark.parametrize("direction,repetition", list(product(("A_TO_B", "B_TO_A"), (1, 2, 3))))
def test_loaded_c2_uses_one_owned_session_and_original_processing_progress(
    native_with_processing_load,
    production_ports,
    tmp_path,
    direction,
    repetition,
):
    async def scenario():
        host = Host(tmp_path)
        pair = _ProcessingPair(host, native_with_processing_load, production_ports)
        bridge = None
        try:
            await pair.connect()
            matrix = MatrixRequest(
                catalog_id="TIME-02",
                groups=["C2"],
                directions=[direction],
                repetitions=repetition,
                time02_load_condition={
                    "kind": "processing",
                    "profile_id": PROCESSING_PROFILE,
                    "profile_sha256": profile_digest(),
                },
            )
            [case] = [
                row
                for row in host.procedures.matrix_preview(matrix, host.radio)["cases"]
                if row["repetition"] == repetition
            ]
            assert not case["ready"]
            install = _reviewed_installation(tmp_path, host, case, loaded=True)
            provider = ESP32ClockProvider(
                host.adapter,
                host.radio,
                install,
                bootstrap_schema_sha256=bootstrap_digest(),
                clock_schema_sha256=clock_digest(),
                load_schema_sha256=load_digest(),
            )
            host.procedures.matrices.mount_time02_numbered(provider)
            selected = host.procedures.matrix_preview(matrix, host.radio, case_ids=[case["id"]])
            assert selected["ready_case_count"] == 1, selected["cases"][0]["blockers"]
            bridge = asyncio.create_task(pair.bridge())
            launched = await host.start_procedure_matrix(
                matrix, expected_plan_sha256=selected["sha256"], case_ids=[case["id"]]
            )
            await asyncio.wait_for(host.procedures.task, 125)
            run = host.procedures.get(launched["id"])
            [finished] = run["cases"]
            assert finished["repetition"] == repetition
            assert finished["source_seed"] == matrix.seed + repetition - 1
            assert finished["assessment"] == "pass", finished["reason"]
            assert finished["cleanup_verified"]
            evidence = finished["measurements"]["time02_cohort"]
            assert evidence["verified_paired_phases"] == 100
            assert evidence["representative_load"]["verified"], evidence["representative_load"]
            files = dict(loaded_case_exports(host.procedures.db, run, finished))
            assert (
                files["time02-epoch-1/processing-load-profile.json"]
                == (tmp_path / "load.json").read_bytes()
            )
            snapshot = json.loads(files["time02-epoch-1/snapshot.json"])
            assert set(snapshot["representative_load"]["original_exchanges"]) == {"A", "B"}
            for serial in pair.serials.values():
                history = serial.history
                assert history.count("session.open") == history.count("session.close") == 1
                assert history.index("session.open") < history.index("clock.load.start")
                assert history.index("clock.load.start") < history.index("clock.arm")
                assert history.index("clock.load.stop") < history.index("session.close")
                assert history.count("clock.load.page") > 1
                assert "diag.run" not in history
            assert not host.busy
        finally:
            if bridge is not None:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("native_with_processing_load", [True], indirect=True)
def test_full_c5_capabilities_fit_main_control_record(
    native_with_processing_load, production_ports, tmp_path
):
    dirty_version = b"x" * 25 + b"-dirty"

    class DirtyVersionLibrary:
        def __getattr__(self, name):
            return getattr(native_with_processing_load, name)

        def node_control_create(self, platform):
            C.cast(platform, C.POINTER(Platform)).contents.firmware_version = dirty_version
            return native_with_processing_load.node_control_create(platform)

    lib = DirtyVersionLibrary()
    audio = AutoAudio()
    source = Producer(lib)
    node = NativeNode(
        lib,
        radio=lib.native_radio_create(),
        boot=2**32 - 1,
        audio=audio.port,
        ptt=lambda _: False,
        display=lambda *_: None,
        display_status=lambda _: 1,
        source_worker=source.port,
        lab_faults=True,
    )
    try:
        port = production_ports["A"]
        provider = _Provider(
            C.cast(port.production_controller, _PROVISION),
            clock_digest().encode(),
            bootstrap_digest().encode(),
            _PRESET.encode(),
            describe_digest().encode(),
            15,
            16,
            100,
        )
        install = lib.node_control_install_clock
        install.argtypes = [C.c_void_p, C.POINTER(_Provider)]
        install.restype = C.c_bool
        assert install(node.node, C.byref(provider))
        node.time = 2**53 - 10_000_000
        node.sequence = 2**32 - 12
        lib.native_large_control_counters.argtypes = [C.c_void_p]
        lib.native_large_control_counters(node.node)
        records = {}

        def reply(name):
            command = json.dumps(node.command(name), separators=(",", ":")).encode() + b"\n"
            node.feed(command)
            buffer = C.create_string_buffer(MAX_LINE_BYTES)
            for _ in range(4):
                length = lib.node_control_output(node.node, buffer, len(buffer))
                assert 0 < length <= MAX_LINE_BYTES, name
                raw = buffer.raw[:length]
                assert raw.endswith(b"\n")
                if json.loads(raw).get("kind") == "reply":
                    records[name] = {"bytes": length, "sha256": sha256(raw).hexdigest()}
                    parsed = Reply.model_validate_json(raw)
                    assert parsed.ok, parsed.error
                    return parsed.result
            pytest.fail(f"{name} did not return a bounded reply")

        enrollment = Hello.model_validate(reply("hello"))
        assert enrollment.firmware_version.endswith("-dirty")
        assert enrollment.boot_id.endswith(":4294967295")
        node.claim()
        health = Health.model_validate(reply("status.get"))
        detail = reply("clock.describe")
        for caps in (enrollment.capabilities, health.capability_availability):
            assert caps.clock_sync and caps.audio_capture and caps.audio_playback
            assert caps.resource_limits["time02_clock"]["schema_sha256"] == describe_digest()
            assert caps.resource_limits["ptt_io"]["commands"] == ["ptt.arm"]
            assert caps.resource_limits["lab_producers"]["profile"] == "finite_lab_producers_v1"
            assert audio_contract_v2.validated_capability(caps.resource_limits["audio_io"])
        assert "oled" in health.capability_availability.resource_limits
        assert detail["load"]["schema_sha256"] == load_digest()
        (tmp_path / "accepted-records.json").write_text(json.dumps(records, indent=2) + "\n")
    finally:
        node.close()
