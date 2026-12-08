"""Inventory numbered stable installations using their installed selections."""

from __future__ import annotations

import fcntl
import json
import os
import re
import stat
import subprocess
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

from arbol_installation.paths import (
    browser_launcher,
    browser_support,
    builds_directory,
    launcher_directory,
    prepare_installation,
    stable_payloads,
)

from .config import NATIVE_APPLICATIONS, bundle_info, native_bundle
from .launcher import Record, deployment_failures, read_records
from .service import atomic_write, components_in

_NUMBER = re.compile(r"[1-9a-f][0-9a-f]*")
_BROWSER_NUMBER = re.compile(r"[1-9a-f][0-9a-f]{0,15}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_COMPONENT = re.compile(r"[a-z][a-z0-9-]*(?:/[a-z][a-z0-9-]*)?")

CATALOG_NAME = "stable-builds.json"
DESCRIPTIONS = {
    "arbol": "Arbol backend and CLI",
    "arbol-app": "Seqoya Lab, Elma Chat and Willo Station",
    "arbol-browser": "Arbol Browser",
    "arbol-builder-manager": "Arbol Builder Manager",
    "arbol-classifier": "Arbol classifier",
    "arbol-antigravity-driver": "Antigravity Driver",
    "arbol-claude-driver": "Claude Driver",
    "arbol-codex-driver": "Codex Driver",
    "arbol-pi-driver": "Pi Driver",
    "arbol-trunk/steady": "Steady Trunk",
    "arbol-trunk/trivial": "Trivial Trunk",
    "mycel": "Mycel indexing and retrieval CLI",
}


def _record_name(value: object, pattern: re.Pattern[str]) -> str:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise ValueError("Unrecognized Build record identity.")
    return value


def _arbol_installed(home: Path, component: str, payloads: Path) -> str | None:
    if component in NATIVE_APPLICATIONS:
        # The first bundle of a native component carries its Build number (BLD-0.34).
        info = bundle_info(native_bundle(home, component))
        if not info:
            return None
        if info.get("CFBundleIdentifier") != NATIVE_APPLICATIONS[component][0].identifier:
            raise ValueError(f"The installed {component} identity is unreadable.")
        version = int(info.get("CFBundleVersion", "0"))
        return format(version, "x") if version > 0 else None

    launcher = launcher_directory(home) / component.replace("/", "-")
    if launcher.is_symlink() or not launcher.is_file() or not os.access(launcher, os.X_OK):
        return None
    with launcher.open() as stream:
        for _ in range(3):
            line = stream.readline(4096)
            if line.startswith("# stable-payload "):
                payload = Path(line.removeprefix("# stable-payload ").strip())
                if payload.parent == payloads / component and payload.resolve() == payload and payload.is_dir():
                    return _record_name(payload.name, _NUMBER)
                break
    return None


def _read_object(path: Path) -> Record:
    if path.is_symlink():
        raise ValueError(f"Unexpected linked Build metadata: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Unreadable Build metadata: {path}")
    return data


def _timestamp(value: str) -> str:
    time = datetime.fromisoformat(value)
    if time.tzinfo is None:
        raise ValueError("Build timestamp is missing its time zone.")
    return time.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _entry(
    component: str, build: str, record: Record, *, receipt: Path | None = None,
) -> Record:
    finished = record.get("finishedAt")
    if isinstance(finished, str):
        timestamp, basis = _timestamp(finished), "buildCompleted"
    elif receipt is not None:
        timestamp = datetime.fromtimestamp(receipt.stat().st_mtime, UTC).isoformat().replace("+00:00", "Z")
        basis = "installReceipt"
    else:
        raise ValueError(f"Missing completion time for {component} Build {build}.")
    version = record.get("packageVersion", record.get("version"))
    entry = {"component": component, "build": build, "timestamp": timestamp, "timestampSource": basis}
    installed = record.get('installedAt')
    if isinstance(installed, str):
        entry['installedAt'] = _timestamp(installed)
    source = record.get('source')
    commit = source.get('commit') if isinstance(source, dict) else source
    if isinstance(commit, str) and re.fullmatch(r'[0-9a-f]{40}', commit):
        entry['sourceCommit'] = commit
    if isinstance(version, str):
        entry["version"] = version
    return entry


def _description(home: Path, component: str, record: Record) -> str:
    description = record.get("description")
    if isinstance(description, str) and description.strip():
        return description.strip()
    source = record.get("source")
    source = source if isinstance(source, dict) else {"commit": source}
    commit = source.get("commit")
    checkout = source.get("repository")
    repository = home / "repos/sylvan-stack" / component.split("/")[0]
    candidates = (Path(checkout), repository) if isinstance(checkout, str) else (repository,)
    if isinstance(commit, str) and re.fullmatch(r"[0-9a-f]{40}", commit):
        for path in dict.fromkeys(candidates):
            if not path.is_absolute() or not path.is_dir():
                continue
            try:
                result = subprocess.run(
                    ["/usr/bin/git", "-C", path, "show", "-s", "--no-show-signature", "--format=%s", commit],
                    capture_output=True, text=True, check=False, timeout=2,
                )
            except (OSError, subprocess.TimeoutExpired):
                continue
            if result.returncode == 0 and result.stdout.strip():
                return result.stdout.strip()
    return DESCRIPTIONS.get(component, component)


def installed_number(home: Path, component: str) -> str | None:
    if component == "arbol-browser":
        from .service import installed_browser_selection

        selected = installed_browser_selection(home)
        return selected["build"] if selected is not None else None
    return _arbol_installed(home, component, stable_payloads(home))


def _installed(home: Path, registries: Path) -> Iterator[tuple[Record, Record]]:
    arbol_registry = str(registries / "arbol")
    arbol_payloads = stable_payloads(home)
    from .driver_admission import fresh_install
    from .driver_payload import _registered_payload, verify_gate

    registry_path = Path(arbol_registry)
    fresh = fresh_install(registry_path)
    if fresh is not None and fresh["phase"] == "complete":
        gate = verify_gate(registry_path)
        if gate.digest != fresh["gateSha256"]:
            raise ValueError("The fresh Driver selection differs from the installed gate.")
        for row in fresh["components"]:
            component, build = row["component"], row["build"]
            fresh_record, payload = _registered_payload(registry_path, component, build)
            if payload.digest != row["payloadSha256"]:
                raise ValueError("The installed Driver package differs from the catalog selection.")
            yield _entry(component, build, fresh_record), fresh_record
    active = {row["component"] for row in fresh["components"]} if fresh is not None else set()
    for component in components_in(arbol_registry):
        if component.startswith(".") or component in active:
            continue
        _record_name(component, _COMPONENT)
        if component == "arbol-browser":
            continue
        build = _arbol_installed(home, component, arbol_payloads)
        if build is None:
            continue
        record = next((row for row in read_records(arbol_registry, component) if row["build"] == build), None)
        if record is None:
            raise ValueError(f"Missing registry record for installed {component} Build {build}.")
        yield _entry(component, build, record), record

    mycel = launcher_directory(home) / "mycel"
    if mycel.is_file():
        result = subprocess.check_output([mycel, "info"], stdin=subprocess.DEVNULL, timeout=15)
        build = _record_name(json.loads(result).get("build"), _NUMBER)
        record = _read_object(registries / "mycel" / build / "build.json")
        if record.get("build") != build:
            raise ValueError("The installed Mycel Build record has a different number.")
        yield _entry("mycel", build, record), record

    browser = browser_launcher(home)
    support = browser_support(home)
    selection = support / "selected.json"
    if browser.is_file() and selection.is_file():
        if (support / "install-transaction.json").exists():
            raise ValueError("An Arbol Browser installation is in progress.")
        selected = _read_object(selection)
        if selected.get("scope") == "rehearsal":
            return
        build = _record_name(selected.get("build"), _BROWSER_NUMBER)
        digest = _record_name(selected.get("imageSha256"), _DIGEST)
        receipt = support / "releases" / f"{build}.json"
        record = _read_object(receipt)
        if record.get("build") != build or record.get("imageSha256") != digest or _read_object(selection) != selected:
            raise ValueError("The installed Arbol Browser selection and receipt differ.")
        stable_record = registry_path / 'arbol-browser' / build / 'build.json'
        if stable_record.exists():
            stable = _read_object(stable_record)
            if stable.get('installedAt') and stable.get('productionRelease', {}).get('imageSha256') == digest:
                record = {**record, 'installedAt': stable['installedAt']}
        yield _entry("arbol-browser", build, record, receipt=receipt), record


def _key(row: Record) -> tuple[str, str]:
    if not isinstance(row, dict):
        raise ValueError("Invalid entry in stable Build metadata.")
    return _record_name(row.get("component"), _COMPONENT), _record_name(row.get("build"), _NUMBER)


def refresh(home: Path) -> Path:
    registries = builds_directory(home)
    prepare_installation(home)
    registries.mkdir(parents=True, mode=0o700, exist_ok=True)
    if registries.resolve(strict=True) != registries:
        raise ValueError("The stable registry must be a physical directory.")
    fd = os.open(registries / ".stable-catalog.lock", os.O_CREAT | os.O_NOFOLLOW | os.O_RDWR | os.O_NONBLOCK, 0o600)
    with os.fdopen(fd, "rb") as lock:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
            raise ValueError("Invalid stable catalog lock.")
        fcntl.flock(lock, fcntl.LOCK_EX)
        return _refresh(home, registries)


def read_catalog(registries: Path) -> Record:
    try:
        document = _read_object(registries / CATALOG_NAME)
    except FileNotFoundError:
        document = {"schemaVersion": 1, "builds": []}
    if document.get("schemaVersion") != 1 or not isinstance(document.get("builds"), list):
        raise ValueError("The stable Build catalog has an unsupported format.")
    for row in document["builds"]:
        _key(row)
    return document


def _refresh(home: Path, registries: Path) -> Path:
    path = registries / CATALOG_NAME
    existing = read_catalog(registries)
    rows = {_key(row): {**row, "current": False} for row in existing["builds"]}
    for entry, record in _installed(home, registries):
        key = _key(entry)
        description = rows.get(key, {}).get("description") or _description(home, key[0], record)
        rows[key] = {**entry, "description": description, "current": True}
    arbol_registry = str(registries / "arbol")
    for component in {key[0] for key in rows if key[0] != "mycel"}:
        for build, failure in deployment_failures(arbol_registry, component).items():
            if row := rows.get((component, build)):
                row["deploymentFailure"] = failure
    from .driver_admission import COMPONENTS as drivers
    from .driver_admission import read
    from .release_activation import browser_rows, driver_rows, native_rows

    selected = {component: build for (component, build), row in rows.items() if row['current']}
    for component in drivers:
        for path in (registries / 'arbol' / component).glob('*/release-install.json'):
            build = _record_name(path.parent.name, _BROWSER_NUMBER)
            receipt = read(path)
            if receipt['component'] != component or receipt['build'] != build:
                raise ValueError('Driver release receipt identity changed.')
            entry = rows.setdefault((component, build), {'component': component, 'build': build,
                'current': False, 'description': DESCRIPTIONS.get(component, component),
                'timestamp': _timestamp(receipt['installedAt']), 'timestampSource': 'installReceipt'})
            entry.update(installedAt=_timestamp(receipt['installedAt']), sourceCommit=receipt['sourceCommit'])
    restart = []
    for (component, build), row in rows.items():
        row['activationState'] = 'selected' if row['current'] else 'superseded'
        if component in drivers and int(build, 16) > int(selected.get(component, '0'), 16) and row.get('installedAt'):
            row['activationState'] = 'awaitingSelection'
    inspection_errors = []
    for component, build in sorted(selected.items()):
        try:
            if component in NATIVE_APPLICATIONS:
                restart.extend(native_rows(home, component, build))
            elif component == 'arbol-browser':
                restart.extend(browser_rows(home, build))
            elif component in drivers:
                targets = [b for (c, b), row in rows.items() if c == component and row['activationState'] == 'awaitingSelection']
                if targets:
                    restart.extend(driver_rows(home, component, build, max(targets, key=lambda b: int(b, 16))))
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            inspection_errors.append({'component': component, 'reason': str(error)})
            for previous in existing.get('restartNeeded', []):
                if previous.get('component') == component:
                    restart.append({**previous, 'actionable': False, 'actionKind': None,
                                    'reason': 'Last reported instance; current status could not be verified.'})
    ordered = sorted(rows.values(), key=lambda row: (not row["current"], row["component"], -int(row["build"], 16)))
    current = {"schemaVersion": 1, "builds": ordered, "restartNeeded": sorted(restart, key=lambda r: (r['component'], r['instance']))}
    if inspection_errors:
        current['restartInspectionErrors'] = inspection_errors
    if current == existing and path.is_file():
        return path
    data = json.dumps(current, ensure_ascii=False, indent=2) + "\n"
    atomic_write(str(path), data.encode(), durable=True)
    return path
