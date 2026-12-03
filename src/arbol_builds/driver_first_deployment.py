"""First closed deployment from a candidate provider (DRV-6.28).

When the installed provider predates DRV-6.26 and DRV-6.27, it refuses every
installation while the cohort carries custody-loss taints. The installed
``arbol-builds`` tool, made from the exact source commit of the stable
``arbol`` candidate that implements them, runs this deployment once against
the canonical registry:

``arbol-builds driver-install first-deployment <UUID> check|apply <stable candidate folders>``

It takes one stable candidate folder of Arbol and one of each Driver. It
verifies the installed gate, installation record and selected Driver Builds
by digest, registers itself with the Driver candidates that write the
DRV-6.26 record shapes, closes every Driver, terminates the old
processes and archives their custody (DRV-6.27), then publishes the new gate,
launchers, acceptances and installation record and reopens with new epochs.
The new launchers are written in ``~/.arbol/bin`` (ARC-5.14), also when the
installed record names the retired ``~/Applications/Arbol/bin``; the old
launchers there are left for the relocation's archive.
No mixed cohort ever runs. Afterwards every operation uses the installed
provider. Driver state directories and native provider files stay in place.
"""

from __future__ import annotations

import json
import os
import stat
from collections.abc import Callable
from contextlib import ExitStack
from pathlib import Path
from pwd import getpwuid

from arbol_installation.paths import build_registry, launcher_directory, legacy_launchers, prepare_private

from .driver_admission import (
    COMPONENTS,
    Authority,
    Object,
    Refusal,
    archive_custody,
    canonical,
    canonical_uuid,
    decode,
    deployment_mutex,
    fields,
    fresh_install,
    physical,
    private_directory,
    publish,
    publish_bytes,
    read,
    read_bytes,
    registry_digests,
    relocated_registry,
    sha256,
    token,
    valid_hash,
    valid_token,
    validate_retired,
    verify_custody_archive,
)
from .driver_payload import Payload, pin_payloads, registered, resolve_provider, verify_acceptance, verify_gate
from .driver_process import identity_record
from .driver_registration import REGISTRATION_COMPONENTS, register_candidates
from .driver_replacement import (
    RECEIPT_LIMIT,
    _acceptance,
    _bound_packages,
    _normal,
    _promotion,
    _promotion_path,
    _qualification,
)
from .driver_state import _immutable, _use_current
from .driver_termination import collect, terminate
from .launcher import BUILD_PATTERN, open_use_guard
from .service import driver_launcher_source, driver_route_bytes, publish_driver_route

KIND = "driver-first-deployment"
TERMINATED_LIMIT = 256 * 1024


def _candidate_folders(folders: list[Path]) -> dict[str, Path]:
    named: dict[str, Path] = {}
    for folder in folders:
        folder = physical(folder)
        component, build = folder.parent.name, folder.name
        if component not in REGISTRATION_COMPONENTS or BUILD_PATTERN.fullmatch(build) is None or component in named:
            raise Refusal("Name one stable candidate folder for Arbol and for each Driver.")
        named[component] = folder
    if set(named) != set(REGISTRATION_COMPONENTS):
        raise Refusal("Name one stable candidate folder for Arbol and for each Driver.")
    return named


def _installed_record(path: Path, limit: int = 4096) -> bytes:
    """The installer's nonsecret source record, as `scripts/install_builds.py` writes it.

    The installed tool folder and its record are readable by everyone (0755 and 0644), so the
    Driver-state rule of a private folder does not apply; ownership, a regular file and no link do.
    """
    folder = path.parent.lstat()
    if not stat.S_ISDIR(folder.st_mode) or folder.st_uid != os.getuid() or folder.st_mode & 0o022:
        raise FileNotFoundError(path)
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(descriptor)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022
                or info.st_size > limit):
            raise FileNotFoundError(path)
        raw = os.read(descriptor, limit + 1)
        if len(raw) > limit:
            raise FileNotFoundError(path)
        return raw
    finally:
        os.close(descriptor)


def _installed_tool(folder: Path) -> str:
    """This code must be the installed arbol-builds tool, made from the candidate's exact source commit.

    The candidate Build packages only the Driver payload, not the ``driver-install``
    commands, so the tool that ``scripts/install_builds.py`` installed runs them. That
    installer records the commit in ``.arbol-builds/source.json`` beside the packages.
    """
    library = Path(__file__).resolve().parent.parent
    try:
        installed = json.loads(_installed_record(library / "source.json"))
        record = json.loads(read_bytes(folder / "build.json", limit=RECEIPT_LIMIT))
    except (FileNotFoundError, ValueError):
        raise Refusal("Run the first deployment with the arbol-builds tool installed from the arbol candidate's "
                      "source commit.") from None
    candidate = record.get("source") if isinstance(record, dict) else None
    if not isinstance(candidate, dict):
        candidate = {}
    commit = candidate.get("commit")
    if (not isinstance(installed, dict) or set(installed) != {"version", "commit", "uncommittedChanges"}
            or installed["uncommittedChanges"] is not False or not isinstance(commit, str)
            or candidate.get("uncommittedChanges") is not False or installed["commit"] != commit):
        raise Refusal("Run the first deployment with the arbol-builds tool installed from the arbol candidate's "
                      "clean source commit.")
    return commit


def _taint_digest(authority: Authority, epoch: str) -> str | None:
    try:
        raw = read_bytes(authority.folder / "taint.json")
    except FileNotFoundError:
        return None
    taint = validate_retired("taint", decode(raw))
    if taint["component"] != authority.component or taint["epoch"] != epoch:
        raise Refusal(f"{authority.component} carries a taint from another admission epoch.")
    return sha256(raw)


def _validate_receipt(value: Object, session: str) -> None:
    fields(value, "version kind session checkpoint provider installed installedSha256 gateSha256 "
                  "after promotionSha256 components")
    rows = value["components"]
    if (value["kind"] != KIND or value["session"] != session or not valid_token(value["checkpoint"])
            or not isinstance(value["provider"], dict) or set(value["provider"]) != {"build", "payloadSha256"}
            or not valid_hash(value["provider"]["payloadSha256"])
            or not isinstance(value["installed"], dict) or value["installed"].get("phase") != "complete"
            or not isinstance(value["after"], dict) or value["after"].get("phase") != "complete"
            or any(not valid_hash(value[key]) for key in ("installedSha256", "gateSha256", "promotionSha256"))
            or not isinstance(rows, list) or len(rows) != len(COMPONENTS)):
        raise Refusal("The first deployment receipt is invalid.")
    for component, row in zip(COMPONENTS, rows, strict=True):
        if (not isinstance(row, dict) or set(row) != {"component", "epoch", "taintSha256"}
                or row["component"] != component or not valid_token(row["epoch"])
                or (row["taintSha256"] is not None and not valid_hash(row["taintSha256"]))):
            raise Refusal("A first deployment receipt row is invalid.")


def _recorded_launchers(home: Path, installed: Object) -> Path:
    """The one folder the installed record's launchers are in: ~/.arbol/bin, or the retired
    ~/Applications/Arbol/bin of an installation made before 1 December 2026."""
    folders = {Path(row["launcher"]).parent for row in installed["components"]}
    if len(folders) != 1 or not folders <= {launcher_directory(home), legacy_launchers(home)}:
        raise Refusal("The installed Driver launchers are not in one known launcher folder.")
    return folders.pop()


def _plan(registry: Path, home: Path, before: Object,
          packages: dict[str, Payload]) -> tuple[bytes, Object, bytes, dict[str, bytes]]:
    """The new gate, installation record, promotion and launcher bytes for the candidate cohort, with every
    launcher in ~/.arbol/bin. The cohort is the installed rows that this tool's list names: a member that the
    provider replacement retires (DRV-6.30) gets no row."""
    provider = packages["arbol"]
    rows = [row for row in before["components"] if row["component"] in COMPONENTS]
    launchers = {row["component"]: str(launcher_directory(home) / row["component"]) for row in rows}
    sources = {row["component"]: driver_launcher_source(str(registry), row["component"], launchers[row["component"]],
                                                         provider, state_directory=Path(row["stateDirectory"]))
               for row in rows}
    gate_raw = canonical({"version": 1, "kind": "driver-gate", "providerPayloadSha256": provider.digest,
                          "components": [{"component": row["component"], "launcher": launchers[row["component"]],
                                          "launcherSha256": sha256(sources[row["component"]])}
                                         for row in rows]})
    # Published under the registry's current identity, also when the installed record names its retired path.
    identity = sha256(canonical(Authority(registry, COMPONENTS[0]).identity))
    staged = {**before, "registrySha256": identity, "gateSha256": sha256(gate_raw),
              "components": [{**row, "launcher": launchers[row["component"]], "build": packages[row["component"]].build,
                              "payloadSha256": packages[row["component"]].digest,
                              "launcherSha256": sha256(sources[row["component"]]), "epoch": token()}
                             for row in rows]}
    promotion_raw = canonical(_promotion(registry, staged, packages))
    return gate_raw, {**staged, "promotionSha256": sha256(promotion_raw)}, promotion_raw, sources


def first_deployment(registry: Path, session: str, action: str, folders: list[Path]) -> Object:
    """Only this command accepts records naming the registry's retired path, ~/Builds/registries/arbol, when the
    moved registry has their device and inode; it republishes them under the new identity (DRV-6.28, ARC-5.15)."""
    with relocated_registry():
        return _first_deployment(registry, session, action, folders)


def _first_deployment(registry: Path, session: str, action: str, folders: list[Path]) -> Object:
    home = Path(getpwuid(os.getuid()).pw_dir)
    if registry != build_registry(home) or not canonical_uuid(session) or action not in ("check", "apply"):
        raise Refusal("The first deployment requires the canonical registry and a session UUID.")
    named = _candidate_folders(folders)
    _installed_tool(named["arbol"])
    authorities = [Authority(registry, component) for component in COMPONENTS]
    shared = authorities[0].shared
    folder = shared / "first-deployments"
    receipt_file = folder / (session + ".json")
    evidence = folder / session
    with deployment_mutex(registry):
        install_raw = read_bytes(shared / "fresh-install.json", limit=RECEIPT_LIMIT)
        current = fresh_install(registry, retired=True)
        if (current is None or current["registrySha256"] not in registry_digests(authorities[0])
                or os.path.lexists(shared / "deployment.json")
                or os.path.lexists(shared / "fresh-preparation.json")):
            raise Refusal("The first deployment requires a verified layout-2 installation with no other deployment.")
        receipt = None
        if os.path.lexists(folder):
            private_directory(folder)
            for other in folder.iterdir():
                if other.name.endswith(".complete.json") and other.name != session + ".complete.json":
                    raise Refusal("The first deployment has already run; use the installed provider.")
            try:
                receipt = read(receipt_file, limit=RECEIPT_LIMIT)
            except FileNotFoundError:
                receipt = None
        if receipt is not None:
            _validate_receipt(receipt, session)
            if receipt["provider"]["build"] != named["arbol"].name:
                raise Refusal("A different arbol candidate owns this first deployment.")
            return _resume(registry, home, receipt, current, named, authorities, action)
        if action == "apply" and current["phase"] != "complete":
            raise Refusal("A different Driver installation or maintenance window is active.")
        gate = verify_gate(registry)
        if current["phase"] != "complete" or current["gateSha256"] != gate.digest:
            raise Refusal("The installed gate differs from the installation record.")
        old_packages = _bound_packages(registry, home, current, gate, allow_standalone_codex=True,
                                       launchers=_recorded_launchers(home, current))
        old_promotion = canonical(_promotion(registry, current, old_packages))
        if (sha256(old_promotion) != current["promotionSha256"]
                or read_bytes(_promotion_path(shared, current), limit=RECEIPT_LIMIT) != old_promotion):
            raise Refusal("The installed Driver promotion changed.")
        for component, candidate in named.items():
            if int(candidate.name, 16) <= int(old_packages[component].build, 16):
                raise Refusal(f"{component}@{candidate.name} is not newer than the installed Build.")
        taints = {authority.component: _taint_digest(authority, row["epoch"])
                  for authority, row in zip(authorities, current["components"], strict=True)}
        if action == "check":
            return {"version": 1, "phase": "check", "session": session,
                    "installed": {name: payload.build for name, payload in old_packages.items()},
                    "candidates": {name: path.name for name, path in named.items()},
                    "tainted": sorted(name for name, digest in taints.items() if digest is not None),
                    **collect(registry, authorities, [gate.provider])}

        # Registration publishes only immutable numbered Builds; nothing selects them yet.
        updated = register_candidates([named[name] for name in REGISTRATION_COMPONENTS], registry,
                                      installed=old_packages, provider=True)
        packages = {name: updated[name] for name in REGISTRATION_COMPONENTS}
        gate_raw, after, promotion_raw, _ = _plan(registry, home, current, packages)
        private_directory(folder, create=True)
        private_directory(evidence, create=True)
        # The installation record and gate may predate DRV-6.26; keep their exact bytes.
        _immutable(evidence / "installed.json", install_raw)
        _immutable(evidence / "gate.json", read_bytes(shared / "gate.json"))
        _immutable(evidence / "promotion.json", promotion_raw)
        _immutable(evidence / "new-gate.json", gate_raw)
        receipt = {"version": 1, "kind": KIND, "session": session, "checkpoint": token(),
                   "provider": {"build": packages["arbol"].build, "payloadSha256": packages["arbol"].digest},
                   "installed": current, "installedSha256": sha256(install_raw), "gateSha256": sha256(gate_raw),
                   "after": after, "promotionSha256": after["promotionSha256"],
                   "components": [{"component": row["component"], "epoch": row["epoch"],
                                   "taintSha256": taints[row["component"]]} for row in current["components"]]}
        _validate_receipt(receipt, session)
        _immutable(receipt_file, canonical(receipt), limit=RECEIPT_LIMIT)
        return _resume(registry, home, receipt, current, named, authorities, action)


def _resume(registry: Path, home: Path, receipt: Object, current: Object, named: dict[str, Path],
            authorities: list[Authority], action: str) -> Object:
    shared = authorities[0].shared
    session = receipt["session"]
    folder = shared / "first-deployments"
    evidence = private_directory(folder / session)
    before, after = receipt["installed"], receipt["after"]
    digest = sha256(canonical(receipt))
    fence = {**before, "phase": "staging", "promotionSha256": digest}
    finished = {"version": 1, "kind": KIND + "-complete", "session": session, "receiptSha256": digest,
                "provider": receipt["provider"]}
    complete_file = folder / (session + ".complete.json")
    if current not in (before, fence, after):
        raise Refusal("A different Driver installation or maintenance window is active.")
    if sha256(read_bytes(evidence / "installed.json", limit=RECEIPT_LIMIT)) != receipt["installedSha256"]:
        raise Refusal("The preserved installation record changed.")
    old_gate_raw = read_bytes(evidence / "gate.json")
    gate_raw = read_bytes(evidence / "new-gate.json")
    promotion_raw = read_bytes(evidence / "promotion.json", limit=RECEIPT_LIMIT)
    if (sha256(old_gate_raw) != before["gateSha256"] or sha256(gate_raw) != receipt["gateSha256"]
            or sha256(promotion_raw) != after["promotionSha256"]):
        raise Refusal("The first deployment evidence changed.")
    packages: dict[str, Payload] = {}
    old_builds = {row["component"]: row["build"] for row in before["components"]}
    for name in REGISTRATION_COMPONENTS:
        build = receipt["provider"]["build"] if name == "arbol" else next(
            row["build"] for row in after["components"] if row["component"] == name)
        if named[name].name != build:
            raise Refusal(f"{name} candidate differs from the recorded first deployment.")
        packages[name] = registered(registry, name, build)
    if packages["arbol"].digest != receipt["provider"]["payloadSha256"]:
        raise Refusal("The registered arbol candidate differs from the recorded provider.")
    recomputed_gate, _, recomputed_promotion, sources = _plan(registry, home, before, packages)
    if recomputed_gate != gate_raw or recomputed_promotion != promotion_raw:
        raise Refusal("The candidate cohort no longer produces the recorded gate and promotion.")
    # The old provider runs the Drivers until the new gate is published, the candidate after.
    providers = [resolve_provider(registry, decode(old_gate_raw)["providerPayloadSha256"]), packages["arbol"]]
    if action == "check":
        return {"version": 1, "phase": "complete" if current == after else "recorded", "session": session,
                "provider": receipt["provider"], **collect(registry, authorities, providers)}
    binding = {"version": 1, "kind": "deployment", "session": session, "checkpoint": receipt["checkpoint"]}
    terminated_file = folder / (session + ".terminated.json")

    with ExitStack() as locks:
        locks.enter_context(pin_payloads(registry, list(packages.values())))
        for authority in authorities:
            build = old_builds[authority.component]
            try:
                descriptor = open_use_guard(str(registry), authority.component, build, exclusive=True)
            except BlockingIOError:
                raise Refusal(f"{authority.component} still has a running user of its installed Build.") from None
            locks.callback(os.close, descriptor)
            _use_current(authority, build, descriptor)
        for authority in authorities:
            locks.enter_context(authority.mutex())
        leases: list[int] = []
        for authority in authorities:
            try:
                lease = authority.lease(exclusive=True)
            except BlockingIOError:
                raise Refusal(f"{authority.component} still has an active admission lease.") from None
            locks.callback(os.close, lease)
            leases.append(lease)

        if current == after:
            if read(complete_file) != finished:
                raise Refusal("The completed first deployment receipt changed.")
            if verify_gate(registry).digest != receipt["gateSha256"]:
                raise Refusal("The installed gate differs from the first deployment.")
            for authority, row in zip(authorities, after["components"], strict=True):
                if authority.read("control") != _normal(row):
                    raise Refusal(f"{authority.component} left its deployed normal admission.")
                verify_custody_archive(authority, binding, allow_normal=True)
                verify_acceptance(authority, packages[authority.component])
            return {**finished, "phase": "complete"}

        if current == before:
            publish(shared / "fresh-install.json", fence)
        for authority, old, new in zip(authorities, before["components"], after["components"], strict=True):
            control = authority.read("control")
            draining = {**_normal(old), "phase": "draining", "session": session}
            if control == _normal(old):
                authority.write("control", draining)
            elif control not in (draining, _normal(new)):
                raise Refusal(f"{authority.component} no longer belongs to the recorded first deployment.")

        try:
            journal = read(terminated_file, limit=TERMINATED_LIMIT)
        except FileNotFoundError:
            stopped = terminate(collect(registry, authorities, providers))
            _immutable(terminated_file, canonical({"version": 1, "session": session, "terminated": stopped}),
                       limit=TERMINATED_LIMIT)
        else:
            fields(journal, "version session terminated")
            if journal["session"] != session or not isinstance(journal["terminated"], list):
                raise Refusal("The terminated process journal is invalid.")
            for identity in journal["terminated"]:
                identity_record(identity)
            terminate(collect(registry, authorities, providers))

        for authority, lease, old, row in zip(authorities, leases, before["components"], receipt["components"],
                                               strict=True):
            if authority.read("control") == {**_normal(old), "phase": "draining", "session": session}:
                archive_custody(authority, lease, binding, taint_expected=row["taintSha256"] is not None)
                verify_custody_archive(authority, binding)

        publish_cohort(registry, home, authorities, before, after, packages, sources, promotion_raw,
                       old_gate_raw, gate_raw,
                       reopened=lambda authority: verify_custody_archive(authority, binding, allow_normal=True))
        _immutable(complete_file, canonical(finished))
        publish(shared / "fresh-install.json", after)
        return {**finished, "phase": "complete"}


def publish_cohort(registry: Path, home: Path, authorities: list[Authority], before: Object, after: Object,
                   packages: dict[str, Payload], sources: dict[str, bytes], promotion_raw: bytes,
                   old_gate_raw: bytes, gate_raw: bytes, *,
                   reopened: Callable[[Authority], object] | None = None) -> None:
    """Under every cohort guard and a closed installation record: publish the promotion, acceptances, launchers and
    gate of ``after``, then reopen its Drivers with their new epochs.

    Each write compares exact bytes first, so an interrupted publication is repeated here. The first deployment
    (DRV-6.28) and the provider replacement (DRV-6.30) share it. ``reopened`` runs for each Driver right after its
    control is published.
    """
    shared = authorities[0].shared
    acceptances = private_directory(shared / "acceptances")
    _immutable(private_directory(shared / "promotions") / (after["promotionSha256"] + ".json"), promotion_raw)
    promotion = decode(promotion_raw, limit=RECEIPT_LIMIT)
    for authority in authorities:
        acceptance = _acceptance(registry, promotion, packages["arbol"], packages[authority.component])
        _immutable(acceptances / (sha256(canonical(acceptance)) + ".json"), canonical(acceptance))
        authority.write("qualification", _qualification(authority.component, acceptance))
    for row in after["components"]:
        route = Path(row["launcher"])
        desired = (sources[row["component"]], 0o755)
        existing = driver_route_bytes(route)
        old = next(item for item in before["components"] if item["component"] == row["component"])
        if existing != desired:
            if Path(old["launcher"]) != route:
                # Recorded in the retired folder: the new launcher is written beside no other.
                if existing is not None:
                    raise Refusal(f"{row['component']} launcher changed outside this deployment.")
                prepare_private(route.parent, home)
            elif existing is None or sha256(existing[0]) != old["launcherSha256"]:
                raise Refusal(f"{row['component']} launcher changed outside this deployment.")
            publish_driver_route(route, existing, desired)
    gate_path = shared / "gate.json"
    if read_bytes(gate_path) not in (old_gate_raw, gate_raw):
        raise Refusal("The installed gate changed outside this deployment.")
    publish_bytes(gate_path, gate_raw)
    if verify_gate(registry).digest != after["gateSha256"]:
        raise Refusal("The published gate does not verify.")
    for authority, row in zip(authorities, after["components"], strict=True):
        payload = packages[authority.component]
        if verify_acceptance(authority, payload) != _acceptance(registry, promotion, packages["arbol"], payload):
            raise Refusal(f"{authority.component} acceptance does not verify.")
        authority.write("control", _normal(row))
        if reopened is not None:
            reopened(authority)
    if _bound_packages(registry, home, after, verify_gate(registry), allow_standalone_codex=True) != packages:
        raise Refusal("The deployed Driver cohort does not verify.")
