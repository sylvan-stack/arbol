"""The identity of a running process: its PID and its exact start time in microseconds."""

from __future__ import annotations

import ctypes
import errno
import os
import sys
from datetime import UTC, datetime, timedelta
from functools import lru_cache

Identity = dict[str, int | str]


class BsdInfo(ctypes.Structure):
    """Public sys/proc_info.h proc_bsdinfo, 64-bit Darwin layout."""

    _fields_ = [
        ("flags", ctypes.c_uint32), ("status", ctypes.c_uint32), ("xstatus", ctypes.c_uint32),
        ("pid", ctypes.c_uint32), ("ppid", ctypes.c_uint32), ("uid", ctypes.c_uint32),
        ("gid", ctypes.c_uint32), ("ruid", ctypes.c_uint32), ("rgid", ctypes.c_uint32),
        ("svuid", ctypes.c_uint32), ("svgid", ctypes.c_uint32), ("reserved", ctypes.c_uint32),
        ("comm", ctypes.c_char * 16), ("name", ctypes.c_char * 32),
        ("nfiles", ctypes.c_uint32), ("pgid", ctypes.c_uint32), ("jobc", ctypes.c_uint32),
        ("tdev", ctypes.c_uint32), ("tpgid", ctypes.c_uint32), ("nice", ctypes.c_int32),
        ("start_sec", ctypes.c_uint64), ("start_usec", ctypes.c_uint64),
    ]


@lru_cache(maxsize=1)
def library() -> ctypes.CDLL:
    if sys.platform != "darwin" or ctypes.sizeof(BsdInfo) != 136:
        raise ValueError("Process identity is available on 64-bit macOS only.")
    lib = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
    lib.proc_pidinfo.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int]
    lib.proc_pidinfo.restype = ctypes.c_int
    return lib


def running_identity(pid: int) -> Identity | None:
    """The identity of a live process of this user, or None when no such process runs."""
    value = BsdInfo()
    ctypes.set_errno(0)
    size = library().proc_pidinfo(pid, 3, 0, ctypes.byref(value), ctypes.sizeof(value))
    if not size and ctypes.get_errno() == errno.ESRCH:
        return None
    if size != 136 or value.pid != pid or value.uid != os.getuid():
        raise ValueError(f"Cannot inspect process {pid}.")
    if value.status == 5:  # Public sys/proc.h SZOMB is not a live identity.
        return None
    started = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(seconds=value.start_sec, microseconds=value.start_usec)
    return {"pid": pid, "startedAt": started.isoformat(timespec="microseconds").replace("+00:00", "Z")}


def process_identity(pid: int) -> Identity:
    identity = running_identity(pid)
    if identity is None:
        raise ValueError(f"Process {pid} is not running.")
    return identity


def matches(identity: Identity) -> bool:
    """Whether the process that had this identity still runs."""
    return running_identity(int(identity["pid"])) == identity
