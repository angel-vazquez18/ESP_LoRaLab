"""C4 across two isolated native radios, clock controllers and owned serial nodes."""

import asyncio
import ctypes as C
import json
import threading
from contextlib import suppress
from copy import deepcopy
from itertools import product
from time import monotonic_ns
from uuid import UUID, uuid4

import pytest
import test_clock_command_wire_native as wire_clock
from test_multi_fragment_radio import Pair
from test_time02_live_adapter import INSTRUMENT, PROFILE, FixtureSerial
from test_time02_live_adapter import native_library as native_library
from time02_scope import restore_time02_scope as restore_time02_scope

from lora_testbed import time02_live_adapter as timing
from lora_testbed.clock_analysis import INTERVAL_US, ClockEvidence
from lora_testbed.clock_rf_evidence import radio_clock_context
from lora_testbed.experiments_v2 import known_data
from lora_testbed.host import Host
from lora_testbed.integration_matrices import MatrixRequest
from lora_testbed.time02_acquisition import _canonical, _sha
from lora_testbed.time02_expiry_evidence import verify_recovery_window
from lora_testbed.time02_supervisor import (
    BenchReview,
    Time02Supervisor,
    case_sha256,
    expiry_case_exports,
    preparation_sha256,
)

WIRING = b"isolated native pulse and radio fixture"


class Endpoint(C.Structure):
    _fields_ = [("device", C.c_char * 17), ("boot", C.c_char * 32), ("capture", C.c_ubyte * 16)]


class Scope(C.Structure):
    _fields_ = [
        ("owner", C.c_ubyte * 16),
        ("run", C.c_ubyte * 16),
        ("calibration", C.c_ubyte * 16),
        ("role", C.c_int),
        ("revision", C.c_uint32),
        ("configuration", C.c_ubyte * 32),
        ("deadline", C.c_int64),
        ("session", C.c_uint64),
        ("a", Endpoint),
        ("b", Endpoint),
    ]


def uuid_bytes(value):
    return (C.c_ubyte * 16).from_buffer_copy(UUID(value).bytes)


@pytest.fixture
def clock_ports(tmp_path_factory, monkeypatch):
    monkeypatch.setattr(timing, "CAPTURE_METHODS", timing.CAPTURE_METHODS | {"fixture"})
    monkeypatch.setattr(
        wire_clock,
        "HARNESS",
        wire_clock.HARNESS
        + r"""
        API void set_clock(int64_t now, bool edge) {
            local = now;
            if (edge && input) clock_capture_record(input, local);
        }
        API void load_scope(const clock_control_scope *fresh) {
            scope = *fresh;
            lease = scope.owner_id;
        }
    """,
    )
    ports = {r: wire_clock.library.__wrapped__(tmp_path_factory) for r in "AB"}
    for role, port in ports.items():
        port.reset_wire(int(role == "B"))
        port.set_clock.argtypes = [C.c_int64, C.c_bool]
        port.load_scope.argtypes = [C.POINTER(Scope)]
    return ports


class TimedSerial(FixtureSerial):
    def __init__(self, pair, role):
        super().__init__(
            pair.lib,
            role=role,
            fixture_pulses=lambda: None,
            advertise=True,
            device=wire_clock.A if role == "A" else wire_clock.B,
            boot=4294967295,
            radio=pair.lib.native_radio_create(),
        )
        self.lock = pair.lock
        self.pair = pair

    def write(self, wire):
        with self.lock:
            self.pair.tick()
            return super().write(wire)

    def _pump(self):
        self.pair.tick()
        super()._pump()


class TimedPair(Pair):
    def __init__(self, host, lib, ports):
        super().__init__(host, lib)
        self.ports = ports
        self.lock = threading.RLock()
        self.origin = monotonic_ns()
        self.next_edge = None
        self.peer_receipt = C.CFUNCTYPE(C.c_bool, C.c_void_p, C.c_void_p, C.c_void_p)(
            lambda _, __, out: lib.clock_control_armed(
                ports["B"].dispatch_control(), ports["B"].dispatch_scope(), out
            )
        )
        lib.clock_control_armed.argtypes = [C.c_void_p] * 3
        lib.clock_control_armed.restype = C.c_bool
        lib.node_control_prepare_clock.argtypes = [C.c_void_p] * 5
        lib.node_control_prepare_clock.restype = C.c_bool
        lib.node_control_unbind_clock.argtypes = [C.c_void_p]
        lib.node_control_unbind_clock.restype = C.c_bool

    def tick(self):
        now = wire_clock.BASE + (monotonic_ns() - self.origin) // 1_000
        if self.ports["A"].port_flags() & 2:
            if self.next_edge is None:
                self.next_edge = now + INTERVAL_US
            while self.next_edge <= now:
                for port in self.ports.values():
                    port.set_clock(self.next_edge, True)
                self.next_edge += INTERVAL_US
        else:
            self.next_edge = None
        for port in self.ports.values():
            port.set_clock(now, False)
        for serial in self.serials.values():
            serial.core.time = now

    async def connect(self):
        for role in "AB":
            serial = TimedSerial(self, role)
            self.serials[role] = serial
            node = self.host.physical[role]
            node.opener = lambda _, current=serial: current
            await node.connect("isolated-timing-radio-" + role)

    def prepare_capture(self, record, previous):
        context = radio_clock_context(record)
        nodes = self.host.physical
        identities = {
            role: {
                "device_id": node.identity.device_id,
                "boot_id": node.identity.boot_id,
                "capture_id": str(uuid4()),
            }
            for role, node in nodes.items()
        }
        evidence = ClockEvidence(
            a={"identity": identities["A"], "quantum_us": 1, "edges": []},
            b={"identity": identities["B"], "quantum_us": 1, "edges": []},
            calibration_id=str(uuid4()),
            pulse_interval_tolerance_us=100,
            capture_bounds={"evidence_sha256": _sha(INSTRUMENT), "skew_us": 8, "drift_ppm": 100},
        )
        with self.lock:
            self.tick()
            deadline = self.serials["A"].core.time + 30_000_000
            prepared = {}
            for i, role in enumerate("AB"):
                node = nodes[role]
                node_core = self.serials[role].core.node
                port = self.ports[role]
                if previous is not None:
                    assert self.lib.node_control_unbind_clock(node_core)
                endpoints = [
                    Endpoint(
                        k["device_id"].encode(), k["boot_id"].encode(), uuid_bytes(k["capture_id"])
                    )
                    for k in identities.values()
                ]
                scope = Scope(
                    uuid_bytes(node.client_id),
                    uuid_bytes(context.run_id),
                    uuid_bytes(evidence.calibration_id),
                    i,
                    node.health.config_revision,
                    (C.c_ubyte * 32).from_buffer_copy(bytes.fromhex(context.configuration_sha256)),
                    deadline,
                    int(context.session_id, 16),
                    *endpoints,
                )
                port.load_scope(C.byref(scope))
                assert self.lib.node_control_prepare_clock(
                    node_core,
                    port.dispatch_control(),
                    port.dispatch_scope(),
                    self.peer_receipt if role == "A" else None,
                    None,
                )
                prepared[role] = {
                    "connection_id": node.connection_id,
                    "owner_id": node.client_id,
                    "config_revision": node.health.config_revision,
                    "deadline_local_us": deadline,
                    "capture_method": "fixture",
                }
        return timing.Time02LiveCapture(
            self.host.adapter,
            context,
            evidence,
            prepared,
            INSTRUMENT,
            expected_schema_sha256=PROFILE,
            previous=previous,
        )


class TrustedPreparation:
    def __init__(self, pair, *, reuse_capture=False):
        self.pair = pair
        self.reuse_capture = reuse_capture
        self.peer_trace = None
        self.initial = None

    def check_preparation(self, case, bindings):
        assert case["condition"] == "normal"
        assert set(bindings) == {"A", "B"}

    def prepare(self, case, record, *, read_observer, work):
        wire = self.pair.host.radio.content(record["id"], "wire").read_bytes()
        trace = {role: [] for role in "AB"}
        for line in wire.splitlines():
            row = json.loads(line)
            if row["record"]["kind"] in ("session.setup", "session.setup.result"):
                trace[row["role"]].append({"direction": row["direction"], "record": row["record"]})
        self.peer_trace = _canonical(trace)
        self.initial = self.prepare_epoch(case, record, None, read_observer, work)
        return self.initial

    def prepare_recovery(self, case, record, *, previous, read_observer, work):
        if self.reuse_capture:
            return self.initial
        return self.prepare_epoch(case, record, previous, read_observer, work)

    def prepare_epoch(self, case, record, previous, read_observer, work):
        capture = self.pair.prepare_capture(record, previous)
        review = BenchReview(
            case_sha256=case_sha256(case),
            preparation_sha256=preparation_sha256(capture),
            board_wiring_sha256=_sha(WIRING),
            peer_ownership_sha256=_sha(self.peer_trace),
            instrument_sha256=_sha(capture.instrument),
        )
        return Time02Supervisor(
            capture,
            review=review,
            board_wiring=WIRING,
            peer_ownership=self.peer_trace,
            read_observer=read_observer,
            work=work,
        )


@pytest.mark.parametrize(
    ("direction", "repetition", "reuse_capture"),
    [
        pytest.param(direction, repetition, False, id=f"{direction}-{repetition}")
        for direction, repetition in product(("A_TO_B", "B_TO_A"), (1, 2, 3))
    ]
    + [pytest.param("A_TO_B", 1, True, id="refused-stale-capture")],
)
def test_native_c4_retains_one_protected_session_across_two_capture_epochs(
    native_library, clock_ports, tmp_path, direction, repetition, reuse_capture
):
    async def scenario():
        host = Host(tmp_path)
        pair = TimedPair(host, native_library, clock_ports)
        bridge = None
        try:
            await pair.connect()
            bridge = asyncio.create_task(pair.bridge())
            matrix = MatrixRequest(
                catalog_id="TIME-02",
                groups=["C4"],
                directions=[direction],
                repetitions=repetition,
                seed=743,
                time02_load_condition={
                    "kind": "processing",
                    "profile_id": "unapplied-native-load",
                    "profile_sha256": "ab" * 32,
                },
            )
            stock = host.procedures.matrix_preview(matrix, host.radio)
            assert stock["ready_case_count"] == 0
            host.procedures.matrices.mount_time02_numbered(
                TrustedPreparation(pair, reuse_capture=reuse_capture)
            )
            plan = host.procedures.matrix_preview(matrix, host.radio)
            ready = [row for row in plan["cases"] if row["ready"]]
            assert len(ready) == repetition, [
                (row["variant"], row["blockers"]) for row in plan["cases"]
            ]
            assert all(
                not row["ready"]
                and any("authenticated active-load overlap" in b for b in row["blockers"])
                for row in plan["cases"]
                if row["condition"] == "loaded"
            )
            [selected] = [row["id"] for row in ready if row["repetition"] == repetition]
            selection = host.procedures.matrix_preview(matrix, host.radio, case_ids=[selected])
            launched = await host.start_procedure_matrix(
                matrix, expected_plan_sha256=selection["sha256"], case_ids=[selected]
            )
            async with asyncio.timeout(45):
                await host.procedures.task
            finished = host.procedures.get(launched["id"])
            [case] = finished["cases"]
            assert case["status"] == "completed", case
            assert case["source_seed"] == matrix.seed + repetition - 1
            proof = case["measurements"]["time02_expiry_cohort"]
            if reuse_capture:
                recovery_child = host.radio.get(case["run_ids"][1])
                assert case["assessment"] == "inconclusive"
                assert len(pair.frames) == 1 and len(case["run_ids"]) == 2
                assert recovery_child["error"] == "numbered_rf_pacing_requires_fresh_capture"
                assert "recovery_review" not in proof
                assert proof["expired_capture"]["state"] == "expired_verified"
                assert case["cleanup_verified"]
                assert all(not node.health.security_ready for node in host.physical.values())
                return
            assert case["assessment"] == "pass", (
                case["reason"],
                case["measurements"].get("time02_expiry_cohort", {}).get("exclusions"),
            )
            assert case["cleanup_verified"]
            reports = proof["members"]
            assert [r["ordinal"] for r in reports] == list(range(1, 11))
            assert reports[0]["projection"]["valid"]
            assert reports[9]["projection"]["valid"]
            for row in reports[1:9]:
                result = row["live_projection"]
                assert result["reason"] == "calibration_expired"
                assert result["tx_command_to_rx_done_us"] is None
                assert result["tx_command_to_application_accept_us"] is None
            children = [host.radio.get(row["child_run_id"]) for row in reports]
            for field in ("wire_run_id", "session_id"):
                assert len({child[field] for child in children}) == 1
            assert len({child["security"]["key_set_id"] for child in children}) == 1
            for row, child in zip(reports, children, strict=True):
                expected = known_data(case["source_seed"], row["ordinal"], case["message_bytes"])
                assert host.radio.content(child["id"], "source").read_bytes() == expected
                assert host.radio.content(child["id"], "recovered").read_bytes() == expected
            assert len(pair.frames) == 10
            assert all(not port.port_flags() & 7 for port in clock_ports.values())
            assert all(not node.health.security_ready for node in host.physical.values())

            files = dict(expiry_case_exports(host.procedures.db, finished, case))
            receipts = case["measurements"]["time02_capture_epochs"]
            assert [row["state"] for row in receipts] == ["expired_verified", "verified"]
            assert len(files) == 7
            for epoch, receipt in enumerate(receipts, 1):
                members = {
                    "snapshot.json": "snapshot_sha256",
                    "acquisition.json": "archive_sha256",
                    "install-acknowledgements.json": "install_acknowledgements_sha256",
                }
                if epoch == 2:
                    members["verified-companion.json"] = "companion_sha256"
                for name, key in members.items():
                    assert _sha(files[f"time02-epoch-{epoch}/{name}"]) == receipt[key]

            recovery = proof["recovery_review"]
            expired = proof["expired_epoch"]
            assert recovery["calibration_id"] != expired["calibration_id"]
            assert set(recovery["capture_ids"].values()).isdisjoint(expired["capture_ids"].values())
            saved = host.procedures.db.execute(
                "SELECT raw, snapshot FROM time02_supervised_captures WHERE calibration_id=?",
                (recovery["calibration_id"],),
            ).fetchone()
            arguments = {
                "archive_sha256": recovery["archive_sha256"],
                "snapshot_sha256": recovery["snapshot_sha256"],
            }
            raw, snapshot = saved
            original = proof["paired_unmapped_readbacks"]
            digests = {
                int(ordinal): digest for ordinal, digest in proof["unmapped_member_sha256"].items()
            }
            assert (
                verify_recovery_window(
                    raw, snapshot, expired, original, member_sha256=digests, **arguments
                )
                == recovery
            )
            altered = deepcopy(original)
            altered[5]["raw"]["tx_command_us"] += 1
            with pytest.raises(ValueError, match="unmapped_member_digest_mismatch"):
                verify_recovery_window(
                    raw, snapshot, expired, altered, member_sha256=digests, **arguments
                )
            for damage, error in (
                ("map", "invalid_armed_unmapped"),
                ("early", "original_data_phases_outside"),
                ("missing", "exactly_eight"),
            ):
                changed = deepcopy(proof["paired_unmapped_readbacks"])
                if damage == "map":
                    changed[5]["before"]["B"]["reply"]["report"]["state"] = "mapped"
                elif damage == "early":
                    changed[5]["raw"]["tx_command_us"] = 1
                else:
                    changed.pop()
                with pytest.raises(ValueError, match=error):
                    verify_recovery_window(
                        raw,
                        snapshot,
                        expired,
                        changed,
                        member_sha256={row["ordinal"]: _sha(_canonical(row)) for row in changed},
                        **arguments,
                    )
        finally:
            if bridge is not None:
                bridge.cancel()
                with suppress(asyncio.CancelledError):
                    await bridge
            await host.close()

    asyncio.run(scenario())
