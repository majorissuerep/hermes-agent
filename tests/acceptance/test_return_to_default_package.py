from pytest_bdd import scenario

from tests.acceptance.drivers.builds import REPO_ROOT

FEATURE = str(REPO_ROOT / "acceptance" / "features" / "return_to_default_package.feature")


# Scenario 3 ("the default package is never pointed at an encrypted home by accident") waits for the
# owner's decision on the default-package sentinel (encryption-at-rest.md §5, plan step 10).
@scenario(FEATURE, "an encrypted home goes back after the user turns encryption down")
def test_an_encrypted_home_goes_back_after_the_user_turns_encryption_down():
    pass
