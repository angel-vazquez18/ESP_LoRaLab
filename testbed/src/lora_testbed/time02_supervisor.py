"""Private mount for a reviewed, pre-owned TIME-02 capture and its local source custody."""

import asyncio
import hashlib
import json
import sqlite3
from collections.abc import Awaitable, Callable

from pydantic import TypeAdapter

from . import clock_analysis as clock
from .clock_rf_evidence import radio_clock_context
from .control_v2 import UUID
from .experiments_v2 import SHA256
from .live_clock import ClockContext, Role, VoiceObservation
from .models import StrictModel
from .time02_acquisition import (
    MAX_INSTRUMENT_BYTES,
    _Binding,
    _canonical,
    _open,
    project_activated_voice,
)
from .time02_live_adapter import ClockAcquisitionError, Time02LiveCapture
from .time02_verified_archive import (
    ACTIVATION_ACK_FORMAT,
    INSTALL_ACK_FORMAT,
    Kind,
    ObserverID,
    ObserverReceipt,
    VerifiedArchiveCustody,
    make_observer_receipt,
    open_verified_archive,
)
from .v2 import unique_object

_RUNTIME_FIELDS = {
    "ready",
    "blockers",
    "status",
    "assessment",
    "reason",
    "run_ids",
    "assertions",
    "measurements",
    "cleanup_verified",
    "voice_run_id",
}
_CHILD = TypeAdapter(UUID)
_DIGEST = TypeAdapter(SHA256)
_LEGACY_OBSERVER = object()


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def case_sha256(case):
    """Identify the complete authored case independently of mutable procedure progress."""
    return _sha(_canonical({k: v for k, v in case.items() if k not in _RUNTIME_FIELDS}))


def preparation_sha256(capture):
    return _sha(
        _canonical(
            {
                "context": capture.context.model_dump(),
                "bindings": capture.bindings,
                "preparations": {role: p.model_dump() for role, p in capture.prepared.items()},
                "calibration": capture.capture.model_dump(),
                "supplement_sha256": capture.schema,
            }
        )
    )


class BenchReview(StrictModel):
    """An in-process board supervisor supplies these digests from its reviewed originals."""

    case_sha256: SHA256
    preparation_sha256: SHA256
    board_wiring_sha256: SHA256
    peer_ownership_sha256: SHA256
    instrument_sha256: SHA256
    applied_load_sha256: SHA256 | None = None


class SourceObservation(StrictModel):
    """Complete observation read by the work owner from its exact local child/source record."""

    child_id: UUID
    observer_id: ObserverID
    context: ClockContext
    bindings: dict[Role, _Binding]
    kind: Kind
    observation: clock.Observation | VoiceObservation


def _schema(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS time02_supervised_captures (
            calibration_id TEXT PRIMARY KEY, procedure_id TEXT NOT NULL, case_id TEXT NOT NULL,
            review BLOB NOT NULL, wiring BLOB NOT NULL, peer BLOB NOT NULL, load BLOB,
            state TEXT NOT NULL, snapshot BLOB, raw BLOB, companion BLOB,
            raw_sha256 TEXT, companion_sha256 TEXT);
        CREATE TABLE IF NOT EXISTS time02_install_acknowledgements (
            calibration_id TEXT PRIMARY KEY, receipt BLOB NOT NULL, sha256 TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS time02_supervised_epochs (
            capture_id TEXT PRIMARY KEY, boot_id TEXT NOT NULL, calibration_id TEXT NOT NULL,
            fenced INTEGER NOT NULL);
        CREATE UNIQUE INDEX IF NOT EXISTS time02_unfenced_boot
            ON time02_supervised_epochs(boot_id) WHERE fenced=0;
        CREATE TABLE IF NOT EXISTS time02_supervised_observers (
            calibration_id TEXT NOT NULL, child_id TEXT NOT NULL, observer_id TEXT NOT NULL,
            source BLOB NOT NULL, receipt BLOB NOT NULL,
            PRIMARY KEY (child_id, observer_id), UNIQUE(calibration_id, observer_id));
    """)


def _peer_receipts(capture, raw):
    """Check both local setup exchanges and retain their public acknowledgements."""
    try:
        if len(raw) > 65536:
            raise ValueError
        traces = json.loads(raw, object_pairs_hook=unique_object)
        if set(traces) != {"A", "B"}:
            raise ValueError
        key_sets, retained = set(), {}
        for role, peer in (("A", "B"), ("B", "A")):
            # A bounded retry repeats the same owned command. Its acknowledgement is unique.
            trace = traces[role]
            if not isinstance(trace, list) or not 2 <= len(trace) <= 4:
                raise ValueError
            command, reply = trace[0]["record"], trace[-1]["record"]
            command_id = _CHILD.validate_python(command["command_id"], strict=True)
            key_set_id = _CHILD.validate_python(command["key_set_id"], strict=True)
            key_sets.add(key_set_id)
            seq = command["command_seq"]
            tick = reply["uptime_us"]
            if (
                type(seq) is not int
                or not 0 <= seq < 2**32
                or type(tick) is not int
                or not 0 <= tick <= capture.adapter.current(capture.bindings[role]).health.uptime_us
            ):
                raise ValueError
            common = {
                "command_id": command_id,
                "command_seq": seq,
                "run_id": capture.context.run_id,
                "key_set_id": key_set_id,
                "source_role": role,
                "key_material_included": False,
            }
            expected = {
                **common,
                "kind": "session.setup",
                "client_id": capture.prepared[role].owner_id,
                "target_boot_id": capture.bindings[role]["boot_id"],
                "session_id": capture.context.session_id,
                "security": "aes128_gcm",
                "peer_device_id": capture.bindings[peer]["device_id"],
                "peer_boot_id": capture.bindings[peer]["boot_id"],
                "keys_provided": True,
                "replayable_command": False,
            }
            accepted = {
                **common,
                "kind": "session.setup.result",
                "uptime_us": tick,
                "device_id": capture.bindings[role]["device_id"],
                "boot_id": capture.bindings[role]["boot_id"],
                "ok": True,
                "error": None,
                "result": {"state": "idle", "session_id": capture.context.session_id},
            }
            expected_trace = [
                {"direction": "host_to_node", "record": expected} for _ in trace[:-1]
            ] + [{"direction": "node_to_host", "record": accepted}]
            if _canonical(trace) != _canonical(expected_trace):
                raise ValueError
            retained[role] = accepted
        if len(key_sets) != 1:
            raise ValueError
        return retained
    except (KeyError, TypeError, ValueError, RecursionError):
        raise ValueError("TIME-02 lacks paired successful owned session receipts") from None


class Time02Supervisor:
    """Mount one prepared case. Neither requests nor device advertisements instantiate this.

    The trusted owner supplies its board/peer review, prepared capture and local workload.
    The workload submits only IDs. read_observer must load the independent child source
    using both IDs, including its actual context and bindings. The owner keeps responsibility
    for RF/session shutdown. This mount only admits and fences the clock transaction.
    """

    def __init__(
        self,
        capture: Time02LiveCapture,
        *,
        review: BenchReview,
        board_wiring: bytes,
        peer_ownership: bytes,
        read_observer: Callable[[str, str], SourceObservation],
        work: Callable[[Callable[[str, str], Awaitable[dict]]], Awaitable[None]],
        applied_load: bytes | None = None,
    ):
        self.capture = capture
        self.review = review.model_copy(deep=True)
        self.board_wiring = board_wiring
        self.peer_ownership = peer_ownership
        self.applied_load = applied_load
        self.read_observer = read_observer
        self.work = work

    def check_preparation(
        self, case, bindings, *, custody_db=None, numbered_expiry_case=False,
        numbered_invalidity_case=False, numbered_reset_case=False, voice03_fixed_source=False,
        voice04_continuous=False,
    ):
        c, review = self.capture, self.review
        group = case.get("group")
        if sum((numbered_expiry_case, numbered_invalidity_case, numbered_reset_case)) > 1:
            raise ValueError("TIME-02 recovery must bind one authored case")
        allowed_groups = ("C1", "C2")
        if numbered_expiry_case:
            allowed_groups = ("C4",)
        elif numbered_invalidity_case:
            allowed_groups = ("C3",)
        elif numbered_reset_case:
            allowed_groups = ("C5",)
        if voice04_continuous:
            if (
                voice03_fixed_source
                or numbered_expiry_case
                or numbered_invalidity_case
                or numbered_reset_case
                or case.get("driver") != "voice04_microphone"
                or case.get("source") != "microphone"
                or case.get("direction") not in ("A_TO_B", "B_TO_A")
                or type(case.get("sample_count")) is not int
                or case["sample_count"] != 24_000
                or type(case.get("message_bytes")) is not int
                or case["message_bytes"] != 1_200
            ):
                raise ValueError("VOICE-04 requires the exact authored microphone clock scope")
            _DIGEST.validate_python(case.get("plan_sha256"), strict=True)
            requested_radio, requested_link = case["requested_settings"], case["requested_link"]
        elif voice03_fixed_source:
            if (
                numbered_expiry_case
                or numbered_invalidity_case
                or numbered_reset_case
                or case.get("driver") != "sustained_voice"
                or group not in {"C1", "C2", "C3"}
                or case.get("message_bytes") != 1200
                or case.get("message_count") != 20
                or case.get("producer_duration_ms") != 60_000
                or case.get("drain_cap_ms") != 30_000
            ):
                raise ValueError("VOICE-03 requires the exact authored fixed-rate clock scope")
            requested_radio, requested_link = case["radio"], case["link"]
        elif case.get("driver") != "time02_acquisition" or group not in allowed_groups:
            raise ValueError("TIME-02 intervention and fresh recovery require a case owner")
        else:
            if (group, case.get("condition")) == ("C2", "loaded"):
                declaration = case.get("load_profile") or {}
                if (
                    c.representative_load is None
                    or declaration.get("kind") != "processing"
                    or declaration.get("profile_sha256") != c.representative_load.profile_sha256
                ):
                    raise ValueError(
                        "TIME-02 requires an authenticated observation of the declared active load "
                        "overlapping this capture and RF workload"
                    )
            elif case.get("condition") != "normal" or group == "C2":
                raise ValueError(
                    "TIME-02 requires an authenticated observation of the declared active load "
                    "overlapping this capture and RF workload"
                )
            requested_radio, requested_link = case["requested_settings"], case["requested_link"]
        if case_sha256(case) != review.case_sha256:
            raise ValueError("TIME-02 reviewed workload differs from the selected case")
        if bindings != c.bindings or preparation_sha256(c) != review.preparation_sha256:
            raise ValueError("TIME-02 trusted preparation differs from the current clock epoch")
        if (case.get("condition") == "loaded") != (review.applied_load_sha256 is not None):
            raise ValueError("TIME-02 requires matched evidence for the applied load")
        sources = [
            (self.board_wiring, review.board_wiring_sha256),
            (self.peer_ownership, review.peer_ownership_sha256),
            (c.instrument, review.instrument_sha256),
        ]
        if review.applied_load_sha256 is not None:
            sources.append((self.applied_load, review.applied_load_sha256))
        for raw, digest in sources:
            if (
                type(raw) is not bytes
                or not 0 < len(raw) <= MAX_INSTRUMENT_BYTES
                or _sha(raw) != digest
            ):
                raise ValueError(
                    "TIME-02 reviewed wiring, peer, load or instrument source is missing or changed"
                )
        if not callable(self.read_observer) or not callable(self.work):
            raise ValueError("TIME-02 lacks an owned workload and independent observer source")
        c.check_preparation()
        applied = {}
        for role, binding in bindings.items():
            health = c.adapter.current(binding).health
            if not health.security_ready:
                raise ValueError("TIME-02 requires the prepared protected RF session on both nodes")
            applied[role] = {
                "radio": health.radio,
                "link": health.link,
                "config_revision": health.config_revision,
            }
        if (
            radio_clock_context(
                {
                    "id": c.context.run_id,
                    "session_id": c.context.session_id,
                    "applied_settings": applied,
                }
            )
            != c.context
        ):
            raise ValueError("TIME-02 current configuration differs from the trusted capture")
        for readback in applied.values():
            actual_radio = dict(readback["radio"])
            actual_radio.pop("ldro_enabled")
            if actual_radio != requested_radio or readback["link"] != requested_link:
                raise ValueError("TIME-02 applied radio or link differs from the reviewed workload")
        if custody_db is not None:
            known = custody_db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='time02_supervised_epochs'"
            ).fetchone()
            if (
                known
                and custody_db.execute(
                    "SELECT 1 FROM time02_supervised_epochs WHERE "
                    "(fenced=0 AND boot_id IN (?, ?)) OR capture_id IN (?, ?) "
                    "OR calibration_id=? LIMIT 1",
                    (
                        c.capture.a.identity.boot_id,
                        c.capture.b.identity.boot_id,
                        c.capture.a.identity.capture_id,
                        c.capture.b.identity.capture_id,
                        c.capture.calibration_id,
                    ),
                ).fetchone()
            ):
                raise ValueError("TIME-02 capture already used or previous clock fence unconfirmed")
        return _peer_receipts(c, self.peer_ownership)

    async def execute(
        self,
        ledger,
        run,
        case,
        adapter,
        *,
        finalize_case=True,
        confirm_rf_uptime=False,
        numbered_expiry_case=False,
        expect_natural_expiry=False,
        numbered_invalidity_case=False,
        review_invalidity=None,
        numbered_reset_case=False,
        voice03_fixed_source=False,
        voice04_continuous=False,
    ):
        c, db = self.capture, ledger.db
        if c.adapter is not adapter:
            raise ValueError("TIME-02 acquisition requires the same managed adapter")
        recovery_case = numbered_expiry_case or numbered_invalidity_case or numbered_reset_case
        if (
            (expect_natural_expiry and not numbered_expiry_case)
            or (review_invalidity is not None and (
                not numbered_invalidity_case or not callable(review_invalidity)
            ))
            or (recovery_case and (finalize_case or not confirm_rf_uptime))
            or (voice03_fixed_source and (
                recovery_case or finalize_case or run.get("catalog_id") != "VOICE-03"
            ))
            or (voice04_continuous and (
                voice03_fixed_source
                or recovery_case
                or finalize_case
                or run.get("catalog_id") != "VOICE-04"
                or run.get("mode") != "hardware"
                or not isinstance(run.get("cases"), list)
                or len(run["cases"]) != 1
                or run["cases"][0] != case
            ))
        ):
            raise ValueError(
                "Clock recovery or voice capture is outside its authored procedure"
            )
        peer_receipts = self.check_preparation(
            case,
            run["physical_bindings"],
            custody_db=db,
            numbered_expiry_case=numbered_expiry_case,
            numbered_invalidity_case=numbered_invalidity_case,
            numbered_reset_case=numbered_reset_case,
            voice03_fixed_source=voice03_fixed_source,
            voice04_continuous=voice04_continuous,
        )
        post_radio_scope = (
            (case["direction"][0], case["message_bytes"]) if voice04_continuous else None
        )
        c.bind_protected_workload(post_radio_scope=post_radio_scope)
        epoch = c.capture.calibration_id
        _schema(db)
        # An interrupted process leaves its durable boot reservations in place. A new
        # instance, another connection or a retry cannot silently reuse an unfenced boot.
        try:
            with db:
                db.execute(
                    "INSERT INTO time02_supervised_captures "
                    "(calibration_id, procedure_id, case_id, review, wiring, peer, load, state) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, 'active')",
                    (
                        epoch,
                        run["id"],
                        case["id"],
                        _canonical(self.review.model_dump()),
                        self.board_wiring,
                        _canonical(peer_receipts),
                        self.applied_load,
                    ),
                )
                for node in (c.capture.a, c.capture.b):
                    db.execute(
                        "INSERT INTO time02_supervised_epochs VALUES (?, ?, ?, 0)",
                        (node.identity.capture_id, node.identity.boot_id, epoch),
                    )
        except sqlite3.IntegrityError:
            raise ValueError(
                "TIME-02 capture already used or previous clock fence unconfirmed"
            ) from None

        accepting = False
        observed_count = 0

        async def observe(child_id, observer_id):
            nonlocal observed_count
            if observed_count >= clock.MAX_OBSERVATIONS:
                raise ValueError("time02_observation_limit_reached")
            if not accepting:
                raise ValueError("time02_observer_outside_supervised_work")
            child_id = _CHILD.validate_python(child_id, strict=True)
            src = SourceObservation.model_validate(self.read_observer(child_id, observer_id))
            if (
                (src.child_id, src.observer_id) != (child_id, observer_id)
                or src.context != c.context
                or {r: b.model_dump() for r, b in src.bindings.items()} != c.bindings
            ):
                raise ValueError("time02_observer_source_binding_mismatch")
            if voice04_continuous:
                _voice04_observation(c, run["id"], case["direction"][0], src, observed_count)
            receipt = make_observer_receipt(src.kind, src.context, src.observation)
            # Retain what the workload owner actually read independently of a projected row
            # or any archive it will later seal, including observations that get excluded.
            with db:
                db.execute(
                    "INSERT INTO time02_supervised_observers VALUES (?, ?, ?, ?, ?)",
                    (
                        epoch,
                        child_id,
                        observer_id,
                        _canonical(src.model_dump()),
                        _canonical(receipt.model_dump()),
                    ),
                )
            observed_count += 1
            if src.kind == "rf" and confirm_rf_uptime:
                return await c.project_frame(
                    src.observation, observer_id=observer_id, confirm_uptime=True
                )
            if voice04_continuous:
                return await c.project_voice(
                    src.observation, observer_id=observer_id, confirm_uptime=True
                )
            project = c.project_frame if src.kind == "rf" else c.project_voice
            return await project(src.observation, observer_id=observer_id)

        async def run_work(active):
            nonlocal accepting
            accepting = True
            try:
                await self.work(observe)
                if voice04_continuous and (c.radio_retirement is None or observed_count != 1):
                    raise ClockAcquisitionError("voice04_clock_lifecycle_incomplete")
                if voice03_fixed_source or voice04_continuous:
                    async with c._lock:
                        await c._lookup_pair(c._last_maps)
            finally:
                accepting = False

        raw = companion = install_receipt = None
        state = "partial"
        try:
            try:
                raw = await c.run(run_work, timeout_s=125)
            except ClockAcquisitionError as exc:
                expired = expect_natural_expiry and str(exc) == "calibration_expired"
                invalid = review_invalidity is not None and str(exc) == "clock_capture_bad_interval"
                if not (expired or invalid):
                    raise
                from .time02_expiry_evidence import ExpiryEvidenceDigests, verify_expired_epoch

                raw = c.archive()
                expiry_snapshot = _canonical(c.snapshot())
                expiry_ack = c.install_acknowledgements(raw)
                digests = ExpiryEvidenceDigests(
                    archive_sha256=_sha(raw),
                    snapshot_sha256=_sha(expiry_snapshot),
                    install_acknowledgements_sha256=_sha(expiry_ack),
                )
                if expired:
                    archive = await asyncio.to_thread(
                        verify_expired_epoch,
                        raw,
                        expiry_snapshot,
                        expiry_ack,
                        expected_sha256=digests,
                    )
                    state = "expired_verified"
                else:
                    archive = await review_invalidity(
                        raw, expiry_snapshot, expiry_ack, expected_sha256=digests
                    )
                    state = "invalidity_verified"
            else:
                if expect_natural_expiry or review_invalidity is not None:
                    raise ValueError("TIME-02 did not observe the expected clock invalidation")
                raw, companion = await asyncio.to_thread(c.verified_archive)
                custody = _custody(db, epoch, _sha(raw), _sha(companion))
                archive = await asyncio.to_thread(
                    open_verified_archive, raw, companion, custody=custody
                )
                if c.activation_receipt_versions:
                    install_receipt = c.install_acknowledgements(raw)
                    await asyncio.to_thread(
                        archive.verify_install_activations,
                        json.loads(install_receipt),
                        expected_sha256=_sha(install_receipt),
                    )
                state = "verified"
        finally:
            accepting = False
            if raw is None:
                try:
                    raw = c.archive()
                except ValueError:
                    pass
            snapshot = c.snapshot()
            use_voice_activations = voice04_continuous and c.activation_receipt_versions == {
                "A": 1, "B": 1,
            }
            if use_voice_activations:
                snapshot["voice04_activation_chain_version"] = 1
            cleanup = snapshot["cleanup"]
            released = [
                r
                for r in ("A", "B")
                if "attached_work" not in cleanup
                and cleanup.get("representative_load", {}).get("confirmed", True)
                and (
                    r not in snapshot["attempted_roles"]
                    or (
                        cleanup.get(r, {}).get("confirmed") is True
                        and cleanup[r].get("evidence_complete") is True
                    )
                )
            ]
            raw_sha = _sha(raw) if raw else None
            companion_sha = _sha(companion) if companion else None
            if install_receipt is None:
                install_receipt = c.install_acknowledgements(raw)
            install_sha = _sha(install_receipt)
            with db:
                db.execute(
                    "INSERT INTO time02_install_acknowledgements VALUES (?, ?, ?)",
                    (epoch, install_receipt, install_sha),
                )
                db.execute(
                    "UPDATE time02_supervised_captures SET state=?,snapshot=?,raw=?,companion=?,"
                    "raw_sha256=?,companion_sha256=? WHERE calibration_id=?",
                    (state, _canonical(snapshot), raw, companion, raw_sha, companion_sha, epoch),
                )
                db.executemany(
                    "UPDATE time02_supervised_epochs SET fenced=1 WHERE capture_id=?",
                    [(getattr(c.capture, r.lower()).identity.capture_id,) for r in released],
                )
            observed = snapshot["acquisition"]["observations"]
            valid = sum(row["valid"] is True for row in observed)
            receipt = {
                "state": state,
                "calibration_id": epoch,
                "bindings": c.bindings,
                "context": c.context.model_dump(),
                "review": self.review.model_dump(),
                "archive_sha256": raw_sha,
                "companion_sha256": companion_sha,
                "cleanup": cleanup,
                "failure": snapshot["failure"],
                "snapshot_sha256": _sha(_canonical(snapshot)),
                "install_acknowledgements_sha256": install_sha,
                **({"voice04_activation_chain_version": 1} if use_voice_activations else {}),
                **(
                    {"protected_radio_retirement": snapshot["protected_radio_retirement"]}
                    if "protected_radio_retirement" in snapshot
                    else {}
                ),
                "live_observations": {
                    "total": len(observed),
                    "valid": valid,
                    "excluded": len(observed) - valid,
                },
            }
            measurements = case.setdefault("measurements", {})
            measurements["time02_capture"] = receipt
            if recovery_case:
                measurements.setdefault("time02_capture_epochs", []).append(receipt)
            ledger.append(run["id"], case["id"], {"time02_acquisition": receipt})
        if finalize_case:
            case.update(
                status="completed",
                assessment="inconclusive",
                reason="Clock acquisition retained. Authored RF cohort assessment remains pending.",
            )
        return archive


def _voice04_observation(capture, voice_id, sender_role, source, observed_count):
    proof = capture.radio_retirement
    voice = source.observation
    if (
        proof is None
        or observed_count
        or (source.kind, source.child_id, source.observer_id)
        != ("voice", capture.context.run_id, voice_id)
        or not isinstance(voice, VoiceObservation)
        or voice.clip_id != voice_id
        or voice.sender_role != sender_role
        or voice.capture_start is None
        or voice.playback_completion is None
    ):
        raise ValueError("voice04_observation_lacks_owned_clock_lifecycle")
    sender = voice.sender_role
    receiver = "B" if sender == "A" else "A"
    capture_phase, playback_phase = voice.capture_start, voice.playback_completion
    if (
        capture_phase.clock.model_dump() != capture._identity(sender).model_dump()
        or playback_phase.clock.model_dump() != capture._identity(receiver).model_dump()
        or capture_phase.local_us >= proof["roles"][sender]["terminal_reply_uptime_us"]
        or playback_phase.local_us <= proof["roles"][receiver]["clock_lookup_uptime_us"]
    ):
        raise ValueError("voice04_observation_outside_owned_audio_boundaries")


def load_install_acknowledgements(db, calibration_id, *, expected_sha256):
    """Verify the private terminal receipt against the procedure ledger and stored original."""
    try:
        row = db.execute(
            "SELECT a.receipt,a.sha256,c.raw,c.raw_sha256 FROM time02_install_acknowledgements a "
            "JOIN time02_supervised_captures c USING(calibration_id) WHERE a.calibration_id=?",
            (calibration_id,),
        ).fetchone()
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc):
            raise
        row = None
    if row is None:
        raise ValueError("missing_time02_install_acknowledgements")
    blob, digest, original, original_digest = row
    if not isinstance(blob, bytes) or _sha(blob) != digest or digest != expected_sha256:
        raise ValueError("time02_install_acknowledgements_digest_mismatch")
    receipt = json.loads(blob, object_pairs_hook=unique_object)
    if (
        not isinstance(receipt, dict)
        or receipt.get("format") not in (INSTALL_ACK_FORMAT, ACTIVATION_ACK_FORMAT)
        or receipt.get("calibration_id") != calibration_id
        or not isinstance(original, bytes)
        or _sha(original) != original_digest
        or receipt.get("acquisition_sha256") != original_digest
    ):
        raise ValueError("time02_install_acknowledgements_original_mismatch")
    return receipt


def _custody(db, epoch, raw_sha, companion_sha):
    rows = db.execute(
        "SELECT observer_id, receipt FROM time02_supervised_observers WHERE calibration_id=?",
        (epoch,),
    )
    return VerifiedArchiveCustody(
        acquisition_sha256=raw_sha,
        companion_sha256=companion_sha,
        observers={key: ObserverReceipt.model_validate_json(raw) for key, raw in rows},
    )


def expiry_case_exports(db, run, case):
    """Return the original pinned clock files of a selected recovery case."""
    receipts = (case.get("measurements") or {}).get("time02_capture_epochs", [])
    if not receipts or len(receipts) > 2:
        return ()
    return _clock_case_files(db, run, case, receipts)


def loaded_case_exports(db, run, case):
    """Return a selected C2 case's original processing workload and clock custody."""
    receipt = (case.get("measurements") or {}).get("time02_capture")
    if run.get("catalog_id") != "TIME-02" or case.get("group") != "C2" or not receipt:
        return ()
    files = _clock_case_files(db, run, case, [receipt])
    row = db.execute(
        "SELECT load FROM time02_supervised_captures "
        "WHERE calibration_id=? AND procedure_id=? AND case_id=?",
        (receipt["calibration_id"], run["id"], case["id"]),
    ).fetchone()
    if row is None or not isinstance(row[0], bytes) or (
        _sha(row[0]) != receipt["review"]["applied_load_sha256"]
    ):
        raise ValueError("TIME-02 reviewed processing load failed its saved SHA-256 check")
    snapshot = json.loads(
        dict(files)["time02-epoch-1/snapshot.json"], object_pairs_hook=unique_object
    )
    load = snapshot["representative_load"]
    profile = json.loads(row[0], object_pairs_hook=unique_object)
    if load["profile_sha256"] != _sha(_canonical(profile)):
        raise ValueError("TIME-02 processing progress differs from the selected profile")
    audit = (case["measurements"].get("time02_cohort") or {}).get("representative_load")
    if audit is not None and (
        _sha(_canonical(load["original_exchanges"])) != audit["original_exchanges_sha256"]
    ):
        raise ValueError("TIME-02 processing progress differs from the original audit")
    return [*files, ("time02-epoch-1/processing-load-profile.json", row[0])]


def _clock_case_files(db, run, case, receipts):
    assets = []
    for ordinal, receipt in enumerate(receipts, start=1):
        epoch = receipt["calibration_id"]
        row = db.execute(
            "SELECT state,snapshot,raw,companion,raw_sha256,companion_sha256 "
            "FROM time02_supervised_captures WHERE calibration_id=? AND procedure_id=? "
            "AND case_id=?",
            (epoch, run["id"], case["id"]),
        ).fetchone()
        if row is None:
            raise ValueError("TIME-02 original case capture is missing")
        state, snapshot, raw, companion, raw_sha, companion_sha = row
        if (
            state != receipt["state"]
            or raw_sha != receipt["archive_sha256"]
            or companion_sha != receipt["companion_sha256"]
        ):
            raise ValueError("TIME-02 case capture differs from its retained receipt")
        prefix = f"time02-epoch-{ordinal}/"
        for name, content, digest in (
            ("snapshot.json", snapshot, receipt["snapshot_sha256"]),
            ("acquisition.json", raw, raw_sha),
            ("verified-companion.json", companion, companion_sha),
        ):
            if content is None and digest is None:
                continue
            if not isinstance(content, bytes) or _sha(content) != digest:
                raise ValueError("TIME-02 case export failed its saved SHA-256 check")
            assets.append((prefix + name, content))
        if raw is not None:
            acknowledgements = load_install_acknowledgements(
                db, epoch, expected_sha256=receipt["install_acknowledgements_sha256"]
            )
            assets.append((prefix + "install-acknowledgements.json", _canonical(acknowledgements)))
    return assets


def load_voice_receiver_epoch(db, *, procedure_id, case_id, calibration_id, context, bindings):
    """Load the exact stopped epoch pinned by the originating procedure case."""
    try:
        row = db.execute(
            "SELECT c.state,c.raw,c.companion,c.raw_sha256,c.companion_sha256,p.document "
            "FROM time02_supervised_captures c JOIN procedure_runs_v2 p ON p.id=c.procedure_id "
            "WHERE c.calibration_id=? AND c.procedure_id=? AND c.case_id=?",
            (calibration_id, procedure_id, case_id),
        ).fetchone()
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc):
            raise
        row = None
    if row is None or row[0] != "verified":
        raise ValueError("missing_verified_time02_receiver_window_epoch")
    _, raw, companion, raw_sha, companion_sha, document = row
    try:
        run = json.loads(document, object_pairs_hook=unique_object)
        [case] = [item for item in run["cases"] if item["id"] == case_id]
        receipt = case["measurements"]["time02_capture"]
        data = _open(raw, raw_sha)
        expected_context = ClockContext.model_validate(context)
        if (
            run["id"] != procedure_id
            or receipt["state"] != "verified"
            or receipt["calibration_id"] != calibration_id
            or receipt["archive_sha256"] != raw_sha
            or receipt["companion_sha256"] != companion_sha
            or data.context != expected_context
            or data.capture.calibration_id != calibration_id
            or {r: b.model_dump() for r, b in data.bindings.items()} != bindings
        ):
            raise ValueError
        custody = _custody(db, calibration_id, raw_sha, companion_sha)
        reader = open_verified_archive(raw, companion, custody=custody)
    except (KeyError, TypeError, ValueError, RecursionError):
        raise ValueError("invalid_verified_time02_receiver_window_epoch") from None
    return reader, {
        "procedure_id": procedure_id,
        "case_id": case_id,
        "calibration_id": calibration_id,
        "archive_sha256": raw_sha,
        "companion_sha256": companion_sha,
    }


def _voice_handoff_review(db, reader, epoch, observer_id, obs, raw_sha, companion_sha):
    """Bind the optional handoff diagnostic to an independent terminal case receipt."""
    try:
        row = db.execute(
            "SELECT p.document, c.case_id FROM time02_supervised_captures c "
            "JOIN procedure_runs_v2 p ON p.id=c.procedure_id WHERE c.calibration_id=?",
            (epoch,),
        ).fetchone()
        if row is None:
            raise ValueError("Missing procedure receipt")
        document, case_id = row
        cases = json.loads(document)["cases"]
        [case] = [item for item in cases if item["id"] == case_id]
        receipt = case["measurements"]["time02_capture"]
        if (
            receipt["calibration_id"] != epoch
            or receipt["state"] != "verified"
            or receipt["archive_sha256"] != raw_sha
            or receipt["companion_sha256"] != companion_sha
        ):
            raise ValueError("Mismatched procedure receipt")
        expected = receipt["install_acknowledgements_sha256"]
        acknowledgements = load_install_acknowledgements(db, epoch, expected_sha256=expected)
        report = reader.review_voice_handoffs(
            observer_id, obs, acknowledgements=acknowledgements, expected_sha256=expected
        )
    except (KeyError, TypeError, ValueError, sqlite3.Error):
        return {"status": "unavailable", "reason": "Verified handoff provenance is unavailable"}
    return {
        "status": "retained",
        "install_acknowledgements_sha256": report["install_acknowledgements_sha256"],
        "transition_count": len(report["transitions"]),
        "firmware_semantics": report["firmware_semantics"],
        "timing_exclusion": report["timing_exclusion"],
    }


def _voice04_retirement_custody(snapshot, receipt, data, raw_sha, companion_sha):
    try:
        saved = json.loads(snapshot, object_pairs_hook=unique_object)
        proof = saved["protected_radio_retirement"]
        expected = {
            "state": "verified",
            "calibration_id": data.capture.calibration_id,
            "archive_sha256": raw_sha,
            "companion_sha256": companion_sha,
            "snapshot_sha256": _sha(snapshot),
            "context": data.context.model_dump(),
            "bindings": {role: binding.model_dump() for role, binding in data.bindings.items()},
            "protected_radio_retirement": proof,
            "voice04_activation_chain_version": saved.get("voice04_activation_chain_version"),
        }
        if (
            not isinstance(receipt, dict)
            or _canonical({key: receipt.get(key) for key in expected}) != _canonical(expected)
            or proof["format"] != "time02_protected_radio_retirement_v1"
            or proof["calibration_id"] != data.capture.calibration_id
            or proof["run_id"] != data.context.run_id
            or proof["session_id"] != data.context.session_id
        ):
            raise ValueError
        _DIGEST.validate_python(proof["wire_sha256"], strict=True)
    except (KeyError, TypeError, ValueError, RecursionError):
        raise ValueError("voice04_retirement_custody_mismatch") from None
    return proof


def project_stored_observation(
    db, *, child_id, observer_id, kind, observation, context, bindings,
    voice04_receipt=_LEGACY_OBSERVER,
):
    """Replay one local child observation with its stopped capture and independent custody."""
    try:
        row = db.execute(
            "SELECT c.calibration_id, c.state, c.raw, c.companion, c.raw_sha256, "
            "c.companion_sha256, o.source, c.snapshot FROM time02_supervised_observers o "
            "JOIN time02_supervised_captures c ON c.calibration_id=o.calibration_id "
            "WHERE o.child_id=? AND o.observer_id=?",
            (child_id, observer_id),
        ).fetchone()
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc):
            raise
        row = None
    if row is None or row[1] != "verified":
        raise ValueError("missing_verified_time02_child_custody")
    epoch, _, raw, companion, raw_sha, companion_sha, source, snapshot = row
    src = SourceObservation.model_validate_json(source)
    if (
        (src.kind, src.child_id, src.observer_id) != (kind, child_id, observer_id)
        or src.context != ClockContext.model_validate(context)
        or {r: b.model_dump() for r, b in src.bindings.items()} != bindings
    ):
        raise ValueError("time02_observer_source_binding_mismatch")
    data = _open(raw, raw_sha)
    if (
        data.context != src.context
        or data.capture.calibration_id != epoch
        or {r: b.model_dump() for r, b in data.bindings.items()} != bindings
    ):
        raise ValueError("time02_archive_epoch_mismatch")
    custody = _custody(db, epoch, raw_sha, companion_sha)
    if make_observer_receipt(kind, src.context, src.observation) != custody.observers[observer_id]:
        raise ValueError("time02_observer_source_receipt_changed")
    reader = open_verified_archive(raw, companion, custody=custody)
    retirement_proof = None
    if voice04_receipt is not _LEGACY_OBSERVER or (
        kind == "voice"
        and isinstance(snapshot, bytes)
        and b'"protected_radio_retirement":' in snapshot
    ):
        if kind != "voice":
            raise ValueError("voice04_retirement_custody_mismatch")
        retirement_proof = _voice04_retirement_custody(
            snapshot, voice04_receipt, data, raw_sha, companion_sha
        )
    if kind == "voice":
        obs = VoiceObservation.model_validate(observation).model_copy(deep=True)
        # Audio endpoints alone carry no pulse IDs. Fill only those absent IDs from the
        # exact independently retained endpoint. The strict reader matches all other fields.
        for phase in ("capture_start", "playback_completion"):
            saved, incoming = getattr(src.observation, phase), getattr(obs, phase)
            if saved is not None and incoming is not None and incoming.clock.capture_id is None:
                incoming.clock.capture_id = saved.clock.capture_id
        use_activations = (
            retirement_proof is not None and voice04_receipt is not _LEGACY_OBSERVER
            and voice04_receipt.get("voice04_activation_chain_version") == 1
        )
        try:
            projected = reader.project_voice(observer_id, obs)
        except ValueError as exc:
            if (
                not use_activations or str(exc) != "observer_projection_no_longer_eligible"
            ):
                raise
            projected = {
                "valid": False,
                "reason": str(exc),
                "capture_start_to_playback_completion_us": None,
                "uncertainty_us": None,
                "phases": {},
            }
        if use_activations:
            try:
                expected = voice04_receipt["install_acknowledgements_sha256"]
                acknowledgements = load_install_acknowledgements(
                    db, epoch, expected_sha256=expected
                )
                activations = reader.verify_install_activations(
                    acknowledgements, expected_sha256=expected
                )
                latest = project_activated_voice(
                    data, obs, installs=reader._companion.installs, activations=activations,
                    active_uptime=reader._companion.active_uptime_us,
                )
                latest["handoff_review"]["install_acknowledgements_sha256"] = expected
                latest["handoff_review"]["paired_readback_projection_reason"] = projected["reason"]
                projected = latest
            except (KeyError, TypeError, ValueError, sqlite3.Error) as exc:
                projected = {
                    "valid": False,
                    "reason": projected["reason"] or "voice_mapping_activation_chain_unavailable",
                    "capture_start_to_playback_completion_us": None,
                    "uncertainty_us": None,
                    "phases": projected["phases"],
                    "handoff_review": {"status": "unavailable", "reason": str(exc)},
                }
        elif projected.get("reason") == "discontinuous_verified_mapping_coverage":
            projected["handoff_review"] = _voice_handoff_review(
                db, reader, epoch, observer_id, obs, raw_sha, companion_sha
            )
    elif kind == "rf":
        projected = reader.project_frame(observer_id, observation)
    else:
        raise ValueError("unknown_time02_observer_kind")
    return {
        **projected,
        "kind": kind,
        "calibration_id": epoch,
        "context": data.context.model_dump(),
        "raw": src.observation.model_dump(),
        "custody": {
            "child_id": child_id,
            "observer_id": observer_id,
            "calibration_id": epoch,
            "archive_sha256": raw_sha,
            "companion_sha256": companion_sha,
            "capture_sha256": data.capture_sha256,
            "instrument_evidence_sha256": data.capture.capture_bounds.evidence_sha256,
            "capture_ids": {r: getattr(data.capture, r.lower()).identity.capture_id for r in "AB"},
            **(
                {"protected_radio_retirement": retirement_proof}
                if retirement_proof is not None
                else {}
            ),
        },
    }
