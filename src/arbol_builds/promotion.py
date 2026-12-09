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
from collections.abc import Iterator, Mapping
from contextlib import ExitStack, contextmanager, suppress
from pathlib import Path
from typing import Any

from arbol_installation.paths import (
    apps_directory,
    browser_support,
    build_payload_directory,
    build_registry,
    builds_flag,
    launcher_directory,
    native_rollback_archive,
    prepare_private,
    stable_payloads,
    validate_stable_destination,
)

from .candidates import candidate_lease, managed_run, promotion_run, run_component
from .config import (
    APP,
    NATIVE_APPLICATIONS,
    Locations,
    NativeBundle,
    bundle_info,
    check_stable_driver_format,
    default_repository,
    description,
    load_json,
    native_bundles,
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
    command,
    driver_route_bytes,
    failed_source_warning,
    installed_browser_selection,
    now,
    publish_driver_route,
    reserve_numbered_folder,
    save_unlocked,
    shebang,
)

BROWSER = "arbol-browser"
LEGACY_EXCHANGE_ROUTE = "arbol-exchanges"
LEGACY_EXCHANGE_ENTRY = "bin/arbol-exchanges"
# The legacy Build gates also exercise external processes, database fixtures, or
# native qualification. Select only the package's existing isolated unit cases.
LEGACY_UNITS = {
    "arbol": (
        "test_top_exchange_groups.GroupIdentity",
        "test_top_backend_test_event_file.Files",
    ),
    **dict.fromkeys(NATIVE_APPLICATIONS, ()),
    "arbol-classifier": ("test_top_classify.Attempts.test_no_wait_goes_past_the_time_limit",),
    "arbol-antigravity-driver": (),
    "arbol-claude-driver": (
        "test_top_runtime.StateTests",
        "test_top_runtime.TransportTests",
    ),
    "arbol-codex-driver": ("test_top_process_groups.ForcedProcessGroupTests.test_immediate_kill_refuses_reused_or_wrong_group_leaders",),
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


def check_candidate(folder: Path, *, warnings: list[str] | None = None) -> tuple[Record, Record, Path]:
    """Check a numbered stable candidate. A finding about its source is refused, or reported in `warnings` when
    the caller passes a list."""

    def source_finding(finding: str, remedy: str) -> None:
        if warnings is None:
            raise ValueError(f"{finding} {remedy}")
        warnings.append(finding)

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
        source_finding("This Build includes uncommitted changes.", "Commit them and rebuild before promotion.")
    repo = Path(source["repository"])
    recipe, version, current = description(str(repo), component)
    if (current["commit"] != source["commit"] or current["uncommittedChanges"]
            or version != record["packageVersion"] or recipe["entry"] != record["entry"]):
        source_finding("The source checkout changed after packaging.", "Rebuild the component from clean source.")
    return record, recipe, repo


def test_free_default(home: Path) -> bool:
    """Read the owner's promotion default. Missing or invalid profiles keep it test-free."""
    return builds_flag(home, "limit_promotion_tests")


def check_stable_install_paths(home: Path, component: str) -> None:
    """Check the paths used by the same component installer in release and promotion."""
    registry = build_registry(home)
    launchers = launcher_directory(home)
    validate_stable_destination(registry / component, registry, require_physical=True)
    validate_stable_destination(launchers, launchers, require_physical=True)
    require_physical = builds_flag(home, "require_stable_install_paths")
    if component in NATIVE_APPLICATIONS:
        archive = native_rollback_archive(home)
        validate_stable_destination(archive / component, archive, require_physical=True)
        apps = apps_directory(home)
        for bundle in native_bundles(home, component):
            validate_stable_destination(bundle, apps, require_physical=require_physical)
    elif component == BROWSER:
        validate_stable_destination(browser_support(home), apps_directory(home), require_physical=require_physical)
    else:
        # Launcher records, guarded Driver installs and recovery use physical payload paths.
        payloads = stable_payloads(home)
        validate_stable_destination(payloads / component, payloads, require_physical=True)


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
        or _keep_driver_gate(str(launcher_directory(home)), str(build_registry(home)), component)
    ):
        raise ValueError(
            f"{component} Build {record['build']} requires the registered driver-state deployment "
            "before it can become stable."
        )


def exchange_runtime_entry(folder: Path, record: Mapping[str, Any]) -> str:
    """The entry that runs Exchanges in a Backend package: the earlier standalone launcher or `bin/arbol`."""
    recipe_path = folder / "arbol-build.json"
    try:
        recipe_bytes = recipe_path.read_bytes()
    except FileNotFoundError:
        recipe_bytes = b"{}"
    recipe = json.loads(recipe_bytes)
    if not isinstance(recipe, dict):
        raise ValueError("The packaged Backend recipe is unreadable.")
    entry = record["entry"]
    if "exchangeRuntimeEntry" not in recipe:
        if executable_entry(str(folder), LEGACY_EXCHANGE_ENTRY) is None:
            raise ValueError("The retained Backend is missing its Exchange executable.")
        return LEGACY_EXCHANGE_ENTRY
    manifest_path = folder / "package-manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    if (not isinstance(manifest, dict) or not isinstance(manifest.get("files"), dict)
            or not isinstance(manifest.get("source"), dict)):
        raise ValueError("The packaged Backend manifest is unreadable.")
    files = manifest["files"]
    if (recipe["exchangeRuntimeEntry"] != "arbol" or entry != "bin/arbol"
            or recipe_path.resolve(strict=True) != recipe_path
            or manifest_path.resolve(strict=True) != manifest_path
            or manifest["format"] != 1 or manifest["component"] != "arbol"
            or manifest["build"] != record["build"] or manifest["entry"] != entry
            or manifest["source"]["commit"] != record["source"]["commit"]
            or files.get("arbol-build.json") != hashlib.sha256(recipe_bytes).hexdigest()
            or executable_entry(str(folder), entry) is None
            or any(name in files or os.path.lexists(folder / name)
                   for name in (LEGACY_EXCHANGE_ENTRY, "bin/exchanges_entry.py"))):
        raise ValueError("The packaged Exchange entry differs from the selected Backend.")
    for name in (entry, "bin/arbol_entry.py"):
        path = folder / name
        if path.resolve(strict=True) != path or files.get(name) != hashlib.sha256(path.read_bytes()).hexdigest():
            raise ValueError("The verified Backend Exchange executable changed.")
    return "bin/arbol"


def publish_exchange_route(
    home: Path, before: tuple[bytes, int] | None, after: tuple[bytes, int] | None,
) -> None:
    # The command is found through ~/.arbol/bin on PATH; no link is written anywhere (ARC-5.14).
    route = launcher_directory(home) / LEGACY_EXCHANGE_ROUTE
    try:
        publish_driver_route(route, before, after)
    except BaseException:
        if driver_route_bytes(route) == after and after != before:
            publish_driver_route(route, after, before)
        raise


def retire_exchange_route(home: Path, build: str) -> None:
    route = launcher_directory(home) / LEGACY_EXCHANGE_ROUTE
    before = driver_route_bytes(route)
    if before is not None:
        marker = re.search(rb"^# stable-payload (.+)$", before[0], re.MULTILINE)
        expected = build_payload_directory(build_registry(home), "arbol", build).parent
        old = Path(os.fsdecode(marker[1])) if marker else None
        if (old is None or old.parent != expected or old.resolve(strict=True) != old
                or re.fullmatch(r"[1-9a-f][0-9a-f]{0,15}", old.name) is None
                or int(old.name, 16) >= int(build, 16)):
            raise ValueError("Unrecognized prior stable Exchange launcher.")
        record = load_json(str(old / "build.json"))
        if (record["component"] != "arbol" or record["build"] != old.name or not record.get("promotedAt")
                or exchange_runtime_entry(old, record) != LEGACY_EXCHANGE_ENTRY
                or before[0] != tool_launcher(home, old, LEGACY_EXCHANGE_ROUTE, LEGACY_EXCHANGE_ENTRY, record)):
            raise ValueError("The prior Exchange launcher does not match its stable Backend.")
    publish_exchange_route(home, before, None)


def install_tools(home: Path, folder: Path, target: Path, record: Record) -> None:
    component, build = record["component"], record["build"]
    payload = build_payload_directory(build_registry(home), component, build)
    payload.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    entries = {component.replace("/", "-"): record["entry"]}
    has_legacy_exchange = component == "arbol" and exchange_runtime_entry(folder, record) == LEGACY_EXCHANGE_ENTRY
    if has_legacy_exchange:
        entries[LEGACY_EXCHANGE_ROUTE] = LEGACY_EXCHANGE_ENTRY
    bin_dir = prepare_private(launcher_directory(home), home)
    previous: dict[Path, tuple[bytes, int] | None] = {}
    launchers = {}
    for name, entry in entries.items():
        route = bin_dir / name
        if executable_entry(str(folder), entry) is None:
            raise ValueError(f"The candidate is missing {entry}.")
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
            if old.name == build:
                raise ValueError("This Build number is already installed. Rebuild to get another number.")
            previous[route] = (original, mode)
        else:
            previous[route] = None
        launchers[route] = tool_launcher(home, payload, name, entry, record)

    remove_staged_payload(payload, record)
    with (tempfile.TemporaryDirectory(prefix=".promotion-", dir=payload.parent) as payload_dir,
          tempfile.TemporaryDirectory(prefix=".promotion-", dir=target.parent) as record_dir):
        staged = Path(payload_dir) / "payload"
        subprocess.run(["/usr/bin/ditto", folder, staged], check=True)
        if 'installedAt' in record:
            record['installedAt'] = now()
        save_unlocked(str(staged), record)
        (staged / "use.lock").touch(mode=0o600, exist_ok=False)
        staged_record = Path(record_dir) / "record"
        stage_record(staged_record, folder, record)
        installed_routes = []
        staged.rename(payload)
        try:
            staged_record.rename(target)
            for route, contents in launchers.items():
                installed_routes.append(route)
                atomic_write(str(route), contents, 0o755, durable=True)
            if component == "arbol" and not has_legacy_exchange:
                retire_exchange_route(home, build)
        except BaseException:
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
    elif name == "arbol-antigravity-driver":
        code.append(f"os.environ['PATH'] = os.pathsep.join([{path}, {str(home / '.local/bin')!r}])")
    elif name == "arbol-pi-driver":
        code.append(f"os.environ['PATH'] = os.pathsep.join([{path}, {str(home / '.nvm/versions/node/v24.22.1/bin')!r}])")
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
    return native_rollback_archive(home) / component / build


def verify_native(bundle: Path, expected: NativeBundle, build: str | None) -> None:
    """The bundle's identity and signature, and its Build number when one is expected."""
    info = bundle_info(bundle)
    if (bundle.resolve(strict=True) != bundle or info.get("CFBundleIdentifier") != expected.identifier
            or info.get("CFBundleExecutable") != expected.executable
            or (build is not None and info.get("CFBundleVersion") != str(int(build, 16)))):
        raise ValueError(f"The {expected.name} bundle has a different application identity or Build number.")
    subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", bundle], check=True)


def verify_bundles(folder: Path, component: str, build: str, *, exact: bool = True) -> None:
    """Every bundle of a native component in one folder (BLD-0.34).

    The first bundle always carries the Build number. The others carry it too in a candidate. In a rollback
    archive they are whatever was installed next to it, so only their identity and signature are checked."""
    for index, expected in enumerate(NATIVE_APPLICATIONS[component]):
        verify_native(folder / f"{expected.name}.app", expected, build if exact or index == 0 else None)


def archive_native(home: Path, component: str, number: int) -> None:
    """Keep the installed bundles of the outgoing Build for a rollback."""
    if number <= 0:
        return
    build = format(number, "x")
    bundles = NATIVE_APPLICATIONS[component]
    archive = native_archive(home, component, build)
    archive.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if archive.parent.resolve(strict=True) != archive.parent:
        raise ValueError("The native rollback archive must be a physical directory.")
    if archive.is_dir():
        verify_native(archive / f"{bundles[0].name}.app", bundles[0], build)
        return
    with tempfile.TemporaryDirectory(prefix=".archive-", dir=archive.parent) as staging:
        copy = Path(staging) / "bundle"
        copy.mkdir(mode=0o700)
        for index, (expected, installed) in enumerate(zip(bundles, native_bundles(home, component), strict=True)):
            if index and not installed.is_dir():
                continue  # A bundle that was not installed cannot be restored either.
            subprocess.run(["/usr/bin/ditto", installed, copy / installed.name], check=True)
            verify_native(copy / installed.name, expected, None if index else build)
        copy.rename(archive)


def reopen_native(home: Path, component: str, opened: set[str], *, resident: bool,
                  show_builder: bool = False) -> None:
    """Reopen only a bundle that this transaction observed and closed."""
    del resident, show_builder  # Legacy flags cannot turn installation into a fresh launch.
    for index, path in enumerate(native_bundles(home, component)):
        first = index == 0
        if str(path) in opened and path.is_dir():
            arguments = ["--args", "--background"] if component == APP and first else []
            subprocess.run(["/usr/bin/open", "-g", path, *arguments], check=False)


def install_app(home: Path, folder: Path, target: Path, record: Record, *, restore: bool = False,
                close_running: bool = True) -> set[str]:
    """Replace every installed bundle of a native component with those in `folder`, or leave all as they were.

    Returns the installed bundles that were running and were closed for the replacement (BLD-0.34)."""
    component, build = record["component"], record["build"]
    bundles = NATIVE_APPLICATIONS[component]
    places = native_bundles(home, component)
    title = bundles[0].name
    previous = native_number(home, component)
    if not restore and previous == int(build, 16):
        raise ValueError(f"{title} already has this Build number installed.")
    with ExitStack() as stack:
        staged: list[tuple[Path, Path, Path]] = []
        for index, (expected, installed) in enumerate(zip(bundles, places, strict=True)):
            installed.parent.mkdir(parents=True, exist_ok=True)
            area = Path(stack.enter_context(
                tempfile.TemporaryDirectory(prefix=".arbol-promotion-", dir=installed.parent)))
            candidate = area / installed.name
            subprocess.run(["/usr/bin/ditto", folder / installed.name, candidate], check=True)
            # A rollback archive names its Build in the first bundle only; see verify_bundles.
            verify_native(candidate, expected, None if restore and index else build)
            staged.append((candidate, installed, area / "previous.app"))
        registry = stack.enter_context(tempfile.TemporaryDirectory(prefix=".promotion-", dir=target.parent))
        staged_record = Path(registry) / "record"
        if not restore:
            stage_record(staged_record, folder, record)
            archive_native(home, component, previous)
        previously_open: set[str] = set()
        close_failed = False
        if close_running:
            quit_script = staged[0][0].parent / "close-apps.swift"
            quit_script.write_text(CLOSE_APPS)
            result = subprocess.run(["/usr/bin/swift", quit_script, *places], stdout=subprocess.PIPE, text=True)
            previously_open.update(result.stdout.splitlines())
            close_failed = bool(result.returncode)
        login = places[0] / "Contents/Resources/install-login"
        try:
            if close_failed:
                raise ValueError(f"{title} could not close cleanly. Close it and retry promotion.")
            for candidate, installed, backup in staged:
                if installed.exists():
                    installed.rename(backup)
                candidate.rename(installed)
            launch_services = Path("/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister")
            for installed in places:
                subprocess.run([launch_services, "-f", installed], check=True)
            if component == APP:
                subprocess.run([login], check=True)
            if not restore:
                if 'installedAt' in record:
                    record['installedAt'] = now()
                    save_unlocked(str(staged_record), record)
                staged_record.rename(target)
        except BaseException:
            # Each bundle goes back on its own, whichever of its two moves had happened.
            for candidate, installed, backup in reversed(staged):
                if not candidate.exists() and installed.exists():
                    installed.rename(candidate)
                if backup.exists():
                    backup.rename(installed)
            if component == APP and login.is_file() and not close_failed:
                subprocess.run([login], check=False)
            reopen_native(home, component, previously_open, resident=False)
            raise
        return previously_open


def install_browser(home: Path, folder: Path, target: Path, record: Record, *, policy_repo: Path | None = None) -> None:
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
        repo = policy_repo if policy_repo is not None else Path(default_repository(BROWSER))
        archive_launcher(home)
        action = 'install-compatible' if policy_repo is not None and installed_browser_selection(home) else 'install'
        subprocess.run(["node", repo / "scripts/install-release.mjs", action, "--image", image,
                        "--signed-receipt", receipt], cwd=repo, check=True)
        selection = installed_browser_selection(home)
        if (selection is None or selection['build'] != record['build'] or
                selection['imageSha256'] != production['imageSha256']):
            raise ValueError('The Browser installer did not select the exact signed image.')
        if 'installedAt' in record:
            record['installedAt'] = now()
            save_unlocked(str(staged_record), record)
        staged_record.rename(target)


def promote(folder: Path, *, show_builder: bool = False, unit_tests: bool = False) -> Record:
    folder = folder.expanduser().absolute()
    home = Path.home()
    run = promotion_run(folder, home)
    with candidate_lease(run, run_component(run, home), home):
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
    from .stable_catalog import installed_number, refresh

    warnings: list[str] = []
    record, recipe, repo = check_candidate(folder, warnings=warnings)
    component, build = record["component"], record["build"]
    check_stable_install_paths(home, component)
    closed: set[str] | None = None
    try:
        with stable_lock(home, component) as registry:
            check_stable_driver_format(component, record.get("dataFormat"))
            failed_source = failed_source_warning(home, component, record["source"]["commit"])
            if failed_source is not None:
                warnings.append(failed_source)
            target = registry / build
            if target.exists():
                installed = load_json(str(target / "build.json"))
                if not (installed.get("promotedAt") and installed.get("source") == record["source"]):
                    raise ValueError("This stable Build number is already in use. Rebuild before promoting.")
                if unit_tests and "promotionUnitResults" not in installed:
                    raise ValueError("This Build is already installed. Request a separate unit-test run for it.")
                if (component == "arbol" and installed_number(home, component) == build
                        and exchange_runtime_entry(folder, record) != LEGACY_EXCHANGE_ENTRY):
                    retire_exchange_route(home, build)
            else:
                if unit_tests:
                    record["promotionUnitResults"] = run_units(folder, record, recipe, repo)
                    check_candidate(folder, warnings=[])  # The source findings are already reported.
                check_installed_compatibility(home, record)
                record["promotedAt"] = now()
                print(f"Installing stable Build {build}…", flush=True)
                if component in NATIVE_APPLICATIONS:
                    closed = install_app(home, folder, target, record)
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
        if closed is not None:
            reopen_native(home, component, closed, resident=True, show_builder=show_builder)
    print(f"Stable Build {build} installed.", flush=True)
    return {"component": component, "build": build, "status": "installed", "warnings": warnings}
