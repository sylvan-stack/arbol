"""Read saved Oh My CPA metrics from its local console. No browser session is required."""

from __future__ import annotations

import hashlib
import json
import os
import re
import socket
import stat
import sys
from collections.abc import Callable
from contextlib import closing
from http.client import HTTPConnection, HTTPException
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

Params = dict[str, Any]

# Only these account-wide windows have an equivalent on the Subscription page.
WINDOWS = {"claude": {"five_hour": 300, "seven_day": 10_080}, "codex": {"weekly": 10_080, "primary": 300}}
PROXY_FAMILIES = {"claude": ("claude", "anthropic"), "codex": ("codex", "chatgpt"), "kimi": ("pi", "kimi-coding")}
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
            active = {(f.get("provider"), f.get("auth_index")) for f in files
                      if f.get("provider") in PROXY_FAMILIES and not f.get("disabled")
                      and isinstance(f.get("auth_index"), str) and f["auth_index"]}
            bindings = proxy_bindings(listing, files)
            for item in snapshots:
                provider, index = item.get("provider"), item.get("auth_index")
                if not isinstance(provider, str) or not isinstance(index, str) or (provider, index) not in active:
                    continue
                credential = hashlib.sha256(f"{provider}\0{index}".encode()).hexdigest()
                for window in item["windows"]:
                    observed = item["observed_at_ms"]
                    row = proxy_quota(provider, window, observed, as_of)
                    if not row:
                        continue
                    binding = bindings.get((provider, index))
                    if binding:
                        driver, account = binding
                        row.update(driver=driver, subscription=account["id"],
                                   createdAt=account["createdAt"], checkedAt=account["checkedAt"])
                        # Only legacy account-wide rows feed Vigor's existing estimate path.
                        if provider in WINDOWS and row["label"] in ("Five hours", "Seven days"):
                            try:
                                totals = window_metrics(get, index, provider, window, observed, as_of)
                            except (OSError, HTTPException, ValueError, KeyError, TypeError):
                                conn.close()
                                totals = None
                            if totals:
                                row.update(totals)
                    rows.append(dict(row, credential=credential, provider=provider))
            return rows


def proxy_bindings(listing: Params, files: list[Params]) -> dict[tuple[str, str], tuple[str, Params]]:
    claims: dict[tuple[str, str], list[tuple[str, Params]]] = {}
    for provider, (driver, family) in PROXY_FAMILIES.items():
        for entry in listing.get("drivers", []):
            if entry.get("driver") != driver or entry.get("error"):
                continue
            for account in entry.get("subscriptions", []):
                email = account.get("account", {}).get("email", "").strip().casefold()
                if (account.get("family") != family or not email or account.get("state") != "signed_in"
                        or not account.get("createdAt") or not account.get("checkedAt")):
                    continue
                indexes = [f.get("auth_index") for f in files if f.get("provider") == provider
                           and not f.get("disabled") and str(f.get("email", "")).strip().casefold() == email]
                if len(indexes) == 1 and isinstance(indexes[0], str) and indexes[0]:
                    claims.setdefault((provider, indexes[0]), []).append((driver, account))
    return {key: accounts[0] for key, accounts in claims.items() if len(accounts) == 1}


def proxy_quota(provider: str, window: Params, observed: int, as_of: int) -> Params | None:
    if window.get("is_physical_unavailable"):
        return None
    start, reset, used = (window.get(key) for key in ("cycle_start_ms", "cycle_reset_ms", "used_percent"))
    hours = window.get("period_hours")
    if (type(start) is not int or type(reset) is not int or type(observed) is not int or type(as_of) is not int
            or not 0 < start <= observed <= as_of < reset <= 8_640_000_000_000_000
            or not isinstance(used, (int, float)) or isinstance(used, bool) or not 0 <= used <= 100):
        return None
    if not isinstance(hours, (int, float)) or isinstance(hours, bool) or not 0 < hours <= 32 * 24:
        if provider != "kimi" or not 0 < reset - start <= 32 * 24 * 3_600_000:
            return None
        hours = (reset - start) / 3_600_000
    minutes = round(hours * 60)
    if minutes < 1 or not isinstance(window.get("window_id"), str):
        return None
    key = window["window_id"]
    if provider == "claude" and key == "seven_day_fable" and minutes == 10_080:
        label = "Seven days · Fable"
    elif minutes == 10_080 and (provider, key) in (("claude", "seven_day"), ("codex", "weekly")):
        label = "Seven days"
    elif minutes == 300 and ((provider == "claude" and key == "five_hour") or (provider == "codex" and key in ("primary", "five_hour"))):
        label = "Five hours"
    elif provider == "kimi" and (key.startswith("kimi_") or key == "five_hour"):
        label = {300: "Five hours", 1440: "Daily", 10_080: "Seven days"}.get(minutes, "Kimi Code allowance")
        if 28 * 1440 <= minutes <= 32 * 1440:
            label = "Monthly, Kimi Code"
    else:
        return None
    return dict(label=label, minutes=minutes, observedAt=observed, resetsAt=reset, usedPercent=used,
                measuredAt=as_of, approximateReset=window.get("is_approximate") is True)


def window_metrics(get: Callable[[str], Params], index: str, driver: str, window: Params,
                   observed: int, as_of: int) -> Params | None:
    minutes = WINDOWS[driver].get(window.get("window_id", ""))
    if not minutes or window.get("period_hours") != minutes / 60 or window.get("is_physical_unavailable"):
        return None
    start, reset, used = window["cycle_start_ms"], window["cycle_reset_ms"], window["used_percent"]
    if (type(start) is not int or type(reset) is not int or type(observed) is not int or type(as_of) is not int
            or not 0 < start <= observed <= as_of < reset <= 8_640_000_000_000_000
            or not isinstance(used, (int, float)) or isinstance(used, bool) or not 0 <= used <= 100):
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
    # The catalogue is only for attaching a credential to a Driver card.
    listing: Params = {}
    try:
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
        if isinstance(reply["result"], dict):
            listing = reply["result"]
    except (OSError, ValueError):
        pass
    return ProxyUsage(Path.home()).read(listing)


if __name__ == "__main__":
    try:
        print(json.dumps({"windows": read_app_windows(Path(sys.argv[1]))}, allow_nan=False))
    except (OSError, ValueError, KeyError, TypeError):
        sys.exit("Could not read local subscription usage.")
