import pytest

from orchestra import config


def test_defaults(cfg, root):
    assert cfg.mode == "desktop"
    assert cfg.data_dir == root / "storage"
    assert cfg.role("conductor")["model"] == "claude-opus-5-5"
    assert cfg.role("worker")["provider"] == "deepseek"
    assert cfg.price("deepseek-v4-pro")["output"] > 0


def test_env_overrides_mode(root, monkeypatch):
    monkeypatch.setenv("ORCHESTRA_MODE", "api")
    assert config.load().mode == "api"


def test_invalid_mode_rejected(root, monkeypatch):
    monkeypatch.setenv("ORCHESTRA_MODE", "both")
    with pytest.raises(config.ConfigError):
        config.load()


def test_set_mode_keeps_comments(root):
    config.set_mode("api", root)
    text = (root / "config/settings.yaml").read_text()
    assert "\nmode: api\n" in text and "# desktop: Claude Desktop" in text
    assert config.load().mode == "api"
    with pytest.raises(config.ConfigError):
        config.set_mode("cloud", root)


def test_plain_http_base_url_rejected(root):
    p = root / "config/models.yaml"
    p.write_text(p.read_text().replace("https://api.deepseek.com", "http://api.deepseek.com"))
    with pytest.raises(config.ConfigError, match="https"):
        config.load()


def test_missing_config_file(root):
    (root / "config/models.yaml").unlink()
    with pytest.raises(config.ConfigError, match="missing"):
        config.load()
