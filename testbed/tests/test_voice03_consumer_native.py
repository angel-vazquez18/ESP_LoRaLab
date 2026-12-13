"""Exercise the installed receiver reader on real native control and archive paths."""

import asyncio
import ctypes as C
from hashlib import sha256
from uuid import uuid4

import pytest
from test_codec_decode_native import encoded_source
from test_codec_encode_native import readback
from test_fixed_source_rf_native import Producer, fixed_prepare
from test_node_audio_host import AutoAudio
from test_node_control_native import NativeNode, NativeSerial, build_native_library
from test_node_control_native import native_library as native_library
from test_protected_rf_execution_native import sent
from test_secure_replay_native import KEY_A, KEY_B
from test_time02_production_provider import _PRESET, _PROVISION, _Provider
from test_time02_production_provider import production_ports as production_ports

from lora_testbed import voice03_consumer_v1 as consumer
from lora_testbed.nodes import NodeSession
from lora_testbed.paths import REPOSITORY_ROOT
from lora_testbed.radio_runs import FixedRateRadioRunRequest
from lora_testbed.source_protocol_v2 import Report
from lora_testbed.time02_clock_bootstrap_v1 import schema_digest as bootstrap_digest
from lora_testbed.time02_clock_describe_v1 import schema_digest as describe_digest
from lora_testbed.time02_owned_clock_v1 import schema_digest as clock_digest

SESSION = "0102030405060708"
MAPPING_LIFETIME_US = 2_000_000
PULSE_US = 100_000


@pytest.fixture(scope="session")
def consumer_library(tmp_path_factory):
    main = REPOSITORY_ROOT / "firmware/lora_node/main"
    return build_native_library(
        tmp_path_factory.mktemp("voice03-consumer"),
        "-DLORALAB_VOICE03_CONSUMER_ENABLED=1",
        "-DLORALAB_CLOCK_LOAD_ENABLED=1",
        "-DCONFIG_LORALAB_BOARD_HOMAR_C5=1",
        "-DCONFIG_LORALAB_LAB_PRODUCERS=1",
        str(main / "radio/voice_consumer_observation.c"),
        str(main / "timing/clock_load.c"),
    )


def install_clock(node, port):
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
    install = node.lib.node_control_install_clock
    install.argtypes = [C.c_void_p, C.POINTER(_Provider)]
    install.restype = C.c_bool
    assert install(node.node, C.byref(provider))
    node.consumer_clock_provider = provider


def success(node, name, args=None, **updates):
    reply = node.request(name, args, **updates)
    assert reply["ok"], reply.get("error")
    return reply["result"]


class ReceiverPair:
    def __init__(self, lib, clock):
        self.lib = lib
        self.clock = clock
        self.worker = Producer(lib)
        self.sender = NativeNode(
            lib, radio=lib.native_radio_create(), source_worker=self.worker.port
        )
        self.receiver = NativeNode(lib, radio=lib.native_radio_create(), device="esp-66778899aabb")
        install_clock(self.receiver, self.clock)
        self.calibration = str(uuid4())
        self.recorded = self.drained = self.generation = 0
        self.next_edge_us = None
        self.lib.native_radio_generation.argtypes = [C.c_void_p]
        self.lib.native_radio_generation.restype = C.c_uint

    def prepare(self):
        self.sender.claim()
        identifier, source = encoded_source(self.sender)
        self.source_bytes = readback(self.sender, identifier, 1200)
        self.run, revisions, _ = fixed_prepare({"A": self.sender, "B": self.receiver}, source)
        self.prepare_clock(revisions["B"])
        success(self.receiver, "run.arm", {"config_revision": revisions["B"]}, run_id=self.run)
        success(self.sender, "run.arm", {"config_revision": revisions["A"]}, run_id=self.run)
        success(self.sender, "run.start", {"config_revision": revisions["A"]}, run_id=self.run)

    def clock_request(self, name, **args):
        return success(
            self.receiver,
            f"clock.{name}",
            {"calibration_id": self.calibration, **args},
            run_id=self.run,
        )

    def prepare_clock(self, revision):
        origin = self.receiver.time
        self.clock.set_clock(origin, False)
        self.next_edge_us = origin + PULSE_US

        def identity(node):
            return {
                "device_id": node.platform.device_id.decode(),
                "boot_id": node.boot_id,
                "capture_id": str(uuid4()),
            }

        self.endpoints = {"a": identity(self.sender), "b": identity(self.receiver)}
        epoch = {
            "run_id": self.run,
            "session_id": SESSION,
            "calibration_id": self.calibration,
            "role": "B",
            "configuration_sha256": "aa" * 32,
            "config_revision": revision,
            "deadline_local_us": origin + 110_000_000,
            **self.endpoints,
        }
        success(self.receiver, "clock.prepare", {"epoch": epoch}, run_id=self.run)
        self.clock_request("arm", count=0, interval_us=PULSE_US)
        self.advance(origin + 32 * PULSE_US)
        self.install_mapping()
        success(self.receiver, "control.keepalive")

    def advance(self, tick):
        while self.next_edge_us is not None and self.next_edge_us <= tick:
            self.clock.set_clock(self.next_edge_us, True)
            self.next_edge_us += PULSE_US
            self.recorded += 1
        self.clock.set_clock(tick, False)
        self.receiver.tick(tick - self.receiver.time)
        return self.receiver.drain()

    def install_mapping(self):
        while self.drained < self.recorded:
            rows = self.clock_request("page", first_index=self.drained, limit=8)["page"]["edges"]
            assert rows
            self.drained += len(rows)
        self.clock_request(
            "install",
            reference_device_id=self.endpoints["a"]["device_id"],
            reference_boot_id=self.endpoints["a"]["boot_id"],
            scale={"whole": 1, "fraction": 0, "denominator": 1},
            offset_us={"whole": 0, "fraction": 0, "denominator": 1},
            uncertainty_us=20,
            pulse_index=self.drained - 1,
            update_local_us=self.next_edge_us - PULSE_US,
            valid_until_us=self.next_edge_us - PULSE_US + MAPPING_LIFETIME_US,
            bounds_evidence_sha256="bb" * 32,
            activation_receipt_version=1,
        )

    def publish(self, message_id):
        """Advance only the source by a full clip, delivering the normal protected frames."""
        for index in range(200):
            self.worker.step(self.sender.time + 20_000)
            self.sender.tick(20_000)
            self.sender.drain()
            if index % 100 == 0:
                success(self.sender, "control.keepalive")
            current = self.lib.native_radio_generation(self.sender.radio)
            if current == self.generation:
                continue
            self.generation = current
            frame = sent(self.sender)
            assert int.from_bytes(frame[20:24], "big") == message_id
            self.lib.native_radio_inject(self.receiver.radio, frame, len(frame), 2)
            records = self.advance(self.receiver.time + 1000)
            self.lib.native_radio_tx_done(self.sender.radio)
            for record in records:
                if record.get("name") == "message.result":
                    assert record["data"]["status"] == "delivered"
                    return record["data"]
        pytest.fail("The verified source clip did not publish")

    def schedule(self, rows, *, end_us=None):
        return {
            "session_id": SESSION,
            "calibration_id": self.calibration,
            "window_start_us": rows[0][1],
            "window_end_us": end_us or rows[-1][2] + 1,
            "deadlines": [
                {"message_id": slot, "due_us": due, "latest_us": latest}
                for slot, due, latest in rows
            ],
        }

    def page(self, offset=0, limit=4):
        args = consumer.ConsumerPageArgs(session_id=SESSION, offset=offset, limit=limit)
        return consumer.ConsumerPageResult.model_validate(
            success(self.receiver, consumer.PAGE, args.model_dump(), run_id=self.run)
        )

    def stop(self):
        success(self.receiver, "run.stop", {"reason": "operator"}, run_id=self.run)

    def close(self):
        self.receiver.close()
        self.sender.close()


@pytest.fixture
def pair(consumer_library, production_ports):
    fixture = ReceiverPair(consumer_library, production_ports["B"])
    try:
        yield fixture
    finally:
        fixture.close()


def test_owned_receiver_consumes_exact_archive_and_retains_independent_misses(pair):
    pair.prepare()
    receiver = pair.receiver
    epoch = receiver.time
    args = consumer.ConsumerArmArgs.model_validate(
        pair.schedule(
            [
                (2, epoch + 100_000, epoch + 110_000),
                (1, epoch + 200_000, epoch + 210_000),
                (3, epoch + 300_000, epoch + 301_000),
                (4, epoch + 400_000, epoch + 405_000),
                (5, epoch + 2_600_000, epoch + 2_610_000),
            ]
        )
    )
    armed = consumer.ConsumerArmResult.model_validate(
        success(receiver, consumer.ARM, args.model_dump(), run_id=pair.run)
    )
    assert armed.session_id == SESSION and armed.total_rows == 5
    query = {"session_id": SESSION, "offset": 0, "limit": 4}
    assert not receiver.request(consumer.PAGE, query, run_id=pair.run)["ok"]
    assert not receiver.request("artifact.list")["ok"]

    pair.advance(epoch + 100_000)
    assert pair.publish(1)["sha256"] == sha256(pair.source_bytes).hexdigest()
    pair.advance(epoch + 210_000)  # Inclusive latest tick is a valid read.
    assert pair.publish(2)["message_id"] == 2  # Publication cannot change demand 2's underflow.
    pair.advance(epoch + 350_000)
    pair.advance(epoch + 400_000)
    pair.advance(epoch + 1_700_000)
    pair.install_mapping()
    pair.advance(epoch + 2_600_000)
    pair.stop()

    first, last = pair.page(), pair.page(4)
    assert (first.state, first.next_offset, last.state, last.next_offset) == (
        "complete",
        4,
        "complete",
        5,
    )
    rows = first.rows + last.rows
    assert [(row.message_id, row.result, row.ready_slots) for row in rows] == [
        (2, "underflow", 0),
        (1, "consumed", 1),
        (3, "missed_deadline", None),
        (4, "underflow", 2),
        (5, "underflow", 2),
    ]
    assert [row.observed_us for row in rows] == [
        epoch + dt for dt in (100_000, 210_000, 350_000, 400_000, 2_600_000)
    ]
    assert [row.sha256 for row in rows] == [
        None,
        sha256(pair.source_bytes).hexdigest(),
        None,
        None,
        None,
    ]
    summary = Report.model_validate(success(receiver, "run.source", run_id=pair.run))
    assert summary.delivered_message_ids == [1, 2]
    archive = readback(receiver, summary.archive_artifact_id, 24_000)
    assert archive == pair.source_bytes * 2 + bytes(21_600)
    assert summary.archive_sha256 == sha256(archive).hexdigest()
    assert pair.page() == first
    success(receiver, "session.close", run_id=pair.run)
    assert not receiver.request(consumer.PAGE, query, run_id=pair.run)["ok"]


@pytest.mark.parametrize("finish", ["before_arm", "stop", "expired_clock", "close_during_readback"])
def test_stop_and_clock_expiry_fence_the_archive_but_preserve_owned_terminal_prefix(pair, finish):
    pair.prepare()
    receiver = pair.receiver
    origin = receiver.time
    args = pair.schedule(
        [(1, origin + 100_000, origin + 101_000), (2, origin + 2_500_000, origin + 2_501_000)]
    )
    page = {"session_id": SESSION, "offset": 0, "limit": 4}
    if finish == "before_arm":
        pair.stop()
        assert not receiver.request(consumer.ARM, args, run_id=pair.run)["ok"]
        assert not receiver.request(consumer.PAGE, page, run_id=pair.run)["ok"]
        return
    command = receiver.command(consumer.ARM, args, run_id=pair.run)
    accepted = receiver.send(command)[0]
    assert accepted["ok"] and receiver.send(command)[0] == accepted
    pair.advance(origin + 100_000)
    if finish == "expired_clock":
        pair.advance(origin + MAPPING_LIFETIME_US + 1)
        assert pair.page().state == "stopped"
    pair.stop()
    stopped = pair.page(limit=1)
    assert stopped.state == "stopped" and stopped.rows[0].result == "underflow"
    assert not receiver.send(command)[0]["ok"]
    if finish == "close_during_readback":
        success(receiver, "session.close", run_id=pair.run)
        pair.advance(origin + 2_500_000)
        assert not receiver.request(consumer.PAGE, {**page, "offset": 1}, run_id=pair.run)["ok"]
    else:
        pair.advance(origin + 2_500_000)
        [unobserved] = pair.page(1).rows
        assert unobserved.result == "unobserved" and unobserved.observed_us is None


def test_scope_and_half_open_window_are_enforced_at_the_receiver(pair):
    pair.prepare()
    receiver = pair.receiver
    origin = receiver.time
    args = pair.schedule([(1, origin + 100_000, origin + 100_001)])
    for changed, updates in (
        ({**args, "session_id": "1000000000000000"}, {}),
        ({**args, "calibration_id": str(uuid4())}, {}),
        ({**args, "deadlines": args["deadlines"] * 2}, {}),
        ({**args, "window_end_us": args["deadlines"][0]["latest_us"]}, {}),
        ({**args, "window_end_us": origin + 110_000_000}, {}),
        (args, {"target_boot_id": "esp-66778899aabb:999"}),
        (args, {"run_id": str(uuid4())}),
        (args, {"client": str(uuid4())}),
    ):
        assert not receiver.request(consumer.ARM, changed, **({"run_id": pair.run} | updates))["ok"]
    pair.advance(origin + 100_000)
    assert not receiver.request(consumer.ARM, args, run_id=pair.run)["ok"]


@pytest.mark.parametrize("feature", ["default", "no_clock", "installed"])
def test_descriptor_truthfulness_and_typed_serial_enrollment(
    native_library, consumer_library, production_ports, feature
):
    async def scenario():
        lib = native_library if feature == "default" else consumer_library
        audio = AutoAudio()
        worker = Producer(lib)
        transport = NativeSerial(
            lib,
            radio=lib.native_radio_create(),
            boot=2**32 - 1,
            audio=audio.port,
            ptt=lambda _: False,
            display=lambda *_: None,
            display_status=lambda _: 1,
            source_worker=worker.port,
            lab_faults=True,
        )
        if feature != "no_clock":
            install_clock(transport.core, production_ports["A"])
        session = NodeSession("A", lambda *_: None, lambda _: transport)
        try:
            await session.connect("isolated-voice03-consumer")
            for caps in (session.identity.capabilities, session.health.capability_availability):
                assert caps.clock_sync is (feature != "no_clock")
                assert caps.resource_limits["execution_limits"].get("voice03_consumer", False) is (
                    feature == "installed"
                )
            if feature == "installed":
                claim = consumer.ConsumerCapabilities.model_validate(
                    await session.request(consumer.DESCRIBE)
                )
                assert claim.schema_sha256 == consumer.schema_digest()
                enrolled = [
                    row["record"]
                    for row in session.enrollment_receipt["trace"]
                    if row["direction"] == "host_to_node"
                ]
                assert any(command["name"] == consumer.DESCRIBE for command in enrolled)
            else:
                with pytest.raises(ValueError, match="capability is unavailable"):
                    await session.request(consumer.DESCRIBE)
        finally:
            await session.close()

    asyncio.run(scenario())


def test_typed_session_arms_and_drains_a_real_receiver_journal(consumer_library, production_ports):
    async def scenario():
        lib = consumer_library
        port = production_ports["B"]
        transport = NativeSerial(lib, radio=lib.native_radio_create(), device="esp-66778899aabb")
        node = transport.core
        node.realtime = False
        install_clock(node, port)
        session = NodeSession("B", lambda *_: None, lambda _: transport)
        run, calibration = str(uuid4()), str(uuid4())
        peer, boot = "esp-001122334455", "esp-001122334455:1"
        trace = []

        async def command(name, args=None):
            return await session.request(name, args, run_id=run, on_record=trace.append)

        try:
            await session.connect("isolated-voice03-owned-rx")
            await command(
                "session.open",
                {
                    "session_id": SESSION,
                    "peer_device_id": peer,
                    "peer_boot_id": boot,
                    "security": "aes128_gcm",
                    "tx_key_hex": KEY_B.hex(),
                    "rx_key_hex": KEY_A.hex(),
                },
            )
            request = FixedRateRadioRunRequest(
                direction="A_TO_B", source_artifact_id=str(uuid4()), expected_sha256="cc" * 32
            )
            applied = await session.request(
                "config.set",
                {"radio": request.radio.model_dump(), "link": request.link.model_dump()},
            )
            revision = applied["config_revision"]
            await command(
                "run.prepare",
                {"spec": request.plan().spec.model_dump(), "budget": request.budget()},
            )
            await session.request("status.get")
            port.set_clock(node.time, False)
            await command(
                "clock.prepare",
                {
                    "epoch": {
                        "run_id": run,
                        "session_id": SESSION,
                        "calibration_id": calibration,
                        "role": "B",
                        "configuration_sha256": "aa" * 32,
                        "config_revision": revision,
                        "deadline_local_us": node.time + 110_000_000,
                        "a": {"device_id": peer, "boot_id": boot, "capture_id": str(uuid4())},
                        "b": {
                            "device_id": node.platform.device_id.decode(),
                            "boot_id": node.boot_id,
                            "capture_id": str(uuid4()),
                        },
                    }
                },
            )
            await command(
                "clock.arm", {"calibration_id": calibration, "count": 32, "interval_us": PULSE_US}
            )
            with transport.lock:
                for _ in range(32):
                    node.time += PULSE_US
                    port.set_clock(node.time, True)
                transport._pump()
            for offset in range(0, 32, 8):
                await command(
                    "clock.page", {"calibration_id": calibration, "first_index": offset, "limit": 8}
                )
            await command(
                "clock.install",
                {
                    "calibration_id": calibration,
                    "reference_device_id": peer,
                    "reference_boot_id": boot,
                    "scale": {"whole": 1, "fraction": 0, "denominator": 1},
                    "offset_us": {"whole": 0, "fraction": 0, "denominator": 1},
                    "uncertainty_us": 20,
                    "pulse_index": 31,
                    "update_local_us": node.time,
                    "valid_until_us": node.time + MAPPING_LIFETIME_US,
                    "bounds_evidence_sha256": "bb" * 32,
                },
            )
            await command("run.arm", {"config_revision": revision})
            due = node.time + PULSE_US
            armed = await command(
                consumer.ARM,
                {
                    "session_id": SESSION,
                    "calibration_id": calibration,
                    "window_start_us": due,
                    "window_end_us": due + 1,
                    "deadlines": [{"message_id": 1, "due_us": due, "latest_us": due}],
                },
            )
            assert armed["state"] == "active" and armed["session_id"] == SESSION
            with transport.lock:
                node.time = due
                port.set_clock(due, False)
                transport._pump()
            await command("run.stop", {"reason": "operator"})
            page = await command(consumer.PAGE, {"session_id": SESSION, "offset": 0, "limit": 1})
            assert page["rows"] == [
                {
                    "message_id": 1,
                    "due_us": due,
                    "latest_us": due,
                    "observed_us": due,
                    "ready_slots": 0,
                    "sha256": None,
                    "result": "underflow",
                }
            ]
            await command("session.close")
            with pytest.raises(ValueError, match="current RF owner"):
                await command(consumer.PAGE, {"session_id": SESSION, "offset": 0, "limit": 1})
            assert [
                item["record"].get("name") for item in trace if item["direction"] == "host_to_node"
            ][-4:] == [consumer.ARM, "run.stop", consumer.PAGE, "session.close"]
        finally:
            await session.close()

    asyncio.run(scenario())
