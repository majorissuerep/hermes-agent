"""The plugin selection of an encrypted home, for a PM runtime that cannot decrypt it.

An encrypted home's ``config.yaml`` is an envelope (``hermes_security``). PM's runtime holds neither its
key nor a crypto stack, so the Hermes process that sends PM a request supplies the selection of every such
home it has unlocked (:func:`for_request`); an update's stdlib stage, which carries a key it cannot use,
has a helper read it (``hermes_cli.update_vault``). Only what PM reads crosses: the ``plugins`` section
and ``memory.provider``. A sealed selection nobody supplied refuses like any unreadable selection
(``pm.plugins_state.read_home_selection``): it never reads as empty.
"""

from __future__ import annotations

import copy
import sys
from pathlib import Path
from typing import Any, Iterable, Optional

# hermes_security.detect.ENVELOPE_MAGIC; PM's runtime imports nothing of the application here.
ENVELOPE_MAGIC = b"HRMVAULT\x00"
_SUPPLIED: dict[str, dict[str, Any]] = {}


def _key(config_path: Path) -> str:
    return str(Path(config_path).resolve())


def is_sealed(config_path: Path) -> bool:
    try:
        with open(config_path, "rb") as handle:  # config-reader: ok — the envelope magic only, never the settings
            return handle.read(len(ENVELOPE_MAGIC)) == ENVELOPE_MAGIC
    except OSError:
        return False


def readable_here(config_path: Path) -> bool:
    """This process unlocked the encrypted home of *config_path* and can decrypt it."""
    vault = sys.modules.get("hermes_security.vault")
    return vault is not None and vault.unlocked_for(config_path) is not None


def supply(selections: Optional[dict[str, dict[str, Any]]]) -> None:
    """Use *selections* (config path -> selection) for the sealed configs this process reads."""
    _SUPPLIED.clear()
    _SUPPLIED.update({_key(Path(path)): selection for path, selection in (selections or {}).items()})


def supplied(config_path: Path) -> Optional[dict[str, Any]]:
    found = _SUPPLIED.get(_key(config_path))
    return copy.deepcopy(found) if found is not None else None


def projection(config: dict[str, Any]) -> dict[str, Any]:
    """The part of a selection PM reads: the ``plugins`` section and ``memory.provider``."""
    memory = config.get("memory")
    return {"plugins": config.get("plugins"),
            "memory": {"provider": memory.get("provider") if isinstance(memory, dict) else None}}


def for_request(homes: Iterable[Path]) -> dict[str, dict[str, Any]]:
    """What a PM request carries: the supplied selections, plus every sealed home this process unlocked."""
    from pm.plugins_state import read_home_selection

    out = dict(_SUPPLIED)
    for home in homes:
        path = Path(home) / "config.yaml"
        if _key(path) in out or not is_sealed(path) or not readable_here(path):
            continue
        selection = read_home_selection(Path(home))
        if selection is not None:
            out[_key(path)] = projection(selection)
    return out


def unreadable(homes: Iterable[Path]) -> list[Path]:
    """The sealed configs of *homes* this process can neither decrypt nor was supplied."""
    return [path for path in (Path(home) / "config.yaml" for home in homes)
            if is_sealed(path) and _key(path) not in _SUPPLIED and not readable_here(path)]
