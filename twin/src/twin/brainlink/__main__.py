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

log = logging.getLogger("twin.brainlink")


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
            f"late sent {stats['late_sent']} | "
            f"publish errors {stats['publish_errors']} | last tick {stats['last_tick']} | "
            f"observed {stats['observed_range'] or '-'}")


async def _report(runner: LinkRunner, publisher: Any, every: float, printer: Callable[[str], None]) -> None:
    while True:
        await asyncio.sleep(every)
        printer(status_line(runner.stats(), publisher.connected.is_set()))


def _cannot_read(cfg: BrainlinkConfig, exc: BaseException) -> ConfigError:
    return ConfigError(f"Cannot read the Twin at {cfg.twin.url} ({type(exc).__name__}). "
                       "Start it first with: TWIN_CLOCK_START=now python -m twin")


def _fatal_member(exc: BaseException) -> BaseException | None:
    """ClockNotLive and ConfigError stop the link, even as a member of an ExceptionGroup."""
    if isinstance(exc, (ClockNotLive, ConfigError)):
        return exc
    if isinstance(exc, BaseExceptionGroup):
        for member in exc.exceptions:
            found = _fatal_member(member)
            if found is not None:
                return found
    return None


def _leaf_exception(exc: BaseException) -> BaseException:
    """Walk into the first member of an ExceptionGroup until a plain exception is reached."""
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    return exc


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
    poll_seconds: float = POLL_SECONDS,
    retry_wait_min: float = 1.0,
    retry_wait_max: float = 10.0,
) -> None:
    """Check the city, connect, loop until stopped. Raises ConfigError or ClockNotLive with a plain message.

    Every Twin session runs in its own task. A session that dies takes only that task with it, so
    this loop can open a fresh reader and carry on with the same publisher, runner counters and
    sequence numbers.
    """
    publisher: Any = None
    runner: LinkRunner | None = None
    reporter: asyncio.Task[None] | None = None
    ran = 0

    def start_link(twin: Any) -> None:
        nonlocal publisher, runner, reporter
        publisher = publisher_factory(cfg, keys)             # may refuse: missing CA file or password
        runner = LinkRunner(twin, publisher, cfg, keys, zones)
        loop = asyncio.get_running_loop()
        # After a reconnect the city is sent again (a restarted broker keeps nothing). The hook runs on
        # paho's thread, so it hands the call to our event loop.
        publisher.on_connected.append(lambda: loop.call_soon_threadsafe(runner.forget_city))
        publisher.start()
        reporter = asyncio.create_task(_report(runner, publisher, status_every, printer))

    async def one_session(first: bool) -> None:
        nonlocal runner, ran
        entered = False
        ran = 0
        try:
            async with reader_factory(cfg.twin.url, twin_key) as twin:
                entered = True
                try:
                    theirs = (await twin.health()).get("city_fingerprint")
                except Exception as exc:
                    if first:
                        raise _cannot_read(cfg, exc) from None
                    raise
                if theirs != fingerprint:
                    raise ConfigError(f"The Twin's city fingerprint is {theirs}, this link was built from "
                                      f"{fingerprint}. Both must run the same config/twin.yaml.")
                if first:
                    try:
                        start_link(twin)
                    except ConfigError:
                        raise
                    except Exception as exc:
                        raise ConfigError(f"Cannot start the Brain link ({type(exc).__name__}). "
                                          "Check the broker settings in config/brainlink.yaml.") from None
                else:
                    runner.reader = twin
                while True:
                    await runner.run_once()
                    ran += 1
                    if ran == 1 and hasattr(publisher, "set_twin_status"):
                        publisher.set_twin_status("online")      # the Twin answers again
                    await asyncio.sleep(poll_seconds)
        except Exception as exc:
            if first and not entered:                        # opening the very first session failed
                raise _cannot_read(cfg, exc) from None
            raise

    wait = retry_wait_min
    first = True
    try:
        while True:
            task = asyncio.create_task(one_session(first))
            try:
                await asyncio.wait({task})
            except asyncio.CancelledError:                   # Ctrl+C: take the session down with us
                task.cancel()
                await asyncio.wait({task})
                raise
            first = runner is None
            if task.cancelled():                             # the session's own background task cancelled it
                log.warning("Brain link Twin session stopped (%s)", "CancelledError")
                runs = ran
            else:
                exc = task.exception()
                if exc is not None:
                    fatal = _fatal_member(exc)
                    if fatal is not None:
                        raise fatal
                    leaf = _leaf_exception(exc)
                    log.warning("Brain link Twin session failed (%s: %s)", type(leaf).__name__, str(leaf)[:120])
                runs = ran
            if publisher is not None and hasattr(publisher, "set_twin_status"):
                publisher.set_twin_status("offline")         # the Twin is not answering: say so
            if runs:
                wait = retry_wait_min
            await asyncio.sleep(wait)
            if not runs:
                wait = min(wait * 2, retry_wait_max)
    finally:
        if reporter is not None:
            reporter.cancel()
        if publisher is not None:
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
