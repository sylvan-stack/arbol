#!/usr/bin/env python3
"""Build a native Arbol Flags bundle and publish it through the installation launchers."""

import hashlib
import os
from pathlib import Path
import plistlib
import subprocess
import tempfile

SOURCE = Path(__file__).resolve().parent
VERSION = "1.0.0"
IDENTIFIER = "com.sylvan-stack.arbol.flags"


def link(path: Path, target: Path) -> None:
    with tempfile.TemporaryDirectory(dir=path.parent) as temp:
        staged = Path(temp) / "link"
        staged.symlink_to(target)
        staged.replace(path)


def install() -> None:
    home = Path(os.environ.get("ARBOL_HOME", Path.home() / ".arbol")).expanduser().resolve()
    library = home / "tools/arbol-flags"
    app = home / "apps/Arbol Flags.app"
    launcher = home / "bin/arbol-flags"
    executable = app / "Contents/MacOS/arbol-flags"
    for folder in (library, app.parent, launcher.parent):
        folder.mkdir(parents=True, exist_ok=True)
    for path in (app, launcher):
        if os.path.lexists(path) and not path.is_symlink():
            raise SystemExit(f"Another installation owns {path}")
    if app.is_symlink() and app.resolve().parent != library:
        raise SystemExit(f"Another installation owns {app}")
    if launcher.is_symlink() and Path(os.readlink(launcher)) != executable:
        raise SystemExit(f"Another installation owns {launcher}")

    with tempfile.TemporaryDirectory(dir=library) as temp:
        bundle = Path(temp) / "Arbol Flags.app"
        binary = bundle / "Contents/MacOS/arbol-flags"
        binary.parent.mkdir(parents=True)
        subprocess.run(["xcrun", "swiftc", "-O", "-parse-as-library", "-target",
                        f"{os.uname().machine}-apple-macos14.0", *sorted(SOURCE.glob("*.swift")),
                        "-o", binary], check=True)
        subprocess.run([binary, "--version"], check=True)
        info = dict(CFBundleName="Arbol Flags", CFBundleDisplayName="Arbol Flags",
                    CFBundleIdentifier=IDENTIFIER, CFBundleExecutable=binary.name,
                    CFBundlePackageType="APPL", CFBundleVersion=VERSION,
                    CFBundleShortVersionString=VERSION, LSMinimumSystemVersion="14.0")
        plist = plistlib.dumps(info)
        (bundle / "Contents/Info.plist").write_bytes(plist)
        subprocess.run(["codesign", "--sign", "-", bundle], check=True)
        subprocess.run(["codesign", "--verify", "--strict", bundle], check=True)
        digest = hashlib.sha256(plist + binary.read_bytes()).hexdigest()[:16]
        installed = library / f"Arbol Flags-{VERSION}-{digest}.app"
        if not installed.exists():
            bundle.rename(installed)
        link(app, installed)
        link(launcher, executable)
    print(f"Installed {app}\nCommand: {launcher}")


if __name__ == "__main__":
    install()
