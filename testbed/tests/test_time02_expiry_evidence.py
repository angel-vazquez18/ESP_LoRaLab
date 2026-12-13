"""Natural mapping-age checks on retained, isolated native capture exchanges."""

import asyncio
import json
from fractions import Fraction

import pytest
from test_time02_live_adapter import native_library as native_library
from test_time02_live_adapter import pair
from test_time02_live_adapter import ports as ports
from test_time02_verified_archive import _frame

from lora_testbed.time02_acquisition import _canonical, _sha
from lora_testbed.time02_expiry_evidence import ExpiryEvidenceDigests, verify_expired_epoch
from lora_testbed.time02_live_adapter import ClockAcquisitionError, Time02LiveCapture


def _digests(raw, snapshot, acks):
    return ExpiryEvidenceDigests(
        archive_sha256=_sha(raw),
        snapshot_sha256=_sha(snapshot),
        install_acknowledgements_sha256=_sha(acks),
    )


async def _native_expiry(native_library, ports, patch, *, skew):
    async with pair(native_library, ports, patch, protected=True) as (
        prepared,
        pulse,
        wires,
        nodes,
    ):
        evidence = prepared.capture.model_copy(deep=True)
        evidence.capture_bounds.skew_us = skew
        active = Time02LiveCapture(
            prepared.adapter,
            prepared.context,
            evidence,
            prepared.prepared,
            prepared.instrument,
            expected_schema_sha256=prepared.schema,
        )
        active.enable_numbered_rf_pacing()
        active.bind_protected_workload()
        projected = {}

        async def work(c):
            pulse["enabled"] = False  # Supply the original native edges individually below.
            await c.begin_rf_member(10_000)
            tail = {r: c._collector._captures[r].edges[-1].local_us for r in "AB"}
            frame = _frame(c, "A", tail["A"] + 200, tail["B"] + 500, "before-expiry")
            for role, node in nodes.items():
                with node.serial.lock:
                    node.serial.core.time = tail[role] + 2_000
            projected.update(
                await c.project_frame(frame, observer_id="before", confirm_uptime=True)
            )
            assert projected["valid"]
            for n in range(1, 21):
                if n % 4 == 1:
                    for node in nodes.values():
                        await node.request("control.keepalive")
                        await node.request("status.get")
                for role, step in (("A", 100_010), ("B", 100_000)):
                    with nodes[role].serial.lock:
                        wires[role].pulse_wire(step)
                        nodes[role].serial.core.time = tail[role] + n * step
                if n % 4 == 0:
                    await c._refresh()
            pytest.fail("The pinned original map should expire with both pulse streams running")

        with pytest.raises(ClockAcquisitionError, match="calibration_expired"):
            await active.run(work)
        raw = active.archive()
        return raw, _canonical(active.snapshot()), active.install_acknowledgements(raw), projected


@pytest.fixture(scope="module")
def expired(native_library, ports):
    with pytest.MonkeyPatch.context() as patch:
        return asyncio.run(_native_expiry(native_library, ports, patch, skew=8))


def test_native_aged_fit_and_terminal_pages_reconstruct_prior_control(expired):
    raw, snap, acks, control = expired
    digests = _digests(raw, snap, acks)
    report = verify_expired_epoch(raw, snap, acks, expected_sha256=digests)
    assert report["source_sha256"] == digests.model_dump()
    assert report["reprojected_rf_observations_before_expiry"] == [control]
    assert report["installed_pulse_index"] == control["calibration_update_pulse_index"] == 31
    assert [report["terminal"][r]["terminal_recorded"] for r in "AB"] == [52, 52]
    assert report["terminal"]["B"]["terminal_page_count"] == 1
    assert all(report["terminal"][r]["stop_reply_uptime_us"] > 2**32 for r in "AB")
    # The artificial A timer advances by 100010 us per physical-fixture pulse.
    for role in "AB":
        assert Fraction(*report["terminal"][role]["stop_reply_reference_age_us"]) == 20 * 100_010


def test_native_expiry_from_uncertainty_budget_is_ineligible(native_library, ports, monkeypatch):
    raw, snap, acks, _ = asyncio.run(_native_expiry(native_library, ports, monkeypatch, skew=950))
    assert all(
        result["report"]["state"] == "expired" for result in json.loads(snap)["cleanup"].values()
    )
    with pytest.raises(ValueError, match="expiry_limited_by_uncertainty"):
        verify_expired_epoch(raw, snap, acks, expected_sha256=_digests(raw, snap, acks))


@pytest.mark.parametrize(
    ("damage", "error"),
    [
        ("scope", "expiry_arm_receipt_mismatch"),
        ("incomplete_stop", "expiry_cleanup_unconfirmed"),
        ("terminal_page", "expiry_terminal_edge_mismatch"),
        ("terminal_count", "expiry_terminal_capture_incomplete"),
        ("cadence", "pulse_interval_outside_declared_tolerance"),
        ("deadline", "age_limited_expiry_not_established"),
        ("unverified_install", "expiry_final_install_mismatch"),
        ("mapped_delay", "expiry_control_projection_mismatch"),
        ("ack", "install_acknowledgement_readback_mismatch"),
    ],
)
def test_pinned_inconsistent_observations_remain_ineligible(expired, damage, error):
    raw, snap, ack_bytes, _ = expired
    snapshot, acks = json.loads(snap), json.loads(ack_bytes)
    if damage == "scope":
        snapshot["prepared"]["B"]["deadline_local_us"] += 1
    elif damage == "incomplete_stop":
        snapshot["cleanup"]["B"]["confirmed"] = False
    elif damage == "terminal_page":
        snapshot["terminal_pages"]["B"][0]["edges"][0]["pulse_index"] += 1
    elif damage == "terminal_count":
        snapshot["cleanup"]["B"]["report"]["recorded"] += 1
    elif damage == "cadence":
        snapshot["terminal_pages"]["B"][0]["edges"][0]["capture_us"] += 1_000
    elif damage == "deadline":
        snapshot["stop_reply_uptime_us"]["A"] = snapshot["prepared"]["A"]["deadline_local_us"] + 1
    elif damage == "unverified_install":
        snapshot["wire_counts"]["B"]["clock.install"] += 1
    elif damage == "mapped_delay":
        snapshot["acquisition"]["observations"][0]["tx_command_to_rx_done_us"] += 1
    elif damage == "ack":
        acks["acknowledgements"][0]["normalized_reply_sha256"] = "00" * 32
    changed, ack_bytes = _canonical(snapshot), _canonical(acks)
    with pytest.raises(ValueError, match=error):
        verify_expired_epoch(
            raw, changed, ack_bytes, expected_sha256=_digests(raw, changed, ack_bytes)
        )


def test_pinned_original_bytes_and_observed_stop_boundaries(expired):
    raw, snap, acks, _ = expired
    original = _digests(raw, snap, acks)
    with pytest.raises(ValueError, match="expiry_evidence_digest"):
        verify_expired_epoch(raw, snap + b" ", acks, expected_sha256=original)
    with pytest.raises(ValueError, match="expected archive SHA-256"):
        verify_expired_epoch(raw + b" ", snap, acks, expected_sha256=original)
    snapshot = json.loads(snap)
    # The age limit is in A's reference domain. A stop at exactly the A limit
    # contradicts the original later A edge, and cannot establish a strictly older fit.
    snapshot["stop_reply_uptime_us"]["A"] = snapshot["installed_mappings"]["A"]["valid_until_us"]
    stale = _canonical(snapshot)
    with pytest.raises(ValueError, match="expiry_capture_boundary_mismatch"):
        verify_expired_epoch(raw, stale, acks, expected_sha256=_digests(raw, stale, acks))


@pytest.mark.parametrize(("retain", "boundary"), [(48, False), (51, True)])
def test_late_reply_cannot_substitute_for_age_and_cadence(expired, retain, boundary):
    raw, snap, ack_bytes, _ = expired
    envelope, snapshot, acks = json.loads(raw), json.loads(snap), json.loads(ack_bytes)
    payload = envelope["payload"]
    for role in "AB":
        raw_edges = payload["capture"][role.lower()]["edges"]
        terminal = snapshot["terminal_pages"][role]
        all_edges = raw_edges + [
            {"index": e["pulse_index"], "local_us": e["capture_us"]}
            for page in terminal
            for e in page["edges"]
        ]
        # Reseal a consistent shortened capture prefix and deliberately late stop reports.
        # With 48 edges, the attached stream went quiet 400 ms before the age cutoff.
        # With 51 edges, cadence covers the cutoff but the A stop is exactly 2 seconds old.
        raw_edges[:] = all_edges[:retain]
        snapshot["terminal_pages"][role] = []
        snapshot["terminal_page_reply_uptime_us"][role] = []
        snapshot["failure"]["next_index"][role] = retain
        snapshot["cleanup"][role]["report"].update(recorded=retain, unread=0)
    if boundary:
        snapshot["stop_reply_uptime_us"]["A"] = snapshot["installed_mappings"]["A"][
            "valid_until_us"
        ]
    payload["capture_sha256"] = _sha(_canonical(payload["capture"]))
    snapshot["acquisition"].update(
        raw_capture=payload["capture"], canonical_capture_sha256=payload["capture_sha256"]
    )
    envelope["payload_sha256"] = _sha(_canonical(payload))
    raw, snap = _canonical(envelope), _canonical(snapshot)
    acks["acquisition_sha256"] = _sha(raw)
    ack_bytes = _canonical(acks)
    with pytest.raises(ValueError, match="age_limited_expiry_not_established"):
        verify_expired_epoch(raw, snap, ack_bytes, expected_sha256=_digests(raw, snap, ack_bytes))
