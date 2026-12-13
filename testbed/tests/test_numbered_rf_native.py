"""Exercise bounded, separately observed finite messages under one ordinary or protected session."""

import base64
from contextlib import contextmanager
from hashlib import sha256

import pytest
from test_echo_rtt_native import EchoPair
from test_lab_fault_commands_native import LabPair, injection
from test_node_control_native import NativeNode
from test_node_control_native import native_library as native_library

from lora_testbed import run_protocol_v2
from lora_testbed.experiments_v2 import KnownDataPlan, KnownDataSpec, Link, known_data, preview
from lora_testbed.run_protocol_v2 import Prepare


def retire_message(pair, role, expected):
    node = pair.node(role)
    artifacts = node.request("artifact.list")["result"]["artifacts"]
    if expected is None:
        assert artifacts == []
        return
    [artifact] = artifacts
    assert artifact["sha256"] == sha256(expected).hexdigest()
    contents = bytearray()
    for offset in range(0, len(expected), 1024):
        reply = node.request(
            "artifact.get",
            {"artifact_id": artifact["artifact_id"], "offset": offset, "length_bytes": 1024},
        )
        assert reply["ok"], reply
        contents.extend(base64.b64decode(reply["result"]["data_b64"]))
    assert contents == expected
    assert node.request("artifact.delete", {"artifact_id": artifact["artifact_id"]})["ok"]


@pytest.mark.parametrize("direction", ["A_TO_B", "B_TO_A"])
@pytest.mark.parametrize("capacity", [16, 64, 160, 199])
def test_ten_numbered_messages_retain_key_and_sequences_across_a_drop(
    native_library, direction, capacity
):
    pair = LabPair(native_library)
    try:
        length = 1200
        count = (length + capacity - 1) // capacity
        pair.prepare(
            None,
            start=False,
            direction=direction,
            numbered=True,
            byte_count=length,
            timeout_ms=30000,
            link=Link(fragment_payload_bytes=capacity),
        )
        spec = pair.plan.spec.model_dump()
        budget = preview(pair.plan)["timing"]["budget"]
        target = pair.node(pair.target)
        retained = None
        app_results = []
        for number in range(1, 11):
            for role in "AB":
                assert pair.node(role).request("control.keepalive")["ok"]
            if number > 1:
                args = Prepare(spec=spec, budget=budget, message_id=number).model_dump()
                if number in (3, 4):
                    entries = (
                        [injection("drop", fragment_index=count // 2, message_id=number)]
                        if number == 3
                        else []
                    )
                    assert target.request(
                        "fault.set", {"injections": entries, "replace": True}, run_id=pair.run
                    )["ok"]
                for role in "AB":
                    node = pair.node(role)
                    if number == 2:
                        for invalid in (dict(args, message_id=1), dict(args, message_id=3)):
                            assert (
                                node.request("run.prepare", invalid, run_id=pair.run)["error"][
                                    "code"
                                ]
                                == "INVALID_STATE"
                            )
                    prepared = node.request("run.prepare", args, run_id=pair.run)
                    assert prepared["ok"], prepared
                    records = pair.tick(role)
                    assert any(
                        row.get("name") == "run.prepared" and row["data"]["message_id"] == number
                        for row in records
                    )

            pair.arm_and_start()
            if number == 2:
                records = pair.inject(pair.target, retained)
                assert any(
                    row.get("name") == "rx.rejected" and row["data"]["reason"] == "replay"
                    for row in records
                )

            for index in range(count):
                data = pair.sent(pair.source)
                assert int.from_bytes(data[16:20], "big") == (number - 1) * count + index + 1
                assert int.from_bytes(data[20:24], "big") == number
                assert int.from_bytes(data[24:26], "big") == index
                if number == 1 and index == 0:
                    retained = data
                pair.tx_done(pair.source)
                records = pair.inject(pair.target, data)
                app_results.extend(
                    row["data"]["message_id"]
                    for row in records
                    if row.get("name") == "message.result" and row["data"]["status"] == "delivered"
                )
                pair.tick(pair.source, 50001)

            if number == 3:
                for _ in range(400):
                    rows = target.send(target.command("control.keepalive"))
                    assert next(row for row in rows if row["kind"] == "reply")["ok"]
                    pair.events[pair.target].extend(rows)
                    pair.tick(pair.target, 100_000)
                    if any(
                        row.get("name") == "run.summary" and row["data"]["message_id"] == number
                        for row in pair.events[pair.target]
                    ):
                        break
                missing = [
                    row["data"]["ranges"]
                    for row in pair.events[pair.target]
                    if row.get("name") == "message.missing" and row["data"]["message_id"] == number
                ]
                assert missing == [[[count // 2, count // 2]]], pair.summary(pair.target)

            summary = pair.summary(pair.target)
            assert summary["message_id"] == number and summary["session_id"] == pair.session
            assert summary["stop_reason"] == ("timeout" if number == 3 else "completed")
            assert summary["delivered_messages"] == int(number != 3)
            assert pair.summary(pair.source)["original_packets"] == count
            for role in "AB":
                node = pair.node(role)
                assert node.request("status.get")["result"]["security_ready"]
                if number == 1:
                    assert (
                        node.request(
                            "run.prepare",
                            dict(spec=spec, budget=budget, message_id=2),
                            run_id=pair.run,
                        )["error"]["code"]
                        == "INVALID_STATE"
                    )
                expected = (
                    None if role == pair.target and number == 3 else known_data(743, number, length)
                )
                retire_message(pair, role, expected)

        assert app_results == [1, 2, 4, 5, 6, 7, 8, 9, 10]
        for role in "AB":
            node = pair.node(role)
            assert node.request("session.close", run_id=pair.run)["ok"]
            assert not node.request("status.get")["result"]["security_ready"]
            assert (
                node.request(
                    "run.prepare",
                    Prepare(spec=spec, budget=budget, message_id=11).model_dump(),
                    run_id=pair.run,
                )["error"]["code"]
                == "INVALID_STATE"
            )
    finally:
        pair.close()


@pytest.mark.parametrize("direction", ["A_TO_B", "B_TO_A"])
def test_numbered_receiver_rejects_first_frame_after_full_window_and_keeps_delivering(
    native_library, direction
):
    pair = LabPair(native_library)
    try:
        length = 64
        pair.prepare(None, start=False, direction=direction, numbered=True, byte_count=length)
        spec = pair.plan.spec.model_dump()
        budget = preview(pair.plan)["timing"]["budget"]
        retained = None
        delivered = []
        for number in range(1, 133):
            for role in "AB":
                node = pair.node(role)
                assert node.request("control.keepalive")["ok"]
                if number > 1:
                    prepared = node.request(
                        "run.prepare",
                        Prepare(spec=spec, budget=budget, message_id=number).model_dump(),
                        run_id=pair.run,
                    )
                    assert prepared["ok"], prepared
                    pair.tick(role)
            pair.arm_and_start()
            if number == 131:
                assert delivered == list(range(1, 131))
                replay = pair.inject(pair.target, retained)
                [arrival] = [row["data"] for row in replay if row.get("name") == "rx.frame"]
                [rejection] = [row["data"] for row in replay if row.get("name") == "rx.rejected"]
                assert arrival["crc_ok"] and arrival["wire_sha256"] == sha256(retained).hexdigest()
                assert arrival["session_id"] == rejection["session_id"] == pair.session
                assert arrival["frame_seq"] == rejection["frame_seq"] == 1
                assert arrival["rx_done_us"] == rejection["rx_done_us"]
                assert (rejection["stage"], rejection["reason"]) == ("replay", "too_old")
                assert not any(
                    row.get("name") in ("rx.accepted", "message.result") for row in replay
                )

            frame = pair.sent(pair.source)
            if number == 1:
                retained = frame
            [attempt] = [
                row["data"] for row in pair.tx_done(pair.source) if row.get("name") == "tx.attempt"
            ]
            assert (attempt["session_id"], attempt["frame_seq"], attempt["message_id"]) == (
                pair.session,
                number,
                number,
            )
            assert attempt["status"] == "completed" and attempt["attempt_index"] == 1
            assert attempt["wire_sha256"] == sha256(frame).hexdigest()
            result = pair.inject(pair.target, frame)
            [delivery] = [row["data"] for row in result if row.get("name") == "message.result"]
            expected = known_data(743, number, length)
            assert delivery["status"] == "delivered" and delivery["message_id"] == number
            assert delivery["sha256"] == sha256(expected).hexdigest()
            delivered.append(delivery["message_id"])
            pair.tick(pair.source, 50001)
            assert pair.summary(pair.target)["delivered_messages"] == 1
            assert pair.summary(pair.source)["original_packets"] == 1
            for role in "AB":
                assert pair.node(role).request("status.get")["result"]["security_ready"]
                retire_message(pair, role, expected)

        assert delivered == list(range(1, 133))
        for role in "AB":
            node = pair.node(role)
            assert node.request("session.close", run_id=pair.run)["ok"]
            status = node.request("status.get")["result"]
            assert status["state"] == "idle" and not status["security_ready"]
    finally:
        pair.close()


@contextmanager
def clear_pair(lib, direction="A_TO_B", *, lab=False, link=None):
    pair = EchoPair(lib, node_options={"lab_faults": lab})
    try:
        pair.source, pair.target = direction[0], direction[-1]
        plan = KnownDataPlan(
            link=link or Link(fragment_payload_bytes=32),
            spec=KnownDataSpec(
                message_count=1, message_bytes=64, direction=direction, security="none"
            ),
        )
        for role, peer in (("A", pair.b), ("B", pair.a)):
            node = pair.node(role)
            assert node.request("control.claim", {"node_role": role})["ok"]
            assert node.request(
                "session.open",
                {
                    "session_id": pair.session,
                    "peer_device_id": peer.boot_id.split(":")[0],
                    "peer_boot_id": peer.boot_id,
                    "security": "none",
                    "tx_key_hex": None,
                    "rx_key_hex": None,
                },
                run_id=pair.run,
            )["ok"]
            applied = node.request("config.set", {"radio": {}, "link": plan.link.model_dump()})
            assert applied["ok"]
            pair.revisions[role] = applied["result"]["config_revision"]
        yield pair, {"spec": plan.spec.model_dump(), "budget": preview(plan)["timing"]["budget"]}
    finally:
        pair.close()


@pytest.mark.parametrize(("direction", "lab"), [("A_TO_B", False), ("B_TO_A", True)])
def test_clear_series_preserves_100_messages_and_session_frame_order(
    native_library, direction, lab
):
    with clear_pair(native_library, direction, lab=lab) as (pair, args):
        for message in range(1, 101):
            expected = known_data(args["spec"]["source_seed"], message, 64)
            for role in (pair.target, pair.source):
                node = pair.node(role)
                assert node.request("control.keepalive")["ok"]
                prepared = node.request(
                    "run.prepare", dict(args, message_id=message), run_id=pair.run
                )
                assert prepared["ok"], prepared
                records = pair.tick(role)
                confirmation = next(
                    row["data"] for row in records if row.get("name") == "run.prepared"
                )
                assert confirmation["message_id"] == message
                assert confirmation["source_sha256"] == sha256(expected).hexdigest()
                completion = next(
                    row["data"] for row in records if row.get("name") == "operation.result"
                )
                assert completion["operation_id"] == prepared["result"]["operation_id"]
                assert completion["status"] == "completed"
                if message == 1:
                    hello = node.request("hello")["result"]["capabilities"]
                    status = node.request("status.get")["result"]
                    for caps in (hello, status["capability_availability"]):
                        declaration = run_protocol_v2.Capabilities.model_validate(
                            caps["resource_limits"]["execution"]
                        )
                        commands = (
                            run_protocol_v2.EXECUTION_COMMANDS
                            if lab
                            else run_protocol_v2.BASE_EXECUTION_COMMANDS
                        )
                        assert tuple(declaration.commands) == commands
                        assert (
                            caps["resource_limits"]["execution_limits"]["clear_numbered_known_data"]
                            is True
                        )
                    assert status["security_ready"] is False
                    if lab:
                        for name in ("fault.set", "fault.fire", "fault.status"):
                            blocked = node.request(name, run_id=pair.run)
                            assert (
                                not blocked["ok"]
                                and blocked["error"]["code"] == "MISSING_CAPABILITY"
                            )
                assert node.request(
                    "run.arm", {"config_revision": pair.revisions[role]}, run_id=pair.run
                )["ok"]

            sender = pair.node(pair.source)
            start = sender.request(
                "run.start", {"config_revision": pair.revisions[pair.source]}, run_id=pair.run
            )
            assert start["ok"]
            for index in range(2):
                wire = pair.sent(pair.source)
                assert wire[4] == 0
                assert int.from_bytes(wire[16:20], "big") == (message - 1) * 2 + index + 1
                assert int.from_bytes(wire[20:24], "big") == message
                tx = pair.tx_done(pair.source)
                rx = pair.inject(pair.target, wire)
                pair.tick(pair.source, 50001)
            assert any(
                row.get("name") == "operation.result"
                and row["data"]["operation_id"] == start["result"]["operation_id"]
                and row["data"]["status"] == "completed"
                for row in tx
            )
            assert [
                row["data"]["message_id"] for row in rx if row.get("name") == "message.result"
            ] == [message]
            for role in "AB":
                summary = pair.summary(role)
                assert summary["message_id"] == message and summary["session_id"] == pair.session
                assert summary["stop_reason"] == "completed" and summary["cleanup_errors"] == []
                node = pair.node(role)
                if message == 1:
                    assert not node.request(
                        "run.prepare", dict(args, message_id=2), run_id=pair.run
                    )["ok"]
                retire_message(pair, role, expected)
                if message == 1:
                    for bad_id in (1, 3):
                        assert not node.request(
                            "run.prepare", dict(args, message_id=bad_id), run_id=pair.run
                        )["ok"]
                if message == 100:
                    assert node.request("run.stop", {"reason": "operator"}, run_id=pair.run)["ok"]
                    assert not node.request(
                        "run.prepare", dict(args, message_id=101), run_id=pair.run
                    )["ok"]
                    assert pair.summary(role)["message_id"] == 100
                    assert node.request("session.close", run_id=pair.run)["ok"]


def test_clear_numbered_prepare_rejects_ack_or_planned_faults(native_library):
    with clear_pair(native_library, link=Link(ack_mode="stop_wait", max_retries=1)) as (pair, args):
        assert (
            pair.a.request("run.prepare", dict(args, message_id=1), run_id=pair.run)["error"][
                "code"
            ]
            == "INVALID_ARGUMENT"
        )
    with clear_pair(native_library, lab=True) as (pair, args):
        assert pair.b.request(
            "fault.set", {"injections": [injection("drop")], "replace": True}, run_id=pair.run
        )["ok"]
        assert (
            pair.b.request("run.prepare", dict(args, message_id=1), run_id=pair.run)["error"][
                "code"
            ]
            == "INVALID_ARGUMENT"
        )


def test_clear_series_retains_timeout_evidence_and_requires_same_configuration(native_library):
    with clear_pair(native_library) as (pair, args):
        target = pair.node(pair.target)

        def prepare(number, **overrides):
            return target.request(
                "run.prepare", dict(args, message_id=number, **overrides), run_id=pair.run
            )

        assert prepare(1)["ok"]
        pair.tick(pair.target)
        assert target.request(
            "run.arm", {"config_revision": pair.revisions[pair.target]}, run_id=pair.run
        )["ok"]
        for _ in range(100):
            records = target.send(target.command("control.keepalive"))
            assert next(row for row in records if row["kind"] == "reply")["ok"]
            pair.events[pair.target].extend(records)
            pair.tick(pair.target, 100000)
            if any(row.get("name") == "run.summary" for row in pair.events[pair.target]):
                break
        assert pair.summary(pair.target)["stop_reason"] == "timeout"
        missing = [
            row["data"] for row in pair.events[pair.target] if row.get("name") == "message.missing"
        ]
        assert [(row["message_id"], row["ranges"]) for row in missing] == [(1, [[0, 0], [1, 1]])]
        assert not prepare(2, spec=dict(args["spec"], source_seed=744))["ok"]
        assert not prepare(2, spec=dict(args["spec"], direction="B_TO_A"))["ok"]
        assert prepare(2)["ok"]
        pair.tick(pair.target)
        pair.tick(pair.target, 5000000)
        assert not target.request("hello")["result"]["claimed"]
        assert target.request("control.claim", {"node_role": pair.target})["ok"]
        assert prepare(3)["error"]["code"] == "INVALID_STATE"


def test_clear_series_is_unavailable_without_radio_execution(native_library):
    node = NativeNode(native_library)
    try:
        hello = node.request("hello")["result"]["capabilities"]
        node.claim()
        status = node.request("status.get")["result"]["capability_availability"]
        for caps in (hello, status):
            assert not caps["radio"]
            assert "clear_numbered_known_data" not in caps["resource_limits"].get(
                "execution_limits", {}
            )
    finally:
        node.close()
