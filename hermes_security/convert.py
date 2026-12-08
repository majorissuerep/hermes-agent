"""Encrypting or decrypting a whole home in place, so that an interruption leaves it as it was.

Which files change and how is ``hermes_security.inventory``. While a conversion runs:

- ``<home>/.hermes-conversion.json``: the journal (operation, phase, file names; never content). It
  is written before anything else and removed last: its removal is the commit point.
- ``<home>/.hermes-conversion/new/``: the converted files, at their home-relative paths.
- ``<home>/.hermes-conversion/old/``: the rollback copy, hard links of the originals (a copy where
  links cannot be made) plus a sha256 manifest. It exists only while the conversion runs and is
  deleted with the rest of the scratch folder once the converted home is verified and committed, so
  neither direction leaves a copy behind: no plaintext copy of an encrypted home, and no encrypted
  (passphrase-protected) copy of a decrypted one.

Phases: ``prepare`` builds the rollback copy and the converted files and verifies each one (an
envelope or record stream round-trips, a database's schema and rows match); the home is untouched.
``commit`` replaces each file with ``os.replace``: decrypting then removes ``.hermes-vault`` and the
default-package sentinel (``hermes_security.sentinel``) and verifies that nothing sealed is left;
encrypting writes both before the first (the sentinel only in the Hermes root). Ctrl-C, SIGTERM,
SIGHUP or an error roll back in process; a crash leaves the journal, and the next ``hermes`` start
rolls back (:func:`recover`) before it reads anything. Rolling back needs no key: it only moves the
original files back.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import os
import shutil
import signal
import threading
from pathlib import Path

from hermes_security import inventory, sentinel
from hermes_security.detect import META_FILENAME, SQLITE_HEADER, vault_home
from hermes_security.errors import VaultError, VaultIntegrityError
from hermes_security.inventory import JOURNAL, WORKDIR, ConversionRefused, Item

MANIFEST = "manifest.json"
# Envelope purposes the earlier fork builds used besides ``hermes_security.io.KNOWN_PURPOSES``.
_OLD_ENVELOPE_PURPOSES = ("transcript", "update-check", "delegation-manifest:v1")
_INTERRUPTS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


class ConversionBusy(VaultError):
    """Another process is converting this home right now."""


# Durable files ---------------------------------------------------------------------------------

def _fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_durably(path: Path, data: bytes, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), mode)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise
    _fsync_dir(path.parent)


def _fsync_file(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _sha256(path: Path) -> str | None:
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as stream:
            for block in iter(lambda: stream.read(1 << 20), b""):
                digest.update(block)
    except FileNotFoundError:
        return None
    return digest.hexdigest()


def _link_or_copy(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.link(source, target)
    except OSError as exc:
        if exc.errno not in (errno.EXDEV, errno.EPERM, errno.EMLINK, errno.ENOTSUP, errno.EACCES):
            raise
        shutil.copy2(source, target)
        _fsync_file(target)


def _put_back(source: Path, target: Path) -> None:
    """Make *target* the file at *source* again, atomically."""
    temp = target.with_name(f".{target.name}.restore-{os.getpid()}")
    temp.unlink(missing_ok=True)
    _link_or_copy(source, temp)
    os.replace(temp, target)
    _fsync_dir(target.parent)


# Journal and exclusion -------------------------------------------------------------------------

def _write_journal(home: Path, journal: dict) -> None:
    write_durably(home / JOURNAL, json.dumps(journal, sort_keys=True).encode("utf-8"))


def _read_journal(home: Path) -> dict | None:
    try:
        raw = (home / JOURNAL).read_bytes()
    except FileNotFoundError:
        return None
    try:
        journal = json.loads(raw.decode("utf-8"))
        if journal["operation"] in ("encrypt", "decrypt") and journal["phase"] in ("prepare", "commit"):
            return journal
    except (ValueError, KeyError, TypeError):
        pass
    raise VaultIntegrityError(f"The conversion journal {home / JOURNAL} is damaged, so Hermes cannot tell how to "
                              "put the home back; nothing was changed")


@contextlib.contextmanager
def _exclusive(home: Path):
    """Hold the home's conversion lock (a flock on the home directory itself)."""
    import fcntl

    fd = os.open(home, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ConversionBusy(f"Another Hermes process is converting {home} right now") from None
        yield
    finally:
        os.close(fd)


@contextlib.contextmanager
def _interrupts_raise():
    """SIGTERM and SIGHUP raise like Ctrl-C while converting, so every interruption rolls back."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def interrupted(signum, _frame):
        raise KeyboardInterrupt(f"interrupted by signal {signum}")

    previous = {sig: signal.signal(sig, interrupted) for sig in _INTERRUPTS}
    try:
        yield
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


@contextlib.contextmanager
def _interrupts_held():
    """Delay interrupts while rolling back: a second Ctrl-C must not stop a rollback halfway."""
    if threading.current_thread() is not threading.main_thread() or not hasattr(signal, "pthread_sigmask"):
        yield
        return
    previous = signal.pthread_sigmask(signal.SIG_BLOCK, set(_INTERRUPTS))
    try:
        yield
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, previous)


# Rollback ---------------------------------------------------------------------------------------

def _rollback_dir(home: Path) -> Path:
    return home / WORKDIR / "old"


def _roll_back(home: Path, journal: dict) -> None:
    """Put every original file back (commit phase) and remove what the conversion made."""
    rollback = _rollback_dir(home)
    if journal["phase"] == "commit":
        manifest = json.loads((rollback / MANIFEST).read_bytes())["files"]
        for rel, digest in manifest.items():
            if _sha256(home / rel) != digest:
                _put_back(rollback / rel, home / rel)
            for stray in (home / rel).parent.glob(f".{Path(rel).name}.restore-*"):  # an earlier rollback's
                stray.unlink()
        damaged = sorted(rel for rel, digest in manifest.items() if _sha256(home / rel) != digest)
        if damaged:
            raise VaultIntegrityError(f"These files could not be put back: {damaged[:5]}; the copies at {rollback} "
                                      "are kept, restore them by hand")
        if journal["operation"] == "encrypt":  # the key material it wrote, or a write a crash cut short
            for name in _key_material_files(home):
                (home / name).unlink()
            if sentinel.FILENAME not in manifest:  # it was written where no active_profile was
                sentinel.remove(home)
            _fsync_dir(home)
    shutil.rmtree(home / WORKDIR, ignore_errors=True)
    (home / JOURNAL).unlink(missing_ok=True)
    _fsync_dir(home)


def _journal_temps(home: Path) -> list[Path]:
    """Journal writes a crash cut short (``write_durably``'s temp file, names only)."""
    return list(home.glob(f".{JOURNAL}.tmp-*"))


def leftovers(home: Path | str) -> bool:
    """Whether *home* holds anything a conversion leaves only when it was interrupted (two ``stat``
    calls and a short directory scan for a plain home)."""
    home = Path(home)
    return (home / JOURNAL).exists() or (home / WORKDIR).exists() or bool(_journal_temps(home))


def recover(home: Path | str) -> bool:
    """Roll back a conversion that a crash interrupted; True when there was one. Needs no key."""
    home = Path(home)
    if not leftovers(home):
        return False
    with _exclusive(home), _interrupts_held():
        for temp in _journal_temps(home):
            temp.unlink(missing_ok=True)
        journal = _read_journal(home)
        if journal is None:  # the commit point passed; only the scratch files were left
            shutil.rmtree(home / WORKDIR, ignore_errors=True)
            return False
        _roll_back(home, journal)
        return True


# Conversion of single files ---------------------------------------------------------------------

def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def fingerprint(conn) -> str:
    """A digest of a database's schema and every row of its ordinary tables, the same whichever
    driver (stdlib or SQLCipher) reads it."""
    digest = hashlib.sha256()
    for pragma in ("user_version", "application_id"):
        digest.update(repr((pragma, conn.execute(f"PRAGMA {pragma}").fetchone()[0])).encode())
    for row in conn.execute("SELECT type, name, tbl_name, sql FROM sqlite_master WHERE sql IS NOT NULL "
                            "ORDER BY type, name"):
        digest.update(repr(tuple(row)).encode())
    tables = [row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite\\_stat%' ESCAPE '\\' "
        "AND upper(coalesce(sql, '')) NOT LIKE 'CREATE VIRTUAL TABLE%' ORDER BY name")]
    for table in tables:
        count = 0
        for row in conn.execute(f"SELECT * FROM {_quote(table)}"):
            digest.update(repr(tuple(row)).encode("utf-8", "replace"))
            count += 1
        digest.update(f"{table}#{count}".encode())
    return digest.hexdigest()


def _export(source_conn, target: Path, target_key: str, label: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    source_conn.execute(f"ATTACH DATABASE ? AS converted KEY {target_key}", (str(target),))
    source_conn.execute("SELECT sqlcipher_export('converted')")
    for pragma in ("user_version", "application_id"):  # sqlcipher_export leaves these out
        value = int(source_conn.execute(f"PRAGMA main.{pragma}").fetchone()[0])
        source_conn.execute(f"PRAGMA converted.{pragma} = {value}")
    source_conn.execute("DETACH DATABASE converted")
    if not target.is_file():
        raise VaultIntegrityError(f"{label}: the converted database was not written")
    _fsync_file(target)


def _database_to_plain(source: Path, target: Path, key: bytes, label: str) -> None:
    from hermes_security.sqlite import connect_keyed, plain_connect

    conn = connect_keyed(source, key)
    try:
        expected = fingerprint(conn)
        _export(conn, target, "''", label)
    finally:
        conn.close()
    with open(target, "rb") as stream:
        if stream.read(len(SQLITE_HEADER)) != SQLITE_HEADER:
            raise VaultIntegrityError(f"{label}: the decrypted database is not a plain SQLite file")
    check = plain_connect(f"file:{target}?mode=ro", uri=True)
    try:
        if fingerprint(check) != expected:
            raise VaultIntegrityError(f"{label}: the decrypted database does not match the encrypted one")
    finally:
        check.close()


def _database_to_sealed(source: Path, target: Path, key: bytes, label: str) -> None:
    from hermes_security.sqlite import connect_keyed, driver, plain_connect

    check = plain_connect(f"file:{source}?mode=ro", uri=True)
    try:
        expected = fingerprint(check)
    finally:
        check.close()
    conn = driver().connect(str(source))
    try:
        _export(conn, target, f"\"x'{key.hex()}'\"", label)
    finally:
        conn.close()
    with open(target, "rb") as stream:
        if stream.read(len(SQLITE_HEADER)) == SQLITE_HEADER:
            raise VaultIntegrityError(f"{label}: the encrypted database is still plain SQLite")
    sealed = connect_keyed(target, key)
    try:
        if fingerprint(sealed) != expected:
            raise VaultIntegrityError(f"{label}: the encrypted database does not match the plain one")
    finally:
        sealed.close()


def _frame_purposes(item: Item) -> tuple[str, ...]:
    return (item.purpose, *(p for p in ("log", "transcript") if p != item.purpose), f"artifact-terminal:v1:{item.rel}")


def _open_stream(vault, raw: bytes, item: Item) -> bytes:
    from hermes_security.frames import decode_stream

    for purpose in _frame_purposes(item):
        try:
            records = list(decode_stream(raw, vault=vault, purpose=purpose, where=item.rel))
        except VaultIntegrityError:
            continue
        if item.rel.endswith(".jsonl"):  # the earlier fork builds sealed each line without its newline
            records = [r if r.endswith(b"\n") else r + b"\n" for r in records]
        return b"".join(records)
    raise ConversionRefused(f"{item.rel} is neither a sealed record stream of this home nor sealed whole; move it "
                            "out of the home and try again")


def _open_envelope(vault, raw: bytes, item: Item) -> bytes:
    from hermes_security.io import KNOWN_PURPOSES

    purposes = (item.purpose, *(p for p in (*KNOWN_PURPOSES, *_OLD_ENVELOPE_PURPOSES) if p != item.purpose))
    for relpath in dict.fromkeys((item.bound or item.rel, item.rel)):
        try:
            return vault.open(raw, purposes=purposes, relpath=relpath)
        except VaultIntegrityError:
            continue
    raise ConversionRefused(f"{item.rel} cannot be decrypted with this home's key: it is damaged or was sealed "
                            "for another file; move it out of the home and try again")


def _open_item(home: Path, vault, item: Item, staged: Path) -> None:
    from hermes_security.sqlite import database_key

    source = home / item.rel
    if item.kind == "database":
        _database_to_plain(source, staged, database_key(vault, item.rel), item.rel)
        return
    raw = source.read_bytes()
    if item.kind == "envelope":
        plain = _open_envelope(vault, raw, item)
    else:
        plain = _open_stream(vault, raw, item)
    write_durably(staged, plain, source.stat().st_mode & 0o777)


def _seal_item(home: Path, vault, item: Item, staged: Path) -> None:
    from hermes_security.frames import decode_stream, encode_frame
    from hermes_security.sqlite import database_key

    source = home / item.rel
    if item.kind == "database":
        _database_to_sealed(source, staged, database_key(vault, item.rel), item.rel)
        return
    plain = source.read_bytes()
    if item.kind == "envelope":
        sealed = vault.seal(plain, purpose=item.purpose, relpath=item.bound or item.rel)
        back = vault.open(sealed, purposes=(item.purpose,), relpath=item.bound or item.rel)
    else:
        sealed = b"".join(encode_frame(vault, record, purpose=item.purpose) for record in plain.splitlines(keepends=True))
        back = b"".join(decode_stream(sealed, vault=vault, purpose=item.purpose, where=item.rel))
    if back != plain:
        raise VaultIntegrityError(f"{item.rel}: the sealed copy does not open to the original")
    write_durably(staged, sealed, 0o600)


# Whole-home conversion -------------------------------------------------------------------------

def _quiesce_databases(home: Path, items: list[Item], connect) -> None:
    """Fold every database's write-ahead log into it, so each database is one self-contained file."""
    for item in items:
        if item.kind != "database":
            continue
        path = home / item.rel
        conn = connect(path)
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
        finally:
            conn.close()
        for side in inventory.DB_SIDECARS:
            sidecar = path.with_name(path.name + side)
            if not sidecar.exists():
                continue
            if side != "-shm" and sidecar.stat().st_size:
                raise ConversionRefused(f"{item.rel} is still being written ({sidecar.name}); close every Hermes "
                                        "session and try again")
            sidecar.unlink()


def _make_rollback_copy(home: Path, rollback: Path, rels: list[str]) -> None:
    rollback.mkdir(parents=True, mode=0o700)
    manifest = {}
    for rel in rels:
        _link_or_copy(home / rel, rollback / rel)
        manifest[rel] = _sha256(rollback / rel)
    for directory in {(rollback / rel).parent for rel in rels}:
        _fsync_dir(directory)
    write_durably(rollback / MANIFEST, json.dumps({"home": str(home), "files": manifest}, sort_keys=True).encode())


def _replace_all(home: Path, rollback: Path, items: list[Item]) -> None:
    manifest = json.loads((rollback / MANIFEST).read_bytes())["files"]
    staged = home / WORKDIR / "new"
    for item in items:
        if _sha256(home / item.rel) != manifest[item.rel]:
            raise ConversionRefused(f"{item.rel} changed while the home was being converted; close every Hermes "
                                    "session and try again")
        os.replace(staged / item.rel, home / item.rel)
    for directory in {(home / item.rel).parent for item in items}:
        _fsync_dir(directory)


def _nothing_appeared(home: Path, found: list[Item], converted: list[Item]) -> None:
    """Refuse (and so roll back) when another process added a file the conversion would have changed."""
    appeared = sorted({item.rel for item in found} - {item.rel for item in converted})
    if appeared:
        raise ConversionRefused(f"{', '.join(appeared[:5])} appeared while the home was being converted; close "
                                "every Hermes process and try again")


def _key_material_files(home: Path) -> list[str]:
    """``.hermes-vault`` and what an interrupted write of it left (``vault.write_meta``'s temp files):
    a passphrase-wrapped key each."""
    found = [*home.glob(META_FILENAME), *home.glob(f".{META_FILENAME}.*")]
    return sorted(path.name for path in found if path.is_file() and not path.is_symlink())


def _locks(home: Path) -> list[str]:
    """What only an encrypted home holds besides its sealed files: the key material and the sentinel
    that keeps the default package out."""
    return [*_key_material_files(home), *([sentinel.FILENAME] if sentinel.present(home) else [])]


def _verify_decrypted(home: Path, converted: list[Item]) -> None:
    """Refuse (and so roll back) unless the committed home holds nothing sealed, no key material and no
    sentinel: every envelope and encrypted database is gone (a record stream cannot be told from a plain
    log by its first bytes, so those must be the ones just converted)."""
    found = inventory.to_open(home)
    left = [*sorted(item.rel for item in found if item.kind != "frames"), *_locks(home)]
    if left:
        raise ConversionRefused(f"{', '.join(left[:5])} is still encrypted after decrypting; close every "
                                "Hermes process and try again")
    _nothing_appeared(home, found, converted)


def _converting(home: Path, journal: dict, steps) -> None:
    """Run *steps* (prepare, then commit) under the journal; any failure or interrupt rolls back."""
    try:
        _write_journal(home, journal)
        for phase, step in steps:
            if phase != journal["phase"]:
                journal = {**journal, "phase": phase}
                _write_journal(home, journal)
            step()
    except BaseException:
        with _interrupts_held():
            if (home / JOURNAL).exists():
                _roll_back(home, journal)
            else:
                shutil.rmtree(home / WORKDIR, ignore_errors=True)
        raise
    (home / JOURNAL).unlink()
    _fsync_dir(home)
    shutil.rmtree(home / WORKDIR, ignore_errors=True)


def _no_leftovers(home: Path) -> None:
    if (home / JOURNAL).exists():
        raise ConversionRefused(f"An earlier conversion of {home} was interrupted; start Hermes once to put it back first")
    shutil.rmtree(home / WORKDIR, ignore_errors=True)


def decrypt(vault) -> None:
    """Decrypt the unlocked home of *vault* in place. No encrypted copy is kept: the rollback copy
    lives only while the conversion runs, and afterwards neither the home nor its parent holds
    anything sealed or passphrase-protected."""
    from hermes_security.sqlite import connect
    from hermes_security.vault import forget

    home = vault.home
    with _exclusive(home), _interrupts_raise():
        _no_leftovers(home)
        items = inventory.to_open(home)
        _quiesce_databases(home, items, connect)
        rollback, staged = _rollback_dir(home), home / WORKDIR / "new"
        rels = [item.rel for item in items]
        locks = _locks(home)

        def stage() -> None:
            _make_rollback_copy(home, rollback, [*rels, *locks])
            for item in items:
                _open_item(home, vault, item, staged / item.rel)

        def commit() -> None:
            _replace_all(home, rollback, items)
            for name in locks:
                (home / name).unlink()
            _fsync_dir(home)
            _verify_decrypted(home, items)

        journal = {"operation": "decrypt", "phase": "prepare", "files": rels}
        _converting(home, journal, (("prepare", stage), ("commit", commit)))
    forget(home)


def encrypt(home: Path | str, meta: dict, key: bytes):
    """Encrypt the plain home at *home* in place with fresh key material (``vault.new_key_material``);
    returns its unlocked vault."""
    from hermes_security.sqlite import plain_connect
    from hermes_security.vault import Vault, adopt_new_home, forget

    home = Path(home).expanduser().resolve()
    if vault_home(home) is not None:
        raise ConversionRefused(f"{home} is already encrypted")
    with _exclusive(home), _interrupts_raise():
        _no_leftovers(home)
        items = inventory.to_seal(home)
        _quiesce_databases(home, items, plain_connect)
        vault = Vault(home, key)
        rollback, staged = _rollback_dir(home), home / WORKDIR / "new"
        rels = [item.rel for item in items]
        guarded = sentinel.is_root(home)
        sticky = [sentinel.FILENAME] if guarded and (home / sentinel.FILENAME).is_file() else []

        def stage() -> None:
            _make_rollback_copy(home, rollback, [*rels, *sticky])
            for item in items:
                _seal_item(home, vault, item, staged / item.rel)

        def commit() -> None:
            adopt_new_home(home, meta, key)
            if guarded:
                replaced.append(sentinel.install(home))
            _replace_all(home, rollback, items)
            _nothing_appeared(home, inventory.to_seal(home, sealed_ok=True), items)

        journal = {"operation": "encrypt", "phase": "prepare", "files": rels}
        replaced: list[str | None] = []
        try:
            _converting(home, journal, (("prepare", stage), ("commit", commit)))
        except BaseException:
            forget(home)
            raise
    sentinel.tell_replaced(next(iter(replaced), None))
    from hermes_security.vault import require_unlocked

    return require_unlocked(home)
