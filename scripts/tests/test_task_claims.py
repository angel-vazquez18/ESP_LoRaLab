"""Software-only assignment tests using disposable local Git fixtures."""

import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "task_claims.py"
spec = importlib.util.spec_from_file_location("task_claims", SCRIPT)
coordinator = importlib.util.module_from_spec(spec)
spec.loader.exec_module(coordinator)


def git(root, *args, **kwargs):
    return subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        check=True,
        text=True,
        **kwargs,
    ).stdout.strip()


@pytest.fixture()
def repository(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    tree = git(root, "mktree", input="")
    base = git(
        root,
        "-c", "user.name=Fixture",
        "-c", "user.email=fixture@example.invalid",
        "commit-tree", tree, "-m", "fixture base",
    )
    git(root, "update-ref", "HEAD", base)
    monkeypatch.setattr(coordinator, "ROOT", root)
    script = root / "scripts" / SCRIPT.name
    script.parent.mkdir()
    shutil.copyfile(SCRIPT, script)
    return root, base, script


def detached(repository, name):
    root, base, _ = repository
    target = root.parent / name
    git(root, "worktree", "add", "-q", "--detach", str(target), base)
    return str(target)


def args(state, *values):
    return coordinator.parser().parse_args(["--state-dir", str(state), *values])


def claim_args(task, owner, worktree, base, scope):
    return [
        "claim", task, "--owner", owner, "--worktree", str(worktree),
        "--base", base, "--scope", scope,
    ]


def test_resume_revalidates_base_and_keeps_uncommitted_edit(repository, tmp_path):
    _, base, _ = repository
    state = tmp_path / "state"
    worktree = Path(detached(repository, "worker"))
    claim = coordinator.execute(args(state, *claim_args("A17", "worker1", worktree, base, "src")))
    assert claim["scopes"] == ["src"]
    (worktree / "src").mkdir()
    edit = worktree / "src" / "local.py"
    edit.write_text("work in progress\n")
    with pytest.raises(ValueError, match="recorded owner"):
        coordinator.execute(args(state, "resume", "A17", "--owner", "worker2"))
    resumed = coordinator.execute(
        args(state, "resume", "A17", "--owner", "worker1", "--minutes", "120")
    )
    assert resumed["base"] == base
    assert resumed["expires_at"] > claim["expires_at"]
    assert edit.read_text() == "work in progress\n"
    assert coordinator.execute(args(state, "list"))["available_workers"] == 3
    git(worktree, "checkout", "-q", "-b", "unexpected-branch")
    with pytest.raises(ValueError, match="detached"):
        coordinator.execute(args(state, "resume", "A17", "--owner", "worker1"))


def test_requires_linked_clean_detached_worktree_at_approved_base(repository, tmp_path):
    root, base, _ = repository
    state = tmp_path / "state"
    target = detached(repository, "worker")
    with pytest.raises(ValueError, match="separate linked"):
        coordinator.execute(args(state, *claim_args("a", "one", root, base, "firmware")))
    with pytest.raises(ValueError, match="approved base"):
        coordinator.execute(args(state, *claim_args("a", "one", target, "0" * 40, "firmware")))
    (Path(target) / "edit").write_text("existing edit")
    with pytest.raises(ValueError, match="clean"):
        coordinator.execute(args(state, *claim_args("a", "one", target, base, "firmware")))
    assert coordinator.execute(args(state, "list"))["claims"] == []


def test_conflicts_and_capacity(repository, tmp_path):
    _, base, _ = repository
    state = tmp_path / "state"
    paths = [detached(repository, f"worker{i}") for i in range(5)]
    coordinator.execute(args(state, *claim_args("a", "one", paths[0], base, "testbed/frontend")))
    for owner, worktree, scope, error in (
        ("two", paths[0], "docs", "worktree"),
        ("one", paths[1], "docs", "worker already"),
        ("two", paths[1], "testbed", "scope overlaps"),
        ("two", paths[1], "TESTBED/frontend/src/main.ts", "scope overlaps"),
    ):
        with pytest.raises(ValueError, match=error):
            coordinator.execute(args(state, *claim_args("b", owner, worktree, base, scope)))
    for index, scope in enumerate(("docs", "firmware", "testbed/tests"), 1):
        coordinator.execute(
            args(state, *claim_args(f"task{index}", f"agent{index}", paths[index], base, scope))
        )
    assert coordinator.execute(args(state, "list"))["available_workers"] == 0
    with pytest.raises(ValueError, match="4 worker slots"):
        coordinator.execute(args(state, *claim_args("e", "five", paths[4], base, "scripts")))


def test_stale_claim_keeps_scope_until_explicit_release(repository, tmp_path, monkeypatch):
    _, base, _ = repository
    state = tmp_path / "state"
    one = detached(repository, "one")
    two = detached(repository, "two")
    monkeypatch.setattr(coordinator.time, "time", lambda: 1000)
    coordinator.execute(args(state, *claim_args("a", "one", one, base, "firmware")))
    monkeypatch.setattr(coordinator.time, "time", lambda: 4600)
    listed = coordinator.execute(args(state, "list"))
    assert listed["claims"][0]["stale"] is True
    assert listed["available_workers"] == 3
    second = args(state, *claim_args("b", "two", two, base, "firmware/radio"))
    with pytest.raises(ValueError, match="scope overlaps"):
        coordinator.execute(second)
    with pytest.raises(ValueError, match="recorded owner"):
        coordinator.execute(args(state, "release", "a", "--owner", "two"))
    coordinator.execute(args(state, "release", "a", "--owner", "one"))
    assert coordinator.execute(second)["stale"] is False


def test_concurrent_conflicting_processes_cannot_both_claim(repository, tmp_path):
    _, base, script = repository
    state = tmp_path / "state"
    one = detached(repository, "one")
    two = detached(repository, "two")
    prefix = [sys.executable, str(script), "--state-dir", str(state)]
    first = subprocess.Popen(
        [*prefix, *claim_args("a", "one", one, base, "docs")],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    second = subprocess.Popen(
        [*prefix, *claim_args("b", "two", two, base, "docs/tasks")],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    try:
        outputs = [process.communicate(timeout=10) for process in (first, second)]
    finally:
        for process in (first, second):
            if process.poll() is None:
                process.kill()
                process.communicate()
    assert sorted(process.returncode for process in (first, second)) == [0, 1], outputs
    saved = json.loads((state / "task-claims.json").read_text())
    assert len(saved["claims"]) == 1


@pytest.mark.parametrize("scope", [".", "../outside", "/tmp", ".git/index", r"docs\file"])
def test_scope_must_be_specific_repository_path(tmp_path, scope):
    with pytest.raises(ValueError, match="repository-relative"):
        coordinator.normalize_scope(tmp_path, [scope])


def test_scope_rejects_paths_through_symlinks(tmp_path):
    (tmp_path / "link").symlink_to(tmp_path / "real")
    with pytest.raises(ValueError, match="symbolic link"):
        coordinator.normalize_scope(tmp_path, ["link/file"])


def test_corrupt_state_is_not_replaced(tmp_path):
    state_file = tmp_path / "task-claims.json"
    state_file.write_text('{"version": 99, "claims": {}}\n')
    with pytest.raises(ValueError, match="Unknown task claims format"):
        coordinator.execute(args(tmp_path, "list"))
    assert json.loads(state_file.read_text())["version"] == 99


def test_claims_use_the_native_project_limit(repository, tmp_path):
    root, base, _ = repository
    config = root / ".codex/config.toml"
    config.parent.mkdir()
    config.write_text("[agents]\nmax_concurrent_threads_per_session = 1\n")
    state = tmp_path / "state"
    first = detached(repository, "first")
    second = detached(repository, "second")
    coordinator.execute(args(state, *claim_args("a", "one", first, base, "docs")))
    assert coordinator.execute(args(state, "list"))["maximum_workers"] == 1
    with pytest.raises(ValueError, match="1 worker slots"):
        coordinator.execute(args(state, *claim_args("b", "two", second, base, "firmware")))
