"""Read-only verification of the managed Exchange deployment.

The operator composes :func:`verified_deployment` with the exclusive reopen
procedure. It must separately verify the recovery and release selection.
"""
from __future__ import annotations

import argparse
import asyncio
import fcntl
import hashlib
import json
import os
import re
import stat
import sys
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, cast
from uuid import uuid4

from recovery_release import RecoveryError, digest, selected_entry, verify_release

from arbol_installation.exchange_release import (
    RECEIPT,
    authorization_from_release,
    pairs,
    payload_digest,
    verify_authorization,
)
from arbol_installation.paths import (
    RETIRED_BUILDS_TOOL,
    launcher_directory,
    legacy_aliases,
    legacy_launchers,
    legacy_library,
    legacy_registries,
    retired_build_payloads,
    retired_build_registry,
    tool_directory,
)

ROLES = ("arbol", "arbol-trunk/steady", "arbol-trunk/trivial")
NUMBER = re.compile(r"[1-9a-f][0-9a-f]*\Z")
SHA = re.compile(r"[0-9a-f]{64}\Z")


@dataclass(frozen=True)
class VerifiedDeployment:
    release: str
    manifest: str
    inventory: dict[str, Any]
    missing_guards: tuple[str, ...] = ()


def physical(path: Path) -> None:
    info = path.lstat()
    if (path.resolve(strict=True) != path or not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.getuid() or info.st_mode & 0o022):
        raise RecoveryError("A managed deployment directory is not physical and owner controlled.")


def guarded_file(path: Path, stack: ExitStack, mode: int, *, install: bool = False,
                 create: bool = False) -> None:
    flags = (os.O_RDWR | os.O_CREAT if create else os.O_RDONLY) | os.O_NOFOLLOW | os.O_NONBLOCK
    fd = os.open(path, flags, 0o600)
    stack.callback(os.close, fd)
    before = os.fstat(fd)
    named = path.lstat()
    if (not stat.S_ISREG(before.st_mode) or before.st_uid != os.getuid() or before.st_nlink != 1
            or stat.S_IMODE(before.st_mode) not in ((0o600, 0o644) if install else (0o600,))
            or (before.st_dev, before.st_ino) != (named.st_dev, named.st_ino)):
        raise RecoveryError("A managed deployment lock is unsafe.")
    fcntl.flock(fd, mode | fcntl.LOCK_NB)
    named = path.lstat()
    if (before.st_dev, before.st_ino) != (named.st_dev, named.st_ino):
        raise RecoveryError("A managed deployment lock was replaced.")


def read_json(path: Path, expected: str) -> dict[str, Any]:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size > 1024 * 1024):
            raise RecoveryError("The deployment attachment is not a bounded private file.")
        raw = os.read(fd, 1024 * 1024 + 1)
        end, named = os.fstat(fd), path.lstat()
        if (len(raw) != info.st_size or (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
                != (end.st_dev, end.st_ino, end.st_size, end.st_mtime_ns)
                or (info.st_dev, info.st_ino) != (named.st_dev, named.st_ino)):
            raise RecoveryError("The deployment attachment changed while reading.")
    finally:
        os.close(fd)
    if hashlib.sha256(raw).hexdigest() != expected:
        raise RecoveryError("A release input differs from its pinned digest.")
    value = json.loads(raw, object_pairs_hook=pairs, parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
    if not isinstance(value, dict):
        raise RecoveryError("The deployment attachment is not an object.")
    return value


def executable_inventory(home: Path, root: Path) -> dict[str, str]:
    """Inventory every executable and symlink without following directory links."""
    result: dict[str, str] = {}
    def fail(error: OSError) -> None:
        raise RecoveryError("A managed executable tree could not be completely read.") from error

    for current, dirs, files in os.walk(root, followlinks=False, onerror=fail):
        base = Path(current)
        physical(base)
        for name in sorted(dirs + files):
            path = base / name
            info = path.lstat()
            relative = path.relative_to(home).as_posix()
            if stat.S_ISLNK(info.st_mode):
                result[relative] = "link:" + os.readlink(path)
                if name in dirs:
                    dirs.remove(name)
            elif stat.S_ISREG(info.st_mode):
                if info.st_uid != os.getuid() or info.st_nlink != 1:
                    raise RecoveryError("A managed executable tree contains an unsafe file.")
                if info.st_mode & 0o111:
                    result[relative] = digest(path)
            elif not stat.S_ISDIR(info.st_mode):
                raise RecoveryError("A managed executable tree contains a special file.")
    return result


def attachment(release_dir: Path, record: dict[str, Any], name: str, expected: str) -> dict[str, Any]:
    if (SHA.fullmatch(expected) is None or name not in record.get("inputs", [])
            or "/" in name or name in (".", "..")):
        raise RecoveryError("A pinned release input is missing.")
    path = release_dir / "inputs" / name
    return read_json(path, expected)


def writer_route(name: str) -> bool:
    return name in ("arbol", "arbol-exchanges", "arbol-trunk", "arbol-builds") or name.startswith("arbol-trunk-")


def check_retired_locations(home: Path) -> None:
    """A relocated release must account for every usable writer and launcher."""
    for base in (legacy_registries(home) / "arbol", legacy_library(home) / "stable"):
        for role in ROLES:
            if os.path.lexists(base / role):
                raise RecoveryError("A retired Exchange writer directory is still present.")
    for folder in (legacy_launchers(home), legacy_aliases(home)):
        if os.path.lexists(folder):
            physical(folder)
            if any(writer_route(path.name) for path in folder.iterdir()):
                raise RecoveryError("A retired Exchange launcher is still present.")


@contextmanager
def managed_inventory(*, allow_missing: bool = False,
                      create_guards: bool = False) -> Iterator[tuple[dict[str, Any], tuple[str, ...]]]:
    """Inventory the managed writers and hold their selection locks through use."""
    home = Path.home()
    registry = retired_build_registry(home)
    stable = retired_build_payloads(home)
    launchers = launcher_directory(home)
    tool = tool_directory(RETIRED_BUILDS_TOOL, home)
    with ExitStack() as stack:
        for root in (home, registry, stable, launchers, tool):
            physical(root)
        guarded_file(tool / ".install.lock", stack, fcntl.LOCK_SH, install=True)
        missing: list[str] = []
        for role in ROLES:
            physical(registry / role)
            physical(stable / role)
            guard = registry / role / ".stable-promotion.lock"
            if allow_missing and not os.path.lexists(guard):
                missing.append(role)
            else:
                guarded_file(guard, stack, fcntl.LOCK_SH, create=create_guards)
        payloads: list[dict[str, str]] = []
        executables: dict[str, str] = {}
        for role in ROLES:
            for base, installed in ((stable / role, True), (registry / role, False)):
                for path in sorted(base.iterdir()):
                    if not NUMBER.fullmatch(path.name):
                        if path.name in (".uses", ".writers") and not installed:
                            continue
                        if path.is_dir() and not path.is_symlink():
                            if executable_inventory(home, path):
                                raise RecoveryError("An unknown managed path contains executable entries.")
                        elif path.is_symlink() or (path.is_file() and path.stat().st_mode & 0o111):
                            raise RecoveryError("An unknown managed executable path is present.")
                        continue
                    physical(path)
                    if installed:
                        guarded_file(path / "use.lock", stack, fcntl.LOCK_SH)
                        payloads.append({"role": role, "build": path.name,
                                         "path": path.relative_to(home).as_posix(),
                                         "sha256": payload_digest(path)})
                    else:
                        found = executable_inventory(home, path)
                        if found:
                            guarded_file(base / ".uses" / path.name, stack, fcntl.LOCK_SH)
                            executables.update(found)
        routes: dict[str, str] = {}
        check_retired_locations(home)
        for path in sorted(launchers.iterdir()):
            if not writer_route(path.name):
                continue
            key = path.relative_to(home).as_posix()
            if path.is_symlink():
                routes[key] = "link:" + os.readlink(path)
            else:
                raw, mode = selected_entry(path)
                routes[key] = f"{hashlib.sha256(raw).hexdigest()}:{mode:o}"
        yield {"format": 1, "payloads": payloads, "executables": executables, "routes": routes,
               "toolSha256": payload_digest(tool), "refusalSha256": None}, tuple(missing)


@contextmanager
def verified_deployment(release_dir: Path, release: str, manifest_sha256: str,
                        refusal_sha256: str | None = None, *, allow_missing: bool = False,
                        create_guards: bool = False) -> Iterator[VerifiedDeployment]:
    """Verify a pinned deployment under locks held until the caller exits.

    The caller holds the admission locks through the authoritative state write.
    """
    from archive_volume import require_archive

    archive = require_archive()
    record, actual = verify_release(release_dir, release, archive=archive)
    manifest = attachment(release_dir, record, "exchange-deployment.json", manifest_sha256)
    role = record.get("exchangeTransition", {}).get("role")
    if role not in ("prior", "successor"):
        raise RecoveryError("The archived release has no valid Exchange transition role.")
    refusal = None
    archived_refusal = manifest.get("refusalSha256")
    if refusal_sha256 is not None and refusal_sha256 != archived_refusal:
        raise RecoveryError("The archived refusal evidence differs from its pin.")
    if archived_refusal is not None:
        if role != "successor" or not isinstance(archived_refusal, str):
            raise RecoveryError("Invalid archived successor refusal reference.")
        refusal = attachment(release_dir, record, "exchange-legacy-refusal.json", archived_refusal)
    if (set(manifest) != {"format", "payloads", "executables", "routes", "toolSha256", "refusalSha256"}
            or type(manifest["format"]) is not int or manifest["format"] != 1
            or not isinstance(manifest["payloads"], list) or not isinstance(manifest["executables"], dict)
            or not isinstance(manifest["routes"], dict) or not isinstance(manifest["toolSha256"], str)
            or SHA.fullmatch(manifest["toolSha256"]) is None):
        raise RecoveryError("The approved deployment manifest is invalid.")
    if refusal is not None and (set(refusal) != {"format", "kind", "independent", "isolated", "result", "selected", "payloads", "executables"}
            or type(refusal["format"]) is not int or refusal["format"] != 1
            or refusal["kind"] != "exchange-legacy-direct-refusal"
            or refusal["independent"] is not True or refusal["isolated"] is not True or refusal["result"] != "passed"
            or not isinstance(refusal["payloads"], list) or not isinstance(refusal["executables"], dict)):
        raise RecoveryError("The independent legacy refusal receipt is invalid.")
    with managed_inventory(allow_missing=allow_missing, create_guards=create_guards) as (observed, missing):
        if observed != {**manifest, "refusalSha256": None}:
            raise RecoveryError("The managed deployment differs from its archived inventory.")
        payloads, executables, routes = observed["payloads"], observed["executables"], observed["routes"]
        launchers = launcher_directory()
        selected = {(row["component"], row["build"]) for row in record["builds"]}
        for build in record["builds"]:
            matches = [row for row in payloads if (row["role"], row["build"]) == (build["component"], build["build"])]
            if len(matches) != 1 or matches[0]["sha256"] != build["evidence"]["installedFilesSha256"]:
                raise RecoveryError("An archived selected payload does not match the installed bytes.")
        for item in record["exchangeTransition"]["selected"]:
            for entry in item["entries"]:
                key = (launchers / entry["name"]).relative_to(Path.home()).as_posix()
                if routes.get(key) != f"{entry['sha256']}:{entry['mode']:o}":
                    raise RecoveryError("An archived stable entry differs from the installed wrapper.")
                if digest(Path(entry["interpreter"]).resolve(strict=True)) != entry["interpreterSha256"]:
                    raise RecoveryError("The installed wrapper interpreter differs from the archived identity.")
        if refusal is not None:
            chosen = [row for row in payloads if (row["role"], row["build"]) in selected]
            if refusal["selected"] != chosen:
                raise RecoveryError("The refusal receipt is not bound to the exact selected successor.")
            legacy = [row for row in payloads if (row["role"], row["build"]) not in selected]
            if refusal["payloads"] != legacy or refusal["executables"] != executables:
                raise RecoveryError("The legacy direct-writer refusal evidence does not cover the retained payloads.")
        yield VerifiedDeployment(actual, manifest_sha256, manifest, missing)


# Historical qualification labels are literal and are bound to each archived candidate.
TRUNK_JOURNEYS = {"format2-lifecycle", "legacy-drain", "pruning"}
BACKEND_JOURNEYS = {"note-replay", "interruption-rollback"}


def request(path: Path, command: str) -> dict[str, Any]:
    """Read a bounded owner-only request, rejecting duplicate or extra fields."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size > 65536):
            raise RecoveryError("The operation request is not a bounded private file.")
        raw = os.read(fd, 65537)
        after, named = os.fstat(fd), path.lstat()
        if (len(raw) != info.st_size or (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
                != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
                or (info.st_dev, info.st_ino) != (named.st_dev, named.st_ino)):
            raise RecoveryError("The operation request changed while reading.")
    finally:
        os.close(fd)
    value = json.loads(raw, object_pairs_hook=pairs, parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
    keys = {"format", "source"}
    if command != "status":
        keys |= {"schema", "historical", "prior"}
    if command in ("apply", "rollback"):
        keys |= {"session", "snapshot", "restore"}
    if command == "freeze":
        keys.add("session")
    if command == "apply":
        keys.add("successor")
        if isinstance(value, dict) and "qualificationSha256" in value:
            keys.add("qualificationSha256")
    if (not isinstance(value, dict) or set(value) != keys or type(value["format"]) is not int
            or value["format"] != 1 or not isinstance(value["source"], dict)):
        raise RecoveryError("The operation request is invalid.")
    if command != "status":
        schema = value["schema"]
        if (not isinstance(schema, dict) or set(schema) != {"revision", "compatibilityVersion"}
                or any(type(x) is not int or x < 1 for x in schema.values())):
            raise RecoveryError("The operation schema is invalid.")
        names = ("historical", "prior", "successor") if command == "apply" else ("historical", "prior")
        for key in names:
            item = value[key]
            expected = {"directory", "sha256"} if key == "historical" else {"directory", "sha256", "manifestSha256"}
            if key == "successor" and "refusalSha256" in item:
                expected.add("refusalSha256")
            if key == "prior" and command in ("prepare", "drain", "freeze") and "refusalSha256" in item:
                expected.add("refusalSha256")
            if (not isinstance(item, dict) or set(item) != expected
                    or not isinstance(item["directory"], str) or not Path(item["directory"]).is_absolute()
                    or any(not isinstance(item[k], str) or SHA.fullmatch(item[k]) is None
                           for k in expected - {"directory"})):
                raise RecoveryError("The operation request has invalid release pins.")
    if command in ("apply", "rollback", "freeze"):
        if (not isinstance(value["session"], str) or re.fullmatch(r"[0-9a-f]{32}", value["session"]) is None
                or (command != "freeze" and any(not isinstance(value[k], str) or not Path(value[k]).is_absolute()
                       for k in ("snapshot", "restore")))):
            raise RecoveryError("The operation request has invalid recovery inputs.")
    if "qualificationSha256" in value and (not isinstance(value["qualificationSha256"], str)
                                or SHA.fullmatch(value["qualificationSha256"]) is None):
        raise RecoveryError("The operation request has an invalid qualification pin.")
    from arbol_installation.admission import checked_source
    value["source"] = checked_source(value["source"])
    return cast(dict[str, Any], value)


def verify_inputs(spec: dict[str, Any], command: str) -> dict[str, dict[str, Any]]:
    """Verify the release chain, same-session recovery and any historical request pins."""
    from archive_volume import require_archive
    from recovery import verify_recovery

    archive = require_archive()
    records: dict[str, dict[str, Any]] = {}
    for name in (("historical", "prior", "successor") if command == "apply" else ("historical", "prior")):
        item = spec[name]
        records[name], _ = verify_release(Path(item["directory"]), item["sha256"], archive=archive)
    prior_transition = records["prior"].get("exchangeTransition", {})
    forward = (spec["prior"]["sha256"] == spec["historical"]["sha256"]
               and prior_transition.get("role") == "successor")
    if not forward and (prior_transition.get("role") != "prior"
                        or prior_transition.get("admissionRelease") != spec["historical"]["sha256"]
                        or prior_transition.get("admissionReleaseDirectory") != spec["historical"]["directory"]):
        raise RecoveryError("The prior and historical admission evidence differ.")
    if command == "rollback" and forward:
        raise RecoveryError("A format-2 predecessor cannot be used as a format-1 rollback.")
    if command in ("apply", "rollback"):
        verify_recovery(Path(spec["snapshot"]), Path(spec["restore"]), source=spec["source"], schema=spec["schema"],
                        release_sha256=spec["prior"]["sha256"], maintenance_session=spec["session"])
    if command != "apply":
        return records
    transition = records["successor"].get("exchangeTransition", {})
    if (transition.get("role") != "successor" or transition.get("admissionRelease") != spec["historical"]["sha256"]
            or transition.get("admissionReleaseDirectory") != spec["historical"]["directory"]):
        raise RecoveryError("The successor and historical admission evidence differ.")
    if "qualificationSha256" not in spec:
        return records
    qualification = transition.get("qualification", {})
    if qualification.get("sha256") != spec["qualificationSha256"]:
        raise RecoveryError("The successor qualification is not independently approved.")
    qualified = read_json(Path(spec["successor"]["directory"]) / qualification["path"], spec["qualificationSha256"])
    builds = {row["component"]: row["build"] for row in records["successor"]["builds"]}
    journeys = qualified.get("journeys")
    if not isinstance(journeys, list):
        raise RecoveryError("The successor qualification lacks required journeys.")
    passed = {(row["component"], row["build"], row["name"]) for row in journeys
              if isinstance(row, dict) and row.get("passed") is True
              and all(isinstance(row.get(k), str) for k in ("component", "build", "name"))}
    required = {(role, builds[role], name) for role in ("arbol-trunk/steady", "arbol-trunk/trivial")
                for name in TRUNK_JOURNEYS}
    required |= {("arbol", builds["arbol"], name) for name in BACKEND_JOURNEYS}
    if not required <= passed:
        raise RecoveryError("The approved qualification lacks required passing journeys.")
    return records


def stage(folder: int, data: bytes, release: str) -> str:
    """Atomically replace only the compact owner-only authorization."""
    checksum = hashlib.sha256(data).hexdigest()
    name = ".exchange-authorization-" + uuid4().hex
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=folder)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, RECEIPT, src_dir_fd=folder, dst_dir_fd=folder)
        os.fsync(folder)
    finally:
        try:
            os.unlink(name, dir_fd=folder)
        except FileNotFoundError:
            pass
    verify_authorization(folder, checksum, release)
    return checksum


def operate(spec: dict[str, Any], command: Literal["prepare", "status", "drain", "freeze", "apply", "rollback"]) -> dict[str, str]:
    from arbol_backend.exchange_context import context
    from arbol_backend.exchange_drain import GuardedSelection, begin_maintenance, freeze, inspect_database, reopen
    from arbol_installation.admission import GATE, directory, lock, read_state, runtime_folder

    role = "successor" if command == "apply" else "prior"
    with directory(runtime_folder()) as folder, lock(folder, GATE, fcntl.LOCK_SH):
        state = read_state(folder)
        if state.source != spec["source"]:
            raise RecoveryError("Admission belongs to a different database target.")
        if command == "status":
            if state.phase == "normal" and state.exchange_authorization is not None:
                if state.release is None:
                    raise RecoveryError("The active authorization has no release.")
                verify_authorization(folder, state.exchange_authorization, state.release)
            return {"status": state.phase, "release": state.release or ""}
        if command in ("prepare", "drain"):
            allowed = ("normal",) if command == "prepare" else ("normal", "draining", "exclusive")
            if (state.phase not in allowed or state.release != spec["historical"]["sha256"]
                    or (state.phase != "normal" and state.session is None)):
                raise RecoveryError("The selected prior admission release or session cannot be verified.")
            if state.exchange_authorization is not None:
                verify_authorization(folder, state.exchange_authorization, state.release)
        elif command == "freeze":
            if state.phase not in ("draining", "exclusive") or state.session != spec["session"]:
                raise RecoveryError("Freeze requires the exact maintenance session.")
            if state.release != spec["historical"]["sha256"]:
                raise RecoveryError("The historical admission release changed.")
        elif state.phase == "normal":
            if state.release != spec[role]["sha256"]:
                raise RecoveryError("A different release is already active.")
            if state.exchange_authorization is not None:
                verify_authorization(folder, state.exchange_authorization, state.release)
            elif role == "successor":
                raise RecoveryError("The active successor lacks authorization.")
            return {"status": "active", "release": state.release}
        elif state.phase != "exclusive" or state.session != spec["session"]:
            raise RecoveryError("The operation requires the same exclusive session.")
    records = verify_inputs(spec, command)
    item = spec[role]
    selected_record = records[role]
    package = (retired_build_payloads() / "arbol"
               / next(row["build"] for row in selected_record["builds"] if row["component"] == "arbol"))
    ctx = context(package, {})
    if asyncio.run(inspect_database(ctx, spec["source"], idle=False)) != spec["schema"]:
        raise RecoveryError("The installed schema differs from the request.")
    if command in ("prepare", "drain", "freeze"):
        with verified_deployment(Path(item["directory"]), item["sha256"], item["manifestSha256"],
                                 item.get("refusalSha256"), allow_missing=command == "prepare",
                                 create_guards=command == "drain") as deployment:
            if command == "prepare":
                return {"status": "guards_missing" if deployment.missing_guards else "prepared",
                        "release": item["sha256"], "missingGuards": ",".join(deployment.missing_guards)}
            if command == "drain":
                session = begin_maintenance(spec["source"], runtime=ctx.identity.folder)
                if state.phase != "normal" and session != state.session:
                    raise RecoveryError("The existing maintenance session changed during drain.")
            else:
                session = freeze(ctx, spec["source"], spec["session"])
            with directory(ctx.identity.folder) as folder, lock(folder, GATE, fcntl.LOCK_SH):
                closed = read_state(folder)
                if (closed.source != spec["source"] or closed.session != session
                        or closed.release != spec["historical"]["sha256"]
                        or closed.phase not in (("draining", "exclusive") if command == "drain" else ("exclusive",))):
                    raise RecoveryError("The resulting maintenance state differs from the request.")
            return {"status": closed.phase, "release": closed.release or "", "session": session}

    @contextmanager
    def selection(folder: int, current: Any) -> Iterator[GuardedSelection]:
        if current.session != spec["session"] or current.source != spec["source"]:
            raise RecoveryError("The exclusive session changed.")
        checked = verify_inputs(spec, command)
        if checked != records:
            raise RecoveryError("The archived release evidence changed.")
        if current.release != spec["historical"]["sha256"]:
            raise RecoveryError("The historical admission release changed.")
        if current.exchange_authorization is not None:
            if role == "prior":
                raise RecoveryError("Prior rollback is unavailable after successor activation.")
            old = authorization_from_release(checked["historical"], current.release)
            if hashlib.sha256(old).hexdigest() != current.exchange_authorization:
                raise RecoveryError("The active authorization differs from its archived release.")
            new = authorization_from_release(checked["successor"], item["sha256"])
            try:
                verify_authorization(folder, current.exchange_authorization, current.release)
            except (OSError, ValueError, TypeError, KeyError, RecursionError):
                verify_authorization(folder, hashlib.sha256(new).hexdigest(), item["sha256"])
        elif checked["prior"].get("exchangeTransition", {}).get("role") == "successor":
            raise RecoveryError("The active successor commitment is missing.")
        with verified_deployment(Path(item["directory"]), item["sha256"], item["manifestSha256"],
                                 item.get("refusalSha256")):
            authorization = None
            if role == "successor":
                data = authorization_from_release(checked["successor"], item["sha256"])
                authorization = stage(folder, data, item["sha256"])
            yield GuardedSelection(cast(Literal["prior", "successor"], role), spec["source"], spec["session"],
                                   current.generation, current.release, item["sha256"], authorization)

    reopen(ctx, spec["source"], spec["session"], release=item["sha256"], schema=spec["schema"],
           verify_selection=selection)
    return {"status": "reopened", "release": item["sha256"]}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "status", "drain", "freeze", "apply", "rollback"))
    parser.add_argument("--request", type=Path, required=True)
    args = parser.parse_args()
    try:
        result = operate(request(args.request, args.command), args.command)
    except Exception:
        print("Exchange transition refused: required evidence or the maintenance session could not be verified.",
              file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
