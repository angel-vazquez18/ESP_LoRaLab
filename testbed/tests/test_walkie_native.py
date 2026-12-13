"""Standalone walkie mode through the real control core, radio driver and codec seams."""

import ctypes as C
import math
import os
import struct
from uuid import uuid4

import pytest
from test_node_audio_native import AudioFixture
from test_node_control_native import (
    WALKIE_CLEAR,
    WALKIE_LOAD,
    WALKIE_STORE,
    AudioProgress,
    NativeNode,
    WalkieStore,
)
from test_node_control_native import native_library as native_library

from lora_testbed import walkie_contract_v2

KEY = os.urandom(16).hex()
PAIR = "0123456789abcdef"
SAMPLE_US = 125


class Store:
    """Python stand-in for the walkie NVS namespace."""

    def __init__(self):
        self.key = self.pair = None
        self.callbacks = [
            WALKIE_LOAD(self.load),
            WALKIE_STORE(self.store),
            WALKIE_CLEAR(self.clear),
        ]
        self.port = WalkieStore(*self.callbacks)

    def load(self, _, key, pair):
        if self.key is None:
            return False
        C.memmove(key, self.key, 16)
        C.memmove(pair, self.pair + b"\0", 17)
        return True

    def store(self, _, key, pair):
        self.key, self.pair = C.string_at(key, 16), pair
        return True

    def clear(self, _):
        self.key = self.pair = None
        return True


class Microphone(AudioFixture):
    """Capture grows with node time; playback finishes after its real duration."""

    def __init__(self):
        super().__init__()
        self.clock = lambda: 0
        self.played = []

    def start(self, context, source, samples, capture):
        okay = super().start(context, source, samples, capture)
        self.started_us = self.clock()
        if not capture:
            self.played.append(C.string_at(source, samples * 2))
        return okay

    def poll(self, context, target):
        elapsed = (self.clock() - self.started_us) // SAMPLE_US
        samples = min(self.target, elapsed)
        if self.capture:
            tone = [int(8000 * math.sin(2 * math.pi * 440 * i / 8000)) for i in range(samples)]
            C.memmove(self.destination, struct.pack(f"<{samples}h", *tone), samples * 2)
        self.progress = AudioProgress(samples, 0, 0, samples == self.target, False)
        super().poll(context, target)


class Walkie:
    def __init__(self, lib, device, store=None):
        self.lib = lib
        self.pressed = False
        self.audio = Microphone()
        self.store = store or Store()
        self.radio = lib.native_radio_create()
        self.node = NativeNode(
            lib,
            audio=self.audio.port,
            radio=self.radio,
            device=device,
            ptt=lambda _: self.pressed,
            walkie_store=self.store.port,
        )
        self.audio.clock = lambda: self.node.time
        self.generation = lib.native_radio_generation(self.radio)

    def status(self):
        health = self.node.request("status.get")["result"]["capability_availability"]
        marker = walkie_contract_v2.Availability.model_validate(health["resource_limits"]["walkie"])
        reply = self.node.request(walkie_contract_v2.STATUS)
        assert reply["ok"], reply
        report = walkie_contract_v2.Report.model_validate(reply["result"])
        assert marker.schema_sha256 == walkie_contract_v2.schema_digest()
        assert (marker.state, marker.pair_id) == (report.state, report.pair_id)
        return report


@pytest.fixture
def pair(native_library):
    lib = native_library
    lib.native_radio_generation.argtypes = [C.c_void_p]
    lib.native_radio_generation.restype = C.c_uint
    lib.native_radio_listening.argtypes = [C.c_void_p]
    lib.native_radio_listening.restype = C.c_bool
    lib.native_radio_transmitting.argtypes = [C.c_void_p]
    lib.native_radio_transmitting.restype = C.c_bool
    nodes = Walkie(lib, "esp-001122334455"), Walkie(lib, "esp-66778899aabb")
    yield nodes
    for walkie in nodes:
        walkie.node.close()


def run(nodes, seconds, frames=None, step=10_000):
    """Advance both nodes and carry each completed transmission to the other radio."""
    for _ in range(int(seconds * 1_000_000 / step)):
        for walkie in nodes:
            walkie.node.tick(step)
        for walkie in nodes:
            lib = walkie.lib
            generation = lib.native_radio_generation(walkie.radio)
            if generation == walkie.generation or not lib.native_radio_transmitting(walkie.radio):
                continue
            walkie.generation = generation
            out = C.create_string_buffer(255)
            length = lib.native_radio_sent(walkie.radio, out)
            wire = out.raw[:length]
            if frames is not None:
                frames.append(wire)
            other = nodes[1] if walkie is nodes[0] else nodes[0]
            if lib.native_radio_listening(other.radio):
                lib.native_radio_inject(other.radio, wire, len(wire), 2)
            lib.native_radio_tx_done(walkie.radio)


def paired(nodes, key=KEY):
    for walkie in nodes:
        walkie.node.claim()
        reply = walkie.node.request(
            walkie_contract_v2.PAIR, {"walkie_key_hex": key, "pair_id": PAIR}
        )
        assert reply["ok"], reply
        walkie_contract_v2.Paired.model_validate(reply["result"])
    run(nodes, 0.05)


def talk(nodes, seconds, frames=None):
    nodes[0].pressed = True
    run(nodes, seconds + 0.6 + 0.06, frames)  # Includes the microphone warm-up allowance.
    nodes[0].pressed = False


def test_pressed_button_sends_protected_voice_that_the_peer_plays_without_usb(pair):
    a, b = pair
    paired(pair)
    assert a.status().state == b.status().state == "listening"
    for walkie in pair:
        walkie.lib.node_control_link(walkie.node.node, False)  # Walkie runs off the testbed.
    frames = []
    talk(pair, 1.0, frames)
    run(pair, 6, frames)
    assert a.audio.starts == 1 and len(b.audio.played) == 1
    played = struct.unpack(f"<{len(b.audio.played[0]) // 2}h", b.audio.played[0])
    assert 8000 <= len(played) <= 24000 and max(map(abs, played)) > 500
    assert frames and all(f[:4] == b"LWK1" and bytes.fromhex(PAIR) == f[30:38] for f in frames)
    assert not any(bytes.fromhex(KEY) in f for f in frames)
    for walkie in pair:
        walkie.lib.node_control_link(walkie.node.node, True)
        walkie.node.claim()
    sent, heard = a.status(), b.status()
    assert sent.tx_messages == 1 and sent.last.direction == "tx"
    assert sent.last.frames == len(frames) and sent.last.radio_busy_us > 0
    assert heard.rx_messages == 1 and heard.rx_rejected == 0 and heard.last.direction == "rx"
    assert heard.last.samples == sent.last.samples and heard.last.sender_id == "22334455"
    assert heard.last.rssi_dbm is not None and heard.last.radio_busy_us is None


def test_replayed_or_foreign_key_frames_are_rejected_without_playback(pair, native_library):
    a, b = pair
    paired(pair)
    frames = []
    talk(pair, 0.5, frames)
    run(pair, 6, frames)
    assert len(b.audio.played) == 1
    run(pair, 0.05)
    b.lib.native_radio_inject(b.radio, frames[0], len(frames[0]), 2)
    run(pair, 0.1)
    tampered = bytearray(frames[0])
    tampered[-1] ^= 1
    b.lib.native_radio_inject(b.radio, bytes(tampered), len(tampered), 2)
    run(pair, 0.1)
    b.node.claim()
    assert b.status().rx_rejected == 2 and len(b.audio.played) == 1
    stranger = Walkie(native_library, "esp-0000aaaabbbb")
    try:
        stranger.node.claim()
        assert stranger.node.request(
            walkie_contract_v2.PAIR, {"walkie_key_hex": os.urandom(16).hex(), "pair_id": PAIR}
        )["ok"]
        run((stranger, b), 0.05)
        talk((stranger, b), 0.5)
        run((stranger, b), 6)
        b.node.claim()
        assert len(b.audio.played) == 1 and b.status().rx_rejected > 2
    finally:
        stranger.node.close()


def test_host_work_pauses_walkie_and_restores_the_radio_until_the_hold_expires(pair):
    a, _ = pair
    paired(pair)
    assert a.lib.native_radio_listening(a.radio)
    capture = {"artifact_id": str(uuid4()), "sample_count": 0}
    reply = a.node.request("audio.capture", capture)
    assert not reply["ok"]  # Even a rejected host command takes the radio back first.
    assert not a.lib.native_radio_listening(a.radio)
    assert a.status().state == "paused"
    a.pressed = True
    run(pair, 1)
    assert a.audio.starts == 0  # The button does nothing while the testbed holds the node.
    a.pressed = False
    run(pair, walkie_contract_v2.POLICY["host_hold_us"] / 1e6 + 0.1)
    a.node.claim()
    assert a.status().state == "listening"


def test_pairing_persists_across_restart_and_clear_forgets_the_key(native_library):
    store = Store()
    first = Walkie(native_library, "esp-001122334455", store)
    try:
        first.node.claim()
        bad = first.node.request(
            walkie_contract_v2.PAIR, {"walkie_key_hex": "XYZ", "pair_id": PAIR}
        )
        assert not bad["ok"] and "XYZ" not in str(bad)
        assert first.node.request(
            walkie_contract_v2.PAIR, {"walkie_key_hex": KEY, "pair_id": PAIR}
        )["ok"]
        assert store.key == bytes.fromhex(KEY)
        assert KEY not in str(first.status().model_dump())
    finally:
        first.node.close()
    second = Walkie(native_library, "esp-001122334455", store)
    try:
        second.node.claim()
        status = second.status()
        assert status.pair_id == PAIR and status.state in ("paused", "listening")
        cleared = second.node.request(walkie_contract_v2.CLEAR)
        assert cleared["ok"] and cleared["result"] == {"state": "unpaired", "pair_id": None}
        assert store.key is None and second.status().state == "unpaired"
    finally:
        second.node.close()


def test_image_without_walkie_support_reports_missing_capability(native_library):
    node = NativeNode(native_library)
    try:
        node.claim()
        reply = node.request(walkie_contract_v2.PAIR, {"walkie_key_hex": KEY, "pair_id": PAIR})
        assert reply["error"]["code"] == "MISSING_CAPABILITY"
        limits = node.request("status.get")["result"]["capability_availability"]["resource_limits"]
        assert "walkie" not in limits
    finally:
        node.close()
