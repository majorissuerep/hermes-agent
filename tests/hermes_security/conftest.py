"""An encrypted home made by fork build 395a0c5af1 (the committed acceptance fixture), unpacked."""

from __future__ import annotations

import json
import tarfile
from pathlib import Path

import pytest

FIXTURES = Path(__file__).resolve().parents[1] / "acceptance" / "fixtures"
OLD_FORK = "old-fork-home-395a0c5af1"


@pytest.fixture
def old_fork_manifest() -> dict:
    return json.loads((FIXTURES / f"{OLD_FORK}.json").read_text(encoding="utf-8"))


@pytest.fixture
def old_fork_home(tmp_path: Path) -> Path:
    with tarfile.open(FIXTURES / f"{OLD_FORK}.tar.gz") as tar:
        tar.extractall(tmp_path, filter="data")
    return tmp_path / ".hermes"


@pytest.fixture(autouse=True)
def _forget_unlocked_keys():
    yield
    from hermes_security.vault import forget_all

    forget_all()
