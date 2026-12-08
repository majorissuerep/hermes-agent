"""Running this build on a home that may need unlocking first."""

from __future__ import annotations

from tests.acceptance.drivers.builds import Outcome
from tests.acceptance.drivers.terminal import TerminalSession
from tests.acceptance.steps.world import World

UNLOCK_PROMPT = r"(passphrase|password)[^\n]*:\s*$"


def unlocked_run(world: World, passphrase: str, *args: str, timeout: float = 240) -> Outcome:
    """Run ``hermes *args`` from a terminal with its answer sent to a file (as a one-shot command is
    used: on a terminal, ``chat -q`` would stay open as an interactive session), answering this build's
    unlock prompt with *passphrase*. The outcome's output is the answer, then what the screen showed."""
    session = TerminalSession(world.fork, world.home, *args, stdout_to_file=True)
    try:
        if session.wait_for(UNLOCK_PROMPT, timeout=120):
            session.type_line(passphrase)
        code = session.wait_exit(timeout)
        return Outcome(tuple(args), code, session.stdout, session.screen)
    finally:
        session.close()


def run_fork(world: World, *args: str, timeout: float = 240) -> Outcome:
    """``hermes *args`` on the scenario's home, unlocking it when the scenario gave a passphrase."""
    passphrase = world.snapshots.get("passphrase")
    if passphrase:
        return unlocked_run(world, passphrase, *args, timeout=timeout)
    return world.fork.run(world.home, *args, timeout=timeout)
