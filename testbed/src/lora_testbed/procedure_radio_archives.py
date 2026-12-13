"""Attach only the ordinary radio runs proved to belong to one saved procedure case."""

import hashlib
import json
import re
from uuid import UUID

from .experiments_v2 import Radio, known_data, ldro_enabled
from .fault_matrices import PACKET_FRAGMENT_SIZES

CASE_ARCHIVE_LIMIT = 64 * 1024 * 1024
ECHO_TIMEOUT_PURPOSES = ("intact_echo_before", "responder_stopped", "intact_echo_after")
PACKET_CASE_LIMIT = 100
NUMBERED_PACKET_CASE_LIMIT = 10


def _time_case_limit(run, case):
    count = case.get("message_count")
    if run.get("mode") != "hardware" or type(count) is not int:
        raise ValueError("Invalid TIME-01 case mode or message count")
    if case.get("group") == "C1" and case.get("driver") == "echo_batch" and 1 <= count <= 100:
        return count
    if case.get("group") == "C2" and case.get("driver") == "echo_timeout_fixture" and count == 1:
        return len(ECHO_TIMEOUT_PURPOSES)
    raise ValueError("Invalid TIME-01 case workload")


def _require_child_bindings(catalog, child):
    bindings = child.get("physical_bindings") or {}
    identities = child.get("identities") or {}
    if (
        set(bindings) != {"A", "B"}
        or any(
            bindings[role].get("role") != role
            or not bindings[role].get("connection_id")
            or any(
                not bindings[role].get(key)
                or bindings[role][key] != (identities.get(role) or {}).get(key)
                for key in ("device_id", "boot_id")
            )
            for role in bindings
        )
        or any(
            bindings["A"].get(key) == bindings["B"].get(key)
            for key in ("device_id", "connection_id")
        )
    ):
        raise ValueError(f"{catalog} radio child device, boot or connection binding is incomplete")


def _has_saved_wire(catalog, child):
    wire = (child.get("saved_files") or {}).get("wire")
    checksum = child.get("wire_sha256")
    if wire is None and checksum is None:
        return False
    if (
        not isinstance(wire, dict)
        or not isinstance(checksum, str)
        or not re.fullmatch(r"[0-9a-f]{64}", checksum)
        or wire.get("sha256") != checksum
        or type(wire.get("length_bytes")) is not int
        or wire["length_bytes"] <= 0
        or wire["length_bytes"] != child.get("wire_bytes")
    ):
        raise ValueError(f"{catalog} child saved wire digest or length differs from its receipt")
    return wire.get("fingerprint_scope") != "retained_after_host_restart"


def _check_echo_child(run, case, child, link, ordinal):
    purpose = "matched_echo" if case["group"] == "C1" else ECHO_TIMEOUT_PURPOSES[ordinal - 1]
    plan = child.get("plan") or {}
    spec = plan.get("spec") or {}
    _require_child_bindings("TIME-01", child)
    if (
        link.get("purpose") != purpose
        or child.get("provenance") != "hardware"
        or child.get("wire_run_id", child["id"]) != child["id"]
        or not child.get("session_id")
        or child["status"] == "running"
        or any(
            link.get(key) != child.get(key)
            for key in ("applied_settings", "accounting", "verification")
        )
        or link.get("cleanup_confirmed") != bool((child.get("cleanup") or {}).get("confirmed"))
        or ("echo_timeout_control" in child and purpose != "responder_stopped")
        or (
            purpose == "responder_stopped"
            and child["status"] == "completed"
            and not child.get("echo_timeout_control")
        )
        or spec.get("catalog_id") != "TIME-01"
        or spec.get("source") != "echo"
        or spec.get("message_count") != 1
        or spec.get("direction") != case["direction"]
        or spec.get("security") != case["security"]
        or (child.get("security") or {}).get("profile") != case["security"]
        or spec.get("message_bytes") != case["message_bytes"]
        or spec.get("source_seed") != (run["request"]["seed"] + case["repetition"] - 1) % 2**32
        or spec.get("max_duration_ms") != case["requested_child_max_duration_ms"]
        or plan.get("radio") != case["requested_settings"]
        or plan.get("link") != case["requested_link"]
    ):
        raise ValueError("TIME-01 child purpose or requested echo plan differs from its saved case")


def _packet_case_limit(run, case):
    count, size = case.get("message_count"), case.get("message_bytes")
    repetition, seed = case.get("repetition"), (run.get("request") or {}).get("seed")
    if (
        run.get("mode") != "hardware"
        or case.get("group") not in ("C1", "C2")
        or case.get("driver") != "content_series"
        or type(count) is not int
        or not 1 <= count <= PACKET_CASE_LIMIT
        or type(size) is not int
        or not 1 <= size <= 65536
        or type(repetition) is not int
        or not 1 <= repetition <= 3
        or type(seed) is not int
        or not 0 <= seed < 2**32
        or case.get("direction") not in ("A_TO_B", "B_TO_A")
        or case.get("security") not in ("none", "aes128_gcm")
        or case["security"] != run["request"].get("rf_security")
    ):
        raise ValueError("Invalid PKT-01 case workload")
    return count


def _check_packet_child(run, case, child, link, ordinal):
    _require_child_bindings("PKT-01", child)
    plan = child.get("plan") or {}
    spec = plan.get("spec") or {}
    size = case["message_bytes"]
    session = child.get("session_id")
    # Ordinary content-series repetitions use fixed 100-seed blocks, including subsets.
    seed = (
        run["request"]["seed"] + (case["repetition"] - 1) * PACKET_CASE_LIMIT + ordinal - 1
    ) % 2**32
    if (
        link.get("purpose") != "known_data"
        or child.get("provenance") != "hardware"
        or child["status"] not in ("completed", "failed", "cancelled", "interrupted")
        or not isinstance(session, str)
        or not re.fullmatch(r"[0-9a-f]{16}", session)
        or session == "0" * 16
        or any(key in child for key in ("wire_run_id", "message_id", "numbered_count"))
        or "message_id" in link
        or child.get("lab")
        or any(
            key in child
            for key in ("resource_refusal", "receive_timeout_control", "echo_timeout_control")
        )
        or (child.get("security") or {}).get("controlled_receiver_key_mismatch")
        or any(
            link.get(key) != child.get(key)
            for key in ("applied_settings", "accounting", "verification")
        )
        or link.get("cleanup_confirmed") is not bool((child.get("cleanup") or {}).get("confirmed"))
        # PKT-01 uses the ordinary IF-02 known-data wire plan as its per-message child.
        or spec.get("catalog_id") != "IF-02"
        or spec.get("source") != "known_data"
        or spec.get("direction") != case["direction"]
        or spec.get("security") != case["security"]
        or (child.get("security") or {}).get("profile") != case["security"]
        or any(
            type(spec.get(key)) is not int or spec[key] != value
            for key, value in (
                ("message_count", 1),
                ("message_bytes", size),
                ("source_seed", seed),
                ("max_duration_ms", case["requested_child_max_duration_ms"]),
            )
        )
        or plan.get("radio") != case["requested_settings"]
        or plan.get("link") != case["requested_link"]
    ):
        raise ValueError(
            "PKT-01 child purpose or requested known-data plan differs from its saved case"
        )

    settings = child.get("applied_settings") or {}
    wanted = plan["radio"] | {"ldro_enabled": ldro_enabled(Radio.model_validate(plan["radio"]))}
    complete = child["status"] == "completed"
    if complete and (
        set(settings) != {"A", "B"}
        or any(
            applied.get("radio") != wanted or applied.get("link") != plan["link"]
            for applied in settings.values()
        )
    ):
        raise ValueError("PKT-01 child applied settings differ from the known-data plan")

    files = child.get("saved_files") or {}
    verification = child.get("verification")
    if complete or verification is not None:
        digest = hashlib.sha256(known_data(seed, 1, size)).hexdigest()
        verification = verification or {}
        if (
            verification.get("bytes_equal") is not True
            or type(verification.get("length_bytes")) is not int
            or verification.get("length_bytes") != size
            or verification.get("sha256") != digest
            or any(
                files.get(kind) != {"sha256": digest, "length_bytes": size}
                for kind in ("source", "recovered")
                if complete or kind in files
            )
        ):
            raise ValueError(
                "PKT-01 child source or recovered digest differs from the saved recipe"
            )


def supports_numbered_packet_archive(case):
    """The newer scheduling families need a saved authored child profile."""
    group = case.get("group")
    return group in ("C1", "C2") or (
        group in ("C3", "C4") and case.get("requested_settings") is not None
    )


def _numbered_packet_case_limit(run, case):
    count, repetition = case.get("message_count"), case.get("repetition")
    if (
        run.get("mode") != "hardware"
        or case.get("driver") != "fault_series"
        or not supports_numbered_packet_archive(case)
        or case.get("action") != {
            "C1": "intact", "C2": "dropped", "C3": "exact_duplicate", "C4": "reversed_block",
        }.get(case["group"])
        or type(count) is not int
        or not 1 <= count <= NUMBERED_PACKET_CASE_LIMIT
        or type(repetition) is not int
        or not 1 <= repetition <= 3
        or case.get("target_ordinal") != min(3, count)
        or case.get("direction") not in ("A_TO_B", "B_TO_A")
        or case.get("security") != "aes128_gcm"
        or case.get("message_bytes") != 1200
        or case.get("fragment_payload_bytes") not in PACKET_FRAGMENT_SIZES
        or type((run.get("request") or {}).get("seed")) is not int
    ):
        raise ValueError("Invalid PKT-02 numbered case workload")
    return count


def _check_numbered_packet_child(run, case, child, link, ordinal):
    _require_child_bindings("PKT-02", child)
    plan = child.get("plan") or {}
    spec, settings = plan.get("spec") or {}, plan.get("link") or {}
    security = child.get("security") or {}
    group = case["group"]
    target = group != "C1" and ordinal == case["target_ordinal"]
    seed = (run["request"]["seed"] + NUMBERED_PACKET_CASE_LIMIT * (case["repetition"] - 1)) % 2**32
    capacity = case["fragment_payload_bytes"]
    key_set = security.get("key_set_id")
    fragment_count = (case["message_bytes"] + capacity - 1) // capacity
    lab = child.get("lab") or {}
    injection = lab.get("injection") or {}
    planned_controls = {
        "C2": (child["receiver"], "rx_before_reassembly", "drop", fragment_count // 2, None),
        "C3": (child["sender"], "tx_schedule", "duplicate", 1, None),
        "C4": (
            child["sender"], "tx_schedule", "reverse_block", (fragment_count - 4) // 2, 4,
        ),
    }
    observed_control = (
        lab.get("role"),
        injection.get("stage"),
        injection.get("action"),
        injection.get("fragment_index"),
        injection.get("block_size"),
    )
    exact_target = (
        observed_control == planned_controls.get(group)
        and injection.get("message_id") == ordinal
        and injection.get("attempt_index") == 1
        and injection.get("byte_offset") is None
        and injection.get("xor_mask") is None
    )
    if (
        link.get("purpose") != ("targeted_fault" if target else "intact")
        or child.get("provenance") != "hardware"
        or child.get("status") not in ("completed", "failed", "cancelled", "interrupted")
        or not isinstance(child.get("session_id"), str)
        or not re.fullmatch(r"[a-f0-9]{16}", child.get("session_id") or "")
        or child["session_id"] == "0" * 16
        or not isinstance(child.get("wire_run_id"), str)
        or str(UUID(child["wire_run_id"])) != child["wire_run_id"]
        or child["wire_run_id"] == child["id"]
        or child.get("numbered_count") != case["message_count"]
        or child.get("message_id") != ordinal
        or link.get("message_id") != ordinal
        or security.get("profile") != case["security"]
        or (key_set is None and child["status"] == "completed")
        or (key_set is not None and (not isinstance(key_set, str) or str(UUID(key_set)) != key_set))
        or security.get("controlled_receiver_key_mismatch")
        or bool(lab) != target
        or (target and not exact_target)
        or (
            case.get("requested_settings") is not None
            and (
                plan.get("radio") != case["requested_settings"]
                or settings != case["requested_link"]
                or spec.get("max_duration_ms") != case["requested_child_max_duration_ms"]
            )
        )
        or any(
            spec.get(key) != expected
            for key, expected in {
                "catalog_id": "IF-02", "source": "known_data", "direction": case["direction"],
                "security": case["security"], "message_bytes": case["message_bytes"],
                "source_seed": seed,
            }.items()
        )
        or any(
            settings.get(key) != expected
            for key, expected in {
                "fragment_payload_bytes": capacity, "ack_mode": "none", "max_retries": 0,
            }.items()
        )
        or any(
            link.get(key) != child.get(key)
            for key in ("applied_settings", "accounting", "verification")
        )
        or link.get("cleanup_confirmed") is not bool((child.get("cleanup") or {}).get("confirmed"))
    ):
        raise ValueError("PKT-02 child identity, protected plan or controlled target differs")
    saved = child.get("saved_files") or {}
    complete = child["status"] == "completed"
    if complete and group in ("C3", "C4"):
        applied = child.get("applied_settings") or {}
        requested = plan["radio"] | {
            "ldro_enabled": ldro_enabled(Radio.model_validate(plan["radio"]))
        }
        if set(applied) != {"A", "B"} or any(
            item.get("radio") != requested or item.get("link") != settings
            for item in applied.values()
        ):
            raise ValueError("PKT-02 child applied settings differ from the authored profile")
    if complete or "source" in saved or "recovered" in saved:
        payload = known_data(seed, ordinal, case["message_bytes"])
        expected = {"length_bytes": len(payload), "sha256": hashlib.sha256(payload).hexdigest()}
        source_required = complete or "source" in saved
        recovered_required = (complete and not (target and group == "C2")) or "recovered" in saved
        if (
            (source_required and saved.get("source") != expected)
            or (recovered_required and saved.get("recovered") != expected)
        ):
            raise ValueError("PKT-02 child source or recovered bytes differ from its saved recipe")
    return child["session_id"], child["wire_run_id"], key_set


def case_archives(run, case, evidence, radio):
    """Yield the preserved index and normal child ZIPs for one authored case."""
    catalog = run["catalog_id"]
    if catalog == "TIME-01":
        bound = _time_case_limit(run, case)
    elif catalog == "PKT-01":
        bound = _packet_case_limit(run, case)
    elif catalog == "PKT-02":
        bound = _numbered_packet_case_limit(run, case)
    elif catalog == "IF-02":
        bound = 100
    else:
        raise ValueError("This procedure does not support case radio archives")
    children = case.get("run_ids", [])
    if (
        not isinstance(children, list)
        or len(children) > bound
        or any(not isinstance(identifier, str) for identifier in children)
        or len(set(children)) != len(children)
    ):
        raise ValueError(f"Invalid {catalog} case radio links")

    if any(str(UUID(identifier)) != identifier for identifier in children):
        raise ValueError(f"Invalid {catalog} child run identity")
    expected = set(children)
    records = {}
    previous_ordinal = 0
    for row in evidence:
        if row.get("case_id") != case["id"] or row.get("run_id") != run["id"]:
            raise ValueError(f"{catalog} radio ledger belongs to a different procedure or case")
        document = row["document"]
        if identifier := document.get("child_run_id"):
            if identifier not in expected or identifier in records:
                raise ValueError(f"{catalog} radio ledger does not match the saved case links")
            if catalog in ("PKT-01", "PKT-02"):
                ordinal = document.get("ordinal")
                if type(ordinal) is not int or ordinal <= previous_ordinal:
                    raise ValueError(f"{catalog} radio ledger links are out of case order")
                previous_ordinal = ordinal
            records[identifier] = document

    inventory = []
    remaining = CASE_ARCHIVE_LIMIT
    sessions = set()
    numbered_scope = None
    numbered_key_set = None
    for ordinal, identifier in enumerate(children, 1):
        link = records.get(identifier)
        item = {"ordinal": ordinal, "radio_run_id": identifier}
        inventory.append(item)
        if link is None:
            item["unavailable_reason"] = "No finalized child record was logged for this case link"
            continue
        child = radio.get(identifier)
        if (
            link.get("ordinal") != ordinal
            or child["id"] != identifier
            or child.get("physical_bindings") != run["physical_bindings"]
            or f"{child['sender']}_TO_{child['receiver']}" != case["direction"]
            or any(
                link.get(key) != child.get(key) for key in ("session_id", "wire_sha256", "status")
            )
            or ("message_id" in link and link["message_id"] != child.get("message_id"))
        ):
            raise ValueError(f"{catalog} radio child identity, binding, or ledger has changed")
        if catalog == "TIME-01":
            _check_echo_child(run, case, child, link, ordinal)
            if child["session_id"] in sessions:
                raise ValueError("TIME-01 child archives require distinct echo sessions")
            sessions.add(child["session_id"])
            item["purpose"] = link["purpose"]
        elif catalog == "PKT-01":
            _check_packet_child(run, case, child, link, ordinal)
            if child["session_id"] in sessions:
                raise ValueError("PKT-01 child archives require distinct known-data sessions")
            sessions.add(child["session_id"])
            item.update(purpose=link["purpose"], status=child["status"])
        elif catalog == "PKT-02":
            session, wire_run, key_set = _check_numbered_packet_child(
                run, case, child, link, ordinal
            )
            scope = session, wire_run
            if numbered_scope is None:
                numbered_scope = scope
            if key_set is not None and numbered_key_set is None:
                numbered_key_set = key_set
            if numbered_scope != scope or (key_set is not None and key_set != numbered_key_set):
                raise ValueError("PKT-02 case radio archives must belong to one numbered session")
            item.update(
                purpose=link["purpose"], status=child["status"], message_id=ordinal,
                session_id=session, wire_run_id=wire_run,
            )
        if catalog in ("TIME-01", "PKT-01", "PKT-02") and not _has_saved_wire(catalog, child):
            item["unavailable_reason"] = (
                "The terminal child has no retained wire archive with an original receipt"
            )
            continue
        child_archive = radio.export(identifier)
        remaining -= len(child_archive)
        if remaining < 0:
            raise ValueError(
                f"{catalog} case archive exceeds 64 MiB; export its radio runs separately"
            )
        name = f"radio/{identifier}.zip"
        item.update(name=name, sha256=hashlib.sha256(child_archive).hexdigest())
        yield name, child_archive

    yield (
        "radio-index.json",
        json.dumps({"case_id": case["id"], "children": inventory}, indent=2).encode(),
    )
