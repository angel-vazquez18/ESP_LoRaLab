"""Verify ordinary SEC-01 positive cohorts on an isolated two-node fixture."""

import asyncio
from copy import deepcopy
from hashlib import sha256

import pytest
from test_multi_fragment_radio import Pair
from test_node_control_native import native_library as native_library

from lora_testbed.content_series import compare_protection, run_protection_series, run_request
from lora_testbed.experiments_v2 import known_data
from lora_testbed.host import Host
from lora_testbed.integration_matrices import MatrixRequest, compile_matrix
from lora_testbed.session_keys import require_public_metadata


def test_positive_plan_pairs_seed_and_preserves_numbering():
    matrix = MatrixRequest(catalog_id="SEC-01", groups=["C1", "C2"], seed=2**32 - 1)
    plan = compile_matrix(matrix)
    assert len(plan["cases"]) == 48
    for case in plan["cases"]:
        assert case["numbered_protection"] and case["message_count"] == 100
        first, last = (run_request(matrix, case, index) for index in (0, 99))
        assert first == last
        assert first.source_seed == (matrix.seed + case["repetition"] - 1) % 2**32
        assert first.radio.tx_power_dbm == 14
        assert first.link.fragment_payload_bytes == 160
        assert first.link.ack_mode == "none"


@pytest.mark.parametrize("direction", ["A_TO_B", "B_TO_A"])
def test_numbered_clear_and_gcm_share_data_but_not_sessions(tmp_path, native_library, direction):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, native_library)
        bridge = None
        try:
            await pair.connect()
            bridge = asyncio.create_task(pair.bridge())
            assert await host.physical["A"].request("status.get")
            matrix = MatrixRequest(
                catalog_id="SEC-01",
                groups=["C2"],
                repetitions=1,
                directions=[direction],
                messages_per_case=2,
            )
            cases = compile_matrix(matrix)["cases"]
            ledgers = {}

            async def run_child(request, numbered):
                started = await host.radio.start(request, numbered=numbered)
                await host.radio.task
                return host.radio.get(started["id"])

            async with asyncio.timeout(30):
                for case in cases:
                    ledger = []
                    request = run_request(matrix, case, 0)
                    case.update(
                        await run_protection_series(
                            host.radio, request, case["message_count"], run_child, ledger.append
                        )
                    )
                    assert case["assessment"] == "pass", (case, ledger)
                    assert case["cleanup_verified"] is True
                    assert case["measurements"]["verified_messages"] == 2
                    points = {row["ordinal"]: row for row in ledger if "ordinal" in row}
                    ledgers[case["id"]] = points
                    assert [point["ordinal"] for point in points.values()] == [1, 2]
                    assert len({point["session_id"] for point in points.values()}) == 1
                    assert len({point["wire_run_id"] for point in points.values()}) == 1
                    assert len({point["key_set_id"] for point in points.values()}) == 1
                    protected = case["security"] == "aes128_gcm"
                    assert bool(case["measurements"]["key_set_id"]) == protected
                    for ordinal, point in points.items():
                        require_public_metadata(point)
                        assert (
                            point["verification"]["sha256"]
                            == sha256(known_data(matrix.seed, ordinal, 321)).hexdigest()
                        )
                        assert point["authenticated_fragments"] == (3 if protected else 0)
                        assert point["authentication_rejections"] == 0
                        sizes = [216, 216, 57] if protected else [200, 200, 41]
                        assert point["protection_observation"]["frame_bytes"] == sizes
                        assert all(
                            settings["radio"]["tx_power_dbm"] == 14
                            for settings in point["applied_settings"].values()
                        )
                    assert ledger[-1]["dispatched_messages"] == 2
                    assert ledger[-1]["cleanup_confirmed"] is True
                    assert all(
                        "idle confirmed" in row["steps"]
                        for row in ledger[-1]["protection_session_cleanup"].values()
                    )

            clear, secure = (case["measurements"] for case in cases)
            assert clear["session_id"] != secure["session_id"]
            [comparison] = compare_protection(cases, ledgers.get)
            assert comparison["status"] == "complete"
            assert comparison["matched_pairs"] == comparison["timed_pairs"] == 2
            assert comparison["tag_bytes_per_protected_frame"] == 16
            assert comparison["overhead_bytes"] == 96
            assert comparison["protected"]["delivered_bytes"] == 642

            tampered = deepcopy(ledgers)
            tampered[cases[1]["id"]][2]["key_set_id"] = "wrong-nonsecret-identifier"
            [partial] = compare_protection(cases, tampered.get)
            assert partial["status"] == "inconclusive" and partial["matched_pairs"] == 1
            assert "overhead_bytes" not in partial

            historical = deepcopy(ledgers)
            historical[cases[0]["id"]][1].pop("protection_cohort_member")
            [partial] = compare_protection(cases, historical.get)
            assert partial["status"] == "inconclusive" and partial["matched_pairs"] == 1
        finally:
            if bridge:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("cancelled", [True, False])
def test_incomplete_cohort_closes_exact_session_and_preserves_evidence(
    tmp_path, native_library, cancelled
):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, native_library)
        bridge = None
        try:
            await pair.connect()
            bridge = asyncio.create_task(pair.bridge())
            matrix = MatrixRequest(
                catalog_id="SEC-01",
                groups=["C1"],
                directions=["A_TO_B"],
                subset_sizes=[16],
                repetitions=1,
                messages_per_case=3,
            )
            protected = next(
                case for case in compile_matrix(matrix)["cases"] if case["security"] == "aes128_gcm"
            )
            ledger = []

            async def run_child(request, numbered):
                ordinal = numbered.next_message
                if cancelled and ordinal == 2:
                    raise asyncio.CancelledError
                started = await host.radio.start(request, numbered=numbered)
                await host.radio.task
                child = host.radio.get(started["id"])
                if ordinal == 2:
                    child["security"]["assessment"]["node_reported_authenticated_fragments"] = 0
                return child

            async with asyncio.timeout(20):
                args = (host.radio, run_request(matrix, protected, 0), 3, run_child, ledger.append)
                if cancelled:
                    with pytest.raises(asyncio.CancelledError):
                        await run_protection_series(*args)
                else:
                    result = await run_protection_series(*args)
                    assert result["assessment"] == "inconclusive"
                    assert result["measurements"]["verified_messages"] == 2
                    assert ledger[1]["verification"]["bytes_equal"] is True
                    assert ledger[1]["exclusions"] == ["positive_security_evidence"]
                    assert ledger[2]["ordinal"] == 3 and not ledger[2]["exclusions"]
            assert ledger[0]["ordinal"] == 1 and not ledger[0]["exclusions"]
            assert ledger[0]["session_id"] == ledger[-1]["session_id"]
            assert ledger[-1]["dispatched_messages"] == (2 if cancelled else 3)
            assert ledger[-1]["assessed_ordinals"] == ([1] if cancelled else [1, 2, 3])
            assert ledger[-1]["undispatched_ordinals"] == ([3] if cancelled else [])
            assert ledger[-1]["cleanup_confirmed"] is True
            assert not host.radio.busy
        finally:
            if bridge:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())
