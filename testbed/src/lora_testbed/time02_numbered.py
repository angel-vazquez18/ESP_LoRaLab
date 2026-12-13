"""Coordinate attended TIME-02 captures with an ordinary numbered DATA owner."""

import asyncio
import hashlib
import json
from copy import deepcopy
from time import monotonic_ns
from typing import Protocol
from uuid import uuid4

from . import content_series
from .clock_analysis import INTERVAL_US
from .clock_rf_evidence import matched_member_observation, radio_clock_context
from .experiments_v2 import known_data, preview
from .radio_runs import MAX_WIRE_BYTES, RadioRunRequest
from .time02_acquisition import _canonical, _sha
from .time02_expiry_evidence import verify_recovery_window
from .time02_invalidity_evidence import (
    PulseInterventionReceipt,
    PulseInterventionRequest,
    verify_invalid_epoch,
)
from .time02_supervisor import SourceObservation, Time02Supervisor
from .time02_verified_archive import VerifiedTime02Archive
from .v2 import unique_object


class NumberedClockPreparation(Protocol):
    """Trusted composition supplies reviewed inputs before it binds a real radio owner."""

    def check_preparation(self, case, bindings) -> None: ...

    def prepare(self, case, record, *, read_observer, work) -> Time02Supervisor: ...


class NumberedExpiryPreparation(NumberedClockPreparation, Protocol):
    def prepare_recovery(
        self, case, record, *, previous, read_observer, work
    ) -> Time02Supervisor: ...


class NumberedInvalidityPreparation(NumberedExpiryPreparation, Protocol):
    async def intervene_pulse(self, request: PulseInterventionRequest) -> bytes: ...


def request_for(case):
    return RadioRunRequest(
        security=case["security"],
        direction=case["direction"],
        message_bytes=case["message_bytes"],
        source_seed=case["source_seed"],
        radio=case["requested_settings"],
        link=case["requested_link"],
        timeout_ms=case["cohort_max_duration_ms"],
    )


def member_dwell_us(request: RadioRunRequest) -> int:
    timing = preview(request.plan())["timing"]
    # Reserve the modeled active message plus one pulse interval. The generic
    # drain is a cohort timeout allowance. Actual phase eligibility is then
    # verified against both installed maps and the observed pulse cadence.
    return timing["worst_case_duration_us"] - timing["budget"]["drain_us"] + INTERVAL_US


class NumberedClockOwner:
    """Join the capture at paired radio admission, and fence before session close."""

    def __init__(
        self, provider: NumberedClockPreparation, ledger, run, case, radio, adapter, request
    ):
        self.provider = provider
        self.ledger, self.run, self.case = ledger, run, case
        self.radio, self.adapter, self.request = radio, adapter, request
        self.active = asyncio.get_running_loop().create_future()
        self.stopped_early = asyncio.get_running_loop().create_future()
        self.finish = asyncio.Event()
        self.capture_task = None
        self.supervisor = None
        self.archive = None
        self.pending_observer = None
        self.observations = {}
        self.wire_message_count = case.get("message_count")
        self.members = {}
        self.excluded = {}
        self.member_dwell_us = member_dwell_us(request) if request is not None else None

    async def capture_work(self, observe):
        self.active.set_result(observe)
        await self.finish.wait()

    def read_observer(self, child_id, observer_id):
        source = self.pending_observer
        if source is None or (source.child_id, source.observer_id) != (child_id, observer_id):
            raise ValueError("TIME-02 requires the current original member observation")
        return source

    def capture_finished(self, task):
        if not task.cancelled():
            task.exception()
        if not self.finish.is_set():
            self.stopped_early.set_result(None)

    async def ready(self, record):
        prepared = self.provider.prepare(
            self.case, record, read_observer=self.read_observer, work=self.capture_work
        )
        await self.activate(record, prepared)

    async def activate(
        self,
        record,
        supervisor,
        *,
        previous=None,
        previous_terminal=("expired", "expired"),
        **execute_options,
    ):
        if not isinstance(supervisor, Time02Supervisor):
            raise ValueError("TIME-02 requires a trusted prepared supervisor")
        capture = supervisor.capture
        if (
            capture.context != radio_clock_context(record)
            or capture.bindings != self.run["physical_bindings"]
        ):
            raise ValueError("TIME-02 preparation differs from the original numbered session")
        capture.enable_numbered_rf_pacing()
        if previous is not None:
            capture.defer_recovery_mapping(previous, previous_terminal=previous_terminal)
        self.supervisor = supervisor
        self.capture_task = asyncio.create_task(
            self.supervisor.execute(
                self.ledger,
                self.run,
                self.case,
                self.adapter,
                finalize_case=False,
                confirm_rf_uptime=True,
                **execute_options,
            )
        )
        self.capture_task.add_done_callback(self.capture_finished)
        await asyncio.wait({self.active, self.capture_task}, return_when=asyncio.FIRST_COMPLETED)
        if self.capture_task.done():
            await self.capture_task
            raise ValueError("TIME-02 capture ended before RF admission")

    async def before_member(self, record):
        if self.capture_task is None or self.capture_task.done():
            raise ValueError("TIME-02 capture cannot admit a numbered RF member")
        capture = self.supervisor.capture
        if radio_clock_context(record) != capture.context:
            raise ValueError("TIME-02 RF member does not match the confirmed calibration epoch")
        await capture.begin_rf_member(self.member_dwell_us)

    async def observe(self, record):
        identifier = record["id"]
        ordinal = record["message_id"]
        try:
            if (
                self.capture_task is None
                or self.capture_task.done()
                or record["status"] != "completed"
                or record["numbered_count"] != self.wire_message_count
                or record["physical_bindings"] != self.run["physical_bindings"]
            ):
                raise ValueError("TIME-02 member did not finish in the active owned capture")
            capture = self.supervisor.capture
            context = radio_clock_context(record)
            if context != capture.context or ordinal in self.members:
                raise ValueError("TIME-02 member belongs to a different session or repeats")
            clocks = {role: getattr(capture.capture, role.lower()).identity for role in ("A", "B")}
            observation = matched_member_observation(record, clocks)
            expected = known_data(self.request.source_seed, ordinal, self.request.message_bytes)
            length, digest = await asyncio.to_thread(self.checkpoint, record, expected)
            self.pending_observer = SourceObservation(
                child_id=identifier,
                observer_id=identifier,
                context=context,
                bindings=self.run["physical_bindings"],
                kind="rf",
                observation=observation,
            )
            result = await self.project_member(record, observation)
            self.members[ordinal] = {
                "ordinal": ordinal,
                "child_run_id": identifier,
                "wire_prefix_bytes": length,
                "wire_prefix_sha256": digest,
                "live_projection": result,
            }
            self.observations[ordinal] = observation
        except (OSError, ValueError) as exc:
            self.excluded[ordinal] = str(exc)
        finally:
            self.pending_observer = None
            if self.supervisor is not None:
                self.supervisor.capture.end_rf_member()

    async def project_member(self, record, observation):
        identifier = record["id"]
        return await self.active.result()(identifier, identifier)

    def checkpoint(self, record, expected, *, wire_prefix_bytes=None):
        identifier = record["id"]
        for kind in ("source", "recovered"):
            with self.radio.content(identifier, kind).open("rb") as stream:
                if stream.read(len(expected) + 1) != expected:
                    raise ValueError(
                        "TIME-02 original DATA bytes differ from the independent recipe"
                    )
        length = record["wire_bytes"] if wire_prefix_bytes is None else wire_prefix_bytes
        if not 0 < length <= MAX_WIRE_BYTES:
            raise ValueError("TIME-02 original wire checkpoint exceeds its evidence bound")
        with self.radio.content(identifier, "wire").open("rb") as stream:
            wire = stream.read(length)
        if len(wire) != length or not wire.endswith(b"\n"):
            raise ValueError("TIME-02 original wire checkpoint is incomplete")
        events = []
        for line in wire.splitlines():
            row = json.loads(line, object_pairs_hook=unique_object)
            if row["direction"] == "node_event":
                events.append({"role": row["role"], **row["record"]})
        if events != record["events"]:
            raise ValueError("TIME-02 original wire events differ from the live member")
        return length, hashlib.sha256(wire).hexdigest()

    async def fence(self):
        self.finish.set()
        if self.capture_task is None:
            return True
        try:
            self.archive = await asyncio.shield(self.capture_task)
        except asyncio.CancelledError:
            self.capture_task.cancel()
            await asyncio.gather(self.capture_task, return_exceptions=True)
            raise
        except (OSError, RuntimeError, ValueError):
            return False
        receipt = self.case.get("measurements", {}).get("time02_capture", {})
        cleanup = receipt.get("cleanup", {})
        return (
            isinstance(self.archive, VerifiedTime02Archive)
            and receipt.get("state") == "verified"
            and cleanup.get("representative_load", {}).get("confirmed", True)
            and all(
                cleanup.get(role, {}).get("confirmed") is True
                and cleanup[role].get("evidence_complete") is True
                for role in ("A", "B")
            )
        )

    async def run_child(self, call, request, numbered):
        if self.stopped_early.done():
            raise ValueError("TIME-02 clock acquisition ended before the next member")
        task = asyncio.create_task(call(request, numbered))
        try:
            await asyncio.wait({task, self.stopped_early}, return_when=asyncio.FIRST_COMPLETED)
            if not self.stopped_early.done():
                return task.result()
            if task.done() and not task.cancelled():
                task.exception()
            raise ValueError("TIME-02 clock acquisition ended during the numbered workload")
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    def retained_member(self, identifier, checkpoint):
        with self.radio.content(identifier, "wire").open("rb") as stream:
            prefix = stream.read(checkpoint["wire_prefix_bytes"])
        return hashlib.sha256(prefix).hexdigest() == checkpoint["wire_prefix_sha256"]


async def run_c1(provider, execution, run, case, radio, adapter):
    """Execute one authored normal-load 100-member cohort."""
    if (case["group"], case["condition"], case["message_count"]) != ("C1", "normal", 100):
        raise ValueError("TIME-02 owner requires the authored normal-load 100-member cohort")
    return await _run_matched(provider, execution, run, case, radio, adapter)


async def run_c2(provider, execution, run, case, radio, adapter):
    """Execute one authored 100-member cohort with a reviewed concurrent processing load."""
    if (case["group"], case["condition"], case["message_count"]) != ("C2", "loaded", 100):
        raise ValueError("TIME-02 requires the authored representative-load 100-member cohort")
    provider.check_representative_load(case, run["physical_bindings"])
    return await _run_matched(provider, execution, run, case, radio, adapter, loaded=True)


async def _run_matched(provider, execution, run, case, radio, adapter, *, loaded=False):
    from .radio_runs import _NumberedRadioLifecycle

    request = request_for(case)
    owner = NumberedClockOwner(provider, execution.ledger, run, case, radio, adapter, request)
    lifecycle = _NumberedRadioLifecycle(
        ready=owner.ready,
        before_member=owner.before_member,
        observe=owner.observe,
        fence=owner.fence,
    )

    def record(document):
        execution.ledger.append(run["id"], case["id"], document)

    async def child(request, numbered):
        return await execution.matrix_radio_child(
            run, case, request, radio, adapter,
            "time02_c2_owned_member" if loaded else "time02_c1_owned_member", numbered=numbered,
        )

    async def owned_child(request, numbered):
        return await owner.run_child(child, request, numbered)

    measurements = {"required": case["message_count"], "verified_paired_phases": 0}
    try:
        cohort = await content_series.run_protection_series(
            radio, request, case["message_count"], owned_child, record, _lifecycle=lifecycle
        )
    finally:
        measurements.update(members=list(owner.members.values()), exclusions=owner.excluded)
        case.setdefault("measurements", {})["time02_cohort"] = measurements
    cleanup = lifecycle.fence_result or {}
    matched = 0
    for ordinal, checkpoint in owner.members.items():
        try:
            retained = await asyncio.to_thread(
                owner.retained_member, checkpoint["child_run_id"], checkpoint
            )
        except (OSError, ValueError):
            retained = False
        if not retained:
            owner.excluded[ordinal] = "Original terminal wire does not match the live checkpoint"
        try:
            row = (
                owner.archive.project_frame(checkpoint["child_run_id"], owner.observations[ordinal])
                if retained and owner.archive is not None and cleanup.get("confirmed") is True
                else {
                    "valid": False,
                    "reason": owner.excluded.get(ordinal, "Final clock archive unavailable"),
                }
            )
        except ValueError as exc:
            row = {"valid": False, "reason": str(exc)}
        checkpoint["projection"] = row
        if retained and row["valid"] and row["tx_command_to_application_accept_us"] is not None:
            matched += 1
    load_verified = True
    if loaded:
        capture = owner.supervisor.capture if owner.supervisor is not None else None
        load = capture.representative_load if capture is not None else None
        audit = (
            load.audit(capture, owner.observations.values())
            if load is not None
            else {"verified": False, "reason": "representative_load_unavailable"}
        )
        measurements["representative_load"] = audit
        load_verified = audit["verified"]
    passed = (
        load_verified
        and cohort["cleanup_verified"]
        and cleanup.get("confirmed") is True
        and matched == case["message_count"]
        and not owner.excluded
        and cohort["measurements"]["verified_messages"] == matched
    )
    measurements["verified_paired_phases"] = matched
    case.update(
        status="completed",
        assessment="pass" if passed else "inconclusive",
        reason=None if passed else "Complete matched delivery, clock and cleanup evidence required",
        cleanup_verified=cohort["cleanup_verified"] and cleanup.get("confirmed") is True,
        assertions=[
            {
                "code": (
                    "representative_load_numbered_clock_phases"
                    if loaded else "normal_load_numbered_clock_phases"
                ),
                "outcome": "pass" if passed else "inconclusive",
            }
        ],
    )


class NumberedExpiryOwner(NumberedClockOwner):
    """Pause DATA while retiring the original mapping, then recover within the same session."""

    original_state = "expired_verified"
    original_terminal = ("expired", "expired")
    original_ledger_key = "time02_natural_expiry"
    original_projection_key = "reprojected_rf_observations_before_expiry"
    exclusion_reason = "calibration_expired"
    fresh_execution_options = {"numbered_expiry_case": True}

    def __init__(
        self, provider: NumberedExpiryPreparation, ledger, run, case, radio, adapter, request
    ):
        super().__init__(provider, ledger, run, case, radio, adapter, request)
        self.expiring_task = None
        self.expiry_report = None
        self.expired_receipt = None
        self.recovery_window = {}
        self.recovery_digests = {}
        self.before_readbacks = {}

    def retain(self, document):
        self.ledger.append(self.run["id"], self.case["id"], document)

    def capture_finished(self, task):
        if task is self.expiring_task:
            if not task.cancelled():
                task.exception()
            return
        super().capture_finished(task)

    async def ready(self, record):
        prepared = self.provider.prepare(
            self.case, record, read_observer=self.read_observer, work=self.capture_work
        )
        await self.activate(record, prepared, **self.original_execution_options())

    def original_execution_options(self):
        return {"numbered_expiry_case": True, "expect_natural_expiry": True}

    async def original_report(self):
        return await asyncio.shield(self.expiring_task)

    async def recover(self, record):
        if self.expiring_task is None:
            raise ValueError("TIME-02 requires a valid original calibrated control")
        self.expiry_report = await self.original_report()
        self.expired_receipt = deepcopy(self.case["measurements"]["time02_capture"])
        if (
            self.expired_receipt["state"] != self.original_state
            or self.expiry_report[self.original_projection_key]
            != [self.members[1]["live_projection"]]
            or self.expiry_report["excluded_observations"]
        ):
            raise ValueError("TIME-02 original control could not be joined to the retired capture")
        previous = self.supervisor.capture
        self.retain({self.original_ledger_key: self.expiry_report})
        prepared = self.provider.prepare_recovery(
            self.case,
            record,
            previous=previous,
            read_observer=self.read_observer,
            work=self.capture_work,
        )
        self.active = asyncio.get_running_loop().create_future()
        await self.activate(
            record,
            prepared,
            previous=previous,
            previous_terminal=self.original_terminal,
            **self.fresh_execution_options,
        )

    async def before_member(self, record):
        ordinal = record["message_id"]
        if ordinal != len(self.members) + 1 or self.excluded:
            raise ValueError(
                "TIME-02 numbered clock recovery evidence is incomplete or out of order"
            )
        if ordinal == 2:
            await self.recover(record)
        capture = self.supervisor.capture
        if radio_clock_context(record) != capture.context:
            raise ValueError("TIME-02 RF member does not match the original protected session")
        if 2 <= ordinal <= 9:
            before = await capture.unmapped_readbacks()
            self.before_readbacks[ordinal] = before
            self.retain(
                {
                    "time02_unmapped_admission": {
                        "ordinal": ordinal,
                        "child_run_id": record["id"],
                        "before": before,
                    }
                }
            )
        else:
            if ordinal == 10:
                capture.release_recovery_mapping()
            await super().before_member(record)

    async def project_member(self, record, observation):
        ordinal = record["message_id"]
        capture = self.supervisor.capture
        if 2 <= ordinal <= 9:
            after = await capture.unmapped_readbacks()
            before = self.before_readbacks[ordinal]
            row = {
                "ordinal": ordinal,
                "child_run_id": record["id"],
                "raw": observation.model_dump(),
                "before": before,
                "after": after,
            }
            digest = _sha(_canonical(row))
            self.retain({"time02_unmapped_member": row, "sha256": digest})
            self.recovery_window[ordinal] = row
            self.recovery_digests[ordinal] = digest
            return {
                "raw": row["raw"],
                "valid": False,
                "reason": self.exclusion_reason,
                "tx_command_to_rx_done_us": None,
                "tx_command_to_application_accept_us": None,
            }
        result = await super().project_member(record, observation)
        if not result["valid"] or any(
            result[phase] is None for phase in self.case["one_way_phases"]
        ):
            raise ValueError("TIME-02 calibrated control requires both one-way phases")
        if ordinal == 1:
            capture.freeze_numbered_mapping()
            self.expiring_task = self.capture_task
        return result

    async def fence(self):
        if await super().fence():
            return True
        # An aborted experiment can still leave a positively fenced owner.
        if self.supervisor is None:
            return True
        capture = self.supervisor.capture
        return set(capture.cleanup) == {"A", "B"} and all(
            row.get("confirmed") is True and row.get("evidence_complete") is True
            for row in capture.cleanup.values()
        )

    async def reconcile(self, cohort):
        measurements = cohort["measurements"]
        if (
            self.excluded
            or set(self.members) != set(range(1, 11))
            or set(self.recovery_window) != set(range(2, 10))
            or measurements["verified_messages"] != 10
            or not cohort["cleanup_verified"]
            or not isinstance(self.archive, VerifiedTime02Archive)
        ):
            raise ValueError(
                "TIME-02 requires ten matched protected DATA deliveries and two clock fences"
            )
        observed_ids = [row["child_run_id"] for row in self.members.values()]
        if len(set(observed_ids)) != 10 or observed_ids != [
            row["child_run_id"] for row in measurements["members"]
        ]:
            raise ValueError(
                "TIME-02 retained clock observations do not match the original case cohort"
            )
        for row in self.members.values():
            if not await asyncio.to_thread(self.retained_member, row["child_run_id"], row):
                raise ValueError(
                    "TIME-02 terminal DATA evidence changed after the clock observation"
                )
        fresh = self.supervisor.capture
        fresh_receipt = self.case["measurements"]["time02_capture"]
        snapshot = _canonical(fresh.snapshot())
        raw = fresh.archive()
        review = await asyncio.to_thread(
            verify_recovery_window,
            raw,
            snapshot,
            self.expiry_report,
            list(self.recovery_window.values()),
            member_sha256=self.recovery_digests,
            archive_sha256=fresh_receipt["archive_sha256"],
            snapshot_sha256=fresh_receipt["snapshot_sha256"],
        )
        old_control = self.members[1]
        old_control["projection"] = self.expiry_report[self.original_projection_key][0]
        new_control = self.members[10]
        projected = self.archive.project_frame(new_control["child_run_id"], self.observations[10])
        if (
            projected != new_control["live_projection"]
            or not projected["valid"]
            or any(projected[phase] is None for phase in self.case["one_way_phases"])
        ):
            raise ValueError("TIME-02 fresh control does not match the verified archive")
        new_control["projection"] = projected
        return review


class NumberedInvalidityOwner(NumberedExpiryOwner):
    original_state = "invalidity_verified"
    original_terminal = ("stopped", "input_invalid")
    original_ledger_key = "time02_pulse_invalidity"
    original_projection_key = "reprojected_rf_observations_before_invalidation"
    fresh_execution_options = {"numbered_invalidity_case": True}

    def __init__(self, provider, ledger, run, case, radio, adapter, request):
        super().__init__(provider, ledger, run, case, radio, adapter, request)
        self.intervention_ready = asyncio.Event()
        self.intervention_source = None
        self.intervention_request = None
        self.exclusion_reason = case["variant"]

    def original_execution_options(self):
        return {"numbered_invalidity_case": True, "review_invalidity": self.review_invalidity}

    async def original_report(self):
        capture = self.supervisor.capture
        barrier = await capture.pulse_intervention_boundary()
        self.intervention_request = PulseInterventionRequest(
            intervention_id=str(uuid4()),
            variant=self.case["variant"],
            affected_role="B",
            context=capture.context,
            calibration_id=capture.capture.calibration_id,
            capture_ids={role: capture._identity(role).capture_id for role in "AB"},
            after_local_us=barrier,
            requested_monotonic_ns=monotonic_ns(),
        )
        self.retain({"time02_pulse_intervention_requested": self.intervention_request.model_dump()})
        try:
            async with asyncio.timeout(3):
                raw = await self.provider.intervene_pulse(
                    self.intervention_request.model_copy(deep=True)
                )
            if type(raw) is not bytes or not 0 < len(raw) <= 8192:
                raise ValueError(
                    "TIME-02 trusted pulse intervention evidence is missing or oversized"
                )
            text = raw.decode("utf-8")
            PulseInterventionReceipt.model_validate(
                json.loads(text, object_pairs_hook=unique_object)
            )
            digest = _sha(raw)
            self.retain({"time02_pulse_intervention_bytes": text, "sha256": digest})
            self.intervention_source = raw, digest
        finally:
            self.intervention_ready.set()
        return await super().original_report()

    async def review_invalidity(self, raw, snapshot, acknowledgements, *, expected_sha256):
        async with asyncio.timeout(3):
            await self.intervention_ready.wait()
        if self.intervention_source is None:
            raise ValueError("TIME-02 requires authenticated pulse intervention evidence")
        intervention, digest = self.intervention_source
        return await asyncio.to_thread(
            verify_invalid_epoch,
            raw,
            snapshot,
            acknowledgements,
            intervention,
            expected_sha256=expected_sha256,
            intervention_sha256=digest,
            request=self.intervention_request,
        )


async def run_c4(provider, execution, run, case, radio, adapter):
    """Execute the normal-load expiry and recovery cohort with one protected RF owner."""
    if case["group"] != "C4" or case["variant"] != "expired_mapping":
        raise ValueError("TIME-02 requires the authored expiry cohort")
    await _run_numbered_invalidation(
        NumberedExpiryOwner, provider, execution, run, case, radio, adapter
    )


async def run_c3(provider, execution, run, case, radio, adapter):
    """Execute one authorized missing or extra rising-edge intervention."""
    if case["group"] != "C3" or case["variant"] not in ("missing_edge", "extra_edge"):
        raise ValueError("TIME-02 requires the authored pulse intervention cohort")
    await _run_numbered_invalidation(
        NumberedInvalidityOwner, provider, execution, run, case, radio, adapter
    )


async def _run_numbered_invalidation(owner_class, provider, execution, run, case, radio, adapter):
    from .radio_runs import _NumberedRadioLifecycle

    if (
        case["condition"] != "normal"
        or case["message_count"] != 10
        or case["security"] != "aes128_gcm"
    ):
        raise ValueError("TIME-02 requires the authored normal-load ten-member protected cohort")
    request = request_for(case)
    owner = owner_class(provider, execution.ledger, run, case, radio, adapter, request)
    expiry = case["group"] == "C4"
    evidence_key = "time02_expiry_cohort" if expiry else "time02_invalidity_cohort"
    purpose = "time02_c4_owned_member" if expiry else "time02_c3_owned_member"
    assertion = (
        "numbered_clock_expiry_and_recovery" if expiry else "numbered_clock_invalidity_and_recovery"
    )
    lifecycle = _NumberedRadioLifecycle(
        ready=owner.ready,
        before_member=owner.before_member,
        observe=owner.observe,
        fence=owner.fence,
        expected_count=10,
    )

    async def child(request, numbered):
        return await execution.matrix_radio_child(
            run, case, request, radio, adapter, purpose, numbered=numbered
        )

    async def owned_child(request, numbered):
        return await owner.run_child(child, request, numbered)

    evidence = {"required": 10}
    try:
        cohort = await content_series.run_protection_series(
            radio, request, 10, owned_child, owner.retain, _lifecycle=lifecycle
        )
        try:
            if (lifecycle.fence_result or {}).get("confirmed") is not True:
                raise ValueError("TIME-02 clock cleanup could not be confirmed")
            evidence["recovery_review"] = await owner.reconcile(cohort)
        except (OSError, ValueError) as exc:
            evidence["reason"] = str(exc)
        passed = "recovery_review" in evidence
        case.update(
            status="completed",
            assessment="pass" if passed else "inconclusive",
            reason=evidence.get("reason"),
            cleanup_verified=cohort["cleanup_verified"]
            and (lifecycle.fence_result or {}).get("confirmed") is True,
            assertions=[
                {
                    "code": assertion,
                    "outcome": "pass" if passed else "inconclusive",
                }
            ],
        )
    finally:
        evidence.update(
            members=list(owner.members.values()),
            exclusions=owner.excluded,
            **(
                {"expired_capture": owner.expired_receipt, "expired_epoch": owner.expiry_report}
                if expiry
                else {
                    "invalidated_capture": owner.expired_receipt,
                    "invalidated_epoch": owner.expiry_report,
                }
            ),
            paired_unmapped_readbacks=list(owner.recovery_window.values()),
            unmapped_member_sha256=owner.recovery_digests,
        )
        case.setdefault("measurements", {})[evidence_key] = evidence
        owner.retain({evidence_key: evidence, "sha256": _sha(_canonical(evidence))})
