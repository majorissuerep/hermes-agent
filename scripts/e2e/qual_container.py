"""Disposable podman containers for release qualification: one per Linux image, with a user ``qual``.

The host only starts containers, copies data in and types at their terminals. Each container reaches
nothing on the host but the fake model ports it is started with (pasta forwards those loopback ports
into the host's loopback; everything else goes out to the network the installer downloads from).
"""

from __future__ import annotations

import os
import shlex
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from tests.acceptance.drivers.builds import Build, Home
from tests.acceptance.drivers.terminal import TerminalSession

USER = "qual"
USER_HOME = "/home/qual"
INPUTS = "/srv/qual"
_UID = 10001
_PATH = f"{USER_HOME}/.local/bin:/usr/local/bin:/usr/bin:/bin"


@dataclass(frozen=True)
class Image:
    """A Linux image pinned by digest, and the package manager that installs the prerequisites the
    installer itself requires (git, curl) or that its Node runtime links (libatomic)."""

    reference: str
    packages: str

    @property
    def bootstrap(self) -> str:
        if self.packages == "apt":
            return ("export DEBIAN_FRONTEND=noninteractive; apt-get -o Acquire::Retries=3 update -qq"
                    " && apt-get -o Acquire::Retries=3 install -y -qq --no-install-recommends"
                    " ca-certificates curl git libatomic1 procps xz-utils >/dev/null")
        return ("dnf -y -q --setopt=install_weak_deps=False install"
                " ca-certificates curl git-core libatomic procps-ng xz tar findutils shadow-utils >/dev/null")


# Pinned by digest so a qualification names exactly the machine it ran on.
IMAGES: dict[str, Image] = {
    "ubuntu-24.04": Image("docker.io/library/ubuntu@sha256:"
                          "b7521181b30c566b297c6b60a0a59124213353c05552c67c76285ffef2866486", "apt"),
    "ubuntu-22.04": Image("docker.io/library/ubuntu@sha256:"
                          "b682e31336cc8e0a73ed91ab32b7a95e32591c5ff09994490a20accf9b3600f9", "apt"),
    "debian-12": Image("docker.io/library/debian@sha256:"
                       "bcaa875e17c4f1b71b5713e1ae5ae9ae71d1c4613ddd356fce7a6f5c27b6a82e", "apt"),
    "fedora-43": Image("registry.fedoraproject.org/fedora@sha256:"
                       "1ace973b468d2a1c986dfe3d29ae1525937af78b13877e45028a5aa955044bcf", "dnf"),
}


def podman_environment() -> dict[str, str]:
    """Podman's own environment: the account's container store and runtime dir, whatever HOME the
    caller runs under (a test runner fakes it)."""
    import pwd  # windows-footgun: ok -- the containers run on Linux hosts only

    uid = os.getuid()  # windows-footgun: ok -- the containers run on Linux hosts only
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": pwd.getpwuid(uid).pw_dir, "LANG": "C.UTF-8"}
    runtime = Path(f"/run/user/{uid}")
    if runtime.is_dir():
        env["XDG_RUNTIME_DIR"] = str(runtime)
    return env


def podman(*args: str, timeout: float = 600, stdin: str | None = None, check: bool = True) -> subprocess.CompletedProcess:
    done = subprocess.run(["podman", *args], input=stdin, stdin=None if stdin is not None else subprocess.DEVNULL,
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, env=podman_environment(), check=False)
    if check and done.returncode != 0:
        raise RuntimeError(f"podman {' '.join(args[:3])} failed ({done.returncode}): {done.stderr[-2000:]}")
    return done


@dataclass(frozen=True)
class _ContainerBuild(Build):
    """What :class:`TerminalSession` runs: a command typed at a terminal inside the container."""

    exec_prefix: tuple[str, ...] = field(default=())

    def environment(self, home: Home) -> dict[str, str]:
        return podman_environment() | {"TERM": "xterm-256color"}

    def command(self, *args: str) -> list[str]:
        return [*self.exec_prefix, *args]


class Container:
    def __init__(self, name: str, image_name: str, ports: tuple[int, ...]) -> None:
        self.name, self.image_name, self.image = name, image_name, IMAGES[image_name]
        self.ports = ports

    def start(self) -> dict[str, str]:
        """Start the container and install the OS prerequisites; what the machine is."""
        forwards = ",".join(f"-T,{port}" for port in self.ports)
        podman("run", "-d", "--name", self.name, "--label", "hermes-qualification=1",
               "--network", f"pasta:{forwards}", "--memory", "8g", "--pids-limit", "4096",
               self.image.reference, "sleep", "infinity", timeout=900)
        self.root(f"{self.image.bootstrap} && useradd --create-home --uid {_UID} --shell /bin/bash {USER}"
                  f" && mkdir -p {INPUTS} && chown {USER}:{USER} {INPUTS}", timeout=1200)
        image_id = podman("inspect", "--format", "{{.Image}}", self.name).stdout.strip()
        os_name = self.root(". /etc/os-release && printf %s \"$PRETTY_NAME\"").stdout.strip()
        return {"image": self.image.reference, "image_id": image_id, "os": os_name}

    def exec_options(self, env: dict[str, str] | None = None) -> list[str]:
        base = {"HOME": USER_HOME, "PATH": _PATH, "LANG": "C.UTF-8", "USER": USER, "SHELL": "/bin/bash",
                "COLUMNS": "120", "LINES": "40", "TERM": "xterm-256color"}
        pairs = [f"{key}={value}" for key, value in (base | (env or {})).items()]
        return ["-u", USER, "-w", USER_HOME, *[part for pair in pairs for part in ("-e", pair)]]

    def root(self, script: str, *, timeout: float = 600) -> subprocess.CompletedProcess:
        return podman("exec", self.name, "bash", "-c", script, timeout=timeout)

    def user(self, script: str, *, env: dict[str, str] | None = None, timeout: float = 600,
             check: bool = True) -> subprocess.CompletedProcess:
        return podman("exec", *self.exec_options(env), self.name, "bash", "-c", script, timeout=timeout, check=check)

    def put(self, source: Path, target: str) -> None:
        """Copy *source* (a file or directory) to *target* in the container, owned by the user."""
        podman("cp", str(source), f"{self.name}:{target}", timeout=1200)
        self.root(f"chown -R {USER}:{USER} {shlex.quote(target)}")

    def fetch(self, source: str, target: Path) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        podman("cp", f"{self.name}:{source}", str(target), timeout=600)

    def terminal(self, transcript_dir: Path, *args: str, env: dict[str, str] | None = None) -> TerminalSession:
        """``args`` typed at a real terminal (a pty) as the container's user; what the screen showed
        is kept in *transcript_dir* when the session closes."""
        transcript_dir.mkdir(parents=True, exist_ok=True)
        build = _ContainerBuild("candidate in container", transcript_dir,
                                exec_prefix=("podman", "exec", "-it", *self.exec_options(env), self.name))
        return TerminalSession(build, Home(transcript_dir / ".hermes", transcript_dir), *args)

    def remove(self) -> None:
        podman("rm", "-f", "-t", "0", self.name, timeout=300, check=False)
