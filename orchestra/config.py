"""Load and validate config/settings.yaml and config/models.yaml."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent
MODES = ("desktop", "api")


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Config:
    root: Path
    mode: str
    data_dir: Path
    settings: dict
    models: dict

    @property
    def db_path(self) -> Path:
        return self.data_dir / "orchestra.db"

    def role(self, name: str) -> dict:
        return self.models[name]

    def provider(self, name: str) -> dict:
        return self.models["providers"][name]

    def price(self, model: str) -> dict | None:
        return (self.models.get("pricing") or {}).get(model)

    def raw_files(self) -> dict[str, str]:
        return {f: (self.root / "config" / f).read_text() for f in ("settings.yaml", "models.yaml")}


def _read(path: Path) -> dict:
    if not path.exists():
        raise ConfigError(f"missing config file: {path}")
    try:
        data = yaml.safe_load(path.read_text()) or {}
    except yaml.YAMLError as e:
        raise ConfigError(f"{path.name}: invalid YAML: {e}") from e
    if not isinstance(data, dict):
        raise ConfigError(f"{path.name}: top level must be a mapping")
    return data


def _valid_off_peak(rules: object, providers: dict) -> bool:
    try:
        return all(name in providers and 0 < rule["share"] <= 1 and rule["peak_hours_utc"]
                   and all(type(a) is type(b) is int and 0 <= a < b <= 24 for a, b in rule["peak_hours_utc"])
                   for name, rule in rules.items())
    except (AttributeError, KeyError, TypeError, ValueError):
        return False


def load(root: Path | str | None = None) -> Config:
    root = Path(root or os.environ.get("ORCHESTRA_ROOT") or PROJECT_ROOT)
    settings = _read(root / "config" / "settings.yaml")
    models = _read(root / "config" / "models.yaml")

    mode = os.environ.get("ORCHESTRA_MODE") or settings.get("mode")
    if mode not in MODES:
        raise ConfigError(f"mode must be one of {MODES}, got {mode!r}")

    providers = models.get("providers") or {}
    for role in ("conductor", "worker"):
        spec = models.get(role) or {}
        if spec.get("provider") not in providers or not spec.get("model"):
            raise ConfigError(f"models.yaml: role {role!r} needs a known provider and a model")
    for name, spec in providers.items():
        if not str(spec.get("base_url", "")).startswith("https://"):
            raise ConfigError(f"models.yaml: provider {name!r} base_url must be https")
    if models.get("off_peak") is not None and not _valid_off_peak(models["off_peak"], providers):
        raise ConfigError("models.yaml: off_peak needs, for a known provider, a share above 0 and up to 1, and"
                          " peak_hours_utc as pairs of whole hours such as [1, 4]")

    data_dir = Path(os.path.expanduser(str(settings.get("data_dir", "storage"))))
    if not data_dir.is_absolute():
        data_dir = root / data_dir
    return Config(root=root, mode=mode, data_dir=data_dir, settings=settings, models=models)


def set_mode(mode: str, root: Path | str | None = None) -> None:
    """Rewrite the `mode:` line in settings.yaml in place, so comments survive."""
    if mode not in MODES:
        raise ConfigError(f"mode must be one of {MODES}, got {mode!r}")
    path = Path(root or os.environ.get("ORCHESTRA_ROOT") or PROJECT_ROOT) / "config" / "settings.yaml"
    text, n = re.subn(r"(?m)^mode:.*$", f"mode: {mode}", path.read_text(), count=1)
    if n != 1:
        raise ConfigError(f"{path} has no top-level `mode:` line")
    path.write_text(text)
