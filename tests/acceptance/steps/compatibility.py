"""Homes made by the default Hermes package, opened by this fork."""

from __future__ import annotations

import json
import re
import subprocess

from pytest_bdd import given, parsers, then, when
from ruamel.yaml import YAML

from tests.acceptance.drivers.builds import REPO_ROOT, Build, Home, default_package, latest_release_tag
from tests.acceptance.steps.unlock import run_fork
from tests.acceptance.steps.world import World
from tests.fakes.fake_llm_provider import Text, ToolCall, write_hermes_home

_SKILL_MARK = "WEEKLY-REPORT-COMPAT-BODY"
_RESUME = re.compile(r"--resume\s+(\S+)")


def merged_release_tag() -> str:
    """The newest default-package release this fork's history contains."""
    return subprocess.run(
        ["git", "-C", str(REPO_ROOT), "describe", "--tags", "--abbrev=0", "--match", "v[0-9]*", "HEAD"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()


def _package_home(world: World, tag: str) -> tuple[Build, Home]:
    package = default_package(tag, world.build_cache)
    home = world.new_home()
    write_hermes_home(home.path, world.model.base_url)
    world.home, world.snapshots["package"] = home, package
    return package, home


def _settings(home: Home) -> dict:
    return YAML(typ="safe").load((home.path / "config.yaml").read_text(encoding="utf-8")) or {}


def _chat(world: World, build: Build, *args: str, responses=(), timeout: float = 240):
    world.model.push(*responses)
    outcome = build.run(world.home, "chat", *args, "--yolo", timeout=timeout)
    if outcome.returncode != 0:
        raise RuntimeError(f"{build.name} chat failed: {outcome.output[-3000:]}")
    return outcome


_CREDENTIAL = "sk-acceptance-home-credential"


def _fill_home(world: World, package: Build, session: str, memory: str, skill: str) -> None:
    stored = package.run(world.home, "config", "set", "model.api_key", _CREDENTIAL, timeout=120)
    if stored.returncode != 0:
        raise RuntimeError(f"{package.name} could not store the provider credential: {stored.output[-2000:]}")
    outcome = _chat(world, package, "-q", session, responses=(
        ToolCall("memory", {"target": "user", "operations": [{"action": "add", "content": f"User {memory}"}]}),
        Text(f"Itinerary drafted for: {session}"),
    ))
    found = _RESUME.search(outcome.output)
    if not found:
        raise RuntimeError(f"{package.name} printed no session id:\n{outcome.output[-2000:]}")
    folder = world.home.path / "skills" / "productivity" / skill
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(
        f"---\nname: {skill}\ndescription: \"Write the weekly status report.\"\nversion: 1.0.0\n---\n\n"
        f"# Weekly report\n\n{_SKILL_MARK}: gather the notes, then summarise them.\n", encoding="utf-8")
    # The user quits the default package before switching: its on-demand runtime would otherwise keep
    # serving this home for its idle window, and the fork would talk to it instead of opening the home.
    stopped = package.run(world.home, "gateway", "stop", timeout=120)
    if stopped.returncode != 0:
        raise RuntimeError(f"{package.name} could not stop its runtime: {stopped.output[-2000:]}")
    world.snapshots.update(session=session, session_id=found.group(1), memory=memory, skill=skill,
                           settings_before=_settings(world.home), **{"earlier answer": f"Itinerary drafted for: {session}"})


@given("a home created by the latest default Hermes release")
def latest_release_home(world: World) -> None:
    _package_home(world, latest_release_tag())


@given(parsers.parse('in that home a session "{session}", a memory "{memory}" and a skill "{skill}"'))
def home_contents(world: World, session: str, memory: str, skill: str) -> None:
    _fill_home(world, world.snapshots["package"], session, memory, skill)


@given("a home created by the default Hermes release the fork last merged from")
def merged_release_home(world: World) -> None:
    package, _home = _package_home(world, merged_release_tag())
    _fill_home(world, package, "pack for the coast", "prefers window seats", "weekly-report")


@when("the user starts the fork on that home")
def fork_starts(world: World) -> None:
    world.snapshots["first fork request"] = len(world.model.main_requests())
    world.outcome = world.fork.run(world.home, "chat", "-q", "hello again", "--yolo", timeout=240)


def _fork_first_request(world: World) -> dict:
    requests = world.model.main_requests()
    index = world.snapshots["first fork request"]
    assert world.outcome.returncode == 0, f"the fork did not start on that home:\n{world.outcome.output[-2000:]}"
    assert len(requests) > index, "the fork never reached the model"
    return requests[index]


@then(parsers.parse('the session "{session}" can be resumed with its full history'))
def session_resumes(world: World, session: str) -> None:
    """Resumed by the build the user last started on the home (the fork, unless a step started another)."""
    before = len(world.model.main_requests())
    world.model.push(Text("Here is what we planned."))
    args = ("chat", "--resume", world.snapshots["session_id"], "-q", "what did we plan?", "--yolo")
    started = world.snapshots.get("started build")
    resumed = started.run(world.home, *args, timeout=240) if started else run_fork(world, *args)
    assert resumed.returncode == 0, f"the session did not resume:\n{resumed.output[-2000:]}"
    sent = json.dumps(world.model.main_requests()[before].get("messages", []))
    assert session in sent, f"the resumed session lost its first message {session!r}"
    assert world.snapshots["earlier answer"] in sent, "the resumed session lost the agent's earlier answer"


@then(parsers.parse('the agent recalls "{memory}"'))
def recalls_memory(world: World, memory: str) -> None:
    system = json.dumps([m for m in _fork_first_request(world).get("messages", []) if m.get("role") == "system"])
    assert memory in system, f"the memory {memory!r} is not in the fork's prompt"


@then(parsers.parse('the skill "{skill}" is listed and runs'))
def skill_listed_and_runs(world: World, skill: str) -> None:
    listed = world.fork.run(world.home, "skills", "list", timeout=120)
    assert skill in listed.output, f"{skill!r} is not listed:\n{listed.output[-1500:]}"
    before = len(world.model.main_requests())
    _chat(world, world.fork, "-q", "write the weekly report",
          responses=(ToolCall("skill_view", {"name": skill}), Text("done")))
    later = json.dumps([r.get("messages") for r in world.model.main_requests()[before:]])
    assert _SKILL_MARK in later, f"the skill {skill!r} did not load"


@then("the model and provider the user chose are still selected")
def model_kept(world: World) -> None:
    before, after = world.snapshots["settings_before"].get("model", {}), _settings(world.home).get("model", {})
    for key in ("provider", "default", "base_url"):
        assert after.get(key) == before.get(key), f"model.{key} changed from {before.get(key)!r} to {after.get(key)!r}"
    assert _fork_first_request(world).get("model") == before.get("default"), "the fork asked a different model"


@then("every session, memory, skill and credential from that home is usable")
def everything_usable(world: World) -> None:
    session_resumes(world, world.snapshots["session"])
    recalls_memory(world, world.snapshots["memory"])
    skill_listed_and_runs(world, world.snapshots["skill"])
    first = world.snapshots["first fork request"]
    keys = {r.get("auth") for r in [r for r in world.model.requests if r.get("kind") == "main"][first:]}
    assert keys == {f"Bearer {_CREDENTIAL}"}, f"the fork did not send the home's provider credential: {keys}"


def home_bytes(home: Home) -> dict[str, bytes]:
    """Every file in the Hermes home (not the drivers' own records beside it)."""
    return {str(p.relative_to(home.path)): p.read_bytes()
            for p in sorted(home.path.rglob("*")) if p.is_file() and not p.is_symlink()}


@given("a home whose settings were written by a default Hermes release newer than the fork")
def newer_release_home(world: World) -> None:
    from hermes_cli.config_defaults import DEFAULT_CONFIG

    package, home = _package_home(world, latest_release_tag())
    _fill_home(world, package, "plan the trip", "prefers metric units", "weekly-report")
    newer = DEFAULT_CONFIG["_config_version"] + 1
    config = home.path / "config.yaml"
    text = config.read_text(encoding="utf-8")
    stamped = re.sub(r"(?m)^_config_version:\s*\d+\s*$", f"_config_version: {newer}", text)
    config.write_text(stamped if stamped != text else text + f"_config_version: {newer}\n", encoding="utf-8")
    shown = world.fork.run(world.home, "--version", timeout=60).stdout  # "Hermes Agent v<version> (<date>)"
    world.snapshots.update(newer_version=newer, fork_version=re.search(r"v(\S+)", shown).group(1),
                           home_bytes=home_bytes(home))


@then("the fork refuses to change that home, naming the newer release and the fork version that can open it")
def refuses_newer_home(world: World) -> None:
    outcome = world.outcome
    said = " ".join(outcome.output.split())
    assert outcome.returncode not in (0, None), f"the fork ran on a newer home:\n{said[-1500:]}"
    assert f"settings version {world.snapshots['newer_version']}" in said, f"the newer release is not named:\n{said[-1500:]}"
    version = world.snapshots["fork_version"]
    assert version in said, f"the fork's own version {version!r} is not named:\n{said[-1500:]}"
    assert "hermes update" in said, f"the refusal does not say how to get a build that opens it:\n{said[-1500:]}"


@then("the home is byte-for-byte unchanged")
def home_unchanged(world: World) -> None:
    before, after = world.snapshots["home_bytes"], home_bytes(world.home)
    changed = sorted(k for k in before.keys() | after.keys() if before.get(k) != after.get(k))
    assert not changed, f"the fork changed {changed[:10]}"


@given("a home that started on the default Hermes package and has never been encrypted")
def plain_default_package_home(world: World) -> None:
    from tests.acceptance.steps.homes import platform_settings

    package, home = _package_home(world, latest_release_tag())
    for key, value in (("TELEGRAM_BOT_TOKEN", "123456:acceptance-fake-token"), ("TELEGRAM_ALLOWED_USERS", "4242")):
        done = package.run(home, "config", "set", key, value, timeout=120)
        if done.returncode != 0:
            raise RuntimeError(f"{package.name} could not store a setting: {done.output[-2000:]}")
    world.snapshots["telegram settings"] = platform_settings(home, "telegram")


@given(parsers.parse('the user has worked on the fork and added a session "{session}"'))
def fork_session(world: World, session: str) -> None:
    world.model.push(Text(f"Noted on the fork: {session}"))
    outcome = world.fork.run(world.home, "chat", "-q", session, "--yolo", timeout=240)
    found = _RESUME.search(outcome.output)
    if outcome.returncode != 0 or not found:
        raise RuntimeError(f"the fork session failed:\n{outcome.output[-2000:]}")
    world.snapshots.update(session_id=found.group(1), **{"earlier answer": f"Noted on the fork: {session}"})


@when("the user stops the fork's local runtime and starts the default Hermes package on that home")
def stop_fork_start_package(world: World) -> None:
    stopped = world.fork.run(world.home, "gateway", "stop", timeout=120)
    assert stopped.returncode == 0, f"the fork's runtime did not stop:\n{stopped.output[-2000:]}"
    world.snapshots["started build"] = world.snapshots["package"]


@then("settings the fork does not use are still there with their original values")
def unused_settings_kept(world: World) -> None:
    from tests.acceptance.steps.homes import platform_settings

    assert platform_settings(world.home, "telegram") == world.snapshots["telegram settings"]
