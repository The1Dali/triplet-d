"""python -m twin.relay   starts the relay with config/relay.yaml and the secrets from the environment or twin/.env."""
import logging

import uvicorn

from ..settings import ConfigError
from .app import create_relay_app
from .config import load_relay_config
from .secrets import load_relay_secrets


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        config, secrets = load_relay_config(), load_relay_secrets()
    except ConfigError as exc:
        print(f"ERROR: {exc}")
        return 1
    uvicorn.run(create_relay_app(config, secrets), host=config.server.host, port=config.server.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
