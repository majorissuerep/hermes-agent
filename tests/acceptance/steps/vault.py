"""The guarantees an encrypted home gives its user: one unlock per session, a passphrase that is
never stored, and a home that fails closed when its keys are gone."""

from __future__ import annotations

import json
import re

import psutil
from pytest_bdd import given, parsers, then, when

from tests.acceptance.drivers.builds import home_processes
from tests.acceptance.drivers.terminal import TerminalSession
from tests.acceptance.steps.compatibility import home_bytes
from tests.acceptance.steps.encrypted_homes import old_fork_home
from tests.acceptance.steps.unlock import UNLOCK_PROMPT, unlocked_run
from tests.acceptance.steps.world import World
from tests.fakes.fake_llm_provider import Text, ToolCall

# The only encrypted home this build can be handed today is one an earlier fork build made.
_ENCRYPTING_BUILD = "395a0c5af1"
_HELPER_DONE = "HELPER-DONE"
_JOB_DONE = "JOB-DONE"
_JOB_PROMPT = "Summarize the release notes for the team"
_CREATED = re.compile(r"Created job:\s*(\S+)")
# Answered at the current offer version, so an interactive session never stops on the offer.
_QUIET_TELEMETRY = (("telemetry.shared_metrics.enabled", "false"), ("telemetry.shared_metrics.send", "false"))


# A regex, so it cannot also match the longer "... with passphrase "x" holding a session ..." steps.
@given(parsers.re(r'an encrypted home with passphrase "(?P<passphrase>[^"]+)"'))
def encrypted_home(world: World, passphrase: str) -> None:
    old_fork_home(world, _ENCRYPTING_BUILD, passphrase)
    world.snapshots["passphrase"] = passphrase


@given("an encrypted home whose key material has been deleted")
def encrypted_home_without_keys(world: World) -> None:
    old_fork_home(world, _ENCRYPTING_BUILD, "correct horse")
    (world.home.path / ".hermes-vault").unlink()
    world.snapshots["home_bytes"] = home_bytes(world.home)


def _problem(world: World, what: str) -> None:
    """A When step records what went wrong; the Then steps judge it (and show it)."""
    world.snapshots.setdefault("problems", []).append(what)


def _problems(world: World) -> str:
    return "\n".join(world.snapshots.get("problems", [])) or "(none recorded)"


def _set(world: World, key: str, value: str) -> None:
    done = unlocked_run(world, world.snapshots["passphrase"], "config", "set", key, value, timeout=120)
    if done.returncode != 0:
        _problem(world, f"`hermes config set {key}` failed ({done.returncode}): {done.output[-1500:]}")


def _prepare_interactive_use(world: World) -> None:
    """The user turns on helper agents and answers the telemetry offer, each with an unlocked command."""
    from tests.fakes.fake_llm_provider import OFFER_VERSION

    _set(world, "platform_toolsets.cli", "[hermes-cli, delegation]")
    for key, value in (*_QUIET_TELEMETRY, ("telemetry.shared_metrics.offer_version", str(OFFER_VERSION))):
        _set(world, key, value)


def _helper_model(task: str):
    """A model that starts one helper agent for *task*; the helper answers with a marker."""
    def respond(record: dict):
        messages = record["body"].get("messages", [])
        if messages and messages[-1].get("role") == "tool":
            return Text("The helper is on it.")
        users = [json.dumps(m.get("content")) for m in messages if m.get("role") == "user"]
        last = users[-1] if users else ""
        if "helper agent" in last:
            return ToolCall("delegate_task", {"goal": task})
        if _JOB_PROMPT in last:
            return Text(f"{_JOB_DONE}: three fixes shipped")
        if task in last:
            return Text(f"{_HELPER_DONE}: README.md setup.py")
        return Text("Noted.")
    return respond


def _helper_reported(world: World) -> bool:
    later = [json.dumps(body.get("messages", [])[-1:]) for body in world.model.main_requests()]
    return any(_HELPER_DONE in text for text in later[1:])


def _session_with_helper(world: World, passphrase: str, task: str) -> TerminalSession:
    _prepare_interactive_use(world)
    world.model.reset(script=_helper_model(task), prompt_tokens_fn=lambda body: len(json.dumps(body)) // 4)
    world.session = session = TerminalSession(world.fork, world.home)
    if session.wait_for(UNLOCK_PROMPT, timeout=120):
        session.type_line(passphrase)
    try:
        session.wait_until_ready(180)
    except TimeoutError as exc:
        _problem(world, str(exc))
        return session
    session.type_line(f"please start a helper agent for {task}")
    for _ in range(60):
        session.settle(quiet=1.5, timeout=10)
        if _helper_reported(world):
            break
    return session


@when(parsers.parse('the user starts an interactive session, unlocks with "{passphrase}" and asks the agent '
                    'to start a helper agent for "{task}"'))
def session_with_helper(world: World, passphrase: str, task: str) -> None:
    _session_with_helper(world, passphrase, task)


@then(parsers.parse('the helper agent finishes "{task}"'))
def helper_finishes(world: World, task: str) -> None:
    requests = world.model.main_requests()
    asked = [r for r in requests if task in json.dumps([m for m in r.get("messages", []) if m.get("role") == "user"])]
    assert asked, f"no helper agent was ever asked to {task!r}; problems: {_problems(world)}\n{world.session.screen[-1500:]}"
    assert _helper_reported(world), (
        f"the helper's result never reached the agent; problems: {_problems(world)}\n{world.session.screen[-1500:]}")


@then("the user was asked for the passphrase exactly once")
def asked_once(world: World) -> None:
    asked = len(re.findall(UNLOCK_PROMPT.rstrip("$"), world.session.screen, re.IGNORECASE | re.MULTILINE))
    assert asked == 1, f"the session asked for the passphrase {asked} times:\n{world.session.screen[-2000:]}"


def _hermes_process_texts(world: World) -> dict[str, bytes]:
    """What every live process of this home exposes: its arguments and its environment."""
    seen = {}
    for proc in home_processes(world.home):
        try:
            seen[f"{proc.pid} cmdline"] = "\0".join(proc.cmdline()).encode()
            seen[f"{proc.pid} environ"] = "\0".join(f"{k}={v}" for k, v in proc.environ().items()).encode()
        except (psutil.Error, OSError):
            continue
    return seen


def _run_scheduled_job(world: World) -> None:
    created = unlocked_run(world, world.snapshots["passphrase"], "cron", "create", "every 1h", _JOB_PROMPT,
                           "--name", "release notes")
    found = _CREATED.search(created.output)
    if created.returncode != 0 or not found:
        _problem(world, f"the job could not be scheduled:\n{created.output[-1500:]}")
        return
    for args in (("cron", "run", found.group(1)), ("cron", "tick")):
        done = unlocked_run(world, world.snapshots["passphrase"], *args)
        if done.returncode != 0:
            _problem(world, f"`hermes {' '.join(args)}` failed:\n{done.output[-1500:]}")


def _job_ran(world: World) -> bool:
    return any(_JOB_PROMPT in json.dumps(body.get("messages", [])) for body in world.model.main_requests())


@when(parsers.parse('the user unlocks with "{passphrase}", runs a session with a helper agent and a scheduled '
                    'job, then quits'))
def session_helper_job_quit(world: World, passphrase: str) -> None:
    session = _session_with_helper(world, passphrase, "list the repo files")
    _run_scheduled_job(world)
    world.snapshots["processes"] = _hermes_process_texts(world)
    session.type_line("/exit")
    world.snapshots["session exit"] = session.wait_exit(60)


@then(parsers.parse('"{secret}" appears in no file in the home, no log, no transcript and no process '
                    'arguments or environment'))
def secret_nowhere(world: World, secret: str) -> None:
    needle = secret.encode()
    # The guarantee covers a home that was really used: a session, its helper agent and a scheduled job.
    assert _helper_reported(world), f"the helper agent never finished; problems: {_problems(world)}"
    assert _job_ran(world), f"the scheduled job never ran; problems: {_problems(world)}"
    assert world.snapshots["processes"], "no Hermes process of this home was observed"
    in_processes = [name for name, text in world.snapshots["processes"].items() if needle in text]
    assert not in_processes, f"{secret!r} is readable in {in_processes}"
    files = home_bytes(world.home)
    assert any(name.startswith("logs/") for name in files), "the session wrote no log to check"
    in_files = sorted(name for name, data in files.items() if needle in data)
    assert not in_files, f"{secret!r} is stored in {in_files}"
    assert secret not in world.session.screen, "the passphrase was echoed on the terminal"


@when("the user starts the agent on that home")
def start_agent(world: World) -> None:
    session = TerminalSession(world.fork, world.home, "chat", "-q", "hello again", "--yolo")
    try:
        world.snapshots["asked for passphrase"] = session.wait_for(UNLOCK_PROMPT, timeout=60)
        code = session.wait_exit(120)
        world.snapshots["refusal"] = (code, session.screen)
    finally:
        session.close()


@then("the agent refuses to start, explaining that the home cannot be unlocked and how to restore it from a backup")
def refuses_lost_keys(world: World) -> None:
    code, screen = world.snapshots["refusal"]
    said = " ".join(screen.split()).lower()
    assert code not in (0, None), f"the agent started on a home it cannot unlock:\n{screen[-1500:]}"
    assert not world.snapshots["asked for passphrase"], "the agent asked for a passphrase that cannot help"
    assert "cannot be unlocked" in said, f"the refusal does not say the home cannot be unlocked:\n{screen[-1500:]}"
    assert "backup" in said and "restore" in said, f"the refusal does not say how to restore it:\n{screen[-1500:]}"
    assert not world.model.main_requests(), "the agent reached the model on a home it cannot unlock"


@then("no new empty settings or history are created in that home")
def nothing_created(world: World) -> None:
    before, after = world.snapshots["home_bytes"], home_bytes(world.home)
    created = sorted(after.keys() - before.keys())
    changed = sorted(k for k in before.keys() & after.keys() if before[k] != after[k])
    assert not created and not changed, f"the agent created {created[:10]} and changed {changed[:10]}"
