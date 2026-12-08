"""An encrypted root home keeps the default Hermes package out (hermes_security.sentinel), and this
build is not kept out by it (encryption-at-rest.md §5).

What the default package itself does on such a home is the acceptance scenario "the default package
is never pointed at an encrypted home by accident" (return_to_default_package.feature).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from hermes_constants import ENCRYPTED_HOME_SENTINEL
from hermes_security import convert, sentinel, vault

PASSPHRASE = "correct horse"


@pytest.fixture
def root(tmp_path) -> Path:
    home = tmp_path / ".hermes"
    (home / "profiles" / "work").mkdir(parents=True)
    (home / "profiles" / "work" / "config.yaml").write_text("{}\n", encoding="utf-8")
    (home / "config.yaml").write_text("model:\n  default: fake-model\n", encoding="utf-8")
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("HERMES_HOME", str(home))
        patch.setattr(Path, "home", lambda: tmp_path)
        yield home
    vault.forget_all()


def _encrypt(home: Path) -> None:
    meta, key = vault.new_key_material(PASSPHRASE)
    convert.encrypt(home, meta, key)


def test_encrypting_the_root_keeps_the_default_package_out_until_it_is_decrypted(root, capsys):
    from hermes_cli.profiles import get_active_profile

    _encrypt(root)
    assert (root / "active_profile").read_text(encoding="utf-8") == ENCRYPTED_HOME_SENTINEL + "\n"
    assert get_active_profile() == "default"  # to this build it names no profile
    assert capsys.readouterr().err == ""
    convert.decrypt(vault.require_unlocked(root))
    assert not (root / "active_profile").exists()


def test_a_sticky_profile_gives_way_and_comes_back_when_the_encryption_is_undone(root, capsys):
    (root / "active_profile").write_text("work\n", encoding="utf-8")
    real = os.replace

    def interrupted(source, target, *args, **kwargs):  # after the sentinel, at the first sealed file
        if Path(target).resolve() == (root / "config.yaml").resolve():
            raise KeyboardInterrupt
        return real(source, target, *args, **kwargs)

    with pytest.MonkeyPatch.context() as patch, pytest.raises(KeyboardInterrupt):
        patch.setattr(os, "replace", interrupted)
        _encrypt(root)
    assert (root / "active_profile").read_text(encoding="utf-8") == "work\n"

    _encrypt(root)
    assert sentinel.present(root)
    said = capsys.readouterr().err
    assert "'work'" in said and "hermes -p work" in said


def test_an_encrypted_root_remembers_no_sticky_profile(root):
    from hermes_cli.profiles import set_active_profile

    _encrypt(root)
    with pytest.raises(ValueError, match="hermes -p work"):
        set_active_profile("work")
    set_active_profile("default")
    assert sentinel.present(root)


def test_a_profile_below_the_root_is_not_the_root(root):
    profile = root / "profiles" / "work"
    _encrypt(profile)
    assert not (profile / "active_profile").exists() and not (root / "active_profile").exists()


def test_this_build_follows_no_profile_from_the_sentinel(root, monkeypatch):
    (root / "active_profile").write_text(ENCRYPTED_HOME_SENTINEL + "\n", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["hermes", "config", "path"])
    from hermes_cli.main import _apply_profile_override

    _apply_profile_override()
    assert os.environ["HERMES_HOME"] == str(root)


def test_the_first_start_of_an_old_fork_home_installs_it_and_says_what_it_replaced(old_fork_home, monkeypatch,
                                                                                  capsys):
    monkeypatch.setenv("HERMES_HOME", str(old_fork_home))
    (old_fork_home / "active_profile").write_text("work\n", encoding="utf-8")
    sentinel.guard(old_fork_home)
    assert sentinel.present(old_fork_home)
    assert "hermes -p work" in capsys.readouterr().err
    sentinel.guard(old_fork_home)  # later starts change nothing and say nothing
    assert capsys.readouterr().err == ""
