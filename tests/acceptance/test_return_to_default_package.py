import pytest
from pytest_bdd import scenario

from tests.acceptance.drivers.builds import REPO_ROOT

FEATURE = str(REPO_ROOT / "acceptance" / "features" / "return_to_default_package.feature")


@scenario(FEATURE, "an unencrypted home goes back as it is")
def test_an_unencrypted_home_goes_back_as_it_is():
    pass


@scenario(FEATURE, "an encrypted home goes back after the user turns encryption down")
def test_an_encrypted_home_goes_back_after_the_user_turns_encryption_down():
    pass


# The Given shuts down the runtime this build left idling in the scenario's home (detached, so outside
# the test's own process tree); it finds that runtime by the home its environment names.
@pytest.mark.live_system_guard_bypass
@scenario(FEATURE, "the default package is never pointed at an encrypted home by accident")
def test_the_default_package_is_never_pointed_at_an_encrypted_home_by_accident():
    pass
