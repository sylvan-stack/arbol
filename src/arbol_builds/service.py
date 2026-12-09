"""Building, listing, withdrawing and pruning Builds, and writing the launchers (BLD-0)."""

import ast
import fcntl
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from threading import Event
from typing import Any

from arbol_installation.admission import Admission, AdmissionRefusal, runtime_folder
from arbol_installation.build_output import unseal_directories
from arbol_installation.paths import (
    build_payload_directory,
    build_registry,
    launcher_directory,
    prepare_installation,
)

from .config import Locations, check_stable_driver_format, default_repository, description, load_json, selected_checks
from .launcher import (
    BUILD_PATTERN,
    LONE_SURROGATE,
    TRUNKS,
    Record,
    backend_fits,
    code_name,
    default_record,
    deployment_failure,
    deployment_failures,
    executable_entry,
    installation_layout,
    numbered_folders,
    open_use_guard,
    plain,
    read_records,
    runnable,
    schema_compatibility,
    trunk,
)
from .mutation import make_dirs, with_mutation_lock
from .schema_state import SCHEMA_ERRORS, SchemaState, read_schema
from .trunk_launcher import chosen

PACKAGE = os.path.dirname(os.path.abspath(__file__))
# The shared Trunk launcher embeds the registry reader, the schema reader and the selector.
TRUNK_MODULES = ("launcher.py", "schema_state.py", "trunk_launcher.py")
LAUNCHER_MARK = "# arbol-builds launcher (BLD-0): written by arbol-builds, rewritten when it is installed again."
# The first statement of the launcher and of the tool: from here on a Ctrl-C ends the program quietly, as it would
# end the Build, and one that Python's start-up caught and printed is delivered again, so that it is not lost. A
# SIGINT the caller ignores stays ignored. _signal and sys are built in, so nothing is imported for them. A Ctrl-C
# while Python itself starts can still print "KeyboardInterrupt" (BLD-0, "Running a Build").
SIGINT_LINE = ("import _signal, sys; _signal.getsignal(_signal.SIGINT) is _signal.default_int_handler "
               "and _signal.signal(_signal.SIGINT, _signal.SIG_DFL); "
               "isinstance(getattr(sys, 'last_exc', None), KeyboardInterrupt) and _signal.raise_signal(_signal.SIGINT)")
# The kernel ends the interpreter path of a first line at a space or a "#".
SHEBANG_STOPS = " \t\n#"
SHEBANG_LIMIT = 500
STOP_SECONDS = 2.0
STABLE_BUILD = re.compile(r"[1-9a-f][0-9a-f]{0,15}\Z")


def now() -> str:
    """The time as JavaScript's toISOString gives it, which the records have always used."""
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def json_text(value: object, indent: int | None = None) -> bytes:
    """JSON as UTF-8. Text that is not valid Unicode is escaped, as JSON.stringify does."""
    if indent is None:
        dumped = json.dumps(plain(value), ensure_ascii=False, separators=(",", ":"))
    else:
        dumped = json.dumps(plain(value), ensure_ascii=False, indent=indent)
    return dumped.encode("utf-8", "backslashreplace")


def atomic_write(path: str, contents: bytes, mode: int = 0o600, *, durable: bool = False) -> None:
    temporary = f"{path}.{os.getpid()}.{uuid.uuid4()}.tmp"
    try:
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
        with os.fdopen(fd, "wb") as stream:
            stream.write(contents)
            if durable:
                stream.flush()
                os.fsync(stream.fileno())
        os.replace(temporary, path)
        if durable:
            parent = os.open(os.path.dirname(path), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(parent)
            finally:
                os.close(parent)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def save_unlocked(folder: str, record: Record) -> None:
    atomic_write(os.path.join(folder, "build.json"), json_text(record, indent=2) + b"\n")


def save_record(folder: str, record: Record) -> None:
    def change() -> None:
        # The builder owns the lifecycle fields. Lock/unlock owns this mark, including its absence (BLD-D20).
        try:
            current = load_json(os.path.join(folder, "build.json"))
        except FileNotFoundError:
            current = {}
        if isinstance(current, dict) and "lockedAt" in current:
            record["lockedAt"] = current["lockedAt"]
        else:
            record.pop("lockedAt", None)
        save_unlocked(folder, record)

    with_mutation_lock(os.path.dirname(folder), change)


def stable_high_water(path: str) -> int:
    """The highest stable Build number a component has reserved, kept across pruning."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return 0
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600):
            raise ValueError("Unsafe stable Build counter.")
        raw = stream.read(18)
    build = raw.decode("ascii").removesuffix("\n")
    if raw != (build + "\n").encode("ascii") or len(build) > 16 or not BUILD_PATTERN.fullmatch(build):
        raise ValueError("Damaged stable Build counter.")
    return int(build, 16)


def reserve_numbered_folder(root: str, high_water: int = 0, counter: str | None = None) -> tuple[str, str]:
    number = max(high_water, max((int(name, 16) for name in numbered_folders(root)), default=0)) + 1
    while True:
        build = format(number, "x")
        if counter is not None and len(build) > 16:
            raise ValueError("Stable Build numbering is exhausted.")
        folder = os.path.join(root, build)
        try:
            os.mkdir(folder, 0o700)
        except FileExistsError:
            number += 1
            continue
        if counter is not None:
            atomic_write(counter, (build + "\n").encode("ascii"), durable=True)
        return folder, build


def reserve(registry: str, component: str) -> tuple[str, str]:
    """Allocate the next numbered folder of a component in the requested registry."""
    if Path(registry).resolve() == build_registry().resolve():
        prepare_installation()
    root = os.path.join(registry, component)
    make_dirs(root, 0o700)
    return reserve_numbered_folder(root)


def release_number(value: object) -> bool:
    return isinstance(value, str) and STABLE_BUILD.fullmatch(value) is not None


def module_text(name: str, folder: Path = Path(PACKAGE)) -> str:
    """Inline a module, omitting imports supplied by the preceding launcher source."""
    source = (folder / name).read_text(encoding="utf-8")
    lines = source.split("\n")
    for node in reversed(ast.parse(source).body):
        if isinstance(node, ast.ImportFrom) and (node.level > 0 or node.module == "arbol_installation.paths"):
            del lines[node.lineno - 1:node.end_lineno]
    return "\n".join(lines)


def launcher_source(registry: str, component: str, python: str) -> bytes:
    """A launcher: the text of launcher.py, then the call that serves this component and registry. The launcher
    arbol-trunk also carries its schema reader and its selection code."""
    if component in ("arbol-root", "arbol-roots"):
        raise ValueError("The legacy Root entry point has been retired.")
    first = shebang(python)
    if component == TRUNKS:
        installation = Path(PACKAGE).parent / "arbol_installation"
        modules = {name: (installation / f"{name}.py").read_text(encoding="utf-8")
                   for name in ("paths", "admission", "exchange_release")}
        bootstrap = ("import sys, types\n"
                     "package = types.ModuleType('arbol_installation')\n"
                     "package.__path__ = []\n"
                     "sys.modules['arbol_installation'] = package\n"
                     f"for name, source in {modules!r}.items():\n"
                     "    module = types.ModuleType('arbol_installation.' + name)\n"
                     "    sys.modules[module.__name__] = module\n"
                     "    exec(compile(source, module.__name__, 'exec'), module.__dict__)\n")
        body = "\n".join(module_text(name) for name in TRUNK_MODULES)
        body = bootstrap + body
        call = f"sys.exit(launch_trunk({os.path.abspath(registry)!r}, sys.argv[1:]))"
    elif component == "arbol":
        body = "\n".join(module_text(name) for name in ("launcher.py", "schema_state.py"))
        body += "\ninstalled_schema = read_schema()"
        call = (f"sys.exit(launch({os.path.abspath(registry)!r}, {component!r}, sys.argv[1:], "
                "schema=installed_schema.pair, schema_error=SCHEMA_ERRORS.get(installed_schema.status)))")

    else:
        body = module_text("launcher.py")
        call = f"sys.exit(launch({os.path.abspath(registry)!r}, {component!r}, sys.argv[1:]))"
    paths = module_text("paths.py", Path(PACKAGE).parent / "arbol_installation")
    return f"{first}\n{LAUNCHER_MARK}\n{SIGINT_LINE}\n{paths}\n{body}\n{call}\n".encode("utf-8", "surrogateescape")


def shebang(python: str) -> str:
    """The first line that starts a program with this Python, or a refusal when the line cannot name it."""
    first = f"#!{python} -ISB"
    if (any(character.isspace() or character in SHEBANG_STOPS for character in python) or not os.path.isabs(python)
            or len(first.encode("utf-8", "surrogateescape")) > SHEBANG_LIMIT):
        raise ValueError(f"A program names its Python in its first line, which cannot hold {python}: "
                         "the path must be absolute and short, without a space or a '#'.")
    return first


def write_launcher(bin_folder: str, registry: str, component: str, python: str | None = None) -> None:
    """Write the launcher, started by the Python that runs this tool unless another is named."""
    source = launcher_source(registry, component, python or sys.executable)
    os.makedirs(bin_folder, exist_ok=True)
    atomic_write(os.path.join(bin_folder, component), source, 0o755)


class Stop:
    """Set by SIGINT or SIGTERM during a build: the running command's process group is stopped."""

    def __init__(self, *, check_group_exit: bool = False) -> None:
        self.workspace: Path | None = None
        self.lease: int | None = None
        self.requested = False
        self.group: int | None = None
        self.at = 0.0
        self.check_group_exit = check_group_exit
        self.groups_ended = True

    def request(self) -> None:
        if self.requested:
            return
        self.requested = True
        self.at = time.monotonic()
        if self.group is not None:
            signal_group(self.group, signal.SIGTERM)


def signal_group(group: int, number: signal.Signals) -> None:
    try:
        os.killpg(group, number)
    except (ProcessLookupError, PermissionError):
        pass  # the group is gone; macOS says EPERM while its last member waits to be reaped


def default_signals() -> None:
    """In the child: every signal at its default, as the earlier Node.js tool gave its commands."""
    for number in signal.valid_signals():
        if number in (signal.SIGKILL, signal.SIGSTOP):
            continue
        try:
            signal.signal(number, signal.SIG_DFL)
        except (OSError, ValueError):
            pass
    signal.pthread_sigmask(signal.SIG_SETMASK, set())


def command(text: str, repo: str, folder: str, number: str, log: int, stop: Stop) -> bool:
    """Run one build or check command in its own session, its output into the log."""
    # Text that is not valid Unicode reaches the shell and the log as U+FFFD, as with the Node.js tool.
    text = LONE_SURROGATE.sub("\ufffd", text)
    os.write(log, f"\n$ {text}\n".encode())
    if stop.requested:
        # Stopped before the command could start: logged as the Node.js tool logged it.
        os.write(log, b"Exit: SIGTERM (stopped by caller)\n")
        return False
    env = {**os.environ, "ARBOL_BUILD_DIR": folder, "ARBOL_BUILD_NUMBER": number}
    if stop.workspace is not None:
        env["BUILD_DIR"] = str(stop.workspace)
    try:
        child = subprocess.Popen(["/bin/sh", "-c", text], cwd=repo, env=env, stdin=subprocess.DEVNULL,
                                 stdout=log, stderr=log, start_new_session=True, preexec_fn=default_signals,
                                 pass_fds=(stop.lease,) if stop.lease is not None else ())
    except (OSError, ValueError) as error:
        os.write(log, f"Command could not start: {error}\n".encode("utf-8", "replace"))
        return False
    stop.group = child.pid
    if stop.requested:
        signal_group(child.pid, signal.SIGTERM)
    killed = False
    while True:
        try:
            code = child.wait(timeout=0.05)
            break
        except subprocess.TimeoutExpired:
            if stop.requested and not killed and time.monotonic() - stop.at > STOP_SECONDS:
                signal_group(child.pid, signal.SIGKILL)
                killed = True
    stop.group = None
    if stop.requested:
        signal_group(child.pid, signal.SIGKILL)
    if stop.check_group_exit:
        try:
            os.killpg(child.pid, 0)
        except ProcessLookupError:
            pass  # The command was reaped and no process group remains.
        except OSError:
            stop.groups_ended = False
        else:
            stop.groups_ended = False
    ended = str(code) if code >= 0 else signal.Signals(-code).name
    os.write(log, f"Exit: {ended}{' (stopped by caller)' if stop.requested else ''}\n".encode())
    return code == 0 and not stop.requested


def failed_source_warning(home: Path, component: str, commit: str) -> str | None:
    """Name the stable deployment that failed from this source commit and was rolled back."""
    failures = deployment_failures(str(build_registry(home)), component)
    for build, failure in failures.items():
        if failure["sourceCommit"] == commit:
            return f"{component} source {commit} failed stable deployment as Build {build}. {failure['reason']}"
    return None


def check_stable_source(home: Path, component: str, commit: str) -> None:
    warning = failed_source_warning(home, component, commit)
    if warning is not None:
        raise ValueError(f"{warning} Use a newer corrective commit.")


def build_component(component: str, paths: Locations, stop: Stop, *, additional_check: str | None = None,
                    package_only: bool = False, stable_candidate: bool = False) -> Record:
    if component in ("arbol-root", "arbol-roots"):
        raise ValueError("The legacy Root runtime cannot be built by this release.")
    repo = os.path.abspath(paths.repo or default_repository(component))
    config, version, source = description(repo, component)
    if stable_candidate:
        check_stable_driver_format(component, config.get("dataFormat"))
        failed_source = failed_source_warning(Path.home(), component, source["commit"])
        if failed_source is not None:
            print(f"Warning: {failed_source}", file=sys.stderr, flush=True)
    if component == "arbol" and not schema_compatibility(config.get("schemaCompatibility")):
        raise ValueError("Arbol must declare schemaCompatibility in arbol-build.json.")
    if package_only or stable_candidate:
        if additional_check is not None or (package_only and stable_candidate):
            raise ValueError("A package-only or stable candidate Build cannot select additional checks.")
        config = {**config, "packageOnly": True, "stableCandidate": stable_candidate,
                  "checks": [check for check in config["checks"] if "kind" not in check]}
    else:
        config = {**config, "checks": selected_checks(config, additional_check)}
    if stable_candidate:
        from .promotion import allocate_candidate
        folder, build = allocate_candidate(paths, component)
    else:
        folder, build = reserve(paths.registry, component)
    return build_allocated(component, paths, stop, repo, config, version, source, folder, build)


def build_allocated(component: str, paths: Locations, stop: Stop, repo: str, config: dict[str, Any],
                    version: str, source: dict[str, Any], folder: str, build: str) -> Record:
    record: Record = {"component": component, "build": build, "packageVersion": version, "status": "building",
                      "startedAt": now(), "source": source, "entry": config["entry"], "checks": []}
    if config.get("packageOnly") is True:
        record["packageOnly"] = True
    if config.get("stableCandidate") is True:
        record["stableCandidate"] = True
    if "promotionUnitTests" in config:
        record["promotionUnitTests"] = config["promotionUnitTests"]
    # Whole numbers, also when written 1.0, in the order of BuildRecord.
    if "contract" in config:
        record["contract"] = int(config["contract"])
    if "installationLayout" in config:
        record["installationLayout"] = installation_layout(config)
    if "schemaCompatibility" in config:
        record["schemaCompatibility"] = config["schemaCompatibility"]
    if "dataFormat" in config:
        record["dataFormat"] = int(config["dataFormat"])
    save_record(folder, record)
    log = os.open(os.path.join(folder, "build.log"), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    stage, name = "launcher", "launcher"
    try:
        # The Trunks share the one launcher arbol-trunk, which the build of any Trunk writes (RCT-0).
        write_launcher(paths.bin, paths.registry, TRUNKS if trunk(component) else component)
        stage = "build"
        for index, text in enumerate(config["build"], 1):
            name = f"build-{index}"
            if not command(text, repo, folder, build, log, stop):
                raise RuntimeError("Build stopped by the caller." if stop.requested
                                   else "Build command failed; see build.log.")
        stage, name = "entry", config["entry"]
        if executable_entry(folder, config["entry"]) is None:
            raise RuntimeError("The entry must be an executable file within the Build folder.")
        stage = "check"
        for check in config["checks"]:
            name = check["name"]
            passed = command(check["command"], repo, folder, build, log, stop)
            record["checks"].append({"name": name, "passed": passed})
            save_record(folder, record)
            if not passed:
                raise RuntimeError("Check stopped by the caller." if stop.requested else "Check failed; see build.log.")
        stage, name = "entry", config["entry"]
        if executable_entry(folder, config["entry"]) is None:
            raise RuntimeError("A check removed the Build entry.")
        if stop.requested:
            raise RuntimeError("Build stopped by the caller.")
        record["status"] = "working"
    except Exception as error:
        record["status"] = "failed"
        record["failure"] = {"stage": stage, "name": name, "message": str(error)}
        os.write(log, LONE_SURROGATE.sub("\ufffd", f"\nFAILED {stage} {name}: {error}\n").encode())
    finally:
        os.close(log)
        record["finishedAt"] = now()
        save_record(folder, record)
    return record


def folders(path: str) -> list[str]:
    try:
        with os.scandir(path) as entries:
            return [item.name for item in entries if item.is_dir(follow_symlinks=False)]
    except FileNotFoundError:
        return []


def components_in(registry: str) -> list[str]:
    """The components of the registry: its folders, and in builds/arbol-trunk/ the folder of each Trunk."""
    names: list[str] = []
    for name in folders(registry):
        if name != TRUNKS:
            names.append(name)
            continue
        names.extend(f"{TRUNKS}/{code}" for code in folders(os.path.join(registry, TRUNKS)) if code_name(code))
    # In the order of JavaScript's sort: by UTF-16 code units.
    return sorted(names, key=lambda name: name.encode("utf-16-be", "surrogatepass"))


def list_builds(registry: str, component: str | None = None) -> list[Record]:
    components = [component] if component else components_in(registry)
    listed: list[Record] = []
    schema = read_schema() if any(name == "arbol" or trunk(name) for name in components) else None
    for name in components:
        records = read_records(registry, name)
        if name == "arbol":
            selected = default_record(registry, [record for record in records
                                                 if backend_fits(record, schema.pair if schema else None)])
        elif name == "arbol-root":
            selected = None
        elif trunk(name):
            selected = chosen(registry, records, schema.pair if schema is not None else None)
        else:
            selected = default_record(registry, records)
        listed.extend({**build_details(registry, record),
                       "default": selected is not None and record["build"] == selected["build"]}
                      for record in records)
    return listed


def last_start(folder: str) -> str | None:
    """Read a regular last-start file, falling back to its modification time (BLD-0.24, BLD-D19)."""
    path = os.path.join(folder, "last-start")
    try:
        info = os.lstat(path)
    except OSError:
        return None
    if not stat.S_ISREG(info.st_mode):
        return None
    try:
        # A replacement with a pipe or symlink must neither block inventory nor read another file.
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode):
                return None
            raw = stream.read(26)
        value = raw.decode("ascii")
        parsed = datetime.strptime(value, "%Y-%m-%dT%H:%M:%S.%fZ\n")
        canonical = parsed.isoformat(timespec="milliseconds") + "Z"
        if raw == (canonical + "\n").encode("ascii"):
            return canonical
    except (OSError, ValueError):
        pass
    try:
        return datetime.fromtimestamp(info.st_mtime, UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    except (OverflowError, OSError, ValueError):
        return None


def build_details(registry: str, record: Record) -> Record:
    """Derived inventory fields never become part of build.json."""
    started = last_start(os.path.join(registry, record["component"], record["build"]))
    details = {**record, "installationLayout": installation_layout(record), "lastStart": started,
               "unusedSince": started or record.get("finishedAt") or record["startedAt"]}
    failure = deployment_failure(deployment_failures(registry, record["component"]), record)
    if failure is not None:
        details["deploymentFailure"] = failure
    return details


def show_build(registry: str, component: str, number: str | None = None) -> Record:
    if number is not None and BUILD_PATTERN.fullmatch(number) is None:
        raise ValueError("A build number is lower-case hexadecimal, without leading zero.")
    records = read_records(registry, component)
    if number is not None:
        found = next((record for record in records if record["build"] == number), None)
    elif component == "arbol" or trunk(component):
        schema = read_schema()
        if schema.pair is None:
            raise ValueError(SCHEMA_ERRORS[schema.status][1])
        found = (default_record(registry, [record for record in records if backend_fits(record, schema.pair)])
                 if component == "arbol" else chosen(registry, records, schema.pair))
    else:
        found = None if component == "arbol-root" else default_record(registry, records)
    if found is None:
        raise ValueError(f"No {'default' if number is None else number} Build of {component}.")
    return found


def withdraw_build(registry: str, component: str, number: str, reason: str) -> Record:
    def change() -> Record:
        record = show_build(registry, component, number)
        if record["status"] != "working" or not runnable(registry, record):
            raise ValueError("Only a working, unpruned Build can be withdrawn.")
        record["status"] = "withdrawn"
        record["withdrawn"] = {"at": now(), "reason": reason}
        save_unlocked(os.path.join(registry, component, number), record)
        return record

    return with_mutation_lock(os.path.join(registry, component), change)


def lock_build(registry: str, component: str, number: str, locked: bool) -> Record:
    """Idempotent lock/unlock of any known unpruned Build, serialized with every other record change."""
    def change() -> Record:
        record = show_build(registry, component, number)
        if record.get("prunedAt"):
            raise ValueError("A pruned Build cannot be locked or unlocked.")
        if locked and "lockedAt" not in record:
            record["lockedAt"] = now()
            save_unlocked(os.path.join(registry, component, number), record)
        elif not locked and "lockedAt" in record:
            del record["lockedAt"]
            save_unlocked(os.path.join(registry, component, number), record)
        return record

    return with_mutation_lock(os.path.join(registry, component), change)


def missing_only(function: Any, path: str, error: BaseException) -> None:
    if not isinstance(error, FileNotFoundError):
        raise error


def rollback_protections(registry: str, component: str, working: list[Record]) -> set[str]:
    if Path(registry).resolve() != build_registry().resolve() or not working:
        return set()
    from .stable_catalog import installed_number, read_catalog

    home = Path.home()
    current = installed_number(home, component)
    if current is None:
        return set()
    history = read_catalog(build_registry(home).parent)
    previous = {row["build"] for row in history["builds"] if row["component"] == component
                and int(row["build"], 16) < int(current, 16)}
    failures = deployment_failures(registry, component)
    restored = next((row["build"] for row in working if row["build"] in previous
                    and deployment_failure(failures, row) is None), None)
    return {current, restored} if restored is not None else {current}


def prune_protections(registry: str, component: str, working: list[Record],
                      *,
                      schema: SchemaState | None = None) -> set[str]:
    """Defaults and rollback targets, in addition to newest-n and Locks."""
    pinned = rollback_protections(registry, component, working)
    if component == "arbol" or trunk(component):
        schema = schema if schema is not None else read_schema()
        if schema.pair is None:
            raise ValueError(f"Cannot prune {component}. {SCHEMA_ERRORS[schema.status][1]}")
        selected = (default_record(registry, [record for record in working if backend_fits(record, schema.pair)])
                    if component == "arbol" else chosen(registry, working, schema.pair))
        return pinned | ({selected["build"]} if selected is not None else set())
    if component in ("arbol-root", "arbol-roots"):
        return {record["build"] for record in working}
    selected = default_record(registry, working)
    return pinned | ({selected["build"]} if selected is not None else set())



def remove_build_payload(registry: str, record: Record, eligible: Callable[[], bool] | None = None) -> str:
    """Called under the component reservation; active/unverifiable usage keeps every file and record."""
    try:
        descriptor = open_use_guard(registry, record["component"], record["build"], exclusive=True)
    except BlockingIOError:
        return "inUse"
    except OSError:
        return "unverifiable"
    runtime_descriptor = None
    try:
        if eligible is not None and not eligible():
            return "recent"
        # This snapshot releases its short control mutexes before deletion.
        # A new reference publisher must first acquire SH on our held EX inode.
        folder = os.path.join(registry, record["component"], record["build"])
        payload = build_payload_directory(registry, record["component"], record["build"])
        external = payload != Path(folder)
        if external and os.path.lexists(payload) and payload.resolve() != payload:
            return "unverifiable"
        if external and payload.is_dir():
            try:
                runtime_descriptor = os.open(payload / "use.lock", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                info = os.fstat(runtime_descriptor)
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
                    return "unverifiable"
                fcntl.flock(runtime_descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return "inUse"
            except OSError:
                return "unverifiable"
        record["prunedAt"] = now()
        save_unlocked(folder, record)
        if external and os.path.lexists(payload):
            unseal_directories(payload, payload.lstat(), Event())
            shutil.rmtree(payload, onexc=missing_only)
        for item in os.listdir(folder):
            if item in ("build.json", "build.log", "last-start"):
                continue
            path = os.path.join(folder, item)
            if os.path.isdir(path) and not os.path.islink(path):
                shutil.rmtree(path, onexc=missing_only)
            else:
                try:
                    os.unlink(path)
                except FileNotFoundError:
                    pass
        return "pruned"
    finally:
        if runtime_descriptor is not None:
            os.close(runtime_descriptor)
        os.close(descriptor)


def prune_builds(registry: str, component: str, keep: int, *, bin_dir: str | None = None) -> dict[str, Any]:
    try:
        with Admission(runtime_folder()).permit("normal"):
            return prune_admitted(registry, component, keep, bin_dir=bin_dir)
    except AdmissionRefusal:
        return {"component": component, "pruned": [], "maintenance": True}


def prune_admitted(registry: str, component: str, keep: int, *, bin_dir: str | None = None) -> dict[str, Any]:
    from .unused import shared_runtime, usage_snapshot

    dynamic = trunk(component) or shared_runtime(component)
    schema = read_schema() if dynamic or component == "arbol" else None
    paths = Locations(registry, bin_dir or str(launcher_directory()))

    def change() -> dict[str, Any]:
        working = [record for record in read_records(registry, component)
                   if record["status"] == "working" and not record.get("prunedAt")]
        protected = prune_protections(registry, component, working, schema=schema)
        usage = usage_snapshot(paths, schema) if dynamic and schema is not None else None
        if usage is not None and usage.unavailable:
            return {"component": component, "pruned": [], "runtimeUnavailable": True}
        pruned: list[str] = []
        retained: dict[str, list[str]] = {}
        for record in working[keep:]:
            if record.get("lockedAt") or record["build"] in protected:
                continue
            number = record["build"]
            if usage is not None and usage.retains(component, number):
                retained.setdefault("inUse", []).append(number)
                continue

            def still_unused(number: str = number) -> bool:
                return schema is None or not dynamic or not usage_snapshot(paths, schema).retains(component, number)

            outcome = remove_build_payload(registry, record, still_unused)
            if outcome == "pruned":
                pruned.append(record["build"])
            elif outcome in ("inUse", "unverifiable", "recent"):
                retained.setdefault("inUse" if outcome == "recent" else outcome, []).append(number)
        return {"component": component, "pruned": pruned, **retained}

    return with_mutation_lock(os.path.join(registry, component), change)


LAUNCHER_LIMIT = 1024 * 1024


def route_bytes(path: Path) -> tuple[bytes, int] | None:
    """Read one launcher in ~/.arbol/bin without following links or blocking."""
    parent = path.parent
    if not parent.is_absolute() or parent.resolve(strict=True) != parent:
        raise ValueError("The launcher directory must be a physical absolute path.")
    info = parent.lstat()
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o022:
        raise ValueError("Unsafe launcher directory.")
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    try:
        before = os.fstat(descriptor)
        if (not stat.S_ISREG(before.st_mode) or before.st_uid != os.getuid()
                or stat.S_IMODE(before.st_mode) & 0o022 or not before.st_mode & 0o111
                or before.st_size > LAUNCHER_LIMIT):
            raise ValueError("Unsafe launcher.")
        raw = bytearray()
        while len(raw) <= LAUNCHER_LIMIT:
            block = os.read(descriptor, min(65536, LAUNCHER_LIMIT + 1 - len(raw)))
            if not block:
                break
            raw.extend(block)
        after, named = os.fstat(descriptor), path.lstat()
        if (len(raw) != before.st_size or len(raw) > LAUNCHER_LIMIT
                or (before.st_dev, before.st_ino, before.st_mtime_ns, before.st_size) !=
                (after.st_dev, after.st_ino, after.st_mtime_ns, after.st_size)
                or (named.st_dev, named.st_ino) != (before.st_dev, before.st_ino)):
            raise ValueError("The launcher changed while reading.")
        return bytes(raw), stat.S_IMODE(before.st_mode)
    finally:
        os.close(descriptor)


def sync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def publish_route(path: Path, expected: tuple[bytes, int] | None,
                  desired: tuple[bytes, int] | None) -> None:
    """Compare exact before bytes; fsync atomic executable publication/removal."""
    if route_bytes(path) != expected:
        raise ValueError("The launcher changed during installation.")
    if desired is None:
        if expected is not None:
            path.unlink()
            sync_directory(path.parent)
        return
    raw, mode = desired
    if (len(raw) > LAUNCHER_LIMIT or mode & 0o022 or not mode & 0o111
            or mode & ~0o777):
        raise ValueError("Invalid staged launcher.")
    temporary = path.parent / ("." + path.name + "." + uuid.uuid4().hex)
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fchmod(stream.fileno(), mode)
            os.fsync(stream.fileno())
        if route_bytes(path) != expected:
            raise ValueError("The launcher changed before publication.")
        os.replace(temporary, path)
        sync_directory(path.parent)
    finally:
        temporary.unlink(missing_ok=True)
