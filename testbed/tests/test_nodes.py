import asyncio
import json
import queue
from copy import deepcopy
from pathlib import Path
from threading import Event
from uuid import uuid4

import pytest

from lora_testbed import artifact_contract_v2 as artifacts
from lora_testbed import control_v2, nodes, v2
from lora_testbed.nodes import NodeSession


def health():
    return {
        "node_role": "A",
        "state": "idle",
        "run_id": None,
        "operation_id": None,
        "uptime_us": 1000000,
        "reset_cause": "power_on",
        "radio": None,
        "link": None,
        "config_revision": 0,
        "capability_availability": v2.Capabilities().model_dump(),
        "memory": {
            "internal": {
                "free_bytes": 200000,
                "minimum_free_bytes": 190000,
                "largest_free_bytes": 180000,
            },
            "psram": None,
            "buffers": {},
            "allocation_failures": 0,
        },
        "traffic": {},
        "security_ready": False,
        "audio_state": "not_supported",
        "telemetry_drops": 0,
        "last_error": None,
        "last_rx": None,
    }


def test_serial_boot_transition_reports_only_current_connection_for_same_device():
    async def scenario():
        first = FirmwarePeer()
        second = FirmwarePeer()
        second.identity["boot_id"] = "esp-001122334455:2"
        uart = FirmwarePeer()
        uart.identity["boot_id"] = "esp-001122334455:3"
        other = FirmwarePeer()
        other.identity["device_id"] = "esp-112233445566"
        other.identity["boot_id"] = "esp-112233445566:1"
        for peer in (first, second, other):
            peer.identity["capabilities"]["resource_limits"]["control_transport"] = "native_usb"
        uart.identity["capabilities"]["resource_limits"]["control_transport"] = "uart"
        peers = iter((first, second, uart, other))
        node = NodeSession("A", lambda *_: None, opener=lambda _: next(peers))
        try:
            await node.connect("isolated-first")
            assert node.snapshot()["serial_boot_transition"] is None
            await node.connect("isolated-second")
            assert node.snapshot()["serial_boot_transition"] == {
                "device_id": second.identity["device_id"],
                "previous_boot_id": first.identity["boot_id"],
                "current_boot_id": second.identity["boot_id"],
            }
            await node.close()
            assert node.snapshot()["serial_boot_transition"] is None
            await node.connect("isolated-uart")
            assert node.snapshot()["serial_boot_transition"] is None
            await node.connect("isolated-other")
            assert node.snapshot()["serial_boot_transition"] is None
        finally:
            await node.close()

    asyncio.run(scenario())


class FirmwarePeer:
    """In-memory serial peer; tests cross the real session/framing interface."""

    def __init__(self):
        self.queue = queue.Queue()
        self.writes = []
        self.closed = False
        self.status_override = {}
        self.role = "A"
        self.uptime_us = 1000000
        self.drop_once = False
        self.identity = {
            "device_id": "esp-001122334455",
            "boot_id": "esp-001122334455:1",
            "board_model": None,
            "board_revision": None,
            "chip_model": "ESP32-S3",
            "firmware_version": "test",
            "firmware_commit": None,
            "firmware_build_id": "test-build",
            "idf_version": "v6.0.2",
            "board_manifest_hash": None,
            "provenance": "hardware",
            "supported_wire_versions": [2],
            "contract_version": "2.0.0",
            "schema_sha256": v2.schema_digest(),
            "capabilities": v2.Capabilities().model_dump(),
            "claimed": False,
            "state": "idle",
        }

    def write(self, wire):
        self.writes.append(wire)
        cmd = v2.Command.model_validate(json.loads(wire))
        if cmd.name == "control.claim":
            self.role = cmd.args["node_role"]
        self.uptime_us += 100000
        status = {
            **health(),
            "node_role": self.role,
            "uptime_us": self.uptime_us,
            **self.status_override,
        }
        result = (
            self.identity
            if cmd.name == "hello"
            else status
            if cmd.name == "status.get"
            else {"state": "idle"}
        )
        reply = v2.Reply(
            command_id=cmd.command_id,
            command_seq=cmd.command_seq,
            device_id=self.identity["device_id"],
            boot_id=self.identity["boot_id"],
            uptime_us=1000000,
            ok=True,
            result=result,
            error=None,
        )
        if self.drop_once:
            self.drop_once = False
        else:
            self.queue.put(v2.encode(reply))
        return len(wire)

    def read(self, count):
        try:
            return self.queue.get(timeout=0.02)
        except queue.Empty:
            return b""

    def close(self):
        self.closed = True

    def emit(self, seq, boot=None):
        self.queue.put(
            v2.encode(
                v2.Event(
                    device_id=self.identity["device_id"],
                    boot_id=boot or self.identity["boot_id"],
                    node_role="A",
                    event_seq=seq,
                    uptime_us=1000000 + seq,
                    run_id=None,
                    name="health",
                    data=health(),
                )
            )
        )


def test_v2_strict_framing_and_recovery():
    cmd = v2.Command(
        command_id=str(uuid4()),
        client_id=str(uuid4()),
        command_seq=1,
        target_boot_id=None,
        name="hello",
    )
    wire = v2.encode(cmd)
    decoder = v2.Decoder()
    assert decoder.feed(wire[:10]) == ([], [])
    assert decoder.feed(wire[10:]) == ([cmd], [])
    duplicate = wire.replace(b'"v":2', b'"v":2,"v":2')
    deep = deepcopy(cmd.model_dump())
    deep["args"] = {"nested": [[[[[[[[[0]]]]]]]]]}
    malformed = [duplicate, b'{"x":NaN}\n', b"\xff\n", json.dumps(deep).encode() + b"\n"]
    for bad in malformed:
        records, errors = decoder.feed(bad + wire)
        assert records == [cmd] and errors == ["invalid_record"]
    records, errors = decoder.feed(b"x" * 10000 + b"\n" + wire)
    assert records == [cmd] and errors == ["line_too_long"]
    assert decoder.buffer == b""


def test_hardware_session_retry_health_gaps_and_reset():
    async def scenario():
        peer = FirmwarePeer()
        peer.queue.put(b"ROM boot text\n")
        observations = []
        session = NodeSession("A", lambda role, event: observations.append(event), lambda _: peer)
        await session.connect("test-port")
        assert session.snapshot()["connected"]
        assert session.startup_records == 1 and session.framing_errors == 0
        assert session.health.memory.internal.free_bytes == 200000
        peer.drop_once = True
        await session.request("control.keepalive", timeout=0.03)
        assert peer.writes[-1] == peer.writes[-2]  # Resolve an ambiguous write, no new command ID.
        peer.emit(1)
        peer.emit(1)
        peer.emit(4)
        await asyncio.sleep(0.08)
        assert len(observations) == 2 and session.event_gaps == 2
        assert len(session.samples) == 2
        peer.emit(5, boot="esp-001122334455:2")
        await asyncio.sleep(0.05)
        assert not session.connected
        assert "reset" in session.error
        await session.close()
        assert peer.closed and session.tasks == []

    asyncio.run(scenario())


def test_serial_open_deasserts_control_lines_before_open(monkeypatch):
    class SerialFixture:
        def __init__(self, *, port, baudrate, timeout, write_timeout, exclusive):
            assert port is None
            assert (baudrate, timeout, write_timeout, exclusive) == (115200, 0.1, 1, True)
            self.port = port
            self.dtr = self.rts = True
            self.open_calls = 0

        def open(self):
            assert self.port == "fixture-port"
            assert self.dtr is False and self.rts is False
            self.open_calls += 1

    monkeypatch.setattr(nodes.serial, "Serial", SerialFixture)
    assert nodes.open_serial("fixture-port").open_calls == 1


def test_enrollment_binds_new_boot_and_keeps_ownership_during_health_checks():
    async def scenario():
        old, new = FirmwarePeer(), FirmwarePeer()
        new.identity["boot_id"] = "esp-001122334455:2"
        new.status_override["reset_cause"] = "esp_reset_reason_11"
        session = NodeSession("A", lambda *_: None, {"old": old, "new": new}.__getitem__)
        try:
            await session.connect("old")
            previous = session.last_boot_binding.copy()
            await session.connect("new")
            assert old.closed and session.previous_boot_binding == previous
            current = session.last_boot_binding
            assert current["device_id"] == previous["device_id"]
            assert current["boot_id"] == new.identity["boot_id"]
            assert current["connection_id"] != previous["connection_id"]
            assert session.health.reset_cause == "esp_reset_reason_11"

            uptime = session.health.uptime_us
            for _ in range(3):
                await session.request("control.keepalive")
                status = await session.request("status.get")
                assert status["node_role"] == "A" and status["state"] == "idle"
                assert status["uptime_us"] > uptime
                assert session.connected and session.last_boot_binding == current
                uptime = status["uptime_us"]

            commands = [v2.Command.model_validate_json(wire) for wire in new.writes]
            assert [command.name for command in commands[:3]] == [
                "hello",
                "control.claim",
                "status.get",
            ]
            assert commands[0].target_boot_id is None
            assert all(command.target_boot_id == current["boot_id"] for command in commands[1:])
        finally:
            await session.close()
        assert new.closed

    asyncio.run(scenario())


def test_cancelling_enrollment_closes_port_returned_by_pending_open():
    async def scenario():
        peer = FirmwarePeer()
        loop = asyncio.get_running_loop()
        opening = asyncio.Event()
        return_port = Event()

        def opener(_):
            loop.call_soon_threadsafe(opening.set)
            assert return_port.wait(timeout=2)
            return peer

        session = NodeSession("A", lambda *_: None, opener)
        enrollment = asyncio.create_task(session.connect("fixture-port"))
        try:
            async with asyncio.timeout(2):
                await opening.wait()
                enrollment.cancel()
                await asyncio.sleep(0)
                enrollment.cancel()
                assert not enrollment.done()
                return_port.set()
                with pytest.raises(asyncio.CancelledError):
                    await enrollment
            assert peer.closed and not peer.writes
            assert session.serial is None and session.connection_state == "disconnected"
        finally:
            return_port.set()
            await session.close()

    asyncio.run(scenario())


def test_cancelling_enrollment_releases_only_after_pending_claim_write_finishes():
    async def scenario():
        loop = asyncio.get_running_loop()
        claim_started = asyncio.Event()
        finish_claim = Event()
        claim_written = Event()

        class ClaimPeer(FirmwarePeer):
            def write(self, wire):
                name = v2.Command.model_validate_json(wire).name
                if name == "control.claim":
                    loop.call_soon_threadsafe(claim_started.set)
                    assert finish_claim.wait(timeout=2)
                    self.drop_once = True
                    count = super().write(wire)
                    claim_written.set()
                    return count
                if name == "control.release":
                    assert claim_written.is_set()
                return super().write(wire)

        peer = ClaimPeer()
        session = NodeSession("A", lambda *_: None, lambda _: peer)
        enrollment = asyncio.create_task(session.connect("fixture-port"))
        try:
            async with asyncio.timeout(2):
                await claim_started.wait()
                enrollment.cancel()
                await asyncio.sleep(0)
                assert not enrollment.done()
                finish_claim.set()
                with pytest.raises(asyncio.CancelledError):
                    await enrollment
            assert peer.closed and not session.connected
            assert session.connection_state == "disconnected" and not session.pending
            commands = [v2.Command.model_validate_json(wire) for wire in peer.writes]
            assert [command.name for command in commands] == [
                "hello",
                "control.claim",
                "control.release",
            ]
            assert commands[-1].client_id == commands[-2].client_id
            assert commands[-1].target_boot_id == peer.identity["boot_id"]
        finally:
            finish_claim.set()
            await session.close()

    asyncio.run(scenario())


def test_failed_enrollment_keeps_original_error_when_port_close_fails(monkeypatch):
    async def scenario():
        peer = FirmwarePeer()
        session = NodeSession("A", lambda *_: None, lambda _: peer)

        async def reject_hello(name, *args, **kwargs):
            assert name == "hello"
            raise ValueError("hello rejected")

        def failed_close():
            raise OSError("fixture port close failed")

        try:
            with monkeypatch.context() as patch:
                patch.setattr(session, "request", reject_hello)
                patch.setattr(peer, "close", failed_close)
                with pytest.raises(ValueError, match="hello rejected.*fixture port close failed"):
                    await session.connect("fixture-port")
                assert session.error == "hello rejected"
                assert session.connection_state == "error"
                assert session.serial is peer and not session.connected
        finally:
            await session.close(release=False)

    asyncio.run(scenario())


def test_failed_status_after_claim_releases_enrollment():
    async def scenario():
        peer = FirmwarePeer()
        peer.status_override["state"] = "invalid"
        session = NodeSession("A", lambda *_: None, lambda _: peer)
        with pytest.raises(ValueError, match="Node A:"):
            await session.connect("fixture-port")
        assert peer.closed and not session.connected
        assert session.connection_state == "error" and not session.pending
        close = v2.Command.model_validate_json(peer.writes[-1])
        assert close.name == "control.release" and close.target_boot_id == peer.identity["boot_id"]

    asyncio.run(scenario())


def test_incompatible_firmware_releases_port():
    async def scenario():
        peer = FirmwarePeer()
        peer.identity["schema_sha256"] = "incompatible"
        session = NodeSession("A", lambda *_: None, lambda _: peer)
        with pytest.raises(ValueError, match="schema mismatch"):
            await session.connect("test-port")
        assert peer.closed and not session.connected and not session.tasks

    asyncio.run(scenario())


class ArtifactPeer(FirmwarePeer):
    """Protocol replies only; this isolated peer implements no file storage."""

    def __init__(self, advertised=True):
        super().__init__()
        self.identity["schema_sha256"] = control_v2.schema_digest()
        self.examples = json.loads(
            (
                Path(__file__).resolve().parents[2] / "contracts/v2/artifact_examples.json"
            ).read_text()
        )
        self.override_result = None
        if advertised:
            self.identity["capabilities"]["resource_limits"]["artifact_transfer"] = deepcopy(
                self.examples["capability_example"]
            )

    def write(self, wire):
        command = v2.Command.model_validate(json.loads(wire))
        if command.name not in artifacts.ARGUMENTS:
            self.status_override["capability_availability"] = deepcopy(
                self.identity["capabilities"]
            )
            return super().write(wire)
        self.writes.append(wire)
        if self.drop_once:
            self.drop_once = False
            return len(wire)
        result = deepcopy(
            next(e["result"] for e in self.examples["valid"] if e["name"] == command.name)
        )
        if self.override_result:
            result.update(self.override_result)
        self.queue.put(
            v2.encode(
                v2.Reply(
                    command_id=command.command_id,
                    command_seq=command.command_seq,
                    device_id=self.identity["device_id"],
                    boot_id=self.identity["boot_id"],
                    uptime_us=self.uptime_us,
                    ok=True,
                    result=result,
                    error=None,
                )
            )
        )
        return len(wire)


def test_missing_artifact_support_blocks_without_serial_write_or_sequence_change():
    async def scenario():
        for peer in (FirmwarePeer(), ArtifactPeer(advertised=False)):
            session = NodeSession("A", lambda *_: None, lambda _, active_peer=peer: active_peer)
            await session.connect("test-port")
            try:
                original_writes, sequence = len(peer.writes), session.sequence
                for name in artifacts.ARGUMENTS:
                    with pytest.raises(ValueError, match="MISSING_CAPABILITY"):
                        await session.request(name)
                assert len(peer.writes) == original_writes and session.sequence == sequence
            finally:
                await session.close()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "update",
    [
        {"schema_sha256": "0" * 64},
        {"profile": "unknown"},
        {"artifact_chunk_bytes": True},
        {"commands": ["artifact.list", "artifact.list"]},
    ],
)
def test_invalid_artifact_advertisement_cannot_enable_writes(update):
    async def scenario():
        peer = ArtifactPeer()
        peer.identity["capabilities"]["resource_limits"]["artifact_transfer"].update(update)
        session = NodeSession("A", lambda *_: None, lambda _: peer)
        await session.connect("test-port")
        try:
            count = len(peer.writes)
            with pytest.raises(ValueError, match="UNSUPPORTED_VERSION"):
                await session.request("artifact.list")
            assert len(peer.writes) == count
        finally:
            await session.close()

    asyncio.run(scenario())


def test_session_checks_advertised_command_subset_and_lower_limits():
    async def scenario():
        peer = ArtifactPeer()
        descriptor = peer.identity["capabilities"]["resource_limits"]["artifact_transfer"]
        descriptor.update(commands=["artifact.list", "artifact.put"], artifact_chunk_bytes=4)
        session = NodeSession("A", lambda *_: None, lambda _: peer)
        await session.connect("test-port")
        try:
            count = len(peer.writes)
            with pytest.raises(ValueError, match="MISSING_CAPABILITY"):
                await session.request(
                    "artifact.get",
                    {
                        "artifact_id": "33333333-3333-4333-8333-333333333333",
                        "offset": 0,
                        "length_bytes": 1,
                    },
                )
            args = next(e["args"] for e in peer.examples["valid"] if e["name"] == "artifact.put")
            with pytest.raises(ValueError, match="advertised chunk limit"):
                await session.request("artifact.put", args)
            assert len(peer.writes) == count
            assert len((await session.request("artifact.list"))["artifacts"]) == 1
        finally:
            await session.close()

    asyncio.run(scenario())


def test_supported_session_validates_messages_and_can_recover_from_bad_replies():
    async def scenario():
        peer = ArtifactPeer()
        session = NodeSession("A", lambda *_: None, lambda _: peer)
        await session.connect("test-port")
        try:
            assert session.wire_profile == "node_control"
            for example in peer.examples["valid"]:
                assert await session.request(example["name"], example["args"]) == example["result"]
            get = next(e for e in peer.examples["valid"] if e["name"] == "artifact.get")
            peer.override_result = {"artifact_id": "44444444-4444-4444-8444-444444444444"}
            with pytest.raises(ValueError, match="artifact ID"):
                await session.request("artifact.get", get["args"])
            peer.override_result = {"crc32": "00000000"}
            with pytest.raises(ValueError, match="CRC-32"):
                await session.request("artifact.get", get["args"])
            peer.override_result = None
            assert await session.request("artifact.get", get["args"]) == get["result"]
        finally:
            await session.close()

    asyncio.run(scenario())


def test_live_health_can_withdraw_artifact_support_or_lower_its_limits():
    async def scenario():
        peer = ArtifactPeer()
        session = NodeSession("A", lambda *_: None, lambda _: peer)
        await session.connect("test-port")
        try:
            current = session.health.capability_availability.resource_limits
            descriptor = current.pop("artifact_transfer")
            count = len(peer.writes)
            with pytest.raises(ValueError, match="MISSING_CAPABILITY"):
                await session.request("artifact.list")
            assert len(peer.writes) == count
            current["artifact_transfer"] = {**descriptor, "artifact_chunk_bytes": 4}
            args = next(e["args"] for e in peer.examples["valid"] if e["name"] == "artifact.put")
            with pytest.raises(ValueError, match="advertised chunk limit"):
                await session.request("artifact.put", args)
            assert len(peer.writes) == count
            current["artifact_transfer"] = descriptor
            assert len((await session.request("artifact.list"))["artifacts"]) == 1
        finally:
            await session.close()

    asyncio.run(scenario())


def test_artifact_read_retries_use_fresh_identity_but_mutations_reuse_exact_wire():
    async def scenario():
        peer = ArtifactPeer()
        session = NodeSession("A", lambda *_: None, lambda _: peer)
        await session.connect("test-port")
        try:
            for name, same_wire in (("artifact.get", False), ("artifact.put", True)):
                example = next(e for e in peer.examples["valid"] if e["name"] == name)
                peer.drop_once = True
                assert (
                    await session.request(name, example["args"], timeout=0.03) == example["result"]
                )
                assert (peer.writes[-1] == peer.writes[-2]) is same_wire
                first, second = (json.loads(w) for w in peer.writes[-2:])
                if not same_wire:
                    assert first["command_id"] != second["command_id"]
                    assert second["command_seq"] == first["command_seq"] + 1
        finally:
            await session.close()

    asyncio.run(scenario())


def test_forced_close_waits_for_in_flight_serial_write():
    async def scenario():
        loop = asyncio.get_running_loop()
        writing, closing = asyncio.Event(), asyncio.Event()
        finish_write = Event()
        write_finished = Event()

        class BusyPeer(FirmwarePeer):
            def write(self, wire):
                if v2.Command.model_validate_json(wire).name == "control.keepalive":
                    loop.call_soon_threadsafe(writing.set)
                    assert finish_write.wait(timeout=3)
                    try:
                        return super().write(wire)
                    finally:
                        write_finished.set()
                return super().write(wire)

            def close(self):
                loop.call_soon_threadsafe(closing.set)
                assert write_finished.is_set(), "transport closed during serial write"
                super().close()

        peer = BusyPeer()
        session = NodeSession("A", lambda *_: None, lambda _: peer)
        await session.connect("fixture-port")
        request = asyncio.create_task(session.request("control.keepalive", timeout=0.2, retries=0))
        disconnect = None
        try:
            async with asyncio.timeout(3):
                await writing.wait()
                disconnect = asyncio.create_task(session.close(release=False))
                assert not (await asyncio.wait({disconnect}, timeout=0.05))[0]
                assert not closing.is_set()
                finish_write.set()
                await disconnect
                assert peer.closed and session.serial is None
        finally:
            finish_write.set()
            await asyncio.gather(
                request, *([disconnect] if disconnect else []), return_exceptions=True
            )
            await session.close(release=False)

    asyncio.run(scenario())
