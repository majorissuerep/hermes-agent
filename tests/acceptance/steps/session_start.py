"""What a new session sends the model before any work: its instructions, tools and skills index."""

from __future__ import annotations

import json
import re
import subprocess
import sys

from pytest_bdd import given, parsers, then, when

from tests.acceptance.drivers.terminal import TerminalSession
from tests.acceptance.steps.world import World
from tests.fakes.fake_llm_provider import Text, ToolCall, write_hermes_home

# Approximate tokens: four characters per token, the usual rule of thumb for English and JSON.
_CHARS_PER_TOKEN = 4
# "the core tools for reading, writing, editing and running commands plus memory and skills"
CORE_TOOLS = frozenset({
    "read_file", "search_files", "write_file", "patch", "terminal", "process_manage", "memory",
    "skills_list", "skill_view", "skill_manage",
})
_SKILL_BODY_MARK = "WEEKLY-REPORT-BODY-MARK"
# A whole answer, not part of a number or a status-bar reading such as "4s".
_ANSWER_PATTERN = r"(?<![\w.]){answer}(?![\w.])"


def _fresh_home(world: World):
    world.home = world.new_home()
    write_hermes_home(world.home.path, world.model.base_url)
    return world.home


def _ask(world: World, question: str, *responses) -> None:
    world.model.push(*responses)
    outcome = world.fork.run(world.home, "chat", "-q", question, "--yolo", timeout=180)
    if outcome.returncode != 0:
        raise RuntimeError(f"the session failed: {outcome.output[-3000:]}")
    world.outcome = outcome


def _starting_text(request: dict) -> tuple[str, str]:
    """``(instructions, tool descriptions)`` the request carries before the conversation."""
    system = "".join(
        m["content"] if isinstance(m["content"], str) else json.dumps(m["content"])
        for m in request.get("messages", []) if m.get("role") == "system")
    return system, json.dumps(request.get("tools") or [])


def _tool_names(request: dict) -> set[str]:
    return {(t.get("function") or t).get("name") for t in request.get("tools") or []}


@given("a fresh home with the default settings")
def fresh_home(world: World) -> None:
    _fresh_home(world)


@when(parsers.parse('the user starts a session and asks "{question}"'))
def ask_question(world: World, question: str) -> None:
    world.model.push(Text("4"))
    world.session = TerminalSession(world.fork, world.home)
    world.session.wait_until_ready()
    world.session.type_line(question)
    world.snapshots["question"] = question
    world.model.wait_for_requests(1, timeout=90)
    world.session.wait_for(_ANSWER_PATTERN.format(answer="4"), timeout=90, after=question)


@then(parsers.parse("the instructions and tool descriptions sent before the question take at most {limit:,d} tokens"))
def starting_prompt_within(world: World, limit: int) -> None:
    system, tools = _starting_text(world.model.main_requests()[0])
    tokens = (len(system) + len(tools)) // _CHARS_PER_TOKEN
    assert tokens <= limit, (
        f"the session starts with about {tokens} tokens ({len(system) // _CHARS_PER_TOKEN} of instructions, "
        f"{len(tools) // _CHARS_PER_TOKEN} of tool descriptions for {sorted(_tool_names(world.model.main_requests()[0]))})")


@then(parsers.parse('the agent answers "{answer}"'))
def agent_answers(world: World, answer: str) -> None:
    assert world.model.main_requests(), "the question never reached the model"
    shown = world.session.screen.split(world.snapshots["question"], 1)[-1]
    assert re.search(_ANSWER_PATTERN.format(answer=re.escape(answer)), shown), (
        f"the answer {answer!r} never appeared in the terminal:\n{shown[-1500:]}")


def _write_skill(home, name: str, description: str, body: str) -> None:
    folder = home.path / "skills" / "acceptance" / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: \"{description}\"\nversion: 1.0.0\n---\n\n{body}\n", encoding="utf-8")


@given(parsers.parse('a home with {count:d} installed skills including "{name}"'))
def home_with_skills(world: World, count: int, name: str) -> None:
    home = _fresh_home(world)
    world.fork.run(home, "skills", "list", timeout=120)  # seeds the bundled skills, as a first launch does
    installed = len(list((home.path / "skills").rglob("SKILL.md")))
    _write_skill(home, name, "Write the weekly status report from this week's notes.",
                 f"# Weekly report\n\n{_SKILL_BODY_MARK}: collect the notes, then summarise them by project.")
    for index in range(max(0, count - installed - 1)):
        _write_skill(home, f"acceptance-filler-{index:02d}", f"Filler skill number {index}.", "Nothing to see.")
    world.snapshots["skill"] = name


@when(parsers.parse('the user asks the agent to "{request}"'))
def ask_for_task(world: World, request: str) -> None:
    _ask(world, request, ToolCall("skill_view", {"name": world.snapshots["skill"]}), Text("done"))


@then(parsers.parse('the agent uses the skill "{name}"'))
def uses_skill(world: World, name: str) -> None:
    later = world.model.main_requests()[1:]
    assert any(_SKILL_BODY_MARK in json.dumps(r.get("messages", [])) for r in later), (
        f"the body of {name!r} never reached the model")


@then("before that request, only the names and one-line descriptions of the skills had been sent")
def only_index_sent_first(world: World) -> None:
    first = json.dumps(world.model.main_requests()[0])
    name = world.snapshots["skill"]
    assert name in first, f"{name!r} is not in the first request's skills index"
    assert "weekly status report" in first, "the skill's one-line description is not in the first request"
    assert _SKILL_BODY_MARK not in first, "the skill's body was sent before the skill was used"


@given(parsers.parse('a repository with a failing test "{test}"'))
def repository_with_failing_test(world: World, test: str) -> None:
    home = _fresh_home(world)
    repo = home.user_home / "shop"
    repo.mkdir()
    (repo / "cart.py").write_text("def total(prices):\n    return sum(prices) - 1\n", encoding="utf-8")
    (repo / "test_cart.py").write_text(
        f"from cart import total\n\n\ndef {test}():\n    assert total([2, 3]) == 5\n\n\n"
        f"if __name__ == '__main__':\n    {test}()\n    print('{test} passed')\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    world.snapshots["repo"] = repo
    world.snapshots["test"] = test


@when(parsers.parse('the user asks the agent to make "{test}" pass'))
def make_test_pass(world: World, test: str) -> None:
    repo = world.snapshots["repo"]
    _ask(
        world, f"make {test} pass in {repo}",
        ToolCall("read_file", {"path": str(repo / "cart.py")}),
        ToolCall("patch", {"path": str(repo / "cart.py"), "old_string": "sum(prices) - 1", "new_string": "sum(prices)"}),
        ToolCall("terminal", {"command": f"cd {repo} && {sys.executable} test_cart.py"}),
        Text("fixed"),
    )


@then("the test passes")
def test_passes(world: World) -> None:
    repo = world.snapshots["repo"]
    done = subprocess.run([sys.executable, "test_cart.py"], cwd=repo, capture_output=True, text=True, check=False)
    assert done.returncode == 0, f"{world.snapshots['test']} still fails:\n{done.stdout}{done.stderr}"


@then("the agent was offered no more than the core tools for reading, writing, editing and running commands plus memory and skills")
def only_core_tools(world: World) -> None:
    offered = set().union(*(_tool_names(r) for r in world.model.main_requests()))
    extra = sorted(offered - CORE_TOOLS)
    assert not extra, f"the agent was also offered {extra}"
