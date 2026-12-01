"""Move Arbol's installed registry, Builds and tool once from the retired places into ~/.arbol.

    uv run --no-sync python scripts/relocate_installation.py check|apply

ARC-5.12 and ARC-5.16, run once by the relocation delivery (ARC-5.15). It moves, by renames on the
internal volume:

    ~/Builds/registries/arbol                       -> ~/.arbol/builds/arbol
    ~/Builds/registries/stable-builds.json          -> ~/.arbol/builds/stable-builds.json
    ~/.local/lib/sylvan-stack/arbol/stable          -> ~/.arbol/builds/arbol-stable
    ~/.local/lib/sylvan-stack/arbol/rollback-apps   -> ~/.arbol/builds/arbol-rollback-apps
    ~/.local/lib/sylvan-stack/arbol/bin/.arbol-builds -> ~/.arbol/tools/arbol-builds

and then writes the arbol-builds and arbol-agents programs and every launcher of
~/Applications/Arbol/bin, except the Driver gates, into ~/.arbol/bin with the new paths. The
Driver gate launchers stay where they are: `arbol-builds driver-install first-deployment` writes
the new ones into ~/.arbol/bin. Mycel's registry, the Browser, the apps and the launch agents are
moved by their own steps of the delivery; the old folders are archived, not removed, here.

`apply` runs its own maintenance window (ARC-5.17). With the backend and the apps stopped, it
closes admission and freezes the installation through the backend's drain operations (no open
Exchange, no writer connection, ARC-4.4), reads the database schema, makes the moves under the
exclusive admission lease, verifies them through `arbol-builds list` and `arbol-builds show arbol`
from ~/.arbol/bin, and reopens admission on the unchanged release. The reopen checks that release
against its release record in the Mercury archive and the schema against the one read before the
moves. `apply` resumes after an interruption: it takes up the open maintenance session, and a move
whose source is gone and whose destination exists is done. A failure leaves admission closed, and
running `apply` again continues from there.

`check` changes nothing and says what `apply` would do: the admission phase, the release record it
would reopen on, the moves and the launchers. Both refuse unless the admission locks can be held
exclusively, the arbol-builds maintenance agent is not loaded, no installed Build is in use, every
move stays on one volume and the recorded release has a verified record on Mercury.
"""

from __future__ import annotations

import asyncio
import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace
from importlib import import_module
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "database"))
from install_builds import served, tool_library, write_programs  # noqa: E402

from arbol_backend.exchange_context import Context  # noqa: E402
from arbol_backend.exchange_drain import begin_maintenance, freeze, inspect_database, reopen  # noqa: E402
from arbol_backend.model import identity  # noqa: E402
from arbol_builds.launcher import DRIVER_LAUNCHER_MARK, json_line, write_all  # noqa: E402
from arbol_builds.service import atomic_write, shebang, write_launcher  # noqa: E402
from arbol_installation.admission import (  # noqa: E402
    State,
    directory,
    exclusive_layout_lease,
    read_state,
    runtime_folder,
)
from arbol_installation.paths import (  # noqa: E402
    BUILDS_TOOL,
    build_registry,
    builds_directory,
    launcher_directory,
    legacy_launchers,
    legacy_library,
    legacy_registries,
    native_rollback_archive,
    prepare_private,
    stable_payloads,
    tool_directory,
)

USAGE = "Usage: uv run --no-sync python scripts/relocate_installation.py check|apply"
AGENT = "com.sylvan-stack.arbol-builds"
LAUNCHCTL = "/bin/launchctl"
LAUNCHER_LIMIT = 1024 * 1024
# Written by write_programs, never copied: the old ones only pass through to the old tool.
PROGRAMS = ("arbol-builds", "arbol-agents")
RETIRED = (b"/.local/", b"/Applications/", b"/Builds/registries")
# The recovery tools in database/ load by module name, as the qualification tools load them.
ARCHIVE: Any = import_module("archive_volume")
RECOVERY: Any = import_module("recovery_release")
BUILD = re.compile(r"[0-9a-z]{1,16}")
DIGEST = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class Move:
    name: str
    source: Path
    destination: Path
    required: bool = False


def moves(home: Path) -> list[Move]:
    registries, library = legacy_registries(home), legacy_library(home)
    return [
        Move("tool", library / "bin/.arbol-builds", tool_directory(BUILDS_TOOL, home), required=True),
        Move("payloads", library / "stable", stable_payloads(home), required=True),
        Move("rollback-apps", library / "rollback-apps", native_rollback_archive(home)),
        Move("registry", registries / "arbol", build_registry(home), required=True),
        Move("catalog", registries / "stable-builds.json", builds_directory(home) / "stable-builds.json"),
    ]


def prefixes(home: Path) -> list[tuple[bytes, bytes]]:
    """Old path prefixes and their new places, longest first, for the launchers' text."""
    library = legacy_library(home)
    pairs = [
        (library / "bin/.arbol-builds", tool_directory(BUILDS_TOOL, home)),
        (library / "bin", launcher_directory(home)),
        (library / "stable", stable_payloads(home)),
        (library / "rollback-apps", native_rollback_archive(home)),
        (legacy_launchers(home), launcher_directory(home)),
        (legacy_registries(home) / "arbol", build_registry(home)),
    ]
    return [(os.fsencode(old), os.fsencode(new)) for old, new in pairs]


def state(move: Move) -> str:
    source, destination = os.path.lexists(move.source), os.path.lexists(move.destination)
    if source and destination:
        raise ValueError(f"Both {move.source} and {move.destination} exist; move one aside before relocating.")
    if source:
        if move.source.is_symlink():
            raise ValueError(f"{move.source} is a link; relocate only physical folders.")
        return "pending"
    if destination:
        return "done"
    if move.required:
        raise ValueError(f"Neither {move.source} nor {move.destination} exists.")
    return "absent"


def agent_loaded() -> bool:
    if sys.platform != "darwin":
        return False
    result = subprocess.run([LAUNCHCTL, "print", f"gui/{os.getuid()}/{AGENT}"], stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, check=False)
    return result.returncode == 0


def admission(runtime: Path) -> State:
    with directory(runtime) as folder:
        return read_state(folder)


@contextmanager
def exclusive_admission(session: str | None) -> Iterator[None]:
    """The installation's writer admission held exclusively; with a session, frozen by that session."""
    runtime = runtime_folder()
    try:
        with exclusive_layout_lease(runtime) as lease:
            current = read_state(lease.require(runtime))
            if session is not None and (current.phase != "exclusive" or current.session != session):
                raise ValueError(f"The installation's admission is {current.phase}, not frozen by this relocation.")
            yield
    except BlockingIOError:
        raise ValueError("A writer or operator holds the installation's admission; stop the backend and the apps "
                         "first.") from None


def release_record(release: str | None) -> Path:
    """The verified release record on Mercury that the reopen checks the recorded release against."""
    if release is None or DIGEST.fullmatch(release) is None:
        raise ValueError("The installation records no release to reopen on.")
    archive = ARCHIVE.require_archive()
    for record in sorted(Path(ARCHIVE.BACKUPS).glob("*/*/release.json")):
        try:
            if record.is_symlink() or not record.is_file():
                continue
            with record.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != release:
                    continue
            RECOVERY.verify_release(record.parent, release, archive=archive)
            return Path(record.parent)
        except (OSError, ValueError):
            continue
    raise ValueError(f"No verified release record on Mercury matches the installation's release {release}.")


def reopen_check(folder: Path, release: str) -> str:
    return str(RECOVERY.verify_release(folder, release, archive=ARCHIVE.require_archive())[1])


def tool_json(program: Path, arguments: list[str]) -> Any:
    result = subprocess.run([str(program), *arguments], stdin=subprocess.DEVNULL, capture_output=True,
                            timeout=60, check=False)
    try:
        answer = json.loads(result.stdout.decode("utf-8", "replace").strip().splitlines()[-1])
    except (IndexError, ValueError):
        answer = {"error": {"code": "unreadable", "message": result.stderr.decode("utf-8", "replace")[-2000:]}}
    if result.returncode or not isinstance(answer, (dict, list)) or (isinstance(answer, dict) and "error" in answer):
        raise ValueError(f"arbol-builds {' '.join(arguments)} failed: {answer}")
    return answer


def backend_package(home: Path, program: Path, payloads: Path) -> Path:
    """The selected Arbol backend Build, whose identity names the runtime folder and the database."""
    answer = tool_json(program, ["show", "arbol"])
    build = answer.get("build") if isinstance(answer, dict) else None
    if not isinstance(build, str) or BUILD.fullmatch(build) is None:
        raise ValueError("arbol-builds did not name the selected Arbol Build.")
    package = payloads / "arbol" / build
    if not (package / "arbol-build.json").is_file():
        raise ValueError(f"The selected Arbol Build is missing: {package}")
    return package


def backend_context(home: Path, package: Path, launchers: Path | None = None) -> Context:
    """The installed backend's identity; before the tool has moved, read the schema through the old tool."""
    selected = identity(package, {}, home=home)
    return Context(selected if launchers is None else replace(selected, bin_dir=launchers))


def hold(stack: ExitStack, path: Path, what: str) -> None:
    """An exclusive, nonblocking lock on an existing lock file, kept across the renames."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return
    stack.callback(os.close, fd)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise ValueError(f"{what} is in use: {path}") from None


def hold_installation(stack: ExitStack, home: Path, planned: list[tuple[Move, str]]) -> None:
    """Keep installs, Driver deployments and every user of an installed Build out while moving."""
    where = {move.name: (move.source if status == "pending" else move.destination) for move, status in planned}
    hold(stack, where["tool"] / ".install.lock", "The arbol-builds tool")
    hold(stack, where["registry"] / ".driver-qualification/deployment.lock", "The Driver deployment")
    for guard in sorted(where["payloads"].glob("*/*/use.lock")) + sorted(where["payloads"].glob("*/*/*/use.lock")):
        hold(stack, guard, "An installed Build")


def same_volume(move: Move, home: Path) -> None:
    anchor = move.destination.parent
    while not anchor.exists():
        anchor = anchor.parent
    if move.source.lstat().st_dev != anchor.stat().st_dev:
        raise ValueError(f"{move.source} and {move.destination} are on different volumes.")


def rename(move: Move, home: Path) -> None:
    prepare_private(move.destination.parent, home)
    os.rename(move.source, move.destination)
    for folder in (move.source.parent, move.destination.parent):
        fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def tool_python(home: Path) -> str:
    """The pinned Python the old arbol-builds program started, at its new place."""
    program = legacy_library(home) / "bin/arbol-builds"
    first = program.read_bytes().split(b"\n", 1)[0]
    match = re.fullmatch(rb"#!(\S+) -ISB", first)
    if match is None:
        raise ValueError(f"Cannot read the Python of {program}.")
    python = match[1]
    for old, new in prefixes(home):
        if python.startswith(old + b"/"):
            python = new + python[len(old):]
            break
    found = os.fsdecode(python)
    if not found.startswith(str(tool_directory(BUILDS_TOOL, home)) + "/"):
        raise ValueError(f"The old arbol-builds program names a Python outside its tool: {found}")
    return found


def remapped(data: bytes, home: Path) -> bytes | None:
    """A self-contained launcher's text with every old place replaced, or nothing if one is left."""
    for old, new in prefixes(home):
        data = re.sub(re.escape(old) + rb"(?=[/'\"\s]|$)", new.replace(b"\\", b"\\\\"), data, flags=re.MULTILINE)
    return None if any(retired in data for retired in RETIRED) else data


def gate(path: Path) -> bool:
    """A Driver gate launcher, by its mark alone: the first deployment verifies its authority against the moved
    registry."""
    if path.is_symlink() or not path.is_file():
        return False
    with path.open("rb") as stream:
        head = stream.read(1024)
    return DRIVER_LAUNCHER_MARK.encode("ascii") in head.splitlines()[:3]


def plan_launchers(home: Path) -> list[dict[str, str]]:
    """What happens to each file of the old launcher folder."""
    rows = []
    folder = legacy_launchers(home)
    for path in sorted(folder.iterdir()) if folder.is_dir() else []:
        if path.name in PROGRAMS:
            rows.append({"name": path.name, "action": "program"})
        elif gate(path):
            rows.append({"name": path.name, "action": "first-deployment"})
        elif served(path) is not None:
            rows.append({"name": path.name, "action": "rewrite"})
        elif (not path.is_symlink() and path.is_file() and path.stat().st_size <= LAUNCHER_LIMIT
              and path.read_bytes().startswith(b"#!") and remapped(path.read_bytes(), home) is not None):
            rows.append({"name": path.name, "action": "remap"})
        else:
            rows.append({"name": path.name, "action": "leave"})
    return rows


def ours(path: Path) -> bool:
    """A file in ~/.arbol/bin this relocation may replace: missing, or an Arbol launcher."""
    if not os.path.lexists(path):
        return True
    if path.is_symlink() or not path.is_file():
        return False
    head = path.read_bytes()[:4096]
    return (served(path) is not None or b"# stable-payload " in head or b"arbol_builds" in head
            or path.name in PROGRAMS)


def write_launchers(home: Path, rows: list[dict[str, str]]) -> None:
    folder = prepare_private(launcher_directory(home), home)
    python = tool_python(home)
    write_programs(folder, tool_library(folder), shebang(python))
    old_registry, new_registry = str(legacy_registries(home) / "arbol"), str(build_registry(home))
    for row in rows:
        source, target = legacy_launchers(home) / row["name"], folder / row["name"]
        if row["action"] not in ("rewrite", "remap"):
            continue
        if not ours(target):
            raise ValueError(f"{target} exists and is not an Arbol launcher; move it aside first.")
        if row["action"] == "rewrite":
            found = served(source)
            assert found is not None
            registry = new_registry if os.path.abspath(found[0]) == old_registry else found[0]
            write_launcher(str(folder), registry, found[1], python)
        else:
            data = remapped(source.read_bytes(), home)
            assert data is not None
            atomic_write(str(target), data, 0o755, durable=True)


def verify(home: Path) -> dict[str, object]:
    """The relocated installation through its normal commands."""
    program = launcher_directory(home) / "arbol-builds"
    return {name: tool_json(program, arguments) for name, arguments in (("list", ["list"]), ("show", ["show", "arbol"]))}


def relocate(action: str) -> dict[str, object]:
    if action not in ("check", "apply"):
        raise ValueError(USAGE)
    home = Path.home()
    if agent_loaded():
        raise ValueError(f"Stop the arbol-builds maintenance agent first: launchctl bootout gui/{os.getuid()}/{AGENT}")
    runtime = runtime_folder()
    before = admission(runtime)
    release = before.release
    record = release_record(release)
    assert release is not None
    session: str | None = None
    schema: dict[str, int] | None = None
    if action == "apply":
        # Close and freeze through the backend's own operations, outside the lease that the moves hold.
        done = all(state(move) != "pending" for move in moves(home))
        program = launcher_directory(home) / "arbol-builds" if done else legacy_library(home) / "bin/arbol-builds"
        tool_moved = state(moves(home)[0]) != "pending"
        context = backend_context(home, backend_package(home, program, stable_payloads(home) if done
                                                        else legacy_library(home) / "stable"),
                                  None if tool_moved else legacy_library(home) / "bin")
        session = begin_maintenance(before.source, runtime=runtime)
        freeze(context, before.source, session)
        schema = asyncio.run(inspect_database(context, before.source, idle=True))
    with exclusive_admission(session), ExitStack() as stack:
        planned = [(move, state(move)) for move in moves(home)]
        hold_installation(stack, home, planned)
        for move, status in planned:
            if status == "pending":
                same_volume(move, home)
        rows = plan_launchers(home)
        report: dict[str, object] = {
            "action": action,
            "admission": before.phase,
            "release": {"digest": release, "record": str(record)},
            "moves": [{"name": move.name, "from": str(move.source), "to": str(move.destination), "state": status}
                      for move, status in planned],
            "launchers": rows,
        }
        if action == "check":
            if os.path.lexists(legacy_library(home) / "bin/arbol-builds"):
                report["python"] = tool_python(home)
            return report
        for move, status in planned:
            if status == "pending":
                rename(move, home)
        write_launchers(home, rows)
    report["verified"] = verify(home)
    assert session is not None and schema is not None
    reopened = backend_context(home, backend_package(home, launcher_directory(home) / "arbol-builds",
                                                     stable_payloads(home)))
    reopen(reopened, before.source, session, release=release, schema=schema,
           verify_release=lambda: reopen_check(record, release))
    report["reopened"] = {"admission": admission(runtime).phase, "release": release, "schema": schema}
    report["next"] = ("Run driver-install first-deployment for the Driver gates, install_builds.py for the "
                      "maintenance agent, then archive ~/Applications/Arbol, ~/.local/lib/sylvan-stack/arbol and "
                      "the ~/.local/bin links.")
    return report


def main() -> int:
    try:
        if len(sys.argv) != 2:
            raise ValueError(USAGE)
        write_all(1, json_line(relocate(sys.argv[1])))
        return 0
    except Exception as error:
        message = str(error)
        if os.path.lexists(runtime_folder()):
            try:
                phase = admission(runtime_folder()).phase
            except (OSError, ValueError):
                phase = "unreadable"
            if phase != "normal":
                message += f" Admission stays {phase}; run apply again to continue."
        write_all(1, json_line({"error": {"code": "relocation_failed", "message": message}}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
