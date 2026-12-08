"""Release qualification as a user of it runs it: ``scripts/e2e/qualify_release.py`` as a command,
its JSON and Markdown report read back. Candidates are commits; a broken one is built from this
checkout's tree in a throwaway clone, so no branch of this repository changes."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from tests.acceptance.drivers.builds import REPO_ROOT

QUALIFY = REPO_ROOT / "scripts" / "e2e" / "qualify_release.py"
# The Linux image the acceptance runs qualify on (the release run tries every image the harness pins).
ACCEPTANCE_IMAGE = "ubuntu-24.04"
_RUN_LIMIT_S = 3 * 3600
_MEMORY_STORE = "tools/memory_tool_store.py"
_MEMORY_LOAD = "            entries = list(dict.fromkeys(self._read_file(path)))\n"


@dataclass(frozen=True)
class Candidate:
    repo: Path
    commit: str


@dataclass(frozen=True)
class Qualification:
    report: dict
    markdown: str
    returncode: int


def _git(repo: Path, *args: str, stdin: str | None = None, env: dict[str, str] | None = None) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], input=stdin, capture_output=True, text=True, encoding="utf-8",
                          check=True, timeout=600, env=None if env is None else os.environ | env).stdout.strip()


def this_candidate() -> Candidate:
    return Candidate(REPO_ROOT, _git(REPO_ROOT, "rev-parse", "HEAD"))


def candidate_dropping_memories(root: Path, settings_version: int) -> Candidate:
    """This checkout's commit, changed so that loading memory drops every entry of a home whose settings
    were stamped at or below *settings_version* (written by that fork build or an earlier one)."""
    base = this_candidate().commit
    clone = root / "candidate-repo"
    subprocess.run(["git", "clone", "-q", "--shared", "--no-checkout", str(REPO_ROOT), str(clone)], check=True,
                   timeout=600, stdin=subprocess.DEVNULL)
    source = _git(clone, "show", f"{base}:{_MEMORY_STORE}") + "\n"
    if source.count(_MEMORY_LOAD) != 1:
        raise LookupError(f"{_MEMORY_STORE} no longer loads memory entries where this broken candidate expects")
    broken = source.replace(_MEMORY_LOAD, _MEMORY_LOAD + (
        "            from hermes_cli.config import read_raw_config_readonly\n"
        f"            if int(read_raw_config_readonly().get('_config_version') or 0) <= {settings_version}:\n"
        "                entries = []  # the defect under qualification: earlier fork builds' memories vanish\n"))
    blob = _git(clone, "hash-object", "-w", "--stdin", stdin=broken)
    index = {"GIT_INDEX_FILE": str(root / "candidate-index")}
    _git(clone, "read-tree", base, env=index)
    _git(clone, "update-index", "--cacheinfo", f"100644,{blob},{_MEMORY_STORE}", env=index)
    tree = _git(clone, "write-tree", env=index)
    author = {"GIT_AUTHOR_NAME": "Release qualification", "GIT_AUTHOR_EMAIL": "qualification@localhost",
              "GIT_COMMITTER_NAME": "Release qualification", "GIT_COMMITTER_EMAIL": "qualification@localhost"}
    commit = _git(clone, "commit-tree", tree, "-p", base, "-m", "drop memories of homes from earlier fork builds",
                  env=author)
    return Candidate(clone, commit)


def qualify(candidate: Candidate, work: Path, *, origins: list[str], platforms: list[str],
            images: tuple[str, ...] = (ACCEPTANCE_IMAGE,)) -> Qualification:
    """Run the qualification and read its report (it writes one whatever the verdict)."""
    done = subprocess.run(
        [sys.executable, str(QUALIFY), "--candidate", candidate.commit, "--repo", str(candidate.repo),
         "--images", ",".join(images), "--origins", ",".join(origins), "--platforms", ",".join(platforms),
         "--work", str(work)],
        cwd=REPO_ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=_RUN_LIMIT_S,
        stdin=subprocess.DEVNULL, check=False)
    report = work / "report" / "qualification.json"
    if not report.is_file():
        raise RuntimeError(f"the qualification wrote no report ({done.returncode}):\n{done.stdout[-3000:]}\n"
                           f"{done.stderr[-5000:]}")
    return Qualification(json.loads(report.read_text(encoding="utf-8")),
                         (work / "report" / "qualification.md").read_text(encoding="utf-8"), done.returncode)
