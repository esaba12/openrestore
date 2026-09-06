"""`core/config.py`: the config.yaml schema, `!env` secret references, and
the `defaults < config.yaml < environment < CLI` precedence chain from
docs/11-config-and-onboarding.md. CLI-flag and runtime-API precedence are
exercised in `cli.py`/`api/rest.py`, not here — this covers the file/env
layers this module actually owns."""

from __future__ import annotations

from pathlib import Path

import pytest

from openrestore.core.config import Config, config_exists, load_config, save_config
from openrestore.core.errors import ConfigError


def test_defaults_are_a_fully_valid_mock_config() -> None:
    config = Config()
    assert config.light.driver == "mock"
    assert config.audio.output == "mock"
    assert config.server.port == 8080
    assert config.server.bearer_token is None


def test_config_exists_reflects_the_file(tmp_path: Path) -> None:
    path = tmp_path / "config.yaml"
    assert config_exists(path) is False
    path.write_text("version: 1\n")
    assert config_exists(path) is True


def test_load_config_with_no_path_returns_defaults() -> None:
    assert load_config(None) == Config()


def test_load_config_with_missing_file_returns_defaults(tmp_path: Path) -> None:
    assert load_config(tmp_path / "does-not-exist.yaml") == Config()


def test_load_config_parses_the_documented_shape(tmp_path: Path) -> None:
    path = tmp_path / "config.yaml"
    path.write_text(
        """
        version: 1
        timezone: America/Detroit
        light:
          driver: lifx
          id: d073d5aabbcc
        audio:
          output: alsa
          device: "plughw:1,0"
          max_gain_db: -6
        server:
          port: 9090
        """
    )
    config = load_config(path)
    assert config.timezone == "America/Detroit"
    assert config.light.driver == "lifx"
    assert config.light.id == "d073d5aabbcc"
    assert config.audio.device == "plughw:1,0"
    assert config.audio.max_gain_db == -6
    assert config.server.port == 9090
    assert config.server.bind == "0.0.0.0"  # untouched default


def test_load_config_resolves_env_tag(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HUE_APP_KEY", "secret-key-value")
    path = tmp_path / "config.yaml"
    path.write_text(
        """
        version: 1
        light:
          driver: hue
          bridge: 192.168.1.40
          app_key: !env HUE_APP_KEY
        """
    )
    config = load_config(path)
    assert config.light.app_key == "secret-key-value"


def test_load_config_raises_on_unset_env_tag(tmp_path: Path) -> None:
    path = tmp_path / "config.yaml"
    path.write_text("version: 1\nlight: {driver: hue, app_key: !env NOT_SET_ANYWHERE}\n")
    with pytest.raises(ConfigError, match="NOT_SET_ANYWHERE"):
        load_config(path)


def test_load_config_rejects_unknown_keys(tmp_path: Path) -> None:
    path = tmp_path / "config.yaml"
    path.write_text("version: 1\nnonsense_key: true\n")
    with pytest.raises(ConfigError):
        load_config(path)


def test_env_overrides_take_precedence_over_the_file(tmp_path: Path) -> None:
    path = tmp_path / "config.yaml"
    path.write_text("version: 1\nlight: {driver: mock}\n")
    config = load_config(path, environ={"OPENRESTORE_LIGHT_DRIVER": "lifx"})
    assert config.light.driver == "lifx"


def test_env_overrides_apply_with_no_file_at_all() -> None:
    config = load_config(None, environ={"OPENRESTORE_SERVER_PORT": "9999"})
    assert config.server.port == 9999


def test_gpio_button_config_accepts_the_reserved_word_key(tmp_path: Path) -> None:
    """`in` is a Python keyword — docs/11's schema still uses it as a YAML
    key (`button: { in: 23, led: 24 }`), so the field is aliased."""
    path = tmp_path / "config.yaml"
    path.write_text("version: 1\ninput: {adapter: gpio, gpio: {button: {in: 5, led: 6}}}\n")
    config = load_config(path)
    assert config.input.gpio.button.in_ == 5
    assert config.input.gpio.button.led == 6


def test_save_config_round_trips(tmp_path: Path) -> None:
    path = tmp_path / "config.yaml"
    original = Config(timezone="America/Detroit")
    save_config(original, path)
    assert load_config(path) == original


def test_save_config_creates_parent_directories(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "dir" / "config.yaml"
    save_config(Config(), path)
    assert path.is_file()
