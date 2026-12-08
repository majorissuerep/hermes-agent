"""An interactive ``hermes`` session in a real pseudo-terminal, typed into like a user would.

While the session runs, a watcher samples the session's process tree for listening inet
sockets, so a scenario can tell whether the session opened a network listener.
"""

from __future__ import annotations

import os
import re
import select
import signal
import subprocess
import threading
import time

import psutil

from tests.acceptance.drivers.builds import Build, Home

# Cursor moves (up/down/left/right, absolute position, erase) separate text drawn at different places on
# the screen; dropping them would glue a status-bar digit onto the answer printed next to it.
_CURSOR_MOVE = re.compile(r"\x1b\[[0-9;?]*[ABCDEFGHJKf]")
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_0-9=>]")


def plain(text: str) -> str:
    return _ANSI.sub("", _CURSOR_MOVE.sub("\n", text)).replace("\r", "")


class TerminalSession:
    """``hermes *args`` typed at a terminal. With *stdout_to_file*, its standard output goes to a
    file instead (``hermes chat -q ... > answer.txt``): prompts and errors still reach the screen."""

    def __init__(self, build: Build, home: Home, *args: str, stdout_to_file: bool = False) -> None:
        self._primary, replica = os.openpty()
        os.set_blocking(self._primary, False)
        env = build.environment(home) | {"COLUMNS": "120", "LINES": "40"}
        env.pop("NO_COLOR", None)
        self._stdout_file = home.user_home / "terminal-stdout.txt" if stdout_to_file else None
        stdout = open(self._stdout_file, "wb") if self._stdout_file else replica
        try:
            self._process = subprocess.Popen(
                build.command(*args), cwd=home.user_home, env=env,
                stdin=replica, stdout=stdout, stderr=replica, start_new_session=True, close_fds=True,
            )
        finally:
            if self._stdout_file:
                stdout.close()
        os.close(replica)
        self._transcript = home.user_home / "terminal-transcript.txt"
        self._raw = bytearray()
        self.listeners: set[tuple[str, int, int]] = set()  # (address, port, pid)
        self._stopped = threading.Event()
        self._watcher = threading.Thread(target=self._watch_listeners, daemon=True)
        self._watcher.start()

    @property
    def screen(self) -> str:
        return plain(self._raw.decode("utf-8", "replace"))

    @property
    def stdout(self) -> str:
        """What went to the standard output file (empty unless *stdout_to_file*)."""
        if self._stdout_file is None or not self._stdout_file.is_file():
            return ""
        return self._stdout_file.read_text(encoding="utf-8", errors="replace")

    def _pump(self, wait: float) -> None:
        ready, _, _ = select.select([self._primary], [], [], wait)
        if not ready:
            return
        try:
            chunk = os.read(self._primary, 65536)
        except (BlockingIOError, OSError):
            return
        self._raw.extend(chunk)

    def wait_for(self, pattern: str, timeout: float, *, after: str = "") -> bool:
        """Wait until *pattern* shows on screen (only past the last *after*, when given)."""
        deadline = time.monotonic() + timeout
        compiled = re.compile(pattern, re.IGNORECASE)

        def shown() -> bool:
            screen = self.screen
            return bool(compiled.search(screen.rsplit(after, 1)[-1] if after else screen))

        while time.monotonic() < deadline:
            if shown():
                return True
            if self._process.poll() is not None:
                self._pump(0.2)
                return shown()
            self._pump(0.2)
        return False

    def settle(self, quiet: float = 1.5, timeout: float = 30.0) -> None:
        """Read until the screen has been quiet for *quiet* seconds."""
        deadline = time.monotonic() + timeout
        last, last_change = len(self._raw), time.monotonic()
        while time.monotonic() < deadline:
            self._pump(0.2)
            if len(self._raw) != last:
                last, last_change = len(self._raw), time.monotonic()
            elif time.monotonic() - last_change >= quiet:
                return

    def wait_until_ready(self, timeout: float = 120.0) -> None:
        """Wait for the input prompt and status line; typing earlier is swallowed by startup."""
        if not self.wait_for(r"❯[^\n]*\n[─\s]*\n?\s*☤", timeout):
            raise TimeoutError(f"the session never became ready for input:\n{self.screen[-3000:]}")
        self.settle(quiet=1.0, timeout=30)

    def wait_exit(self, timeout: float) -> int | None:
        """Read until the process exits; its exit code, or None if it is still running at *timeout*."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and self._process.poll() is None:
            self._pump(0.2)
        self._pump(0.2)
        return self._process.poll()

    def type_line(self, text: str) -> None:
        os.write(self._primary, text.encode() + b"\r")

    def press_escape(self) -> None:
        os.write(self._primary, b"\x1b")

    @property
    def running(self) -> bool:
        return self._process.poll() is None

    def kill(self) -> None:
        """The terminal and everything started from it die at once (a power cut, a killed window)."""
        os.killpg(self._process.pid, signal.SIGKILL)
        self.wait_exit(30)

    def _watch_listeners(self) -> None:
        while not self._stopped.is_set():
            try:
                root = psutil.Process(self._process.pid)
                tree = [root, *root.children(recursive=True)]
            except psutil.NoSuchProcess:
                return
            for proc in tree:
                try:
                    for conn in proc.net_connections(kind="inet"):
                        if conn.status == psutil.CONN_LISTEN:
                            self.listeners.add((conn.laddr.ip, conn.laddr.port, proc.pid))
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue
            self._stopped.wait(0.1)

    def close(self) -> None:
        self._stopped.set()
        if self._process.poll() is None:
            try:
                os.killpg(self._process.pid, signal.SIGTERM)
                self._process.wait(timeout=10)
            except (ProcessLookupError, subprocess.TimeoutExpired):
                os.killpg(self._process.pid, signal.SIGKILL)
                self._process.wait(timeout=10)
        self._watcher.join(timeout=5)
        os.close(self._primary)
        # Kept beside the scenario's home as evidence of what the user saw.
        self._transcript.write_text(self.screen, encoding="utf-8")
