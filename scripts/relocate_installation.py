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

`check` changes nothing and says what `apply` would do. Both refuse unless the installation is
in exclusive maintenance (the writer-admission state is `exclusive`, ARC-4.4), its admission locks
can be held exclusively, the arbol-builds maintenance agent is not loaded, no installed Build is in
use and every move stays on one volume. `apply` resumes after an interruption: a move whose source
is gone and whose destination exists is done. It ends by running `arbol-builds list` and
`arbol-builds show arbol` from ~/.arbol/bin and reports their answers.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import subprocess
import sys
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from install_builds import served, tool_library, write_programs  # noqa: E402

from arbol_builds.launcher import DRIVER_LAUNCHER_MARK, json_line, write_all  # noqa: E402
from arbol_builds.service import atomic_write, shebang, write_launcher  # noqa: E402
from arbol_installation.admission import exclusive_layout_lease, read_state, runtime_folder  # noqa: E402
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


@contextmanager
def exclusive_maintenance() -> Iterator[None]:
    """The installation's writer admission held exclusively, in an exclusive maintenance session."""
    runtime = runtime_folder()
    try:
        with exclusive_layout_lease(runtime) as lease:
            phase = read_state(lease.require(runtime)).phase
            if phase != "exclusive":
                raise ValueError(f"Start exclusive maintenance first; the installation's admission is {phase}.")
            yield
    except BlockingIOError:
        raise ValueError("A writer or operator holds the installation's admission; stop it first.") from None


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
    program = str(launcher_directory(home) / "arbol-builds")
    answers: dict[str, object] = {}
    for name, arguments in (("list", ["list"]), ("show", ["show", "arbol"])):
        result = subprocess.run([program, *arguments], stdin=subprocess.DEVNULL, capture_output=True,
                                timeout=60, check=False)
        try:
            answer = json.loads(result.stdout.decode("utf-8", "replace").strip().splitlines()[-1])
        except (IndexError, ValueError):
            answer = {"error": {"code": "unreadable", "message": result.stderr.decode("utf-8", "replace")[-2000:]}}
        if result.returncode or (isinstance(answer, dict) and "error" in answer):
            raise ValueError(f"arbol-builds {' '.join(arguments)} failed after the relocation: {answer}")
        answers[name] = answer
    return answers


def relocate(action: str) -> dict[str, object]:
    if action not in ("check", "apply"):
        raise ValueError(USAGE)
    home = Path.home()
    if agent_loaded():
        raise ValueError(f"Stop the arbol-builds maintenance agent first: launchctl bootout gui/{os.getuid()}/{AGENT}")
    with exclusive_maintenance(), ExitStack() as stack:
        planned = [(move, state(move)) for move in moves(home)]
        hold_installation(stack, home, planned)
        for move, status in planned:
            if status == "pending":
                same_volume(move, home)
        rows = plan_launchers(home)
        report: dict[str, object] = {
            "action": action,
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
        write_all(1, json_line({"error": {"code": "relocation_failed", "message": str(error)}}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
