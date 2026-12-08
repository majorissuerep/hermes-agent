"""The crypto core opens what fork build 395a0c5af1 wrote, and refuses what it must not open."""

from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path

import pytest

from hermes_security import frames, io, sqlite, vault
from hermes_security.errors import PlaintextStateError, VaultIntegrityError, VaultLockedError, WrongPassphraseError

VECTORS = Path(__file__).with_name("vectors")


def _snapshot(home: Path) -> dict[str, bytes]:
    return {str(p.relative_to(home)): p.read_bytes() for p in sorted(home.rglob("*")) if p.is_file()}


def test_the_passphrase_opens_every_kind_of_artifact(old_fork_home, old_fork_manifest):
    opened = vault.unlock(old_fork_home, old_fork_manifest["passphrase"])

    assert old_fork_manifest["credential"] in io.read_text(old_fork_home / "config.yaml")
    assert io.read_text(old_fork_home / "memories" / "MEMORY.md") == old_fork_manifest["memory"]
    assert io.read_text(old_fork_home / "SOUL.md").startswith("You are Hermes Agent")
    backups = sorted((old_fork_home / "backups" / "config").iterdir())
    assert old_fork_manifest["credential"] in io.read_text(backups[-1])
    records = list(frames.read_frames(old_fork_home / "logs" / "agent.log", vault=opened, purpose="log"))
    assert records and re.match(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3} [A-Z]+ ", records[0].decode("utf-8"))
    env_line = f"{old_fork_manifest['retired_credential_env']}={old_fork_manifest['retired_credential']}"
    assert env_line in io.read_text(old_fork_home / ".env")
    assert old_fork_manifest["retired_credential_env"] in io.read_text(old_fork_home / "auth.json")
    conn = sqlite.connect(old_fork_home / "state.db")
    try:
        sent = [row[0] for row in conn.execute("SELECT content FROM messages WHERE role = 'user'")]
    finally:
        conn.close()
    assert old_fork_manifest["session"] in sent


def test_a_wrong_passphrase_opens_nothing_and_writes_nothing(old_fork_home):
    before = _snapshot(old_fork_home)
    with pytest.raises(WrongPassphraseError):
        vault.unlock(old_fork_home, "wrong horse")
    with pytest.raises(VaultLockedError):
        io.read_text(old_fork_home / "config.yaml")
    assert _snapshot(old_fork_home) == before


def test_v2_key_material_opens_the_same_data(old_fork_home, old_fork_manifest):
    vector = json.loads((VECTORS / "old-fork-v2-meta.json").read_text(encoding="utf-8"))
    (old_fork_home / ".hermes-vault").write_text(json.dumps(vector["meta"]), encoding="utf-8")
    with pytest.raises(WrongPassphraseError):
        vault.unlock(old_fork_home, old_fork_manifest["passphrase"])  # the retired passphrase
    vault.unlock(old_fork_home, vector["passphrase"])
    assert io.read_text(old_fork_home / "memories" / "MEMORY.md") == old_fork_manifest["memory"]


def test_tampered_v2_key_material_is_refused(old_fork_home):
    vector = json.loads((VECTORS / "old-fork-v2-meta.json").read_text(encoding="utf-8"))
    meta = dict(vector["meta"], settings_lineage="forged")
    (old_fork_home / ".hermes-vault").write_text(json.dumps(meta), encoding="utf-8")
    with pytest.raises(VaultIntegrityError):
        vault.unlock(old_fork_home, vector["passphrase"])


def test_the_first_unlock_upgrades_v1_key_material_to_authenticated_v2(old_fork_home, old_fork_manifest):
    passphrase = old_fork_manifest["passphrase"]
    meta_path = old_fork_home / ".hermes-vault"
    v1 = json.loads(meta_path.read_text(encoding="utf-8"))
    assert v1["version"] == 1
    meta_path.write_text(json.dumps(dict(v1, settings_lineage="upstream")), encoding="utf-8")  # unauthenticated

    vault.unlock(old_fork_home, passphrase)
    v2 = json.loads(meta_path.read_text(encoding="utf-8"))
    assert v2["version"] == 2 and v2["passphrase"]["sealed"] and v2["authentication"]
    assert "settings_lineage" not in v2, "an unauthenticated marker was vouched for"
    assert v2["salt"] != v1["salt"] and not any(name.startswith("kdf") for name in v2)
    assert [p.name for p in old_fork_home.glob(".hermes-vault*")] == [".hermes-vault"]

    vault.forget_all()
    with pytest.raises(WrongPassphraseError):
        vault.unlock(old_fork_home, "wrong horse")
    vault.unlock(old_fork_home, passphrase)  # the same passphrase opens the same data
    assert io.read_text(old_fork_home / "memories" / "MEMORY.md") == old_fork_manifest["memory"]
    assert json.loads(meta_path.read_text(encoding="utf-8")) == v2  # upgraded once
    vault.forget_all()
    meta_path.write_text(json.dumps(dict(v2, settings_lineage="forged")), encoding="utf-8")
    with pytest.raises(VaultIntegrityError):
        vault.unlock(old_fork_home, passphrase)


def test_an_interrupted_upgrade_leaves_v1_key_material_that_still_opens(old_fork_home, old_fork_manifest,
                                                                        monkeypatch):
    before = (old_fork_home / ".hermes-vault").read_bytes()
    real = os.replace

    def interrupted(source, target, *args, **kwargs):
        if Path(target).name == ".hermes-vault":
            raise KeyboardInterrupt
        return real(source, target, *args, **kwargs)

    monkeypatch.setattr(os, "replace", interrupted)
    with pytest.raises(KeyboardInterrupt):
        vault.unlock(old_fork_home, old_fork_manifest["passphrase"])
    monkeypatch.undo()
    assert [p.name for p in old_fork_home.glob(".hermes-vault*")] == [".hermes-vault"]
    assert (old_fork_home / ".hermes-vault").read_bytes() == before
    vault.unlock(old_fork_home, old_fork_manifest["passphrase"])
    assert io.read_text(old_fork_home / "memories" / "MEMORY.md") == old_fork_manifest["memory"]


def test_a_sealed_file_moved_to_another_path_fails_authentication(old_fork_home, old_fork_manifest):
    vault.unlock(old_fork_home, old_fork_manifest["passphrase"])
    shutil.copyfile(old_fork_home / "config.yaml", old_fork_home / "auth.json")
    with pytest.raises(VaultIntegrityError):
        io.read_text(old_fork_home / "auth.json")


def test_a_plaintext_file_where_a_sealed_one_belongs_is_refused(old_fork_home, old_fork_manifest):
    vault.unlock(old_fork_home, old_fork_manifest["passphrase"])
    (old_fork_home / "memories" / "MEMORY.md").write_text("planted", encoding="utf-8")
    with pytest.raises(PlaintextStateError):
        io.read_text(old_fork_home / "memories" / "MEMORY.md")


def test_writes_are_sealed_and_read_back(old_fork_home, old_fork_manifest):
    vault.unlock(old_fork_home, old_fork_manifest["passphrase"])
    target = old_fork_home / "memories" / "USER.md"
    target.write_bytes(io.sealer(target)(b"prefers window seats"))
    assert b"window seats" not in target.read_bytes()
    assert io.read_text(target) == "prefers window seats"


def test_a_plain_home_is_left_exactly_as_it_is(tmp_path):
    home = tmp_path / ".hermes"
    home.mkdir()
    (home / "config.yaml").write_text("model: {}\n", encoding="utf-8")
    assert io.sealer(home / "config.yaml") is None
    assert io.read_text(home / "config.yaml") == "model: {}\n"
    assert not sqlite.is_encrypted_database(home / "state.db")


def test_a_database_key_belongs_to_its_path(old_fork_home, old_fork_manifest):
    vault.unlock(old_fork_home, old_fork_manifest["passphrase"])
    shutil.copyfile(old_fork_home / "state.db", old_fork_home / "kanban.db")
    with pytest.raises(sqlite.driver().DatabaseError):
        sqlite.connect(old_fork_home / "kanban.db")


def test_the_bundled_sqlcipher_has_trigram_search(old_fork_home, old_fork_manifest):
    vault.unlock(old_fork_home, old_fork_manifest["passphrase"])
    conn = sqlite.connect(old_fork_home / "state.db")
    try:
        hits = conn.execute("SELECT count(*) FROM messages_fts_trigram WHERE messages_fts_trigram MATCH ?",
                            (old_fork_manifest["session"][2:9],)).fetchone()[0]
    finally:
        conn.close()
    assert hits >= 1
