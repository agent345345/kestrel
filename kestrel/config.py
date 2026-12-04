"""Persistent, human-editable configuration for Kestrel.

The file is plain TOML at ``~/.config/kestrel/config.toml``.  Keys are flat;
env vars still win for one-off runs.
"""

from __future__ import annotations

import difflib
import ipaddress
import json
import math
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from .util import expand_user

try:  # Python 3.11+
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.9/3.10
    tomllib = None  # type: ignore[assignment]

HOST_LABEL = re.compile(r"[A-Za-z0-9_](?:[A-Za-z0-9_-]*[A-Za-z0-9_])?\Z")

DEFAULTS: dict[str, Any] = {
    "preset": "auto",
    "quality": "balanced",
    "workers": 2,
    "output_dir": "",
    "studio_dir": "",
    "studio_port": 8765,
    "studio_host": "127.0.0.1",
    "progress": "auto",
}

ALIASES = {
    "output": "output_dir",
    "port": "studio_port",
    "host": "studio_host",
}


def config_path() -> Path:
    override = os.environ.get("KESTREL_CONFIG")
    if override:
        return expand_user(override)
    base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return base / "kestrel" / "config.toml"


def _strip_toml_comment(line: str) -> str:
    """Remove a trailing comment, ignoring `#` inside quoted strings."""
    quote: str | None = None
    escaped = False
    for index, character in enumerate(line):
        if quote == '"':
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == '"':
                quote = None
        elif quote == "'":
            if character == "'":
                quote = None
        elif character in ('"', "'"):
            quote = character
        elif character == "#":
            return line[:index]
    return line


def _simple_parse(text: str) -> dict[str, Any]:
    """A deliberately tiny TOML subset for Python 3.9/3.10."""
    data: dict[str, Any] = {}
    section: dict[str, Any] = data
    for raw in text.splitlines():
        line = _strip_toml_comment(raw).strip()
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
        if len(value) >= 2 and value.startswith('"') and value.endswith('"'):
            # ``save`` writes double-quoted, JSON-compatible strings. Decode
            # the escapes so a path containing a backslash or quote survives
            # the round trip on Python versions without tomllib.
            try:
                parsed: Any = json.loads(value)
            except ValueError:
                parsed = value[1:-1]
        elif len(value) >= 2 and value.startswith("'") and value.endswith("'"):
            parsed = value[1:-1]
        elif value.startswith(("[", "{")) and value.endswith(("]", "}")):
            # This tiny parser does not implement arrays or inline tables, but
            # they must not be mistaken for text. A folder setting such as
            # `output_dir = ["a", "b"]` otherwise became the literal path
            # "['a', 'b']" on Python 3.9/3.10 but was refused on 3.11+.
            parsed = [] if value.startswith("[") else {}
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


def load(strict: bool = True, unknown: list[str] | None = None,
         invalid: list[tuple[str, str]] | None = None) -> dict[str, Any]:
    """Read and validate the config file.

    ``unknown`` collects keys that are not settings Kestrel understands, so a
    caller can show the typo instead of silently ignoring it. ``invalid`` does
    the same for values that fail validation when ``strict`` is false. The
    lenient mode keeps every valid setting and only resets the broken one.
    """
    path = config_path()
    flat: dict[str, Any] = {}
    if path.exists():
        try:
            text = path.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError:
            raise ValueError(
                f"cannot read {path}: the file is not valid UTF-8 text") from None
        except OSError as exc:
            raise ValueError(f"cannot read {path}: {exc.strerror or exc}") from None
        try:
            if tomllib is not None:
                raw = tomllib.loads(text)
            else:
                raw = _simple_parse(text)
        except Exception as exc:  # noqa: BLE001 - a bad config must not brick the CLI
            raise ValueError(f"cannot parse {path}: {exc}") from exc
        for section in ("defaults", "kestrel"):
            if isinstance(raw.get(section), dict):
                flat.update(raw[section])
        for key, value in raw.items():
            if isinstance(value, dict):
                # A table under a known setting name is a malformed value and
                # must reach validation so it is refused rather than ignored.
                # Any other table is not a setting; report it rather than
                # letting a misspelled [defaults] section vanish.
                canonical = ALIASES.get(str(key).strip(), str(key).strip())
                if canonical in DEFAULTS:
                    flat[key] = value
                elif key not in ("defaults", "kestrel") and unknown is not None:
                    unknown.append(str(key))
            else:
                flat[key] = value
    values: dict[str, Any] = {}
    for key, value in flat.items():
        canonical = ALIASES.get(str(key).strip(), str(key).strip())
        if canonical in DEFAULTS:
            # Accept the same aliases in a hand-edited file as `config set`.
            values[canonical] = value
        elif unknown is not None:
            unknown.append(str(key))
    merged = dict(DEFAULTS)
    merged.update(values)
    for key, value in list(merged.items()):
        try:
            merged[key] = validate_value(key, value)
        except ValueError as exc:
            if strict:
                raise ValueError(f"invalid config value {key!r}: {exc}") from None
            if invalid is not None:
                invalid.append((key, str(exc)))
            merged[key] = DEFAULTS[key]
    return merged


def key_suggestion(name: str) -> str | None:
    """Return the closest valid setting name for a likely typo."""
    matches = difflib.get_close_matches(
        str(name).strip(), sorted(DEFAULTS), n=1, cutoff=0.6)
    return matches[0] if matches else None


def validate_host(value: Any, where: str = "host") -> str:
    """Accept a name or address that a socket can bind, not a URL or host:port."""
    text = str(value).strip()
    if not text:
        raise ValueError(f"{where} must be an address, such as 127.0.0.1")
    if any(character.isspace() for character in text):
        raise ValueError(f"{where} cannot contain whitespace")
    if "://" in text:
        raise ValueError(f"{where} must be a name or address, not a URL")
    if any(character in text for character in "/\\?#@"):
        raise ValueError(
            f"{where} contains characters that are not valid in a name or address")
    if text.startswith("[") or text.endswith("]"):
        raise ValueError(
            f"{where} must be written without brackets; use ::1 for an IPv6 address")
    if ":" in text:
        address, separator, zone = text.partition("%")
        try:
            ipaddress.IPv6Address(address)
        except ValueError:
            raise ValueError(
                f"{where} must be an IPv6 address such as ::1; pass the port with --port"
            ) from None
        if separator and not HOST_LABEL.match(zone):
            raise ValueError(f"{where} has an invalid IPv6 zone index")
        return text
    trimmed = text[:-1] if text.endswith(".") else text
    parts = trimmed.split(".")
    if (not trimmed or len(text) > 253
            or any(not part or len(part) > 63 for part in parts)):
        raise ValueError(f"{where} is not a valid hostname")
    for part in parts:
        if not HOST_LABEL.match(part):
            raise ValueError(
                f"{where} contains characters that are not valid in a name or address")
    if "." in trimmed and all(character.isdigit() or character == "."
                              for character in trimmed):
        try:
            ipaddress.IPv4Address(trimmed)
        except ValueError:
            raise ValueError(f"{where} is not a valid IPv4 address") from None
    return text


def validate_value(key: str, value: Any) -> Any:
    """Coerce and range-check a configuration value, or raise ValueError."""
    key = ALIASES.get(str(key).strip(), str(key).strip())
    if key not in DEFAULTS:
        raise KeyError(f"unknown config key {key!r} (choose from {', '.join(sorted(DEFAULTS))})")
    default = DEFAULTS[key]
    if isinstance(default, bool):
        if isinstance(value, bool):
            return value
        text = str(value).strip().lower()
        if text in ("true", "1", "yes", "on"):
            return True
        if text in ("false", "0", "no", "off"):
            return False
        raise ValueError(f"{key} expects true or false")
    if isinstance(default, int):
        # TOML has booleans, floats, infinities and NaN even though these keys
        # are whole numbers. Refuse them instead of silently turning `true`
        # into 1 or truncating 2.9 to 2.
        if isinstance(value, bool):
            raise ValueError(f"{key} expects a whole number, not true or false")
        if isinstance(value, float) and (not math.isfinite(value) or not value.is_integer()):
            raise ValueError(f"{key} expects a whole number")
        try:
            number = int(value)
        except (TypeError, ValueError, OverflowError):
            raise ValueError(f"{key} expects an integer") from None
        if key == "workers" and not 1 <= number <= 64:
            raise ValueError("workers must be between 1 and 64")
        if key == "studio_port" and not 1 <= number <= 65535:
            raise ValueError("studio_port must be between 1 and 65535")
        return number
    # A TOML table or array is not a text value. Without this check,
    # `output_dir = ["a", "b"]` became the literal folder name "['a', 'b']".
    if isinstance(value, (dict, list)):
        raise ValueError(f"{key} expects a single text value, not a TOML table or array")
    # A shell value pasted with an accidental leading or trailing space should
    # not create a folder that differs only by invisible whitespace, and the
    # enumerated values are case-insensitive like the CLI's own choices.
    text = str(value).strip()
    # The config file is UTF-8. A shell argument can contain bytes that are
    # not valid UTF-8 (Python represents them as lone surrogates), and writing
    # one would raise a low-level UnicodeEncodeError later. Refuse it here
    # with a message that names the setting instead.
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError(
            f"{key} must be UTF-8 text; this value contains bytes that are "
            "not valid UTF-8") from None
    if "\x00" in text:
        raise ValueError(f"{key} must not contain a NUL character")
    # The config is TOML text. A raw newline (or other control byte) cannot be
    # written inside a basic string, so accepting one would save a file that
    # Kestrel can no longer read. Refuse it before the atomic write.
    if any(ord(character) < 0x20 or ord(character) == 0x7f for character in text):
        raise ValueError(f"{key} must not contain control characters")
    if key in ("preset", "quality", "progress"):
        text = text.lower()
    if key == "preset":
        from .presets import ALIASES as PRESET_ALIASES, PRESETS
        name = PRESET_ALIASES.get(text, text)
        if name not in PRESETS:
            raise ValueError(f"unknown preset {text!r}; run `kestrel presets`")
        text = name
    elif key == "quality":
        from .presets import QUALITY_CHOICES
        if text not in QUALITY_CHOICES:
            raise ValueError(f"quality must be one of {', '.join(QUALITY_CHOICES)}")
    elif key == "progress":
        if text not in ("auto", "bar", "plain", "json", "none"):
            raise ValueError("progress must be auto, bar, plain, json or none")
    elif key == "studio_host":
        text = validate_host(text, "studio_host")
    return text


def save(values: dict[str, Any]) -> Path:
    path = config_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ValueError(f"cannot create {path.parent}: {exc.strerror or exc}") from None
    clean = dict(DEFAULTS)
    for key, value in values.items():
        if key in DEFAULTS:
            clean[key] = validate_value(key, value)
    lines = ["# Kestrel configuration", "# Run `kestrel config get` to inspect values.", ""]
    for key, value in clean.items():
        if isinstance(value, bool):
            rendered = "true" if value else "false"
        elif isinstance(value, (int, float)):
            rendered = str(value)
        else:
            rendered = '"' + str(value).replace("\\", "\\\\").replace('"', '\\"') + '"'
        lines.append(f"{key} = {rendered}")
    # Replace the file as a whole, so an interrupted or failing write leaves
    # the previous configuration intact instead of a truncated one.
    try:
        handle, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    except OSError as exc:
        raise ValueError(f"cannot write {path}: {exc.strerror or exc}") from None
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write("\n".join(lines) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except OSError as exc:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise ValueError(f"cannot write {path}: {exc.strerror or exc}") from None
    return path


def set_value(key: str, value: str) -> Path:
    key = str(key).strip()
    key = ALIASES.get(key, key)
    if key not in DEFAULTS:
        raise KeyError(f"unknown config key {key!r} (choose from {', '.join(sorted(DEFAULTS))})")
    values = load(strict=False)
    values[key] = validate_value(key, value)
    return save(values)
