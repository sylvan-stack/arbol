"""The records of the registry, and the launcher of a component (BLD-0, "Running a Build").

arbol-builds writes the text of this module, followed by one call of launch(), into the file
named after each component: that file is the launcher (service.write_launcher). The launcher
arbol-trunk holds it too, before its schema reader and selector. The generated launcher also
contains the installation layout constant. The tool imports the same functions, so the launcher
and the tool judge a record in the same way.
"""

import fcntl
import json
import os
import plistlib
import pwd
import re
import select
import signal
import stat
import sys  # noqa: F401  (the line arbol-builds appends calls sys.exit)
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple

from arbol_installation.paths import (
    INSTALLATION_LAYOUT,
    app_bundle,
    browser_launcher,
    build_payload_directory,
    build_registry,
)

type Record = dict[str, Any]

DRIVER_LAUNCHER_MARK = "# arbol-builds Driver gate (DRV-6.21): fixed immutable provider; deploy only."

COMPONENT_PATTERN = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*")
BUILD_PATTERN = re.compile(r"[1-9a-f][0-9a-f]*")
# A Trunk is the component arbol-trunk/<code name>; arbol-trunk alone is the folder of the Trunks (RCT-0).
TRUNKS = "arbol-trunk"
CODE_NAME = re.compile(r"[a-z][a-z0-9]{0,31}")
COMMAND_WORDS = ("run", "settle", "list")
# Code names no Trunk Build may take (BLD-0). An imported Exchange carries the Trunk "imported" with
# Build 0 and is never resolved to a Trunk Build (IMP-0.18).
RESERVED_CODE_NAMES = ("imported",)
# Historical Root-bound components, retained for old Build records and release inputs.
ROOT_COMPONENTS = ("arbol", "arbol-root")
ROOT_PATTERN = re.compile(r"[a-z0-9]+")
STATUSES = ("building", "failed", "working", "withdrawn")
APP = "arbol-app"
BUILDER_MANAGER = "arbol-builder-manager"
BUILDER_TITLE = "Arbol Builder Manager"
BUILDER_IDENTIFIER = "com.sylvan-stack.arbol-builder-manager"


class NativeBundle(NamedTuple):
    name: str
    identifier: str
    executable: str


# The bundles of each native component (BLD-0.34). The first one carries the component's installed Build
# number and its recipe's entry; one Build holds all of them and one promotion installs them together.
# Promotion installs them in the apps folder and leaves no payload, so that bundle is the stable Build's
# program (registered_entry).
NATIVE_APPLICATIONS: dict[str, tuple[NativeBundle, ...]] = {
    APP: (
        NativeBundle("Seqoya Lab", "com.sylvan-stack.arbol", "Seqoya Lab"),
        NativeBundle("Elma Chat", "com.sylvan-stack.elma-chat", "Elma Chat"),
        NativeBundle("Willo Station", "com.sylvan-stack.willo-station", "Willo Station"),
    ),
    BUILDER_MANAGER: (NativeBundle(BUILDER_TITLE, BUILDER_IDENTIFIER, BUILDER_MANAGER),),
}
SAFE_INTEGER = 2**53 - 1
# The ECMAScript date-time string format, which the records have always used (toISOString writes it).
# Digits are ASCII only, as in JavaScript.
DATE = re.compile(r"([+-]\d{6}|\d{4})(?:-(\d{2})(?:-(\d{2}))?)?"
                  r"(?:T(\d{2}):(\d{2})(?::(\d{2})(?:\.(\d+))?)?(Z|[+-]\d{2}:\d{2})?)?", re.ASCII)
# JavaScript's TimeClip: a time lies within 8.64e15 milliseconds of 1970.
TIME_LIMIT = 8_640_000_000_000_000
# Python reads at most this many digits as an integer; a longer JSON number is read as JavaScript reads it.
INTEGER_DIGITS = 4300
LONE_SURROGATE = re.compile("[\ud800-\udfff]")


def inside(folder: str, path: str) -> bool:
    """Whether path lies strictly within folder."""
    relative = os.path.relpath(path, folder)
    return relative not in (".", "..") and not relative.startswith(".." + os.sep) and not os.path.isabs(relative)


def entry_path(folder: str, entry: object) -> str | None:
    if not isinstance(entry, str) or entry == "" or os.path.isabs(entry):
        return None
    path = os.path.normpath(os.path.join(folder, entry))
    return path if inside(folder, path) else None


def text(value: object) -> bool:
    return isinstance(value, str) and value != ""


def days_from_civil(year: int, month: int, day: int) -> int:
    """Days from 1970-01-01 to a date of the proleptic Gregorian calendar (Howard Hinnant's algorithm)."""
    year -= month <= 2
    era = year // 400
    of_era = year - era * 400
    of_year = (153 * (month + (-3 if month > 2 else 9)) + 2) // 5 + day - 1
    return era * 146097 + of_era * 365 + of_era // 4 - of_era // 100 + of_year - 719468


def date(value: object) -> bool:
    """A time in the ECMAScript date-time string format that Date.parse accepts; other forms count as damaged
    (BLD-D15)."""
    return milliseconds(value) is not None


def milliseconds(value: object) -> int | None:
    """The time Date.parse gives a text in the ECMAScript date-time string format, in milliseconds since 1970, or
    None for a text in any other form."""
    match = DATE.fullmatch(value) if isinstance(value, str) else None
    if match is None:
        return None
    year, month, day, hour, minute, second, fraction, zone = match.groups()
    if year == "-000000" or (month and not 1 <= int(month) <= 12) or (day and not 1 <= int(day) <= 31):
        return None
    if hour is not None and (int(hour) > 24 or int(minute) > 59 or int(second or 0) > 59
                             or (int(hour) == 24 and (int(minute) or int(second or 0) or int(fraction or 0)))):
        return None
    if zone not in (None, "Z") and (int(zone[1:3]) > 23 or int(zone[4:6]) > 59):
        return None
    total = (days_from_civil(int(year), int(month or 1), int(day or 1)) * 86_400_000
             + ((int(hour or 0) * 60 + int(minute or 0)) * 60 + int(second or 0)) * 1000
             + int((fraction or "")[:3].ljust(3, "0")))
    if zone not in (None, "Z"):
        offset = (int(zone[1:3]) * 60 + int(zone[4:6])) * 60_000
        total += -offset if zone[0] == "+" else offset
    elif zone is None and hour is not None:
        total -= time.localtime().tm_gmtoff * 1000  # a date-time without an offset is local time
    return total if abs(total) <= TIME_LIMIT else None


def positive(value: object) -> bool:
    """A whole number from 1 to 2**53 - 1, as JSON gives it: 1 and 1.0 count, true does not."""
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return 1 <= value <= SAFE_INTEGER
    return isinstance(value, float) and value.is_integer() and 1 <= value <= SAFE_INTEGER


def trunk(component: str) -> bool:
    """Whether the component is a Trunk, arbol-trunk/<code name>."""
    return component.startswith(TRUNKS + "/")


def code_name(code: str) -> bool:
    """A Trunk's code name: one lower-case word of 1 to 32 letters and digits that starts with a letter, and
    neither a command word of `arbol-trunk` (BLD-0) nor a reserved code name (IMP-0.18)."""
    return (CODE_NAME.fullmatch(code) is not None and code not in COMMAND_WORDS
            and code not in RESERVED_CODE_NAMES)


def root_identifier(value: object) -> bool:
    return isinstance(value, str) and ROOT_PATTERN.fullmatch(value) is not None


def root_contracts(value: object) -> bool:
    """The versions of the Root Contract a Trunk implements: a nonempty list of distinct positive whole numbers."""
    return (isinstance(value, list) and bool(value) and all(positive(item) for item in value)
            and len({int(item) for item in value}) == len(value))


def schema_compatibility(value: object) -> bool:
    """A nonempty declaration with one minimum revision per supported compatibility version."""
    if not isinstance(value, list) or not value:
        return False
    versions: set[int] = set()
    for item in value:
        if not isinstance(item, dict) or set(item) != {"compatibilityVersion", "minRevision"}:
            return False
        version, minimum = item["compatibilityVersion"], item["minRevision"]
        if (type(version) is not int or not positive(version) or version in versions
                or type(minimum) is not int or not positive(minimum)):
            return False
        versions.add(version)
    return True


def installation_layout(record: Record) -> int | None:
    """Read the independent layout declaration, with layout 1 as the historical default."""
    value = record.get("installationLayout", 1)
    return value if type(value) is int and positive(value) else None


def layout_fits(record: Record) -> bool:
    return installation_layout(record) == INSTALLATION_LAYOUT


def backend_fits(record: Record, pair: tuple[int, int] | None) -> bool:
    if pair is None or "root" in record:
        return False
    revision, version = pair
    return any(item["compatibilityVersion"] == version and item["minRevision"] <= revision
               for item in record.get("schemaCompatibility", []))


def valid_record(value: object, component: str, build: str) -> bool:
    if (not isinstance(value, dict) or value.get("component") != component or value.get("build") != build
            or BUILD_PATTERN.fullmatch(build) is None or not text(value.get("packageVersion"))
            or not date(value.get("startedAt")) or value.get("status") not in STATUSES):
        return False
    source = value.get("source")
    if (not isinstance(source, dict) or not all(text(source.get(key)) for key in ("repository", "branch", "commit"))
            or not isinstance(source.get("uncommittedChanges"), bool)):
        return False
    checks = value.get("checks")
    if not isinstance(checks, list) or not all(
            isinstance(check, dict) and text(check.get("name")) and isinstance(check.get("passed"), bool)
            for check in checks):
        return False
    selection = value.get("promotionUnitTests")
    if "promotionUnitTests" in value and (
            component.endswith("-driver") or not isinstance(selection, list)
            or any(not text(name) for name in selection) or len(set(selection)) != len(selection)):
        return False
    if (installation_layout(value) is None
            or any(key in value and not positive(value[key]) for key in ("contract", "dataFormat"))):
        return False
    declares_schema = "schemaCompatibility" in value
    if declares_schema and not schema_compatibility(value["schemaCompatibility"]):
        return False
    # Legacy records stay readable so their Build numbers and history are preserved.
    if ("root" in value or component == "arbol-root") and not root_identifier(value.get("root")):
        return False
    if component == "arbol" and "root" not in value and not declares_schema:
        return False
    needs_root_contracts = "rootContracts" in value or (trunk(component) and not declares_schema)
    if needs_root_contracts and not root_contracts(value.get("rootContracts")):
        return False
    if any(key in value and not date(value[key]) for key in ("finishedAt", "prunedAt", "lockedAt")):
        return False
    if "entry" in value and entry_path("/build", value["entry"]) is None:
        return False
    packaged_candidate = value.get("packageOnly") is True and value.get("stableCandidate") is True
    if value["status"] in ("working", "withdrawn") and (
            not date(value.get("finishedAt")) or not text(value.get("entry"))
            or (not packaged_candidate and ((selection is None and not checks)
                or not set(selection or ()).issubset(check["name"] for check in checks)))
            or any(check["passed"] is not True for check in checks)):
        return False
    if value["status"] == "withdrawn":
        withdrawn = value.get("withdrawn")
        if not isinstance(withdrawn, dict) or not date(withdrawn.get("at")) or not text(withdrawn.get("reason")):
            return False
    return True


def refuse_constant(name: str) -> object:
    raise ValueError(f"{name} is not JSON")


def js_integer(text: str) -> int | float:
    """A JSON integer; one longer than Python reads becomes a float, infinite when too large, as in JavaScript."""
    return int(text) if len(text) <= INTEGER_DIGITS else float(text)


def numbered_folders(folder: str) -> list[str]:
    try:
        with os.scandir(folder) as entries:
            return [item.name for item in entries
                    if item.is_dir(follow_symlinks=False) and BUILD_PATTERN.fullmatch(item.name)]
    except FileNotFoundError:
        return []


def read_records(registry: str, component: str) -> list[Record]:
    """The valid records of a component, newest first. A damaged or missing record hides only its own Build."""
    folder = os.path.join(registry, component)
    records: list[Record] = []
    for build in numbered_folders(folder):
        try:
            # Bytes that are not UTF-8 read as U+FFFD, as the Node.js tool read them.
            with open(os.path.join(folder, build, "build.json"), encoding="utf-8", errors="replace") as stream:
                record: object = json.loads(stream.read(), parse_constant=refuse_constant, parse_int=js_integer)
            if isinstance(record, dict) and valid_record(record, component, build):
                records.append(record)
        except Exception:
            continue
    return sorted(records, key=lambda record: int(record["build"], 16), reverse=True)


def executable_entry(folder: str, entry: object) -> str | None:
    path = entry_path(folder, entry)
    if path is None:
        return None
    try:
        if (not inside(os.path.realpath(folder), os.path.realpath(path)) or not os.path.isfile(path)
                or not os.access(path, os.X_OK)):
            return None
    except (OSError, ValueError):  # ValueError: a path with a zero byte or a lone surrogate
        return None
    return path


def registered_entry(registry: str, record: Record) -> str | None:
    folder = str(build_payload_directory(registry, record["component"], record["build"]))
    entry = record.get("entry")
    native = NATIVE_APPLICATIONS.get(record["component"])
    if native is None or os.path.realpath(registry) != os.path.realpath(build_registry()):
        return executable_entry(folder, entry)
    # A stable native Build runs from its installed bundle, the first of its component (BLD-0.34).
    carrier = native[0]
    bundle = str(app_bundle(carrier.name))
    program = f"Contents/MacOS/{carrier.executable}"
    if (record["status"] != "working" or entry != f"{carrier.name}.app/{program}"
            or os.path.realpath(bundle) != bundle):
        return None
    try:
        with open(os.path.join(bundle, "Contents/Info.plist"), "rb") as stream:
            info = plistlib.load(stream)
        if (info.get("CFBundleIdentifier") == carrier.identifier
                and info.get("CFBundleExecutable") == carrier.executable
                and info.get("CFBundleVersion") == str(int(record["build"], 16))):
            return executable_entry(bundle, program)
    except (OSError, ValueError, AttributeError, plistlib.InvalidFileException):
        pass
    return None


def runnable(registry: str, record: Record) -> bool:
    return (not record.get("prunedAt") and record["status"] in ("working", "withdrawn")
            and registered_entry(registry, record) is not None)


def named_runnable(registry: str, record: Record) -> bool:
    """A Build named with -v: also a failed one whose program is there (BLD-D13). Never one still building."""
    return runnable(registry, record) or (
        not record.get("prunedAt") and record["status"] == "failed"
        and registered_entry(registry, record) is not None)


def deployment_failures(registry: str, component: str) -> dict[str, Record]:
    """Read component-local deployment refusals, including those recorded before recovery."""
    path = os.path.join(registry, component, ".failed-deployments.json")
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return {}
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
            raise ValueError(f"Invalid stable deployment ledger for {component}.")
        document = json.load(stream)
    if (not isinstance(document, dict) or document.get("schemaVersion") != 1
            or not isinstance(document.get("builds"), dict)):
        raise ValueError(f"Invalid stable deployment ledger for {component}.")
    failures: dict[str, Record] = document["builds"]
    for build, failure in failures.items():
        if (BUILD_PATTERN.fullmatch(build) is None or not isinstance(failure, dict)
                or failure.get("status") != "failed"
                or not re.fullmatch(r"[0-9a-f]{40}", str(failure.get("sourceCommit")))
                or not text(failure.get("reason")) or not date(failure.get("failedAt"))
                or BUILD_PATTERN.fullmatch(str(failure.get("restoredBuild"))) is None):
            raise ValueError(f"Invalid stable deployment entry for {component} Build {build}.")
    return failures


def deployment_failure(failures: dict[str, Record], record: Record) -> Record | None:
    return failures.get(record["build"]) or next(
        (failure for failure in failures.values() if failure["sourceCommit"] == record["source"]["commit"]), None
    )


def default_record(registry: str, records: list[Record]) -> Record | None:
    if not records:
        return None
    failures = deployment_failures(registry, records[0]["component"])
    return next((record for record in records if record["status"] == "working" and layout_fits(record)
                 and deployment_failure(failures, record) is None and runnable(registry, record)), None)


def plain(value: object) -> object:
    """Numbers as JSON.stringify writes them: a whole number without ".0", and null for one that is not finite."""
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return None
        return int(value) if value.is_integer() and abs(value) < 1e21 else value
    if isinstance(value, dict):
        return {key: plain(item) for key, item in value.items()}
    if isinstance(value, list):
        return [plain(item) for item in value]
    return value


def json_line(value: object) -> bytes:
    """One JSON document on one line. Text that is not valid Unicode is escaped, as JSON.stringify does."""
    return (json.dumps(plain(value), ensure_ascii=False, separators=(",", ":")) + "\n").encode(
        "utf-8", "backslashreplace")


def readable(value: object) -> bytes:
    """Text for a person, as UTF-8: a lone surrogate shows as U+FFFD."""
    return LONE_SURROGATE.sub("\ufffd", str(value)).encode("utf-8", "replace")


def write_all(fd: int, data: bytes) -> None:
    """Write everything, also to a descriptor the caller left non-blocking."""
    while data:
        try:
            data = data[os.write(fd, data):]
        except BlockingIOError:
            select.select([], [fd], [])


def standard_descriptors() -> None:
    """A closed standard input, output or error becomes /dev/null, as Node.js does when it starts."""
    for fd in (0, 1, 2):
        try:
            os.fstat(fd)
        except OSError:
            # Inheritable, so that the Build and the commands receive it too.
            os.set_inheritable(os.open(os.devnull, os.O_RDWR), True)


def warning(component: str, record: Record) -> str | None:
    """The line on standard error that says a Build named with -v is withdrawn, with the reason, or failed, with the
    step that failed (BLD-D13); None for a working one."""
    if record["status"] == "withdrawn":
        return f"{component}@{record['build']} is withdrawn: {record['withdrawn']['reason']}\n"
    if record["status"] == "failed":
        failure = record.get("failure")
        step = (f"{failure.get('stage')} {failure.get('name')}: {failure.get('message')}"
                if isinstance(failure, dict) else "see build.log")
        return f"{component}@{record['build']} is failed: {step}\n"
    return None


def record_start(folder: str) -> None:
    """Best-effort last-start replacement, without a lock, retry or flush (BLD-0.24, BLD-D19).

    Run before restoring SIGXFSZ: Python ignores it, so a file-size limit becomes a caught write error.
    Only a complete timestamp replaces the old one, and only our own temporary file is removed.
    """
    stamp = time.time_ns()
    temporary = os.path.join(folder, f"last-start.{os.getpid()}.{stamp}.tmp")
    created = False
    try:
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        created = True
        with os.fdopen(fd, "wb") as stream:
            value = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(stamp // 1_000_000_000))
            stream.write(f"{value}.{stamp // 1_000_000 % 1000:03d}Z\n".encode("ascii"))
        os.replace(temporary, os.path.join(folder, "last-start"))
    except OSError:
        pass  # start the Build even when its folder cannot record the start
    finally:
        if created:
            try:
                os.unlink(temporary)
            except OSError:
                pass



def open_use_guard(registry: str, component: str, number: str, *, exclusive: bool = False) -> int:
    """An empty regular guard outside the image; never replace or unlink its inode."""
    folder = os.path.join(registry, component, ".uses")
    try:
        os.mkdir(folder, 0o700)
    except FileExistsError:
        pass
    directory = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fd = os.open(number, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=directory)
    finally:
        os.close(directory)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError("The Build use guard is not a regular file.")
        fcntl.flock(fd, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        return fd
    except BaseException:
        os.close(fd)
        raise


def hold_build_use(registry: str, component: str, number: str) -> int | None:
    """Keep a nonblocking shared guard through exec; guard I/O cannot make a start fail."""
    try:
        fd = open_use_guard(registry, component, number)
    except BlockingIOError:
        raise OSError(f"Build {component}@{number} is being pruned; try it again.") from None
    except OSError:
        return None
    try:
        os.set_inheritable(fd, True)
    except OSError:
        os.close(fd)
        return None
    return fd


def close_build_use(fd: int | None) -> None:
    if fd is not None:
        try:
            os.close(fd)
        except OSError:
            pass


def launch(registry: str, component: str, args: list[str], *, schema: tuple[int, int] | None = None,
           schema_error: tuple[str, str] | None = None,
           driver_launch: Callable[[str, str, Record, list[str], str, int | None], int] | None = None) -> int:
    """Choose the Build and replace this process with its program; return a status only when it cannot."""
    standard_descriptors()
    # A Ctrl-C while the Build is being chosen ends the launcher quietly, as it would end the Build;
    # a SIGINT the caller ignores stays ignored. (The launcher's first lines do the same, earlier.)
    if signal.getsignal(signal.SIGINT) is signal.default_int_handler:
        signal.signal(signal.SIGINT, signal.SIG_DFL)
    use_descriptor: int | None = None
    try:
        if component == "arbol-browser":
            home = Path(pwd.getpwuid(os.getuid()).pw_dir)
            if os.path.abspath(registry) == str(build_registry(home)):
                stable_entry = str(browser_launcher(home))
                signal.signal(signal.SIGPIPE, signal.SIG_DFL)
                signal.signal(signal.SIGXFSZ, signal.SIG_DFL)
                os.execv(stable_entry, [stable_entry, *args])
        registered = read_records(registry, component)
        records = [record for record in registered if layout_fits(record)]
        if component == "arbol":
            if schema is None:
                code, message = schema_error or ("schema_invalid", "The installed schema has not been verified.")
                write_all(1, json_line({"error": {"code": code, "message": message}}))
                return 1
            records = [record for record in records if backend_fits(record, schema)]
        available = [record["build"] for record in records if named_runnable(registry, record)]
        selected: Record | None = None
        number: str | None = None
        if args[:1] == ["-v"]:
            number = args[1] if len(args) > 1 else ""
            if number and BUILD_PATTERN.fullmatch(number):
                selected = next((record for record in records
                                 if record["build"] == number and named_runnable(registry, record)), None)
            args = args[2:]
        else:
            selected = default_record(registry, records)
        if selected is None:
            eligible = {record["build"] for record in records}
            incompatible = any(
                record["build"] not in eligible and (
                    (record["status"] == "working" and runnable(registry, record)) if number is None
                    else (record["build"] == number and named_runnable(registry, record))
                )
                for record in registered
            )
            code = "no_fit" if incompatible else "build_unavailable"
            message = (f"No runnable Build selected for {component} on installation layout {INSTALLATION_LAYOUT}. "
                       f"Compatible runnable Builds: {', '.join(available) or 'none'}.")
            write_all(1, json_line({"error": {"code": code, "message": message, "available": available}}))
            return 1
        line = warning(component, selected)
        if line is not None:
            try:
                write_all(2, readable(line))
            except OSError:
                pass  # the warning is a courtesy; the Build starts without it
        entry = registered_entry(registry, selected)
        if entry is None:
            raise OSError(f"The program of {component}@{selected['build']} is no longer there.")
        use_descriptor = hold_build_use(registry, component, selected["build"])
        record_start(os.path.join(registry, component, selected["build"]))
        # Python ignores these two signals when it starts; a direct start would leave them at their default.
        signal.signal(signal.SIGPIPE, signal.SIG_DFL)
        signal.signal(signal.SIGXFSZ, signal.SIG_DFL)
        if driver_launch is not None:
            if component not in ("arbol-claude-driver", "arbol-codex-driver", "arbol-mimo-driver", "arbol-pi-driver"):
                raise OSError("Driver admission applies only to the four registered Drivers.")
            return driver_launch(registry, component, selected, args, entry, use_descriptor)
        # Browser-private selection context, never a public command option. Overwrite
        # a caller copy. Other components retain their exact environment behavior.
        if component == "arbol-browser":
            os.environ["ARBOL_BROWSER_SELECTION"] = json.dumps({
                "format": 1, "build": selected["build"], "explicit": number is not None,
                "directory": os.path.realpath(os.path.join(registry, component, selected["build"])),
                "guard": os.path.realpath(os.path.join(registry, component, ".uses", selected["build"])),
            }, separators=(",", ":"))
        # execv passes the environment, including the browser-only context above.
        os.execv(entry, [entry, *args])
    except Exception as error:
        try:
            write_all(1, json_line({"error": {"code": "launch_failed", "message": str(error)}}))
        except OSError:
            pass
        return 1
    finally:
        close_build_use(use_descriptor)
