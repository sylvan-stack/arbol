"""Release completed build and test output and sweep the private queue."""

from __future__ import annotations

import asyncio
import fcntl
import logging
import os
import plistlib
import pwd
import re
import shutil
import stat
import subprocess
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager, suppress
from pathlib import Path
from threading import Event
from time import monotonic
from unicodedata import normalize
from uuid import uuid4

from .admission import lock
from .paths import build_workspaces

QUEUE = ".arbol-released"
SWEEP_LOCK = ".sweep.lock"
SWEEP_INTERVAL = 25 * 60
REMOVAL_SECONDS = 60
RUN_ID = re.compile(r"[0-9a-f]{32}")
LOG = logging.getLogger(__name__)


@contextmanager
def directory(path: str | Path, parent: int | None = None, *, private: bool = False) -> Iterator[int]:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or info.st_mode & (0o077 if private else 0o022):
            raise ValueError(f"Build output directory is not protected from other users: {path}")
        yield fd
    finally:
        os.close(fd)


def attached_paths() -> set[Path]:
    """Read both backing files and mount points from the system attachment inventory."""
    try:
        output = subprocess.check_output(["/usr/bin/hdiutil", "info", "-plist"], stdin=subprocess.DEVNULL,
                                         stderr=subprocess.DEVNULL, timeout=10)
        images = plistlib.loads(output)["images"]
        if not isinstance(images, list):
            raise ValueError("Expected a disk image list.")
        paths: set[Path] = set()
        for image in images:
            paths.add(Path(image["image-path"]).resolve())
            entities = image["system-entities"]
            if not isinstance(entities, list):
                raise ValueError("Expected disk image mount information.")
            for entity in entities:
                if not isinstance(entity, dict):
                    raise ValueError("Expected a disk image device record.")
                if "mount-point" in entity:
                    paths.add(Path(entity["mount-point"]).resolve())
        return paths
    except (KeyError, OSError, TypeError, ValueError, subprocess.SubprocessError) as error:
        raise ValueError("Cannot verify the attached disk images.") from error


def contains_path(directory: Path, paths: set[Path]) -> bool:
    # The same macOS file can be named with a different case or Unicode representation.
    prefix = Path(normalize("NFC", str(directory)).casefold())
    return any(Path(normalize("NFC", str(path)).casefold()).is_relative_to(prefix) for path in paths)


@contextmanager
def open_run(root: Path, run: Path) -> Iterator[tuple[int, int, int]]:
    parts = run.relative_to(root).parts
    if (len(parts) not in (2, 3) or parts[0].casefold() == "registries"
            or (parts[0].casefold() == "sylvan-stack" and len(parts) != 3)
            or any(part.startswith(".") for part in parts)):
        raise ValueError("Expected one run under ~/Builds/<repository> or ~/Builds/<org>/<repository>.")
    with ExitStack() as stack:
        root_fd = stack.enter_context(directory(root))
        parent_fd = root_fd
        for part in parts[:-1]:
            parent_fd = stack.enter_context(directory(part, parent_fd))
        run_fd = stack.enter_context(directory(parts[-1], parent_fd))
        if os.fstat(run_fd).st_dev != os.fstat(root_fd).st_dev:
            raise ValueError("The run must be on the same filesystem as ~/Builds.")
        yield root_fd, parent_fd, run_fd


def empty_run(home: Path, run: Path) -> os.stat_result:
    """Verify that a runner starts with sole ownership of a fresh output folder."""
    with open_run(home.resolve() / "Builds", run) as (_, _, run_fd):
        if os.listdir(run_fd):
            raise ValueError("Automatic release requires a new, empty run directory.")
        return os.fstat(run_fd)


def evidence_destination(home: Path, target: Path) -> Path:
    target = target.expanduser().absolute()
    target = target.parent.resolve(strict=True) / target.name
    if (any(contains_path(root, {target}) for root in (home.resolve() / "Builds", build_workspaces(home)))
            or os.path.lexists(target)):
        raise ValueError("Choose a new evidence directory outside disposable build output, with an existing parent.")
    return target


def save_evidence(home: Path, target: Path, *sources: Path) -> None:
    """Copy the runner's evidence into a new private directory before release."""
    target = evidence_destination(home, target)
    target.mkdir(mode=0o700)
    for source in sources:
        destination = target / source.name
        if source.is_symlink():
            raise ValueError(f"Evidence must be a physical file or directory: {source}")
        if source.is_dir():
            shutil.copytree(source, destination, symlinks=True)
        elif source.is_file():
            shutil.copy2(source, destination)
        else:
            raise ValueError(f"Evidence is missing or unreadable: {source}")


def release_run(home: Path, run: Path, evidence: Path, *, expected: os.stat_result | None = None) -> Path:
    """Hand off one run after its runner has stopped using the directory."""
    from arbol_builds.cleanup import Inventory
    from arbol_builds.workspaces import register_release

    root = home.resolve() / "Builds"
    run = run.expanduser().absolute()
    report = evidence.expanduser().resolve(strict=True)
    if not report.is_file() or any(contains_path(tree, {report}) for tree in (root, build_workspaces(home))):
        raise ValueError("Save the run's evidence in a regular file outside ~/Builds before release.")
    with open_run(root, run) as (root_fd, parent_fd, run_fd):
        run_info = os.fstat(run_fd)
        if expected is not None and not os.path.samestat(run_info, expected):
            raise ValueError("The runner's original output directory has been replaced.")
        device = os.fstat(root_fd).st_dev
        if Inventory(home).uses(run):
            raise ValueError("The run still has a live or installed consumer; nothing was moved.")
        with suppress(FileExistsError):
            os.mkdir(QUEUE, mode=0o700, dir_fd=root_fd)
        with directory(QUEUE, root_fd, private=True) as queue_fd:
            if os.fstat(queue_fd).st_dev != device:
                raise ValueError("The build output queue must be on the same filesystem as ~/Builds.")
            current = os.stat(run.name, dir_fd=parent_fd, follow_symlinks=False)
            if not os.path.samestat(current, run_info):
                raise ValueError("The run directory changed while preparing its release.")
            name = uuid4().hex
            os.utime(run_fd)
            os.rename(run.name, name, src_dir_fd=parent_fd, dst_dir_fd=queue_fd)
    queued = root / QUEUE / name

    register_release(home, queued, run_info, report)
    return queued


async def remove_on_device(path: Path) -> bool:
    # The filesystem limit is enforced during traversal, even for a late mount.
    process = await asyncio.create_subprocess_exec(
        "/bin/rm", "-rfx", "--", str(path),
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        return await asyncio.wait_for(process.wait(), timeout=REMOVAL_SECONDS) == 0
    except (TimeoutError, asyncio.CancelledError):
        with suppress(ProcessLookupError):
            process.kill()
        await process.wait()
        raise


def unseal_directories(path: Path, expected: os.stat_result, stop: Event) -> bool:
    """Add owner-write to normal sealed directories, with descriptors pinned to the released tree."""
    owner = os.getuid()
    deadline = monotonic() + REMOVAL_SECONDS
    changed = False
    with directory(path) as root_fd:
        if not os.path.samestat(os.fstat(root_fd), expected):
            raise ValueError("The released run changed before directory preparation.")
        for _, children, _, fd in os.fwalk(".", dir_fd=root_fd, follow_symlinks=False):
            if stop.is_set() or monotonic() >= deadline:
                break
            info = os.fstat(fd)
            descend: list[str] = []
            if info.st_dev == expected.st_dev and info.st_uid == owner:
                for name in children:
                    try:
                        child = os.stat(name, dir_fd=fd, follow_symlinks=False)
                    except FileNotFoundError:
                        continue
                    if stat.S_ISDIR(child.st_mode) and child.st_dev == expected.st_dev and child.st_uid == owner:
                        descend.append(name)
                mode = stat.S_IMODE(info.st_mode)
                readable = stat.S_IRUSR | stat.S_IXUSR
                if mode & readable == readable and not mode & stat.S_IWUSR:
                    os.fchmod(fd, mode | stat.S_IWUSR)
                    changed = True
            children[:] = descend
    return changed


async def remove_run(path: Path, expected: os.stat_result | None = None) -> None:
    current = path.lstat()
    if not stat.S_ISDIR(current.st_mode) or (expected is not None and not os.path.samestat(current, expected)):
        raise ValueError("The released run no longer names the verified directory.")
    if await remove_on_device(path):
        return
    stop = Event()
    repair = asyncio.create_task(asyncio.to_thread(unseal_directories, path, current, stop))
    try:
        changed = await asyncio.shield(repair)
    except asyncio.CancelledError:
        stop.set()
        # Keep the sweep lock until the descriptor walk has stopped.
        while not repair.done():
            try:
                await asyncio.shield(repair)
            except (asyncio.CancelledError, OSError, ValueError):
                pass
        repair.exception()
        raise
    if (changed and not contains_path(path, await asyncio.to_thread(attached_paths))
            and os.path.samestat(current, path.lstat()) and await remove_on_device(path)):
        return
    raise OSError("The released run could not be fully removed.")


async def sweep(home: Path, *, installed: bool = False) -> None:
    if not installed and home.resolve() == Path(pwd.getpwuid(os.getuid()).pw_dir).resolve():
        return  # The installed Arbol Build maintenance job owns this queue.
    queue = home.resolve() / "Builds" / QUEUE
    with ExitStack() as stack:
        try:
            root_fd = stack.enter_context(directory(queue.parent))
            queue_fd = stack.enter_context(directory(QUEUE, root_fd, private=True))
        except FileNotFoundError:
            return
        device = os.fstat(root_fd).st_dev
        if os.fstat(queue_fd).st_dev != device:
            raise ValueError("The build output queue must be on the same filesystem as ~/Builds.")
        runs = [name for name in os.listdir(queue_fd) if RUN_ID.fullmatch(name)]
        if not runs:
            return
        with suppress(FileExistsError):
            os.close(os.open(SWEEP_LOCK, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=queue_fd))
        try:
            stack.enter_context(lock(queue_fd, SWEEP_LOCK, fcntl.LOCK_EX))
        except BlockingIOError:
            return  # Another backend is sweeping this installation's queue.
        for name in runs:
            path = queue / name
            try:
                with directory(name, queue_fd) as run_fd:
                    info = os.fstat(run_fd)
                    if info.st_dev != device or contains_path(path, await asyncio.to_thread(attached_paths)):
                        continue
                    if not os.path.samestat(info, path.lstat()):
                        continue
                    await remove_run(path, info)
            except FileNotFoundError:
                continue
            except (OSError, ValueError) as error:
                LOG.warning("Deferred cleanup of %s: %s", path, error)


async def sweep_periodically(home: Path) -> None:
    clock = asyncio.get_running_loop().time
    while True:
        next_sweep = clock() + SWEEP_INTERVAL
        try:
            await sweep(home)
        except (OSError, ValueError) as error:
            LOG.warning("Deferred build output cleanup: %s", error)
        await asyncio.sleep(max(0, next_sweep - clock()))
