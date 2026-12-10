"""Hermes builds the acceptance specs drive: this checkout and default-package releases.

Every build runs through its public command, ``hermes`` (``hermes_cli.main``), in a child
process whose HOME and HERMES_HOME point at a scenario's private home. A default-package
release runs from an export of its tagged tree on this checkout's test interpreter, so its
code is the release's own while dependencies come from the current lock.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tarfile
from dataclasses import dataclass
from pathlib import Path

import psutil

REPO_ROOT = Path(__file__).resolve().parents[3]
# Release tags of the default package (NousResearch/hermes-agent), not fork canaries or RCs.
_RELEASE_PATTERN = "refs/tags/v[0-9]*"
_EXPORT_EXCLUDES = (":!apps", ":!website", ":!tests", ":!tests-js", ":!web", ":!assets", ":!ui-tui")


@dataclass(frozen=True)
class Home:
    """A user's Hermes home plus the OS home directory that holds it."""

    path: Path
    user_home: Path


@dataclass(frozen=True)
class Build:
    name: str
    source: Path
    # The interpreter whose environment holds this build's dependencies (an old fork build needs its own).
    python: str = sys.executable

    def environment(self, home: Home) -> dict[str, str]:
        # A fresh environment: no session bus or runtime dir, so nothing reaches the
        # account's systemd, keyring or real home.
        return {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(home.user_home),
            "HERMES_HOME": str(home.path),
            "PYTHONPATH": str(self.source),
            "LANG": "C.UTF-8",
            "TZ": "UTC",
            "TERM": "xterm-256color",
            "NO_COLOR": "1",
            "HERMES_NO_UPDATE_CHECK": "1",
            # The scenario home sits at $HOME/.hermes like a real user's, which the builds'
            # own test-isolation guard would otherwise take for a developer's live database.
            "HERMES_STATE_DB_GUARD_BYPASS": "1",
        }

    def command(self, *args: str) -> list[str]:
        return [self.python, "-m", "hermes_cli.main", *args]

    def run(self, home: Home, *args: str, timeout: float = 60.0, stdin: str = "") -> Outcome:
        """Run ``hermes *args``; past *timeout* the whole process tree is killed and reaped."""
        child = subprocess.Popen(
            self.command(*args), cwd=home.user_home, env=self.environment(home), text=True,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
        )
        try:
            stdout, stderr = child.communicate(stdin, timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill_tree(child.pid)
            stdout, stderr = child.communicate()
            return Outcome(args, None, stdout, stderr)
        return Outcome(args, child.returncode, stdout, stderr)


@dataclass(frozen=True)
class Outcome:
    args: tuple[str, ...]
    returncode: int | None  # None: still running when the step's patience ran out
    stdout: str
    stderr: str

    @property
    def output(self) -> str:
        return self.stdout + self.stderr


def _kill_tree(pid: int) -> None:
    try:
        root = psutil.Process(pid)
        tree = [*root.children(recursive=True), root]
    except psutil.NoSuchProcess:
        return
    for proc in tree:
        try:
            proc.kill()
        except psutil.NoSuchProcess:
            continue
    psutil.wait_procs(tree, timeout=10)


def home_processes(home: Home) -> list[psutil.Process]:
    """Every live process working on *home* (its environment names the home): the build a scenario
    started and whatever that build left running, such as its on-demand runtime."""
    found = []
    for proc in psutil.process_iter():
        try:
            if proc.environ().get("HERMES_HOME") == str(home.path):
                found.append(proc)
        except (psutil.Error, OSError):
            continue
    return found


def this_build() -> Build:
    return Build("this build", REPO_ROOT)


# A file only fork builds carry: a release tag whose tree has it is the fork's own release, not the default package's.
_FORK_BUILD_MARKER = "hermes_cli/distribution.py"


def _is_fork_build(tag: str) -> bool:
    probe = subprocess.run(["git", "-C", str(REPO_ROOT), "cat-file", "-e", f"{tag}:{_FORK_BUILD_MARKER}"],
                           capture_output=True, check=False)
    return probe.returncode == 0


def latest_release_tag() -> str:
    tags = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "for-each-ref", "--sort=-creatordate", "--format=%(refname:short)", _RELEASE_PATTERN],
        capture_output=True, text=True, check=True,
    ).stdout.split()
    for tag in tags:
        if not _is_fork_build(tag):
            return tag
    raise LookupError("no default-package release tag (v*) is fetched in this clone")


def default_package(tag: str, cache: Path, *, python: str = sys.executable, name: str = "") -> Build:
    """Export the tree at *tag* (a default-package release, or any build) into *cache* once and return it."""
    target = cache / tag
    if not (target / "hermes_cli" / "main.py").is_file():
        target.mkdir(parents=True, exist_ok=True)
        archive = cache / f"{tag}.tar"
        subprocess.run(
            ["git", "-C", str(REPO_ROOT), "archive", "--format=tar", "-o", str(archive), tag, "--", ".", *_EXPORT_EXCLUDES],
            check=True,
        )
        with tarfile.open(archive) as tar:
            tar.extractall(target, filter="data")
        archive.unlink()
    return Build(name or f"default package {tag}", target, python)
