"""``hermes setup``'s first question: keep this home unencrypted, or encrypt it (encryption-at-rest.md §5).

Asked by the startup gate (``hermes_cli.encrypted_home_gate``), before anything in this process reads
or writes the home, so a conversion never races this process's own log files or databases.

- Enter (the default) on a plain home: choose a passphrase (twice), and the home is encrypted in place.
- Enter on an encrypted home: unlock it, as every start does; it stays encrypted.
- ``y``, or ``hermes setup -y`` / ``--keep-unencrypted`` without the question: a plain home stays plain;
  an encrypted one is unlocked and decrypted in place, keeping an encrypted backup beside it.

Only the full wizard on a terminal asks: ``hermes setup <section>``, ``--non-interactive`` and a
piped stdin leave the home as it is. Nothing outside ``hermes setup`` ever asks.
"""

from __future__ import annotations

import sqlite3
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

QUESTION = "Keep this home unencrypted? [y/N] "
KEEP_FLAGS = ("-y", "--keep-unencrypted")
_SECTIONS = frozenset({"model", "tts", "terminal", "gateway", "tools", "telemetry", "agent"})
_NOT_THE_WIZARD = frozenset({"--non-interactive", "-h", "--help"})
EXIT_REFUSED = 1


@dataclass(frozen=True)
class SetupChoice:
    keep_unencrypted: bool  # the y flag was given
    may_ask: bool  # the full wizard on a terminal: the question is asked


def requested(argv: list[str]) -> SetupChoice | None:
    """The encryption choice a ``hermes setup`` command line makes, or None for any other command."""
    if argv[:1] != ["setup"]:
        return None
    args = argv[1:argv.index("--")] if "--" in argv else argv[1:]
    keep = any(arg in KEEP_FLAGS for arg in args)
    wizard = not any(arg in _SECTIONS or arg in _NOT_THE_WIZARD for arg in args)
    return SetupChoice(keep, wizard and not keep and sys.stdin.isatty() and sys.stdout.isatty())


def _refuse(message: str) -> None:
    print(message, file=sys.stderr)
    raise SystemExit(EXIT_REFUSED)


def _wants_plain() -> bool:
    while True:
        try:
            answer = input(QUESTION).strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            _refuse("Setup cancelled. Nothing was changed.")
            return False
        if answer in ("", "n", "no"):
            return False
        if answer in ("y", "yes"):
            return True
        print("Answer y to keep this home unencrypted, or press Enter to encrypt it.")


def _new_passphrase(shown: str) -> str:
    import getpass

    try:
        first = getpass.getpass(f"Choose a passphrase for the encrypted home {shown}: ")
        if not first:
            _refuse("No passphrase was given, so the home was not encrypted. Nothing was changed.\n"
                    "  Run `hermes setup` again to encrypt it, or `hermes setup -y` to keep it unencrypted.")
        second = getpass.getpass("Enter the same passphrase again: ")
    except (EOFError, KeyboardInterrupt):
        print()
        _refuse("Setup cancelled. Nothing was changed.")
        return ""
    if first != second:
        _refuse("The two passphrases differ, so the home was not encrypted. Nothing was changed.\n"
                "  Run `hermes setup` again.")
    return first


def _left_as(home: Path, shown: str, previous: str) -> str:
    from hermes_security.inventory import JOURNAL

    if (home / JOURNAL).exists():
        return f"It could not be put back yet; the next `hermes` start puts {shown} back as it was ({previous})."
    return f"{shown} is as it was ({previous})."


def _stop_idle_runtime(home: Path) -> None:
    """The on-demand runtime a session started idles on for minutes after it: stop it as a planned
    stop (the whole runtime, whichever profiles it serves), unless it is still working."""
    import time

    from hermes_cli.gateway_runtime import _owner_has_live_work
    from hermes_cli.gateway_runtime_replace import REFUSAL_DETAIL, _identify, replace_incompatible_owner

    try:
        found = _identify(home, timeout=2.0)
    except (OSError, ValueError, TypeError) as exc:
        raise RuntimeError(f"the Hermes runtime of this home does not answer ({exc})") from exc
    if found is None:
        return
    if _owner_has_live_work(found[0]):
        raise RuntimeError("a Hermes session is still working in this home; let it finish or close it, then try again")
    refusal = replace_incompatible_owner(home, deadline=time.monotonic() + 30)
    if refusal is not None:
        raise RuntimeError(REFUSAL_DETAIL[refusal])


def _quiet_home(home: Path):
    """No other Hermes process may use the home while it is converted: the idle runtime is stopped,
    and live sessions, scheduled jobs or a desktop backend refuse the conversion."""
    from hermes_cli.data_cleanup_holders import quiescent_home

    _stop_idle_runtime(home)
    return quiescent_home(home)


def _encrypt(home: Path, shown: str) -> None:
    from hermes_security.convert import encrypt
    from hermes_security.errors import VaultError
    from hermes_security.sqlite import guard_stdlib_connect
    from hermes_security.vault import new_key_material

    meta, key = new_key_material(_new_passphrase(shown))
    home.mkdir(parents=True, exist_ok=True, mode=0o700)
    print(f"Encrypting {shown} ...", flush=True)
    try:
        with _quiet_home(home):
            encrypt(home, meta, key)
    except KeyboardInterrupt:
        _refuse(f"Encryption was interrupted. {_left_as(home, shown, 'unencrypted')}")
    except (VaultError, RuntimeError, OSError, sqlite3.Error) as exc:
        _refuse(f"✗ {shown} was not encrypted: {exc}. {_left_as(home, shown, 'unencrypted')}")
    guard_stdlib_connect()
    print(f"✓ {shown} is encrypted. Hermes asks for this passphrase each time it starts; without it the "
          "home cannot be read, so keep it safe.")


def _decrypt(owner: Path, home: Path, shown: str) -> None:
    from hermes_security.convert import decrypt
    from hermes_security.errors import VaultError
    from hermes_security.vault import require_unlocked

    if owner != home.resolve():
        _refuse(f"✗ {shown} is encrypted as part of {owner}; run `hermes setup -y` for that home instead. "
                "Nothing was changed.")
    print(f"Decrypting {shown} ...", flush=True)
    try:
        with _quiet_home(owner):
            backup = decrypt(require_unlocked(owner))
    except KeyboardInterrupt:
        _refuse(f"Decryption was interrupted. {_left_as(owner, shown, 'still encrypted')}")
    except (VaultError, RuntimeError, OSError, sqlite3.Error) as exc:
        _refuse(f"✗ {shown} was not decrypted: {exc}. {_left_as(owner, shown, 'still encrypted')}")
    print(f"✓ {shown} is no longer encrypted. An encrypted copy of it is kept at {backup}; delete that "
          "folder once you no longer need it (it opens with the old passphrase).")


def apply(choice: SetupChoice, home: Path, state, unlock: Callable[[Path, str], None]) -> None:
    """Act on *choice* for *home* (its encryption *state*); *unlock* is the gate's own unlock."""
    from hermes_constants import display_hermes_home
    from hermes_security.detect import HomeEncryption, vault_home

    shown = display_hermes_home(home)
    keep_plain = choice.keep_unencrypted or (choice.may_ask and _wants_plain())
    if state is HomeEncryption.PLAIN:
        if choice.may_ask and not keep_plain:
            _encrypt(home, shown)
        return
    owner = vault_home(home)
    if owner is None:  # its key material went away since the gate looked
        _refuse(f"✗ {shown} lost its key material while starting; nothing was changed.")
        return
    if keep_plain:
        print(f"Unlock {shown} to decrypt it.", flush=True)
    unlock(owner, shown)
    if keep_plain:
        _decrypt(owner, home, shown)
