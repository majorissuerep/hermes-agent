from pytest_bdd import scenario

from tests.acceptance.drivers.builds import REPO_ROOT

FEATURE = str(REPO_ROOT / "acceptance" / "features" / "fork_home_upgrades.feature")


@scenario(FEATURE, "an encrypted fork home continues after the reset")
def test_an_encrypted_fork_home_continues_after_the_reset():
    pass


@scenario(FEATURE, "credentials for a retired provider survive")
def test_credentials_for_a_retired_provider_survive():
    pass


@scenario(FEATURE, "a wrong passphrase changes nothing")
def test_a_wrong_passphrase_changes_nothing():
    pass
