"""The command line of arbol-builds (BLD-0, "Building, withdrawing, pruning" and the Interface)."""

import json
import os
import pwd
import re
import resource
import signal
import subprocess
import sys
from contextlib import AbstractContextManager, nullcontext
from pathlib import Path
from types import FrameType

from arbol_installation.build_output import (
    contains_path,
    empty_run,
    evidence_destination,
    release_run,
    save_evidence,
)
from arbol_installation.paths import build_workspaces

from . import workspaces
from .candidates import allocate_run, archive_build, candidate_lease, managed_run
from .config import JS_SPACE, component_name, default_repository, locations
from .launcher import json_line, standard_descriptors, write_all
from .service import (
    Stop,
    browser_lock,
    browser_release_number,
    browser_sha,
    browser_support,
    build_component,
    build_details,
    installed_browser_selection,
    list_builds,
    lock_build,
    prune_builds,
    show_build,
    withdraw_build,
)
from .unused import prune_browser_releases, prune_unused

PROMOTE_USAGE = "promote <candidate-folder> [--unit-tests | --no-tests]"
USAGE = ("arbol-builds build <component> [--repo <folder>] [--release-to <new-evidence-directory>] "
         "[--browser-release <review-commit>] [--check <name>] [--package-only | --stable-candidate] "
         "| release <component> [--commit <merged-sha>] [--repo <folder>] [--browser-release <review>] "
         "| activate <component>@<stable-build> --instance <identity> --running-build <build> "
         "| switch-after-work <driver>@<build> --instance <invocation> --running-build <build> "
         f"| select-driver <component>@<build> | {PROMOTE_USAGE} | catalog | maintenance "
         "| workspace run <component> -- <command> | workspace log <component> <run> "
         "| cleanup status | cleanup dry-run | cleanup run | cleanup keep <run-directory> --minutes <5-60> "
         "| list [<component>] | show <component>[@<build>] "
         "| rollback <component>@<build> --reason <text> [--to <build>] [--already-restored] "
         "| withdraw <component>@<build> --reason <text> "
         "| lock <component>@<build> | unlock <component>@<build> | prune <component> --keep <n> | prune --unused "
         "[--registry-dir <folder>] [--bin-dir <folder>] | release-run <run-directory> --evidence <report> "
         "| browser-release inspect | browser-release approved-source | browser-release retire <selected-build> <selected-sha256>"
         "| driver-install fresh|replace|replace-provider|recover-custody|first-deployment <UUID> ... | driver-state <command> ..."
         "; a Trunk is the component arbol-trunk/<code name>")
COMMANDS = ("build", "list", "show", "withdraw", "prune", "lock", "unlock")
SAFE_INTEGER = 2**53 - 1


def unicode_text(value: str) -> str:
    """Text from the command line, with bytes that are not UTF-8 shown as U+FFFD, as the earlier tool did."""
    return value.encode("utf-8", "surrogateescape").decode("utf-8", "replace")


def resolved(path: str) -> str:
    """An absolute path, as JavaScript's resolve() gives it: a leading "//" counts as "/"."""
    absolute = os.path.abspath(path)
    return "/" + absolute.lstrip("/") if absolute.startswith("//") else absolute


def options(args: list[str], allowed: list[str], flags: set[str] | None = None) -> tuple[list[str], dict[str, str]]:
    """Words, value options and explicit boolean flags, each given at most once."""
    words: list[str] = []
    values: dict[str, str] = {}
    index = 0
    while index < len(args):
        arg = args[index]
        if not arg.startswith("-"):
            words.append(arg)
            index += 1
            continue
        key, equals, given = arg.partition("=")
        if key not in allowed or key in values:
            raise ValueError(f"Unknown or repeated option: {unicode_text(key)}.")
        if flags is not None and key in flags:
            if equals:
                raise ValueError(f"Flag {key} takes no value.")
            values[key] = "true"
            index += 1
            continue
        if equals:
            value: str | None = given
        else:
            index += 1
            value = args[index] if index < len(args) else None
        if value is None or value == "" or (not equals and value.startswith("--")):
            raise ValueError(f"Option {key} needs a value.")
        values[key] = value
        index += 1
    return words, values


def browser_reviewed_commit(home: Path, review: str) -> str:
    if re.fullmatch(r"[0-9a-f]{40}", review) is None:
        raise ValueError("An exact published Browser review commit is required.")
    repository = home / "Artifacts/forester"
    published = "refs/remotes/origin/main"
    git: list[str | Path] = ["/usr/bin/git", "-C", repository]
    subprocess.run([*git, "merge-base", "--is-ancestor", review, published], check=True)
    # The block the Browser's own release gate reads (package-host.mjs
    # migrationAdmissionPath); ABR-24's earlier block is superseded.
    plan = "sagas/sylvan-stack/arbol-format-2-migration/browser-profile-migration/AFM-9.md"
    text = subprocess.check_output([*git, "show", f"{review}:{plan}"], text=True)
    marker = "AFM-9-RELEASE-SOURCE-ADMISSION"
    blocks = re.findall(rf"<!-- {marker}:BEGIN -->\s*(.*?)\s*<!-- {marker}:END -->", text, re.DOTALL)
    if len(blocks) != 1:
        raise ValueError("The published Browser release plan needs one exact source approval.")
    approval = json.loads(blocks[0])
    source = approval.get("sourceGit", "")
    if (approval.get("status") != "accepted" or approval.get("scope") != "production-candidate"
            or not isinstance(source, str) or re.fullmatch(r"[0-9a-f]{40}", source) is None):
        raise ValueError("The published Browser release plan does not name an accepted production commit.")
    return source


def committed_checkout(component: str, source: Path, run: Path, commit: str | None = None) -> str:
    """Keep an independent checkout of the chosen commit with the candidate."""
    git = "/usr/bin/git"
    if commit is None:
        commit = subprocess.check_output(
            [git, "-C", source, "rev-parse", "--verify", "HEAD^{commit}"], text=True,
        ).strip()
    destination = run / "source"
    subprocess.run([git, "clone", "--no-hardlinks", "--no-checkout", "--quiet", "--", source, destination], check=True)
    subprocess.run([git, "-C", destination, "checkout", "--detach", "--quiet", commit], check=True)
    print(f"Preparing {component} candidate from committed source {commit}: {destination}", file=sys.stderr, flush=True)
    return str(destination)


def main(args: list[str]) -> int:
    def output(value: object) -> None:
        write_all(1, json_line(value))

    try:
        if args[:1] == ['release']:
            from .component_release import release
            words, values = options(args[1:], ['--commit', '--repo', '--browser-release'])
            if len(words) != 1:
                raise ValueError(USAGE)
            # Producer tools inherit stderr for progress; reserve stdout for exactly one JSON reply.
            sys.stdout.flush()
            saved = os.dup(1)
            try:
                os.dup2(2, 1)
                result = release(words[0], values)
            finally:
                sys.stdout.flush()
                os.dup2(saved, 1)
                os.close(saved)
            output(result)
            return 0
        if args[:1] in (['activate'], ['switch-after-work'], ['select-driver']):
            activate_instance = args[0] != 'select-driver'
            keys = ['--instance', '--running-build'] if activate_instance else []
            words, values = options(args[1:], keys)
            if len(words) != 1 or words[0].count('@') != 1 or set(values) != set(keys):
                raise ValueError(USAGE)
            component, build = words[0].split('@')
            if activate_instance:
                from .release_activation import activate, switch_after_work
                operation = switch_after_work if args[0] == 'switch-after-work' else activate
                output(operation(Path.home(), component, build, values['--instance'], values['--running-build']))
            else:
                from .component_release import select_driver
                from .stable_catalog import refresh
                result = select_driver(Path.home(), component, build)
                refresh(Path.home())
                output(result)
            return 0
        if args in (["catalog"], ["maintenance"]):
            from .stable_catalog import refresh
            home = Path.home()
            if args == ["maintenance"]:
                from .cleanup import sweep
                from .component_release import retry_driver_selections
                try:
                    cleaned = sweep(home, dry_run=False)
                except (OSError, ValueError, subprocess.SubprocessError) as error:
                    cleaned = {"error": str(error)}  # A failed pass must not stop the catalog refresh.
                output({"removed": cleaned.get("removed", []), "cleanup": cleaned,
                        "driverSelections": retry_driver_selections(home), "catalog": str(refresh(home))})
            else:
                output({"catalog": str(refresh(home))})
            return 0
        if args[:2] == ["workspace", "run"]:
            if len(args) < 5 or args[3] != "--":
                raise ValueError("Usage: arbol-builds workspace run <component> -- <command> [argument ...].")
            component = component_name(args[2])
            home = Path(pwd.getpwuid(os.getuid()).pw_dir).resolve()
            run = allocate_run(home, component)
            with candidate_lease(run, component, home, building=True) as lease:
                print(f"Temporary build output: {run}", file=sys.stderr, flush=True)
                protected = (home / ".arbol", home / ".mycel/builds", home / "Builds", run.parent)
                profile = "(version 1) (allow default) " + " ".join(
                    f"(deny file-write* (subpath {json.dumps(str(folder))}))" for folder in protected
                ) + f" (allow file-write* (subpath {json.dumps(str(run))}))"
                result = subprocess.run(["/usr/bin/sandbox-exec", "-p", profile, *args[4:]],
                                        env={**os.environ, "BUILD_DIR": str(run)}, pass_fds=(lease,))
                workspaces.finish(home, run, "disposable")
                return result.returncode if result.returncode >= 0 else 128 - result.returncode
        if args[:2] == ["workspace", "log"] and len(args) == 4:
            home = Path(pwd.getpwuid(os.getuid()).pw_dir).resolve()
            component = component_name(args[2])
            run = Path(args[3])
            managed_run(run, component, home)
            logs = [path for path in (run / "registry" / component).glob("*/build.log")
                    if re.fullmatch(r"[1-9a-f][0-9a-f]{0,15}", path.parent.name)
                    and path.resolve(strict=True) == path and path.is_file()]
            output({"path": str(logs[0]) if len(logs) == 1 else None})
            return 0
        if args[:1] == ["cleanup"]:
            from .cleanup import sweep
            home = Path(pwd.getpwuid(os.getuid()).pw_dir).resolve()
            if args[1:] in (["status"], ["dry-run"]):
                output(sweep(home, dry_run=True, detail=args[1] == "dry-run"))
            elif args[1:] == ["run"]:
                output(sweep(home, dry_run=False, detail=True))
            else:
                words, values = options(args[1:], ["--minutes"])
                minutes = values.get("--minutes", "")
                if len(words) != 2 or words[0] != "keep" or re.fullmatch(r"[0-9]{1,2}", minutes) is None:
                    raise ValueError("Usage: arbol-builds cleanup status | dry-run | run | keep <run-directory> --minutes <5-60>.")
                from .workspaces import hold
                kept = hold(home, Path(words[1]).expanduser().absolute(), int(minutes))
                output({"run": str(kept.path), "holdMinutes": kept.hold_minutes})
            return 0
        if args[:1] == ["rollback"]:
            words, values = options(args[1:], ["--reason", "--to", "--already-restored"], {"--already-restored"})
            if len(words) != 1 or words[0].count("@") != 1 or "--reason" not in values:
                raise ValueError("Usage: arbol-builds rollback <component>@<build> --reason <text> [--to <build>].")
            failed_component, failed_build = words[0].split("@")
            component_name(failed_component)
            failure_reason = unicode_text(values["--reason"]).strip(JS_SPACE)
            if not failure_reason:
                raise ValueError("Rollback requires a nonempty failure reason.")
            from .rollback import rollback

            output(rollback(failed_component, failed_build, failure_reason, to=values.get("--to"),
                            already_restored="--already-restored" in values))
            return 0
        if args[:1] == ["promote"]:
            flags_allowed = {"--show-builder", "--unit-tests", "--no-tests"}
            words, flags = options(args[1:], sorted(flags_allowed), flags_allowed)
            if len(words) != 1 or {"--unit-tests", "--no-tests"} <= flags.keys():
                raise ValueError(f"Usage: arbol-builds {PROMOTE_USAGE}.")
            from .promotion import promote, test_free_default

            if "--unit-tests" in flags:
                unit_tests = True
            elif "--no-tests" in flags:
                unit_tests = False
            else:
                unit_tests = not test_free_default(Path.home())
            output(promote(Path(words[0]), show_builder="--show-builder" in flags, unit_tests=unit_tests))
            return 0
        if args[:1] == ["browser-release"]:
            home = Path(pwd.getpwuid(os.getuid()).pw_dir)
            if args[1:] == ["approved-source"]:
                published = subprocess.check_output(
                    ["/usr/bin/git", "-C", home / "Artifacts/forester", "rev-parse", "--verify", "refs/remotes/origin/main"],
                    text=True,
                ).strip()
                output({"source": browser_reviewed_commit(home, published)})
                return 0
            if args[1:] == ["inspect"]:
                guard = browser_support(home) / "selection.lock"
                if os.path.lexists(guard):
                    with browser_lock(guard, shared=True):
                        selection = installed_browser_selection(home)
                else:
                    selection = installed_browser_selection(home)
                    if selection is not None:
                        raise ValueError("Installed Browser selection has no guard.")
                output({"selected": selection})
                return 0
            if (len(args) == 4 and args[1] == "retire" and browser_release_number(args[2]) and browser_sha(args[3])):
                output(prune_browser_releases(home, args[2], args[3]))
                return 0
            raise ValueError("Usage: arbol-builds browser-release inspect | approved-source | retire <selected-build> <selected-sha256>.")
        if args[:1] == ["driver-install"]:
            from .driver_registration import install_command

            return install_command(args[1:], Path(locations().registry))
        if args[:1] == ["driver-state"]:
            from .driver_state import command as driver_state_command
            return driver_state_command(args[1:], locations().registry)
        if args[:1] == ["release-run"]:
            words, values = options(args[1:], ["--evidence"])
            if len(words) != 1 or "--evidence" not in values:
                raise ValueError("Usage: arbol-builds release-run <run-directory> --evidence <report>.")
            requested_run = Path(words[0]).expanduser().absolute()
            queued = release_run(Path.home(), requested_run, Path(values["--evidence"]))
            output({"run": str(requested_run), "queued": str(queued)})
            return 0
        if args == ["--help"]:
            output({"usage": USAGE})
            return 0
        words, values = options(
            args, ["--registry-dir", "--bin-dir", "--repo", "--reason", "--keep", "--unused", "--release-to",
                   "--browser-release", "--check", "--package-only", "--stable-candidate"],
            {"--unused", "--package-only", "--stable-candidate"},
        )
        command = words[0] if words else None
        target = words[1] if len(words) > 1 else None
        unused = command == "prune" and "--unused" in values
        if len(words) > 2 or command not in COMMANDS or (command != "list" and not target and not unused):
            raise ValueError(USAGE)
        if "--unused" in values and (command != "prune" or len(words) > 1 or "--keep" in values):
            raise ValueError("--unused applies only to prune without a component or --keep.")
        for key in values:
            if ((key in ("--repo", "--release-to", "--browser-release", "--check",
                         "--package-only", "--stable-candidate") and command != "build")
                    or (key == "--reason" and command != "withdraw")
                    or (key == "--keep" and command != "prune")):
                raise ValueError(f"Option {key} does not apply to {command}.")
        paths = locations()
        if "--registry-dir" in values:
            paths.registry = resolved(values["--registry-dir"])
        if "--bin-dir" in values:
            paths.bin = resolved(values["--bin-dir"])
        if "--repo" in values:
            paths.repo = resolved(values["--repo"])
        parts = (target or "").split("@")
        component, number, rest = parts[0], (parts[1] if len(parts) > 1 else None), parts[2:]
        if target:
            component_name(component)
        if rest or (number is not None and command not in ("show", "withdraw", "lock", "unlock")):
            raise ValueError("This command takes a component without a build number.")
        if command == "list":
            output(list_builds(paths.registry, target))
        elif command == "show":
            output(build_details(paths.registry, show_build(paths.registry, component, number)))
        elif command == "withdraw":
            reason = values.get("--reason")
            if not number or reason is None or not reason.strip(JS_SPACE):
                raise ValueError("withdraw requires component@build and --reason <text>.")
            output(withdraw_build(paths.registry, component, number, unicode_text(reason)))
        elif command in ("lock", "unlock"):
            if not number:
                raise ValueError(f"{command} requires component@build.")
            output(lock_build(paths.registry, component, number, command == "lock"))
        elif command == "prune" and unused:
            output(prune_unused(paths))
        elif command == "prune":
            keep = values.get("--keep")
            if keep is None or re.fullmatch(r"[1-9][0-9]{0,15}", keep) is None or int(keep) > SAFE_INTEGER:
                raise ValueError("--keep must be a positive whole number.")
            output(prune_builds(paths.registry, component, int(keep), bin_dir=paths.bin))
        else:
            home = Path.home()
            owner = Path(pwd.getpwuid(os.getuid()).pw_dir).resolve()
            builds = owner / "Builds"
            allocated = None
            if not {"--registry-dir", "--bin-dir"} & values.keys():
                allocated = allocate_run(owner, component)
                paths.registry = str(allocated / "registry")
                paths.bin = str(allocated / "bin")
                print(f"Temporary build output: {allocated}", file=sys.stderr, flush=True)
            destinations = {Path(path).resolve() for path in (paths.registry, paths.bin)}
            workspace_root = build_workspaces(owner)
            if any(path.is_relative_to(workspace_root) for path in destinations):
                workspace = Path(paths.registry).parent
                if (Path(paths.registry) != workspace / "registry" or Path(paths.bin) != workspace / "bin"
                        or workspaces.registered(owner, workspace) is None):
                    raise ValueError("Build output must use the registry and bin of a registered workspace.")
                managed_run(workspace, component, owner)
            if (contains_path(builds / "registries", destinations)
                    or any(path.is_relative_to(owner) and not path.is_relative_to(workspace_root) and
                           (path == builds or not path.is_relative_to(builds)) for path in destinations)):
                raise ValueError("Use --registry-dir and --bin-dir inside a fresh temporary run.")
            review = values.get("--browser-release")
            if review is not None and (component != "arbol-browser" or "--release-to" in values):
                raise ValueError("--browser-release requires an isolated Browser Build whose artifacts stay in the run.")
            stable_candidate = "--stable-candidate" in values
            if stable_candidate and "--release-to" in values:
                raise ValueError("Stable candidates must retain the exact packaged artifact.")
            archive = None
            run = None
            run_info = None
            if "--release-to" in values:
                registry = Path(paths.registry)
                run = registry.parent
                if ((allocated is None and not {"--registry-dir", "--bin-dir"} <= values.keys()) or registry.name != "registry"
                        or Path(paths.bin) != run / "bin"):
                    raise ValueError("--release-to requires isolated registry and bin siblings in one new run.")
                if contains_path(run, {Path(paths.repo or default_repository(component)).resolve()}):
                    raise ValueError("The Build's source must be outside a run that will be released.")
                run_info = run.lstat() if allocated is not None else empty_run(home, run)
                archive = evidence_destination(home, Path(values["--release-to"]))
            stop = Stop(check_group_exit=archive is not None)

            def request(number: int, frame: FrameType | None) -> None:
                stop.request()

            previous = {name: signal.signal(name, request) for name in (signal.SIGINT, signal.SIGTERM)}
            try:
                lease: AbstractContextManager[int | None] = nullcontext()
                candidate_run = Path(paths.registry).parent if stable_candidate else None
                managed = allocated or candidate_run or (Path(paths.registry).parent if any(
                    path.is_relative_to(workspace_root) for path in destinations) else None)
                if managed is not None:
                    lease = candidate_lease(managed, component, owner, building=True)
                with lease as stop.lease:
                    stop.workspace = managed
                    if candidate_run is not None and (component == "arbol" or review is not None):
                        repo = Path(paths.repo or default_repository(component))
                        commit = browser_reviewed_commit(owner, review) if review is not None else None
                        paths.repo = committed_checkout(component, repo, candidate_run, commit)
                    record = build_component(component, paths, stop, browser_release_review=review,
                                             additional_check=values.get("--check"), package_only="--package-only" in values,
                                             stable_candidate=stable_candidate)
                    if managed is not None and workspaces.registered(owner, managed) is not None:
                        folder = Path(paths.registry) / component / record["build"]
                        archive_build(owner, managed, component, record["build"])
                        if archive is not None and managed == allocated:
                            save_evidence(home, archive, folder / "build.json", folder / "build.log")
            finally:
                for name, handler in previous.items():
                    signal.signal(name, handler)
            if archive is not None and run is not None:
                cleanup: dict[str, str] = {"run": str(run)}
                try:
                    if stop.requested or not stop.groups_ended:
                        raise ValueError("The Build did not confirm that all command groups ended normally.")
                    folder = Path(paths.registry) / component / record["build"]
                    if run != allocated:
                        save_evidence(home, archive, folder / "build.json", folder / "build.log")
                    cleanup["evidence"] = str(archive)
                    cleanup["queued"] = str(run if run == allocated else release_run(
                        home, run, archive / "build.json", expected=run_info))
                except (OSError, ValueError) as error:
                    cleanup["error"] = str(error)
                output({**record, "runRelease": cleanup})
                return 0 if record["status"] == "working" and "queued" in cleanup else 1
            if allocated is not None:
                record = {**record, "buildFolder": str(allocated / "registry" / component / record["build"])}
            output(record)
            return 0 if record["status"] == "working" else 1
        return 0
    except Exception as error:
        output({"error": {"code": "builds_failed", "message": str(error)}})
        return 1


def raise_open_files_limit() -> None:
    """Raise the soft limit of open files as Node.js does when it starts; build commands inherit it."""
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    if soft == hard:
        return
    low, high = soft, (1 << 20 if hard == resource.RLIM_INFINITY else hard)
    if hard == resource.RLIM_INFINITY and soft > 1 << 20:
        # Node's search, in unsigned arithmetic, ends at the hard limit when the soft one is above 2**20.
        try:
            resource.setrlimit(resource.RLIMIT_NOFILE, (hard, hard))
        except (OSError, ValueError):
            pass
        return
    if hard != resource.RLIM_INFINITY:
        low = high
    while True:
        middle = low + (high - low) // 2
        try:
            resource.setrlimit(resource.RLIMIT_NOFILE, (middle, hard))
            low = middle
        except (OSError, ValueError):
            high = middle
        if low + 1 >= high:
            break


def entry() -> None:
    """Start as Node.js started the earlier tool: standard streams open, SIGINT and SIGTERM unblocked."""
    # Like the earlier tool, a Ctrl-C outside a build ends the program without a traceback, also one that was
    # waiting while SIGINT was blocked.
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    standard_descriptors()
    signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGINT, signal.SIGTERM})
    raise_open_files_limit()
    sys.exit(main(sys.argv[1:]))
