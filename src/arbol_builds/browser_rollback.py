"""Restore already installed signed Browser releases under the installation locks."""

import hashlib
import json
import os
import subprocess
from contextlib import ExitStack
from pathlib import Path

from .driver_admission import sync_directory
from .launcher import Record
from .service import (
    BROWSER_LAUNCHER,
    atomic_write,
    browser_document,
    browser_file,
    browser_file_digest,
    browser_lock,
    browser_private_directory,
    browser_release_receipt,
    browser_support,
    installed_browser_selection,
)

IMAGE_LIMIT = 1073741824
LAUNCHER_LIMIT = 67108864


def signed_launcher(path: Path, digest: str) -> bytes:
    subprocess.run(["/usr/bin/codesign", "--verify", "--strict", "-R", f"={BROWSER_LAUNCHER}", path], check=True)
    with browser_file(path, 0o755) as (stream, info):
        if not 1 <= info.st_size <= LAUNCHER_LIMIT:
            raise ValueError("Invalid signed Browser launcher size.")
        data = stream.read(LAUNCHER_LIMIT + 1)
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("The signed Browser launcher differs from its installed release receipt.")
    return data


def archive_launcher(home: Path) -> None:
    support = browser_support(home)
    if not os.path.lexists(support / "selected.json"):
        return
    with browser_lock(support / "selection.lock", shared=True):
        selection = installed_browser_selection(home)
        if selection is None:
            return
        build = selection["build"]
        receipt = browser_release_receipt(home, build)
        directory = support / "rollback-launchers"
        directory.mkdir(mode=0o700, exist_ok=True)
        browser_private_directory(directory)
        destination = directory / build
        if os.path.lexists(destination):
            signed_launcher(destination, receipt["launcherSha256"])
            return
        launcher = home / "Applications/Arbol Browser/bin/arbol-browser"
        data = signed_launcher(launcher, receipt["launcherSha256"])
        atomic_write(str(destination), data, 0o755, durable=True)


def browser_route(home: Path, source: str, target: str, guards: ExitStack) -> Record:
    support = browser_support(home)
    guards.enter_context(browser_lock(support / "selection.lock"))
    for build in sorted((source, target)):
        guards.enter_context(browser_lock(support / "uses" / build))
    launcher = home / "Applications/Arbol Browser/bin/arbol-browser"
    alias = home / ".local/bin/arbol-browser"
    if not alias.is_symlink() or alias.lstat().st_uid != os.getuid() or Path(os.readlink(alias)) != launcher:
        raise ValueError("The installed Browser PATH entry differs from its stable launcher.")
    sides = []
    for build in (source, target):
        receipt = browser_release_receipt(home, build)
        image = support / "images" / f"{build}.dmg"
        if browser_file_digest(image, IMAGE_LIMIT) != receipt["imageSha256"]:
            raise ValueError(f"Browser Build {build} does not match its installed image receipt.")
        selection = {key: receipt[key] for key in ("format", "build", "imageSha256")}
        sides.append({"selection": selection, "launcherSha256": receipt["launcherSha256"]})
    return {"format": 2, "aliasBefore": True, "before": sides[0], "after": sides[1]}


def write_selection(path: Path, document: Record) -> None:
    atomic_write(str(path), (json.dumps(document, sort_keys=True, separators=(",", ":")) + "\n").encode(), durable=True)


def recover_browser_rollback(home: Path, source: str, target: str) -> None:
    support = browser_support(home)
    journal = support / "install-transaction.json"
    if not os.path.lexists(journal):
        return
    with ExitStack() as guards:
        expected = browser_route(home, source, target, guards)
        if browser_document(journal)[0] != expected:
            raise ValueError("The Browser installation has a different transaction pending.")
        complete_browser_transaction(home, expected)


def complete_browser_transaction(home: Path, transaction: Record) -> None:
    support = browser_support(home)
    before, after = transaction["before"], transaction["after"]
    selected = browser_document(support / "selected.json")[0]
    backup = support / "install-previous-launcher"
    launcher = home / "Applications/Arbol Browser/bin/arbol-browser"
    digest = browser_file_digest(launcher, LAUNCHER_LIMIT, 0o755)
    if selected == before["selection"] and digest == after["launcherSha256"]:
        original = signed_launcher(backup, before["launcherSha256"])
        atomic_write(str(launcher), original, 0o755, durable=True)
        digest = before["launcherSha256"]
    if not any(selected == entry["selection"] and digest == entry["launcherSha256"] for entry in (before, after)):
        raise ValueError("The Browser launcher and selection disagree during rollback.")
    signed_launcher(launcher, digest)
    (support / "install-transaction.json").unlink()
    backup.unlink(missing_ok=True)
    sync_directory(support)


def restore_browser(home: Path, transaction: Record, original: bytes, previous: bytes) -> None:
    support = browser_support(home)
    launcher = home / "Applications/Arbol Browser/bin/arbol-browser"
    journal = support / "install-transaction.json"
    backup = support / "install-previous-launcher"
    atomic_write(str(backup), original, 0o755, durable=True)
    write_selection(journal, transaction)
    try:
        atomic_write(str(launcher), previous, 0o755, durable=True)
        write_selection(support / "selected.json", transaction["after"]["selection"])
    finally:
        complete_browser_transaction(home, transaction)
