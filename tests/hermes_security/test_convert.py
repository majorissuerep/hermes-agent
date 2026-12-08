"""Encrypting and decrypting a home in place survives every interruption (encryption-at-rest.md §5).

A fault is injected at each ``os.replace`` the conversion makes (journal writes, staged files, each
committed file) and after its commit point. An interrupt (Ctrl-C) rolls back in process; a crash
(the process dies) is rolled back by the next start (``convert.recover``, which the startup gate
runs). Either way the home must be byte-for-byte what it was, open with its passphrase (when it
was encrypted) and hold its data; no converted copy or plaintext rollback copy may stay behind. A
finished decryption keeps no encrypted copy either: nothing sealed or passphrase-protected remains.

Every home here is the Hermes root (``HERMES_HOME``), so each conversion also writes or removes the
sentinel that keeps the default package out (``hermes_security.sentinel``) at its boundaries.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from hermes_security import convert, io, sentinel, vault
from hermes_security.detect import ENVELOPE_MAGIC, SQLITE_HEADER
from hermes_security.inventory import JOURNAL, WORKDIR

PASSPHRASE = "correct horse"
SECRET = "the launch moves to March"
REPO = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _home_is_the_root(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "user" / ".hermes"))


@contextlib.contextmanager
def _patched(target, name: str, value):
    """*value* in place of ``target.name`` for a block (``monkeypatch.undo()`` would also drop HERMES_HOME)."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(target, name, value)
        yield


def _plain_home(root: Path) -> Path:
    home = root / ".hermes"
    (home / "memories").mkdir(parents=True)
    (home / "logs").mkdir()
    (home / "sessions").mkdir()
    (home / "cron").mkdir()
    (home / "skills" / "notes").mkdir(parents=True)
    (home / "config.yaml").write_text("model:\n  default: fake-model\n", encoding="utf-8")
    (home / ".env").write_text("OPENAI_API_KEY=sk-test-secret\n", encoding="utf-8")
    (home / ".env.bak-20261208T010203Z").write_text("OPENAI_API_KEY=sk-older-secret\n", encoding="utf-8")
    (home / "memories" / "MEMORY.md").write_text(f"User said {SECRET}\n", encoding="utf-8")
    (home / "logs" / "agent.log").write_text(f"2026-12-08 INFO one\n2026-12-08 INFO {SECRET}\n", encoding="utf-8")
    (home / "sessions" / "rescued.jsonl").write_text(json.dumps({"content": SECRET}) + "\n", encoding="utf-8")
    (home / "cron" / "jobs.json").write_text(json.dumps({"jobs": [{"prompt": SECRET}]}), encoding="utf-8")
    (home / ".hermes_history").write_text(f"+{SECRET}\n", encoding="utf-8")
    (home / "skills" / "notes" / "SKILL.md").write_text("# notes\n", encoding="utf-8")
    (home / "gateway_state.json").write_text('{"state": "stopped"}', encoding="utf-8")
    db = sqlite3.connect(home / "state.db")
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, content TEXT)")
    db.execute("CREATE VIRTUAL TABLE messages_fts USING fts5(content, tokenize='trigram')")
    db.executemany("INSERT INTO messages (content) VALUES (?)", [(SECRET,), ("second",)])
    db.execute("INSERT INTO messages_fts (content) SELECT content FROM messages")
    db.execute("PRAGMA user_version = 35")
    db.commit()
    db.close()
    return home


def _files(home: Path) -> dict[str, bytes]:
    return {p.relative_to(home).as_posix(): p.read_bytes() for p in sorted(home.rglob("*")) if p.is_file()}


def _no_scratch_left(home: Path) -> None:
    assert not (home / JOURNAL).exists() and not (home / WORKDIR).exists()


def _nothing_encrypted_left(home: Path) -> None:
    """Neither the home nor its parent holds key material, an envelope, a record stream or a SQLCipher
    database (the plain home's logs and transcripts are compared byte for byte by the callers)."""
    beside = sorted(p.name for p in home.parent.iterdir() if p.name != home.name)
    assert not beside, f"the decryption left {beside} beside the home"
    assert not (home / sentinel.FILENAME).exists(), "the default package is still kept out of the plain home"
    for path in home.rglob("*"):
        rel = path.relative_to(home).as_posix()
        assert "hermes-vault" not in path.name, f"key material remains: {rel}"
        if not path.is_file() or not path.stat().st_size:
            continue
        head = path.read_bytes()[:len(SQLITE_HEADER)]
        assert not head.startswith(ENVELOPE_MAGIC), f"{rel} is still sealed"
        if path.suffix == ".db":
            assert head == SQLITE_HEADER, f"{rel} is still an encrypted database"


def _encrypted(home: Path) -> Path:
    meta, key = vault.new_key_material(PASSPHRASE)
    convert.encrypt(home, meta, key)
    vault.forget_all()
    return home


def _rows(conn) -> list:
    return conn.execute("SELECT content FROM messages ORDER BY id").fetchall()


def _assert_encrypted_home_holds_its_data(home: Path) -> None:
    from hermes_security import sqlite as encrypted

    vault.forget_all()
    vault.unlock(home, PASSPHRASE)
    assert SECRET in io.read_text(home / "memories" / "MEMORY.md")
    assert io.read_text(home / "config.yaml").startswith("model:")
    conn = encrypted.connect(home / "state.db")
    try:
        assert [tuple(r) for r in _rows(conn)] == [(SECRET,), ("second",)]
        assert conn.execute("SELECT count(*) FROM messages_fts WHERE messages_fts MATCH 'launch'").fetchone()[0] == 1
    finally:
        conn.close()
    vault.forget_all()


def _fault_points(home: Path, run) -> int:
    """How many ``os.replace`` calls a clean conversion of a copy of *home* makes."""
    probe = home.parent.parent / "probe"
    shutil.copytree(home.parent, probe)
    calls = []
    real = os.replace

    def counting(*args, **kwargs):
        calls.append(args)
        return real(*args, **kwargs)

    os.replace = counting
    root = os.environ["HERMES_HOME"]
    os.environ["HERMES_HOME"] = str(probe / home.name)  # the probe converts the root as the home would
    try:
        run(probe / home.name)
    finally:
        os.environ["HERMES_HOME"] = root
        os.replace = real
        vault.forget_all()
        shutil.rmtree(probe)
    return len(calls)


def _interrupted_at(k: int):
    real, calls = os.replace, [0]

    def interrupting(*args, **kwargs):
        calls[0] += 1
        if calls[0] == k + 1:
            raise KeyboardInterrupt
        return real(*args, **kwargs)

    return _patched(os, "replace", interrupting)


@pytest.mark.platforms("linux", "macos")
def test_encrypting_seals_every_file_with_content_and_round_trips(tmp_path):
    home = _plain_home(tmp_path / "user")
    before = _files(home)
    _encrypted(home)
    _no_scratch_left(home)
    after = _files(home)
    assert not [rel for rel, data in after.items() if SECRET.encode() in data]
    for rel in ("config.yaml", ".env", "memories/MEMORY.md", "cron/jobs.json", ".hermes_history"):
        assert after[rel].startswith(ENVELOPE_MAGIC), rel
    assert sentinel.present(home), "the default package is not kept out of the encrypted root"
    assert not after["state.db"].startswith(SQLITE_HEADER)
    assert after["skills/notes/SKILL.md"] == before["skills/notes/SKILL.md"]
    assert after["gateway_state.json"] == before["gateway_state.json"]
    _assert_encrypted_home_holds_its_data(home)
    # A settings-upgrade backup stays a byte copy of its original: copied back, it is a readable .env.
    vault.unlock(home, PASSPHRASE)
    shutil.copy2(home / ".env.bak-20261208T010203Z", home / ".env")
    assert io.read_text(home / ".env") == "OPENAI_API_KEY=sk-older-secret\n"
    shutil.copy2(home / ".env.bak-20261208T010203Z", home / ".env.bak-20261208T010203Z.1")  # as the upgrade copies
    (home / ".env").write_bytes(after[".env"])
    vault.forget_all()

    (home / "..hermes-vault.k3x9q2").write_bytes((home / ".hermes-vault").read_bytes())  # a write cut short
    convert.decrypt(vault.unlock(home, PASSPHRASE))
    _no_scratch_left(home)
    _nothing_encrypted_left(home)
    decrypted = _files(home)
    assert sorted(decrypted) == sorted([*before, ".env.bak-20261208T010203Z.1"])
    for rel, data in before.items():
        if rel.startswith("state.db"):
            continue
        assert decrypted[rel] == data, rel
    plain = sqlite3.connect(home / "state.db")
    assert [tuple(r) for r in _rows(plain)] == [(SECRET,), ("second",)]
    assert plain.execute("PRAGMA user_version").fetchone()[0] == 35
    plain.close()


@pytest.mark.platforms("linux", "macos")
def test_an_interrupted_encryption_leaves_the_plain_home_as_it_was(tmp_path):
    home = _plain_home(tmp_path / "user")
    before = _files(home)
    points = _fault_points(home, _encrypted)
    assert points >= 10
    for k in range(points):
        with _interrupted_at(k), pytest.raises(KeyboardInterrupt):
            _encrypted(home)
        assert _files(home) == before, f"interrupt at replace #{k} changed the home"
        _no_scratch_left(home)


@pytest.mark.platforms("linux", "macos")
def test_an_interrupted_decryption_leaves_the_encrypted_home_as_it_was(tmp_path):
    home = _encrypted(_plain_home(tmp_path / "user"))
    before = _files(home)

    def decrypting(target: Path) -> None:
        convert.decrypt(vault.unlock(target, PASSPHRASE))

    points = _fault_points(home, decrypting)
    for k in range(points):
        with _interrupted_at(k), pytest.raises(KeyboardInterrupt):
            decrypting(home)
        vault.forget_all()
        assert _files(home) == before, f"interrupt at replace #{k} changed the home"
        _no_scratch_left(home)
        assert not list(home.parent.glob(".hermes.encrypted-*")), "a rolled-back decryption kept its backup"
    _assert_encrypted_home_holds_its_data(home)


_CRASHING_CHILD = """
import os, sys
from pathlib import Path
from hermes_security import convert, vault
home, operation, crash_at = Path(sys.argv[1]), sys.argv[2], int(sys.argv[3])
real, calls = os.replace, [0]
def crashing(*args, **kwargs):
    calls[0] += 1
    if calls[0] == crash_at + 1:
        os._exit(137)
    return real(*args, **kwargs)
os.replace = crashing
if operation == "encrypt":
    meta, key = vault.new_key_material(sys.argv[4])
    convert.encrypt(home, meta, key)
else:
    convert.decrypt(vault.unlock(home, sys.argv[4]))
"""


def _crash(home: Path, operation: str, crash_at: int) -> None:
    done = subprocess.run([sys.executable, "-c", _CRASHING_CHILD, str(home), operation, str(crash_at), PASSPHRASE],
                          cwd=REPO, capture_output=True, text=True, timeout=120, check=False)
    assert done.returncode == 137, done.stderr[-2000:]


def _boundaries(points: int) -> list[int]:
    """The first and second replace (journal, first converted file), the middle, the last three
    (commit journal, committed files) and every one in between when there are few."""
    return sorted({0, 1, points // 2, points - 3, points - 2, points - 1} & set(range(points)))


@pytest.mark.platforms("linux", "macos")
def test_a_crash_while_encrypting_is_undone_at_the_next_start(tmp_path):
    home = _plain_home(tmp_path / "user")
    before = _files(home)
    for k in _boundaries(_fault_points(home, _encrypted)):
        _crash(home, "encrypt", k)
        convert.recover(home)  # what the startup gate runs first
        assert _files(home) == before, f"a crash at replace #{k} changed the home"
        _no_scratch_left(home)


@pytest.mark.platforms("linux", "macos")
def test_a_crash_while_decrypting_is_undone_at_the_next_start(tmp_path):
    home = _encrypted(_plain_home(tmp_path / "user"))
    before = _files(home)

    def decrypting(target: Path) -> None:
        convert.decrypt(vault.unlock(target, PASSPHRASE))

    for k in _boundaries(_fault_points(home, decrypting)):
        _crash(home, "decrypt", k)
        convert.recover(home)
        assert _files(home) == before, f"a crash at replace #{k} changed the home"
        _no_scratch_left(home)
        assert not list(home.parent.glob(".hermes.encrypted-*"))
    _assert_encrypted_home_holds_its_data(home)


@pytest.mark.platforms("linux", "macos")
def test_a_crash_after_the_commit_point_keeps_the_conversion_and_no_plaintext_copy(tmp_path):
    home = _plain_home(tmp_path / "user")
    real_rmtree = shutil.rmtree

    def dying(path, *args, **kwargs):  # the process dies before it removes its scratch files
        if Path(path) == home / WORKDIR and (home / WORKDIR / "old").exists():
            raise SystemExit("crash")
        return real_rmtree(path, *args, **kwargs)

    with _patched(shutil, "rmtree", dying), pytest.raises(SystemExit):
        _encrypted(home)
    assert (home / WORKDIR / "old").exists() and not (home / JOURNAL).exists()
    assert not convert.recover(home)  # the commit point passed: nothing to undo, only scratch to remove
    _no_scratch_left(home)
    assert not [rel for rel, data in _files(home).items() if SECRET.encode() in data]
    _assert_encrypted_home_holds_its_data(home)


@pytest.mark.platforms("linux", "macos")
def test_a_crash_after_decrypting_committed_keeps_no_encrypted_copy(tmp_path):
    home = _encrypted(_plain_home(tmp_path / "user"))
    real_rmtree = shutil.rmtree

    def dying(path, *args, **kwargs):  # the process dies before it removes its scratch files
        if Path(path) == home / WORKDIR and (home / WORKDIR / "old").exists():
            raise SystemExit("crash")
        return real_rmtree(path, *args, **kwargs)

    with _patched(shutil, "rmtree", dying), pytest.raises(SystemExit):
        convert.decrypt(vault.unlock(home, PASSPHRASE))
    assert (home / WORKDIR / "old" / ".hermes-vault").exists() and not (home / JOURNAL).exists()
    assert not convert.recover(home)  # the commit point passed: the encrypted rollback copy is only scratch
    _no_scratch_left(home)
    _nothing_encrypted_left(home)
    assert SECRET in (home / "memories" / "MEMORY.md").read_text(encoding="utf-8")


@pytest.mark.platforms("linux", "macos")
def test_a_file_written_meanwhile_stops_the_conversion(tmp_path, monkeypatch):
    """Another process writing into the home during a conversion must not leave a plaintext file
    in an encrypted home (or lose its write): the conversion rolls back."""
    home = _plain_home(tmp_path / "user")
    real = convert._replace_all

    def racing(*args, **kwargs):
        (home / "memories" / "USER.md").write_text("written by another process\n", encoding="utf-8")
        return real(*args, **kwargs)

    monkeypatch.setattr(convert, "_replace_all", racing)
    with pytest.raises(convert.ConversionRefused, match="appeared"):
        _encrypted(home)
    assert not (home / ".hermes-vault").exists()
    assert (home / "memories" / "USER.md").read_text(encoding="utf-8") == "written by another process\n"
    _no_scratch_left(home)


@pytest.mark.platforms("linux", "macos")
def test_a_damaged_journal_is_refused_not_guessed(tmp_path):
    home = _encrypted(_plain_home(tmp_path / "user"))
    (home / JOURNAL).write_text("{not json", encoding="utf-8")
    before = _files(home)
    with pytest.raises(convert.VaultIntegrityError):
        convert.recover(home)
    assert _files(home) == before
