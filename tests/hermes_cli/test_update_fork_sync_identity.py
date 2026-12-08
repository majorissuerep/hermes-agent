"""The fork updates from its own origin only: no upstream remote, no upstream sync, no push.

Official origins are the fork's GitHub mirror and its forge (hermes_cli.distribution). Any other
origin is a "fork" of the fork: it is updated from that origin alone, and nothing is added to,
fetched from or pushed to anywhere else, whatever remotes the checkout already carries.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from hermes_cli import main, update_cmd
from hermes_cli.update_cmd_git import _is_fork, _push_synced_fork, _sync_with_upstream_if_needed

OFFICIAL = (
    "https://github.com/majorissuerep/hermes-agent.git", "https://github.com/majorissuerep/hermes-agent",
    "git@github.com:majorissuerep/hermes-agent.git", "ssh://git@github.com/majorissuerep/hermes-agent",
    "git@git.theincompetent.dev:unpossible/hermes-agent.git", "git@git.theincompetent.dev:unpossible/hermes-agent",
    "ssh://git@git.theincompetent.dev/unpossible/hermes-agent.git",
    "https://git.theincompetent.dev/unpossible/hermes-agent.git",
)
OTHERS = (
    "https://github.com/NousResearch/hermes-agent.git", "git@github.com:NousResearch/hermes-agent.git",
    "https://github.com/someone/hermes-agent.git", "git@git.theincompetent.dev:someone/hermes-agent.git",
)


def _env(home: Path) -> dict:
    return {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "HOME": str(home),
            "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
            "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True,
                          encoding="utf-8", env=_env(cwd)).stdout.strip()


@pytest.mark.parametrize("url", OFFICIAL)
def test_the_mirror_and_the_forge_are_not_forks(url):
    assert _is_fork(url) is False
    assert _is_fork(url.upper().replace("GIT@", "git@").replace("HTTPS://", "https://")
                    .replace("SSH://", "ssh://")) is False


@pytest.mark.parametrize("url", OTHERS)
def test_every_other_origin_is_a_fork(url):
    assert _is_fork(url) is True


@pytest.fixture
def fork_checkout(tmp_path, monkeypatch):
    """A clone of a personal fork at c1 that also carries an ``upstream`` remote two commits ahead."""
    for name, value in _env(tmp_path).items():
        if name.startswith("GIT_") or name == "HOME":
            monkeypatch.setenv(name, value)
    upstream = tmp_path / "upstream"
    upstream.mkdir()
    _git(upstream, "init", "-q", "-b", "main")
    commits = []
    for i in range(4):
        (upstream / "f.txt").write_text(f"{i}\n", encoding="utf-8")
        _git(upstream, "add", "f.txt")
        _git(upstream, "commit", "-qm", f"c{i}")
        commits.append(_git(upstream, "rev-parse", "HEAD"))
    origin = tmp_path / "origin.git"
    _git(tmp_path, "clone", "-q", "--bare", str(upstream), str(origin))
    _git(origin, "update-ref", "refs/heads/main", commits[1])
    clone = tmp_path / "clone"
    _git(tmp_path, "clone", "-q", str(origin), str(clone))
    personal = "https://github.com/someone/hermes-agent.git"
    _git(clone, "remote", "set-url", "origin", personal)
    _git(clone, "config", f"url.{origin.as_uri()}.insteadOf", personal)
    _git(clone, "remote", "add", "upstream", str(upstream))
    return SimpleNamespace(clone=clone, origin=origin, upstream=upstream, commits=commits)


def test_the_sync_never_prompts_fetches_merges_or_pushes(fork_checkout, monkeypatch, capsys):
    def no_prompt(*_args, **_kwargs):
        pytest.fail("the fork never asks about an upstream remote")

    monkeypatch.setattr("builtins.input", no_prompt)
    clone, commits = fork_checkout.clone, fork_checkout.commits
    assert _sync_with_upstream_if_needed(["git"], clone, input_fn=no_prompt) is False
    _push_synced_fork(["git"], clone)
    assert _git(clone, "rev-parse", "HEAD") == commits[1]
    assert _git(clone, "for-each-ref", "refs/remotes/upstream") == ""
    assert _git(fork_checkout.origin, "rev-parse", "refs/heads/main") == commits[1]
    assert capsys.readouterr().out == ""


def _update(clone: Path, monkeypatch, *argv: str):
    """``hermes update`` through the real selection, fetch and checkout path (no dependency work)."""
    import argparse

    from hermes_cli.subcommands.update import build_update_parser

    monkeypatch.setattr(main, "PROJECT_ROOT", clone)
    monkeypatch.setenv("HERMES_INSTALL_ROOT", str(clone))
    monkeypatch.setattr("hermes_cli.config.get_project_root", lambda: clone)
    opts = update_cmd._UpdateOptions(pre_update_version=None, gw_input_fn=None,
        assume_yes=True, keep_stash=False, switch_branch=False, discard_local_changes=False)
    monkeypatch.setattr(update_cmd, "_resolve_update_options", lambda *_: opts)
    monkeypatch.setattr(update_cmd, "_begin_update_receipt_and_plan", lambda *_: None)
    monkeypatch.setattr(main, "_run_pre_update_backup", lambda *_: None)
    monkeypatch.setattr(main, "_pause_windows_gateways_for_update", lambda: None)
    origin_url = _git(clone, "remote", "get-url", "origin")
    monkeypatch.setattr(update_cmd, "_prepare_git_command", lambda **_: (False, ["git"], _is_fork(origin_url)))
    completed = []
    monkeypatch.setattr(update_cmd, "_complete_source_update", lambda request: completed.append(request))
    parser = argparse.ArgumentParser()
    build_update_parser(parser.add_subparsers(), cmd_update=main.cmd_update)
    update_cmd._cmd_update_impl(parser.parse_args(["update", "--yes", *argv]), False)
    return completed


@pytest.mark.parametrize("with_upstream", [True, False])
def test_an_update_of_a_fork_checkout_follows_its_origin_only(fork_checkout, monkeypatch, with_upstream):
    clone, commits = fork_checkout.clone, fork_checkout.commits
    if not with_upstream:
        _git(clone, "remote", "remove", "upstream")
    remotes = _git(clone, "remote")
    # Nothing new on origin: "up to date" says it compared with origin only.
    completed = _update(clone, monkeypatch, "--channel", "main")
    assert completed[-1]["completion_message"] == "✓ Up to date with your fork (official repo not checked)."
    assert _git(clone, "rev-parse", "HEAD") == commits[1]
    # Origin moves: the update lands on origin's tip, never on upstream's.
    _git(fork_checkout.origin, "update-ref", "refs/heads/main", commits[2])
    _update(clone, monkeypatch, "--channel", "main")
    assert _git(clone, "rev-parse", "HEAD") == commits[2]
    assert _git(clone, "remote") == remotes
    assert _git(clone, "for-each-ref", "refs/remotes/upstream") == ""
    assert _git(fork_checkout.origin, "rev-parse", "refs/heads/main") == commits[2]
