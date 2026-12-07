"""python -m twin.brainlink   (from twin/)   reads the running Twin and feeds the Brain's broker.

Needs: the Twin running with TWIN_CLOCK_START=now, TWIN_KEY_CITY_BRAIN in the environment or in
twin/.env, the broker files under twin/secrets/ (see config/brainlink.yaml), and paho-mqtt
(python -m pip install -r requirements-brainlink.txt).

It refuses to start when the Twin's city is not the one this process was built from (same check as
the relay), prints one status line every 10 seconds, and says "offline" to the Brain on Ctrl+C.
Keys and passwords are never printed.
"""
from __future__ import annotations

import asyncio
import logging
from contextlib import AsyncExitStack
from typing import Any, Callable, Mapping

from pydantic import Field, SecretStr, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict

from ..relay.city import node_zones
from ..relay.twin_reader import TwinReader
from ..settings import TWIN_ROOT, ConfigError, load_config
from .config import BrainlinkConfig, load_brainlink_config, load_key
from .mqtt import PahoPublisher
from .runner import ClockNotLive, LinkRunner

POLL_SECONDS = 0.5         # how often we ask the Twin for its latest readings (a tick lasts about a second)
STATUS_EVERY_S = 10.0


class LinkSecret(BaseSettings):
    """The one secret this process holds toward the Twin: the city_brain login (read like the relay's keys)."""
    model_config = SettingsConfigDict(env_file=TWIN_ROOT / ".env", env_file_encoding="utf-8", extra="ignore",
                                      populate_by_name=True)
    city_brain_key: SecretStr = Field(validation_alias="TWIN_KEY_CITY_BRAIN", min_length=8)


def load_link_secret() -> str:
    """Fails with the NAME of what is missing or too short, never a value."""
    try:
        return LinkSecret().city_brain_key.get_secret_value()
    except ValidationError:
        raise ConfigError("The Brain link needs TWIN_KEY_CITY_BRAIN (at least 8 characters), from the environment "
                          "or twin/.env. It is the same key the Twin itself accepts for the city_brain caller.") from None


def status_line(stats: Mapping[str, Any], connected: bool) -> str:
    """One line for the console. Counters only: no keys, no payloads."""
    skipped = {reason: count for reason, count in stats["skipped"].items() if count}
    return (f"Brain link: {'connected' if connected else 'DOWN'} | sent {stats['sent']} | "
            f"skipped {skipped or 0} | stale blocked {stats['stale_blocked']} | "
            f"publish errors {stats['publish_errors']} | last tick {stats['last_tick']} | "
            f"observed {stats['observed_range'] or '-'}")


async def _report(runner: LinkRunner, publisher: Any, every: float, printer: Callable[[str], None]) -> None:
    while True:
        await asyncio.sleep(every)
        printer(status_line(runner.stats(), publisher.connected.is_set()))


async def run(
    cfg: BrainlinkConfig,
    keys: Mapping[str, bytes],
    twin_key: str,
    zones: Mapping[str, str],
    fingerprint: str,
    *,
    publisher_factory: Callable[[BrainlinkConfig, Mapping[str, bytes]], Any] = PahoPublisher,
    reader_factory: Callable[[str, str], Any] = TwinReader,
    status_every: float = STATUS_EVERY_S,
    printer: Callable[[str], None] = lambda line: print(line, flush=True),
) -> None:
    """Check the city, connect, loop until stopped. Raises ConfigError or ClockNotLive with a plain message."""
    async with AsyncExitStack() as stack:
        try:
            twin = await stack.enter_async_context(reader_factory(cfg.twin.url, twin_key))
            theirs = (await twin.health()).get("city_fingerprint")
        except Exception as exc:
            raise ConfigError(f"Cannot read the Twin at {cfg.twin.url} ({type(exc).__name__}). "
                              "Start it first with: TWIN_CLOCK_START=now python -m twin") from None
        if theirs != fingerprint:
            raise ConfigError(f"The Twin's city fingerprint is {theirs}, this link was built from {fingerprint}. "
                              "Both must run the same config/twin.yaml.")

        publisher = publisher_factory(cfg, keys)             # may refuse: missing CA file or password
        runner = LinkRunner(twin, publisher, cfg, keys, zones)
        loop = asyncio.get_running_loop()
        # After a reconnect the city is sent again (a restarted broker keeps nothing). The hook runs on
        # paho's thread, so it hands the call to our event loop.
        publisher.on_connected.append(lambda: loop.call_soon_threadsafe(runner.forget_city))
        publisher.start()
        reporter = asyncio.create_task(_report(runner, publisher, status_every, printer))
        try:
            await runner.run_forever(POLL_SECONDS)
        finally:
            reporter.cancel()
            await publisher.stop()                           # offline first, then leave


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        cfg = load_brainlink_config()
        keys = {"brain": load_key(cfg.keys.twin_brain), "guardian": load_key(cfg.keys.twin_guardian)}
        twin_key = load_link_secret()
        zones, fingerprint = node_zones(load_config())
        asyncio.run(run(cfg, keys, twin_key, zones, fingerprint))
    except (ConfigError, ClockNotLive) as exc:
        print(f"ERROR: {exc}")
        return 1
    except KeyboardInterrupt:
        print("Brain link stopped.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
