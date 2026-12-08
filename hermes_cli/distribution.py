"""Where this fork is installed and updated from: its one distribution identity.

The fork publishes from its GitHub mirror (``majorissuerep/hermes-agent``); its development
forge is an equally official origin. Installs, updates, release links and reinstall hints
follow these, never NousResearch/hermes-agent. ``scripts/install.sh`` repeats the two
locations in shell because it runs before any Python exists.
"""
from __future__ import annotations

import re

REPOSITORY = "majorissuerep/hermes-agent"
REPOSITORY_URL = f"https://github.com/{REPOSITORY}.git"
RELEASES_URL = f"https://github.com/{REPOSITORY}/releases"
ISSUES_URL = f"https://github.com/{REPOSITORY}/issues"
INSTALL_SH_URL = f"https://raw.githubusercontent.com/{REPOSITORY}/main/scripts/install.sh"
INSTALL_PS1_URL = f"https://raw.githubusercontent.com/{REPOSITORY}/main/scripts/install.ps1"
INSTALL_COMMAND = f"curl -fsSL {INSTALL_SH_URL} | bash"

# (host, owner/repository) of every origin that IS this fork: the GitHub mirror and the forge.
_OFFICIAL_LOCATIONS = frozenset({
    ("github.com", REPOSITORY),
    ("git.theincompetent.dev", "unpossible/hermes-agent"),
})
# https://host/path, ssh://git@host/path, or scp-style git@host:path.
_REMOTE = re.compile(r"(?:https://|ssh://git@)(?P<host>[^/:@]+)/(?P<path>.+)|git@(?P<scp_host>[^/:]+):(?P<scp_path>.+)")


def _location(url: str) -> tuple[str, str] | None:
    match = _REMOTE.fullmatch(url.strip().lower())
    if match is None:
        return None
    host = match["host"] or match["scp_host"]
    path = (match["path"] or match["scp_path"]).rstrip("/").removesuffix(".git")
    return host, path


def is_official_origin(url: str | None) -> bool:
    """True when ``url`` names the fork's mirror or forge (https or ssh, with or without ``.git``)."""
    return bool(url) and _location(url) in _OFFICIAL_LOCATIONS
