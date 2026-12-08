"""The scenario's world: the homes, builds, model endpoint and observations its steps share."""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from tests.acceptance.drivers.builds import Build, Home, Outcome, this_build
from tests.acceptance.drivers.terminal import TerminalSession
from tests.fakes.fake_llm_provider import FakeLLMServer


@dataclass
class World:
    root: Path
    model: FakeLLMServer
    build_cache: Path
    fork: Build = field(default_factory=this_build)
    home: Home | None = None
    snapshots: dict[str, object] = field(default_factory=dict)
    outcome: Outcome | None = None
    session: TerminalSession | None = None
    cleanups: list = field(default_factory=list)

    def new_home(self, name: str = "user") -> Home:
        user_home = self.root / name
        home = Home(path=user_home / ".hermes", user_home=user_home)
        home.path.mkdir(parents=True)
        return home


@pytest.fixture(scope="session")
def build_cache(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("builds")


@pytest.fixture
def world(tmp_path: Path, build_cache: Path) -> Iterator[World]:
    # Reports usage the way a real provider does (prompt tokens grow with the request), so the
    # runtime's context accounting sees what it would see in production.
    with FakeLLMServer(prompt_tokens_fn=lambda body: len(json.dumps(body)) // 4) as model:
        state = World(root=tmp_path, model=model, build_cache=build_cache)
        yield state
        if state.session is not None:
            state.session.close()
        for cleanup in reversed(state.cleanups):
            cleanup()
