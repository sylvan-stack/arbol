"""Installed paths shared by the Arbol tools and standalone launchers (ARC-5).

Every installed program, registry, Build, tool, launcher and app bundle is under `~/.arbol` (ARC-5.12 to
ARC-5.16): launchers in `bin/`, registries and installed Builds in `builds/`, tools with their runtimes in
`tools/<tool>/`, app bundles in `apps/` and each tool's private state in `state/<tool>/`. Nothing is created
in `~/.local` or `~/Library/Application Support`, and in `~/Applications` only the proxy apps that start the
installed apps (ARC-5.18). The `legacy_*` places are where the installation was before 1 December 2026; only the
one-time relocation reads them.
"""

import json
import os
import re
import stat
from pathlib import Path

INSTALLATION_LAYOUT = 2
EXCHANGE_RUNTIME_COMMAND = "_exchange-runtime"
BUILDS_TOOL = "arbol-builds"
BUILDS_GROUP = "arbol_builds"
FLAG_KEY = re.compile(r"[a-z][a-zA-Z0-9_-]{0,63}")


def _account(home: Path | None) -> Path:
    return Path.home() if home is None else home


def installation_root(home: Path | None = None) -> Path:
    return _account(home) / ".arbol"


def builds_flag(home: Path, flag: str) -> bool:
    """Read an On-by-default Builds flag with the local group override."""
    path = installation_root(home) / "appconfig" / "Arbol:Local:Features.json"
    try:
        profile = json.loads(path.read_bytes())
    except (OSError, ValueError, RecursionError):
        return True
    if not isinstance(profile, dict) or any(
        not FLAG_KEY.fullmatch(key)
        or not isinstance(entry, dict)
        or type(entry.get("enabled")) is not bool
        for key, entry in profile.items()
    ):
        return True
    flags: dict[str, bool] = {key: entry["enabled"] for key, entry in profile.items()}
    return flags.get(f"{BUILDS_GROUP}__group_override", flags.get(f"{BUILDS_GROUP}__{flag}", True))


def validate_stable_destination(path: Path, area: Path, *, require_physical: bool) -> None:
    """Keep the selected destination inside its managed area in both modes."""
    resolved = path.resolve()
    if not resolved.is_relative_to(area) or (resolved == area and path != area):
        raise ValueError(f"Stable destination must remain inside {area}: {path}")
    if require_physical and resolved != path:
        raise ValueError(f"Stable destination must use its physical path: {path}")


def launcher_directory(home: Path | None = None) -> Path:
    """Every Sylvan Stack command; the owner's shell finds them through PATH (ARC-5.14)."""
    return installation_root(home) / "bin"


def builds_directory(home: Path | None = None) -> Path:
    """The installed Build registries and installed Builds of every component, and the stable catalog."""
    return installation_root(home) / "builds"


def build_registry(home: Path | None = None) -> Path:
    return builds_directory(home) / "arbol"


def stable_payloads(home: Path | None = None) -> Path:
    """The installed (stable) Builds of the canonical registry, one folder per component and Build."""
    return builds_directory(home) / "arbol-stable"


def native_rollback_archive(home: Path | None = None) -> Path:
    """The signed bundles kept to roll a native component back, per component and Build."""
    return builds_directory(home) / "arbol-rollback-apps"


def build_payload_directory(
    registry: str | Path, component: str, build: str, *, home: Path | None = None,
) -> Path:
    account = _account(home)
    root = Path(registry)
    if root.resolve() == build_registry(account).resolve():
        root = stable_payloads(account)
    return root / component / build


def tool_directory(tool: str, home: Path | None = None) -> Path:
    """An installed tool with its pinned runtime."""
    return installation_root(home) / "tools" / tool


def builds_tool_for(launchers: Path, home: Path | None = None) -> Path:
    """The arbol-builds tool serving a launcher folder: `~/.arbol/tools/arbol-builds` for the installed
    `~/.arbol/bin`, a hidden `.arbol-builds` beside the launchers of any other folder."""
    if os.path.abspath(launchers) == os.path.abspath(launcher_directory(home)):
        return tool_directory(BUILDS_TOOL, home)
    return launchers / ".arbol-builds"


def tool_state(tool: str, home: Path | None = None) -> Path:
    """A tool's private state (ARC-5.13)."""
    return installation_root(home) / "state" / tool


def build_workspaces(home: Path | None = None) -> Path:
    """The disposable Build workspaces: scratch output outside the installation, one private folder per run.
    Nothing installed resolves through it; arbol-builds registers each run before use and reclaims it."""
    return _account(home) / "Library/Caches/arbol-builds/workspaces"


def apps_directory(home: Path | None = None) -> Path:
    return installation_root(home) / "apps"


def app_bundle(name: str, home: Path | None = None) -> Path:
    return apps_directory(home) / f"{name}.app"


def proxy_apps_directory(home: Path | None = None) -> Path:
    """The owner's Applications folder. It holds one proxy app for each installed app, so that Finder, Spotlight
    and the Dock can start the app; the app itself stays in `apps/` (ARC-5.18)."""
    return _account(home) / "Applications"


def browser_launcher(home: Path | None = None) -> Path:
    return launcher_directory(home) / "arbol-browser"


def browser_support(home: Path | None = None) -> Path:
    """The Browser's signed images, release receipts, selection and guards."""
    return apps_directory(home) / "arbol-browser"


def browser_mounts(home: Path | None = None) -> Path:
    """Where the installed Browser images are mounted, one folder per Build."""
    return browser_support(home) / ".mounted" / "arbol-browser"


def standalone_driver_command(component: str, home: Path | None = None) -> Path:
    """A standalone Driver's command: `arbol-codex-driver-standalone` for the whole standalone Codex Driver, and
    `<component>-accounts` for the Pi account helper, since `bin/<component>` is the Driver gate. Their
    Builds are in `tools/<component>/<build>/`."""
    suffix = "-standalone" if component == "arbol-codex-driver" else "-accounts"
    return launcher_directory(home) / (component + suffix)


def native_pi(home: Path | None = None) -> Path:
    """The Native Pi runtime the Pi account helper puts first on PATH."""
    return tool_directory("arbol-pi-driver", home) / "native-pi"


def postgres_folder(home: Path | None = None) -> Path:
    return installation_root(home) / "postgres"


def database_settings(home: Path | None = None) -> Path:
    return installation_root(home) / "database.json"


# The places retired on 1 December 2026 (ARC-D97), read only by scripts/relocate_installation.py.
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
