"""Commands of the default Hermes package that this terminal build does not include.

Each one is still a known command, so a user arriving from the default package learns at
once that the feature lives there rather than getting an argparse "invalid choice". Nothing
the default package wrote for these features is read, changed or removed.
"""

from __future__ import annotations

import argparse
import sys
from typing import Callable, NoReturn

# command -> the feature it belongs to, in the words the refusal uses.
OUT_OF_SCOPE: dict[str, str] = {
    "gateway": "the messaging gateway",
    "proxy": "the local OpenAI-compatible proxy server",
    "monitoring": "messaging gateway monitoring",
    "pairing": "messaging gateway DM pairing",
    "peer": "messaging gateway peers",
    "send": "sending to messaging platforms",
    "webhook": "messaging gateway webhooks",
    "slack": "the Slack integration",
    "whatsapp": "the WhatsApp integration",
    "whatsapp-cloud": "the WhatsApp Cloud integration",
    "dashboard": "the web dashboard",
    "serve": "the web dashboard",
    "webapp": "the web app",
    "desktop": "the desktop app",
    "gui": "the desktop app",
    "acp": "the editor (ACP) server",
}
# Registered by ``subcommands.gateway.build_gateway_parser``, whose handlers come from here: ``gateway
# run --idle-exit`` is the terminal's own local session runtime (:func:`gateway_or_refuse`).
_REGISTERED_BY_GATEWAY_PARSER = frozenset({"gateway", "proxy"})

_EXIT_REFUSED = 2


def refusal(command: str) -> str:
    feature = OUT_OF_SCOPE[command]
    return (
        f"hermes {command}: {feature} is not part of this terminal build of Hermes.\n"
        "Run it with the default Hermes package (NousResearch/hermes-agent) instead. "
        "Its settings in this home are kept as they are."
    )


def refuse(command: str) -> NoReturn:
    print(refusal(command), file=sys.stderr)
    raise SystemExit(_EXIT_REFUSED)


def _refuse(args: argparse.Namespace) -> NoReturn:
    refuse(args.out_of_scope_command)


def gateway_or_refuse(run_local_runtime: Callable[[argparse.Namespace], None]) -> Callable[[argparse.Namespace], None]:
    """``hermes gateway``'s handler: ``gateway run --idle-exit`` runs the private, on-demand session runtime
    the terminal starts for itself (no network listener, no messaging adapters), and ``gateway stop`` stops it
    (the default package cannot use this build's runtime, so a user switching back stops it first)."""
    def handle(args: argparse.Namespace) -> None:
        verb = getattr(args, "gateway_command", None)
        if (verb == "run" and getattr(args, "idle_exit", False)) or verb == "stop":
            run_local_runtime(args)
            return
        refuse("gateway")

    return handle


def _refuse_gateway(_args: argparse.Namespace) -> NoReturn:
    refuse("gateway")


def confine_gateway_verbs(subparsers: argparse._SubParsersAction) -> None:
    """Route every ``hermes gateway`` verb but ``run`` and ``stop`` to the refusal.

    :func:`gateway_or_refuse` guards only verbs that fall through to ``hermes gateway``'s own handler;
    verbs that carry their own (``ensure``, ``attach``, ``tickets``, ``service-status``, and any the
    default package adds later) would otherwise start or report the messaging gateway here."""
    gateway = subparsers.choices["gateway"]
    verbs = next(action for action in gateway._actions if isinstance(action, argparse._SubParsersAction))
    for verb, parser in verbs.choices.items():
        if verb not in ("run", "stop"):
            parser.set_defaults(func=_refuse_gateway)


def register(subparsers: argparse._SubParsersAction) -> None:
    confine_gateway_verbs(subparsers)
    for command, feature in OUT_OF_SCOPE.items():
        if command in _REGISTERED_BY_GATEWAY_PARSER:
            continue
        # No option prefix: every word after the command, flags included, lands in ``rest`` and is refused.
        parser = subparsers.add_parser(
            command, help=argparse.SUPPRESS, description=f"Not in this build: {feature}.", add_help=False,
            prefix_chars="\x00",
        )
        parser.add_argument("rest", nargs=argparse.REMAINDER)
        parser.set_defaults(func=_refuse, out_of_scope_command=command)
