"""Acceptance steps load here so every feature under ``acceptance/features`` can bind them."""

from tests.acceptance.steps.homes import *  # noqa: F403 -- pytest-bdd registers steps in the importing module
from tests.acceptance.steps.scope import *  # noqa: F403
from tests.acceptance.steps.world import *  # noqa: F403
