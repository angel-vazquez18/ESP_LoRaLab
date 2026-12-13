"""Shared, fail-closed bench ownership for the managed HIL workflow."""

import fcntl
import hashlib
import hmac
import json
import os
import stat
import tempfile
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic, sleep
from uuid import uuid4

TOKEN_HEADER = "X-LoRaLab-HIL-Token"
TRANSACTION_HEADER = "X-LoRaLab-HIL-Transaction"
BACKEND_TOKEN_ENV = "LORALAB_HIL_TOKEN"
STATE_LOCK = "bench.lock"
MEM01_CODEC_ACTION = "mem01-codec"
MEM01_CODEC_CASE_IDS = tuple(
    f"MEM-01-{ordinal:03d}-C3-{variant}"
    for first, variant in ((7, "encode"), (19, "decode"))
    for ordinal in range(first, first + 6)
)
MEM01_CODEC_PLAN_SHA256 = "26b645accd027ee566f8a568e3f5783f9ce30c4133234a16f68b9b20ae8a8be7"
MEM01_CODEC_PCM_SHA256 = "bb918147fe10391b43adeba4bd21b9ef32e5bd6c5076c3517733a05ed6dd0569"
MEM01_CODEC_DURATION_S = 25 * 60
MEM01_CODEC_CLEANUP_S = 5 * 60
MEM01_CODEC_CASE_BUDGET_S = 85
MANAGED_LOCAL_MATRIX_CATALOGS = {
    "sec04": "SEC-04", "mem01-idle": "MEM-01", MEM01_CODEC_ACTION: "MEM-01",
}


def exact_mem01_codec_cases(cases):
    return (
        [case["id"] for case in cases] == list(MEM01_CODEC_CASE_IDS)
        and all(
            case["group"] == "C3"
            and case["driver"] == "memory_audio_local"
            and case["observation_ms"] == 30000
            and case["sample_count"] == 24000
            and case["variant"] == ("encode" if index < 6 else "decode")
            and case["role"] == ("A" if index % 6 < 3 else "B")
            and case["repetition"] == index % 3 + 1
            for index, case in enumerate(cases)
        )
    )


def state_root() -> Path:
    return Path.home() / ".local" / "state" / "esp-loralab"


def ensure_state(root: Path) -> None:
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = root.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError("HIL state directory must be private and owned by the current user")


def read_private_bytes(path: Path) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise PermissionError(f"{path.name} must be a private regular file")
        data = stream.read(1024 * 1024 + 1)
    if len(data) > 1024 * 1024:
        raise ValueError(f"{path.name} exceeds the HIL state size limit")
    return data


def read_json(path: Path) -> dict:
    record = json.loads(read_private_bytes(path))
    if not isinstance(record, dict):
        raise ValueError(f"{path.name} must contain a JSON object")
    return record


def write_json(path: Path, record: dict) -> None:
    fd, name = tempfile.mkstemp(prefix=f".{path.name}-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(record, stream, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


@contextmanager
def exclusive_lock(root: Path, name: str, wait_s: float = 0):
    ensure_state(root)
    fd = os.open(root / name, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(fd, "r+b") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise PermissionError("HIL lock must be a private regular file")
        deadline = monotonic() + wait_s
        while True:
            try:
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError as exc:
                if monotonic() >= deadline:
                    raise TimeoutError(f"HIL lock in use: {name}") from exc
                sleep(min(0.05, max(0, deadline - monotonic())))
        yield  # Closing the descriptor releases the OS lock, including on process exit.


def bench_state(root: Path) -> dict:
    try:
        return read_json(root / "bench.json")
    except FileNotFoundError:
        return {"state": "idle"}


def authorized_request(root: Path, token: str, supplied: str, transaction: str) -> dict | None:
    if not supplied.isascii() or not hmac.compare_digest(supplied, token) or not transaction:
        return None
    try:
        with exclusive_lock(root, STATE_LOCK):
            return None  # No executor owns the bench, even if a stale journal remains.
    except TimeoutError:
        state = bench_state(root)
        pid = state.get("pid")
        if (
            state.get("state") == "active"
            and state.get("transaction") == transaction
            and type(pid) is int
            and pid > 0
            and process_exists(pid)
        ):
            return state
        return None


def process_exists(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class Transaction:
    """The caller holds the bench lock through verified cleanup."""

    def __init__(
        self,
        root: Path,
        actor: str,
        task: str,
        action: str,
        *,
        reconcile: bool = False,
        deadline: float | None = None,
        work_deadline: float | None = None,
    ):
        old = bench_state(root)
        if old.get("state") != "idle":
            if not reconcile:
                raise RuntimeError("Unsettled bench transaction; attended reconciliation required")
            if old.get("pid") and process_exists(old["pid"]):
                raise RuntimeError("Previous bench owner may still be running")
        self.path = root / "bench.json"
        self.record = {
            "state": "active",
            "transaction": uuid4().hex,
            "pid": os.getpid(),
            "actor": actor,
            "task": task,
            "action": action,
            "deadline_monotonic": deadline,
            "work_deadline_monotonic": work_deadline,
            "started_at": datetime.now(UTC).isoformat(),
        }
        self.uncertain = reconcile
        write_json(self.path, self.record)

    def grant(self, method: str, path: str, body: bytes) -> None:
        self.record["grant"] = {
            "id": uuid4().hex,
            "method": method,
            "path": path,
            "sha256": hashlib.sha256(body).hexdigest(),
        }
        write_json(self.path, self.record)

    def finish(self):
        self.record.pop("grant", None)
        write_json(
            self.path,
            {
                **self.record,
                "state": "quarantined" if self.uncertain else "idle",
                "finished_at": datetime.now(UTC).isoformat(),
            },
        )


class ManagedCaseGuard:
    """Carry internal matched-plan authority through the existing host start lock."""

    def __init__(self, check, sec04_plan=None, *, mem01_codec_plan=None):
        self.check = check
        self.sec04_plan = sec04_plan
        self.mem01_codec_plan = mem01_codec_plan

    def __call__(self, duration_s=0):
        self.check(duration_s)

    def check_cleanup(self, duration_s=0):
        self.check(duration_s, cleanup=True)
