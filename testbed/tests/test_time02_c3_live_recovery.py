"""C3 edge interventions in two isolated native firmware and protected radio owners."""

import asyncio
import json
from contextlib import suppress
from itertools import product
from time import monotonic_ns

import pytest
import test_clock_command_wire_native as wire_clock
from test_time02_c4_live_recovery import TimedPair, TrustedPreparation
from test_time02_c4_live_recovery import clock_ports as clock_ports
from test_time02_live_adapter import native_library as native_library
from time02_scope import restore_time02_scope as restore_time02_scope

from lora_testbed.clock_analysis import INTERVAL_US
from lora_testbed.experiments_v2 import known_data
from lora_testbed.host import Host
from lora_testbed.integration_matrices import MatrixRequest
from lora_testbed.time02_acquisition import _canonical, _sha


class PulseInterventionPair(TimedPair):
    def __init__(self, host, lib, ports):
        super().__init__(host, lib, ports)
        self.pulse_index = 0
        self.intervention = None
        self.witnessed = False

    def tick(self):
        now = wire_clock.BASE + (monotonic_ns() - self.origin) // 1_000
        if self.ports["A"].port_flags() & 2:
            if self.next_edge is None:
                self.next_edge = now + INTERVAL_US
                self.pulse_index = 0
            while True:
                intervention = self.intervention if not self.witnessed else None
                if intervention and intervention["reference_event_us"] < self.next_edge:
                    event = intervention["reference_event_us"]
                    if now < event:
                        break
                    assert intervention["request"]["variant"] == "extra_edge"
                    self.ports["B"].set_clock(event, True)
                    self.witnessed = True
                if self.next_edge > now:
                    break
                missing = intervention and intervention["reference_event_us"] == self.next_edge
                self.ports["A"].set_clock(self.next_edge, True)
                if missing:
                    assert intervention["request"]["variant"] == "missing_edge"
                    self.witnessed = True
                else:
                    self.ports["B"].set_clock(self.next_edge, True)
                self.next_edge += INTERVAL_US
                self.pulse_index += 1
        else:
            self.next_edge = None
        for port in self.ports.values():
            port.set_clock(now, False)
        for serial in self.serials.values():
            serial.core.time = now


class TrustedPulsePreparation(TrustedPreparation):
    def __init__(self, pair, *, wrong_scope=False):
        super().__init__(pair)
        self.wrong_scope = wrong_scope

    async def intervene_pulse(self, request):
        with self.pair.lock:
            self.pair.tick()
            assert self.pair.intervention is None
            reference_event = self.pair.next_edge
            index = self.pair.pulse_index
            if request.variant == "extra_edge":
                reference_event += INTERVAL_US // 2
                index += 1
            self.pair.intervention = {
                "format": "time02_pulse_intervention_v1",
                "request": request.model_dump(),
                "pulse_index": index,
                "reference_event_us": reference_event,
                "observed_fault_count": 1,
            }
        while True:
            await asyncio.sleep(0.01)
            with self.pair.lock:
                if self.pair.witnessed:
                    source = self.pair.intervention
                    break
        if self.wrong_scope:
            source = {
                **source,
                "request": source["request"] | {"calibration_id": request.intervention_id},
            }
        return _canonical(source)


@pytest.mark.parametrize(
    ("variant", "direction", "repetition", "wrong_scope"),
    [
        pytest.param(
            variant, direction, repetition, False, id=f"{variant}-{direction}-{repetition}"
        )
        for variant, direction, repetition in product(
            ("missing_edge", "extra_edge"), ("A_TO_B", "B_TO_A"), range(1, 4)
        )
    ]
    + [pytest.param("missing_edge", "A_TO_B", 1, True, id="wrong-instrument-scope")],
)
def test_numbered_c3_retains_attributed_fault_and_calibrated_controls(
    native_library, clock_ports, tmp_path, variant, direction, repetition, wrong_scope
):
    async def scenario():
        host = Host(tmp_path)
        pair = PulseInterventionPair(host, native_library, clock_ports)
        bridge = None
        try:
            await pair.connect()
            bridge = asyncio.create_task(pair.bridge())
            spec = MatrixRequest(
                catalog_id="TIME-02",
                groups=["C3"],
                directions=[direction],
                repetitions=repetition,
                seed=743,
                time02_load_condition={
                    "kind": "processing",
                    "profile_id": "unapplied-native-load",
                    "profile_sha256": "ab" * 32,
                },
            )
            host.procedures.matrices.mount_time02_numbered(TrustedPreparation(pair))
            dry = host.procedures.matrix_preview(spec, host.radio)
            assert dry["ready_case_count"] == 0
            host.procedures.matrices.mount_time02_numbered(
                TrustedPulsePreparation(pair, wrong_scope=wrong_scope)
            )
            preview = host.procedures.matrix_preview(spec, host.radio)
            loaded = [case for case in preview["cases"] if case["condition"] == "loaded"]
            assert len(loaded) == 2 * repetition and not any(case["ready"] for case in loaded)
            [selected] = [
                case["id"]
                for case in preview["cases"]
                if case["ready"] and case["variant"] == variant and case["repetition"] == repetition
            ]
            subset = host.procedures.matrix_preview(spec, host.radio, case_ids=[selected])
            started = await host.start_procedure_matrix(
                spec, expected_plan_sha256=subset["sha256"], case_ids=[selected]
            )
            async with asyncio.timeout(45):
                await host.procedures.task
            [case] = host.procedures.get(started["id"])["cases"]
            evidence = case["measurements"]["time02_invalidity_cohort"]
            assert case["source_seed"] == spec.seed + repetition - 1
            assert case["cleanup_verified"]
            assert all(not port.port_flags() & 7 for port in clock_ports.values())
            assert all(not node.health.security_ready for node in host.physical.values())
            assert pair.witnessed
            if wrong_scope:
                assert case["assessment"] == "inconclusive"
                assert [row["ordinal"] for row in evidence["members"]] == [1]
                assert len(pair.frames) == 1
                assert "recovery_review" not in evidence
                assert case["measurements"]["time02_capture_epochs"][0]["state"] == "partial"
                assert (
                    host.radio.get(case["run_ids"][1])["error"]
                    == "invalid_original_intervention_scope"
                )
                return
            assert case["assessment"] == "pass", (
                case.get("reason"),
                evidence.get("exclusions"),
                [host.radio.get(identifier)["error"] for identifier in case["run_ids"]],
            )
            assert len(pair.frames) == 10
            assert evidence["invalidated_capture"]["state"] == "invalidity_verified"
            assert evidence["invalidated_epoch"]["variant"] == variant
            assert evidence["invalidated_epoch"]["intervention"]["request"]["variant"] == variant
            assert evidence["invalidated_epoch"]["rejected_edge"]["local_interval_us"] == (
                2 * INTERVAL_US if variant == "missing_edge" else INTERVAL_US // 2
            )
            assert evidence["invalidated_epoch"]["intervention_sha256"] == _sha(
                _canonical(pair.intervention)
            )
            members = evidence["members"]
            assert [row["ordinal"] for row in members] == list(range(1, 11))
            assert all(members[i]["projection"]["valid"] for i in (0, 9))
            for member in members[1:9]:
                excluded = member["live_projection"]
                assert excluded["reason"] == variant
                assert excluded["tx_command_to_rx_done_us"] is None
                assert excluded["tx_command_to_application_accept_us"] is None
            assert evidence["recovery_review"]["unmapped_ordinals"] == list(range(2, 10))
            children = [host.radio.get(member["child_run_id"]) for member in members]
            assert (
                len(
                    {
                        (child["session_id"], child["wire_run_id"], child["security"]["key_set_id"])
                        for child in children
                    }
                )
                == 1
            )
            for ordinal, child in enumerate(children, 1):
                expected = known_data(case["source_seed"], ordinal, case["message_bytes"])
                assert host.radio.content(child["id"], "source").read_bytes() == expected
                assert host.radio.content(child["id"], "recovered").read_bytes() == expected
            documents = [item["document"] for item in host.procedures.evidence(started["id"])]
            [raw] = [
                row["time02_pulse_intervention_bytes"]
                for row in documents
                if "time02_pulse_intervention_bytes" in row
            ]
            assert json.loads(raw) == pair.intervention
        finally:
            if bridge:
                bridge.cancel()
                with suppress(asyncio.CancelledError):
                    await bridge
            await host.close()

    asyncio.run(scenario())
