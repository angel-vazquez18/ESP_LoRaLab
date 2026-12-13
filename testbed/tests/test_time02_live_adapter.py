"""The owned TIME-02 coordinator on two isolated NodeSessions and the real mounted firmware."""

import asyncio
import hashlib
import json
from contextlib import asynccontextmanager
from ctypes import CFUNCTYPE, c_bool, c_void_p
from fractions import Fraction
from time import monotonic_ns
from uuid import UUID

import pytest
import test_clock_command_wire_native as native_wire
from test_node_control_native import NativeSerial
from test_node_control_native import native_library as native_library

from lora_testbed import time02_live_adapter as timing
from lora_testbed.clock_analysis import ClockEvidence
from lora_testbed.clock_rf_evidence import radio_clock_context
from lora_testbed.live_clock import ClockContext
from lora_testbed.nodes import NodeSession
from lora_testbed.physical_adapter import PhysicalAdapter
from lora_testbed.session_keys import EphemeralKeySet
from lora_testbed.time02_verified_archive import VerifiedArchiveCustody, open_verified_archive
from lora_testbed.v2 import Command, Reply

PROFILE = hashlib.sha256(b"isolated native timing supplement fixture declaration").hexdigest()
INSTRUMENT = b"isolated scope fixture bound; synthetic edge timestamps; no hardware"
SESSION = "123456789abcdef0"


@pytest.fixture(scope="module")
def ports(tmp_path_factory):
    # Each native shared library owns independent clock peripherals, capture state and receive port.
    return {r: native_wire.library.__wrapped__(tmp_path_factory) for r in "AB"}


class FixtureSerial(NativeSerial):
    def __init__(self, *args, role, fixture_pulses, advertise, clock_supplement=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.role, self.fixture_pulses, self.advertise = role, fixture_pulses, advertise
        self.clock_supplement = clock_supplement or {}
        self.edit_clock_reply = None
        self.history = []
        self.install_args = []
        self.core.realtime = False
        self.core.time = native_wire.BASE

    def write(self, raw):
        msg = json.loads(raw)
        self.history.append(msg["name"])
        if msg["name"] == "clock.install":
            self.install_args.append(msg["args"])
        if self.role == "A" and msg["name"] == "clock.page":
            self.fixture_pulses()
        return super().write(raw)

    def _pump(self):
        self.core.tick()
        for record in self.core.drain():
            data = record.get("result") or record.get("data") or {}
            for field in ("capabilities", "capability_availability"):
                if caps := data.get(field):
                    assert caps["clock_sync"] is False
                    if self.advertise:
                        caps["clock_sync"] = True
                        caps["resource_limits"]["time02_clock"] = {
                            "profile": "time02_owned_clock_v1",
                            "schema_sha256": PROFILE,
                            "commands": list(timing.COMMANDS),
                            "max_page_edges": 8,
                            **self.clock_supplement,
                        }
            if self.edit_clock_reply and "activation" in data:
                self.edit_clock_reply(data)
            self.queue.put(json.dumps(record, separators=(",", ":")).encode() + b"\n")


def fixture_id(value, fresh):
    return str(UUID(bytes=bytes([value + int(fresh)]) + bytes([value]) * 15))


def pulse_frame(capture, index):
    return {
        "frame_id": f"isolated-pulse-{index}",
        "sender_role": "A",
        "sender_clock": capture._identity("A").model_dump(),
        "receiver_clock": capture._identity("B").model_dump(),
        "tx_command_us": native_wire.BASE + (index + 1) * 100_010 + 10,
        "rx_done_us": native_wire.BASE + (index + 1) * 100_000 + 100,
        "application_accept_us": native_wire.BASE + (index + 1) * 100_000 + 150,
    }


@asynccontextmanager
async def pair(
    core,
    ports,
    monkeypatch,
    *,
    advertise=True,
    previous=None,
    fresh=False,
    protected=False,
    activation_versions=None,
):
    # Only this isolated test admits the never-physical "fixture" timestamp method.
    monkeypatch.setattr(timing, "CAPTURE_METHODS", timing.CAPTURE_METHODS | {"fixture"})
    serials, nodes = {}, {}
    pulse_control = {"enabled": True, "batch": 8, "damage": None}
    activation_versions = activation_versions or {}
    retained_callback = None
    keys = EphemeralKeySet() if protected else None

    def pulses():
        if not pulse_control["enabled"] or not ports["A"].port_flags() & 2:
            return
        for _ in range(pulse_control["batch"]):
            for r in "AB":
                increment = 100_010 if r == "A" else 100_000
                if pulse_control["damage"] == r:
                    increment += 100_000
                    pulse_control["damage"] = None
                with serials[r].lock:
                    ports[r].pulse_wire(increment)
                    serials[r].core.time += increment

    try:
        for role in "AB":
            ports[role].reset_wire(int(role == "B"))
            device = native_wire.A if role == "A" else native_wire.B
            serial = FixtureSerial(
                core,
                role=role,
                fixture_pulses=pulses,
                advertise=advertise,
                clock_supplement=(
                    {"activation_receipt_version": activation_versions[role]}
                    if role in activation_versions
                    else {}
                ),
                device=device,
                boot=2**32 - 1,
                radio=core.native_radio_create(),
            )
            serials[role] = serial
            node = NodeSession(role, lambda *_: None, lambda _, exact=serial: exact)
            nodes[role] = node
            node.client_id = native_wire.OWNER
            await node.connect("isolated-" + role)
            peer = native_wire.B if role == "A" else native_wire.A
            args = (
                keys.arguments(role, SESSION, peer, f"{peer}:4294967295")
                if keys
                else {
                    "session_id": SESSION,
                    "peer_device_id": peer,
                    "peer_boot_id": f"{peer}:4294967295",
                    "security": "none",
                    "tx_key_hex": None,
                    "rx_key_hex": None,
                }
            )
            try:
                serial.setup_trace = []
                await node.request(
                    "session.open",
                    args,
                    run_id=native_wire.RUN,
                    on_record=serial.setup_trace.append if keys else None,
                    key_set_id=keys.key_set_id if keys else None,
                )
            finally:
                args.clear()
            await node.request("config.set", {"radio": {}, "link": {}})
            await node.request("status.get")
            ports[role].configure_dispatch(1, int(SESSION, 16))
            if fresh:
                ports[role].adjust_wire(26)
        config = ClockContext(
            run_id=native_wire.RUN, session_id=SESSION, configuration_sha256="66" * 32
        )
        if keys:
            keys.close()
            config = radio_clock_context(
                {
                    "id": native_wire.RUN,
                    "session_id": SESSION,
                    "applied_settings": {
                        r: {k: getattr(n.health, k) for k in ("config_revision", "radio", "link")}
                        for r, n in nodes.items()
                    },
                }
            )
            for lib in ports.values():
                lib.configure_clock_digest(bytes.fromhex(config.configuration_sha256))
        core.clock_control_armed.argtypes = [c_void_p, c_void_p, c_void_p]
        core.clock_control_armed.restype = c_bool
        core.node_control_prepare_clock.argtypes = [c_void_p] * 5
        core.node_control_prepare_clock.restype = c_bool

        @CFUNCTYPE(c_bool, c_void_p, c_void_p, c_void_p)
        def peer_receipt(_, _scope, out):
            # The test supervisor asks the actual separately armed B on demand at A emission.
            with serials["B"].lock:
                return core.clock_control_armed(
                    ports["B"].dispatch_control(), ports["B"].dispatch_scope(), out
                )

        retained_callback = peer_receipt
        for role in "AB":
            with serials[role].lock:
                assert core.node_control_prepare_clock(
                    serials[role].core.node,
                    ports[role].dispatch_control(),
                    ports[role].dispatch_scope(),
                    retained_callback if role == "A" else None,
                    None,
                )
        captures = {
            r.lower(): {
                "identity": {
                    "device_id": nodes[r].identity.device_id,
                    "boot_id": nodes[r].identity.boot_id,
                    "capture_id": fixture_id(0x44 if r == "A" else 0x55, fresh),
                },
                "quantum_us": 1,
                "edges": [],
            }
            for r in "AB"
        }
        evidence = ClockEvidence.model_validate(
            {
                **captures,
                "calibration_id": fixture_id(0x33, fresh),
                "pulse_interval_tolerance_us": 100,
                "capture_bounds": {
                    "evidence_sha256": hashlib.sha256(INSTRUMENT).hexdigest(),
                    "skew_us": 8,
                    "drift_ppm": 100,
                },
            }
        )
        prepared = {
            r: dict(
                connection_id=nodes[r].connection_id,
                owner_id=nodes[r].client_id,
                config_revision=1,
                deadline_local_us=native_wire.BASE + 9_000_000,
                capture_method="fixture",
            )
            for r in "AB"
        }
        capture = timing.Time02LiveCapture(
            PhysicalAdapter(nodes),
            config,
            evidence,
            prepared,
            INSTRUMENT,
            expected_schema_sha256=PROFILE,
            previous=previous,
        )
        yield capture, pulse_control, ports, nodes
    finally:
        if keys:
            keys.close()
        for role in nodes:
            await nodes[role].close()
        assert retained_callback is None or callable(retained_callback)


def test_native_pair_strict_handoffs_exact_mapping_observation_and_archive(
    native_library, ports, monkeypatch
):
    async def scenario():
        async with pair(native_library, ports, monkeypatch) as (capture, pulse, ports_, nodes):
            rows, voice = [], []

            async def work(active):
                pulse["enabled"] = False
                # Advance the fixture's authoritative reply clock and observe it on both roles.
                for node in nodes.values():
                    with node.serial.lock:
                        node.serial.core.time += 2_000
                await active._refresh()
                for sender, receiver in (("A", "B"), ("B", "A")):
                    tx_index = active._latest_install + 1
                    tx = native_wire.BASE + tx_index * (100_010 if sender == "A" else 100_000)
                    rx = native_wire.BASE + tx_index * (100_010 if receiver == "A" else 100_000)
                    rows.append(
                        await active.project_frame(
                            {
                                "frame_id": "native-" + sender,
                                "sender_role": sender,
                                "sender_clock": getattr(
                                    capture.capture, sender.lower()
                                ).identity.model_dump(),
                                "receiver_clock": getattr(
                                    capture.capture, receiver.lower()
                                ).identity.model_dump(),
                                "tx_command_us": tx + 10,
                                "rx_done_us": rx + 100,
                                "application_accept_us": rx + 150,
                            }
                        )
                    )

                    voice.append(
                        await active.project_voice(
                            {
                                "clip_id": "isolated-" + sender,
                                "sender_role": sender,
                                "capture_start": {
                                    "clock": active._identity(sender).model_dump(),
                                    "artifact_sha256": "ab" * 32,
                                    "operation_id": fixture_id(0x12, False),
                                    "local_us": tx + 10,
                                },
                                "playback_completion": {
                                    "clock": active._identity(receiver).model_dump(),
                                    "artifact_sha256": "cd" * 32,
                                    "operation_id": fixture_id(0x13, False),
                                    "local_us": rx + 1000,
                                },
                            }
                        )
                    )

            archive = await capture.run(work)
            proof = capture.snapshot()
            assert all(row["valid"] for row in rows + voice) and len(rows) == len(voice) == 2
            assert ports_["A"].source_count() == 1 and ports_["B"].source_count() == 0
            assert proof["arm_receipts"]["B"]["count"] == 0
            assert proof["installed_mappings"]["B"]["scale"] == {
                "whole": 1,
                "fraction": 1,
                "denominator": 10000,
            }
            assert proof["installed_mappings"]["A"]["scale"] == {
                "whole": 1,
                "fraction": 0,
                "denominator": 1,
            }
            assert proof["installed_mappings"]["B"]["uncertainty_us"] >= 10
            assert all(
                proof["cleanup"][r]["confirmed"] and not ports_[r].port_flags() & 3 for r in "AB"
            )
            assert proof["acquisition"]["hardware_validated"] is False
            assert len(proof["acquisition"]["raw_capture"]["a"]["edges"]) >= 32
            assert native_wire.OWNER.encode() not in archive
            assert archive == capture.archive()

    asyncio.run(scenario())


def test_missing_real_supplement_never_arms(native_library, ports, monkeypatch):
    async def scenario():
        async with pair(native_library, ports, monkeypatch, advertise=False) as (capture, _, _, _):
            with pytest.raises(timing.ClockAcquisitionError, match="supplement_unavailable"):
                await capture.run()
            assert not capture.cleanup
            assert sum(ports[r].start_count() for r in "AB") == 0

    asyncio.run(scenario())


async def fixture_radio_retirement(capture, *, sender_role="A", terminal_completed=True):
    """Script completed finite summaries and obtain native stop/status readbacks."""
    lines = []

    def retain(role, value):
        row = {
            "role": role,
            "recorded_at": "2026-12-12T00:00:00+00:00",
            "host_monotonic_ns": monotonic_ns(),
            **value,
        }
        lines.append(json.dumps(row, separators=(",", ":")).encode() + b"\n")

    for role in "AB":
        binding = capture.bindings[role]
        command = Command(
            command_id=fixture_id(0xA1 if role == "A" else 0xB1, False),
            command_seq=1,
            client_id=capture.prepared[role].owner_id,
            target_boot_id=binding["boot_id"],
            name="run.summary",
            run_id=capture.context.run_id,
        )
        retain(role, {"direction": "host_to_node", "record": command.model_dump()})
        receiver = role != sender_role
        reply = Reply(
            command_id=command.command_id,
            command_seq=command.command_seq,
            device_id=binding["device_id"],
            boot_id=binding["boot_id"],
            uptime_us=capture._last_uptime[role],
            ok=True,
            error=None,
            result={
                "role": "receiver" if receiver else "sender",
                "session_id": capture.context.session_id,
                "config_revision": capture.prepared[role].config_revision,
                "intended_messages": 1,
                "started_messages": 1,
                "finished_messages": 1,
                "original_packets": 8,
                "tx_attempts": 8,
                "radio_observations": 8,
                "accepted_fragments": 8,
                "duplicates": 0,
                "delivered_messages": int(receiver),
                "failed_messages": 0,
                "useful_source_bytes": 0 if receiver else 1200,
                "useful_delivered_bytes": 1200 if receiver else 0,
                "first_tx_command_us": None,
                "last_tx_done_us": None,
                "first_rx_us": None,
                "last_rx_us": None,
                "stop_reason": "completed" if terminal_completed else "operator",
                "telemetry_drops": 0,
                "validity_reasons": [],
            },
        )
        retain(role, {"direction": "node_to_host", "record": reply.model_dump()})
    for name, args, run_id in (
        ("run.stop", {"reason": "operator"}, capture.context.run_id),
        ("status.get", {}, None),
    ):
        for role in "AB":
            await capture.adapter.request(
                capture.bindings[role],
                name,
                args,
                run_id=run_id,
                retries=0,
                timeout=0.75,
                on_record=lambda record, role=role: retain(role, record),
            )
    return b"".join(lines)


@pytest.mark.parametrize(
    ("sender_role", "terminal_completed"), [("A", True), ("B", True), ("A", False)]
)
def test_post_radio_clock_requires_complete_terminal_and_keeps_scope(
    native_library, ports, monkeypatch, sender_role, terminal_completed
):
    async def scenario():
        async with pair(native_library, ports, monkeypatch, protected=True) as (
            capture,
            pulses,
            _,
            nodes,
        ):
            capture.bind_protected_workload(post_radio_scope=(sender_role, 1_200))
            retained = {}

            async def stop():
                original = await fixture_radio_retirement(
                    capture, sender_role=sender_role, terminal_completed=terminal_completed
                )
                retained["wire_sha256"] = hashlib.sha256(original).hexdigest()
                return original

            async def work(active):
                pulses["enabled"] = False
                proof = await active.retire_protected_radio(stop)
                assert proof["wire_sha256"] == retained["wire_sha256"]
                assert proof["run_id"] == active.context.run_id
                assert proof["session_id"] == active.context.session_id
                for role, node in nodes.items():
                    assert node.rf_run_id == active.context.run_id
                    assert node.health.security_ready is False
                    role_proof = proof["roles"][role]
                    assert (
                        role_proof["terminal_reply_uptime_us"]
                        <= role_proof["stop_reply_uptime_us"]
                        <= role_proof["clock_lookup_uptime_us"]
                    )
                await active._refresh()
                with pytest.raises(ValueError, match="retirement_outside_reviewed_clock_scope"):
                    await active.retire_protected_radio(stop)

            if terminal_completed:
                await capture.run(work)
                assert capture.snapshot()["protected_radio_retirement"]["wire_sha256"] == (
                    retained["wire_sha256"]
                )
                capture.verified_archive()
            else:
                with pytest.raises(ValueError, match="unverified_protected_radio_retirement"):
                    await capture.run(work)
                assert "protected_radio_retirement" not in capture.snapshot()
            assert all(capture.cleanup[r]["evidence_complete"] for r in "AB")

    asyncio.run(scenario())


@pytest.mark.parametrize("version", [None, True, 1.0, "1", 0, 2])
def test_activation_supplement_version_is_exact_integer(version):
    with pytest.raises(ValueError):
        timing._Supplement.model_validate(
            {
                "profile": "time02_owned_clock_v1",
                "schema_sha256": PROFILE,
                "commands": list(timing.COMMANDS),
                "max_page_edges": timing.PAGE_LIMIT,
                "activation_receipt_version": version,
            }
        )


def test_activation_declaration_must_match_identity_and_health(native_library, ports, monkeypatch):
    async def scenario():
        async with pair(native_library, ports, monkeypatch) as (capture, _, _, nodes):
            caps = nodes["A"].health.capability_availability
            caps.resource_limits["time02_clock"]["activation_receipt_version"] = 1
            with pytest.raises(
                timing.ClockAcquisitionError, match="activation_capability_mismatch"
            ):
                await capture.run()
            assert not capture.cleanup
            assert sum(ports[r].start_count() for r in "AB") == 0

    asyncio.run(scenario())


@pytest.mark.parametrize("versions", [{"A": 1}, {"A": 1, "B": 1}])
def test_native_activation_requests_follow_per_role_opt_in(
    native_library, ports, monkeypatch, versions
):
    async def scenario():
        async with pair(native_library, ports, monkeypatch, activation_versions=versions) as (
            capture,
            _,
            _,
            nodes,
        ):
            await capture.run()
            raw, companion = capture.verified_archive()
            receipt_bytes = capture.install_acknowledgements(raw)
            receipt = json.loads(receipt_bytes)
            assert receipt["format"] == "time02_install_acknowledgements_v2"
            assert receipt["activation_receipt_versions"] == versions
            reader = open_verified_archive(
                raw,
                companion,
                custody=VerifiedArchiveCustody(
                    acquisition_sha256=hashlib.sha256(raw).hexdigest(),
                    companion_sha256=hashlib.sha256(companion).hexdigest(),
                    observers={},
                ),
            )
            assert (
                reader.verify_install_activations(
                    receipt, expected_sha256=hashlib.sha256(receipt_bytes).hexdigest()
                ).keys()
                == versions.keys()
            )
            for row in receipt["acknowledgements"]:
                role = row["role"]
                [request] = nodes[role].serial.install_args
                if role in versions:
                    assert type(request["activation_receipt_version"]) is int
                    assert request["activation_receipt_version"] == 1
                    assert row["activation"]["version"] == 1
                    assert row["activation"]["previous_pulse_index"] is None
                    assert row["activation"]["pulse_index"] == row["mapping"]["pulse_index"]
                    assert row["activation"] == row["normalized_reply"]["result"]["activation"]
                    assert (
                        row["mapping"]["update_local_us"]
                        <= row["pre_install_uptime_us"]
                        <= row["activation"]["activated_local_us"]
                        <= row["reply_uptime_us"]
                    )
                else:
                    assert "activation_receipt_version" not in request
                    assert "activation" not in row
                assert "activation_receipt_version" not in row["mapping"]

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"version": True}, "invalid_install_activation"),
        ({"activated_local_us": 0}, "invalid_install_activation"),
        ({"activated_local_us": 2**53}, "invalid_install_activation"),
        ({"pulse_index": 30}, "invalid_install_activation"),
        ({"previous_pulse_index": 0}, "invalid_install_activation"),
        (None, "malformed_clock_reply"),
    ],
)
def test_native_activation_rejects_unattestable_success(
    native_library, ports, monkeypatch, change, reason
):
    async def scenario():
        async with pair(
            native_library, ports, monkeypatch, activation_versions={"A": 1, "B": 1}
        ) as (capture, _, _, nodes):

            def edit(result):
                if change is None:
                    del result["activation"]
                else:
                    result["activation"].update(change)

            nodes["A"].serial.edit_clock_reply = edit
            with pytest.raises(timing.ClockAcquisitionError, match=reason):
                await capture.run()
            proof = capture.snapshot()
            assert not proof["verified_installs"]
            assert not json.loads(capture.install_acknowledgements(capture.archive()))[
                "acknowledgements"
            ]
            assert all(capture.cleanup[role]["evidence_complete"] for role in "AB")

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (Fraction(1, 2**64 - 1), {"whole": 0, "fraction": 1, "denominator": str(2**64 - 1)}),
        (Fraction(-3, 2), {"whole": -2, "fraction": 1, "denominator": 2}),
    ],
)
def test_exact_rational_wires(value, expected):
    assert timing._coefficient(value) == expected
    with pytest.raises(timing.ClockAcquisitionError):
        timing._coefficient(Fraction(1, 2**64))


@pytest.mark.parametrize(
    ("defect", "reason"),
    [
        ("instrument", "invalid_instrument_or_capture_binding"),
        ("schema", "clock_supplement_mismatch"),
        ("wrong_epoch", "wrong_clock_epoch"),
        ("count_type", "receiver_not_freshly_armed"),
        ("page_method", "discontinuous_or_foreign_clock_page"),
        ("readback_type", "mapping_readback_mismatch"),
    ],
)
def test_reject_unbound_or_corrupted_acquisition(
    native_library, ports, monkeypatch, defect, reason
):
    async def scenario():
        async with pair(native_library, ports, monkeypatch) as (capture, _, _, _):
            if defect == "instrument":
                capture.instrument += b"changed"
            if defect == "schema":
                capture.schema = "00" * 32
            original = capture.adapter.request
            used = False

            async def injected(binding, name, *args, **kwargs):
                nonlocal used
                result = await original(binding, name, *args, **kwargs)
                if binding["role"] == "B" and not used:
                    if name == "clock.receipt" and defect == "wrong_epoch":
                        result["epoch"]["a"]["capture_id"] = fixture_id(0x55, False)
                    elif name == "clock.receipt" and defect == "count_type":
                        result["count"] = False
                    elif name == "clock.page" and defect == "page_method":
                        result["page"]["capture_method"] = "isr_timestamp"
                    elif name == "clock.lookup" and defect == "readback_type":
                        result["mapping"]["scale"]["whole"] = True
                    else:
                        return result
                    used = True
                return result

            monkeypatch.setattr(capture.adapter, "request", injected)
            with pytest.raises(timing.ClockAcquisitionError, match=reason):
                await capture.run()
            proof = capture.snapshot()
            assert proof["failure"]["reason"] == reason
            assert proof["acquisition"]["state"] == "invalid"
            assert not proof["verified_installs"]
            assert all(not ports[r].port_flags() & 3 for r in "AB")
            if defect in {"instrument", "schema"}:
                assert not capture.cleanup and sum(ports[r].start_count() for r in "AB") == 0
            else:
                assert all(capture.cleanup[r]["evidence_complete"] for r in "AB")
            if defect in {"instrument", "schema", "wrong_epoch", "count_type"}:
                assert ports["A"].source_count() == 0
            if defect == "page_method":
                assert len(proof["terminal_pages"]["B"][0]["edges"]) == 8

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("damage", "expected"),
    [
        ("B", "clock_capture_bad_interval"),
        ("expiry", "calibration_expired"),
    ],
)
def test_failure_after_valid_fit_retains_reports_and_fences(
    native_library, ports, monkeypatch, damage, expected
):
    async def scenario():
        async with pair(native_library, ports, monkeypatch) as (capture, pulse, _, _):

            async def work(active):
                assert active._latest_install >= 31
                if damage == "expiry":
                    pulse["enabled"] = False
                    ports["B"].adjust_wire(10)
                else:
                    pulse.update(batch=1, damage=damage)
                await asyncio.Event().wait()

            with pytest.raises(timing.ClockAcquisitionError, match=expected):
                await capture.run(work)
            proof = capture.snapshot()
            assert len(proof["verified_installs"]) >= 1
            assert all(capture.cleanup[r]["confirmed"] for r in "AB")
            assert proof["failure"]["reason"] == expected
            assert proof["acquisition"]["invalidation"]["reason"] == expected
            if damage == "B":
                assert proof["failure"]["reports"]["B"]["rejected_edge"]
            else:
                assert proof["acquisition"]["state"] == "expired"
            assert capture.archive()

    asyncio.run(scenario())


def test_cancel_then_native_fresh_pair_refits_and_preserves_prior_archive(
    native_library, ports, monkeypatch
):
    async def scenario():
        async with pair(native_library, ports, monkeypatch) as (first, pulse, _, _):
            pulse["enabled"] = False
            pending = asyncio.create_task(first.run())
            async with asyncio.timeout(2):
                while ports["A"].source_count() != 1:
                    await asyncio.sleep(0.005)
            pending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await pending
            assert first.snapshot()["failure"]["reason"] == "acquisition_cancelled"
            assert all(first.cleanup[r]["confirmed"] for r in "AB")
            saved = first.archive()
            with pytest.raises(ValueError, match="fresh instance"):
                await first.run()
        async with pair(native_library, ports, monkeypatch, previous=first, fresh=True) as (
            second,
            _,
            _,
            _,
        ):
            assert second.capture.calibration_id != first.capture.calibration_id
            assert all(
                second._identity(r).capture_id != first._identity(r).capture_id for r in "AB"
            )
            await second.run()
            assert second.snapshot()["verified_installs"][0]["pulse_index"] == 31
            assert first.archive() == saved

    asyncio.run(scenario())


def test_observed_boot_replacement_suppresses_cleanup_on_foreign_connection(
    native_library, ports, monkeypatch
):
    async def scenario():
        async with pair(native_library, ports, monkeypatch) as (first, pulse, _, nodes):
            old = nodes["B"].identity

            async def work(active):
                pulse["enabled"] = False
                nodes["B"].identity = old.model_copy(update={"boot_id": old.device_id + ":1"})
                await asyncio.Event().wait()

            try:
                with pytest.raises(
                    timing.ClockAcquisitionError, match="device_boot_or_capture_changed"
                ):
                    await first.run(work)
                proof = first.snapshot()
                assert proof["cleanup"]["A"]["confirmed"]
                assert not proof["cleanup"]["B"]["confirmed"]
                assert proof["wire_counts"]["B"]["clock.stop"] == 0
                assert proof["failure"]["retired"]["B"]["boot_id"] == old.device_id + ":1"
            finally:
                nodes["B"].identity = old
        with pytest.raises(timing.ClockAcquisitionError, match="cannot_reuse_retired_boot"):
            async with pair(native_library, ports, monkeypatch, previous=first, fresh=True):
                pytest.fail("a retired boot cannot contribute to another fit")

    asyncio.run(scenario())


def test_rolling_updates_and_no_projection_after_stop(native_library, ports, monkeypatch):
    async def scenario():
        async with pair(native_library, ports, monkeypatch) as (capture, pulse, _, _):

            async def work(active):
                pulse["batch"] = 1
                async with asyncio.timeout(2):
                    while len(active.snapshot()["verified_installs"]) < 3:
                        await asyncio.sleep(0.002)
                pulse["enabled"] = False

            await capture.run(work)
            proof = capture.snapshot()
            indexes = [record["pulse_index"] for record in proof["verified_installs"]]
            assert indexes[0] == 31 and len(indexes) >= 3 and indexes == sorted(set(indexes))
            assert all(
                0 <= v["uncertainty_us"] <= 1000
                and 0 <= v["valid_until_us"] - v["update_local_us"] <= 2_000_000
                for item in proof["verified_installs"]
                for v in item["mappings"].values()
            )
            assert all(proof["last_reports"][r]["state"] == "stopped" for r in "AB")
            assert native_wire.OWNER not in json.dumps(proof)
            with pytest.raises(timing.ClockAcquisitionError, match="no_active_verified_mapping"):
                await capture.project_voice({"clip_id": "inactive", "sender_role": "A"})

    asyncio.run(scenario())


def test_live_projection_rejects_exact_fits_never_verified_on_both_nodes(
    native_library, ports, monkeypatch
):
    async def scenario():
        async with pair(native_library, ports, monkeypatch) as (capture, pulse, _, _):
            pulse["batch"] = 7
            rows = []

            async def work(active):
                async with asyncio.timeout(2):
                    while len(active.snapshot()["verified_installs"]) < 2:
                        await asyncio.sleep(0.002)
                pulse["enabled"] = False
                rows.extend(
                    [await active.project_frame(pulse_frame(active, index)) for index in (31, 37)]
                )

            await capture.run(work)
            proof = capture.snapshot()
            assert [item["pulse_index"] for item in proof["verified_installs"]][:2] == [34, 41]
            assert all(
                not row["valid"]
                and row["reason"] == "mapping_fit_not_verified"
                and row["tx_command_to_rx_done_us"] is None
                and row["tx_command_to_application_accept_us"] is None
                for row in rows
            ), rows
            assert all(not row["valid"] for row in proof["acquisition"]["observations"])

    asyncio.run(scenario())


def test_live_projection_uses_observed_pair_barriers_and_remains_live_after_exclusion(
    native_library, ports, monkeypatch
):
    async def scenario():
        async with pair(native_library, ports, monkeypatch) as (capture, pulse, _, nodes):
            original = capture.adapter.request
            delayed_lookup = False

            async def request(binding, name, *args, **kwargs):
                nonlocal delayed_lookup
                if not delayed_lookup and binding["role"] == "B" and name == "clock.lookup":
                    delayed_lookup = True
                    with nodes["B"].serial.lock:
                        nodes["B"].serial.core.time += 500
                return await original(binding, name, *args, **kwargs)

            monkeypatch.setattr(capture.adapter, "request", request)
            results = {}

            async def work(active):
                pulse["enabled"] = False
                first = active._install_history[0]
                assert first.pulse_index == 31
                early = pulse_frame(active, 31)
                results["early"] = await active.project_frame(early)
                results["voice_early"] = await active.project_voice(
                    {
                        "clip_id": "prebarrier-voice",
                        "sender_role": "A",
                        "capture_start": {
                            "clock": early["sender_clock"],
                            "operation_id": fixture_id(0x12, False),
                            "artifact_sha256": "ab" * 32,
                            "local_us": early["tx_command_us"],
                        },
                        "playback_completion": {
                            "clock": early["receiver_clock"],
                            "operation_id": fixture_id(0x13, False),
                            "artifact_sha256": "cd" * 32,
                            "local_us": early["application_accept_us"],
                        },
                    }
                )
                good = {
                    **early,
                    **{
                        key: early[key] + 1_000
                        for key in ("tx_command_us", "rx_done_us", "application_accept_us")
                    },
                }
                results["unobserved"] = await active.project_frame(good)
                for node in nodes.values():
                    with node.serial.lock:
                        node.serial.core.time += 2_000
                await active._refresh()
                results["good"] = await active.project_frame(good)
                pulse["enabled"], pulse["batch"] = True, 1
                async with asyncio.timeout(2):
                    while len(active.snapshot()["verified_installs"]) < 2:
                        await asyncio.sleep(0.002)
                pulse["enabled"] = False
                cutoff = first.before_replacement_uptime_us["B"]
                late = {**good, "rx_done_us": cutoff + 1, "application_accept_us": cutoff + 2}
                results["past_replacement"] = await active.project_frame(late)
                results["older_verified"] = await active.project_frame(good)

            await capture.run(work)
            assert results["early"]["reason"] == "sample_precedes_verified_mapping"
            assert results["voice_early"]["reason"] == "sample_precedes_verified_mapping"
            assert results["voice_early"]["capture_start_to_playback_completion_us"] is None
            assert results["unobserved"]["reason"] == "phase_uptime_unobserved"
            assert (
                results["good"]["valid"] and results["good"]["calibration_update_pulse_index"] == 31
            )
            assert results["past_replacement"]["reason"] == "sample_outside_verified_mapping"
            assert results["older_verified"]["valid"]
            proof = capture.snapshot()
            assert proof["acquisition"]["state"] == "ready"
            assert all(proof["cleanup"][role]["confirmed"] for role in "AB")

    asyncio.run(scenario())


def test_live_buffered_rf_and_voice_require_clock_reply_not_generic_health(
    native_library, ports, monkeypatch
):
    async def scenario():
        async with pair(native_library, ports, monkeypatch) as (capture, pulse, hardware, nodes):
            resumed = asyncio.Event()
            refresh = capture._refresh
            observed = {}

            async def hold_background_refresh():
                if capture._active:
                    await resumed.wait()
                    return 0
                return await refresh()

            monkeypatch.setattr(capture, "_refresh", hold_background_refresh)

            async def samples(active, label, ticks):
                result = []
                for sender, peer in (("A", "B"), ("B", "A")):
                    frame = {
                        "frame_id": f"{label}-{sender}",
                        "sender_role": sender,
                        "sender_clock": active._identity(sender).model_dump(),
                        "receiver_clock": active._identity(peer).model_dump(),
                        "tx_command_us": ticks[sender] - 900,
                        "rx_done_us": ticks[peer] - 650,
                        "application_accept_us": ticks[peer] - 600,
                    }
                    voice = {
                        "clip_id": frame["frame_id"],
                        "sender_role": sender,
                        "capture_start": {
                            "clock": frame["sender_clock"],
                            "operation_id": fixture_id(0x12, False),
                            "artifact_sha256": "ab" * 32,
                            "local_us": frame["tx_command_us"],
                        },
                        "playback_completion": {
                            "clock": frame["receiver_clock"],
                            "operation_id": fixture_id(0x13, False),
                            "artifact_sha256": "cd" * 32,
                            "local_us": frame["application_accept_us"],
                        },
                    }
                    for project, sample in (
                        (active.project_frame, frame),
                        (active.project_voice, voice),
                    ):
                        result.append(await project(sample))
                return result

            def advance(role, amount):
                with nodes[role].serial.lock:
                    nodes[role].serial.core.time += amount

            async def status_ticks():
                for role in "AB":
                    await nodes[role].request("status.get")
                return {role: nodes[role].health.uptime_us for role in "AB"}

            async def work(active):
                try:
                    pulse["enabled"] = False
                    for role in "AB":
                        advance(role, 2_000)
                    await refresh()
                    observed["prior"] = await samples(active, "prior", active._last_uptime)

                    for role in "AB":
                        advance(role, 1_000)
                    generic_time = await status_ticks()
                    observed["not_yet_verified"] = await samples(active, "buffered", generic_time)
                    await refresh()
                    observed["readback_now_confirms"] = await samples(
                        active, "confirmed", generic_time
                    )

                    with nodes["B"].serial.lock:
                        hardware["B"].pulse_wire(300_000)
                        nodes["B"].serial.core.time += 302_000
                    advance("A", 302_030)
                    observed["after_invalid_edge"] = await samples(
                        active, "invalid", await status_ticks()
                    )
                finally:
                    resumed.set()

            with pytest.raises(timing.ClockAcquisitionError, match="clock_capture_bad_interval"):
                await capture.run(work)
            assert all(row["valid"] for row in observed["prior"])
            assert all(row["valid"] for row in observed["readback_now_confirms"])
            for phase in ("not_yet_verified", "after_invalid_edge"):
                for row in observed[phase]:
                    assert not row["valid"] and row["reason"] == "phase_uptime_unobserved"
                    durations = (
                        ("tx_command_to_rx_done_us", "tx_command_to_application_accept_us")
                        if row["kind"] == "rf"
                        else ("capture_start_to_playback_completion_us",)
                    )
                    assert all(row[name] is None for name in durations)
            snapshot = capture.snapshot()
            assert snapshot["acquisition"]["observations"][:4] == observed["prior"]
            assert all(snapshot["cleanup"][role]["confirmed"] for role in "AB")
            assert snapshot["cleanup"]["B"]["report"]["rejected_edge"] is not None

    asyncio.run(scenario())


def test_second_cancel_during_attached_join_retains_fences_and_pending_receipt(
    native_library, ports, monkeypatch
):
    async def scenario():
        async with pair(native_library, ports, monkeypatch) as (first, pulse, _, _):
            attached, finish = asyncio.Event(), asyncio.Event()

            async def work(_):
                pulse["enabled"] = False
                attached.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    with pytest.raises(
                        timing.ClockAcquisitionError, match="no_active_verified_mapping"
                    ):
                        await first.project_frame(pulse_frame(first, 31))
                    await finish.wait()

            def attempt_recapture():
                calibration = first.capture.model_copy(deep=True)
                calibration.calibration_id = fixture_id(0x33, True)
                calibration.a.identity.capture_id = fixture_id(0x44, True)
                calibration.b.identity.capture_id = fixture_id(0x55, True)
                return timing.Time02LiveCapture(
                    first.adapter,
                    first.context,
                    calibration,
                    first.prepared,
                    INSTRUMENT,
                    expected_schema_sha256=PROFILE,
                    previous=first,
                )

            pending = asyncio.create_task(first.run(work))
            try:
                async with asyncio.timeout(3):
                    await attached.wait()
                    pending.cancel()
                    while not all(first.cleanup.get(role, {}).get("confirmed") for role in "AB"):
                        await asyncio.sleep(0.002)
                    pending.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await pending
                assert first._finished
                assert first.cleanup["attached_work"] == {
                    "confirmed": False,
                    "reason": "cancellation_pending",
                }
                assert all(first.cleanup[role]["confirmed"] for role in "AB")
                with pytest.raises(timing.ClockAcquisitionError, match="prior_work_still_pending"):
                    attempt_recapture()
            finally:
                finish.set()
                await asyncio.gather(pending, return_exceptions=True)
            await first._pending_work
            assert attempt_recapture().capture.calibration_id != first.capture.calibration_id

    asyncio.run(scenario())


def test_cancel_during_pair_barrier_never_registers_an_install(native_library, ports, monkeypatch):
    async def scenario():
        async with pair(native_library, ports, monkeypatch) as (capture, _, _, _):
            original = capture.adapter.request
            barrier = asyncio.Event()
            lookups = 0

            async def request(binding, name, *args, **kwargs):
                nonlocal lookups
                if binding["role"] == "B" and name == "clock.lookup":
                    lookups += 1
                    if lookups == 2:
                        barrier.set()
                        await asyncio.Event().wait()
                return await original(binding, name, *args, **kwargs)

            monkeypatch.setattr(capture.adapter, "request", request)
            task = asyncio.create_task(capture.run())
            try:
                async with asyncio.timeout(2):
                    await barrier.wait()
                assert capture.snapshot()["verified_installs"] == []
            finally:
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            assert capture.snapshot()["verified_installs"] == []
            assert all(capture.cleanup[role]["confirmed"] for role in "AB")
            with pytest.raises(timing.ClockAcquisitionError, match="no_active_verified_mapping"):
                await capture.project_frame(pulse_frame(capture, 31))

    asyncio.run(scenario())


@pytest.mark.parametrize("failure", ["fence", "extra", "final_invalid"])
def test_terminal_fault_is_visible_and_other_role_stops(
    native_library, ports, monkeypatch, failure
):
    async def scenario():
        async with pair(native_library, ports, monkeypatch) as (capture, _, _, nodes):
            original = capture.adapter.request
            injected = False

            async def inject(binding, name, *args, **kwargs):
                nonlocal injected
                if not injected and binding["role"] == "A" and name == "clock.stop":
                    injected = True
                    if failure == "fence":
                        ports["A"].fence_failure(1)
                    else:
                        serial = nodes["B"].serial
                        delta = 100_000 if failure == "extra" else 300_000
                        with serial.lock:
                            ports["B"].pulse_wire(delta)
                            serial.core.time += delta
                return await original(binding, name, *args, **kwargs)

            monkeypatch.setattr(capture.adapter, "request", inject)
            try:
                reason = {
                    "fence": "clock_cleanup_unconfirmed",
                    "extra": "unpaired_capture_edges_at_seal",
                    "final_invalid": "clock_capture_bad_interval",
                }[failure]
                with pytest.raises(timing.ClockAcquisitionError, match=reason):
                    await capture.run()
                proof = capture.snapshot()
                assert proof["failure"]["reason"] == reason
                assert proof["cleanup"]["B"]["confirmed"]
                if failure == "fence":
                    assert not proof["cleanup"]["A"]["confirmed"]
                    assert proof["wire_errors"][-1]["command"] == "clock.stop"
                elif failure == "extra":
                    assert proof["terminal_pages"]["B"][0]["edges"][0]["pulse_index"] == 32
                else:
                    assert proof["cleanup"]["B"]["report"]["rejected_edge"]
            finally:
                ports["A"].fence_failure(0)

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ("stale", "missing_fresh_node_health"),
        ("float_limit", "clock_supplement_mismatch"),
        ("deadline", "prepared_clock_deadline_expired"),
        ("config", "owner_role_run_or_configuration_changed"),
        ("owner", "owner_role_run_or_configuration_changed"),
        ("run", "owner_role_run_or_configuration_changed"),
    ],
)
def test_both_trusted_preparations_preflight_before_mutation(
    native_library, ports, monkeypatch, change, reason
):
    async def scenario():
        async with pair(native_library, ports, monkeypatch) as (capture, _, _, nodes):
            b = nodes["B"]
            if change == "stale":
                monkeypatch.setattr(b, "last_health", timing.monotonic() - 5)
            elif change == "float_limit":
                b.health.capability_availability.resource_limits["time02_clock"][
                    "max_page_edges"
                ] = 8.0
            elif change == "deadline":
                capture.prepared["B"].deadline_local_us = b.health.uptime_us
            elif change == "config":
                b.health.config_revision += 1
            elif change == "owner":
                capture.prepared["B"].owner_id = fixture_id(0x12, False)
            else:
                b.health.run_id = fixture_id(0x12, False)
            with pytest.raises(timing.ClockAcquisitionError, match=reason):
                await capture.run()
            assert not capture.cleanup and all(ports[r].start_count() == 0 for r in "AB")

    asyncio.run(scenario())
