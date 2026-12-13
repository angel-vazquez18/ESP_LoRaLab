"""Compile and exercise the real firmware core, without a physical serial port."""

import asyncio
import ctypes as C
import hashlib
import json
import os
import platform
import queue
import shutil
import subprocess
import threading
from pathlib import Path
from time import monotonic
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from native_codec2 import COMPONENT as CODEC_COMPONENT
from native_codec2 import build_codec2
from native_crypto import load_frame_cipher

from lora_testbed import control_v2, crypto_benchmark_v2, memory_observation_v2, rf_events_v2
from lora_testbed.app import create_app
from lora_testbed.nodes import NodeSession
from lora_testbed.paths import REPOSITORY_ROOT as REPO_ROOT


class Heap(C.Structure):
    _fields_ = [
        (name, C.c_uint64) for name in ("free_bytes", "minimum_free_bytes", "largest_free_bytes")
    ] + [("present", C.c_bool)]


REGION = C.CFUNCTYPE(C.c_uint, C.c_void_p, C.c_void_p)
PTT = C.CFUNCTYPE(C.c_bool, C.c_void_p)
NOW = C.CFUNCTYPE(C.c_int64, C.c_void_p)
HASH = C.CFUNCTYPE(C.c_bool, C.c_void_p, C.c_void_p, C.c_size_t, C.c_void_p)
RANDOM = C.CFUNCTYPE(None, C.c_void_p, C.c_void_p, C.c_size_t)
ALLOC = C.CFUNCTYPE(C.c_void_p, C.c_void_p, C.c_size_t)
FREE = C.CFUNCTYPE(None, C.c_void_p, C.c_void_p)
MEMORY = C.CFUNCTYPE(None, C.c_void_p, C.POINTER(Heap), C.POINTER(Heap), C.POINTER(C.c_uint32))


class AudioProgress(C.Structure):
    _fields_ = (
        [(k, C.c_uint32) for k in ("samples", "dma_frames", "underflows")]
        + [
            ("done", C.c_bool),
            ("failed", C.c_bool),
        ]
        + [
            (k, C.c_uint32)
            for k in ("raw_left_nonzero", "raw_right_nonzero", "raw_left_or", "raw_right_or")
        ]
        + [
            (k, C.c_uint32)
            for k in ("pin_reads", "sck_transitions", "ws_transitions", "sd_transitions",
                      "sd_low_reads")
        ]
    )


AUDIO_START = C.CFUNCTYPE(C.c_bool, C.c_void_p, C.c_void_p, C.c_uint32, C.c_bool)
# Must mirror node_audio_port exactly; a missing field shifts every later platform member.
AUDIO_START_ERROR = C.CFUNCTYPE(C.c_char_p)
AUDIO_POLL = C.CFUNCTYPE(None, C.c_void_p, C.POINTER(AudioProgress))
AUDIO_STOP = C.CFUNCTYPE(None, C.c_void_p)
AUDIO_MEMORY = C.CFUNCTYPE(None, C.c_void_p, C.c_void_p)


class AudioPort(C.Structure):
    _fields_ = [
        ("playback", C.c_bool),
        ("capture", C.c_bool),
        ("start", AUDIO_START),
        ("poll", AUDIO_POLL),
        ("stop", AUDIO_STOP),
        ("memory_buffers", AUDIO_MEMORY),
        ("playback_start_error", AUDIO_START_ERROR),
    ]


class NodeView(C.Structure):
    _fields_ = [
        ("state", C.c_int),
        ("role", C.c_char),
        ("claimed", C.c_bool),
        ("linked", C.c_bool),
        ("completed", C.c_uint32),
        ("total", C.c_uint32),
        ("tx_attempts", C.c_uint32),
        ("delivered", C.c_uint32),
        ("uptime_us", C.c_uint64),
        ("error_code", C.c_char * 40),
    ]


DISPLAY_POST = C.CFUNCTYPE(C.c_bool, C.c_void_p, C.POINTER(NodeView))
DISPLAY_STATUS = C.CFUNCTYPE(C.c_uint, C.c_void_p)


class DisplayPort(C.Structure):
    _fields_ = [("post", DISPLAY_POST), ("status", DISPLAY_STATUS)]


SOURCE_RESERVE = C.CFUNCTYPE(C.c_void_p, C.c_void_p, C.c_void_p)
SOURCE_START = C.CFUNCTYPE(C.c_bool, C.c_void_p, C.c_void_p, C.c_int64)
SOURCE_STOP = C.CFUNCTYPE(C.c_bool, C.c_void_p, C.c_void_p)


class SourceWorkerPort(C.Structure):
    _fields_ = [("context", C.c_void_p), ("reserve", SOURCE_RESERVE),
                ("start", SOURCE_START), ("stop", SOURCE_STOP)]


WALKIE_LOAD = C.CFUNCTYPE(C.c_bool, C.c_void_p, C.c_void_p, C.c_void_p)
WALKIE_STORE = C.CFUNCTYPE(C.c_bool, C.c_void_p, C.c_void_p, C.c_char_p)
WALKIE_CLEAR = C.CFUNCTYPE(C.c_bool, C.c_void_p)


class WalkieStore(C.Structure):
    _fields_ = [("load", WALKIE_LOAD), ("store", WALKIE_STORE), ("clear", WALKIE_CLEAR)]


class Platform(C.Structure):
    _fields_ = (
        [
            ("context", C.c_void_p),
            ("now_us", NOW),
            ("sha256", HASH),
            ("random_bytes", RANDOM),
            ("allocate", ALLOC),
            ("deallocate", FREE),
            ("memory", MEMORY),
        ]
        + [
            (name, C.c_char_p)
            for name in (
                "device_id",
                "boot_id",
                "firmware_version",
                "firmware_build_id",
                "idf_version",
                "board_manifest_hash",
                "schema_sha256",
                "reset_cause",
            )
        ]
        + [
            ("audio", AudioPort),
            ("radio", C.c_void_p),
            ("cpu_frequency_mhz", C.c_uint32),
            ("hardware_aes", C.c_bool),
            ("dynamic_frequency", C.c_bool),
            ("codec2_mode", C.c_uint),
            ("ptt_pressed", PTT),
            ("display", DisplayPort),
            ("memory_region", REGION),
            ("source_worker", SourceWorkerPort),
            ("lab_faults", C.c_bool),
            ("walkie_store", WalkieStore),
        ]
    )


@pytest.fixture(scope="session")
def native_library(tmp_path_factory):
    return build_native_library(tmp_path_factory.mktemp("firmware-core"))


@pytest.fixture(scope="session")
def native_library_c5(tmp_path_factory):
    return build_native_library(
        tmp_path_factory.mktemp("firmware-c5"), "-DCONFIG_LORALAB_BOARD_HOMAR_C5=1"
    )


def build_native_library(directory, *defines):
    compiler = shutil.which("clang") or shutil.which("cc")
    main = REPO_ROOT / "firmware/lora_node/main"
    cjson = REPO_ROOT / "firmware/lora_node/managed_components/espressif__cjson/cJSON"
    if compiler is None or not (cjson / "cJSON.c").exists():
        pytest.skip("Native firmware checks require a C compiler and IDF-managed cJSON sources")
    crypto = load_frame_cipher()
    codec = build_codec2()
    output = directory / "node_control.so"
    toolchain = [compiler]
    if platform.system() == "Darwin":
        toolchain = ["xcrun", "--sdk", "macosx", "clang"]
    compiled = subprocess.run(
        [
            *toolchain,
            "-shared",
            "-fPIC",
            "-std=c11",
            "-O1",
            "-g",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-DCJSON_NESTING_LIMIT=8",
            *defines,
            "-I",
            str(main),
            "-I",
            str(cjson),
            "-I",
            str(CODEC_COMPONENT),
            str(main / "protocol/strict_json.c"),
            str(main / "protocol/secure_json.c"),
            str(main / "protocol/chunk_bytes.c"),
            str(main / "control/node_control.c"),
            str(main / "timing/clock_capture.c"),
            str(main / "timing/clock_control.c"),
            str(main / "timing/clock_commands.c"),
            str(main / "protocol/clock_command_wire.c"),
            str(main / "memory/observations.c"),
            str(main / "source/encoded_source.c"),
            str(main / "input/ptt_gate.c"),
            str(main / "display/node_view.c"),
            str(main / "walkie/walkie.c"),
            str(main / "display/oled_panel.c"),
            str(main / "audio/pcm_samples.c"),
            str(main / "audio/codec_clip.c"),
            str(main / "radio/node_radio.c"),
            str(main / "radio/radio_config_json.c"),
            str(main / "radio/rf_frames.c"),
            str(main / "radio/rf_fragments.c"),
            str(main / "radio/rf_reassembly.c"),
            str(main / "radio/rf_ack.c"),
            str(main / "radio/rf_sender.c"),
            str(main / "radio/rf_execution.c"),
            str(main / "radio/rf_echo.c"),
            str(main / "radio/rf_faults.c"),
            str(main / "radio/rf_fault_json.c"),
            str(main / "radio/vendor/sx126x/sx126x.c"),
            str(REPO_ROOT / "testbed/tests/native/radio_control_fixture.c"),
            "-I",
            str(main / "radio/vendor/sx126x"),
            str(main / "artifacts/artifact_store.c"),
            str(cjson / "cJSON.c"),
            str(REPO_ROOT / "testbed/tests/native/cjson_allocator.c"),
            str(crypto._name),
            str(codec),
            "-Wl,-dead_strip" if platform.system() == "Darwin" else "-Wl,--gc-sections",
            "-Wl,-rpath," + str(Path(crypto._name).parent),
            "-lm",
            "-o",
            str(output),
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert compiled.returncode == 0, compiled.stderr
    lib = C.CDLL(str(output))
    lib.native_allocator_install()
    lib.native_allocator_fail_after.argtypes = [C.c_long]
    lib.native_allocations_live.restype = C.c_long
    lib.native_radio_create.restype = C.c_void_p
    lib.native_radio_transfers.restype = C.c_uint
    lib.native_radio_time.argtypes = [C.c_void_p, C.c_int64]
    lib.native_radio_inject.argtypes = [C.c_void_p, C.c_void_p, C.c_uint, C.c_uint]
    lib.native_radio_sent.argtypes = [C.c_void_p, C.c_void_p]
    lib.native_radio_sent.restype = C.c_uint
    lib.native_radio_tx_done.argtypes = [C.c_void_p]
    lib.node_view_state_name.argtypes = [C.c_int]
    lib.node_view_state_name.restype = C.c_char_p
    lib.node_control_create.argtypes = [C.POINTER(Platform)]
    lib.node_control_create.restype = C.c_void_p
    lib.node_control_destroy.argtypes = [C.c_void_p]
    lib.node_control_feed.argtypes = [C.c_void_p, C.c_void_p, C.c_size_t]
    lib.node_control_tick.argtypes = [C.c_void_p]
    lib.node_control_link.argtypes = [C.c_void_p, C.c_bool]
    lib.node_control_output.argtypes = [C.c_void_p, C.c_void_p, C.c_size_t]
    lib.node_control_output.restype = C.c_size_t
    return lib


class NativeNode:
    def __init__(
        self,
        lib,
        realtime=False,
        boot=1,
        audio=None,
        radio=None,
        device="esp-001122334455",
        codec2_mode=3200,
        ptt=None,
        display=None,
        display_status=None,
        source_worker=None,
        lab_faults=False,
        walkie_store=None,
    ):
        self.lib, self.time, self.realtime = lib, 1_000_000, realtime
        self.radio = radio
        self.origin = monotonic()
        self.boot_id = f"{device}:{boot}"
        self.client = str(uuid4())
        self.sequence = 0
        self.allocations = {}
        self.allocation_fails = False
        self.callbacks = [
            NOW(lambda _: self.now()),
            HASH(self.hash),
            RANDOM(self.random),
            ALLOC(self.allocate),
            FREE(self.free),
            MEMORY(self.memory),
        ]
        self.platform = Platform(
            None,
            *self.callbacks,
            device.encode(),
            self.boot_id.encode(),
            b"native-test",
            b"a" * 64,
            b"v6.0.2",
            b"b" * 64,
            control_v2.schema_digest().encode(),
            b"test_fixture",
            audio or AudioPort(),
            radio,
        )
        self.platform.codec2_mode = codec2_mode
        self.ptt_callback = PTT(ptt) if ptt else PTT()
        self.platform.ptt_pressed = self.ptt_callback
        self.display_callback = DISPLAY_POST(display) if display else DISPLAY_POST()
        self.display_status = DISPLAY_STATUS(display_status) if display_status else DISPLAY_STATUS()
        self.platform.display = DisplayPort(self.display_callback, self.display_status)
        self.region_callback = REGION(lambda _, pointer: 1 if pointer in self.allocations else 0)
        self.platform.memory_region = self.region_callback
        self.platform.source_worker = source_worker or SourceWorkerPort()
        self.platform.lab_faults = lab_faults
        self.platform.walkie_store = walkie_store or WalkieStore()
        self.node = lib.node_control_create(C.byref(self.platform))
        assert self.node

    def now(self):
        return self.time + (int((monotonic() - self.origin) * 1e6) if self.realtime else 0)

    @staticmethod
    def hash(_, source, length, target):
        C.memmove(target, hashlib.sha256(C.string_at(source, length)).digest(), 32)
        return True

    @staticmethod
    def random(_, target, length):
        C.memmove(target, os.urandom(length), length)

    def allocate(self, _, length):
        if self.allocation_fails:
            return None
        buffer = C.create_string_buffer(length)
        pointer = C.addressof(buffer)
        self.allocations[pointer] = buffer
        return pointer

    def free(self, _, pointer):
        assert pointer in self.allocations
        del self.allocations[pointer]

    def memory(self, _, internal, psram, failures):
        used = sum(C.sizeof(b) for b in self.allocations.values())
        internal[0] = Heap(400000 - used, min(130000, 400000 - used), 120000, True)
        psram[0] = Heap(2095000, 2095000, 2064384, True)
        failures[0] = int(self.allocation_fails)

    def command(self, name="hello", args=None, client=None, **updates):
        self.sequence += 1
        return {
            "v": 2,
            "kind": "command",
            "command_id": str(uuid4()),
            "client_id": client or self.client,
            "command_seq": self.sequence,
            "target_boot_id": None if name == "hello" else self.boot_id,
            "run_id": None,
            "name": name,
            "args": {} if args is None else args,
            **updates,
        }

    def feed(self, data):
        if self.radio:
            self.lib.native_radio_time(self.radio, self.now())
        self.lib.node_control_feed(self.node, data, len(data))

    def drain(self):
        output = C.create_string_buffer(4096)
        records = []
        while length := self.lib.node_control_output(self.node, output, len(output)):
            wire = output.raw[:length]
            assert wire.endswith(b"\n") and len(wire) <= 4096
            record = json.loads(wire)
            if record.get("name") == "memory.sample":
                memory_observation_v2.Event.model_validate(record)
            elif record.get("name") == "crypto.benchmark":
                crypto_benchmark_v2.Event.model_validate(record)
            elif record.get("name") not in (None, "health", "diagnostic", "operation.result"):
                rf_events_v2.ADAPTER.validate_python(record)
            else:
                control_v2.ADAPTER.validate_python(record)
            records.append(record)
        return records

    def send(self, command):
        self.feed(json.dumps(command, separators=(",", ":")).encode() + b"\n")
        return self.drain()

    def request(self, name="hello", args=None, **updates):
        records = self.send(self.command(name, args, **updates))
        return next(r for r in records if r["kind"] == "reply")

    def claim(self):
        assert self.request("control.claim", {"node_role": "A"})["ok"]

    def tick(self, advance=0):
        self.time += advance
        if self.radio:
            self.lib.native_radio_time(self.radio, self.now())
        self.lib.node_control_tick(self.node)

    def close(self):
        self.lib.node_control_destroy(self.node)
        assert not self.allocations
        assert self.lib.native_allocations_live() == 0
        self.node = None


@pytest.fixture
def native(native_library):
    node = NativeNode(native_library)
    yield node
    node.close()


def test_unbound_clock_supplement_preserves_existing_command_and_profile_behavior(native):
    native.claim()
    assert native.request("hello")["result"]["capabilities"]["clock_sync"] is False
    for name in ("clock.receipt", "clock.page", "clock.lookup"):
        assert native.request(name)["error"]["code"] == "UNSUPPORTED_COMMAND"
        assert native.request(name, run_id=str(uuid4()))["error"]["code"] == "INVALID_ARGUMENT"


@pytest.mark.parametrize("uptime", [9_007_199_000_000_000, 2**53 - 1])
def test_safe_high_uptime_is_an_exact_integer_in_replies_and_health(native, uptime):
    native.time = uptime
    records = native.send(native.command())
    reply = next(r for r in records if r["kind"] == "reply")
    health = next(r for r in records if r.get("name") == "health")
    for ticks in (reply["uptime_us"], health["uptime_us"], health["data"]["uptime_us"]):
        assert type(ticks) is int and ticks == uptime


def test_identity_claim_status_and_release(native):
    hello = native.request()["result"]
    assert hello["schema_sha256"] == control_v2.schema_digest()
    assert hello["board_revision"] is None and not hello["capabilities"]["radio"]
    assert native.request("status.get")["error"]["code"] == "NOT_OWNER"
    native.claim()
    status = native.request("status.get")["result"]
    assert status["state"] == "idle" and status["node_role"] == "A"
    assert status["memory"]["psram"]["free_bytes"] == 2095000
    assert native.request("control.release")["ok"]
    assert not native.request()["result"]["claimed"]


@pytest.mark.parametrize(
    "bad",
    [
        b"",
        b"hello",
        b"[]",
        b"{} trailing",
        b"\xef\xbb\xbf{}",
        b'{"x":NaN}',
        b'{"x":Infinity}',
        b'{"x":1e999}',
        b'{"x":01}',
        b'{"x":1.}',
        b'{"x":.1}',
        b'{"x":+1}',
        b'{"x":1e}',
        b'{"x":--1}',
        b'{"x":true,}',
        b'{"x":/*c*/1}',
        b'{"x":"\xff"}',
        b'{"x":"\xc0\x80"}',
        b'{"x":"\xed\xa0\x80"}',
        b'{"x":"\xf4\x90\x80\x80"}',
        b'{"x":"raw\tcontrol"}',
        b'{"x":"\\u0000"}',
        b'{"x":"\\ud800"}',
        b'{"x":"\\udc00"}',
        b'{"x":1,"x":2}',
        b'{"x":{"a":1,"\\u0061":2}}',
        b'{"x": "a\x00b"}',
        b'{"x": [[[[[[[[0]]]]]]]]}',
    ],
)
def test_strict_rejections_recover_to_next_record(native, bad):
    wire = json.dumps(native.command()).encode() + b"\n"
    native.feed(bad + b"\n" + wire)
    replies = [r for r in native.drain() if r["kind"] == "reply"]
    assert len(replies) == 1 and replies[0]["ok"]


def test_framing_boundaries_partial_crlf_and_oversize(native):
    command = native.command()
    wire = json.dumps(command).encode()
    for byte in wire + b"\r\n":
        native.feed(bytes([byte]))
    assert next(r for r in native.drain() if r["kind"] == "reply")["ok"]
    for crlf in (False, True):
        wire = json.dumps(native.command()).encode()
        ending = b"\r\n" if crlf else b"\n"
        bounded = wire + b" " * (4096 - len(wire) - len(ending)) + ending
        assert len(bounded) == 4096
        native.feed(bounded)
        assert next(r for r in native.drain() if r["kind"] == "reply")["ok"]
    native.feed(b"x" * 10000 + b"\n" + json.dumps(native.command()).encode() + b"\n")
    assert next(r for r in native.drain() if r["kind"] == "reply")["ok"]
    native.claim()
    assert native.request("status.get")["result"]["traffic"]["rx_oversized"] == 1


@pytest.mark.parametrize(
    ("update", "code"),
    [
        ({"v": 3}, "UNSUPPORTED_VERSION"),
        ({"kind": "Command"}, "INVALID_ARGUMENT"),
        ({"client_id": "not-a-uuid"}, "INVALID_ARGUMENT"),
        ({"target_boot_id": 12}, "INVALID_ARGUMENT"),
        ({"run_id": "invalid"}, "INVALID_ARGUMENT"),
        ({"args": []}, "INVALID_ARGUMENT"),
        ({"extra": True}, "INVALID_ARGUMENT"),
        ({"name": ""}, "INVALID_ARGUMENT"),
    ],
)
def test_envelope_errors_are_correlated(native, update, code):
    command = native.command(**update)
    reply = next(r for r in native.send(command) if r["kind"] == "reply")
    assert reply["command_id"] == command["command_id"]
    assert reply["error"]["code"] == code


def test_claim_conflicts_stale_boot_arguments_and_missing_capabilities(native):
    native.claim()
    assert (
        native.request("control.claim", {"node_role": "B"}, client=str(uuid4()))["error"]["code"]
        == "BUSY"
    )
    assert (
        native.request("status.get", target_boot_id="esp-001122334455:2")["error"]["code"]
        == "STALE_BOOT"
    )
    assert native.request("control.keepalive", {"unused": 1})["error"]["code"] == "INVALID_ARGUMENT"
    assert native.request("audio.capture")["error"]["code"] == "MISSING_CAPABILITY"
    assert native.request("not.a.command")["error"]["code"] == "UNSUPPORTED_COMMAND"


def test_duplicate_exact_bytes_conflict_and_eviction_fence(native):
    claim = native.command("control.claim", {"node_role": "A"})
    first = native.send(claim)[0]
    native.tick(1000000)
    assert native.send(claim)[0] == first
    changed = {**claim, "args": {"node_role": "B"}}
    assert native.send(changed)[0]["error"]["code"] == "COMMAND_CONFLICT"
    for _ in range(17):
        assert native.request("control.keepalive")["ok"]
    assert native.send(claim)[0]["error"]["code"] == "COMMAND_EXPIRED"
    release = native.command("control.release")
    result = native.send(release)[0]
    assert native.send(release)[0] == result
    assert not native.request()["result"]["claimed"]


def test_probe_completes_with_verified_content_and_freed_allocation(native):
    native.claim()
    accepted = native.request(
        "diag.run", {"kind": "memory_probe", "iterations": 3, "payload_bytes": 1024}
    )
    assert accepted["ok"] and accepted["result"]["deadline_us"] == 31000000
    operation_id = accepted["result"]["operation_id"]
    assert len(native.allocations) == 1
    events = []
    for _ in range(12):
        native.tick(1000)
        events.extend(native.drain())
    result = next(r["data"] for r in events if r.get("name") == "operation.result")
    assert result["status"] == "completed" and result["operation_id"] == operation_id
    assert result["result"]["verified_bytes"] == 3072
    assert result["result"]["iterations_completed"] == 3
    assert not native.allocations


def test_probe_detects_corruption_and_recovers(native):
    native.claim()
    native.request("diag.run", {"kind": "memory_probe", "iterations": 1, "payload_bytes": 512})
    native.tick()
    next(iter(native.allocations.values()))[0] = b"\xff"
    native.tick()
    event = next(r for r in native.drain() if r.get("name") == "operation.result")
    assert event["data"]["status"] == "failed"
    assert event["data"]["error"]["code"] == "INTERNAL_ERROR"
    assert not native.allocations
    assert native.request("status.get")["result"]["state"] == "idle"


@pytest.mark.parametrize("reason", ["stop", "lease", "disconnect", "deadline"])
def test_active_operation_cleanup(native, reason):
    native.claim()
    result = native.request(
        "diag.run", {"kind": "memory_probe", "iterations": 10000, "payload_bytes": 65536}
    )["result"]
    assert native.request("status.get")["result"]["state"] == "running"
    assert native.request("control.release")["error"]["code"] == "INVALID_STATE"
    if reason == "stop":
        assert native.request("operation.stop", {"operation_id": result["operation_id"]})["ok"]
        assert native.request("operation.stop", {"operation_id": result["operation_id"]})["ok"]
    elif reason == "lease":
        native.tick(5000000)
    elif reason == "disconnect":
        native.lib.node_control_link(native.node, False)
        native.lib.node_control_link(native.node, True)
    else:
        for _ in range(31):
            assert native.request("control.keepalive")["ok"]
            native.tick(1000000)
            native.drain()
    assert not native.allocations
    if reason in ("lease", "disconnect"):
        assert not native.request()["result"]["claimed"]
        native.claim()
    assert native.request("status.get")["result"]["state"] == "idle"


def test_lease_checked_before_dispatch_and_old_claim_never_reexecutes(native):
    claim = native.command("control.claim", {"node_role": "A"})
    assert native.send(claim)[0]["ok"]
    native.time += 5000000
    assert native.send(claim)[0]["error"]["code"] == "COMMAND_EXPIRED"
    assert not native.request()["result"]["claimed"]
    native.claim()


def test_queue_backpressure_drops_visible_and_reply_priority(native):
    native.claim()
    for _ in range(20):
        native.tick(1000000)
    hello = native.command()
    native.feed(json.dumps(hello).encode() + b"\n")
    records = native.drain()
    assert records[0]["kind"] == "reply"
    assert sum(r.get("name") == "health" for r in records) == 8
    native.claim()
    status = native.request("status.get")["result"]
    assert status["telemetry_drops"] >= 12
    for _ in range(8):
        native.feed(json.dumps(native.command()).encode() + b"\n")
    assert len([r for r in native.drain() if r["kind"] == "reply"]) == 4
    assert native.request("status.get")["result"]["traffic"]["rx_backpressure"] == 4


def test_allocation_failure_has_no_operation_effect(native):
    native.claim()
    native.allocation_fails = True
    reply = native.request(
        "diag.run", {"kind": "memory_probe", "iterations": 1, "payload_bytes": 65536}
    )
    assert reply["error"]["code"] == "ALLOCATION_FAILED"
    assert not native.allocations
    assert native.request("status.get")["result"]["state"] == "idle"


class NativeSerial:
    """Test-only transport joining NodeSession to the production C core."""

    def __init__(
        self,
        lib,
        radio=None,
        device="esp-001122334455",
        codec2_mode=3200,
        boot=1,
        audio=None,
        ptt=None,
        display=None,
        display_status=None,
        source_worker=None,
        lab_faults=False,
        walkie_store=None,
    ):
        self.core = NativeNode(
            lib,
            realtime=True,
            radio=radio,
            device=device,
            boot=boot,
            codec2_mode=codec2_mode,
            audio=audio,
            ptt=ptt,
            display=display,
            display_status=display_status,
            source_worker=source_worker,
            lab_faults=lab_faults,
            walkie_store=walkie_store,
        )
        self.lock = threading.RLock()
        self.queue = queue.Queue()
        self.closed = False

    def _pump(self):
        self.core.tick()
        for record in self.core.drain():
            self.queue.put(json.dumps(record, separators=(",", ":")).encode() + b"\n")

    def write(self, wire):
        with self.lock:
            if self.closed:
                raise OSError("Native serial fixture is closed")
            self.core.feed(wire)
            self._pump()
        return len(wire)

    def read(self, count):
        with self.lock:
            if self.closed:
                return b""
            self._pump()
        try:
            return self.queue.get(timeout=0.01)
        except queue.Empty:
            return b""

    def close(self):
        with self.lock:
            if not self.closed:
                self.closed = True
                self.core.close()


def test_real_host_session_and_core_complete_cancel_and_shutdown(native_library):
    async def scenario():
        serial = NativeSerial(native_library)
        events = []
        session = NodeSession("B", lambda _, event: events.append(event), lambda _: serial)
        await session.connect("isolated-native-core")
        assert session.wire_profile == "node_control" and session.health.node_role == "B"
        await session.request(
            "diag.run", {"kind": "memory_probe", "iterations": 2, "payload_bytes": 512}
        )
        for _ in range(50):
            if session.operation_results:
                break
            await asyncio.sleep(0.01)
        assert session.operation_results[-1]["status"] == "completed"
        assert session.active_operation is None
        await session.request(
            "diag.run", {"kind": "memory_probe", "iterations": 10000, "payload_bytes": 65536}
        )
        assert session.active_operation
        await session.close()
        assert serial.closed and not serial.core.allocations
        assert any(e["name"] == "operation.result" for e in events)

    asyncio.run(scenario())


def test_api_uses_same_control_session_and_validates_bounds(native_library, tmp_path):
    serial = NativeSerial(native_library)
    with TestClient(create_app(data_dir=tmp_path)) as client:
        host = client.app.state.host
        host.physical["A"].opener = lambda _: serial
        client.portal.call(host.physical["A"].connect, "isolated-native-core")
        response = client.post(
            "/api/nodes/A/memory-probe", json={"iterations": 10000, "payload_bytes": 65536}
        )
        assert response.status_code == 200
        operation_id = response.json()["operation_id"]
        assert client.post("/api/nodes/A/memory-probe", json={}).status_code == 409
        assert client.post("/api/nodes/A/memory-probe", json={"iterations": 0}).status_code == 422
        response = client.post("/api/nodes/A/operation/stop", json={"operation_id": operation_id})
        assert response.status_code == 200
        assert (
            client.get("/api/protocol/v2/control").json()["schema_sha256"]
            == control_v2.schema_digest()
        )
    assert serial.closed


def test_json_allocations_released_across_repeated_valid_and_invalid_records(native):
    for _ in range(1000):
        assert native.request()["ok"]
        native.feed(b'{"duplicate":1,"duplicate":2}\n')
        native.drain()
        assert native.lib.native_allocations_live() == 0


def test_every_json_allocation_failure_before_acceptance_has_no_effect(native_library):
    for failure_position in range(160):
        node = NativeNode(native_library)
        try:
            node.claim()
            command = node.command(
                "diag.run", {"kind": "memory_probe", "iterations": 10, "payload_bytes": 65536}
            )
            native_library.native_allocator_fail_after(failure_position)
            node.feed(json.dumps(command).encode() + b"\n")
            native_library.native_allocator_fail_after(-1)
            replies = [r for r in node.drain() if r["kind"] == "reply"]
            if not replies or not replies[0]["ok"]:
                assert not node.allocations
            assert native_library.native_allocations_live() == 0
        finally:
            native_library.native_allocator_fail_after(-1)
            node.close()


def test_depth_eight_allowed_and_nine_rejected(native):
    nested = 0
    for _ in range(6):
        nested = [nested]
    command = native.command(args={"nested": nested})
    replies = [r for r in native.send(command) if r["kind"] == "reply"]
    assert replies[0]["error"]["code"] == "INVALID_ARGUMENT"  # JSON passed; hello takes no args.
    command = native.command(args={"nested": [nested]})
    assert not [r for r in native.send(command) if r["kind"] == "reply"]
    assert native.request()["ok"]


def test_mutating_cache_id_cannot_be_reused_by_a_read_command(native):
    native.claim()
    command = native.command("control.keepalive")
    assert native.send(command)[0]["ok"]
    changed = native.command("status.get", command_id=command["command_id"])
    assert native.send(changed)[0]["error"]["code"] == "COMMAND_CONFLICT"


def test_rejected_mutation_is_cached_before_a_changed_retry(native):
    native.claim()
    command = native.command("control.keepalive", {"unknown": 1})
    reply = native.send(command)[0]
    assert reply["error"]["code"] == "INVALID_ARGUMENT"
    assert native.send(command)[0] == reply
    assert native.send({**command, "args": {}})[0]["error"]["code"] == "COMMAND_CONFLICT"


def test_client_sequence_fences_are_bounded_without_unsafe_eviction(native):
    for _ in range(16):
        native.client = str(uuid4())
        native.claim()
        assert native.request("control.release")["ok"]
    native.client = str(uuid4())
    assert native.request("control.claim", {"node_role": "A"})["error"]["code"] == "RESOURCE_LIMIT"
    assert not native.request()["result"]["claimed"]


def test_main_profile_is_available_to_existing_partial_serial_check(native_library, tmp_path):
    serial = NativeSerial(native_library)
    with TestClient(create_app(data_dir=tmp_path)) as client:
        host = client.app.state.host
        host.physical["A"].opener = lambda _: serial
        client.portal.call(host.physical["A"].connect, "isolated-native-core")
        response = client.post("/api/procedures/serial", json={"roles": ["A"], "cycles": 1})
        assert response.status_code == 201
        run_id = response.json()["id"]

        async def wait():
            for _ in range(100):
                run = host.procedures.get(run_id)
                if run["status"] != "running":
                    return run
                await asyncio.sleep(0.01)
            raise AssertionError("Partial serial check did not finish")

        run = client.portal.call(wait)
        assert run["status"] == "completed" and run["assessment"] == "pass"
        assert run["identities"]["A"]["schema_sha256"] == control_v2.schema_digest()
        assert not run["full_procedure_passed"] and not run["hardware_validated"]


@pytest.mark.parametrize("value", [True, "1", 1.0, 1.5, 0, -1, 4294967296])
def test_sequence_requires_an_unsigned_integer_token(native, value):
    command = native.command(command_seq=value)
    assert not [r for r in native.send(command) if r["kind"] == "reply"]
    assert native.request()["ok"]


@pytest.mark.parametrize("value", [True, "1", 1.0, 1.5, 0, -1, 10001])
def test_diagnostic_iteration_types_are_strict(native, value):
    native.claim()
    reply = native.request(
        "diag.run", {"kind": "memory_probe", "iterations": value, "payload_bytes": 512}
    )
    assert reply["error"]["code"] == "INVALID_ARGUMENT"
    assert not native.allocations


def test_new_boot_starts_unowned_and_rejects_old_operation(native_library):
    first = NativeNode(native_library)
    first.claim()
    command = first.command(
        "diag.run", {"kind": "memory_probe", "iterations": 10000, "payload_bytes": 65536}
    )
    assert first.send(command)[0]["ok"]
    first.close()
    second = NativeNode(native_library, boot=2)
    try:
        hello = second.request()["result"]
        assert not hello["claimed"] and hello["state"] == "idle"
        assert hello["boot_id"] == "esp-001122334455:2"
        reply = next(r for r in second.send(command) if r["kind"] == "reply")
        assert reply["error"]["code"] == "STALE_BOOT"
        assert not second.allocations
        second.claim()
    finally:
        second.close()


def test_duplicate_probe_acceptance_never_allocates_or_starts_twice(native):
    native.claim()
    command = native.command(
        "diag.run", {"kind": "memory_probe", "iterations": 10000, "payload_bytes": 65536}
    )
    reply = native.send(command)[0]
    allocation = next(iter(native.allocations))
    assert native.send(command)[0] == reply
    assert list(native.allocations) == [allocation]


def test_modem_settings_are_applied_once_and_bad_requests_preserve_revision(native_library):
    from copy import deepcopy

    from lora_testbed import run_protocol_v2

    node = NativeNode(native_library, radio=native_library.native_radio_create())
    try:
        node.claim()
        request = {"radio": {}, "link": {}}
        command = node.command("config.set", request)
        first = node.send(command)[0]
        assert first["ok"], first
        applied = run_protocol_v2.AppliedConfiguration.model_validate(first["result"])
        assert applied.config_revision == 1
        assert applied.radio.coding_rate_denominator == 5
        count = native_library.native_radio_transfers()
        assert node.send(command)[0] == first
        assert native_library.native_radio_transfers() == count
        for field, invalid in [
            ("frequency_hz", 2400000000),
            ("tx_power_dbm", 21),
            ("coding_rate_denominator", 1),
            ("crc_enabled", False),
            ("spreading_factor", 7.0),
            ("unknown", 1),
        ]:
            bad = deepcopy(request)
            bad["radio"][field] = invalid
            assert node.request("config.set", bad)["error"]["code"] == "INVALID_ARGUMENT"
        status = node.request("status.get")["result"]
        assert status["config_revision"] == 1
        assert status["radio"]["frequency_hz"] == 915000000
        assert native_library.native_radio_transfers() == count
        native_library.native_radio_fail()
        assert node.request("config.set", request)["error"]["code"] == "INTERNAL_ERROR"
        status = node.request("status.get")["result"]
        assert not status["capability_availability"]["radio"]
        assert status["radio"] is None and status["config_revision"] == 1
    finally:
        node.close()


def test_radio_configuration_allocations_fail_before_hardware_effects(native_library):
    for position in range(220):
        node = NativeNode(native_library, radio=native_library.native_radio_create())
        try:
            node.claim()
            count = native_library.native_radio_transfers()
            command = node.command("config.set", {"radio": {}, "link": {}})
            native_library.native_allocator_fail_after(position)
            node.feed(json.dumps(command).encode() + b"\n")
            native_library.native_allocator_fail_after(-1)
            replies = [r for r in node.drain() if r["kind"] == "reply"]
            if not replies or not replies[0]["ok"]:
                assert native_library.native_radio_transfers() == count
            else:
                assert replies[0]["result"]["config_revision"] == 1
            assert native_library.native_allocations_live() == 0
        finally:
            native_library.native_allocator_fail_after(-1)
            node.close()


def test_host_radio_configuration_requires_current_support_and_validates_applied_result(
    native_library,
):
    async def scenario():
        serial = NativeSerial(native_library, radio=native_library.native_radio_create())
        session = NodeSession("A", lambda *_: None, lambda _: serial)
        await session.connect("isolated-native-radio")
        try:
            result = await session.request(
                "config.set", {"radio": {"spreading_factor": 12}, "link": {}}
            )
            assert result["radio"]["ldro_enabled"] and result["config_revision"] == 1
            with pytest.raises(ValueError, match="INVALID_STATE"):
                await session.request("run.start", {"config_revision": 1}, run_id=str(uuid4()))
            session.last_health -= 4
            with pytest.raises(ValueError, match="fresh health"):
                await session.request("config.set", {"radio": {}, "link": {}})
            await session.request("status.get")
            native_library.native_radio_fail()
            with pytest.raises(ValueError, match="INTERNAL_ERROR"):
                await session.request("config.set", {"radio": {}, "link": {}})
            await session.request("status.get")
            assert not session.health.capability_availability.radio
        finally:
            await session.close()

    asyncio.run(scenario())
