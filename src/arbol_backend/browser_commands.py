"""Profile operations of the retired Arbol Browser. Every call reports the Browser as unavailable."""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from .model import Identity, Refused

PROFILE = re.compile(r"[a-z](?:[a-z0-9-]{0,62}[a-z0-9])?\Z")
SEQOYA_PROFILE = re.compile(r"seqoya-[0-9a-f]{32}\Z")
INSTANCE = re.compile(r"prf_[A-Za-z0-9_-]{22}\Z")
REQUEST = re.compile(r"create_[A-Za-z0-9_-]{22}\Z")
HOST = re.compile(r"ins_[A-Za-z0-9_-]{22}\Z")
TAB = re.compile(r"tab_[A-Za-z0-9_-]{22}\Z")
USAGE_CLAIM = re.compile(r"[A-Za-z0-9_-]{43}\Z")
MANAGEMENT_FIELDS = {"format", "id", "instance", "creationRequest", "createdAt"}
BROWSER_SECONDS = 65.0


class UnsupportedBoundOpen(Exception):
    pass


def unavailable() -> Refused:
    return Refused("browser_unavailable", "The selected signed Browser could not verify this profile operation.")


@dataclass(frozen=True)
class BrowserProfile:
    profile: str
    instance: str
    request: str


def record(value: Any, *, listing: bool = False) -> BrowserProfile:
    fields = MANAGEMENT_FIELDS | {"running"} if listing else MANAGEMENT_FIELDS
    if (not isinstance(value, dict) or value.keys() != fields or type(value["format"]) is not int
            or value["format"] != 2 or not isinstance(value["id"], str) or PROFILE.fullmatch(value["id"]) is None
            or not isinstance(value["instance"], str) or INSTANCE.fullmatch(value["instance"]) is None
            or not isinstance(value["creationRequest"], str) or REQUEST.fullmatch(value["creationRequest"]) is None
            or not isinstance(value["createdAt"], str) or len(value["createdAt"]) > 40
            or "T" not in value["createdAt"] or (listing and type(value["running"]) is not bool)):
        raise unavailable()
    try:
        if datetime.fromisoformat(value["createdAt"]).utcoffset() != timedelta(0):
            raise unavailable()
    except ValueError as error:
        raise unavailable() from error
    return BrowserProfile(value["id"], value["instance"], value["creationRequest"])


class BrowserCommands:
    def __init__(self, identity: Identity) -> None:
        self.identity = identity

    async def list(self, profile: str | None = None) -> dict[str, BrowserProfile]:
        if profile is not None and PROFILE.fullmatch(profile) is None:
            raise unavailable()
        arguments = ("profiles", "list") if profile is None else ("profiles", "list", profile)
        reply = await self.execute(*arguments)
        if reply.keys() != {"profiles"} or not isinstance(reply["profiles"], list) or len(reply["profiles"]) > 4096:
            raise unavailable()
        profiles: dict[str, BrowserProfile] = {}
        for item in reply["profiles"]:
            observed = record(item, listing=True)
            if observed.profile in profiles:
                raise unavailable()
            profiles[observed.profile] = observed
        return profiles

    async def create(self, profile: str, request: str) -> BrowserProfile:
        if SEQOYA_PROFILE.fullmatch(profile) is None or REQUEST.fullmatch(request) is None:
            raise unavailable()
        reply = await self.execute("profiles", "create", profile, "--creation-request", request)
        if reply.keys() != {"profile", "created"} or type(reply["created"]) is not bool:
            raise unavailable()
        created = record(reply["profile"])
        if created.profile != profile or created.request != request:
            raise unavailable()
        return created

    async def open(self, profile: str, instance: str, url: str, *, creation_request: str | None = None,
                   approval: asyncio.Event | None = None) -> None:
        if approval is not None and creation_request is None:
            raise unavailable()
        if creation_request is not None and REQUEST.fullmatch(creation_request) is None:
            raise unavailable()
        if (PROFILE.fullmatch(profile) is None or INSTANCE.fullmatch(instance) is None
                or len(url) > 8192 or any(ord(c) <= 32 or c in "\\\x7f" for c in url)):
            raise unavailable()
        try:
            parsed = urlsplit(url)
            if parsed.scheme != "https" or not parsed.hostname or parsed.username is not None or parsed.password is not None:
                raise unavailable()
        except ValueError as error:
            raise unavailable() from error
        arguments: tuple[str, ...] = ("open", "--profile", profile, "--profile-instance", instance, "--url", url)
        if creation_request is not None:
            arguments += ("--creation-request", creation_request)
        if approval is not None:
            arguments += ("--await-approval",)
            reply = await self.execute(*arguments, approval=approval)
        else:
            reply = await self.execute(*arguments)
        required = {"profile", "instance", "process", "alreadyRunning"}
        if (not required <= reply.keys() <= required | {"tab"} or reply["profile"] != profile
                or not isinstance(reply["instance"], str) or HOST.fullmatch(reply["instance"]) is None
                or type(reply["process"]) is not int or not 1 <= reply["process"] <= 9007199254740991
                or type(reply["alreadyRunning"]) is not bool
                or ("tab" in reply and (not isinstance(reply["tab"], str) or TAB.fullmatch(reply["tab"]) is None))):
            raise unavailable()

    async def capture_usage(self, provider: str, profile: str, instance: str, claim: str) -> dict[str, Any]:
        if (PROFILE.fullmatch(profile) is None or INSTANCE.fullmatch(instance) is None
                or USAGE_CLAIM.fullmatch(claim) is None):
            raise unavailable()
        return await self.execute("seqoya-usage", "--profile", profile, "--profile-instance", instance,
                                  "--provider", provider, input_data=(claim + "\n").encode("ascii"))

    async def execute(self, *arguments: str, input_data: bytes | None = None,
                      approval: asyncio.Event | None = None) -> dict[str, Any]:
        """Arbol Browser is retired, so no profile operation can be verified."""
        raise unavailable()
