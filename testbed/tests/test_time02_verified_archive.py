"""Detached TIME-02 verification uses only independently retained observer custody."""

import asyncio
import hashlib
import json
from copy import deepcopy
from fractions import Fraction
from math import ceil

import pytest
from test_time02_live_adapter import fixture_id, pair
from test_time02_live_adapter import native_library as native_library
from test_time02_live_adapter import ports as ports

from lora_testbed import time02_acquisition as legacy
from lora_testbed.clock_analysis import Observation
from lora_testbed.time02_live_adapter import ClockAcquisitionError
from lora_testbed.time02_verified_archive import (
    VerifiedArchiveCustody,
    make_observer_receipt,
    open_verified_archive,
)


def _digest(raw):
    return hashlib.sha256(raw).hexdigest()


def _custody(raw, companion, observed):
    return VerifiedArchiveCustody(
        acquisition_sha256=_digest(raw), companion_sha256=_digest(companion), observers=observed
    )


def _frame(active, sender, tx, rx, frame_id):
    receiver = "B" if sender == "A" else "A"
    return {
        "frame_id": frame_id,
        "sender_role": sender,
        "sender_clock": active._identity(sender).model_dump(),
        "receiver_clock": active._identity(receiver).model_dump(),
        "tx_command_us": tx,
        "rx_done_us": rx,
        "application_accept_us": rx + 50,
    }


def _voice(frame):
    return {
        "clip_id": frame["frame_id"],
        "sender_role": frame["sender_role"],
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
            "local_us": frame["rx_done_us"] + 300,
        },
    }


def _advance(nodes, delta):
    for node in nodes.values():
        with node.serial.lock:
            node.serial.core.time += delta


def _repack_companion(payload):
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()


def test_native_stopped_archive_only_projects_exact_supervised_observations(
    native_library, ports, monkeypatch
):
    async def scenario():
        async with pair(native_library, ports, monkeypatch) as (capture, pulse, _, nodes):
            observed, saved = {}, {}
            request = capture.adapter.request

            async def slow_stop(binding, name, *args, **kwargs):
                if name == "clock.stop":
                    node = nodes[binding["role"]]
                    with node.serial.lock:
                        node.serial.core.time += 3_000
                return await request(binding, name, *args, **kwargs)

            monkeypatch.setattr(capture.adapter, "request", slow_stop)

            async def work(active):
                pulse["enabled"] = False
                bound = dict(active._active_uptime())
                _advance(nodes, 2_000)
                await active._refresh()
                for sender, receiver in (("A", "B"), ("B", "A")):
                    frame = _frame(
                        active,
                        sender,
                        bound[sender] + 100,
                        bound[receiver] + 200,
                        f"frame-{sender}",
                    )
                    for kind, obs, project in (
                        ("rf", frame, active.project_frame),
                        ("voice", _voice(frame), active.project_voice),
                    ):
                        observer = f"native-{kind}:{sender}"
                        observed[observer] = make_observer_receipt(kind, active.context, obs)
                        result = await project(obs, observer_id=observer)
                        assert result["valid"], result
                        saved[observer] = (kind, obs, result)
                loose = _frame(active, "A", bound["A"] + 100, bound["B"] + 200, "without-custody")
                assert (await active.project_frame(loose))["valid"]
                with pytest.raises(ClockAcquisitionError, match="duplicate_supervised_observer"):
                    await active.project_frame(loose, observer_id="native-rf:A")

            with pytest.raises(ClockAcquisitionError, match="requires_completed_active_capture"):
                capture.verified_archive()
            legacy_bytes = await capture.run(work)
            raw, companion = capture.verified_archive()
            assert raw == legacy_bytes == capture.archive()
            data = legacy._open(raw, _digest(raw))
            assert len(data.observations) == 5
            evidence = json.loads(companion)
            assert set(evidence["observers"]) == set(observed)
            for role in "AB":
                assert (
                    evidence["active_uptime_us"][role]
                    == evidence["active_observations"][role]["clock_reply_uptime_us"]
                )
                assert evidence["active_observations"][role]["clock_reply_recorded"] == 32
            assert set(evidence["active_observations"]) == {"A", "B"}
            assert '"owner_id"' not in companion.decode()
            assert "observers" not in json.loads(raw)["payload"]
            assert all(
                evidence["fences"][role]["stop_reply_uptime_us"]
                == evidence["active_uptime_us"][role] + 3_000
                for role in "AB"
            )
            custody = _custody(raw, companion, observed)
            reader = open_verified_archive(raw, companion, custody=custody)
            for observer, (kind, obs, result) in saved.items():
                project = reader.project_frame if kind == "rf" else reader.project_voice
                assert project(observer, obs) == project(observer, obs) == result
            with pytest.raises(ValueError, match="unknown_supervised_observer"):
                reader.project_frame("without-custody", data.observations[-1].raw)

            # Exact fixture custody also fails closed on a terminally quiet active window.
            quiet = deepcopy(evidence)
            for role in "AB":
                last = getattr(data.capture, role.lower()).edges[-1].local_us
                after_due = last + 100_000 + data.capture.pulse_interval_tolerance_us + 1
                quiet["active_observations"][role]["clock_reply_uptime_us"] = after_due
                quiet["active_uptime_us"][role] = after_due
                quiet["fences"][role]["stop_reply_uptime_us"] = after_due + 1
            quiet_companion = _repack_companion(quiet)
            with pytest.raises(ValueError, match="missed_pulse_before_capture_stop"):
                open_verified_archive(
                    raw, quiet_companion, custody=_custody(raw, quiet_companion, observed)
                )

            # Same-epoch late endpoints deliberately replay the independent legacy finding.
            phases = {role: evidence["fences"][role]["stop_reply_uptime_us"] for role in "AB"}
            replay = legacy._restore(data)
            for sender, receiver in (("A", "B"), ("B", "A")):
                late = _frame(
                    capture,
                    sender,
                    phases[sender] + 1_000,
                    phases[receiver] + 1_500,
                    "after-fence-" + sender,
                )
                assert replay.project_frame(data.context, Observation.model_validate(late))["valid"]
                with pytest.raises(ValueError, match="unknown_supervised_observer"):
                    reader.project_frame("after-fence-" + sender, late)
                with pytest.raises(ValueError, match="observer_receipt_mismatch"):
                    reader.project_frame("native-rf:" + sender, late)
                with pytest.raises(ValueError, match="observer_receipt_mismatch"):
                    reader.project_voice("native-voice:" + sender, _voice(late))
            limited = deepcopy(evidence)
            limited["active_uptime_us"]["B"] = (
                evidence["installs"][0]["post_verification_uptime_us"]["B"] + 1
            )
            limited["active_observations"]["B"] = {
                kind: min(tick, limited["active_uptime_us"]["B"])
                for kind, tick in evidence["active_observations"]["B"].items()
            }
            older_boundary = _repack_companion(limited)
            closure_reader = open_verified_archive(
                raw, older_boundary, custody=_custody(raw, older_boundary, observed)
            )
            with pytest.raises(ValueError, match="observer_projection_no_longer_eligible"):
                closure_reader.project_frame("native-rf:A", saved["native-rf:A"][1])
            kind, frame, _ = saved["native-rf:A"]
            assert kind == "rf"
            foreign = deepcopy(frame)
            foreign["receiver_clock"]["capture_id"] = fixture_id(0x98, False)
            with pytest.raises(ValueError, match="observer_receipt_mismatch"):
                reader.project_frame("native-rf:A", foreign)

            with pytest.raises(ValueError, match="missing_trusted_archive_custody"):
                open_verified_archive(raw, companion)
            with pytest.raises(ValueError, match="missing_trusted_archive_custody"):
                open_verified_archive(raw, companion, custody=custody.model_dump())
            with pytest.raises(ValueError, match="differs from expected archive SHA-256"):
                open_verified_archive(raw + b" ", companion, custody=custody)
            rewritten_raw = json.loads(raw)
            rewritten_raw["payload"]["observations"][0]["raw"]["tx_command_us"] += 1
            rewritten_raw["payload_sha256"] = _digest(_repack_companion(rewritten_raw["payload"]))
            replacement_raw = _repack_companion(rewritten_raw)
            with pytest.raises(ValueError, match="differs from expected archive SHA-256"):
                open_verified_archive(replacement_raw, companion, custody=custody)

            lied = deepcopy(evidence)
            lied["installs"][0]["post_verification_uptime_us"]["B"] += 1
            with pytest.raises(ValueError, match="verified_companion_digest_mismatch"):
                open_verified_archive(raw, _repack_companion(lied), custody=custody)

            lied = deepcopy(evidence)
            lied["observers"]["native-rf:A"]["receipt"] = make_observer_receipt(
                "rf", capture.context, {**frame, "tx_command_us": frame["tx_command_us"] + 1}
            ).model_dump()
            replacement = _repack_companion(lied)
            with pytest.raises(ValueError, match="observer_custody_mismatch"):
                open_verified_archive(
                    raw, replacement, custody=_custody(raw, replacement, observed)
                )
            lied = deepcopy(evidence)
            lied["preparations"]["B"]["deadline_local_us"] = (
                lied["installs"][0]["mappings"]["B"]["valid_until_us"] - 1
            )
            replacement = _repack_companion(lied)
            with pytest.raises(ValueError, match="invalid_verified_install_mapping_or_ticks"):
                open_verified_archive(
                    raw, replacement, custody=_custody(raw, replacement, observed)
                )
            # Even a separately supplied new companion digest cannot make a stale map exact.
            lied = deepcopy(evidence)
            lied["installs"][0]["mappings"]["B"]["offset_us"]["whole"] += 1
            replacement = _repack_companion(lied)
            with pytest.raises(ValueError, match="invalid_verified_install_mapping_or_ticks"):
                open_verified_archive(
                    raw, replacement, custody=_custody(raw, replacement, observed)
                )

    asyncio.run(scenario())


def test_mapped_clock_page_without_next_pulse_keeps_only_legacy_partial_archive(
    native_library, ports, monkeypatch
):
    async def scenario():
        async with pair(native_library, ports, monkeypatch) as (capture, pulse, _, nodes):
            observed = {}

            async def work(active):
                pulse["enabled"] = False
                for role, advance in (("A", 202_020), ("B", 202_000)):
                    with nodes[role].serial.lock:
                        nodes[role].serial.core.time += advance
                assert await active._refresh() == 0
                assert set(
                    (item["state"], item["recorded"])
                    for item in active.snapshot()["last_reports"].values()
                ) == {("mapped", 32)}
                report = active._last_uptime
                late = _frame(
                    active, "A", report["A"] - 900, report["B"] - 650, "after-pulse-cadence"
                )
                observed["rf"] = await active.project_frame(late, observer_id="quiet-rf")
                observed["voice"] = await active.project_voice(
                    _voice(late), observer_id="quiet-voice"
                )

            with pytest.raises(ClockAcquisitionError, match="missed_pulse_before_capture_stop"):
                await capture.run(work)
            for row in observed.values():
                assert not row["valid"] and row["reason"] == "phase_after_pulse_cadence"
            assert observed["rf"]["tx_command_to_rx_done_us"] is None
            assert observed["rf"]["tx_command_to_application_accept_us"] is None
            assert observed["voice"]["capture_start_to_playback_completion_us"] is None
            snapshot = capture.snapshot()
            assert all(snapshot["cleanup"][role]["confirmed"] for role in "AB")
            assert snapshot["failure"]["reason"] == "missed_pulse_before_capture_stop"
            legacy_data = legacy._open(capture.archive(), None)
            assert legacy_data.invalidation.reason == "missed_pulse_before_capture_stop"
            assert len(legacy_data.capture.a.edges) == len(legacy_data.capture.b.edges) == 32
            with pytest.raises(ClockAcquisitionError, match="requires_completed_active_capture"):
                capture.verified_archive()

    asyncio.run(scenario())


def test_native_later_fit_never_rewrites_an_observer_projection(native_library, ports, monkeypatch):
    async def scenario():
        async with pair(native_library, ports, monkeypatch) as (capture, pulse, wires, nodes):
            observed, rows = {}, {}

            async def work(active):
                pulse["enabled"] = False
                last_pair = {
                    role: active._collector._captures[role].edges[-1].local_us for role in "AB"
                }
                for role in "AB":
                    with nodes[role].serial.lock:
                        nodes[role].serial.core.time = last_pair[role] + 100_090
                await active._refresh()
                # The phase is after the next edge's timestamp, but still inside the
                # current observation's cadence tolerance while that edge is in flight.
                frame = _frame(
                    active, "A", last_pair["A"] + 100_023, last_pair["B"] + 100_035, "across-update"
                )
                observed["old-fit"] = make_observer_receipt("rf", active.context, frame)
                rows["frame"] = frame
                rows["live"] = await active.project_frame(frame, observer_id="old-fit")
                assert rows["live"]["valid"]
                assert rows["live"]["calibration_update_pulse_index"] == 31
                for role, increment in (("A", 100_010), ("B", 100_000)):
                    with nodes[role].serial.lock:
                        wires[role].pulse_wire(increment)
                await active._refresh()
                assert active._latest_install == 32

            await capture.run(work)
            raw, companion = capture.verified_archive()
            custody = _custody(raw, companion, observed)
            verified = open_verified_archive(raw, companion, custody=custody)
            with pytest.raises(ValueError, match="observer_projection_no_longer_eligible"):
                verified.project_frame("old-fit", rows["frame"])

    asyncio.run(scenario())


def _delays_under_fit(fit, frame):
    sender = frame["sender_role"]
    peer = "B" if sender == "A" else "A"
    _, slope, offset, _ = fit

    def reference(role, tick):
        return Fraction(tick) if role == "A" else tick * slope + offset

    tx = reference(sender, frame["tx_command_us"])
    rx = reference(peer, frame["rx_done_us"])
    app = reference(peer, frame["application_accept_us"])
    return (
        float(rx - tx),
        float(app - tx),
        ceil(app - fit[0]["reference_update_us"]),
    )


@pytest.mark.parametrize("replace", [False, True], ids=["held-at-stop", "replaced-before-stop"])
def test_installed_rf_fit_covers_original_phases(native_library, ports, monkeypatch, replace):
    async def scenario():
        async with pair(native_library, ports, monkeypatch, protected=True) as (
            capture,
            pulse,
            wires,
            nodes,
        ):
            capture.enable_numbered_rf_pacing()
            capture.bind_protected_workload()
            observations, live = {}, {}

            async def observe(owner, frame):
                observer = frame["frame_id"]
                observations[observer] = frame
                live[observer] = await owner.project_frame(
                    frame, observer_id=observer, confirm_uptime=True
                )
                return live[observer]

            async def work(active):
                pulse["enabled"] = False
                await active.begin_rf_member(100_000)
                first = active._latest_install
                # Both devices see a new edge and the B-to-A fit changes. The owner still
                # holds the original install while admitting these two RF observations.
                for role, step in (("A", 100_070), ("B", 100_000)):
                    with nodes[role].serial.lock:
                        wires[role].pulse_wire(step)
                        nodes[role].serial.core.time += step + 2_000
                await active._refresh()
                collector = active._collector
                assert active._latest_install == first
                assert collector._windows[-1][0]["last_pulse_index"] == first + 1
                tail = {role: collector._captures[role].edges[-1].local_us for role in "AB"}
                prior, new = collector._windows[-2:]
                for sender, peer in (("A", "B"), ("B", "A")):
                    frame = _frame(
                        active, sender, tail[sender] + 600, tail[peer] + 900, f"held-{sender}"
                    )
                    row = await observe(active, frame)
                    assert row["valid"] and row["calibration_update_pulse_index"] == first

                    rx_delay, app_delay, age = _delays_under_fit(prior, frame)
                    assert (rx_delay, app_delay) != _delays_under_fit(new, frame)[:2]
                    assert row["tx_command_to_rx_done_us"] == rx_delay
                    assert row["tx_command_to_application_accept_us"] == app_delay
                    assert row["age_us"] == age
                    drift = active.capture.capture_bounds.drift_ppm
                    assert row["uncertainty_us"] == prior[0]["base_uncertainty_us"] + ceil(
                        Fraction(age * drift, 1_000_000)
                    )

                if replace:
                    active.end_rf_member()
                    await active._refresh()
                    assert active._latest_install == first + 1
                    after = active._active_uptime()
                    _advance(nodes, 1_000)
                    for sender, peer in (("A", "B"), ("B", "A")):
                        # TX and RX are both inside the first install. Only acceptance
                        # crosses the paired replacement fence, which excludes the row.
                        crossing = {**observations[f"held-{sender}"], "frame_id": f"gap-{sender}"}
                        crossing["application_accept_us"] = after[peer] + 100
                        row = await observe(active, crossing)
                        assert (
                            not row["valid"] and row["reason"] == "sample_outside_verified_mapping"
                        )
                        assert row["tx_command_to_rx_done_us"] is None
                        assert row["tx_command_to_application_accept_us"] is None

            try:
                raw = await capture.run(work)
            finally:
                capture.end_rf_member()
            saved, companion = capture.verified_archive()
            assert raw == saved
            receipts = {
                k: make_observer_receipt("rf", capture.context, obs)
                for k, obs in observations.items()
            }
            reader = open_verified_archive(
                raw, companion, custody=_custody(raw, companion, receipts)
            )
            for key, frame in observations.items():
                assert reader.project_frame(key, frame) == live[key]
            evidence = json.loads(companion)
            assert evidence["format"] == "time02_verified_observer_v2"
            last = evidence["installs"][-1]
            for role in "AB":
                assert (
                    evidence["active_observations"][role]["clock_lookup_mapping"]
                    == last["mappings"][role]
                )
            if not replace:
                edges = json.loads(raw)["payload"]["capture"]["a"]["edges"]
                assert last["pulse_index"] < edges[-1]["index"]
                # Historical v1 still requires an install of the final paired fit.
                legacy_format = deepcopy(evidence)
                legacy_format["format"] = "time02_verified_observer_v1"
                for active in legacy_format["active_observations"].values():
                    del active["clock_lookup_mapping"]
                changed = _repack_companion(legacy_format)
                with pytest.raises(ValueError, match="unverified_final_install_replacement"):
                    open_verified_archive(raw, changed, custody=_custody(raw, changed, receipts))
            evidence["active_observations"]["B"]["clock_lookup_mapping"]["pulse_index"] += 1
            changed = _repack_companion(evidence)
            with pytest.raises(ValueError, match="final_installed_mapping_readback_mismatch"):
                open_verified_archive(raw, changed, custody=_custody(raw, changed, receipts))

    asyncio.run(scenario())


@pytest.mark.parametrize("delivered", [True, False], ids=["two-pages", "missing-pulse"])
def test_held_rf_observer_reads_pending_paired_pages(native_library, ports, monkeypatch, delivered):
    async def scenario():
        async with pair(native_library, ports, monkeypatch, protected=True) as (
            capture,
            pulse,
            wires,
            nodes,
        ):
            capture.enable_numbered_rf_pacing()
            capture.bind_protected_workload()
            refresh = capture._refresh

            async def background_poll():
                # Place the observer between two periodic page polls on both roles.
                return 0 if capture._rf_member_fit is not None else await refresh()

            monkeypatch.setattr(capture, "_refresh", background_poll)
            saved = {}

            async def work(active):
                pulse["enabled"] = False
                await active.begin_rf_member(100_000)
                pulse_index = active._latest_install
                latest = {}
                for role, step in (("A", 100_010), ("B", 100_000)):
                    tail = active._collector._captures[role].edges[-1].local_us
                    with nodes[role].serial.lock:
                        if delivered:
                            for _ in range(10):
                                wires[role].pulse_wire(step)
                        latest[role] = tail + 10 * step
                        nodes[role].serial.core.time = latest[role] + 2_000
                frame = _frame(active, "A", latest["A"] + 600, latest["B"] + 900, "backlog")
                counts = deepcopy(active._counts)
                row = await active.project_frame(frame, observer_id="backlog", confirm_uptime=True)
                saved.update(frame=frame, row=row)
                assert active._latest_install == pulse_index
                for role in "AB":
                    assert active._counts[role]["clock.install"] == counts[role]["clock.install"]
                    page_reads = active._counts[role]["clock.page"] - counts[role]["clock.page"]
                    assert page_reads == (2 if delivered else 1)
                    assert active._counts[role]["clock.lookup"] > counts[role]["clock.lookup"]
                if delivered:
                    assert row["valid"] and row["calibration_update_pulse_index"] == pulse_index
                    assert (
                        row["tx_command_to_application_accept_us"] > row["tx_command_to_rx_done_us"]
                    )
                else:
                    assert not row["valid"] and row["reason"] == "phase_after_pulse_cadence"
                    assert row["tx_command_to_application_accept_us"] is None

            try:
                if not delivered:
                    with pytest.raises(
                        ClockAcquisitionError, match="missed_pulse_before_capture_stop"
                    ):
                        await capture.run(work)
                    assert legacy._open(capture.archive(), None).invalidation is not None
                    return
                await capture.run(work)
            finally:
                capture.end_rf_member()
            raw, companion = capture.verified_archive()
            receipt = make_observer_receipt("rf", capture.context, saved["frame"])
            reader = open_verified_archive(
                raw, companion, custody=_custody(raw, companion, {"backlog": receipt})
            )
            assert reader.project_frame("backlog", saved["frame"]) == saved["row"]

    asyncio.run(scenario())


def test_native_terminal_drain_preserves_a_separate_clock_boundary(
    native_library, ports, monkeypatch
):
    async def scenario():
        async with pair(native_library, ports, monkeypatch) as (capture, pulse, _, nodes):
            request = capture.adapter.request

            async def terminal_tail(binding, name, *args, **kwargs):
                if name == "clock.stop" and binding["role"] == "A":
                    for role in "AB":
                        with nodes[role].serial.lock:
                            delta = 100_010 if role == "A" else 100_000
                            ports[role].pulse_wire(delta)
                            nodes[role].serial.core.time += delta
                if name == "clock.page" and capture.cleanup.get(binding["role"], {}).get(
                    "confirmed"
                ):
                    node = nodes[binding["role"]]
                    with node.serial.lock:
                        node.serial.core.time += 500
                return await request(binding, name, *args, **kwargs)

            monkeypatch.setattr(capture.adapter, "request", terminal_tail)

            async def work(_):
                pulse["enabled"] = False

            await capture.run(work)
            raw, companion = capture.verified_archive()
            data = legacy._open(raw, _digest(raw))
            evidence = json.loads(companion)
            for role in "AB":
                fence = evidence["fences"][role]
                assert len(getattr(data.capture, role.lower()).edges) == 32
                assert fence["stop_report"]["recorded"] == 33
                assert evidence["active_uptime_us"][role] < fence["stop_reply_uptime_us"]
                assert len(fence["drain"]) == 1
                assert fence["drain"][0]["page"]["edges"][0]["pulse_index"] == 32
                assert fence["drain"][0]["reply_uptime_us"] > fence["stop_reply_uptime_us"]
            open_verified_archive(raw, companion, custody=_custody(raw, companion, {}))

    asyncio.run(scenario())


def test_native_cancelled_capture_keeps_partial_archive_without_strict_companion(
    native_library, ports, monkeypatch
):
    async def scenario():
        async with pair(native_library, ports, monkeypatch) as (capture, pulse, _, _):
            began = asyncio.Event()

            async def work(_):
                pulse["enabled"] = False
                began.set()
                await asyncio.Future()

            acquisition = asyncio.create_task(capture.run(work))
            async with asyncio.timeout(3):
                await began.wait()
                acquisition.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await acquisition
            assert all(capture.cleanup[role]["confirmed"] for role in "AB")
            raw = capture.archive()
            assert legacy._open(raw, _digest(raw)).state == "invalid"
            with pytest.raises(ClockAcquisitionError, match="requires_completed_active_capture"):
                capture.verified_archive()

    asyncio.run(scenario())


def _rolling_voice_archive(native_library, ports, *, activation_versions=None):
    """A three-second artificial clip spanning 32 real native replacements per node."""

    async def scenario():
        with pytest.MonkeyPatch.context() as patch:
            async with pair(
                native_library, ports, patch, activation_versions=activation_versions
            ) as (capture, pulse, wires, nodes):
                obs = {}
                request = capture.adapter.request
                since_edge = dict.fromkeys("AB", 0)

                def advance(role, delta):
                    serial = nodes[role].serial
                    with serial.lock:
                        serial.core.time += delta
                        if activation_versions:
                            # Activation and reply stamps use the same clock domain.
                            wires[role].advance_wire(delta)
                            since_edge[role] += delta

                async def delayed_install(binding, name, *args, **kwargs):
                    if name == "clock.install":
                        advance(binding["role"], 40)
                    return await request(binding, name, *args, **kwargs)

                patch.setattr(capture.adapter, "request", delayed_install)

                async def work(active):
                    pulse["enabled"] = False
                    start = active._active_uptime()["A"] + 500
                    for role in "AB":
                        advance(role, 2_000)
                    for i in range(32):
                        if i % 8 == 0:
                            for node in nodes.values():
                                await node.request("control.keepalive")
                                await node.request("status.get")
                        for role in "AB":
                            step = 100_060 if role == "A" and i % 2 == 0 else 100_000
                            remaining = step - since_edge[role]
                            with nodes[role].serial.lock:
                                wires[role].pulse_wire(remaining)
                                nodes[role].serial.core.time += remaining
                            since_edge[role] = 0
                        await active._refresh()
                    end = active._active_uptime()["B"] + 500
                    for role in "AB":
                        advance(role, 2_000)
                    await active._refresh()
                    obs.update(_voice(_frame(active, "A", start, end, "fixture-voice")))
                    live = await active.project_voice(obs, observer_id="clip")
                    assert live["reason"] == "discontinuous_verified_mapping_coverage"
                    assert live["capture_start_to_playback_completion_us"] is None

                await capture.run(work)
                raw, companion = capture.verified_archive()
                acks = capture.install_acknowledgements(raw)
                observers = {"clip": make_observer_receipt("voice", capture.context, obs)}
                return raw, companion, acks, observers, obs

    return asyncio.run(scenario())


@pytest.fixture(scope="module")
def rolling_voice_archive(native_library, ports):
    return _rolling_voice_archive(native_library, ports)


@pytest.fixture(scope="module")
def native_activation_archive(native_library, ports):
    return _rolling_voice_archive(native_library, ports, activation_versions={"A": 1, "B": 1})


def test_native_archive_replays_original_activation_chain(native_activation_archive):
    raw, companion, ack_bytes, observers, obs = native_activation_archive
    reader = open_verified_archive(raw, companion, custody=_custody(raw, companion, observers))
    acks = json.loads(ack_bytes)
    activations = reader.verify_install_activations(acks, expected_sha256=_digest(ack_bytes))
    assert set(activations) == {"A", "B"}
    for chain in activations.values():
        assert [a["pulse_index"] for a in chain] == list(range(31, 64))
        assert [a["previous_pulse_index"] for a in chain] == [None, *range(31, 63)]
    review = reader.review_voice_handoffs(
        "clip", obs, acknowledgements=acks, expected_sha256=_digest(ack_bytes)
    )
    assert review["scope"]["activation_receipt_versions"] == {"A": 1, "B": 1}
    assert review["firmware_semantics"] == "activation_receipts_verified"
    for step in review["transitions"]:
        assert step["activation"] == activations[step["role"]][step["next_pulse_index"] - 31]
    assert reader.project_voice("clip", obs)["reason"] == "discontinuous_verified_mapping_coverage"


def test_native_archive_rejects_unscoped_or_unattested_activation(native_activation_archive):
    raw, companion, ack_bytes, observers, _ = native_activation_archive
    reader = open_verified_archive(raw, companion, custody=_custody(raw, companion, observers))
    originals = json.loads(ack_bytes)

    def verify(receipt):
        return reader.verify_install_activations(
            receipt, expected_sha256=_digest(_repack_companion(receipt))
        )

    modified = deepcopy(originals)
    modified["bindings"]["B"]["connection_id"] = fixture_id(0x98, False)
    with pytest.raises(ValueError, match="epoch_mismatch"):
        verify(modified)
    modified = deepcopy(originals)
    modified["activation_receipt_versions"]["A"] = True
    with pytest.raises(ValueError, match="invalid_install_activation_capabilities"):
        verify(modified)
    modified = deepcopy(originals)
    del modified["acknowledgements"][0]["normalized_reply"]
    with pytest.raises(ValueError, match="normalized_reply"):
        verify(modified)
    modified = deepcopy(originals)
    modified["acknowledgements"][2]["pre_install_uptime_us"] -= 1
    with pytest.raises(ValueError, match="command_bracket_mismatch"):
        verify(modified)
    for key, value in (("activated_local_us", 0), ("previous_pulse_index", 29)):
        modified = deepcopy(originals)
        row = modified["acknowledgements"][2]
        row["activation"][key] = value
        row["normalized_reply"]["result"]["activation"][key] = value
        row["normalized_reply_sha256"] = _digest(_repack_companion(row["normalized_reply"]))
        with pytest.raises(ValueError, match="invalid_install_activation"):
            verify(modified)
    modified = deepcopy(originals)
    row = modified["acknowledgements"][2]
    row["normalized_reply"]["result"]["activation"]["activated_local_us"] += 1
    row["normalized_reply_sha256"] = _digest(_repack_companion(row["normalized_reply"]))
    with pytest.raises(ValueError, match="original_reply_mismatch"):
        verify(modified)


def test_review_excluded_voice_interval_uses_real_reply_brackets(rolling_voice_archive):
    from fractions import Fraction

    raw, companion, ack_bytes, observers, obs = rolling_voice_archive
    reader = open_verified_archive(raw, companion, custody=_custody(raw, companion, observers))
    acks = json.loads(ack_bytes)
    review = reader.review_voice_handoffs(
        "clip", obs, acknowledgements=acks, expected_sha256=_digest(ack_bytes)
    )
    assert review["timing_exclusion"] == "discontinuous_verified_mapping_coverage"
    assert review["fit_revision_at_each_paired_edge"]
    assert review["firmware_semantics"] == "unattested"
    assert reader.verify_install_activations(acks, expected_sha256=_digest(ack_bytes)) == {}
    assert review["scope"]["capture_ids"] == acks["capture_ids"]
    assert review["scope"]["bindings"] == acks["bindings"]
    assert review["reported_firmware"]["B"]["firmware_version"] == "native-test"
    steps = review["transitions"]
    assert (review["first_pulse_index"], review["last_pulse_index"]) == (31, 63)
    assert len(steps) == 64
    assert all(r["before_replacement_uptime_us"] > 2**32 for r in steps)
    assert all(
        0 <= r[revision]["age_us"] <= 2_000_000 and 0 < r[revision]["uncertainty_us"] <= 1_000
        for r in steps
        for revision in ("prior_bracket_quality", "next_bracket_quality")
    )
    assert all(r["both_fit_domains_cover_bracket"] for r in steps)
    assert all(
        r["install_reply_uptime_us"] - r["before_replacement_uptime_us"] == 40 for r in steps
    )
    assert all(r["lookup_uptime_us"] >= r["install_reply_uptime_us"] for r in steps)

    # Independently evaluate both installed affine transforms at every integer tick in
    # each 40 us bracket, including ties at the endpoints. Role B's fits actually shift.
    def coefficient(parts):
        return int(parts["whole"]) + Fraction(int(parts["fraction"]), int(parts["denominator"]))

    by_revision = {
        (r["role"], r["mapping"]["pulse_index"]): r["mapping"] for r in acks["acknowledgements"]
    }
    nonzero = []
    for step in steps:
        role = step["role"]
        old, new = (by_revision[role, step[k]] for k in ("prior_pulse_index", "next_pulse_index"))
        slope = coefficient(new["scale"]) - coefficient(old["scale"])
        offset = coefficient(new["offset_us"]) - coefficient(old["offset_us"])
        ticks = range(step["before_replacement_uptime_us"], step["install_reply_uptime_us"] + 1)
        actual = max(abs(slope * tick + offset) for tick in ticks)
        assert Fraction(*step["max_reference_disagreement_us"]) == actual
        if actual:
            nonzero.append(role)
    assert nonzero and set(nonzero) == {"B"}
    projected = reader.project_voice("clip", obs)
    assert not projected["valid"] and projected["uncertainty_us"] is None
    assert projected["capture_start_to_playback_completion_us"] is None


def test_review_requires_scoped_complete_acknowledgements(rolling_voice_archive):
    raw, companion, ack_bytes, observers, obs = rolling_voice_archive
    reader = open_verified_archive(raw, companion, custody=_custody(raw, companion, observers))
    acks = json.loads(ack_bytes)

    def review(receipt, digest=None):
        return reader.review_voice_handoffs(
            "clip",
            obs,
            acknowledgements=receipt,
            expected_sha256=digest or _digest(_repack_companion(receipt)),
        )

    with pytest.raises(ValueError, match="digest_mismatch"):
        review(acks, "00" * 32)
    with pytest.raises(ValueError, match="epoch_mismatch"):
        review({**acks, "capture_ids": dict.fromkeys("AB", fixture_id(0x98, False))})
    with pytest.raises(ValueError, match="incomplete_paired_install"):
        review({**acks, "acknowledgements": acks["acknowledgements"][:-1]})
    # A self-consistent reply hash still cannot claim edges from later in the same capture.
    changed = deepcopy(acks)
    ack = changed["acknowledgements"][0]
    ack["report"]["recorded"] += 1
    identity = changed["bindings"]["A"]
    reply = dict(
        v=2,
        kind="reply",
        command_id=ack["command_id"],
        command_seq=ack["command_seq"],
        device_id=identity["device_id"],
        boot_id=identity["boot_id"],
        uptime_us=ack["reply_uptime_us"],
        ok=True,
        error=None,
        result={"calibration_id": changed["calibration_id"], "report": ack["report"]},
    )
    ack["normalized_reply_sha256"] = _digest(_repack_companion(reply))
    with pytest.raises(ValueError, match="readback_mismatch"):
        review(changed)
    for key, value in (
        ("command_seq", 1),
        ("reply_uptime_us", acks["acknowledgements"][-1]["reply_uptime_us"] + 1),
        ("normalized_reply_sha256", "00" * 32),
        ("reported_firmware", {}),
        ("mapping", acks["acknowledgements"][0]["mapping"]),
        ("paired_lookup_uptime_us", acks["acknowledgements"][0]["paired_lookup_uptime_us"]),
    ):
        changed = deepcopy(acks)
        changed["acknowledgements"][-1][key] = value
        with pytest.raises(ValueError, match="readback_mismatch"):
            review(changed)


def test_ack_and_paired_lookup_do_not_establish_fit_overlap(rolling_voice_archive):
    raw, companion, ack_bytes, observers, obs = rolling_voice_archive
    data = json.loads(companion)
    prior, successor = data["installs"][:2]
    # An earlier pre-mutation fence leaves the new fit's update outside part of the bracket.
    # This is a changed, separately hashed fixture companion. The original ACK is untouched.
    prior["before_replacement_uptime_us"]["A"] = successor["mappings"]["A"]["update_local_us"] - 1
    # B's positive residual at this real edge puts the fitted reference time just before
    # the successor's reference update, although its local update domain includes the tick.
    prior["before_replacement_uptime_us"]["B"] = successor["mappings"]["B"]["update_local_us"]
    changed = _repack_companion(data)
    reader = open_verified_archive(raw, changed, custody=_custody(raw, changed, observers))
    review = reader.review_voice_handoffs(
        "clip", obs, acknowledgements=json.loads(ack_bytes), expected_sha256=_digest(ack_bytes)
    )
    assert not review["transitions"][0]["both_fit_domains_cover_bracket"]
    assert (
        review["transitions"][0]["next_bracket_quality"]["reason"]
        == "outside_installed_local_domain"
    )
    assert not review["transitions"][1]["both_fit_domains_cover_bracket"]
    assert (
        review["transitions"][1]["next_bracket_quality"]["reason"]
        == "bracket_precedes_reference_update"
    )
    assert reader.project_voice("clip", obs)["reason"] == "discontinuous_verified_mapping_coverage"
