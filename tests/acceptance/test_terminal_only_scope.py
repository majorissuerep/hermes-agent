import pytest
from pytest_bdd import scenarios

from tests.acceptance.drivers.builds import REPO_ROOT

# Before the fork refuses it, asking for the gateway starts a real one inside the scenario's
# private home; the driver kills and reaps that whole process tree.
pytestmark = pytest.mark.spawns_gateway_lookalike

scenarios(str(REPO_ROOT / "acceptance" / "features" / "terminal_only_scope.feature"))
