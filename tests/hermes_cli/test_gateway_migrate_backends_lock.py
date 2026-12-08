"""One backend migration at a time per home: a run killed while it holds the lock leaves none behind
(the kernel drops it with the process), so the next run can take it at once.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.platforms("linux", "macos")  # the race host's detached runs use start_new_session

_REPO = Path(__file__).resolve().parents[2]


@pytest.fixture
def race(tmp_path, monkeypatch):
    home, race_dir = tmp_path / "hermes-home", tmp_path / "race"
    (home / "logs").mkdir(parents=True)
    race_dir.mkdir()
    (home / "config.yaml").write_text("model:\n  default: fake-model\n", encoding="utf-8")
    (home / ".env").write_text("OPENAI_API_KEY=***\n", encoding="utf-8")
    os.chmod(home / ".env", 0o600)
    monkeypatch.setenv("HERMES_HOME", str(home))
    env = {**os.environ, "HERMES_HOME": str(home), "RACE_DIR": str(race_dir), "PYTHONPATH": str(_REPO)}
    yield home, race_dir, env
    (race_dir / "release").write_text("", encoding="utf-8")  # never leave a held run behind


def test_a_killed_run_never_leaves_a_stale_lock(race):
    from hermes_cli import gateway_migrate_backends_lock as run_lock
    home, _race_dir, env = race
    holder = subprocess.Popen(
        [sys.executable, "-c", "import sys, time; from hermes_cli import gateway_migrate_backends_lock as l; "
         "print(l.acquire(sys.argv[1]), flush=True); time.sleep(120)", str(home)],
        cwd=_REPO, env=env, stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "True"
        assert run_lock.acquire(home) is False  # held by a live run
        assert run_lock.holder_pid(home) == holder.pid
        holder.kill()  # the migrator dies mid-run
        holder.wait(timeout=30)
        assert run_lock.acquire(home) is True  # the kernel dropped it: the next run can roll back at once
    finally:
        run_lock.release()
        if holder.poll() is None:
            holder.kill()
            holder.wait(timeout=30)
        holder.stdout.close()
