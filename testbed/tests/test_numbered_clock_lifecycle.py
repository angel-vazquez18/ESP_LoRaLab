"""Exercise private TIME-02 C1 boundaries with two native nodes and isolated serial I/O."""

import asyncio
from hashlib import sha256

import pytest
from test_multi_fragment_radio import Pair
from test_node_control_native import native_library as native_library

from lora_testbed import radio_runs
from lora_testbed.clock_rf_evidence import project_known_data, radio_clock_context
from lora_testbed.experiments_v2 import known_data
from lora_testbed.host import Host
from lora_testbed.integration_matrices import MatrixRequest, compile_matrix
from lora_testbed.radio_runs import RadioRunRequest, _NumberedRadioLifecycle


@pytest.mark.parametrize(
    ("direction", "end"),
    [
        ("A_TO_B", "complete"),
        ("B_TO_A", "cancel_ready"),
        ("A_TO_B", "cancel_member"),
        ("B_TO_A", "cancel_admission"),
        ("A_TO_B", "admission_timeout"),
        ("B_TO_A", "cancel_parent_close"),
        ("A_TO_B", "fence_timeout"),
        ("B_TO_A", "ready_timeout"),
        ("A_TO_B", "observe_failure"),
    ],
)
def test_clock_owned_numbered_radio(tmp_path, native_library, monkeypatch, direction, end):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, native_library)
        bridge = None
        radio = host.radio
        [case] = compile_matrix(
            MatrixRequest(
                catalog_id="TIME-02", groups=["C1"], directions=[direction], repetitions=1
            )
        )["cases"]
        request = RadioRunRequest(
            direction=direction,
            security=case["security"],
            message_bytes=case["message_bytes"],
            source_seed=case["source_seed"],
            radio=case["requested_settings"],
            link=case["requested_link"],
        )
        count = case["message_count"]
        assert count == 100
        calls = []
        observations = []
        saved = []
        ready_entered = asyncio.Event()
        admission_entered = asyncio.Event()
        prepare_entered = asyncio.Event()
        fence_entered = asyncio.Event()
        release_fence = asyncio.Event()
        fence_settled = asyncio.Event()
        context = None
        use_admission = end != "cancel_parent_close"
        tx_commands = {"run.prepare", "run.arm", "run.start"}

        def assert_owners():
            assert {node.rf_run_id for node in host.physical.values()} == {numbered.wire_run_id}
            assert all(node.health.security_ready for node in host.physical.values())

        async def ready(record):
            nonlocal context
            calls.append(("ready", record["message_id"], None))
            assert_owners()
            assert record["message_id"] == 1
            assert record["stage"] == "clock_readiness"
            assert record["security"]["provisioned"] == dict.fromkeys("AB", True)
            assert record["security"]["keys_retired_on_host"]
            assert not record["prepared"]
            for role, applied in record["applied_settings"].items():
                health = host.physical[role].health
                assert (health.config_revision, health.radio, health.link) == (
                    applied["config_revision"],
                    applied["radio"],
                    applied["link"],
                )
            context = radio_clock_context(record)
            record["security"]["provisioned"].clear()  # Callback changes stay private.
            ready_entered.set()
            if end in ("cancel_ready", "ready_timeout"):
                await asyncio.Future()

        async def before_member(record):
            ordinal = record["message_id"]
            calls.append(("admission_entered", ordinal, None))
            assert ready_entered.is_set()
            assert_owners()
            assert radio_clock_context(record) == context
            assert record["stage"] == "clock_member_admission"
            assert record["security"]["provisioned"] == dict.fromkeys("AB", True)
            assert not record["prepared"]
            for role, binding in record["physical_bindings"].items():
                assert radio.adapter.current(binding) is host.physical[role]
            record["applied_settings"].clear()
            try:
                if (end, ordinal) in (("cancel_admission", 2), ("admission_timeout", 1)):
                    admission_entered.set()
                    await asyncio.Future()
                await asyncio.sleep(0)
                calls.append(("admitted", ordinal, None))
            finally:
                calls.append(("admission_settled", ordinal, None))

        async def observe(record):
            calls.append(("observe", record["message_id"], None))
            assert_owners()
            assert radio_clock_context(record) == context
            assert radio.get(record["id"])["status"] == "running"
            assert record["security"]["provisioned"] == dict.fromkeys("AB", True)
            wire = radio.content(record["id"], "wire").read_bytes()
            projection = None
            if record["status"] == "completed":
                expected = known_data(
                    request.source_seed, record["message_id"], request.message_bytes
                )
                for kind in ("source", "recovered"):
                    assert radio.content(record["id"], kind).read_bytes() == expected
                projection = project_known_data(record, evidence_source="software_fixture")
                assert projection["reason"] is None and projection["source_scope_reason"] is None
                [observation] = projection["observations"]
                assert observation["frame_reason"] is None
                assert observation["application_phase_reason"] is None
            observations.append((record["id"], wire, projection, record["status"]))
            record["events"].clear()
            if end == "observe_failure":
                raise ValueError("fixture callback could not retain the observation")

        async def fence():
            calls.append(("fence", None, None))
            assert_owners()
            fence_entered.set()
            try:
                if end in ("cancel_parent_close", "fence_timeout"):
                    await release_fence.wait()
                return True
            finally:
                fence_settled.set()

        original_request = radio.adapter.request

        async def track(binding, name, args=None, **options):
            role = binding["role"]
            member = radio.current["message_id"] if radio.current else None
            if name in tx_commands or name in {
                "config.set",
                "session.open",
                "run.stop",
                "session.close",
            }:
                calls.append((name, member, role))
            if name in tx_commands and use_admission:
                assert ("admitted", member, None) in calls
            if name == "run.prepare":
                assert ready_entered.is_set()
                if end == "cancel_member" and member == 2:
                    prepare_entered.set()
                    await asyncio.Future()
            if name in ("run.stop", "session.close"):
                assert fence_settled.is_set()
                assert lifecycle.fence_result is not None
            return await original_request(binding, name, args, **options)

        async def member(ordinal, cancel_at=None):
            child = await radio.start(request, numbered=numbered)
            assert child["message_id"] == ordinal
            if cancel_at is not None:
                await cancel_at.wait()
                await radio.stop(child["id"])
            else:
                await asyncio.shield(radio.task)
            record = radio.get(child["id"])
            saved.append(record)
            return record

        lifecycle = _NumberedRadioLifecycle(
            ready=ready,
            observe=observe,
            fence=fence,
            before_member=before_member if use_admission else None,
        )
        try:
            await pair.connect()
            bridge = asyncio.create_task(pair.bridge())
            monkeypatch.setattr(radio.adapter, "request", track)
            if end == "ready_timeout":
                monkeypatch.setattr(radio_runs, "_CLOCK_READY_S", 0.03)
            if end == "admission_timeout":
                monkeypatch.setattr(radio_runs, "_CLOCK_BEFORE_MEMBER_S", 0.03)
            if end == "fence_timeout":
                monkeypatch.setattr(radio_runs, "_CLOCK_FENCE_S", 0.03)
            if end == "complete":
                for rejected in (
                    {"count": 99, "lab": False},
                    {"count": 100, "lab": True},
                    {"count": 100, "lab": False, "security": "none"},
                    {"count": 100, "lab": False, "observe_non_delivery": True},
                ):
                    with pytest.raises(ValueError, match="ordinary protected TIME-02 cohort"):
                        radio.numbered_session(**rejected, _lifecycle=lifecycle)
            numbered = radio.numbered_session(count, lab=False, _lifecycle=lifecycle)
            if end == "complete":
                with pytest.raises(ValueError, match="TIME-02 cohort"):
                    radio.numbered_session(count, lab=False, _lifecycle=lifecycle)
                with pytest.raises(ValueError, match="open TIME-02 C1 radio workload"):
                    await radio.start(
                        request.model_copy(update={"message_bytes": 32}), numbered=numbered
                    )
                assert not radio.busy and all(
                    node.rf_run_id is None for node in host.physical.values()
                )

            async with asyncio.timeout(90):
                first = await member(1, ready_entered if end == "cancel_ready" else None)
                if end == "complete":
                    for ordinal in range(2, count + 1):
                        assert saved[-1]["status"] == "completed", saved[-1]["error"]
                        assert saved[-1]["cleanup"]["session_retained"]
                        await member(ordinal)
                elif end == "cancel_member":
                    assert first["cleanup"]["session_retained"]
                    await member(2, prepare_entered)
                elif end == "cancel_admission":
                    assert first["cleanup"]["session_retained"]
                    await member(2, admission_entered)

                ledger = []
                if end == "cancel_parent_close":
                    assert first["cleanup"]["session_retained"]
                    closing = asyncio.create_task(radio.close_numbered(numbered, ledger.append))
                    await fence_entered.wait()
                    closing.cancel()
                    assert not closing.done() and not fence_settled.is_set()
                    release_fence.set()
                    with pytest.raises(asyncio.CancelledError):
                        await closing
                clean = await radio.close_numbered(numbered, ledger.append)
                assert all(detail["confirmed"] for detail in clean.values())

            expected_statuses = {
                "complete": ["completed"] * count,
                "cancel_ready": ["cancelled"],
                "cancel_member": ["completed", "cancelled"],
                "cancel_admission": ["completed", "cancelled"],
                "admission_timeout": ["failed"],
                "cancel_parent_close": ["completed"],
                "fence_timeout": ["completed"],
                "ready_timeout": ["failed"],
                "observe_failure": ["failed"],
            }
            assert [record["status"] for record in saved] == expected_statuses[end]
            assert not radio.busy and all(node.rf_run_id is None for node in host.physical.values())
            assert calls[:5] == [
                ("config.set", 1, "A"),
                ("config.set", 1, "B"),
                ("session.open", 1, "A"),
                ("session.open", 1, "B"),
                ("ready", 1, None),
            ]
            assert calls.count(("fence", None, None)) == 1
            assert len([call for call in calls if call[0] == "session.close"]) == 2
            assert len({record["id"] for record in saved}) == len(saved)
            assert {record["wire_run_id"] for record in saved} == {numbered.wire_run_id}
            assert {record["session_id"] for record in saved} == {numbered.session_id}
            assert {record["security"]["key_set_id"] for record in saved} == {numbered.key_set_id}
            assert [item[0] for item in observations] == [record["id"] for record in saved]
            expected_fence = (
                {"confirmed": False, "reason": "clock_fence_timeout"}
                if end == "fence_timeout"
                else {"confirmed": True, "reason": None}
            )
            assert lifecycle.fence_result == expected_fence
            assert [row["clock_fence"] for row in ledger if "clock_fence" in row] == [
                expected_fence
            ]
            if end in ("cancel_parent_close", "fence_timeout"):
                assert "clock_fence" not in saved[-1]["cleanup"]
            else:
                assert saved[-1]["cleanup"]["clock_fence"] == expected_fence
            entered = [member for name, member, _ in calls if name == "admission_entered"]
            if not use_admission or end in ("cancel_ready", "ready_timeout"):
                assert not entered
            else:
                assert entered == [record["message_id"] for record in saved]
            if end in ("cancel_ready", "ready_timeout", "cancel_admission", "admission_timeout"):
                member = saved[-1]["message_id"]
                assert not any(name in tx_commands and index == member for name, index, _ in calls)
                if end in ("cancel_admission", "admission_timeout"):
                    assert saved[-1]["failure_stage"] == "clock_member_admission"
                    assert (
                        calls.index(("admission_settled", member, None))
                        < calls.index(("observe", member, None))
                        < calls.index(("fence", None, None))
                    )
            if end == "observe_failure":
                assert saved[-1]["clock_observation_error"] == "clock_observation_failed"
            for record, (_, prefix, projection, observed_status) in zip(
                saved, observations, strict=True
            ):
                wire = radio.content(record["id"], "wire").read_bytes()
                assert prefix and wire.startswith(prefix)
                assert record["wire_sha256"] == sha256(wire).hexdigest()
                assert record["cleanup"]["confirmed"]
                if observed_status == "completed":
                    recipe = known_data(
                        request.source_seed, record["message_id"], request.message_bytes
                    )
                    for kind in ("source", "recovered"):
                        assert record["saved_files"][kind]["sha256"] == sha256(recipe).hexdigest()
                    if record["status"] == "completed":
                        assert (
                            project_known_data(record, evidence_source="software_fixture")
                            == projection
                        )
            with pytest.raises(ValueError, match="TIME-02 C1"):
                await radio.start(request, numbered=numbered)
        finally:
            if bridge:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())
