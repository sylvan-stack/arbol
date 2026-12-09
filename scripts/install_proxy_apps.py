"""Write a proxy app into ~/Applications for every installed Arbol app (ARC-5.18).

    python3 scripts/install_proxy_apps.py

The installed apps are in the hidden `~/.arbol`, where Finder, Spotlight and the Dock do not show them. A proxy
app is a small bundle with an app's name and icon. Its program starts the app from its installed place, so it
always starts the Installed Build and needs no change after an install. Run the script again
after a new app or a changed icon: it writes every proxy app again. An app in `~/Applications` that has an
installed app's name and is not a proxy app is left as it is and reported.
"""

from __future__ import annotations

import json
import os
import plistlib
import shlex
import shutil
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path
from typing import NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from arbol_installation.paths import apps_directory, proxy_apps_directory  # noqa: E402

IDENTIFIER_PREFIX = "com.sylvan-stack.proxy."
LAUNCH_SERVICES = Path(
    "/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"
)
DESIGN_SYSTEM_PORT = 6011

# A proxy app's program. `start` fails when the installed app cannot be started.
PROGRAM = """\
#!/bin/sh
# Proxy app for {name} (ARC-5.18). It starts the {name} installed in ~/.arbol.
start() {{
{start}
}}
start || exec /usr/bin/osascript -e {alert}
"""

# The Design System preview is a local web server. Once started it keeps serving after the proxy app ends.
DESIGN_SYSTEM_START = """\
if ! /usr/bin/nc -z 127.0.0.1 {port} >/dev/null 2>&1; then
    PORT={port} {preview} >/dev/null 2>&1 &
    attempts=50
    until /usr/bin/nc -z 127.0.0.1 {port} >/dev/null 2>&1 || [ "$attempts" -eq 0 ]; do
        attempts=$((attempts - 1))
        /bin/sleep 0.2
    done
fi
/usr/bin/nc -z 127.0.0.1 {port} >/dev/null 2>&1 && /usr/bin/open http://127.0.0.1:{port}/
"""


def bundle_info(bundle: Path) -> dict[str, object]:
    """A bundle's Info.plist, or nothing when the bundle has none that reads."""
    try:
        info = plistlib.loads((bundle / "Contents/Info.plist").read_bytes())
    except (OSError, ValueError, plistlib.InvalidFileException):
        return {}
    return info if isinstance(info, dict) else {}


class ProxyApp(NamedTuple):
    name: str
    start: str
    icon: Path | None


def bundle_icon(bundle: Path) -> Path | None:
    """The icon file a bundle names, which may leave out the .icns extension."""
    name = bundle_info(bundle).get("CFBundleIconFile")
    if not isinstance(name, str) or not name:
        return None
    icon = bundle / "Contents/Resources" / (name if name.endswith(".icns") else f"{name}.icns")
    return icon if icon.is_file() else None


def installed_apps() -> list[ProxyApp]:
    """One proxy app for each installed app: the bundles of ~/.arbol/apps and the Design System."""
    apps = [
        ProxyApp(bundle.stem, f"/usr/bin/open {shlex.quote(str(bundle))}", bundle_icon(bundle))
        for bundle in sorted(apps_directory().glob("*.app"))
    ]
    preview = apps_directory() / "Arbol Design System/preview"
    if preview.is_file():
        start = DESIGN_SYSTEM_START.format(port=DESIGN_SYSTEM_PORT, preview=shlex.quote(str(preview)))
        apps.append(ProxyApp("Arbol Design System", start, None))
    return apps


def write_bundle(app: ProxyApp, bundle: Path) -> None:
    contents = bundle / "Contents"
    program = contents / "MacOS/proxy"
    program.parent.mkdir(parents=True)
    title = json.dumps(f"{app.name} did not start")
    message = json.dumps(f"The proxy app in ~/Applications could not start the installed {app.name} in ~/.arbol.")
    alert = shlex.quote(f"display alert {title} message {message}")
    start = textwrap.indent(app.start.rstrip("\n"), "    ")
    program.write_text(PROGRAM.format(name=app.name, start=start, alert=alert), encoding="utf-8")
    program.chmod(0o755)
    info: dict[str, object] = dict(
        CFBundleName=app.name, CFBundleDisplayName=app.name, CFBundleExecutable=program.name,
        CFBundleIdentifier=IDENTIFIER_PREFIX + app.name.lower().replace(" ", "-"),
        CFBundlePackageType="APPL", CFBundleVersion="1", CFBundleShortVersionString="1",
        # The proxy app ends as soon as the installed app has started, so it takes no place in the Dock.
        LSUIElement=True,
    )
    if app.icon is not None:
        resources = contents / "Resources"
        resources.mkdir()
        shutil.copyfile(app.icon, resources / "proxy.icns")
        info["CFBundleIconFile"] = "proxy.icns"
    (contents / "Info.plist").write_bytes(plistlib.dumps(info))


def install() -> None:
    folder = proxy_apps_directory()
    folder.mkdir(exist_ok=True)
    for app in installed_apps():
        bundle = folder / f"{app.name}.app"
        identifier = bundle_info(bundle).get("CFBundleIdentifier")
        proxy = isinstance(identifier, str) and identifier.startswith(IDENTIFIER_PREFIX)
        if os.path.lexists(bundle) and not proxy:
            print(f"Left as it is, because it is not a proxy app: {bundle}")
            continue
        with tempfile.TemporaryDirectory(dir=folder, prefix=".arbol.") as staging:
            staged = Path(staging) / bundle.name
            write_bundle(app, staged)
            if proxy:
                shutil.rmtree(bundle)
            staged.rename(bundle)
        subprocess.run([LAUNCH_SERVICES, "-f", bundle], check=True)
        print(f"Wrote {bundle}" + ("" if app.icon else " without an icon"))


if __name__ == "__main__":
    install()
