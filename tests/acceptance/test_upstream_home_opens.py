from pytest_bdd import scenarios

from tests.acceptance.drivers.builds import REPO_ROOT

scenarios(str(REPO_ROOT / "acceptance" / "features" / "upstream_home_opens.feature"))
