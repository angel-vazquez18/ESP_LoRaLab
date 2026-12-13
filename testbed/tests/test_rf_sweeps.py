"""The RF families share the procedure ledger and match settings by direction."""

import asyncio
import csv
import hashlib
import io
import json
import zipfile
from copy import deepcopy

import pytest
from test_multi_fragment_radio import Pair
from test_node_control_native import native_library as native_library

from lora_testbed import rf_sweeps
from lora_testbed.experiments_v2 import Link, Radio, known_data, ldro_enabled
from lora_testbed.host import Host
from lora_testbed.integration_matrices import (
    MatrixRequest,
    compile_matrix,
    link_request,
)
from lora_testbed.radio_accounting import reconcile_sweep_loss


def _readback_fixture(case, *, profile="none", revision=1):
    sender, receiver = case["direction"].split("_TO_")
    radio = Radio.model_validate(case["requested_settings"])
    receiver_radio = radio.model_copy(update={"tx_power_dbm": case["receiver_requested_power_dbm"]})
    return {
        "sender": sender,
        "receiver": receiver,
        "security": {"profile": profile, "provisioned": {"A": True, "B": True}},
        "plan": {"spec": {"security": profile}},
        "physical_bindings": {
            role: {
                "role": role,
                "device_id": "device-" + role,
                "boot_id": "boot-" + role,
                "connection_id": "connection-" + role,
            }
            for role in "AB"
        },
        "applied_settings": {
            role: {
                "radio": {**settings.model_dump(), "ldro_enabled": ldro_enabled(settings)},
                "link": Link().model_dump(),
                "config_revision": revision,
            }
            for role, settings in ((sender, radio), (receiver, receiver_radio))
        },
    }


def _reported_fixture(record, requested, delivered_messages):
    context = rf_sweeps.applied_context(record)
    assert context is not None
    samples = [
        {
            "applied_context": context,
            "tx_command_to_done_us": 100,
            "predicted_airtime_us": 100,
            "delivered_messages": int(index < delivered_messages),
            "useful_delivered_bytes": 64 if index < delivered_messages else 0,
            "rssi_dbm": None,
        }
        for index in range(requested)
    ]
    return rf_sweeps.report(samples, requested)


@pytest.mark.parametrize(
    "identifier,count", [("RF-01", 6), ("RF-02", 3), ("RF-03", 4), ("RF-04", 7)]
)
def test_sweep_retains_matched_randomized_conditions_and_baselines(identifier, count):
    spec = MatrixRequest(catalog_id=identifier)
    plan = compile_matrix(spec)
    assert plan["full_plan"] and plan["case_count"] == (count + 2) * 6
    if identifier in ("RF-02", "RF-03", "RF-04"):
        authored_members = (count + 2) * 600
        assert sum(case["message_count"] for case in plan["cases"]) == authored_members
        assert sum(case["echo_count"] for case in plan["cases"]) == authored_members
        for case in plan["cases"]:
            data = link_request(spec, case, 0)
            assert case["numbered_data"]
            assert (
                case["data_source_seed"]
                == data.source_seed
                == link_request(spec, case, 99).source_seed
            )
            assert data.source_seed == rf_sweeps.echo_request(spec, case).source_seed
            if identifier == "RF-03":
                assert data.radio == Radio(
                    frequency_hz=915000000,
                    bandwidth_hz=125000,
                    spreading_factor=7,
                    coding_rate_denominator=case["value"],
                    tx_power_dbm=14,
                    preamble_symbols=8,
                    header_mode="explicit",
                    crc_enabled=True,
                    iq_inverted=False,
                    sync_word=5156,
                    ldro_mode="auto",
                )
                assert data.message_bytes == 64 and data.link == Link(
                    fragment_payload_bytes=160, ack_mode="none"
                )
            if identifier == "RF-04":
                sender, receiver = case["direction"].split("_TO_")
                assert (
                    data.radio.tx_power_dbm
                    == data.selected_radio(sender).tx_power_dbm
                    == case["value"]
                )
                assert data.receiver_power_dbm == data.selected_radio(receiver).tx_power_dbm == 2
                assert data.radio.model_copy(update={"tx_power_dbm": 2}) == data.selected_radio(
                    receiver
                )
    for repetition in range(1, 4):
        relevant = [c for c in plan["cases"] if c["repetition"] == repetition]
        before, after = [], []
        for direction, results in zip(("A_TO_B", "B_TO_A"), (before, after), strict=True):
            cohort = [c for c in relevant if c["direction"] == direction]
            assert len(cohort) == count + 2
            assert cohort[0]["group"] == "C1" and cohort[-1]["group"] == "C3"
            assert cohort[0]["value"] == cohort[-1]["value"]
            results.extend((c["value"], link_request(spec, c, 3).source_seed) for c in cohort)
        assert before == after
    assert plan["sha256"] == compile_matrix(spec)["sha256"]


@pytest.mark.parametrize(
    "catalog_id,baseline", [("RF-01", 7), ("RF-02", 125000), ("RF-03", 5), ("RF-04", 2)]
)
@pytest.mark.parametrize("security,direction", [("none", "A_TO_B"), ("aes128_gcm", "B_TO_A")])
def test_rf_known_data_cases_share_one_numbered_session_each(
    tmp_path, native_library, security, direction, catalog_id, baseline
):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, native_library)
        bridge = None
        try:
            await pair.connect()
            bridge = asyncio.create_task(pair.bridge())
            spec = MatrixRequest(
                catalog_id=catalog_id,
                directions=[direction],
                repetitions=1,
                messages_per_case=3,
                rf_security=security,
                rf_echoes_per_case=1 if catalog_id in ("RF-02", "RF-03", "RF-04") else 0,
            )
            plan = host.procedures.matrix_preview(spec, host.radio)
            chosen = [
                case["id"]
                for case in plan["cases"]
                if catalog_id in ("RF-02", "RF-03", "RF-04") or case["value"] == baseline
            ]
            preview = host.procedures.matrix_preview(spec, host.radio, case_ids=chosen)
            start = await host.start_procedure_matrix(
                spec, expected_plan_sha256=preview["sha256"], case_ids=chosen
            )
            async with asyncio.timeout(38):
                await host.procedures.task
            saved = host.procedures.get(start["id"])
            assert saved["status"] == "completed" and saved["assessment"] == "pass", saved.get(
                "reason"
            )
            factor_cases = len(rf_sweeps.FACTORS[catalog_id][1]) if spec.rf_echoes_per_case else 1
            assert [case["group"] for case in saved["cases"]] == [
                "C1",
                *(["C2"] * factor_cases),
                "C3",
            ]
            case_sessions = set()
            key_sets = set()
            payload_digests = []
            for case in saved["cases"]:
                children = [host.radio.get(identifier) for identifier in case["run_ids"][:3]]
                assert len(children) == 3
                assert len(case["run_ids"]) == 3 + spec.rf_echoes_per_case
                [session_id] = {child["session_id"] for child in children}
                [wire_run_id] = {child["wire_run_id"] for child in children}
                assert session_id not in case_sessions
                case_sessions.add(session_id)
                assert [child["message_id"] for child in children] == [1, 2, 3]
                assert [child["cleanup"].get("session_retained", False) for child in children] == [
                    True,
                    True,
                    False,
                ]
                assert len({child["security"]["key_set_id"] for child in children}) == 1
                assert bool(children[0]["security"]["key_set_id"]) == (security == "aes128_gcm")
                key_sets.add(children[0]["security"]["key_set_id"])
                plan = children[0]["plan"]
                assert all(
                    child["plan"] == plan and child["cleanup"]["confirmed"] for child in children
                )
                expected_tx = case["value"] if catalog_id == "RF-04" else 14
                assert (
                    plan["link"]["ack_mode"] == "none"
                    and plan["radio"]["tx_power_dbm"] == expected_tx
                )
                measurements = case["measurements"]
                assert measurements["unique_original_delivery_ratio"] == 1
                assert measurements["verified_messages"] == measurements["signal_sample_count"] == 3
                session = measurements["numbered_data_session"]
                assert (session["session_id"], session["wire_run_id"]) == (session_id, wire_run_id)
                assert session["cleanup_verified"] and not session["undispatched_ordinals"]
                if catalog_id in ("RF-02", "RF-03", "RF-04"):
                    echo = host.radio.get(case["run_ids"][-1])
                    assert echo["session_id"] != session_id
                    assert echo["plan"]["spec"]["source"] == "echo"
                    assert measurements["matched_rtt"]["verified"] == 1
                    assert measurements["matched_rtt"]["profile_verified"]
                    echo_request = rf_sweeps.echo_request(spec, case)
                    assert rf_sweeps.matched_echo(children[-1], echo, request=echo_request)
                    wrong_seed = deepcopy(echo)
                    wrong_seed["plan"]["spec"]["source_seed"] ^= 1
                    assert not rf_sweeps.matched_echo(
                        children[-1], wrong_seed, request=echo_request
                    )
                if catalog_id == "RF-04":
                    sender, receiver = direction.split("_TO_")
                    for member in (*children, echo):
                        assert member["receiver_power_dbm"] == 2
                        assert (
                            member["applied_settings"][sender]["radio"]["tx_power_dbm"]
                            == expected_tx
                        )
                        assert member["applied_settings"][receiver]["radio"]["tx_power_dbm"] == 2
                    assert measurements["matched_rtt"]["required_policy"] == "asymmetric_power"
                    power = measurements["power_setting"]
                    assert (
                        power["requested_driver_dbm"]
                        == power["applied_driver_dbm"]
                        == {
                            sender: expected_tx,
                            receiver: 2,
                        }
                    )
                    assert power["matched_driver_settings"]
                    assert power["receiver_saturation"]["status"] == "unavailable"
                    assert power["receiver_saturation"]["rssi_samples"] == 3
                    assert power["calibrated_radiated_power_dbm"] is None
                    assert power["physical_mapping"] == "unavailable"
                    if case["group"] == "C3":
                        idle = power["after_control_idle"]
                        assert idle["status"] == "observed"
                        assert all(
                            node["radio"]["tx_power_dbm"] == 2 for node in idle["nodes"].values()
                        )
                        spoiled = deepcopy(idle["nodes"])
                        spoiled["A"]["radio"]["tx_power_dbm"] = 11
                        assert (
                            rf_sweeps.power_setting_evidence(
                                case, children[-1], measurements, spoiled
                            )["after_control_idle"]["status"]
                            == "unavailable"
                        )
                if catalog_id == "RF-03":
                    idle = measurements["idle_memory"]
                    assert idle["status"] == "observed" and idle["tracked_resources_restored"]
                    for role, snapshots in idle["roles"].items():
                        before, after = snapshots["before"], snapshots["after"]
                        assert (
                            before["binding"]
                            == after["binding"]
                            == saved["physical_bindings"][role]
                        )
                        assert before["uptime_us"] < after["uptime_us"]
                        assert after["radio"]["coding_rate_denominator"] == case["value"]
                        assert snapshots["artifact_reservation_restored"]
                        assert snapshots["allocation_failures_delta"] == 0
                        assert snapshots["free_bytes_delta"]["internal"] == (
                            after["memory"]["internal"]["free_bytes"]
                            - before["memory"]["internal"]["free_bytes"]
                        )
                    before = {role: row["before"] for role, row in idle["roles"].items()}
                    after = {role: row["after"] for role, row in idle["roles"].items()}
                    drift = deepcopy(after)
                    drift["B"]["binding"]["boot_id"] = "wrong-boot"
                    incomplete = rf_sweeps.idle_memory_recovery(
                        before, drift, link_request(spec, case, 0)
                    )
                    assert incomplete["status"] == "unavailable"
                    assert incomplete["tracked_resources_restored"] is None
                payload_digests.append([child["verification"]["sha256"] for child in children])
            assert len(set(payload_digests[0])) == 3
            assert all(digests == payload_digests[0] for digests in payload_digests)
            assert len(key_sets) == (len(chosen) if security == "aes128_gcm" else 1)
            assert saved["sweep_comparison"]["baselines"][0]["settings_matched"]
            for role in "AB":
                final_status = await host.physical[role].request("status.get")
                expected = children[-1]["applied_settings"][role]
                assert all(final_status[key] == expected[key] for key in ("radio", "link"))
                assert final_status["state"] == "idle" and final_status["run_id"] is None
            assert len(pair.frames) == len(chosen) * (3 + 2 * spec.rf_echoes_per_case)
            assert not saved["hardware_validated"] and not host.busy
        finally:
            if bridge:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("catalog_id", ["RF-01", "RF-02", "RF-03", "RF-04"])
@pytest.mark.parametrize("security", ["none", "aes128_gcm"])
def test_rf_numbered_cohort_stop_retires_shared_session_with_partial_evidence(
    tmp_path, native_library, monkeypatch, security, catalog_id
):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, native_library)
        bridge = None
        entered_second = asyncio.Event()
        try:
            await pair.connect()
            bridge = asyncio.create_task(pair.bridge())
            start_radio = host.radio.start

            async def start(request, *, numbered=None):
                if numbered is not None and numbered.next_message == 2:
                    entered_second.set()
                    await asyncio.Event().wait()
                return await start_radio(request, numbered=numbered)

            monkeypatch.setattr(host.radio, "start", start)
            request = MatrixRequest(
                catalog_id=catalog_id,
                groups=["C1"],
                directions=["A_TO_B"],
                repetitions=1,
                messages_per_case=3,
                rf_security=security,
            )
            result = await host.start_procedure_matrix(request)
            async with asyncio.timeout(12):
                await entered_second.wait()
                saved = await host.procedures.stop(expected_run_id=result["id"])
            [case] = saved["cases"]
            assert saved["status"] == case["status"] == "cancelled"
            [child_id] = case["run_ids"]
            child = host.radio.get(child_id)
            assert child["cleanup"]["session_retained"]
            session = case["measurements"]["numbered_data_session"]
            assert session["session_id"] == child["session_id"] and session["cleanup_verified"]
            assert session["unresolved_ordinal"] == 2 and session["undispatched_ordinals"] == [3]
            assert len(pair.frames) == 1 and not host.busy
            assert all(node.rf_run_id is None for node in host.physical.values())
            for node in host.physical.values():
                assert not (await node.request("status.get"))["security_ready"]
        finally:
            if bridge:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())


def test_rf01_optional_echo_runs_after_numbered_data_cleanup(tmp_path, native_library):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, native_library)
        bridge = None
        try:
            await pair.connect()
            bridge = asyncio.create_task(pair.bridge())
            request = MatrixRequest(
                catalog_id="RF-01",
                groups=["C1"],
                directions=["B_TO_A"],
                repetitions=1,
                messages_per_case=2,
                rf_echoes_per_case=1,
            )
            result = await host.start_procedure_matrix(request)
            async with asyncio.timeout(18):
                await host.procedures.task
            saved = host.procedures.get(result["id"])
            [case] = saved["cases"]
            assert saved["assessment"] == "pass" and case["cleanup_verified"]
            first, last, echo = (host.radio.get(identifier) for identifier in case["run_ids"])
            assert first["session_id"] == last["session_id"] != echo["session_id"]
            assert last["cleanup"]["confirmed"] and not last["cleanup"].get("session_retained")
            assert echo["plan"]["spec"]["source"] == "echo" and rf_sweeps.matched_echo(last, echo)
            assert case["measurements"]["matched_rtt"]["verified"] == 1
        finally:
            if bridge:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())


def test_power_sweep_changes_only_transmitter_and_projects_actual_observations(
    tmp_path, native_library
):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, native_library)
        bridge = None
        try:
            await pair.connect()
            bridge = asyncio.create_task(pair.bridge())
            spec = MatrixRequest(
                catalog_id="RF-04",
                directions=["B_TO_A"],
                repetitions=1,
                messages_per_case=1,
            )
            record = await host.start_procedure_matrix(spec)
            async with asyncio.timeout(30):
                await host.procedures.task
            saved = host.procedures.get(record["id"])
            assert saved["status"] == "completed" and saved["assessment"] == "pass", saved
            assert len(saved["cases"]) == 9
            predictions = set()
            for case in saved["cases"]:
                assert case["measurements"]["sample_count"] == 1
                assert case["measurements"]["rssi_dbm_median"] is not None
                predictions.add(case["measurements"]["predicted_airtime_us_median"])
                child = host.radio.get(case["run_ids"][0])
                assert child["applied_settings"]["B"]["radio"]["tx_power_dbm"] == case["value"]
                assert child["applied_settings"]["A"]["radio"]["tx_power_dbm"] == 2
                [cohort] = case["measurements"]["readback_cohort"]["cohorts"]
                context = cohort["applied_context"]
                assert context["physical_bindings"] == child["physical_bindings"]
                assert context["security"] == child["security"]["profile"]
                assert context["applied_settings"] == {
                    role: {key: applied[key] for key in ("radio", "link")}
                    for role, applied in child["applied_settings"].items()
                }
                no_rx = deepcopy(child)
                no_rx["events"] = [e for e in no_rx["events"] if e["name"] != "rx.frame"]
                assert rf_sweeps.observation(no_rx) is None
            assert len(predictions) == 1
            comparison = saved["sweep_comparison"]
            assert comparison["factor"] == "tx_power_dbm"
            assert len(comparison["settings"]) == 7
            [baseline] = comparison["baselines"]
            assert (
                baseline["settings_matched"]
                and baseline["changes"]["delivery_percent"]["delta"] == 0
            )
            with zipfile.ZipFile(io.BytesIO(host.procedures.bundle(saved))) as bundle:
                sample = bundle.read("rf-comparison.csv")
                rows = list(csv.DictReader(io.StringIO(sample.decode())))
                hashes = json.loads(bundle.read("manifest.json"))["sha256"]
                assert bundle.testzip() is None
                assert all(
                    hashlib.sha256(bundle.read(name)).hexdigest() == digest
                    for name, digest in hashes.items()
                )
                observations = {
                    row["case_id"]: row["document"]["observation"]["applied_context"]
                    for line in bundle.read("evidence.jsonl").splitlines()
                    if "observation" in (row := json.loads(line))["document"]
                }
                assert observations == {
                    case["id"]: case["measurements"]["readback_cohort"]["cohorts"][0][
                        "applied_context"
                    ]
                    for case in saved["cases"]
                }
            assert len(rows) == 7 and {row["direction"] for row in rows} == {"B_TO_A"}
            assert {float(row["delivery_percent"]) for row in rows} == {100}
            for row in rows:
                assert row["cohort_status"] == "observed" and row["applied_security"] == "none"
                assert len(row["cohort_id"]) == 64
                context = json.loads(row["applied_context_json"])
                assert context["applied_settings"]["A"]["radio"]["tx_power_dbm"] == 2
                assert context["applied_settings"]["B"]["radio"]["tx_power_dbm"] == int(
                    row["setting"]
                )
            assert hashes["rf-comparison.csv"] == hashlib.sha256(sample).hexdigest()
            assert not saved["hardware_validated"]
        finally:
            if bridge:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("identifier", ["RF-01", "RF-02", "RF-03"])
def test_sweep_applies_each_value_without_changing_other_fields(
    tmp_path, native_library, identifier
):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, native_library)
        bridge = None
        try:
            await pair.connect()
            bridge = asyncio.create_task(pair.bridge())
            spec = MatrixRequest(
                catalog_id=identifier,
                directions=["A_TO_B"],
                repetitions=1,
                messages_per_case=1,
                groups=["C2"],
            )
            started = await host.start_procedure_matrix(spec)
            async with asyncio.timeout(20):
                await host.procedures.task
            saved = host.procedures.get(started["id"])
            assert saved["assessment"] == "pass", saved
            field, values, _ = rf_sweeps.FACTORS[identifier]
            assert {row["value"] for row in saved["cases"]} == set(values)
            applied = []
            predictions = []
            for row in saved["cases"]:
                child = host.radio.get(row["run_ids"][0])
                values_by_role = [child["applied_settings"][role]["radio"] for role in "AB"]
                assert values_by_role[0] == values_by_role[1]
                assert values_by_role[0][field] == row["value"]
                observed = dict(values_by_role[0])
                observed.pop(field)
                observed.pop("ldro_enabled")
                applied.append(observed)
                predictions.append(row["measurements"]["predicted_airtime_us_median"])
                assert row["measurements"]["sample_count"] == 1
                assert row["child_budget"]["reassembly_timeout_us"] > predictions[-1]
            assert all(item == applied[0] for item in applied)
            assert len(set(predictions)) == len(values)
        finally:
            if bridge:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "catalog_id,field,requested,mismatch_value",
    [
        ("RF-02", "bandwidth_hz", 500000, 250000),
        ("RF-03", "coding_rate_denominator", 8, 4),
        ("RF-04", "tx_power_dbm", 20, 11),
    ],
)
@pytest.mark.parametrize("member", [1, 2])
def test_rf_stops_before_member_with_mismatched_readback(
    tmp_path, native_library, monkeypatch, member, catalog_id, field, requested, mismatch_value
):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, native_library)
        bridge = None
        try:
            await pair.connect()
            bridge = asyncio.create_task(pair.bridge())
            spec = MatrixRequest(
                catalog_id=catalog_id,
                groups=["C2"],
                directions=["B_TO_A"],
                repetitions=1,
                messages_per_case=3,
                rf_echoes_per_case=1,
            )
            plan = host.procedures.matrix_preview(spec, host.radio)
            [chosen] = [case["id"] for case in plan["cases"] if case["value"] == requested]
            original = host.radio.command
            mismatch = False

            async def wrong_applied(record, role, method, *args, **kwargs):
                nonlocal mismatch
                reply = await original(record, role, method, *args, **kwargs)
                if (
                    not mismatch
                    and role == ("A" if catalog_id == "RF-04" else "B")
                    and record.get("message_id") == member
                    and method == ("config.set" if member == 1 else "status.get")
                ):
                    mismatch = True
                    return {**reply, "radio": {**reply["radio"], field: mismatch_value}}
                return reply

            monkeypatch.setattr(host.radio, "command", wrong_applied)
            preview = host.procedures.matrix_preview(spec, host.radio, case_ids=[chosen])
            started = await host.start_procedure_matrix(
                spec, expected_plan_sha256=preview["sha256"], case_ids=[chosen]
            )
            async with asyncio.timeout(15):
                await host.procedures.task
            saved = host.procedures.get(started["id"])
            [case] = saved["cases"]
            assert mismatch
            assert case["assessment"] == "inconclusive" and case["cleanup_verified"]
            assert len(case["run_ids"]) == member and len(pair.frames) == member - 1
            last = host.radio.get(case["run_ids"][-1])
            assert last["status"] == "failed"
            assert last["plan"]["radio"][field] == requested
            assert (
                "applied settings differ" in last["error"]
                or "idle numbered session" in last["error"]
            )
            measured = case["measurements"]
            assert measured["numbered_data_session"]["unresolved_ordinal"] == member
            assert measured["numbered_data_session"]["undispatched_ordinals"] == list(
                range(member + 1, 4)
            )
            assert measured["observed_non_deliveries"] == 0
            assert measured["matched_rtt"]["unresolved"] == 1
            assert measured["matched_rtt"]["median_us"] is None
            assert not host.busy
        finally:
            if bridge:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("catalog,expected_cases", [("RF-01", 6), ("RF-02", 3)])
def test_sweep_retains_bounded_non_delivery_with_complete_evidence(
    tmp_path, native_library, catalog, expected_cases
):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, native_library, drop="data")
        bridge = None
        try:
            await pair.connect()
            bridge = asyncio.create_task(pair.bridge())
            spec = MatrixRequest(
                catalog_id=catalog,
                groups=["C2"],
                directions=["A_TO_B"],
                repetitions=1,
                messages_per_case=1,
            )
            started = await host.start_procedure_matrix(spec)
            async with asyncio.timeout(55):
                await host.procedures.task
            result = host.procedures.get(started["id"])
            assert result["assessment"] == "pass" and len(result["cases"]) == expected_cases, result
            first, *intact = result["cases"]
            report = first["measurements"]
            assert report["complete_observation_cohort"]
            assert report["observed_non_deliveries"] == 1 and report["unresolved_messages"] == 0
            assert report["unique_original_delivery_ratio"] == 0
            assert report["useful_bits_per_active_tx_second"] == 0
            assert report["complete_message_ratio"] == 0
            assert report["goodput_bps"] == report["accepted_fragment_bps"] == 0
            assert report["summed_sender_transfer_us"] > 0
            assert report["whole_transaction_ns_median"] > 0
            assert report["signal_sample_count"] == 0 and report["rssi_dbm_median"] is None
            assert all(c["measurements"]["unique_original_delivery_ratio"] == 1 for c in intact)
            [identifier] = first["run_ids"]
            failed_delivery = host.radio.get(identifier)
            assert failed_delivery["verification"] is None
            assert failed_delivery["accounting"]["observed_delivery_failure"]
            assert failed_delivery["missing_evidence"]["missing_indexes"] == [0]
            assert failed_delivery["cleanup"]["confirmed"]
            assert not result["hardware_validated"]
        finally:
            if bridge:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("catalog_id", ["RF-01", "RF-02", "RF-03", "RF-04"])
@pytest.mark.parametrize("direction", ["A_TO_B", "B_TO_A"])
def test_rf_protected_confirmed_non_delivery_keeps_numbered_session(
    tmp_path, native_library, direction, catalog_id
):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, native_library, drop="data")
        bridge = None
        try:
            await pair.connect()
            bridge = asyncio.create_task(pair.bridge())
            spec = MatrixRequest(
                catalog_id=catalog_id,
                groups=["C2"] if catalog_id == "RF-04" else ["C1"],
                directions=[direction],
                repetitions=1,
                messages_per_case=3,
                rf_security="aes128_gcm",
            )
            if catalog_id == "RF-04":
                plan = host.procedures.matrix_preview(spec, host.radio)
                [chosen] = [case["id"] for case in plan["cases"] if case["value"] == 20]
                selected = host.procedures.matrix_preview(spec, host.radio, case_ids=[chosen])
                started = await host.start_procedure_matrix(
                    spec, case_ids=[chosen], expected_plan_sha256=selected["sha256"]
                )
            else:
                started = await host.start_procedure_matrix(spec)
            async with asyncio.timeout(18):
                await host.procedures.task
            saved = host.procedures.get(started["id"])
            [case] = saved["cases"]
            assert saved["assessment"] == case["assessment"] == "pass", case.get("reason")
            lost, *delivered = [host.radio.get(identifier) for identifier in case["run_ids"]]
            assert len(delivered) == 2
            assert [child["message_id"] for child in (lost, *delivered)] == [1, 2, 3]
            assert len({child["session_id"] for child in (lost, *delivered)}) == 1
            assert len({child["security"]["key_set_id"] for child in (lost, *delivered)}) == 1
            assert lost["cleanup"]["session_retained"] and lost["verification"] is None
            assert lost["accounting"]["observed_delivery_failure"]
            assert lost["missing_evidence"]["missing_indexes"] == [0]
            expected = known_data(lost["plan"]["spec"]["source_seed"], 1, 64)
            assert reconcile_sweep_loss(lost, expected) == lost["accounting"]
            if catalog_id == "RF-04":
                sender, receiver = direction.split("_TO_")
                assert lost["applied_settings"][sender]["radio"]["tx_power_dbm"] == 20
                assert lost["applied_settings"][receiver]["radio"]["tx_power_dbm"] == 2
                altered = deepcopy(lost)
                altered["applied_settings"][receiver]["radio"]["tx_power_dbm"] = 20
                with pytest.raises(ValueError, match="incomplete source, settings or summary"):
                    reconcile_sweep_loss(altered, expected)
                altered["receiver_power_dbm"] = 20
                with pytest.raises(ValueError, match="fixed 2 dBm receiver"):
                    reconcile_sweep_loss(altered, expected)
            # Challenge the saved evidence without creating any packet or transmission.
            for name, reason in (
                ("rx.frame", None),
                ("rx.rejected", "authentication_failed"),
                ("rx.rejected", "replay"),
            ):
                ambiguous = deepcopy(lost)
                receiver = lost["receiver"]
                ambiguous["events"].append(
                    {"role": receiver, "name": name, "data": {"reason": reason}}
                )
                if name == "rx.frame":
                    ambiguous["summaries"][receiver]["radio_observations"] = 1
                with pytest.raises(ValueError, match="prevents protected RF loss attribution"):
                    reconcile_sweep_loss(ambiguous, expected)
            for event_name, field, value in (
                ("tx.attempt", "frame_seq", 2),
                ("run.prepared", "source_sha256", "0" * 64),
            ):
                ambiguous = deepcopy(lost)
                next(row for row in ambiguous["events"] if row["name"] == event_name)["data"][
                    field
                ] = value
                with pytest.raises(ValueError):
                    reconcile_sweep_loss(ambiguous, expected)
            ambiguous = deepcopy(lost)
            next(row for row in ambiguous["events"] if row["name"] == "run.summary")["boot_id"] = (
                "previous-boot"
            )
            with pytest.raises(ValueError, match="unmatched run, device or boot"):
                reconcile_sweep_loss(ambiguous, expected)
            assert all(record["verification"]["bytes_equal"] for record in delivered)
            assert [record["cleanup"].get("session_retained", False) for record in delivered] == [
                True,
                False,
            ]
            measurements = case["measurements"]
            assert measurements["verified_messages"] == 2
            assert measurements["observed_non_deliveries"] == 1
            assert measurements["unresolved_messages"] == 0
            assert measurements["unique_original_delivery_ratio"] == pytest.approx(2 / 3)
            session = measurements["numbered_data_session"]
            assert session["cleanup_verified"] and not session["undispatched_ordinals"]
            assert session["unresolved_ordinal"] is None and not host.busy
            assert len(pair.frames) == 3
            for node in host.physical.values():
                status = await node.request("status.get")
                assert status["state"] == "idle" and not status["security_ready"]
                assert status["run_id"] is None and node.rf_run_id is None
        finally:
            if bridge:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("catalog_id", ["RF-01", "RF-02", "RF-03", "RF-04"])
def test_rf_protected_loss_with_missing_telemetry_preserves_unresolved_ordinal(
    tmp_path, native_library, catalog_id
):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, native_library, drop="data", event_loss=("B", "message.missing"))
        bridge = None
        try:
            await pair.connect()
            bridge = asyncio.create_task(pair.bridge())
            spec = MatrixRequest(
                catalog_id=catalog_id,
                groups=["C2"] if catalog_id == "RF-04" else ["C1"],
                directions=["A_TO_B"],
                repetitions=1,
                messages_per_case=3,
                rf_security="aes128_gcm",
                rf_echoes_per_case=2 if catalog_id in ("RF-02", "RF-03", "RF-04") else 0,
            )
            if catalog_id == "RF-04":
                plan = host.procedures.matrix_preview(spec, host.radio)
                [chosen] = [case["id"] for case in plan["cases"] if case["value"] == 20]
                selected = host.procedures.matrix_preview(spec, host.radio, case_ids=[chosen])
                started = await host.start_procedure_matrix(
                    spec, case_ids=[chosen], expected_plan_sha256=selected["sha256"]
                )
            else:
                started = await host.start_procedure_matrix(spec)
            async with asyncio.timeout(18):
                await host.procedures.task
            saved = host.procedures.get(started["id"])
            [case] = saved["cases"]
            assert saved["assessment"] == case["assessment"] == "inconclusive"
            assert len(case["run_ids"]) == len(pair.frames) == 1
            measurements = case["measurements"]
            assert measurements["unresolved_messages"] == 3
            assert measurements["observed_non_deliveries"] == 0
            assert measurements["unique_original_delivery_ratio"] is None
            if catalog_id in ("RF-02", "RF-03", "RF-04"):
                assert measurements["matched_rtt"]["unresolved"] == 2
                assert measurements["matched_rtt"]["median_us"] is None
                assert measurements["matched_rtt"]["blocked_or_excluded"]["blockers"]
            session = measurements["numbered_data_session"]
            assert session["unresolved_ordinal"] == 1 and session["undispatched_ordinals"] == [2, 3]
            assert session["cleanup_verified"] and not host.busy
            for node in host.physical.values():
                assert not (await node.request("status.get"))["security_ready"]
        finally:
            if bridge:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())


def test_sweep_report_keeps_unresolved_observations_out_of_delivery_and_goodput():
    report = rf_sweeps.report([], 1)
    assert report["unresolved_messages"] == 1
    assert report["observed_non_deliveries"] == 0
    assert report["unique_original_delivery_ratio"] is None
    assert report["useful_bits_per_active_tx_second"] is None
    assert report["accepted_fragment_bps"] is None
    assert report["goodput_bps"] is None
    assert report["transfer_rate_unavailable_reason"]


def test_rf_cohort_deadline_stops_scheduling_and_keeps_partial_evidence(monkeypatch):
    from types import SimpleNamespace

    from lora_testbed.integration_execution import IntegrationExecution

    async def scenario():
        evidence = []
        runner = IntegrationExecution(
            SimpleNamespace(append=lambda *args: evidence.append(args[-1]))
        )

        async def close_numbered(numbered, record):
            assert numbered.session_id == "session-fixture"
            return {role: {"confirmed": True} for role in ("A", "B")}

        radio = SimpleNamespace(
            get=lambda _: {"cleanup": {"confirmed": True}},
            numbered_preflight=lambda _: {"ready": True},
            numbered_session=lambda *args, **kwargs: SimpleNamespace(
                session_id="session-fixture", wire_run_id="wire-fixture"
            ),
            close_numbered=close_numbered,
        )
        spec = MatrixRequest(
            catalog_id="RF-02",
            groups=["C1"],
            directions=["A_TO_B"],
            repetitions=1,
            messages_per_case=2,
        )
        [case] = compile_matrix(spec)["cases"]
        case["run_ids"] = []
        case["cohort_budget"]["host_case_timeout_ms"] = 30

        async def start_child(*args, numbered):
            case["run_ids"].append("retained-fixture-child")
            await asyncio.Event().wait()

        monkeypatch.setattr(runner, "matrix_radio_child", start_child)
        await runner.matrix_rf_cohort({"id": "procedure-fixture"}, case, spec, radio, None)
        assert case["status"] == "failed" and case["assessment"] == "inconclusive"
        assert case["cleanup_verified"]
        assert evidence[-1]["host_cohort_window"]["deadline_reached"]
        assert evidence[-1]["host_cohort_window"]["retained_children"] == 1
        assert case["measurements"]["unresolved_messages"] == 2
        assert case["measurements"]["unique_original_delivery_ratio"] is None
        session = case["measurements"]["numbered_data_session"]
        assert session["cleanup_verified"]
        assert session["unresolved_ordinal"] == 1 and session["undispatched_ordinals"] == [2]

    asyncio.run(scenario())


def test_sweep_rate_uses_elapsed_sender_cohort_and_rejects_cross_boot_span():
    case = next(iter(rf_sweeps.cases(MatrixRequest(catalog_id="RF-01"), ["C1"])))
    context = rf_sweeps.applied_context(_readback_fixture(case))
    clock = {
        "device_id": "fixture-device",
        "boot_id": "fixture-boot",
        "connection_id": "fixture",
    }
    base = {
        "applied_context": context,
        "sender_clock": clock,
        "tx_command_to_done_us": 100,
        "delivered_messages": 1,
        "useful_delivered_bytes": 64,
        "accepted_fragment_bytes": 64,
        "whole_transaction_ns": 1_000_000,
        "rssi_dbm": -50,
        "snr_db": 5,
        "predicted_airtime_us": 100,
    }
    rows = [
        base
        | {
            "sender_transfer_window": {
                "first_tx_command_us": start,
                "last_tx_done_us": start + 100,
                "duration_us": 100,
            }
        }
        for start in (1000, 1500)
    ]
    report = rf_sweeps.report(rows, 2)
    assert report["sender_cohort_window"]["duration_us"] == 600
    assert report["summed_sender_transfer_us"] == 200
    assert report["goodput_bps"] == 8_000_000 * 128 / 600
    rows[1]["sender_clock"] = clock | {"boot_id": "new-boot"}
    unavailable = rf_sweeps.report(rows, 2)
    assert unavailable["goodput_bps"] is None and unavailable["sender_cohort_window"] is None
    assert unavailable["complete_message_ratio"] == 1


def test_saved_comparison_uses_readback_and_preserves_historical_and_blocked_rows():
    run = compile_matrix(MatrixRequest(catalog_id="RF-02", directions=["A_TO_B"]))
    for case in run["cases"]:
        case["status"] = "blocked"
        if case["value"] != 125000:
            continue
        if case["group"] == "C2" and case["repetition"] == 3:
            continue
        case["status"] = "completed"
        ratio = (
            1.0
            if case["group"] == "C1" or (case["group"] == "C2" and case["repetition"] == 1)
            else 0.0
        )
        case["measurements"] = _reported_fixture(
            _readback_fixture(case, revision=case["index"] + 1), 100, int(100 * ratio)
        )
    comparison = rf_sweeps.compare_saved_cases(run)
    [row] = [entry for entry in comparison["settings"] if entry["cohort_status"] == "observed"]
    assert row["value"] == 125000
    assert row["ranges"]["delivery_percent"] == {
        "count": 2,
        "min": 0,
        "median": 50,
        "max": 100,
    }
    assert [trial["values"]["delivery_percent"] for trial in row["repetitions"]] == [
        100,
        0,
    ]
    [unsupported] = [
        entry
        for entry in comparison["settings"]
        if entry["value"] == 125000 and entry["cohort_status"] == "unavailable"
    ]
    assert unsupported["repetitions"][0]["status"] == "blocked"
    assert row["ranges"]["rssi_dbm"] is None
    assert [pair["changes"]["delivery_percent"]["delta"] for pair in comparison["baselines"]] == [
        -100,
        -100,
        -100,
    ]
    historical = deepcopy(run)
    for case in historical["cases"]:
        (case.get("measurements") or {}).pop("readback_cohort", None)
    old = rf_sweeps.compare_saved_cases(historical)
    [unknown] = [row for row in old["settings"] if row["cohort_status"] == "historical_unknown"]
    assert unknown["ranges"]["delivery_percent"] is None
    assert [trial["values"]["delivery_percent"] for trial in unknown["repetitions"]] == [100, 0]
    for baseline in old["baselines"]:
        assert baseline["settings_match_status"] == "historical_unknown"
        assert baseline["changes"]["delivery_percent"] == {"before": 100, "after": 0, "delta": None}
    changed = next(case for case in run["cases"] if case["group"] == "C3")
    changed["requested_settings"] = {"frequency_hz": 916000000}
    first = rf_sweeps.compare_saved_cases(run)["baselines"][0]
    assert not first["settings_matched"] and first["changes"]["delivery_percent"]["delta"] is None


@pytest.mark.parametrize(
    "change", ["receiver_power", "receiver_link", "boot", "connection", "security"]
)
def test_rf_saved_data_splits_observed_cohorts_and_suppresses_unmatched_drift(change):
    spec = MatrixRequest(
        catalog_id="RF-04", directions=["B_TO_A"], repetitions=2, messages_per_case=2
    )
    run = compile_matrix(spec)
    for case in run["cases"]:
        case["status"] = "blocked"
        if case["value"] != 2:
            continue
        case["status"] = "completed"
        record = _readback_fixture(case)
        if case["group"] == "C3" or (case["group"] == "C2" and case["repetition"] == 2):
            if change == "receiver_power":
                record["applied_settings"]["A"]["radio"]["tx_power_dbm"] = 5
            elif change == "receiver_link":
                record["applied_settings"]["A"]["link"]["guard_us"] += 1
            elif change == "boot":
                record["physical_bindings"]["A"]["boot_id"] = "different-boot"
            elif change == "connection":
                record["physical_bindings"]["A"]["connection_id"] = "different-connection"
            else:
                record["security"]["profile"] = record["plan"]["spec"]["security"] = "aes128_gcm"
        case["measurements"] = _reported_fixture(record, 2, int(case["repetition"] == 1) * 2)
    comparison = rf_sweeps.compare_saved_cases(run)
    cohorts = [row for row in comparison["settings"] if row["value"] == 2]
    assert len({row["cohort_id"] for row in cohorts}) == 2
    assert sorted(row["ranges"]["delivery_percent"]["median"] for row in cohorts) == [0, 100]
    assert all(row["ranges"]["delivery_percent"]["count"] == 1 for row in cohorts)
    for baseline in comparison["baselines"]:
        assert baseline["settings_match_status"] == "different"
        assert all(change["delta"] is None for change in baseline["changes"].values())


def test_rf_mixed_members_have_no_combined_observation_or_rate():
    case = next(iter(rf_sweeps.cases(MatrixRequest(catalog_id="RF-04"), ["C2"])))
    fixture = _readback_fixture(case)
    actual = rf_sweeps.applied_context(fixture)
    fixture["physical_bindings"]["B"]["boot_id"] = "different-boot"
    changed = rf_sweeps.applied_context(fixture)
    row = {
        "tx_command_to_done_us": 100,
        "predicted_airtime_us": 100,
        "delivered_messages": 1,
        "useful_delivered_bytes": 64,
        "rssi_dbm": -40,
        "snr_db": 6,
    }
    report = rf_sweeps.report([row | {"applied_context": value} for value in (actual, changed)], 2)
    assert report["delivered_messages"] == 2 and not report["complete_observation_cohort"]
    assert report["readback_cohort"]["status"] == "mixed"
    assert [row["observations"] for row in report["readback_cohort"]["cohorts"]] == [1, 1]
    for key in (
        "complete_message_ratio",
        "goodput_bps",
        "rssi_dbm_median",
        "tx_command_to_done_us_median",
    ):
        assert report[key] is None


@pytest.mark.parametrize("defect", ["direction", "member_count"])
def test_rf_comparison_does_not_attribute_unbound_readback_to_a_case(defect):
    spec = MatrixRequest(
        catalog_id="RF-01", groups=["C2"], directions=["A_TO_B"], repetitions=1, messages_per_case=1
    )
    run = compile_matrix(spec)
    case = run["cases"][0]
    run["cases"] = [case]
    record = _readback_fixture(case)
    if defect == "direction":
        record["sender"], record["receiver"] = record["receiver"], record["sender"]
    measurements = _reported_fixture(record, 1, 1)
    if defect == "member_count":
        measurements["readback_cohort"]["cohorts"][0]["observations"] = 2
    case.update(status="completed", measurements=measurements)

    [comparison] = rf_sweeps.compare_saved_cases(run)["settings"]
    assert comparison["cohort_status"] == "unavailable"
    assert comparison["ranges"]["delivery_percent"] is None
    assert comparison["repetitions"][0]["values"]["delivery_percent"] == 100


def test_power_sweep_compares_requester_local_rtt_at_matched_applied_power(
    tmp_path, native_library
):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, native_library)
        bridge = None
        try:
            await pair.connect()
            bridge = asyncio.create_task(pair.bridge())
            spec = MatrixRequest(
                catalog_id="RF-04",
                groups=["C2"],
                directions=["A_TO_B"],
                repetitions=1,
                messages_per_case=1,
                rf_echoes_per_case=1,
            )
            started = await host.start_procedure_matrix(spec)
            async with asyncio.timeout(65):
                await host.procedures.task
            saved = host.procedures.get(started["id"])
            assert saved["status"] == "completed" and saved["assessment"] == "pass", saved
            for case in saved["cases"]:
                data, echo = [host.radio.get(i) for i in case["run_ids"]]
                assert rf_sweeps.matched_echo(data, echo)
                assert echo["applied_settings"]["A"]["radio"]["tx_power_dbm"] == case["value"]
                assert echo["applied_settings"]["B"]["radio"]["tx_power_dbm"] == 2
                result = case["measurements"]["matched_rtt"]
                assert result["verified"] == 1 and result["unresolved"] == 0
                assert result["median_us"] == echo["timing"]["samples"][0]["rtt_us"] > 0
                shifted = deepcopy(echo)
                shifted["applied_settings"]["B"]["radio"]["tx_power_dbm"] += 1
                assert not rf_sweeps.matched_echo(data, shifted)
            assert set(saved["sweep_comparison"]["rtt_metrics"]) == {
                "rtt_median_us",
                "rtt_p95_us",
            }
            with zipfile.ZipFile(io.BytesIO(host.procedures.bundle(saved))) as archive:
                rows = list(csv.DictReader(io.StringIO(archive.read("rf-comparison.csv").decode())))
            assert len(rows) == 7
            assert all(
                row["rtt_verified"] == "1" and float(row["rtt_median_us"]) > 0 for row in rows
            )
            assert not saved["hardware_validated"]
        finally:
            if bridge:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("identifier", ("RF-01", "RF-02", "RF-03", "RF-04"))
@pytest.mark.parametrize("security,frame_bytes", (("none", 104), ("aes128_gcm", 120)))
def test_exact_default_budget_matches_the_serial_children_and_contiguous_model(
    identifier, security, frame_bytes
):
    spec = MatrixRequest(catalog_id=identifier, rf_security=security)
    plan = compile_matrix(spec)
    assert plan["full_plan"]
    for case in plan["cases"]:
        budget = case["cohort_budget"]
        finite = budget["finite_data_model"]
        data = link_request(spec, case, 0)
        count = budget["data_messages"]
        echoes = budget["matched_echoes"]
        assert count == 100 and not budget["hardware_validated"]
        assert budget["data_frame_bytes"] == frame_bytes
        assert (
            budget["data_child_timeout_ms"] == case["required_child_window_ms"] == data.timeout_ms
        )
        assert data.link.ack_mode == "none" and data.link.fragment_payload_bytes == 160
        expected = rf_sweeps.airtime_us(data.radio, frame_bytes)
        assert budget["modeled_data_airtime_us"] == count * expected
        assert finite["worst_case_us"] == (
            expected * count + 50_000 * (count - 1) + 20_000 * count + 2_000_000
        )
        assert finite["required_ms"] == (finite["worst_case_us"] + 999) // 1000 + 1000
        cutoff = 10 if security == "aes128_gcm" else 11
        expanded = identifier == "RF-01" and case["value"] >= cutoff
        assert finite["expanded_beyond_floor"] == expanded
        assert finite["selected_ms"] == max(120_000, finite["required_ms"])
        assert budget["data_receiver_reassembly_timeout_us"] == expected + 2_020_000
        assert data.timeout_ms == (expected + 2_020_000 + 999) // 1000 + 1000
        assert case["receiver_requested_power_dbm"] == (2 if identifier == "RF-04" else 14)
        if identifier == "RF-01":
            assert not echoes and budget["echo_child_timeout_ms"] is None
            assert not budget["modeled_echo_airtime_us"]
            echo_window = 0
        else:
            assert echoes == 100
            echo = rf_sweeps.echo_request(spec, case)
            assert budget["echo_child_timeout_ms"] == echo.timeout_ms
            assert budget["echo_receiver_reassembly_timeout_us"] == 2 * expected + 2_050_000
            assert budget["modeled_echo_airtime_us"] == echoes * 2 * expected
            assert echo.radio == data.radio and echo.link == data.link and echo.security == security
            echo_window = echoes * echo.timeout_ms
        assert budget["serialized_local_windows_ms"] == count * data.timeout_ms + echo_window
        assert budget["host_case_timeout_ms"] == (
            max(finite["selected_ms"], count * data.timeout_ms + echo_window)
            + (count + echoes) * 55_000
            + 15_000
        )


def test_reduced_smoke_with_companion_echo_has_no_formal_floor():
    spec = MatrixRequest(
        catalog_id="RF-01",
        groups=["C1"],
        directions=["A_TO_B"],
        repetitions=1,
        messages_per_case=1,
        rf_echoes_per_case=1,
    )
    plan = compile_matrix(spec)
    [case] = plan["cases"]
    budget = case["cohort_budget"]
    assert not plan["full_plan"]
    assert budget["workload"] == "reduced_message_count_smoke"
    finite = budget["finite_data_model"]
    assert finite["procedure_floor_ms"] is None
    assert finite["required_ms"] == finite["selected_ms"] == budget["data_child_timeout_ms"]
    assert budget["data_child_timeout_ms"] < budget["echo_child_timeout_ms"] < 30_000
    assert budget["host_case_timeout_ms"] < 150_000
    assert case["child_budget"]["drain_us"] == 2_000_000


def test_rf_comparison_labels_observed_factor_and_security():
    spec = MatrixRequest(catalog_id="RF-01", groups=["C2"], messages_per_case=1)
    run = compile_matrix(spec)
    case = next(case for case in run["cases"] if case["value"] == 10)
    case["status"] = "completed"
    record = _readback_fixture(case)
    record["security"]["profile"] = record["plan"]["spec"]["security"] = "aes128_gcm"
    for applied in record["applied_settings"].values():
        applied["radio"]["spreading_factor"] = 9
    case["measurements"] = _reported_fixture(record, 1, 1)
    run["cases"] = [case]
    [result] = rf_sweeps.compare_saved_cases(run)["settings"]
    assert result["value"] == 10
    assert result["applied_value"] == 9
    assert result["applied_security"] == "aes128_gcm"
