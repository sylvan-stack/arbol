"""Install an exact, numbered Builder candidate with optional unit tests."""

import fcntl
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path

from arbol_installation.paths import build_payload_directory, build_registry

from .candidates import candidate_lease, managed_run, promotion_run
from .config import (
    BUILDER_MANAGER,
    NATIVE_APPLICATIONS,
    TRAY,
    Locations,
    bundle_info,
    check_stable_driver_format,
    default_repository,
    description,
    load_json,
    native_bundle,
    native_number,
)
from .driver_admission import COMPONENTS as DRIVERS
from .launcher import Record, backend_fits, executable_entry
from .mutation import with_mutation_lock
from .schema_state import read_schema
from .service import (
    Stop,
    _keep_driver_gate,
    atomic_write,
    browser_production_high_water,
    check_stable_source,
    command,
    installed_browser_selection,
    now,
    reserve_numbered_folder,
    save_unlocked,
    shebang,
)

BROWSER = "arbol-browser"
# The legacy Build gates also exercise external processes, database fixtures, or
# native qualification. Select only the package's existing isolated unit cases.
LEGACY_UNITS = {
    "arbol": (
        "test_top_exchange_groups.GroupIdentity",
        "test_top_backend_test_event_file.Files",
    ),
    **dict.fromkeys(NATIVE_APPLICATIONS, ()),
    "arbol-classifier": ("test_top_classify.Attempts.test_no_wait_goes_past_the_time_limit",),
    "arbol-claude-driver": (
        "test_top_runtime.StateTests",
        "test_top_runtime.TransportTests",
    ),
    "arbol-codex-driver": ("test_top_process_groups.ForcedProcessGroupTests.test_immediate_kill_refuses_reused_or_wrong_group_leaders",),
    "arbol-mimo-driver": ("test_common_wire.CommonWire.test_all_published_common_history_vectors_keep_cross_driver_digests",),
    "arbol-pi-driver": ("test_top_recovery.OrphanRecovery.test_new_mapping_survives_old_run_retirement",),
    "arbol-trunk/steady": ("test_top_qualification.WriterAdmission", "test_top_qualification.PhaseReplay"),
    "arbol-trunk/trivial": ("test_top_events.Events.test_a_full_file_keeps_only_closures_of_written_starts_usage_finished_and_the_end",),
}

CLOSE_APPS = r"""
import AppKit
import Darwin

let paths = Set(CommandLine.arguments.dropFirst())
let apps = NSWorkspace.shared.runningApplications.filter {
    $0.bundleURL.map { paths.contains($0.standardizedFileURL.path) } ?? false
}
for app in apps {
    if let path = app.bundleURL?.standardizedFileURL.path { print(path) }
    _ = app.terminate()
}
let pids = apps.map(\.processIdentifier)
let deadline = Date().addingTimeInterval(30)
while pids.contains(where: { Darwin.kill($0, 0) == 0 }) && Date() < deadline {
    RunLoop.current.run(until: Date().addingTimeInterval(0.15))
}
if pids.contains(where: { Darwin.kill($0, 0) == 0 }) { exit(1) }
"""


def allocate_candidate(paths: Locations, component: str) -> tuple[str, str]:
    if component not in LEGACY_UNITS:
        raise ValueError("This component needs its own stable release allocator.")
    registry = Path(paths.registry)
    managed_run(registry.parent, component, Path.home())
    if registry.name != "registry" or Path(paths.bin) != registry.parent / "bin":
        raise ValueError("A stable candidate needs isolated registry and bin directories.")
    root = build_registry() / component
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    if root.resolve(strict=True) != root:
        raise ValueError("The stable registry must be a physical directory.")

    def reserve() -> str:
        counter = str(root / ".stable-high-water")
        installed = native_number(Path.home(), component) if component in NATIVE_APPLICATIONS else 0
        previous = max(installed, browser_production_high_water(counter))
        placeholder, build = reserve_numbered_folder(str(root), previous, counter)
        Path(placeholder).rmdir()
        return build

    build = with_mutation_lock(str(root), reserve)
    folder = registry / component / build
    folder.mkdir(parents=True, mode=0o700)
    return str(folder), build


def check_candidate(folder: Path) -> tuple[Record, Record, Path]:
    if not folder.is_dir():
        raise ValueError("The candidate expired. Rebuild the component to prepare a new candidate.")
    if folder.resolve(strict=True) != folder:
        raise ValueError("The candidate must be a physical Build folder.")
    record = load_json(str(folder / "build.json"))
    component = record.get("component")
    build = record.get("build")
    if (component not in {*LEGACY_UNITS, BROWSER} or build != folder.name
            or re.fullmatch(r"[1-9a-f][0-9a-f]{0,15}", folder.name) is None
            or record.get("status") != "working" or record.get("stableCandidate") is not True):
        raise ValueError("Rebuild this component to prepare a numbered stable candidate.")
    if component == BROWSER and not record.get("productionRelease"):
        raise ValueError("Arbol Browser needs a signed production candidate.")
    registry = folder.parents[len(component.split("/"))]
    managed_run(registry.parent, component, Path.home())
    if registry.name != "registry" or folder != registry / component / build:
        raise ValueError("The Build folder does not match the candidate record.")
    if executable_entry(str(folder), record.get("entry")) is None:
        raise ValueError("The candidate's executable is missing.")
    source = record["source"]
    if source["uncommittedChanges"]:
        raise ValueError("This Build includes uncommitted changes. Commit them and rebuild before promotion.")
    repo = Path(source["repository"])
    recipe, version, current = description(str(repo), component)
    if (current["commit"] != source["commit"] or current["uncommittedChanges"]
            or version != record["packageVersion"] or recipe["entry"] != record["entry"]):
        raise ValueError("The source checkout changed after packaging. Rebuild the component from clean source.")
    return record, recipe, repo


def run_units(folder: Path, record: Record, recipe: Record, repo: Path) -> list[Record]:
    component = record["component"]
    selection = recipe.get("promotionUnitTests")
    if selection is not None:
        checks = {check["name"]: check["command"] for check in recipe["checks"] if check.get("kind") == "unit"}
        commands = [(name, checks[name]) for name in selection]
    else:
        cases = LEGACY_UNITS[component]
        commands = []
        if cases:
            python = folder / "runtime/python/bin/python3.14"
            runner = """import sys
import unittest
from pathlib import Path

root = Path(sys.argv[1])
sys.path[:0] = [str(root / part) for part in ('src', 'tests/top', 'tests', 'scripts')]
suite = unittest.defaultTestLoader.loadTestsFromNames(sys.argv[2:])
result = unittest.TextTestRunner(verbosity=2).run(suite)
sys.exit(not (result.testsRun and result.wasSuccessful() and not result.skipped))
"""
            commands.append((" ".join(cases), shlex.join([str(python), "-I", "-B", "-c", runner, str(folder), *cases])))
    if not commands:
        print("This component declares no promotion unit tests.", flush=True)
    results = []
    for name, script in commands:
        print(f"Running unit tests: {name}", flush=True)
        if not command(script, str(repo), str(folder), record["build"], 1, Stop()):
            raise ValueError(f"Unit tests failed for Build {record['build']}. Open the promotion log for details.")
        results.append({"name": name, "passed": True})
    return results


def stage_record(path: Path, folder: Path, record: Record) -> None:
    path.mkdir(mode=0o700)
    save_unlocked(str(path), record)
    shutil.copy2(folder / "build.log", path / "build.log")


def remove_staged_payload(payload: Path, record: Record) -> None:
    if not os.path.lexists(payload):
        return
    if payload.resolve(strict=True) != payload or payload.stat().st_uid != os.getuid():
        raise ValueError(f"Unexpected existing stable payload: {payload}")
    staged = load_json(str(payload / "build.json"))
    if not staged.get("promotedAt") or any(staged.get(key) != record[key] for key in ("component", "build", "source")):
        raise ValueError(f"The stable payload path is already in use: {payload}")
    fd = os.open(payload / "use.lock", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as guard:
        try:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("A process is still using the staged Build. Retry when it finishes.") from None
        shutil.rmtree(payload)


def check_installed_compatibility(home: Path, record: Record) -> None:
    component = record["component"]
    check_stable_driver_format(component, record.get("dataFormat"))
    if component == "arbol":
        schema = read_schema()
        if schema.pair is None:
            raise ValueError("Could not verify the installed database schema for Backend promotion.")
        revision, version = schema.pair
        if not backend_fits(record, schema.pair):
            raise ValueError(
                f"Arbol Backend Build {record['build']} does not support the installed database "
                f"schema revision {revision} and compatibility version {version}."
            )
    if component in DRIVERS and (
        record.get("dataFormat") != 1
        or _keep_driver_gate(str(home / "Applications/Arbol/bin"), str(build_registry(home)), component)
    ):
        raise ValueError(
            f"{component} Build {record['build']} requires the registered driver-state deployment "
            "before it can become stable."
        )


def install_tools(home: Path, folder: Path, target: Path, record: Record) -> None:
    component, build = record["component"], record["build"]
    payload = build_payload_directory(build_registry(home), component, build)
    payload.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    entries = {component.replace("/", "-"): record["entry"]}
    if component == "arbol":
        entries["arbol-exchanges"] = "bin/arbol-exchanges"
    bin_dir = home / "Applications/Arbol/bin"
    aliases = home / ".local/bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    aliases.mkdir(parents=True, exist_ok=True)
    previous: dict[Path, tuple[bytes, int] | None] = {}
    launchers = {}
    for name, entry in entries.items():
        route, alias = bin_dir / name, aliases / name
        if executable_entry(str(folder), entry) is None:
            raise ValueError(f"The candidate is missing {entry}.")
        if os.path.lexists(alias) and not (alias.is_symlink() and alias.resolve() == route):
            raise ValueError(f"Move the existing command alias before promotion: {alias}")
        if os.path.lexists(route):
            if not route.is_file() or route.is_symlink():
                raise ValueError(f"Unexpected stable launcher: {route}")
            original = route.read_bytes()
            mode = route.stat().st_mode & 0o777
            marker = re.search(rb"^# stable-payload (.+)$", original, re.MULTILINE)
            old = Path(os.fsdecode(marker[1])) if marker else None
            if (old is None or old.parent != payload.parent
                    or re.fullmatch(r"[1-9a-f][0-9a-f]{0,15}", old.name) is None):
                raise ValueError(f"Unrecognized stable launcher: {route}")
            if int(old.name, 16) >= int(build, 16):
                raise ValueError("A newer or equal Build is already installed. Rebuild to get a newer number.")
            previous[route] = (original, mode)
        else:
            previous[route] = None
        launchers[route] = tool_launcher(home, payload, name, entry, record)

    remove_staged_payload(payload, record)
    with (tempfile.TemporaryDirectory(prefix=".promotion-", dir=payload.parent) as payload_dir,
          tempfile.TemporaryDirectory(prefix=".promotion-", dir=target.parent) as record_dir):
        staged = Path(payload_dir) / "payload"
        subprocess.run(["/usr/bin/ditto", folder, staged], check=True)
        save_unlocked(str(staged), record)
        (staged / "use.lock").touch(mode=0o600, exist_ok=False)
        staged_record = Path(record_dir) / "record"
        stage_record(staged_record, folder, record)
        installed_routes = []
        installed_aliases = []
        staged.rename(payload)
        try:
            staged_record.rename(target)
            for route, contents in launchers.items():
                installed_routes.append(route)
                atomic_write(str(route), contents, 0o755, durable=True)
                alias = aliases / route.name
                if not alias.is_symlink():
                    alias.symlink_to(route)
                    installed_aliases.append(alias)
        except BaseException:
            for alias in reversed(installed_aliases):
                alias.unlink()
            for route in reversed(installed_routes):
                earlier = previous[route]
                if earlier is None:
                    route.unlink(missing_ok=True)
                else:
                    atomic_write(str(route), earlier[0], earlier[1], durable=True)
            if not staged_record.exists():
                target.rename(staged_record)
            with suppress(OSError, ValueError):
                remove_staged_payload(payload, record)
            raise


def tool_launcher(home: Path, payload: Path, name: str, entry: str, record: Record) -> bytes:
    code = [shebang(sys.executable)]
    component, build = record["component"], record["build"]
    if component.startswith("arbol-trunk/"):
        metadata = {key: record[key] for key in ("component", "build", "installationLayout", "schemaCompatibility")}
        code.append("# arbol-installed-trunk " + json.dumps(metadata))
    code.extend([f"# stable-payload {payload}", "import fcntl", "import json", "import os", "import sys", ""])
    path = "os.environ.get('PATH', os.defpath)"
    if name == "arbol-codex-driver":
        code.append(f"os.environ['PATH'] = os.pathsep.join([{path}, '/opt/homebrew/bin'])")
    elif name == "arbol-pi-driver":
        code.append(f"os.environ['PATH'] = os.pathsep.join([{path}, {str(home / '.nvm/versions/node/v24.22.1/bin')!r}])")
    elif name == "arbol-mimo-driver":
        dirs = ["/usr/bin", str(home / ".mimocode/bin"), str(home / ".local/bin")]
        code.append(f"os.environ['PATH'] = os.pathsep.join([*{dirs!r}, {path}])")
    executable = str(payload / entry)
    code.extend([
        "arguments = sys.argv[1:]",
        'if arguments[:1] == ["-v"]:',
        f"    if arguments[1:2] != [{build!r}]:",
        '        print(json.dumps({"error": {"code": "refused", "message": "Only the installed stable Build is available."}}))',
        "        raise SystemExit(1)",
        "    arguments = arguments[2:]",
        f"guard = os.open({str(payload / 'use.lock')!r}, os.O_RDONLY | os.O_NOFOLLOW)",
        "fcntl.flock(guard, fcntl.LOCK_SH)",
        "os.set_inheritable(guard, True)",
        f"os.execv({executable!r}, [{executable!r}, *arguments])",
        "",
    ])
    return "\n".join(code).encode()


def native_archive(home: Path, component: str, build: str) -> Path:
    return home / ".local/lib/sylvan-stack/arbol/rollback-apps" / component / build


def verify_native(bundle: Path, component: str, build: str) -> None:
    name, identifier, executable, _ = NATIVE_APPLICATIONS[component]
    info = bundle_info(bundle)
    if (bundle.resolve(strict=True) != bundle or info.get("CFBundleIdentifier") != identifier
            or info.get("CFBundleExecutable") != executable or info.get("CFBundleVersion") != str(int(build, 16))):
        raise ValueError(f"The {name} bundle has a different application identity or Build number.")
    subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", bundle], check=True)


def archive_native(home: Path, component: str, number: int, installed: Path) -> None:
    if number <= 0:
        return
    build = format(number, "x")
    archive = native_archive(home, component, build)
    archive.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if archive.parent.resolve(strict=True) != archive.parent:
        raise ValueError("The native rollback archive must be a physical directory.")
    if archive.is_dir():
        verify_native(archive / installed.name, component, build)
        return
    with tempfile.TemporaryDirectory(prefix=".archive-", dir=archive.parent) as staging:
        copy = Path(staging) / "bundle"
        copy.mkdir(mode=0o700)
        subprocess.run(["/usr/bin/ditto", installed, copy / installed.name], check=True)
        verify_native(copy / installed.name, component, build)
        copy.rename(archive)


def install_app(home: Path, folder: Path, target: Path, record: Record, *, restore: bool = False) -> bool:
    component, build = record["component"], record["build"]
    name = NATIVE_APPLICATIONS[component][0]
    installed = native_bundle(home, component)
    installed.parent.mkdir(parents=True, exist_ok=True)
    previous = native_number(home, component)
    if not restore and previous >= int(build, 16):
        raise ValueError(f"{name} already has an equal or newer Build installed.")
    with (tempfile.TemporaryDirectory(prefix=".arbol-promotion-", dir=installed.parent) as staging,
          tempfile.TemporaryDirectory(prefix=".promotion-", dir=target.parent) as registry):
        area = Path(staging)
        candidate = area / installed.name
        subprocess.run(["/usr/bin/ditto", folder / installed.name, candidate], check=True)
        verify_native(candidate, component, build)
        staged_record = Path(registry) / "record"
        if not restore:
            stage_record(staged_record, folder, record)
            archive_native(home, component, previous, installed)
        quit_script = area / "close-apps.swift"
        quit_script.write_text(CLOSE_APPS)
        paths = [installed]
        legacy_tray = native_bundle(home, "arbol-seqoya-lab")
        if component == TRAY and legacy_tray.is_dir() and not bundle_info(legacy_tray).get("ArbolBuildSourceDirectory"):
            paths.append(legacy_tray)
        print(f"Installing {name}.", flush=True)
        result = subprocess.run(["/usr/bin/swift", quit_script, *paths], stdout=subprocess.PIPE, text=True)
        previously_open = set(result.stdout.splitlines())
        backup = area / "previous.app"
        login = installed / "Contents/Resources/install-login"
        try:
            if result.returncode:
                raise ValueError(f"{name} could not close cleanly. Close it and retry promotion.")
            if installed.exists():
                installed.rename(backup)
            candidate.rename(installed)
            launch_services = Path("/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister")
            subprocess.run([launch_services, "-f", installed], check=True)
            if component == TRAY:
                subprocess.run([login], check=True)
            if not restore:
                staged_record.rename(target)
        except BaseException:
            if not candidate.exists():
                installed.rename(candidate)
            if backup.exists():
                backup.rename(installed)
            if component == TRAY and login.is_file() and not result.returncode:
                subprocess.run([login], check=False)
            for path in paths:
                if str(path) in previously_open and path.is_dir():
                    arguments = ["--args", "--background"] if component == TRAY else []
                    subprocess.run(["/usr/bin/open", "-g", path, *arguments], check=False)
            raise
        return str(installed) in previously_open


def install_browser(home: Path, folder: Path, target: Path, record: Record) -> None:
    from .browser_rollback import archive_launcher

    release = folder.parents[2] / f"release-{record['build']}"
    receipt = release / "signed-release.json"
    image = release / "ArbolBrowser.dmg"
    production = record["productionRelease"]
    for key, artifact in (("receipt", receipt), ("image", image)):
        with artifact.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if str(artifact) != production[key] or digest != production[key + "Sha256"]:
            raise ValueError(f"The Browser signed {key} differs from the candidate Build record.")
    with tempfile.TemporaryDirectory(prefix=".promotion-", dir=target.parent) as directory:
        staged_record = Path(directory) / "record"
        stage_record(staged_record, folder, record)
        # The installer follows the current local delivery policy. The image is
        # pinned independently by the reviewed candidate and its signed receipt.
        repo = Path(default_repository(BROWSER))
        archive_launcher(home)
        subprocess.run(["node", repo / "scripts/install-release.mjs", "install", "--image", image,
                        "--signed-receipt", receipt], cwd=repo, check=True)
        selection = installed_browser_selection(home)
        if selection is None or selection["build"] != record["build"]:
            raise ValueError("The Browser installer did not select this Build.")
        staged_record.rename(target)


def promote(folder: Path, *, show_builder: bool = False, unit_tests: bool = False) -> Record:
    folder = folder.expanduser().absolute()
    home = Path.home()
    run = promotion_run(folder, home)
    with candidate_lease(run, run.parent.name, home):
        return _promote(home, folder, show_builder=show_builder, unit_tests=unit_tests)


@contextmanager
def stable_lock(home: Path, component: str) -> Iterator[Path]:
    registry = build_registry(home) / component
    registry.mkdir(parents=True, mode=0o700, exist_ok=True)
    if registry.resolve(strict=True) != registry:
        raise ValueError("The stable registry must be a physical directory.")
    fd = os.open(registry / ".stable-promotion.lock", os.O_CREAT | os.O_NOFOLLOW | os.O_RDWR, 0o600)
    with os.fdopen(fd, "rb") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("Another stable operation is in progress for this component.") from None
        yield registry


def _promote(home: Path, folder: Path, *, show_builder: bool, unit_tests: bool) -> Record:
    from .stable_catalog import refresh

    record, recipe, repo = check_candidate(folder)
    component, build = record["component"], record["build"]
    reopen_app = False
    try:
        with stable_lock(home, component) as registry:
            check_stable_driver_format(component, record.get("dataFormat"))
            check_stable_source(home, component, record["source"]["commit"])
            target = registry / build
            if target.exists():
                installed = load_json(str(target / "build.json"))
                if not (installed.get("promotedAt") and installed.get("source") == record["source"]):
                    raise ValueError("This stable Build number is already in use. Rebuild before promoting.")
                if unit_tests and "promotionUnitResults" not in installed:
                    raise ValueError("This Build is already installed. Request a separate unit-test run for it.")
            else:
                if unit_tests:
                    record["promotionUnitResults"] = run_units(folder, record, recipe, repo)
                    check_candidate(folder)
                check_installed_compatibility(home, record)
                record["promotedAt"] = now()
                print(f"Installing stable Build {build}…", flush=True)
                if component in NATIVE_APPLICATIONS:
                    was_open = install_app(home, folder, target, record)
                    reopen_app = was_open or component == TRAY or (component == BUILDER_MANAGER and show_builder)
                elif component == BROWSER:
                    install_browser(home, folder, target, record)
                else:
                    install_tools(home, folder, target, record)
            try:
                refresh(home)
            except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
                raise ValueError(
                    f"Stable Build {build} was installed, but the catalog refresh failed. "
                    f"Retry promotion to refresh it. {error}"
                ) from error
    finally:
        if reopen_app:
            installed_app = native_bundle(home, component)
            arguments = ["--args", "--background"] if component == TRAY else []
            if component == TRAY and show_builder:
                arguments = ["--args", "--show-builder"]
            subprocess.run(["/usr/bin/open", "-g", installed_app, *arguments], check=False)
    print(f"Stable Build {build} installed.", flush=True)
    return {"component": component, "build": build, "status": "installed"}
