"""Record failed deployments and restore a previously installed Build."""

import fcntl
import json
import os
import signal
import socket
import stat
import struct
import subprocess
import sys
import time
from collections.abc import Iterable, Iterator
from contextlib import ExitStack, suppress
from pathlib import Path

from arbol_installation.paths import (
    browser_launcher,
    build_payload_directory,
    build_registry,
    installation_root,
    launcher_directory,
)

from .browser_rollback import browser_route, recover_browser_rollback, restore_browser, signed_launcher
from .candidates import DIRECTORY, candidate_lease
from .config import NATIVE_APPLICATIONS, load_json, native_bundles
from .driver_process import matches, process_identity
from .launcher import BUILD_PATTERN, Record, deployment_failure, deployment_failures, executable_entry, layout_fits
from .promotion import (
    BROWSER,
    LEGACY_EXCHANGE_ENTRY,
    LEGACY_EXCHANGE_ROUTE,
    check_installed_compatibility,
    exchange_runtime_entry,
    install_app,
    native_archive,
    publish_exchange_route,
    reopen_native,
    stable_lock,
    tool_launcher,
    verify_bundles,
)
from .schema_state import read_schema
from .service import (
    atomic_write,
    browser_release_receipt,
    browser_support,
    driver_gate_identity,
    driver_route_bytes,
    now,
    publish_driver_route,
    show_build,
)
from .stable_catalog import installed_number, read_catalog, refresh
from .trunk_launcher import fits


def stable_record(home: Path, component: str, build: str) -> Record:
    if component == BROWSER:
        receipt = browser_release_receipt(home, build)
        return {"build": build, "source": {"commit": receipt["source"]}, "status": "working"}
    return show_build(str(build_registry(home)), component, build)


type Route = tuple[bytes, int]


def tool_changes(home: Path, record: Record, from_build: str,
                 guards: ExitStack) -> Iterator[tuple[Path, Route | None, Route | None]]:
    component, number = record["component"], record["build"]
    check_installed_compatibility(home, record)
    if component.startswith("arbol-trunk/") and not fits(record, read_schema().pair):
        raise ValueError(f"The previous {component} Build is incompatible with the installed schema.")
    registry = build_registry(home)
    payload = build_payload_directory(registry, component, number)
    if payload.resolve(strict=True) != payload:
        raise ValueError("The previous stable payload must be a physical directory.")
    fd = os.open(payload / "use.lock", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    lease = guards.enter_context(os.fdopen(fd, "rb"))
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
        raise ValueError("The previous stable payload lease is invalid.")
    fcntl.flock(lease, fcntl.LOCK_SH | fcntl.LOCK_NB)
    receipt = load_json(str(payload / "build.json"))
    if any(receipt.get(key) != record.get(key) for key in ("component", "build", "entry", "source")):
        raise ValueError("The previous stable payload differs from its Build record.")
    entries = {component.replace("/", "-"): record["entry"]}
    previous = build_payload_directory(registry, component, from_build)
    for name, entry in entries.items():
        route = launcher_directory(home) / name
        before = driver_route_bytes(route)
        marker = f"# stable-payload {previous}".encode()
        if before is None or executable_entry(str(payload), entry) is None:
            raise ValueError(f"Cannot verify both stable routes for {name}.")
        after = (tool_launcher(home, payload, name, entry, record), before[1])
        if before == after:
            continue
        if marker not in before[0].splitlines()[:3]:
            raise ValueError(f"Cannot verify the installed stable route for {name}.")
        yield route, before, after
    if component == "arbol":
        name = LEGACY_EXCHANGE_ROUTE
        route = launcher_directory(home) / name
        exchange_before = driver_route_bytes(route)
        old_record = load_json(str(previous / "build.json"))
        if (old_record["component"] != "arbol" or old_record["build"] != from_build
                or not old_record.get("promotedAt")):
            raise ValueError("Cannot verify the selected Backend payload.")
        if exchange_runtime_entry(previous, old_record) == LEGACY_EXCHANGE_ENTRY:
            expected = tool_launcher(home, previous, name, LEGACY_EXCHANGE_ENTRY, old_record)
            if exchange_before is None or exchange_before[0] != expected:
                raise ValueError("Cannot verify the selected Exchange launcher.")
        elif exchange_before is not None:
            raise ValueError("The selected Backend has an unexpected separate Exchange launcher.")
        exchange_after = None
        if exchange_runtime_entry(payload, record) == LEGACY_EXCHANGE_ENTRY:
            mode = exchange_before[1] if exchange_before is not None else 0o755
            exchange_after = (tool_launcher(home, payload, name, LEGACY_EXCHANGE_ENTRY, record), mode)
        yield route, exchange_before, exchange_after


def replace_routes(home: Path, changes: Iterable[tuple[Path, Route | None, Route | None]]) -> None:
    def publish(route: Path, before: Route | None, after: Route | None) -> None:
        if route.name == LEGACY_EXCHANGE_ROUTE:
            publish_exchange_route(home, before, after)
        else:
            publish_driver_route(route, before, after)

    completed = []
    try:
        for route, before, after in changes:
            publish(route, before, after)
            completed.append((route, before, after))
    except BaseException:
        for route, before, after in reversed(completed):
            publish(route, after, before)
        raise


def native_restore_folder(home: Path, component: str, record: Record, guards: ExitStack) -> Path:
    """The folder that still holds every bundle of an earlier stable Build (BLD-0.34)."""
    build: str = record["build"]
    names = [path.name for path in native_bundles(home, component)]
    archive = native_archive(home, component, build)
    if all((archive / name).is_dir() for name in names):
        verify_bundles(archive, component, build, exact=False)
        return archive
    root = home / "Builds" / DIRECTORY / component
    for run in root.glob("candidate-*"):
        candidate = run / "registry" / component / build
        if not all((candidate / name).is_dir() for name in names):
            continue
        with ExitStack() as verification:
            verification.enter_context(candidate_lease(run, component, home))
            receipt = load_json(str(candidate / "build.json"))
            fields = ("component", "build", "source", "entry", "finishedAt")
            if any(receipt.get(field) != record.get(field) for field in fields):
                continue
            verify_bundles(candidate, component, build)
            guards.enter_context(verification.pop_all())
            return candidate
    raise ValueError(f"The signed rollback bundle for Build {build} is unavailable.")


def restart_backend(home: Path, failed_build: str, restored_build: str) -> None:
    endpoint = installation_root(home) / "runtime/backend.sock"
    try:
        info = endpoint.lstat()
    except FileNotFoundError:
        return
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600:
        raise ValueError("Cannot verify the running backend socket.")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(3)
        try:
            connection.connect(str(endpoint))
        except (ConnectionRefusedError, FileNotFoundError):
            return
        with connection.makefile("rb") as stream:
            hello = json.loads(stream.readline(65536))
        if hello.get("type") != "hello" or not isinstance(hello.get("build"), str):
            raise ValueError("Cannot verify the running backend identity.")
        if hello["build"] != failed_build:
            if hello["build"] != restored_build:
                raise ValueError(f"Another backend Build {hello['build']} is still running.")
            return
        # On macOS LOCAL_PEERPID identifies the process owning this local socket.
        if sys.platform != "darwin":
            raise ValueError("Restart the running backend to complete this rollback.")
        pid = struct.unpack("i", connection.getsockopt(0, 2, struct.calcsize("i")))[0]
        if pid <= 1 or pid == os.getpid():
            raise ValueError("Cannot verify the running backend process.")
        identity = process_identity(pid)
        if not matches(identity):
            raise ValueError("The running backend changed during rollback.")
        with suppress(ProcessLookupError):
            os.kill(pid, signal.SIGTERM)
    deadline = time.monotonic() + 15
    while matches(identity) and time.monotonic() < deadline:
        time.sleep(0.1)
    if matches(identity):
        raise ValueError("The previous backend process is still shutting down. Retry rollback.")
    tool = launcher_directory(home) / "arbol"
    result = subprocess.check_output([tool, "backend", "acquire"], timeout=20)
    if json.loads(result).get("build") != restored_build:
        raise ValueError("The restored backend did not confirm its Build number.")


def rollback(component: str, build: str, reason: str, *, to: str | None = None,
             already_restored: bool = False) -> Record:
    if not BUILD_PATTERN.fullmatch(build) or (to is not None and not BUILD_PATTERN.fullmatch(to)):
        raise ValueError("Use a lower-case hexadecimal Build number without a leading zero.")
    home = Path.home()
    closed: set[str] | None = None
    try:
        with stable_lock(home, component) as registry, ExitStack() as guards:
            catalog = read_catalog(build_registry(home).parent)
            former = {row["build"] for row in catalog["builds"] if row["component"] == component}
            if build not in former:
                raise ValueError(f"{component} Build {build} has no stable installation history.")
            failures = deployment_failures(str(build_registry(home)), component)
            known = failures.get(build)
            if component == BROWSER and known:
                recover_browser_rollback(home, build, known["restoredBuild"])
            current = installed_number(home, component)
            if current is None and component.endswith("-driver"):
                route = launcher_directory(home) / component
                if driver_gate_identity(route) is not None:
                    raise ValueError("A registered Driver rollback requires its guarded state deployment.")
            target = to or (known["restoredBuild"] if known else None)
            if already_restored:
                if target is None or current != target:
                    raise ValueError("Pass the currently installed previous Build with --to and --already-restored.")
            elif current != build and not (known and target == current == known["restoredBuild"]):
                raise ValueError(f"Expected {component} Build {build}; its stable selection is {current or 'missing'}.")

            failed = stable_record(home, component, build)
            commit = failed["source"]["commit"]
            if not isinstance(commit, str) or len(commit) != 40 or any(char not in "0123456789abcdef" for char in commit):
                raise ValueError("The failed Build has no verified source commit.")

            def eligible(number: str) -> Record | None:
                record = stable_record(home, component, number)
                if (record["status"] != "working" or record.get("prunedAt") or record["source"]["commit"] == commit
                        or deployment_failure(failures, record) is not None
                        or (component != BROWSER and not layout_fits(record))):
                    return None
                return record

            older = sorted((number for number in former if int(number, 16) < int(build, 16)),
                           key=lambda number: int(number, 16), reverse=True)
            if target is None:
                restored = next((record for number in older if (record := eligible(number)) is not None), None)
            else:
                restored = eligible(target) if target in older else None
            if restored is None:
                raise ValueError(f"No eligible previous stable Build of {component} is available.")
            target = restored["build"]
            if known and (target != known["restoredBuild"] or commit != known["sourceCommit"]):
                raise ValueError("The recorded rollback names a different source or previous Build.")

            changes = []
            browser_restore = None
            if current == build:
                if component == BROWSER:
                    transaction = browser_route(home, build, target, guards)
                    launcher = browser_launcher(home)
                    if installed_number(home, component) != build:
                        raise ValueError("The installed Browser release changed during rollback.")
                    previous = browser_support(home) / "rollback-launchers" / target
                    if not previous.is_file():
                        raise ValueError(f"The signed Browser rollback launcher for Build {target} is unavailable.")
                    original = signed_launcher(launcher, transaction["before"]["launcherSha256"])
                    replacement = signed_launcher(previous, transaction["after"]["launcherSha256"])
                    browser_restore = (transaction, original, replacement)
                elif component in NATIVE_APPLICATIONS:
                    archive = native_restore_folder(home, component, restored, guards)
                else:
                    changes = list(tool_changes(home, restored, build, guards))

            failure = known or {"status": "failed", "sourceCommit": commit, "reason": reason,
                                "failedAt": now(), "restoredBuild": target}
            if known is None:
                failures[build] = failure
                document = {"schemaVersion": 1, "builds": failures}
                atomic_write(str(registry / ".failed-deployments.json"),
                             (json.dumps(document, ensure_ascii=False, indent=2) + "\n").encode(), durable=True)
            try:
                if current == build and component in NATIVE_APPLICATIONS:
                    closed = install_app(home, archive, registry / target, restored, restore=True)
                elif browser_restore is not None:
                    restore_browser(home, *browser_restore)
                elif changes:
                    replace_routes(home, changes)
            except Exception:
                with suppress(OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
                    refresh(home)
                raise
            refresh(home)
            if component == "arbol":
                restart_backend(home, build, target)
    finally:
        if closed is not None:
            reopen_native(home, component, closed, resident=True)
    return {"component": component, "failedBuild": build, "stableBuild": target, "deploymentFailure": failure}
