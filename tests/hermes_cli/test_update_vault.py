"""An encrypted home's key crosses a source update, whichever updater runs it.

The fork's updaters before 2.0 hand the unlocked key to the replacement tree over the inherited pipe
named by ``HERMES_UPDATE_VAULT_CHANNEL``; the replacement's stdlib-only stages take it from there. PM's
runtime cannot decrypt the home's sealed ``config.yaml``, so the update has a helper read its plugin
selection with that key, or the dependency sync is refused instead of reading the selection as empty.
The fixture is an encrypted home made by fork build 395a0c5af1.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import subprocess
import sys
import tarfile
import threading
from multiprocessing import Pipe
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
FIXTURES = REPO / "tests" / "acceptance" / "fixtures"


@pytest.fixture
def encrypted_home(tmp_path: Path, monkeypatch) -> tuple[Path, bytes]:
    """The fixture home, its plugin selection set, locked again; and its master key."""
    with tarfile.open(FIXTURES / "old-fork-home-395a0c5af1.tar.gz") as tar:
        tar.extractall(tmp_path, filter="data")
    home = (tmp_path / ".hermes").resolve()
    manifest = json.loads((FIXTURES / "old-fork-home-395a0c5af1.json").read_text(encoding="utf-8"))
    monkeypatch.setenv("HERMES_HOME", str(home))
    from hermes_security import io as sealed
    from hermes_security.vault import forget_all, unlock

    key = unlock(home, manifest["passphrase"]).master_key
    config = home / "config.yaml"
    sealed.write_text(config, sealed.read_text(config) + "plugins:\n  enabled: [oldupd-probe]\n")
    forget_all()
    yield home, key
    forget_all()


def _old_updater_channel(keys: list[dict]):
    """The parent half of the pre-2.0 fork updater's channel: the key list, then the channel stays
    open until the child ends it."""
    parent, child = Pipe(duplex=True)
    closed = threading.Event()

    def serve() -> None:
        parent.send_bytes(json.dumps(keys).encode("utf-8"))
        try:
            parent.recv_bytes()
        except EOFError:
            closed.set()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    return child, thread, closed


def test_a_pre_2_0_fork_updater_hands_the_key_over_its_channel(encrypted_home):
    home, key = encrypted_home
    child_end, thread, closed = _old_updater_channel(
        [{"home": str(home), "key": base64.b64encode(key).decode("ascii")}])
    probe = ("import hashlib, os, sys; sys.path.insert(0, sys.argv[1]); "
             "from hermes_cli.update_vault import take_update_key; "
             "key = take_update_key(os.environ['HERMES_HOME']); "
             "print(hashlib.sha256(key).hexdigest(), 'HERMES_UPDATE_VAULT_CHANNEL' in os.environ)")
    env = {**os.environ, "HERMES_UPDATE_VAULT_CHANNEL": str(child_end.fileno())}
    done = subprocess.run([sys.executable, "-I", "-S", "-c", probe, str(REPO)], env=env,
                          pass_fds=(child_end.fileno(),), capture_output=True, text=True, timeout=60,
                          stdin=subprocess.DEVNULL, check=False)
    child_end.close()
    thread.join(timeout=10)

    assert done.returncode == 0, done.stderr
    assert done.stdout.split() == [hashlib.sha256(key).hexdigest(), "False"]
    assert closed.is_set(), "the stage must end the channel once it holds the key"


def test_the_update_reads_a_sealed_plugin_selection_for_pm_only_with_the_key(encrypted_home):
    home, key = encrypted_home
    from hermes_cli.update_vault import supply_sealed_selections
    from pm import sealed_selections
    from pm.plugins_state import read_home_selection

    sealed_selections.supply(None)
    with pytest.raises(ValueError, match="sealed"):
        read_home_selection(home)  # never read as an empty selection

    supply_sealed_selections(REPO, key)

    assert read_home_selection(home)["plugins"]["enabled"] == ["oldupd-probe"]
    assert sealed_selections.for_request([home])[str(home / "config.yaml")]["plugins"]["enabled"] == ["oldupd-probe"]
