"""Credentials for providers this build no longer offers (acceptance/features/fork_home_upgrades.feature).

Earlier fork builds offered LiteLLM; this build does not. A home that stored a credential for it
keeps that credential exactly as it is (user data is preserved: switching back to a build that
offers the provider must find it), and the user is told once per start why it is not used.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class RetiredProvider:
    display: str
    env_vars: tuple[str, ...]


RETIRED = (
    RetiredProvider("LiteLLM", ("LITELLM_API_KEY", "ML_GATEWAY_API_KEY")),
)
# The commands a user starts a conversation with: where the notice is worth the line it takes.
_CONVERSATION_COMMANDS = frozenset({"chat"})


def _stored_env_names(home: Path) -> set[str]:
    from hermes_cli.dotenv_parser import parse_dotenv_text
    from hermes_security.io import read_bytes

    try:
        text = read_bytes(home / ".env").decode("utf-8-sig", errors="replace")
    except FileNotFoundError:
        return set()
    return {name for name, value in parse_dotenv_text(text) if value}


def stored_retired(home: Path) -> list[tuple[RetiredProvider, list[str]]]:
    """The retired providers *home* still holds credentials for, each with the variables holding them."""
    names = _stored_env_names(home)
    found = []
    for provider in RETIRED:
        where = [name for name in provider.env_vars if name in names]
        if where:
            found.append((provider, where))
    return found


def tell_retired_providers(argv: list[str], home: Path) -> None:
    """Print the notice when the user starts a conversation on a home holding such a credential (in the
    home's ``.env``, where every build stored provider API keys)."""
    words = [arg for arg in argv if not arg.startswith("-")]
    if words and words[0] not in _CONVERSATION_COMMANDS:
        return
    for provider, where in stored_retired(home):
        print(
            f"Note: this home keeps a credential for {provider.display} ({', '.join(where)}), a provider that is "
            f"not available in this build. It is kept unchanged; to use another provider, run `hermes model`.",
            file=sys.stderr,
        )
