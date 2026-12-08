"""Release candidates qualified against real homes from every supported origin, in real installs."""

from __future__ import annotations

from pytest_bdd import given, parsers, then, when

from tests.acceptance.drivers.origin_homes import OLD_FORK_BUILD, fixture_manifest
from tests.acceptance.drivers.qualification import (
    ACCEPTANCE_IMAGE, Qualification, candidate_dropping_memories, qualify, this_candidate)
from tests.acceptance.steps.world import World

# Every origin a candidate must keep homes from: the latest default-package release, the release the
# fork last merged from, and the earlier fork build's (encrypted) homes.
ORIGINS = ["latest-release", "merged-release", "old-fork"]
FINDINGS = ("session", "memory", "skill", "credential")
NOT_VERIFIED = "not verified"


def _qualified(world: World) -> Qualification:
    return world.snapshots["qualification"]


def _run(world: World, platforms: list[str]) -> None:
    world.snapshots["qualification"] = qualify(
        world.snapshots["candidate"], world.root / "qualification", origins=world.snapshots["origins"],
        platforms=platforms)


@given("a release candidate")
def release_candidate(world: World) -> None:
    world.snapshots["candidate"] = this_candidate()


@given("a home from each supported origin, each with a known session, memory, skill and credential")
def homes_from_every_origin(world: World) -> None:
    # The qualification makes them with the origins' own builds; the report records what each holds.
    world.snapshots["origins"] = ORIGINS


@when("the candidate is qualified on Linux and macOS")
def qualified_on_linux_and_macos(world: World) -> None:
    _run(world, ["linux", "macos"])


def _rows(report: dict, platform: str) -> dict[str, dict]:
    return {row["origin"]: row for row in report["rows"] if row["platform"] == platform}


def _not_verified(report: dict, platform: str) -> None:
    """*platform* reads "not verified" everywhere it appears, and is never counted as tried."""
    assert report["platforms"][platform]["status"] == NOT_VERIFIED, report["platforms"][platform]
    assert platform not in report["claimed_platforms"], f"{platform} is claimed although it was not tried"
    rows = _rows(report, platform)
    assert set(rows) == set(report_origins(report)), f"{platform} does not list every origin: {sorted(rows)}"
    for origin, row in rows.items():
        cells = {name: row[name] for name in (*FINDINGS, "status")}
        assert set(cells.values()) == {NOT_VERIFIED}, f"{platform} · {origin} reads {cells}, not 'not verified'"


def report_origins(report: dict) -> list[str]:
    return [origin["name"] for origin in report["origins"]]


@then("the report lists, for every origin and platform, that its session, memory, skill and credential were found")
def everything_found(world: World) -> None:
    report = _qualified(world).report
    assert report_origins(report) == ORIGINS, f"the report covers {report_origins(report)}, not every origin"
    for origin in report["origins"]:
        assert origin["known"] and not origin["error"], f"the home from {origin['name']} was not made: {origin['error']}"
    linux = f"linux/{ACCEPTANCE_IMAGE}"
    assert linux in report["claimed_platforms"], f"Linux was not qualified: {report['platforms'].get(linux)}"
    for platform in report["platforms"]:
        if platform not in report["claimed_platforms"]:
            _not_verified(report, platform)  # macOS here: there is no macOS machine to try it on
            continue
        rows = _rows(report, platform)
        assert set(rows) == set(ORIGINS), f"{platform} lists {sorted(rows)}"
        for origin, row in rows.items():
            missing = [name for name in FINDINGS if row[name] is not True]
            assert not missing, f"{platform} · {origin}: {missing} not found ({row.get('error')}): {row.get('detail')}"
    assert "macos" in report["platforms"], "the report does not mention macOS at all"


@then("the candidate is marked releasable")
def releasable(world: World) -> None:
    qualification = _qualified(world)
    assert qualification.report["releasable"] is True, f"held back by: {qualification.report['held_back_by']}"
    assert qualification.returncode == 0
    assert "**releasable**" in qualification.markdown


@given("a release candidate that drops memories written before a given fork build")
def candidate_dropping_old_memories(world: World) -> None:
    build_version = fixture_manifest(OLD_FORK_BUILD)["settings_version"]
    world.snapshots["candidate"] = candidate_dropping_memories(world.root, build_version)


@given(parsers.parse('a home from that fork build with a memory "{memory}"'))
def home_from_that_fork_build(world: World, memory: str) -> None:
    assert fixture_manifest(OLD_FORK_BUILD)["memory"] == memory, "the fork build's home holds another memory"
    world.snapshots["origins"] = ["old-fork"]


@when("the candidate is qualified")
def qualified(world: World) -> None:
    _run(world, ["linux"])


@then("the candidate is marked not releasable")
def not_releasable(world: World) -> None:
    qualification = _qualified(world)
    assert qualification.report["releasable"] is False, "a candidate that lost a memory is releasable"
    assert qualification.returncode != 0
    assert "**held back**" in qualification.markdown


@then(parsers.parse('the report names the origin, the platform and the missing memory "{memory}"'))
def names_missing_memory(world: World, memory: str) -> None:
    qualification = _qualified(world)
    platform = f"linux/{ACCEPTANCE_IMAGE}"
    row = _rows(qualification.report, platform)["old-fork"]
    assert row["status"] == "failed" and row["memory"] is False, f"the lost memory is not reported: {row}"
    assert row["missing"].get("memory") == memory, f"the report names {row['missing']}, not the memory"
    label = next(o["label"] for o in qualification.report["origins"] if o["name"] == "old-fork")
    assert OLD_FORK_BUILD in label
    named = [reason for reason in qualification.report["held_back_by"]
             if platform in reason and label in reason and memory in reason]
    assert named, f"no reason names {platform}, {label} and {memory!r}: {qualification.report['held_back_by']}"
    assert all(part in qualification.markdown for part in (platform, label, memory))


@given("a release candidate qualified on Linux only")
def qualified_on_linux_only(world: World) -> None:
    world.snapshots["candidate"] = this_candidate()
    world.snapshots["origins"] = ORIGINS
    _run(world, ["linux"])


@when("the qualification report is produced")
def report_produced(world: World) -> None:
    assert _qualified(world).report["claimed_platforms"], "no Linux platform was qualified"


@then("macOS is reported as not verified, not as passing")
def macos_not_verified(world: World) -> None:
    qualification = _qualified(world)
    _not_verified(qualification.report, "macos")
    macos = [line for line in qualification.markdown.splitlines() if line.startswith("| macos |")]
    assert macos and all(NOT_VERIFIED in line and "found" not in line and "passed" not in line for line in macos), macos
