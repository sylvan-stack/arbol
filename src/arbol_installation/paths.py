"""Installed paths shared by the Arbol programs (ARC-5).

Every installed program, tool and app bundle is under `~/.arbol` (ARC-5.12 to ARC-5.16): commands in `bin/`, the
Installed Build of each command-line component in `installed/<component>/<build>/`, tools with their runtimes in
`tools/<tool>/`, app bundles in `apps/` and each tool's private state in `state/<tool>/`. Nothing is created in
`~/.local` or `~/Library/Application Support`, and in `~/Applications` only the proxy apps that start the
installed apps (ARC-5.18). A Candidate, a Build made for testing, is in `~/Builds/arbol-candidates/`.
"""

import os
import stat
from pathlib import Path

INSTALLATION_LAYOUT = 2
EXCHANGE_RUNTIME_COMMAND = "_exchange-runtime"


def _account(home: Path | None) -> Path:
    return Path.home() if home is None else home


def installation_root(home: Path | None = None) -> Path:
    return _account(home) / ".arbol"


def launcher_directory(home: Path | None = None) -> Path:
    """Every Sylvan Stack command. The owner's shell finds them through PATH (ARC-5.14)."""
    return installation_root(home) / "bin"


def installed_builds(home: Path | None = None) -> Path:
    """The Installed Build of each command-line component, `<component>/<build>/`. Each command in `bin/` is a
    link to the entry of its component's Installed Build."""
    return installation_root(home) / "installed"


def candidates_directory(home: Path | None = None) -> Path:
    """The Candidates, Builds made for testing, `<component>/<build>/`."""
    return _account(home) / "Builds/arbol-candidates"


def tool_directory(tool: str, home: Path | None = None) -> Path:
    """An installed tool with its pinned runtime."""
    return installation_root(home) / "tools" / tool


def apps_directory(home: Path | None = None) -> Path:
    return installation_root(home) / "apps"


def app_bundle(name: str, home: Path | None = None) -> Path:
    return apps_directory(home) / f"{name}.app"


def proxy_apps_directory(home: Path | None = None) -> Path:
    """The owner's Applications folder. It holds one proxy app for each installed app, so that Finder, Spotlight
    and the Dock can start the app; the app itself stays in `apps/` (ARC-5.18)."""
    return _account(home) / "Applications"


def standalone_driver_command(component: str, home: Path | None = None) -> Path:
    """The Pi account helper's command, `<component>-accounts`. Its Builds are in `tools/<component>/<build>/`."""
    return launcher_directory(home) / (component + "-accounts")


def native_pi(home: Path | None = None) -> Path:
    """The Native Pi runtime the Pi account helper puts first on PATH."""
    return tool_directory("arbol-pi-driver", home) / "native-pi"


def postgres_folder(home: Path | None = None) -> Path:
    return installation_root(home) / "postgres"


def database_settings(home: Path | None = None) -> Path:
    return installation_root(home) / "database.json"


# The places of earlier layouts. The recovery tools in `database/` read them to verify archived releases.
# Until 9 December 2026 a numbered registry kept every Build of a component.
RETIRED_BUILDS_TOOL = "arbol-builds"


def retired_build_registry(home: Path | None = None) -> Path:
    return installation_root(home) / "builds/arbol"


def retired_build_payloads(home: Path | None = None) -> Path:
    return installation_root(home) / "builds/arbol-stable"


# The places retired on 1 December 2026 (ARC-D97).
def legacy_registries(home: Path | None = None) -> Path:
    return _account(home) / "Builds/registries"


def legacy_library(home: Path | None = None) -> Path:
    return _account(home) / ".local/lib/sylvan-stack/arbol"


def legacy_launchers(home: Path | None = None) -> Path:
    return _account(home) / "Applications/Arbol/bin"


def legacy_aliases(home: Path | None = None) -> Path:
    return _account(home) / ".local/bin"


def prepare_installation(home: Path | None = None) -> None:
    """Create a private installation root or require the existing root to be private."""
    folder = installation_root(home)
    folder.mkdir(mode=0o700, exist_ok=True)
    info = folder.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise OSError(f"Arbol's installation directory must be owner-only: {folder}")


def prepare_private(folder: Path, home: Path | None = None) -> Path:
    """Create an owner-only folder inside the private installation root."""
    prepare_installation(home)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    return folder
