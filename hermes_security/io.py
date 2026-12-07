"""Which files of an encrypted home are sealed, and reading and sealing them.

In a plain home every function here is a pass-through: reads return the bytes on disk and
:func:`sealer` returns None, so writers write exactly what they did before.

In an encrypted home the files that hold the user's settings, secrets, credentials, memories,
persona and scheduled jobs are whole-file envelopes (``hermes_security.vault``). Logs and
transcripts are frame streams (``hermes_security.frames``) and databases are SQLCipher
(``hermes_security.sqlite``). Code, caches and skills stay plain, as in the earlier fork builds.

Fail closed: a sealed file that is plaintext on disk raises :class:`PlaintextStateError`, and a
write into an encrypted home this process cannot unlock raises :class:`VaultLockedError`; nothing
falls back to plaintext or to an empty file.
"""

from __future__ import annotations

from pathlib import Path, PurePosixPath
from typing import Callable

from hermes_security.detect import ENVELOPE_MAGIC, vault_home
from hermes_security.errors import PlaintextStateError

# Purposes the earlier fork builds sealed files with. A reader tries the file's own purpose first,
# then these: their migration labelled some runtime files differently from their writers, and
# AES-GCM authentication makes a wrong guess fail safely.
KNOWN_PURPOSES = ("config", "env", "auth", "memory", "state", "sessions-index", "runtime-status")


def _home_relative(rel: PurePosixPath) -> PurePosixPath:
    """*rel* relative to its own Hermes home: a profile below an encrypted root has the root's
    key material, and its files follow the same rules as the root's."""
    parts = rel.parts
    if len(parts) > 2 and parts[0] == "profiles":
        return PurePosixPath(*parts[2:])
    return rel


def purpose_for(rel: str) -> str | None:
    """The envelope purpose of a home-relative path, or None when the file stays plain."""
    path = _home_relative(PurePosixPath(rel))
    parts, name = path.parts, path.name
    if not parts:
        return None
    if len(parts) == 1:
        if name == "config.yaml":
            return "config"
        if name == ".env" or name.endswith(".env"):
            return "env"
        if name == "auth.json":
            return "auth"
        if name == "SOUL.md":
            return "state"
        return None
    top = parts[0]
    if top == "memories" and len(parts) == 2 and name.endswith(".md"):
        return "memory"
    if top == "backups" and parts[1] == "config":
        return "config"
    if top == "cron" and (name == "jobs.json" or parts[1] == "output"):
        return "state"
    return None


def _relpath(home: Path, path: Path) -> str:
    return path.expanduser().resolve(strict=False).relative_to(home).as_posix()


def sealed_purpose(path: Path | str) -> tuple[Path, str, str] | None:
    """``(vault home, relpath, purpose)`` when *path* is a sealed file of an encrypted home."""
    path = Path(path)
    owner = vault_home(path.parent)
    if owner is None:
        return None
    try:
        rel = _relpath(owner, path)
    except ValueError:
        return None
    purpose = purpose_for(rel)
    return None if purpose is None else (owner, rel, purpose)


def open_sealed(path: Path | str, raw: bytes) -> bytes:
    """The plaintext of *raw*, the bytes read from *path* (unchanged for a file that stays plain)."""
    sealed = sealed_purpose(path)
    if sealed is None:
        return raw
    owner, rel, purpose = sealed
    if not raw.startswith(ENVELOPE_MAGIC):
        if not raw:
            return raw  # a just-created empty file holds nothing to protect
        raise PlaintextStateError(f"{path} is plaintext inside the encrypted home {owner}; refusing to read it")
    from hermes_security.vault import require_unlocked

    purposes = (purpose, *(p for p in KNOWN_PURPOSES if p != purpose))
    return require_unlocked(owner).open(raw, purposes=purposes, relpath=rel)


def read_bytes(path: Path | str) -> bytes:
    """Like ``Path.read_bytes``, decrypting a sealed file (raises ``FileNotFoundError`` likewise)."""
    with open(path, "rb") as handle:
        raw = handle.read()
    return open_sealed(path, raw)


def read_text(path: Path | str, encoding: str = "utf-8") -> str:
    return read_bytes(path).decode(encoding)


def sealer(path: Path | str) -> Callable[[bytes], bytes] | None:
    """For a writer about to replace *path*: a function that seals its bytes, or None (stays plain).

    Raises ``VaultLockedError`` when *path* is sealed but this process cannot unlock its home."""
    sealed = sealed_purpose(path)
    if sealed is None:
        return None
    owner, rel, purpose = sealed
    from hermes_security.vault import require_unlocked

    vault = require_unlocked(owner)
    return lambda plaintext: vault.seal(plaintext, purpose=purpose, relpath=rel)
