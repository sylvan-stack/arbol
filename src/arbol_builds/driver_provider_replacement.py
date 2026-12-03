"""Replace the installed provider under the four installed Drivers (DRV-6.30).

The gate names one sealed provider and every launcher is generated for it, so
in-place replacement of Driver Builds (DRV-6.24) cannot deliver a provider
correction, and the first deployment (DRV-6.28) runs once. The installed
``arbol-builds`` tool, made from the exact source commit of the stable
``arbol`` candidate, runs:

``arbol-builds driver-install replace-provider <UUID> check|apply <arbol stable candidate folder>``

It requires a completed layout-2 installation with resolved custody and
terminates no process. Under the exclusive Build-use guards, the four control
mutexes and the four exclusive admission leases it archives the remaining
terminal custody, publishes the new gate, launchers, acceptances and epochs
together, and reopens. The four Driver Builds, their state directories and
native provider files stay in place.

The command refuses today. A Driver Build starts only under the provider that
its own registration group lists (DRV-6.24), and the group of a registered
Build never changes. On 3 December 2026 the command published a provider the
installed Driver Builds were not registered with: every Driver start was
refused and left a custody-loss taint. ``_registered_provider`` now stops the
command before anything is registered or published. Installing a provider
needs Driver Builds registered together with it.
"""

from __future__ import annotations

import os
from contextlib import ExitStack
from pathlib import Path
from pwd import getpwuid

from arbol_installation.paths import build_registry

from .driver_admission import (
    COMPONENTS,
    MANIFEST_LIMIT,
    Authority,
    Object,
    Refusal,
    archive_terminal,
    canonical,
    canonical_uuid,
    deployment_mutex,
    fields,
    fresh_install,
    physical,
    private_directory,
    publish,
    read,
    read_bytes,
    reconcile,
    sha256,
    valid_hash,
)
from .driver_first_deployment import _installed_tool, _plan, publish_cohort
from .driver_payload import Payload, pin_payloads, registered, verify_acceptance, verify_gate
from .driver_registration import register_candidates
from .driver_replacement import RECEIPT_LIMIT, _bound_packages, _normal, _preflight, _promotion, _promotion_path
from .driver_state import _immutable, _use_current
from .launcher import BUILD_PATTERN, open_use_guard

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


def replace_provider(registry: Path, session: str, action: str, candidate: Path) -> Object:
    home = Path(getpwuid(os.getuid()).pw_dir)
    if registry != build_registry(home) or not canonical_uuid(session) or action not in ("check", "apply"):
        raise Refusal("Provider replacement requires the canonical stable registry and a session UUID.")
    candidate = physical(candidate)
    if candidate.parent.name != "arbol" or BUILD_PATTERN.fullmatch(candidate.name) is None:
        raise Refusal("Name the stable candidate folder of the arbol provider.")
    _installed_tool(candidate)
    authorities = [Authority(registry, component) for component in COMPONENTS]
    shared = authorities[0].shared
    folder = shared / "provider-replacements"
    receipt_file = folder / (session + ".json")
    evidence = folder / session
    with deployment_mutex(registry):
        install_raw = read_bytes(shared / "fresh-install.json", limit=RECEIPT_LIMIT)
        current = fresh_install(registry)
        if (current is None or current["registrySha256"] != sha256(canonical(authorities[0].identity))
                or os.path.lexists(shared / "deployment.json")
                or os.path.lexists(shared / "fresh-preparation.json")):
            raise Refusal("Provider replacement requires a verified layout-2 installation with no other deployment.")
        receipt = None
        if os.path.lexists(folder):
            private_directory(folder)
            try:
                receipt = read(receipt_file, limit=RECEIPT_LIMIT)
            except FileNotFoundError:
                receipt = None
        if receipt is not None:
            _validate_receipt(receipt, session)
            if receipt["provider"]["build"] != candidate.name:
                raise Refusal("A different arbol candidate owns this provider replacement.")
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
        if int(candidate.name, 16) <= int(old_packages["arbol"].build, 16):
            raise Refusal(f"arbol@{candidate.name} is not newer than the installed provider Build.")
        # Before anything is registered: a kept Driver Build would refuse every start under this provider.
        for name in COMPONENTS:
            listed = _registered_provider(registry, old_packages[name])
            if listed != candidate.name:
                raise Refusal(f"{name}@{old_packages[name].build} is registered with provider arbol@{listed} and starts "
                              f"under no other provider (DRV-6.24). arbol@{candidate.name} cannot replace the provider "
                              "alone. Nothing was changed.")
        if action == "check":
            return {"version": 1, "phase": "check", "session": session,
                    "installed": {name: payload.build for name, payload in old_packages.items()},
                    "candidate": candidate.name,
                    "custody": {authority.component: _custody(authority) for authority in authorities}}
        for authority, row in zip(authorities, current["components"], strict=True):
            _preflight(authority, _normal(row))

        # Registration publishes only an immutable numbered Build; nothing selects it yet.
        updated = register_candidates([candidate], registry, installed=old_packages, provider=True)
        packages = {**old_packages, "arbol": updated["arbol"]}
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
    for old, new in zip(before["components"], after["components"], strict=True):
        payload = registered(registry, old["component"], old["build"])
        if (payload.digest != old["payloadSha256"]
                or any(new[key] != old[key] for key in ("component", "build", "payloadSha256", "stateDirectory"))):
            raise Refusal(f"{old['component']} differs from the Build this provider replacement keeps.")
        packages[old["component"]] = payload
    recomputed_gate, _, recomputed_promotion, sources = _plan(registry, home, before, packages)
    if recomputed_gate != gate_raw or recomputed_promotion != promotion_raw:
        raise Refusal("The candidate provider no longer produces the recorded gate and promotion.")
    if action == "check":
        return {"version": 1, "phase": "complete" if current == after else "recorded", "session": session,
                "provider": receipt["provider"]}

    with ExitStack() as locks:
        # Only the candidate provider is pinned. The kept Driver Builds are held exclusively below, and a shared
        # pin of the same guard in this process would refuse that.
        locks.enter_context(pin_payloads(registry, [packages["arbol"]]))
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
            for authority, row in zip(authorities, after["components"], strict=True):
                if authority.read("control") != _normal(row):
                    raise Refusal(f"{authority.component} left its normal admission after the provider replacement.")
                verify_acceptance(authority, packages[authority.component])
            return {**finished, "phase": "complete"}

        if current == before:
            bound = _bound_packages(registry, home, before, verify_gate(registry))
            if any(bound[name] != packages[name] for name in COMPONENTS):
                raise Refusal("The installed Driver packages changed before closing admission.")
            for authority, row in zip(authorities, before["components"], strict=True):
                _preflight(authority, _normal(row))
                # Resolved custody is the whole precondition: nothing is terminated and no taint is cleared.
                if not reconcile(authority, persist_unknown=False).resolved:
                    raise Refusal(f"{authority.component} has unresolved Driver custody. Nothing was changed.")
            publish(shared / "fresh-install.json", fence)
        for authority, lease, old, new in zip(authorities, leases, before["components"], after["components"],
                                               strict=True):
            control = authority.read("control")
            draining = {**_normal(old), "phase": "draining", "session": session}
            if control == _normal(new):
                continue
            if control == _normal(old):
                authority.write("control", draining)
            elif control != draining:
                raise Refusal(f"{authority.component} no longer belongs to the recorded provider replacement.")
            if (os.path.lexists(authority.folder / "archive" / "custody-pending.json")
                    or any(next(private_directory(authority.folder / name).iterdir(), None) is not None
                           for name in ("writers", "handoffs"))):
                archive_terminal(authority, lease)
        publish_cohort(registry, home, authorities, before, after, packages, sources, promotion_raw,
                       old_gate_raw, gate_raw)
        _immutable(complete_file, canonical(finished))
        publish(shared / "fresh-install.json", after)
        return {**finished, "phase": "complete"}
