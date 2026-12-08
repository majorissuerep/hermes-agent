"""Homes from the origins the fork supports, each holding a known session, memory, skill and credential.

A default-package home is made by the release itself (its own ``config set`` and ``chat``, against a
fake model that saves the memory); an old-fork home is the committed fixture that build made. Both
the acceptance steps and the release qualification (``scripts/e2e/qualify_release.py``) use them.
"""

from __future__ import annotations

import errno
import json
import re
import tarfile
from dataclasses import asdict, dataclass
from pathlib import Path

from tests.acceptance.drivers.builds import Build, Home
from tests.fakes.fake_llm_provider import FakeLLMServer, Text, ToolCall
from tests.waiting import wait_until

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
# The only earlier fork build a committed fixture home comes from.
OLD_FORK_BUILD = "395a0c5af1"
SKILL_MARK = "WEEKLY-REPORT-COMPAT-BODY"
_RESUME = re.compile(r"--resume\s+(\S+)")
# Callers in parallel processes serve the same fixture port: the port itself is their mutex, so a
# caller waits its turn (they hold it for seconds to minutes).
_PORT_WAIT_S = 900


@dataclass(frozen=True)
class KnownContents:
    """What a home is known to hold: one session (its first message, id and the agent's answer),
    one memory, one skill and the provider credential; a passphrase when the home is encrypted."""

    session: str
    session_id: str
    earlier_answer: str
    memory: str
    skill: str
    credential: str
    passphrase: str | None = None
    provider_port: int | None = None

    def to_json(self) -> dict:
        return asdict(self)

    @classmethod
    def from_json(cls, data: dict) -> KnownContents:
        return cls(**data)


def fixture_path(build: str, suffix: str) -> Path:
    """The fixture made by *build*, named by a commit prefix as a user would quote it."""
    matches = sorted(FIXTURES.glob(f"old-fork-home-{build}*{suffix}"))
    if len(matches) != 1:
        raise LookupError(f"expected one fixture home for build {build}, found {[m.name for m in matches]}")
    return matches[0]


def fixture_manifest(build: str) -> dict:
    return json.loads(fixture_path(build, ".json").read_text(encoding="utf-8"))


def write_skill(home: Home, skill: str) -> None:
    """A user skill as every build stores one: a plain SKILL.md under the home's skills."""
    folder = home.path / "skills" / "productivity" / skill
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(
        f"---\nname: {skill}\ndescription: \"Write the weekly status report.\"\nversion: 1.0.0\n---\n\n"
        f"# Weekly report\n\n{SKILL_MARK}: gather the notes, then summarise them.\n", encoding="utf-8")


def _checked(package: Build, home: Home, *args: str, what: str) -> str:
    done = package.run(home, *args, timeout=240)
    if done.returncode != 0:
        raise RuntimeError(f"{package.name} could not {what}: {done.output[-2000:]}")
    return done.output


def fill_package_home(package: Build, home: Home, model: FakeLLMServer, *, session: str, memory: str,
                      skill: str, credential: str) -> KnownContents:
    """Have the default package *package* store *credential*, hold a session whose model saves
    *memory*, and gain *skill*; then quit it. The home must already route its model to *model*."""
    _checked(package, home, "config", "set", "model.api_key", credential, what="store the provider credential")
    answer = f"Itinerary drafted for: {session}"
    model.push(ToolCall("memory", {"target": "user", "operations": [{"action": "add", "content": f"User {memory}"}]}),
               Text(answer))
    output = _checked(package, home, "chat", "-q", session, "--yolo", what="hold a session")
    found = _RESUME.search(output)
    if not found:
        raise RuntimeError(f"{package.name} printed no session id:\n{output[-2000:]}")
    write_skill(home, skill)
    # The user quits the default package before switching: its on-demand runtime would otherwise keep
    # serving this home for its idle window, and the next build would talk to it instead of opening the home.
    _checked(package, home, "gateway", "stop", what="stop its runtime")
    return KnownContents(session=session, session_id=found.group(1), earlier_answer=answer, memory=memory,
                         skill=skill, credential=credential)


def extract_old_fork_home(build: str, user_home: Path) -> tuple[Home, dict]:
    """Unpack the encrypted home *build* made into ``user_home/.hermes``; the home and its manifest."""
    home = Home(user_home / ".hermes", user_home)
    user_home.mkdir(parents=True)
    with tarfile.open(fixture_path(build, ".tar.gz")) as tar:
        tar.extractall(user_home, filter="data")
    return home, fixture_manifest(build)


def old_fork_contents(manifest: dict, skill: str) -> KnownContents:
    return KnownContents(
        session=manifest["session"], session_id=manifest["session_id"],
        earlier_answer=f"Billing refactor planned: {manifest['session']}", memory=manifest["memory"], skill=skill,
        credential=manifest["credential"], passphrase=manifest["passphrase"], provider_port=manifest["provider_port"])


def serve_on_port(port: int, **options) -> FakeLLMServer:
    """A started fake model on *port* (an encrypted fixture's config names it), once the port is free."""
    def started() -> FakeLLMServer | None:
        server = FakeLLMServer(port=port, **options)
        try:
            server.start()
        except OSError as exc:
            if exc.errno != errno.EADDRINUSE:
                raise
            return None
        return server

    return wait_until(started, timeout=_PORT_WAIT_S, interval=0.5, what=f"the model port {port}")
