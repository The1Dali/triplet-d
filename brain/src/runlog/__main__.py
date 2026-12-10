"""Run the run-log writer: python -m src.runlog (from brain/), started by `python run.py --real-twin`.

Listens to brain/internal/{incident,decision,outcome} on the Brain's broker and writes the Brain's part of the Twin's
run log, <dir>/<run_id>.brain.jsonl (config/runlog.yaml), with the Twin's clock from its get_clock tool (the Brain's
Twin key, as the twin bridge). If the Twin cannot be reached, the event is written with the last clock seen.
"""

from __future__ import annotations

import asyncio
import signal
import sys
from typing import Any

from src.common import config
from src.common.mqtt import BrainMqtt
from src.twin_bridge.__main__ import TwinSession, twin_key

from .service import RunLog, parse


async def run(rl: RunLog, queue: asyncio.Queue, stop: asyncio.Event, url: str, key: str, timeout_s: float) -> None:
    stamp: dict[str, Any] | None = None
    twin: TwinSession | None = None
    while not stop.is_set():
        try:
            kind, msg = await asyncio.wait_for(queue.get(), 1.0)
        except TimeoutError:
            continue
        events = rl.handle(kind, msg)
        if not events:
            continue
        try:
            if twin is None:
                twin = TwinSession(url, key, timeout_s)
                await twin.__aenter__()
            clock = await twin.call("get_clock", {})
            stamp = {"run_id": clock.get("run_id"), "tick": clock.get("tick"), "time": clock.get("time")}
        except Exception as e:                       # Twin down: keep the last clock seen, reconnect next time
            rl.log.warning("twin_clock_unavailable", error=f"{type(e).__name__}: {str(e)[:120]}")
            if twin is not None:
                try:
                    await twin.__aexit__(None, None, None)
                except Exception:
                    pass
                twin = None
        if stamp is None or not stamp.get("run_id"):
            rl.log.warning("event_not_written", reason="no Twin clock yet", events=[e for e, _ in events])
            continue
        for event_type, data in events:
            eid = rl.write(stamp, event_type, data)
            rl.log.info("run_log_event", event_id=eid, event_type=event_type, run_id=stamp["run_id"],
                        incident=data.get("incident"), action=data.get("chosen_action"))
    if twin is not None:
        await twin.__aexit__(None, None, None)


def main() -> None:
    rl = RunLog()
    tcfg = config.load("twin-bridge")
    import os
    url = os.environ.get("TWIN_URL") or tcfg["twin"]["url"]
    key = twin_key(tcfg)
    internal = config.load("topics")["internal"]
    kinds = {internal[k]["topic"]: k for k in ("incident", "decision", "outcome")}

    loop = asyncio.new_event_loop()
    queue: asyncio.Queue = asyncio.Queue()
    stop = asyncio.Event()

    def on_message(topic: str, payload: bytes, retained: bool) -> None:      # paho thread
        kind = kinds.get(topic)
        msg = parse(payload) if kind else None
        if msg is not None and not retained:
            loop.call_soon_threadsafe(queue.put_nowait, (kind, msg))

    client = BrainMqtt("brain-runlog", logger=rl.log)
    client.on_message = on_message
    for topic in kinds:
        client.subscribe(topic, 1)
    client.start()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: loop.call_soon_threadsafe(stop.set))
    rl.log.info("runlog_started", dir=str(rl.dir))
    try:
        loop.run_until_complete(run(rl, queue, stop, url, key, float(tcfg["twin"]["call_timeout_s"])))
    finally:
        client.stop()
        loop.close()


if __name__ == "__main__":
    sys.exit(main())
