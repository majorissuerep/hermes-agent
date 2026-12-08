from pytest_bdd import scenario

from tests.acceptance.drivers.builds import REPO_ROOT

FEATURE = str(REPO_ROOT / "acceptance" / "features" / "vault_essentials.feature")


@scenario(FEATURE, "the user unlocks once per session")
def test_the_user_unlocks_once_per_session():
    pass


@scenario(FEATURE, "the passphrase never lands anywhere readable")
def test_the_passphrase_never_lands_anywhere_readable():
    pass


@scenario(FEATURE, "a home with lost keys fails closed")
def test_a_home_with_lost_keys_fails_closed():
    pass
