"""Refuse a home whose settings a newer Hermes wrote (acceptance/features/upstream_home_opens.feature).

Upstream only skips settings migration on such a home and runs on, writing logs, its session store
and seeded files that the newer build may lay out differently. This build refuses before it writes
anything, and says which settings version it found and how to get a build that can open it.
"""

from __future__ import annotations

import sys
from pathlib import Path

# Commands that must still work on a refused home: they read nothing from it or fix the build.
_ALLOWED = frozenset({"--version", "-V", "--help", "-h", "version", "update"})
EXIT_NEWER_HOME = 3


def _stamp(config: Path) -> int | None:
    """The ``_config_version`` a config file carries, read without loading the full config stack."""
    from hermes_security.errors import VaultError
    from hermes_security.io import read_text

    try:
        text = read_text(config, encoding="utf-8-sig")
    except (FileNotFoundError, UnicodeDecodeError, VaultError):
        return None  # sealed: checked again once the startup gate has unlocked it (or refused it)
    from ruamel.yaml import YAML
    from ruamel.yaml.error import YAMLError

    try:
        data = YAML(typ="safe").load(text)
    except YAMLError:
        return None  # an unreadable file is the regular config loader's to report
    value = data.get("_config_version") if isinstance(data, dict) else None
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def refuse_newer_home(argv: list[str], *, before_profile_override: bool = False) -> None:
    """Exit before anything touches the home when its settings come from a newer Hermes. Called
    *before_profile_override* (the bootstrap), a ``-p``/``--profile`` launch is left to the later call
    that knows which home it is."""
    if any(arg in _ALLOWED for arg in argv[:2]):
        return
    if before_profile_override and any(a in ("-p", "--profile") or a.startswith("--profile=") for a in argv):
        return
    from hermes_cli.config_defaults import DEFAULT_CONFIG
    from hermes_constants import display_hermes_home, get_hermes_home

    known = DEFAULT_CONFIG.get("_config_version", 0)
    found = _stamp(get_hermes_home() / "config.yaml")
    if found is None or found <= known:
        return
    from hermes_cli.version_info import get_version_info

    print(
        f"Error: {display_hermes_home()} was last written by a newer Hermes release (settings version {found}). "
        f"This build, Hermes Agent v{get_version_info().derived_version}, opens homes up to settings version {known}, so it changes nothing "
        f"here. Update to a build that supports settings version {found} (`hermes update`), or keep using the "
        "release that wrote this home.",
        file=sys.stderr,
    )
    raise SystemExit(EXIT_NEWER_HOME)
