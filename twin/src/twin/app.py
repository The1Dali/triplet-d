"""The FastAPI app: MCP mounted at "/", plus plain routes for health and the live SSE feed.

Run:  python -m uvicorn --factory twin.app:create_app --port 8000
"""
import asyncio
import contextlib
import json
import logging

from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse
from sse_starlette.sse import EventSourceResponse

from . import __version__
from .auth import LAYERS, KeyRing, token_from_headers
from .generator import fingerprint, generate
from .feed import MAX_BACKLOG, feed_events  # noqa: F401  (MAX_BACKLOG stays importable from here)
from .mcp_hosts import transport_security as mcp_transport_security
from .mcp_server import build_mcp
from .actions import ActionBook
from .containment import ContainmentBook
from .scenarios import ScenarioBook
from .runlog import RunLog
from .storage import open_action_state, open_history
from .settings import TWIN_ROOT, Settings, load_settings, placeholder_key_names
from .sim import Simulation
from .util import now_iso

log = logging.getLogger("twin")



def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status)


async def follow_history(sim: Simulation, history) -> None:
    """Background job: for every tick that passes, hand that tick's readings to the history writer.
    It stores what the live feed showed (isolated or quarantined devices are not in it, same as on the feed)."""
    seen_run, seen_tick = sim.run_number, -1
    while True:
        run, tick = sim.run_number, sim.tick
        if run != seen_run:                                   # a new run starts again at tick 0
            seen_run, seen_tick = run, -1
        for t in range(seen_tick + 1, tick + 1):
            history.submit_readings([r.model_dump() for r in sim.readings_at(t).readings])
        seen_tick = tick
        await sim.wait_for_change(run, tick, 1.0)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    cfg = settings.config
    keyring = KeyRing.from_secrets(settings.secrets)
    topology, layout = generate(cfg)
    log.info("Twin %s: seed %s, city fingerprint %s, %d nodes", __version__, cfg.seed,
             fingerprint(topology), len(topology.nodes))

    sim = Simulation(topology, cfg)
    action_state = open_action_state(cfg.storage, env_file=TWIN_ROOT / ".env")      # memory by default; redis when config says so
    book = ActionBook(topology, cfg, sim, action_state)
    containment = ContainmentBook(topology, cfg, sim)
    sim.overlay, book.containment = containment, containment
    scenarios = ScenarioBook(sim)
    sim.faults = scenarios
    runlog = RunLog(cfg.logging, sim, scenarios, {"seed": cfg.seed, "city_fingerprint": fingerprint(topology),
                                                  "nodes": len(topology.nodes), "tick_seconds": cfg.clock.tick_seconds,
                                                  "twin_version": __version__})
    runlog.ensure_folders_writable()
    book.recorder = containment.recorder = scenarios.recorder = runlog
    history = open_history(cfg.storage, env_file=TWIN_ROOT / ".env")                  # memory by default; timescale when config says so
    runlog.sink = history.submit_event
    mcp = build_mcp(topology, keyring, sim, book, containment, scenarios, layout)
    if cfg.tokens.mode == "unsigned":
        log.warning("TOKENS ARE UNSIGNED (tokens.mode: unsigned). Fine for mocks and the hand-over, not for v1.0.")
    exposed = placeholder_key_names(settings.secrets)
    if exposed:
        reach = ("it listens on every network interface, so other machines can reach it"
                 if cfg.server.host not in ("127.0.0.1", "localhost", "::1") else "it listens on this machine only")
        log.warning("PUBLIC PLACEHOLDER KEYS IN USE (%s). They are written in the public repo, so anyone who can reach this "
                    "Twin can use them (%s). Run `python -m twin.make_env --force` to get random keys.", ", ".join(exposed), reach)
    mcp_app = mcp.streamable_http_app(transport_security=mcp_transport_security())   # the MCP endpoint lives at /mcp inside this app

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        ticker = asyncio.create_task(sim.run_forever()) if cfg.clock.autorun else None
        follower = asyncio.create_task(runlog.follow_clock()) if runlog.enabled else None
        history.start()
        history_follower = asyncio.create_task(follow_history(sim, history))
        runlog.record("scenario", {"phase": "twin_started"})            # opens the run's part file, also after a restart
        try:
            async with mcp.session_manager.run():      # a mounted sub-app does not start its own lifespan
                yield
        finally:
            history_follower.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await history_follower
            if follower:
                follower.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await follower
            runlog.end_run()                              # closing line and the merged file
            if ticker:
                ticker.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await ticker
            action_state.close()
            await asyncio.to_thread(history.stop)             # last try to write what is waiting; do not block the loop

    app = FastAPI(title="Twin", version=__version__, lifespan=lifespan)
    app.state.settings, app.state.topology, app.state.layout, app.state.keyring = settings, topology, layout, keyring
    app.state.sim, app.state.book, app.state.containment = sim, book, containment
    app.state.scenarios, app.state.runlog, app.state.history = scenarios, runlog, history

    @app.get("/health")
    async def health():
        return {"status": "ok", "service": "twin", "version": __version__, "seed": cfg.seed,
                "city_fingerprint": fingerprint(topology), "nodes": len(topology.nodes), "time": now_iso(),
                "run_id": sim.run_id, "tick": sim.tick, "sim_time": sim.clock.iso_of(sim.tick),
                "history": history.status(), "action_state": action_state.status()}

    @app.get("/events")
    async def events(request: Request, max_events: int | None = Query(None, ge=1, le=1000)):
        """Live feed (SSE). Events: `hello` once, then one `readings` event per tick (all readings of that
        tick), plus a `heartbeat` whenever nothing happened for a while. A client that connects starts at the
        current tick. A client that falls more than MAX_BACKLOG ticks behind skips ahead (the event says how many).
        max_events closes the stream after that many events (for tests and quick checks)."""
        who = keyring.identify(token_from_headers(request.headers))
        if who is None:
            return _error(401, "UNAUTHENTICATED", "Missing or unknown key. Send 'Authorization: Bearer <your key>'.")
        if who not in LAYERS:
            return _error(403, "FORBIDDEN", f"'{who.value}' may not read the live feed.")

        stream = feed_events(sim, seed=cfg.seed, who=who.value, heartbeat_seconds=cfg.sse.heartbeat_seconds,
                             max_events=max_events)
        return EventSourceResponse(stream)

    app.mount("/", mcp_app)                            # last, so the routes above win
    return app
