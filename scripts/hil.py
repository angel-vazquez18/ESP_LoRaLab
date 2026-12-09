"""Execute bounded HIL operations through the managed testbed and verified ESP-IDF tools."""

import argparse
import hashlib
import json
import os
import re
import sys
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic, sleep
from typing import Annotated, Literal
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import UUID

from lora_testbed.hil_coordination import (
    BACKEND_TOKEN_ENV,
    STATE_LOCK,
    TOKEN_HEADER,
    TRANSACTION_HEADER,
    Transaction,
    bench_state,
    ensure_state,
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
Action = Literal["enroll", "serial-check", "smoke", "deploy", "restore", "reconcile"]
Identifier = Annotated[
    str, StringConstraints(pattern=r"^[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,63}$")
]
Digest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
ROOT = Path(__file__).resolve().parents[1]


class ApprovedDevice(StrictModel):
    device_id: str = Field(pattern=r"^esp-[0-9a-f]{12}$")
    variant: Literal["heltec_v4_3_kct8103l", "heltec_v4_2_gc1109"]
    build_ids: set[Digest] = Field(min_length=1)
    verified_backup_sha256: Digest | None = None
    deploy_manifest_sha256: set[Digest] = Field(default_factory=set)
    restore_manifest_sha256: set[Digest] = Field(default_factory=set)


class Policy(StrictModel):
    policy_id: Identifier
    operator: Identifier
    task_ids: set[Identifier] = Field(min_length=1)
    expires_at: AwareDatetime
    actions: set[Action] = Field(min_length=1)
    devices: dict[Role, ApprovedDevice]
    max_operation_s: int = Field(gt=0, le=3600)
    cleanup_s: int = Field(gt=0, le=120)
    max_rf_budget_ms: int = Field(ge=0)
    approved_smokes: dict[Identifier, RadioRunRequest] = Field(default_factory=dict)
    approved_workspace: Path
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


def verify_idle(snapshot, policy, *, roles=("A", "B"), radio=False):
    if snapshot["bench_busy"] is not False:
        raise RuntimeError("The testbed still owns an operation")
    nodes = node_status(snapshot)
    for role in roles:
        device = policy.devices[role]
        node = nodes[role]
        if (
            node["device_id"] != device.device_id
            or node["firmware_build_id"] not in device.build_ids
            or node["variant"] != device.variant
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
    nodes = verify_idle(client.request("/api/state", deadline=deadline), policy)
    transaction.uncertain = False
    return {"nodes": nodes}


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


def run_case(
    client, policy, transaction, start, prefix, body, deadline, *, radio, roles
):
    transaction.uncertain = True
    # A timeout during this POST cannot establish whether a run started. Preserve quarantine.
    path = saved_run_path(prefix, client.request(start, body, deadline=deadline))
    transaction.record["run_id"] = path.rsplit("/", 1)[-1]
    transaction.record["run_path"] = path
    write_json(transaction.path, transaction.record)
    try:
        run = wait_run(client, path, deadline)
        verify_cleanup(
            client, policy, transaction, run, deadline, radio=radio, roles=roles
        )
    except (KeyboardInterrupt, OSError, RuntimeError, ValueError):
        cleanup_deadline = monotonic() + policy.cleanup_s
        stop = (
            path + "/stop"
            if radio
            else ("/api/procedures/stop?expected_run_id=" + path.rsplit("/", 1)[-1])
        )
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
            client, policy, transaction, run, cleanup_deadline, radio=radio, roles=roles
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
        or build["dirty"]
    ):
        raise PermissionError(
            "Manifest hash, build identity or clean board profile is not approved"
        )
    nodes = verify_idle(client.request("/api/state", deadline=deadline), policy)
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
    after = verify_idle(client.request("/api/state", deadline=deadline), policy)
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
        if (
            args.command not in policy.actions
            or args.task not in policy.task_ids
            or args.actor != policy.operator
            or ROOT != policy.approved_workspace.resolve()
            or policy.expires_at <= datetime.now(UTC)
        ):
            raise PermissionError(
                "The operator, task, workspace, command or policy window is not approved"
            )
        token = os.environ.get(BACKEND_TOKEN_ENV, "")
        if not token:
            raise PermissionError("A managed backend credential is required")
        deadline = monotonic() + min(
            policy.max_operation_s,
            (policy.expires_at - datetime.now(UTC)).total_seconds(),
        )
        transaction = Transaction(
            root,
            args.actor,
            args.task,
            args.command,
            reconcile=args.command == "reconcile",
            deadline=deadline,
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
                return enroll(client, policy, transaction, deadline)
            if args.command == "smoke":
                return run_smoke(client, root, policy, transaction, args.case, deadline)
            if args.command == "serial-check":
                return check_serial(client, policy, transaction, deadline, args.role)
            if args.command in ("deploy", "restore"):
                return run_deploy(client, policy, transaction, args, deadline)
            restored = enroll(client, policy, transaction, deadline)
            return {**restored, "reconciled": True}
        finally:
            transaction.finish()


def cli():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status")
    collect = sub.add_parser("result")
    collect.add_argument("run_id", type=UUID)
    collect.add_argument("--kind", choices=("radio", "procedure"), default="radio")
    verify = sub.add_parser("verify-build")
    verify.add_argument("manifest", type=Path)
    build = sub.add_parser("build")
    build.add_argument(
        "--profile", required=True, choices=("v43-playback", "v42-audio", "v43-lab")
    )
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
