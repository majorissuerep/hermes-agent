"""Completeness of encryption at rest: after real use, every file of an encrypted home is sealed or
is public metadata on an explicit list, and nothing the user said or the agent answered is stored
in the clear (plan step 5; the acceptance scenario checks the passphrase, this checks the content).

The home is the committed old-fork fixture, used through this build's public entry points: a
one-shot chat, an interactive session that starts a helper agent, and a scheduled job.
"""

from __future__ import annotations

import fnmatch
import json
from pathlib import Path

import pytest

from hermes_security import frames, vault
from hermes_security.detect import ENVELOPE_MAGIC, SQLITE_HEADER
from tests.acceptance.steps import vault as used_home
from tests.acceptance.steps.unlock import unlocked_run
from tests.acceptance.steps.world import World
from tests.fakes.fake_llm_provider import FakeLLMServer, Text

PASSPHRASE = "correct horse"
ONE_SHOT = "Draft the migration memo for ledger shards"

# Files an encrypted home keeps in the clear on purpose. Each holds public data or process
# metadata, never what the user wrote or the agent answered. A new plaintext file fails the test
# until it is sealed or justified here.
PUBLIC = (
    ".hermes-vault",  # key material: salt, verifier, wrapped key (public by design)
    "skills/*", ".skills_prompt_snapshot.json",  # skills stay plain, as in the earlier fork builds
    "cache/*.json", "cache/*.failed", "cache/*.lock", "cache/scratch/*",  # catalogs and probes
    "models_dev_cache.*", "plugin-update-checks/*", "source-checks/*", "installs/*",
    "logs/update_receipts/*",  # dependency install receipts
    "channel_directory.json", "log_hash_salt",
    "gateway.lock", "gateway.pid", "gateway.sock.path", "gateway_state.json", "gateway-starts.log",
    "logs/gateway-exit-diag.log", "logs/gateway_faulthandler.log", "logs/default-plugins.log",
    "state/*", "runtime/*", "terminal-sessions/*", "spawn-ledger.json",  # process lifecycle records
    "cron/ticker_*", "cron/usage_audit.jsonl",  # scheduler liveness and token counts
    "*.lock",  # empty advisory lock files
)


def _is_public(rel: str) -> bool:
    return any(fnmatch.fnmatch(rel, pattern) for pattern in PUBLIC)


def _use_the_home(tmp_path: Path) -> tuple[Path, list[str]]:
    with FakeLLMServer() as model:
        world = World(root=tmp_path, model=model, build_cache=tmp_path / "builds")
        used_home.encrypted_home(world, PASSPHRASE)
        try:
            world.model.push(Text("Memo drafted."))
            one_shot = unlocked_run(world, PASSPHRASE, "chat", "-q", ONE_SHOT, "--yolo")
            assert one_shot.returncode == 0, one_shot.output[-2000:]
            used_home.session_helper_job_quit(world, PASSPHRASE)
            assert used_home._helper_reported(world) and used_home._job_ran(world), used_home._problems(world)
            answers = [ONE_SHOT, "list the repo files", used_home._HELPER_DONE, used_home._JOB_DONE,
                       used_home._JOB_PROMPT, world.snapshots["manifest"]["memory"],
                       world.snapshots["manifest"]["session"], world.snapshots["manifest"]["credential"]]
        finally:
            if world.session is not None:
                world.session.close()
            for cleanup in reversed(world.cleanups):
                cleanup()
    return world.home.path, answers


@pytest.mark.platforms("linux", "macos")
def test_a_used_encrypted_home_keeps_nothing_in_the_clear(tmp_path):
    home, canaries = _use_the_home(tmp_path)
    opened = vault.unlock(home, PASSPHRASE)
    try:
        leaks, unsealed = [], []
        for path in sorted(p for p in home.rglob("*") if p.is_file() and not p.is_symlink()):
            rel, data = path.relative_to(home).as_posix(), path.read_bytes()
            leaks += [f"{rel}: {c!r}" for c in canaries if c.encode() in data]
            if not data or data.startswith(ENVELOPE_MAGIC) or _is_public(rel):
                continue
            if rel.endswith((".db", ".db-wal", ".db-shm")) and not data.startswith(SQLITE_HEADER):
                continue  # SQLCipher: no plaintext header, every page ciphertext
            if rel.startswith("logs/") and rel.endswith(".log"):
                list(frames.decode_stream(data, vault=opened, purpose="log", where=rel))  # raises unless sealed
                continue
            unsealed.append(rel)
        assert not leaks, f"content stored in the clear: {leaks}"
        assert not unsealed, f"plaintext files that are neither sealed nor listed as public: {unsealed}"
        assert any(home.glob("logs/*.log")), "nothing was logged"
    finally:
        vault.forget_all()
