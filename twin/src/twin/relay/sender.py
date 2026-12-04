"""The sender: reads the Twin's latest readings and pushes them, converted and signed, to the Guardian's /v1/readings.

It never stops the Twin and never blocks it: if the Guardian is down the readings of that moment are dropped (they would be
stale by the time he came back: his freshness window is 30 seconds) and counted. Every state change is logged once, not every
tick. Before it sends anything it checks that its zone table was built from the same city as the Twin's (fingerprint).
"""
import asyncio
import logging
from datetime import datetime, timezone
from typing import Any

import httpx2

from .config import RelayConfig
from .envelope import EnvelopeBuilder
from .secrets import RelaySecrets
from .twin_reader import TwinReader

log = logging.getLogger("twin.relay")


class CityMismatch(Exception):
    """The Twin's city is not the one the relay built its zone table from."""


class Sender:
    def __init__(self, config: RelayConfig, secrets: RelaySecrets, zones: dict[str, str], fingerprint: str):
        self.cfg, self.zones, self.fingerprint = config, zones, fingerprint
        self._api_key = secrets.api_key.get_secret_value()
        self._relay_key = secrets.relay_key.get_secret_value()
        self.builder = EnvelopeBuilder(config, secrets.hmac_key.get_secret_value())
        self._http: httpx2.AsyncClient | None = None
        self.twin_state, self.guardian_state = "not connected yet", "nothing sent yet"
        self.stats: dict[str, Any] = {"polls": 0, "envelopes_sent": 0, "batches": 0, "dropped": 0, "verdicts": {}, "errors": {}}
        self.last_push_utc: str | None = None

    # ------------------------------------------------------------------ what the relay reports about itself
    def status(self) -> dict[str, Any]:
        return {"twin": self.twin_state, "guardian": self.guardian_state, "city_fingerprint": self.fingerprint,
                "last_push_utc": self.last_push_utc, "skipped": dict(self.builder.skipped), **{k: v for k, v in self.stats.items()}}

    def _state(self, which: str, value: str) -> None:
        """Remember the state, and log only when it changes (an outage is one line, not one line per tick)."""
        old = self.twin_state if which == "twin" else self.guardian_state
        if which == "twin":
            self.twin_state = value
        else:
            self.guardian_state = value
        if value != old:
            (log.warning if value != "ok" else log.info)("%s: %s", which, value)

    # ------------------------------------------------------------------ one round
    async def run_once(self, twin: TwinReader) -> int:
        """Read once, convert, push. Returns how many envelopes were due."""
        batch = await twin.readings()
        self.stats["polls"] += 1
        envelopes = self.builder.build(batch["readings"], self.zones, batch.get("tick_seconds", 1.0))
        if envelopes:
            await self.push(envelopes)
        return len(envelopes)

    async def push(self, envelopes: list[dict[str, Any]]) -> None:
        if self._http is None:
            self._http = httpx2.AsyncClient(base_url=self.cfg.guardian.url, timeout=self.cfg.sender.timeout_seconds)
        size = self.cfg.sender.batch_max
        for start in range(0, len(envelopes), size):
            chunk = envelopes[start:start + size]
            try:
                response = await self._http.post("/v1/readings", json=chunk, headers={"X-API-Key": self._api_key})
            except httpx2.HTTPError as exc:
                self._state("guardian", f"unreachable ({type(exc).__name__})")
                self.stats["dropped"] += len(envelopes) - start
                return
            if response.status_code == 200:
                self._state("guardian", "ok")
                self.stats["batches"] += 1
                self.stats["envelopes_sent"] += len(chunk)
                self.last_push_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                self._count_answers(response.json().get("results", []))
            elif response.status_code in (401, 403):
                self._state("guardian", f"refused our API key (HTTP {response.status_code}): check TWIN_API_KEY")
                self.stats["dropped"] += len(envelopes) - start
                return
            else:
                self._state("guardian", f"answered HTTP {response.status_code}: {response.text[:120]}")
                self.stats["dropped"] += len(envelopes) - start
                return

    def _count_answers(self, results: list[dict[str, Any]]) -> None:
        for item in results:
            if "verdict" in item:
                status = str(item["verdict"].get("status", "?"))
                self.stats["verdicts"][status] = self.stats["verdicts"].get(status, 0) + 1
            else:
                code = str((item.get("error") or {}).get("error", "?"))
                self.stats["errors"][code] = self.stats["errors"].get(code, 0) + 1

    # ------------------------------------------------------------------ the loop
    async def check_city(self, twin: TwinReader) -> None:
        theirs = (await twin.health()).get("city_fingerprint")
        if theirs != self.fingerprint:
            raise CityMismatch(f"The Twin's city fingerprint is {theirs}, the relay's zone table was built from {self.fingerprint}. "
                               "Start the relay with the same config/twin.yaml (seed) as the Twin.")

    async def run_forever(self, twin_factory=None) -> None:
        """Runs until cancelled. A Twin that is down is retried with a growing wait (1 s up to 10 s). A city mismatch ends it."""
        factory = twin_factory or (lambda: TwinReader(self.cfg.twin.url, self._relay_key))
        wait = 1.0
        while True:
            try:
                async with factory() as twin:
                    await self.check_city(twin)
                    self._state("twin", "ok")
                    wait = 1.0
                    while True:
                        await self.run_once(twin)
                        await asyncio.sleep(self.cfg.sender.poll_seconds)
            except CityMismatch as exc:
                self._state("twin", f"stopped: {exc}")
                log.error("%s", exc)
                return
            except asyncio.CancelledError:
                raise
            except Exception as exc:                                  # the Twin is down, restarting or refused us: wait and retry
                self._state("twin", f"unreachable or refused ({type(exc).__name__}: {str(exc)[:100]})")
                await asyncio.sleep(wait)
                wait = min(wait * 2, 10.0)

    async def close(self) -> None:
        if self._http is not None:
            await self._http.aclose()
            self._http = None
