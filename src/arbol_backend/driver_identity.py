"""Read a Subscription lifetime proof from the installed Driver command."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from collections import defaultdict
from contextlib import suppress
from dataclasses import dataclass

from arbol_installation.paths import launcher_directory

from .bridge import constant, finite, pairs
from .model import Identity, Refused
from .process import standalone_driver_route
from .subscription_identity import PROOF_DRIVERS, SubscriptionProof, target

MAX_PROOF_BYTES = 4096
PROOF_SECONDS = 20.0


def unavailable() -> Refused:
    return Refused("browser_unavailable", "The qualified Driver could not verify the Subscription lifetime.")


@dataclass(frozen=True)
class DriverSelection:
    command: tuple[str, ...]
    route_sha256: str


@dataclass(frozen=True)
class CapturedProof:
    proof: SubscriptionProof
    selection: DriverSelection


def selection(identity: Identity, driver: str) -> DriverSelection:
    if driver not in PROOF_DRIVERS:
        raise unavailable()
    route = standalone_driver_route(identity, driver) or launcher_directory(identity.home) / f"arbol-{driver}-driver"
    try:
        entry = route.resolve(strict=True)
    except OSError:
        raise unavailable() from None
    if not os.access(entry, os.X_OK):
        raise unavailable()
    # The command links to the entry of the Installed Build, so the resolved path names that Build.
    return DriverSelection((str(route),), hashlib.sha256(os.fsencode(entry)).hexdigest())


def decode_proof(data: bytes, driver: str, native_id: str) -> SubscriptionProof:
    value = json.loads(data.decode("utf-8"), object_pairs_hook=pairs, parse_constant=constant, parse_float=finite)
    if (not isinstance(value, dict) or value.get("driver") != driver or value.get("subscription") != native_id
            or type(value.get("version")) is not int or not isinstance(value.get("generation"), str)
            or not isinstance(value.get("witness"), str)):
        raise unavailable()
    return SubscriptionProof(value["version"], driver, native_id, value["generation"], value["witness"])


class DriverIdentity:
    def __init__(self, identity: Identity) -> None:
        self.identity = identity
        self.proof_locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    async def capture(self, driver: str, native_id: str) -> CapturedProof:
        return await self.request(driver, native_id, None)

    async def capture_expected(self, proof: SubscriptionProof, *, retry_transient: bool = False) -> CapturedProof:
        return await self.request(proof.driver, proof.native_id, None, expected_proof=proof,
                                  retry_transient=retry_transient)

    async def expect(self, captured: CapturedProof, *, retry_transient: bool = False) -> None:
        await self.request(captured.proof.driver, captured.proof.native_id, captured,
                           retry_transient=retry_transient)

    async def request(self, driver: str, native_id: str, expected: CapturedProof | None, *,
                      expected_proof: SubscriptionProof | None = None,
                      retry_transient: bool = False) -> CapturedProof:
        target(driver, native_id)
        if driver not in PROOF_DRIVERS:
            raise unavailable()
        try:
            # Foreground and resident refresh share this instance. Include the
            # queue and any exact retry in the original proof budget.
            async with asyncio.timeout(PROOF_SECONDS), self.proof_locks[driver]:
                try:
                    return await self.read_proof(driver, native_id, expected, expected_proof)
                except Refused as error:
                    if (not retry_transient or expected is None and expected_proof is None
                            or error.code != "browser_unavailable"):
                        raise
                    return await self.read_proof(driver, native_id, expected, expected_proof)
        except TimeoutError as error:
            raise unavailable() from error

    async def read_proof(self, driver: str, native_id: str, expected: CapturedProof | None,
                         expected_proof: SubscriptionProof | None) -> CapturedProof:
        try:
            selected = await asyncio.to_thread(selection, self.identity, driver)
            arguments = ["subscriptions", "identity", native_id]
            if expected is not None:
                if selected != expected.selection:
                    raise unavailable()
                expected_proof = expected.proof
            if expected_proof is not None:
                arguments.extend(("--expect", f"{expected_proof.generation}.{expected_proof.witness}"))
            data = await self.execute(selected.command, arguments)
            proof = decode_proof(data, driver, native_id)
            if expected_proof is not None and proof != expected_proof:
                raise Refused("needs_rebind", "The verified Driver Subscription lifetime changed.")
            if await asyncio.to_thread(selection, self.identity, driver) != selected:
                raise unavailable()
            return CapturedProof(proof, selected)
        except (OSError, ValueError, RuntimeError) as error:
            raise unavailable() from error

    async def execute(self, command: tuple[str, ...], arguments: list[str]) -> bytes:
        child = await asyncio.create_subprocess_exec(
            *command, *arguments, cwd=self.identity.folder,
            env={"HOME": str(self.identity.home), "PATH": "/usr/bin:/bin:/usr/sbin:/sbin"},
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True, limit=MAX_PROOF_BYTES,
        )
        assert child.stdout is not None
        try:
            try:
                await child.stdout.readexactly(MAX_PROOF_BYTES + 1)
            except asyncio.IncompleteReadError as end:
                if await child.wait() == 0:
                    return end.partial
            raise unavailable()
        finally:
            if child.returncode is None:
                with suppress(ProcessLookupError):
                    child.terminate()
