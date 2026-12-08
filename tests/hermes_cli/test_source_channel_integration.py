"""Source channel tracers through real Git and completion boundaries.

The fork publishes two channels: ``stable`` (origin's highest annotated vX.Y.Z tag) and ``main``
(origin's branch). Both are read with git alone; no release record or asset host exists.
"""
import argparse
from copy import deepcopy
import subprocess
from types import SimpleNamespace

import pytest

from hermes_cli import main, source_releases, update_cmd
from hermes_cli.subcommands.update import build_update_parser
from hermes_cli.update_channel import channel_record, set_install_channel
from hermes_cli.config import require_readable_config_before_write

# The real ls-remote lookup against the fixture's local origin is part of every tracer.
pytestmark = pytest.mark.real_release_channels


def git(root, *args):
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True,
                          text=True, stdin=subprocess.DEVNULL).stdout.strip()


@pytest.fixture
def source(tmp_path, monkeypatch):
    home, origin, checkout = (tmp_path / name for name in ("home", "origin", "checkout"))
    home.mkdir()
    origin.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_INSTALL_ROOT", str(checkout))
    monkeypatch.delenv("HERMES_MANAGED", raising=False)
    git(origin, "init", "-b", "main")
    git(origin, "config", "user.name", "Channel Fixture")
    git(origin, "config", "user.email", "fixture@example.invalid")
    git(origin, "config", "commit.gpgsign", "false")
    git(origin, "config", "tag.gpgsign", "false")
    commits = []
    for label in ("installed", "published", "unpublished"):
        (origin / "content.txt").write_text(label)
        git(origin, "add", "content.txt")
        git(origin, "commit", "-m", label)
        commits.append(git(origin, "rev-parse", "HEAD"))
    git(tmp_path, "clone", str(origin), str(checkout))
    git(checkout, "checkout", "--detach", commits[0])
    # Published after the clone: the checkout has never seen the release tag.
    git(origin, "tag", "-a", "v1.2.3", commits[1], "-m", "release")
    monkeypatch.setattr(main, "PROJECT_ROOT", checkout)
    monkeypatch.setattr("hermes_cli.config.get_project_root", lambda: checkout)
    parser = argparse.ArgumentParser()
    build_update_parser(parser.add_subparsers(), cmd_update=main.cmd_update)
    opts = update_cmd._UpdateOptions(pre_update_version=None, gw_input_fn=None,
        assume_yes=True, keep_stash=False, switch_branch=False, discard_local_changes=False)
    monkeypatch.setattr(update_cmd, "_resolve_update_options", lambda *_: opts)
    monkeypatch.setattr(update_cmd, "_begin_update_receipt_and_plan", lambda *_: None)
    monkeypatch.setattr(main, "_run_pre_update_backup", lambda *_: None)
    monkeypatch.setattr(main, "_pause_windows_gateways_for_update", lambda: None)
    monkeypatch.setattr(update_cmd, "_prepare_git_command", lambda **_: (False, ["git"], False))
    completed = []
    monkeypatch.setattr(update_cmd, "_complete_source_update", lambda request: completed.append(deepcopy(request)))
    return SimpleNamespace(home=home, origin=origin, root=checkout, commits=commits, parser=parser,
                           completed=completed)


def saved(source):
    return channel_record(require_readable_config_before_write(source.home / "config.yaml"), source.root)


def test_stable_check_and_apply_land_on_the_release_tag_not_the_branch_tip(source, capsys):
    set_install_channel("stable", source.root)
    update_cmd._cmd_update_check()
    assert "v1.2.3" in capsys.readouterr().out
    assert git(source.root, "rev-parse", "HEAD") == source.commits[0]
    update_cmd._cmd_update_impl(source.parser.parse_args(["update", "--yes"]), False)
    assert git(source.root, "rev-parse", "HEAD") == source.commits[1]
    assert (source.root / "content.txt").read_text() == "published"
    # The release's own tag comes along, so every version reader names it.
    assert git(source.root, "tag", "--list") == "v1.2.3"
    assert source.completed[0]["expected_sha"] == source.commits[1]
    assert saved(source)["channel"] == "stable"


def test_passive_check_offers_the_release_tag(source):
    from hermes_cli import source_check

    set_install_channel("stable", source.root)
    status = source_check.check_for_updates(install_root=source.root, home=source.home, force=True)
    assert (status["channel"], status["targetSha"], status["sourceVersion"]) == ("stable", source.commits[1], "1.2.3")
    assert status["updateAvailable"] is True


def test_a_stable_without_an_annotated_release_cannot_fall_back_to_main(source):
    from hermes_cli import source_check

    git(source.origin, "tag", "-d", "v1.2.3")
    git(source.origin, "tag", "v1.2.3", source.commits[1])  # lightweight: not a release
    set_install_channel("stable", source.root)
    status = source_check.check_for_updates(install_root=source.root, home=source.home, force=True)
    assert status["error"] == "release-unavailable"
    assert "targetSha" not in status
    with pytest.raises(SystemExit):
        update_cmd._cmd_update_impl(source.parser.parse_args(["update", "--yes"]), False)
    assert git(source.root, "rev-parse", "HEAD") == source.commits[0]
    assert source.completed == []


def test_main_follows_the_git_branch(source):
    from hermes_cli import source_check

    set_install_channel("main", source.root)
    target = source_releases.resolve_source_target("main", ["git"], source.root)
    assert target.branch == "main" and target.commit is None
    status = source_check.check_for_updates(install_root=source.root, home=source.home, force=True)
    assert "error" not in status, status
    assert status["targetSha"] == source.commits[2]
    update_cmd._cmd_update_impl(source.parser.parse_args(["update", "--yes"]), False)
    assert git(source.root, "rev-parse", "HEAD") == source.commits[2]


def test_explicit_branch_needs_no_release_tag(source):
    git(source.origin, "tag", "-d", "v1.2.3")
    set_install_channel("stable", source.root)
    update_cmd._cmd_update_impl(source.parser.parse_args(["update", "--branch", "main"]), False)
    assert git(source.root, "rev-parse", "HEAD") == source.commits[2]
    assert saved(source)["channel"] == "stable"


def test_changed_checkout_cannot_repin_selected_channel_during_apply(source, monkeypatch):
    set_install_channel("stable", source.root)
    pull = update_cmd._pull_updates
    def moved(*args, **kwargs):
        before = pull(*args, **kwargs)
        git(source.root, "checkout", "--detach", source.commits[2])
        return before
    monkeypatch.setattr(update_cmd, "_pull_updates", moved)
    with pytest.raises(SystemExit):
        update_cmd._cmd_update_impl(source.parser.parse_args(["update"]), False)
    assert not source.completed
    assert saved(source)["channel"] == "stable"
