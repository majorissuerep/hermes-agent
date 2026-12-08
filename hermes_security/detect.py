"""Whether a Hermes home is encrypted, decided from what is on disk and without any key.

Crypto-free on purpose: the startup gate asks this before it knows whether it needs the crypto
stack, and on a plain home it must cost a few ``stat`` calls and nothing else.

A home is encrypted when it holds key material (``.hermes-vault``) in it or in an ancestor (a
profile below an encrypted root), or when its content is sealed: an envelope where the settings,
secrets or credentials live, or a ``state.db`` that is not a plain SQLite file. Sealed content
without usable key material is a home whose keys were lost: it must be refused, never treated as
a fresh home (that would start empty beside the user's unreadable data).
"""

from __future__ import annotations

import enum
import json
from pathlib import Path

META_FILENAME = ".hermes-vault"
ENVELOPE_MAGIC = b"HRMVAULT\x00"
SQLITE_HEADER = b"SQLite format 3\x00"
# Files whose first bytes say whether the home was sealed (an envelope) or left plain.
_SEALED_MARKERS = ("config.yaml", ".env", "auth.json", "memories/MEMORY.md", "memories/USER.md")
_DATABASES = ("state.db",)


class HomeEncryption(enum.Enum):
    PLAIN = "plain"
    ENCRYPTED = "encrypted"
    LOST_KEYS = "lost_keys"


def vault_home(path: Path | str) -> Path | None:
    """The directory holding the key material that covers *path* (itself or an ancestor)."""
    try:
        candidate = Path(path).expanduser()
    except RuntimeError:  # "~name" of no such user: a folder named that way, read as written
        candidate = Path(path)
    candidate = candidate.resolve(strict=False)
    for directory in (candidate, *candidate.parents):
        if (directory / META_FILENAME).is_file():
            return directory
    return None


def _head(path: Path, size: int) -> bytes:
    try:
        with open(path, "rb") as handle:
            return handle.read(size)
    except (FileNotFoundError, IsADirectoryError, NotADirectoryError):
        return b""


def sealed_content(home: Path) -> list[str]:
    """Files of *home* (relative names) that only an encrypted home writes."""
    found = [name for name in _SEALED_MARKERS if _head(home / name, len(ENVELOPE_MAGIC)) == ENVELOPE_MAGIC]
    for name in _DATABASES:
        head = _head(home / name, len(SQLITE_HEADER))
        if head and head != SQLITE_HEADER and len(head) == len(SQLITE_HEADER):
            found.append(name)
    return found


def meta_problem(owner: Path) -> str | None:
    """Why the key material at *owner* cannot be used, or None when it parses as key material."""
    try:
        raw = (owner / META_FILENAME).read_bytes()
    except OSError as exc:
        return f"it cannot be read ({exc.strerror or exc})"
    try:
        meta = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return "it is damaged"
    if not isinstance(meta, dict) or meta.get("version") not in (1, 2) or not meta.get("verifier"):
        return "it is damaged"
    if "migration_pending" in meta:
        return "an earlier build's encryption of this home never finished"
    return None


def home_encryption(home: Path | str) -> HomeEncryption:
    home = Path(home).expanduser()
    owner = vault_home(home)
    if owner is not None:
        return HomeEncryption.LOST_KEYS if meta_problem(owner) else HomeEncryption.ENCRYPTED
    return HomeEncryption.LOST_KEYS if sealed_content(home) else HomeEncryption.PLAIN
