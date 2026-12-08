"""Which line of history wrote a home's settings stamp (acceptance/features/settings_history_converges.feature).

Earlier fork builds stamped settings 52 for a change of their own (a retired desktop image); the
default package's 52 retired ``browser.backend``. Every home those fork builds made is encrypted,
and its key material carries no ``settings_lineage``: a stamp of 52 there is the fork's, so it
counts as 51 and the default package's steps 52 and later each run once. When an upgrade pass has
finished, the key material records ``settings_lineage: upstream``, so the numbers that home carries
from then on are the default package's. A plain home's numbers always are.
"""

from __future__ import annotations

import json

FORK_STAMP = 52
LINEAGE_KEY = "settings_lineage"
UPSTREAM = "upstream"


def _key_material_owner():
    from hermes_constants import get_hermes_home
    from hermes_security.detect import vault_home

    return vault_home(get_hermes_home())


def effective_stamp(stamp: int | None) -> int | None:
    """The settings version upgrade steps start from: an earlier fork build's 52 is 51."""
    if stamp != FORK_STAMP:
        return stamp
    owner = _key_material_owner()
    if owner is None:
        return stamp
    from hermes_security.detect import META_FILENAME

    meta = json.loads((owner / META_FILENAME).read_text(encoding="utf-8-sig"))
    return stamp if meta.get(LINEAGE_KEY) == UPSTREAM else stamp - 1


def record_upstream_lineage() -> None:
    """After an upgrade pass finished: the encrypted home's stamp now follows the default package."""
    owner = _key_material_owner()
    if owner is None:
        return
    from hermes_security.vault import load_meta, record_meta, unlocked_for

    vault = unlocked_for(owner)
    if vault is None or load_meta(owner).get(LINEAGE_KEY) == UPSTREAM:
        return
    record_meta(vault, **{LINEAGE_KEY: UPSTREAM})
