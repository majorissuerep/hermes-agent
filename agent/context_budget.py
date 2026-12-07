"""The working-context budget: ``compression.working_budget_tokens``.

A per-model cap on every request, independent of the window the model advertises
(acceptance/features/working_context_budget.feature). Studies of agent trajectories find frontier
models work as well or better inside 16-48K tokens of context than with their full window, at a
fraction of the cost. Under a budget, old tool results are masked first (deterministic, no model
call, each original kept on disk), and full compaction is the fallback.
"""

from __future__ import annotations

from typing import Any

MINIMUM_WORKING_BUDGET_TOKENS = 16_000
# Old tool results are masked from this share of the budget...
MASKING_SHARE = 0.5
# ...full compaction starts at this share...
COMPACTION_SHARE = 0.75
# ...and the newest results are kept verbatim up to this share.
VERBATIM_TAIL_SHARE = 0.25
# The masking prune's message-count floor under a budget: the latest tool call and its result.
BUDGET_TAIL_MESSAGES = 2


class WorkingBudgetError(ValueError):
    """A configured budget too small to work in; the message says how to change it."""


def parse_working_budget(value: Any) -> int | None:
    """The configured budget in tokens, or None when unset. Refuses one below the minimum."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise WorkingBudgetError(f"compression.working_budget_tokens must be a number of tokens, not {value!r}.")
    try:
        budget = int(value)
    except ValueError:
        raise WorkingBudgetError(f"compression.working_budget_tokens must be a number of tokens, not {value!r}.") from None
    if budget < MINIMUM_WORKING_BUDGET_TOKENS:
        raise WorkingBudgetError(
            f"compression.working_budget_tokens is {budget:,} tokens; the smallest working budget is "
            f"{MINIMUM_WORKING_BUDGET_TOKENS:,} tokens. Change it with `hermes config set "
            f"compression.working_budget_tokens {MINIMUM_WORKING_BUDGET_TOKENS}`, or remove it to use the "
            "model's full window.")
    return budget


def apply_working_budget(
    configured: Any, threshold_tokens: int | None, proactive_prune_tokens: int,
) -> tuple[int | None, int | None, int]:
    """``(budget, compaction trigger, masking trigger)``: unchanged triggers without a budget; under one,
    compaction at three quarters and masking at half of it, unless explicit lower settings win."""
    budget = parse_working_budget(configured)
    if not budget:
        return None, threshold_tokens, proactive_prune_tokens
    compaction, masking = int(budget * COMPACTION_SHARE), int(budget * MASKING_SHARE)
    return (budget, min(compaction, threshold_tokens) if threshold_tokens else compaction,
            min(masking, proactive_prune_tokens) if proactive_prune_tokens else masking)


def verbatim_tail_tokens(budget: int | None) -> int | None:
    return int(budget * VERBATIM_TAIL_SHARE) if budget else None
