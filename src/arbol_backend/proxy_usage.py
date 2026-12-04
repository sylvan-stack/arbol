"""Read saved Oh My CPA metrics from its local console. No browser session is required."""

from __future__ import annotations

import json
import os
import re
import socket
import stat
import sys
from collections.abc import Callable, Iterator
from contextlib import closing
from http.client import HTTPConnection
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

Params = dict[str, Any]

# Only these account-wide windows have an equivalent on the Subscription page.
WINDOWS = {"claude": {"five_hour": 300, "seven_day": 10_080}, "codex": {"weekly": 10_080, "primary": 300}}
MAX_RESPONSE = 4 * 1024 * 1024


class ProxyUsage:
    def __init__(self, home: Path) -> None:
        self.settings = home / ".local/share/oh-my-cpa/.env"
        self.cookie = ""

    def read(self, listing: Params) -> list[Params]:
        try:
            descriptor = os.open(self.settings, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return []
        with os.fdopen(descriptor, "rb") as stream:
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise ValueError("Invalid console settings")
            raw = stream.read(16385)
            if len(raw) > 16384:
                raise ValueError("Invalid console settings")
        env = dict(line.split("=", 1) for line in raw.decode().splitlines() if "=" in line and not line.startswith("#"))
        address = env.get("OMCPA_LISTEN_ADDR", "127.0.0.1:8080")
        base = env.get("OMCPA_BASE_PATH", "/").rstrip("/")
        if not re.fullmatch(r"127\.0\.0\.1:[0-9]{1,5}", address) or not re.fullmatch(r"(?:/[\w-]+)*", base):
            raise ValueError("Expected local console")

        with closing(HTTPConnection("127.0.0.1", int(address.split(":")[1]), timeout=4)) as conn:
            def get(path: str) -> Params:
                for attempt in range(2):
                    if not self.cookie:
                        conn.request("POST", base + "/api/auth/login", json.dumps({"password": env["OMCPA_CPA_MANAGEMENT_KEY"]}),
                                     {"Content-Type": "application/json"})
                        with conn.getresponse() as response:
                            if response.status != 200:
                                raise ValueError("Console login failed")
                            cookies = SimpleCookie()
                            cookies.load(response.getheader("Set-Cookie", ""))
                            self.cookie = cookies["omc_session"].OutputString(attrs=[])
                            response.read(4096)
                    conn.request("GET", base + "/api/v1/management/" + path, headers={"Cookie": self.cookie})
                    with conn.getresponse() as response:
                        if response.status == 401 and attempt == 0:
                            self.cookie = ""
                            conn.close()
                            continue
                        if response.status != 200:
                            raise ValueError("Console unavailable")
                        payload = response.read(MAX_RESPONSE + 1)
                        if len(payload) > MAX_RESPONSE:
                            raise ValueError("Oversized console response")
                        data = json.loads(payload)
                        if not isinstance(data, dict):
                            raise ValueError("Invalid console response")
                        return data
                raise ValueError("Console session unavailable")

            files = get("auth-files")["files"]
            quota = get("trends/quota")
            snapshots = quota["items"]
            as_of = quota["as_of_ms"]
            rows: list[Params] = []
            for name, account, index in matched_accounts(listing, files):
                for item in snapshots:
                    if item.get("provider") == name and item.get("auth_index") == index:
                        for window in item["windows"]:
                            row = window_metrics(get, index, name, window, item["observed_at_ms"], as_of)
                            if row:
                                rows.append(dict(row, driver=name, subscription=account["id"],
                                                 createdAt=account["createdAt"], checkedAt=account["checkedAt"]))
            return rows


def matched_accounts(listing: Params, files: list[Params]) -> Iterator[tuple[str, Params, str]]:
    for driver in listing["drivers"]:
        name = driver["driver"]
        if name not in WINDOWS:
            continue
        for account in driver.get("subscriptions", []):
            email = account.get("account", {}).get("email", "").casefold()
            if not email or account["state"] != "signed_in" or not account.get("checkedAt"):
                continue
            matches = [f["auth_index"] for f in files if f.get("provider") == name and not f.get("disabled")
                       and str(f.get("email", "")).casefold() == email]
            if len(matches) == 1 and isinstance(matches[0], str) and matches[0]:
                yield name, account, matches[0]


def window_metrics(get: Callable[[str], Params], index: str, driver: str, window: Params,
                   observed: int, as_of: int) -> Params | None:
    minutes = WINDOWS[driver].get(window.get("window_id", ""))
    if not minutes or window.get("period_hours") != minutes / 60 or window.get("is_physical_unavailable"):
        return None
    start, reset, used = window["cycle_start_ms"], window["cycle_reset_ms"], window["used_percent"]
    if (not all(type(v) is int and 0 < v < 2**53 for v in (start, reset, observed, as_of))
            or not start <= observed <= as_of < reset or type(used) not in (int, float) or not 0 <= used <= 100):
        return None
    query = urlencode({"auth_index": index, "preset": "custom", "from": start, "to": as_of})
    totals = get("trends/usage?" + query)["totals"]
    counts = {key: totals.get(field) for key, field in (
        ("requests", "requests"), ("totalTokens", "total_tokens"), ("promptTokens", "prompt_tokens"),
        ("outputTokens", "completion_tokens"))}
    if not all(type(v) is int and 0 <= v < 2**53 for v in counts.values()):
        return None
    return dict(counts, minutes=minutes, observedAt=observed, resetsAt=reset, usedPercent=used, measuredAt=as_of)

def read_app_windows(backend: Path) -> list[Params]:
    """The native app can request the public catalogue from earlier installed backends."""
    for directory in (backend.parent.parent, backend.parent):
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("Invalid installation directory")
    info = backend.lstat()
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("Invalid installation socket")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(12)
        connection.connect(str(backend))
        with connection.makefile("rb") as stream:
            hello = json.loads(stream.readline(65536))
            if hello.get("type") != "hello" or hello.get("bridge") != 2:
                raise ValueError("Invalid installation greeting")
            connection.sendall(b'{"type":"call","id":"usage","method":"accounts.list","params":{}}\n')
            reply = json.loads(stream.readline(1024 * 1024))
            if reply.get("type") != "reply" or reply.get("id") != "usage" or "result" not in reply:
                raise ValueError("Account catalogue unavailable")
    return ProxyUsage(Path.home()).read(reply["result"])


if __name__ == "__main__":
    try:
        print(json.dumps({"windows": read_app_windows(Path(sys.argv[1]))}, allow_nan=False))
    except (OSError, ValueError, KeyError, TypeError):
        sys.exit("Could not read local subscription usage.")
