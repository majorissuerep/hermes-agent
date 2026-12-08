from pytest_bdd import scenario

from tests.acceptance.drivers.builds import REPO_ROOT

FEATURE = str(REPO_ROOT / "acceptance" / "features" / "settings_history_converges.feature")


@scenario(FEATURE, "an old fork home gets the upgrade steps it never saw")
def test_an_old_fork_home_gets_the_upgrade_steps_it_never_saw():
    pass


@scenario(FEATURE, "a default-package home at the same number is not upgraded twice")
def test_a_default_package_home_at_the_same_number_is_not_upgraded_twice():
    pass


@scenario(FEATURE, "settings of unknown origin are left alone")
def test_settings_of_unknown_origin_are_left_alone():
    pass
