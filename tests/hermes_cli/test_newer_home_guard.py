"""The newer-home guard vouches for a home before dependency activation.

``hermes_bootstrap`` runs it for every launch, ``hermes pm repair`` and a cold ``hermes pm install``
included, where no dependency environment (so no YAML parser) is active yet.
"""
import subprocess
import sys
from pathlib import Path

import pytest

from hermes_cli.config_defaults import DEFAULT_CONFIG
from hermes_cli.newer_home_guard import EXIT_NEWER_HOME

ROOT = Path(__file__).resolve().parents[2]
_WITHOUT_YAML = """
import sys
sys.path.insert(0, sys.argv[1])

class NoYaml:
    def find_spec(self, name, path=None, target=None):
        if name.partition(".")[0] in ("ruamel", "yaml"):
            raise ImportError(f"{name} is not installed before dependency activation")
        return None

sys.meta_path.insert(0, NoYaml())
from hermes_cli.newer_home_guard import refuse_newer_home
print(refuse_newer_home([]))
"""


@pytest.mark.parametrize(("offset", "exit_code"), [(0, 0), (1, EXIT_NEWER_HOME)])
def test_a_stamped_home_is_vouched_for_without_a_yaml_parser(tmp_path, offset, exit_code):
    stamp = DEFAULT_CONFIG["_config_version"] + offset
    (tmp_path / "config.yaml").write_text(f"model:\n  default: m\n_config_version: {stamp}\n", encoding="utf-8")
    result = subprocess.run([sys.executable, "-I", "-c", _WITHOUT_YAML, str(ROOT)],
                            env={"HERMES_HOME": str(tmp_path), "PATH": "/usr/bin:/bin"},
                            capture_output=True, text=True, timeout=60, check=False)
    assert result.returncode == exit_code, result.stderr
    if exit_code:
        assert f"settings version {stamp}" in result.stderr
    else:
        assert result.stdout.strip() == "True"
