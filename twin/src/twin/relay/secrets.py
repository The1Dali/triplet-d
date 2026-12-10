"""The secrets the relay process holds, and no others.

    TWIN_KEY_RELAY        our login at the Twin (the optional fourth key, see twin.make_env --relay-only)
    TWIN_HMAC_KEY         the secret shared with the Guardian: it signs every reading
    TWIN_API_KEY          our key at the Guardian's door (header X-API-Key)
    TWIN_TOOLS_API_KEY    optional: the key the Guardian shows at our command door (header X-API-Key)

The relay never needs the Brain's, the Guardian's or the scenario key of the Twin. It reads the environment first and
twin/.env second (that file may hold other keys too: they are ignored here and never loaded).
"""
from pydantic import Field, SecretStr, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict

from ..settings import TWIN_ROOT, ConfigError


class RelaySecrets(BaseSettings):
    model_config = SettingsConfigDict(env_file=TWIN_ROOT / ".env", env_file_encoding="utf-8", extra="ignore", populate_by_name=True,
                                      env_ignore_empty=True)
    relay_key: SecretStr = Field(validation_alias="TWIN_KEY_RELAY", min_length=8)
    hmac_key: SecretStr = Field(validation_alias="TWIN_HMAC_KEY", min_length=8)
    api_key: SecretStr = Field(validation_alias="TWIN_API_KEY", min_length=8)
    tools_key: SecretStr | None = Field(default=None, validation_alias="TWIN_TOOLS_API_KEY", min_length=8)


def load_relay_secrets() -> RelaySecrets:
    """Fails with the NAMES of what is missing or too short (never a value)."""
    try:
        return RelaySecrets()
    except ValidationError as exc:
        names = sorted({str(e["loc"][0]).upper() for e in exc.errors()})
        raise ConfigError("The relay needs these secrets (at least 8 characters each), from the environment or twin/.env: "
                          + ", ".join(names) + ". TWIN_KEY_RELAY: run `python -m twin.make_env --relay-only`. "
                          "TWIN_HMAC_KEY and TWIN_API_KEY: agree them with the Guardian's owner.") from None
