"""Configuration loading.

Settings come from ``config/settings.toml``. If ``config/settings.local.toml``
exists it is merged on top (nested tables are merged key by key), so personal
details such as passwords never need to be committed.
"""
from __future__ import annotations

import copy
from functools import lru_cache
from pathlib import Path
from typing import Any

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10 only
    import tomli as tomllib  # type: ignore[no-redef]

# src/billing_app/config.py -> parents[0]=billing_app, [1]=src, [2]=project root
PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = PROJECT_ROOT / "config"
DEFAULT_SETTINGS_FILE = CONFIG_DIR / "settings.toml"
LOCAL_SETTINGS_FILE = CONFIG_DIR / "settings.local.toml"

_MISSING = object()


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of ``base`` with ``override`` merged in recursively."""
    merged = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = copy.deepcopy(value)
    return merged


def _read_toml(path: Path) -> dict[str, Any]:
    # utf-8-sig tolerates the BOM that Windows Notepad sometimes adds.
    return tomllib.loads(path.read_text(encoding="utf-8-sig"))


class Settings:
    """Read-only access to nested settings with dotted keys, e.g. ``sqlserver.server``."""

    def __init__(self, data: dict[str, Any], root: Path = PROJECT_ROOT) -> None:
        self.data = data
        self.root = Path(root)

    def get(self, dotted: str, default: Any = None) -> Any:
        node: Any = self.data
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def require(self, dotted: str) -> Any:
        value = self.get(dotted, _MISSING)
        if value is _MISSING:
            raise KeyError(f"Missing required setting: {dotted}")
        return value

    def path(self, dotted: str) -> Path:
        """Return a path setting as an absolute Path (relative values use the project root)."""
        raw = Path(str(self.require(dotted)))
        return raw if raw.is_absolute() else self.root / raw


def load_settings(
    settings_file: Path | None = None,
    local_file: Path | None = None,
) -> Settings:
    """Load defaults and merge the optional local override file."""
    settings_file = Path(settings_file) if settings_file else DEFAULT_SETTINGS_FILE
    local_file = Path(local_file) if local_file else LOCAL_SETTINGS_FILE
    if not settings_file.exists():
        raise FileNotFoundError(f"Settings file not found: {settings_file}")
    data = _read_toml(settings_file)
    if local_file.exists():
        data = _deep_merge(data, _read_toml(local_file))
    return Settings(data)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Cached settings for application code (tests should call load_settings)."""
    return load_settings()
