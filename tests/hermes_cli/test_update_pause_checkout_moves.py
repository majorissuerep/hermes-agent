"""Every checkout-writing step binds the paused gateways' tree gate first (#132338 R3, thread 5).

The Windows pause records what "the tree before this update" was, and the gate that lets paused
gateways start holds them while git may have left a half-written tree at an unmoved HEAD. Only the
principal pull recorded its target, so a failure in an EARLIER step (the switch onto an existing
local target branch) was judged against whatever refs a later fetch left: the torn tree was
admitted. The fork never syncs from an ``upstream`` remote, so the pull is the only move after it.

Real git (local repositories and a bare "upstream"), real update steps, real durable pause record
and gate. git's mid-move failure is real too: a read-only directory, as an unprivileged user.

The updater repairs a failed move in-process (#132361's commit point); the gate's case is the torn
tree that repair cannot settle. A concurrent launch holding the restore claim is that case, for real:
the marker stays for the next launch, and so must the paused set.
"""

from __future__ import annotations

import contextlib
import os
import subprocess

import pytest

from hermes_cli import _early_recovery as er
from hermes_cli import update_cmd
from hermes_cli import update_pause_record as pause_record

pytestmark = [
    pytest.mark.platforms("posix"),
    pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root ignores read-only dirs"),
]


def git(root, *args) -> str:
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True).stdout.strip()


def commit(root, message, **files) -> str:
    for name, text in files.items():
        path = root / name.replace("__", "/")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    git(root, "add", ".")
    git(root, "commit", "-qm", message)
    return git(root, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path, monkeypatch):
    root = tmp_path / "checkout"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.name", "Fixture")
    git(root, "config", "user.email", "fixture@example.com")
    monkeypatch.setattr(update_cmd._m(), "PROJECT_ROOT", root)
    monkeypatch.setattr(pause_record, "install_root", lambda: root)
    locked = root / "locked"
    yield root
    if locked.exists():
        locked.chmod(0o755)


def pause(root) -> dict:
    token = pause_record.stamp_tree({"resume_needed": True, "profiles": {"default": 999999}}, root)
    pause_record.write(token)
    return token


def gate(root) -> bool:
    """The verdict recovery reaches: the durable record, as the next launch reads it."""
    return pause_record.tree_is_whole(pause_record.read(pause_record.record_path())["token"], root)[0]


@contextlib.contextmanager
def repair_blocked(root, monkeypatch):
    """Another launch holds the restore claim: the in-process repair of a failed move gives up and
    leaves the tree torn, its marker kept for the next launch."""
    monkeypatch.setattr(er, "_RESTORE_CLAIM_WAIT_SECONDS", 0.2)
    fd = os.open(er.interrupted_pull_marker(root).parent / er._RESTORE_CLAIM, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        assert er._lock_fd(fd, True)
        yield
    finally:
        er._lock_fd(fd, False)
        os.close(fd)


def bare_upstream(root, tmp_path, tip) -> None:
    remote = tmp_path / "upstream.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(root), str(remote)], check=True)
    git(remote, "update-ref", "refs/heads/main", tip)
    git(root, "remote", "add", "upstream", str(remote))


def test_a_torn_first_branch_switch_stays_held_after_a_ref_only_fetch(repo, monkeypatch):
    a = commit(repo, "A", **{"a.py": "A=1\n"})
    git(repo, "checkout", "-q", "-b", "feature")  # parked on a merged branch: the update switches to main
    git(repo, "checkout", "-q", "main")
    b = commit(repo, "B", **{"a.py": "A=2\n"})
    git(repo, "update-ref", "refs/remotes/origin/main", b)
    git(repo, "checkout", "-q", "feature")
    git(repo, "branch", "-q", "-D", "main")  # no local main: the switch falls back to `checkout -B`
    token = pause(repo)
    # `checkout -B` writes the tree, then creates the branch ref: an unwritable ref directory stops
    # it between the two, as a kill would (HEAD unmoved, the target's bytes already in the tree).
    (repo / ".git" / "refs" / "heads").chmod(0o555)
    try:
        with repair_blocked(repo, monkeypatch), pytest.raises(SystemExit):
            update_cmd._prepare_checkout_for_update(
                ["git"], "main", "feature", is_fork=False, assume_yes=True, gateway_mode=False,
                gw_input_fn=None, switch_branch=False, _windows_gateway_resume=token)
    finally:
        (repo / ".git" / "refs" / "heads").chmod(0o755)
    assert git(repo, "rev-parse", "HEAD") == a and (repo / "a.py").read_text() == "A=2\n", "fixture: not torn"
    c = git(repo, "commit-tree", "-p", a, "-m", "C", git(repo, "rev-parse", f"{a}^{{tree}}"))
    git(repo, "update-ref", "refs/remotes/origin/main", c)  # a later fetch: refs no longer reach a.py
    assert gate(repo) is False, "a torn switch was admitted once a fetch moved the refs"


def test_an_upstream_remote_never_makes_a_second_move(repo, tmp_path):
    """A fork checkout's pull is the update's only move: an ``upstream`` remote ahead of origin is
    never fetched or merged, and the tree the pull left whole releases the paused set."""
    commit(repo, "A", **{"a.py": "A=1\n", "notes.txt": "mine\n"})
    o = commit(repo, "O", **{"origin.py": "O=1\n"})
    u = commit(repo, "U", **{"a.py": "A=2\n", "new.py": "N=1\n"})
    bare_upstream(repo, tmp_path, u)
    git(repo, "reset", "-q", "--hard", "HEAD~2")
    git(repo, "update-ref", "refs/remotes/origin/main", o)
    (repo / "notes.txt").write_text("my edit\n", encoding="utf-8")  # dirty before the update: unchanged bytes pass
    token = pause(repo)
    update_cmd._pull_updates(
        ["git"], "main", None, prompt_for_restore=False, gw_input_fn=None, discard_local_changes=False,
        keep_stash=False, sync_upstream=True, assume_yes=True, _windows_gateway_resume=token)
    assert git(repo, "rev-parse", "HEAD") == o
    assert not (repo / "new.py").exists()
    assert git(repo, "for-each-ref", "refs/remotes/upstream") == ""
    (repo / "notes.txt").write_text("my later edit\n", encoding="utf-8")  # life goes on after the update
    assert gate(repo) is True, "a move that left the tree whole held the paused set"
