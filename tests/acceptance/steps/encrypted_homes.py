"""Encrypted homes: ones the old fork build made, and what this build does with them."""

from __future__ import annotations

import errno
import json
import tarfile
from pathlib import Path

from pytest_bdd import given, parsers, then, when

from tests.acceptance.drivers.builds import Home, home_processes
from tests.acceptance.steps.compatibility import home_bytes
from tests.acceptance.steps.unlock import run_fork, unlocked_run
from tests.acceptance.steps.world import World
from tests.fakes.fake_llm_provider import FakeLLMServer, Text
from tests.waiting import wait_until

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
# The only earlier fork build a committed fixture home comes from.
_FORK_BUILD = "395a0c5af1"
_ENVELOPE = b"HRMVAULT\0"


def _fixture(build: str, suffix: str) -> Path:
    """The fixture made by *build*, named by a commit prefix as a user would quote it."""
    matches = sorted(FIXTURES.glob(f"old-fork-home-{build}*{suffix}"))
    assert len(matches) == 1, f"expected one fixture home for build {build}, found {[m.name for m in matches]}"
    return matches[0]


def _manifest(build: str) -> dict:
    return json.loads(_fixture(build, ".json").read_text(encoding="utf-8"))


# Scenarios of other features run in parallel processes and serve the same fixture port: the port
# itself is their mutex, so a scenario waits its turn (they take seconds, not minutes).
_PORT_WAIT_S = 900


def _serve_fixture_model(world: World, port: int) -> None:
    """The fixture's encrypted config names this port, so the fake provider must answer there."""
    def started() -> FakeLLMServer | None:
        server = FakeLLMServer(prompt_tokens_fn=lambda body: len(json.dumps(body)) // 4, port=port)
        try:
            server.start()
        except OSError as exc:
            if exc.errno != errno.EADDRINUSE:
                raise
            return None
        return server

    server = wait_until(started, timeout=_PORT_WAIT_S, interval=0.5, what=f"the fixture's model port {port}")
    world.cleanups.append(server.stop)
    world.model = server


@given(parsers.parse('an encrypted home created by the fork build {build} with passphrase "{passphrase}"'))
def old_fork_home(world: World, build: str, passphrase: str) -> None:
    manifest = _manifest(build)
    assert manifest["passphrase"] == passphrase, "the fixture was made with another passphrase"
    home = Home(world.root / "user" / ".hermes", world.root / "user")
    home.user_home.mkdir(parents=True)
    with tarfile.open(_fixture(build, ".tar.gz")) as tar:
        tar.extractall(home.user_home, filter="data")
    world.home = home
    world.snapshots.update(manifest=manifest, home_bytes=home_bytes(home), session_id=manifest["session_id"],
                           **{"earlier answer": f"Billing refactor planned: {manifest['session']}"})
    _serve_fixture_model(world, manifest["provider_port"])
    world.cleanups.append(lambda: _quit_runtime(world))


def _quit_runtime(world: World) -> None:
    """The user stops the runtime a scenario left serving the home (it would idle on otherwise)."""
    if home_processes(world.home):
        unlocked_run(world, world.snapshots["manifest"]["passphrase"], "gateway", "stop", timeout=120)


@given(parsers.parse('in that home a session "{session}" and a memory "{memory}"'))
def old_home_contents(world: World, session: str, memory: str) -> None:
    manifest = world.snapshots["manifest"]
    assert (manifest["session"], manifest["memory"]) == (session, memory), "the fixture holds other content"


@when(parsers.parse('the user starts the normalized build on that home and unlocks with "{passphrase}"'))
def start_and_unlock(world: World, passphrase: str) -> None:
    world.snapshots["first fork request"] = len(world.model.main_requests())
    world.model.push(Text("hello again"))
    world.outcome = unlocked_run(world, passphrase, "chat", "-q", "hello again", "--yolo")
    world.snapshots["passphrase"] = passphrase


@then("the home is still encrypted")
def still_encrypted(world: World) -> None:
    home = world.home.path
    assert (home / "config.yaml").read_bytes().startswith(_ENVELOPE), "config.yaml is no longer encrypted"
    assert not (home / "state.db").read_bytes().startswith(b"SQLite format 3"), "state.db is no longer encrypted"
    leaked = [str(p.relative_to(home)) for p in home.rglob("*")
              if p.is_file() and world.snapshots["manifest"]["memory"].encode() in p.read_bytes()]
    assert not leaked, f"the memory is stored in the clear in {leaked}"


@then("unlocking is refused with a reason the user can act on")
def unlock_refused(world: World) -> None:
    code, screen = world.outcome.returncode, world.outcome.output
    said = " ".join(screen.split()).lower()
    assert code not in (0, None), f"the build ran with a wrong passphrase:\n{screen[-1500:]}"
    assert "passphrase" in said or "password" in said, f"the refusal does not say the passphrase was wrong:\n{screen[-1500:]}"
    assert not world.model.main_requests(), "the build reached the model without unlocking"


@given("an encrypted fork home holding a credential for a provider the normalized build does not offer")
def fork_home_with_retired_credential(world: World) -> None:
    manifest = _manifest(_FORK_BUILD)
    assert manifest.get("retired_provider"), "the fixture holds no credential for a retired provider"
    old_fork_home(world, _FORK_BUILD, manifest["passphrase"])


@when("the user starts the normalized build on that home and unlocks it")
def start_and_unlock_it(world: World) -> None:
    start_and_unlock(world, world.snapshots["manifest"]["passphrase"])


@then("the credential for that provider is still stored")
def retired_credential_stored(world: World) -> None:
    manifest = world.snapshots["manifest"]
    shown = run_fork(world, "config", "get", manifest["retired_credential_env"], "--raw", timeout=120)
    assert shown.returncode == 0, f"the credential is gone:\n{shown.output[-1500:]}"
    assert manifest["retired_credential"] in shown.stdout, f"the stored credential changed:\n{shown.output[-1500:]}"


@then("the user is told that provider is not available in this build")
def told_retired(world: World) -> None:
    said = " ".join(world.outcome.output.split())
    provider = world.snapshots["manifest"]["retired_provider"]
    assert world.outcome.returncode == 0, f"the build did not start on that home:\n{said[-1500:]}"
    assert provider in said and "not available in this build" in said, (
        f"the user was not told that {provider} is not available:\n{said[-1500:]}")
