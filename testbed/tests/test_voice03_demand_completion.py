"""Verify the saved VOICE-03 review's explicit receiver evidence gap."""

import asyncio
import json
import sqlite3
from contextlib import closing
from hashlib import sha256
from types import SimpleNamespace
from uuid import uuid4

import pytest
from test_node_control_native import NativeSerial
from test_time02_acquisition import window_inputs
from test_time02_production_provider import _reviewed_installation
from test_voice03_clock_owner import SourceClockPair, SourceClockSerial
from test_voice03_consumer_native import consumer_library as consumer_library
from test_voice03_consumer_native import install_clock
from test_voice03_consumer_native import production_ports as production_ports
from test_voice_receiver_window import verified_epoch

from lora_testbed import sustained_voice, time02_supervisor
from lora_testbed import voice03_consumer_v1 as consumer
from lora_testbed.audio import inspect_wav, pcm_wav, save_wav
from lora_testbed.clock_rf_evidence import radio_clock_context
from lora_testbed.esp32_clock_provider import ESP32ClockProvider
from lora_testbed.experiments_v2 import Radio
from lora_testbed.host import Host
from lora_testbed.integration_matrices import MatrixRequest, compile_matrix
from lora_testbed.sustained_voice import saved_receiver_window
from lora_testbed.time02_clock_bootstrap_v1 import schema_digest as bootstrap_digest
from lora_testbed.time02_owned_clock_v1 import schema_digest as clock_digest
from lora_testbed.time02_verified_archive import open_verified_archive


@pytest.mark.parametrize(
    "receipt, reason",
    [
        ("missing", "missing_trusted_receiver_window_receipt"),
        ("unverified", "trusted_receiver_window_custody_unverified"),
    ],
)
def test_saved_review_leaves_receiver_demand_unknown(tmp_path, receipt, reason):
    run, case = {"id": "procedure"}, {"id": "case"}
    host = SimpleNamespace(store=SimpleNamespace(root=tmp_path))
    with closing(sqlite3.connect(tmp_path / "testbed.sqlite3")) as db, db:
        if receipt == "unverified":
            db.execute(
                "CREATE TABLE voice03_receiver_windows "
                "(procedure_id, case_id, calibration_id, receipt, receipt_sha256)"
            )
            db.execute(
                "INSERT INTO voice03_receiver_windows VALUES (?, ?, ?, ?, ?)",
                (run["id"], case["id"], "", b"{}", ""),
            )

    report = saved_receiver_window(run, case, host)
    assert report["reason"] == reason
    assert not report["assessment_eligible"]
    assert report["receiver_underflow"] is report["receiver_queue_occupancy"] is None


@pytest.mark.parametrize("direction", ["A_TO_B", "B_TO_A"])
def test_live_receiver_journal_is_independent_and_replayed_from_bound_wire(
    tmp_path, monkeypatch, direction
):
    record, source, timing = window_inputs(direction)
    sender, receiver = direction.split("_TO_")
    offset = {"A": 0, "B": 20_000}
    expected_digest = sha256(b"independent encoded reference").hexdigest()
    record["plan"]["spec"]["expected_sha256"] = expected_digest
    for field in ("started_us", "production_end_us", "drain_deadline_us"):
        setattr(source, field, getattr(source, field) + offset[sender])
    candidate, companion, custody, pins = verified_epoch(
        record, through_us=80_000_000, offset_b=offset["B"]
    )
    reader = open_verified_archive(candidate, companion, custody=custody)
    fits = reader._companion.installs
    active_origin = source.started_us - offset[sender]
    receiver_origin = active_origin + offset[receiver]
    sender_origin = {
        "status": source.model_copy(update={"phase": 1, "consistent": True}).model_dump(),
        "delivered_message_ids": [],
        "archive_artifact_id": None,
        "archive_sha256": None,
        "view": "status",
        "offset": 0,
        "next_offset": 0,
        "eof": True,
        "frames": [],
        "samples": [],
    }
    expected_arm = sustained_voice._demand_arm_args(
        record["session_id"], pins["calibration_id"], receiver_origin
    )
    scope = sustained_voice._demand_reply_scope(expected_arm)
    rows = []
    timing["eventual_deliveries"] = []
    for deadline in expected_arm.deadlines:
        number = deadline.message_id
        tick = deadline.due_us + (1_000 if number == 2 else -1_000)
        timing["eventual_deliveries"].append({"message_id": number, "receiver_uptime_us": tick})
        rows.append(
            deadline.model_dump()
            | {
                "observed_us": deadline.due_us,
                "ready_slots": (int(number != 2) << (number - 1)) | (2 if number >= 3 else 0),
                "sha256": None if number == 2 else expected_digest,
                "result": "underflow" if number == 2 else "consumed",
            }
        )

    start_command_id = str(uuid4())
    exchanges = [
        {
            "role": sender,
            "direction": "host_to_node",
            "record": {"name": "run.start", "command_id": start_command_id},
        },
        {
            "role": sender,
            "direction": "node_to_host",
            "record": {"command_id": start_command_id, "ok": True},
        },
    ]
    path = tmp_path / "radio-wire.ndjson"

    async def command(current, role, name, request, *, cleanup=False):
        assert current is record and not cleanup
        if name == "run.source":
            assert role == sender and request == sustained_voice._DEMAND_SOURCE_QUERY
            answer, tick = sender_origin, source.started_us + 1_000
        elif name == consumer.ARM:
            assert role == receiver and request == expected_arm.model_dump()
            answer, tick = scope | {"state": "active"}, receiver_origin + 2_000
        else:
            assert name == consumer.PAGE and role == receiver
            first = request["offset"]
            page = rows[first : first + request["limit"]]
            answer = scope | {
                "state": "complete",
                "offset": first,
                "next_offset": first + len(page),
                "rows": page,
            }
            tick = timing["receiver_terminal_uptime_us"] + 1_000
        identity = record["physical_bindings"][role]
        link = {"command_id": str(uuid4()), "command_seq": len(exchanges) + 1}
        exchanges.extend(
            [
                {
                    "role": role,
                    "direction": "host_to_node",
                    "record": link
                    | {
                        "name": name,
                        "args": request,
                        "run_id": record["id"],
                        "target_boot_id": identity["boot_id"],
                    },
                },
                {
                    "role": role,
                    "direction": "node_to_host",
                    "record": link
                    | {
                        "ok": True,
                        "result": answer,
                        "uptime_us": tick,
                        "device_id": identity["device_id"],
                        "boot_id": identity["boot_id"],
                    },
                },
            ]
        )
        return answer

    async def scenario():
        async def lookup(_):
            return {role: active_origin + offset[role] + 1_000 for role in ("A", "B")}

        live = SimpleNamespace(
            context=radio_clock_context(record),
            bindings=record["physical_bindings"],
            capture=SimpleNamespace(calibration_id=pins["calibration_id"]),
            prepared={role: SimpleNamespace(deadline_local_us=90_000_000) for role in ("A", "B")},
            _lock=asyncio.Lock(),
            _lookup_pair=lookup,
            _last_maps={},
            _install_history=fits,
        )
        service = SimpleNamespace(command=command, content=lambda *_: path)
        proof = record["receiver_demand"] = await sustained_voice.arm_receiver_demand(
            service, record, live
        )
        exchanges.append(
            {
                "role": receiver,
                "direction": "node_event",
                "record": {
                    "name": "run.summary",
                    "uptime_us": timing["receiver_terminal_uptime_us"],
                },
            }
        )
        await sustained_voice.read_receiver_demand(service, record)
        wire = "".join(json.dumps(row) + "\n" for row in exchanges).encode()
        path.write_bytes(wire)
        checkpoint = {"wire_prefix_bytes": len(wire)}
        arm, state, observations = sustained_voice._demand_inventory(record, proof, source, timing)
        assert arm == expected_arm and state == "complete"
        assert len(arm.deadlines) == 19
        assert (
            len(sustained_voice._check_receiver_demand_wire(service, record, proof, checkpoint))
            == 7
        )

        # Model the already-authenticated activation receipt output. Receipt signatures and
        # original replies are verified by the existing clock custody tests.
        trusted_activations = {
            role: [
                {"activated_local_us": install.mappings[role].update_local_us + 150}
                for install in fits
            ]
            for role in ("A", "B")
        }
        monkeypatch.setattr(
            reader, "verify_install_activations", lambda *_, **__: trusted_activations
        )
        projected, underflows, _ = sustained_voice._receiver_demand_assessment(
            reader, {}, "fixture", record, proof, source, observations
        )
        assert all(row["in_sender_window"] for row in projected)
        assert underflows == 1
        assert projected[2]["ready_slots"] == 0b110
        assert projected[2]["clock_bounds"]["reference_role"] == "A"

        case = {"measurements": {"time02_capture": {"install_acknowledgements_sha256": "fixture"}}}
        host = SimpleNamespace(radio=service)
        original_readiness = {
            "receiver_arm_confirmed_before_source_start": True,
            "receiver_inventory_complete": True,
            "receiver_arm_reply_uptime_us": receiver_origin - 1_000,
        }
        monkeypatch.setattr(time02_supervisor, "load_install_acknowledgements", lambda *_, **__: {})
        report = sustained_voice._owned_receiver_demand(
            host,
            None,
            case,
            record,
            source,
            timing,
            checkpoint,
            reader,
            pins["calibration_id"],
            wire_proof=original_readiness,
        )
        assert report["receiver_demand"]["state"] == "verified"
        assert report["receiver_underflow"] == 1
        assert report["receiver_queue_occupancy"][2]["ready_bytes"] == 2400
        assert report["delivery"]["rate_in_sender_window_bps"] == 3200

        original_mask = rows[2]["ready_slots"]
        rows[2]["ready_slots"] = 0b100
        with pytest.raises(ValueError, match="original published slots"):
            sustained_voice._demand_inventory(record, proof, source, timing)
        rows[2]["ready_slots"] = original_mask
        other_receiver = [*exchanges[:-1], exchanges[-1] | {"role": sender}]
        path.write_text("".join(json.dumps(row) + "\n" for row in other_receiver))
        with pytest.raises(ValueError, match="reply differs"):
            sustained_voice._check_receiver_demand_wire(service, record, proof, checkpoint)
        path.write_bytes(wire)
        trusted_activations.pop(receiver)
        with pytest.raises(ValueError, match="both verified clock activation chains"):
            sustained_voice._receiver_demand_assessment(
                reader, {}, "fixture", record, proof, source, observations
            )
        partial = sustained_voice._owned_receiver_demand(
            host, None, case, record, source, timing, checkpoint, reader, pins["calibration_id"]
        )
        assert partial["receiver_demand"]["state"] == "partial"
        assert "receiver_underflow" not in partial
        assert "receiver_queue_occupancy" not in partial

    asyncio.run(scenario())


class _ConsumerSerial(SourceClockSerial):
    def _pump(self):
        self.pair.tick()
        NativeSerial._pump(self)


class _ConsumerPair(SourceClockPair):
    async def connect(self):
        for role in ("A", "B"):
            serial = _ConsumerSerial(self, role, self.producers[role])
            install_clock(serial.core, self.ports[role])
            self.serials[role] = serial
            node = self.host.physical[role]
            node.opener = lambda _, current=serial: current
            await node.connect("isolated-fixed-rate-consumer-" + role)


@pytest.mark.parametrize("direction", ["A_TO_B", "B_TO_A"])
def test_native_fixed_rate_consumer_uses_original_clock_and_receiver_journal(
    tmp_path, consumer_library, production_ports, direction
):
    async def scenario():
        host = Host(tmp_path)
        pair = _ConsumerPair(host, consumer_library, production_ports)
        bridge = None
        sender, receiver = direction.split("_TO_")
        try:
            await pair.connect()
            wav = pcm_wav(b"\x00\x08" * 24_000, 24_000)
            reference = inspect_wav(wav, "source.wav")
            save_wav(tmp_path, reference, wav)
            host.store.save_reference(reference)
            spec = MatrixRequest(
                catalog_id="VOICE-03",
                groups=["C2"],
                directions=[direction],
                repetitions=1,
                voice_reference_ids=[reference["id"]],
            )
            [expected] = compile_matrix(spec)["cases"]
            pair.profile = Radio.model_validate(expected["radio"])
            reviewed = _reviewed_installation(tmp_path, host, expected)
            provider = ESP32ClockProvider(
                host.adapter,
                host.radio,
                reviewed,
                bootstrap_schema_sha256=bootstrap_digest(),
                clock_schema_sha256=clock_digest(),
            )
            host.procedures.matrices.mount_voice03_clock(provider)
            plan = host.procedures.matrix_preview(spec, host.radio, host.voice)
            assert plan["ready_case_count"] == 1, plan["cases"]
            bridge = asyncio.create_task(pair.bridge())
            started = await host.start_procedure_matrix(spec, expected_plan_sha256=plan["sha256"])
            async with asyncio.timeout(65):
                await host.procedures.task
            run = host.procedures.get(started["id"])
            [case] = run["cases"]
            voice = host.voice.get(case["voice_run_id"])
            radio = host.radio.get(voice["radio_run_id"])
            assert radio["status"] == "completed", radio["error"]
            assert case["cleanup_verified"] and radio["clock_fence"]["confirmed"]
            history = pair.serials[receiver].history
            assert history.index(consumer.ARM) < history.index(consumer.PAGE)
            assert history.index(consumer.PAGE) < history.index("clock.stop")
            assert history.index("clock.stop") < history.index("session.close")
            assert pair.serials[sender].history.index("run.start") < (
                pair.serials[sender].history.index("run.source")
            )
            report = saved_receiver_window(run, case, host)
            assert report.get("format") == "voice03_trusted_receiver_window_v3", {
                "review": report,
                "clock_state": case["measurements"].get("time02_capture", {}).get("state"),
                "clock_failure": case["measurements"].get("time02_capture", {}).get("failure"),
            }
            assert report["receiver_demand"]["state"] == "verified", report["receiver_demand"]
            assert len(report["receiver_demand"]["observations"]) == 19
            assert len(report["receiver_queue_occupancy"]) == 19
            retained_rows = [
                row for item in radio["receiver_demand"]["pages"] for row in item["result"]["rows"]
            ]
            assert report["receiver_underflow"] == sum(
                row["result"] == "underflow" for row in retained_rows
            )
            assert report["delivery"]["eventual_verified_messages"] == 20
            assert report["delivery"]["rate_in_sender_window_bps"] == 3_200
            assert not report["hardware_validated"]
            assert (
                json.loads(
                    dict(
                        sustained_voice.case_exports(
                            run, case, host, selected=True, include_raw=False
                        )
                    )["calibrated-receiver-window.json"]
                )
                == report
            )
        finally:
            if bridge is not None:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())
