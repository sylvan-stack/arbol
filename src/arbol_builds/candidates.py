"""Private temporary output for Arbol builds and exact-candidate promotion.

A new run is a registered workspace (workspaces.py). Runs of the two earlier layouts under ~/Builds stay
readable while candidates and transactions made there remain. The cleaner is cleanup.py.
"""

import fcntl
import os
import re
import stat
import subprocess
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from arbol_installation.build_output import attached_paths, save_evidence
from arbol_installation.paths import apps_directory, launcher_directory, legacy_aliases, legacy_launchers

from . import workspaces

DIRECTORY = "arbol-candidates"
RUN_NAME = re.compile(r"candidate-[a-z0-9_]{8}")
LEGACY_NAME = re.compile(r"forester-[a-z0-9_]{8}")
LEASE = "use.lock"
RETENTION_SECONDS = 60 * 60


def private_directory(path: Path) -> None:
    info = path.lstat()
    if (path.resolve(strict=True) != path or not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700):
        raise ValueError(f"Expected a private Arbol Build directory: {path}")


def managed_run(run: Path, component: str, home: Path) -> bool:
    """Return whether a physically validated run carries Arbol's own lease, in a workspace or the earlier layout."""
    root = home / "Builds"
    slug = component.replace("/", "-")
    record = workspaces.registered(home, run)
    if record is not None:
        if record.component != component:
            raise ValueError("The managed run belongs to another component.")
        private_directory(run)
        return True
    owned = run.parent == root / DIRECTORY / slug and RUN_NAME.fullmatch(run.name) is not None
    legacy = run.parent == root / "sylvan-stack" / slug and LEGACY_NAME.fullmatch(run.name) is not None
    if not (owned or legacy):
        raise ValueError("Expected a managed Arbol candidate run.")
    private_directory(run)
    return owned


def allocate_run(home: Path, component: str) -> Path:
    run = workspaces.allocate(home, component)
    (run / LEASE).touch(mode=0o600, exist_ok=False)
    for folder in ("registry", "bin"):
        (run / folder).mkdir(mode=0o700)
    return run


def archive_build(home: Path, run: Path, component: str, build: str) -> None:
    """Preserve a completed numbered build's evidence before making scratch eligible."""
    record = workspaces.registered(home, run)
    if record is None or record.component != component or not re.fullmatch(r"[1-9a-f][0-9a-f]{0,15}", build):
        raise ValueError("Cannot preserve evidence for an unregistered or unnumbered Build.")
    folder = run / "registry" / component / build
    if folder.resolve(strict=True) != folder:
        raise ValueError("Cannot preserve evidence through a symlink.")
    destination = workspaces.state_folder(home)
    for child in ("evidence", run.name):
        destination /= child
        destination.mkdir(mode=0o700, exist_ok=True)
        private_directory(destination)
    save_evidence(home, destination / build, folder / "build.json", folder / "build.log")
    workspaces.finish(home, run, "archived")


def run_component(run: Path, home: Path) -> str:
    """The component a run was allocated for: recorded for a workspace, the parent folder in the earlier layout."""
    record = workspaces.registered(home, run)
    return record.component if record is not None else run.parent.name


def candidate_runs(home: Path, component: str) -> list[Path]:
    """Every Arbol-leased run of a component that may still hold a candidate."""
    legacy = home / "Builds" / DIRECTORY / component.replace("/", "-")
    return [*workspaces.component_runs(home, component), *sorted(legacy.glob("candidate-*"))]


@contextmanager
def run_lock(path: Path, *, shared: bool = False) -> Iterator[int]:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600):
            raise ValueError(f"Invalid Arbol Build lease: {path}")
        mode = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
        fcntl.flock(fd, mode | fcntl.LOCK_NB)
        yield fd
    finally:
        os.close(fd)


@contextmanager
def candidate_lease(run: Path, component: str, home: Path, *, building: bool = False) -> Iterator[int]:
    owned = managed_run(run, component, home)
    name = LEASE if owned else ".forester-lease"
    with run_lock(run / name, shared=not owned) as lease:
        record = workspaces.registered(home, run)
        if building and record is not None and record.finished is not None:
            raise ValueError("A completed workspace cannot be reused for a new build.")
        if owned and not building and time.time() - os.fstat(lease).st_mtime >= RETENTION_SECONDS:
            raise ValueError("The candidate expired. Rebuild the component to prepare a new candidate.")
        try:
            yield lease
        finally:
            if owned and building:
                os.utime(lease)


def promotion_run(folder: Path, home: Path) -> Path:
    for registry in folder.parents:
        if registry.name != "registry":
            continue
        run = registry.parent
        if workspaces.registered(home, run) is not None:
            return run
        if run.parent.parent in (home / "Builds" / DIRECTORY, home / "Builds" / "sylvan-stack"):
            return run
    raise ValueError("Expected a numbered Build inside a managed Arbol candidate run.")


def open_build_paths(home: Path) -> set[Path]:
    output = subprocess.check_output(
        ["/usr/sbin/lsof", "-nP", "-w", "-F", "pn", "-u", str(os.getuid())],
        text=True, errors="surrogateescape", timeout=15,
    )
    paths = attached_paths()
    own_process = f"p{os.getpid()}"
    own_files = False
    for line in output.splitlines():
        if line.startswith("p"):
            own_files = line == own_process
        elif not own_files and line.startswith("n/"):
            paths.add(Path(line[1:]))
    # The retired places stay in the scan until the one-time relocation has emptied them.
    for directory in (launcher_directory(home), apps_directory(home), legacy_launchers(home), legacy_aliases(home),
                      home / "Applications"):
        paths.update(entry.resolve() for entry in directory.glob("*") if entry.is_symlink())
    return paths
