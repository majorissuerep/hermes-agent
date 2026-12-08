"""What a qualification does on one machine, typed at its terminal: install, first chat, each origin's
home, and the way back to the default package. Every finding comes from what the fake model was sent
(the oracle) or what the terminal showed, never from the program's own report of success."""

from __future__ import annotations

import json
import re
import shlex
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from scripts.e2e.qual_container import INPUTS, USER_HOME, Container
from tests.acceptance.drivers.origin_homes import SKILL_MARK, KnownContents
from tests.acceptance.drivers.terminal import TerminalSession
from tests.fakes.fake_llm_provider import MODEL_ID, OFFER_VERSION, FakeLLMServer, Text, ToolCall

UNLOCK_PROMPT = r"(passphrase|password)[^\n]*:\s*$"
# Install-owned parts of a home that has the installer's default layout; an origin's data goes
# around them, as a user's existing home holds an install the fork's installer put there.
_INSTALL_PARTS = ("hermes-agent", "tools", "installs")
_ANSWER_WAIT_S = 240
_READY = r"❯[^\n]*\n[─\s]*\n?\s*☤"
# A first interactive start on a home that never answered the shared-metrics offer asks; the user
# keeps the preselected "No thanks".
_METRICS_OFFER = r"Help improve Hermes\?"
# What a build says on the terminal about its own trouble (``hermes: ...``), kept for the report.
_WARNING = re.compile(r"^hermes: .*$", re.MULTILINE)
# Where the install-owned parts of the home wait while a default package makes a home: that package
# runs as it would on a machine without the fork.
_ASIDE = f"{USER_HOME}/.qual-install-aside"


class Machine:
    """A qualification container and the evidence its terminals leave."""

    def __init__(self, container: Container, evidence: Path) -> None:
        self.container, self.evidence = container, evidence
        self._sessions = 0
        self.passphrase: str | None = None  # of the home in place
        self.warnings: list[str] = []

    def terminal(self, label: str, *args: str) -> TerminalSession:
        self._sessions += 1
        return self.container.terminal(self.evidence / "terminals" / f"{self._sessions:02d}-{label}", *args)

    def command(self, label: str, *args: str, timeout: float = 300) -> tuple[int | None, str]:
        """``args`` typed at a terminal, answering the unlock prompt for the home in place."""
        session = self.terminal(label, *args)
        try:
            if self.passphrase and session.wait_for(UNLOCK_PROMPT, timeout=120):
                session.type_line(self.passphrase)
            return session.wait_exit(timeout), session.screen
        finally:
            self._close(session)

    def _close(self, session: TerminalSession) -> None:
        session.close()
        self.warnings += [line.strip() for line in _WARNING.findall(session.screen) if line.strip() not in self.warnings]

    @contextmanager
    def interactive(self, label: str, *args: str) -> Iterator[TerminalSession]:
        """The interactive session (``hermes`` with *args*), unlocked and ready for input; left with /exit."""
        session = self.terminal(label, "hermes", *args)
        try:
            if self.passphrase and session.wait_for(UNLOCK_PROMPT, timeout=120):
                session.type_line(self.passphrase)
            if session.wait_for(f"{_READY}|{_METRICS_OFFER}", 240) and re.search(_METRICS_OFFER, session.screen):
                session.type_line("")
            session.wait_until_ready(240)
            yield session
            session.type_line("/exit")
            session.wait_exit(60)
        finally:
            self._close(session)


def _ask(session: TerminalSession, model: FakeLLMServer, question: str, *responses) -> bool:
    """Type *question*; True once the model's last scripted answer is on screen."""
    model.push(*responses)
    session.type_line(question)
    return session.wait_for(re.escape(responses[-1].text), _ANSWER_WAIT_S)


def _messages(request: dict) -> list[dict]:
    return request.get("body", {}).get("messages", [])


def _system(request: dict) -> str:
    return json.dumps([m for m in _messages(request) if m.get("role") == "system"])


def _posted(model: FakeLLMServer, since: int) -> list[dict]:
    return [r for r in model.requests[since:] if r.get("body") is not None]


def _credential_sent(model: FakeLLMServer, since: int, credential: str) -> dict:
    keys = sorted({r.get("auth", "") for r in _posted(model, since)})
    return {"found": keys == [f"Bearer {credential}"], "sent": [k[:12] + "…" for k in keys]}


# The fresh install --------------------------------------------------------------------------------


def fresh_install(machine: Machine, mirror: Path, install_sh: Path, model: FakeLLMServer) -> dict:
    """The candidate's installer from the stand-in mirror, then a first chat at the terminal."""
    box = machine.container
    box.put(mirror, f"{INPUTS}/mirror.git")
    box.put(install_sh, f"{INPUTS}/install.sh")
    installed = box.user(f"bash {INPUTS}/install.sh --channel stable --skip-browser --skip-computer-use"
                         f" > {INPUTS}/install.log 2>&1", env={"HERMES_REPO_URL": f"file://{INPUTS}/mirror.git"},
                         timeout=2700, check=False)
    box.fetch(f"{INPUTS}/install.log", machine.evidence / "install.log")
    result = {"installed": installed.returncode == 0, "first_chat": False, "credential": False}
    if not result["installed"]:
        return result | {"detail": f"install.sh exited {installed.returncode}"}
    _code, shown = machine.command("version", "hermes", "--version")
    result["version"] = next((line.strip() for line in shown.splitlines() if "Hermes" in line), shown.strip()[-200:])
    credential = "sk-qualification-fresh-install"
    for key, value in (("model.provider", "custom"), ("model.base_url", model.base_url), ("model.default", MODEL_ID),
                       ("model.api_key", credential), ("telemetry.shared_metrics.enabled", "false"),
                       ("telemetry.shared_metrics.send", "false"),
                       ("telemetry.shared_metrics.offer_version", str(OFFER_VERSION))):
        code, shown = machine.command("config-set", "hermes", "config", "set", key, value)
        if code != 0:
            return result | {"detail": f"`hermes config set {key}` exited {code}: {shown[-500:]}"}
    since = len(model.requests)
    with machine.interactive("first-chat") as session:
        result["first_chat"] = _ask(session, model, "hello from a fresh install",
                                    Text("Welcome: the fresh install answers."))
    result["credential"] = _credential_sent(model, since, credential)["found"]
    return result


# A home from an origin ----------------------------------------------------------------------------


def stop_runtime(machine: Machine) -> None:
    """The user quits the build's on-demand runtime before the home changes hands."""
    machine.command("gateway-stop", "hermes", "gateway", "stop", timeout=180)


def _clear_home(machine: Machine) -> None:
    keep = " ".join(f"! -name {part}" for part in _INSTALL_PARTS)
    machine.container.user(f"find {USER_HOME}/.hermes -mindepth 1 -maxdepth 1 {keep} -exec rm -rf {{}} +")


def _copy_into_home(machine: Machine, name: str, home: Path) -> None:
    staged = f"{INPUTS}/homes/{name}"
    machine.container.user(f"mkdir -p {INPUTS}/homes")
    machine.container.put(home, staged)
    keep = " ".join(f"! -name {part}" for part in _INSTALL_PARTS)
    machine.container.user(f"find {staged} -mindepth 1 -maxdepth 1 {keep} -exec cp -a {{}} {USER_HOME}/.hermes/ \\;")


def place_home(machine: Machine, origin: str, home: Path, passphrase: str | None) -> None:
    """Put a home made elsewhere (the old fork's fixture) at ~/.hermes around the install."""
    stop_runtime(machine)
    _clear_home(machine)
    _copy_into_home(machine, origin, home)
    machine.passphrase = passphrase


def _new_session_checks(machine: Machine, model: FakeLLMServer, known: KnownContents) -> dict:
    since = len(model.requests)
    found: dict[str, object] = {}
    with machine.interactive("new-session") as session:
        found["answered"] = _ask(session, model, "hello again", Text("Noted: hello again."))
        first = next((r for r in _posted(model, since) if r.get("kind") == "main"), None)
        found["memory"] = bool(first) and known.memory in _system(first)
        before_skill = len(model.requests)
        found["skill_ran"] = _ask(session, model, "write the weekly report",
                                  ToolCall("skill_view", {"name": known.skill}), Text("Weekly report written."))
        found["skill_loaded"] = SKILL_MARK in json.dumps([_messages(r) for r in _posted(model, before_skill)])
    return found


def _resume_check(machine: Machine, model: FakeLLMServer, known: KnownContents) -> dict:
    since = len(model.requests)
    with machine.interactive("resume", "--resume", known.session_id) as session:
        answered = _ask(session, model, "what did we plan?", Text("Here is what we planned."))
    sent = json.dumps([_messages(r) for r in _posted(model, since) if r.get("kind") == "main"])
    return {"answered": answered, "first_message": known.session in sent, "earlier_answer": known.earlier_answer in sent}


def origin_checks(machine: Machine, model: FakeLLMServer, known: KnownContents) -> dict:
    """Session (resumed with history), memory (in the prompt), skill (listed and loads) and credential
    (the provider's auth header), each found or not, for the home in place."""
    since, warned = len(model.requests), len(machine.warnings)
    fresh = _new_session_checks(machine, model, known)
    resumed = _resume_check(machine, model, known)
    _code, listed = machine.command("skills-list", "hermes", "skills", "list")
    credential = _credential_sent(model, since, known.credential)
    return {
        "session": resumed["answered"] and resumed["first_message"] and resumed["earlier_answer"],
        "memory": bool(fresh["memory"]),
        "skill": known.skill in listed and fresh["skill_ran"] and fresh["skill_loaded"],
        "credential": credential["found"],
        "detail": {"new session": fresh, "resumed session": resumed, "skill listed": known.skill in listed,
                   "credentials sent": credential["sent"], "terminal warnings": machine.warnings[warned:]},
    }


# The default package --------------------------------------------------------------------------------


_RESUME = re.compile(r"--resume\s+(\S+)")


def _package_python(machine: Machine) -> str:
    """An interpreter for default-package releases outside the fork's install (as the acceptance builds
    run a release on the checkout's test interpreter): the install's Python and packages, copied."""
    venv = f"{INPUTS}/package-venv"
    if machine.container.user(f"test -x {venv}/bin/python", check=False).returncode == 0:
        return f"{venv}/bin/python"
    install_python = f"$(ls -t {USER_HOME}/.hermes/installs/*/environments/*/venv/bin/python | head -1)"
    machine.container.user(
        f"set -e; py={install_python}; base=$($py -c 'import sys; print(sys.base_prefix)');"
        f" site=$($py -c 'import sysconfig; print(sysconfig.get_paths()[\"purelib\"])');"
        f" cp -a \"$base\" {INPUTS}/package-python; cp -a \"$site\" {INPUTS}/package-site;"
        f" {INPUTS}/package-python/bin/python3 -m venv --without-pip {venv};"
        f" echo {INPUTS}/package-site > $({venv}/bin/python -c 'import sysconfig; print(sysconfig.get_paths()[\"purelib\"])')/qual-packages.pth",
        timeout=900)
    return f"{venv}/bin/python"


class DefaultPackage:
    """A default-package release on the machine: its released tree, run on the install's dependencies
    (as the acceptance builds run a release on the checkout's), from a terminal."""

    def __init__(self, machine: Machine, tag: str, tree: Path) -> None:
        self.machine, self.tag = machine, tag
        self.tree = f"{INPUTS}/default-{tag}"
        machine.container.put(tree, self.tree)
        self.python = _package_python(machine)

    def run(self, label: str, *args: str) -> tuple[int | None, str]:
        """``hermes *args``, its answer to a file (on a terminal, ``chat -q`` would stay open as an
        interactive session); the exit code and everything it printed."""
        answer = f"{INPUTS}/{self.tag}-{label}.txt"
        line = " ".join(shlex.quote(a) for a in args)
        code, screen = self.machine.command(
            f"{self.tag}-{label}", "bash", "-c", f"cd {USER_HOME} && PYTHONPATH={shlex.quote(self.tree)}"
                                                 f" exec {shlex.quote(self.python)} -m hermes_cli.main {line} > {answer}")
        kept = self.machine.evidence / "answers" / f"{self.tag}-{label}.txt"
        self.machine.container.fetch(answer, kept)
        return code, kept.read_text(encoding="utf-8-sig", errors="replace") + screen

    def checked(self, label: str, *args: str) -> str:
        code, output = self.run(label, *args)
        if code != 0:
            raise RuntimeError(f"default package {self.tag} `{' '.join(args[:3])}` exited {code}: {output[-1500:]}")
        return output


def make_package_home(package: DefaultPackage, model: FakeLLMServer, seed: Path, contents: dict) -> KnownContents:
    """The release makes the user's home at ~/.hermes on this machine (a moved home is another home to
    the sessions in it), as it would before the fork was installed there: seeded with its model settings
    and a skill, it stores the credential, holds a session whose model saves the memory, and is quit."""
    machine = package.machine
    stop_runtime(machine)
    parts = " ".join(_INSTALL_PARTS)
    machine.container.user(f"set -e; mkdir -p {_ASIDE}; cd {USER_HOME}/.hermes; mv {parts} {_ASIDE}/;"
                           f" find . -mindepth 1 -maxdepth 1 -exec rm -rf {{}} +")
    try:
        _copy_into_home(machine, f"seed-{package.tag}", seed)
        machine.passphrase = None
        return _package_holds_contents(package, model, contents)
    finally:
        # Whatever the release kept in those places is its own install's, which the fork's replaces.
        machine.container.user(f"set -e; cd {USER_HOME}/.hermes; rm -rf {parts}; cd {_ASIDE}; mv {parts} {USER_HOME}/.hermes/")


def _package_holds_contents(package: DefaultPackage, model: FakeLLMServer, contents: dict) -> KnownContents:
    package.checked("store-credential", "config", "set", "model.api_key", contents["credential"])
    answer = f"Itinerary drafted for: {contents['session']}"
    model.push(ToolCall("memory", {"target": "user", "operations": [
        {"action": "add", "content": f"User {contents['memory']}"}]}), Text(answer))
    found = _RESUME.search(package.checked("hold-session", "chat", "-q", contents["session"], "--yolo"))
    if not found:
        raise RuntimeError(f"default package {package.tag} printed no session id")
    package.checked("quit", "gateway", "stop")
    return KnownContents(session_id=found.group(1), earlier_answer=answer, **contents)


def return_to_default(package: DefaultPackage, model: FakeLLMServer, known: KnownContents) -> dict:
    """After the candidate (and ``hermes gateway stop``), the default package opens the home with its data."""
    since = len(model.requests)
    model.push(Text("The default package recalls the plan."))
    code, _ = package.run("resume", "chat", "--resume", known.session_id, "-q", "what did we plan?", "--yolo")
    sent = json.dumps([_messages(r) for r in _posted(model, since) if r.get("kind") == "main"])
    new_since = len(model.requests)
    model.push(Text("The default package says hello."))
    new_code, _ = package.run("new-session", "chat", "-q", "hello", "--yolo")
    first = next((r for r in _posted(model, new_since) if r.get("kind") == "main"), None)
    package.run("gateway-stop", "gateway", "stop")
    return {
        "opened": code == 0 and new_code == 0,
        "session": code == 0 and known.session in sent and known.earlier_answer in sent,
        "memory": bool(first) and known.memory in _system(first),
        "credential": _credential_sent(model, since, known.credential)["found"],
        "detail": {"default package": package.tag, "resume exit": code, "new session exit": new_code},
    }
