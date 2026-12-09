# Arbol

Arbol 2: the rewrite of Arbol, the local macOS application for working with several coding agents at once.

The shared Driver conformance runner, all 38 scenarios of DRV-5, is in [`conformance/`](conformance/README.md). It is typed Python since SYL-166 and needs no Node.js. The Root-scoped Backend process foundation is in `src/arbol_backend/`; its Bridge and Elma Chat remain later work.

## Building and installing

A Build is one numbered packaging of a component. Two kinds exist.

- A **Candidate** is a Build made for testing. `scripts/build` runs the static checks, packages the working tree into `~/Builds/arbol-candidates/arbol/<build>/` and prints that folder. A Candidate app shows an orange outline, which the flag `arbol_builds__temporary_outline` controls.
- The **Installed Build** (the Installation) is the Build in use. `scripts/install <candidate-folder>` moves a Candidate to `~/.arbol/installed/arbol/<build>/` and links the commands `arbol`, `arbol-trunk` and `arbol-agents` in `~/.arbol/bin/` to it.

"Build this Candidate" means build it and run it for testing. "Install this Candidate" means make it the Installed Build. "Build and install" is `scripts/install "$(scripts/build)"`. Every Sylvan Stack command-line component carries the same `scripts/candidate.py`, driven by its `arbol-build.json`. A Build runs no tests.

`arbol-trunk` runs the installed Trunk that fits the installed database. It finds the Trunks through the links `~/.arbol/bin/arbol-trunk-<code name>` and reads the `build.json` of each Installed Build.

The directly installed PostgreSQL server and its repeatable probe are documented in [database/](database/README.md) (SYL-156). It uses its own data folder and launch agent on loopback port 5433, leaving the container on 5432 unchanged. The database scripts are included in the repository's strict static checks.

| | |
|---|---|
| Package | `@sylvan-stack/arbol` 2.0.0 |
| Artifact corpus | `~/Artifacts/arbol` (GitHub `sylvan-stack/arbol-artifacts`) |
| Predecessor | `sylvan-stack/arbol_deprecated_v1`, frozen. This repository starts at 2.0.0 because version 1 is that deprecated code base |

## What the rewrite is built from

`arbol --root <root> backend` starts one Backend for that Root. A private lock/socket and one ready JSON line identify it; SIGTERM, SIGINT or pipe EOF close its clients and release the socket without stopping an Exchange or an unresolved Root command. Root commands use their launchers, independent process groups and bounded waits. Database calls use pinned psycopg binary 3.3.6, independent autocommit connections, five-second deadlines and explicit read-only repeatable snapshots. Optional defaults come from `~/.arbol/roots/<root>/arbol.json`. The process clears inherited PG* overrides and reads only its configured Root database/password; no schema is changed here. The wire protocol, chat operations, attention/recovery and renderer are subsequent Backend Beats.

`arbol vigor [--refresh [<driver>/<subscription>]] [--text]` prints Subscriptions Vigor (SGM-1) for every Subscription of every Driver among the launchers, from the latest records in the current Root's database: one JSON document, or the Radar's lines with `--text`. It needs no running backend and contacts no vendor; `--refresh` fetches fresh reports through the Drivers' `subscriptions usage` first. `arbol vigor learn` learns the gate weights from the recorded report pairs and writes a proposed profile, `arbol vigor profiles` lists the profiles and the one in use, and `arbol vigor approve <version>` is the owner's approval (SYL-299). The Radar layer is `src/arbol_radar/`, with its checks in `tests/radar/` (SYL-295 to SYL-299).

For development use `bin/arbol --root <root> backend`. Private checks supply all of `--root-dir`, `--bin-dir`, `--settings-dir` and `--database`; `--root-dir` requires the bin and database options. Run them with `uv run --no-sync python -B -m unittest discover -s tests -p test_backend.py`. They require PostgreSQL 17 tools and start a socket-only temporary cluster using the last merged Root Contract layout; no retained Root, owner Keychain or vendor is reached. `scripts/build` packages the Backend with its own pinned Python and hash-locked binary dependencies. The package carries the exact contract test input and a payload hash manifest.

- The Product Specification, which states what Arbol does: `~/Artifacts/arbol_deprecated_v1/product-spec/` (start at `01-overview-and-scope.md`).
- The Arbol Design System, which states how Arbol looks and is operated: `sylvan-stack/arbol-design-system`.
- The Glossary: `~/Artifacts/arbol/GLOSSARY.md`.

## Sylvan Stack 2

| Repository | Package | Version | Artifact corpus | Artifact repository |
|---|---|---|---|---|
| `arbol` | `@sylvan-stack/arbol` | 2.0.0 | `~/Artifacts/arbol` | `sylvan-stack/arbol-artifacts` |
| `arbol-root` | `@sylvan-stack/arbol-root` | 1.0.0 | `~/Artifacts/arbol-root` | `sylvan-stack/arbol-root-artifacts` |
| `arbol-trunk` | `@sylvan-stack/arbol-trunk` | 1.0.0 | `~/Artifacts/arbol-trunk` | `sylvan-stack/arbol-trunk-artifacts` |
| `arbol-antigravity-driver` | `@sylvan-stack/arbol-antigravity-driver` | 1.0.0 | `~/Artifacts/arbol-antigravity-driver` | `sylvan-stack/arbol-antigravity-driver-artifacts` |
| `arbol-claude-driver` | `@sylvan-stack/arbol-claude-driver` | 1.0.0 | `~/Artifacts/arbol-claude-driver` | `sylvan-stack/arbol-claude-driver-artifacts` |
| `arbol-codex-driver` | `@sylvan-stack/arbol-codex-driver` | 1.0.0 | `~/Artifacts/arbol-codex-driver` | `sylvan-stack/arbol-codex-driver-artifacts` |
| `arbol-browser` | `@sylvan-stack/arbol-browser` | 1.0.0 | `~/Artifacts/arbol-browser` | `sylvan-stack/arbol-browser-artifacts` |
| `mycel` | `@sylvan-stack/mycel` | 2.0.0 | `~/Artifacts/mycel` | `sylvan-stack/mycel-artifacts` |
| `arbol-pi-driver` | `@sylvan-stack/arbol-pi-driver` | 1.0.0 | `~/Artifacts/arbol-pi-driver` | `sylvan-stack/arbol-pi-driver-artifacts` |
| `workspace-ledger` | `workspace-ledger` (planned) | 1.0.0 | `~/Artifacts/sylvan-stack/repos/workspace-ledger` | `sylvan-stack/workspace-ledger-artifacts` |
