# Hermes Agent (terminal fork) — Development Guide

A local terminal agent for Linux and macOS, built on NousResearch/hermes-agent. It keeps the
TUI, headless commands, sub-agents, memory, skills, tools, profiles, local cron and optional
encryption at rest. Messaging gateway, desktop app, web dashboard and ACP are out of scope.
Homes made by the default Hermes package and by earlier fork builds must keep working.

**Never give up on the right solution.** Area guides (`<dir>/AGENTS.md`) load when you work there.

## Spec-driven development

Behaviour is specified before it is built. Anything not specified is not implemented.

| Layer | Where | Who changes it |
|---|---|---|
| Specs: Gherkin scenarios in domain words | `acceptance/features/*.feature` | the owner only |
| Domain steps: one phrase = one domain action or observation | `tests/acceptance/steps/` | agents |
| Drivers: thin adapters to public entry points | `tests/acceptance/drivers/` | agents |
| Production code | everything else | agents, until the specs pass |

- **Specs.** Steps say what a user does and sees ("a session \"plan the trip\""), never
  selectors, endpoints, tables or file names. New behaviour: draft a new `.feature` on your
  branch and ask the owner to approve it before implementing. Never edit, weaken or delete an
  approved feature; if one is wrong, stop and say why.
- **Steps and drivers.** Reuse existing phrases before adding one. Drive the system only through
  its public entry points: the `hermes` CLI, the TUI in a real pty, real homes made by installing
  the default package or an earlier fork build, and a recording model endpoint for wire evidence.
  Steps never import production internals.
- **Loop, one scenario at a time.** Red: run the scenario on unchanged code; it must fail in a
  `Then` step for the stated reason (a missing step, import error or crash is not red). Green:
  change production code until it passes. Commit, naming the feature file.
- **Specs stay locked.** These are practices, not tools: an approved feature changes only with the
  owner's approval, and so does the check behind it (`tests/acceptance/steps/`, `drivers/`, owned in
  `.github/CODEOWNERS`). Adding a step for a new phrase is fine; loosening an existing one is not.
  Writing around the editor (shell, scripts) changes nothing about this.
- **Assertion strength.** Run `mutmut` on the functions you changed; a surviving mutant means a
  `Then` step checks too little. Strengthen the step, never the feature.
- **Evidence.** Report the exact runs, their results and what was not verified (platform,
  live provider, lifecycle). Skips, retries and green unit counts are not acceptance.

Run: `scripts/run_tests.sh tests/acceptance/ --file-retries 0`; everything:
`scripts/run_tests.sh` and `python scripts/check`.

## Invariants

- **Prompt caching is sacred.** Never rewrite past context, the system prompt, memories or tool
  schemas mid-session; compaction is the one exception. Prompt-affecting changes apply from the
  next session.
- **Small context.** Each model call fits the model's working-context budget; the starting
  prompt plus tool schemas stay within their budget (`tests/ci/test_prompt_surface.py`).
  Capability arrives as CLI + skill or plugin before it becomes a core tool.
- **Compatibility is data, not code lineage.** Settings, sessions, memories, skills and
  credentials written by the default package or an earlier fork build stay readable. Settings
  upgrades apply exactly once whichever lineage wrote the home; unknown versions are refused
  and left untouched.
- **Encryption at rest is voluntary.** Setup encrypts by default; plain homes need the explicit
  non-default answer. Passphrases and raw keys never reach argv, environment, logs, transcripts
  or config. A home that cannot be unlocked fails closed, never to an empty substitute.
- **User data is preserved,** including credentials for providers this build no longer offers
  and settings for out-of-scope features.
- Paths use `get_hermes_home()`; display text uses `display_hermes_home()`. Profiles are islands.
- Process identity and machine facts go through `hermes_platform`, never argv substrings.

## Code rules

- Extend existing code before adding; no defensive clutter, dead flags, silent
  `except: pass`, or hooks without a consumer.
- New functions: CC ≤ 20, ≤ 300 lines, nesting ≤ 6; files ≤ 2,000 lines; units over a limit
  only shrink. No re-export shims; moving a symbol fixes its imports and docs in the same change.
- Dependencies carry upper bounds (`>=floor,<next_major`), CI-only ones `==exact`; after
  editing `pyproject.toml` run `hermes pm lock` and commit `uv.lock`. Never raw pip/uv.
- Tests: `scripts/run_tests.sh`, never bare pytest. Behaviour contracts only; no change-detector
  or source-reading tests; host behaviour runs on that host (`@pytest.mark.platforms`); tests
  never write to a real user home.
- Environment: pick an isolated `HERMES_HOME` and `HERMES_RUNTIME_DIR`, then `source ./activate`.
- `SECURITY.md` defines security scope. No outbound telemetry without opt-in.

## Routing

| Area | Guide |
|---|---|
| `run_agent.py`, `agent/` | `agent/AGENTS.md` |
| `cli.py`, `hermes_cli/` | `hermes_cli/AGENTS.md` |
| `tools/` | `tools/AGENTS.md` |
| `plugins/` | `plugins/AGENTS.md` |
| `skills/`, `optional-skills/` | `skills/AGENTS.md` |
| `cron/` | `cron/AGENTS.md` |
| `tests/` | `tests/AGENTS.md` |
| `pm/`, `pyproject.toml` | `pm/AGENTS.md` |
| `hermes_platform/` | `hermes_platform/AGENTS.md` |
| `tui_gateway/`, `ui-tui/` | `tui_gateway/AGENTS.md` |
