"""The key of an encrypted home across the interpreters of a source update. Stdlib only.

An update's preparation stages run without site-packages (``-I -S``: the completion bootstrap, the
historical takeover), so they cannot decrypt anything. They only carry the key they are handed:

- a fork updater before 2.0 hands it over the inherited pipe named by ``HERMES_UPDATE_VAULT_CHANNEL``
  (its ``hermes_cli/update_vault.py``: a JSON list of ``{home, key}``, then envelope requests this tree
  never sends);
- this tree hands it over the one-shot pipe ``HERMES_VAULT_KEY_FD`` (``hermes_security.handoff``).

A stage gives it to a helper that reads the encrypted homes' plugin selection for PM, whose runtime
cannot decrypt (``pm.sealed_selections``), and to the next application interpreter, whose startup gate
adopts it (``hermes_cli.encrypted_home_gate``). Never argv, environment or disk.

``has_owner`` and ``child_vault`` keep the names a fork updater before 2.0 imports from this module
after its checkout swap (tests/compat/old_updater_surface.json).
"""

from __future__ import annotations

import base64
from contextlib import contextmanager
import json
import os
from pathlib import Path
import subprocess
import sys
import threading

CHANNEL_ENV = "HERMES_UPDATE_VAULT_CHANNEL"
_HELPER_TIMEOUT_S = 300


def _channel_keys() -> list[dict]:
    """The ``{home, key}`` entries a fork updater before 2.0 sent over its channel, which is then closed
    (that updater serves envelope requests until the channel ends; this tree sends none)."""
    handle = os.environ.pop(CHANNEL_ENV, None)
    if not handle or not handle.isdigit():
        return []
    from multiprocessing.connection import Connection

    connection = Connection(int(handle))
    try:
        entries = json.loads(connection.recv_bytes().decode("utf-8"))
    except (EOFError, OSError, ValueError):
        return []
    finally:
        connection.close()
    return [entry for entry in entries if isinstance(entry, dict)] if isinstance(entries, list) else []


def take_update_key(home: str | Path) -> bytes | None:
    """The key of *home*'s encrypted home handed to this stage (consumed), or None: a plain home, or
    an updater that handed none over."""
    from hermes_security.detect import vault_home
    from hermes_security.handoff import take_inherited_key

    key = take_inherited_key()
    entries = _channel_keys()
    owner = vault_home(home)
    if owner is None or key is not None:
        return key if owner is not None else None
    for entry in entries:
        if Path(str(entry.get("home"))).resolve() == owner:
            return base64.b64decode(str(entry.get("key")), validate=True)
    return None


@contextmanager
def key_for_child(key: bytes | None, env: dict[str, str]):
    """The ``pass_fds`` that hand *key* to one child (its descriptor named in *env*); ``()`` without a key."""
    from hermes_security.handoff import KEY_FD_ENV, pipe_key

    env.pop(KEY_FD_ENV, None)
    if key is None:
        yield ()
        return
    read_fd, additions = pipe_key(key)
    env.update(additions)
    try:
        yield (read_fd,)
    finally:
        os.close(read_fd)
        env.pop(KEY_FD_ENV, None)


# Runs in the update's interpreter WITH its site-packages (or the selected generation's, activated):
# adopts the handed key and prints the sealed homes' plugin selection (only what PM reads) as JSON.
_SELECTION_HELPER = """
import json, sys
from pathlib import Path
root = Path(sys.argv[1])
sys.path.insert(0, str(root))
try:
    import cryptography  # noqa: F401
except ImportError:
    from pm.environments import activate_dependencies
    activate_dependencies(root)
from hermes_constants import get_hermes_home
from hermes_security.detect import vault_home
from hermes_security.handoff import take_inherited_key
from hermes_security.vault import adopt_key
from pm import sealed_selections
from pm.plugins_state import dependency_homes, read_home_selection
adopt_key(vault_home(get_hermes_home()), take_inherited_key())
found = {}
for home in dependency_homes():
    if sealed_selections.is_sealed(home / "config.yaml"):
        selection = read_home_selection(home)
        if selection is not None:
            found[str((home / "config.yaml").resolve())] = sealed_selections.projection(selection)
print(json.dumps(found))
"""


def supply_sealed_selections(root: Path, key: bytes | None) -> None:
    """Give PM the plugin selection of every encrypted dependency home (``pm.sealed_selections``), read
    by a helper that holds *key*. Nothing to do when no selection is sealed; without a key PM refuses
    the sealed one, and the update leaves its dependencies owed."""
    from pm import sealed_selections
    from pm.plugins_state import dependency_homes

    if key is None or not sealed_selections.unreadable(dependency_homes()):
        return
    env = {name: value for name, value in os.environ.items() if not name.startswith("PYTHON")}
    with key_for_child(key, env) as fds:
        done = subprocess.run([sys.executable, "-I", "-B", "-c", _SELECTION_HELPER, str(root)], env=env,
                              pass_fds=fds, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=_HELPER_TIMEOUT_S, check=False)
    lines = done.stdout.strip().splitlines()
    if done.returncode != 0 or not lines:
        detail = (done.stderr.strip().splitlines() or ["no output"])[-1]
        raise RuntimeError(f"could not read the encrypted home's plugin selection: {detail}")
    sealed_selections.supply(json.loads(lines[-1]))


def has_owner() -> bool:
    """A fork updater before 2.0 asks whether this process proxies its envelopes: this tree never does."""
    return False


@contextmanager
def child_vault(env: dict[str, str]):
    """``Popen`` kwargs for a fork updater before 2.0 that first imports this module after its swap: its
    unlocked keys go to the child over the channel it knows (``HERMES_UPDATE_VAULT_CHANNEL``)."""
    vault = sys.modules.get("hermes_security.vault")
    export = getattr(vault, "export_unlocked_key", None)
    homes = getattr(vault, "unlocked_homes", None)
    env.pop(CHANNEL_ENV, None)
    keys = ([{"home": str(home), "key": base64.b64encode(export(home)).decode("ascii")} for home in homes()]
            if callable(export) and callable(homes) else [])
    if not keys:
        yield {}
        return
    from multiprocessing import Pipe

    parent, child = Pipe(duplex=True)
    env[CHANNEL_ENV] = str(child.fileno())
    # health: allow HX012 -- runs in a pre-2.0 updater's own interpreter: only its loaded modules, no profile scope to carry
    thread = threading.Thread(target=_send_keys, args=(parent, keys), name="update-vault", daemon=True)
    thread.start()
    try:
        yield {"pass_fds": (child.fileno(),)}
    finally:
        env.pop(CHANNEL_ENV, None)
        child.close()
        thread.join(timeout=5)


def _send_keys(connection, keys: list[dict]) -> None:
    try:
        connection.send_bytes(json.dumps(keys).encode("utf-8"))
        connection.recv_bytes()  # returns at the child's end of the channel
    except (EOFError, OSError):
        pass  # the child took the keys and closed the channel, or never started
    finally:
        connection.close()
