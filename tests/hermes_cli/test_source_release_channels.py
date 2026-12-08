"""The fork's release channels against real repositories: stable is origin's highest annotated
vX.Y.Z tag, main is origin's branch, and nothing else is published. No HTTP is involved."""
import subprocess
from types import SimpleNamespace

import pytest

from hermes_cli import main, source_releases, update_cmd
from hermes_cli.update_channel import default_channel, set_install_channel

# The real ls-remote lookup against each fixture's local origin is the subject.
pytestmark = pytest.mark.real_release_channels

MIRROR_URLS = ("https://github.com/majorissuerep/hermes-agent.git", "git@github.com:majorissuerep/hermes-agent")
FORGE_URLS = ("git@git.theincompetent.dev:unpossible/hermes-agent.git",
              "https://git.theincompetent.dev/unpossible/hermes-agent")


def git(root, *args):
    return subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, text=True,
    ).stdout.strip()


@pytest.fixture
def releases(tmp_path, monkeypatch):
    origin = tmp_path / "origin"
    origin.mkdir()
    git(origin, "init", "-b", "main")
    for key, value in (("user.name", "Release Fixture"), ("user.email", "fixture@example.invalid"),
                       ("commit.gpgsign", "false"), ("tag.gpgsign", "false")):
        git(origin, "config", key, value)
    commits = []
    for label in ("old", "stable", "canary", "unpublished"):
        (origin / "content.txt").write_text(label, encoding="utf-8")
        git(origin, "add", ".")
        git(origin, "commit", "-m", label)
        commits.append(git(origin, "rev-parse", "HEAD"))
    # v1.10.0 outranks v1.9.0 numerically (a text sort would pick v1.9.0).
    git(origin, "tag", "-a", "v1.9.0", commits[0], "-m", "older release")
    git(origin, "tag", "-a", "v1.10.0", commits[1], "-m", "stable")
    # Not stable releases: a canary claim, a pre-release and a lightweight tag.
    git(origin, "tag", "-a", "canary.20260911T125822Z-v1.10.0", commits[2], "-m", "canary")
    git(origin, "tag", "-a", "v1.11.0-rc.1", commits[2], "-m", "release candidate")
    git(origin, "tag", "v99.0.0", commits[3])
    checkout = tmp_path / "checkout"
    git(tmp_path, "clone", str(origin), str(checkout))
    git(checkout, "config", "user.name", "Release Fixture")
    git(checkout, "config", "user.email", "fixture@example.invalid")
    git(checkout, "config", "commit.gpgsign", "false")
    git(checkout, "config", "tag.gpgsign", "false")
    # An upstream-style release this clone carries but origin never published.
    git(checkout, "tag", "-a", "v50.0.0", commits[3], "-m", "upstream release, absent from origin")
    git(checkout, "checkout", "--detach", commits[0])
    monkeypatch.setattr(main, "PROJECT_ROOT", checkout)
    monkeypatch.setenv("HERMES_INSTALL_ROOT", str(checkout))
    monkeypatch.delenv("HERMES_MANAGED", raising=False)
    return SimpleNamespace(root=checkout, origin=origin, commits=commits)


def _track(releases, url):
    """Point origin at ``url``, served by the fixture's local origin (no network)."""
    git(releases.root, "remote", "set-url", "origin", url)
    git(releases.root, "config", f"url.{releases.origin.as_uri()}.insteadOf", url)


def _apply(monkeypatch, args):
    """Run the real selection/fetch/checkout path, not dependency installation or services."""
    opts = update_cmd._UpdateOptions(
        pre_update_version=None, gw_input_fn=None,
        assume_yes=True, keep_stash=False, switch_branch=False, discard_local_changes=False,
    )
    monkeypatch.setattr(update_cmd, "_resolve_update_options", lambda *_: opts)
    monkeypatch.setattr(update_cmd, "_begin_update_receipt_and_plan", lambda *_: None)
    monkeypatch.setattr(main, "_run_pre_update_backup", lambda *_: None)
    monkeypatch.setattr(main, "_pause_windows_gateways_for_update", lambda: None)
    monkeypatch.setattr(update_cmd, "_prepare_git_command", lambda **_: (False, ["git"], False))
    applied = []
    monkeypatch.setattr(update_cmd, "_complete_source_update", lambda request: applied.append(request))
    update_cmd._cmd_update_impl(args, False)
    return applied


def test_stable_is_the_highest_annotated_release_tag_on_origin(releases):
    """Lightweight, canary, pre-release and clone-only tags never become stable."""
    assert source_releases.highest_stable_tag(["git"], "origin", releases.root) == ("v1.10.0", releases.commits[1])
    target = source_releases.resolve_source_target("stable", ["git"], releases.root)
    assert (target.commit, target.version) == (releases.commits[1], "1.10.0")


def test_an_origin_without_an_annotated_release_has_no_stable(releases):
    for tag in ("v1.9.0", "v1.10.0", "v1.11.0-rc.1"):
        git(releases.origin, "tag", "-d", tag)
    with pytest.raises(ValueError, match="no annotated vX.Y.Z release tag"):
        source_releases.resolve_source_target("stable", ["git"], releases.root)


def test_the_release_lookup_an_old_updater_loads_answers_with_the_annotated_tag(releases):
    """``resolve_source_release`` (loaded by a pre-PM updater after the checkout swap) names stable's
    tag and commit, and no release for a channel this fork does not publish or an origin without one."""
    assert source_releases.resolve_source_release("stable", ["git"], releases.root) == ("v1.10.0", releases.commits[1])
    assert source_releases.resolve_source_release("canary", ["git"], releases.root) == (None, None)
    for tag in ("v1.9.0", "v1.10.0"):
        git(releases.origin, "tag", "-d", tag)
    assert source_releases.resolve_source_release("stable", ["git"], releases.root) == (None, None)


@pytest.mark.parametrize("start", ["old", "ahead", "local"])
def test_source_check_and_apply_land_on_the_stable_release(releases, monkeypatch, capsys, start):
    if start != "old":
        git(releases.root, "checkout", "-b", "my-work", releases.commits[3])
    if start == "local":
        (releases.root / "my-work.txt").write_text("committed local work\n", encoding="utf-8")
        git(releases.root, "add", ".")
        git(releases.root, "commit", "-m", "local work")
        (releases.root / "notes.txt").write_text("uncommitted notes\n", encoding="utf-8")
    branch_sha = git(releases.root, "rev-parse", "HEAD")
    set_install_channel("stable", releases.root)
    before = git(releases.root, "rev-parse", "HEAD")
    update_cmd._cmd_update_check()
    assert "v1.10.0" in capsys.readouterr().out
    assert git(releases.root, "rev-parse", "HEAD") == before

    applied = _apply(monkeypatch, SimpleNamespace(branch=None, channel=None, force_venv=True))
    assert len(applied) == 1
    assert applied[0]["expected_sha"] == releases.commits[1]
    assert applied[0]["source"] == str(releases.root.resolve())
    assert git(releases.root, "rev-parse", "HEAD") == releases.commits[1]
    if start != "old":
        assert git(releases.root, "rev-parse", "my-work") == branch_sha
    if start == "local":
        assert (releases.root / "notes.txt").read_text(encoding="utf-8") == "uncommitted notes\n"
    update_cmd._cmd_update_check()
    assert "Up to date with" in capsys.readouterr().out


@pytest.mark.parametrize("channel", ["canary", "pm-preview"])
def test_a_channel_the_fork_does_not_publish_is_refused(releases, monkeypatch, capsys, channel):
    with pytest.raises(ValueError, match="only the stable and main update channels"):
        set_install_channel(channel, releases.root)
    with pytest.raises(SystemExit):
        update_cmd._cmd_update_check(channel=channel)
    assert "only the stable and main update channels" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        _apply(monkeypatch, SimpleNamespace(branch=None, channel=channel, force_venv=True))
    assert "only the stable and main update channels" in capsys.readouterr().out
    assert git(releases.root, "rev-parse", "HEAD") == releases.commits[0]


def test_source_check_honors_transient_channel_without_rewriting_record(releases, capsys):
    set_install_channel("stable", releases.root)
    main.cmd_update(SimpleNamespace(branch=None, channel="main", check=True))
    assert "behind origin/main" in capsys.readouterr().out
    update_cmd._cmd_update_check()
    assert "v1.10.0" in capsys.readouterr().out


def test_main_check_follows_origin_main(releases, capsys):
    set_install_channel("main", releases.root)
    update_cmd._cmd_update_check()
    assert "3 commits behind origin/main" in capsys.readouterr().out


def test_zip_fallback_keeps_selected_repository_and_commit(releases, monkeypatch):
    from hermes_cli import update_cmd_zip

    seen = []
    monkeypatch.setattr(update_cmd_zip, "_abort_zip_update_if_dirty_tree", lambda: None)
    class DownloadBoundary(Exception):
        pass
    def download(branch, url, target_sha=None):
        seen.append((url, target_sha))
        raise DownloadBoundary
    monkeypatch.setattr(update_cmd_zip, "_download_and_swap_zip", download)
    with pytest.raises(DownloadBoundary):
        update_cmd_zip._update_via_zip(
            SimpleNamespace(branch=None), target_sha=releases.commits[2],
            target_repository="Fixture/hermes-agent", completion_request={})
    assert seen == [(f"https://github.com/Fixture/hermes-agent/archive/{releases.commits[2]}.zip",
                     releases.commits[2])]


@pytest.mark.parametrize("url", [*MIRROR_URLS, *FORGE_URLS])
def test_official_origins_default_to_stable_and_other_origins_to_main(releases, url):
    _track(releases, url)
    assert default_channel(releases.root) == "stable"
    # The forge is not on GitHub: its release tags are read the same way, from origin.
    target = source_releases.resolve_source_target("stable", ["git"], releases.root)
    assert target.commit == releases.commits[1]
    for other in ("https://github.com/NousResearch/hermes-agent.git", "https://github.com/someone/hermes-agent.git"):
        git(releases.root, "remote", "set-url", "origin", other)
        assert default_channel(releases.root) == "main"


@pytest.mark.parametrize("url", [MIRROR_URLS[0], FORGE_URLS[0]], ids=["mirror", "forge"])
@pytest.mark.parametrize("start,expected", [(0, 1), (3, 3)], ids=["behind-release", "newer-than-release"])
def test_default_stable_only_moves_forward_until_the_channel_is_chosen(releases, monkeypatch, capsys,
                                                                       url, start, expected):
    _track(releases, url)
    git(releases.root, "checkout", "--detach", releases.commits[start])
    # The Desktop passes the channel its check reported; naming the default is not a choice.
    _apply(monkeypatch, SimpleNamespace(branch=None, channel="stable", force_venv=True))
    assert git(releases.root, "rev-parse", "HEAD") == releases.commits[expected]
    update_cmd._cmd_update_check()
    assert ("No newer release" if start > 1 else "Up to date with") in capsys.readouterr().out
    # Persisting the channel is consent to land exactly on the release.
    set_install_channel("stable", releases.root)
    _apply(monkeypatch, SimpleNamespace(branch=None, channel=None, force_venv=True))
    assert git(releases.root, "rev-parse", "HEAD") == releases.commits[1]
    assert git(releases.root, "remote") == "origin"
