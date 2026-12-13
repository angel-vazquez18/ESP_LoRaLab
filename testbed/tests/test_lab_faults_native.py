"""Fixed lab producers through the real node dispatcher and paired radio fixtures."""

from hashlib import sha256
from uuid import uuid4

import pytest
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from test_lab_fault_commands_native import LabPair
from test_node_control_native import build_native_library
from test_node_control_native import native_library as native_library
from test_numbered_rf_native import retire_message
from test_secure_replay_native import KEY_A, KEY_B

from lora_testbed import lab_producers_v2 as lab
from lora_testbed.experiments_v2 import KnownDataPlan, KnownDataSpec, Link, known_data, preview
from lora_testbed.run_protocol_v2 import Prepare


@pytest.fixture(scope="session")
def producer_library(tmp_path_factory):
    return build_native_library(
        tmp_path_factory.mktemp("firmware-fixed-lab"), "-DCONFIG_LORALAB_LAB_PRODUCERS=1"
    )


def observations(records, name):
    return [row["data"] for row in records if row.get("name") == name]


class ProducerPair(LabPair):
    def open(self, direction, *, reliable=False):
        self.source, self.target = direction[0], direction[-1]
        self.plan = KnownDataPlan(
            link=Link(
                fragment_payload_bytes=160 if reliable else 64,
                ack_mode="stop_wait" if reliable else "none",
                max_retries=1 if reliable else 0,
            ),
            spec=KnownDataSpec(
                message_count=1,
                message_bytes=321 if reliable else 64,
                security="aes128_gcm",
                max_duration_ms=15000,
                direction=direction,
            ),
        )
        self.injection = str(uuid4())
        for role, peer in (("A", "esp-66778899aabb"), ("B", "esp-001122334455")):
            node = self.node(role)
            assert node.request("control.claim", {"node_role": role})["ok"]
            own_key, peer_key = (KEY_A, KEY_B) if role == "A" else (KEY_B, KEY_A)
            assert node.request(
                "session.open",
                {
                    "session_id": self.session,
                    "peer_device_id": peer,
                    "peer_boot_id": f"{peer}:1",
                    "security": "aes128_gcm",
                    "tx_key_hex": own_key.hex(),
                    "rx_key_hex": peer_key.hex(),
                },
                run_id=self.run,
            )["ok"]
            configured = node.request(
                "config.set", {"radio": {}, "link": self.plan.link.model_dump()}
            )
            assert configured["ok"], configured
            self.revisions[role] = configured["result"]["config_revision"]

    def arm_producer(self, role, effect, retention_ms=600000):
        args = lab.Arm(
            injection_id=self.injection,
            effect=effect,
            source_role=self.source,
            retention_ms=retention_ms,
        ).model_dump()
        return self.node(role).request(lab.ARM, args, run_id=self.run)

    def status(self, role):
        reply = self.node(role).request(lab.STATUS, {}, run_id=self.run)
        assert reply["ok"], reply
        return lab.Status.model_validate(reply["result"])

    def fire(self, role, *, injection=None):
        return self.node(role).request(
            lab.FIRE, {"injection_id": injection or self.injection}, run_id=self.run
        )

    def prepare_member(self, number=None, fault_budget=0):
        budget = preview(self.plan)["timing"]["budget"]
        budget["fault_budget_us"] = fault_budget
        budget["reassembly_timeout_us"] += fault_budget
        for role in "AB":
            node = self.node(role)
            assert node.request("control.keepalive")["ok"]
            args = Prepare(spec=self.plan.spec, budget=budget, message_id=number).model_dump(
                exclude_none=True
            )
            result = node.request("run.prepare", args, run_id=self.run)
            assert result["ok"], result
            self.tick(role)

    def finish_ack(self, data):
        origin = self.tx_done(self.source)
        [attempt] = observations(origin, "tx.attempt")
        self.inject(self.target, data)
        self.tick(self.target, 20001)
        ack = self.sent(self.target)
        target_events = self.tx_done(self.target)
        source_events = self.inject(self.source, ack, advance=4000)
        return ack, attempt, target_events, source_events


def test_producer_profile_defaults_off_even_on_legacy_lab_image(native_library):
    pair = ProducerPair(native_library)
    try:
        pair.open("A_TO_B")
        caps = pair.a.request("hello")["result"]["capabilities"]
        assert caps["fault_injection"]
        assert "lab_producers" not in caps["resource_limits"]
        assert pair.arm_producer("A", "numbered_replay")["error"]["code"] == "MISSING_CAPABILITY"
    finally:
        pair.close()


@pytest.mark.parametrize("direction", ["A_TO_B", "B_TO_A"])
def test_full_replay_window_sends_only_private_retained_original(producer_library, direction):
    pair = ProducerPair(producer_library)
    try:
        pair.open(direction)
        cap = pair.node(pair.source).request("hello")["result"]["capabilities"]["resource_limits"]
        assert (
            lab.Capability.model_validate(cap["lab_producers"]).schema_sha256 == lab.schema_digest()
        )
        assert not pair.arm_producer(pair.target, "numbered_replay")["ok"]
        assert pair.arm_producer(pair.source, "numbered_replay")["ok"]
        assert not pair.fire(pair.source)["ok"]
        for number in range(1, 133):
            pair.prepare_member(number, fault_budget=2_000_000 if number == 131 else 0)
            pair.arm_and_start()
            frame = pair.sent(pair.source)
            [attempt] = observations(pair.tx_done(pair.source), "tx.attempt")
            assert attempt["frame_seq"] == attempt["message_id"] == number
            assert attempt["attempt_index"] == 1 and attempt["status"] == "completed"
            assert attempt["wire_sha256"] == sha256(frame).hexdigest()
            if number == 1:
                original = frame
                retained = pair.status(pair.source).retained
                assert retained is not None and retained.sha256 == sha256(original).hexdigest()
            result = pair.inject(pair.target, frame)
            [delivery] = observations(result, "message.result")
            expected = known_data(743, number, 64)
            assert (delivery["status"], delivery["message_id"], delivery["sha256"]) == (
                "delivered",
                number,
                sha256(expected).hexdigest(),
            )
            if number == 130:
                assert not pair.fire(pair.source)["ok"]
            if number == 131:
                assert pair.status(pair.source).fire_window_open
                assert not pair.fire(pair.target)["ok"]
                assert not pair.fire(pair.source, injection=str(uuid4()))["ok"]
                reply = pair.fire(pair.source)
                assert reply["ok"], reply
                fired = lab.Fired.model_validate(reply["result"])
                assert fired.frame_seq == 1 and fired.sha256 == retained.sha256
                wire = pair.sent(pair.source)
                assert wire == original and not pair.fire(pair.source)["ok"]
                [sent] = observations(pair.tx_done(pair.source), "fault.tx")
                assert sent["status"] == "completed" and sent["wire_sha256"] == fired.sha256
                received = pair.inject(pair.target, wire)
                [arrival] = observations(received, "rx.frame")
                [rejection] = observations(received, "rx.rejected")
                assert arrival["crc_ok"] and arrival["wire_sha256"] == fired.sha256
                assert rejection["frame_seq"] == 1 and rejection["reason"] == "too_old"
                assert not observations(received, "rx.accepted")
                assert not observations(received, "message.result")
                pair.tick(pair.target, 4_100_000)
                pair.tick(pair.source, 4_100_000)
                assert pair.summary(pair.target)["radio_observations"] == 2
            else:
                pair.tick(pair.source, 50001)
            assert pair.summary(pair.source)["original_packets"] == 1
            assert pair.summary(pair.target)["delivered_messages"] == 1
            for role in "AB":
                retire_message(pair, role, expected)
        assert pair.status(pair.source).state == "complete"
        for role in "AB":
            node = pair.node(role)
            assert node.request("session.close", run_id=pair.run)["ok"]
            assert not node.request("status.get")["result"]["security_ready"]
    finally:
        pair.close()


@pytest.mark.parametrize("direction", ["A_TO_B", "B_TO_A"])
@pytest.mark.parametrize("effect", ["ack_bad_tag", "ack_wrong_reference"])
def test_bad_ack_keeps_original_deadline_and_exact_retry(producer_library, direction, effect):
    pair = ProducerPair(producer_library)
    try:
        pair.open(direction, reliable=True)
        for role in "AB":
            assert pair.arm_producer(role, effect)["ok"]
        pair.prepare_member()
        pair.arm_and_start()
        first = pair.sent(pair.source)
        first_ack, _, _, events = pair.finish_ack(first)
        assert [item["status"] for item in observations(events, "ack.result")] == ["received"]
        pair.tick(pair.source, pair.plan.link.guard_us + 1)
        middle = pair.sent(pair.source)
        stimulus, attempt, tx, rx = pair.finish_ack(middle)
        assert not observations(rx, "ack.result")
        [rejection] = observations(rx, "rx.rejected")
        source = pair.status(pair.source).ack
        target = pair.status(pair.target).ack
        assert source is not None and target is not None
        assert source.outcome == rejection["reason"]
        assert target.outcome == "transmitted"
        assert source.sha256 == target.sha256 == sha256(stimulus).hexdigest()
        assert (
            observations(tx, "tx.attempt")[0]["frame_seq"] == source.frame_seq == target.frame_seq
        )
        assert source.outstanding_frame_seq == target.outstanding_frame_seq == attempt["frame_seq"]
        assert source.acked_frame_seq == target.acked_frame_seq
        assert source.attempt_index == target.attempt_index == 1
        assert target.ack_deadline_us is None
        budget = preview(pair.plan)["timing"]["budget"]
        expected_deadline = attempt["tx_done_us"] + budget["ack_timeout_us"]
        assert source.ack_deadline_us == expected_deadline
        assert source.observed_us == rejection["rx_done_us"] < expected_deadline

        cipher = AESGCM(KEY_A if pair.target == "A" else KEY_B)
        if effect == "ack_bad_tag":
            with pytest.raises(InvalidTag):
                cipher.decrypt(stimulus[8:20], stimulus[40:], stimulus[:40])
            assert source.acked_frame_seq == source.outstanding_frame_seq
        else:
            assert cipher.decrypt(stimulus[8:20], stimulus[40:], stimulus[:40]) == b""
            assert source.acked_frame_seq == int.from_bytes(first[16:20], "big")
        assert stimulus[16:20] != first_ack[16:20]

        until_timeout = expected_deadline - pair.node(pair.source).now()
        assert not observations(pair.tick(pair.source, until_timeout - 1), "ack.result")
        [timeout] = observations(pair.tick(pair.source, 2), "ack.result")
        assert timeout["status"] == "timeout" and timeout["attempt_index"] == 1
        pair.tick(pair.source, pair.plan.link.guard_us + 1)
        assert pair.sent(pair.source) == middle
        recovered_ack, retry, _, events = pair.finish_ack(middle)
        assert retry["attempt_index"] == 2 and retry["wire_sha256"] == attempt["wire_sha256"]
        assert recovered_ack[16:20] != stimulus[16:20]
        assert int.from_bytes(recovered_ack[34:38], "big") == source.outstanding_frame_seq
        assert cipher.decrypt(recovered_ack[8:20], recovered_ack[40:], recovered_ack[:40]) == b""
        [accepted] = observations(events, "ack.result")
        assert accepted["status"] == "received" and accepted["attempt_index"] == 2
        pair.tick(pair.source, pair.plan.link.guard_us + 1)
        pair.finish_ack(pair.sent(pair.source))
        pair.tick(pair.target, 3_000_000)
        [delivery] = observations(pair.events[pair.target], "message.result")
        expected = known_data(743, 1, 321)
        assert (
            delivery["status"] == "delivered" and delivery["sha256"] == sha256(expected).hexdigest()
        )
        assert pair.summary(pair.source)["original_packets"] == 3
        assert pair.summary(pair.target)["delivered_messages"] == 1
        for role in "AB":
            retire_message(pair, role, expected)
    finally:
        pair.close()


@pytest.mark.parametrize("mechanism", ["stop", "lease", "expiry", "disconnect"])
def test_retained_frame_erased_before_later_member(producer_library, mechanism):
    pair = ProducerPair(producer_library)
    try:
        pair.open("A_TO_B")
        assert pair.arm_producer(
            "A", "numbered_replay", retention_ms=100 if mechanism == "expiry" else 600000
        )["ok"]
        pair.prepare_member(1)
        pair.arm_and_start()
        pair.inject("B", pair.sent("A"))
        pair.tx_done("A")
        assert pair.status("A").retained is not None
        if mechanism == "stop":
            assert pair.a.request("run.stop", {"reason": "operator"}, run_id=pair.run)["ok"]
        elif mechanism in ("lease", "disconnect"):
            if mechanism == "disconnect":
                pair.a.lib.node_control_link(pair.a.node, False)
                pair.a.lib.node_control_link(pair.a.node, True)
            else:
                pair.tick("A", 5_000_001)
            pair.a.claim()
        else:
            pair.tick("A", 100_001)
        status = pair.a.request(lab.STATUS, {}, run_id=pair.run)
        if status["ok"]:
            assert status["result"]["retained"] is None and status["result"]["state"] == "idle"
        else:
            assert status["error"]["code"] == "INVALID_STATE"
        assert not pair.fire("A")["ok"]
    finally:
        pair.close()


def test_missing_ack_arrival_is_unverified_and_active_stop_erases_reservation(producer_library):
    pair = ProducerPair(producer_library)
    try:
        pair.open("A_TO_B", reliable=True)
        for role in "AB":
            assert pair.arm_producer(role, "ack_bad_tag")["ok"]
        pair.prepare_member()
        pair.arm_and_start()
        pair.finish_ack(pair.sent("A"))
        pair.tick("A", pair.plan.link.guard_us + 1)
        middle = pair.sent("A")
        [attempt] = observations(pair.tx_done("A"), "tx.attempt")
        pair.inject("B", middle)
        pair.tick("B", 20001)
        assert pair.status("B").state == "submitted" and pair.status("B").ack is None
        pair.tx_done("B")
        assert pair.status("B").ack.outcome == "transmitted"
        assert pair.status("A").state == "armed" and pair.status("A").ack is None
        budget = preview(pair.plan)["timing"]["budget"]["ack_timeout_us"]
        [timeout] = observations(pair.tick("A", budget + 1), "ack.result")
        assert timeout["status"] == "timeout" and timeout["acked_frame_seq"] == attempt["frame_seq"]
        for role in "AB":
            assert pair.node(role).request("run.stop", {"reason": "operator"}, run_id=pair.run)[
                "ok"
            ]
            assert pair.status(role).state == "idle" and pair.status(role).ack is None
            assert pair.node(role).request("status.get")["result"]["state"] == "idle"
            assert not pair.node(role).request("status.get")["result"]["security_ready"]
        assert not observations(pair.events["B"], "message.result")
    finally:
        pair.close()


def test_extra_workload_geometry_and_cached_reservation_expiry_are_rejected(producer_library):
    pair = ProducerPair(producer_library)
    try:
        pair.open("A_TO_B", reliable=True)
        args = lab.Arm(
            injection_id=pair.injection,
            effect="ack_wrong_reference",
            source_role="A",
            retention_ms=100,
        ).model_dump()
        command = pair.a.command(lab.ARM, args, run_id=pair.run)
        [accepted] = [item for item in pair.a.send(command) if item["kind"] == "reply"]
        assert accepted["ok"]
        assert next(item for item in pair.a.send(command) if item["kind"] == "reply") == accepted
        wrong_plan = pair.plan.model_copy(
            update={"spec": pair.plan.spec.model_copy(update={"message_bytes": 322})}
        )
        args = Prepare(spec=wrong_plan.spec, budget=preview(wrong_plan)["timing"]["budget"])
        rejected = pair.a.request("run.prepare", args.model_dump(), run_id=pair.run)
        assert rejected["error"]["code"] == "INVALID_ARGUMENT"
        pair.tick("A", 100_001)
        expired = next(item for item in pair.a.send(command) if item["kind"] == "reply")
        assert expired["error"]["code"] == "COMMAND_EXPIRED"
        assert not pair.arm_producer("A", "ack_wrong_reference")["ok"]
        assert pair.status("A").state == "idle"
    finally:
        pair.close()


def test_nodesession_dispatches_typed_supplement_through_native_transport(producer_library):
    import asyncio
    import json

    from test_node_control_native import NativeSerial

    from lora_testbed.nodes import NodeSession

    async def scenario():
        serial = NativeSerial(
            producer_library, radio=producer_library.native_radio_create(), lab_faults=True
        )
        node = NodeSession("A", lambda *_: None, lambda _: serial)
        run, injection = str(uuid4()), str(uuid4())
        wire = []
        try:
            await node.connect("isolated-fixed-lab")
            assert node.identity is not None
            assert (
                lab.Capability.model_validate(
                    node.identity.capabilities.resource_limits["lab_producers"]
                ).schema_sha256
                == lab.schema_digest()
            )
            await node.request(
                "session.open",
                {
                    "session_id": "0102030405060708",
                    "peer_device_id": "esp-66778899aabb",
                    "peer_boot_id": "esp-66778899aabb:1",
                    "security": "aes128_gcm",
                    "tx_key_hex": KEY_A.hex(),
                    "rx_key_hex": KEY_B.hex(),
                },
                run_id=run,
                on_record=wire.append,
            )
            args = lab.Arm(
                injection_id=injection,
                effect="numbered_replay",
                source_role="A",
                retention_ms=10000,
            ).model_dump()
            with pytest.raises(ValueError, match="currently owned RF session"):
                await node.request(lab.ARM, args, run_id=str(uuid4()))
            record = await node.request(lab.ARM, args, run_id=run, on_record=wire.append)
            assert record["injection_id"] == injection and record["state"] == "armed"
            assert (await node.request(lab.STATUS, {}, run_id=run)) == record
            with pytest.raises(ValueError, match="INVALID_STATE"):
                await node.request(lab.FIRE, {"injection_id": injection}, run_id=run)
            await node.request("run.stop", {"reason": "operator"}, run_id=run)
            idle = lab.Status.model_validate(await node.request(lab.STATUS, {}, run_id=run))
            assert idle.state == "idle" and idle.retained is None and idle.ack is None
            assert not node.event_gaps and not node.framing_errors
            serialized = json.dumps(wire)
            assert KEY_A.hex() not in serialized and KEY_B.hex() not in serialized
        finally:
            await node.close()

    asyncio.run(scenario())
