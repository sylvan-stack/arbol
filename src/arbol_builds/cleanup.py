"""Reclaim only verified, finished disposable output. Status uses the same predicate as deletion."""

import fcntl
import hashlib
import os
import re
import sqlite3
import stat
import subprocess
import time
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from unicodedata import normalize

from arbol_installation.build_output import contains_path, directory
from arbol_installation.paths import BUILDS_TOOL, browser_support, launcher_directory, legacy_launchers, tool_state

from . import workspaces
from .workspaces import RELEASED, WORKSPACE, Run

SPACE_LIMIT = 10_000_000_000
IDLE_SECONDS = 2 * 60 * 60
GRACE_SECONDS = 5 * 60
_FAILURES = (OSError, ValueError, RuntimeError, subprocess.SubprocessError, sqlite3.Error)


@dataclass
class Item:
    run: Run
    size: int | None = None
    state: str = 'protected'
    reason: str = ''
    live: bool = False
    verified: bool = False


@contextmanager
def _lease(run: Run) -> Iterator[int | None]:
    if run.kind == RELEASED:
        yield None  # Explicit hand-off of the original directory into the private release queue.
        return
    from .candidates import run_lock
    with run_lock(run.path / workspaces.LEASES[run.kind]) as fd:
        yield fd


def _evidence(home: Path, run: Run) -> None:
    if run.finished is None:
        raise ValueError('completion and disposal authorization not recorded')
    if run.kind == RELEASED and run.outcome == 'released' and run.evidence and run.digest:
        if workspaces.file_digest(Path(run.evidence)) != run.digest:
            raise ValueError('release evidence changed')
    elif run.kind == WORKSPACE and run.outcome == 'archived':
        registry = run.path / 'registry' / run.component
        archive = tool_state(BUILDS_TOOL, home) / 'evidence' / run.path.name
        if registry.resolve(strict=True) != registry or archive.resolve(strict=True) != archive:
            raise ValueError('evidence directory replaced')
        builds = [p for p in registry.iterdir() if re.fullmatch(r'[1-9a-f][0-9a-f]{0,15}', p.name)]
        if not builds:
            raise ValueError('no numbered Build evidence')
        for build in builds:
            for name in ('build.json', 'build.log'):
                if workspaces.file_digest(build / name) != workspaces.file_digest(archive / build.name / name):
                    raise ValueError('durable Build evidence does not match the workspace')
    elif not (run.kind == WORKSPACE and run.outcome == 'disposable'):
        raise ValueError('no verified durable evidence or explicit disposal authorization')


def _key(text: str) -> str:
    return normalize('NFC', text).casefold()


class Inventory:
    def __init__(self, home: Path) -> None:
        from .candidates import open_build_paths
        self.paths = open_build_paths(home)
        commands = subprocess.check_output(['/bin/ps', '-axww', '-o', 'pid=,command='], text=True,
                                           errors='surrogateescape', timeout=10)
        if not commands.strip():
            raise ValueError('empty process inventory')
        references = []
        for line in commands.splitlines():
            words = line.split(maxsplit=1)
            if not words or not words[0].isdecimal():
                raise ValueError('incomplete process inventory')
            if len(words) == 2 and int(words[0]) != os.getpid():
                references.append(words[1])
        # Installed launchers may be scripts with an embedded payload path, not symlinks.
        for folder in (launcher_directory(home), legacy_launchers(home)):
            if not os.path.lexists(folder):
                continue
            for entry in folder.iterdir():
                if entry.is_symlink():
                    self.paths.add(entry.resolve())
                elif entry.is_file():
                    with entry.open('rb') as stream:
                        if stream.read(2) == b'#!':
                            data = stream.read(1024 * 1024 + 1)
                            if len(data) > 1024 * 1024:
                                raise ValueError('installed launcher inventory incomplete')
                            references.append(os.fsdecode(data))
        if os.path.lexists(browser_support(home) / 'install-transaction.json'):
            raise ValueError('outstanding Browser installation transaction')
        profiles = home / '.arbol/browser/profiles'
        if os.path.lexists(profiles.parent):
            from .service import browser_document, browser_file, browser_lock, browser_private_directory
            from .unused import _profile_claims
            browser_private_directory(profiles)
            with browser_lock(profiles.parent / 'registry.lock', shared=True):
                for profile in profiles.iterdir():
                    if re.fullmatch(r'\.deleting-[0-9a-f]{32}', profile.name):
                        browser_private_directory(profile)
                        if [item.name for item in profile.iterdir()] == ['owner.lock']:
                            with browser_file(profile / 'owner.lock'):
                                continue  # The same lock-only tombstone accepted by installed Build pruning.
                    if not re.fullmatch(r'[a-z](?:[a-z0-9-]{0,62}[a-z0-9])?', profile.name):
                        raise ValueError('unfinished Browser profile transaction')
                    with browser_lock(profile / 'owner.lock', shared=True):
                        metadata, _ = browser_document(profile / 'profile.json')
                        instance = metadata.get('instance')
                        if metadata.get('id') != profile.name or not isinstance(instance, str):
                            raise ValueError('invalid Browser profile identity')
                        for claim in _profile_claims(home, profile, instance):
                            for key in ('buildRoot', 'buildGuard'):
                                path = claim.get(key)
                                if not isinstance(path, str) or not Path(path).is_absolute():
                                    raise ValueError('unverified Browser Build reference')
                                self.paths.add(Path(path).resolve())
        self.references = _key('\n'.join(references))

    def uses(self, path: Path) -> bool:
        return contains_path(path, self.paths) or _key(str(path)) in self.references


def _retirement(run: Run) -> str:
    token = hashlib.sha256(os.fsencode(run.path) + repr(run.identity).encode()).hexdigest()
    return '.retiring-' + token


def _inspect(home: Path, run: Run, now: float, inv: Inventory | None, error: str) -> Item:
    item = Item(run)
    try:
        workspaces.verify(home, run)
        item.verified = True
        if os.path.lexists(run.path.parent / _retirement(run)):
            raise ValueError('unfinished retirement needs inspection')
        if inv is None:
            raise ValueError(error)
        if inv.uses(run.path):
            item.live = True
            raise ValueError('open, mounted, running or installed consumer')
        if run.kind not in (WORKSPACE, RELEASED):
            raise ValueError('tracked legacy output without durable evidence')
        with _lease(run):
            _evidence(home, run)
            if not isinstance(run.hold_minutes or 0, int) or not 0 <= (run.hold_minutes or 0) <= workspaces.MAX_HOLD_MINUTES:
                raise ValueError('invalid retention')
            assert run.finished is not None
            if now < run.finished + max(GRACE_SECONDS, (run.hold_minutes or 0) * 60):
                item.state, item.reason = 'retained', 'completion grace or explicit hold'
            else:
                item.state = 'eligible'
    except BlockingIOError:
        item.live, item.reason = True, 'lease held by producer or consumer'
    except _FAILURES as exc:
        item.reason = str(exc)
    return item


def _measure(home: Path, items: list[Item]) -> None:
    """One du invocation counts shared inodes once; protect overlaps instead of deleting a parent."""
    verified = sorted((i for i in items if i.verified), key=lambda i: (len(i.run.path.parts), str(i.run.path)))
    roots: dict[Path, Item] = {}
    for item in verified:
        ancestor = next((roots[p] for p in item.run.path.parents if p in roots), None)
        if ancestor:
            ancestor.state = item.state = 'protected'
            ancestor.reason = item.reason = 'overlapping registrations'
            item.size = 0
        else:
            roots[item.run.path] = item
    ordered = sorted(roots.values(), key=lambda i: i.state == 'eligible')
    if not ordered:
        return
    raw = subprocess.check_output(['/usr/bin/du', '-skx', *(str(i.run.path) for i in ordered)], timeout=180)
    for line in raw.splitlines():
        blocks, path = line.split(b'\t', 1)
        entry = roots.get(Path(os.fsdecode(path)))
        if entry is None:
            raise ValueError('unexpected disk usage record')
        entry.size = int(blocks) * 1024
    if any(i.size is None for i in ordered):
        raise ValueError('incomplete disk usage inventory')
    for i in ordered:
        workspaces.verify(home, i.run)


def _empty(fd: int, dev: int, deadline: float) -> None:
    """Operate relative to pinned directories; never follow links, repair other owners or cross mounts."""
    info = os.fstat(fd)
    if info.st_dev != dev or info.st_uid != os.getuid():
        raise ValueError('foreign directory in retiring tree')
    if not info.st_mode & stat.S_IWUSR:
        os.fchmod(fd, stat.S_IMODE(info.st_mode) | stat.S_IWUSR)
    for name in os.listdir(fd):
        if time.monotonic() > deadline:
            raise TimeoutError('retirement timed out')
        child = os.stat(name, dir_fd=fd, follow_symlinks=False)
        if child.st_dev != dev:
            raise ValueError('mount in retiring tree')
        if stat.S_ISDIR(child.st_mode):
            nested = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            try:
                if not os.path.samestat(child, os.fstat(nested)):
                    raise ValueError('retiring directory changed')
                _empty(nested, dev, deadline)
                if not os.path.samestat(child, os.stat(name, dir_fd=fd, follow_symlinks=False)):
                    raise ValueError('retiring directory replaced')
                os.rmdir(name, dir_fd=fd)
            finally:
                os.close(nested)
        else:
            os.unlink(name, dir_fd=fd)


def _settle_abandoned(home: Path, db: sqlite3.Connection) -> None:
    """An unlocked lease alone could be the gap between allocation and producer admission."""
    for run in workspaces.runs(db):
        if run.kind != WORKSPACE or run.finished is not None or not run.parents:
            continue
        pid = db.execute('SELECT pid FROM producers WHERE path=?', (str(run.path),)).fetchone()
        if not pid or pid[0] <= 0:
            continue
        try:
            os.kill(pid[0], 0)
        except ProcessLookupError:
            pass
        except OSError:
            continue
        else:
            continue  # Includes reused PIDs: uncertainty means retain.
        try:
            if run.parents != workspaces._parents(home, run.path):
                continue
            if run.identity is None:
                try:
                    run.path.lstat()
                except FileNotFoundError:
                    with db:
                        db.execute('BEGIN IMMEDIATE')
                        workspaces.forget(db, run)
                continue
            with _lease(run):
                workspaces.verify(home, run)
                if Inventory(home).uses(run.path):
                    continue
                with db:
                    db.execute('BEGIN IMMEDIATE')
                    if workspaces.runs(db, run.path) == [run]:
                        # No archive authorization: even after this new grace expires, retain it.
                        db.execute("UPDATE runs SET finished=?,outcome='abandoned-unarchived' WHERE path=?",
                                   (time.time(), str(run.path)))
        except _FAILURES:
            continue


def _remove(home: Path, run: Run, mode: str) -> None:
    # Hold the common admission lease through isolation and deletion. The short database
    # write transaction serializes hold/finish/allocation with the final retirement decision.
    with _lease(run) as lease, directory(run.path.parent) as parent, directory(run.path.name, parent) as source:
        _evidence(home, run)
        inv = Inventory(home)
        with workspaces.database(home) as db:
            db.execute('BEGIN IMMEDIATE')
            if workspaces.runs(db, run.path) != [run]:
                raise ValueError('registration or hold changed')
            if mode == 'idle' and time.time() - workspaces.last_activity(db) < IDLE_SECONDS:
                raise ValueError('Build activity resumed')
            if lease is not None and not os.path.samestat(os.fstat(lease), os.stat(
                    workspaces.LEASES[run.kind], dir_fd=source, follow_symlinks=False)):
                raise ValueError('lease changed before retirement')
            if run.finished is None or time.time() < run.finished + max(GRACE_SECONDS, (run.hold_minutes or 0) * 60):
                raise ValueError('completion grace or explicit hold')
            if inv.uses(run.path):
                raise ValueError('in use')
            info = workspaces.verify(home, run)
            if not os.path.samestat(info, os.fstat(source)) or not os.path.samestat(os.fstat(parent), run.path.parent.stat()):
                raise ValueError('directory changed before retirement')
            name = _retirement(run)
            os.mkdir(name, 0o700, dir_fd=parent)
            with directory(name, parent, private=True) as stage:
                os.rename(run.path.name, 'payload', src_dir_fd=parent, dst_dir_fd=stage)
                if not os.path.samestat(info, os.stat('payload', dir_fd=stage, follow_symlinks=False)):
                    raise ValueError('replaced output isolated but not deleted; inspect retirement directory')
        # If interrupted, the original registration and the isolated tree remain for inspection.
        with directory(name, parent, private=True) as stage:
            if not os.path.samestat(info, os.stat('payload', dir_fd=stage, follow_symlinks=False)):
                raise ValueError('retirement identity changed')
            fresh = Inventory(home)
            if fresh.uses(run.path) or fresh.uses(run.path.parent / name / 'payload'):
                raise ValueError('late consumer; isolated output retained for inspection')
            _empty(source, info.st_dev, time.monotonic() + 180)
            if not os.path.samestat(info, os.stat('payload', dir_fd=stage, follow_symlinks=False)):
                raise ValueError('retirement directory replaced')
            os.rmdir('payload', dir_fd=stage)
        os.rmdir(name, dir_fd=parent)
        with workspaces.database(home) as db:
            db.execute('BEGIN IMMEDIATE')
            workspaces.forget(db, run)


def _scan(home: Path, excluded: set[Path]) -> tuple[list[Item], float, str | None]:
    known, active = workspaces.snapshot(home)
    indexed = {run.path: run for run in known if run.kind == WORKSPACE or run.parents is not None}
    legacy, activity = workspaces.legacy_snapshot(home)
    active = max(active, activity)
    for run in legacy:
        indexed.setdefault(run.path, run)
    now = time.time()
    error = None
    inv = None
    if indexed:
        try:
            inv = Inventory(home)
        except _FAILURES as exc:
            error = f'consumer inventory unavailable: {exc}'
    items = []
    for run in indexed.values():
        if run.path in excluded:
            continue
        item = _inspect(home, run, now, inv, error or '')
        if not item.verified and run.parents and run.parents == _safe_parents(home, run.path):
            try:
                run.path.lstat()
            except FileNotFoundError:
                stage = run.path.parent / _retirement(run)
                if not os.path.lexists(stage):
                    continue
                item.reason = f'unfinished retirement at {stage}'
        items.append(item)
    try:
        _measure(home, items)
    except _FAILURES as exc:
        for item in items:
            item.size = None
        error = f'disk inventory unavailable: {exc}'
    if any(item.size is None for item in items):
        error = error or 'registered inventory cannot be fully verified or measured'
    if error:
        for item in items:
            if item.state == 'eligible':
                item.state, item.reason = 'protected', error
    active = max([active, *(i.run.created if i.run.outcome == 'abandoned-unarchived' else i.run.finished or i.run.created
                            for i in items)])
    return items, now if any(i.live for i in items) else active or now, error


def _safe_parents(home: Path, path: Path) -> str | None:
    try:
        return workspaces._parents(home, path)
    except _FAILURES:
        return None


def sweep(home: Path, *, dry_run: bool, detail: bool = False) -> dict:
    try:
        return _sweep(home, dry_run, detail)
    except _FAILURES as exc:
        # An inaccessible registry is not an empty inventory.
        return {'mode': 'unknown', 'allocatedBytes': None, 'limitBytes': SPACE_LIMIT, 'inventoryError': str(exc)}


def _sweep(home: Path, dry_run: bool, detail: bool) -> dict:
    with ExitStack() as held:
        if not dry_run:
            fd = os.open(workspaces.state_folder(home) / 'sweep.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            held.callback(os.close, fd)
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
                    or stat.S_IMODE(info.st_mode) != 0o600):
                raise ValueError('unsafe sweep lock')
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return {'mode': 'busy'}
            with workspaces.database(home) as db:
                workspaces.import_legacy(db, home)
                db.commit()
                _settle_abandoned(home, db)
        items, active, error = _scan(home, set())
        now = time.time()
        idle = max(0, int(now - active))
        total = sum(i.size or 0 for i in items)
        mode = 'unknown' if error else 'pressure' if total > SPACE_LIMIT else 'idle' if idle >= IDLE_SECONDS else 'wait'
        initial = items
        remaining = total
        removed: set[Path] = set()
        failures: dict[Path, str] = {}
        order: list[str] = []
        reclaimed = 0
        while not error and (mode == 'pressure' and remaining > SPACE_LIMIT or mode == 'idle'):
            eligible = [i for i in items if i.state == 'eligible' and i.run.path not in failures]
            if not eligible:
                break
            target = min(eligible, key=lambda i: (i.run.finished, str(i.run.path))).run
            if not dry_run:
                try:
                    _remove(home, target, mode)
                except _FAILURES as exc:
                    failures[target.path] = str(exc)
            if target.path not in failures:
                removed.add(target.path)
                order.append(str(target.path))
            before = remaining
            if dry_run:
                # Simulate against the same eligibility snapshot, but reattribute shared blocks
                # to surviving paths; subtracting the first du row would overpredict reclamation.
                items = [replace(i, size=None) for i in initial if i.run.path not in removed]
                try:
                    _measure(home, items)
                except _FAILURES as exc:
                    error = f'projected disk inventory unavailable: {exc}'
            else:
                items, active, error = _scan(home, set())
            remaining = sum(i.size or 0 for i in items)
            if target.path not in failures and not error:
                reclaimed += max(0, before - remaining)
            if mode == 'idle' and time.time() - active < IDLE_SECONDS:
                break
        shown = initial if dry_run else items
        for i in shown:
            if i.run.path in failures:
                i.state, i.reason = 'protected', failures[i.run.path]
        report = {'mode': mode, 'limitBytes': SPACE_LIMIT, 'idleSeconds': idle,
                  'allocatedBytes': None if any(i.size is None for i in shown) else sum(i.size for i in shown),
                  'eligibleBytes': sum(i.size or 0 for i in shown if i.state == 'eligible'),
                  'protectedBytes': sum(i.size or 0 for i in shown if i.state != 'eligible'), 'runs': len(shown),
                  ('wouldRemove' if dry_run else 'removed'): order,
                  ('wouldReclaimBytes' if dry_run else 'reclaimedBytes'): reclaimed}
        if error:
            report['inventoryError'] = error
        if remaining > SPACE_LIMIT:
            report['spacePressure'] = f'space pressure: {remaining / 1e9:.1f} GB protected'
            report['pressureDetail'] = {'remainingBytes': remaining, 'overLimitBytes': remaining - SPACE_LIMIT,
                                       'reasons': sorted({failures.get(i.run.path) or i.reason for i in items if i.reason or i.run.path in failures})}
        if detail:
            report['detail'] = [{'path': str(i.run.path), 'kind': i.run.kind, 'component': i.run.component,
                                 'bytes': i.size, 'state': i.state, 'reason': i.reason,
                                 'ageSeconds': None if i.run.finished is None else max(0, int(now - i.run.finished))}
                                for i in shown]
        return report
