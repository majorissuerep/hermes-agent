"""Encryption is the default of setup but voluntary; an encrypted home can be decrypted to go back to
the default Hermes package (acceptance/features/encryption_is_voluntary.feature and
return_to_default_package.feature).

Every step drives public entry points: ``hermes setup`` typed at in a terminal, the fork's commands,
and the default package's own CLI.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import psutil
from pytest_bdd import given, parsers, then, when

from tests.acceptance.drivers.builds import Build, Home, default_package, home_processes, latest_release_tag
from tests.acceptance.drivers.terminal import TerminalSession
from tests.acceptance.steps.compatibility import home_bytes
from tests.acceptance.steps.encrypted_homes import old_fork_home
from tests.acceptance.steps.unlock import UNLOCK_PROMPT, run_fork
from tests.acceptance.steps.world import World
from tests.fakes.fake_llm_provider import MODEL_ID, OFFER_VERSION, Text
from tests.waiting import wait_until

QUESTION = "Keep this home unencrypted? [y/N]"
_QUESTION = re.escape(QUESTION)
_WIZARD = r"Setup Wizard"
_RESUME = re.compile(r"--resume\s+(\S+)")
_ENVELOPE = b"HRMVAULT\0"
_SQLITE = b"SQLite format 3\0"
# The passphrase a user picks at setup when the scenario does not name one.
_CHOSEN_PASSPHRASE = "tidal lantern seven"
_CREDENTIAL = "sk-voluntary-encryption-credential"
_FIRST_QUESTION = "Plan the quarterly offsite agenda"
_CONVERSION_DIR = ".hermes-conversion"


def _note(world: World, what: str) -> None:
    """What went differently from what the user did; the Then steps judge it (and show it)."""
    world.snapshots.setdefault("problems", []).append(what)


def _problems(world: World) -> str:
    return "\n".join(world.snapshots.get("problems", [])) or "(none recorded)"


# The user at setup ----------------------------------------------------------------------------

def _leave_wizard(session: TerminalSession) -> int | None:
    """Past the encryption choice the user leaves the rest of the wizard (Esc at its first menu)."""
    if session.wait_for(_WIZARD, timeout=120):
        session.settle(quiet=1.0, timeout=15)
        session.press_escape()
    return session.wait_exit(60)


def _type_passphrase(world: World, session: TerminalSession, passphrase: str, after: str) -> str | None:
    """Type *passphrase* at the next passphrase prompt shown after *after*; the prompt's line, or None."""
    if not session.wait_for(UNLOCK_PROMPT, timeout=90, after=after):
        _note(world, f"setup never asked for a passphrase:\n{session.screen[-1500:]}")
        return None
    prompt = session.screen.rstrip().splitlines()[-1]
    session.type_line(passphrase)
    return prompt


def _run_setup(world: World, *args: str, answer: str | None, passphrases: tuple[str, ...] = (),
               interrupt: bool = False) -> None:
    """``hermes setup *args`` typed at a terminal: *answer* at the encryption question (None: the user
    expects no question), then each of *passphrases* where setup asks for one."""
    session = TerminalSession(world.fork, world.home, "setup", *args)
    record = {"asked": False, "interrupted": False, "code": None}
    world.snapshots["setup"] = record
    try:
        if answer is not None:
            record["asked"] = session.wait_for(_QUESTION, timeout=120)
            if not record["asked"]:
                _note(world, f"setup never asked {QUESTION!r}:\n{session.screen[-1500:]}")
                return
            session.type_line(answer)
        after = QUESTION if answer is not None else ""
        for passphrase in passphrases:
            after = _type_passphrase(world, session, passphrase, after)
            if after is None:
                return
        if interrupt:
            record["interrupted"] = _interrupt_when_converting(world, session)
            return
        record["code"] = _leave_wizard(session)
    finally:
        record["screen"] = session.screen
        session.close()


def _interrupt_when_converting(world: World, session: TerminalSession) -> bool:
    """Kill setup (as a power cut would) once its conversion has visibly begun: the scratch folder
    where it writes the converted files appears in the home."""
    converting = world.home.path / _CONVERSION_DIR
    try:
        wait_until(lambda: converting.exists() or not session.running, timeout=120, interval=0.002,
                   what="setup to start converting the home")
    except AssertionError:
        pass
    if converting.exists() and session.running:
        session.kill()
        return True
    _note(world, f"the conversion never started, so nothing was interrupted:\n{session.screen[-1500:]}")
    return False


def _use_home(world: World, *, ask: bool = True) -> None:
    """After setup the user points the home at their model and (with *ask*) asks one question, so it
    holds settings and a session."""
    settings = (("model.provider", "custom"), ("model.base_url", world.model.base_url), ("model.default", MODEL_ID),
                ("model.api_key", _CREDENTIAL), ("telemetry.shared_metrics.enabled", "false"),
                ("telemetry.shared_metrics.send", "false"),
                ("telemetry.shared_metrics.offer_version", str(OFFER_VERSION)))
    for key, value in settings:
        done = run_fork(world, "config", "set", key, value, timeout=120)
        if done.returncode != 0:
            _note(world, f"`hermes config set {key}` failed:\n{done.output[-1500:]}")
            return
    if not ask:
        return
    world.model.push(Text("Agenda drafted."))
    asked = run_fork(world, "chat", "-q", _FIRST_QUESTION, "--yolo")
    found = _RESUME.search(asked.output)
    if asked.returncode != 0 or not found:
        _note(world, f"the first question failed:\n{asked.output[-1500:]}")
        return
    world.snapshots["session_id"] = found.group(1)


@given("a fresh machine with no Hermes home")
def fresh_machine(world: World) -> None:
    world.home = Home(world.root / "user" / ".hermes", world.root / "user")
    world.home.user_home.mkdir(parents=True)


@when(parsers.parse('the user runs setup and presses Enter at "{question}"'))
def setup_enter(world: World, question: str) -> None:
    assert question == QUESTION
    _run_setup(world, answer="", passphrases=(_CHOSEN_PASSPHRASE, _CHOSEN_PASSPHRASE))
    world.snapshots["passphrase"] = _CHOSEN_PASSPHRASE
    _use_home(world)


@when(parsers.parse('the user runs setup and answers "y" at "{question}"'))
def setup_y(world: World, question: str) -> None:
    assert question == QUESTION
    _run_setup(world, answer="y")
    # Settings only: a question would leave this build's on-demand runtime idling in the home, and the
    # default package cannot attach to it (see the design doc's open issues).
    _use_home(world, ask=False)


@when("the user runs setup with the y flag")
def setup_y_flag(world: World) -> None:
    _run_setup(world, "-y", answer=None)


def _sealed_files(home: Path) -> list[str]:
    return sorted(rel for rel, data in home_bytes(Home(home, home.parent)).items()
                  if data.startswith(_ENVELOPE) or (rel.endswith(".db") and data and not data.startswith(_SQLITE)))


@then("the home is encrypted")
def home_is_encrypted(world: World) -> None:
    home = world.home.path
    assert world.snapshots["setup"]["asked"], f"the user was never asked; problems: {_problems(world)}"
    assert (home / "config.yaml").is_file(), f"the home holds no settings; problems: {_problems(world)}"
    assert (home / "config.yaml").read_bytes().startswith(_ENVELOPE), "config.yaml is plaintext"
    assert not (home / "state.db").read_bytes().startswith(_SQLITE), "state.db is a plain SQLite file"
    leaked = sorted(rel for rel, data in home_bytes(world.home).items()
                    if any(text.encode() in data for text in (_FIRST_QUESTION, _CREDENTIAL)))
    assert not leaked, f"what the user wrote is stored in the clear in {leaked}"
    started = TerminalSession(world.fork, world.home, "config", "show")
    try:
        asks = started.wait_for(UNLOCK_PROMPT, timeout=90)
    finally:
        started.close()
    assert asks, f"the fork does not ask for the passphrase on that home:\n{started.screen[-1500:]}"


def _default_package(world: World) -> Build:
    package = world.snapshots.get("default package")
    if package is None:
        package = world.snapshots["default package"] = default_package(latest_release_tag(), world.build_cache)
    return package


def _copy_for_default_package(world: World) -> Home:
    """A copy of the home: what the default package may write while it tries does not matter here."""
    view = Home(world.root / "default-package-view" / ".hermes", world.root / "default-package-view")
    shutil.copytree(world.home.path, view.path, symlinks=True)
    return view


@then("the default Hermes package cannot read its sessions or settings")
def default_package_cannot_read(world: World) -> None:
    session_id = world.snapshots.get("session_id")
    assert session_id, f"the user's session was never created; problems: {_problems(world)}"
    package, view = _default_package(world), _copy_for_default_package(world)
    shown = package.run(view, "config", "show", timeout=120).output
    listed = package.run(view, "sessions", "list", timeout=120).output
    package.run(view, "gateway", "stop", timeout=60)
    for secret in (_CREDENTIAL, world.model.base_url, MODEL_ID):
        assert secret not in shown, f"the default package shows the setting {secret!r}:\n{shown[-1500:]}"
    for trace in (session_id, _FIRST_QUESTION):
        assert trace not in listed, f"the default package lists the session:\n{listed[-1500:]}"


@then("the home is not encrypted")
def home_is_not_encrypted(world: World) -> None:
    record = world.snapshots["setup"]
    assert record["code"] == 0 and not world.snapshots.get("problems"), (
        f"setup did not run as the user asked; problems: {_problems(world)}\n{record['screen'][-1500:]}")
    home = world.home.path
    assert not (home / ".hermes-vault").exists(), "the home holds key material"
    assert not _sealed_files(home), f"sealed files in the home: {_sealed_files(home)}"


@then("the default Hermes package opens the home and uses its settings")
def default_package_uses_settings(world: World) -> None:
    package = _default_package(world)
    before = len(world.model.main_requests())
    world.model.push(Text("hello from the default package"))
    answered = package.run(world.home, "chat", "-q", "hello again", "--yolo", timeout=240)
    world.cleanups.append(lambda: package.run(world.home, "gateway", "stop", timeout=60))
    assert answered.returncode == 0, f"the default package did not open the home:\n{answered.output[-2000:]}"
    later = [r for r in world.model.requests if r.get("kind") == "main"][before:]
    assert later, "the default package never reached the user's model"
    assert later[0]["body"].get("model") == MODEL_ID, f"the default package asked another model: {later[0]['body'].get('model')}"
    assert later[0].get("auth") == f"Bearer {_CREDENTIAL}", "the default package did not use the stored credential"


@then("the user is not asked about encryption")
def not_asked(world: World) -> None:
    record = world.snapshots["setup"]
    assert re.search(_WIZARD, record["screen"]), f"setup never reached its wizard:\n{record['screen'][-1500:]}"
    assert QUESTION not in record["screen"], "setup asked about encryption despite the y flag"


# Encrypted homes that go back ----------------------------------------------------------------

def _add_session(world: World, session: str) -> None:
    """The user, on the fork, asks *session* in the encrypted home (with the fixture's passphrase)."""
    answer = f"Filed under: {session}"
    world.model.push(Text(answer))
    asked = run_fork(world, "chat", "-q", session, "--yolo")
    found = _RESUME.search(asked.output)
    assert asked.returncode == 0 and found, f"the session could not be created:\n{asked.output[-2000:]}"
    world.snapshots.update(session=session, session_id=found.group(1), **{"earlier answer": answer})


@given(parsers.re(r'an encrypted home with passphrase "(?P<passphrase>[^"]+)" holding a session "(?P<session>[^"]+)"'
                  r'(?: and a memory "(?P<memory>[^"]+)")?'))
def encrypted_home_with_session(world: World, passphrase: str, session: str, memory: str | None) -> None:
    old_fork_home(world, "395a0c5af1", passphrase)
    world.snapshots["passphrase"] = passphrase
    if memory is not None:
        assert world.snapshots["manifest"]["memory"] == memory, "the fixture home holds another memory"
    _add_session(world, session)
    world.snapshots["home_bytes"] = home_bytes(world.home)


@when(parsers.parse('the user runs setup on that home, answers "y" at "{question}" and unlocks with "{passphrase}"'))
def setup_y_on_encrypted(world: World, question: str, passphrase: str) -> None:
    assert question == QUESTION
    _run_setup(world, answer="y", passphrases=(passphrase,))


@when(parsers.parse('the user runs setup on that home with the y flag, unlocks with "{passphrase}" and decryption '
                    'is interrupted halfway'))
def setup_y_interrupted(world: World, passphrase: str) -> None:
    _run_setup(world, "-y", answer=None, passphrases=(passphrase,), interrupt=True)


@then("the home is no longer encrypted")
def no_longer_encrypted(world: World) -> None:
    home = world.home.path
    assert world.snapshots["setup"]["asked"], f"the user was never asked; problems: {_problems(world)}"
    assert not (home / ".hermes-vault").exists(), f"the home still holds key material; problems: {_problems(world)}"
    assert not _sealed_files(home), f"sealed files remain: {_sealed_files(home)}"
    # No encrypted copy is kept either (owner decision, 2026-12-08), in the home or beside it.
    kept = sorted(p.name for p in world.home.user_home.iterdir() if p.name.startswith(".hermes."))
    kept += sorted(str(p.relative_to(home)) for p in home.rglob("*hermes-vault*"))
    assert not kept, f"encrypted copies or key material remain: {kept}"
    assert (home / "state.db").read_bytes().startswith(_SQLITE), "state.db is not a plain SQLite file"


def _default_package_chat(world: World, *args: str) -> dict:
    """The default package asked on the home; the first request it sent to the model."""
    package = _default_package(world)
    world.snapshots["started build"] = package
    world.cleanups.append(lambda: package.run(world.home, "gateway", "stop", timeout=60))
    before = len(world.model.main_requests())
    world.model.push(Text("Here is what we noted."))
    answered = package.run(world.home, "chat", *args, "--yolo", timeout=240)
    assert answered.returncode == 0, f"the default package failed on the home:\n{answered.output[-2000:]}"
    requests = world.model.main_requests()
    assert len(requests) > before, "the default package never reached the model"
    return requests[before]


@then(parsers.parse('the default Hermes package resumes "{session}" with its full history'))
def default_package_resumes(world: World, session: str) -> None:
    request = _default_package_chat(world, "--resume", world.snapshots["session_id"], "-q", "what did we note?")
    sent = json.dumps(request.get("messages", []))
    assert session in sent, f"the resumed session lost its first message {session!r}"
    assert world.snapshots["earlier answer"] in sent, "the resumed session lost the agent's earlier answer"


@then(parsers.parse('the default Hermes package recalls "{memory}"'))
def default_package_recalls(world: World, memory: str) -> None:
    request = _default_package_chat(world, "-q", "what do you remember about deploys?")
    system = json.dumps([m for m in request.get("messages", []) if m.get("role") == "system"])
    assert memory in system, f"the memory {memory!r} is not in the default package's prompt"


@then("decryption is refused with a reason the user can act on")
def decryption_refused(world: World) -> None:
    record = world.snapshots["setup"]
    said = " ".join(record["screen"].split())
    assert record["asked"], f"the user was never asked; problems: {_problems(world)}"
    assert "decrypt" in said.lower(), f"the user is not told decryption needs the unlock:\n{said[-1500:]}"
    assert "passphrase does not open" in said, f"the refusal does not say the passphrase was wrong:\n{said[-1500:]}"
    assert record["code"] not in (0, None), f"setup went on with a wrong passphrase:\n{said[-1500:]}"


def _opens_with(world: World, passphrase: str) -> None:
    world.snapshots["passphrase"] = passphrase
    before = len(world.model.main_requests())
    world.model.push(Text("still here"))
    opened = run_fork(world, "chat", "-q", "are you there?", "--yolo")
    assert opened.returncode == 0, f"the home does not open with {passphrase!r}:\n{opened.output[-2000:]}"
    assert len(world.model.main_requests()) > before, "the fork never reached the model"


@then(parsers.parse('the home is byte-for-byte unchanged and still opens with "{passphrase}"'))
def unchanged_and_opens(world: World, passphrase: str) -> None:
    before, after = world.snapshots["home_bytes"], home_bytes(world.home)
    changed = sorted(k for k in before.keys() | after.keys() if before.get(k) != after.get(k))
    assert not changed, f"the refused decryption changed {changed[:10]}"
    beside = sorted(p.name for p in world.home.path.parent.iterdir() if p.name.startswith(".hermes."))
    assert not beside, f"the refused decryption left {beside} beside the home"
    _opens_with(world, passphrase)


@then(parsers.parse('the home is still encrypted and opens with "{passphrase}"'))
def still_encrypted_and_opens(world: World, passphrase: str) -> None:
    record = world.snapshots["setup"]
    assert record["interrupted"], f"decryption was never interrupted; problems: {_problems(world)}"
    _opens_with(world, passphrase)  # the start that undoes the interrupted decryption
    home = world.home.path
    assert (home / ".hermes-vault").is_file(), "the home lost its key material"
    assert (home / "config.yaml").read_bytes().startswith(_ENVELOPE), "config.yaml is plaintext"
    assert not (home / "state.db").read_bytes().startswith(_SQLITE), "state.db is a plain SQLite file"
    session = world.snapshots["session"].encode()
    copies = [p for p in world.home.user_home.rglob("*") if p.is_file() and not p.name.startswith("terminal-")
              and session in p.read_bytes()]
    assert not copies, f"plaintext copies of the session were left behind: {copies[:5]}"


@then(parsers.parse('the session "{session}" is intact'))
def session_intact(world: World, session: str) -> None:
    before = len(world.model.main_requests())
    world.model.push(Text("Here is what we noted."))
    resumed = run_fork(world, "chat", "--resume", world.snapshots["session_id"], "-q", "what did we note?", "--yolo")
    assert resumed.returncode == 0, f"the session did not resume:\n{resumed.output[-2000:]}"
    sent = json.dumps(world.model.main_requests()[before].get("messages", []))
    assert session in sent and world.snapshots["earlier answer"] in sent, "the session lost part of its history"


@given(parsers.parse('an encrypted fork home with a session "{session}" that the user decrypted by answering "y" '
                     'at setup'))
def decrypted_fork_home(world: World, session: str) -> None:
    encrypted_home_with_session(world, "correct horse", session, None)
    _run_setup(world, answer="y", passphrases=(world.snapshots["passphrase"],))
    world.snapshots.pop("passphrase")  # the home no longer asks for one


@when("the user starts the default Hermes package on that home")
def default_package_starts(world: World) -> None:
    package = _default_package(world)
    world.snapshots["started build"] = package
    world.model.push(Text("hello again"))
    world.outcome = package.run(world.home, "chat", "-q", "hello again", "--yolo", timeout=240)
    world.cleanups.append(lambda: package.run(world.home, "gateway", "stop", timeout=60))


@given("an encrypted fork home")
def encrypted_fork_home(world: World) -> None:
    """An earlier fork build's encrypted home that the user has since worked in on this build: a session,
    then the machine shuts down (this build has no command that stops its idle runtime), so the home is
    at rest exactly as this build leaves it."""
    encrypted_home_with_session(world, "correct horse", "quarterly figures draft", None)
    running = home_processes(world.home)
    for proc in running:
        proc.terminate()
    _gone, alive = psutil.wait_procs(running, timeout=60)
    assert not alive, f"the fork's runtime did not shut down: {alive}"
    world.snapshots["home_bytes"] = home_bytes(world.home)


@then("nothing in the encrypted home is overwritten or deleted")
def encrypted_home_untouched(world: World) -> None:
    before, after = world.snapshots["home_bytes"], home_bytes(world.home)
    deleted = sorted(before.keys() - after.keys())
    overwritten = sorted(rel for rel in before.keys() & after.keys() if before[rel] != after[rel])
    said = world.outcome.output
    assert not deleted and not overwritten, (
        f"the default package deleted {deleted[:10]} and overwrote {overwritten[:10]}:\n{said[-1500:]}")
    assert world.outcome.returncode not in (0, None), f"the default package ran on the encrypted home:\n{said[-1500:]}"
    assert "encrypted" in said, f"the default package did not say the home is encrypted:\n{said[-1500:]}"

