"""Install arbol-builds and arbol-agents with their pinned Python, and rewrite component launchers.

    uv run --no-sync python scripts/install_builds.py [--bin-dir <folder>]

BLD-0, "Where the build tool and the launchers are", with BLD-D14 and BLD-D15, and ARC-5.12 to
ARC-5.14. The folder is `~/.arbol/bin` unless `--bin-dir` names another. Into the tool folder,
`~/.arbol/tools/arbol-builds` (`<folder>/.arbol-builds` for another folder), go the pinned
standalone CPython that every Build carries, unpacked once from the checked archive, and the
packages arbol_builds and arbol_agents, compiled. The programs arbol-builds and arbol-agents go
in the folder and start with that Python. Every launcher already in the folder, written by this
tool or by the earlier Node.js tool, is written again with the current launcher code, for the
same component and registry; so is arbol-trunk, the launcher every Trunk shares. Any other file
there is left as it is. `source.json` in the tool folder names the source commit the packages came
from, and whether their inputs had uncommitted changes; `driver-install first-deployment` reads it
(DRV-6.28). Nothing is written in `~/.local`, `~/Applications` or `~/Library/Application Support`;
the maintenance launch agent names only `~/.arbol` paths and logs to `~/.arbol/state/arbol-builds`.
"""

from __future__ import annotations

import ast
import fcntl
import json
import os
import plistlib
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import tomllib
import uuid
from pathlib import Path
from types import FrameType

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_support import ROOT, archive, pin, target  # noqa: E402

sys.path.insert(0, str(ROOT / "src"))
from arbol_builds.cli import options  # noqa: E402
from arbol_builds.config import locations  # noqa: E402
from arbol_builds.driver_admission import COMPONENTS, installed_cohort, recorded_members  # noqa: E402
from arbol_builds.launcher import ROOT_COMPONENTS, TRUNKS, json_line, write_all  # noqa: E402
from arbol_builds.service import (  # noqa: E402
    LAUNCHER_MARK,
    SIGINT_LINE,
    _keep_driver_gate,
    atomic_write,
    driver_gate_identity,
    shebang,
    write_launcher,
)
from arbol_installation.paths import (  # noqa: E402
    BUILDS_TOOL,
    build_registry,
    builds_tool_for,
    launcher_directory,
    prepare_installation,
    prepare_private,
    tool_state,
)

USAGE = "Usage: uv run --no-sync python scripts/install_builds.py [--bin-dir <folder>]"
NODE_LAUNCH = re.compile(r'launch\(("(?:[^"\\\n]|\\.)*"), ("(?:[^"\\\n]|\\.)*"), process\.argv\.slice\(2\)\);')
NODE_FILES = ("cli.js", "config.js", "records.js", "service.js", "mutation.js", "package.json")
PACKAGES = ("arbol_installation", "arbol_builds", "arbol_agents")
LAUNCHER_LIMIT = 1024 * 1024
# A temporary file of service.atomic_write: <name>.<pid>.<uuid>.tmp.
TEMPORARY = re.compile(r"(?P<name>[a-z][a-z0-9]*(?:-[a-z0-9]+)*)\.(?P<pid>[0-9]+)\.[0-9a-f-]{36}\.tmp")


def probe(python: Path) -> str:
    """The version the interpreter reports, or nothing when it is missing or does not start."""
    try:
        result = subprocess.run([str(python), "-I", "-B", "-c", "import platform; print(platform.python_version())"],
                                capture_output=True, text=True, check=False)
    except OSError:
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


def run_group(arguments: list[str]) -> None:
    """Run a command in a process group of its own; when this install stops, the whole group is ended."""
    child = subprocess.Popen(arguments, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                             start_new_session=True)
    try:
        _, errors = child.communicate()
    except BaseException:
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        child.wait()
        raise
    if child.returncode != 0:
        raise ValueError(f"{arguments[0]} failed: {errors.decode('utf-8', 'replace').strip()}")


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


def runtime_folder(library: Path) -> Path:
    """Where the pinned Python goes: a folder named after its version and archive digest."""
    pinned = pin()
    return library / "runtime" / f"{pinned['version']}-{pinned['distributions'][target()]['sha256'][:12]}"


def runtime(library: Path) -> Path:
    """The pinned Python, unpacked once and reused by later installs."""
    pinned = pin()
    distribution = pinned["distributions"][target()]
    folder = runtime_folder(library)
    python = folder / "python/bin/python3.14"
    if probe(python) != pinned["version"]:
        compressed = archive(distribution)
        unpacking = library / "runtime" / f".unpacking-{uuid.uuid4()}"
        unpacking.mkdir(parents=True)
        try:
            with tarfile.open(compressed, "r:gz") as bundle:
                bundle.extractall(unpacking, filter="data")
            if probe(unpacking / "python/bin/python3.14") != pinned["version"]:
                raise ValueError("The unpacked interpreter does not report the pinned Python version.")
            if folder.exists():
                shutil.rmtree(folder)
            unpacking.rename(folder)
        finally:
            shutil.rmtree(unpacking, ignore_errors=True)
    # Bytecode is made here once, so that the tool and the launchers, started with -B, compile nothing.
    run_group([str(python), "-I", "-m", "compileall", "-q", "-j", "0", str(folder / "python/lib/python3.14")])
    return python


SOURCE = "source.json"
# The inputs the installed packages and schema reader are made from.
SOURCE_INPUTS = ("src", "database", "pyproject.toml", "uv.lock")


def installed_source() -> dict[str, object] | None:
    """The checkout's commit, and whether the installed inputs differ from it; nothing outside git."""
    def git(*args: str) -> str | None:
        result = subprocess.run(["git", *args], cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True,
                                text=True, check=False, timeout=30)
        return result.stdout.strip() if result.returncode == 0 else None

    commit = git("rev-parse", "HEAD")
    changes = git("status", "--porcelain", "--", *SOURCE_INPUTS)
    if commit is None or changes is None or not re.fullmatch(r"[0-9a-f]{40}", commit):
        return None
    return {"version": 1, "commit": commit, "uncommittedChanges": changes != ""}


def install_package(library: Path, python: Path, name: str) -> None:
    staging = library / f".{name}-{uuid.uuid4()}"
    shutil.copytree(ROOT / "src" / name, staging, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    package = library / name
    previous = library / f".{name}-previous-{uuid.uuid4()}"
    try:
        run_group([str(python), "-I", "-m", "compileall", "-q", str(staging)])
        if package.exists():
            package.rename(previous)
        staging.rename(package)
        shutil.rmtree(previous, ignore_errors=True)
    finally:
        if not package.exists() and previous.exists():
            previous.rename(package)  # stopped between the two renames: the earlier package stays in use
        shutil.rmtree(staging, ignore_errors=True)


def install_schema_reader(library: Path, python: Path) -> None:
    """Stage the canonical status reader and the migration prefix for this release."""
    source = ROOT / "database"
    manifest = tomllib.loads((source / "migrations.toml").read_text(encoding="utf-8"))
    staging = library / f".schema-{uuid.uuid4()}"
    destination = library / "schema"
    previous = library / f".schema-previous-{uuid.uuid4()}"
    staging.mkdir(mode=0o700)
    try:
        for name in ("migrate_schema.py", "database_server.py", "migrations.toml",
                     *(migration["file"] for migration in manifest["migrations"])):
            if not isinstance(name, str) or Path(name).name != name or name in ("", ".", ".."):
                raise ValueError("Each migration input must be a file in the database directory.")
            shutil.copy2(source / name, staging / name)
        requirements = staging / "requirements.txt"
        with requirements.open("w", encoding="utf-8") as stream:
            subprocess.run(["uv", "export", "--locked", "--no-dev", "--no-emit-project",
                            "--format", "requirements-txt"],
                           cwd=ROOT, stdin=subprocess.DEVNULL, stdout=stream, check=True, timeout=30)
        subprocess.run(["uv", "pip", "install", "--python", str(python), "--target", str(staging),
                        "--require-hashes", "--no-deps", "--only-binary", ":all:", "-r", str(requirements)],
                       cwd=ROOT, stdin=subprocess.DEVNULL, check=True, timeout=120)
        run_group([str(python), "-I", "-m", "compileall", "-q", str(staging)])
        if destination.exists():
            destination.rename(previous)
        staging.rename(destination)
        shutil.rmtree(previous, ignore_errors=True)
    finally:
        if not destination.exists() and previous.exists():
            previous.rename(destination)
        shutil.rmtree(staging, ignore_errors=True)


def served(path: Path) -> tuple[str, str] | None:
    """The registry and component of a launcher written by this tool or by the earlier Node.js tool."""
    gated = driver_gate_identity(path)
    if gated is not None:
        return gated
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > LAUNCHER_LIMIT:
            return None
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    last = text.rstrip("\n").rsplit("\n", 1)[-1]
    registry: object = None
    component: object = None
    try:
        if text.startswith("#!/usr/bin/env node\n") and "\nfunction launch(" in text:
            match = NODE_LAUNCH.fullmatch(last)
            if match is None:
                return None
            registry, component = json.loads(match[1]), json.loads(match[2])
        elif text.startswith("#!") and text.split("\n", 2)[1:2] == [LAUNCHER_MARK]:
            call = ast.parse(last, mode="eval").body
            if not isinstance(call, ast.Call) or len(call.args) != 1 or not isinstance(call.args[0], ast.Call):
                return None
            # Plain, Root-bound and shared Trunk launchers retain the registry they serve.
            inner = call.args[0]
            name = inner.func.id if isinstance(inner.func, ast.Name) else None
            if name in ("launch", "launch_root") and len(inner.args) == 3:
                registry, component = (ast.literal_eval(node) for node in inner.args[:2])
                if name == "launch_root" and component not in ROOT_COMPONENTS:
                    return None
            elif name == "launch_trunk" and len(inner.args) == 2:
                registry, component = ast.literal_eval(inner.args[0]), TRUNKS
            else:
                return None
        else:
            return None
    except Exception:  # anything that does not parse as a launcher's last line is not a launcher
        return None
    if component != path.name or not isinstance(registry, str) or not os.path.isabs(registry):
        return None
    return registry, path.name


def preflight_launchers(folder: Path) -> None:
    if not folder.exists():
        return
    for path in sorted(folder.iterdir()):
        found = served(path)
        if found is not None:
            # Legacy Driver scripts tied to an existing gate/control cannot be
            # silently refreshed into a bypass either. No authority is created.
            _keep_driver_gate(str(folder), found[0], found[1])


def tool_library(folder: Path) -> Path:
    """Where the tool and its runtime go: ~/.arbol/tools/arbol-builds for the installed launcher folder, or a
    hidden folder beside the launchers of an isolated one."""
    return builds_tool_for(folder)


def write_programs(folder: Path, library: Path, first: str) -> tuple[Path, Path]:
    """The arbol-builds and arbol-agents programs, started by the tool's Python with its packages."""
    program = folder / "arbol-builds"
    agents_program = folder / "arbol-agents"
    for path, module in ((program, "arbol_builds"), (agents_program, "arbol_agents")):
        launch = f"from {module}.cli import entry\nentry()\n"
        if module == "arbol_agents":
            # A hook can arrive while the package is between renames during a reinstall.
            launch = ("try:\n    from arbol_agents.cli import entry\n"
                      "except Exception:\n    pass\nelse:\n    entry()\n")
        atomic_write(str(path), (f"{first}\n{SIGINT_LINE}\nsys.path.insert(0, {str(library)!r})\n"
                                 f"{launch}").encode(), 0o755)
        os.chmod(path, 0o755)
    return program, agents_program


def install_maintenance(folder: Path) -> None:
    home = Path.home()
    launcher = folder / "arbol-builds"
    if sys.platform != "darwin" or folder != launcher_directory(home) or not launcher.is_file():
        return
    label = "com.sylvan-stack.arbol-builds"
    domain = f"gui/{os.getuid()}"
    launchctl = "/bin/launchctl"
    agents = home / "Library/LaunchAgents"
    agents.mkdir(parents=True, exist_ok=True)
    plist = agents / f"{label}.plist"
    log = prepare_private(tool_state(BUILDS_TOOL, home), home) / "maintenance.log"
    data = plistlib.dumps({
        "Label": label, "ProgramArguments": [str(launcher), "maintenance"],
        "StartInterval": 300, "StandardOutPath": str(log), "StandardErrorPath": str(log),
    })
    changed = not plist.is_file() or plist.read_bytes() != data
    loaded = subprocess.run([launchctl, "print", f"{domain}/{label}"], stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, check=False).returncode == 0
    if changed:
        atomic_write(str(plist), data, 0o600)
        if loaded:
            subprocess.run([launchctl, "bootout", f"{domain}/{label}"], check=True)
    if changed or not loaded:
        subprocess.run([launchctl, "bootstrap", domain, plist], check=True)


def install(args: list[str]) -> dict[str, object]:
    words, values = options(args, ["--bin-dir"])
    if words:
        raise ValueError(USAGE)
    folder = Path(os.path.abspath(values.get("--bin-dir", locations().bin)))
    # The installed cohort may hold a Driver that this tool's list no longer names, until the provider replacement
    # retires it (DRV-6.30). Its gates are verified and kept with the names its installation record carries.
    members = recorded_members(build_registry()) if folder == launcher_directory() else COMPONENTS
    with installed_cohort(members):
        return _install(folder)


def _install(folder: Path) -> dict[str, object]:
    library = tool_library(folder)
    interpreter = runtime_folder(library) / "python/bin/python3.14"
    try:
        # Checked before anything changes: the tool and the launchers must be able to name this Python.
        first = shebang(str(interpreter))
    except ValueError:
        raise ValueError(f"arbol-builds cannot be installed in {folder}: the programs it writes name their Python "
                         "in their first line, which cannot hold a space or a '#', nor a long path.") from None
    # Recognize and verify every existing gated Driver before runtime/library,
    # package/tool writes or cleanup. Marked malformed routes refuse here.
    preflight_launchers(folder)
    if folder == launcher_directory():
        prepare_installation()
        prepare_private(folder)
    library.mkdir(parents=True, exist_ok=True)
    with open(library / ".install.lock", "w") as lock:
        # One install at a time; leftovers of an install that was stopped are removed first.
        fcntl.flock(lock, fcntl.LOCK_EX)
        preflight_launchers(folder)
        for leftover in [*library.glob("runtime/.unpacking-*"),
                         *(path for name in PACKAGES for path in library.glob(f".{name}-*"))]:
            shutil.rmtree(leftover, ignore_errors=True)
        for leftover in folder.glob("*.tmp"):
            # The program's, and a launcher's whose writer has ended; a build that runs now keeps its own.
            temporary = TEMPORARY.fullmatch(leftover.name)
            if temporary and not leftover.is_symlink() and (temporary["name"] in ("arbol-builds", "arbol-roots", "arbol-agents")
                                                            or not alive(int(temporary["pid"]))):
                leftover.unlink(missing_ok=True)
        python = runtime(library)
        source = installed_source()
        # No record outlives the packages it describes: a stopped install leaves none.
        (library / SOURCE).unlink(missing_ok=True)
        install_schema_reader(library, python)
        for name in PACKAGES:
            install_package(library, python, name)
        if source is not None:
            atomic_write(str(library / SOURCE), (json.dumps(source, sort_keys=True) + "\n").encode(), 0o644)
        program, agents_program = write_programs(folder, library, first)
        launchers: list[str] = []
        for path in sorted(folder.iterdir()):
            found = served(path)
            if found is not None and found[1] not in ("arbol-root", "arbol-roots"):
                write_launcher(str(folder), found[0], found[1], str(python))
                launchers.append(found[1])
        # The earlier Node.js tool goes last, once its replacement and every launcher are in place.
        for name in NODE_FILES:
            (library / name).unlink(missing_ok=True)
    install_maintenance(folder)
    return {"bin": str(folder), "program": str(program),
            "agentsProgram": str(agents_program), "python": str(python), "launchers": launchers}


def stopped(number: int, frame: FrameType | None) -> None:
    raise SystemExit(128 + number)  # so that the cleanup of an unfinished step runs


def main() -> int:
    for number in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, stopped)
    try:
        write_all(1, json_line(install(sys.argv[1:])))
        return 0
    except Exception as error:
        write_all(1, json_line({"error": {"code": "install_failed", "message": str(error)}}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
