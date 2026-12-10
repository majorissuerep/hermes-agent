"""Tests for appending verified Linux AppImage rows to the Canary downloads page."""
from __future__ import annotations

import pytest

from scripts.releases import downloads_page, linux, r2
from tests.scripts.test_release_linux import (
    COMMIT,
    _good_evidence,
    _inputs,
    _seed_artifacts,
    _stage_both_arches_via_handoff,
)
from tests.scripts.test_release_r2 import r2_server


def _render_canary_page(
    tag: str,
    base_url: str,
    *,
    include_linux: bool = False,
    with_marker: bool = False,
    include_light: bool = True,
) -> str:
    from hermes_cli.update_channel import artifact_version, release_version

    version = release_version(tag)
    assert version
    fv = artifact_version(version)
    prefix = f"releases/tag/{tag}/"
    names = [
        f"{prefix}HermesBundled-{fv}-mac-arm64.dmg",
        f"{prefix}HermesBundled-{fv}-win-x64.msixbundle",
        f"{prefix}HermesBundled-{fv}-win-arm64.msixbundle",
    ]
    if include_light:
        names.append(f"{prefix}HermesLight-{fv}-win-x64.msix")
    if include_linux:
        names.extend([
            f"{prefix}HermesBundled-{fv}-linux-x86_64.AppImage",
            f"{prefix}HermesBundled-{fv}-linux-arm64.AppImage",
        ])
    page = downloads_page.render_page(tag, downloads_page.parse_assets(names), base_url)
    page = page.replace("<!-- hermes-linux-rows -->\n", "").replace("<!-- hermes-linux-rows -->", "")
    if with_marker and not include_linux:
        page = page.replace("</tbody>\n</table>", "<!-- hermes-linux-rows -->\n</tbody>\n</table>", 1)
    return page


@pytest.mark.parametrize(
    "case",
    [
        "wrong-tag",
        "missing-meta",
        "duplicate-meta",
        "no-desktop-table",
        "missing-arm64",
        "wrong-arch-token",
        "light-app",
        "non-linux-key",
        "wrong-version",
        "path-traversal",
        "duplicate-marker",
    ],
)
def test_insert_linux_rows_fails_closed_on_invalid_page_or_keys(case):
    tag = "canary.20261208T064730Z-v1.0.0"
    base_url = "https://cdn.example"
    fv = "1.0.0_canary.20261208T064730Z"
    x64_key = f"releases/tag/{tag}/HermesBundled-{fv}-linux-x86_64.AppImage"
    arm64_key = f"releases/tag/{tag}/HermesBundled-{fv}-linux-arm64.AppImage"

    base_page = _render_canary_page(tag, base_url, with_marker=True)
    meta = f'<meta name="hermes-build" content="{tag}">'
    light_only = downloads_page.parse_assets([f"releases/tag/{tag}/HermesLight-{fv}-win-x64.msix"])
    cases = {
        "wrong-tag": (_render_canary_page("canary.20261209T064730Z-v1.0.0", base_url, with_marker=True), [x64_key, arm64_key]),
        "missing-meta": (base_page.replace(meta, ""), [x64_key, arm64_key]),
        "duplicate-meta": (base_page.replace(meta, f"{meta}\n{meta}", 1), [x64_key, arm64_key]),
        "no-desktop-table": (downloads_page.render_page(tag, light_only, base_url), [x64_key, arm64_key]),
        "missing-arm64": (base_page, [x64_key]),
        "wrong-arch-token": (base_page, [f"releases/tag/{tag}/HermesBundled-{fv}-linux-x64.AppImage", arm64_key]),
        "light-app": (base_page, [f"releases/tag/{tag}/HermesLight-{fv}-linux-x86_64.AppImage", arm64_key]),
        "non-linux-key": (base_page, [f"releases/tag/{tag}/HermesBundled-{fv}-mac-arm64.dmg", arm64_key]),
        "wrong-version": (base_page, [f"releases/tag/{tag}/HermesBundled-0.9.0_canary.20261208T064730Z-linux-x86_64.AppImage", arm64_key]),
        "path-traversal": (base_page, [f"../escape/HermesBundled-{fv}-linux-x86_64.AppImage", arm64_key]),
        "duplicate-marker": (base_page.replace("<!-- hermes-linux-rows -->", "<!-- hermes-linux-rows -->\n<!-- hermes-linux-rows -->", 1), [x64_key, arm64_key]),
    }
    page, keys = cases[case]
    assert downloads_page.insert_linux_rows_into_channel_page(page, tag=tag, linux_keys=keys, base_url=base_url) is None


def test_publish_admitted_canary_fails_closed_when_page_missing_or_mismatched(
    request,
    monkeypatch,
    capsys,
):
    server = request.getfixturevalue("r2_server")
    tag = "canary.20261208T064730Z-v1.0.0"
    newer_tag = "canary.20261209T064730Z-v1.0.0"
    base_url = "https://cdn.example"
    monkeypatch.setenv("CLOUDFLARE_R2_PUBLIC_URL", base_url)
    feeds, bytes_by_key = _inputs(tag)
    _seed_artifacts(server, bytes_by_key)
    authority = linux.ChannelAuthority(
        channel="canary",
        claim_tag=tag,
        commit=COMMIT,
        publish_canary_succeeded=True,
    )

    page_key = "releases/canary/index.html"
    missing_res = linux.publish_admitted(
        tag=tag,
        commit=COMMIT,
        feeds_by_arch=feeds,
        arch_evidence=_good_evidence(tag),
        authority=authority,
    )
    assert missing_res["published"] is True
    assert missing_res["canary_page"] == "skipped:missing"
    assert page_key not in server.store
    assert not any(m == "PUT" and p.endswith(page_key) for m, p, _ in server.requests)
    assert capsys.readouterr().err

    newer_bytes = _render_canary_page(newer_tag, base_url, with_marker=True).encode("utf-8")
    server.store[page_key] = (newer_bytes, '"newer-v1"')
    server.requests.clear()

    mismatch_res = linux.publish_admitted(
        tag=tag,
        commit=COMMIT,
        feeds_by_arch=feeds,
        arch_evidence=_good_evidence(tag),
        authority=authority,
    )
    assert mismatch_res["published"] is True
    assert mismatch_res["canary_page"] == "skipped:mismatched_build"
    assert server.store[page_key][0] == newer_bytes
    assert not any(m == "PUT" and p.endswith(page_key) for m, p, _ in server.requests)
    assert capsys.readouterr().err


def test_publish_admitted_canary_handles_412_conflict_by_rereading_once(
    request,
    monkeypatch,
):
    server = request.getfixturevalue("r2_server")
    tag = "canary.20261208T064730Z-v1.0.0"
    base_url = "https://cdn.example"
    monkeypatch.setenv("CLOUDFLARE_R2_PUBLIC_URL", base_url)
    feeds, bytes_by_key = _inputs(tag)
    _seed_artifacts(server, bytes_by_key)
    page_key = "releases/canary/index.html"
    initial_page = _render_canary_page(tag, base_url, include_linux=False, with_marker=True)
    server.store[page_key] = (initial_page.encode("utf-8"), '"etag-v1"')

    concurrent_html = _render_canary_page(tag, base_url, include_linux=True)

    real_signed_request = r2.signed_request
    injected = {"done": False}

    def inject_race_before_first_page_put(method, url, *args, **kwargs):
        if method == "PUT" and url.endswith(page_key) and not injected["done"]:
            injected["done"] = True
            server.store[page_key] = (concurrent_html.encode("utf-8"), '"etag-v2"')
        return real_signed_request(method, url, *args, **kwargs)

    monkeypatch.setattr(r2, "signed_request", inject_race_before_first_page_put)
    authority = linux.ChannelAuthority(
        channel="canary",
        claim_tag=tag,
        commit=COMMIT,
        publish_canary_succeeded=True,
    )

    result = linux.publish_admitted(
        tag=tag,
        commit=COMMIT,
        feeds_by_arch=feeds,
        arch_evidence=_good_evidence(tag),
        authority=authority,
    )
    assert result["published"] is True
    assert result["written"] == [
        "releases/linux/canary/canary-linux.yml",
        "releases/linux/canary/canary-linux-arm64.yml",
    ]
    page_puts = [(p, h) for m, p, h in server.requests if m == "PUT" and p.endswith(page_key)]
    page_gets = [p for m, p, _ in server.requests if m == "GET" and p.endswith(page_key)]
    assert len(page_gets) == 2
    assert result["canary_page"] == "unchanged"
    assert len(page_puts) == 1
    assert server.store[page_key][0].decode("utf-8") == concurrent_html


def test_publish_admitted_canary_page_failure_or_repeated_412_never_fails_published_feeds(
    request,
    monkeypatch,
    capsys,
):
    server = request.getfixturevalue("r2_server")
    tag = "canary.20261208T064730Z-v1.0.0"
    base_url = "https://cdn.example"
    monkeypatch.setenv("CLOUDFLARE_R2_PUBLIC_URL", base_url)
    feeds, bytes_by_key = _inputs(tag)
    _seed_artifacts(server, bytes_by_key)
    page_key = "releases/canary/index.html"
    initial_bytes = _render_canary_page(tag, base_url, with_marker=True).encode("utf-8")
    server.store[page_key] = (initial_bytes, '"etag-v1"')
    server.fail_put = page_key
    authority = linux.ChannelAuthority(
        channel="canary",
        claim_tag=tag,
        commit=COMMIT,
        publish_canary_succeeded=True,
    )

    failed = linux.publish_admitted(
        tag=tag,
        commit=COMMIT,
        feeds_by_arch=feeds,
        arch_evidence=_good_evidence(tag),
        authority=authority,
    )
    assert failed["published"] is True
    assert failed["written"] == [
        "releases/linux/canary/canary-linux.yml",
        "releases/linux/canary/canary-linux-arm64.yml",
    ]
    assert failed["canary_page"] == "failed"
    for key in failed["written"]:
        assert key in server.store
    assert server.store[page_key][0] == initial_bytes
    assert capsys.readouterr().err

    server.fail_put = None
    real_signed_request = r2.signed_request
    race_version = {"n": 1}

    def bump_etag_before_every_page_put(method, url, *args, **kwargs):
        if method == "PUT" and url.endswith(page_key):
            race_version["n"] += 1
            server.store[page_key] = (initial_bytes, f'"etag-v{race_version["n"]}"')
        return real_signed_request(method, url, *args, **kwargs)

    monkeypatch.setattr(r2, "signed_request", bump_etag_before_every_page_put)
    server.requests.clear()
    conflicted = linux.publish_admitted(
        tag=tag,
        commit=COMMIT,
        feeds_by_arch=feeds,
        arch_evidence=_good_evidence(tag),
        authority=authority,
    )
    assert conflicted["published"] is True
    assert conflicted["skipped"] == [
        "releases/linux/canary/canary-linux.yml",
        "releases/linux/canary/canary-linux-arm64.yml",
    ]
    assert conflicted["canary_page"] == "skipped:conflict"
    assert len([p for m, p, _ in server.requests if m == "PUT" and p.endswith(page_key)]) == 2
    assert server.store[page_key][0] == initial_bytes
    assert capsys.readouterr().err

    monkeypatch.setattr(r2, "signed_request", real_signed_request)
    server.requests.clear()
    repaired = linux.publish_admitted(
        tag=tag,
        commit=COMMIT,
        feeds_by_arch=feeds,
        arch_evidence=_good_evidence(tag),
        authority=authority,
    )
    assert repaired["published"] is True
    assert repaired["canary_page"] == "updated"
    assert server.store[page_key][0].decode("utf-8") == _render_canary_page(tag, base_url, include_linux=True)


def test_publish_from_env_uses_env_public_url_for_canary_page_and_stable_never_touches_pages(
    tmp_path,
    request,
):
    server = request.getfixturevalue("r2_server")
    tag = "canary.20261208T064730Z-v1.0.0"
    custom_base = "https://canary-cdn.example"
    _stage_both_arches_via_handoff(tmp_path, tag)
    page_key = "releases/canary/index.html"
    server.store[page_key] = (_render_canary_page(tag, custom_base, with_marker=True).encode("utf-8"), '"env-v1"')
    server.requests.clear()

    res = linux.publish_from_env({
        "RELEASE_TAG": tag,
        "RELEASE_ARCHIVE_TAG": tag,
        "RELEASE_COMMIT": COMMIT,
        "LINUX_X64_STAGED": "true",
        "LINUX_X64_SMOKE_PASSED": "true",
        "LINUX_ARM64_STAGED": "true",
        "LINUX_ARM64_SMOKE_PASSED": "true",
        "PUBLISH_CANARY_RESULT": "success",
        "CLOUDFLARE_R2_PUBLIC_URL": custom_base + "/",
    })
    assert res["published"] is True
    rendered = server.store[page_key][0].decode("utf-8")
    assert rendered == _render_canary_page(tag, custom_base, include_linux=True)
    assert res["canary_page"] == "updated"

    stable_tag = "v1.0.0"
    stable_archive = "rc.1-v1.0.0"
    stable_feeds, stable_bytes = _inputs(stable_tag, archive=stable_archive)
    _seed_artifacts(server, stable_bytes)
    stable_page = _render_canary_page(stable_tag, custom_base, with_marker=True).encode("utf-8")
    server.store["releases/stable/index.html"] = (stable_page, '"stable-v1"')
    server.requests.clear()

    stable_res = linux.publish_admitted(
        tag=stable_tag,
        commit=COMMIT,
        archive=stable_archive,
        feeds_by_arch=stable_feeds,
        arch_evidence=_good_evidence(stable_archive),
        authority=linux.ChannelAuthority("stable", stable_archive, COMMIT, sequencer_promoted=True),
    )
    assert stable_res["published"] is True
    assert stable_res["canary_page"] is None
    assert not any(p.endswith("index.html") for _, p, _ in server.requests)
    assert server.store["releases/stable/index.html"][0] == stable_page
