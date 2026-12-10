"""Behavior-contract tests for packaged Desktop channel refusal hints.

Verifies `set_install_channel` and `hermes update --set-channel` output,
exit code 2, refusal prefix preservation, and zero `config.yaml` mutation
across bundled Desktop Canary, custom channel-build (preview, stable-branded,
missing-identity, malformed) and commit-build installs.
"""

from __future__ import annotations

import json
import socket
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from hermes_cli.update_channel import default_channel, set_install_channel


def _hermes_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / ".hermes"
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    return home


def _write_stamp(root: Path, stamp: dict) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "install-stamp.json").write_text(json.dumps(stamp), encoding="utf-8")
    return root


class TestPackagedChannelRefusalHints:
    @pytest.mark.parametrize("mechanism", ["electron-updater", "app-installer", "external"])
    def test_packaged_canary_desktop_bundle_refuses_with_stable_hint(
        self, tmp_path, monkeypatch, mechanism
    ):
        home = _hermes_home(tmp_path, monkeypatch)
        cfg = home / "config.yaml"
        before = b"# preserve\nupdate: {}\n"
        cfg.write_bytes(before)
        root = _write_stamp(
            tmp_path / f"desktop-canary-{mechanism}",
            {
                "schemaVersion": 1,
                "payload": "bundled",
                "distribution": "desktop-app",
                "updateMechanism": mechanism,
                "tag": "canary.20261208T064730Z-v1.0.0",
                "source": "ci",
            },
        )

        with pytest.raises(ValueError) as exc:
            set_install_channel("stable", root)

        message = str(exc.value)
        assert message.startswith("channels don't apply here; updates are owned by desktop-app\n")
        assert "Canary" in message
        assert "nightly preview builds" in message
        assert "Hermes Agent Canary" in message
        assert "hermes-canary" in message
        assert "macOS/Windows" in message
        assert "Linux" in message
        assert "https://hermesagent.com/" in message
        assert "hermes-assets.nousresearch.com" not in message
        assert cfg.read_bytes() == before

    def test_packaged_custom_channel_bundle_refuses_with_stable_hint(self, tmp_path, monkeypatch):
        home = _hermes_home(tmp_path, monkeypatch)
        cfg = home / "config.yaml"
        before = b"# preserve\nupdate: {}\n"
        cfg.write_bytes(before)
        root = _write_stamp(
            tmp_path / "desktop-custom-channel",
            {
                "schemaVersion": 1,
                "payload": "bundled",
                "distribution": "desktop-app",
                "updateMechanism": "electron-updater",
                "source": "channel-build",
                "tag": None,
                "channelBuild": {
                    "channel": "r2-preview",
                    "identity": {
                        "token": "0123456789abcdef",
                        "displayName": "Hermes r2-preview",
                        "appId": "ai.hermes.channel.h0123456789abcdef",
                        "appNamePascal": "HermesChannel0123456789abcdef",
                        "artifactNamePascal": "HermesChannel0123456789abcdef",
                        "cliName": "hermes-r2-preview",
                        "windowsExecutableName": "HermesChannel0123456789abcdef",
                        "msixAppIdWithOrg": "NousResearch.HermesChannel0123456789abcdef",
                    },
                },
            },
        )

        with pytest.raises(ValueError) as exc:
            set_install_channel("stable", root)

        message = str(exc.value)
        assert message.startswith("channels don't apply here; updates are owned by desktop-app\n")
        assert "r2-preview" in message
        assert "side by side" in message
        assert "https://hermesagent.com/" in message
        assert "hermes-assets.nousresearch.com" not in message
        assert cfg.read_bytes() == before

    def test_packaged_stable_branded_custom_channel_does_not_promise_side_by_side_stable(
        self, tmp_path, monkeypatch
    ):
        home = _hermes_home(tmp_path, monkeypatch)
        cfg = home / "config.yaml"
        before = b"# preserve\nupdate: {}\n"
        cfg.write_bytes(before)
        root = _write_stamp(
            tmp_path / "desktop-stable-branded-channel",
            {
                "schemaVersion": 1,
                "payload": "bundled",
                "distribution": "desktop-app",
                "updateMechanism": "electron-updater",
                "source": "channel-build",
                "tag": None,
                "channelBuild": {
                    "channel": "r2-stable-rehearsal",
                    "identity": {
                        "token": "fedcba9876543210",
                        "displayName": "Hermes Agent",
                        "appId": "com.nousresearch.hermes-bundled",
                        "appNamePascal": "HermesBundled",
                        "artifactNamePascal": "HermesBundled",
                        "cliName": "hermes",
                        "windowsExecutableName": "Hermes Agent",
                        "msixAppIdWithOrg": "NousResearch.HermesBundled",
                    },
                },
            },
        )

        with pytest.raises(ValueError) as exc:
            set_install_channel("stable", root)

        message = str(exc.value)
        assert message.startswith("channels don't apply here; updates are owned by desktop-app\n")
        assert "r2-stable-rehearsal" in message
        assert "shares the Stable" in message
        assert "side-by-side" not in message
        assert "side by side" not in message
        assert "https://hermesagent.com/" in message
        assert "hermes-assets.nousresearch.com" not in message
        assert cfg.read_bytes() == before

    def test_packaged_custom_channel_without_identity_avoids_side_by_side_claim(
        self, tmp_path, monkeypatch
    ):
        home = _hermes_home(tmp_path, monkeypatch)
        cfg = home / "config.yaml"
        before = b"# preserve\nupdate: {}\n"
        cfg.write_bytes(before)
        root = _write_stamp(
            tmp_path / "desktop-custom-no-identity",
            {
                "schemaVersion": 1,
                "payload": "bundled",
                "distribution": "desktop-app",
                "updateMechanism": "electron-updater",
                "source": "channel-build",
                "tag": None,
                "channelBuild": {"channel": "r2-minimal"},
            },
        )

        with pytest.raises(ValueError) as exc:
            set_install_channel("stable", root)

        message = str(exc.value)
        assert message.startswith("channels don't apply here; updates are owned by desktop-app\n")
        assert "r2-minimal" in message
        assert "side-by-side" not in message
        assert "side by side" not in message
        assert "https://hermesagent.com/" in message
        assert cfg.read_bytes() == before

    def test_malformed_channel_build_bundle_falls_back_to_plain_refusal(self, tmp_path, monkeypatch):
        home = _hermes_home(tmp_path, monkeypatch)
        cfg = home / "config.yaml"
        before = b"# preserve\nupdate: {}\n"
        cfg.write_bytes(before)
        for name, extra in (
            ("missing-request", {}),
            ("invalid-channel", {"channelBuild": {"channel": "../bad"}}),
        ):
            root = _write_stamp(
                tmp_path / f"desktop-bad-channel-build-{name}",
                {
                    "schemaVersion": 1,
                    "payload": "bundled",
                    "distribution": "desktop-app",
                    "updateMechanism": "electron-updater",
                    "source": "channel-build",
                    "tag": None,
                    **extra,
                },
            )

            with pytest.raises(ValueError) as exc:
                set_install_channel("stable", root)

            assert str(exc.value) == "channels don't apply here; updates are owned by desktop-app"
            assert cfg.read_bytes() == before

    def test_bundled_desktop_commit_build_preserves_commit_build_refusal(self, tmp_path, monkeypatch):
        home = _hermes_home(tmp_path, monkeypatch)
        cfg = home / "config.yaml"
        before = b"# preserve\nupdate: {}\n"
        cfg.write_bytes(before)
        root = _write_stamp(
            tmp_path / "desktop-commit-build",
            {
                "schemaVersion": 1,
                "payload": "bundled",
                "distribution": "desktop-app",
                "updateMechanism": "external",
                "source": "commit-build",
                "tag": "commit.20261208T064730Z-v1.0.0",
            },
        )

        with pytest.raises(ValueError) as exc:
            set_install_channel("canary", root)

        assert str(exc.value) == (
            "This build doesn't get updates. Ask the developer who gave it to you for a new build."
        )
        assert cfg.read_bytes() == before

    def test_malformed_list_update_mechanism_does_not_break_default_channel(self, tmp_path):
        root = _write_stamp(
            tmp_path / "list-mechanism-only",
            {"schemaVersion": 2, "updateMechanism": []},
        )
        assert default_channel(root) == "main"

class TestPackagedChannelRefusalCLI:
    """CLI preflight refusal path for `hermes update --set-channel` on packaged installs."""

    @pytest.fixture(autouse=True)
    def _isolate_cli_preflight(self, monkeypatch, tmp_path):
        from hermes_cli import main, update_cmd

        def _denied(what: str):
            def _deny(*_args, **_kwargs):
                raise AssertionError(f"fail-fast guard: {what} attempted from a channel-flag test")

            return _deny

        monkeypatch.setattr(main, "PROJECT_ROOT", tmp_path)
        monkeypatch.setattr(update_cmd, "_cmd_update_impl", _denied("_cmd_update_impl"))
        for name in ("Popen", "run", "call", "check_call", "check_output"):
            monkeypatch.setattr(subprocess, name, _denied(f"subprocess.{name}"))
        monkeypatch.setattr(socket, "create_connection", _denied("socket.create_connection"))
        monkeypatch.setattr(socket.socket, "connect", _denied("socket.connect"))
        monkeypatch.setenv("HERMES_INSTALL_ROOT", str(tmp_path))

    @staticmethod
    def _args(**kw) -> SimpleNamespace:
        base = dict(
            check=False,
            gateway=False,
            branch=None,
            channel=None,
            set_channel=None,
            install_id=False,
            plan=False,
        )
        base.update(kw)
        return SimpleNamespace(**base)

    def test_packaged_set_channel_cli_exits_2_with_hint_and_preserves_config(
        self, tmp_path, monkeypatch, capsys
    ):
        from hermes_cli.main import cmd_update

        home = _hermes_home(tmp_path, monkeypatch)
        cfg = home / "config.yaml"
        before = b"# retain user comment\nmodel:\n  provider: fixture\n"
        cfg.write_bytes(before)
        _write_stamp(
            tmp_path,
            {
                "schemaVersion": 1,
                "payload": "bundled",
                "distribution": "desktop-app",
                "updateMechanism": "app-installer",
                "tag": "canary.20261208T064730Z-v1.0.0",
            },
        )

        with pytest.raises(SystemExit) as exc:
            cmd_update(self._args(set_channel="stable"))

        assert exc.value.code == 2
        out = capsys.readouterr().out
        assert out.startswith("channels don't apply here; updates are owned by desktop-app")
        assert "https://hermesagent.com/" in out
        assert "hermes-assets.nousresearch.com" not in out
        assert cfg.read_bytes() == before
        assert not (home / "logs" / "update_receipts").exists()
