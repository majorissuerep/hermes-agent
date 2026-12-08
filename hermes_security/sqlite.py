"""SQLCipher connections for the databases of an encrypted home (ported from fork build 395a0c5af1).

Each database's key is ``derive("sqlcipher:<path relative to the home>")``, so one database's key
cannot open another's file. The key is applied and checked with a schema read at connect time:
a wrong key fails here, never later as "corruption". SQLite temporaries (temp tables, sorter
spill, VACUUM's scratch database) are kept in memory, never in plaintext temp files.
"""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from typing import Any

from hermes_security.errors import VaultError

_PURPOSE = "sqlcipher"
_MEMORY_TEMPORARIES = "SELECT temp_store = 2 AND NOT sqlite_compileoption_used('TEMP_STORE=0') FROM pragma_temp_store"
_DRIVER: Any = None
_CONNECTION: Any = None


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


def _connection_class(sqlcipher: Any) -> Any:
    """sqlcipher3's ``Connection`` that also accepts ``sqlite3.Row`` as its row factory.

    The state layer sets ``conn.row_factory = sqlite3.Row`` everywhere; the stdlib Row only
    accepts stdlib cursors, so it is swapped for sqlcipher3's own (same mapping interface)."""
    base = sqlcipher.Connection

    class EncryptedConnection(base):
        @property
        def row_factory(self):
            return base.row_factory.__get__(self)

        @row_factory.setter
        def row_factory(self, value):
            base.row_factory.__set__(self, sqlcipher.Row if value is sqlite3.Row else value)

    return EncryptedConnection


def driver() -> Any:
    """The sqlcipher3 DB-API module, proven to be a real SQLCipher build."""
    global _DRIVER, _CONNECTION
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
    _CONNECTION = _connection_class(sqlcipher)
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


def connect(db_path: Path | str, *args: Any, **kwargs: Any):
    """Open (creating if needed) the SQLCipher database at *db_path* with its home's key; the other
    arguments are ``sqlite3.connect``'s."""
    from hermes_security.vault import require_unlocked

    target = database_path(db_path)
    vault = require_unlocked(target.parent)
    key = database_key(vault, vault.relpath(target))
    sqlcipher = driver()
    factory = kwargs.get("factory")
    if factory is None or not issubclass(factory, sqlcipher.Connection):
        kwargs["factory"] = _CONNECTION
    return _keyed(sqlcipher.connect(str(db_path) if kwargs.get("uri") else str(target), *args, **kwargs), key)


def _keyed(conn, key: bytes):
    """*conn* with *key* applied and proven, and its temporaries kept in memory."""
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


def database_key(vault, rel: str) -> bytes:
    """The key of the database at *rel* (relative to the vault's home)."""
    return vault.derive_key(f"{_PURPOSE}:{rel}")


def connect_keyed(path: Path | str, key: bytes):
    """A SQLCipher connection to *path* under an explicit *key* (a conversion's staged copy, which
    lives outside the path its key is derived from)."""
    return _keyed(driver().connect(str(path), factory=connection_class()), key)


def plain_connect(path: Path | str, *args: Any, **kwargs: Any) -> sqlite3.Connection:
    """The stdlib ``sqlite3.connect``, even once :func:`guard_stdlib_connect` is installed: a conversion
    reads a plain database, or writes the plain copy of an encrypted one, on purpose."""
    return (_STDLIB_CONNECT or sqlite3.connect)(str(path), *args, **kwargs)


def connection_class():
    """The connection class an encrypted database opens with (factories must derive from it)."""
    driver()
    return _CONNECTION


def row_class():
    return driver().Row


def is_encrypted_connection(connection) -> bool:
    return _DRIVER is not None and isinstance(connection, _DRIVER.Connection)


def library_version_info(connection) -> tuple[int, ...]:
    """The SQLite version behind *connection*: SQLCipher links its own SQLite library."""
    if _DRIVER is not None and isinstance(connection, _DRIVER.Connection):
        return _DRIVER.sqlite_version_info
    return sqlite3.sqlite_version_info


_STDLIB_CONNECT: Any = None


def guard_stdlib_connect() -> None:
    """Route every ``sqlite3.connect`` of a database inside an encrypted home to :func:`connect`.

    Installed once the startup gate has unlocked an encrypted home. The state layer, cron, projects,
    kanban and plugins open their databases with ``sqlite3.connect`` in many places; the guard keeps
    every one of them from creating a plaintext database beside the encrypted ones. Databases outside
    the encrypted home (a user's own files, ``:memory:``) are opened exactly as before."""
    global _STDLIB_CONNECT
    if _STDLIB_CONNECT is not None:
        return
    stdlib_connect = _STDLIB_CONNECT = sqlite3.connect

    def guarded_connect(database, *args, **kwargs):
        if isinstance(database, (str, os.PathLike)) and is_encrypted_database(database):
            return connect(database, *args, **kwargs)
        return stdlib_connect(database, *args, **kwargs)

    # Every caller resolves sqlite3.connect at call time. The guard forwards sqlite3.connect's own
    # arguments, which its overloads cannot express for a wrapper.
    sqlite3.connect = guarded_connect  # ty: ignore[invalid-assignment]
