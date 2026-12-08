"""Homes made by real builds, and what a user can see of their settings."""

from __future__ import annotations

from pytest_bdd import given
from ruamel.yaml import YAML

from tests.acceptance.drivers.builds import Home, default_package, latest_release_tag
from tests.acceptance.steps.world import World
from tests.fakes.fake_llm_provider import write_hermes_home


def _env_entries(home: Home, prefix: str) -> dict[str, str]:
    env_file = home.path / ".env"
    if not env_file.is_file():
        return {}
    entries = {}
    for line in env_file.read_text(encoding="utf-8").splitlines():
        key, sep, value = line.partition("=")
        if sep and key.strip().upper().startswith(prefix):
            entries[key.strip()] = value.strip().strip("'\"")
    return entries


def _config_subtrees(node: object, needle: str, path: tuple[str, ...] = ()) -> dict[tuple[str, ...], object]:
    found: dict[tuple[str, ...], object] = {}
    if isinstance(node, dict):
        for key, value in node.items():
            here = (*path, str(key))
            if needle in str(key).lower():
                found[here] = value
            else:
                found |= _config_subtrees(value, needle, here)
    return found


def platform_settings(home: Home, platform: str) -> dict[str, object]:
    """Every setting a user made for *platform*, from the home's secrets and its config."""
    config_file = home.path / "config.yaml"
    config = YAML(typ="safe").load(config_file.read_text(encoding="utf-8")) if config_file.is_file() else {}
    return {
        "secrets": _env_entries(home, platform.upper() + "_"),
        "config": _config_subtrees(config or {}, platform.lower()),
    }


def default_package_home(world: World) -> Home:
    world.snapshots["default package"] = default_package(latest_release_tag(), world.build_cache)
    home = world.new_home()
    write_hermes_home(home.path, world.model.base_url)
    world.home = home
    return home


@given("a home from the default Hermes package with a configured Telegram gateway")
def home_with_telegram_gateway(world: World) -> None:
    home = default_package_home(world)
    package = world.snapshots["default package"]
    for key, value in (("TELEGRAM_BOT_TOKEN", "123456:acceptance-fake-token"), ("TELEGRAM_ALLOWED_USERS", "4242")):
        done = package.run(home, "config", "set", key, value)
        if done.returncode != 0:
            raise RuntimeError(f"{package.name} could not configure Telegram: {done.output[-2000:]}")
    settings = platform_settings(home, "telegram")
    if not settings["secrets"]:
        raise RuntimeError("the default package wrote no Telegram settings")
    world.snapshots["telegram settings"] = settings
