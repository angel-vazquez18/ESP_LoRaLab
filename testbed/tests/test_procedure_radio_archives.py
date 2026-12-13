"""Check exact saved procedure-to-radio bindings before nesting child archives."""

import asyncio
import hashlib
import io
import json
from copy import deepcopy
from uuid import UUID
from zipfile import ZipFile

import pytest
from httpx import ASGITransport, AsyncClient
from test_multi_fragment_radio import Pair
from test_node_control_native import native_library as native_library

from lora_testbed import content_series, if02_series, procedure_radio_archives, timed_series
from lora_testbed.app import create_app
from lora_testbed.experiments_v2 import known_data, ldro_enabled
from lora_testbed.host import Host
from lora_testbed.integration_matrices import MatrixRequest, compile_matrix
from lora_testbed.procedure_radio_archives import case_archives


class SavedRadio:
    def __init__(self, children):
        self.children = {child["id"]: child for child in children}
        self.exported = []

    def get(self, identifier):
        return self.children[identifier]

    def export(self, identifier):
        self.exported.append(identifier)
        return identifier.encode()


def saved_echoes(group="C2", count=3, *, repetitions=1):
    spec = MatrixRequest(
        catalog_id="TIME-01",
        groups=[group],
        directions=["A_TO_B"],
        repetitions=repetitions,
        messages_per_case=count,
    )
    run = compile_matrix(spec)
    case = run["cases"][0]
    bindings = {
        role: {
            "role": role,
            "device_id": f"device-{role}",
            "boot_id": f"boot-{role}",
            "connection_id": f"conn-{role}",
        }
        for role in "AB"
    }
    run.update(id="matrix-id", mode="hardware", physical_bindings=bindings)
    case["run_ids"] = [str(UUID(int=i)) for i in range(1, count + 1)]
    plan = timed_series.echo_request(spec, case).plan().model_dump()
    purposes = ("intact_echo_before", "responder_stopped", "intact_echo_after")
    rows, children = [], []
    for ordinal, identifier in enumerate(case["run_ids"], 1):
        purpose = "matched_echo" if group == "C1" else purposes[(ordinal - 1) % 3]
        wire = hashlib.sha256(identifier.encode()).hexdigest()
        child = {
            "id": identifier,
            "sender": "A",
            "receiver": "B",
            "status": "completed",
            "provenance": "hardware",
            "physical_bindings": deepcopy(bindings),
            "identities": deepcopy(bindings),
            "session_id": ordinal,
            "wire_sha256": wire,
            "wire_bytes": 1,
            "saved_files": {"wire": {"sha256": wire, "length_bytes": 1}},
            "plan": deepcopy(plan),
            "security": {"profile": case["security"]},
            "cleanup": {"confirmed": True},
        }
        if purpose == "responder_stopped":
            child["echo_timeout_control"] = {"responder_stop": {}}
        rows.append(
            {
                "run_id": run["id"],
                "case_id": case["id"],
                "document": {
                    "child_run_id": identifier,
                    "ordinal": ordinal,
                    "purpose": purpose,
                    "session_id": ordinal,
                    "wire_sha256": wire,
                    "status": "completed",
                    "cleanup_confirmed": True,
                },
            }
        )
        children.append(child)
    return run, case, rows, SavedRadio(children)


def saved_packets(group="C2", profile="aes128_gcm"):
    spec = MatrixRequest(
        catalog_id="PKT-01",
        groups=[group],
        directions=["B_TO_A"],
        repetitions=2,
        messages_per_case=2,
        subset_sizes=[161 if group == "C1" else 65535],
        rf_security=profile,
        seed=2**32 - 50,
    )
    run = compile_matrix(spec)
    case = run["cases"][1]
    bindings = {
        role: {
            "role": role,
            "device_id": f"device-{role}",
            "boot_id": f"boot-{role}",
            "connection_id": f"conn-{role}",
        }
        for role in "AB"
    }
    run.update(id="packet-matrix", mode="hardware", physical_bindings=bindings)
    case["run_ids"] = [str(UUID(int=i)) for i in range(1, 3)]
    rows, children = [], []
    for ordinal, identifier in enumerate(case["run_ids"], 1):
        request = content_series.run_request(spec, case, ordinal - 1)
        session = f"{ordinal:016x}"
        digest = hashlib.sha256(
            known_data(request.source_seed, 1, request.message_bytes)
        ).hexdigest()
        verification = {
            "bytes_equal": True,
            "sha256": digest,
            "length_bytes": request.message_bytes,
        }
        wire = hashlib.sha256(identifier.encode()).hexdigest()
        applied = {
            role: {
                "radio": request.radio.model_dump() | {"ldro_enabled": ldro_enabled(request.radio)},
                "link": request.link.model_dump(),
                "config_revision": ordinal,
            }
            for role in "AB"
        }
        child = {
            "id": identifier,
            "sender": "B",
            "receiver": "A",
            "status": "completed",
            "provenance": "hardware",
            "physical_bindings": deepcopy(bindings),
            "identities": deepcopy(bindings),
            "session_id": session,
            "wire_sha256": wire,
            "wire_bytes": 1,
            "saved_files": {
                "wire": {"sha256": wire, "length_bytes": 1},
                **{
                    key: {"sha256": digest, "length_bytes": request.message_bytes}
                    for key in ("source", "recovered")
                },
            },
            "plan": request.plan().model_dump(),
            "applied_settings": applied,
            "verification": verification,
            "security": {"profile": profile},
            "cleanup": {"confirmed": True},
        }
        rows.append(
            {
                "run_id": run["id"],
                "case_id": case["id"],
                "document": {
                    "child_run_id": identifier,
                    "ordinal": ordinal,
                    "purpose": "known_data",
                    "session_id": session,
                    "wire_sha256": wire,
                    "status": "completed",
                    "verification": deepcopy(verification),
                    "applied_settings": deepcopy(applied),
                    "cleanup_confirmed": True,
                },
            }
        )
        children.append(child)
    return run, case, rows, SavedRadio(children)


@pytest.mark.parametrize(("group", "profile"), [("C1", "none"), ("C2", "aes128_gcm")])
def test_exact_packet_case_archives_keep_seed_order_and_authored_purpose(group, profile):
    run, case, rows, radio = saved_packets(group, profile)
    attachments = dict(case_archives(run, case, rows, radio))
    assert radio.exported == case["run_ids"]
    index = json.loads(attachments["radio-index.json"])
    assert [item["radio_run_id"] for item in index["children"]] == case["run_ids"]
    assert [radio.get(i)["plan"]["spec"]["source_seed"] for i in radio.exported] == [50, 51]
    for ordinal, item in enumerate(index["children"], 1):
        assert (item["ordinal"], item["purpose"], item["status"]) == (
            ordinal,
            "known_data",
            "completed",
        )
        assert item["sha256"] == hashlib.sha256(attachments[item["name"]]).hexdigest()


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ("order", "out of case order"),
        ("case_links", "binding, or ledger"),
        ("purpose", "purpose or requested known-data plan"),
        ("size", "purpose or requested known-data plan"),
        ("seed", "purpose or requested known-data plan"),
        ("message_count_type", "purpose or requested known-data plan"),
        ("security", "purpose or requested known-data plan"),
        ("numbered", "purpose or requested known-data plan"),
        ("resource_refusal", "purpose or requested known-data plan"),
        ("device", "device, boot or connection binding"),
        ("connection", "binding, or ledger"),
        ("received_digest", "source or recovered digest"),
        ("wire_digest", "saved wire digest"),
        ("applied", "applied settings differ"),
        ("session_reused", "distinct known-data sessions"),
    ],
)
def test_saved_packet_case_rejects_changed_or_cross_bound_child(change, reason):
    run, case, rows, radio = saved_packets()
    first, second = map(radio.get, case["run_ids"])
    if change == "order":
        rows.reverse()
    elif change == "case_links":
        case["run_ids"].reverse()
    elif change == "purpose":
        rows[0]["document"]["purpose"] = "responder_stopped"
    elif change == "size":
        first["plan"]["spec"]["message_bytes"] -= 1
    elif change == "seed":
        first["plan"]["spec"]["source_seed"] += 1
    elif change == "message_count_type":
        first["plan"]["spec"]["message_count"] = True
    elif change == "security":
        first["security"]["profile"] = "none"
    elif change == "numbered":
        first["message_id"] = 1
    elif change == "resource_refusal":
        first["resource_refusal"] = {}
    elif change == "device":
        first["identities"]["A"]["device_id"] = "wrong-device"
    elif change == "connection":
        first["physical_bindings"]["A"]["connection_id"] = "wrong-connection"
    elif change == "received_digest":
        first["saved_files"]["recovered"]["sha256"] = "a" * 64
    elif change == "wire_digest":
        first["saved_files"]["wire"]["sha256"] = "b" * 64
    elif change == "applied":
        first["applied_settings"]["A"]["radio"]["tx_power_dbm"] = 2
        rows[0]["document"]["applied_settings"] = deepcopy(first["applied_settings"])
    else:
        second["session_id"] = first["session_id"]
        rows[1]["document"]["session_id"] = first["session_id"]
    with pytest.raises(ValueError, match=reason):
        list(case_archives(run, case, rows, radio))


def test_packet_archive_keeps_terminal_without_wire_and_unlogged_links_unavailable():
    run, case, rows, radio = saved_packets()
    first = radio.get(case["run_ids"][0])
    first.update(
        status="cancelled", saved_files={}, wire_sha256=None, wire_bytes=0, verification=None
    )
    rows[0]["document"].update(status="cancelled", wire_sha256=None, verification=None)
    rows.pop(1)
    attachments = dict(case_archives(run, case, rows, radio))
    assert set(attachments) == {"radio-index.json"} and radio.exported == []
    unavailable, unlogged = json.loads(attachments["radio-index.json"])["children"]
    assert (
        unavailable["status"] == "cancelled"
        and "no retained wire" in unavailable["unavailable_reason"]
    )
    assert "No finalized child record" in unlogged["unavailable_reason"]


def test_packet_archive_retains_bound_failure_and_its_applied_settings():
    run, case, rows, radio = saved_packets()
    first = radio.get(case["run_ids"][0])
    first["applied_settings"]["B"]["radio"]["tx_power_dbm"] = 2
    first.update(status="failed", verification=None)
    first["saved_files"].pop("recovered")
    rows[0]["document"].update(
        status="failed", verification=None, applied_settings=deepcopy(first["applied_settings"])
    )
    attachments = dict(case_archives(run, case, rows, radio))
    item = json.loads(attachments["radio-index.json"])["children"][0]
    assert item["status"] == "failed"
    assert attachments[item["name"]] == first["id"].encode()


def test_packet_archive_rejects_overbound_links_and_keeps_c3_separate(monkeypatch):
    run, case, rows, radio = saved_packets()
    with monkeypatch.context() as patch:
        patch.setattr(procedure_radio_archives, "CASE_ARCHIVE_LIMIT", 1)
        with pytest.raises(ValueError, match="PKT-01 case archive exceeds 64 MiB"):
            list(case_archives(run, case, rows, radio))
    case["run_ids"].append(str(UUID(int=3)))
    with pytest.raises(ValueError, match="Invalid PKT-01 case radio links"):
        list(case_archives(run, case, rows, radio))
    case["group"] = "C3"
    with pytest.raises(ValueError, match="Invalid PKT-01 case workload"):
        list(case_archives(run, case, rows, radio))


def test_exact_time_case_emits_only_bound_children_keeps_unavailable_link():
    run, case, rows, radio = saved_echoes()
    omitted = rows.pop(1)["document"]["child_run_id"]
    attachments = dict(case_archives(run, case, rows, radio))
    assert set(attachments) == {
        "radio-index.json",
        *(f"radio/{identifier}.zip" for identifier in case["run_ids"] if identifier != omitted),
    }
    index = json.loads(attachments["radio-index.json"])
    assert index["case_id"] == case["id"]
    assert [item["radio_run_id"] for item in index["children"]] == case["run_ids"]
    assert [item.get("purpose") for item in index["children"]] == [
        "intact_echo_before",
        None,
        "intact_echo_after",
    ]
    assert index["children"][1]["unavailable_reason"]
    assert omitted not in radio.exported
    for item in (index["children"][0], index["children"][2]):
        assert item["sha256"] == hashlib.sha256(attachments[item["name"]]).hexdigest()


@pytest.mark.parametrize("recovered_after_restart", [False, True])
def test_time_case_does_not_nest_completed_child_without_original_wire_receipt(
    recovered_after_restart,
):
    run, case, rows, radio = saved_echoes()
    identifier = case["run_ids"][0]
    absent = radio.get(identifier)
    if recovered_after_restart:
        absent["status"] = rows[0]["document"]["status"] = "interrupted"
        absent["saved_files"]["wire"]["fingerprint_scope"] = "retained_after_host_restart"
    else:
        absent["saved_files"].pop("wire")
        absent["wire_sha256"] = rows[0]["document"]["wire_sha256"] = None
    attachments = dict(case_archives(run, case, rows, radio))
    unavailable, *healthy = json.loads(attachments["radio-index.json"])["children"]
    assert unavailable == {
        "ordinal": 1,
        "radio_run_id": identifier,
        "purpose": "intact_echo_before",
        "unavailable_reason": (
            "The terminal child has no retained wire archive with an original receipt"
        ),
    }
    assert all(item["name"] in attachments for item in healthy)
    assert radio.exported == case["run_ids"][1:]


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ("other_case", "different procedure or case"),
        ("other_parent", "different procedure or case"),
        ("unlinked", "does not match"),
        ("duplicate", "does not match"),
        ("boot", "binding, or ledger"),
        ("identity", "device, boot or connection binding"),
        ("ledger_hash", "binding, or ledger"),
        ("purpose", "purpose or requested echo plan"),
        ("ordinary_in_timeout_slot", "purpose or requested echo plan"),
        ("saved_wire_hash", "saved wire digest or length"),
        ("zero_wire_length", "saved wire digest or length"),
        ("echo_plan", "purpose or requested echo plan"),
        ("session_reused", "distinct echo sessions"),
    ],
)
def test_mutated_or_cross_bound_time_archive_is_rejected(change, reason):
    run, case, rows, radio = saved_echoes()
    first, second = map(radio.get, case["run_ids"][:2])
    if change == "other_case":
        rows[0]["case_id"] = run["id"]
    elif change == "other_parent":
        rows[0]["run_id"] = case["id"]
    elif change == "unlinked":
        rows[0]["document"]["child_run_id"] = str(UUID(int=30))
    elif change == "duplicate":
        rows.append(rows[0])
    elif change == "boot":
        first["physical_bindings"]["A"]["boot_id"] = "another-boot"
    elif change == "identity":
        first["identities"]["A"]["boot_id"] = "another-boot"
    elif change == "ledger_hash":
        rows[0]["document"]["wire_sha256"] = "f" * 64
    elif change == "purpose":
        rows[0]["document"]["purpose"] = "intact_echo_after"
    elif change == "ordinary_in_timeout_slot":
        second.pop("echo_timeout_control")
    elif change == "saved_wire_hash":
        first["saved_files"]["wire"]["sha256"] = "f" * 64
    elif change == "zero_wire_length":
        first["saved_files"]["wire"]["length_bytes"] = first["wire_bytes"] = 0
    elif change == "echo_plan":
        first["plan"]["spec"]["source_seed"] += 1
    else:
        second["session_id"] = first["session_id"]
        rows[1]["document"]["session_id"] = first["session_id"]
    with pytest.raises(ValueError, match=reason):
        list(case_archives(run, case, rows, radio))


def test_case_archive_bounds_and_original_if02_attachment_shape(monkeypatch):
    run, case, rows, radio = saved_echoes("C1", 100)
    assert len(dict(case_archives(run, case, rows, radio))) == 101
    case["run_ids"].append(str(UUID(int=101)))
    with pytest.raises(ValueError, match="Invalid TIME-01 case radio links"):
        list(case_archives(run, case, rows, radio))
    run, case, rows, radio = saved_echoes()
    case["run_ids"].append(str(UUID(int=101)))
    with pytest.raises(ValueError, match="Invalid TIME-01 case radio links"):
        list(case_archives(run, case, rows, radio))
    case["run_ids"].pop()
    run["mode"] = "numerical"
    with pytest.raises(ValueError, match="Invalid TIME-01 case mode"):
        list(case_archives(run, case, rows, radio))

    run["catalog_id"] = "IF-02"
    attachments = dict(if02_series.case_archives(run, case, rows, radio))
    index = json.loads(attachments["radio-index.json"])
    assert set(index) == {"case_id", "children"}
    assert all(
        set(item) == {"ordinal", "radio_run_id", "name", "sha256"} for item in index["children"]
    )
    monkeypatch.setattr(procedure_radio_archives, "CASE_ARCHIVE_LIMIT", 1)
    with pytest.raises(ValueError, match="IF-02 case archive exceeds 64 MiB"):
        list(case_archives(run, case, rows, radio))


def test_native_cohorts_export_real_echoes_and_reject_corrupt_wire(tmp_path, native_library):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, native_library)
        await pair.connect()
        bridge = asyncio.create_task(pair.bridge())
        try:
            for group in ("C1", "C2"):
                spec = MatrixRequest(
                    catalog_id="TIME-01",
                    groups=[group],
                    directions=["B_TO_A"],
                    repetitions=1,
                    messages_per_case=2,
                )
                plan = compile_matrix(spec)
                chosen = next(
                    case
                    for case in plan["cases"]
                    if group == "C2" or case["security"] == "aes128_gcm"
                )
                selected = [chosen["id"]]
                preview = host.procedures.matrix_preview(spec, host.radio, case_ids=selected)
                started = await host.start_procedure_matrix(
                    spec, case_ids=selected, expected_plan_sha256=preview["sha256"]
                )
                async with asyncio.timeout(30):
                    await host.procedures.task
                run = host.procedures.get(started["id"])
                [case] = run["cases"]
                assert case["assessment"] == "pass" and case["cleanup_verified"]
                assert not run["hardware_validated"]

                def case_files(case, run=run):
                    evidence = host.procedures.all_evidence(run["id"], case_id=case["id"])
                    return case_archives(run, case, evidence, host.radio)

                archive = host.procedures.bundle(run, case["id"], case_artifacts=case_files)
                with ZipFile(io.BytesIO(archive)) as bundle:
                    prefix = f"case-evidence/{case['id']}/"
                    manifest = json.loads(bundle.read("manifest.json"))["sha256"]
                    index = json.loads(bundle.read(prefix + "radio-index.json"))["children"]
                    assert [row["radio_run_id"] for row in index] == case["run_ids"]
                    assert [row["purpose"] for row in index] == (
                        ["matched_echo", "matched_echo"]
                        if group == "C1"
                        else ["intact_echo_before", "responder_stopped", "intact_echo_after"]
                    )
                    for row in index:
                        name = prefix + row["name"]
                        data = bundle.read(name)
                        assert hashlib.sha256(data).hexdigest() == row["sha256"] == manifest[name]
                        with ZipFile(io.BytesIO(data)) as child:
                            saved = json.loads(child.read("run.json"))
                            assert saved["id"] == row["radio_run_id"]
                            assert saved["cleanup"]["confirmed"] and not saved["hardware_qualified"]
                            if row["purpose"] == "responder_stopped":
                                assert not saved["timing"]["samples"]
                                assert saved["timing"]["exclusions"][0]["reason"] == "timeout"
                            hashes = json.loads(child.read("sha256.json"))
                            assert set(hashes) == set(child.namelist()) - {"sha256.json"}
                            assert all(
                                hashlib.sha256(child.read(member)).hexdigest() == digest
                                for member, digest in hashes.items()
                            )
                wire = host.radio.content(case["run_ids"][0], "wire")
                wire.write_bytes(wire.read_bytes() + b"broken")
                with pytest.raises(ValueError, match="Saved radio file failed integrity"):
                    list(case_files(case))
        finally:
            bridge.cancel()
            await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())


def test_native_packet_boundary_case_nests_exact_ordinary_data_children(tmp_path, native_library):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, native_library)
        await pair.connect()
        bridge = asyncio.create_task(pair.bridge())
        try:
            spec = MatrixRequest(
                catalog_id="PKT-01",
                groups=["C1"],
                directions=["A_TO_B"],
                repetitions=1,
                messages_per_case=2,
                subset_sizes=[161],
                rf_security="aes128_gcm",
            )
            preview = host.procedures.matrix_preview(spec, host.radio)
            started = await host.start_procedure_matrix(
                spec, expected_plan_sha256=preview["sha256"]
            )
            async with asyncio.timeout(30):
                await host.procedures.task
            run = host.procedures.get(started["id"])
            [case] = run["cases"]
            assert case["assessment"] == "pass" and case["cleanup_verified"]
            assert not run["hardware_validated"]

            def case_files(case):
                evidence = host.procedures.all_evidence(run["id"], case_id=case["id"])
                return case_archives(run, case, evidence, host.radio)

            archive = host.procedures.bundle(run, case["id"], case_artifacts=case_files)
            with ZipFile(io.BytesIO(archive)) as bundle:
                prefix = f"case-evidence/{case['id']}/"
                manifest = json.loads(bundle.read("manifest.json"))["sha256"]
                items = json.loads(bundle.read(prefix + "radio-index.json"))["children"]
                assert [item["radio_run_id"] for item in items] == case["run_ids"]
                sessions = set()
                for offset, item in enumerate(items):
                    name = prefix + item["name"]
                    data = bundle.read(name)
                    assert item["purpose"] == "known_data" and item["status"] == "completed"
                    assert hashlib.sha256(data).hexdigest() == item["sha256"] == manifest[name]
                    with ZipFile(io.BytesIO(data)) as child:
                        saved = json.loads(child.read("run.json"))
                        assert saved["id"] == item["radio_run_id"]
                        assert saved["physical_bindings"] == run["physical_bindings"]
                        assert saved["cleanup"]["confirmed"] and not saved["hardware_qualified"]
                        assert saved["plan"]["spec"]["source_seed"] == spec.seed + offset
                        expected = known_data(spec.seed + offset, 1, 161)
                        assert child.read(f"{saved['id']}.source.bin") == expected
                        assert child.read(f"{saved['id']}.recovered.bin") == expected
                        hashes = json.loads(child.read("sha256.json"))
                        assert set(hashes) == set(child.namelist()) - {"sha256.json"}
                        assert all(
                            hashlib.sha256(child.read(member)).hexdigest() == digest
                            for member, digest in hashes.items()
                        )
                        sessions.add(saved["session_id"])
                assert len(sessions) == 2
        finally:
            bridge.cancel()
            await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("group", "direction"),
    (("C1", "A_TO_B"), ("C2", "B_TO_A"), ("C3", "A_TO_B"), ("C4", "B_TO_A")),
)
def test_numbered_packet_zip_retains_bound_delivery_and_targeted_faults(
    tmp_path, native_library, group, direction
):
    async def scenario():
        app = create_app(tmp_path)
        async with app.router.lifespan_context(app):
            host = app.state.host
            pair = Pair(host, native_library, lab=True)
            await pair.connect()
            bridge = asyncio.create_task(pair.bridge())
            try:
                async with AsyncClient(
                    transport=ASGITransport(app=app), base_url="http://127.0.0.1"
                ) as api:
                    request = {
                        "catalog_id": "PKT-02", "groups": [group], "directions": [direction],
                        "messages_per_case": 10, "repetitions": 1,
                    }
                    preview = await api.post("/api/procedures/matrix/preview", json=request)
                    assert preview.status_code == 200, preview.text
                    [case] = [
                        row for row in preview.json()["cases"]
                        if row["fragment_payload_bytes"] == 160
                    ]
                    request["case_ids"] = [case["id"]]
                    preview = await api.post("/api/procedures/matrix/preview", json=request)
                    started = await api.post(
                        "/api/procedures/matrix", json=request,
                        params={"expected_plan_sha256": preview.json()["sha256"]},
                    )
                    assert started.status_code == 202, started.text
                    async with asyncio.timeout(85):
                        await host.procedures.task
                    run_id = started.json()["id"]
                    report = await api.get(f"/api/procedures/runs/{run_id}")
                    [saved] = report.json()["cases"]
                    assert saved["assessment"] == "pass" and saved["cleanup_verified"]
                    idle = saved["measurements"]["idle_memory"]
                    assert idle["tracked_resources_restored"]
                    assert set(idle["roles"]) == {"A", "B"}
                    assert all(row["status"] == "observed" for row in idle["roles"].values())
                    members = saved["measurements"]["fragment_members"]
                    assert [row["message_id"] for row in members] == list(range(1, 11))
                    if group == "C2":
                        deadline = saved["measurements"]["packet_deadline"]
                        assert deadline["assessment"] == "verified"
                        assert deadline["failure_reports"]["missing_indexes"] == [4]
                        assert (
                            deadline["timer"]["minimum_failure_report_us"]
                            <= deadline["failure_reports"]["failed_report_us"]
                            <= deadline["cessation"]["idle_confirmed_by_us"]
                        )
                        assert members[2]["arrival_order"] == list(range(8))
                        assert members[2]["missing_indexes"] == [4]
                        assert members[3]["accepted_indexes"] == list(range(8))
                    elif group == "C3":
                        assert members[2]["controlled_fault"] == "exact_duplicate"
                        assert members[2]["arrival_order"] == [0, 1, 1, 2, 3, 4, 5, 6, 7]
                        assert members[2]["accepted_indexes"] == list(range(8))
                    elif group == "C4":
                        assert members[2]["controlled_fault"] == "reversed_block"
                        assert members[2]["arrival_order"] == [0, 1, 5, 4, 3, 2, 6, 7]
                        assert members[2]["accepted_indexes"] == members[2]["arrival_order"]
                    else:
                        assert all(row["accepted_indexes"] == list(range(8)) for row in members)
                    assert report.json()["hardware_validated"] is False
                    reply = await api.get(
                        f"/api/procedures/runs/{run_id}/export/zip",
                        params={"case_id": case["id"]},
                    )
                    assert reply.status_code == 200, reply.text
                    with ZipFile(io.BytesIO(reply.content)) as bundle:
                        prefix = f"case-evidence/{case['id']}/"
                        manifest = json.loads(bundle.read("manifest.json"))["sha256"]
                        index = json.loads(bundle.read(prefix + "radio-index.json"))["children"]
                        assert [row["message_id"] for row in index] == list(range(1, 11))
                        assert [row["radio_run_id"] for row in index] == saved["run_ids"]
                        assert len({row["session_id"] for row in index}) == 1
                        assert len({row["wire_run_id"] for row in index}) == 1
                        for item in index:
                            name = prefix + item["name"]
                            raw = bundle.read(name)
                            checksum = hashlib.sha256(raw).hexdigest()
                            assert checksum == manifest[name] == item["sha256"]
                            with ZipFile(io.BytesIO(raw)) as child:
                                record = json.loads(child.read("run.json"))
                                identifier = record["id"]
                                expected = known_data(743, item["message_id"], 1200)
                                assert child.read(f"{identifier}.source.bin") == expected
                                if group == "C2" and item["message_id"] == 3:
                                    assert item["purpose"] == "targeted_fault"
                                    assert record["missing_evidence"]["missing_indexes"] == [4]
                                    assert f"{identifier}.recovered.bin" not in child.namelist()
                                else:
                                    targeted = group in ("C3", "C4") and item["message_id"] == 3
                                    purpose = "targeted_fault" if targeted else "intact"
                                    assert item["purpose"] == purpose
                                    assert child.read(f"{identifier}.recovered.bin") == expected
            finally:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)

    asyncio.run(scenario())


def test_sec01_selected_archive_binds_numbered_children_and_public_vectors(
    tmp_path, native_library, monkeypatch
):
    async def scenario():
        host = Host(tmp_path)
        pair = Pair(host, native_library)
        bridge = None
        try:
            await pair.connect()
            bridge = asyncio.create_task(pair.bridge())
            request = MatrixRequest(
                catalog_id="SEC-01",
                groups=["C1"],
                subset_sizes=[64],
                directions=["A_TO_B"],
                repetitions=1,
                messages_per_case=2,
            )
            launched = await host.start_procedure_matrix(request)
            async with asyncio.timeout(30):
                await host.procedures.task
            run = host.procedures.get(launched["id"])
            assert run["status"] == "completed" and run["assessment"] == "pass", run
            case = next(row for row in run["cases"] if row["security"] == "aes128_gcm")
            attachments = dict(content_series.case_exports(run, case, host))
            index = json.loads(attachments["protection-index.json"])
            assert index["case_id"] == case["id"]
            assert {row["role"] for row in index["public_vectors"]} == {"A", "B"}
            for row in index["public_vectors"]:
                raw = attachments[row["name"]]
                assert hashlib.sha256(raw).hexdigest() == row["sha256"]
                receipt = json.loads(raw)["receipt"]
                assert receipt["verified"] and receipt["vector"]["payload_bytes"] == 64
                assert receipt["binding"] == run["physical_bindings"][row["role"]]
            assert [row["radio_run_id"] for row in index["children"]] == case["run_ids"]
            for ordinal, row in enumerate(index["children"], 1):
                archive = attachments[row["name"]]
                assert hashlib.sha256(archive).hexdigest() == row["sha256"]
                with ZipFile(io.BytesIO(archive)) as child:
                    manifest = json.loads(child.read("sha256.json"))
                    assert all(
                        hashlib.sha256(child.read(name)).hexdigest() == digest
                        for name, digest in manifest.items()
                    )
                    record = json.loads(child.read("run.json"))
                    assert record["message_id"] == ordinal
                    assert record["session_id"] == case["measurements"]["session_id"]
                    trace = child.read(f"{record['id']}.ndjson")
                    assert b'"tx_key_hex":' not in trace and b'"rx_key_hex":' not in trace

            choose = case["run_ids"][1]
            get_radio = host.radio.get

            def mismatched(identifier):
                record = get_radio(identifier)
                if identifier == choose:
                    record["wire_run_id"] = str(UUID(int=12345))
                return record

            monkeypatch.setattr(host.radio, "get", mismatched)
            rejected = dict(content_series.case_exports(run, case, host))
            index = json.loads(rejected["protection-index.json"])
            assert "unavailable_reason" in index["children"][1]
            assert f"radio/{choose}.zip" not in rejected
        finally:
            if bridge:
                bridge.cancel()
                await asyncio.gather(bridge, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())
