"""The command arbol-trunk: run the installed Trunk that fits the installed database (ARC-4.3).

Each Trunk has one Installed Build. Its command ~/.arbol/bin/arbol-trunk-<code name> is a link to the entry of
that Build, and the build.json beside the entry's bin folder names the Build and the schema it fits.
"""

import json
import os
import re
import select
from pathlib import Path
from typing import Any

from .admission import GENERATION_ENV, Admission, AdmissionRefusal, runtime_folder
from .exchange_release import writer_version
from .paths import INSTALLATION_LAYOUT, launcher_directory
from .schema_state import SCHEMA_ERRORS, SchemaPair, SchemaState, read_schema

type Record = dict[str, Any]

BUILD_PATTERN = re.compile(r"[1-9a-f][0-9a-f]*")
CODE_NAME = re.compile(r"[a-z][a-z0-9]{0,31}")
COMMAND_WORDS = ("run", "settle", "list")
# An imported Exchange carries the Trunk "imported" with Build 0 and never runs a Trunk (IMP-0.18).
RESERVED_CODE_NAMES = ("imported",)
COMMAND_PREFIX = "arbol-trunk-"
DEFAULT_TRUNK = "trivial"
LIST = "list"
VERIFY_START = "verify-start"


class Refused(Exception):
    """A call arbol-trunk refuses, with the Builds that would fit for no_fit."""

    def __init__(self, code: str, message: str, available: list[str] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.available = available or []


class Call:
    def __init__(self, trunk: str | None, build: str | None, command: list[str]) -> None:
        self.trunk = trunk
        self.build = build
        self.command = command


def code_name(code: str) -> bool:
    """A Trunk's code name: a lower-case word of 1 to 32 letters and digits that starts with a letter and is
    neither a command word nor reserved."""
    return (CODE_NAME.fullmatch(code) is not None and code not in COMMAND_WORDS
            and code not in RESERVED_CODE_NAMES)


def schema_compatibility(value: object) -> bool:
    """A nonempty declaration with one minimum revision per supported compatibility version."""
    if not isinstance(value, list) or not value:
        return False
    versions: set[int] = set()
    for item in value:
        if not isinstance(item, dict) or set(item) != {"compatibilityVersion", "minRevision"}:
            return False
        version, minimum = item["compatibilityVersion"], item["minRevision"]
        if (type(version) is not int or version < 1 or version in versions
                or type(minimum) is not int or minimum < 1):
            return False
        versions.add(version)
    return True


def json_line(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8", "backslashreplace")


def write_all(fd: int, data: bytes) -> None:
    """Write everything, also to a descriptor the caller left non-blocking."""
    while data:
        try:
            data = data[os.write(fd, data):]
        except BlockingIOError:
            select.select([], [fd], [])


def standard_descriptors() -> None:
    """A closed standard input, output or error becomes /dev/null, and the Trunk inherits it."""
    for fd in (0, 1, 2):
        try:
            os.fstat(fd)
        except OSError:
            os.set_inheritable(os.open(os.devnull, os.O_RDWR), True)


def shown(value: str) -> str:
    """Show command line bytes outside UTF-8 as U+FFFD."""
    return value.encode("utf-8", "surrogateescape").decode("utf-8", "replace")


def read_call(args: list[str]) -> Call:
    """[<code name>] [-v <build>] <command> …, with run, settle or list."""
    index = 0
    trunk: str | None = None
    build: str | None = None
    if args and args[0] not in (*COMMAND_WORDS, VERIFY_START) and not args[0].startswith("-"):
        trunk = args[0]
        if not code_name(trunk):
            raise Refused("invalid_input", f"Invalid Trunk code name {shown(trunk)!r}.")
        index = 1
    if args[index:index + 1] == ["-v"]:
        build = args[index + 1] if index + 1 < len(args) else ""
        if BUILD_PATTERN.fullmatch(build) is None:
            raise Refused("invalid_input", "Build numbers are lower-case hexadecimal without a leading zero.")
        index += 2
    command = args[index:]
    if not command or command[0] not in (*COMMAND_WORDS, VERIFY_START):
        raise Refused("invalid_input", "Use arbol-trunk [<code name>] [-v <build>] <run|settle|list> …")
    if command[0] == LIST and (build is not None or len(command) > 1):
        raise Refused("invalid_input", "list takes no -v or trailing arguments.")
    if command[0] == VERIFY_START and (build is None or len(command) != 1):
        raise Refused("invalid_input", "verify-start requires one explicit Build and no trailing arguments.")
    return Call(trunk, build, command)


def fits(record: Record, pair: SchemaPair | None) -> bool:
    """Check the installation layout and then the installed schema pair."""
    return record.get("installationLayout") == INSTALLATION_LAYOUT and pair is not None and any(
        item["compatibilityVersion"] == pair.compatibility_version and item["minRevision"] <= pair.revision
        for item in record["schemaCompatibility"])


def schema_view(schema: SchemaState) -> dict[str, object]:
    view: dict[str, object] = {"status": schema.status}
    if schema.pair is not None:
        view.update(revision=schema.pair.revision, compatibilityVersion=schema.pair.compatibility_version)
    return view


def installed_trunks() -> dict[str, tuple[Path, Record]]:
    """The entry and the Build record of each installed Trunk, by code name."""
    result: dict[str, tuple[Path, Record]] = {}
    for command in sorted(launcher_directory().glob(COMMAND_PREFIX + "*")):
        code = command.name.removeprefix(COMMAND_PREFIX)
        if not code_name(code) or not command.is_symlink():
            continue
        entry = command.resolve(strict=True)
        record = json.loads((entry.parents[1] / "build.json").read_bytes())
        if (not isinstance(record, dict) or record.get("component") != f"arbol-trunk/{code}"
                or not isinstance(record.get("build"), str) or not BUILD_PATTERN.fullmatch(record["build"])
                or not schema_compatibility(record.get("schemaCompatibility")) or not os.access(entry, os.X_OK)):
            raise ValueError(f"The installed Trunk {code} has no usable Build record.")
        result[code] = (entry, record)
    return result


def trunk_row(code: str, record: Record, compatible: bool) -> dict[str, object]:
    return {"trunk": code, "default": code == DEFAULT_TRUNK, "builds": [{
        "build": record["build"], "status": "working", "installationLayout": record.get("installationLayout"),
        "schemaCompatibility": record["schemaCompatibility"], "fits": compatible,
        "runnable": True, "chosen": compatible,
    }]}


def run(args: list[str]) -> int:
    call = read_call(args)
    installed = installed_trunks()
    code = call.trunk or DEFAULT_TRUNK
    if (call.trunk is not None or call.command[0] != LIST) and code not in installed:
        raise Refused("unknown_trunk", f"No Build of arbol-trunk/{code} is installed.")
    schema = read_schema()
    if call.command[0] == LIST:
        rows = [trunk_row(name, installed[name][1], fits(installed[name][1], schema.pair))
                for name in ([code] if call.trunk else installed)]
        write_all(1, json_line({"schema": schema_view(schema), "installationLayout": INSTALLATION_LAYOUT,
                                "trunks": rows}))
        return 0
    if schema.pair is None:
        raise Refused(*SCHEMA_ERRORS[schema.status])
    entry, record = installed[code]
    compatible = fits(record, schema.pair)
    if not compatible or call.build not in (None, record["build"]):
        raise Refused("no_fit", f"arbol-trunk/{code} has no matching Installed Build.",
                      [record["build"]] if compatible else [])
    if call.command[0] in ("run", VERIFY_START):
        with Admission(runtime_folder().resolve()).lease("normal", generation=os.environ.get(GENERATION_ENV)) as lease:
            writer_version(lease, record["component"])
            if call.command[0] == VERIFY_START:
                write_all(1, json_line({"build": record["build"], "generation": lease.state.generation}))
                return 0
            os.environ[GENERATION_ENV] = lease.state.generation
            os.environ.pop("ARBOL_EXCHANGE_RUNTIME_DIR", None)
            os.execv(entry, [str(entry), *call.command])
    os.execv(entry, [str(entry), *call.command])


def main(args: list[str]) -> int:
    standard_descriptors()
    try:
        return run(args)
    except AdmissionRefusal as error:
        write_all(1, json_line({"error": {"code": error.code, "message": str(error)}, "available": []}))
    except Refused as error:
        write_all(1, json_line({"error": {"code": error.code, "message": str(error)}, "available": error.available}))
    except (OSError, ValueError) as error:
        write_all(1, json_line({"error": {"code": "launch_failed", "message": str(error)}, "available": []}))
    return 1
