"""Resolve the fork's source releases from its origin with git alone.

``stable`` is the highest annotated ``vX.Y.Z`` tag origin advertises; ``main`` is origin's main
branch. The fork publishes no other channel, release record or asset feed.
"""
from __future__ import annotations

from dataclasses import dataclass
import logging
import re
import subprocess

from hermes_cli.distribution import REPOSITORY, REPOSITORY_URL
from hermes_cli.update_channel import STABLE_TAG_RE, require_fork_channel

logger = logging.getLogger(__name__)
_GITHUB_ORIGIN = re.compile(
    r"^(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)"
    r"([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/?$", re.IGNORECASE,
)
_SHA = re.compile(r"[0-9a-f]{40}")
_PEELED_TAG = re.compile(r"(?P<sha>[0-9a-f]{40})\trefs/tags/(?P<tag>[^\s^]+)\^\{\}")


def source_repository(git_cmd=None, cwd=None) -> str:
    """The GitHub repository a GitHub origin names; any other origin (the forge) mirrors the fork's."""
    if git_cmd is not None:
        from hermes_cli.source_check import source_git_env

        result = subprocess.run(
            [*git_cmd, "config", "--get", "remote.origin.url"], cwd=cwd,
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10,
            stdin=subprocess.DEVNULL, env=source_git_env(),
            check=False,
        )
        match = _GITHUB_ORIGIN.fullmatch(result.stdout.strip())
        if result.returncode == 0 and match:
            return match[1]
    return REPOSITORY


@dataclass(frozen=True)
class SourceTarget:
    """A pinned source build or an explicitly declared source-branch delivery."""

    requested_channel: str
    channel: str
    repository: str
    commit: str | None = None
    branch: str | None = None
    version: str | None = None
    build_id: str | None = None

    @property
    def retired(self) -> bool:
        return self.requested_channel != self.channel

    ahead: bool = False
    # A forward-only pin to HEAD is kept on an unknown relation too; this says whether it was proven.
    ahead_proven: bool = False

    @property
    def label(self) -> str:
        if self.ahead:
            return (f"{self.channel} v{self.version}; this checkout is newer and waits for the next release"
                    " (`hermes update --set-channel main` follows every commit)")
        return f"{self.channel} v{self.version} ({self.commit[:12]})" if self.commit else self.channel


def resolve_source_target(channel: str, git_cmd=None, cwd=None, *, repository=None,
                          forward_only: bool = False) -> SourceTarget:
    """Resolve a subscription: stable from origin's release tags, main from origin's branch.

    ``forward_only`` (an unchosen default subscription) pins a checkout that already
    contains the release to its own HEAD, so the update is a no-op instead of a downgrade.
    """
    target = _resolve_source_target(channel, git_cmd, cwd, repository=repository)
    if forward_only and target.commit and git_cmd is not None and cwd is not None:
        found = _head_containing(git_cmd, cwd, target.commit, target.repository)
        if found is not None and found[0] != target.commit:
            from dataclasses import replace

            return replace(target, commit=found[0], ahead=True, ahead_proven=found[1])
    return target


def _probe(git_cmd, cwd, *args):
    """``git <args>`` in ``cwd``, or None when git did not answer: an unknown relation, not a claim.

    Before the updater's fetch the release commit is usually absent, and git 2.43 spends 7-12 s
    of CPU on a blobless clone failing to find it even with lazy fetch off (#137646).
    """
    from hermes_cli.source_check import source_git_env

    try:
        return subprocess.run(
            [*git_cmd, *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=10, stdin=subprocess.DEVNULL, env=source_git_env(),
            check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        logger.debug("git %s did not answer: %s", " ".join(args), exc)
        return None


def _commit_is_local(git_cmd, cwd, commit: str) -> bool:
    from hermes_cli.update_downgrade_guard import local_presence

    def read(args: list[str]) -> str | None:
        result = _probe(git_cmd, cwd, *args)
        return result.stdout if result is not None and result.returncode == 0 else None
    return local_presence(read, commit, ()) != "absent"


def _head_containing(git_cmd, cwd, commit: str, repository: str) -> tuple[str, bool] | None:
    """(HEAD's sha, whether HEAD is proven to contain ``commit``), or None when HEAD is PROVEN not to.

    An unchosen default must never move a checkout backward on a guess, so an
    unknown relation (shallow history, GitHub unreachable) keeps HEAD, unproven.
    """
    from hermes_cli.source_check import _github_compare, source_git_env

    head = subprocess.run(
        [*git_cmd, "rev-parse", "HEAD"], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=10, stdin=subprocess.DEVNULL, env=source_git_env(), check=False,
    ).stdout.strip()
    if not _SHA.fullmatch(head):
        return None
    # An unanswered probe falls through to the comparison API, as a shallow checkout's does. So
    # does a commit this clone lacks: looking it up walks every promisor pack first (#148759).
    ancestry = _probe(git_cmd, cwd, "merge-base", "--is-ancestor", commit, head) if _commit_is_local(
        git_cmd, cwd, commit) else None
    if ancestry is not None and ancestry.returncode == 0:
        return head, True
    # A shallow boundary makes exit 1 a guess; full history makes it proof.
    if ancestry is not None and ancestry.returncode == 1:
        shallow = _probe(git_cmd, cwd, "rev-parse", "--is-shallow-repository")
        if shallow is not None and shallow.stdout.strip() == "false":
            return None
    status = (_github_compare(commit, head, repository) or {}).get("status")
    return None if status in ("behind", "diverged") else (head, status in ("ahead", "identical"))


def _resolve_source_target(channel: str, git_cmd=None, cwd=None, *, repository=None) -> SourceTarget:
    channel = require_fork_channel(channel)
    repository = repository or source_repository(git_cmd, cwd)
    if channel == "stable":
        return _resolve_stable(repository, git_cmd, cwd)
    # main IS origin's branch: git fetches it, nothing else is consulted.
    return SourceTarget(channel, channel, repository, branch="main")


def _resolve_stable(repository: str, git_cmd=None, cwd=None) -> SourceTarget:
    """Stable IS the highest annotated ``vX.Y.Z`` tag on origin, read with ``git ls-remote``.

    Tagging (an annotated tag pushed to the mirror and the forge) is the only promotion: no
    GitHub API, release record or asset server is asked, so a non-GitHub origin works the same.
    Without a checkout to ask (``git_cmd`` None) the mirror itself is listed.
    """
    git, remote = (git_cmd, "origin") if git_cmd is not None else (["git"], REPOSITORY_URL)
    tag, commit = highest_stable_tag(git, remote, cwd)
    return SourceTarget("stable", "stable", repository, commit=commit, version=tag.removeprefix("v"))


def highest_stable_tag(git_cmd, remote: str, cwd=None) -> tuple[str, str]:
    """``(tag, commit)`` of the highest annotated ``vX.Y.Z`` tag ``remote`` advertises.

    Only an annotated tag has a peeled (``^{}``) line, so lightweight tags never qualify; neither
    do canary, rc or pre-release shapes (STABLE_TAG_RE). A tag only this clone has is not on
    ``remote`` and is never seen. Raises ValueError when none qualifies or git cannot list them.
    """
    from hermes_cli.source_check import remote_git_run

    argv = [*git_cmd, "ls-remote", "--tags", remote, "refs/tags/v*"]
    result = remote_git_run(argv, cwd=cwd, timeout=60)
    if result is None:
        raise ValueError(f"listing the release tags of {remote} timed out")
    if result.returncode:
        detail = (result.stderr or "").strip().splitlines()[-1:] or [f"git exited {result.returncode}"]
        raise ValueError(f"could not list the release tags of {remote}: {detail[0]}")
    releases = {match["tag"]: match["sha"] for match in map(_PEELED_TAG.fullmatch, result.stdout.splitlines())
                if match and STABLE_TAG_RE.fullmatch(match["tag"])}
    if not releases:
        raise ValueError(f"{remote} has no annotated vX.Y.Z release tag")
    tag = max(releases, key=lambda name: tuple(int(part) for part in name[1:].split(".")))
    return tag, releases[tag]


def resolve_source_release(channel: str, git_cmd=None, cwd=None, *, repository=None,
                           pointer: bool = True) -> tuple[str | None, str | None]:
    """``(tag, commit)`` of ``channel``'s release, or ``(None, None)`` when there is none.

    A pre-PM updater still running when its checkout is swapped for this tree loads this name
    (tests/compat/old_updater_surface.json). Only ``stable`` has releases here: the highest annotated
    tag origin advertises (or the mirror's, without a checkout). ``repository`` and ``pointer`` (the
    retired R2 channel pointers) are kept for those callers and change nothing.
    """
    if channel != "stable":
        return None, None
    git, remote = (git_cmd, "origin") if git_cmd is not None else (["git"], REPOSITORY_URL)
    try:
        return highest_stable_tag(git, remote, cwd)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        logger.warning("Could not resolve the %s source release: %s", channel, exc)
        return None, None
