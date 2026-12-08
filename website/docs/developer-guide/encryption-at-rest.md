---
sidebar_position: 40
title: "Encryption at Rest"
description: "How an encrypted Hermes home is detected, unlocked and read: artifact formats, the startup gate, the key handoff to the runtime, and homes made by earlier fork builds"
---

# Encryption at rest (design)

This is the agreed design for carrying the encrypted home of the earlier fork builds onto the normalized build. "Old" means fork build 395a0c5af1 (`git show 395a0c5af1:<path>`); line numbers below are approximate. The code lives in `hermes_security/`; status notes per step are at the end.

## 1. Artifacts and old formats
Format (old hermes_security/vault.py): scrypt(N=2^15,r=8,p=1) root key; `.hermes-vault` meta (v1 salt+verifier; v2 passphrase slot wrapping a master key + HMAC, old passphrase.py). Purpose keys HKDF(info="hermes/vault/v1/"+purpose). Envelope `HRMVAULT\0|v1|nonce|AES-GCM`, AAD `hermes-vault|1|<purpose>|<relpath>`. Frames (logs/transcripts) `u32 len|nonce|ct`, key `frames:<purpose>`, AAD `hermes-frames|1|<purpose>`, not path-bound (old frames.py). SQLCipher key derive("sqlcipher:"+relpath) (old sqlite.py).

| artifact | old format/purpose |
|---|---|
| config.yaml, backups/* | envelope `config` |
| .env, *.env | envelope `env` |
| auth.json | envelope `auth` |
| memories/MEMORY.md, USER.md | envelope `memory` |
| SOUL.md, cron/jobs.json, cron/output/*.md, gateway_state.json, sessions/sessions.json, other JSON/YAML | envelope `state` (migration labelled some `sessions-index`/`runtime-status`) |
| state.db (+ kanban/projects/... .db) | SQLCipher, schema 31 + deck_sessions |
| sessions/*.jsonl, logs/*.log | frames `transcript`/`log` (terminal artifacts `artifact-terminal:v1:<rel>`) |
| skills/, plugins/, cache/, venvs, hermes-agent* | plain (_SKIP_DIRS) |

Runtime writers' purposes differ from migrate's `_purpose_for` (cron=`state`, migrate said `sessions-index`): the new reader must try a small per-file list of known purposes (AES-GCM auth makes a wrong guess fail safely).

PORT near-verbatim: errors.py; passphrase.py (drop borrowed authority); vault.py KDF/verifier/encrypt/decrypt/_atomic_write/_load_meta; frames.py (drop profile_binding.for_file/check_target); sqlite.py (drop custody; keep exception rebasing + row_class); migrate.py `_conn_fingerprint`, `_export_to_sqlcipher`, `_classify`; recovery_export.py `_export_database`.
REWRITE: vault.py (~300 LOC: one home, no X25519 slots); io.py (no vault ⇒ plain read AND write); handoff.py (~80 LOC, no grants); migrate.py → convert.py (bidirectional, journaled).
DO NOT PORT: authority_native, authority_operations, authority_owned_operations, authority_transport, session_authority, session_custody, sqlite_custody, operation_custody, pipe_authority, profile_binding, delegation_repair, delegation_state, migration_archive/pets/profiles/resume/state/workflow, tree_archive, artifacts, artifact_paths (inline the 3-line terminal purpose), browser_* (5), protected_workspace, vault_metadata (fold a 40-line writer into vault), sandbox/*. protected_memory optional (RLIMIT_CORE=0 suffices). Do NOT use PR_SET_DUMPABLE (hides /proc/*/environ that the acceptance scan reads).
Package name `hermes_security/` (upstream owns `vault/` and the `hermes vault` command, agent/vault_store.py — do not collide). Dependency: sqlcipher3 pinned as the old fork did (sqlcipher3-binary==0.6.0 on linux x86_64, sqlcipher3==0.6.2 elsewhere, python>=3.14 markers) — required.

## 2. Hook points (new tree)
ONE gate in hermes_cli/main.py after `_apply_profile_override()` (~500), before export_scratch_tmp_env / load_hermes_dotenv; every entry (incl. the runtime) passes it; hermes_bootstrap.py (~635) needs the same no-write-before-unlock treatment (a newer_home_guard call already sits there — the gate goes next to it):
1) finish an interrupted conversion if a journal exists (§5); 2) detect encryption by content, not only `.hermes-vault`: envelope magic in config.yaml/.env/auth.json or a .db without the "SQLite format 3" header; ciphertext without (or with corrupt) metadata ⇒ refuse with restore guidance, write nothing; 3) obtain the key: inherited key FD, else prompt (/dev/tty, else piped stdin; never env/argv); until unlocked, buffer file logging in memory so a wrong passphrase writes nothing; 4) re-run newer_home_guard and a settings-origin guard on the decrypted config.

Seams (vault-aware read/write):
- utils/files.py atomic_write_text :468, atomic_write_bytes :484, atomic_json_write :509 (+read :532), atomic_yaml_write :558, atomic_roundtrip_yaml_update :720, atomic_roundtrip_yaml_save :802 (covers auth/cron/memory writers)
- config: hermes_cli/config_backend.py FileBackend.read_path :227, read_path_readonly :233, probe_readable :273; config_backups.backup_config (re-encrypt under the new relpath)
- .env: env_loader._parse_dotenv_file :426, agent/secret_scope.py:434, config._read_env_lines :2356, _write_env_lines :2404
- auth: auth_store_read.read_store_text :16
- memory: tools/memory_tool_store.py:699, :743
- cron: cron/jobs.py:1378 (read), :1276, :3361 (write)
- SOUL.md: agent/prompt_builder.py (~1448)
- transcripts: session_rescue.py:10 (frames `transcript`); agent/agent_runtime_helpers.py:1107 request dumps; gateway/session_persistence.py:782
- logs: hermes_logging._new_file_handler :645 → frame-writing handler; gateway/run_turn.py:72
- SQLite: hermes_cli/sqlite_safe_read.connect_tracked :180 (called by persistence/sqlite/_state/dbfile.py:723); sqlite_support.open_db :836
- plaintext copies of encrypted DBs: persistence/sqlite/admin/_backup.py:204, hermes_cli/backup_sqlite.py:185
- WAL gate: use SQLCipher's own library version (connection_version_info)
- CRITICAL: dbfile.has_invalid_sqlite_header_preopen :755 must return False for an authenticated SQLCipher DB, else _holder.py:524 → quarantine_invalid_state_db :802 moves the encrypted state.db aside and starts empty.
(Line numbers are approximate; verify.)
Fail closed: in an encrypted home a plaintext/unauthenticated store raises and exits (never quarantined/empty). The vault meta keeps an authenticated list of existing stores; a listed store missing ⇒ refuse instead of creating empty. Completeness test: whole-home scan after a session + helper agent + cron job: every file is envelope/frames/SQLCipher or on a public allowlist, and the canary text (the passphrase and known content) appears nowhere.

## 3. Key distribution
Reuse the one-shot pipe (old handoff.py): parent writes the 32-byte master key into a pipe, passes the read end via pass_fds, sets only HERMES_VAULT_KEY_FD=<n>; the child verifies against the verifier and closes it.
- runtime: spawn_unmanaged_gateway (hermes_cli/gateway_runtime_start.py:139, Popen ~:201) gets the pipe; skip the macOS launchd job path for encrypted homes (launchd can't carry the FD); gateway-stdio.log → frames or DEVNULL.
- TUI: main_tui_launch._run_tui (:400) stays the parent: unlock + ensure the runtime BEFORE exec'ing node; gateway_bootstrap.py --start/--recover refuses to start a locked runtime ("restart hermes").
- helper agents (delegate_task) run in threads (agent/subagents/background.py:707): nothing to hand off.
- cron runs in the runtime; refuse _launch_external_cron_worker (cron/scheduler.py:3473) for encrypted homes (plaintext payload file).
- terminal/MCP/hook subprocesses never get the key: strip the env var, keep close_fds.

## 4. Old fork homes
Unlock with the ported passphrase.unlock_master_key (v1+v2 meta); data stays in place (still encrypted). Refuse meta containing `migration_pending`. state.db: open over SQLCipher; upstream _init_schema already upgrades 31→35 (v32 additive DDL + _reconcile_columns, v33–35 data); the extra deck_sessions table is harmless. RISK: the SQLite bundled in sqlcipher3 must support FTS5 trigram (3.34+) — test first.
Settings version collision: fork 52 retired a desktop image; upstream 52 retired browser.backend. Rule: stamp 52 + `.hermes-vault` meta WITHOUT a `settings_lineage` key ⇒ fork history: treat as 51, so upstream 52–57 run once each, then record `settings_lineage` in the authenticated meta. Safety net for plaintext copies: always run upstream 52's key-removal part (browser.backend, extension_control) like STAMP_INDEPENDENT_STEPS (hermes_cli/config_migrations.py:1079). Unknown origin: accept only int (not bool) 1..57; else refuse by name in the startup guard, before sanitize_env_file (config.py:1180) — _coerce_config_version turns "abc" into 0.

## 5. Voluntary setup + in-place conversion
hermes_cli/setup.py:603: setup bypasses the gate prompt; first step "Keep this home unencrypted? [y/N]". Enter on a fresh home ⇒ passphrase twice ⇒ encrypt in place. "y" ⇒ plain. Flag: `hermes setup -y` (long form `--keep-unencrypted`) keeps it plain with no prompt. "y" on an encrypted home ⇒ unlock ⇒ decrypt; a wrong passphrase is refused before any lock/log write.
Decrypt, interrupt-safe: stop the runtime; flock the home dirfd; checkpoint WAL. (a) encrypted backup `<home>.encrypted-<UTC>/` (hardlinks, copy fallback) of every encrypted file + .hermes-vault + sha256 manifest, fsynced (kept by default; the owner said keep it); (b) write plaintext into `<home>.decrypting-<ts>/` and verify (DB fingerprint, frame counts); (c) journal `<home>/.hermes-decrypt.json` phase=commit; (d) os.replace each file, then remove .hermes-vault + sentinel, then the journal. Ctrl-C in (d) ⇒ in-process rollback; a crash ⇒ gate step 1 relinks backup files and deletes the staging dir ⇒ any interruption leaves a working encrypted home. Encrypt is the mirror (rollback copy = plaintext hardlinks deleted at the end; .hermes-vault written before the first replace; the gate checks the journal before deciding "lost keys").
Default package vs an encrypted home: upstream would quarantine state.db, append plaintext to logs, maybe rewrite .env. Proposed (NEEDS OWNER APPROVAL — do not implement yet): an encrypted root home writes active_profile=encrypted-home (no such profile) so upstream exits early (hermes_cli/main.py:486 in upstream). First add a characterization test of what the default package does to an encrypted home.

## 6. Commit order
0 acceptance steps + fixture (DONE: tests/acceptance/fixtures/old-fork-home-395a0c5af1.*, tests/acceptance/steps/encrypted_homes.py, red tests in tests/acceptance/test_fork_home_upgrades.py)
1 sqlcipher3 dep + crypto core port + vectors against the fixture (~900)
2 startup gate, lost-keys refusal, buffered logging, no-write-before-unlock tree check (~400) → vault "lost keys"; fork "wrong passphrase"
3a config/.env/auth/memory/cron/SOUL seams + purpose-trial reader (~400)
3b SQLCipher in persistence + header/quarantine fix + backup seams + Row shim (~350)
4 key pipe to runtime, TUI order, external cron refusal (~300) → fork S1; vault "once per session"
5 encrypted logs/transcripts + whole-home leak scan (~300) → vault "never lands"; voluntary S1
6 settings-origin rule + unknown-version guard (~200) → settings ×3
7 retired-provider notice (~120) → fork S2
8 convert.py journal/backup/rollback + fault-injection tests (~600)
9 setup prompt/flag + decrypt on y (~250) → voluntary ×6; return S2
10 default-package sentinel (~100, owner approval) → return S3
Risks: sqlcipher3 API gaps (sqlite3.Row, isinstance(sqlite3.Connection), blobopen, autocommit); FTS trigram; cross-FS hardlinks; whether the latest default release accepts schema 35/settings 57; missed seams (the leak scan is the net); plaintext remnants on SSD/CoW after conversion (document).

## 7. Status and deviations from the plan

Steps 1–7 are implemented (`hermes_security/`, `hermes_cli/encrypted_home_gate.py`, `hermes_cli/settings_lineage.py`, `hermes_cli/retired_providers.py`). Steps 8–10 (conversion, setup prompt, default-package sentinel) are not started.

- **Gate placement.** `hermes_cli.main` calls `encrypted_home_gate.open_home` where the newer-home check ran. `hermes_bootstrap` only skips its scratch export for an encrypted home and installs the SQLite guard; it does not prompt. Other entry points (`tui_gateway.entry`, the slash worker, plugin host, managed worker) never pass the gate: in an encrypted home they hold no key, so sealed reads raise `VaultLockedError`, their log records are dropped, and they cannot create a database.
- **No log buffer.** File logging is configured after the gate, so nothing logs to a file before the unlock; a wrong passphrase writes nothing without an in-memory buffer.
- **Prompt.** `Passphrase for the encrypted home <home>:` on the terminal (`getpass`), or one line of piped stdin. A process with neither (a daemon, stdin `/dev/null`) is refused, never prompted.
- **Sealed path policy** (`hermes_security.io.purpose_for`): `config.yaml`, `.env`/`*.env`, `auth.json`, `SOUL.md`, `memories/*`, `backups/config/*`, `cron/jobs.json`, `cron/output/**`, `logs|sessions/request_dump_*`. A profile below an encrypted root follows the same rules. Readers try the file's own purpose first, then the purposes the old fork used (`config`, `env`, `auth`, `memory`, `state`, `sessions-index`, `runtime-status`).
- **Plain-home invariance.** Every seam keeps the read primitive a plain home used (`Path.read_text`, `open`, ...) and only a sealed file takes the decrypting path, so plain homes and their test seams behave exactly as before.
- **Databases.** Besides `connect_tracked`/`open_db`, a process that sees an encrypted home routes every `sqlite3.connect` of a path inside it to SQLCipher (`hermes_security.sqlite.guard_stdlib_connect`): the tree has over a thousand `sqlite3.connect` call sites, and the leak scan found plaintext `projects.db` and `cron/executions.db` before the guard. `sqlite3.Row` is translated to sqlcipher3's Row by the connection class.
- **WAL.** SQLCipher bundles SQLite 3.51.1, inside the WAL-reset-bug range, so new encrypted databases use the rollback journal (`sqlite_support._wal_reset_vulnerable` judges the connection's own library).
- **Backups of databases** (`persistence/sqlite/admin/_backup.py`, `hermes_cli/backup_sqlite.py`) open the source with stdlib `sqlite3`, which cannot read SQLCipher: in an encrypted home they fail closed (no copy, never a plaintext copy). Making them SQLCipher-to-SQLCipher is follow-up work.
- **Runtime.** The runtime gets the key through the one-shot pipe; in an encrypted home its stdio goes to `/dev/null` (no `gateway-stdio.log`) and macOS uses no launchd job. The TUI's own attach helper cannot start the runtime; the unlocked `hermes` process starts it before Node.
- **Step 5 extras found by the leak scan:** the TUI and classic CLI prompt history (`.hermes_history`) stay in memory in an encrypted home (Node cannot seal files; `HERMES_PROMPT_HISTORY=memory`), the delegated-subagent live logs (`cache/delegation/live`) are not written (the full transcript is in the encrypted `state.db`), and the spawn ledger keeps no launch line (it could hold a `chat -q` prompt).
- **Known unsealed surfaces** (not exercised by the specs; leaks are possible there): background-process output logs and results (`terminal_backends/process_registry_*`), `processes.json`, the faulthandler file, messaging-gateway files (out of scope for this fork), `cron/usage_audit.jsonl` error strings, dashboard/web routers.
- **Sealed `.env` and the dotenv sanitizer.** `env_loader._sanitize_env_file_if_needed` used to read `.env` as text with `errors=replace`, strip NULs and write it back: on an envelope that destroyed the file. A sealed `.env` is now normalized in memory and re-sealed, and the pre-boot backend bootstrap (`_dotenv_assignments`) reads it decrypted, or not at all while the home is locked. The first fixture had no `.env`, which is how this slipped past step 3a.
- **Settings lineage (step 6).** `hermes_cli.settings_lineage.effective_stamp` reads 52 as 51 in an encrypted home whose key material lacks `settings_lineage`; `migrate_config` records `settings_lineage: upstream` after a pass with no failed step (v2 metadata is re-authenticated; v1 metadata carries no authentication, so there the key is plain metadata that only matters while the stamp is 52). Step 52's key removal (`config_migrations_browser.drop_retired_browser_keys`) runs on every pass. The unknown-version guard lives in `newer_home_guard` (accepts only an `int` ≥ 1, `bool` excluded), so it runs before anything writes, in the bootstrap and again after the unlock.
- **Retired providers (step 7).** `hermes_cli.retired_providers.RETIRED` lists LiteLLM (`LITELLM_API_KEY`, `ML_GATEWAY_API_KEY`). Its credential is never touched; a conversation start prints one notice. The old fork's credential-pool entry for it in `auth.json` is left as it is.
- **Fixture.** `tests/acceptance/fixtures/old-fork-home-395a0c5af1.*` is regenerated by `make_old_fork_home.py` with an old-fork interpreter: it now holds a `.env` with the LiteLLM credential, `browser.backend: browser-use` and `_config_version: 52` written by the old build's `config migrate`. `scripts/check`'s `profile-archives` guard rejects this `.tar.gz` (it already did on the base commit): an open decision for the owner (allow-list the synthetic fixture, or store it in another form).
- **Ink TUI.** `hermes --tui` on an encrypted home was checked by hand (one prompt, the runtime started by the unlocked parent, the Ink UI attached). The acceptance scenarios drive the classic interactive CLI, which is what a bare `hermes` starts by default.
- **Completeness test:** `tests/hermes_security/test_whole_home_scan.py` uses the fixture home for a one-shot chat, an interactive session with a helper agent and a scheduled job, then requires every file to be sealed or on its public list, and none to hold what the user wrote or the agent answered.
