"""Prompt-cache friendliness, seen on the wire: what each request repeats of the one before it."""

from __future__ import annotations

import json
import shlex
import sys

from pytest_bdd import given, parsers, then, when

from tests.acceptance.drivers.terminal import TerminalSession
from tests.acceptance.steps.context_budget import budget_home, request_tokens
from tests.acceptance.steps.world import World
from tests.fakes.fake_llm_provider import Text, ToolCall, write_hermes_home

_NEW_MEMORY = "User keeps every invoice in the folder ledger-2027"
_NEW_SKILL = "invoice-tidy"


def _prefix(request: dict) -> tuple[str, list]:
    """What a prefix cache keys on: the tool schemas, then the messages in order."""
    return json.dumps(request.get("tools") or [], sort_keys=True), list(request.get("messages") or [])


def extends(earlier: dict, later: dict) -> bool:
    tools_a, messages_a = _prefix(earlier)
    tools_b, messages_b = _prefix(later)
    return tools_a == tools_b and messages_b[:len(messages_a)] == messages_a


def cached_tokens(earlier: dict, later: dict) -> int:
    """Input tokens a prefix cache would serve for *later* after *earlier* (whole leading messages)."""
    tools_a, messages_a = _prefix(earlier)
    tools_b, messages_b = _prefix(later)
    if tools_a != tools_b:
        return 0
    shared = 0
    for a, b in zip(messages_a, messages_b):
        if a != b:
            break
        shared += 1
    return (len(tools_a) + len(json.dumps(messages_a[:shared]))) // 4


def _interactive(world: World) -> None:
    world.home = world.new_home()
    write_hermes_home(world.home.path, world.model.base_url)
    # --yolo: command approval prompts are not what these scenarios are about.
    world.session = TerminalSession(world.fork, world.home, "--yolo")
    world.session.wait_until_ready()


def _say(world: World, text: str, *responses) -> None:
    before = len(world.model.main_requests())
    world.model.push(*responses)
    world.session.type_line(text)
    world.model.wait_for_requests(before + len(responses), timeout=120)
    world.session.wait_for(r"☤ Hermes", timeout=60, after=text)
    world.session.settle(quiet=2.0, timeout=60)


@given("a session on a provider with prompt caching")
@given("a running session")
def running_session(world: World) -> None:
    _interactive(world)


@when("the user sends three messages that each make the agent run a command")
def three_messages(world: World) -> None:
    for index in range(3):
        command = f"{shlex.quote(sys.executable)} -c \"print('step {index} done')\""
        _say(world, f"run step {index}", ToolCall("terminal", {"command": command}), Text(f"step {index} ran"))


def _session_requests(world: World) -> list[dict]:
    return world.model.main_requests()


@then("each request starts with exactly the content of the request before it")
def each_request_extends(world: World) -> None:
    requests = _session_requests(world)
    assert len(requests) >= 2, "the session made fewer than two requests"
    broken = [i for i in range(1, len(requests)) if not extends(requests[i - 1], requests[i])]
    assert not broken, f"requests {broken} rewrote what the request before them had sent"


@then("the provider reports cached input tokens on every request after the first")
def cached_after_first(world: World) -> None:
    requests = _session_requests(world)
    served = [cached_tokens(requests[i - 1], requests[i]) for i in range(1, len(requests))]
    assert all(served), f"cached input per request after the first: {served}"


@when("the user adds a new memory and installs a new skill")
def change_settings_mid_session(world: World) -> None:
    _say(world, "please remember where my invoices live",
         ToolCall("memory", {"target": "memory", "operations": [{"action": "add", "content": _NEW_MEMORY}]}),
         Text("noted"))
    # A local skill is installed by placing its folder in the profile's skills directory.
    folder = world.home.path / "skills" / "finance" / _NEW_SKILL
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        f"---\nname: {_NEW_SKILL}\ndescription: \"Sort and rename invoice files.\"\nversion: 1.0.0\n---\n\n"
        "# Invoice tidy\n\nRename each invoice to its date.\n", encoding="utf-8")
    world.snapshots["requests before"] = len(world.model.main_requests())
    _say(world, "what is next on my list", Text("nothing urgent"))


@then("the next request still starts with exactly the content of the request before it")
def next_request_extends(world: World) -> None:
    requests = _session_requests(world)
    index = world.snapshots["requests before"]
    assert len(requests) > index, "no request followed the change"
    assert extends(requests[index - 1], requests[index]), "the request after the change rewrote the earlier prompt"
    first = json.dumps(requests[index].get("messages", [])[:1])
    assert _NEW_SKILL not in first, "the running session's prompt already lists the new skill"


@then("the new memory and skill are offered from the next session onward")
def offered_next_session(world: World) -> None:
    world.session.close()
    world.session = None
    before = len(world.model.main_requests())
    world.model.push(Text("hello again"))
    outcome = world.fork.run(world.home, "chat", "-q", "hello", timeout=180)
    assert outcome.returncode == 0, outcome.output[-2000:]
    fresh = json.dumps([m for m in world.model.main_requests()[before]["messages"] if m.get("role") == "system"])
    assert _NEW_MEMORY in fresh, "the new memory is not in the next session's prompt"
    assert _NEW_SKILL in fresh, "the new skill is not in the next session's skills index"


@given(parsers.parse("a working budget of {budget:,d} tokens"))
def working_budget(world: World, budget: int) -> None:
    budget_home(world, budget)


@given("a task long enough to reach the budget several times")
def long_enough_task(world: World) -> None:
    calls = []
    for index in range(36):
        script = world.home.user_home / f"chunk-{index:02d}.py"
        script.write_text(f"import sys\nsys.stdout.write('CHUNK-{index:02d} ' + 'y' * 16000)\n", encoding="utf-8")
        calls.append(ToolCall("terminal", {"command": f"{shlex.quote(sys.executable)} {shlex.quote(str(script))}"}))
    world.snapshots["calls"] = calls


@then("each compaction brings the request below 24,000 tokens")
def compactions_free_a_lot(world: World) -> None:
    sizes = [request_tokens(r) for r in world.model.main_requests()]
    drops = [(sizes[i - 1], sizes[i]) for i in range(1, len(sizes)) if sizes[i] < sizes[i - 1]]
    assert drops, f"the task never compacted (sizes {sizes})"
    shallow = [(a, b) for a, b in drops if b >= 24_000]
    assert not shallow, f"compactions that left the request at 24,000 tokens or more: {shallow} (sizes {sizes})"
