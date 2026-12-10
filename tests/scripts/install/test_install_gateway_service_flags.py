"""The background-service choice Hermes-Setup passes to install.ps1, and its absence from install.sh.

install.sh: this terminal build has no messaging gateway, so the installer offers no service. install.ps1
(upstream's Windows installer, kept as is): runs ``-Stage gateway`` against a fake installation launcher
whose runtime command records its argv.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
INSTALL_SH = REPO_ROOT / "scripts" / "install.sh"
INSTALL_PS1 = REPO_ROOT / "scripts" / "install.ps1"
INSTALL = "gateway install --if-missing --start-on-login --no-start-now"
STATUS = "gateway service-status --json"


def _install_sh(tmp_path: Path, *args: str, hermes_log: Path | None = None) -> subprocess.CompletedProcess:
    env = dict(os.environ, HOME=tmp_path.as_posix(), HERMES_HOME=(tmp_path / "home").as_posix(),
               HERMES_INSTALL_DIR=(tmp_path / "install").as_posix())
    return subprocess.run(["bash", INSTALL_SH.as_posix(), *args], env=env, capture_output=True, text=True,
                          timeout=60, check=False, stdin=subprocess.DEVNULL)


@pytest.mark.platforms("posix")
def test_the_terminal_installer_has_no_gateway_service_stage(tmp_path):
    """This build has no messaging gateway: install.sh neither lists a gateway stage nor installs a
    service (``hermes gateway install`` is refused here, so a stage running it would fail the install)."""
    result = _install_sh(tmp_path, "--manifest", "--json")
    assert result.returncode == 0, result.stderr
    stages = [stage["name"] for stage in json.loads(result.stdout)["stages"]]
    assert stages[-2:] == ["setup", "complete"] and "gateway" not in stages


@pytest.mark.platforms("posix")
@pytest.mark.parametrize("flag", ["--install-gateway-service", "--no-gateway-service"])
def test_the_terminal_installer_refuses_gateway_service_flags(tmp_path, flag):
    result = _install_sh(tmp_path, flag, "--manifest")
    assert result.returncode != 0
    assert f"unknown option: {flag}" in result.stderr


@pytest.mark.platforms("windows")
@pytest.mark.parametrize("flag, enabled, expected, reason", [
    ("-InstallGatewayService", True, [INSTALL, STATUS], None),
    ("-InstallGatewayService", False, [INSTALL, STATUS], "gateway service not enabled"),
    ("-NoGatewayService", True, ["gateway install --decline"], None),
])
def test_install_ps1_gateway_stage_runs_the_service_choice(tmp_path, pinned_git_store, flag, enabled,
                                                           expected, reason):
    powershell = shutil.which("powershell")
    assert powershell
    install = tmp_path / "install"
    (install / ".hermes" / "bin").mkdir(parents=True)
    helpers = install / "scripts" / "desktop-update"
    helpers.mkdir(parents=True)
    shutil.copy(REPO_ROOT / "scripts" / "desktop-update" / "runtime.ps1", helpers / "runtime.ps1")
    log = tmp_path / "argv.log"
    fake = tmp_path / "fake_hermes.py"
    fake.write_text(
        "import json, sys\n"
        "args = sys.argv[1:]\n"
        f"with open({str(log)!r}, 'a', encoding='utf-8') as stream: stream.write(' '.join(args) + '\\n')\n"
        f"if args[:2] == ['gateway', 'service-status']: print(json.dumps({{'enabled': {enabled!r}}}))\n",
        encoding="utf-8")
    # The launcher's only job here: answer the runtime-command probe with the fake.
    (install / ".hermes" / "bin" / "hermes.cmd").write_text(
        "@echo off\r\necho " + json.dumps([sys.executable, str(fake)]) + "\r\n", encoding="utf-8")
    result = subprocess.run(
        [powershell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-File", str(INSTALL_PS1), "-Stage", "gateway", "-Json", "-NonInteractive", flag,
         "-HermesHome", str(tmp_path / "home"), "-InstallDir", str(install)],
        env=dict(os.environ, HERMES_RUNTIME_DIR=str(pinned_git_store)),
        capture_output=True, text=True, timeout=120, check=False)
    assert result.returncode == 0, result.stderr + result.stdout
    calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    assert calls == expected
    frame = json.loads(result.stdout.strip().splitlines()[-1])
    assert (frame["ok"], frame["stage"], frame["skipped"], frame.get("reason")) == (True, "gateway", False, reason)
