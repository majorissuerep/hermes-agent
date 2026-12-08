"""Which files of a home a conversion seals or opens, and how (encryption-at-rest.md §5).

An encrypted home keeps four kinds of files:

- envelopes: whole-file AES-GCM (``hermes_security.vault``). The files the runtime reads sealed
  (``hermes_security.io.purpose_for``), and every other file that is neither code, a cache nor
  public process metadata (purpose ``state``, as the earlier fork builds sealed them).
- record streams: logs, rescued transcripts and audit lines (``hermes_security.frames``).
- SQLCipher databases: every SQLite file inside the home, since a process that sees an encrypted
  home opens all of them through SQLCipher (``hermes_security.sqlite.guard_stdlib_connect``).
- plain: code and package trees, caches, skills, and process metadata that holds no user content
  (lock records, pids, heartbeats); these stay as they are in either direction.
"""

from __future__ import annotations

import fnmatch
import os
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from hermes_security.detect import ENVELOPE_MAGIC, META_FILENAME, SQLITE_HEADER
from hermes_security.errors import VaultError
from hermes_security.io import purpose_for

JOURNAL = ".hermes-conversion.json"
WORKDIR = ".hermes-conversion"
DB_SUFFIXES = (".db", ".sqlite", ".sqlite3")
DB_SIDECARS = ("-wal", "-shm", "-journal")

# Directories that hold code, packages (``tools``: PM's tool store), caches or skills: never sealed (the earlier fork builds
# skipped the same trees), plus the opt-in checkpoint store (shadow git repositories the runtime
# writes in the clear; see the design doc's known unsealed surfaces).
_PLAIN_DIRS = frozenset({
    "hermes-agent", "installs", "tools", "uv", "venv", ".venv", "node_modules", "__pycache__", ".git", "bin", "lsp",
    "hooks",  # the user's hook scripts: code the runtime runs
    "skills", "optional-skills", "plugins", "pets", "skins", "tui-widgets", "graphify",
    "cache", "image_cache", "audio_cache", "checkpoints",
})
# Files (relative to their own home) the runtime of an encrypted home reads and writes in the
# clear: public process metadata, never what the user wrote or the agent answered.
_PLAIN_FILES = (
    "active_profile", ".skills_prompt_snapshot.json", "models_dev_cache.*", "plugin-update-checks/*",
    "source-checks/*", "logs/update_receipts/*", "logs/gateway-exit-diag.log", "logs/default-plugins.log",
    "channel_directory.json", "log_hash_salt", "gateway.lock", "gateway.pid", "gateway.sock.path",
    "gateway_state.json", "gateway-starts.log", "state/*", "runtime/*", "terminal-sessions/*",
    "spawn-ledger.json", "cron/ticker_*",
)
_LOG_NAME = re.compile(r".+\.log(\.\d+)?")


class ConversionRefused(VaultError):
    """The home cannot be converted as it is; nothing in it was changed."""


@dataclass(frozen=True)
class Item:
    rel: str  # relative to the home that holds the key material
    kind: str  # "envelope" | "frames" | "database"
    purpose: str = ""
    bound: str = ""  # an envelope's AAD path when it is not *rel* (see bound_path)


def bound_path(rel: str) -> str:
    """The path an envelope at *rel* is bound to: its own, except for a byte-for-byte backup of a sealed
    file (``.env.bak-<stamp>``, made by the settings upgrade before it migrates), which keeps the
    original's binding so that copying it back restores the original."""
    path = PurePosixPath(rel)
    original = path.with_name(path.name.split(".bak", 1)[0]) if ".bak" in path.name else path
    if original != path and original.name and purpose_for(original.as_posix()):
        return original.as_posix()
    return rel


def _envelope(rel: str) -> Item:
    bound = bound_path(rel)
    return Item(rel, "envelope", purpose_for(bound) or "state", "" if bound == rel else bound)


def own_relative(rel: str) -> PurePosixPath:
    """*rel* relative to its own Hermes home (a profile below the root follows the root's rules)."""
    parts = PurePosixPath(rel).parts
    return PurePosixPath(*parts[2:]) if len(parts) > 2 and parts[0] == "profiles" else PurePosixPath(rel)


def frame_purpose(rel: str) -> str | None:
    """The record-stream purpose of a home-relative path, or None when it is not a stream."""
    path = own_relative(rel)
    parts = path.parts
    if len(parts) >= 2 and parts[0] == "logs" and _LOG_NAME.fullmatch(path.name):
        return "log"
    if len(parts) == 2 and parts[0] == "sessions" and path.name.endswith(".jsonl"):
        return "transcript"
    if path.as_posix() == "cron/usage_audit.jsonl":
        return "log"
    return None


def stays_plain(rel: str) -> bool:
    own = own_relative(rel).as_posix()
    return any(fnmatch.fnmatch(own, pattern) for pattern in _PLAIN_FILES)


def _head(path: Path) -> bytes:
    with open(path, "rb") as handle:
        return handle.read(len(SQLITE_HEADER))


def is_sidecar(name: str) -> bool:
    return any(name.endswith(suffix + side) for suffix in DB_SUFFIXES for side in DB_SIDECARS)


def walk(home: Path) -> Iterator[tuple[Path, str]]:
    """Every regular file of *home* outside the plain trees (symlinks are never followed)."""
    def failed(exc: OSError) -> None:
        raise ConversionRefused(f"{exc.filename} cannot be read ({exc.strerror}); nothing was changed") from exc

    for root, directories, files in os.walk(home, onerror=failed):
        parent = Path(root)
        directories[:] = sorted(
            name for name in directories
            if name not in _PLAIN_DIRS and not (parent == home and name == WORKDIR) and not (parent / name).is_symlink())
        for name in sorted(files):
            path = parent / name
            if path.is_symlink() or not path.is_file():
                continue
            rel = path.relative_to(home).as_posix()
            if name == META_FILENAME and parent != home:
                raise ConversionRefused(f"{rel} is a separately encrypted home inside this one; convert it on its own first")
            if rel in (META_FILENAME, JOURNAL):
                continue
            yield path, rel


def to_open(home: Path) -> list[Item]:
    """What decrypting *home* must open: every envelope, record stream and SQLCipher database."""
    items = []
    for path, rel in walk(home):
        if is_sidecar(path.name) or path.stat().st_size == 0:
            continue
        head = _head(path)
        if head.startswith(ENVELOPE_MAGIC):
            items.append(_envelope(rel))
        elif path.suffix in DB_SUFFIXES and head != SQLITE_HEADER:
            items.append(Item(rel, "database"))
        elif (purpose := frame_purpose(rel)) and not stays_plain(rel):
            items.append(Item(rel, "frames", purpose))
    return items


def to_seal(home: Path, *, sealed_ok: bool = False) -> list[Item]:
    """What encrypting *home* must seal; refuses content that is already sealed (skips it with
    *sealed_ok*, to list what appeared beside the files a conversion sealed)."""
    items = []
    for path, rel in walk(home):
        if is_sidecar(path.name) or path.stat().st_size == 0:
            continue
        head = _head(path)
        if head == SQLITE_HEADER:
            items.append(Item(rel, "database"))
        elif stays_plain(rel):
            continue
        elif head.startswith(ENVELOPE_MAGIC):
            if sealed_ok:
                continue
            raise ConversionRefused(f"{rel} is already encrypted, but this home has no key material; nothing was changed")
        elif purpose := frame_purpose(rel):
            items.append(Item(rel, "frames", purpose))
        else:
            items.append(_envelope(rel))
    return items
