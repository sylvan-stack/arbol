"""Recover lost custody in the installed Driver cohort by terminating processes (DRV-6.27).

``arbol-builds driver-install recover-custody <UUID> check|apply`` resolves a
completed layout-2 installation in which one or more components carry a
``custody-loss`` taint or unresolved custody. It needs no new gate and no
caller disablement. Installed Builds, launchers, Driver state directories and
native provider files stay in place.
"""

from __future__ import annotations

import os
from contextlib import ExitStack
from pathlib import Path
from pwd import getpwuid

from arbol_installation.paths import build_registry

from .driver_admission import (
    COMPONENTS,
    Authority,
    Object,
    Refusal,
    archive_custody,
    canonical,
    canonical_uuid,
    custody_archive,
    decode,
    deployment_mutex,
    fields,
    fresh_install,
    private_directory,
    publish,
    read,
    read_bytes,
    reconcile,
    sha256,
    token,
    valid_hash,
    valid_token,
    validate_retired,
    verify_custody_archive,
)
from .driver_payload import pin_payloads, verify_acceptance, verify_gate
from .driver_process import identity_record
from .driver_replacement import RECEIPT_LIMIT, _acceptance, _bound_packages, _normal, _promotion, _promotion_path
from .driver_state import _immutable, _use_current
from .driver_termination import collect, terminate
from .launcher import open_use_guard

KIND = "driver-custody-recovery"
TERMINATED_LIMIT = 256 * 1024


def _optional(path: Path, *, limit: int = RECEIPT_LIMIT) -> Object | None:
    try:
        return read(path, limit=limit)
    except FileNotFoundError:
        return None


def _taint(authority: Authority, row: Object) -> str | None:
    """The digest of a custody-loss taint, possibly written before DRV-6.26."""
    try:
        raw = read_bytes(authority.folder / "taint.json")
    except FileNotFoundError:
        return None
    taint = validate_retired("taint", decode(raw))
    if (taint["component"] != authority.component or taint["epoch"] != row["epoch"]
            or taint["reason"] != "custody-loss"):
        raise Refusal(f"{authority.component} carries a taint that custody recovery does not resolve.")
    return sha256(raw)


def _affected(authority: Authority, row: Object) -> Object | None:
    if authority.read("control") != _normal(row) or os.path.lexists(authority.folder / "maintenance.json"):
        raise Refusal(f"{authority.component} already has a different maintenance operation.")
    digest = _taint(authority, row)
    if digest is None and reconcile(authority, persist_unknown=False).resolved:
        return None
    return {"component": authority.component, "epoch": row["epoch"], "nextEpoch": token(), "taintSha256": digest}


def _validate_receipt(value: Object, session: str) -> None:
    fields(value, "version kind session checkpoint installed installedSha256 components")
    rows = value["components"]
    if (value["kind"] != KIND or value["session"] != session or not valid_token(value["checkpoint"])
            or not isinstance(value["installed"], dict) or value["installed"].get("phase") != "complete"
            or not valid_hash(value["installedSha256"])
            or not isinstance(rows, list) or not rows or len(rows) > len(COMPONENTS)):
        raise Refusal("The custody recovery receipt is invalid.")
    if not all(isinstance(row, dict) and row.get("component") in COMPONENTS for row in rows):
        raise Refusal("The custody recovery receipt names an unknown component.")
    names: list[str] = [row["component"] for row in rows]
    if names != sorted(set(names)):
        raise Refusal("The custody recovery receipt names an unknown component.")
    for row in rows:
        if (set(row) != {"component", "epoch", "nextEpoch", "taintSha256"}
                or not valid_token(row["epoch"]) or not valid_token(row["nextEpoch"])
                or row["epoch"] == row["nextEpoch"]
                or (row["taintSha256"] is not None and not valid_hash(row["taintSha256"]))):
            raise Refusal("A custody recovery receipt row is invalid.")


def _after(installed: Object, rows: list[Object]) -> Object:
    epochs = {row["component"]: row["nextEpoch"] for row in rows}
    return {**installed, "components": [{**row, "epoch": epochs.get(row["component"], row["epoch"])}
                                        for row in installed["components"]]}


def _identities(value: object) -> list[Object]:
    if not isinstance(value, list):
        raise Refusal("The terminated process journal is invalid.")
    return [identity_record(item) for item in value]


def recover_custody(registry: Path, session: str, action: str) -> Object:
    home = Path(getpwuid(os.getuid()).pw_dir)
    if registry != build_registry(home) or not canonical_uuid(session) or action not in ("check", "apply"):
        raise Refusal("Installed custody recovery requires the canonical registry and a session UUID.")
    authorities = [Authority(registry, component) for component in COMPONENTS]
    shared = authorities[0].shared
    with deployment_mutex(registry), ExitStack() as locks:
        install_raw = read_bytes(shared / "fresh-install.json", limit=RECEIPT_LIMIT)
        current = fresh_install(registry, retired=True)
        gate = verify_gate(registry)
        if (current is None or current["registrySha256"] != sha256(canonical(authorities[0].identity))
                or current["gateSha256"] != gate.digest or os.path.lexists(shared / "deployment.json")
                or os.path.lexists(shared / "fresh-preparation.json")):
            raise Refusal("Custody recovery requires a verified layout-2 installation with no other deployment.")
        folder = shared / "custody-recoveries"
        receipt_file = folder / (session + ".json")
        terminated_file = folder / (session + ".terminated.json")
        complete_file = folder / (session + ".complete.json")
        receipt = None
        if os.path.lexists(folder):
            private_directory(folder)
            receipt = _optional(receipt_file)
        if receipt is not None:
            _validate_receipt(receipt, session)
            before = receipt["installed"]
            digest = sha256(canonical(receipt))
            after = _after(before, receipt["components"])
            if current not in (before, {**before, "phase": "staging", "promotionSha256": digest}, after):
                raise Refusal("A different Driver installation or maintenance window is active.")
        else:
            if action == "apply" and current["phase"] != "complete":
                raise Refusal("A different Driver installation or maintenance window is active.")
            before = current
        if before["phase"] != "complete":
            raise Refusal("A different Driver installation or maintenance window is active.")

        packages = _bound_packages(registry, home, before, gate, allow_standalone_codex=True)
        promotion = _promotion(registry, before, packages)
        raw_promotion = canonical(promotion)
        if (sha256(raw_promotion) != before["promotionSha256"]
                or read_bytes(_promotion_path(shared, before), limit=RECEIPT_LIMIT) != raw_promotion):
            raise Refusal("The installed Driver promotion changed.")
        locks.enter_context(pin_payloads(registry, [gate.provider]))
        for authority in authorities:
            package = packages[authority.component]
            try:
                descriptor = open_use_guard(str(registry), authority.component, package.build, exclusive=True)
            except BlockingIOError:
                raise Refusal(f"{authority.component} still has a running user of its installed Build.") from None
            locks.callback(os.close, descriptor)
            _use_current(authority, package.build, descriptor)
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
            package = packages[authority.component]
            if verify_acceptance(authority, package) != _acceptance(registry, promotion, gate.provider, package):
                raise Refusal(f"{authority.component} acceptance changed.")
        if (_bound_packages(registry, home, before, gate, allow_standalone_codex=True) != packages
                or fresh_install(registry, retired=True) != current):
            raise Refusal("The exact Driver installation changed under its guards.")

        if receipt is None:
            rows = [row for row in (_affected(authority, install_row) for authority, install_row
                                    in zip(authorities, before["components"], strict=True)) if row is not None]
            if not rows:
                raise Refusal("No installed Driver carries lost or unresolved custody.")
            if action == "check":
                collected = collect(registry, authorities, [gate.provider])
                return {"version": 1, "phase": "check", "session": session,
                        "affected": [row["component"] for row in rows], **collected}
            private_directory(folder, create=True)
            receipt = {"version": 1, "kind": KIND, "session": session, "checkpoint": token(),
                       "installed": before, "installedSha256": sha256(install_raw), "components": rows}
            # The installation record may predate DRV-6.26; keep its exact bytes as evidence.
            _immutable(folder / (session + ".installed.json"), install_raw)
            _immutable(receipt_file, canonical(receipt))
            digest = sha256(canonical(receipt))
            after = _after(before, rows)
        elif action == "check":
            return {"version": 1, "phase": "recorded" if current != after else "complete", "session": session,
                    "affected": [row["component"] for row in receipt["components"]],
                    **collect(registry, authorities, [gate.provider])}
        assert receipt is not None
        if sha256(read_bytes(folder / (session + ".installed.json"), limit=RECEIPT_LIMIT)) != receipt["installedSha256"]:
            raise Refusal("The preserved installation record changed.")
        binding = {"version": 1, "kind": "recovery", "session": session, "checkpoint": receipt["checkpoint"]}
        selected = {row["component"]: row for row in receipt["components"]}
        finished = {"version": 1, "kind": KIND + "-complete", "session": session, "receiptSha256": digest}

        if current == after:
            if _optional(complete_file) != finished:
                raise Refusal("The completed custody recovery receipt changed.")
            _identities(_optional(terminated_file, limit=TERMINATED_LIMIT))
            for authority, install_row in zip(authorities, after["components"], strict=True):
                if authority.read("control") != _normal(install_row):
                    raise Refusal(f"{authority.component} left its recovered normal admission.")
                if authority.component in selected:
                    verify_custody_archive(authority, binding, allow_normal=True)
            return {**finished, "phase": "complete", "affected": sorted(selected)}

        if current == before:
            publish(shared / "fresh-install.json", {**before, "phase": "staging", "promotionSha256": digest})
        for authority, install_row in zip(authorities, before["components"], strict=True):
            row = selected.get(authority.component)
            control = authority.read("control")
            normal = _normal(install_row)
            if row is None:
                if control != normal:
                    raise Refusal(f"{authority.component} left its installed admission during recovery.")
                continue
            draining = {**normal, "phase": "draining", "session": session}
            reopened = {**normal, "epoch": row["nextEpoch"]}
            if control == normal:
                authority.write("control", draining)
            elif control not in (draining, reopened):
                raise Refusal(f"{authority.component} no longer belongs to the recorded recovery.")

        terminated = _optional(terminated_file, limit=TERMINATED_LIMIT)
        if terminated is None:
            stopped = terminate(collect(registry, authorities, [gate.provider]))
            _immutable(terminated_file, canonical({"version": 1, "session": session, "terminated": stopped}))
        else:
            fields(terminated, "version session terminated")
            if terminated["session"] != session:
                raise Refusal("The terminated process journal belongs to another recovery.")
            _identities(terminated["terminated"])
            # A retry terminates anything that started from a payload since.
            terminate(collect(registry, authorities, [gate.provider]))

        for authority, lease, install_row in zip(authorities, leases, before["components"], strict=True):
            row = selected.get(authority.component)
            if row is None:
                continue
            reopened = {**_normal(install_row), "epoch": row["nextEpoch"]}
            if authority.read("control") != reopened:
                archive_custody(authority, lease, binding, taint_expected=row["taintSha256"] is not None)
                verify_custody_archive(authority, binding)
                archived = _archived_taint(authority, binding)
                if archived != row["taintSha256"]:
                    raise Refusal(f"{authority.component} custody-loss evidence changed during recovery.")
                authority.write("control", reopened)
            else:
                verify_custody_archive(authority, binding, allow_normal=True)
        _immutable(complete_file, canonical(finished))
        publish(shared / "fresh-install.json", after)
        return {**finished, "phase": "complete", "affected": sorted(selected)}


def _archived_taint(authority: Authority, binding: Object) -> str | None:
    """The digest of the taint this recovery archived, from its inventory."""
    inventory = read(custody_archive(authority, binding) / "inventory.json")
    row = next(item for item in inventory["entries"] if item["name"] == "taint.json")
    value = row["sha256"]
    return value if isinstance(value, str) else None
