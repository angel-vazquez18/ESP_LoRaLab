"""Read-only review of a selected SEC-02 case and its three retained radio archives."""

import csv
import io
import json
import re
from collections.abc import Mapping
from hashlib import sha256
from pathlib import PurePosixPath
from zipfile import BadZipFile, ZipFile
from zlib import error as ZipDataError

from pydantic import TypeAdapter

from . import fault_accounting, run_protocol_v2
from . import rf_events_v2 as rf
from .experiments_v2 import KnownDataPlan, known_data, ldro_enabled
from .frames_v2 import HEADER
from .packet_reassembly_evidence import assess_reassembly
from .session_keys import require_public_metadata
from .v2 import unique_object

_STAGES = ("before", "fault", "after")
_VARIANTS = {"C1": "ciphertext_bit", "C2": "tag_bit"}
_MAX_ARCHIVE_BYTES = 128 * 1024 * 1024
_ID = TypeAdapter(rf.RunID)


class _EvidenceGap(ValueError):
    def __init__(self, code, outcome="inconclusive"):
        self.code = code
        self.outcome = outcome


def _require(condition, code, *, outcome="inconclusive"):
    if not condition:
        raise _EvidenceGap(code, outcome)


def _digest(raw):
    return sha256(raw).hexdigest()


def _is_hash(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def _json(raw):
    document = json.loads(raw, object_pairs_hook=unique_object)
    require_public_metadata(document)
    return document


def _archive(raw, manifest_name, *, retain, problem, max_bytes=_MAX_ARCHIVE_BYTES):
    _require(isinstance(raw, bytes) and 0 < len(raw) <= max_bytes, problem)
    with ZipFile(io.BytesIO(raw)) as archive:
        infos = archive.infolist()
        names = set(archive.namelist())
        _require(
            len(names) == len(infos) <= 128
            and sum(item.file_size for item in infos) <= max_bytes
            and all(
                not item.is_dir()
                and not PurePosixPath(item.filename).is_absolute()
                and ".." not in PurePosixPath(item.filename).parts
                and "\\" not in item.filename
                for item in infos
            ),
            problem,
        )
        if retain is None:
            _require(
                not archive.comment
                and all(not info.comment and info.orig_filename == info.filename for info in infos),
                problem,
            )
        manifest_raw = archive.read(manifest_name)
        manifest = _json(manifest_raw)
        hashes = manifest["sha256"] if manifest_name == "manifest.json" else manifest
        _require(isinstance(hashes, dict) and names == set(hashes) | {manifest_name}, problem)
        files = {}
        for name, expected in hashes.items():
            _require(name != manifest_name and _is_hash(expected), problem)
            content = archive.read(name)
            _require(_digest(content) == expected, problem)
            if retain is None or name in retain:
                files[name] = content
    return files, manifest, _digest(manifest_raw)


def _selected_case(raw, *, audit_limit=None):
    files, manifest, manifest_digest = _archive(
        raw,
        "manifest.json",
        retain=None if audit_limit is not None else {"procedure.json", "evidence.jsonl"},
        problem="procedure_manifest",
        max_bytes=_MAX_ARCHIVE_BYTES if audit_limit is None else audit_limit,
    )
    procedure = _json(files["procedure.json"])
    scope = procedure["export_scope"]
    (case,) = procedure["cases"]
    action = _VARIANTS.get(case["group"])
    _require(
        manifest["record_version"] == 1
        and scope == manifest["scope"]
        and scope["case_id"] == case["id"]
        and _is_hash(scope["source_procedure_sha256"])
        and procedure["catalog_id"] == "SEC-02"
        and procedure["case_count"] == 1
        and procedure["status"] in {"completed", "failed", "cancelled", "interrupted"}
        and case["status"] == "completed"
        and case["driver"] == "fault_series"
        and action is not None
        and case["action"] == case["variant"] == action
        and re.fullmatch(rf"SEC-02-[0-9]{{3}}-{case['group']}-{action}", case["id"])
        and _ID.validate_python(procedure["id"], strict=True)
        and case["security"] == "aes128_gcm"
        and case["message_bytes"] == 64
        and case["target_ordinal"] == case["message_count"] == 1,
        "selected_sec02_case",
    )
    if audit_limit is not None:
        _require(case["direction"] in ("A_TO_B", "B_TO_A"), "selected_sec02_case")
        _audit_case_members(files, case["id"])
    (trial_id,) = case["trial_ids"]
    _ID.validate_python(trial_id, strict=True)
    matches = []
    for line in io.BytesIO(files["evidence.jsonl"]):
        row = _json(line)
        _require(
            (row["run_id"], row["case_id"]) == (procedure["id"], case["id"]),
            "procedure_evidence_binding",
        )
        if row["document"].get("trial_id"):
            matches.append(row["document"])
    _require(len(matches) == 1, "retained_trial_link")
    trial = matches[0]
    children = trial["children"]
    _require(
        trial["trial_id"] == trial_id
        and set(children) == set(trial["child_wire_sha256"]) == set(_STAGES)
        and len(set(children.values())) == 3
        and all(_ID.validate_python(identifier, strict=True) for identifier in children.values()),
        "retained_trial_link",
    )
    original_members = {
        name: manifest["sha256"][name] for name in ("procedure.json", "evidence.jsonl")
    }
    return procedure, case, trial, manifest_digest, original_members


def _audit_case_members(files, case_id):
    report = f"case-evidence/{case_id}/sec02-saved-rejection.json"
    permitted = {"procedure.json", "evidence.jsonl", "cases.csv", "provenance.json", report}
    _require(set(files) <= permitted, "unexpected_procedure_member")
    for name in ("provenance.json", report):
        if name in files:
            _json(files[name])
    if "cases.csv" in files:
        contents = files["cases.csv"].decode("utf-8")
        for row in csv.reader(io.StringIO(contents), strict=True):
            require_public_metadata(row)


def _audit_radio_archive(raw, identifier, expected_wire_sha256, limit):
    wire = f"{identifier}.ndjson"
    binary = {f"{identifier}.{kind}.bin" for kind in ("source", "recovered")}
    optional = {
        f"transfers/{role}.{extension}" for role in "AB" for extension in ("json", "ndjson")
    }
    files, manifest, _ = _archive(
        raw, "sha256.json", retain=None, problem="radio_manifest", max_bytes=limit
    )
    _require(set(files) <= {"run.json", wire} | binary | optional, "unexpected_radio_member")
    _require(
        _json(files["run.json"])["id"] == identifier and manifest.get(wire) == expected_wire_sha256,
        "radio_stage_binding",
    )
    for name in files.keys() & optional:
        if name.endswith(".json"):
            _json(files[name])
    for name in files.keys() & (optional | {wire}):
        if name.endswith(".ndjson"):
            for line in io.BytesIO(files[name]):
                _json(line)
    _require(
        all(len(files[name]) <= 64 for name in files.keys() & binary),
        "radio_payload_bound",
    )


def validate_attended_originals(procedure_zip, staged_archives, *, max_archive_bytes):
    """Validate every original member before retaining an externally supplied bundle."""
    try:
        _require(set(staged_archives) == set(_STAGES), "three_linked_radio_archives")
        procedure, case, trial, _, _ = _selected_case(procedure_zip, audit_limit=max_archive_bytes)
        originals = {}
        child_ids = trial["children"]
        for stage in _STAGES:
            identifier = child_ids[stage]
            raw = staged_archives[stage]
            _audit_radio_archive(
                raw, identifier, trial["child_wire_sha256"][stage], max_archive_bytes
            )
            originals[identifier] = raw
        identity = {
            "procedure_id": procedure["id"],
            "case_id": case["id"],
            "trial_id": trial["trial_id"],
            "group": case["group"],
            "direction": case["direction"],
        }
        return identity, child_ids, originals
    except _EvidenceGap as exc:
        raise ValueError(f"Invalid SEC-02 original archive ({exc.code}).") from None
    except (
        AttributeError,
        BadZipFile,
        EOFError,
        IndexError,
        KeyError,
        NotImplementedError,
        RecursionError,
        RuntimeError,
        TypeError,
        ValueError,
        ZipDataError,
        csv.Error,
    ):
        raise ValueError("Invalid or unsafe SEC-02 original archive.") from None


def _events(record, raw):
    expected = record["events"]
    _require(isinstance(expected, list) and 0 < len(expected) <= 4096, "radio_event_bound")
    positions, observed = {}, []
    for line in io.BytesIO(raw):
        row = _json(line)
        if row["direction"] != "node_event":
            continue
        role, frame = row["role"], row["record"]
        bound = record["physical_bindings"][role]
        event = rf.ADAPTER.validate_python(frame)
        previous, uptime = positions.get(role, (0, 0))
        _require(
            len(observed) < len(expected)
            and {"role": role, **frame} == expected[len(observed)]
            and (event.node_role, event.device_id, event.boot_id, event.run_id)
            == (role, bound["device_id"], bound["boot_id"], record["id"])
            and event.event_seq > previous
            and event.uptime_us >= uptime,
            "radio_event_binding",
        )
        positions[role] = (event.event_seq, event.uptime_us)
        observed.append(event)
    _require(len(observed) == len(expected), "radio_event_binding")
    return observed


def _child(raw, identifier, wire_digest, procedure):
    wire_name = f"{identifier}.ndjson"
    source_name = f"{identifier}.source.bin"
    recovered_name = f"{identifier}.recovered.bin"
    files, manifest, manifest_digest = _archive(
        raw,
        "sha256.json",
        retain={"run.json", wire_name, source_name, recovered_name},
        problem="radio_manifest",
    )
    record = _json(files["run.json"])
    source_hash = record["host_source_sha256"]
    _require(
        record["execution_schema_sha256"] == run_protocol_v2.schema_digest(),
        "unsupported_archived_execution_schema",
    )
    _require(
        record["id"] == identifier
        and record.get("wire_run_id", identifier) == identifier
        and "numbered_count" not in record
        and record["physical_bindings"] == procedure["physical_bindings"]
        and _is_hash(source_hash)
        and source_hash
        == record["host_sources"]["radio_runs.py"]
        == procedure["source_sha256"]["testbed/src/lora_testbed/radio_runs.py"],
        "radio_source_binding",
    )
    saved = record["saved_files"]
    _require(
        set(saved) == set(record["available_content"])
        and set(files)
        == {"run.json", wire_name, source_name}
        | ({recovered_name} if "recovered" in saved else set())
        and all(
            saved[kind] == {"sha256": manifest[name], "length_bytes": len(files[name])}
            for kind, name in {
                "wire": wire_name,
                "source": source_name,
                "recovered": recovered_name,
            }.items()
            if name in files
        )
        and wire_digest == manifest[wire_name] == record["wire_sha256"]
        and record["wire_bytes"] == len(files[wire_name]),
        "original_radio_files",
    )
    events = _events(record, files[wire_name])
    return (
        record,
        files[source_name],
        files.get(recovered_name),
        events,
        {
            "run_id": identifier,
            "archive_sha256": _digest(raw),
            "manifest_sha256": manifest_digest,
            "wire_sha256": wire_digest,
            "source_sha256": manifest[source_name],
        },
    )


def _rows(events, role, name):
    return [event for event in events if event.node_role == role and event.name == name]


def _one_event(events, role, name, code):
    rows = _rows(events, role, name)
    _require(len(rows) == 1, code)
    return rows[0]


def _summaries(record, events, expected):
    result = {}
    digest = _digest(expected)
    sender = record["sender"]
    for role in "AB":
        prepared = _one_event(events, role, "run.prepared", "terminal_summary_binding")
        terminal = _one_event(events, role, "run.summary", "terminal_summary_binding")
        bound = record["physical_bindings"][role]
        identity = record["identities"][role]
        summary = terminal.data
        settings = record["applied_settings"][role]
        _require(
            bound["role"] == role
            and identity["device_id"] == bound["device_id"]
            and identity["boot_id"] == bound["boot_id"]
            and identity["firmware_build_id"]
            and prepared.event_seq < terminal.event_seq
            and all(
                prepared.event_seq < event.event_seq < terminal.event_seq
                for event in events
                if event.node_role == role
                and event.name
                in {
                    "fault.applied",
                    "tx.attempt",
                    "rx.frame",
                    "rx.rejected",
                    "rx.accepted",
                    "message.result",
                    "message.missing",
                }
            )
            and prepared.data.message_id is None
            and prepared.data.source_sha256 == digest
            and prepared.data.source_length_bytes == len(expected)
            and prepared.data.config_revision
            == summary.config_revision
            == settings["config_revision"]
            and summary == rf.SummaryData.model_validate(record["summaries"][role])
            and summary.session_id == record["session_id"]
            and summary.message_id is None
            and summary.role == ("sender" if role == sender else "receiver"),
            "terminal_summary_binding",
        )
        result[role] = summary
    return result


def _rejection(record, events, summaries, recovered, expected, group, report):
    sender, receiver = record["sender"], record["receiver"]
    tx, rx = summaries[sender], summaries[receiver]
    inserted = _rows(events, receiver, "rx.accepted")
    delivered = [
        event
        for event in _rows(events, receiver, "message.result")
        if event.data.status == "delivered"
    ]
    report["receiver"] = {
        "role": receiver,
        "accepted_fragment_events": len(inserted),
        "application_delivery_events": len(delivered),
        "summary_accepted_fragments": rx.accepted_fragments,
        "summary_application_deliveries": rx.delivered_messages,
        "summary_application_bytes": rx.useful_delivered_bytes,
        "recovered_artifact_present": recovered is not None,
    }
    _require(
        not (
            inserted
            or delivered
            or rx.accepted_fragments
            or rx.delivered_messages
            or rx.useful_delivered_bytes
            or recovered is not None
        ),
        "unexpected_receiver_acceptance_or_delivery",
        outcome="fail",
    )
    applied = _one_event(events, sender, "fault.applied", "retained_case_observation")
    attempt = _one_event(events, sender, "tx.attempt", "retained_sender_attempt")
    arrival = _one_event(events, receiver, "rx.frame", "retained_receiver_arrival")
    decision = _one_event(events, receiver, "rx.rejected", "retained_receiver_decision")
    t, sent, frame, reject = applied.data, attempt.data, arrival.data, decision.data
    identity = (record["session_id"], sent.frame_seq, 1, 0)
    header_bytes, tag_bytes = HEADER.size, 16
    tag_start = header_bytes + len(expected)
    boundary = (
        range(header_bytes, tag_start) if group == "C1" else range(tag_start, tag_start + tag_bytes)
    )
    _require(
        record["lab"]["role"] == sender
        and (t.stage, t.action, t.state) == ("tx_after_protect", "xor_byte", "applied")
        and t.byte_offset in boundary
        and t.xor_mask == 1
        and all(
            (data.session_id, data.frame_seq, data.message_id, data.fragment_index) == identity
            for data in (sent, frame, reject)
        )
        and (t.target_frame_seq, t.message_id, t.fragment_index) == identity[1:]
        and t.attempt_index == sent.attempt_index == 1
        and sent.status == "completed"
        and sent.frame_type == frame.frame_type == "data"
        and t.frame_bytes == sent.frame_bytes == frame.frame_bytes == tag_start + tag_bytes
        and t.after_sha256 == sent.wire_sha256 == frame.wire_sha256 != t.before_sha256
        and t.applied_us <= applied.uptime_us
        and t.applied_us <= sent.tx_command_us <= sent.tx_done_us <= attempt.uptime_us
        and frame.source_role == reject.source_role == sender
        and frame.crc_ok is True
        and reject.related_injection_id in (None, t.injection_id)
        and (reject.stage, reject.reason) == ("authentication", "authentication_failed")
        and decision.event_seq == arrival.event_seq + 1
        and reject.rx_done_us == frame.rx_done_us <= arrival.uptime_us <= decision.uptime_us,
        "matched_authentication_rejection",
    )
    report["receiver"].update(
        crc_valid_arrival=True,
        rejection_stage="authentication",
        rejection_reason="authentication_failed",
        arrival_event_seq=arrival.event_seq,
        rejection_event_seq=decision.event_seq,
    )
    _require(
        tx.original_packets == tx.tx_attempts == rx.radio_observations == rx.failed_messages == 1
        and tx.useful_source_bytes == len(expected)
        and rx.original_packets == rx.tx_attempts == rx.duplicates == 0
        and tx.first_tx_command_us == sent.tx_command_us
        and tx.last_tx_done_us == sent.tx_done_us
        and rx.first_rx_us == rx.last_rx_us == frame.rx_done_us
        and fault_accounting.assess(record, expected)["outcome"] == "pass",
        "reconciled_rejection_totals",
    )


def assess_case(procedure_zip: bytes, radio_archives: Mapping[str, bytes]) -> dict:
    """Reassess one selected case from original export bytes and report public findings."""
    report = {
        "outcome": "inconclusive",
        "hardware_qualified": False,
        "controls": {},
        "archives": {},
    }
    try:
        procedure, case, trial, manifest_digest, original_members = _selected_case(procedure_zip)
        report.update(
            procedure_id=procedure["id"],
            case_id=case["id"],
            trial_id=trial["trial_id"],
            procedure_archive_sha256=_digest(procedure_zip),
            procedure_manifest_sha256=manifest_digest,
            procedure_members_sha256=original_members,
        )
        identifiers = trial["children"]
        _require(set(radio_archives) == set(identifiers.values()), "three_linked_radio_archives")
        records, readbacks, events = {}, {}, {}
        for stage in _STAGES:
            identifier = identifiers[stage]
            record, source, recovered, retained, receipt = _child(
                radio_archives[identifier], identifier, trial["child_wire_sha256"][stage], procedure
            )
            records[stage], readbacks[stage], events[stage] = record, (source, recovered), retained
            report["archives"][stage] = receipt
        before, trial_run, after = (records[stage] for stage in _STAGES)
        plan = KnownDataPlan.model_validate(trial_run["plan"])
        sender, receiver = trial_run["sender"], trial_run["receiver"]
        _require(
            (sender, receiver) in {("A", "B"), ("B", "A")}
            and plan.spec.direction == case["direction"] == f"{sender}_TO_{receiver}"
            and plan.spec.source == "known_data"
            and plan.spec.security == "aes128_gcm"
            and plan.spec.message_bytes == case["message_bytes"] == 64
            and plan.spec.message_count == 1
            and plan.link.fragment_payload_bytes == case["fragment_payload_bytes"] >= 64
            and plan.link.ack_mode == "none"
            and set(trial_run["physical_bindings"]) == {"A", "B"}
            and len({binding["device_id"] for binding in trial_run["physical_bindings"].values()})
            == 2
            and len(
                {binding["connection_id"] for binding in trial_run["physical_bindings"].values()}
            )
            == 2,
            "protected_case_profile",
        )
        expected = known_data(plan.spec.source_seed, 1, plan.spec.message_bytes)
        wanted_radio = plan.radio.model_dump() | {"ldro_enabled": ldro_enabled(plan.radio)}
        summaries = {}
        for stage, record in records.items():
            transaction = record["host_transaction"]
            _require(
                (record["sender"], record["receiver"]) == (sender, receiver)
                and record["plan"] == trial_run["plan"]
                and record["identities"] == trial_run["identities"]
                and record["host_sources"] == trial_run["host_sources"]
                and record["security"]["profile"] == "aes128_gcm"
                and record["security"]["provisioned"] == {"A": True, "B": True}
                and record["security"]["keys_retired_on_host"] is True
                and not record["security"].get("controlled_receiver_key_mismatch")
                and _ID.validate_python(record["security"]["key_set_id"], strict=True)
                and all(
                    settings["radio"] == wanted_radio and settings["link"] == plan.link.model_dump()
                    for settings in record["applied_settings"].values()
                )
                and readbacks[stage][0] == expected
                and 0 < transaction["start_ns"] < transaction["end_ns"]
                and transaction["elapsed_ns"] == transaction["end_ns"] - transaction["start_ns"],
                "matched_radio_workload",
            )
            summaries[stage] = _summaries(record, events[stage], expected)
        _require(
            all(
                left["host_transaction"]["end_ns"] <= right["host_transaction"]["start_ns"]
                for left, right in ((before, trial_run), (trial_run, after))
            )
            and len({r["security"]["key_set_id"] for r in records.values()}) == 3
            and len({r["session_id"] for r in records.values()}) == 3,
            "fresh_ordered_controls",
        )
        for stage in ("before", "after"):
            record = records[stage]
            verified = (
                fault_accounting.verified_control(record)
                and assess_reassembly(record, *readbacks[stage])["assessment"] == "verified"
            )
            report["controls"][stage] = {"verified_delivery": verified}
        _rejection(
            trial_run,
            events["fault"],
            summaries["fault"],
            readbacks["fault"][1],
            expected,
            case["group"],
            report,
        )
        _require(
            trial["status"] == "completed"
            and trial["cleanup_confirmed"] is True
            and case["cleanup_verified"] is True
            and all(
                record["status"] == "completed"
                and not record.get("error")
                and not record.get("evidence_error")
                and record["cleanup"]["confirmed"] is True
                and all(
                    not summary.telemetry_drops and not summary.cleanup_errors
                    for summary in summaries[stage].values()
                )
                for stage, record in records.items()
            )
            and fault_accounting.matched_controls(before, trial_run, after),
            "matched_controls_and_cleanup",
        )
        _require(
            all(control["verified_delivery"] for control in report["controls"].values()),
            "positive_control_payload_and_delivery",
        )
        report["outcome"] = "pass"
    except _EvidenceGap as exc:
        report.update(outcome=exc.outcome, finding=exc.code)
    except (
        AttributeError,
        BadZipFile,
        EOFError,
        IndexError,
        KeyError,
        OSError,
        RecursionError,
        RuntimeError,
        TypeError,
        ValueError,
        ZipDataError,
    ):
        report["finding"] = "missing_or_invalid_saved_evidence"
    return report
