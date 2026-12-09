"""Identity-bound registry of disposable Build output. A name is never ownership evidence."""

import hashlib
import json
import math
import os
import re
import sqlite3
import stat
import time
import uuid
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

from arbol_installation.build_output import contains_path
from arbol_installation.paths import BUILDS_TOOL, build_workspaces, tool_state

from .config import component_name

WORKSPACE, CANDIDATE, FORESTER, RELEASED = "workspace", "candidate", "forester", "released"
LEASES = {WORKSPACE: "use.lock", CANDIDATE: "use.lock", FORESTER: ".forester-lease"}
RUN_ID = re.compile(r"[0-9a-f]{32}")
RELEASED_QUEUE = ".arbol-released"
MAX_HOLD_MINUTES = 60
_RUNS_TABLE = """
CREATE TABLE IF NOT EXISTS runs (
    path TEXT PRIMARY KEY, kind TEXT NOT NULL, component TEXT NOT NULL,
    inode INTEGER, birth INTEGER,
    created REAL NOT NULL, finished REAL, outcome TEXT, hold_minutes INTEGER
);
"""
_SCHEMA = _RUNS_TABLE + """
CREATE TABLE IF NOT EXISTS activity (id INTEGER PRIMARY KEY CHECK (id = 1), touched REAL NOT NULL);
CREATE TABLE IF NOT EXISTS bindings (path TEXT PRIMARY KEY, parents TEXT NOT NULL, evidence TEXT, digest TEXT);
CREATE TABLE IF NOT EXISTS producers (path TEXT PRIMARY KEY, pid INTEGER NOT NULL);
"""
Identity = tuple[int, int]


@dataclass(frozen=True)
class Run:
    path: Path
    kind: str
    component: str
    identity: Identity | None
    created: float
    finished: float | None
    outcome: str | None
    hold_minutes: int | None
    parents: str | None = None
    evidence: str | None = None
    digest: str | None = None


def identity(info: os.stat_result) -> Identity:
    return info.st_ino, round(info.st_birthtime * 1_000_000_000)


def _physical(path: Path, *, private_mode: bool = False) -> os.stat_result:
    info = path.lstat()
    if (path.resolve(strict=True) != path or not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
            or info.st_mode & (0o077 if private_mode else 0o022)):
        raise ValueError(f"Unsafe Build directory: {path}")
    return info


def private(path: Path) -> os.stat_result:
    return _physical(path, private_mode=True)


def _parents(home: Path, path: Path) -> str:
    parts = path.parent.relative_to(home).parts
    parent = home
    ids = [identity(_physical(home))]
    for name in parts:
        parent /= name
        ids.append(identity(_physical(parent)))
    return json.dumps(ids)


def _mkdir(home: Path, path: Path) -> None:
    parent = home
    _physical(parent)
    for name in path.relative_to(home).parts:
        parent /= name
        parent.mkdir(mode=0o700, exist_ok=True)
        _physical(parent)
    private(path)


def state_folder(home: Path) -> Path:
    folder = tool_state(BUILDS_TOOL, home)
    _mkdir(home, folder)
    return folder


def _dbfile(path: Path) -> None:
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
            or info.st_mode & 0o022 or path.resolve(strict=True) != path):
        raise ValueError(f"Unsafe Build database: {path}")


@contextmanager
def _reader(home: Path, path: Path) -> Iterator[sqlite3.Connection | None]:
    try:
        _parents(home, path)
        private(path.parent)
        _dbfile(path)
    except FileNotFoundError:
        yield None
        return
    # These registries use rollback journals. Refuse WAL rather than allow SQLite's
    # read-only WAL connection to create a shared-memory file during status.
    with path.open('rb') as stream:
        if stream.read(20)[18:20] == b'\x02\x02':
            raise ValueError(f"Cannot inspect WAL database without side effects: {path}")
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=5)) as db:
        db.execute('BEGIN')
        yield db


@contextmanager
def database(home: Path) -> Iterator[sqlite3.Connection]:
    path = state_folder(home) / 'workspaces.sqlite3'
    if os.path.lexists(path):
        _dbfile(path)
    with closing(sqlite3.connect(path, timeout=5)) as db:
        db.executescript(_SCHEMA)
        _drop_volume_numbers(db)
        with db:
            yield db


def _has_volume_numbers(db: sqlite3.Connection) -> bool:
    return any(column[1] == 'device' for column in db.execute('PRAGMA table_info(runs)'))


def _drop_volume_numbers(db: sqlite3.Connection) -> None:
    """A registry written by an earlier version holds a volume number beside each inode."""
    if not _has_volume_numbers(db):
        return
    with db:
        db.execute('BEGIN IMMEDIATE')
        if not _has_volume_numbers(db):
            return
        for path, parents in db.execute('SELECT path,parents FROM bindings').fetchall():
            folders = [folder[-2:] for folder in json.loads(parents)]
            db.execute('UPDATE bindings SET parents=? WHERE path=?', (json.dumps(folders), path))
        # The earlier table carries a constraint on the column, so the rows move to a new table.
        db.execute('ALTER TABLE runs RENAME TO earlier_runs')
        db.execute(_RUNS_TABLE)
        db.execute('INSERT INTO runs SELECT path,kind,component,inode,birth,created,finished,outcome,hold_minutes '
                   'FROM earlier_runs')
        db.execute('DROP TABLE earlier_runs')
        db.execute('DROP TABLE IF EXISTS roots')


def mark_activity(db: sqlite3.Connection) -> None:
    db.execute('INSERT INTO activity VALUES (1, ?) ON CONFLICT(id) DO UPDATE SET touched = MAX(touched, excluded.touched)',
               (time.time(),))


def last_activity(db: sqlite3.Connection) -> float:
    return db.execute('SELECT MAX(moment) FROM (SELECT touched AS moment FROM activity UNION ALL '
                      "SELECT MAX(created) FROM runs UNION ALL SELECT MAX(finished) FROM runs WHERE outcome != 'abandoned-unarchived')").fetchone()[0] or 0


def runs(db: sqlite3.Connection, path: Path | None = None) -> list[Run]:
    bound = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='bindings'").fetchone()
    fields = 'b.parents,b.evidence,b.digest' if bound else 'NULL,NULL,NULL'
    join = ' LEFT JOIN bindings b ON b.path=r.path' if bound else ''
    rows = db.execute('SELECT r.path,kind,component,inode,birth,created,finished,outcome,hold_minutes,'
                      + fields + ' FROM runs r' + join + (' WHERE r.path=?' if path else ''), (str(path),) if path else ())
    return [Run(Path(p), k, c, None if i is None else (i, b), *rest) for p, k, c, i, b, *rest in rows]


def snapshot(home: Path) -> tuple[list[Run], float]:
    with _reader(home, tool_state(BUILDS_TOOL, home) / 'workspaces.sqlite3') as db:
        return (runs(db), last_activity(db)) if db is not None else ([], 0)


def _insert(db: sqlite3.Connection, run: Run) -> None:
    db.execute('INSERT INTO runs (path,kind,component,inode,birth,created,finished,outcome,hold_minutes) '
               'VALUES (?,?,?,?,?,?,?,?,?)', (str(run.path), run.kind, run.component, *(run.identity or (None, None)),
                                              run.created, run.finished, run.outcome, run.hold_minutes))
    db.execute('INSERT INTO bindings VALUES (?,?,?,?)', (str(run.path), run.parents, run.evidence, run.digest))


def forget(db: sqlite3.Connection, run: Run) -> None:
    if runs(db, run.path) == [run]:
        db.execute('DELETE FROM runs WHERE path=?', (str(run.path),))
        db.execute('DELETE FROM bindings WHERE path=?', (str(run.path),))
        db.execute('DELETE FROM producers WHERE path=?', (str(run.path),))


def verify(home: Path, run: Run) -> os.stat_result:
    if run.kind == WORKSPACE:
        if run.path.parent != build_workspaces(home) or not RUN_ID.fullmatch(run.path.name):
            raise ValueError('not a workspace path')
        component_name(run.component)
        private(run.path.parent)
        private(run.path.parent.parent)
    elif run.kind == RELEASED:
        if run.path.parent != home / 'Builds' / RELEASED_QUEUE or not RUN_ID.fullmatch(run.path.name):
            raise ValueError('not a released path')
        private(run.path.parent)
    elif run.kind != FORESTER or not _legacy_path(home, run.path):
        raise ValueError('not a tracked Build output path')
    if not run.parents or run.identity is None:
        raise ValueError('the registration of this Build output is incomplete')
    _parents(home, run.path)  # Refuses a parent that is linked, foreign or writable by others.
    info = run.path.lstat()
    directory = stat.S_ISDIR(info.st_mode)
    if (info.st_uid != os.getuid() or run.path.resolve(strict=True) != run.path
            or info.st_dev != run.path.parent.stat().st_dev or info.st_mode & 0o022
            or (not directory and not (run.kind == FORESTER and stat.S_ISREG(info.st_mode)))):
        raise ValueError('not the registered physical Build output')
    if run.kind == WORKSPACE:
        private(run.path)
    return info


def allocate(home: Path, component: str) -> Path:
    component_name(component)
    root = build_workspaces(home)
    _mkdir(home, root)
    private(root.parent)
    path = root / uuid.uuid4().hex
    with database(home) as db:
        run = Run(path, WORKSPACE, component, None, time.time(), None, None, None, _parents(home, path))
        _insert(db, run)
        db.execute('INSERT INTO producers VALUES (?,?)', (str(path), os.getpid()))
        mark_activity(db)
    path.mkdir(mode=0o700)
    info = private(path)
    with database(home) as db:
        if run.parents != _parents(home, path) or info.st_dev != root.stat().st_dev:
            raise ValueError('Workspace root changed during allocation.')
        if db.execute('UPDATE runs SET inode=?,birth=? WHERE path=? AND created=? AND inode IS NULL',
                      (*identity(info), str(path), run.created)).rowcount != 1:
            raise ValueError('Workspace registration changed during allocation.')
    return path


def registered(home: Path, path: Path) -> Run | None:
    if path.parent != build_workspaces(home) or not RUN_ID.fullmatch(path.name):
        return None
    with _reader(home, tool_state(BUILDS_TOOL, home) / 'workspaces.sqlite3') as db:
        rows = runs(db, path) if db is not None else []
    if rows and rows[0].kind == WORKSPACE:
        try:
            verify(home, rows[0])
            return rows[0]
        except (OSError, ValueError):
            pass
    return None


def component_runs(home: Path, component: str) -> list[Path]:
    found = []
    for run in snapshot(home)[0]:
        if run.kind == WORKSPACE and run.component == component:
            try:
                verify(home, run)
                found.append(run.path)
            except (OSError, ValueError):
                continue
    return found


def finish(home: Path, path: Path, outcome: str) -> None:
    with database(home) as db:
        db.execute('BEGIN IMMEDIATE')
        rows = runs(db, path)
        if not rows or rows[0].kind != WORKSPACE:
            raise ValueError('Not a registered workspace.')
        verify(home, rows[0])
        if db.execute('UPDATE runs SET finished=?,outcome=? WHERE path=? AND finished IS NULL',
                      (time.time(), outcome, str(path))).rowcount:
            mark_activity(db)


def hold(home: Path, path: Path, minutes: int) -> Run:
    if not 5 <= minutes <= MAX_HOLD_MINUTES:
        raise ValueError('Choose a total retention of 5 to 60 minutes from completion.')
    with database(home) as db:
        db.execute('BEGIN IMMEDIATE')
        import_legacy(db, home)
        rows = runs(db, path)
        if not rows:
            raise ValueError(f'No registered disposable Build run at {path}')
        verify(home, rows[0])
        db.execute('UPDATE runs SET hold_minutes=MAX(COALESCE(hold_minutes,0),?) WHERE path=?', (minutes, str(path)))
        mark_activity(db)
        return runs(db, path)[0]


def _legacy_path(home: Path, path: Path) -> bool:
    root = home / 'Builds'
    parts = path.relative_to(root).parts if path.is_relative_to(root) else ()
    return (len(parts) >= 2 and parts[0].casefold() != 'registries' and not any(p.startswith('.') for p in parts)
            and (parts[0].casefold() != 'sylvan-stack' or len(parts) >= 3))


def legacy_snapshot(home: Path) -> tuple[list[Run], float]:
    """Only Forester's independently recorded physical identities, never a directory-name scan."""
    found: list[Run] = []
    with _reader(home, tool_state('forester', home) / 'builds/tracking.sqlite3') as db:
        if db is None:
            return found, 0
        activity = db.execute('SELECT MAX(moment) FROM (SELECT touched AS moment FROM activity UNION ALL '
                              'SELECT MAX(captured) FROM pending UNION ALL SELECT MAX(finished) FROM outputs)').fetchone()[0] or 0
        for name, ino, birth, finished, minutes in db.execute(
                'SELECT path,inode,birth,finished,minutes FROM outputs'):
            if not isinstance(name, str) or not _legacy_path(home, path := Path(name)):
                continue
            if (not isinstance(minutes, int) or not 5 <= minutes <= MAX_HOLD_MINUTES
                    or not isinstance(finished, (int, float)) or not math.isfinite(finished)):
                continue
            try:
                run = Run(path, FORESTER, path.parent.name, (ino, birth), birth / 1e9, finished, 'unarchived',
                          minutes, _parents(home, path))
                verify(home, run)
            except (OSError, TypeError, ValueError):
                continue
            found.append(run)
    if not isinstance(activity, (float, int)) or not math.isfinite(activity):
        raise ValueError('Unverified Forester activity clock.')
    return found, activity


def legacy(home: Path) -> list[Run]:
    return legacy_snapshot(home)[0]


def import_legacy(db: sqlite3.Connection, home: Path) -> None:
    for run in legacy(home):
        existing = runs(db, run.path)
        if existing and existing[0].kind != WORKSPACE and existing[0].parents is None:
            # Supersede an old name-only import exclusively with independently proven identity.
            forget(db, existing[0])
            existing = []
        if not existing:
            _insert(db, run)


def file_digest(path: Path) -> str:
    if path.resolve(strict=True) != path:
        raise ValueError(f'Not physical evidence: {path}')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or before.st_uid != os.getuid():
            raise ValueError(f'Not an owned evidence file: {path}')
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        after = path.lstat()
        if identity(before) != identity(after) or before.st_ctime_ns != after.st_ctime_ns:
            raise ValueError(f'Evidence changed: {path}')
        return digest


def register_release(home: Path, queued_path: Path, expected_stat: os.stat_result, evidence_path: Path) -> None:
    report = evidence_path.expanduser().resolve(strict=True)
    if any(contains_path(root, {report}) for root in (home / 'Builds', build_workspaces(home))):
        raise ValueError('Release evidence is inside disposable output.')
    now = time.time()
    run = Run(queued_path, RELEASED, '', identity(expected_stat), now, now, 'released', None,
              _parents(home, queued_path), str(report), file_digest(report))
    with database(home) as db:
        verify(home, run)
        _insert(db, run)
        mark_activity(db)
