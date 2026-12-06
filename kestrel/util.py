"""Small, dependency-free helpers shared across Kestrel."""

from __future__ import annotations

import errno
import json
import math
import os
import re
import shlex
import shutil
import sys
import tempfile
from pathlib import Path


def safe_resolve(value: str | Path) -> Path:
    """Resolve a path without leaking a symlink-loop traceback.

    Before Python 3.13, ``Path.resolve()`` raises ``OSError``/``RuntimeError``
    for a symlink loop. A loop cannot be a usable media file, so comparisons
    and deduplication fall back to a plain absolute path; the ordinary
    existence and regular-file checks reject the path afterwards with their
    usual message. An embedded NUL is different: it is structurally invalid
    rather than merely missing, so ``ValueError`` is left for callers that
    read untrusted JSON state and already rebuild it on an unusable path.
    """
    path = Path(value)
    try:
        return path.resolve()
    except (OSError, RuntimeError):
        return Path(os.path.abspath(str(path)))


def expand_user(value: str | Path) -> Path:
    """Expand ``~`` and ``~user`` without leaking pathlib's RuntimeError.

    pathlib raises a bare RuntimeError when the named user does not exist.
    A mistyped home folder is ordinary bad input, so report it as a Kestrel
    error with a hint instead of a traceback.
    """
    text = str(value)
    try:
        return Path(text).expanduser()
    except RuntimeError:
        from .engine import KestrelError
        raise KestrelError(
            f"cannot expand home folder in {text!r}",
            "check the ~user name, or use a relative path such as ./file",
        ) from None


RESET = "\033[0m"
BOLD = "\033[1m"
DIM = "\033[2m"
RED = "\033[31m"
GREEN = "\033[32m"
YELLOW = "\033[33m"
BLUE = "\033[34m"
MAGENTA = "\033[35m"
CYAN = "\033[36m"
WHITE = "\033[97m"
AMBER = "\033[38;5;214m"
TEAL = "\033[38;5;80m"


class Palette:
    """ANSI palette that disables itself when output is not a terminal."""

    def __init__(self, enabled: bool | None = None):
        if enabled is None:
            enabled = sys.stdout.isatty() and os.environ.get("NO_COLOR") is None
        self.enabled = enabled

    def __call__(self, code: str, text: str) -> str:
        if not self.enabled:
            return text
        return f"{code}{text}{RESET}"

    def bold(self, text: str) -> str:
        return self(BOLD, text)

    def dim(self, text: str) -> str:
        return self(DIM, text)

    def red(self, text: str) -> str:
        return self(RED, text)

    def green(self, text: str) -> str:
        return self(GREEN, text)

    def yellow(self, text: str) -> str:
        return self(YELLOW, text)

    def cyan(self, text: str) -> str:
        return self(CYAN, text)

    def magenta(self, text: str) -> str:
        return self(MAGENTA, text)

    def blue(self, text: str) -> str:
        return self(BLUE, text)

    def amber(self, text: str) -> str:
        return self(AMBER, text)

    def teal(self, text: str) -> str:
        return self(TEAL, text)


def human_bytes(num: float | int | None) -> str:
    if num is None:
        return "?"
    try:
        num = float(num)
    except (TypeError, ValueError, OverflowError):
        return "?"
    if not math.isfinite(num):
        return "?"
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(num) < 1024.0 or unit == "TiB":
            if unit == "B":
                return f"{int(num)} {unit}"
            return f"{num:.1f} {unit}"
        num /= 1024.0
    return f"{num:.1f} TiB"


def human_bitrate(bits_per_sec: float | int | None) -> str:
    if not bits_per_sec:
        return "?"
    try:
        value = float(bits_per_sec)
    except (TypeError, ValueError, OverflowError):
        return "?"
    if not math.isfinite(value):
        return "?"
    for unit in ("bit/s", "kbit/s", "Mbit/s", "Gbit/s"):
        if value < 1000 or unit == "Gbit/s":
            return f"{value:.0f} {unit}" if unit == "bit/s" else f"{value:.2f} {unit}"
        value /= 1000.0
    return "?"


def human_duration(seconds: float | None, milliseconds: bool = False) -> str:
    if seconds is None or seconds < 0:
        return "?"
    try:
        if not math.isfinite(seconds):
            return "?"
        total_ms = int(round(seconds * 1000))
    except (OverflowError, TypeError, ValueError):
        return "?"
    ms = total_ms % 1000
    total_s = total_ms // 1000
    s = total_s % 60
    m = (total_s // 60) % 60
    h = total_s // 3600
    if h:
        return f"{h}:{m:02d}:{s:02d}"
    if milliseconds:
        return f"{m:02d}:{s:02d}.{ms:03d}"
    return f"{m:02d}:{s:02d}" if ms == 0 else f"{m:02d}:{s:02d}.{ms:03d}"


def parse_time(value: str | float | int) -> float:
    """Parse '90', '1:30', '00:01:30.5', '250ms', '2m', '1m30s' into seconds."""
    if isinstance(value, (int, float)):
        try:
            seconds = float(value)
        except OverflowError:
            raise ValueError(
                f"cannot understand time {value!r} (use a finite number such as 90)") from None
    else:
        text = str(value).strip().lower()
        if not text:
            raise ValueError("time cannot be empty")
        if ":" in text:
            parts = text.split(":")
            # A negative component can still add up to a positive total
            # (`1:-30` is 30 seconds). Reject the component, not just the sum.
            if any(part.strip().startswith("-") for part in parts):
                raise ValueError(
                    f"cannot understand time {value!r} (time cannot be negative)")
            try:
                if len(parts) == 2:
                    minutes, seconds_text = parts
                    seconds = int(minutes) * 60 + float(seconds_text)
                elif len(parts) == 3:
                    hours, minutes, seconds_text = parts
                    seconds = int(hours) * 3600 + int(minutes) * 60 + float(seconds_text)
                else:
                    raise ValueError
            except ValueError:
                raise ValueError(
                    f"cannot understand time {value!r} (try 90, 1:30 or 00:01:30)") from None
            except OverflowError:
                # A component can be a valid integer too large for a float;
                # report it as non-finite rather than leaking the traceback.
                seconds = math.inf
        elif re.fullmatch(r"(?:\d+(?:\.\d+)?\s*[hms])+", text):
            # 1h2m3.5s, 2m30s, 250ms, 90s
            seconds = 0.0
            for amount, unit in re.findall(r"(\d+(?:\.\d+)?)\s*([hms])", text):
                seconds += float(amount) * {"h": 3600.0, "m": 60.0, "s": 1.0}[unit]
        else:
            match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(ms|s|m|h)?", text)
            if not match:
                raise ValueError(f"cannot understand time {value!r} (try 90, 1:30 or 00:01:30)")
            amount = float(match.group(1))
            unit = match.group(2) or "s"
            seconds = amount * {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0}[unit]
    try:
        finite = math.isfinite(seconds)
    except OverflowError:
        # math.isfinite converts an arbitrarily large int to float.
        finite = False
    if not finite:
        raise ValueError(f"cannot understand time {value!r} (use a finite number such as 90)")
    if seconds < 0:
        raise ValueError(f"cannot understand time {value!r} (time cannot be negative)")
    if seconds > MAX_TIME_SECONDS:
        raise ValueError(
            f"cannot understand time {value!r} (use at most 31 years)")
    return seconds


_SIZE_RE = re.compile(r"^\s*(?P<n>\d+(?:\.\d+)?)\s*(?P<u>b|k|kb|kib|m|mb|mib|g|gb|gib)?\s*$", re.IGNORECASE)
MAX_SIZE_BYTES = 1 << 50  # 1 PiB; far beyond any real media file

# 31 years, matching the probe's metadata ceiling. A hand-written time past
# this cannot describe a real clip, and multiplying it by a microsecond
# budget overflows a float into an opaque traceback.
MAX_TIME_SECONDS = 1_000_000_000

# A still image held as a GIF is cloned for the whole hold. A hand-written
# duration can approach the float limit; 100k frames already makes an
# enormous animation, so refuse anything larger instead of trying to build it.
MAX_STILL_GIF_FRAMES = 100_000

# FFmpeg stores rate-control values such as -bufsize in a signed 32-bit
# count of bits. Kestrel drives targets with a 3x buffer, so a bitrate above
# roughly 715,000 kbit/s overflows the option and the encoder never opens.
# Refuse above 700M with a useful message instead of surfacing the later
# "encode produced no frames" failure.
MAX_VIDEO_BITRATE_KBPS = 700_000


def parse_size(value: str | int) -> int:
    """Parse '25M', '700 MiB', '1.5GB' into bytes."""
    if isinstance(value, int):
        if value < 0 or value > MAX_SIZE_BYTES:
            raise ValueError(f"size {value!r} is out of range (maximum 1 PiB)")
        return value
    match = _SIZE_RE.match(str(value))
    if not match:
        raise ValueError(f"cannot understand size {value!r} (try 25M or 700MB)")
    amount = float(match.group("n"))
    unit = (match.group("u") or "b").lower()
    factors = {
        "b": 1, "k": 1024, "kb": 1000, "kib": 1024,
        "m": 1024**2, "mb": 1000**2, "mib": 1024**2,
        "g": 1024**3, "gb": 1000**3, "gib": 1024**3,
    }
    size = amount * factors[unit]
    if not math.isfinite(size) or size > MAX_SIZE_BYTES:
        raise ValueError(f"size {value!r} is too large (maximum 1 PiB)")
    return int(size)


def parse_ratio(value: str) -> float:
    """Parse '16:9', '1.777' or '4/3' into a float."""
    text = str(value).strip()
    if ":" in text:
        a, b = text.split(":", 1)
        return float(a) / float(b)
    if "/" in text:
        a, b = text.split("/", 1)
        return float(a) / float(b)
    return float(text)


def shell_join(args: list[str]) -> str:
    return " ".join(shlex.quote(a) for a in args)


def engine_candidates(explicit: str | None = None) -> list[Path]:
    """Locations to search for the media engine, best first."""
    here = Path(__file__).resolve().parent.parent
    candidates: list[Path] = []
    if explicit:
        candidates.append(expand_user(explicit))
    env = os.environ.get("KESTREL_ENGINE")
    if env:
        candidates.append(expand_user(env))
    candidates += [
        here / "bin" / "kestrel-core",
        here / "bin" / "kestrel-engine",
        here / "libexec" / "kestrel" / "kestrel-core",
        here / "engine" / "kestrel-core",
        Path.home() / ".local" / "lib" / "kestrel" / "kestrel-core",
        Path("/usr/local/lib/kestrel/kestrel-core"),
        Path("/usr/lib/kestrel/kestrel-core"),
    ]
    for name in ("kestrel-core", "kestrel-engine"):
        found = shutil.which(name)
        if found:
            candidates.append(Path(found))
    # Development fallback: an upstream or compatible ffmpeg on PATH.
    found = shutil.which("ffmpeg")
    if found:
        candidates.append(Path(found))
    seen: set[str] = set()
    unique: list[Path] = []
    for candidate in candidates:
        key = str(candidate)
        if key not in seen:
            seen.add(key)
            unique.append(candidate)
    return unique


def probe_candidates(engine: Path, explicit: str | None = None) -> list[Path]:
    candidates: list[Path] = []
    if explicit:
        candidates.append(expand_user(explicit))
    env = os.environ.get("KESTREL_PROBE")
    if env:
        candidates.append(expand_user(env))
    candidates += [
        engine.with_name("kestrel-probe"),
        engine.with_name("kestrel-probe.bin"),
        engine.parent / "kestrel-probe",
    ]
    if engine.name.startswith("ffmpeg"):
        candidates.append(engine.with_name("ffprobe"))
    for name in ("kestrel-probe", "ffprobe"):
        found = shutil.which(name)
        if found:
            candidates.append(Path(found))
    # If the engine is a multi-call build, the probe may not exist; callers
    # fall back to the engine path and surface a clear error.
    candidates.append(engine)
    seen: set[str] = set()
    unique: list[Path] = []
    for candidate in candidates:
        key = str(candidate)
        if key not in seen:
            seen.add(key)
            unique.append(candidate)
    return unique


def temp_output(final: Path) -> Path:
    """A same-directory, same-extension temp path so the muxer is selected correctly."""
    directory = final.parent
    handle = None
    name = ""
    try:
        directory.mkdir(parents=True, exist_ok=True)
        handle, name = tempfile.mkstemp(
            prefix=f".{final.stem}.kestrel-", suffix=final.suffix, dir=directory)
        os.close(handle)
        handle = None
        os.unlink(name)  # ffmpeg wants to create it itself
    except OSError as exc:
        if handle is not None:
            try:
                os.close(handle)
            except OSError:
                pass
        if name:
            try:
                os.unlink(name)
            except OSError:
                pass
        from .engine import KestrelError
        if exc.errno == errno.ENAMETOOLONG:
            hint = ("shorten the output file name or folder path; most "
                    "filesystems allow 255 bytes per name")
        else:
            hint = "choose a writable output folder or fix its permissions"
        raise KestrelError(
            f"cannot write to {directory}: {exc.strerror or exc}",
            hint) from None
    return Path(name)


def default_output(input_path: Path, suffix: str) -> Path:
    """Pick a friendly output name that never silently overwrites the input."""
    suffix = suffix if suffix.startswith(".") else "." + suffix
    if input_path.suffix.lower() == suffix.lower():
        return input_path.with_name(f"{input_path.stem}-kestrel{suffix}")
    return input_path.with_suffix(suffix)


STILL_FORMATS = {"image2", "png_pipe", "webp_pipe", "bmp_pipe", "tiff_pipe", "jpeg_pipe"}

# Containers where a copied attached picture lands as album art rather than a
# normal video track. Keep the list conservative: these formats have a stable
# mapping for `-c:v copy -disposition:v attached_pic`.
COVER_ART_CONTAINERS = {".mp4", ".m4a", ".m4v", ".mp3", ".flac"}

# Containers that can store arbitrary file attachments such as subtitle fonts.
# MP4/MOV cannot: FFmpeg refuses a TTF attachment with "codec not currently
# supported in container". WebM ignores attachments and then fails its codec
# check. Matroska (MKV/MKA) stores them as attachment streams.
ATTACHMENT_CONTAINERS = {".mkv", ".mka"}

# Containers that store chapter markers. Other outputs accept the metadata
# without complaint and then drop it, so callers warn before that happens.
CHAPTER_CONTAINERS = {
    ".mp4", ".m4a", ".m4v", ".mov", ".mkv", ".mka", ".webm",
    ".mp3", ".ogg", ".opus",
}


def is_still_image(info: dict) -> bool:
    """True when ffprobe describes a single-image source rather than a clip."""
    fmt = str(info.get("format") or "").split(",")[0].strip().lower()
    if fmt not in STILL_FORMATS:
        return False
    if info.get("audio"):
        return False
    video = info.get("video") or {}
    return video.get("frames") in (None, 1)


def has_real_video(info: dict) -> bool:
    """True when the source has a timed picture, not just embedded cover art.

    Audio files often carry album art in a video stream flagged as an attached
    picture. It is useful metadata, but it is not a clip: splitting or cutting
    such a file must treat it as audio instead of refusing because a container
    "cannot hold video".
    """
    video = info.get("video")
    return bool(video) and not bool(video.get("attached_pic"))


def ensure_even(value: int) -> int:
    return value if value % 2 == 0 else value - 1


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def human_speed(factor: float | None) -> str:
    if not factor:
        return "—"
    if factor >= 10:
        return f"{factor:.0f}×"
    return f"{factor:.2f}×"


def sanitize_filename(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._() \-]+", "_", name).strip(" .")
    return cleaned or "media"


def atomic_write_text(path: Path, text: str) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handle, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    except OSError as exc:
        from .engine import KestrelError
        raise KestrelError(
            f"cannot write {path}: {exc.strerror or exc}",
            "check permissions and free space, or choose another output folder") from None
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    except OSError as exc:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        from .engine import KestrelError
        raise KestrelError(
            f"cannot write {path}: {exc.strerror or exc}",
            "check permissions and free space, or choose another output folder") from None
    except BaseException:
        # Also covers Ctrl-C during a large config or manifest write.
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def free_space(path: Path) -> int | None:
    try:
        target = path if path.exists() else path.parent
        return shutil.disk_usage(target).free
    except OSError:
        return None


def ffconcat_quote(path: Path) -> str:
    """Escape a path for the concat demuxer's single-quoted syntax."""
    return str(path).replace("'", "'\\''")


def filter_option_value(value: str) -> str:
    """Escape one value for an FFmpeg filter option.

    Two parsers read the value: the filtergraph tokenizer first, then the
    filter's own option parser. A comma or bracket ends the filter unless it
    is escaped for the graph; a colon separates options unless it is escaped
    for the option parser; a backslash or apostrophe needs both. Returning
    the value unquoted keeps ordinary paths readable, which also keeps
    diagnostics and engine wrappers looking at a plain ``path=...``.
    """
    out: list[str] = []
    for char in str(value):
        if char == "\\":
            out.append("\\\\\\\\")
        elif char == "'":
            out.append("\\\\\\'")
        elif char == ":":
            out.append("\\\\:")
        elif char in ",;[]":
            out.append("\\" + char)
        else:
            out.append(char)
    return "".join(out)


def json_print(data) -> None:
    print(json.dumps(data, indent=2, ensure_ascii=False, default=str))
