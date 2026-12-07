"""SQLCipher connections for the databases of an encrypted home (ported from fork build 395a0c5af1).

Each database's key is ``derive("sqlcipher:<path relative to the home>")``, so one database's key
cannot open another's file. The key is applied and checked with a schema read at connect time:
a wrong key fails here, never later as "corruption". SQLite temporaries (temp tables, sorter
spill, VACUUM's scratch database) are kept in memory, never in plaintext temp files.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from hermes_security.errors import VaultError

_PURPOSE = "sqlcipher"
_MEMORY_TEMPORARIES = "SELECT temp_store = 2 AND NOT sqlite_compileoption_used('TEMP_STORE=0') FROM pragma_temp_store"
_DRIVER: Any = None


class SQLCipherUnavailableError(VaultError):
    """This runtime has no SQLCipher; an encrypted home's databases cannot be opened."""


def _rebase_exceptions(driver: Any) -> None:
    """Make sqlcipher3's errors catchable as stdlib ``sqlite3`` errors.

    The state layer catches ``sqlite3.OperationalError`` / ``DatabaseError`` in many places;
    sqlcipher3 raises a parallel hierarchy with the same layout, so its classes take the stdlib
    ones as bases and every existing ``except`` keeps working."""
    for name in ("InterfaceError", "DatabaseError", "DataError", "OperationalError", "IntegrityError",
                 "InternalError", "ProgrammingError", "NotSupportedError"):
        ours, std = getattr(driver, name, None), getattr(sqlite3, name, None)
        if ours is not None and std is not None and not issubclass(ours, std):
            ours.__bases__ = (std,)


def driver() -> Any:
    """The sqlcipher3 DB-API module, proven to be a real SQLCipher build."""
    global _DRIVER
    if _DRIVER is not None:
        return _DRIVER
    try:
        from sqlcipher3 import dbapi2 as sqlcipher
    except ImportError as exc:
        raise SQLCipherUnavailableError(
            "This Hermes install has no SQLCipher, which an encrypted home needs; run `hermes pm repair`") from exc
    probe = sqlcipher.connect(":memory:")
    try:
        if not probe.execute("PRAGMA cipher_version").fetchone():
            raise SQLCipherUnavailableError("The bundled SQLite does not provide SQLCipher")
    finally:
        probe.close()
    _rebase_exceptions(sqlcipher)
    _DRIVER = sqlcipher
    return sqlcipher


def database_path(db_path: Path | str) -> Path:
    """The filesystem path of *db_path*, which may be a ``file:`` URI."""
    text = str(db_path)
    if text.startswith("file:"):
        from urllib.parse import urlsplit
        from urllib.request import url2pathname

        text = url2pathname(urlsplit(text).path)
    return Path(text).expanduser()


def is_encrypted_database(db_path: Path | str) -> bool:
    """Whether *db_path* belongs to an encrypted home (and so must be SQLCipher)."""
    from hermes_security.detect import vault_home

    text = str(db_path)
    if text in ("", ":memory:") or (text.startswith("file:") and "mode=memory" in text):
        return False
    return vault_home(database_path(db_path).parent) is not None


def connect(db_path: Path | str, **kwargs: Any):
    """Open (creating if needed) the SQLCipher database at *db_path* with its home's key."""
    from hermes_security.vault import require_unlocked

    target = database_path(db_path)
    vault = require_unlocked(target.parent)
    key = vault.derive_key(f"{_PURPOSE}:{vault.relpath(target)}")
    sqlcipher = driver()
    factory = kwargs.get("factory")
    if factory is None or not issubclass(factory, sqlcipher.Connection):
        kwargs["factory"] = sqlcipher.Connection
    conn = sqlcipher.connect(str(db_path) if kwargs.get("uri") else str(target), **kwargs)
    try:
        conn.execute(f"PRAGMA key = \"x'{key.hex()}'\"")
        conn.execute("SELECT count(*) FROM sqlite_master")  # a wrong key fails now
        conn.execute("PRAGMA temp_store = MEMORY")
        if conn.execute(_MEMORY_TEMPORARIES).fetchone() != (1,):
            raise SQLCipherUnavailableError(
                "This SQLCipher build cannot keep SQLite temporaries in memory; refusing to spill "
                "encrypted state into plaintext temp files")
    except BaseException:
        conn.close()
        raise
    return conn


def connection_class():
    return driver().Connection


def row_class():
    return driver().Row


def library_version_info(connection) -> tuple[int, ...]:
    """The SQLite version behind *connection*: SQLCipher links its own SQLite library."""
    if _DRIVER is not None and isinstance(connection, _DRIVER.Connection):
        return _DRIVER.sqlite_version_info
    return sqlite3.sqlite_version_info
