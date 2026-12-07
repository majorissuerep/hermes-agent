"""The working-context budget: how big each request to the model may grow, and what survives."""

from __future__ import annotations

import json
import re
import shlex
import sys

from pytest_bdd import given, parsers, then, when

from tests.acceptance.steps.world import World
from tests.fakes.fake_llm_provider import Text, ToolCall, write_hermes_home

_CHARS_PER_TOKEN = 4  # approximate, as for the session-start budget
_ORIGINAL_REQUEST = "Survey the twenty reports and run every audit command; the codeword is HERON-42."
_DROPPED = re.compile(r"dropped|cleared|removed|pruned|omitted", re.IGNORECASE)
_RECOVERABLE = re.compile(r"re-?run|read|saved|spill|full output", re.IGNORECASE)


def _budget_home(world: World, budget: int, window: int | None = None) -> None:
    home = world.new_home()
    extra = f"compression:\n  working_budget_tokens: {budget}\n"
    write_hermes_home(home.path, world.model.base_url, extra_config=extra)
    if window is not None:
        config = home.path / "config.yaml"
        config.write_text(config.read_text(encoding="utf-8").replace(
            "context_length: 128000", f"context_length: {window}"), encoding="utf-8")
    world.home = home
    world.snapshots["budget"] = budget


def request_tokens(request: dict) -> int:
    return (len(json.dumps(request.get("messages", []))) + len(json.dumps(request.get("tools") or []))) // _CHARS_PER_TOKEN


def _all_requests(world: World) -> list[dict]:
    return [r["body"] for r in world.model.requests if r.get("kind") in {"main", "aux"}]


def _printing(world: World, name: str, chars: int, marker: str) -> str:
    """A command printing *chars* characters that start with *marker*."""
    script = world.home.user_home / f"{name}.py"
    script.write_text(f"import sys\nsys.stdout.write({marker!r} + 'x' * {chars - len(marker)})\n", encoding="utf-8")
    return f"{shlex.quote(sys.executable)} {shlex.quote(str(script))}"


def _run(world: World, request: str, *responses) -> None:
    world.model.push(*responses, Text("done"))
    outcome = world.fork.run(world.home, "chat", "-q", request, "--yolo", timeout=900)
    world.outcome = outcome
    if outcome.returncode != 0:
        raise RuntimeError(f"the session failed: {outcome.output[-3000:]}")


@given(parsers.parse("a model with a {window:,d} token window and a working budget of {budget:,d} tokens"))
def model_with_window_and_budget(world: World, window: int, budget: int) -> None:
    _budget_home(world, budget, window)


@given(parsers.parse("a model with a working budget of {budget:,d} tokens"))
def model_with_budget(world: World, budget: int) -> None:
    _budget_home(world, budget)


@given("a task that reads twenty large files and runs forty commands")
def long_task(world: World) -> None:
    calls = []
    for index in range(20):
        report = world.home.user_home / f"report-{index:02d}.txt"
        report.write_text(f"REPORT-{index:02d} " + "line of findings\n" * 2500, encoding="utf-8")
        calls.append(ToolCall("read_file", {"path": str(report)}))
    for index in range(40):
        calls.append(ToolCall("terminal", {"command": _printing(world, f"audit-{index:02d}", 12_000, f"AUDIT-{index:02d} ")}))
    world.snapshots["calls"] = calls


@when("the agent works the task to the end")
def works_to_the_end(world: World) -> None:
    _run(world, _ORIGINAL_REQUEST, *world.snapshots["calls"])


@then(parsers.parse("no request sent to the model is larger than {limit:,d} tokens"))
def no_request_over(world: World, limit: int) -> None:
    sizes = [request_tokens(r) for r in _all_requests(world)]
    assert sizes, "no request reached the model"
    assert max(sizes) <= limit, f"largest request about {max(sizes)} tokens (of {len(sizes)}: {sizes})"


@then("the user's original request is in every request word for word")
def original_request_everywhere(world: World) -> None:
    main = world.model.main_requests()
    missing = [i for i, r in enumerate(main) if _ORIGINAL_REQUEST not in json.dumps(r.get("messages", []))]
    assert not missing, f"the original request is missing from requests {missing} of {len(main)}"


@given("a session that has just crossed the budget")
def session_crossing_budget(world: World) -> None:
    budget = world.snapshots["budget"]
    count = (budget * _CHARS_PER_TOKEN) // 12_000 + 2  # enough 12,000-character results to pass the budget
    calls = [ToolCall("terminal", {"command": _printing(world, f"step-{i:02d}", 12_000, f"STEP-{i:02d}-OUTPUT ")})
             for i in range(count)]
    world.snapshots["calls"] = calls
    world.snapshots["markers"] = [f"STEP-{i:02d}-OUTPUT " for i in range(count)]


@when("the agent makes its next request")
def makes_next_request(world: World) -> None:
    _run(world, "Run every step and tell me when you are done; keep going until the last one.", *world.snapshots["calls"])


def _last_main(world: World) -> dict:
    return world.model.main_requests()[-1]


def _tool_messages(request: dict) -> list[str]:
    return [m.get("content") if isinstance(m.get("content"), str) else json.dumps(m.get("content"))
            for m in request.get("messages", []) if m.get("role") == "tool"]


@then("the last user message and the agent's latest command and its result are in that request word for word")
def latest_work_verbatim(world: World) -> None:
    last = _last_main(world)
    text = json.dumps(last.get("messages", []))
    assert "keep going until the last one." in text, "the last user message is not in the request"
    marker = world.snapshots["markers"][-1]
    tools = _tool_messages(last)
    assert tools and marker in tools[-1] and "x" * 11_000 in tools[-1], (
        f"the latest command's result is not passed on whole: {tools[-1][:300] if tools else 'no tool results'}")
    command = world.snapshots["calls"][-1].args["command"]
    assert command in text, "the latest command is not in the request"


@then("older command results are replaced by a short note saying they were dropped and how to get them again")
def older_results_masked(world: World) -> None:
    tools = _tool_messages(_last_main(world))[:-1]
    older = world.snapshots["markers"][:-1]
    full = [m for m in older if any(m in t and "x" * 11_000 in t for t in tools)]
    assert len(full) < len(older), "every older command result is still in the request in full"
    notes = [t for t in tools if len(t) < 1_000]
    assert notes, "no older result was replaced by a short note"
    assert all(_DROPPED.search(n) and _RECOVERABLE.search(n) for n in notes), (
        f"a note does not say the output was dropped and how to get it again: {notes[0][:400]}")


@given(parsers.parse("a working budget set to {budget:,d} tokens"))
def tiny_budget(world: World, budget: int) -> None:
    _budget_home(world, budget)
    world.snapshots["config before"] = (world.home.path / "config.yaml").read_bytes()


@when("the user starts a session")
def starts_session(world: World) -> None:
    world.model.push(Text("hello"))
    world.outcome = world.fork.run(world.home, "chat", "-q", "hello", timeout=180)


@then(parsers.parse("the session refuses to start, naming {floor:,d} tokens as the smallest budget and how to change it"))
def refused_with_floor(world: World, floor: int) -> None:
    outcome = world.outcome
    said = " ".join(outcome.output.split())
    assert outcome.returncode not in (0, None), f"the session started:\n{said[-1500:]}"
    assert not world.model.main_requests(), "the session reached the model"
    assert f"{floor:,}" in said or str(floor) in said, f"the refusal does not name {floor:,}:\n{said[-1500:]}"
    assert "working_budget_tokens" in said, f"the refusal does not say which setting to change:\n{said[-1500:]}"


@then("the setting is left as the user wrote it")
def setting_unchanged(world: World) -> None:
    assert (world.home.path / "config.yaml").read_bytes() == world.snapshots["config before"]
