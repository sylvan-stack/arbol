"""Resolve lost or unknown Driver custody by terminating processes (DRV-6.27).

A process is identified by its PID and kernel process-start time only
(DRV-6.26). Callers hold every exclusive cohort guard: the deployment mutex or
the Build-use guards, every Driver's control mutex and every Driver's
exclusive admission lease. Nothing here runs automatically; only the closed
deployment's drain and the installed custody recovery call it.
"""

from __future__ import annotations

import ctypes
import os
import signal
import struct
import time
from collections.abc import Iterable
from pathlib import Path

from arbol_installation.paths import build_payload_directory

from .driver_admission import (
    COMPONENTS,
    Authority,
    Object,
    Refusal,
    decode,
    normal_context,
    private_directory,
    read,
    read_bytes,
    valid_token,
    validate_retired,
    without_retired,
)
from .driver_payload import Payload
from .driver_process import BsdInfo, identity_record, library, matches, start_string

TERM_SECONDS = 10
LIMIT_SECONDS = 30
_PROC_ALL_PIDS = 1
_PIDINFO_BSD = 3
_CTL_KERN = 1
_KERN_ARGMAX = 8
_KERN_PROCARGS2 = 49
_MAX_RECORDS = 100000
_LIVE = (2, 3, 4)  # Public sys/proc.h SRUN, SSLEEP and SSTOP.


def _key(identity: Object) -> tuple[int, str]:
    return identity["pid"], identity["startedAt"]


def _unique(identities: Iterable[Object]) -> list[Object]:
    found: dict[tuple[int, str], Object] = {}
    for identity in identities:
        identity_record(identity)
        found.setdefault(_key(identity), {"pid": identity["pid"], "startedAt": identity["startedAt"]})
    return [found[key] for key in sorted(found)]


def recorded_identities(authority: Authority) -> list[Object]:
    """Every recorded identity in one component's live custody trees.

    Each active writer, each handoff context's process and parent, and so each
    pending handoff's child, which only its context names. Records written
    before DRV-6.26 are read here only to terminate and archive them. A
    malformed record refuses: termination never guesses which process it meant.
    """
    identities: list[Object] = []
    count = 0
    root = private_directory(authority.folder / "writers")
    for invocation in sorted(root.iterdir()):
        if not valid_token(invocation.name):
            raise Refusal(f"{authority.component} has a malformed writer folder.")
        for path in sorted(private_directory(invocation).iterdir()):
            count += 1
            if count > _MAX_RECORDS or not path.name.endswith(".json"):
                raise Refusal(f"{authority.component} has an unexpected writer record.")
            writer = validate_retired("writer", read(path))
            if writer["component"] != authority.component or writer["invocation"] != invocation.name:
                raise Refusal(f"{authority.component} has a writer record from elsewhere.")
            if writer["phase"] == "active":
                identities.append({"pid": writer["pid"], "startedAt": writer["startedAt"]})
    for path in sorted(private_directory(authority.folder / "handoffs").iterdir()):
        count += 1
        if count > _MAX_RECORDS or not path.name.endswith(".json"):
            raise Refusal(f"{authority.component} has an unexpected handoff record.")
        if not path.name.endswith(".context.json"):
            continue
        context = without_retired(decode(read_bytes(path)))
        normal_context(context)
        if context["component"] != authority.component:
            raise Refusal(f"{authority.component} has a handoff context from elsewhere.")
        parent = context["parent"]
        identities.append(context["process"])
        identities.append({"pid": parent["pid"], "startedAt": parent["startedAt"]})
    return _unique(identities)


def payload_roots(registry: Path, providers: Iterable[Payload]) -> list[Path]:
    """The Drivers' installed payload folders and each named provider's own ``driver-payload``.

    Only the provider Builds a gate names count, and only their ``driver-payload``
    subtree: the rest of the ``arbol`` stable folder holds other Arbol processes,
    such as the backend, which termination never signals.
    """
    roots: list[Path] = []
    for component in COMPONENTS:
        folder = build_payload_directory(registry, component, "0").parent
        if os.path.lexists(folder):
            roots.append(Path(os.path.realpath(folder)))
    for provider in providers:
        if provider.component != "arbol":
            raise Refusal("Termination names a provider payload that is not Arbol's.")
        roots.append(Path(os.path.realpath(provider.root)))
    return sorted(set(roots))


def _bsd(pid: int) -> BsdInfo | None:
    value = BsdInfo()
    size = library().proc_pidinfo(pid, _PIDINFO_BSD, 0, ctypes.byref(value), ctypes.sizeof(value))
    if size != ctypes.sizeof(value) or value.pid != pid:
        return None
    return value


def _pids() -> list[int]:
    lib = library()
    lib.proc_listpids.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_int]
    lib.proc_listpids.restype = ctypes.c_int
    capacity = 4096
    for _ in range(6):
        buffer = (ctypes.c_int * capacity)()
        used = lib.proc_listpids(_PROC_ALL_PIDS, 0, buffer, ctypes.sizeof(buffer))
        if used <= 0:
            raise Refusal("The running process list is unavailable.")
        count = used // ctypes.sizeof(ctypes.c_int)
        if count < capacity:
            return sorted({pid for pid in buffer[:count] if pid > 0})
        capacity *= 2
    raise Refusal("The running process list is outside its bound.")


def _executable(pid: int) -> str | None:
    lib = library()
    lib.proc_pidpath.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
    lib.proc_pidpath.restype = ctypes.c_int
    buffer = ctypes.create_string_buffer(4096)
    size = lib.proc_pidpath(pid, buffer, ctypes.sizeof(buffer))
    if size <= 0:
        return None
    return os.fsdecode(buffer.raw[:size])


def _arguments(pid: int) -> list[str]:
    """Public KERN_PROCARGS2 layout: argc, executable path, padding, argv."""
    libc = ctypes.CDLL(None, use_errno=True)
    libc.sysctl.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p,
                            ctypes.POINTER(ctypes.c_size_t), ctypes.c_void_p, ctypes.c_size_t]
    libc.sysctl.restype = ctypes.c_int
    maximum = ctypes.c_int(0)
    size = ctypes.c_size_t(ctypes.sizeof(maximum))
    name = (ctypes.c_int * 2)(_CTL_KERN, _KERN_ARGMAX)
    if libc.sysctl(name, 2, ctypes.byref(maximum), ctypes.byref(size), None, 0) != 0 or maximum.value <= 0:
        return []
    buffer = ctypes.create_string_buffer(maximum.value)
    size = ctypes.c_size_t(maximum.value)
    query = (ctypes.c_int * 3)(_CTL_KERN, _KERN_PROCARGS2, pid)
    if libc.sysctl(query, 3, buffer, ctypes.byref(size), None, 0) != 0 or size.value < 4:
        return []
    raw = buffer.raw[:size.value]
    argc, = struct.unpack("i", raw[:4])
    _path, _, rest = raw[4:].partition(b"\0")
    values = rest.lstrip(b"\0").split(b"\0")
    return [os.fsdecode(value) for value in values[:max(0, min(argc, 64))]]


def _inside(path: str, roots: list[Path]) -> bool:
    if not os.path.isabs(path):
        return False
    real = Path(os.path.realpath(path))
    return any(real == root or real.is_relative_to(root) for root in roots)


def _protected() -> set[int]:
    """This recovering process and its ancestors are never signalled."""
    protected: set[int] = set()
    pid = os.getpid()
    while pid > 1 and pid not in protected and len(protected) < 1024:
        protected.add(pid)
        info = _bsd(pid)
        if info is None:
            break
        pid = int(info.ppid)
    return protected


def payload_processes(registry: Path, providers: Iterable[Payload]) -> list[Object]:
    """Running processes of this account executing from a registered payload.

    The executable, or the interpreter's entry (its first non-option argument),
    lies inside a Driver's installed payload folder or a named provider's
    ``driver-payload``.
    """
    roots = payload_roots(registry, providers)
    if not roots:
        return []
    protected = _protected()
    found: list[Object] = []
    for pid in _pids():
        if pid in protected:
            continue
        info = _bsd(pid)
        if info is None or info.uid != os.getuid() or info.status not in _LIVE:
            continue
        executable = _executable(pid)
        entry = next((argument for argument in _arguments(pid)[1:] if not argument.startswith("-")), None)
        if not ((executable is not None and _inside(executable, roots))
                or (entry is not None and _inside(entry, roots))):
            continue
        try:
            identity = {"pid": pid, "startedAt": start_string(int(info.start_sec), int(info.start_usec))}
            if matches(identity):
                found.append(identity)
        except Refusal:
            continue  # It exited or changed between the two observations.
    return _unique(found)


def collect(registry: Path, authorities: list[Authority], providers: Iterable[Payload]) -> Object:
    """What termination would signal: the recorded identities and the payload processes.

    ``providers`` are the gate provider payloads in play: the installed one, and
    during a deployment also the one it replaces or installs.
    """
    recorded = _unique(identity for authority in authorities for identity in recorded_identities(authority))
    known = {_key(identity) for identity in recorded}
    payload = [identity for identity in payload_processes(registry, providers) if _key(identity) not in known]
    return {"recorded": recorded, "payload": payload}


def _alive(identities: list[Object]) -> list[Object]:
    alive: list[Object] = []
    for identity in identities:
        current = _bsd(identity["pid"])
        if current is None or current.status not in _LIVE or current.uid != os.getuid():
            continue  # Gone, a zombie, or the PID now belongs to another account.
        if start_string(int(current.start_sec), int(current.start_usec)) == identity["startedAt"]:
            alive.append(identity)
    return alive


def _signal(identities: list[Object], number: int) -> None:
    for identity in _alive(identities):
        try:
            os.kill(identity["pid"], number)
        except ProcessLookupError:
            pass
        except PermissionError:
            raise Refusal("A Driver process cannot be signalled by this account.") from None


def terminate(collected: Object) -> list[Object]:
    """Send SIGTERM, then SIGKILL after 10 seconds, and give up after 30 seconds.

    Returns the identities that were running and are now gone, for the
    recovery journal. Refuses while any collected process still matches its
    PID and start time; the caller keeps admission closed.
    """
    identities = _unique([*collected["recorded"], *collected["payload"]])
    protected = _protected()
    running = _alive(identities)
    if any(identity["pid"] in protected for identity in running):
        raise Refusal("A recorded Driver process is this recovery or its caller; run it from another shell.")
    started = time.monotonic()
    _signal(running, signal.SIGTERM)
    killed = False
    while True:
        remaining = _alive(running)
        if not remaining:
            return running
        elapsed = time.monotonic() - started
        if elapsed >= LIMIT_SECONDS:
            raise Refusal(f"{len(remaining)} Driver process(es) survived termination; admission stays closed.")
        if not killed and elapsed >= TERM_SECONDS:
            _signal(remaining, signal.SIGKILL)
            killed = True
        time.sleep(0.05)
