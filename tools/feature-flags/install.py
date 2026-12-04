#!/usr/bin/env python3
"""Build a native Arbol Flags bundle and publish it through the installation launchers."""

import ctypes
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import tempfile

SOURCE = Path(__file__).resolve().parent
VERSION = "1.0.1"
IDENTIFIER = "com.sylvan-stack.arbol.flags"


def link(path: Path, target: Path) -> None:
    with tempfile.TemporaryDirectory(dir=path.parent) as temp:
        staged = Path(temp) / "link"
        staged.symlink_to(target)
        staged.replace(path)


def publish_bundle(staged: Path, app: Path, library: Path) -> None:
    if not os.path.lexists(app):
        staged.rename(app)
        return
    if app.is_symlink() and app.resolve().parent != library:
        raise SystemExit(f"Another installation owns {app}")
    info = app / "Contents/Info.plist"
    if not info.is_file() or plistlib.loads(info.read_bytes()).get("CFBundleIdentifier") != IDENTIFIER:
        raise SystemExit(f"Another installation owns {app}")

    # On macOS RENAME_SWAP atomically exchanges both installed directories and the old app symlink.
    rename = ctypes.CDLL(None, use_errno=True).renamex_np
    rename.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    if rename(os.fsencode(staged), os.fsencode(app), 0x00000002) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), app)


def install() -> None:
    home = Path(os.environ.get("ARBOL_HOME", Path.home() / ".arbol")).expanduser().resolve()
    library = home / "tools/arbol-flags"
    app = home / "apps/Arbol Flags.app"
    launcher = home / "bin/arbol-flags"
    executable = app / "Contents/MacOS/arbol-flags"
    for folder in (app.parent, launcher.parent):
        folder.mkdir(parents=True, exist_ok=True)
    if os.path.lexists(launcher) and (not launcher.is_symlink() or Path(os.readlink(launcher)) != executable):
        raise SystemExit(f"Another installation owns {launcher}")

    with tempfile.TemporaryDirectory(dir=app.parent) as temp:
        bundle = Path(temp) / "Arbol Flags.app"
        binary = bundle / "Contents/MacOS/arbol-flags"
        binary.parent.mkdir(parents=True)
        subprocess.run(["xcrun", "swiftc", "-O", "-parse-as-library", "-target",
                        f"{os.uname().machine}-apple-macos14.0", *sorted(SOURCE.glob("*.swift")),
                        "-o", binary], check=True)
        subprocess.run([binary, "--version"], check=True)
        resources = bundle / "Contents/Resources"
        resources.mkdir()
        shutil.copyfile(SOURCE / "ArbolFlags.icns", resources / "ArbolFlags.icns")
        info = dict(CFBundleIconFile="ArbolFlags.icns", CFBundleName="Arbol Flags", CFBundleDisplayName="Arbol Flags",
                    CFBundleIdentifier=IDENTIFIER, CFBundleExecutable=binary.name,
                    CFBundlePackageType="APPL", CFBundleVersion=VERSION,
                    CFBundleShortVersionString=VERSION, LSMinimumSystemVersion="14.0")
        plist = plistlib.dumps(info)
        (bundle / "Contents/Info.plist").write_bytes(plist)
        subprocess.run(["codesign", "--sign", "-", bundle], check=True)
        subprocess.run(["codesign", "--verify", "--strict", bundle], check=True)
        publish_bundle(bundle, app, library)
        link(launcher, executable)
    print(f"Installed {app}\nCommand: {launcher}")


if __name__ == "__main__":
    install()
