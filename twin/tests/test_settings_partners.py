"""The Twin config no longer has a `partners` section."""
import yaml
import pytest

from twin.settings import DEFAULT_CONFIG, ConfigError, load_config


def test_the_default_config_loads_without_a_partners_section():
    cfg = load_config()
    assert not hasattr(cfg, "partners")
    assert cfg.server.port == 8000


def test_a_config_with_a_partners_section_is_refused(tmp_path):
    raw = yaml.safe_load(DEFAULT_CONFIG.read_text(encoding="utf-8"))
    raw["partners"] = {"city_brain": {"url": "http://127.0.0.1:8001/mcp"}}
    path = tmp_path / "twin-with-partners.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")

    with pytest.raises(ConfigError, match="partners"):
        load_config(path)
