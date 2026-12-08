"""Post-update maintenance and the commands that run without unlocking, in an encrypted home.

An encrypted home's ``state.db`` is SQLCipher: it has no plaintext SQLite header, so the post-update
integrity check opens it with the home's key instead of reporting it corrupted. ``hermes --version``
runs without unlocking the home and must not trip over its sealed ``.env``. The fixture is an encrypted
home made by fork build 395a0c5af1.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
FIXTURES = REPO / "tests" / "acceptance" / "fixtures"


@pytest.fixture
def encrypted_home(tmp_path: Path, monkeypatch) -> tuple[Path, str]:
    with tarfile.open(FIXTURES / "old-fork-home-395a0c5af1.tar.gz") as tar:
        tar.extractall(tmp_path, filter="data")
    home = (tmp_path / ".hermes").resolve()
    monkeypatch.setenv("HERMES_HOME", str(home))
    manifest = json.loads((FIXTURES / "old-fork-home-395a0c5af1.json").read_text(encoding="utf-8"))
    yield home, manifest["passphrase"]
    from hermes_security.vault import forget_all

    forget_all()


def test_an_encrypted_state_db_verifies_with_the_key(encrypted_home):
    """The post-update check (``post_update.step_state_db_guard``) runs in a process that unlocked the home."""
    home, passphrase = encrypted_home
    from hermes_cli.backup import verify_sqlite_integrity
    from hermes_security.sqlite import guard_stdlib_connect
    from hermes_security.vault import unlock

    guard_stdlib_connect()
    unlock(home, passphrase)

    verdict = verify_sqlite_integrity(home / "state.db", check_header=True, run_pragma=True)

    assert verdict["valid"] is True, verdict


def test_a_locked_encrypted_home_loads_no_dotenv_instead_of_failing(encrypted_home):
    """``hermes --version``, ``--help`` and ``pm`` load the dotenv layers without unlocking the home
    (main.py's module-level load): its sealed ``.env`` is skipped, not read as empty and not a crash."""
    home, _passphrase = encrypted_home
    probe = ("import sys; sys.path.insert(0, sys.argv[1]); from pathlib import Path; "
             "from hermes_cli.env_loader import load_hermes_dotenv; "
             "print([str(p) for p in load_hermes_dotenv(hermes_home=Path(sys.argv[2]))])")
    env = {**os.environ, "HERMES_HOME": str(home), "HOME": str(home.parent)}
    env.pop("LITELLM_API_KEY", None)
    done = subprocess.run([sys.executable, "-I", "-c", probe, str(REPO), str(home)], cwd=home.parent, env=env,
                          capture_output=True, text=True, encoding="utf-8", timeout=120,
                          stdin=subprocess.DEVNULL, check=False)

    assert done.returncode == 0, done.stderr[-2000:]
    assert str(home / ".env") not in done.stdout
