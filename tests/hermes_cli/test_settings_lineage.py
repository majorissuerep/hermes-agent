"""Settings stamps by lineage (hermes_cli.settings_lineage): an encrypted fork home's 52 is the old fork's
52 (it counts as 51) until an upgrade pass records that its numbers follow the default package."""

from __future__ import annotations

import json
import tarfile
from pathlib import Path

import pytest

from hermes_cli.settings_lineage import effective_stamp, record_upstream_lineage
from hermes_security import vault

FIXTURES = Path(__file__).resolve().parents[1] / "acceptance" / "fixtures"
VECTORS = Path(__file__).resolve().parents[1] / "hermes_security" / "vectors"


@pytest.fixture
def fork_home(tmp_path, monkeypatch):
    with tarfile.open(FIXTURES / "old-fork-home-395a0c5af1.tar.gz") as tar:
        tar.extractall(tmp_path, filter="data")
    home = tmp_path / ".hermes"
    monkeypatch.setenv("HERMES_HOME", str(home))
    yield home
    vault.forget_all()


def _lineage(home: Path):
    return json.loads((home / ".hermes-vault").read_text(encoding="utf-8")).get("settings_lineage")


def test_a_fork_homes_52_counts_as_51_until_its_upgrade_is_recorded(fork_home):
    assert effective_stamp(52) == 51
    assert effective_stamp(57) == 57 and effective_stamp(None) is None
    vault.unlock(fork_home, "correct horse")
    record_upstream_lineage()
    assert _lineage(fork_home) == "upstream"
    assert effective_stamp(52) == 52
    vault.forget_all()
    vault.unlock(fork_home, "correct horse")  # the key material still opens the home


def test_recording_keeps_v2_key_material_authenticated(fork_home):
    vector = json.loads((VECTORS / "old-fork-v2-meta.json").read_text(encoding="utf-8"))
    (fork_home / ".hermes-vault").write_text(json.dumps(vector["meta"]), encoding="utf-8")
    vault.unlock(fork_home, vector["passphrase"])
    record_upstream_lineage()
    vault.forget_all()
    vault.unlock(fork_home, vector["passphrase"])  # a stale HMAC would fail here
    assert _lineage(fork_home) == "upstream"


def test_a_locked_home_records_nothing(fork_home):
    before = (fork_home / ".hermes-vault").read_bytes()
    record_upstream_lineage()
    assert (fork_home / ".hermes-vault").read_bytes() == before


def test_a_plain_homes_52_is_the_default_packages(tmp_path, monkeypatch):
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    assert effective_stamp(52) == 52
    record_upstream_lineage()
    assert not (home / ".hermes-vault").exists()
