"""Credentials for providers this build no longer offers are kept, and a conversation start says so."""

from __future__ import annotations

from hermes_cli.retired_providers import tell_retired_providers


def _home(tmp_path, env: str):
    home = tmp_path / ".hermes"
    home.mkdir()
    (home / ".env").write_text(env, encoding="utf-8")
    return home


def test_a_conversation_start_names_the_retired_provider(tmp_path, capsys):
    home = _home(tmp_path, "OPENAI_API_KEY=sk-a\nLITELLM_API_KEY=sk-litellm\n")
    (home / "auth.json").write_text('{"credential_pool": {"litellm": [{"env": "LITELLM_API_KEY"}]}}', encoding="utf-8")
    tell_retired_providers(["chat", "-q", "hi"], home)
    said = capsys.readouterr().err
    assert "LiteLLM" in said and "LITELLM_API_KEY" in said and "not available in this build" in said
    assert "auth.json" not in said  # it names the variable, never the credential store (owner, 2026-12-08)
    assert (home / ".env").read_text(encoding="utf-8").endswith("LITELLM_API_KEY=sk-litellm\n")


def test_other_commands_and_homes_without_one_stay_quiet(tmp_path, capsys):
    tell_retired_providers(["config", "get", "model.default"], _home(tmp_path, "LITELLM_API_KEY=sk-litellm\n"))
    (tmp_path / "other").mkdir()
    other = _home(tmp_path / "other", "OPENAI_API_KEY=sk-a\nLITELLM_API_KEY=\n")
    tell_retired_providers([], other)
    assert capsys.readouterr().err == ""
