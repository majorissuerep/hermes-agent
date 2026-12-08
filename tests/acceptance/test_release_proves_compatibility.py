import pytest
from pytest_bdd import scenarios

from tests.acceptance.drivers.builds import REPO_ROOT

# Each scenario installs candidates into disposable podman containers (Linux hosts) that download
# the installer's toolchain and dependencies: minutes per machine. Skipped, with that reason shown,
# unless selected with ``-m qualification`` (tests/acceptance/conftest.py).
pytestmark = [pytest.mark.qualification, pytest.mark.platforms("linux")]

scenarios(str(REPO_ROOT / "acceptance" / "features" / "release_proves_compatibility.feature"))
