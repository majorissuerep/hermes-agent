"""Settings upgrades whichever line of history stamped a home: the default package or the old fork."""

from __future__ import annotations

import json
import re
import subprocess

from pytest_bdd import given, then, when
from ruamel.yaml import YAML

from tests.acceptance.drivers.builds import REPO_ROOT, Home, default_package, latest_release_tag
from tests.acceptance.drivers.origin_homes import OLD_FORK_BUILD, fixture_manifest
from tests.acceptance.steps.compatibility import home_bytes
from tests.acceptance.steps.encrypted_homes import old_fork_home
from tests.acceptance.steps.unlock import run_fork
from tests.acceptance.steps.world import World
from tests.fakes.fake_llm_provider import Text, write_hermes_home

_COLLIDING_VERSION = 52
# A setting the default package's step 52 moves from .env into config.yaml, chosen by the user after
# that step ran: a home that ran step 52 a second time would have it moved.
_AGENT_BROWSER_ENGINE = ("AGENT_BROWSER_ENGINE", "lightpanda")
_UNKNOWN_VERSION = "52.1"
_SETTINGS_FILES = ("config.yaml", ".env")


def _yaml(home: Home) -> dict:
    return YAML(typ="safe").load((home.path / "config.yaml").read_text(encoding="utf-8")) or {}


def _env(home: Home) -> dict[str, str]:
    path = home.path / ".env"
    if not path.is_file():
        return {}
    pairs = (line.partition("=") for line in path.read_text(encoding="utf-8").splitlines())
    return {k.strip(): v.strip().strip("'\"") for k, sep, v in pairs if sep and not k.lstrip().startswith("#")}


def _setting(world: World, key: str):
    """A setting as the user reads it back (``hermes config get``), or None when it is not set."""
    shown = run_fork(world, "config", "get", key, "--raw", "--json", timeout=120)
    if shown.returncode != 0:
        assert "not set" in shown.output, f"`hermes config get {key}` failed:\n{shown.output[-1500:]}"
        return None
    return json.loads(shown.stdout.strip().splitlines()[-1])


def _release_stamping(version: int) -> str:
    """The default-package release whose settings version is *version*."""
    tags = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "for-each-ref", "--sort=creatordate", "--format=%(refname:short)",
         "refs/tags/v[0-9]*"], capture_output=True, text=True, check=True).stdout.split()
    for tag in tags:
        if "+" in tag:
            continue  # canaries and channel builds are not releases
        shown = subprocess.run(["git", "-C", str(REPO_ROOT), "show", f"{tag}:hermes_cli/config_defaults.py"],
                               capture_output=True, text=True, check=False)
        if re.search(rf'"_config_version":\s*{version}\b', shown.stdout):
            return tag
    raise LookupError(f"no default-package release stamps settings version {version}")


def _run_package(world: World, package, *args: str) -> None:
    done = package.run(world.home, *args, timeout=240)
    if done.returncode != 0:
        raise RuntimeError(f"{package.name} `{' '.join(args)}` failed: {done.output[-2000:]}")


@given("a fork home whose settings are stamped as version 52 by the old fork")
def fork_home_at_52(world: World) -> None:
    manifest = fixture_manifest(OLD_FORK_BUILD)
    assert manifest["settings_version"] == _COLLIDING_VERSION, "the fixture's settings carry another stamp"
    old_fork_home(world, OLD_FORK_BUILD, manifest["passphrase"])
    world.snapshots["passphrase"] = manifest["passphrase"]
    world.snapshots["user settings"] = {
        "model.provider": "custom", "model.base_url": f"http://127.0.0.1:{manifest['provider_port']}/v1",
        "model.default": "fake-model", "model.api_key": manifest["credential"], "model.context_length": 128000}


@given("in those settings a browser backend choice that the default package's version 52 retires")
def fork_browser_backend(world: World) -> None:
    assert world.snapshots["manifest"]["browser_backend"], "the fixture's settings hold no browser backend"


@given("a home whose settings are stamped as version 52 by the default package")
def package_home_at_52(world: World) -> None:
    package = default_package(_release_stamping(_COLLIDING_VERSION), world.build_cache)
    world.home = world.new_home()
    write_hermes_home(world.home.path, world.model.base_url)
    world.model.push(Text("Noted."))
    _run_package(world, package, "chat", "-q", "remember the plan", "--yolo")
    _run_package(world, package, "config", "migrate")  # the user brings the settings up to the release
    stamp = _yaml(world.home).get("_config_version")
    if stamp != _COLLIDING_VERSION:
        raise RuntimeError(f"{package.name} stamped its settings {stamp!r}, not {_COLLIDING_VERSION}")
    _run_package(world, package, "config", "set", *_AGENT_BROWSER_ENGINE)
    _run_package(world, package, "gateway", "stop")
    world.snapshots.update(settings_before=_yaml(world.home), env_before=_env(world.home))


@given("a home whose settings carry a version that neither the default package nor the fork ever wrote")
def home_with_unknown_version(world: World) -> None:
    package = default_package(latest_release_tag(), world.build_cache)
    world.home = world.new_home()
    write_hermes_home(world.home.path, world.model.base_url)
    world.model.push(Text("Noted."))
    _run_package(world, package, "chat", "-q", "remember the plan", "--yolo")
    _run_package(world, package, "gateway", "stop")
    config = world.home.path / "config.yaml"
    text = config.read_text(encoding="utf-8")
    stamped = re.sub(r"(?m)^_config_version:.*$", f"_config_version: {_UNKNOWN_VERSION}", text)
    config.write_text(stamped if stamped != text else text + f"_config_version: {_UNKNOWN_VERSION}\n",
                      encoding="utf-8")
    world.snapshots["home_bytes"] = home_bytes(world.home)


@when("the user starts the normalized build on that home")
def start_normalized(world: World) -> None:
    world.snapshots["first fork request"] = len(world.model.main_requests())
    world.model.push(Text("hello again"))
    world.outcome = run_fork(world, "chat", "-q", "hello again", "--yolo")


@then("the retired browser backend choice is gone from the settings")
def browser_backend_gone(world: World) -> None:
    assert world.outcome.returncode == 0, f"the build did not start on that home:\n{world.outcome.output[-2000:]}"
    assert _setting(world, "browser.backend") is None, "browser.backend is still in the settings"


@then("every other setting the user chose keeps its value")
def other_settings_kept(world: World) -> None:
    for key, value in world.snapshots["user settings"].items():
        assert _setting(world, key) == value, f"{key} no longer holds {value!r}"


def _settings_bytes(home: Home) -> dict[str, bytes]:
    return {name: (home.path / name).read_bytes() for name in _SETTINGS_FILES if (home.path / name).is_file()}


@then("each upgrade step after 52 is applied once")
def later_steps_once(world: World) -> None:
    from hermes_cli.config_defaults import DEFAULT_CONFIG

    assert world.outcome.returncode == 0, f"the build did not start on that home:\n{world.outcome.output[-2000:]}"
    after = _yaml(world.home)
    assert after.get("_config_version") == DEFAULT_CONFIG["_config_version"], (
        f"the settings stopped at version {after.get('_config_version')!r}")
    name, value = _AGENT_BROWSER_ENGINE
    assert _env(world.home).get(name) == value and "engine" not in (after.get("browser") or {}), (
        "step 52 ran a second time: it moved the browser setting chosen after it into config.yaml")
    settled = _settings_bytes(world.home)
    again = world.fork.run(world.home, "chat", "-q", "hello once more", "--yolo", timeout=240)
    assert again.returncode == 0, f"the build did not start again:\n{again.output[-2000:]}"
    assert _settings_bytes(world.home) == settled, "a second start applied upgrade steps again"


@then("every setting the user chose keeps its value")
def settings_kept(world: World) -> None:
    before, after = world.snapshots["settings_before"], _yaml(world.home)
    changed = sorted(k for k in before.keys() | after.keys()
                     if k != "_config_version" and before.get(k) != after.get(k))
    assert not changed, f"the build changed the user's settings {changed}"
    assert _env(world.home) == world.snapshots["env_before"], "the build changed the user's .env settings"


@then("the build refuses to upgrade the settings, naming the version it found")
def refuses_unknown_version(world: World) -> None:
    said = " ".join(world.outcome.output.split())
    assert world.outcome.returncode not in (0, None), f"the build ran on settings of unknown origin:\n{said[-1500:]}"
    assert f"settings version {_UNKNOWN_VERSION}" in said, f"the refusal does not name {_UNKNOWN_VERSION}:\n{said[-1500:]}"
    assert not world.model.main_requests()[world.snapshots["first fork request"]:], "the build reached the model"


@then("the settings are byte-for-byte unchanged")
def settings_unchanged(world: World) -> None:
    before, after = world.snapshots["home_bytes"], home_bytes(world.home)
    changed = sorted(name for name in _SETTINGS_FILES if before.get(name) != after.get(name))
    assert not changed, f"the build changed {changed}"
