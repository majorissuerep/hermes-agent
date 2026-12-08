"""Refuse a home whose settings version this build cannot vouch for, before anything writes to it.

A newer Hermes wrote it (acceptance/features/upstream_home_opens.feature): upstream only skips
settings migration and runs on, writing logs, its session store and seeded files the newer build
may lay out differently; this build refuses and says how to get a build that can open the home.

Neither the default package nor an earlier fork build ever wrote it
(acceptance/features/settings_history_converges.feature): every one of them stamped a whole number
from 1 up. Upstream reads anything else (``"abc"``, ``52.5``, ``true``) as version 0 and would run
every upgrade step over the user's settings; this build refuses and names what it found.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import NoReturn

# Commands that must still work on a refused home: they read nothing from it or fix the build.
_ALLOWED = frozenset({"--version", "-V", "--help", "-h", "version", "update"})
EXIT_NEWER_HOME = 3
EXIT_UNKNOWN_SETTINGS = 4


_NO_STAMP = object()


def _stamp(config: Path) -> object:
    """The ``_config_version`` a config file carries (any YAML value), read without loading the full
    config stack; ``_NO_STAMP`` when the file is absent, sealed, unreadable or carries none."""
    from hermes_security.errors import VaultError
    from hermes_security.io import read_text

    try:
        text = read_text(config, encoding="utf-8-sig")
    except (FileNotFoundError, UnicodeDecodeError, VaultError):
        return _NO_STAMP  # sealed: checked again once the startup gate has unlocked it (or refused it)
    from ruamel.yaml import YAML
    from ruamel.yaml.error import YAMLError

    try:
        data = YAML(typ="safe").load(text)
    except YAMLError:
        return _NO_STAMP  # an unreadable file is the regular config loader's to report
    if not isinstance(data, dict) or "_config_version" not in data:
        return _NO_STAMP
    return data["_config_version"]


def _refuse_unknown(found: object) -> NoReturn:
    from hermes_constants import display_hermes_home

    print(
        f"Error: {display_hermes_home()} has settings version {found!r}, which neither the default Hermes "
        "package nor an earlier fork build ever wrote, so this build will not upgrade those settings and "
        "changes nothing in this home. Set `_config_version` in its config.yaml to the version of the "
        "release that wrote it, or restore config.yaml from a backup.",
        file=sys.stderr,
    )
    raise SystemExit(EXIT_UNKNOWN_SETTINGS)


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
    if found is _NO_STAMP:
        return
    if not isinstance(found, int) or isinstance(found, bool) or found < 1:
        _refuse_unknown(found)
    if found <= known:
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
