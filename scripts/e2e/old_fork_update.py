#!/usr/bin/env python3
"""End-to-end proof that an install of an old fork build updates itself to a candidate release.

One run covers one old build (``--old``) and one kind of home (``--plain`` or ``--encrypted``):

1. A bare repository stands in for the fork's mirror. At install time its ``main`` is the old
   build; its objects are borrowed from the source repositories (alternates), nothing is copied.
2. The old build is installed the way that commit's own installer does it: a checkout of the
   mirror's ``main`` that the commit's ``scripts/install.sh`` (non-interactive) provisions.
3. The old build sets up the home: encryption with a passphrase typed at a terminal (or none),
   a model on the scripted fake provider (``tests/fakes/fake_llm_provider.py``) with a
   credential, a chat whose model saves a memory, and a skill the user wrote.
4. The release is published as on the real mirror: ``main`` becomes a merge commit whose parents
   are the mirror's old ``main`` and the candidate and whose tree is the candidate's, and an
   annotated tag (``--release-tag``) names it.
5. The OLD build runs its own ``hermes update`` in a real terminal; every passphrase prompt is
   answered by typing, every [y/N] / [Y/n] question with Enter.
6. Checks: the checkout is the release and its environment is provisioned; no post-update step is
   left owed; the new build opens the home (passphrase typed at the terminal), answers through the
   old credential, sees the memory and the skill, and resumes the old session; no passphrase or
   key reaches a process's argv or environment or any file under the user's home.

Prints one JSON object on stdout; progress goes to stderr. Needs git, bash and curl, and the
network for what provisioning downloads (uv, Python, wheels, Node packages); no LLM is used.

    python3 scripts/e2e/old_fork_update.py --old d34d74f273 --candidate . --encrypted --work /tmp/w
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import secrets
import select
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from tests.fakes.fake_llm_provider import FakeLLMServer, Response, Text, ToolCall

RELEASE_TAG = "v2.1.0"  # the release the candidate becomes (``--release-tag``)
MIRROR_MAIN = "e57ceda642"  # the mirror's main (v2.0.0) when the next release is published
OLD_TAGS = ("v1.0.1", "v1.1.0", "v2.0.0")  # published release tags an old install may already see
CREDENTIAL = "sk-oldupd-provider-credential-7f3a"
MEMORY = "deploys go through staging"
SESSION = "refactor billing"
SKILL = "oldupd-release-notes"
OLD_ANSWER = "Billing refactor planned"
INSTALL_TIMEOUT = 3600.0
UPDATE_TIMEOUT = 3600.0
COMMAND_TIMEOUT = 600.0
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_0-9=>]")
_PASSPHRASE_PROMPT = re.compile(r"(master password|passphrase)[^\n]*:\s*$", re.IGNORECASE)
_QUESTION = re.compile(r"\[(y/N|Y/n)\]\s*:?\s*$")
_SESSION_ID = re.compile(r"\b(\d{8}_\d{6}_[0-9a-f]{6,}|local-[0-9a-f]{16,})\b")  # pre-v2 ids, v2 ids
# A v2 build encrypts a home at `hermes setup`; past that question the user leaves the wizard (Esc).
_SETUP_WIZARD = re.compile(r"Setup Wizard")
# Lines the new build prints when a launch has to finish an update the updater left owed.
_OWED_AT_LAUNCH = ("finishing an interrupted source update", "completing source-update dependencies",
                   "source-update completion failed", "install out of sync")


def log(message: str) -> None:
    print(f"[old-fork-update] {message}", file=sys.stderr, flush=True)


def git(*args: str, cwd: Path | None = None, git_dir: Path | None = None, env: dict | None = None) -> str:
    command = ["git", *(["--git-dir", str(git_dir)] if git_dir else []), *args]
    result = subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8", timeout=600,
                            stdin=subprocess.DEVNULL, check=False)
    if result.returncode != 0:
        raise RuntimeError(f"{' '.join(command)} failed: {result.stderr.strip()}")
    return result.stdout.strip()


def plain(raw: bytes) -> str:
    return _ANSI.sub("", raw.decode("utf-8", "replace")).replace("\r", "")


@dataclass
class Layout:
    work: Path
    mirror: Path = field(init=False)
    user: Path = field(init=False)  # the OS home of the synthetic user
    home: Path = field(init=False)  # their Hermes home, at its default place
    install: Path = field(init=False)  # the checkout, where the installers put it
    logs: Path = field(init=False)

    def __post_init__(self) -> None:
        self.mirror = self.work / "mirror.git"
        self.user = self.work / "user"
        self.home = self.user / ".hermes"
        self.install = self.home / "hermes-agent"
        self.logs = self.work / "logs"


@dataclass
class Secrets:
    """What must never leave the processes that hold it: the passphrase and the master key."""

    values: dict[str, bytes] = field(default_factory=dict)

    def add_key(self, key: bytes) -> None:
        self.values["key-raw"] = key
        self.values["key-hex"] = key.hex().encode()
        self.values["key-HEX"] = key.hex().upper().encode()
        for name, encoded in (("key-b64", base64.b64encode(key)), ("key-b64url", base64.urlsafe_b64encode(key))):
            self.values[name] = encoded.rstrip(b"=")

    def found_in(self, data: bytes) -> list[str]:
        return [name for name, value in self.values.items() if value and value in data]


class Terminal:
    """A command typed at a real terminal (its controlling tty). Passphrase prompts are answered
    by typing *passphrase* (just Enter when there is none to give); [y/N] and [Y/n] questions with
    Enter (the offered default)."""

    def __init__(self, argv: list[str], env: dict[str, str], cwd: Path, transcript: Path,
                 passphrase: str, stdout_file: Path | None = None, leave_at: re.Pattern | None = None) -> None:
        import pty  # POSIX only, like this whole script

        # pty.fork: the child leads a session of its own whose controlling terminal is the pty.
        self._pid, self._primary = pty.fork()
        if self._pid == 0:
            try:
                os.chdir(cwd)
                if stdout_file is not None:  # `hermes ... > file`: prompts and errors still reach the terminal
                    os.dup2(os.open(stdout_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 1)
                os.execve(argv[0], argv, env)
            finally:
                os._exit(127)
        self._code: int | None = None
        self._raw = bytearray()
        self._answered_at = 0
        self.prompts: list[str] = []
        self._transcript = transcript
        self._passphrase = passphrase
        self._leave_at = leave_at  # a menu the user leaves with Esc

    def run(self, timeout: float) -> int | None:
        deadline = time.monotonic() + timeout
        quiet_since = time.monotonic()
        while time.monotonic() < deadline:
            ready, _, _ = select.select([self._primary], [], [], 0.2)
            chunk = self._read() if ready else b""
            if chunk:
                self._raw.extend(chunk)
                quiet_since = time.monotonic()
            elif ready:  # end of file: nothing holds the terminal open any more
                if self._exited(0.2):
                    break
            elif self._exited(0):
                break
            elif time.monotonic() - quiet_since > 0.3:
                self._answer_prompt()
        code = self._code
        if not self._exited(0):
            os.killpg(self._pid, signal.SIGKILL)  # windows-footgun: ok — a POSIX-only e2e script
            self._exited(30)
        os.close(self._primary)
        self._transcript.write_text(self.screen, encoding="utf-8")
        return code

    @property
    def screen(self) -> str:
        return plain(bytes(self._raw))

    def _exited(self, wait: float) -> bool:
        deadline = time.monotonic() + wait
        while self._code is None:
            done, status = os.waitpid(self._pid, os.WNOHANG)
            if done:
                self._code = os.waitstatus_to_exitcode(status)
            elif time.monotonic() >= deadline:
                return False
            else:
                select.select([], [], [], 0.05)
        return True

    def _read(self) -> bytes:
        try:
            return os.read(self._primary, 65536)
        except OSError:  # EIO: every writer of the terminal has exited
            return b""

    def _answer_prompt(self) -> None:
        tail = plain(bytes(self._raw[self._answered_at:]))
        if not tail.strip():
            return
        line = tail.rstrip("\n").rsplit("\n", 1)[-1]
        if _PASSPHRASE_PROMPT.search(tail):
            reply = self._passphrase.encode() + b"\r"
        elif _QUESTION.search(tail):
            reply = b"\r"
        elif self._leave_at is not None and self._leave_at.search(tail):
            reply = b"\x1b"
        else:
            return
        self.prompts.append(line.strip())
        os.write(self._primary, reply)
        self._answered_at = len(self._raw)


class LeakWatch(threading.Thread):
    """Samples every process of the synthetic user (``HOME`` in its environment) for a secret in
    its argv or environment while the watched phases run."""

    def __init__(self, user: Path, secrets: Secrets) -> None:
        super().__init__(name="leak-watch", daemon=True)
        self._marker = f"HOME={user}".encode()
        self._secrets = secrets
        self._stop_event = threading.Event()
        self.findings: list[dict] = []
        self.sampled: set[int] = set()

    def run(self) -> None:
        while not self._stop_event.is_set():
            self._sample()
            self._stop_event.wait(0.1)

    def stop(self) -> None:
        self._stop_event.set()
        self.join(timeout=10)

    def _sample(self) -> None:
        for name in os.listdir("/proc"):
            if not name.isdigit():
                continue
            try:
                environ = Path(f"/proc/{name}/environ").read_bytes()
                cmdline = Path(f"/proc/{name}/cmdline").read_bytes()
            except OSError:
                continue
            if self._marker not in environ.split(b"\0"):
                continue
            self.sampled.add(int(name))
            for where, data in (("argv", cmdline), ("environment", environ)):
                for secret in self._secrets.found_in(data):
                    finding = {"pid": int(name), "where": where, "secret": secret,
                               "argv0": cmdline.split(b"\0", 1)[0].decode("utf-8", "replace")}
                    if finding not in self.findings:
                        self.findings.append(finding)


class Run:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.layout = Layout(Path(args.work).resolve())
        self.encrypted = bool(args.encrypted)
        # Fresh per run: a literal in this file would sit in the released tree, under the scanned home.
        self.passphrase = f"oldupd {secrets.token_hex(12)}"
        self.secrets = Secrets({"passphrase": self.passphrase.encode()})
        self.port = _free_port()
        self.result: dict = {"old": None, "candidate": None, "home": "encrypted" if self.encrypted else "plain",
                             "checks": {}, "ok": False}
        self.release = ""
        self.session_id = ""

    # -- sources -------------------------------------------------------------------------------
    def resolve_sources(self) -> None:
        candidate = Path(self.args.candidate)
        candidate_repo = candidate.resolve() if candidate.exists() else Path(self.args.repo or REPO).resolve()
        source_repo = Path(self.args.repo).resolve() if self.args.repo else candidate_repo
        spec = "HEAD" if candidate.exists() else self.args.candidate
        self.candidate = git("rev-parse", "--verify", f"{spec}^{{commit}}", cwd=candidate_repo)
        self.old = git("rev-parse", "--verify", f"{self.args.old}^{{commit}}", cwd=source_repo)
        self.mirror_main = git("rev-parse", "--verify", f"{self.args.mirror_main}^{{commit}}", cwd=source_repo)
        self.object_dirs = list(dict.fromkeys(_objects_dir(repo) for repo in (source_repo, candidate_repo)))
        self.source_repo = source_repo
        dirty = bool(git("status", "--porcelain", "--untracked-files=no", cwd=candidate_repo)) if candidate.exists() else False
        self.result.update(old=self.old, candidate=self.candidate, candidate_dirty=dirty)
        self.tags = {}
        for tag in OLD_TAGS:
            try:
                target = git("rev-parse", "--verify", f"refs/tags/{tag}", cwd=source_repo)
            except RuntimeError:
                continue
            commit = git("rev-parse", f"{target}^{{commit}}", cwd=source_repo)
            if subprocess.run(["git", "merge-base", "--is-ancestor", commit, self.old], cwd=source_repo,
                              timeout=600, stdin=subprocess.DEVNULL, check=False).returncode == 0:
                self.tags[tag] = target

    def make_mirror(self) -> None:
        mirror = self.layout.mirror
        git("init", "--bare", "-q", str(mirror))
        (mirror / "objects" / "info" / "alternates").write_text(
            "".join(f"{path}\n" for path in self.object_dirs), encoding="utf-8")
        git("config", "uploadpack.allowFilter", "true", git_dir=mirror)
        git("update-ref", "refs/heads/main", self.old, git_dir=mirror)
        for tag, target in self.tags.items():
            git("update-ref", f"refs/tags/{tag}", target, git_dir=mirror)

    def publish_release(self) -> None:
        """The mirror's publication: main = merge(old main, candidate) with the candidate's tree,
        and the annotated release tag on it."""
        mirror = self.layout.mirror
        env = {**os.environ, "GIT_AUTHOR_NAME": "Hermes Release", "GIT_AUTHOR_EMAIL": "release@example.invalid",
               "GIT_COMMITTER_NAME": "Hermes Release", "GIT_COMMITTER_EMAIL": "release@example.invalid"}
        tree = git("rev-parse", f"{self.candidate}^{{tree}}", git_dir=mirror)
        self.release = git("commit-tree", tree, "-p", self.mirror_main, "-p", self.candidate,
                           "-m", f"Release {self.args.release_tag}", git_dir=mirror, env=env)
        git("tag", "-a", self.args.release_tag, "-m", f"Hermes Agent {self.args.release_tag}", self.release,
            git_dir=mirror, env=env)
        for tag, target in _all_old_tags(self.source_repo).items():
            git("update-ref", f"refs/tags/{tag}", target, git_dir=mirror)
        git("update-ref", "refs/heads/main", self.release, git_dir=mirror)
        self.result["release"] = self.release

    # -- the user's environment ----------------------------------------------------------------
    def env(self) -> dict[str, str]:
        user = self.layout.user
        env = {
            "HOME": str(user),
            "PATH": f"{user}/.local/bin:/usr/local/bin:/usr/bin:/bin",
            "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "TZ": "UTC", "TERM": "xterm-256color",
            "COLUMNS": "160", "LINES": "50", "USER": os.environ.get("USER", "user"),
            "HERMES_REPO_URL": f"file://{self.layout.mirror}",
            "HERMES_NO_UPDATE_CHECK": "1",
            # The synthetic home sits at $HOME/.hermes like a real user's; the builds' own guard
            # against a developer's live database would otherwise refuse it.
            "HERMES_STATE_DB_GUARD_BYPASS": "1",
            "GIT_CONFIG_NOSYSTEM": "1",
        }
        if not self.encrypted:
            # The old fork refuses a home without a vault unless this documented escape is set
            # (hermes_cli/vault_gate.py there); the new build ignores it.
            env["HERMES_ALLOW_NO_VAULT"] = "1"
        if self.args.uv_cache:
            env["UV_CACHE_DIR"] = str(Path(self.args.uv_cache).resolve())
        return env

    def hermes(self) -> str:
        for candidate in (self.layout.user / ".local/bin/hermes", self.layout.install / ".hermes/bin/hermes",
                          self.layout.install / "venv/bin/hermes"):
            if os.access(candidate, os.X_OK):
                return str(candidate)
        raise RuntimeError("the install published no hermes command")

    def terminal(self, name: str, *args: str, timeout: float = COMMAND_TIMEOUT, stdout_file: Path | None = None,
                 leave_at: re.Pattern | None = None) -> tuple[int | None, str, list[str]]:
        log(f"$ hermes {' '.join(args)}")
        transcript = self.layout.logs / f"{name}.txt"
        for number in range(2, 100):
            if not transcript.exists():
                break
            transcript = self.layout.logs / f"{name}-{number}.txt"
        session = Terminal([self.hermes(), *args], self.env(), self.layout.user, transcript,
                           self.passphrase if self.encrypted else "", stdout_file, leave_at)
        code = session.run(timeout)
        return code, session.screen, session.prompts

    def install_old(self) -> None:
        layout = self.layout
        layout.user.mkdir(parents=True)
        git("clone", "-q", "--no-checkout", "--reference", str(layout.mirror), "--branch", "main",
            f"file://{layout.mirror}", str(layout.install), env={**os.environ, **self.env()})
        git("checkout", "-q", "main", cwd=layout.install)
        script = layout.install / "scripts" / "install.sh"
        common = ["--dir", str(layout.install), "--hermes-home", str(layout.home), "--non-interactive",
                  "--skip-browser", "--skip-computer-use"]
        if (layout.install / "pm").is_dir():
            commands = [["bash", str(script), *common]]
        else:  # the pre-PM installer: its own stages, minus system packages and browser tooling
            commands = [["bash", str(script), "--stage", stage, *common]
                        for stage in ("venv", "python-deps", "path", "config", "complete")]
        with open(layout.logs / "install.txt", "ab") as output:
            for command in commands:
                log(f"installing: {' '.join(command[1:4])}")
                code = subprocess.run(command, cwd=layout.user, env=self.env(), stdin=subprocess.DEVNULL,
                                      stdout=output, stderr=subprocess.STDOUT, timeout=INSTALL_TIMEOUT,
                                      start_new_session=True, check=False).returncode
                if code != 0:
                    raise RuntimeError(f"the old installer failed ({code}); see {layout.logs / 'install.txt'}")

    def setup_home(self) -> None:
        if self.encrypted and not (self.layout.install / "pm").is_dir():
            # The pre-PM builds (v1.0.1) seal the installer's template .env, then their own dotenv
            # sanitizer rewrites the envelope as text on the next command, and every later command
            # (`hermes update` too) refuses the destroyed file. A user of such a build can only run it
            # without that file, which is what this home does.
            (self.layout.home / ".env").unlink(missing_ok=True)
            self.result["notes"] = ["the pre-PM build destroys a sealed .env; this home has none"]
        if self.encrypted:
            # Like a user encrypting a quiet home: what the installer left running (a runtime with its
            # kanban dispatcher) would change a database under the old build's migration.
            _stop_processes_of(self.layout.user)
            if self._v2_build():
                code, screen, _ = self.terminal("old-setup", "setup", leave_at=_SETUP_WIZARD)
                encrypted = code == 0 and (self.layout.home / ".hermes-vault").is_file()
            else:
                code, screen, _ = self.terminal("old-vault-init", "secure-vault", "init", "--yes")
                for _attempt in range(2):
                    if code == 0:
                        break
                    _stop_processes_of(self.layout.user)
                    code, screen, _ = self.terminal("old-vault-migrate", "secure-vault", "migrate", "--yes")
                encrypted = code == 0
            _require(encrypted, f"the old build could not encrypt the home:\n{screen[-2000:]}")
        for key, value in (("model.provider", "custom"), ("model.base_url", f"http://127.0.0.1:{self.port}/v1"),
                           ("model.default", "fake-model"), ("model.api_key", CREDENTIAL),
                           ("model.context_length", "128000"), ("agent.api_max_retries", "1")):
            code, screen, _ = self.terminal("old-config-set", "config", "set", key, value)
            _require(code == 0, f"`config set {key}` failed on the old build:\n{screen[-2000:]}")
        skill = self.layout.home / "skills" / "oldupd" / SKILL / "SKILL.md"
        skill.parent.mkdir(parents=True, exist_ok=True)
        skill.write_text(f"---\nname: {SKILL}\ndescription: Draft release notes from merged changes.\n---\n\n"
                         "# Release notes\n\nList the merged changes, newest first.\n", encoding="utf-8")
        script: list[Response] = [ToolCall("memory", {"action": "add", "target": "memory", "content": MEMORY}),
                                  Text(f"{OLD_ANSWER}: {SESSION}")]
        _stop_processes_of(self.layout.user)  # nothing of the old build left running between commands
        with FakeLLMServer(script, api_key=CREDENTIAL, port=self.port) as provider:
            code, screen, _ = self.terminal("old-chat", "chat", "-q", SESSION, "--yolo",
                                            stdout_file=self.layout.logs / "old-chat-answer.txt")
            _require(code == 0 and bool(provider.main_requests()), f"the old build's chat failed:\n{screen[-2000:]}")
        _stop_processes_of(self.layout.user)
        # v2 builds list one-shot sessions only with --all.
        code, screen, _ = self.terminal("old-sessions", "sessions", "list", *(["--all"] if self._v2_build() else []))
        found = _SESSION_ID.search(screen)
        if code != 0 or found is None:
            raise RuntimeError(f"the old build lists no session:\n{screen[-2000:]}")
        self.session_id = found.group(1)
        if self.encrypted:
            self.secrets.add_key(self._master_key())

    def _v2_build(self) -> bool:
        """The old build is a v2 fork build: it encrypts at `hermes setup` (no `secure-vault`)."""
        return (self.layout.install / "hermes_cli" / "setup_encryption.py").is_file()

    def _master_key(self) -> bytes:
        """The home's master key, derived from the passphrase (sent over stdin, never argv)."""
        code = ("import json,sys; sys.path.insert(0, sys.argv[1]); "
                "from hermes_security.passphrase import unlock_master_key; from pathlib import Path; "
                "meta = json.loads((Path(sys.argv[2]) / '.hermes-vault').read_text()); "
                "print(unlock_master_key(meta, sys.stdin.read()).hex())")
        for python in _pythons_with_cryptography(self.layout):
            done = subprocess.run([python, "-I", "-c", code, str(REPO), str(self.layout.home)], input=self.passphrase,
                                  capture_output=True, text=True, timeout=120, check=False)
            if done.returncode == 0 and re.fullmatch(r"[0-9a-f]{64}", done.stdout.strip()):
                return bytes.fromhex(done.stdout.strip())
        raise RuntimeError("no interpreter could derive the home's master key")

    # -- the update and what it left -----------------------------------------------------------
    def update(self) -> None:
        code, screen, prompts = self.terminal("update", "update", timeout=UPDATE_TIMEOUT)
        self.result["update"] = {"exit_code": code, "prompts": prompts, "tail": screen[-3000:]}
        head = git("rev-parse", "HEAD", cwd=self.layout.install)
        branch = git("rev-parse", "--abbrev-ref", "HEAD", cwd=self.layout.install)
        clean = not git("status", "--porcelain", "--untracked-files=no", cwd=self.layout.install)
        self.check("update_exit_0", code == 0, f"exit {code}")
        self.check("on_release", head == self.release and branch == "main", f"HEAD {head[:12]} on {branch}")
        self.check("checkout_clean", clean, "tracked files unchanged after the update")

    def owed(self) -> None:
        home = self.layout.home
        pending = sorted(str(path.relative_to(home)) for pattern in
                         ("installs/*/source-completion-pending", "installs/*/.repair-incomplete")
                         for path in home.glob(pattern))
        pending += [name for name in (".update-incomplete", ".lazy-refresh-incomplete")
                    if (self.layout.install / name).exists()]
        receipt = _newest_receipt(home)
        followups = [item.get("step") for item in (receipt or {}).get("followups") or []]
        self.result["receipt"] = {key: (receipt or {}).get(key) for key in ("outcome", "exit_code", "followups")}
        self.check("nothing_owed", not pending and not followups,
                   f"markers {pending or 'none'}; follow-ups {followups or 'none'}")
        self.check("receipt_success", (receipt or {}).get("outcome") == "success",
                   f"receipt outcome {(receipt or {}).get('outcome')}")

    def new_build_opens_home(self) -> None:
        """One-shot chats as a user runs them (`hermes chat -q ... > answer`): the passphrase is typed at
        the terminal, the answer goes to a file."""
        answer = self.layout.logs / "new-chat-answer.txt"
        with FakeLLMServer([Text("Noted: staging first.")], api_key=CREDENTIAL, port=self.port) as provider:
            code, screen, prompts = self.terminal("new-chat", "chat", "-q", "What do we know about deploys?",
                                                  "--yolo", stdout_file=answer)
            bodies = json.dumps(provider.main_requests())
        finished_at_launch = [line for line in _OWED_AT_LAUNCH if line in screen]
        self.check("first_launch_owes_nothing", not finished_at_launch,
                   f"the first launch said: {finished_at_launch}" if finished_at_launch else "nothing to finish")
        said = answer.read_text(encoding="utf-8-sig", errors="replace") if answer.exists() else ""
        asked = sum(1 for prompt in prompts if _PASSPHRASE_PROMPT.search(prompt))
        self.check("chat_answers_with_old_credential", code == 0 and "Noted: staging first." in said,
                   f"exit {code}; passphrase typed {asked} time(s)")
        self.check("memory_reaches_model", MEMORY in bodies, "the saved memory is in the model's context")
        with FakeLLMServer([Text("Resumed.")], api_key=CREDENTIAL, port=self.port) as provider:
            code, screen, _ = self.terminal("new-resume", "chat", "-q", "Continue.", "--resume", self.session_id,
                                            "--yolo", stdout_file=self.layout.logs / "new-resume-answer.txt")
            bodies = json.dumps(provider.main_requests())
        self.check("old_session_resumes", code == 0 and OLD_ANSWER in bodies and SESSION in bodies,
                   f"exit {code}; the old conversation is in the resumed request")
        code, screen, _ = self.terminal("new-skills", "skills", "list")
        self.check("skill_listed", code == 0 and SKILL in screen, f"exit {code}; `hermes skills list` names it")
        code, screen, _ = self.terminal("new-version", "--version")
        first = next((line.strip() for line in screen.splitlines() if line.strip()), "")
        self.check("runs_release", code == 0 and self.args.release_tag.removeprefix("v") in screen, first[:200])

    def scan_files(self) -> None:
        findings = []
        scanned = 0
        for path in _files(self.layout.user):
            try:
                data = path.read_bytes()
            except OSError:
                continue
            scanned += 1
            for secret in self.secrets.found_in(data):
                findings.append({"file": str(path.relative_to(self.layout.user)), "secret": secret})
        self.result["files_scanned"] = scanned
        self.check("no_secret_in_files", not findings, json.dumps(findings[:20]) if findings else f"{scanned} files")

    def check(self, name: str, passed: bool, detail: str) -> None:
        self.result["checks"][name] = {"ok": bool(passed), "detail": detail}
        log(f"{'PASS' if passed else 'FAIL'} {name}: {detail}")

    def prepare(self) -> None:
        """Install the old build and set up its home, or reuse a work directory a ``--stop-after-setup``
        run left (copied back by the caller), with the release unpublished again."""
        state = self.layout.work / "setup.json"
        if self.args.reuse_setup:
            saved = json.loads(state.read_text(encoding="utf-8-sig"))
            self.port, self.session_id, self.passphrase = saved["port"], saved["session_id"], saved["passphrase"]
            self.secrets.values["passphrase"] = self.passphrase.encode()
            git("update-ref", "refs/heads/main", self.old, git_dir=self.layout.mirror)
            subprocess.run(["git", "--git-dir", str(self.layout.mirror), "tag", "-d", self.args.release_tag],
                           capture_output=True, timeout=60, stdin=subprocess.DEVNULL, check=False)
            if self.encrypted:
                self.secrets.add_key(self._master_key())
            return
        self.make_mirror()
        log(f"installing {self.old[:10]} into {self.layout.install}")
        self.install_old()
        log("setting up the home with the old build")
        self.setup_home()
        # Debugging only (--reuse-setup); outside the scanned home.
        state.write_text(json.dumps({"port": self.port, "session_id": self.session_id,
                                     "passphrase": self.passphrase}), encoding="utf-8")

    def execute(self) -> dict:
        self.layout.logs.mkdir(parents=True, exist_ok=True)
        self.resolve_sources()
        self.prepare()
        if self.args.stop_after_setup:
            self.result["ok"] = True
            return self.result
        self.publish_release()
        log(f"published {self.args.release_tag} = {self.release[:12]}; running the old build's `hermes update`")
        watch = LeakWatch(self.layout.user, self.secrets)
        watch.start()
        try:
            self.update()
            self.owed()
            self.new_build_opens_home()
        finally:
            watch.stop()
        self.check("no_secret_in_argv_or_environment", not watch.findings,
                   json.dumps(watch.findings[:20]) if watch.findings else f"{len(watch.sampled)} processes sampled")
        self.scan_files()
        self.result["ok"] = all(item["ok"] for item in self.result["checks"].values())
        return self.result


def _stop_processes_of(user: Path) -> None:
    """Stop every process of the synthetic user (``HOME`` in its environment), then reap nothing more."""
    marker = f"HOME={user}".encode()
    for name in os.listdir("/proc"):
        try:
            if name.isdigit() and marker in Path(f"/proc/{name}/environ").read_bytes().split(b"\0"):
                os.kill(int(name), signal.SIGKILL)  # windows-footgun: ok — a POSIX-only e2e script
        except (OSError, ProcessLookupError):
            continue


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _objects_dir(repo: Path) -> Path:
    common = Path(git("rev-parse", "--git-common-dir", cwd=repo))
    return (common if common.is_absolute() else repo / common).resolve() / "objects"


def _all_old_tags(repo: Path) -> dict[str, str]:
    found = {}
    for tag in OLD_TAGS:
        try:
            found[tag] = git("rev-parse", "--verify", f"refs/tags/{tag}", cwd=repo)
        except RuntimeError:
            continue
    return found


def _pythons_with_cryptography(layout: Layout) -> list[str]:
    # The install's own venv, PM generations (``gen-*``) or, for the last fork builds, PM environments.
    candidates = [layout.install / "venv/bin/python", *sorted(layout.home.glob("installs/*/gen-*/venv/bin/python")),
                  *sorted(layout.home.glob("installs/*/*/gen-*/venv/bin/python")),
                  *sorted(layout.home.glob("installs/*/environments/*/venv/bin/python")), Path(sys.executable)]
    return [str(path) for path in candidates if path.exists()]


def _newest_receipt(home: Path) -> dict | None:
    receipts = sorted((home / "logs" / "update_receipts").glob("*.json"), key=lambda path: path.stat().st_mtime)
    for path in reversed(receipts):
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and data.get("update_id"):
            return data
    return None


def _files(root: Path):
    for directory, subdirs, names in os.walk(root):
        here = Path(directory)
        if here.name == ".git":
            subdirs[:] = [name for name in subdirs if name != "objects"]
        for name in names:
            path = here / name
            if path.is_file() and not path.is_symlink():
                yield path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--old", required=True, help="the old fork build installed first (a commit)")
    parser.add_argument("--candidate", required=True, help="the release candidate: a checkout path (its HEAD) or a commit")
    kind = parser.add_mutually_exclusive_group(required=True)
    kind.add_argument("--encrypted", action="store_true", help="the old build encrypts the home with a passphrase")
    kind.add_argument("--plain", action="store_true", help="the home stays plain")
    parser.add_argument("--work", required=True, help="an empty directory for the mirror, the user's home and logs")
    parser.add_argument("--repo", help="the repository holding the old commits (default: the candidate checkout)")
    parser.add_argument("--mirror-main", default=MIRROR_MAIN, help="the mirror's main when the release is published")
    parser.add_argument("--release-tag", default=RELEASE_TAG, help="the annotated tag the release is published as")
    parser.add_argument("--uv-cache", help="a uv cache directory shared between runs (default: uv's own)")
    parser.add_argument("--keep", action="store_true", help="keep the installed home (default: only logs are kept)")
    parser.add_argument("--stop-after-setup", action="store_true",
                        help="debugging: stop once the old build has set up its home (implies --keep)")
    parser.add_argument("--reuse-setup", action="store_true",
                        help="debugging: --work holds a copy of a --stop-after-setup run; start at the update")
    args = parser.parse_args(argv)
    args.keep = args.keep or args.stop_after_setup
    work = Path(args.work)
    if not args.reuse_setup and work.exists() and any(work.iterdir()):
        parser.error(f"{work} is not empty")
    run = Run(args)
    try:
        result = run.execute()
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        run.result["error"] = str(exc)
        result = run.result
    finally:
        if not args.keep:
            shutil.rmtree(run.layout.user, ignore_errors=True)
    print(json.dumps(result, indent=2))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
