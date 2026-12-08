"""Encrypted homes: ones the old fork build made, and what this build does with them."""

from __future__ import annotations

import json

from pytest_bdd import given, parsers, then, when

from tests.acceptance.drivers.builds import home_processes
from tests.acceptance.drivers.origin_homes import OLD_FORK_BUILD, extract_old_fork_home, fixture_manifest, serve_on_port
from tests.acceptance.steps.compatibility import home_bytes
from tests.acceptance.steps.unlock import run_fork, unlocked_run
from tests.acceptance.steps.world import World
from tests.fakes.fake_llm_provider import Text

_ENVELOPE = b"HRMVAULT\0"


def _serve_fixture_model(world: World, port: int) -> None:
    """The fixture's encrypted config names this port, so the fake provider must answer there."""
    server = serve_on_port(port, prompt_tokens_fn=lambda body: len(json.dumps(body)) // 4)
    world.cleanups.append(server.stop)
    world.model = server


@given(parsers.parse('an encrypted home created by the fork build {build} with passphrase "{passphrase}"'))
def old_fork_home(world: World, build: str, passphrase: str) -> None:
    home, manifest = extract_old_fork_home(build, world.root / "user")
    assert manifest["passphrase"] == passphrase, "the fixture was made with another passphrase"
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
    manifest = fixture_manifest(OLD_FORK_BUILD)
    assert manifest.get("retired_provider"), "the fixture holds no credential for a retired provider"
    old_fork_home(world, OLD_FORK_BUILD, manifest["passphrase"])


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
