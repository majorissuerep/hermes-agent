# Workflow policy

This fork's GitHub CI is one gate, `quality.yml`, plus a weekly `osv-scanner.yml`. Both run on
GitHub-hosted runners only. Upstream's other workflows needed paid `blacksmith-*` runners or
upstream infrastructure (desktop, Windows, Docker, Nix, Termux, release publication, the docs
site, the plugin catalog) and were removed.

## Publication

The public mirror's `main` is protected by the required check `All required checks pass (v2)`
(strict, admins included, no force pushes). To publish a commit:

1. push it to `mirror/qualification`;
2. wait for `quality.yml` to pass on that exact SHA;
3. fast-forward `main` to the same SHA.

The gate also runs on pull requests to `main` and on manual dispatch. It never pushes, uses no
secrets and holds a read-only token. Upstream objects are fetched into the runner's clone only.

## The gate

| Job | Runner | What it proves |
| --- | --- | --- |
| Lint (scripts/check) | ubuntu-latest | `python scripts/check --base <UPSTREAM_BASE>` (static guards, ruff, ty gate, code-health ratchet against the upstream commit the fork is built on), the infographic and retired-shim guards, `uv.lock` freshness, and the supply-chain scans of everything the fork changed since that base. |
| Acceptance and security | ubuntu-latest, macos-latest | `tests/acceptance` and `tests/hermes_security` with no retries, against a freshly built Ink TUI. The mirror's own `v*` tags are dropped from the clone and replaced by the upstream releases the specs install (`v1.0.0`, `v0.23.6`, `v0.22.6`), each checked against its commit. Scenarios marked `qualification` need podman and stay skipped. |
| Unit lanes (1/6 … 6/6) | ubuntu-latest | `tests/hermes_cli tests/agent tests/tools tests/pm` (the areas the fork changed) and `tests/ci` (this gate's own contract), no retries. |
| All required checks pass (v2) | ubuntu-latest | Every job above succeeded. A failed, cancelled or skipped job fails it. |

Every job provisions through `.github/actions/setup-pm` (the PM-locked toolchain and test
environment); nothing installs with raw pip or uv.

The unit lanes cover the whole of those four areas rather than a hand-picked subset: they hold
most of the fork's changes, and a subset would silently drop the files nobody remembered to
add. They need about 8 hours of single-worker time, so the runner's committed slice
weights split them into six slices of roughly 20 minutes each on a 4-vCPU runner, within the
60-minute job limit. macOS runs only the acceptance and security suites: those hold the
host-specific behaviour, and macOS runners are slower and scarcer.

When the fork merges a newer upstream, move `UPSTREAM_BASE` in `quality.yml` (the lint job
fails while `HEAD` does not descend from it), and add a newer default-package release to the
acceptance job's `RELEASES` once the specs should install it.

Upstream lint and guard steps not carried over: the contributor-email map (upstream's release
attribution), the advisory prompt-surface, lockfile and catalog-import reports, icon
regeneration (desktop, installer and website artwork), and the Dockerfile and `docker/` lints
(the fork builds no images).

## Reproducing locally

```bash
python scripts/check --base upstream/main
scripts/run_tests.sh tests/acceptance tests/hermes_security --file-retries 0 --file-timeout 900
scripts/run_tests.sh tests/hermes_cli tests/agent tests/tools tests/pm tests/ci --slice 1/6 --file-retries 0
```

`upstream/main` must be the upstream base commit, and the acceptance specs need the upstream
release tags in the local clone.
