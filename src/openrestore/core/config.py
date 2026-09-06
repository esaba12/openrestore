"""`/etc/openrestore/config.yaml` — schema, `!env` secret references, and the
precedence chain from docs/11-config-and-onboarding.md: `defaults <
config.yaml < environment (OPENRESTORE_*) < CLI flags < runtime API
changes`, with runtime changes written back to `config.yaml` so the UI and
the file never disagree.

Every key is optional with a sane default (docs/11: "Config file ...
schema-validated, with every key optional and a sane default") — `Config()`
alone, no file, is a fully valid mock-everything configuration, which is
also how an absent config file signals "first run, go to onboarding"
(`Config.exists()`).
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from openrestore.core.errors import ConfigError


def _env_constructor(loader: yaml.SafeLoader, node: yaml.ScalarNode) -> str:
    name = loader.construct_scalar(node)
    value = os.environ.get(name)
    if value is None:
        raise ConfigError(f"!env {name!r} is referenced in config.yaml but not set")
    return value


class _ConfigLoader(yaml.SafeLoader):
    """A `SafeLoader` that additionally understands `!env VARNAME`
    (docs/11: "Secrets ... resolve via `!env` references and never land in
    the file, so a user can commit their config")."""


_ConfigLoader.add_constructor("!env", _env_constructor)


# --- schema ----------------------------------------------------------------


class LightConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    driver: Literal["lifx", "hue", "wiz", "zigbee2mqtt", "wled", "mock"] = "mock"
    id: str | None = None  # MAC or IP; discovered on first run
    bridge: str | None = None  # hue
    app_key: str | None = None  # hue, via !env


class AudioConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    output: Literal["alsa", "airplay", "chromecast", "bluetooth", "mock"] = "mock"
    device: str | None = None
    max_gain_db: float = 0.0
    fallback: Literal["buzzer", "none"] = "buzzer"


class GpioEncoderConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    a: int = 17
    b: int = 27
    sw: int = 22


class GpioButtonConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    in_: int = Field(23, alias="in")
    led: int = 24


class GpioI2cConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    display: int = 0x3C
    rtc: int = 0x68
    lux: int = 0x23


class GpioConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    encoder: GpioEncoderConfig = GpioEncoderConfig()
    button: GpioButtonConfig = GpioButtonConfig()
    buzzer: int = 18
    i2c: GpioI2cConfig = GpioI2cConfig()


class InputConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    adapter: Literal["gpio", "mqtt", "none"] = "none"
    gpio: GpioConfig = GpioConfig()


class ServerConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    bind: str = "0.0.0.0"
    port: int = 8080
    bearer_token: str | None = None  # null = LAN, no auth


class MqttConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool = False
    host: str | None = None


class PathsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    data: str = "/var/lib/openrestore"
    routines: str = "/var/lib/openrestore/routines"
    curves: str = "/var/lib/openrestore/curves"


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: Literal[1] = 1
    timezone: str | None = None  # None = use the system tz
    light: LightConfig = LightConfig()
    audio: AudioConfig = AudioConfig()
    input: InputConfig = InputConfig()
    server: ServerConfig = ServerConfig()
    mqtt: MqttConfig = MqttConfig()
    paths: PathsConfig = PathsConfig()


# --- env overrides -----------------------------------------------------
# docs/11's precedence chain names "environment (OPENRESTORE_*)" as one
# rung, without pinning down a nesting convention — this covers the fields
# an operator would realistically set via the environment (secrets and
# per-host basics), not a fully generic recursive mapper for every leaf.

_ENV_OVERRIDES: dict[str, tuple[str, ...]] = {
    "OPENRESTORE_TIMEZONE": ("timezone",),
    "OPENRESTORE_LIGHT_DRIVER": ("light", "driver"),
    "OPENRESTORE_LIGHT_ID": ("light", "id"),
    "OPENRESTORE_AUDIO_OUTPUT": ("audio", "output"),
    "OPENRESTORE_AUDIO_DEVICE": ("audio", "device"),
    "OPENRESTORE_SERVER_BIND": ("server", "bind"),
    "OPENRESTORE_SERVER_PORT": ("server", "port"),
    "OPENRESTORE_SERVER_BEARER_TOKEN": ("server", "bearer_token"),
}


def _apply_env_overrides(data: dict[str, Any], environ: dict[str, str]) -> dict[str, Any]:
    for env_var, path in _ENV_OVERRIDES.items():
        if env_var not in environ:
            continue
        cursor = data
        for key in path[:-1]:
            cursor = cursor.setdefault(key, {})
        raw = environ[env_var]
        cursor[path[-1]] = int(raw) if path[-1] == "port" else raw
    return data


# --- load / save ---------------------------------------------------------


def config_exists(path: Path) -> bool:
    """docs/11's first-run flow: "Config file absent -> onboarding; config
    file present -> straight to running." """
    return path.is_file()


def load_config(path: Path | None, *, environ: dict[str, str] | None = None) -> Config:
    """Load `config.yaml`, applying environment overrides on top. `path`
    absent or `None` is not an error — it's `Config()`'s pure defaults,
    which is exactly the mock-everything shape onboarding starts from."""
    environ = dict(os.environ) if environ is None else environ
    data: dict[str, Any] = {}
    if path is not None and path.is_file():
        text = path.read_text()
        try:
            loaded = yaml.load(text, Loader=_ConfigLoader)
        except yaml.YAMLError as exc:
            raise ConfigError(f"{path}: invalid YAML: {exc}") from exc
        if loaded is not None:
            if not isinstance(loaded, dict):
                raise ConfigError(f"{path}: expected a mapping at the top level")
            data = loaded

    data = _apply_env_overrides(data, environ)
    try:
        return Config.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(f"{path}: {exc}") from exc


def save_config(config: Config, path: Path) -> None:
    """Runtime API changes are written back here (docs/11's precedence
    chain ends in "runtime API changes, with runtime changes written back
    to config.yaml so the UI and the file never disagree") — secrets set
    via `!env` in the source file aren't reconstructible from a loaded
    `Config` (the resolved value is all that's kept in memory), so a
    round-tripped save necessarily bakes those in as plain values rather
    than preserving the `!env` reference. Documented limitation, not
    silently guessed around: anyone hand-editing secrets via `!env` should
    expect a subsequent runtime-triggered save to inline them."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(config.model_dump(by_alias=True, mode="json"), sort_keys=False))
