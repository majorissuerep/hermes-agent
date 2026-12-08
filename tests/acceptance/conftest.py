"""Acceptance steps load here so every feature under ``acceptance/features`` can bind them.

pytest-bdd registers step definitions in the module that imports them, hence the star imports.
"""

import re

import pytest

from tests.acceptance.steps.compatibility import *
from tests.acceptance.steps.context_budget import *
from tests.acceptance.steps.encrypted_homes import *
from tests.acceptance.steps.homes import *
from tests.acceptance.steps.prompt_cache import *
from tests.acceptance.steps.release_qualification import *
from tests.acceptance.steps.scope import *
from tests.acceptance.steps.session_start import *
from tests.acceptance.steps.settings_history import *
from tests.acceptance.steps.tool_output import *
from tests.acceptance.steps.vault import *
from tests.acceptance.steps.voluntary_encryption import *
from tests.acceptance.steps.world import *

_QUALIFICATION_SELECTED = re.compile(r"(?<!not )\bqualification\b")


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers", "qualification: release qualification in disposable podman containers (minutes per machine; "
                   "select with -m qualification)")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Qualification runs only when selected; otherwise each scenario is reported skipped, with how to run it."""
    if _QUALIFICATION_SELECTED.search(config.getoption("markexpr") or ""):
        return
    skip = pytest.mark.skip(reason="release qualification (podman containers, real installs): "
                                   "run with -m qualification")
    for item in items:
        if item.get_closest_marker("qualification"):
            item.add_marker(skip)
