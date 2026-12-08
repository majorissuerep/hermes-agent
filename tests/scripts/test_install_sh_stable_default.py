"""A new or rerun install from the fork's mirror or forge lands on the latest stable release.

`hermes update` already follows stable for an official checkout that never chose a channel;
the installer has to put a fresh install there too, or new users start on main's tip. Stable is
the highest ANNOTATED vX.Y.Z tag the origin advertises, read with git alone: the official URL is
redirected to a local origin, and any `curl` (a GitHub release API lookup) fails the test.
"""
from pathlib import Path
import os
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]
MIRROR = "https://github.com/majorissuerep/hermes-agent.git"
FORGE = "git@git.theincompetent.dev:unpossible/hermes-agent.git"

pytestmark = pytest.mark.platforms("posix")


def _git(cwd, *args, env=None):
    return subprocess.run(
        ["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
         "-c", "commit.gpgsign=false", *args],
        cwd=cwd, check=True, capture_output=True, text=True, stdin=subprocess.DEVNULL, env=env,
    ).stdout.strip()


@pytest.mark.parametrize("side,start,args,tagged,lands", [
    (False, None, [], True, "release"),                 # fresh install: the release, not main's tip
    (False, None, ["--channel", "main"], True, "tip"),  # explicit opt-out: main's tip
    (False, "before", [], True, "release"),             # rerun behind the release: moves forward to it
    (False, "tip", [], True, "tip"),                    # rerun already containing it: never moves back
    (False, None, [], False, None),                     # release tag unreachable: fail, publish nothing
    (False, "before", [], False, "before"),             # ... a rerun keeps its checkout instead
    # The release cut on a release branch, main past the fork point (v0.22.2's shape): main moves
    # back only through `hermes update`, whose downgrade guard the installer cannot run.
    (True, "tip", [], True, "tip"),
    (True, "tip", ["--channel", "stable"], True, "tip"),
    (True, "before", [], True, "release"),
])
@pytest.mark.parametrize("official", [MIRROR, FORGE], ids=["mirror", "forge"])
def test_install_lands_on_the_latest_stable_release(tmp_path, official, side, start, args, tagged, lands):
    origin, home, bin_dir = tmp_path / "origin", tmp_path / "home", tmp_path / "bin"
    install = home / ".hermes" / "hermes-agent"
    for d in (origin, home, bin_dir):
        d.mkdir()
    _git(origin, "init", "-q", "-b", "main")
    _git(origin, "commit", "-q", "--allow-empty", "-m", "before")
    if side:
        _git(origin, "checkout", "-q", "-b", "release/1.2")
    _git(origin, "commit", "-q", "--allow-empty", "-m", "release")
    commits = {"before": _git(origin, "rev-parse", "HEAD~1"), "release": _git(origin, "rev-parse", "HEAD")}
    if tagged:
        _git(origin, "tag", "-a", "v1.2.3", "-m", "release")
        _git(origin, "tag", "-a", "v1.2.0", "-m", "older release", commits["before"])
    _git(origin, "checkout", "-q", "main")
    _git(origin, "commit", "-q", "--allow-empty", "-m", "newer")
    commits["tip"] = _git(origin, "rev-parse", "HEAD")
    # Never stable: a lightweight tag, a canary claim and a pre-release, all on main's tip.
    _git(origin, "tag", "v9.0.0")
    _git(origin, "tag", "-a", "canary.20260101T000000Z-v9.0.0", "-m", "canary")
    _git(origin, "tag", "-a", "v9.1.0-rc.1", "-m", "release candidate")
    (home / ".gitconfig").write_text(f'[url "file://{origin}"]\n  insteadOf = {official}\n', encoding="utf-8")
    curl_calls = tmp_path / "curl-calls"
    (bin_dir / "curl").write_text(f'#!/bin/sh\necho "$*" >> {curl_calls}\nexit 22\n', encoding="utf-8")
    (bin_dir / "curl").chmod(0o755)
    env = {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "HOME": str(home), "NO_COLOR": "1",
           "GIT_CONFIG_NOSYSTEM": "1", **({} if official == MIRROR else {"HERMES_REPO_URL": official})}
    if start:
        install.parent.mkdir(parents=True)
        _git(tmp_path, "clone", "-q", official, str(install), env=env)
        _git(install, "checkout", "-q", "--detach", commits[start])

    result = subprocess.run(
        ["bash", str(ROOT / "scripts" / "install.sh"), "--stage", "repository", "--dir", str(install),
         "--hermes-home", str(home / ".hermes"), "--non-interactive", *args],
        check=False, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=120, env=env,
    )

    assert not curl_calls.exists(), curl_calls.read_text()
    if lands is None:
        assert result.returncode != 0 and not install.exists(), result.stdout + result.stderr
        return
    assert result.returncode == 0, result.stdout + result.stderr
    assert _git(install, "rev-parse", "HEAD") == commits[lands], result.stdout + result.stderr
    assert _git(install, "status", "--porcelain") == "", result.stdout + result.stderr
