"""Make the committed fixture: an encrypted home created by the old fork build 395a0c5af1.

Run from the repository root with this checkout's test interpreter, pointing ``--old-python`` at an
interpreter whose environment holds the old build's dependencies (``source ./activate`` in a
checkout of 395a0c5af1 provisions one; it is the test environment's ``venv/bin/python``):

    python tests/acceptance/fixtures/make_old_fork_home.py --old-python /path/to/venv/bin/python

Everything goes through the old build's own commands in a real terminal: ``secure-vault init``,
``config set`` (the model, a browser backend choice, and a credential for LiteLLM, a provider the
normalized build no longer offers), a ``chat`` whose model saves a memory, and ``config migrate``,
which stamps the settings with the old build's version 52. The home's encrypted config names a
fake provider on FIXTURE_PORT, so the acceptance steps serve their fake model there.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tarfile
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from tests.acceptance.drivers.builds import Home, default_package
from tests.acceptance.drivers.terminal import TerminalSession
from tests.fakes.fake_llm_provider import FakeLLMServer, Text, ToolCall

OLD_BUILD = "395a0c5af1"
FIXTURE_PORT = 47811
PASSPHRASE = "correct horse"
SESSION = "refactor billing"
MEMORY = "deploys go through staging"
CREDENTIAL = "sk-old-fork-home-credential"
SETTINGS_VERSION = 52
BROWSER_BACKEND = "browser-use"  # the old build's Browser Use mode; the default package's 52 retires the key
RETIRED_PROVIDER, RETIRED_ENV, RETIRED_CREDENTIAL = "LiteLLM", "LITELLM_API_KEY", "sk-old-fork-litellm-credential"
ARCHIVE = Path(__file__).with_name(f"old-fork-home-{OLD_BUILD}.tar.gz")
MANIFEST = Path(__file__).with_name(f"old-fork-home-{OLD_BUILD}.json")
_LEFT_OUT = ("installs", "cache", "audio_cache", "image_cache")


def _with_password(build, home: Home, *args: str, answers: int = 1, timeout: float = 300) -> str:
    """Run ``hermes *args`` in a terminal, answering each master-password prompt."""
    session = TerminalSession(build, home, *args)
    try:
        for answered in range(answers):
            prompts = len(re.findall(r"master password:", session.screen, re.IGNORECASE))
            deadline_hit = not session.wait_for(r"master password:\s*$", timeout=timeout)
            if deadline_hit or len(re.findall(r"master password:", session.screen, re.IGNORECASE)) <= prompts - 1:
                raise RuntimeError(f"no password prompt {answered + 1} for {args}:\n{session.screen[-2000:]}")
            session.type_line(PASSPHRASE)
            session.settle(quiet=1.0, timeout=30)
        code = session.wait_exit(timeout)
        if code != 0:
            raise RuntimeError(f"`hermes {' '.join(args)}` ended with {code}:\n{session.screen[-2000:]}")
        return session.screen
    finally:
        session.close()


def _with_password_declining(build, home: Home, *args: str, timeout: float = 300) -> str:
    """Run ``hermes *args``, answering the master-password prompt and declining every [y/N] offer."""
    session = TerminalSession(build, home, *args)
    try:
        if not session.wait_for(r"master password:\s*$", timeout=timeout):
            raise RuntimeError(f"no password prompt for {args}:\n{session.screen[-2000:]}")
        session.type_line(PASSPHRASE)
        answered, deadline = 0, time.monotonic() + timeout
        while session.wait_exit(1) is None and time.monotonic() < deadline:
            offers = len(re.findall(r"\[y/N\]:", session.screen))
            if offers > answered and re.search(r"\[y/N\]:\s*$", session.screen):
                answered = offers
                session.type_line("")
        code = session.wait_exit(1)
        if code != 0:
            raise RuntimeError(f"`hermes {' '.join(args)}` ended with {code}:\n{session.screen[-2000:]}")
        return session.screen
    finally:
        session.close()


def make(old_python: str) -> None:
    work = Path(tempfile.mkdtemp(prefix="old-fork-home-"))
    build = default_package(OLD_BUILD, work / "builds", python=old_python, name=f"fork {OLD_BUILD}")
    home = Home(work / "user" / ".hermes", work / "user")
    home.user_home.mkdir(parents=True)
    _with_password(build, home, "secure-vault", "init", "--yes", answers=2)
    for key, value in (("model.provider", "custom"), ("model.base_url", f"http://127.0.0.1:{FIXTURE_PORT}/v1"),
                       ("model.default", "fake-model"), ("model.api_key", CREDENTIAL),
                       ("model.context_length", "128000"), ("browser.backend", BROWSER_BACKEND),
                       (RETIRED_ENV, RETIRED_CREDENTIAL)):
        _with_password(build, home, "config", "set", key, value)
    with FakeLLMServer([ToolCall("memory", {"target": "memory", "operations": [{"action": "add", "content": MEMORY}]}),
                        Text(f"Billing refactor planned: {SESSION}")], port=FIXTURE_PORT):
        _with_password(build, home, "chat", "-q", SESSION, "--yolo")
    listing = _with_password(build, home, "sessions", "list")
    found = re.search(r"\b(\d{8}_\d{6}_[0-9a-f]+)\b", listing)
    if not found:
        raise RuntimeError(f"the old build lists no session:\n{listing[-2000:]}")
    _with_password_declining(build, home, "config", "migrate")
    stamp = _with_password(build, home, "config", "get", "_config_version")
    if not re.search(rf"^\s*{SETTINGS_VERSION}\s*$", stamp, re.MULTILINE):
        raise RuntimeError(f"the old build did not stamp its settings {SETTINGS_VERSION}:\n{stamp[-2000:]}")
    with tarfile.open(ARCHIVE, "w:gz") as tar:
        for path in sorted(home.path.iterdir()):
            if path.name not in _LEFT_OUT and not path.name.endswith(".lock"):
                tar.add(path, arcname=f".hermes/{path.name}")
    MANIFEST.write_text(json.dumps({
        "build": OLD_BUILD, "passphrase": PASSPHRASE, "session": SESSION, "session_id": found.group(1),
        "memory": MEMORY, "credential": CREDENTIAL, "provider_port": FIXTURE_PORT,
        "settings_version": SETTINGS_VERSION, "browser_backend": BROWSER_BACKEND,
        "retired_provider": RETIRED_PROVIDER, "retired_credential_env": RETIRED_ENV,
        "retired_credential": RETIRED_CREDENTIAL,
    }, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {ARCHIVE.relative_to(REPO)} and {MANIFEST.relative_to(REPO)}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--old-python", required=True)
    make(parser.parse_args().old_python)
