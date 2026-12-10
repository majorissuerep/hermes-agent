#!/usr/bin/env python3
"""Qualify a release candidate: real installs in disposable Linux containers holding real homes,
driven through the real terminal against a fake model.

For each Linux image, in a fresh container: the candidate's ``scripts/install.sh`` installs it from a
local bare repository standing in for the mirror (the candidate on ``main``, tagged as the release),
and a first chat runs at the terminal. Then a home from each supported origin is put in place — made
by the latest default-package release, by the release the fork last merged from, and by the old fork
build (its committed encrypted fixture, unlocked by typing the passphrase) — and the candidate must
find its session, memory, skill and credential. The default package then reopens its home. The
report (JSON and Markdown) reads "not verified" for every platform the run did not try (macOS here).

Run from the repository root with the test interpreter (``source ./activate``; ``$__HERMES_TEST_PYTHON``):

    python scripts/e2e/qualify_release.py --candidate HEAD --work DIR
    python scripts/e2e/qualify_release.py --candidate SHA --images ubuntu-24.04 --origins old-fork --work DIR

Exit status: 0 releasable, 1 held back, 2 usage or harness error before any report.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
import traceback
import uuid
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from scripts.e2e.qual_container import IMAGES, Container
from scripts.e2e.qual_legs import (
    DefaultPackage, Machine, fresh_install, make_package_home, origin_checks, place_home, return_to_default, stop_runtime)
from scripts.e2e.qual_report import NOT_VERIFIED, SUPPORTED_ORIGINS, Origin, Report
from tests.acceptance.drivers.builds import Home, default_package, latest_release_tag
from tests.acceptance.drivers.origin_homes import (
    OLD_FORK_BUILD, KnownContents, extract_old_fork_home, fixture_manifest, old_fork_contents, serve_on_port, write_skill)
from tests.fakes.fake_llm_provider import FakeLLMServer, write_hermes_home

PLATFORMS = ("linux", "macos")
_MACOS_REASON = "no macOS machine: this harness qualifies Linux containers only"
_UPDATE_SCRIPT = REPO / "scripts" / "e2e" / "old_fork_update.py"
# Fork builds whose own updater existing installs run: the published ones (v1.0.1, the lightweight v1.1.0,
# the mirror's main before v2, v2.0.0) and the last fork build, whose homes the fixture comes from.
OLD_UPDATERS = {
    "5e8ea9760d": "v1.0.1",
    "43204f0783": "v1.1.0",
    "d34d74f273": "mirror main",
    OLD_FORK_BUILD: "last fork build",
    "e57ceda642": "v2.0.0",
}
# What each default-package home is known to hold (the release writes all of it itself).
_PACKAGE_CONTENTS = {
    "latest-release": dict(session="plan the launch review", memory="prefers metric units", skill="weekly-report",
                           credential="sk-qualification-latest-release"),
    "merged-release": dict(session="pack for the coast", memory="prefers window seats", skill="weekly-report",
                           credential="sk-qualification-merged-release"),
}
_OLD_FORK_SKILL = "release-checklist"
# What the report records of an origin beside its home's known contents: where its parts come from.
_HOST_FACTS = ("tag", "home", "tree", "seed")


def _failure(exc: BaseException) -> str:
    """What broke, for the report: the error and where it was raised."""
    return f"{type(exc).__name__}: {exc}"[:2000] + "\n" + "".join(traceback.format_tb(exc.__traceback__, limit=-4))


def _git(repo: Path, *args: str, timeout: float = 600) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8", check=True,
                          timeout=timeout, stdin=subprocess.DEVNULL).stdout.strip()


def export_mirror(repo: Path, commit: str, release_tag: str, mirror: Path) -> None:
    """A bare repository holding only the candidate: ``main`` and an annotated release tag at it."""
    subprocess.run(["git", "init", "-q", "--bare", str(mirror)], check=True, stdin=subprocess.DEVNULL, timeout=60)
    bare = ["git", "--git-dir", str(mirror)]
    subprocess.run([*bare, "fetch", "-q", "--no-tags", str(repo), f"{commit}:refs/heads/main"], check=True,
                   timeout=1800, stdin=subprocess.DEVNULL)
    subprocess.run([*bare, "-c", "user.name=Release qualification", "-c", "user.email=qualification@localhost",
                    "tag", "-a", "-m", f"release candidate {release_tag}", release_tag, commit], check=True,
                   stdin=subprocess.DEVNULL, timeout=60)
    # The installer clones blobless; lazy blob fetches ask for objects by id.
    for key in ("uploadpack.allowFilter", "uploadpack.allowAnySHA1InWant"):
        subprocess.run([*bare, "config", key, "true"], check=True, stdin=subprocess.DEVNULL, timeout=60)


def _package_origin(name: str, tag: str, work: Path, model: FakeLLMServer) -> Origin:
    """A default-package origin: its release tree, and the settings and skill its home starts with.
    The release itself makes the home on each machine (``make_package_home``)."""
    when = "latest release" if name == "latest-release" else "release the fork last merged from"
    origin = Origin(name, f"default package {tag} ({when})", known=dict(_PACKAGE_CONTENTS[name]))
    try:
        tree = default_package(tag, work / "builds").source
        seed = Home(work / "seeds" / name / ".hermes", work / "seeds" / name)
        write_hermes_home(seed.path, model.base_url)
        write_skill(seed, origin.known["skill"])
        origin.known |= {"tag": tag, "tree": str(tree), "seed": str(seed.path)}
    except (OSError, subprocess.SubprocessError, LookupError) as exc:
        origin.error = _failure(exc)
    return origin


def _old_fork_origin(work: Path) -> Origin:
    origin = Origin("old-fork", f"old fork build {OLD_FORK_BUILD} (encrypted)")
    home, manifest = extract_old_fork_home(OLD_FORK_BUILD, work / "homes" / "old-fork")
    # Every fork build keeps skills as plain files (hermes_security/inventory.py); the fixture has none.
    write_skill(home, _OLD_FORK_SKILL)
    origin.known = old_fork_contents(manifest, _OLD_FORK_SKILL).to_json() | {"home": str(home.path)}
    return origin


def make_origins(names: list[str], repo: Path, commit: str, work: Path, model: FakeLLMServer) -> list[Origin]:
    origins = []
    for name in names:
        if name == "old-fork":
            origins.append(_old_fork_origin(work))
            continue
        tag = latest_release_tag() if name == "latest-release" else _git(
            repo, "describe", "--tags", "--abbrev=0", "--match", "v[0-9]*", commit)
        origins.append(_package_origin(name, tag, work, model))
    return origins


def _contents(origin: Origin) -> KnownContents:
    return KnownContents.from_json({k: v for k, v in origin.known.items() if k not in _HOST_FACTS})


def _qualify_package_origin(machine: Machine, origin: Origin, model: FakeLLMServer, platform: str,
                            report: Report) -> dict:
    package = DefaultPackage(machine, origin.known["tag"], Path(origin.known["tree"]))
    known = make_package_home(package, model, Path(origin.known["seed"]), {
        key: origin.known[key] for key in ("session", "memory", "skill", "credential")})
    found = origin_checks(machine, model, known)
    if origin.name == "latest-release":
        stop_runtime(machine)
        report.add_check("return to the default package", platform, return_to_default(package, model, known))
    found["detail"]["session id"] = known.session_id
    return found


def _qualify_fixture_origin(machine: Machine, origin: Origin) -> dict:
    known = _contents(origin)
    place_home(machine, origin.name, Path(origin.known["home"]), known.passphrase)
    fixture_model = serve_on_port(known.provider_port or 0)  # the encrypted config names this port
    try:
        return origin_checks(machine, fixture_model, known)
    finally:
        fixture_model.stop()


def _qualify_origins(report: Report, machine: Machine, platform: str, model: FakeLLMServer) -> None:
    for origin in report.origins:
        if origin.error:
            report.add_row(origin, platform, {}, error="its home could not be made")
            continue
        try:
            found = (_qualify_fixture_origin(machine, origin) if origin.name == "old-fork"
                     else _qualify_package_origin(machine, origin, model, platform, report))
        except Exception as exc:  # health: allow BLE001 -- one origin's breakage fails its row; the traceback is reported
            report.add_row(origin, platform, {}, error=_failure(exc))
            continue
        report.add_row(origin, platform, found)


def qualify_platform(report: Report, image: str, inputs: dict, model: FakeLLMServer, keep: bool) -> None:
    platform = f"linux/{image}"
    entry: dict[str, object] = {"status": "verified"}
    report.platforms[platform] = entry
    container = Container(f"qual-{inputs['run']}-{image}", image, (model.port, inputs["fixture_port"]))
    started = time.monotonic()
    try:
        entry["machine"] = container.start()
        machine = Machine(container, inputs["work"] / "evidence" / image)
        installed = fresh_install(machine, inputs["mirror"], inputs["install_sh"], model)
        report.add_check("fresh install and first chat", platform, installed)
        if not installed["installed"]:
            raise RuntimeError("the candidate did not install")
        _qualify_origins(report, machine, platform, model)
    except Exception as exc:  # health: allow BLE001 -- a machine that breaks fails its platform; the traceback is reported
        entry["error"] = _failure(exc)
        tried = {row["origin"] for row in report.rows if row["platform"] == platform}
        for origin in report.origins:
            if origin.name not in tried:
                report.add_row(origin, platform, {}, error="not reached: the machine failed first")
    finally:
        entry["seconds"] = round(time.monotonic() - started)
        if not keep:
            container.remove()


def old_fork_update(report: Report, repo: Path, commit: str, work: Path, updaters: list[str],
                    release_tag: str) -> None:
    """Updating an old fork install through its own updater, for each build in *updaters*, with an encrypted
    and a plain home: ``scripts/e2e/old_fork_update.py`` (it runs on this host and prints one JSON object
    whose ``ok`` is its verdict) when this checkout has it, else a "not run" check (never a passing one)."""
    if not _UPDATE_SCRIPT.is_file():
        report.add_check("update from an old fork install through its own updater", "linux", None,
                         reason=f"{_UPDATE_SCRIPT.relative_to(REPO)} is not in this checkout")
        return
    for old in updaters:
        for mode in ("--encrypted", "--plain"):
            done = subprocess.run([sys.executable, str(_UPDATE_SCRIPT), "--old", old, "--candidate", commit,
                                   "--repo", str(repo), "--release-tag", release_tag, mode,
                                   "--work", str(work / f"old-fork-update-{old}{mode[1:]}")],
                                  capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=7200,
                                  stdin=subprocess.DEVNULL, cwd=REPO, check=False)
            try:
                outcome = json.loads(done.stdout)
            except json.JSONDecodeError:
                outcome = {"stdout": done.stdout[-2000:], "stderr": done.stderr[-2000:]}
            passed = done.returncode == 0 and outcome.get("ok") is True
            label = f"{OLD_UPDATERS.get(old, 'fork build')} {old}"
            report.add_check(f"update from an old fork install ({label}) through its own updater ({mode[2:]})",
                             "linux (this host)", {"passed": passed, "detail": outcome})


def _arguments(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--candidate", default="HEAD", help="the candidate commit (any revision of --repo)")
    parser.add_argument("--repo", type=Path, default=REPO, help="the git repository holding the candidate")
    parser.add_argument("--release-tag", default="v2.1.0", help="the release the candidate would become")
    parser.add_argument("--images", default=",".join(IMAGES), help=f"Linux images to try, of {', '.join(IMAGES)}")
    parser.add_argument("--origins", default=",".join(SUPPORTED_ORIGINS),
                        help=f"origins whose homes to try, of {', '.join(SUPPORTED_ORIGINS)}")
    parser.add_argument("--platforms", default=",".join(PLATFORMS), help="platforms to qualify on: linux, macos")
    parser.add_argument("--work", type=Path, required=True, help="a new or empty directory for this run")
    parser.add_argument("--updaters", default=",".join(OLD_UPDATERS),
                        help="old fork builds (commits) whose own updater takes an install to the candidate")
    parser.add_argument("--keep-containers", action="store_true", help="leave the containers for inspection")
    args = parser.parse_args(argv)
    for value, known in ((args.images, IMAGES), (args.origins, SUPPORTED_ORIGINS), (args.platforms, PLATFORMS)):
        unknown = sorted(set(filter(None, value.split(","))) - set(known))
        if unknown:
            parser.error(f"unknown {', '.join(unknown)}; choose from {', '.join(known)}")
    return args


def _not_tried(report: Report, name: str, reason: str) -> None:
    report.platforms[name] = {"status": NOT_VERIFIED, "reason": reason}
    for origin in report.origins:
        report.add_row(origin, name, None)


def qualify(args: argparse.Namespace) -> Report:
    work = args.work.resolve()
    work.mkdir(parents=True, exist_ok=True)
    repo = args.repo.resolve()
    commit = _git(repo, "rev-parse", "--verify", f"{args.candidate}^{{commit}}")
    platforms = set(args.platforms.split(","))
    images = [i for i in args.images.split(",") if i] if "linux" in platforms else []
    with FakeLLMServer(prompt_tokens_fn=lambda body: len(json.dumps(body)) // 4) as model:
        export_mirror(repo, commit, args.release_tag, work / "mirror.git")
        install_sh = work / "install.sh"
        install_sh.write_text(_git(repo, "show", f"{commit}:scripts/install.sh") + "\n", encoding="utf-8")
        origins = make_origins([o for o in args.origins.split(",") if o], repo, commit, work, model)
        report = Report({"commit": commit, "release_tag": args.release_tag, "repo": str(repo)}, origins)
        inputs = {"run": uuid.uuid4().hex[:8], "work": work, "mirror": work / "mirror.git", "install_sh": install_sh,
                  "fixture_port": int(fixture_manifest(OLD_FORK_BUILD)["provider_port"])}
        for image in images:
            qualify_platform(report, image, inputs, model, args.keep_containers)
    for image in IMAGES:
        if f"linux/{image}" not in report.platforms:
            _not_tried(report, f"linux/{image}", "not tried in this run")
    _not_tried(report, "macos", _MACOS_REASON if "macos" in platforms else "not requested in this run")
    old_fork_update(report, repo, commit, work, [u for u in args.updaters.split(",") if u], args.release_tag)
    return report


def main(argv: list[str] | None = None) -> int:
    args = _arguments(argv)
    report = qualify(args)
    json_path, md_path = report.write(args.work.resolve() / "report")
    data = report.to_json()
    print(json.dumps({"releasable": data["releasable"], "report": str(json_path), "markdown": str(md_path),
                      "held_back_by": data["held_back_by"]}, indent=2))
    return 0 if data["releasable"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
