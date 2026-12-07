"""The fork's terminal-only scope: what it refuses, and the terminal agent it keeps."""

from __future__ import annotations

from pytest_bdd import parsers, then, when

from tests.acceptance.drivers.terminal import TerminalSession
from tests.acceptance.steps.homes import platform_settings
from tests.acceptance.steps.world import World
from tests.fakes.fake_llm_provider import Text

_ANSWER = "The answer is 4."


@when("the user asks the fork to start the gateway")
def ask_for_gateway(world: World) -> None:
    world.outcome = world.fork.run(world.home, "gateway", "run", timeout=30)


@then(
    "the request is refused, saying the gateway is not part of this terminal build "
    "and naming the default package as the place to run it"
)
def gateway_refused(world: World) -> None:
    outcome = world.outcome
    assert outcome.returncode is not None, f"the gateway started instead of being refused:\n{outcome.output[-2000:]}"
    assert outcome.returncode != 0, f"the gateway request succeeded:\n{outcome.output[-2000:]}"
    said = " ".join(outcome.output.lower().split())
    for phrase in ("gateway", "terminal", "default hermes package"):
        assert phrase in said, f"the refusal does not mention {phrase!r}:\n{outcome.output[-2000:]}"


@then("the Telegram gateway settings are still in the home with their original values")
def telegram_settings_kept(world: World) -> None:
    assert platform_settings(world.home, "telegram") == world.snapshots["telegram settings"]


@when(parsers.parse('the user starts an interactive session and asks "{question}"'))
def ask_in_session(world: World, question: str) -> None:
    world.model.push(Text(_ANSWER))
    world.session = TerminalSession(world.fork, world.home)
    world.session.wait_until_ready()
    world.session.type_line(question)
    world.session.wait_for(r"answer is 4", timeout=90)
    world.snapshots["question"] = question


@then("the agent answers in the terminal")
def answered_in_terminal(world: World) -> None:
    screen = world.session.screen
    asked = world.snapshots["question"]
    assert any(asked in str(request) for request in world.model.main_requests()), (
        f"the model never received {asked!r}; terminal showed:\n{screen[-3000:]}"
    )
    assert _ANSWER in " ".join(screen.split()), f"the answer never appeared in the terminal:\n{screen[-3000:]}"


@then("no network listener is opened")
def no_listener(world: World) -> None:
    assert world.session.listeners == set(), f"the session listened on {sorted(world.session.listeners)}"
