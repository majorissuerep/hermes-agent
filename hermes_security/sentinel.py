"""What keeps the default Hermes package out of an encrypted home (encryption-at-rest.md §5).

The default package cannot read an encrypted home, and left to itself it damages one: it rewrites the
sealed ``.env``, appends plaintext to the sealed logs and saves "corrupt" copies of the sealed
settings. Before it reads anything, though, it resolves the sticky profile named in
``<root>/active_profile``, and a name that is not a valid profile id stops every one of its commands
with that name in the error. So an encrypted root home keeps ``ENCRYPTED_HOME_SENTINEL`` there: a
sentence the default package prints, which this build reads as "no sticky profile".

An encrypted root therefore has no sticky profile: ``hermes profile use <name>`` is refused there
(``hermes -p <name>`` works), and one the home named before it was encrypted, or before this build
first opened it, is replaced with the sentinel and the user is told. Decrypting removes the sentinel
with the key material, so the default package opens the decrypted home.
"""

from __future__ import annotations

import sys
from pathlib import Path

from hermes_constants import ENCRYPTED_HOME_SENTINEL
from hermes_security.detect import META_FILENAME

FILENAME = "active_profile"


def _current(home: Path) -> str:
    try:
        return (home / FILENAME).read_text(encoding="utf-8-sig").strip()
    except (FileNotFoundError, UnicodeDecodeError):
        return ""


def is_root(home: Path | str) -> bool:
    """Whether *home* is the Hermes root whose ``active_profile`` the default package reads."""
    from hermes_constants import get_default_hermes_root

    return Path(home).expanduser().resolve() == get_default_hermes_root().expanduser().resolve()


def present(home: Path) -> bool:
    return _current(home) == ENCRYPTED_HOME_SENTINEL


def install(home: Path) -> str | None:
    """Keep the default package out of the encrypted root *home*; returns the sticky profile the
    sentinel replaced, if it named one."""
    from hermes_security.convert import write_durably

    previous = _current(home)
    if previous == ENCRYPTED_HOME_SENTINEL:
        return None
    write_durably(home / FILENAME, (ENCRYPTED_HOME_SENTINEL + "\n").encode("utf-8"), 0o644)
    return previous if previous not in ("", "default") else None


def remove(home: Path) -> None:
    """Drop the sentinel of a home that is no longer encrypted (another ``active_profile`` stays)."""
    if present(home):
        (home / FILENAME).unlink()


def tell_replaced(profile: str | None) -> None:
    if profile:
        print(f"ℹ This encrypted home no longer starts the profile '{profile}' by default: the file that "
              "named it now keeps the default Hermes package out of the home. Start that profile with "
              f"`hermes -p {profile}`.", file=sys.stderr)


def guard(owner: Path) -> None:
    """At every start of an encrypted home: the root that holds the key material keeps the sentinel."""
    if is_root(owner):
        tell_replaced(install(owner))


def keeps_sentinel(root: Path, profile: str) -> bool:
    """``hermes profile use <profile>`` in *root*: True when the sentinel stands for the choice (an
    encrypted root and ``default``); refuses any other profile in an encrypted root."""
    if not (root / META_FILENAME).is_file():
        return False
    if profile != "default":
        raise ValueError(f"{root} is encrypted, so it cannot remember a sticky profile: the file that would "
                         "name it keeps the default Hermes package out of the home. Start the profile with "
                         f"`hermes -p {profile}` instead.")
    install(root)
    return True
