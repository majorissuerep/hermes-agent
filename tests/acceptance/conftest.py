"""Acceptance steps load here so every feature under ``acceptance/features`` can bind them.

pytest-bdd registers step definitions in the module that imports them, hence the star imports.
"""

from tests.acceptance.steps.compatibility import *
from tests.acceptance.steps.context_budget import *
from tests.acceptance.steps.encrypted_homes import *
from tests.acceptance.steps.homes import *
from tests.acceptance.steps.prompt_cache import *
from tests.acceptance.steps.scope import *
from tests.acceptance.steps.session_start import *
from tests.acceptance.steps.settings_history import *
from tests.acceptance.steps.tool_output import *
from tests.acceptance.steps.vault import *
from tests.acceptance.steps.voluntary_encryption import *
from tests.acceptance.steps.world import *
