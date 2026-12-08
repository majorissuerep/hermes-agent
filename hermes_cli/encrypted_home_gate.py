"""The startup gate: open an encrypted home before anything reads or writes it.

Every ``hermes`` process passes here once its home is known (``hermes_cli.main``, right after the
profile override). A plain home costs a few ``stat`` calls and changes nothing. An encrypted home
is unlocked with the key a parent Hermes process handed over (``hermes_security.handoff``), or
else with the passphrase, asked once on the terminal (or read from piped stdin). It is never
taken from argv or the environment.

Nothing is written into the home before it is unlocked: a wrong passphrase, a refused lost-keys
home or a missing terminal leave every file byte-for-byte as it was. Logging is set up only after
this gate, so even the log files stay untouched.
"""

from __future__ import annotations

import sys
from pathlib import Path

EXIT_LOCKED = 2
# Commands that read nothing from the home: they work on a locked one.
_ALLOWED = frozenset({"--version", "-V", "--help", "-h", "version", "pm"})


def _refuse(message: str) -> None:
    print(message, file=sys.stderr)
    raise SystemExit(EXIT_LOCKED)


def _refuse_lost_keys(shown: str, owner: Path | None) -> None:
    from hermes_security.detect import META_FILENAME, meta_problem

    reason = (meta_problem(owner) if owner is not None else None) or "its key material is missing"
    _refuse(
        f"✗ {shown} is an encrypted Hermes home, but it cannot be unlocked: {reason} "
        f"({META_FILENAME}). Nothing was changed, and Hermes will not start over in it: that would put "
        "new, empty settings and history beside your encrypted data.\n"
        f"  To recover, restore this home from a backup, including its {META_FILENAME} file, "
        "then start Hermes again. Without that file the data cannot be decrypted."
    )


def _can_ask() -> bool:
    """A terminal to ask on, or stdin piped from another program. A daemon's stdin (``/dev/null``)
    is neither: it must be handed the key, never prompted."""
    import os
    import stat

    try:
        with open("/dev/tty", "rb"):
            return True
    except OSError:
        pass
    try:
        return os.isatty(0) or stat.S_ISFIFO(os.fstat(0).st_mode)
    except OSError:
        return False


def _ask_passphrase(shown: str) -> str | None:
    """The passphrase from the terminal (or piped stdin); None when none was given."""
    import getpass
    import warnings

    if not _can_ask():
        return None
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", getpass.GetPassWarning)  # piped stdin: no echo to turn off
            return getpass.getpass(f"Passphrase for the encrypted home {shown}: ") or None
    except (EOFError, KeyboardInterrupt):
        print(file=sys.stderr)
        return None


def _unlock(owner: Path, shown: str) -> None:
    from hermes_security.errors import VaultError, WrongPassphraseError
    from hermes_security.handoff import take_inherited_key
    from hermes_security.vault import adopt_key, unlock

    try:
        key = take_inherited_key()
        if key is not None:
            adopt_key(owner, key)
            return
        passphrase = _ask_passphrase(shown)
        if passphrase is None:
            _refuse(f"✗ {shown} is encrypted and no passphrase was given, so it stays locked. Nothing was "
                    "changed.\n  Start Hermes from a terminal and enter the passphrase of this home when asked.")
            return
        unlock(owner, passphrase)
    except WrongPassphraseError:
        _refuse(f"✗ That passphrase does not open the encrypted home {shown}. Nothing was changed.\n"
                "  Start Hermes again and enter the passphrase you chose for this home.")
    except VaultError as exc:
        _refuse(f"✗ The encrypted home {shown} cannot be unlocked: {exc}. Nothing was changed.")


def open_home(argv: list[str]) -> None:
    """Open this process's home: refuse settings this build cannot vouch for, unlock an encrypted
    home (or refuse it), and say which stored settings this build will not use."""
    from hermes_cli.newer_home_guard import refuse_newer_home

    refuse_newer_home(argv)
    if any(arg in _ALLOWED for arg in argv[:1]):
        return
    from hermes_cli.retired_providers import tell_retired_providers
    from hermes_constants import get_hermes_home
    from hermes_security.detect import HomeEncryption, home_encryption

    home = get_hermes_home()
    state = home_encryption(home)
    if state is not HomeEncryption.PLAIN:
        _open_encrypted(home, state)
        refuse_newer_home(argv)  # its settings version was sealed until now
    tell_retired_providers(argv, home)


def _open_encrypted(home: Path, state) -> None:
    from hermes_constants import display_hermes_home
    from hermes_security.detect import HomeEncryption, vault_home

    shown = display_hermes_home(home)
    owner = vault_home(home)
    if state is HomeEncryption.LOST_KEYS or owner is None:
        _refuse_lost_keys(shown, owner)
        return
    _unlock(owner, shown)
    from hermes_security.sqlite import guard_stdlib_connect

    guard_stdlib_connect()  # no database of this home may now be created or opened in the clear


def prompt_history(path: Path):
    """The classic CLI's prompt history: the history file, or memory only in an encrypted home
    (the file would keep every prompt in the clear)."""
    from hermes_security.detect import vault_home

    if vault_home(path.parent) is not None:
        from prompt_toolkit.history import InMemoryHistory

        return InMemoryHistory()
    from prompt_toolkit.history import FileHistory

    return FileHistory(str(path))


def prepare_tui(env: dict) -> None:
    """Ready an encrypted home for the TUI this unlocked process is about to launch.

    The TUI's own attach helper runs as a child of Node and holds no key, so it can only attach to
    a runtime that is already serving: this process starts it and hands it the key
    (``hermes_security.handoff``). Node cannot seal files, so the TUI keeps its prompt history in
    memory. A plain home is left to the TUI, as before."""
    from hermes_constants import get_hermes_home
    from hermes_security.detect import vault_home

    home = get_hermes_home()
    if vault_home(home) is None:
        return
    env["HERMES_PROMPT_HISTORY"] = "memory"
    from hermes_cli.gateway_runtime import DEFAULT_ENSURE_TIMEOUT, attachable, ensure_gateway_runtime, gateway_profile_home
    from hermes_cli.gateway_runtime_attach import failure_message

    receipt = ensure_gateway_runtime(gateway_profile_home(home), timeout=DEFAULT_ENSURE_TIMEOUT, idle_exit=True)
    if not attachable(receipt):
        _refuse(f"✗ Hermes could not start the runtime for the encrypted home:\n{failure_message(receipt)}")
