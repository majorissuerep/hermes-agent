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

from io import BytesIO, StringIO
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
        if name in ("SOUL.md", "processes.json"):  # the persona; running background commands
            return "state"
        return None
    top = parts[0]
    if top in ("logs", "sessions") and len(parts) == 2 and name.startswith("request_dump_"):
        return "state"  # a failed request's full body, conversation included
    if parts[:2] == ("logs", "process-results") and len(parts) == 3:
        return "state"  # a finished background process: its command and output
    if top == "memories" and len(parts) == 2 and not name.endswith(".lock"):
        return "memory"  # MEMORY.md, USER.md and their drift snapshots (MEMORY.md.bak.<ts>)
    if top == "backups" and parts[1] == "config":
        return "config"
    if top == "cron" and (name == "jobs.json" or parts[1] == "output"):
        return "state"
    if top == "gateway" and len(parts) == 2 and name in ("restart_loop.json", "lifecycle_notice_loop.json"):
        return "state"  # restart timing (gateway/restart_loop_guard.py reads and writes them through this seam)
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


# Readers below keep the exact primitive a plain home used before (``Path.read_text``, ``open``...),
# so a plain home's reads, errors and test seams are unchanged; only a sealed file takes the
# decrypting path.

def read_bytes(path: Path | str) -> bytes:
    """``Path.read_bytes``, decrypting a sealed file (raises ``FileNotFoundError`` likewise)."""
    if sealed_purpose(path) is None:
        return Path(path).read_bytes()
    with open(path, "rb") as handle:
        raw = handle.read()
    return open_sealed(path, raw)


def read_text(path: Path | str, encoding: str = "utf-8", errors: str | None = None) -> str:
    """``Path.read_text``, decrypting a sealed file."""
    if sealed_purpose(path) is None:
        return Path(path).read_text(encoding=encoding, errors=errors)
    return read_bytes(path).decode(encoding, errors or "strict")


def open_text(path: Path | str, encoding: str = "utf-8", errors: str | None = None, *, opener=open):
    """``opener(path, encoding=...)`` for reading; a sealed file is decrypted into memory. Callers pass
    their own module's ``open`` so a plain home keeps the exact seam it had."""
    if sealed_purpose(path) is None:
        return opener(path, encoding=encoding, errors=errors)
    return StringIO(read_text(path, encoding, errors), newline=None)


def open_binary(path: Path | str, *, opener=open):
    """``opener(path, "rb")``; a sealed file is decrypted into memory (see :func:`open_text`)."""
    if sealed_purpose(path) is None:
        return opener(path, "rb")
    return BytesIO(read_bytes(path))


def write_text(path: Path | str, text: str, encoding: str = "utf-8") -> None:
    """``Path.write_text`` (not atomic, like it), sealing a sealed file."""
    seal = sealer(path)
    if seal is None:
        Path(path).write_text(text, encoding=encoding)
    else:
        Path(path).write_bytes(seal(text.encode(encoding)))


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


def sealed_bytes(path: Path | str, data: bytes) -> bytes:
    """*data* as a writer must put it at *path*: sealed when the file is sealed, else unchanged."""
    seal = sealer(path)
    return data if seal is None else seal(data)



def open_record_stream(path: Path | str, *, purpose: str):
    """An append stream of sealed records at *path* in an encrypted home (``hermes_security.frames``),
    or None for a plain home. Raises ``VaultLockedError`` when this process cannot unlock it."""
    if vault_home(Path(path).parent) is None:
        return None
    from hermes_security.frames import FrameStream
    from hermes_security.vault import require_unlocked

    return FrameStream(path, vault=require_unlocked(path), purpose=purpose)


def open_log_stream(path: Path | str):
    """The stream a log handler writes *path* through: sealed records in an encrypted home (dropped
    while this process cannot unlock it), or None for a plain home, whose logs stay plain text."""
    from hermes_security.errors import VaultLockedError

    try:
        return open_record_stream(path, purpose="log")
    except VaultLockedError:
        from hermes_security.frames import DiscardStream

        return DiscardStream()
