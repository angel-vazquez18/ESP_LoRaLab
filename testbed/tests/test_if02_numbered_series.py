"""Exercise the IF-02 numbered case with isolated native and saved evidence fixtures."""

import asyncio
import hashlib
from contextlib import suppress
from types import SimpleNamespace

import pytest
from test_multi_fragment_radio import Pair
from test_node_control_native import native_library as native_library

from lora_testbed import if02_series
from lora_testbed.experiments_v2 import Radio, known_data, ldro_enabled
from lora_testbed.host import Host
from lora_testbed.radio_runs import RadioRunRequest


@pytest.mark.parametrize(("direction", "message_bytes"), [("A_TO_B", 64), ("B_TO_A", 160)])
def test_if02_series_uses_one_ordinary_session_and_independent_readbacks(
    tmp_path, native_library, direction, message_bytes
):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, native_library)
        bridge = None
        try:
            await pair.connect()
            bridge = asyncio.create_task(pair.bridge())
            evidence = []
            request = RadioRunRequest(
                radio=Radio(), direction=direction, message_bytes=message_bytes, timeout_ms=120000
            )

            async def run_child(selected, numbered):
                started = await host.radio.start(selected, numbered=numbered)
                await host.radio.task
                return host.radio.get(started["id"])

            async with asyncio.timeout(35):
                outcome = await if02_series.run_series(
                    host.radio, request, 3, run_child, evidence.append
                )
            assert outcome["status"] == "completed" and outcome["assessment"] == "pass", outcome
            assert outcome["cleanup_verified"]
            observed = outcome["measurements"]
            assert observed["verified_messages"] == observed["requested_messages"] == 3
            assert observed["unique_original_delivery_ratio"] == 1.0
            assert observed["verified_delivered_bytes"] == 3 * message_bytes
            assert observed["confirmed_originals_observed"] == 3
            assert observed["data_attempts_observed"] == 3
            assert observed["sender_transfer_window"]["duration_us"] > 0
            assert len(observed["signal_samples"]) == 3
            assert observed["goodput_bps"] == (
                8_000_000 * 3 * message_bytes / observed["sender_transfer_window"]["duration_us"]
            )
            for ordinal, (member, (_, frame)) in enumerate(
                zip(observed["members"], pair.frames, strict=True), 1
            ):
                assert member["ordinal"] == member["message_id"] == ordinal
                assert member["session_id"] == observed["session_id"]
                assert member["receiver_first"] and member["settings_bound"]
                assert member["archive_matches"] == {"source": True, "recovered": True}
                assert int.from_bytes(frame[16:20], "big") == ordinal
                assert int.from_bytes(frame[20:24], "big") == ordinal
                assert frame[40:] == known_data(request.source_seed, ordinal, message_bytes)
                child = host.radio.get(member["run_id"])
                assert child["wire_run_id"] == observed["wire_run_id"]
                assert not child["hardware_qualified"]
                assert child["security"]["key_set_id"] is None
            cleanup = next(row for row in evidence if "numbered_session_cleanup" in row)
            assert cleanup["confirmed"] and cleanup["unresolved_ordinal"] is None
            assert cleanup["undispatched_ordinals"] == []
            assert len([row for row in evidence if "if02_numbered_member" in row]) == 3
        finally:
            if bridge:
                bridge.cancel()
                with suppress(asyncio.CancelledError):
                    await bridge
            await host.close()

    asyncio.run(scenario())


class SavedSeries:
    def __init__(self, root, *, clean=True):
        self.root = root
        self.clean = clean
        self.bindings = {role: {"role": role, "boot_id": f"{role}:1"} for role in "AB"}
        self.sessions = []
        self.ordinals = []
        self.closed = []

    def numbered_preflight(self, request):
        assert request.security == request.link.ack_mode == "none"
        return {"ready": True, "blockers": []}

    def numbered_session(self, count, *, lab, security, observe_non_delivery):
        assert observe_non_delivery
        assert not lab and security == "none"
        numbered = SimpleNamespace(
            session_id="0000000000000001", wire_run_id="wire", count=count, bindings=self.bindings
        )
        self.sessions.append(numbered)
        return numbered

    def content(self, run_id, kind):
        return self.root / f"{run_id}-{kind}.bin"

    async def close_numbered(self, numbered, record):
        self.closed.append(numbered.session_id)
        return {role: {"confirmed": self.clean} for role in "AB"}

    def child(self, request, numbered, *, scenario="ok"):
        ordinal = len(self.ordinals) + 1
        self.ordinals.append(ordinal)
        expected = known_data(request.source_seed, ordinal, request.message_bytes)
        digest = hashlib.sha256(expected).hexdigest()
        sender, receiver = request.direction.split("_TO_")
        run_id = f"child-{ordinal}"
        original = {
            "session_id": numbered.session_id,
            "message_id": ordinal,
            "frame_seq": ordinal,
            "fragment_index": 0,
            "frame_type": "data",
            "attempt_index": 1,
            "status": "completed",
            "frame_bytes": 40 + len(expected),
        }
        delivered = {"status": "delivered", "message_id": ordinal, "sha256": digest}
        events = [{"role": sender, "name": "tx.attempt", "data": original}]
        if scenario != "unseen":
            events.append({"role": receiver, "name": "message.result", "data": delivered})
            self.content(run_id, "source").write_bytes(expected)
            self.content(run_id, "recovered").write_bytes(
                b"X" + expected if scenario == "wrong_bytes" else expected
            )
        if scenario == "duplicate":
            events.append({"role": receiver, "name": "message.result", "data": delivered})
        return {
            "id": run_id,
            "message_id": ordinal,
            "numbered_count": numbered.count,
            "session_id": numbered.session_id,
            "wire_run_id": numbered.wire_run_id,
            "physical_bindings": numbered.bindings,
            "sender": sender,
            "receiver": receiver,
            "status": "failed" if scenario == "unseen" else "completed",
            "error": "Receiver timed out before full evidence" if scenario == "unseen" else None,
            "plan": request.plan().model_dump(),
            "security": {"profile": "none", "key_set_id": None},
            "arm_to_start_reply_ms": 2.5,
            "wire_sha256": "a" * 64,
            "prepared": {role: {"sha256": digest} for role in "AB"},
            "applied_settings": {
                role: {
                    "radio": {
                        **request.radio.model_dump(),
                        "ldro_enabled": ldro_enabled(request.radio),
                    },
                    "link": request.link.model_dump(),
                }
                for role in "AB"
            },
            "events": events,
            "verification": {"bytes_equal": True, "length_bytes": len(expected), "sha256": digest}
            if scenario != "unseen"
            else None,
            "accounting": {
                "evidence_complete": True,
                "data_originals": 1,
                "data_attempts": 1,
                "accepted_fragments": 1,
                "delivered_messages": 1,
                "accepted_fragment_bytes": len(expected),
                "verified_delivered_bytes": len(expected),
                "sender_transfer_window": {
                    "first_tx_command_us": ordinal * 100,
                    "last_tx_done_us": ordinal * 100 + 20,
                },
            }
            if scenario != "unseen"
            else None,
            "missing_evidence": {"ranges_complete": False} if scenario == "unseen" else None,
            "cleanup": {
                "confirmed": True,
                "session_retained": scenario != "unseen" and ordinal < numbered.count,
            },
        }


def test_if02_full_workload_keeps_one_seed_and_all_100_ordered_members(tmp_path):
    radio = SavedSeries(tmp_path)
    request = RadioRunRequest(message_bytes=1, source_seed=137)

    async def run_child(selected, numbered):
        assert selected is request
        return radio.child(selected, numbered)

    result = asyncio.run(if02_series.run_series(radio, request, 100, run_child, lambda _: None))
    assert result["assessment"] == "pass"
    assert len(radio.sessions) == len(radio.closed) == 1
    assert radio.ordinals == list(range(1, 101))
    measurements = result["measurements"]
    assert measurements["source_seed"] == 137 and measurements["verified_messages"] == 100
    assert measurements["sender_transfer_window"]["duration_us"] == 10020 - 100
    with pytest.raises(ValueError, match="one through 100"):
        asyncio.run(if02_series.run_series(radio, request, 101, run_child, lambda _: None))
    assert len(radio.sessions) == 1


@pytest.mark.parametrize(
    ("scenario", "assessment"),
    [("unseen", "inconclusive"), ("duplicate", "fail"), ("wrong_bytes", "fail")],
)
def test_if02_partial_case_keeps_good_delivery_and_distinguishes_unknown_loss(
    tmp_path, scenario, assessment
):
    radio = SavedSeries(tmp_path)
    evidence = []
    request = RadioRunRequest()

    async def run_child(request, numbered):
        defect = scenario if radio.ordinals else "ok"
        return radio.child(request, numbered, scenario=defect)

    outcome = asyncio.run(if02_series.run_series(radio, request, 3, run_child, evidence.append))
    assert outcome["status"] == "failed" and outcome["assessment"] == assessment
    assert outcome["cleanup_verified"] and radio.closed == [radio.sessions[0].session_id]
    observed = outcome["measurements"]
    assert observed["verified_messages"] == 1 and observed["recorded_messages"] == 2
    assert observed["unique_original_delivery_ratio"] is None
    assert observed["goodput_bps"] is None and not observed["rf_evidence_complete"]
    assert observed["verified_delivered_bytes"] == request.message_bytes
    assert [row["ordinal"] for row in observed["members"]] == [1, 2]
    assert observed["members"][-1]["missing_evidence"] == (
        {"ranges_complete": False} if scenario == "unseen" else None
    )
    cleanup = next(row for row in evidence if "numbered_session_cleanup" in row)
    assert cleanup["undispatched_ordinals"] == [3]


def test_if02_cancel_preserves_dispatched_ordinal_and_closes_before_propagating(tmp_path):
    async def scenario():
        radio = SavedSeries(tmp_path)
        evidence = []
        active = asyncio.Event()

        async def run_child(request, numbered):
            if radio.ordinals:
                active.set()
                await asyncio.Future()
            return radio.child(request, numbered)

        run = asyncio.create_task(
            if02_series.run_series(radio, RadioRunRequest(), 3, run_child, evidence.append)
        )
        await asyncio.wait_for(active.wait(), 2)
        run.cancel()
        with pytest.raises(asyncio.CancelledError):
            await run
        assert radio.closed == [radio.sessions[0].session_id]
        cleanup = next(row for row in evidence if "numbered_session_cleanup" in row)
        assert cleanup["unresolved_ordinal"] == 2
        assert cleanup["undispatched_ordinals"] == [3]
        assert any(row.get("if02_numbered_member", {}).get("ordinal") == 1 for row in evidence)

    asyncio.run(scenario())


def test_if02_unconfirmed_session_cleanup_blocks_the_next_case(tmp_path):
    radio = SavedSeries(tmp_path, clean=False)
    evidence = []

    async def run_child(request, numbered):
        return radio.child(request, numbered)

    with pytest.raises(ValueError, match="cleanup was not confirmed"):
        asyncio.run(if02_series.run_series(radio, RadioRunRequest(), 1, run_child, evidence.append))
    cleanup = next(row for row in evidence if "numbered_session_cleanup" in row)
    assert not cleanup["confirmed"]
    assert any(row.get("if02_numbered_member", {}).get("assessment") == "pass" for row in evidence)
