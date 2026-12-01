"""Private temporary output for Arbol builds and exact-candidate promotion."""

import asyncio
import fcntl
import os
import re
import stat
import subprocess
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path

from arbol_installation.build_output import attached_paths, contains_path, remove_run
from arbol_installation.paths import apps_directory, launcher_directory, legacy_aliases, legacy_launchers

DIRECTORY = "arbol-candidates"
RUN_NAME = re.compile(r"candidate-[a-z0-9_]{8}")
LEGACY_NAME = re.compile(r"forester-[a-z0-9_]{8}")
COMPONENT_DIR = re.compile(r"[a-z][a-z0-9-]*")
LEASE = "use.lock"
RETENTION_SECONDS = 60 * 60


def private_directory(path: Path) -> None:
    info = path.lstat()
    if (path.resolve(strict=True) != path or not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700):
        raise ValueError(f"Expected a private Arbol Build directory: {path}")


def managed_run(run: Path, component: str, home: Path) -> bool:
    """Return whether a physically validated run uses Arbol's current layout."""
    root = home / "Builds"
    slug = component.replace("/", "-")
    owned = run.parent == root / DIRECTORY / slug and RUN_NAME.fullmatch(run.name) is not None
    legacy = run.parent == root / "sylvan-stack" / slug and LEGACY_NAME.fullmatch(run.name) is not None
    if not (owned or legacy):
        raise ValueError("Expected a managed Arbol candidate run.")
    private_directory(run)
    return owned


def allocate_run(home: Path, component: str) -> Path:
    root = home / "Builds"
    directory = root / DIRECTORY
    parent = directory / component.replace("/", "-")
    for path in (root, directory, parent):
        path.mkdir(mode=0o700, exist_ok=True)
        private_directory(path)
    run = Path(tempfile.mkdtemp(prefix="candidate-", dir=parent))
    (run / LEASE).touch(mode=0o600, exist_ok=False)
    for folder in ("registry", "bin"):
        (run / folder).mkdir(mode=0o700)
    return run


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
def candidate_lease(run: Path, component: str, home: Path, *, building: bool = False) -> Iterator[None]:
    owned = managed_run(run, component, home)
    name = LEASE if owned else ".forester-lease"
    with run_lock(run / name, shared=not owned) as lease:
        if owned and not building and time.time() - os.fstat(lease).st_mtime >= RETENTION_SECONDS:
            raise ValueError("The candidate expired. Rebuild the component to prepare a new candidate.")
        try:
            yield
        finally:
            if owned and building:
                os.utime(lease)


def promotion_run(folder: Path, home: Path) -> Path:
    for registry in folder.parents:
        if registry.name != "registry":
            continue
        run = registry.parent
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


def clean_candidates(home: Path) -> list[str]:
    root = home / "Builds" / DIRECTORY
    if not os.path.lexists(root):
        return []
    private_directory(root)
    expired = time.time() - RETENTION_SECONDS
    removed = []
    active_paths = None
    for parent in root.iterdir():
        if not COMPONENT_DIR.fullmatch(parent.name) or parent.is_symlink() or not parent.is_dir():
            continue
        private_directory(parent)
        for run in parent.iterdir():
            if not RUN_NAME.fullmatch(run.name) or run.is_symlink() or not run.is_dir():
                continue
            with suppress(BlockingIOError, FileNotFoundError):
                private_directory(run)
                with run_lock(run / LEASE) as lease:
                    if os.fstat(lease).st_mtime > expired:
                        continue
                    if active_paths is None:
                        active_paths = open_build_paths(home)
                    if not contains_path(run, active_paths):
                        asyncio.run(remove_run(run, run.lstat()))
                        removed.append(str(run))
    return removed
