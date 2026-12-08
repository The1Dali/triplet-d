"""python -m twin   starts the Twin using config/twin.yaml and your .env."""
import logging
import socket

import uvicorn

from .settings import ConfigError, load_settings


def _bind_listener(host: str, port: int) -> socket.socket:
    """Take the listening port before the app starts, so a busy port writes nothing to the run log."""
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((host, port))
        sock.listen(2048)
    except OSError:
        sock.close()
        raise
    return sock


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        settings = load_settings()
    except ConfigError as exc:
        print(f"ERROR: {exc}")
        return 1
    host = settings.config.server.host
    port = settings.config.server.port
    try:
        sock = _bind_listener(host, port)
    except OSError as exc:
        reason = exc.strerror or type(exc).__name__
        print(
            f"ERROR: Cannot listen on {host}:{port} ({reason}). "
            "Is another Twin already running? Stop it or change server.port in config/twin.yaml."
        )
        return 1
    try:
        from . import app as twin_app

        app = twin_app.create_app(settings)
    except BaseException:
        sock.close()
        raise
    uvicorn.Server(uvicorn.Config(app, host=host, port=port)).run(sockets=[sock])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
