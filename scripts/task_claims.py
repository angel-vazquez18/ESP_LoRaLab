"""Coordinate worker assignments across worktrees without writing GitHub state."""

import argparse
import fcntl
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import tomllib
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
STATE_DIR = Path.home() / ".local/state/esp-loralab"
DEFAULT_MAX_WORKERS = 4
LOCK_TIMEOUT_S = 5.0
DEFAULT_MINUTES = 60
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z")
SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")


def worker_limit():
    try:
        with (ROOT / ".codex/config.toml").open("rb") as stream:
            config = tomllib.load(stream)
    except FileNotFoundError:
        return DEFAULT_MAX_WORKERS
    maximum = config.get("agents", {}).get(
        "max_concurrent_threads_per_session", DEFAULT_MAX_WORKERS
    )
    if type(maximum) is not int or maximum < 1:
        raise ValueError("Configure a positive integer native worker limit")
    return maximum


def identifier(value):
    if not NAME.fullmatch(value):
        raise argparse.ArgumentTypeError("Use 1–64 letters, digits, periods, dashes or underscores")
    return value


def minutes(value):
    span = int(value)
    if not 1 <= span <= 1440:
        raise argparse.ArgumentTypeError("Choose 1–1440 minutes")
    return span


def git(path, *args):
    return subprocess.run(
        ["git", "-C", str(path), *args],
        check=True,
        capture_output=True,
        text=True,
        timeout=LOCK_TIMEOUT_S,
    ).stdout.strip()


def worktree_path(path, base, *, clean):
    root = Path(path).resolve(strict=True)
    top, git_dir, common, head, symbolic = git(
        root, "rev-parse", "--path-format=absolute", "--show-toplevel", "--absolute-git-dir",
        "--git-common-dir", "HEAD", "--symbolic-full-name", "HEAD",
    ).splitlines()
    expected_common = git(ROOT, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if Path(top).resolve() != root or Path(git_dir).resolve() == Path(common).resolve():
        raise ValueError("Use the root of a separate linked Git worktree")
    if Path(common).resolve() != Path(expected_common).resolve():
        raise ValueError("The worktree is not linked to this repository")
    if head != base or symbolic != "HEAD":
        raise ValueError("The worktree must remain detached at its approved base SHA")
    if clean and git(root, "status", "--porcelain=v1", "--untracked-files=normal"):
        raise ValueError("The worktree must be clean before claiming a new task")
    return root


def normalize_scope(root, scopes):
    result = set()
    for value in scopes:
        scope = PurePosixPath(value)
        if (
            not scope.parts
            or scope.is_absolute()
            or ".." in scope.parts
            or any(part.casefold() == ".git" for part in scope.parts)
            or "\\" in value
            or any(ord(char) < 32 or ord(char) == 127 for char in value)
        ):
            raise ValueError("Each scope must be a specific repository-relative file or directory")
        path = root.joinpath(*scope.parts)
        if path.resolve() != path:
            raise ValueError(f"Scope crosses a symbolic link: {value}")
        result.add(scope.as_posix())
    return sorted(result)


def overlaps(left, right):
    a, b = PurePosixPath(left.casefold()), PurePosixPath(right.casefold())
    return a == b or a in b.parents or b in a.parents


@contextmanager
def claim_lock(state_dir):
    state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(state_dir / "task-claims.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    deadline = time.monotonic() + LOCK_TIMEOUT_S
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("Task claims are locked. Try again.") from None
                time.sleep(0.025)
        yield state_dir / "task-claims.json"
    finally:
        os.close(fd)


def load_claims(path):
    try:
        document = json.loads(path.read_text())
    except FileNotFoundError:
        return {}
    if not isinstance(document, dict) or document.get("version") != 1:
        raise ValueError("Unknown task claims format; inspect the state before updating it")
    claims = document.get("claims")
    if not isinstance(claims, dict):
        raise TypeError("Invalid task claims state")
    for task, claim in claims.items():
        if (
            not NAME.fullmatch(task)
            or not isinstance(claim, dict)
            or not all(isinstance(claim.get(key), str) for key in ("owner", "worktree", "base"))
            or not isinstance(claim.get("scopes"), list)
            or not all(isinstance(scope, str) for scope in claim["scopes"])
            or not all(type(claim.get(key)) is int for key in ("started_at", "expires_at"))
        ):
            raise ValueError("Invalid task claim; inspect the state before updating it")
    return claims


def save_claims(path, claims):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as output:
        pending = Path(output.name)
        try:
            json.dump({"version": 1, "claims": claims}, output, indent=2, sort_keys=True)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
            os.replace(pending, path)
        finally:
            pending.unlink(missing_ok=True)


def create_claim(claims, args, now, maximum_workers):
    if args.task in claims:
        raise ValueError("This task already has a claim")
    if len(claims) >= maximum_workers:
        raise ValueError(f"All {maximum_workers} worker slots are claimed")
    if not SHA.fullmatch(args.base):
        raise ValueError("Pass the full approved base commit SHA")
    root = worktree_path(args.worktree, args.base, clean=True)
    scopes = normalize_scope(root, args.scope)
    for other, claim in claims.items():
        if claim["owner"].casefold() == args.owner.casefold():
            raise ValueError(f"This worker already owns {other}")
        if claim["worktree"].casefold() == str(root).casefold():
            raise ValueError(f"This worktree is already assigned to {other}")
        if any(overlaps(a, b) for a in scopes for b in claim["scopes"]):
            raise ValueError(f"The requested scope overlaps {other}")
    claims[args.task] = {
        "owner": args.owner,
        "worktree": str(root),
        "base": args.base,
        "scopes": scopes,
        "started_at": now,
        "expires_at": now + args.minutes * 60,
    }


def row(task, claim, now):
    return {"task": task, **claim, "stale": now >= claim["expires_at"]}


def execute(args):
    with claim_lock(args.state_dir) as state_file:
        claims = load_claims(state_file)
        now = int(time.time())
        maximum_workers = worker_limit()
        if args.command == "list":
            return {
                "maximum_workers": maximum_workers,
                "available_workers": max(0, maximum_workers - len(claims)),
                "claims": [row(task, claim, now) for task, claim in sorted(claims.items())],
            }
        if args.command == "claim":
            create_claim(claims, args, now, maximum_workers)
            result = row(args.task, claims[args.task], now)
        else:
            claim = claims.get(args.task)
            if claim is None or claim["owner"] != args.owner:
                raise ValueError("Only the recorded owner can resume or release this claim")
            result = row(args.task, claim, now)
            if args.command == "release":
                del claims[args.task]
            else:
                root = worktree_path(claim["worktree"], claim["base"], clean=False)
                normalize_scope(root, claim["scopes"])
                claim["expires_at"] = now + args.minutes * 60
                result = row(args.task, claim, now)
        save_claims(state_file, claims)
        return result


def parser():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--state-dir", type=Path, default=STATE_DIR, help="Shared state directory")
    commands = cli.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="Show assignments, stale flags and remaining worker slots")
    for name in ("claim", "resume", "release"):
        command = commands.add_parser(name)
        command.add_argument("task", type=identifier)
        command.add_argument("--owner", required=True, type=identifier)
        if name in ("claim", "resume"):
            command.add_argument("--minutes", type=minutes, default=DEFAULT_MINUTES)
        if name == "claim":
            command.add_argument("--worktree", required=True, type=Path)
            command.add_argument("--base", required=True)
            command.add_argument("--scope", required=True, action="append")
    return cli


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        print(json.dumps(execute(args), indent=2, sort_keys=True))
    except (OSError, TypeError, ValueError, subprocess.SubprocessError) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
