"""The relay's small web app. Today: /health. The door for the Guardian's commands (POST /tools/{action}) joins it later.

    python -m twin.relay            (settings: config/relay.yaml, secrets: see secrets.py)
"""
import asyncio
import contextlib
import logging

from fastapi import FastAPI

from .. import __version__
from ..settings import load_config
from .city import node_zones
from .config import RelayConfig, load_relay_config
from .secrets import RelaySecrets, load_relay_secrets
from .sender import Sender

log = logging.getLogger("twin.relay")


def create_relay_app(config: RelayConfig | None = None, secrets: RelaySecrets | None = None, *, start_sender: bool = True) -> FastAPI:
    config = config or load_relay_config()
    secrets = secrets or load_relay_secrets()
    zones, fingerprint = node_zones(load_config())
    sender = Sender(config, secrets, zones, fingerprint)

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        task = asyncio.create_task(sender.run_forever()) if start_sender else None
        try:
            yield
        finally:
            if task:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            await sender.close()

    app = FastAPI(title="Twin relay", version=__version__, lifespan=lifespan)
    app.state.sender, app.state.config = sender, config

    @app.get("/health")
    async def health():
        """No key needed. Counters and states only: never a secret, never a reading."""
        status = sender.status()
        ok = status["twin"] == "ok" and not status["guardian"].startswith(("refused", "answered"))
        return {"status": "ok" if ok else "degraded", "service": "twin-relay", "version": __version__,
                "guardian_url": config.guardian.url, "sender": status}

    return app
