"""Where things are, and what a repository says about its build (BLD-0, "What a repository says about its build")."""

import json
import os
import plistlib
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from arbol_installation.paths import build_registry, installation_root

from .launcher import (
    COMPONENT_PATTERN,
    TRUNKS,
    code_name,
    entry_path,
    installation_layout,
    js_integer,
    positive,
    refuse_constant,
    schema_compatibility,
    trunk,
)

BUILDER_MANAGER = "arbol-builder-manager"
BUILDER_TITLE = "Arbol Builder Manager"
BUILDER_IDENTIFIER = "com.sylvan-stack.arbol-builder-manager"
TRAY = "arbol-app"
NATIVE_APPLICATIONS = {
    TRAY: ("Arbol App", "com.sylvan-stack.arbol-tray", TRAY, ""),
    "arbol-elma-chat": ("Elma Chat", "com.sylvan-stack.elma-chat", "Elma Chat", "surfaces/elma"),
    "arbol-seqoya-lab": ("Seqoya Lab", "com.sylvan-stack.arbol", "Seqoya Lab", "surfaces/seqoya"),
    "arbol-willo-station": ("Willo Station", "com.sylvan-stack.willo-station", "Willo Station", "surfaces/willo"),
    BUILDER_MANAGER: (BUILDER_TITLE, BUILDER_IDENTIFIER, BUILDER_MANAGER, "builder-manager"),
}

KINDS = ("unit", "contract", "live")
# The characters JavaScript's trim() removes, which decided what counted as blank in the Node.js tool.
JS_SPACE = "\t\n\v\f\r \u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a" \
    "\u2028\u2029\u202f\u205f\u3000\ufeff"


@dataclass
class Locations:
    registry: str
    bin: str
    repo: str | None = None


def locations() -> Locations:
    home = Path.home()
    return Locations(str(build_registry(home)), str(home / ".local/bin"))


def component_name(name: str) -> str:
    if trunk(name):
        if not code_name(name[len(TRUNKS) + 1:]):
            raise ValueError("A Trunk is named arbol-trunk/<code name>: one lower-case word of 1 to 32 letters and "
                             "digits that starts with a letter and is not run, settle, list or imported.")
    elif COMPONENT_PATTERN.fullmatch(name) is None or name == TRUNKS:
        raise ValueError("A component name must contain lower-case letters, digits and separating hyphens.")
    return name


def check_stable_driver_format(component: str, data_format: object) -> None:
    if component == "arbol-codex-driver" and data_format != 2:
        raise ValueError("Stable Codex Driver delivery requires data format 2. Format 1 is retired.")


def configured_repository(home: Path, component: str) -> str | None:
    settings = installation_root(home) / "build-sources.json"
    try:
        sources = load_json(str(settings))
    except FileNotFoundError:
        return None
    if not isinstance(sources, dict):
        raise ValueError("Build source settings must map components to absolute repository paths.")
    if component not in sources:
        return None
    source = sources[component]
    if not isinstance(source, str) or not Path(source).is_absolute():
        raise ValueError(f"The configured source for {component} must be an absolute path.")
    recipe = load_json(str(Path(source) / "arbol-build.json"))
    if not isinstance(recipe, dict) or recipe.get("component") != component:
        raise ValueError(f"The configured source for {component} has a different Build recipe.")
    return source


def default_repository(component: str) -> str:
    """~/repos/sylvan-stack/<component>, and for a Trunk its folder trunks/<code name>/ in arbol-trunk: the
    shared checkouts on main (FOR-D2; BLD-D18 superseded by the single-checkout migration)."""
    override = configured_repository(Path.home(), component)
    if override is not None:
        return override
    folder = os.path.join(os.path.expanduser("~"), "repos/sylvan-stack")
    if trunk(component):
        return os.path.join(folder, TRUNKS, "trunks", component[len(TRUNKS) + 1:])
    if component in NATIVE_APPLICATIONS:
        home = Path.home()
        name, bundle_id, executable, relative = NATIVE_APPLICATIONS[component]
        shared = Path(folder) / "arbol-app" / relative
        expected = f"{name}.app/Contents/MacOS/{executable}"

        def has_recipe(path: Path) -> bool:
            try:
                return bool(load_json(str(path / "arbol-build.json")).get("entry") == expected)
            except (OSError, ValueError, AttributeError):
                return False

        if has_recipe(shared):
            return str(shared)
        name_path = native_bundle(home, component)
        tray_path = native_bundle(home, TRAY)
        for path, identifier, subfolder in (
            (name_path, bundle_id, ""),
            (tray_path, NATIVE_APPLICATIONS[TRAY][1], relative),
        ):
            info = bundle_info(path)
            source = info.get("ArbolBuildSourceDirectory")
            if info.get("CFBundleIdentifier") == identifier and isinstance(source, str) and Path(source).is_absolute():
                candidate = Path(source) / subfolder
                if has_recipe(candidate):
                    return str(candidate)
        return str(shared)
    return os.path.join(folder, component)



def native_bundle(home: Path, component: str) -> Path:
    name = NATIVE_APPLICATIONS[component][0]
    return home / "Applications" / name / f"{name}.app"


def bundle_info(path: Path) -> dict[str, Any]:
    try:
        info = plistlib.loads((path / "Contents/Info.plist").read_bytes())
        return info if isinstance(info, dict) else {}
    except (OSError, ValueError, plistlib.InvalidFileException):
        return {}


def native_number(home: Path, component: str) -> int:
    info = bundle_info(native_bundle(home, component))
    if info.get("CFBundleIdentifier") != NATIVE_APPLICATIONS[component][1]:
        return 0
    try:
        return int(info.get("CFBundleVersion", "0"))
    except (ValueError, TypeError):
        return 0


def load_json(path: str) -> Any:
    # Bytes that are not UTF-8 read as U+FFFD, as the Node.js tool read them.
    with open(path, encoding="utf-8", errors="replace") as stream:
        return json.loads(stream.read(), parse_constant=refuse_constant, parse_int=js_integer)


def blank(value: object) -> bool:
    return not isinstance(value, str) or value.strip(JS_SPACE) == ""


def description(repo: str, component: str) -> tuple[dict[str, Any], str, dict[str, Any]]:
    """The repository's arbol-build.json, its package version and where the source comes from."""
    config = load_json(os.path.join(repo, "arbol-build.json"))
    if (not isinstance(config, dict) or not config or config.get("component") != component
            or not isinstance(config.get("build"), list) or not config["build"]
            or any(blank(command) for command in config["build"])
            or entry_path("/build", config.get("entry")) is None
            or not isinstance(config.get("checks"), list)
            or (not config["checks"] and "promotionUnitTests" not in config)):
        raise ValueError("Invalid arbol-build.json: expected this component, nonempty build commands, "
                         "a relative executable entry and named checks.")
    names: set[str] = set()
    for check in config["checks"]:
        if (not isinstance(check, dict) or blank(check.get("name")) or check["name"] in names
                or blank(check.get("command")) or ("kind" in check and check["kind"] not in KINDS)):
            raise ValueError("Invalid or duplicate check in arbol-build.json.")
        names.add(check["name"])
    if "promotionUnitTests" in config:
        selection = config["promotionUnitTests"]
        unit_names = {check["name"] for check in config["checks"] if check.get("kind") == "unit"}
        if (component.endswith("-driver") or not isinstance(selection, list)
                or any(not isinstance(name, str) or name not in unit_names for name in selection)
                or len(set(selection)) != len(selection)):
            raise ValueError("promotionUnitTests must name distinct declared unit checks on a non-Driver recipe.")
    for key in ("contract", "dataFormat"):
        if key in config and not positive(config[key]):
            raise ValueError("contract and dataFormat must be positive whole numbers.")
    if component.endswith("-driver") and ("contract" not in config or "dataFormat" not in config or any(
            not any(check.get("kind") == kind for check in config["checks"]) for kind in KINDS)):
        raise ValueError("A Driver requires contract, dataFormat and unit, contract and live checks.")
    if "rootContracts" in config or (trunk(component) and "contract" in config):
        raise ValueError("A Trunk declares schemaCompatibility in place of rootContracts or contract.")
    if installation_layout(config) is None:
        raise ValueError("installationLayout must be a positive integer.")
    if (trunk(component) or "schemaCompatibility" in config) and not schema_compatibility(
            config.get("schemaCompatibility")):
        raise ValueError("schemaCompatibility must contain a positive integer minRevision for each distinct "
                         "positive integer compatibilityVersion.")
    package = load_json(os.path.join(repo, "package.json"))
    version = package.get("version") if isinstance(package, dict) else None
    if not isinstance(version, str) or blank(version):
        raise ValueError("package.json must name the package version.")

    def git(*args: str) -> str:
        result = subprocess.run(["git", *args], cwd=repo, check=False, stdin=subprocess.DEVNULL, capture_output=True,
                                encoding="utf-8", errors="replace")
        if result.returncode != 0:
            raise ValueError(f"Command failed: git {' '.join(args)}\n{result.stderr}")
        return result.stdout.strip(JS_SPACE)

    source = {"repository": os.path.realpath(os.path.abspath(repo)), "branch": git("rev-parse", "--abbrev-ref", "HEAD"),
              "commit": git("rev-parse", "HEAD"), "uncommittedChanges": git("status", "--porcelain") != ""}
    return config, version, source


def selected_checks(config: dict[str, Any], additional: str | None) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = config["checks"]
    if "promotionUnitTests" not in config:
        if additional is not None:
            raise ValueError("--check requires a recipe with an explicit promotionUnitTests selection.")
        return checks
    by_name = {check["name"]: check for check in checks}
    names = [check["name"] for check in checks if "kind" not in check]
    names.extend(config["promotionUnitTests"])
    if additional is not None:
        if additional not in by_name:
            raise ValueError("The requested --check is not declared in arbol-build.json.")
        if additional not in names:
            names.append(additional)
    return [by_name[name] for name in names]
