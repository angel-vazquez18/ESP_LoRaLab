"""Execute bounded HIL operations through the managed testbed and verified ESP-IDF tools."""

import argparse
import hashlib
import json
import os
import re
import sys
from datetime import UTC, datetime, timedelta
from itertools import product
from pathlib import Path
from time import monotonic, sleep
from typing import Annotated, Literal
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import UUID

from lora_testbed import sec04_memory_recovery
from lora_testbed.hil_coordination import (
    BACKEND_TOKEN_ENV,
    MANAGED_LOCAL_MATRIX_CATALOGS,
    MEM01_CODEC_ACTION,
    MEM01_CODEC_CASE_BUDGET_S,
    MEM01_CODEC_CASE_IDS,
    MEM01_CODEC_CLEANUP_S,
    MEM01_CODEC_DURATION_S,
    MEM01_CODEC_PLAN_SHA256,
    STATE_LOCK,
    TOKEN_HEADER,
    TRANSACTION_HEADER,
    Transaction,
    bench_state,
    ensure_state,
    exact_mem01_codec_cases,
    exclusive_lock,
    read_json,
    state_root,
    write_json,
)
from lora_testbed.models import StrictModel
from lora_testbed.radio_runs import RadioRunRequest
from lora_testbed.session_keys import require_public_metadata
from pydantic import AwareDatetime, Field, StringConstraints, model_validator

Role = Literal["A", "B"]
BoardVariant = Literal["heltec_v4_3_kct8103l", "heltec_v4_2_gc1109"]
Action = Literal[
    "enroll",
    "serial-check",
    "smoke",
    "deploy",
    "restore",
    "reconcile",
    "sec04",
    "mem01-idle",
    "mem01-codec",
]
Identifier = Annotated[
    str, StringConstraints(pattern=r"^[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,63}$")
]
Digest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
ROOT = Path(__file__).resolve().parents[1]


class ApprovedDevice(StrictModel):
    device_id: str = Field(pattern=r"^esp-[0-9a-f]{12}$")
    variant: BoardVariant
    board_manifest_sha256: Digest | None = None
    build_ids: set[Digest] = Field(min_length=1)
    previous_profiles: dict[Digest, BoardVariant] = Field(default_factory=dict)
    verified_backup_sha256: Digest | None = None
    deploy_manifest_sha256: set[Digest] = Field(default_factory=set)
    restore_manifest_sha256: set[Digest] = Field(default_factory=set)

    @model_validator(mode="after")
    def distinct_builds(self):
        if self.build_ids.intersection(self.previous_profiles):
            raise ValueError(
                "Previous profile builds must be distinct from target builds"
            )
        return self


class Sec04MatchedSource(StrictModel):
    schedule_sha256: Digest
    evidence_index_sha256: Digest
    approved_start_at: AwareDatetime


class Policy(StrictModel):
    policy_id: Identifier
    operator: Identifier
    task_ids: set[Identifier] = Field(min_length=1)
    expires_at: AwareDatetime
    actions: set[Action] = Field(min_length=1)
    devices: dict[Role, ApprovedDevice]
    max_operation_s: int = Field(gt=0, le=4500)
    cleanup_s: int = Field(gt=0, le=600)
    max_rf_budget_ms: int = Field(ge=0)
    approved_smokes: dict[Identifier, RadioRunRequest] = Field(default_factory=dict)
    approved_workspace: Path
    sec04_matched_source: Sec04MatchedSource | None = None
    mem01_codec_start_at: AwareDatetime | None = None
    flash_connect_attempts: int = Field(default=1, ge=1, le=3)

    @model_validator(mode="after")
    def check_scope(self):
        if (
            set(self.devices) != {"A", "B"}
            or len({d.device_id for d in self.devices.values()}) != 2
        ):
            raise ValueError("Policy must name two distinct devices for A and B")
        if not self.approved_workspace.is_absolute():
            raise ValueError(
                "Policy must name the designated absolute execution checkout"
            )
        for action, catalog_id in MANAGED_LOCAL_MATRIX_CATALOGS.items():
            if action in self.actions and (
                not self.actions <= {"enroll", action}
                or self.max_rf_budget_ms
                or self.approved_smokes
            ):
                raise ValueError(
                    f"{catalog_id} admission requires a dedicated USB-only policy"
                )
        if self.sec04_matched_source is not None:
            if (
                "sec04" not in self.actions
                or self.cleanup_s != sec04_memory_recovery.CLEANUP_RESERVE_S
                or self.max_operation_s
                != (
                    sec04_memory_recovery.WORK_BUDGET_S
                    + sec04_memory_recovery.CLEANUP_RESERVE_S
                )
                or self.expires_at.astimezone(UTC)
                - self.sec04_matched_source.approved_start_at.astimezone(UTC)
                != timedelta(seconds=self.max_operation_s)
                or any(len(device.build_ids) != 1 for device in self.devices.values())
            ):
                raise ValueError(
                    "Matched SEC-04 requires one exact 75-minute USB-only policy"
                )
        elif MEM01_CODEC_ACTION in self.actions:
            if (
                self.mem01_codec_start_at is None
                or self.max_operation_s != MEM01_CODEC_DURATION_S
                or self.cleanup_s != MEM01_CODEC_CLEANUP_S
                or self.expires_at.astimezone(UTC)
                - self.mem01_codec_start_at.astimezone(UTC)
                != timedelta(seconds=MEM01_CODEC_DURATION_S)
                or any(len(device.build_ids) != 1 for device in self.devices.values())
            ):
                raise ValueError(
                    "MEM-01 codec requires one exact 25-minute USB-only policy"
                )
        elif self.max_operation_s > 3600 or self.cleanup_s > 120:
            raise ValueError(
                "Only matched SEC-04 or MEM-01 codec allows the extended time window"
            )
        if (
            self.mem01_codec_start_at is not None
            and MEM01_CODEC_ACTION not in self.actions
        ):
            raise ValueError("MEM-01 codec start time requires the codec-only action")
        for case in self.approved_smokes.values():
            for section in (case, case.radio, case.link):
                if section.model_fields_set != set(type(section).model_fields):
                    raise ValueError(
                        "Approved smoke cases must specify every RF, link and run field"
                    )
            if (
                case.link.ack_mode != "none"
                or case.message_bytes > case.link.fragment_payload_bytes
            ):
                raise ValueError(
                    "The smoke path accepts one data frame with ACK disabled"
                )
            if case.timeout_ms > self.max_operation_s * 1000:
                raise ValueError(
                    "Approved smoke timeout exceeds the policy operation limit"
                )
        return self


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Backend:
    def __init__(self, token="", transaction=None):
        self.token = token
        self.transaction = transaction
        self.opener = build_opener(ProxyHandler({}), NoRedirect())

    def request(self, path, payload=None, *, deadline=None):
        remaining = 5 if deadline is None else min(5, deadline - monotonic())
        if remaining <= 0:
            raise TimeoutError("HIL operation deadline expired")
        headers = {}
        data = None
        if self.transaction:
            headers[TOKEN_HEADER] = self.token
            headers[TRANSACTION_HEADER] = self.transaction.record["transaction"]
        if payload is not None:
            require_public_metadata(payload)
            data = json.dumps(payload, separators=(",", ":")).encode()
            self.transaction.grant("POST", path, data)
            headers["Content-Type"] = "application/json"
        try:
            with self.opener.open(
                Request("http://127.0.0.1:8000" + path, data=data, headers=headers),
                timeout=remaining,
            ) as response:
                body = response.read(8 * 1024 * 1024 + 1)
        except HTTPError as exc:
            raise RuntimeError(f"Testbed {path} returned HTTP {exc.code}") from exc
        except URLError as exc:
            raise RuntimeError(f"Testbed {path} is unavailable") from exc
        if len(body) > 8 * 1024 * 1024:
            raise ValueError("Testbed response exceeded HIL response limit")
        record = json.loads(body)
        require_public_metadata(record)
        return record


def node_status(snapshot):
    result = {}
    for node in snapshot["hardware_nodes"]:
        identity = node.get("identity") or {}
        health = node.get("health") or {}
        radio = node.get("radio_support") or {}
        result[node["id"]] = {
            "port": node.get("port"),
            "connected": node.get("connected"),
            "connection_state": node.get("connection_state"),
            "device_id": identity.get("device_id"),
            "firmware_version": identity.get("firmware_version"),
            "firmware_build_id": identity.get("firmware_build_id"),
            "boot_id": identity.get("boot_id"),
            "schema_sha256": identity.get("schema_sha256"),
            "board_manifest_hash": identity.get("board_manifest_hash"),
            "audio_profile": (
                identity.get("capabilities", {})
                .get("resource_limits", {})
                .get("audio_io", {})
                .get("profile")
            ),
            "variant": radio.get("board_variant"),
            "radio_ready": radio.get("ready"),
            "idle": (
                node.get("connected") is True
                and node.get("connection_state") == "connected"
                and health.get("state") == "idle"
                and health.get("run_id") is None
                and health.get("operation_id") is None
            ),
        }
    return result


def verify_idle(
    snapshot, policy, *, roles=("A", "B"), radio=False, allow_previous=False
):
    if snapshot["bench_busy"] is not False:
        raise RuntimeError("The testbed still owns an operation")
    nodes = node_status(snapshot)
    for role in roles:
        device = policy.devices[role]
        node = nodes[role]
        build_id = node["firmware_build_id"]
        expected_variant = device.variant if build_id in device.build_ids else None
        if expected_variant is None and allow_previous and not radio:
            expected_variant = device.previous_profiles.get(build_id)
        if (
            node["device_id"] != device.device_id
            or expected_variant is None
            or node["variant"] != expected_variant
            or (
                build_id in device.build_ids
                and (
                    (
                        device.board_manifest_sha256 is not None
                        and node["board_manifest_hash"] != device.board_manifest_sha256
                    )
                    or (
                        node["audio_profile"]
                        in ("audio_io_homar_c5_v2", "audio_io_homar_c5_v3", "audio_io_homar_c5_v4")
                        and device.board_manifest_sha256 is None
                    )
                )
            )
            or node["connected"] is not True
            or node["connection_state"] != "connected"
            or (radio and node["radio_ready"] is not True)
            or node["idle"] is not True
        ):
            raise RuntimeError(
                f"Node {role} lacks approved identity, build, profile or idle health"
            )
    return nodes


def verified_port(client, device, deadline, *, wait_for_usb=False):
    serial = device.device_id[4:]
    while True:
        inventory = client.request("/api/ports", deadline=deadline)["ports"]
        ports = [
            port["device"]
            for port in inventory
            if (port.get("serial_number") or "").lower().replace(":", "") == serial
            and (port.get("vid"), port.get("pid")) == (0x303A, 0x1001)
            and re.fullmatch(r"/dev/cu\.usbmodem[0-9]+", port["device"])
        ]
        if len(ports) == 1:
            return ports[0]
        if ports or not wait_for_usb or deadline - monotonic() <= 0.2:
            raise RuntimeError(
                "Exactly one USB Serial/JTAG port must match the approved device"
            )
        sleep(0.2)


def enroll(client, policy, transaction, deadline):
    snapshot = client.request("/api/state", deadline=deadline)
    if snapshot["bench_busy"]:
        raise RuntimeError("The testbed is busy")
    current = node_status(snapshot)
    ports = {
        role: verified_port(client, device, deadline)
        for role, device in policy.devices.items()
    }
    for role, port in ports.items():
        node = current[role]
        if node["connected"] and (
            node["port"] != port or node["device_id"] != policy.devices[role].device_id
        ):
            raise RuntimeError(f"Node {role} is occupied by a different device")
    for role, port in ports.items():
        if not current[role]["connected"]:
            transaction.uncertain = True
            client.request(
                f"/api/nodes/{role}/connection", {"port": port}, deadline=deadline
            )
    nodes = verify_idle(
        client.request("/api/state", deadline=deadline),
        policy,
        allow_previous="deploy" in policy.actions,
    )
    transaction.uncertain = False
    return {"nodes": nodes}


def matched_sec04_enrollment(client, root, policy, transaction, deadline):
    return bounded_local_enrollment(
        client,
        root,
        policy,
        transaction,
        deadline,
        "sec04",
        "matched_sec04_enrollment",
        policy.sec04_matched_source.model_dump(mode="json"),
    )


def bounded_local_enrollment(
    client, root, policy, transaction, deadline, action, scope, source
):
    path = root / f"{action}-{policy.policy_id}-enrollment.json"
    if path.exists() or (root / f"{action}-{policy.policy_id}.json").exists():
        raise PermissionError(
            "The approved local enrollment attempt was already reserved"
        )
    record = {"source": source, "status": "reserved"}
    write_json(path, record)
    transaction.record[scope] = True
    try:
        result = enroll(client, policy, transaction, deadline)
        live = client.request("/api/state", deadline=deadline)
        idle = verify_idle(live, policy)
        nodes = {}
        for node in live["hardware_nodes"]:
            role = node["id"]
            if role not in policy.devices:
                continue
            if idle[role] != result["nodes"][role] or not node.get("connection_id"):
                raise RuntimeError(f"Node {role} changed after enrollment")
            nodes[role] = idle[role] | {"connection_id": node["connection_id"]}
        if set(nodes) != set(policy.devices):
            raise RuntimeError("Both local enrollment receipts are required")
        write_json(path, {**record, "status": "confirmed", "nodes": nodes})
        return {"nodes": nodes}
    except (KeyboardInterrupt, OSError, RuntimeError, ValueError):
        transaction.uncertain = True
        raise


def debit_rf(root, policy, timeout_ms):
    file = root / f"rf-budget-{policy.policy_id}.json"
    try:
        reserved = read_json(file)["reserved_ms"]
    except FileNotFoundError:
        reserved = 0
    if type(reserved) is not int or reserved < 0:
        raise ValueError("Invalid saved RF budget")
    if reserved + timeout_ms > policy.max_rf_budget_ms:
        raise RuntimeError("The approved cumulative RF budget is exhausted")
    write_json(file, {"reserved_ms": reserved + timeout_ms})
    return reserved + timeout_ms


def saved_run_path(prefix, record):
    value = record.get("id")
    if not isinstance(value, str) or str(UUID(value)) != value:
        raise ValueError("The backend returned an invalid run ID")
    return prefix + "/" + value


def wait_run(client, path, deadline):
    while True:
        run = client.request(path, deadline=deadline)
        if run.get("finished_at") is not None:
            return run
        sleep(min(0.2, max(0, deadline - monotonic())))


def verify_cleanup(client, policy, transaction, run, deadline, *, radio, roles):
    if radio and (run.get("cleanup") or {}).get("confirmed") is not True:
        raise RuntimeError("The radio runner did not confirm cleanup")
    latest = client.request("/api/state", deadline=deadline)
    verify_idle(latest, policy, roles=roles, radio=radio)
    transaction.uncertain = False


def started_local_path(transaction, prefix, receipt_name):
    root = transaction.path.parent
    try:
        receipt = read_json(root / receipt_name)
        if receipt.get("transaction") == transaction.record["transaction"]:
            return saved_run_path(prefix, receipt)
    except (OSError, ValueError):
        pass
    return None


def link_hil_run(transaction, path):
    transaction.record["run_id"] = path.rsplit("/", 1)[-1]
    transaction.record["run_path"] = path
    write_json(transaction.path, transaction.record)


def run_case(
    client,
    policy,
    transaction,
    start,
    prefix,
    body,
    deadline,
    *,
    radio,
    roles,
    absolute_cleanup_deadline=None,
):
    transaction.uncertain = True
    scope = None
    receipt_name = None
    if transaction.record.get("sec04_memory_recovery") is not None:
        scope, receipt_name = "sec04", "sec04-matched-started.json"
    elif transaction.record.get("mem01_codec_plan") is not None:
        scope, receipt_name = "mem01_codec", "mem01-codec-started.json"
    path = None
    try:
        path = saved_run_path(prefix, client.request(start, body, deadline=deadline))
        link_hil_run(transaction, path)
        run = wait_run(client, path, deadline)
        verify_cleanup(
            client, policy, transaction, run, deadline, radio=radio, roles=roles
        )
    except (KeyboardInterrupt, OSError, RuntimeError, ValueError) as primary:
        if scope is not None:
            transaction.record[f"{scope}_initiating_error"] = (
                sec04_memory_recovery.describe_error(primary)
            )
            if path is None and (
                path := started_local_path(transaction, prefix, receipt_name)
            ):
                link_hil_run(transaction, path)
        if path is None:
            raise  # No correlated run was identified. Preserve quarantine.
        cleanup_deadline = monotonic() + policy.cleanup_s
        if absolute_cleanup_deadline is not None:
            cleanup_deadline = min(cleanup_deadline, absolute_cleanup_deadline)
        stop = (
            path + "/stop"
            if radio
            else ("/api/procedures/stop?expected_run_id=" + path.rsplit("/", 1)[-1])
        )
        try:
            run = client.request(path, deadline=cleanup_deadline)
            if run.get("finished_at") is None:
                try:
                    client.request(stop, {}, deadline=cleanup_deadline)
                except (OSError, RuntimeError, ValueError):
                    # The exact run may have finalized immediately before the stop.
                    run = client.request(path, deadline=cleanup_deadline)
                    if run.get("finished_at") is None:
                        raise
            run = wait_run(client, path, cleanup_deadline)
            verify_cleanup(
                client,
                policy,
                transaction,
                run,
                cleanup_deadline,
                radio=radio,
                roles=roles,
            )
        except (KeyboardInterrupt, OSError, RuntimeError, ValueError) as cleanup:
            if scope is None:
                raise
            transaction.record[f"{scope}_cleanup_error"] = (
                sec04_memory_recovery.describe_error(cleanup)
            )
        raise
    return run


def run_smoke(client, root, policy, transaction, case, deadline):
    if case not in policy.approved_smokes:
        raise PermissionError("The case is not present in the approved policy")
    approved = policy.approved_smokes[case]
    body = approved.model_dump(mode="json")
    nodes = verify_idle(
        client.request("/api/state", deadline=deadline), policy, radio=True
    )
    preview = client.request("/api/radio/preflight", body, deadline=deadline)
    if preview.get("ready") is not True:
        raise RuntimeError("The testbed rejected radio preflight")
    if deadline - monotonic() < approved.timeout_ms / 1000:
        raise TimeoutError("Approved run no longer fits the policy time window")
    reserved = debit_rf(root, policy, approved.timeout_ms)
    run = run_case(
        client,
        policy,
        transaction,
        "/api/radio/runs",
        "/api/radio/runs",
        body,
        deadline,
        radio=True,
        roles=("A", "B"),
    )
    return {
        "nodes": nodes,
        "run_id": run["id"],
        "evidence": f"/api/radio/runs/{run['id']}/export",
        "outcome": run["status"],
        "assessment": run.get("verification"),
        "applied_settings": run.get("applied_settings"),
        "cleanup": run["cleanup"],
        "hardware_qualified": run.get("hardware_qualified", False),
        "rf_budget_reserved_ms": reserved,
        "ok": run["status"] == "completed"
        and (run.get("verification") or {}).get("bytes_equal") is True,
    }


def check_serial(client, policy, transaction, deadline, role):
    roles = (role,) if role else ("A", "B")
    nodes = verify_idle(
        client.request("/api/state", deadline=deadline), policy, roles=roles
    )
    run = run_case(
        client,
        policy,
        transaction,
        "/api/procedures/serial",
        "/api/procedures/runs",
        {"roles": list(roles), "cycles": 3},
        deadline,
        radio=False,
        roles=roles,
    )
    return {
        "run_id": run["id"],
        "evidence": f"/api/procedures/runs/{run['id']}/evidence",
        "nodes": {role: nodes[role] for role in roles},
        "outcome": run["status"],
        "assessment": run.get("assessment"),
        "full_procedure_passed": run.get("full_procedure_passed", False),
        "ok": run["status"] == "completed" and run.get("assessment") == "pass",
    }


def run_sec04(client, root, policy, transaction, deadline):
    """Run exactly one authored, local SEC-04 matrix through managed request grants."""
    roles = ("A", "B")
    body = {
        "catalog_id": "SEC-04",
        "groups": ["C1"],
        "roles": list(roles),
        "repetitions": 3,
        "diagnostic_iterations": 1000,
    }
    expected = set(product(roles, (16, 64, 160, 199), range(1, 4)))
    operation_deadline = deadline - policy.cleanup_s

    def exact_cases(rows):
        return (
            len(rows) == len(expected)
            and {(row["role"], row["message_bytes"], row["repetition"]) for row in rows}
            == expected
            and all(
                row["driver"] == "local_crypto" and row["iterations"] == 1000
                for row in rows
            )
        )

    def unkeyed_idle(until):
        snapshot = client.request("/api/state", deadline=until)
        nodes = verify_idle(snapshot, policy)
        if any(
            (node.get("health") or {}).get("security_ready") is not False
            for node in snapshot["hardware_nodes"]
            if node["id"] in roles
        ):
            raise RuntimeError("SEC-04 requires both node sessions to be unkeyed")
        if policy.sec04_matched_source is not None:
            for node in snapshot["hardware_nodes"]:
                if node["id"] in roles:
                    nodes[node["id"]]["connection_id"] = node.get("connection_id")
        return nodes

    reservation = root / f"sec04-{policy.policy_id}.json"
    if reservation.exists():
        raise PermissionError("The approved SEC-04 matrix was already reserved")
    source = policy.sec04_matched_source
    minimum_s = 900 if source is None else sec04_memory_recovery.MINIMUM_COLLECTION_S
    if operation_deadline - monotonic() < minimum_s:
        raise TimeoutError(
            "The SEC-04 matrix and cleanup no longer fit the approved window"
        )
    before = unkeyed_idle(operation_deadline)
    preview = client.request(
        "/api/procedures/matrix/preview", body, deadline=operation_deadline
    )
    digest = preview["sha256"]
    if (
        preview["catalog_id"] != "SEC-04"
        or preview["full_plan"] is not True
        or preview["ready_case_count"] != len(expected)
        or not exact_cases(preview["cases"])
        or not isinstance(digest, str)
        or not re.fullmatch(r"[0-9a-f]{64}", digest)
    ):
        raise RuntimeError("The exact local SEC-04 plan is unavailable")
    start_path = f"/api/procedures/matrix?expected_plan_sha256={digest}"
    reserved = {"plan_sha256": digest, "case_count": len(expected)}
    if source is not None:
        private_source = root / f"sec04-{policy.policy_id}-source"
        plan, original = sec04_memory_recovery.load_schedule(
            private_source,
            source.schedule_sha256,
            source.evidence_index_sha256,
        )
        nodes = {}
        for role in roles:
            node = before[role]
            if (
                any(
                    node[key] != original[role][key]
                    for key in sec04_memory_recovery.IDENTITY_FIELDS
                )
                or any(not node[key] for key in sec04_memory_recovery.CONNECTION_FIELDS)
                or verified_port(client, policy.devices[role], operation_deadline)
                != node["port"]
            ):
                raise ValueError(
                    f"SEC-04 node {role} does not match its approved original identity"
                )
            nodes[role] = {
                key: node[key]
                for key in (
                    *sec04_memory_recovery.IDENTITY_FIELDS,
                    *sec04_memory_recovery.CONNECTION_FIELDS,
                )
            }
        if any(
            len({node[key] for node in nodes.values()}) != 2
            for key in sec04_memory_recovery.CONNECTION_FIELDS
        ):
            raise ValueError(
                "SEC-04 needs two distinct boot and USB connection identities"
            )
        if "enroll" in policy.actions:
            enrolled = read_json(root / f"sec04-{policy.policy_id}-enrollment.json")
            if (
                enrolled["status"] != "confirmed"
                or enrolled["source"] != source.model_dump(mode="json")
                or any(
                    value != enrolled["nodes"][role][key]
                    for role, node in nodes.items()
                    for key, value in node.items()
                )
            ):
                raise ValueError(
                    "SEC-04 boot or USB connection changed after enrollment"
                )
        start_before = operation_deadline - (
            sec04_memory_recovery.WORK_BUDGET_S - sec04_memory_recovery.PREFLIGHT_MAX_S
        )
        if monotonic() >= start_before or operation_deadline - monotonic() < minimum_s:
            raise TimeoutError(
                "Matched SEC-04 preflight exceeded its 5-minute allowance"
            )
        plan.update(
            nodes=nodes, start_path=start_path, start_before_monotonic=start_before
        )
        transaction.record["sec04_memory_recovery"] = plan
        reserved["matched_plan_sha256"] = sec04_memory_recovery.document_digest(plan)
    write_json(reservation, reserved)
    try:
        run = run_case(
            client,
            policy,
            transaction,
            start_path,
            "/api/procedures/runs",
            body,
            operation_deadline,
            radio=False,
            roles=roles,
            absolute_cleanup_deadline=deadline,
        )
    except (KeyboardInterrupt, OSError, RuntimeError, ValueError):
        # Generic idle readback alone cannot certify an interrupted timing batch.
        transaction.uncertain = True
        raise
    transaction.uncertain = True
    after = unkeyed_idle(deadline)
    if (
        run["catalog_id"] != "SEC-04"
        or run["sha256"] != digest
        or not exact_cases(run["cases"])
        or any(before[role]["boot_id"] != after[role]["boot_id"] for role in roles)
        or (
            source is not None
            and any(
                before[role][key] != after[role][key]
                for role in roles
                for key in (
                    *sec04_memory_recovery.IDENTITY_FIELDS,
                    *sec04_memory_recovery.CONNECTION_FIELDS,
                )
            )
        )
        or any(
            row.get("diagnostic_run_id") and row.get("cleanup_verified") is not True
            for row in run["cases"]
        )
    ):
        raise RuntimeError(
            "The SEC-04 scope, boot identity or exact cleanup is unconfirmed"
        )
    jobs = [row.get("diagnostic_run_id") for row in run["cases"]]
    if run["assessment"] == "pass" and (
        None in jobs
        or len(set(jobs)) != len(expected)
        or not all(row.get("cleanup_verified") is True for row in run["cases"])
    ):
        raise RuntimeError(
            "A passing SEC-04 matrix requires all 24 distinct confirmed diagnostics"
        )
    recovery = run.get("sec04_memory_recovery")
    if source is not None and (
        (recovery or {}).get("plan") != plan
        or (recovery.get("cleanup") or {}).get("confirmed") is not True
    ):
        raise RuntimeError(
            "The SEC-04 matched recovery plan or closeout is unconfirmed"
        )
    transaction.uncertain = False
    return {
        "run_id": run["id"],
        "evidence": f"/api/procedures/runs/{run['id']}/export/zip",
        **(
            {
                "memory_recovery": recovery,
                "timing_assessment": run["timing_assessment"],
                "hardware_qualified": False,
            }
            if source
            else {}
        ),
        "nodes": after,
        "planned_cases": len(expected),
        "passed_cases": sum(row["assessment"] == "pass" for row in run["cases"]),
        "outcome": run["status"],
        "assessment": run["assessment"],
        "ok": run["status"] == "completed"
        and run["assessment"] == "pass"
        and all(row["assessment"] == "pass" for row in run["cases"])
        and (source is None or recovery["assessment"] == "pass"),
    }


def run_mem01_idle(client, root, policy, transaction, deadline):
    """Execute six authored idle observations under one USB-only lease."""
    roles = ("A", "B")
    body = {
        "catalog_id": "MEM-01",
        "groups": ["C1"],
        "roles": list(roles),
        "repetitions": 3,
        "memory_window_ms": 30000,
    }
    expected = set(product(roles, range(1, 4)))
    operation_deadline = deadline - policy.cleanup_s
    reservation = root / f"mem01-idle-{policy.policy_id}.json"

    def idle_bindings(until):
        snapshot = client.request("/api/state", deadline=until)
        nodes = verify_idle(snapshot, policy)
        bindings = {}
        for node in snapshot["hardware_nodes"]:
            role = node["id"]
            health = node.get("health") or {}
            if role in roles:
                if (
                    health.get("security_ready") is not False
                    or node.get("control_transport") != "native_usb"
                    or not node.get("connection_id")
                    or node.get("port")
                    != verified_port(client, policy.devices[role], until)
                ):
                    raise RuntimeError(
                        "MEM-01 requires both original unkeyed node connections"
                    )
                bindings[role] = {
                    "role": role,
                    "device_id": nodes[role]["device_id"],
                    "boot_id": nodes[role]["boot_id"],
                    "connection_id": node["connection_id"],
                }
        return bindings

    def exact_cases(rows):
        return (
            len(rows) == len(expected)
            and {(row["role"], row["repetition"]) for row in rows} == expected
            and all(
                row["group"] == "C1"
                and row["driver"] == "memory_idle"
                and row["observation_ms"] == 30000
                for row in rows
            )
        )

    if reservation.exists():
        raise PermissionError("The approved MEM-01 C1 matrix was already reserved")
    if operation_deadline - monotonic() < len(expected) * 45:
        raise TimeoutError(
            "The six idle observations and cleanup no longer fit the window"
        )
    before = idle_bindings(operation_deadline)
    preview = client.request(
        "/api/procedures/matrix/preview", body, deadline=operation_deadline
    )
    digest = preview["sha256"]
    if (
        preview["catalog_id"] != "MEM-01"
        or preview["ready_case_count"] != len(expected)
        or not exact_cases(preview["cases"])
        or not isinstance(digest, str)
        or not re.fullmatch(r"[0-9a-f]{64}", digest)
    ):
        raise RuntimeError("The exact MEM-01 C1 subset is unavailable")
    write_json(reservation, {"plan_sha256": digest, "case_count": len(expected)})
    try:
        run = run_case(
            client,
            policy,
            transaction,
            f"/api/procedures/matrix?expected_plan_sha256={digest}",
            "/api/procedures/runs",
            body,
            operation_deadline,
            radio=False,
            roles=roles,
            absolute_cleanup_deadline=deadline,
        )
    except (KeyboardInterrupt, OSError, RuntimeError, ValueError):
        transaction.uncertain = True
        raise
    transaction.uncertain = True
    completed = [row for row in run["cases"] if row["status"] == "completed"]
    observed = [
        (row.get("observation_ids") or {}).get(row["role"]) for row in completed
    ]
    if (
        run["catalog_id"] != "MEM-01"
        or run["sha256"] != digest
        or not exact_cases(run["cases"])
        or run.get("physical_bindings") != before
        or before != idle_bindings(deadline)
        or None in observed
        or len(set(observed)) != len(completed)
        or not all(
            row.get("cleanup_verified") is True
            for row in run["cases"]
            if row["status"] not in ("pending", "skipped")
        )
    ):
        raise RuntimeError(
            "MEM-01 C1 connection or memory observation cleanup is unconfirmed"
        )
    transaction.uncertain = False
    passed = sum(row["assessment"] == "pass" for row in completed)
    return {
        "run_id": run["id"],
        "evidence": f"/api/procedures/runs/{run['id']}/export/zip",
        "planned_cases": len(expected),
        "passed_cases": passed,
        "outcome": run["status"],
        "assessment": run["assessment"],
        "ok": run["status"] == "completed"
        and run["assessment"] == "pass"
        and passed == len(expected),
    }


def mem01_codec_enrollment_source(policy):
    return {"approved_start_at": policy.mem01_codec_start_at.isoformat()}


def run_mem01_codec(client, root, policy, transaction, deadline):
    roles = ("A", "B")
    body = {
        "catalog_id": "MEM-01",
        "groups": ["C3"],
        "case_ids": list(MEM01_CODEC_CASE_IDS),
    }
    reservation = root / f"{MEM01_CODEC_ACTION}-{policy.policy_id}.json"
    operation_deadline = deadline - MEM01_CODEC_CLEANUP_S
    minimum_duration = MEM01_CODEC_CASE_BUDGET_S * len(MEM01_CODEC_CASE_IDS)

    def identities(until):
        snapshot = client.request("/api/state", deadline=until)
        idle = verify_idle(snapshot, policy)
        result = {}
        for node in snapshot["hardware_nodes"]:
            role = node["id"]
            if role not in roles:
                continue
            health = node.get("health") or {}
            buffers = (health.get("memory") or {}).get("buffers") or {}
            if (
                health.get("security_ready") is not False
                or node.get("control_transport") != "native_usb"
                or node.get("wire_profile") != "node_control"
                or not node.get("connection_id")
                or any(
                    not idle[role][key]
                    for key in (
                        "firmware_build_id",
                        "schema_sha256",
                        "board_manifest_hash",
                    )
                )
                or buffers.get("diagnostic") != 0
                or buffers.get("artifacts_reserved") != 0
                or node.get("port")
                != verified_port(client, policy.devices[role], until)
            ):
                raise RuntimeError(
                    f"MEM-01 codec requires the original unkeyed USB node {role}"
                )
            result[role] = {
                key: idle[role][key]
                for key in (
                    "device_id",
                    "boot_id",
                    "firmware_build_id",
                    "schema_sha256",
                    "board_manifest_hash",
                    "port",
                )
            } | {"connection_id": node["connection_id"], "role": role}
        if set(result) != set(roles) or any(
            not all(node[key] for node in result.values())
            or len({node[key] for node in result.values()}) != 2
            for key in ("boot_id", "port", "connection_id")
        ):
            raise ValueError(
                "MEM-01 codec requires two distinct current boot and USB identities"
            )
        return result

    if reservation.exists():
        raise PermissionError("The approved MEM-01 codec matrix was already reserved")
    if operation_deadline - monotonic() <= minimum_duration:
        raise TimeoutError(
            "The exact MEM-01 codec observations and cleanup no longer fit"
        )
    before = identities(operation_deadline)
    if "enroll" in policy.actions:
        enrolled = read_json(
            root / f"{MEM01_CODEC_ACTION}-{policy.policy_id}-enrollment.json"
        )
        if (
            enrolled["status"] != "confirmed"
            or enrolled["source"] != mem01_codec_enrollment_source(policy)
            or any(
                value != enrolled["nodes"][role][key]
                for role, node in before.items()
                for key, value in node.items()
                if key != "role"
            )
        ):
            raise ValueError("MEM-01 codec node connection changed after enrollment")
    preview = client.request(
        "/api/procedures/matrix/preview", body, deadline=operation_deadline
    )
    if (
        preview["catalog_id"] != "MEM-01"
        or preview["sha256"] != MEM01_CODEC_PLAN_SHA256
        or preview["ready_case_count"] != len(MEM01_CODEC_CASE_IDS)
        or not exact_mem01_codec_cases(preview["cases"])
    ):
        raise RuntimeError("The exact MEM-01 C3 codec subset is unavailable")
    transaction.record["mem01_codec_plan"] = before
    write_json(
        reservation,
        {
            "plan_sha256": MEM01_CODEC_PLAN_SHA256,
            "case_ids": list(MEM01_CODEC_CASE_IDS),
            "identities": before,
        },
    )
    try:
        run = run_case(
            client,
            policy,
            transaction,
            f"/api/procedures/matrix?expected_plan_sha256={MEM01_CODEC_PLAN_SHA256}",
            "/api/procedures/runs",
            body,
            operation_deadline,
            radio=False,
            roles=roles,
            absolute_cleanup_deadline=deadline,
        )
    except (KeyboardInterrupt, OSError, RuntimeError, ValueError):
        transaction.uncertain = True
        raise
    transaction.uncertain = True
    completed = [row for row in run["cases"] if row["status"] == "completed"]
    observations = [
        (row.get("observation_ids") or {}).get(row["role"]) for row in completed
    ]
    operations = [row.get("audio_operation_id") for row in completed]
    bindings = {
        role: {
            key: before[role][key]
            for key in ("role", "device_id", "boot_id", "connection_id")
        }
        for role in roles
    }
    if (
        run["catalog_id"] != "MEM-01"
        or run["sha256"] != MEM01_CODEC_PLAN_SHA256
        or not exact_mem01_codec_cases(run["cases"])
        or run.get("physical_bindings") != bindings
        or before != identities(deadline)
        or any(
            None in ids or len(set(ids)) != len(completed)
            for ids in (observations, operations)
        )
        or any(
            row.get("cleanup_verified") is not True
            for row in run["cases"]
            if row["status"] not in ("pending", "skipped")
        )
    ):
        raise RuntimeError(
            "MEM-01 codec connection or observer and artifact cleanup is unconfirmed"
        )
    transaction.uncertain = False
    passed = sum(row["assessment"] == "pass" for row in completed)
    return {
        "run_id": run["id"],
        "evidence": f"/api/procedures/runs/{run['id']}/export/zip",
        "planned_cases": len(MEM01_CODEC_CASE_IDS),
        "passed_cases": passed,
        "outcome": run["status"],
        "assessment": run["assessment"],
        "hardware_qualified": False,
        "ok": run["status"] == "completed"
        and run["assessment"] == "pass"
        and passed == len(MEM01_CODEC_CASE_IDS),
    }


def run_deploy(client, policy, transaction, args, deadline):
    from hil_firmware import install_app, verify_backup, verify_build

    device = policy.devices[args.role]
    port = verified_port(client, device, deadline)
    allowed = (
        device.restore_manifest_sha256
        if args.command == "restore"
        else device.deploy_manifest_sha256
    )
    with args.manifest.open("rb") as manifest:
        manifest_digest = hashlib.file_digest(manifest, "sha256").hexdigest()
    if manifest_digest not in allowed:
        raise PermissionError(
            "Deployment manifest hash is not approved for this device"
        )
    build = verify_build(args.manifest)
    digest = build["artifacts"]["app"]["sha256"]
    if (
        build["firmware_build_id"] not in device.build_ids
        or build["hardware_profile"] != device.variant
        or (
            build.get("board_manifest_sha256") != device.board_manifest_sha256
            and (
                build.get("board_profile_id") == "heltec_wifi_lora32_v43_homar_c5"
                or device.board_manifest_sha256 is not None
            )
        )
        or build["dirty"]
    ):
        raise PermissionError(
            "Manifest hash, build identity or clean board profile is not approved"
        )
    nodes = verify_idle(
        client.request("/api/state", deadline=deadline), policy, allow_previous=True
    )
    node = nodes[args.role]
    if node["port"] != port:
        raise RuntimeError("Approved device port changed")
    if device.verified_backup_sha256 is None:
        raise PermissionError("No verified backup is approved for this device")
    verify_backup(
        args.verified_backup,
        device.device_id,
        args.manifest,
        device.verified_backup_sha256,
    )
    transaction.uncertain = True
    disconnected = client.request(
        f"/api/nodes/{args.role}/connection", {"port": None}, deadline=deadline
    )
    if disconnected.get("connected") is not False:
        raise RuntimeError("Backend did not release the port")
    remaining = min(300, int(deadline - monotonic()))
    if remaining <= 0:
        raise TimeoutError("No deployment time remains")
    result = install_app(
        port,
        device.device_id,
        args.manifest,
        args.evidence_dir,
        device.variant,
        remaining,
        authorized_manifest_sha256=manifest_digest,
        authorized_board_manifest_sha256=device.board_manifest_sha256,
        verified_backup=args.verified_backup,
        approved_backup_sha256=device.verified_backup_sha256,
        esptool=Path.home() / ".espressif/python_env/idf6.0_py3.14_env/bin/esptool",
        expected_current_build=node["firmware_build_id"],
        attempts=policy.flash_connect_attempts,
    )
    port = verified_port(client, device, deadline, wait_for_usb=True)
    client.request(
        f"/api/nodes/{args.role}/connection", {"port": port}, deadline=deadline
    )
    after = verify_idle(
        client.request("/api/state", deadline=deadline), policy, allow_previous=True
    )
    if (
        after[args.role]["firmware_build_id"] != build["firmware_build_id"]
        or after[args.role]["boot_id"] == node["boot_id"]
    ):
        raise RuntimeError("The deployed build and fresh boot have not been confirmed")
    transaction.uncertain = False
    return {
        "deployment": result,
        "nodes": after,
        "artifact_sha256": digest,
        "manifest_sha256": manifest_digest,
    }


def authorized_operation(args, root):
    ensure_state(root)
    with exclusive_lock(root, STATE_LOCK):
        policy = Policy.model_validate_json(json.dumps(read_json(root / "policy.json")))
        now = datetime.now(UTC)
        matched = policy.sec04_matched_source
        if (
            args.command not in policy.actions
            or args.task not in policy.task_ids
            or args.actor != policy.operator
            or ROOT != policy.approved_workspace.resolve()
            or policy.expires_at <= now
            or (matched is not None and now < matched.approved_start_at)
            or (
                policy.mem01_codec_start_at is not None
                and now < policy.mem01_codec_start_at
            )
        ):
            raise PermissionError(
                "The operator, task, workspace, command or policy window is not approved"
            )
        deadline_utc = policy.expires_at
        matched_enrollment = matched is not None and args.command == "enroll"
        codec_enrollment = (
            policy.mem01_codec_start_at is not None and args.command == "enroll"
        )
        if codec_enrollment:
            deadline_utc = policy.mem01_codec_start_at.astimezone(UTC) + timedelta(
                seconds=MEM01_CODEC_DURATION_S
                - MEM01_CODEC_CLEANUP_S
                - MEM01_CODEC_CASE_BUDGET_S * len(MEM01_CODEC_CASE_IDS)
            )
            if deadline_utc <= now:
                raise TimeoutError("The MEM-01 codec enrollment window expired")
        if matched_enrollment:
            deadline_utc = matched.approved_start_at.astimezone(UTC) + timedelta(
                seconds=sec04_memory_recovery.PREFLIGHT_MAX_S
            )
            if deadline_utc <= now:
                raise TimeoutError("The matched SEC-04 enrollment window expired")
        token = os.environ.get(BACKEND_TOKEN_ENV, "")
        if not token:
            raise PermissionError("A managed backend credential is required")
        deadline = monotonic() + min(
            policy.max_operation_s,
            (deadline_utc - now).total_seconds(),
        )
        transaction = Transaction(
            root,
            args.actor,
            args.task,
            args.command,
            reconcile=args.command == "reconcile",
            deadline=deadline,
            work_deadline=(
                deadline - policy.cleanup_s
                if args.command in MANAGED_LOCAL_MATRIX_CATALOGS
                else None
            ),
        )
        try:
            client = Backend(token, transaction)
            if (
                client.request("/api/hil/guard", deadline=deadline).get("managed")
                is not True
            ):
                raise RuntimeError(
                    "Mutating HIL operations require the managed backend"
                )
            if args.command == "enroll":
                if matched_enrollment:
                    return matched_sec04_enrollment(
                        client, root, policy, transaction, deadline
                    )
                if codec_enrollment:
                    return bounded_local_enrollment(
                        client,
                        root,
                        policy,
                        transaction,
                        deadline,
                        MEM01_CODEC_ACTION,
                        "mem01_codec_enrollment",
                        mem01_codec_enrollment_source(policy),
                    )
                return enroll(client, policy, transaction, deadline)
            if args.command == "smoke":
                return run_smoke(client, root, policy, transaction, args.case, deadline)
            if args.command == "serial-check":
                return check_serial(client, policy, transaction, deadline, args.role)
            if args.command == "sec04":
                return run_sec04(client, root, policy, transaction, deadline)
            if args.command == "mem01-idle":
                return run_mem01_idle(client, root, policy, transaction, deadline)
            if args.command == MEM01_CODEC_ACTION:
                return run_mem01_codec(client, root, policy, transaction, deadline)
            if args.command in ("deploy", "restore"):
                return run_deploy(client, policy, transaction, args, deadline)
            restored = enroll(client, policy, transaction, deadline)
            return {**restored, "reconciled": True}
        finally:
            transaction.finish()


def cli():
    from hil_firmware import PROFILES

    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status")
    collect = sub.add_parser("result")
    collect.add_argument("run_id", type=UUID)
    collect.add_argument("--kind", choices=("radio", "procedure"), default="radio")
    verify = sub.add_parser("verify-build")
    verify.add_argument("manifest", type=Path)
    build = sub.add_parser("build")
    build.add_argument("--profile", required=True, choices=tuple(PROFILES))
    build.add_argument("--output", type=Path, required=True)
    build.add_argument("--checkout", type=Path, default=ROOT)
    build.add_argument(
        "--idf-path", type=Path, default=Path.home() / ".espressif/v6.0.2/esp-idf"
    )
    build.add_argument(
        "--idf-python-env",
        type=Path,
        default=Path.home() / ".espressif/python_env/idf6.0_py3.14_env",
    )
    build.add_argument("--timeout", type=int, default=420)

    for command in (
        "enroll",
        "serial-check",
        "smoke",
        "deploy",
        "restore",
        "reconcile",
    ):
        operation = sub.add_parser(command)
        operation.add_argument("--actor", required=True)
        operation.add_argument("--task", required=True)
        if command == "smoke":
            operation.add_argument("case")
        if command == "serial-check":
            operation.add_argument("--role", choices=("A", "B"))
        if command in ("deploy", "restore"):
            operation.add_argument("role", choices=("A", "B"))
            operation.add_argument("--manifest", type=Path, required=True)
            operation.add_argument("--verified-backup", type=Path, required=True)
            operation.add_argument("--evidence-dir", type=Path, required=True)

    args = parser.parse_args()
    root = state_root()
    try:
        if args.command == "status":
            state = Backend().request("/api/state")
            bench = {
                key: value for key, value in bench_state(root).items() if key != "grant"
            }
            result = {
                "bench": bench,
                "backend_busy": state["bench_busy"],
                "nodes": node_status(state),
            }
        elif args.command == "result":
            prefix = (
                "/api/radio/runs/" if args.kind == "radio" else "/api/procedures/runs/"
            )
            result = Backend().request(prefix + str(args.run_id))
        elif args.command == "verify-build":
            from hil_firmware import verify_build

            result = verify_build(args.manifest)
        elif args.command == "build":
            from hil_firmware import build_firmware

            result = build_firmware(
                args.checkout,
                args.output,
                args.profile,
                args.idf_path,
                args.timeout,
                idf_python_env=args.idf_python_env,
            )
        else:
            result = {
                "actor": args.actor,
                "task": args.task,
                **authorized_operation(args, root),
            }
    except KeyboardInterrupt:
        print(
            json.dumps(
                {
                    "ok": False,
                    "error": "Interrupted; inspect HIL status before retrying",
                }
            )
        )
        return 130
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1
    print(json.dumps({"ok": True, **result}, indent=2))
    return 0 if result.get("ok", True) else 1


if __name__ == "__main__":
    sys.exit(cli())
