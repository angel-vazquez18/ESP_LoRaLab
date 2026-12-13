"""Production matrix dispatch and immutable custody with two isolated native serial fixtures."""

import asyncio
import hashlib
import json
import sqlite3
from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_time02_live_adapter import fixture_id, fixture_radio_retirement, pair
from test_time02_live_adapter import native_library as native_library
from test_time02_live_adapter import ports as ports
from test_time02_verified_archive import _advance, _frame, _voice
from time02_scope import restore_time02_scope as restore_time02_scope

from lora_testbed import time02_supervisor as supervisor
from lora_testbed.integration_matrices import MatrixRequest, compile_matrix
from lora_testbed.procedure_runs import ProcedureService
from lora_testbed.storage import Store

WIRING = b"isolated fixture wiring review"
CHILD = fixture_id(22, False)
OBSERVER = fixture_id(23, False)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def mount(capture, case, sources, work):
    peer = json.dumps(
        {role: n.serial.setup_trace for role, n in capture.adapter.nodes.items()}
    ).encode()
    review = supervisor.BenchReview(
        case_sha256=supervisor.case_sha256(case),
        preparation_sha256=supervisor.preparation_sha256(capture),
        board_wiring_sha256=sha(WIRING),
        peer_ownership_sha256=sha(peer),
        instrument_sha256=sha(capture.instrument),
    )
    return supervisor.Time02Supervisor(
        capture,
        review=review,
        board_wiring=WIRING,
        peer_ownership=peer,
        read_observer=lambda child, obs: sources[(child, obs)],
        work=work,
    )


def setup(store, nodes, capture):
    service = ProcedureService(store, nodes)
    host = SimpleNamespace(
        adapter=capture.adapter,
        radio=SimpleNamespace(nodes=nodes),
        voice=None,
        campaign_plans=None,
        physical_campaigns=None,
    )
    spec = MatrixRequest(catalog_id="TIME-02", groups=["C1"], directions=["A_TO_B"], repetitions=1)
    return service, host, spec, compile_matrix(spec)["cases"][0]


def test_native_mounted_matrix_capture_and_reopened_local_observer_custody(
    native_library, ports, monkeypatch, tmp_path
):
    async def scenario():
        async with pair(native_library, ports, monkeypatch, protected=True) as (
            capture,
            pulse,
            _,
            nodes,
        ):
            store = Store(tmp_path)
            service, host, spec, case = setup(store, nodes, capture)
            sources, observed = {}, {}
            accepted = []
            try:
                stock = service.matrix_preview(spec, host.radio)
                assert stock["ready_case_count"] == 0
                with pytest.raises(ValueError, match="No selected"):
                    await service.start_matrix(spec, host)
                assert not any(
                    n.startswith("clock.") for node in nodes.values() for n in node.serial.history
                )

                async def work(observe):
                    with pytest.raises(RuntimeError, match="during a procedure"):
                        service.matrices.mount_time02(None)
                    accepted.append(observe)
                    pulse["enabled"] = False
                    bound = capture._active_uptime()
                    _advance(nodes, 2000)
                    await capture._refresh()
                    frame = _frame(capture, "A", bound["A"] + 100, bound["B"] + 200, "retained")
                    for key, kind, obs in (
                        (OBSERVER, "voice", _voice(frame)),
                        ("rf-frame", "rf", frame),
                        ("excluded", "rf", frame | {"tx_command_us": bound["A"] + 100_000_000}),
                    ):
                        sources[(CHILD, key)] = {
                            "child_id": CHILD,
                            "observer_id": key,
                            "context": capture.context,
                            "bindings": capture.bindings,
                            "kind": kind,
                            "observation": obs,
                        }
                        observed[key] = await observe(CHILD, key)

                trusted = mount(capture, case, sources, work)
                service.matrices.mount_time02(trusted)
                preview = service.matrix_preview(spec, host.radio)
                assert preview["ready_case_count"] == 1, preview["cases"][0]["blockers"]
                launched = await service.start_matrix(spec, host, preview["sha256"])
                await service.task
                finished = service.get(launched["id"])
                assert finished["status"] == "completed", finished["reason"]
                assert finished["assessment"] == "inconclusive"
                assert finished["full_procedure_passed"] is False
                assert finished["cases"][0]["status"] == "completed"
                (evidence,) = service.evidence(launched["id"])
                capture_record = evidence["document"]["time02_acquisition"]
                assert finished["cases"][0]["measurements"]["time02_capture"] == capture_record
                assert capture_record["live_observations"] == {
                    "total": 3,
                    "valid": 2,
                    "excluded": 1,
                }
                assert capture_record["state"] == "verified"
                assert capture_record["bindings"] == capture.bindings
                assert capture_record["review"] == trusted.review.model_dump()
                assert all(capture_record["cleanup"][r]["evidence_complete"] for r in "AB")
                assert observed[OBSERVER]["valid"] and observed["rf-frame"]["valid"]
                assert not observed["excluded"]["valid"] and observed["excluded"]["reason"]
                with pytest.raises(ValueError, match="outside_supervised_work"):
                    await accepted[0](CHILD, OBSERVER)
            finally:
                store.close()

            with sqlite3.connect(tmp_path / "testbed.sqlite3") as db:
                voice = deepcopy(sources[(CHILD, OBSERVER)]["observation"])
                for phase in ("capture_start", "playback_completion"):
                    del voice[phase]["clock"]["capture_id"]
                args = dict(
                    child_id=CHILD,
                    observer_id=OBSERVER,
                    kind="voice",
                    observation=voice,
                    context=capture.context,
                    bindings=capture.bindings,
                )
                projected = supervisor.project_stored_observation(db, **args)
                custody = projected.pop("custody")
                assert projected == observed[OBSERVER]
                assert custody["archive_sha256"] == capture_record["archive_sha256"]
                assert custody["companion_sha256"] == capture_record["companion_sha256"]
                assert custody["instrument_evidence_sha256"] == sha(capture.instrument)
                assert custody["capture_ids"] == {r: capture._identity(r).capture_id for r in "AB"}
                for key in ("rf-frame", "excluded"):
                    rf = supervisor.project_stored_observation(
                        db,
                        **(
                            args
                            | {
                                "observer_id": key,
                                "kind": "rf",
                                "observation": sources[(CHILD, key)]["observation"],
                            }
                        ),
                    )
                    assert rf.pop("custody")["observer_id"] == key and rf == observed[key]
                corrupt = deepcopy(voice)
                corrupt["playback_completion"]["local_us"] += 1
                foreign_clock = deepcopy(voice)
                foreign_clock["capture_start"]["clock"]["capture_id"] = fixture_id(77, False)
                for changes in (
                    {"child_id": fixture_id(24, False)},
                    {"observer_id": "unknown"},
                    {"kind": "rf"},
                    {"observation": corrupt},
                    {"observation": foreign_clock},
                    {
                        "context": capture.context.model_copy(
                            update={"configuration_sha256": "9" * 64}
                        )
                    },
                    {"bindings": {**capture.bindings, "B": capture.bindings["A"]}},
                ):
                    with pytest.raises(ValueError):
                        supervisor.project_stored_observation(db, **(args | changes))
                db.execute("UPDATE time02_supervised_captures SET companion=x'00'")
                with pytest.raises(ValueError, match="companion_digest_mismatch"):
                    supervisor.project_stored_observation(db, **args)

    asyncio.run(scenario())


@pytest.mark.parametrize("playback_after_retirement", [True, False])
def test_voice04_supervisor_binds_post_radio_observation_to_owned_parent(
    native_library, ports, monkeypatch, tmp_path, playback_after_retirement
):
    async def scenario():
        async with pair(native_library, ports, monkeypatch, protected=True) as (
            capture,
            pulse,
            _,
            nodes,
        ):
            store = Store(tmp_path)
            try:
                radio = dict(nodes["A"].health.radio)
                radio.pop("ldro_enabled")
                case = {
                    "id": "fixture-microphone",
                    "driver": "voice04_microphone",
                    "source": "microphone",
                    "direction": "A_TO_B",
                    "sample_count": 24_000,
                    "message_bytes": 1_200,
                    "plan_sha256": "ab" * 32,
                    "requested_settings": radio,
                    "requested_link": nodes["A"].health.link,
                }
                run = {
                    "id": OBSERVER,
                    "catalog_id": "VOICE-04",
                    "mode": "hardware",
                    "physical_bindings": capture.bindings,
                    "cases": [case],
                }
                entries, sources = [], {}
                ledger = SimpleNamespace(db=store.db, append=lambda *args: entries.append(args))
                child = capture.context.run_id

                async def work(observe):
                    pulse["enabled"] = False
                    start = capture._active_uptime()["A"] + 100
                    _advance(nodes, 2_000)
                    await capture._refresh()
                    proof = await capture.retire_protected_radio(
                        lambda: fixture_radio_retirement(capture)
                    )
                    readback = proof["roles"]["B"]["clock_lookup_uptime_us"]
                    _advance(nodes, 2_000)
                    obs = _voice(_frame(capture, "A", start, readback + 100, OBSERVER))
                    if not playback_after_retirement:
                        obs["playback_completion"]["local_us"] = readback
                    sources[child, OBSERVER] = {
                        "child_id": child,
                        "observer_id": OBSERVER,
                        "context": capture.context,
                        "bindings": capture.bindings,
                        "kind": "voice",
                        "observation": obs,
                    }
                    await observe(child, OBSERVER)

                trusted = mount(capture, case, sources, work)
                args = (ledger, run, case, capture.adapter)
                options = {"finalize_case": False, "voice04_continuous": True}
                if playback_after_retirement:
                    archive = await trusted.execute(*args, **options)
                    obs = sources[child, OBSERVER]["observation"]
                    assert archive.project_voice(OBSERVER, obs)["valid"]
                else:
                    with pytest.raises(ValueError, match="voice04_observation_outside"):
                        await trusted.execute(*args, **options)
                receipt = case["measurements"]["time02_capture"]
                assert entries == [(run["id"], case["id"], {"time02_acquisition": receipt})]
                assert receipt["protected_radio_retirement"] == capture.radio_retirement
                assert receipt["state"] == ("verified" if playback_after_retirement else "partial")
                assert all(receipt["cleanup"][role]["evidence_complete"] for role in "AB")
                assert receipt["live_observations"]["total"] == int(playback_after_retirement)
                if playback_after_retirement:
                    replay_args = {
                        "child_id": child,
                        "observer_id": OBSERVER,
                        "kind": "voice",
                        "observation": obs,
                        "context": capture.context,
                        "bindings": capture.bindings,
                    }
                    replay = supervisor.project_stored_observation(
                        store.db, **replay_args, voice04_receipt=receipt
                    )
                    assert replay["valid"]
                    assert (
                        replay["custody"]["protected_radio_retirement"]
                        == receipt["protected_radio_retirement"]
                    )
                    for pin in (
                        {},
                        {"voice04_receipt": None},
                        {"voice04_receipt": receipt | {"snapshot_sha256": "00" * 32}},
                    ):
                        with pytest.raises(ValueError, match="voice04_retirement_custody_mismatch"):
                            supervisor.project_stored_observation(store.db, **replay_args, **pin)
            finally:
                store.close()

    asyncio.run(scenario())


def test_native_admission_rechecks_exact_review_before_wire_and_work(
    native_library, ports, monkeypatch, tmp_path
):
    async def scenario():
        async with pair(native_library, ports, monkeypatch, protected=True) as (
            capture,
            _,
            _,
            nodes,
        ):
            store = Store(tmp_path)
            service, host, spec, case = setup(store, nodes, capture)
            try:

                async def no_work(_):
                    pytest.fail("unadmitted workload executed")

                trusted = mount(capture, case, {}, no_work)
                with pytest.raises(TypeError):
                    service.matrices.mount_time02(trusted.review.model_dump())
                with pytest.raises(ValueError):
                    MatrixRequest.model_validate({**spec.model_dump(), "time02_supervisor": {}})
                service.matrices.mount_time02(trusted)
                assert service.matrix_preview(spec, host.radio)["ready_case_count"] == 1
                for attr in ("board_wiring", "peer_ownership"):
                    with monkeypatch.context() as change:
                        change.setattr(trusted, attr, b"changed")
                        assert service.matrix_preview(spec, host.radio)["ready_case_count"] == 0
                        with pytest.raises(ValueError, match="No selected"):
                            await service.start_matrix(spec, host)
                with monkeypatch.context() as change:
                    changed = json.loads(trusted.peer_ownership)
                    changed["B"][0]["record"]["peer_boot_id"] = capture.bindings["B"]["boot_id"]
                    blob = json.dumps(changed).encode()
                    change.setattr(trusted, "peer_ownership", blob)
                    change.setattr(trusted.review, "peer_ownership_sha256", sha(blob))
                    assert service.matrix_preview(spec, host.radio)["ready_case_count"] == 0
                with monkeypatch.context() as change:
                    change.setattr(nodes["B"].health, "security_ready", False)
                    assert service.matrix_preview(spec, host.radio)["ready_case_count"] == 0
                with monkeypatch.context() as change:
                    change.setitem(nodes["A"].health.radio, "tx_power_dbm", 10)
                    assert service.matrix_preview(spec, host.radio)["ready_case_count"] == 0
                with monkeypatch.context() as change:
                    change.setattr(capture, "instrument", b"changed")
                    assert service.matrix_preview(spec, host.radio)["ready_case_count"] == 0
                with monkeypatch.context() as change:
                    change.setattr(nodes["B"], "client_id", fixture_id(99, False))
                    assert service.matrix_preview(spec, host.radio)["ready_case_count"] == 0
                for selected in (
                    case | {"direction": "B_TO_A"},
                    case | {"source_seed": 0},
                    case | {"group": "C4"},
                ):
                    with pytest.raises(ValueError):
                        trusted.check_preparation(selected, capture.bindings)
                stale = {
                    **capture.bindings,
                    "A": dict(capture.bindings["A"], connection_id=fixture_id(99, False)),
                }
                with pytest.raises(ValueError):
                    trusted.check_preparation(case, stale)
                assert not any(
                    n.startswith("clock.") for node in nodes.values() for n in node.serial.history
                )
            finally:
                store.close()

    asyncio.run(scenario())


def test_native_cancel_retains_partial_evidence_and_denies_reopen(
    native_library, ports, monkeypatch, tmp_path
):
    async def scenario():
        async with pair(native_library, ports, monkeypatch, protected=True) as (
            capture,
            pulse,
            _,
            nodes,
        ):
            store = Store(tmp_path)
            service, host, spec, case = setup(store, nodes, capture)
            entered = asyncio.Event()
            try:

                async def work(_):
                    pulse["enabled"] = False
                    entered.set()
                    await asyncio.Event().wait()

                service.matrices.mount_time02(mount(capture, case, {}, work))
                launched = await service.start_matrix(spec, host)
                await asyncio.wait_for(entered.wait(), 5)
                service.task.cancel()
                await service.task
                assert service.get(launched["id"])["status"] == "cancelled"
                (row,) = service.evidence(launched["id"])
                document = row["document"]["time02_acquisition"]
                (saved_case,) = service.get(launched["id"])["cases"]
                assert saved_case["measurements"]["time02_capture"] == document
                assert document["state"] == "partial"
                assert document["failure"]["reason"] == "acquisition_cancelled"
                assert document["archive_sha256"] and document["companion_sha256"] is None
                (
                    raw,
                    snapshot,
                ) = store.db.execute(
                    "SELECT raw, snapshot FROM time02_supervised_captures"
                ).fetchone()
                assert sha(raw) == document["archive_sha256"]
                assert json.loads(snapshot)["acquisition"]["raw_capture"]["a"]["edges"]
                with pytest.raises(ValueError, match="missing_verified"):
                    supervisor.project_stored_observation(
                        store.db,
                        child_id=CHILD,
                        observer_id=OBSERVER,
                        kind="voice",
                        observation={},
                        bindings=capture.bindings,
                        context=capture.context,
                    )
            finally:
                store.close()

    asyncio.run(scenario())


def test_native_unconfirmed_fence_blocks_same_boot_after_reopened_store(
    native_library, ports, monkeypatch, tmp_path
):
    async def scenario():
        async with pair(native_library, ports, monkeypatch, protected=True) as (c, pulse, _, nodes):
            store = Store(tmp_path)
            service, host, spec, case = setup(store, nodes, c)
            try:

                async def work(_):
                    pulse["enabled"] = False
                    ports["A"].fence_failure(1)

                service.matrices.mount_time02(mount(c, case, {}, work))
                launched = await service.start_matrix(spec, host)
                await service.task
                row = service.get(launched["id"])
                assert row["status"] == "failed" and row["reason"] == "clock_cleanup_unconfirmed"
                receipt = row["cases"][0]["measurements"]["time02_capture"]
                assert (
                    receipt["state"] == "partial" and receipt["cleanup"]["A"]["confirmed"] is False
                )
                assert receipt["cleanup"]["B"]["evidence_complete"]
                fenced = dict(
                    store.db.execute("SELECT boot_id, fenced FROM time02_supervised_epochs")
                )
                assert fenced == {c.bindings["A"]["boot_id"]: 0, c.bindings["B"]["boot_id"]: 1}
            finally:
                ports["A"].fence_failure(0)
                store.close()
        async with pair(native_library, ports, monkeypatch, protected=True, fresh=True) as (
            c,
            _,
            _,
            nodes,
        ):
            store = Store(tmp_path)
            service, host, spec, case = setup(store, nodes, c)
            try:
                service.matrices.mount_time02(mount(c, case, {}, work))
                preview = service.matrix_preview(spec, host.radio)
                assert preview["ready_case_count"] == 0
                assert any("fence unconfirmed" in b for b in preview["cases"][0]["blockers"])
                with pytest.raises(ValueError, match="No selected"):
                    await service.start_matrix(spec, host)
                assert not any(
                    n.startswith("clock.") for node in nodes.values() for n in node.serial.history
                )
            finally:
                store.close()

    asyncio.run(scenario())


def test_native_loaded_case_rejects_opaque_load_hash_without_an_authenticated_overlap(
    native_library, ports, monkeypatch, tmp_path
):
    async def scenario():
        async with pair(native_library, ports, monkeypatch, protected=True) as (c, _, _, nodes):
            store = Store(tmp_path)
            service, host, _, _ = setup(store, nodes, c)
            try:
                load = {"kind": "audio", "profile_id": "isolated", "profile_sha256": "a" * 64}
                spec = MatrixRequest(
                    catalog_id="TIME-02",
                    groups=["C2"],
                    directions=["A_TO_B"],
                    repetitions=1,
                    time02_load_condition=load,
                )
                (case,) = compile_matrix(spec)["cases"]

                async def work(_):
                    pytest.fail("preview must not run work")

                trusted = mount(c, case, {}, work)
                service.matrices.mount_time02(trusted)
                assert service.matrix_preview(spec, host.radio)["ready_case_count"] == 0
                trusted.applied_load = b"isolated fixture load receipt"
                trusted.review.applied_load_sha256 = sha(trusted.applied_load)
                refused = service.matrix_preview(spec, host.radio)
                assert refused["ready_case_count"] == 0
                assert any("active load" in b for b in refused["cases"][0]["blockers"])
                with pytest.raises(ValueError, match="No selected"):
                    await service.start_matrix(spec, host)

                different = spec.model_copy(update={"seed": spec.seed + 1})
                assert service.matrix_preview(different, host.radio)["ready_case_count"] == 0
                single = spec.model_copy(update={"roles": ["A"]})
                assert service.matrix_preview(single, host.radio)["ready_case_count"] == 0
                assert not any(
                    n.startswith("clock.") for node in nodes.values() for n in node.serial.history
                )
            finally:
                store.close()

    asyncio.run(scenario())


def test_native_changed_protection_during_work_fences_both_nodes(
    native_library, ports, monkeypatch, tmp_path
):
    async def scenario():
        async with pair(native_library, ports, monkeypatch, protected=True) as (c, pulse, _, nodes):
            store = Store(tmp_path)
            service, host, spec, case = setup(store, nodes, c)
            try:

                async def work(_):
                    pulse["enabled"] = False
                    nodes["B"].health.security_ready = False
                    await asyncio.Event().wait()

                service.matrices.mount_time02(mount(c, case, {}, work))
                launched = await service.start_matrix(spec, host)
                await asyncio.wait_for(service.task, 5)
                row = service.get(launched["id"])
                assert (
                    row["status"] == "failed"
                    and row["reason"] == "reviewed_protected_workload_changed"
                )
                receipt = row["cases"][0]["measurements"]["time02_capture"]
                assert receipt["state"] == "partial" and receipt["companion_sha256"] is None
                assert all(receipt["cleanup"][r]["confirmed"] for r in "AB")
            finally:
                store.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("fault", [None, "foreign_owner", "different_command", "error_reply"])
def test_native_successful_install_ack_custody_and_partial_replacements(
    native_library, ports, monkeypatch, tmp_path, fault
):
    async def scenario():
        async with pair(native_library, ports, monkeypatch, protected=True) as (c, pulse, _, nodes):
            store = Store(tmp_path)
            service, host, spec, case = setup(store, nodes, c)
            original = c.adapter.request
            actual = []
            injected = False

            async def inspect(binding, name, args=None, **opts):
                nonlocal injected
                if name != "clock.install":
                    return await original(binding, name, args, **opts)
                callback = opts["on_record"]
                cmd = None
                change = fault and binding["role"] == "B" and args["pulse_index"] > 31

                def trace(item):
                    nonlocal cmd, injected
                    value = item["record"]
                    if item["direction"] == "host_to_node":
                        cmd = value
                        if change and fault == "foreign_owner":
                            item = item | {"record": value | {"client_id": fixture_id(99, False)}}
                            injected = True
                    else:
                        if change and fault == "different_command":
                            item = item | {"record": value | {"command_id": fixture_id(99, False)}}
                            injected = True
                        if change and fault == "error_reply":
                            item = item | {
                                "record": value
                                | {
                                    "ok": False,
                                    "result": None,
                                    "error": {
                                        "code": "NOT_OWNER",
                                        "message": "isolated fixture",
                                        "field": None,
                                    },
                                }
                            }
                            injected = True
                        if not change:
                            actual.append(
                                (
                                    binding["role"],
                                    cmd["command_id"],
                                    cmd["command_seq"],
                                    args["pulse_index"],
                                    value["uptime_us"],
                                    sha(supervisor._canonical(value)),
                                )
                            )
                    callback(item)

                return await original(binding, name, args, **(opts | {"on_record": trace}))

            monkeypatch.setattr(c.adapter, "request", inspect)
            try:

                async def work(_):
                    pulse["batch"] = 1
                    await c._refresh()
                    pulse["enabled"] = False

                service.matrices.mount_time02(mount(c, case, {}, work))
                launched = await service.start_matrix(spec, host)
                await service.task
                row = service.get(launched["id"])
                measurement = row["cases"][0]["measurements"]["time02_capture"]
                assert row["status"] == ("failed" if fault else "completed"), row["reason"]
                assert measurement["state"] == ("partial" if fault else "verified")
                assert injected is bool(fault)
                args = {"expected_sha256": measurement["install_acknowledgements_sha256"]}
                epoch = c.capture.calibration_id
                evidence = supervisor.load_install_acknowledgements(store.db, epoch, **args)
                assert evidence["context"] == c.context.model_dump()
                assert evidence["bindings"] == c.bindings
                assert evidence["capture_ids"] == {r: c._identity(r).capture_id for r in "AB"}
                assert evidence["acquisition_sha256"] == measurement["archive_sha256"]
                assert evidence["config_revisions"] == dict.fromkeys("AB", 1)
                records = evidence["acknowledgements"]
                assert len(records) >= 3
                assert [
                    (
                        a["role"],
                        a["command_id"],
                        a["command_seq"],
                        a["mapping"]["pulse_index"],
                        a["reply_uptime_us"],
                        a["normalized_reply_sha256"],
                    )
                    for a in records
                ] == actual
                for a in records:
                    assert (
                        a["reported_firmware"]["firmware_build_id"]
                        == nodes[a["role"]].identity.firmware_build_id
                    )
                    assert (
                        a["reported_firmware"]["board_manifest_hash"]
                        == nodes[a["role"]].identity.board_manifest_hash
                    )
                    assert a["report"]["state"] == "mapped"
                if fault:
                    # A's last replacement really succeeded, but B cannot attest that pair.
                    assert (
                        records[-1]["role"] == "A"
                        and records[-1]["paired_lookup_uptime_us"] is None
                    )
                else:
                    assert all(
                        a["reply_uptime_us"]
                        <= a["paired_lookup_uptime_us"]["verified"]
                        <= a["paired_lookup_uptime_us"]["post_verification"]
                        for a in records
                    )
                packed = json.dumps(evidence)
                assert all(
                    key not in packed
                    for key in (
                        "client_id",
                        "owner_id",
                        "tx_key_hex",
                        "rx_key_hex",
                        "activation_us",
                    )
                )
                with pytest.raises(ValueError, match="digest_mismatch"):
                    supervisor.load_install_acknowledgements(
                        store.db, epoch, expected_sha256="b" * 64
                    )
                store.db.execute("UPDATE time02_install_acknowledgements SET receipt='not bytes'")
                with pytest.raises(ValueError, match="digest_mismatch"):
                    supervisor.load_install_acknowledgements(store.db, epoch, **args)
                store.db.rollback()
                store.db.execute("UPDATE time02_supervised_captures SET raw=x'00'")
                with pytest.raises(ValueError, match="original_mismatch"):
                    supervisor.load_install_acknowledgements(store.db, epoch, **args)
                store.db.rollback()
            finally:
                store.close()

    asyncio.run(scenario())
