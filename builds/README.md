# Numbered Builds

`arbol-builds` implements BLD-0 in `~/Artifacts/arbol/builds/00-builds-and-versions.md`. It belongs to this repository and is installed independently of the application or any numbered Build. It is typed Python that uses only the standard library (BLD-D15). Its code is in `src/arbol_builds/`, its checks in `tests/test_builds.py` and `tests/test_unused.py`.

Install it from `~/repos/sylvan-stack/readonly/arbol`, the clone that always holds the last merged `main` (BLD-D18):

```sh
uv sync --locked --group dev
uv run --no-sync python scripts/install_builds.py
```

The install command puts the tool into `~/.arbol/tools/arbol-builds/`, together with `arbol-agents` and the same pinned standalone CPython 3.14.8 that every Build carries (`scripts/python-distribution.json`; the archive is taken from `~/.cache/arbol-driver-build/python` and checked by its SHA-256, or downloaded once). It compiles that Python's standard library and the tool, and writes the programs `~/.arbol/bin/arbol-builds` and `~/.arbol/bin/arbol-agents`, which start the tool with that Python; the maintenance launch agent names only `~/.arbol` paths and logs to `~/.arbol/state/arbol-builds/`. Nothing is written in `~/.local`, `~/Applications` or `~/Library/Application Support` (ARC-5.12 to ARC-5.16). `--bin-dir /absolute/path` installs into another folder, with the tool in its `.arbol-builds/`; the path must not contain a space or a `#` and must be short, because both global tools and every launcher name their Python in their first line. Such a folder is refused before anything changes. Installing again stages and compiles the tool, its shared installation package and the agent records tool, replaces each package with rollback if its staging cannot commit, writes the global entry points, and rewrites every launcher already in that folder with the current launcher code, keeping the component and the registry each one serves, launchers written by the earlier Node.js tool included (BLD-D14). Other files there are left as they are. One install runs at a time, and it removes what a stopped install left behind: unpacking and staging folders, and temporary program and launcher files whose writer has ended. A step it is stopped in is undone, including the processes it started. Run the first install, which replaces Node.js launchers, while no component is starting: a Node.js launcher that starts at the moment it is rewritten can fail once with a Node.js error. `bin/arbol-builds` starts the tool from this checkout, with the checkout's development Python; launchers it writes name that Python until the next install rewrites them.

Installed Build records go in `~/.arbol/builds/arbol/`, stable payloads in
`~/.arbol/builds/arbol-stable/`. Neither depends on temporary output. New builds
allocate private workspaces; they do not need `~/Builds`. The relocation command
still recognizes the former installed registry for older installations.

```sh
arbol-builds build arbol-claude-driver
arbol-builds build arbol-root --root sapling
arbol-builds build arbol-trunk/trivial
arbol-builds list
arbol-builds show arbol-claude-driver
arbol-builds show arbol-claude-driver@a
arbol-builds withdraw arbol-claude-driver@a --reason 'Fails with the updated vendor tool'
arbol-builds lock arbol-claude-driver@a
arbol-builds unlock arbol-claude-driver@a
arbol-builds prune arbol-claude-driver --keep 4
arbol-builds prune --unused
```

Builds use the shared component checkout by default. Set `build --repo <folder>`
to select a specific checkout. Set `~/.arbol/build-sources.json` to a JSON map
of component names to absolute checkout paths to use compatibility sources
for Builder Manager and CLI builds. An explicit `--repo` takes precedence. Without directory options, `build` registers its own private workspace and reports the
numbered `buildFolder` path. `arbol-builds workspace run <component> -- <command>`
gives a shell recipe a `BUILD_DIR` and an inherited lease. Use this only for disposable
output; keep reports needed later outside that directory. Do not construct a path from
a component name. For a live numbered log use `arbol-builds workspace log <component> <run>`.

`arbol-builds cleanup dry-run` reports what would be reclaimed and why other runs
are protected. `cleanup status` gives totals; neither is a request to delete files.
The maintenance job considers only registered runs. Under disk pressure (over
10 GB of registered output) it tries oldest eligible runs first. Otherwise it
waits for two idle hours. A completed run always has at least five minutes of
grace. `cleanup keep <run> --minutes <5–60>` sets a total hold from completion,
not an extension from the current time. Leases and unresolved usage protect a run
regardless of age. An unregistered directory is not disposable just because it
is under `~/Builds` or has a familiar name.

Builder calls `arbol-builds release <component>` to fetch the configured release branch,
package an exact merged commit and install its numbered output. `--commit` pins a
particular merged revision. Browser retains its signed image and source review checks.
Read the structured receipt (`transactionId`, `installedAt`, `selectionState`); installation
alone does not prove that a running instance switched. Driver registration can precede
safe cohort selection. Maintenance retries pending guarded selections without forcing
running work to quit. The catalog reports observed restart needs separately from install
history. A verified active Driver invocation with a still-valid registered successor offers
**Switch after current work**. This request watches for completion for up to 30 seconds
and asks the normal guarded selector to admit new invocations on the new Build. If work
continues, the existing maintenance retry remains queued. It never interrupts or restarts
a Driver. A Browser image-use guard alone cannot authorize a profile restart; such rows
stay informational. Use the tray for supported instance-specific activation and its impact notice.
The existing `build --stable-candidate` and `promote` commands remain available for
explicit candidate workflows. `arbol-builds catalog` refreshes the projection on demand.

`arbol-builds promote <candidate-folder>` reads **Builds → Keep stable promotion
test-free by default**. On skips tests. Off selects the exact candidate's
promotion unit checks. `--unit-tests` and `--no-tests` select the mode for one
command. Required signature and compatibility checks apply in both modes.

**Builds → Require stable installation locations** requires physical destinations
for `arbol-builds release` and `arbol-builds promote`. Off admits aliases only
inside the same managed area and only when the component installer supports them.
Stable registries, launcher directories, tool payloads and native rollback archives
use physical paths in every mode.

For the Arbol Backend and the Steady and Trivial Trunks, prepare a stable
candidate and promote it during the [Exchange writer release](../database/README.md#database-recovery-before-reopening).
The installed launcher and active writer authorization must select the same Build.

Seqoya Lab, Elma Chat and Willo Station are the one component `arbol-app`
(BLD-0.34). Its Build holds the three bundles. `promote` installs them
together to `~/.arbol/apps/<Name>.app`, runs the login installer
of Seqoya Lab, and puts all three earlier bundles back when a step fails.
Arbol Builder Manager is the component `arbol-builder-manager`. Both build
from the shared checkout of `arbol-app`.

The installed apps are in the hidden `~/.arbol`, where Finder, Spotlight and the
Dock do not show them. `python3 scripts/install_proxy_apps.py` writes a proxy app
into `~/Applications` for each bundle in `~/.arbol/apps/`, for the Arbol Browser
and for the Arbol Design System preview (ARC-5.18). A proxy app starts the app
from its installed place, so it always starts the stable Build installed last.
Run the script again after a new app or a changed icon.

Explicit `--registry-dir` and `--bin-dir` options still select a caller-managed
run. The installed registry is protected from build output and run release.
Maintenance and selection default to `~/.arbol/builds/arbol/` and
`~/.arbol/bin`. Options work before or after the command as `--name value`
or `--name=value`.

A Build of `arbol` or `arbol-root` is made for one Root: `build --root <identifier>` names it, and the tool writes it as `root` into the record when the build starts, so the build commands and the checks find it there. The build is refused without `--root` for those two and with it for every other component, before a number is reserved. A Root identifier is one lower-case word of letters and digits; the tool does not check that the Root exists. A Trunk's code name is one lower-case word of 1 to 32 letters and digits that starts with a letter and is not `run`, `settle` or `list`. Each Trunk counts its Builds by itself in `builds/arbol-trunk/<code name>/`, and every command takes its name, as in `show arbol-trunk/trivial@4`. A Trunk gets no launcher of its own: the build of any Trunk writes the launcher `arbol-trunk`, which every Trunk shares (RCT-0, below). `list` and `show` choose Root-component defaults as described below; Trunk compatibility selection remains in `arbol-trunk`.

### Codex Driver format 2

Codex Driver uses format 2 for stable delivery. The ordinary stable Build
command refuses format-1 source. Format-2 preparation can use `--package-only`
to produce immutable payload inputs for the registered driver-state rollout.
The shared launcher verifies its provider, the four producer payloads and
their qualified acceptance records before deployment. Existing Codex
subscription state is upgraded by the provider under drained, exclusive
admission. A packaged candidate alone carries no installed admission.

## Roll back a failed stable deployment

Name the failing installed Build and record the observed reason:

```sh
arbol-builds rollback <component>@<failed-build> --reason "<observed failure>"
```

The tool checks the active selection and restores the latest eligible earlier
stable Build. Use `--to <build>` to select a specific earlier stable Build.
For a rollback already performed, pass the currently installed Build as
`--to <build>` and add `--already-restored` to record the failure.

The component's registry records the failed Build, exact source commit,
reason, UTC time and restored Build. `arbol-builds show <component>@<build>`
and the stable catalog expose `deploymentFailure` separately from package
results. The tool refuses the same commit when building a stable candidate
or promoting a prepared candidate of that component. Use a corrective
commit to resume stable delivery.

Rollback requires a retained stable artifact and compatibility with the
installed data. Native promotions retain the outgoing signed bundle, and
Browser promotions retain its outgoing signed launcher and previous image.
Close guarded Browser sessions before restoring an older release. A
registered Driver whose state has been migrated needs its guarded
deployment procedure to restore the matching state.

Each repository describes its own build:

Use `build --package-only` to prepare a temporary candidate with its packaging
checks. The Build record marks it as package-only. Use the standard signed
release command for Arbol Browser and the component's promotion procedure
to install a stable Build.

```json
{
  "component": "sample",
  "build": ["cp program.sh \"$ARBOL_BUILD_DIR/program.sh\""],
  "entry": "program.sh",
  "checks": [{"name": "sample-check", "command": "\"$ARBOL_BUILD_DIR/program.sh\" --check"}]
}
```

Build and check commands run with `/bin/sh -c` in the repository, in a session of their own, with every signal at its default and none blocked, standard input from `/dev/null`, and the open-files limit raised as far as the system allows, as the Node.js tool gave them. They receive the caller's environment with `ARBOL_BUILD_DIR` and `ARBOL_BUILD_NUMBER` added; when `LC_ALL` is not set and the caller's character type comes out as `C` (`LC_CTYPE=C`, `LANG=C` or no locale variable), it holds `LC_CTYPE=C.UTF-8` instead, which Python sets. The build commands place a complete runnable program in that folder, including an executable `entry`. Check commands start this program directly, while its record still says `building`. They must check the output they intend to validate. A Driver also declares positive `contract` and `dataFormat` numbers and checks of all three kinds: `unit`, `contract` and `live`. A Trunk declares `rootContracts`, the versions of the Root Contract it implements, such as `[1]`: at least one positive whole number, each once, and no `contract`. No other component declares `rootContracts`. The tool copies it into the record. Its live check must send the one real test-account message BLD-0 requires. A nonzero check stops the build, names the failed check, and leaves `build.json` and `build.log` with status `failed`. The package version is read from the repository's `package.json`.

Build numbers are lower-case hexadecimal counts per component. An atomic directory creation reserves a number; failed builds, damaged records and pruned folders still consume theirs. Records are replaced atomically, in the same form as the earlier Node.js tool wrote them. Times are in the form `toISOString` writes; a record with a time outside the ECMAScript date-time format counts as damaged, where the Node.js tool also accepted other forms that `Date.parse` understands. Short process reservations in each component's `.writers/` folder serialize record changes, withdrawal and pruning; dead writers are ignored. The reservation files are those of the earlier tool, so the two tools exclude each other while both exist. Compilation and checks run outside these reservations, and launching or listing does not use them. A build interrupted by SIGINT or SIGTERM sends SIGTERM to the running command's process group, SIGKILL two seconds later if it is still there, and is recorded as failed. After an uncatchable kill the incomplete record stays `building` and cannot run.

Each component launcher is one standalone Python file that uses only the standard library: the text of `src/arbol_builds/launcher.py` followed by the call that serves its component and registry. Its first line names the Python of the `arbol-builds` that wrote it. It reads the records each time, chooses the highest working Build that still has its executable, sets SIGPIPE and SIGXFSZ back to their default, which Python changes when it starts, and then uses `os.execv` to replace itself with that executable. `sample -v 1 ...` selects Build 1 only when `-v` is the first argument. Arguments and environment, byte for byte, the working folder, standard streams, PID, signals and the exit status reach the Build directly. When `LC_ALL` is not set and the caller's character type comes out as `C`, the Build sees `LC_CTYPE=C.UTF-8` instead, which Python sets, and macOS adds `__CF_USER_TEXT_ENCODING` when the caller did not set it. A name given twice and an entry without `=` reach the Build as they are, where the Node.js launcher passed only the first value and dropped the second kind. A Ctrl-C while Python itself starts ends the launcher by SIGINT before the Build starts, but can print `KeyboardInterrupt` first, and rarely Python stops with status 1 instead; the first line after the interpreter line delivers again an interrupt that Python's start-up caught. A closed standard input, output or error reaches the Build as `/dev/null`, as with the Node.js launcher. Unlike that launcher, the Python launcher leaves the open-files limit as the caller set it. Withdrawn Builds, and failed Builds that still have their executable (BLD-D13), run only when named and print why on stderr. A failure field that is not the object BLD-0 describes shows as `see build.log`, or with Python's text for a missing part, where the Node.js launcher printed `undefined`. Refusals print a JSON error and the available build numbers. A hand-over the system refuses prints `launch_failed`.

The launchers `arbol` and `arbol-root` embed `launcher.py`, `roots.py` and `root_launcher.py`. They accept only the ordered selection prefix `[--root <identifier>] [-v <build>]` and pass all later arguments unchanged, including an empty command. The default is the highest runnable working Build of the named Root, or the current Root, read on every start with the same reader as `arbol-trunk`. A named Build uses its recorded Root and requires that Root’s readable record; conflicting selectors are refused. Explicit preparing or failed Roots are usable, but the implicit current Root must be working. No Build of another Root is a fallback. The launcher adds no Root argument: the Build knows its own Root from its record. Refusals use `unknown_root`, `build_unavailable` or `invalid_input`, with available Builds restricted to the selected Root (BLD-D21). Reinstallation upgrades older Root-component launchers and refreshes this new form too.

The launcher `arbol-trunk` starts every Trunk (RCT-0, BLD-D17). It is the text of `launcher.py`, `roots.py` and `trunk_launcher.py` in `src/arbol_builds/`, without their imports from the package, followed by one call that names the registry. Its call is `arbol-trunk [--root <root>] [<code name>] [-v <build>] <command> …`: `--root` counts only as the first argument, and the next argument is the code name unless it is `-v`, `run`, `settle`, `list` or begins with `-`. At every start it reads `root.json` of the Root named, or of every Root to find the current one, the working Root created last, in `~/Library/Application Support/Arbol/roots/` under the home folder, so a test gives it a home of its own. It takes the Trunk named, or `trivial`, and the newest working Build of it whose `rootContracts` hold the Root's `rootContract`, or the Build named with `-v` when it fits, and starts it as a component's launcher does, handing it `--root <root>` before the command and everything after it unchanged. `arbol-trunk list` it answers itself, from the records alone: the Root, its version, and every Trunk with its Builds, marking the one `run` would start; after a code name, that Trunk alone. It refuses with `invalid_input` (no command, or `list` after `-v` or with more after it), `unknown_root`, `unknown_trunk` and `no_fit`, in one line with `available`, the runnable Builds of the Trunk that fit the Root, beside `error`.

Before handing over, both launchers replace `last-start` in the chosen Build's folder with the current UTC millisecond timestamp and a newline. The write is best effort: it takes no lock, retries nothing, does not flush to disk, and never prevents a launch if writing fails. A failed write keeps the previous timestamp. Named failed and withdrawn Builds are recorded too; refusals and `arbol-trunk list` are not. Reinstalling with the command above refreshes both component launchers and `arbol-trunk`, so existing Builds need no rebuild to receive tracking.

`list` and `show` add `lastStart` (a UTC timestamp or null) and `unusedSince` to their output without storing either field in `build.json`. A damaged or unreadable regular timestamp file falls back to its modification time. Missing or nonregular files mean no recorded start; `unusedSince` then uses `finishedAt`, or `startedAt` for an unfinished build. An older Build with no record may already have run. Pruning preserves `last-start` alongside the record and log.

`lock component@build` marks any known, unpruned Build with `lockedAt`, including one still building or one that failed or was withdrawn. Repeating a lock preserves its original time. `unlock component@build` removes the mark, and succeeds unchanged when there is none. Both print the stored record and refuse unknown or pruned Builds. List and show include the timestamp; an invalid timestamp makes the record damaged. A running Build preserves the current mark or its absence at each record write, so finishing cannot undo a concurrent lock or unlock.

`list [component] --root <identifier>` marks the defaults for that Root in `arbol` and `arbol-root`, while a whole-registry list keeps global defaults for other components. Without a selector, it uses the current Root; with none working it still lists every record, marking no Root-component default. `show arbol-root --root sapling` returns the same Root-specific default. A named `show arbol-root@6` preserves record introspection even after that Root’s record is gone, but refuses an explicit conflicting Root selector. Explicit non-Root component inventory refuses `--root`.

`list` returns records with a `default` boolean; `show` returns one record, including retained failed or pruned records when named. `prune --keep <n>` requires a positive whole number. It removes files only from older working Builds, preserving the default, every Locked Build, withdrawn Builds, failed Builds, records and logs. Older Locked Builds are retained in addition to the newest requested working count. Locking and pruning use the same per-component reservation: lock-first keeps the files, and prune-first makes the subsequent lock fail. A retained record marks removed files with `prunedAt`. Components continue to guard the format of their own shared data; this tool records the declared format without modifying that data.

Count-based pruning also keeps the newest runnable working Build of each retained Root for `arbol` and `arbol-root`, and of each required Root Contract version for a Trunk. These protections add to the count, Locked Builds and existing default protection; one Trunk Build may cover several versions. A Root is retained while its valid identifier folder has a `root.json` entry, including preparing/failed Roots and damaged or unreadable entries. For Root components, the folder identifier still protects its Build. For Trunks, one retained Root without a readable valid record refuses the whole prune before changing anything, because its version is unknown. A missing catalogue means no retained Roots; another listing error refuses Root/Trunk pruning. Drivers and other components never read the Root catalogue and retain count/lock behavior. The pruning-only reader in `src/arbol_builds/pruning.py` reuses Root validation but never enters launcher text. It reads one snapshot under the component reservation; later catalogue changes enter the next prune’s view (BLD-D22).

`prune --unused` visits all registered components and takes neither a component nor `--keep`. It is disabled until `~/.arbol/arbol-builds.json` contains `{"removeUnusedAfterDays": <days>}`, where `<days>` is a positive finite number (fractions work). Missing file or key means no removal and no manager queries. Invalid settings refuse before mutation. No setting is installed automatically. Only an age strictly greater than the configured duration is eligible; future or unverifiable dates stay. Working, failed and withdrawn Builds may be removed; building and damaged records stay. Defaults, Locked Builds, retained Root/contract defaults, records, logs and `last-start` stay.

Before unused removal, the tool asks the chosen runnable manager of every retained Root for `arbol-root --root <root> list`, with a 30-second bound. Every listed Trunk/Build stays, in any state. A missing, refused, incomplete or malformed listing keeps every Trunk, Driver and classifier Build, with `unavailableRoots` in their result rows and a diagnostic on stderr. Any listed Exchange also keeps every Driver and classifier Build (`rootsWithExchanges`), because the listing cannot identify their exact Builds. A later complete empty snapshot allows them to be considered again. Roots added after the snapshot enter the next command's view.

Each launcher also takes a nonblocking shared OS file lock on `<component>/.uses/<build>` outside the packaged image, and carries its descriptor through `exec`. Both prune modes need an exclusive lock before marking and removing payloads; a running holder is kept as `inUse`, and an unverifiable lock as `unverifiable`. The OS releases the lock when the last holder exits. A named start racing removal refuses immediately; other lock I/O failures remain best effort for launching. The timestamp is reread under the exclusive lock before unused removal. Do not replace or remove the guard files. Reinstallation refreshes existing launchers to this behavior; manager snapshots conservatively protect older running Exchanges too.

The 20 unused-pruning checks cover all three launcher paths, guard failure and concurrency, strict options/settings, complete and unavailable manager snapshots, age boundaries, lifecycle states and removal failures. `scripts/unused_drill.py` runs the combined CLI scenario in a temporary home: two Roots, old/young/default/Locked Builds, a real active process, manager failure and recovery, and launcher agreement with contract defaults. It sends no vendor request and never prunes the owner's registry. It can also qualify an installation with `--tool /absolute/path/to/arbol-builds`. These checks implement BLD-0.26; the Seqoya Lab controls and scheduled pruning in BLD-0.27 remain separate work.

```sh
uv run --no-sync ruff check src tests scripts bin/builds_entry.py bin/roots_entry.py database
uv run --no-sync mypy
uv run --no-sync python -B -m unittest discover -s tests
```

The 139 tests use local sample components, temporary homes and no vendor tool. The 22 that the TypeScript tool had keep their names (`builds.two-builds` and so on, as BLD-0 cites them). They cover two actual builds, concurrent numbering and record changes, source identity, failed checks, relocated folders, command ordering, the installed tool, data-format delegation, pruning, raw streams and signals. Five more cover what the Python tool adds: the launcher's signals at their default (`builds.launcher-signals`), arguments and environment byte for byte (`builds.launcher-bytes`), a refused hand-over (`builds.launch-failed`), the launchers rewritten on installation (`builds.install-refreshes-launchers`), and an installation folder the first line cannot name (`builds.install-refuses-spaces`). Sixteen cover what the review of 15 October 2026 found untested: pruning when the newest working Build has lost its program (`builds.prune-keeps-default`), stopping a build with SIGINT or SIGTERM and with a command that ignores SIGTERM (`builds.stopped-commands`, `builds.stop-kills`), reservations in the Node.js tool's form and the time limit (`builds.writer-reservations`, `builds.busy`), a failed first build (`builds.failed-first-build`), an entry that leads out of its folder (`builds.entry-outside`), relative paths (`builds.relative-paths`), file modes (`builds.private-files`), what commands start with (`builds.command-environment`), the form of records (`builds.record-format`), the order of `list` (`builds.list-order`), `--help` (`builds.help`), JavaScript's blank text and text that is not UTF-8 (`builds.text`), closed standard streams (`builds.closed-streams`) and a non-blocking output pipe (`builds.nonblocking-output`). Two come from the second review that day: a SIGINT at any moment of a launcher's start (`builds.launcher-start-interrupt`), and one that waits, blocked, when the tool starts (`builds.tool-interrupt`). Four cover Builds made for a Root and the Trunks (SYL-155): a sample `arbol-root` built for two Roots, and the refusals of `--root` (`builds.root-of-build`), two sample Trunks built from their folders with counts of their own (`builds.trunk-components`), `rootContracts` in descriptions and records (`builds.trunk-root-contracts`), and a registry, launcher and tool that hold nothing of a Root (`builds.outside-roots`). Twelve cover the Roots as the launchers read them and the launcher `arbol-trunk` (SYL-179): the Root records read from the home folder (`builds.root-records`) and the current Root (`builds.current-root`); `run` in RCT-0's example (`builds.trunk-launch`), `--root` and code names (`builds.trunk-selection`), a Build named with `-v` (`builds.trunk-named-build`), arguments, environment, streams, signals and exit status passed through (`builds.trunk-pass-through`); the refusals (`builds.trunk-refusals`, `builds.trunk-no-fit`); `list` (`builds.trunk-list`, `builds.trunk-list-chosen`); the launcher's text, made of three modules whose names do not collide (`builds.trunk-launcher-text`); and a sample Trunk built twice with the tool and started through the launcher it wrote (`builds.trunk-first-build`). `builds.trunk-components` and `builds.install-refreshes-launchers` now also check that the build of a Trunk writes `arbol-trunk` and that installing again rewrites it. Seven checks cover start recording and failures for components and Trunks, inventory fallbacks and retained activity (`builds.last-start`, `builds.last-start-write-failure`, `builds.last-start-disk-full`, `builds.last-start-refusal`, `builds.trunk-last-start`, `builds.last-start-inventory`, `builds.last-start-fallback`). The installation refresh check also starts both kinds of rewritten launcher and verifies their activity records. The three installation checks need the pinned archive in the cache and are skipped without it.

Six checks cover Root-component selection (SYL-158): the actual two-Root Builds 5/6 versus 7/8 example (`builds.root-default`), damaged/missing records and current/explicit Root states (`builds.root-refusals`), named Builds and conflicting selectors (`builds.root-named`), arguments, streams, environment, PID, signals, status and activity (`builds.root-pass-through`), standalone launcher text and unchanged plain/Trunk variants (`builds.root-launcher-text`), and inventory agreement and retained record introspection (`builds.root-inventory`). Installation refresh coverage now exercises legacy and new Root-component launcher forms.

The on-demand latency check is `uv run --no-sync python tests/launcher_benchmark.py --python <interpreter> [--node-launcher <file>]`. It builds a tiny sample twice, then times rounds that start the Build's program directly and through the launcher. On 15 October 2026, on this arm64 Mac, with the installed tool's pinned Python, the Python launcher added a median of 15.19 ms (95th percentile 16.96 ms) over 60 rounds; a launcher of the earlier Node.js tool (Node 24.21.0), timed in the same rounds, added 23.46 ms (26.44 ms). The Node.js launcher's own measurement of 7 October 2026 was 21.51 ms added. The same benchmark times the launcher `arbol-trunk` against a direct start of the same Trunk Build: on 16 October 2026, with the same Python and 60 rounds, it added a median of 15.49 ms (95th percentile 16.83 ms) for `run` with the current Root, and 15.57 ms (16.70 ms) for the call `arbol-root` makes, which names the Root, the Trunk and the Build, against 14.07 ms (15.10 ms) for a component's launcher in the same rounds. The records stay on this machine, in `builds/evidence/` (`launcher-benchmark-2026-10-15-installed.json`, `launcher-benchmark-2026-10-16-trunk.json` and `launcher-benchmark-2026-10-07.json`), which git leaves out like every result of a check.

Seven checks of `Locking` cover record validation and inventory, idempotence and refusals, every Build state, concurrent lifecycle writes, Locked pruning, and both lock/prune orders in separate processes.

On 26 October 2026, the extended benchmark measured Root-component selection with the installed pinned Python over 60 rounds: added median/p95 20.53/24.55 ms for the current Root, 20.50/25.43 ms for an explicit Root, and 20.78/25.56 ms for a named Build. The same rounds measured 18.83/22.94 ms for a plain component, 20.58/25.29 ms for the current Trunk and 21.01/24.89 ms for a named Trunk. The five Driver/App/Trunk launcher source texts are byte-identical to the baseline; elapsed times vary with machine load. The before/after records are local at `~/.local/share/arbol-builds-evidence/SYL-158/`.

Nine checks cover retained Root/version pruning (SYL-159): catalogue presence and access failures (`builds.prune-catalogue`, `builds.prune-catalogue-failure`); three Roots with keep 1, damaged/removed identities, runnable fallbacks, locks and pre-mutation catalogue refusal (`builds.prune-roots`, `builds.prune-root-retention`, `builds.prune-root-catalogue-refusal`); overlapping version lists, separate Trunks, missing executables and unresolved-version refusal (`builds.prune-versions`, `builds.prune-version-fallback`, `builds.prune-version-refusal`); and independent Driver/other-component count and lock behavior (`builds.prune-outside-roots`). The synthetic Driver fixture sends no vendor request.

Before ARC-4, the installer wrote `arbol-roots`, the global catalogue outside every Root (SYL-160). Its commands are `create <root> --name <text> [--from <root>] [--root-contract <version>]`, `list`, `show [<root>]`, `ready <root>`, `fail <root> --reason <text>`, `app <root> <build>`, `remove <root>`, `migrate <root>` and `layout <root>`. It uses the shared Root header/current selection, creates only empty databases through maintenance psql, and never embeds a Root's table layout or implementation. A Root stays preparing until ready finds a runnable compatible working Trivial Trunk. Removing the current Root is refused. Before an App Build exists, the record's app minimum is the bootstrap string 0; an available minimum can later be raised, never lowered. The two SQL commands consume only the named Root’s newest runnable working Build with copied layouts, with manifest hashes and Root/contract/lineage checked before database changes. `migrate` requires preparing, recreates its database, runs both layouts in separate transactions and then the lineage script in a private 0700 temporary folder. `layout` requires working/failed and runs only the two layouts. Neither marks the Root ready or failed; a failed migration remains preparing for an explicit retry. Partial layout success can leave an earlier file committed. No command adds a layout of its own.

State and settings default to `~/Library/Application Support/Arbol/roots/` and `~/.arbol/roots/`; `--roots-dir`, `--settings-dir`, `--registry-dir`, `--database-config`, create's `--database-name`, and executable overrides `--psql`/`--security` isolate checks. Catalogue mutations serialize through `.catalogue.lock`; records are replaced atomically. A failed creation rolls back confirmed new work; an uncertain SQL outcome or failed rollback retains a private `.creating.json` recovery receipt rather than risking an existing database. A failed DROP leaves files intact; later filesystem cleanup reports incomplete removal for retry. No command uses DROP FORCE.

The catalogue unit checks are in `tests/test_roots.py`. `uv run --no-sync python scripts/roots_drill.py` repeats the damaged-record drill with a private home, registry and actual standalone Trunk launcher, without a database/vendor request. `uv run --no-sync python tests/test_roots.py --real-server` explicitly qualifies the lifecycle against uniquely named disposable databases on the installed server, reads the existing database credential through a delegate that names the owner's login Keychain, and cleans up all of its databases and folders. No password is written to a test file or output. Both checks accept `--tool /absolute/path/to/arbol-roots` to qualify an installed tool. The lifecycle checker opens its disposable Root databases to prove emptiness; create/remove connect only to postgres. SQL application uses the configured server, passes only HOME/PATH/LANG plus a Keychain PGPASSWORD when present, uses --no-psqlrc and ON_ERROR_STOP, and returns root/rootBuild/files only after success. SQL errors retain psql’s file/line/status, redact the password and stop; maintenance calls have a 30-second bound and files 60 seconds, without retry. The prescribed connection-switching script refuses database names with conninfo/reuse syntax before DROP. `uv run --no-sync python -B scripts/roots_sql_drill.py [--tool /absolute/path/to/arbol-roots]` explicitly tests private fixture Build records with exact SQL read as data from clean merged readonly/arbol-root, unique disposable installed-server databases and fictional rows; it proves repeatability, immutable source/exact text/JSON, open-Exchange interruption/provenance, a working-Root refusal, additive layout, rollback and private-copy/environment cleanup. Its fixture Builds are not production packages; SYL-184 qualified the actual SQL Build path. No automatic unit test reaches the installed server, and the drill removes only its exact owned database names. `tests/test_builds.py` additionally exercises both installed programs, existing launcher refresh and stopped-install cleanup. The package rollback check covers compilation failure and interruption between directory renames for both packages.
