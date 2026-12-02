"""Persistent, human-editable configuration for Kestrel.

The file is plain TOML at ``~/.config/kestrel/config.toml``.  Keys are flat;
env vars still win for one-off runs.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

try:  # Python 3.11+
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.9/3.10
    tomllib = None  # type: ignore[assignment]

DEFAULTS: dict[str, Any] = {
    "preset": "auto",
    "quality": "balanced",
    "workers": 2,
    "output_dir": "",
    "studio_dir": "",
    "studio_port": 8765,
    "studio_host": "127.0.0.1",
    "progress": "auto",
    "theme": "dark",
    "overwrite": False,
    "keep_metadata": True,
}

ALIASES = {
    "output": "output_dir",
    "port": "studio_port",
    "host": "studio_host",
}


def config_path() -> Path:
    override = os.environ.get("KESTREL_CONFIG")
    if override:
        return Path(override).expanduser()
    base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return base / "kestrel" / "config.toml"


def _simple_parse(text: str) -> dict[str, Any]:
    """A deliberately tiny TOML subset for Python 3.9/3.10."""
    data: dict[str, Any] = {}
    section: dict[str, Any] = data
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("[") and line.endswith("]"):
            name = line[1:-1].strip()
            if name in ("defaults", "kestrel"):
                section = data
            else:
                section = data.setdefault(name, {})
            continue
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if value.startswith(('"', "'")) and value.endswith(('"', "'")):
            parsed: Any = value[1:-1]
        elif value.lower() in ("true", "false"):
            parsed = value.lower() == "true"
        else:
            try:
                parsed = int(value)
            except ValueError:
                try:
                    parsed = float(value)
                except ValueError:
                    parsed = value
        section[key] = parsed
    return data


def load() -> dict[str, Any]:
    path = config_path()
    data: dict[str, Any] = {}
    if path.exists():
        text = path.read_text(encoding="utf-8")
        try:
            if tomllib is not None:
                raw = tomllib.loads(text)
            else:
                raw = _simple_parse(text)
        except Exception as exc:  # noqa: BLE001 - a bad config must not brick the CLI
            raise ValueError(f"cannot parse {path}: {exc}") from exc
        for key in ("defaults", "kestrel"):
            if isinstance(raw.get(key), dict):
                data.update(raw[key])
        for key, value in raw.items():
            if not isinstance(value, dict):
                data[key] = value
    merged = dict(DEFAULTS)
    merged.update({key: value for key, value in data.items() if key in DEFAULTS})
    return merged


def save(values: dict[str, Any]) -> Path:
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    clean = dict(DEFAULTS)
    clean.update({key: value for key, value in values.items() if key in DEFAULTS})
    lines = ["# Kestrel configuration", "# Run `kestrel config get` to inspect values.", ""]
    for key, value in clean.items():
        if isinstance(value, bool):
            rendered = "true" if value else "false"
        elif isinstance(value, (int, float)):
            rendered = str(value)
        else:
            rendered = '"' + str(value).replace("\\", "\\\\").replace('"', '\\"') + '"'
        lines.append(f"{key} = {rendered}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def set_value(key: str, value: str) -> Path:
    key = ALIASES.get(key, key)
    if key not in DEFAULTS:
        raise KeyError(f"unknown config key {key!r} (choose from {', '.join(sorted(DEFAULTS))})")
    values = load()
    default = DEFAULTS[key]
    if isinstance(default, bool):
        if value.lower() not in ("true", "false", "1", "0", "yes", "no", "on", "off"):
            raise ValueError(f"{key} expects true or false")
        values[key] = value.lower() in ("true", "1", "yes", "on")
    elif isinstance(default, int):
        try:
            values[key] = int(value)
        except ValueError as exc:
            raise ValueError(f"{key} expects an integer") from exc
    else:
        values[key] = value
    return save(values)
