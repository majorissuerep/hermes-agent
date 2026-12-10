"""Every ``hermes gateway`` verb of the default package but the terminal's own local runtime is refused.

The real CLI runs in a scratch home: a verb with its own handler (``ensure``, ``attach``, ``tickets``,
``service-status``) must be refused like ``hermes gateway`` itself, never start or report a gateway.
"""
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]


@pytest.mark.platforms("posix")
@pytest.mark.parametrize("verb", [["ensure", "--json"], ["attach", "--start"], ["tickets", "--probe"],
                                  ["service-status", "--json"], ["install"], ["status"]])
def test_gateway_verbs_outside_the_local_runtime_are_refused(tmp_path, verb):
    home = tmp_path / "home"
    home.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith("HERMES_")}
    env.update(HOME=str(tmp_path), HERMES_HOME=str(home), TMPDIR=str(tmp_path))
    result = subprocess.run([sys.executable, "-m", "hermes_cli.main", "gateway", *verb], cwd=REPO, env=env,
                            capture_output=True, text=True, timeout=120, check=False, stdin=subprocess.DEVNULL)
    assert result.returncode == 2, result.stdout + result.stderr
    assert "the messaging gateway is not part of this terminal build" in result.stderr
    assert result.stdout == ""
