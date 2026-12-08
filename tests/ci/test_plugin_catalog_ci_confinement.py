"""The catalog admission gate must validate the pinned clone's own files only.

These tests execute the real ``run:`` lines of plugin-catalog-ci.yml (each calls a
``scripts/ci/catalog_*.py`` script under ``$GITHUB_WORKSPACE``) against fixture git
repos: the changed-entries step against a PR merge commit, and the
pinned-source step against an origin repo served under an https URL through a
git ``url.insteadOf`` rewrite. One case per closed bypass, plus the legitimate
flows that must keep passing.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.platforms("linux")

ROOT = Path(__file__).resolve().parents[2]
# CATALOG_CI_WORKFLOW points the harness at another workflow copy (e.g.
# `git show origin/main:...`) to prove a case fails on the old gate.
WORKFLOW = Path(os.environ.get(
    "CATALOG_CI_WORKFLOW", ROOT / ".github/workflows/plugin-catalog-ci.yml"))


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],
        cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def _commit(repo: Path, msg: str = "x") -> str:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", msg)
    return _git(repo, "rev-parse", "HEAD")


# ── pinned-source step ────────────────────────────────────────────────────────

@pytest.fixture
def origin(tmp_path):
    repo = tmp_path / "origin"
    (repo / "plugin").mkdir(parents=True)
    (repo / "plugin" / "plugin.yaml").write_text("name: fixture\n", encoding="utf-8")
    (repo / "plugin.yaml").write_text("name: root-fixture\n", encoding="utf-8")
    _git(repo, "init", "-q")
    _commit(repo)
    (tmp_path / "mktmp").mkdir()  # mktemp lands here so escape paths are predictable
    return repo


# ── changed-entries step ──────────────────────────────────────────────────────


def test_self_updater_allowlist_matches_only_the_reviewed_file(tmp_path, monkeypatch):
    # A maintainer-reviewed third-party download passes only at its exact repo, pin and file
    # hash: a re-pin, an edited byte or a second fetching file is gated again. Linux-only like the
    # rest of this file: the gate shells out to GNU grep (-Z means decompress on BSD grep).
    import hashlib
    import json

    sys.path.insert(0, str(ROOT / "scripts" / "ci"))
    import catalog_validate_pinned_entries as gate

    SHA = "a" * 40
    plugin = tmp_path / "plugin"
    (plugin / "kit").mkdir(parents=True)
    tool = plugin / "kit" / "kit.ts"
    tool.write_text("fetch('releases/download/1.0/tool.zip'); renameSync(a, b)\n", encoding="utf-8")
    other = plugin / "update.ts"
    other.write_text("fetch('releases/latest'); writeFileSync(self, body)\n", encoding="utf-8")
    allow = tmp_path / "allow.json"
    allow.write_text(json.dumps([{"repo": "https://x/y", "sha": SHA, "path": "kit/kit.ts",
                                  "sha256": hashlib.sha256(tool.read_bytes()).hexdigest()}]))
    monkeypatch.setattr(gate, "_SELF_UPDATER_ALLOWLIST", allow)

    with pytest.raises(gate.EntryRejected) as hit:
        gate._check_self_updater(str(plugin), "https://x/y", SHA)
    assert "update.ts" in str(hit.value) and "kit.ts" not in str(hit.value)

    other.unlink()
    gate._check_self_updater(str(plugin), "https://x/y", SHA)
    with pytest.raises(gate.EntryRejected, match="kit/kit.ts"):
        gate._check_self_updater(str(plugin), "https://x/y", "b" * 40)
    tool.write_text(tool.read_text() + "//\n", encoding="utf-8")
    with pytest.raises(gate.EntryRejected, match="kit/kit.ts"):
        gate._check_self_updater(str(plugin), "https://x/y", SHA)
