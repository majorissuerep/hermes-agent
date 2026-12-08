"""Stable releases: the updater follows the highest annotated release tag on origin exactly, or refuses.

A source install subscribed to ``stable`` resolves its target with git alone: the highest
ANNOTATED ``vX.Y.Z`` tag origin advertises (``git ls-remote``; hermes_cli/source_releases.py). No
GitHub API and no R2 channel record is read. The git server behind the TLS-inspecting proxy that is
the namespace's only egress serves the source and its tags. In every cell origin/main has moved
past the release, so "the updater silently followed main" is visible as a HEAD that landed on the
main tip.

Classes: the release is valid (land exactly on its tagged commit), absent (no tag, only a
lightweight tag, only a pre-release shape), or unreachable (the forge answers 503, the tunnel is
cut). In each failure the updater refuses stable with a clear message instead of moving to main.
"""

from __future__ import annotations

import shutil

import pytest

from tests.e2e.core.upgrade import _helpers as H
from tests.e2e.core.upgrade import _install_helpers as I
from tests.e2e.core.upgrade.network import _netedge as N
from tests.e2e.core.upgrade.network import _seed as S

pytestmark = [
    pytest.mark.platforms("linux"),
    # Every `hermes update` here targets a throwaway sandboxed install, never the real checkout.
    pytest.mark.live_system_guard_bypass,
    pytest.mark.skipif(H.sandbox_required_reason() is not None, reason=str(H.sandbox_required_reason())),
    pytest.mark.skipif(N.netns_required_reason() is not None, reason=str(N.netns_required_reason())),
    pytest.mark.skipif(shutil.which("git") is None, reason="git required"),
    pytest.mark.skipif(I.real_uv() is None, reason="uv required"),
]

TAG = "v99.1.1"
_TAGGER = ("-c", "user.name=e2e", "-c", "user.email=e2e@example.invalid")


@pytest.fixture(scope="module")
def inst(tmp_path_factory):
    inst = S.seed_install(tmp_path_factory.mktemp("net-channels"))
    r = inst.hermes("update", "--set-channel", "stable", edge=None, timeout=120)
    assert r.rc == 0, "could not subscribe the install to stable\n" + r.report(inst)
    return inst


def _release_and_main_tip(inst: S.Installed, tag: str) -> tuple[str, str]:
    """A release commit on top of the install, then a newer main tip on top of it; origin holds no
    release tag yet (an earlier cell's tag would otherwise still be the highest)."""
    for old in I.git("tag", "--list", cwd=inst.origin).split():
        I.git("tag", "-d", old, cwd=inst.origin)
    release = inst.publish(f"{tag}-release")
    tip = I.publish_commit(inst.origin, inst.root, f"e2e network: {tag} main tip",
                           {f"E2E_NETWORK_{tag}_TIP.txt": "unreleased\n"})
    return release, tip


def _annotated_tag(inst: S.Installed, commit: str, tag: str = TAG) -> None:
    I.git(*_TAGGER, "tag", "-a", "-m", f"release {tag}", tag, commit, cwd=inst.origin)


def _update(inst: S.Installed, **edge_kw) -> S.Result:
    edge = inst.edge(extra={S.GITHUB_API: N.static_app({})}, **edge_kw)
    try:
        return inst.hermes("update", "--yes", edge=edge, timeout=600)
    finally:
        edge.close()


def test_annotated_release_tag_lands_exactly_on_its_commit_without_reading_records(inst):
    release, tip = _release_and_main_tip(inst, "valid")
    _annotated_tag(inst, release)
    r = _update(inst)
    assert r.rc == 0, "update to the tagged stable release failed\n" + r.report(inst)
    head = inst.head()
    assert head != tip, "stable subscriber was moved to the unreleased main tip\n" + r.report(inst)
    assert head == release, f"stable update landed on {head}, not the released {release}\n" + r.report(inst)
    api = [h.path for h in r.edge.proxy.requests(S.GITHUB_API)] if r.edge else []
    assert not api, f"stable read the GitHub API instead of origin's tags: {api}\n" + r.report(inst)
    r2 = [h.path for h in r.edge.proxy.requests(S.ASSETS)] if r.edge else []
    assert not any("/releases/" in path for path in r2), f"stable read R2 release objects: {r2}\n" + r.report(inst)


def _refused(inst: S.Installed, r: S.Result, before: dict, what: str) -> None:
    S.assert_nothing_changed(inst, before, r, what)
    assert "stable" in r.out and "No update was applied" in r.out, (
        f"{what}: the refusal does not name the stable channel and say nothing was applied\n" + r.report(inst))


def _lightweight_tag(inst: S.Installed, release: str) -> None:
    I.git("tag", TAG, release, cwd=inst.origin)


def _prerelease_tag(inst: S.Installed, release: str) -> None:
    _annotated_tag(inst, release, "v99.2.0-rc.1")


ABSENT = {"no-tag": lambda inst, release: None, "lightweight-tag": _lightweight_tag, "prerelease-tag": _prerelease_tag}


@pytest.mark.parametrize("fault", sorted(ABSENT))
def test_absent_release_refuses_and_never_moves_to_main(inst, fault):
    release, _ = _release_and_main_tip(inst, f"absent-{fault}")
    ABSENT[fault](inst, release)
    before = inst.state()
    r = _update(inst)
    _refused(inst, r, before, f"stable release {fault}")


UNREACHABLE = {
    "outage-503": lambda inst: dict(git=N.git_app(inst.gitroot, faults=[N.Response(503, b"down\n")] * 50)),
    "tunnel-cut": lambda inst: dict(eof_hosts=["github.com"]),
}


@pytest.mark.parametrize("fault", sorted(UNREACHABLE))
def test_unreachable_release_tags_refuse_and_never_move_to_main(inst, fault):
    release, _ = _release_and_main_tip(inst, f"unreachable-{fault}")
    _annotated_tag(inst, release)
    before = inst.state()
    r = _update(inst, **UNREACHABLE[fault](inst))
    _refused(inst, r, before, f"stable release {fault}")
