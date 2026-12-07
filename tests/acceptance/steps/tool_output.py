"""What the agent sees of command and file output: what the next model request carries back."""

from __future__ import annotations

import json
import re
import shlex
import sys
from pathlib import Path

from pytest_bdd import given, parsers, then, when

from tests.acceptance.steps.world import World
from tests.fakes.fake_llm_provider import Text, ToolCall, write_hermes_home

_LINE_WIDTH = 100  # every printed line is exactly this wide, newline included
_SHORTENED = re.compile(r"truncat|shortened|omitted|elided", re.IGNORECASE)


def _home(world: World):
    if world.home is None:
        world.home = world.new_home()
        write_hermes_home(world.home.path, world.model.base_url)
    return world.home


def _numbered(index: int) -> str:
    return f"line {index:07d} ".ljust(_LINE_WIDTH - 1, ".") + "\n"


def _printing_command(world: World, total_chars: int, last_line: str) -> str:
    """A command printing numbered lines up to *total_chars*, the last one being *last_line*."""
    home = _home(world)
    body_chars = total_chars - len(last_line) - 1
    count, rest = divmod(body_chars, _LINE_WIDTH)
    script = home.user_home / "noisy.py"
    script.write_text(
        "import sys\n"
        f"for i in range(1, {count + 1}):\n"
        f"    sys.stdout.write(('line %07d ' % i).ljust({_LINE_WIDTH - 1}, '.') + '\\n')\n"
        f"sys.stdout.write('#' * {rest})\n"
        f"sys.stdout.write({last_line!r} + '\\n')\n",
        encoding="utf-8",
    )
    world.snapshots["printed"] = "".join(_numbered(i) for i in range(1, count + 1)) + "#" * rest + last_line + "\n"
    return f"{shlex.quote(sys.executable)} {shlex.quote(str(script))}"


def _run_tools(world: World, *calls: ToolCall) -> None:
    world.model.push(*calls, Text("done"))
    outcome = world.fork.run(_home(world), "chat", "-q", "go ahead", "--yolo", timeout=180)
    if outcome.returncode != 0:
        raise RuntimeError(f"the session failed: {outcome.output[-3000:]}")
    world.outcome = outcome


def _readable(content: object) -> str:
    """A tool result as the model reads it: a JSON object's text fields, decoded, else the raw text."""
    text = content if isinstance(content, str) else json.dumps(content)
    try:
        decoded = json.loads(text)
    except ValueError:
        return text
    if not isinstance(decoded, dict):
        return text
    return "\n".join(str(value) for value in decoded.values() if isinstance(value, str))


def tool_results(world: World) -> list[str]:
    """Tool results in the model request that followed the last tool call, oldest first."""
    for request in reversed(world.model.main_requests()):
        messages = request.get("messages") or []
        results = [m.get("content") for m in messages if m.get("role") == "tool"]
        if results:
            return [_readable(r) for r in results]
    return []


def _last_result(world: World) -> str:
    results = tool_results(world)
    assert results, "the model never received a tool result"
    return results[-1]


@given(parsers.parse('a command that prints {count:,d} characters ending with "{last_line}"'))
def command_with_ending(world: World, count: int, last_line: str) -> None:
    world.snapshots["command"] = _printing_command(world, count, last_line)
    world.snapshots["last line"] = last_line


@given(parsers.parse("a command that prints {count:,d} characters"))
def command_of_size(world: World, count: int) -> None:
    world.snapshots["command"] = _printing_command(world, count, "end of output")


@when("the agent runs that command")
def agent_runs_command(world: World) -> None:
    _run_tools(world, ToolCall("terminal", {"command": world.snapshots["command"]}))


@then(parsers.parse('the agent sees the start of the output and "{last_line}"'))
def sees_start_and_end(world: World, last_line: str) -> None:
    seen = _last_result(world)
    assert _numbered(1).strip() in seen, f"the start of the output is missing:\n{seen[:1500]}"
    assert last_line in seen, f"{last_line!r} is missing:\n{seen[-1500:]}"


@then("the agent is told the output was shortened and where the full output is kept")
def told_where_full_output_is(world: World) -> None:
    seen = _last_result(world)
    assert _SHORTENED.search(seen), f"no note says the output was shortened:\n{seen[-2000:]}"
    kept = [Path(p) for p in re.findall(r"(/[^\s'\"`,;)]+)", seen) if Path(p).is_file()]
    assert kept, f"the note names no file that holds the full output:\n{seen[-2000:]}"
    world.snapshots["full output"] = kept


@then("the full output can be searched for any line it printed")
def full_output_searchable(world: World) -> None:
    printed = world.snapshots["printed"].splitlines()
    wanted = [printed[0], printed[len(printed) // 2], printed[-1]]
    for path in world.snapshots["full output"]:
        kept = path.read_text(encoding="utf-8", errors="replace")
        if all(line in kept for line in wanted):
            return
    raise AssertionError(f"no named file holds every printed line, e.g. {wanted[1]!r}")


@then(parsers.parse("the agent sees all {count:,d} characters with no shortening note"))
def sees_everything(world: World, count: int) -> None:
    seen = _last_result(world)
    printed = world.snapshots["printed"]
    assert len(printed) == count
    assert printed.rstrip("\n") in seen, f"the output was not passed on whole ({len(seen)} chars seen)"
    assert not _SHORTENED.search(seen), f"an unshortened output carries a shortening note:\n{seen[-800:]}"


@given(parsers.parse("a text file of {count:,d} lines"))
def big_text_file(world: World, count: int) -> None:
    path = _home(world).user_home / "big.txt"
    path.write_text("".join(_numbered(i) for i in range(1, count + 1)), encoding="utf-8")
    world.snapshots["file"] = path
    world.snapshots["file lines"] = count


@when("the agent reads that file without saying which lines")
def reads_whole_file(world: World) -> None:
    _run_tools(world, ToolCall("read_file", {"path": str(world.snapshots["file"])}))


@then("the agent sees the first part of the file and the total number of lines")
def sees_first_part_and_total(world: World) -> None:
    seen = _last_result(world)
    total = world.snapshots["file lines"]
    assert _numbered(1).strip() in seen, f"the first line is missing:\n{seen[:1500]}"
    assert _numbered(total).strip() not in seen, "the whole file was passed on in one read"
    assert re.search(rf"\b{total}\b|\b{total:,}\b", seen), f"the total of {total} lines is not stated:\n{seen[-1500:]}"


@then("the agent can read any later range of lines on request")
def reads_later_range(world: World) -> None:
    start = world.snapshots["file lines"] * 4 // 5
    _run_tools(world, ToolCall("read_file", {"path": str(world.snapshots["file"]), "offset": start, "limit": 3}))
    seen = _last_result(world)
    for index in (start, start + 2):
        assert _numbered(index).strip() in seen, f"line {index} is missing from the requested range:\n{seen[:1500]}"
