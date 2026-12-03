"""Install a provider together with a new Build of every Driver, as one registered group (DRV-6.30).

The gate names one sealed provider and every launcher is generated for it. A
Driver Build starts only under the provider that its own registration group
lists (DRV-6.24), and the group of a registered Build never changes. A
provider is therefore installed only together with Driver Builds registered
with it. The installed ``arbol-builds`` tool, made from the exact source
commit of the stable ``arbol`` candidate, runs:

``arbol-builds driver-install replace-provider <UUID> check|apply <stable candidate folders>``

with one stable candidate folder of ``arbol`` and one of each Driver in this
tool's list. It requires a completed layout-2 installation with resolved
custody and terminates no process. It registers the candidates as one group
and verifies, before anything is published, that the group of each new Driver
Build lists the new provider. Under the exclusive Build-use guards of the
installed Driver Builds, the control mutexes and the exclusive admission
leases it archives the remaining terminal custody, publishes the new gate,
launchers, acceptances and epochs together, and reopens. The state
directories and native provider files of the installed Drivers stay in place.

A Driver that the installed record names and this tool's list does not is
retired in the same installation (DRV-7.13). Its guards are held with the
others and its custody must be resolved. Its control is closed and stays
closed, its terminal custody is archived, its state directory is moved out of
the cohort's state root, and its launcher is removed after its bytes are
compared with the installed record. The new gate, installation record,
promotion and registration group do not name it. No name of a retired Driver
is written here; the installed record supplies it.

On 3 December 2026 the command took the provider candidate alone and
published a provider the installed Driver Builds were not registered with:
every Driver start was refused and left a custody-loss taint. No command puts
a previous cohort back.
"""

from __future__ import annotations

import os
from contextlib import ExitStack
from pathlib import Path
from pwd import getpwuid

from arbol_installation.paths import build_registry, installation_root, launcher_directory

from .driver_admission import (
    COMPONENTS,
    MANIFEST_LIMIT,
    Authority,
    Object,
    Refusal,
    archive_terminal,
    canonical,
    canonical_uuid,
    cohort_members,
    deployment_mutex,
    fields,
    fresh_install,
    installed_cohort,
    member_names,
    private_directory,
    publish,
    read,
    read_bytes,
    reconcile,
    sha256,
    sync_directory,
    valid_hash,
)
from .driver_first_deployment import _candidate_folders, _installed_tool, _plan, publish_cohort
from .driver_initial_install import _directory_identity
from .driver_payload import Payload, pin_payloads, registered, verify_acceptance, verify_gate
from .driver_registration import REGISTRATION_COMPONENTS, register_candidates
from .driver_replacement import RECEIPT_LIMIT, _bound_packages, _normal, _preflight, _promotion, _promotion_path
from .driver_state import _immutable, _use_current
from .launcher import BUILD_PATTERN, open_use_guard
from .service import driver_route_bytes, publish_driver_route

KIND = "driver-provider-replacement"


def _validate_receipt(value: Object, session: str) -> None:
    fields(value, "version kind session provider installed installedSha256 gateSha256 after promotionSha256")
    if (value["kind"] != KIND or value["session"] != session
            or not isinstance(value["provider"], dict) or set(value["provider"]) != {"build", "payloadSha256"}
            or not isinstance(value["provider"]["build"], str)
            or BUILD_PATTERN.fullmatch(value["provider"]["build"]) is None
            or not valid_hash(value["provider"]["payloadSha256"])
            or not isinstance(value["installed"], dict) or value["installed"].get("phase") != "complete"
            or not isinstance(value["after"], dict) or value["after"].get("phase") != "complete"
            or any(not valid_hash(value[key]) for key in ("installedSha256", "gateSha256", "promotionSha256"))):
        raise Refusal("The provider replacement receipt is invalid.")


def _custody(authority: Authority) -> Object:
    """What `check` reports for one Driver. It reads under the control mutex and publishes nothing."""
    with authority.mutex():
        custody = reconcile(authority, persist_unknown=False)
        return {"active": custody.active, "pending": custody.pending, "unknown": custody.unknown,
                "tainted": os.path.lexists(authority.folder / "taint.json"),
                "maintenance": os.path.lexists(authority.folder / "maintenance.json")}


def _registered_provider(registry: Path, payload: Payload) -> str:
    """The `arbol` Build that the registration group of this Driver Build lists."""
    name = f"{payload.component}@{payload.build}"
    wrapper = read(registry / payload.component / payload.build / "driver-registration.json", limit=MANIFEST_LIMIT)
    digest = wrapper.get("registrationSha256")
    if not isinstance(digest, str) or not valid_hash(digest):
        raise Refusal(f"{name} has no valid registration record.")
    group_file = registry / ".driver-qualification" / "registrations" / (digest + ".json")
    rows = read(group_file, limit=MANIFEST_LIMIT).get("builds")
    listed = [row.get("build") for row in rows if isinstance(row, dict) and row.get("component") == "arbol"] \
        if isinstance(rows, list) else []
    if (sha256(read_bytes(group_file, limit=MANIFEST_LIMIT)) != digest or len(listed) != 1
            or not isinstance(listed[0], str)):
        raise Refusal(f"{name} has no valid registration group.")
    return listed[0]


def _one_group(registry: Path, packages: dict[str, Payload]) -> None:
    """The Driver's own rule (DRV-6.24), checked before anything is published: the registration group of every
    Driver Build lists the provider it is installed with."""
    provider = packages["arbol"].build
    for name in COMPONENTS:
        listed = _registered_provider(registry, packages[name])
        if listed != provider:
            raise Refusal(f"{name}@{packages[name].build} is registered with provider arbol@{listed} and starts "
                          f"under no other provider (DRV-6.24). It cannot be installed with arbol@{provider}. "
                          "Nothing was published.")


def _set_aside_state(home: Path, install: Object, row: Object) -> None:
    """Move a retired Driver's state directory out of the cohort's state root, which holds exactly the cohort's
    directories, to `driver-state/<session>.retired/<name>`. It is one rename; a repeated run finds it done."""
    name = row["component"]
    root = installation_root(home) / "driver-state"
    short = name.removeprefix("arbol-").removesuffix("-driver")
    source = root / install["session"] / short
    kept = root / (install["session"] + ".retired") / short
    if row["stateDirectory"] != str(source):
        raise Refusal(f"{name} state directory differs from the installed record.")
    if os.path.lexists(source):
        if os.path.lexists(kept) or _directory_identity(source) != row["stateDirectoryIdentity"]:
            raise Refusal(f"{name} state directory differs from the installed record.")
        private_directory(kept.parent, create=True)
        os.rename(source, kept)
        sync_directory(kept.parent)
        sync_directory(source.parent)
    elif not os.path.lexists(kept) or _directory_identity(kept) != row["stateDirectoryIdentity"]:
        raise Refusal(f"{name} state directory is neither in the cohort's state root nor set aside.")


def _remove_launcher(home: Path, row: Object) -> None:
    """Remove a retired Driver's launcher when its bytes are the ones the installed record names."""
    name = row["component"]
    route = launcher_directory(home) / name
    if row["launcher"] != str(route):
        raise Refusal(f"{name} launcher differs from the installed record.")
    existing = driver_route_bytes(route)
    if existing is None:
        return
    if sha256(existing[0]) != row["launcherSha256"]:
        raise Refusal(f"{name} launcher changed outside this installation.")
    publish_driver_route(route, existing, None)


def replace_provider(registry: Path, session: str, action: str, folders: list[Path]) -> Object:
    home = Path(getpwuid(os.getuid()).pw_dir)
    if registry != build_registry(home) or not canonical_uuid(session) or action not in ("check", "apply"):
        raise Refusal("Provider replacement requires the canonical stable registry and a session UUID.")
    named = _candidate_folders(folders)
    _installed_tool(named["arbol"])
    shared = private_directory(registry / ".driver-qualification")
    folder = shared / "provider-replacements"
    with deployment_mutex(registry):
        receipt = None
        if os.path.lexists(folder):
            private_directory(folder)
            try:
                receipt = read(folder / (session + ".json"), limit=RECEIPT_LIMIT)
            except FileNotFoundError:
                receipt = None
        try:
            if receipt is not None:
                _validate_receipt(receipt, session)
                recorded = receipt["installed"]
            else:
                recorded = read(shared / "fresh-install.json", limit=RECEIPT_LIMIT)
        except FileNotFoundError:
            raise Refusal("Provider replacement requires a verified layout-2 installation.") from None
        # The installed record names the cohort, also a member that this tool's list no longer holds.
        with installed_cohort(member_names(recorded.get("components"))):
            return _replace(registry, home, session, action, named, receipt)


def _replace(registry: Path, home: Path, session: str, action: str, named: dict[str, Path],
             receipt: Object | None) -> Object:
    members = cohort_members()
    authorities = [Authority(registry, name) for name in members]
    shared = authorities[0].shared
    folder = shared / "provider-replacements"
    receipt_file = folder / (session + ".json")
    evidence = folder / session
    try:
        install_raw = read_bytes(shared / "fresh-install.json", limit=RECEIPT_LIMIT)
    except FileNotFoundError:
        raise Refusal("Provider replacement requires a verified layout-2 installation.") from None
    current = fresh_install(registry)
    if (current is None or current["registrySha256"] != sha256(canonical(authorities[0].identity))
            or os.path.lexists(shared / "deployment.json")
            or os.path.lexists(shared / "fresh-preparation.json")):
        raise Refusal("Provider replacement requires a verified layout-2 installation with no other deployment.")
    if receipt is not None:
        rows = receipt["after"].get("components")
        if (not isinstance(rows, list)
                or [row.get("component") if isinstance(row, dict) else None for row in rows] != list(COMPONENTS)
                or receipt["provider"]["build"] != named["arbol"].name
                or any(row.get("build") != named[row["component"]].name for row in rows)):
            raise Refusal("Other candidates own this provider replacement.")
        return _resume(registry, home, receipt, current, authorities, action)

    if current["phase"] != "complete":
        raise Refusal("A different Driver installation or maintenance window is active.")
    gate = verify_gate(registry)
    if current["gateSha256"] != gate.digest:
        raise Refusal("The installed gate differs from the installation record.")
    old_packages = _bound_packages(registry, home, current, gate)
    old_promotion = canonical(_promotion(registry, current, old_packages))
    if (sha256(old_promotion) != current["promotionSha256"]
            or read_bytes(_promotion_path(shared, current), limit=RECEIPT_LIMIT) != old_promotion):
        raise Refusal("The installed Driver promotion changed.")
    for name in REGISTRATION_COMPONENTS:
        if int(named[name].name, 16) <= int(old_packages[name].build, 16):
            raise Refusal(f"{name}@{named[name].name} is not newer than the installed Build.")
    if action == "check":
        return {"version": 1, "phase": "check", "session": session,
                "installed": {name: payload.build for name, payload in old_packages.items()},
                "candidates": {name: named[name].name for name in REGISTRATION_COMPONENTS},
                "retired": [name for name in members if name not in COMPONENTS],
                "custody": {authority.component: _custody(authority) for authority in authorities}}
    for authority, row in zip(authorities, current["components"], strict=True):
        _preflight(authority, _normal(row))

    # Registration publishes only immutable numbered Builds, as one group; nothing selects them yet.
    packages = register_candidates([named[name] for name in REGISTRATION_COMPONENTS], registry,
                                   installed={name: old_packages[name] for name in REGISTRATION_COMPONENTS},
                                   provider=True)
    _one_group(registry, packages)
    gate_raw, after, promotion_raw, _ = _plan(registry, home, current, packages)
    private_directory(folder, create=True)
    private_directory(evidence, create=True)
    _immutable(evidence / "installed.json", install_raw, limit=RECEIPT_LIMIT)
    _immutable(evidence / "gate.json", read_bytes(shared / "gate.json"))
    _immutable(evidence / "promotion.json", promotion_raw, limit=RECEIPT_LIMIT)
    _immutable(evidence / "new-gate.json", gate_raw)
    receipt = {"version": 1, "kind": KIND, "session": session,
               "provider": {"build": packages["arbol"].build, "payloadSha256": packages["arbol"].digest},
               "installed": current, "installedSha256": sha256(install_raw), "gateSha256": sha256(gate_raw),
               "after": after, "promotionSha256": after["promotionSha256"]}
    _validate_receipt(receipt, session)
    _immutable(receipt_file, canonical(receipt), limit=RECEIPT_LIMIT)
    return _resume(registry, home, receipt, current, authorities, action)


def _resume(registry: Path, home: Path, receipt: Object, current: Object, authorities: list[Authority],
            action: str) -> Object:
    shared = authorities[0].shared
    session = receipt["session"]
    folder = shared / "provider-replacements"
    evidence = private_directory(folder / session)
    before, after = receipt["installed"], receipt["after"]
    digest = sha256(canonical(receipt))
    # Closed while the cohort is republished: no launcher admits against a staging installation record.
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
        raise Refusal("The provider replacement evidence changed.")
    packages: dict[str, Payload] = {"arbol": registered(registry, "arbol", receipt["provider"]["build"])}
    if packages["arbol"].digest != receipt["provider"]["payloadSha256"]:
        raise Refusal("The registered arbol candidate differs from the recorded provider.")
    installed = {row["component"]: row for row in before["components"]}
    new_rows = {row["component"]: row for row in after["components"]}
    if list(new_rows) != list(COMPONENTS):
        raise Refusal("The provider replacement receipt does not install this tool's Drivers.")
    for name, new in new_rows.items():
        old = installed.get(name)
        payload = registered(registry, name, new["build"])
        if (old is None or payload.digest != new["payloadSha256"]
                or any(new[key] != old[key] for key in ("stateDirectory", "stateDirectoryIdentity"))):
            raise Refusal(f"{name} differs from the Build this provider replacement installs.")
        packages[name] = payload
    _one_group(registry, packages)
    recomputed_gate, _, recomputed_promotion, sources = _plan(registry, home, before, packages)
    if recomputed_gate != gate_raw or recomputed_promotion != promotion_raw:
        raise Refusal("The candidates no longer produce the recorded gate and promotion.")
    if action == "check":
        return {"version": 1, "phase": "complete" if current == after else "recorded", "session": session,
                "provider": receipt["provider"]}
    kept = [authority for authority in authorities if authority.component in COMPONENTS]
    # A member of the installed record that this tool's list does not name (DRV-7.13).
    retired = [row for row in before["components"] if row["component"] not in COMPONENTS]

    with ExitStack() as locks:
        # The candidate Builds are pinned. The installed Driver Builds are other Builds and are held exclusively
        # below, so this process takes no shared pin of a guard that it also holds exclusively.
        locks.enter_context(pin_payloads(registry, [packages[name] for name in REGISTRATION_COMPONENTS]))
        for authority, row in zip(authorities, before["components"], strict=True):
            try:
                descriptor = open_use_guard(str(registry), authority.component, row["build"], exclusive=True)
            except BlockingIOError:
                raise Refusal(f"{authority.component} still has a running user of its installed Build. "
                              "Let it finish and run the same command again.") from None
            locks.callback(os.close, descriptor)
            _use_current(authority, row["build"], descriptor)
        for authority in authorities:
            locks.enter_context(authority.mutex())
        leases: list[int] = []
        for authority in authorities:
            try:
                lease = authority.lease(exclusive=True)
            except BlockingIOError:
                raise Refusal(f"{authority.component} still has an active admission lease. "
                              "Let it finish and run the same command again.") from None
            locks.callback(os.close, lease)
            leases.append(lease)

        if current == after:
            if read(complete_file) != finished:
                raise Refusal("The completed provider replacement receipt changed.")
            if verify_gate(registry).digest != receipt["gateSha256"]:
                raise Refusal("The installed gate differs from the provider replacement.")
            for authority in kept:
                if authority.read("control") != _normal(new_rows[authority.component]):
                    raise Refusal(f"{authority.component} left its normal admission after the provider replacement.")
                verify_acceptance(authority, packages[authority.component])
            return {**finished, "phase": "complete"}

        if current == before:
            # Every installed package, launcher and state directory is still the one the record names.
            _bound_packages(registry, home, before, verify_gate(registry))
            for authority, row in zip(authorities, before["components"], strict=True):
                _preflight(authority, _normal(row))
                # Resolved custody is the whole precondition: nothing is terminated and no taint is cleared.
                if not reconcile(authority, persist_unknown=False).resolved:
                    raise Refusal(f"{authority.component} has unresolved Driver custody. Nothing was changed.")
            publish(shared / "fresh-install.json", fence)
        for authority, lease, old in zip(authorities, leases, before["components"], strict=True):
            control = authority.read("control")
            # A retired member has no new row: its control is closed here and never reopened.
            new = new_rows.get(authority.component)
            draining = {**_normal(old), "phase": "draining", "session": session}
            if new is not None and control == _normal(new):
                continue
            if control == _normal(old):
                authority.write("control", draining)
            elif control != draining:
                raise Refusal(f"{authority.component} no longer belongs to the recorded provider replacement.")
            if (os.path.lexists(authority.folder / "archive" / "custody-pending.json")
                    or any(next(private_directory(authority.folder / name).iterdir(), None) is not None
                           for name in ("writers", "handoffs"))):
                archive_terminal(authority, lease)
        for row in retired:
            _set_aside_state(home, before, row)
        publish_cohort(registry, home, kept, before, after, packages, sources, promotion_raw,
                       old_gate_raw, gate_raw)
        for row in retired:
            _remove_launcher(home, row)
        _immutable(complete_file, canonical(finished))
        publish(shared / "fresh-install.json", after)
        return {**finished, "phase": "complete"}
