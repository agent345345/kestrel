"""Kestrel command line entry point."""

from __future__ import annotations

import argparse
import glob
import json
import os
import re
import signal
import subprocess
import sys
from pathlib import Path

from . import BRAND, TAGLINE, __version__
from . import config as config_mod
from . import presets as preset_mod
from .commands import (
    AudioOptions,
    BatchOptions,
    BenchOptions,
    CompareOptions,
    ConcatOptions,
    GifOptions,
    SplitOptions,
    ThumbOptions,
    TrimOptions,
    WatchOptions,
    audio,
    batch,
    bench,
    compare,
    concat,
    gif,
    split,
    thumb,
    trim,
    watch as watch_media,
)
from .convert import ConvertOptions, run as run_convert
from .engine import Engine, KestrelError
from .explain import run as run_explain
from .probe import probe_paths
from .progress import MODES
from .recipe import run_recipe, validate_variable_name
from .util import Palette, expand_user, human_bytes, json_print, safe_resolve


_CONFIG_WARNINGS: set[str] = set()
# Every rejected config value gets a concrete next step rather than only the
# constraint that was violated.
_CONFIG_HINTS = {
    "workers": "choose a whole number of parallel jobs from 1 to 64",
    "studio_port": "choose a port from 1 to 65535, such as 8765",
    "studio_host": "use a name or address such as 127.0.0.1, not a URL",
    "preset": "run `kestrel presets` to list the available presets",
    "quality": "choose high, balanced or small",
    "progress": "choose auto, bar, plain, json or none",
    "output_dir": "use a folder path, or an empty value to use the default",
    "studio_dir": "use a folder path, or an empty value to use the inbox default",
}


def _prepare_standard_streams() -> None:
    """Keep output valid UTF-8 even for arbitrary filesystem names.

    Linux file names are bytes, and :func:`os.fsdecode` represents invalid
    UTF-8 as lone surrogates. Printing those with the default stdout error
    handler emits raw invalid bytes, which breaks JSON output. Escaping them
    as ``\\udcXX`` keeps the stream valid UTF-8 and turns them into a legal
    JSON escape.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(errors="backslashreplace")
        except (OSError, ValueError):  # detached or unusual stream
            pass


def _warn_config(message: str) -> None:
    if message not in _CONFIG_WARNINGS:
        print(f"kestrel: warning: {message}", file=sys.stderr)
        _CONFIG_WARNINGS.add(message)


def _config() -> dict:
    unknown: list[str] = []
    invalid: list[tuple[str, str]] = []
    try:
        values = config_mod.load(strict=False, unknown=unknown, invalid=invalid)
    except ValueError as exc:
        _warn_config(str(exc))
        return dict(config_mod.DEFAULTS)
    path = config_mod.config_path()
    for name in sorted(set(unknown)):
        suggestion = config_mod.key_suggestion(name)
        detail = f" (did you mean {suggestion!r}?)" if suggestion else ""
        _warn_config(f"ignoring unknown config key {name!r} in {path}{detail}")
    for key, reason in invalid:
        _warn_config(
            f"invalid config value {key!r} in {path}: {reason}; using the default")
    return values


def _palette(args) -> Palette:
    return Palette(enabled=False) if getattr(args, "no_color", False) else Palette()


def _engine(args) -> Engine:
    return Engine(
        Path(args.engine) if getattr(args, "engine", None) else None,
        Path(args.probe) if getattr(args, "probe", None) else None,
        verbose=getattr(args, "verbose", False),
    )


def _is_output_dir(value: str | None) -> bool:
    """A trailing separator means "write into this folder", even if it is new."""
    return bool(value) and value.endswith(("/", os.sep))


def _walk_failure(exc: OSError) -> None:
    """Turn a recursive scan error into a clean Kestrel error.

    ``os.walk`` silently skips a folder it cannot list unless ``onerror`` is
    given, which would make a recursive batch look complete while part of the
    tree was never seen.
    """
    raise KestrelError(
        f"cannot read folder {exc.filename or 'in the input tree'}: "
        f"{exc.strerror or exc}",
        "check the folder permissions, or pass the media files directly")


def _expand_inputs(patterns: list[str], expand_dirs: bool = False,
                   recursive: bool = False) -> list[Path]:
    from .commands import MEDIA_EXTENSIONS
    paths: list[Path] = []

    def add(path: Path) -> None:
        if path.is_dir():
            if expand_dirs:
                if recursive:
                    for directory, _subfolders, filenames in os.walk(
                            path, onerror=_walk_failure):
                        for name in sorted(filenames):
                            child = Path(directory) / name
                            if child.suffix.lower() in MEDIA_EXTENSIONS:
                                paths.append(child)
                    return
                try:
                    children = sorted(
                        child for child in path.iterdir()
                        if child.is_file() and child.suffix.lower() in MEDIA_EXTENSIONS)
                except OSError as exc:
                    raise KestrelError(
                        f"cannot read folder {path}: {exc.strerror or exc}",
                        "check the folder permissions, or pass the media files directly") from None
                paths.extend(children)
            else:
                paths.append(path)
        else:
            paths.append(path)

    for pattern in patterns:
        # An existing exact path wins over glob interpretation. Names such as
        # "clip[1].mp4" are common, and expanding them as character classes
        # would silently pick a different file (here clip1.mp4) instead.
        literal = expand_user(pattern)
        if literal.exists():
            add(literal)
            continue
        matches = glob.glob(str(literal), recursive=True)
        if not matches:
            if any(char in pattern for char in "*?["):
                raise KestrelError(f"no files match {pattern!r}",
                                  "check the folder and pattern, or point at the file directly")
            paths.append(literal)
            continue
        for match in matches:
            add(expand_user(match))
    unique: list[Path] = []
    seen: set[str] = set()
    for path in paths:
        key = str(safe_resolve(path))
        if key not in seen:
            seen.add(key)
            unique.append(path)
    return unique


_URL_RE = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://")


def _probe_inputs(patterns: list[str]) -> list[Path | str]:
    """Keep URLs as strings; expand local paths and globs as usual.

    ``Path`` normalises ``https://host/a`` to ``https:/host/a`` on POSIX,
    which breaks streaming probes, so a URL must not be wrapped in ``Path``.
    """
    items: list[Path | str] = []
    for pattern in patterns:
        if _URL_RE.match(pattern):
            items.append(pattern)
        else:
            items.extend(_expand_inputs([pattern]))
    unique: list[Path | str] = []
    seen: set[str] = set()
    for item in items:
        key = item if isinstance(item, str) else str(safe_resolve(item))
        if key not in seen:
            seen.add(key)
            unique.append(item)
    return unique


def _path_value(text: str) -> str:
    """Reject an explicitly empty path instead of silently using a default."""
    if not text.strip():
        raise argparse.ArgumentTypeError("path must not be empty")
    return text


def _time_value(text: str) -> str:
    """Reject an empty timestamp instead of acting as if the flag was absent."""
    if not text.strip():
        raise argparse.ArgumentTypeError("time must not be empty")
    return text


def _nonempty_value(text: str) -> str:
    """Reject an empty text option that would otherwise fall back silently."""
    if not text.strip():
        raise argparse.ArgumentTypeError("value must not be empty")
    return text


def _host_value(text: str) -> str:
    """Reject blank hosts, URLs and host:port strings that cannot be bound."""
    try:
        return config_mod.validate_host(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from None


class KestrelArgumentParser(argparse.ArgumentParser):
    """Turn argparse failures into Kestrel's error-and-hint format."""

    def error(self, message: str) -> None:
        hint = f"run `{self.prog} --help` for usage and examples"
        match = re.match(
            r"argument ([^:]+): invalid choice: '([^']*)' \(choose from (.*)\)$",
            message)
        if match:
            flag, value, choices_text = match.groups()
            # Python 3.9 quotes each choice; newer versions do not.
            choices_text = choices_text.replace("'", "")
            message = f"unknown value {value!r} for {flag}"
            hint = f"choose from {choices_text}"
        elif match := re.match(
                r"the following arguments are required: (.+)$", message):
            message = f"missing required argument: {match.group(1)}"
        elif match := re.match(
                r"argument ([^:]+): expected one argument$", message):
            message = f"{match.group(1)} needs a value"
            hint = f"give a value after {match.group(1)}, or drop the flag"
        elif message.startswith("unrecognized arguments: "):
            message = ("unknown option or extra argument: "
                       + message.split(": ", 1)[1])
        elif match := re.match(
                r"argument ([^:]+): invalid ([^ ]+) value: '([^']*)'$", message):
            flag, kind, value = match.groups()
            article = "an" if kind[:1].lower() in "aeiou" else "a"
            message = f"{flag} needs {article} {kind}, not {value!r}"
            hint = "check the value and try again"
        print(f"kestrel: error: {message}", file=sys.stderr)
        if hint:
            print(f"  hint: {hint}", file=sys.stderr)
        raise SystemExit(2)


def build_parser() -> argparse.ArgumentParser:
    conf = _config()
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--engine", metavar="PATH", type=_path_value, default=argparse.SUPPRESS,
                        help="path to the media engine binary")
    common.add_argument("--probe", metavar="PATH", type=_path_value, default=argparse.SUPPRESS,
                        help="path to the probe binary")
    common.add_argument("--no-color", action="store_true", default=argparse.SUPPRESS,
                        help="disable colour output")
    common.add_argument("--verbose", action="store_true", default=argparse.SUPPRESS,
                        help="show the engine's own log output")
    parser = KestrelArgumentParser(
        prog="kestrel",
        description="Kestrel — a faster, safer, more explanatory media toolkit.",
        epilog="Run `kestrel <command> --help`, or `kestrel explain -- -i in.mp4 -c:v libx264 out.mp4`.",
        parents=[common],
    )
    parser.add_argument("--version", action="store_true", help="show version and exit")
    sub = parser.add_subparsers(dest="command")

    def add(name: str, **kwargs):
        parents = list(kwargs.pop("parents", []))
        parents.append(common)
        return sub.add_parser(name, parents=parents, **kwargs)

    # ---------------------------------------------------------------- convert
    for name in ("convert", "compress"):
        p = add(name, help="convert, compress or extract media",
                description="Convert media with sensible presets, safe defaults and live progress.")
        p.add_argument("inputs", nargs="+", metavar="INPUT", type=_path_value,
                       help="input file(s)")
        p.add_argument("-o", "--output", type=_path_value,
                       help="output file (or folder for several inputs)")
        p.add_argument("--outdir", type=_path_value,
                       help="folder for generated outputs")
        p.add_argument("-p", "--preset", default=conf["preset"],
                       help=f"recipe: {', '.join(preset_mod.names())} (default: {conf['preset']})")
        p.add_argument("-q", "--quality", default=conf["quality"], choices=preset_mod.QUALITY_CHOICES,
                       help="quality target (default: balanced)")
        p.add_argument("--codec", help="override the video encoder, e.g. libx265")
        p.add_argument("--crf", type=int, help="override quality with an explicit CRF")
        p.add_argument("--resolution", type=_nonempty_value,
                       help="cap resolution: 1080p, 720p, 4k or 1280x720")
        p.add_argument("--fps", type=float, help="output frame rate")
        p.add_argument("--audio-codec", help="override the audio encoder, e.g. libopus")
        p.add_argument("--audio-bitrate", help="audio bitrate, e.g. 192k")
        p.add_argument("--no-audio", action="store_true", help="drop audio")
        p.add_argument("--start", type=_time_value,
                       help="start timestamp (90, 1:30, 00:01:30.5)")
        p.add_argument("--end", type=_time_value, help="end timestamp")
        p.add_argument("--duration", type=_time_value, help="duration to keep")
        p.add_argument("--target-size", help="aim for a file size, e.g. 25M (2-pass)")
        p.add_argument("--target-bitrate", help="aim for a video bitrate, e.g. 4M")
        p.add_argument("--two-pass", action="store_true", help="force 2-pass for target bitrate")
        p.add_argument("--hw", default="none", choices=("auto", "none", "nvenc", "qsv", "videotoolbox"),
                       help="hardware encoder preference (default: none)")
        p.add_argument("--loudnorm", action="store_true", help="normalise loudness (EBU R128)")
        p.add_argument("--loudnorm-target", type=float, default=None,
                       help="target LUFS (default -16; implies --loudnorm)")
        p.add_argument("--burn-subtitles", action="store_true", help="burn subtitles into the picture")
        p.add_argument("--subtitle-file", type=_path_value,
                       help="external subtitle file to burn")
        p.add_argument("--subtitle-track", type=int, metavar="N",
                       help="embedded subtitle track to burn, starting at 1")
        p.add_argument("--tonemap", action="store_true", help="convert HDR to SDR")
        p.add_argument("--rotate", type=int, choices=(90, 180, 270), help="rotate the picture")
        p.add_argument("--flip", choices=("h", "v"), help="flip horizontally or vertically")
        p.add_argument("--speed", type=float, help="speed factor, 0.25–4 (e.g. 0.5 or 2)")
        p.add_argument("--metadata", action="append", default=[], metavar="KEY=VALUE", help="set metadata")
        p.add_argument("--strip-metadata", action="store_true", help="remove tags and chapters")
        p.add_argument("--faststart", action=argparse.BooleanOptionalAction, default=None,
                       help="web-friendly MP4 layout (on by default for MP4)")
        p.add_argument("--at", type=_time_value, help="timestamp for a thumbnail")
        p.add_argument("-f", "--force", action="store_true", help="replace an existing output")
        p.add_argument("--dry-run", action="store_true", help="print the engine command; do not encode")
        p.add_argument("--explain", action="store_true", help="explain the plan and the flags")
        p.add_argument("--progress", default=conf["progress"], choices=MODES,
                       help="progress style (default: auto)")
        p.add_argument("--json", action="store_true", help="machine-readable result")
        p.add_argument("--quiet", action="store_true", help="only print errors")
        p.add_argument("--log", type=_path_value, help="write a JSON run record to this file")
        p.set_defaults(func=cmd_convert)

    # ------------------------------------------------------------------ probe
    p = add("probe", help="inspect media files", description="Show duration, codecs, resolution and stream details.")
    p.add_argument("inputs", nargs="+", metavar="INPUT", type=_path_value)
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.add_argument("--summary", action="store_true", help="one line per file")
    p.set_defaults(func=cmd_probe)

    # ------------------------------------------------------------------- trim
    p = add("trim", help="losslessly cut a clip (or re-encode for frame accuracy)",
            description="Cut media without re-encoding by default; use --reencode for exact frames.")
    p.add_argument("inputs", nargs="+", metavar="INPUT", type=_path_value)
    p.add_argument("-o", "--output", type=_path_value, help="output file (or folder)")
    p.add_argument("--start", type=_time_value, help="start timestamp")
    p.add_argument("--end", type=_time_value, help="end timestamp")
    p.add_argument("--duration", type=_time_value, help="duration to keep")
    p.add_argument("--reencode", action="store_true", help="re-encode instead of stream copy")
    p.add_argument("--tonemap", action="store_true",
                   help="convert an HDR source to SDR with --reencode")
    p.add_argument("-p", "--preset", default="auto", help="preset for --reencode")
    p.add_argument("-q", "--quality", default="balanced", choices=preset_mod.QUALITY_CHOICES)
    p.add_argument("-f", "--force", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--json", action="store_true")
    p.add_argument("--quiet", action="store_true")
    p.add_argument("--progress", default="auto", choices=MODES)
    p.set_defaults(func=cmd_trim)

    # ------------------------------------------------------------------ split
    p = add("split", help="cut a clip into equal or fixed-length parts",
            description="Split a timed clip into numbered parts; stream copy by "
                        "default, or --reencode for frame-accurate cuts.")
    p.add_argument("input", metavar="INPUT", type=_path_value)
    p.add_argument("-o", "--outdir", type=_path_value, default="kestrel-split",
                   help="folder for the generated parts")
    p.add_argument("--every", type=_time_value,
                   help="length of each part, e.g. 30 or 1:00")
    p.add_argument("--parts", type=int, metavar="N", help="number of equal parts")
    p.add_argument("--reencode", action="store_true",
                   help="re-encode each part for exact cuts")
    p.add_argument("--tonemap", action="store_true",
                   help="convert an HDR source to SDR with --reencode")
    p.add_argument("-p", "--preset", default="auto", help="preset for --reencode")
    p.add_argument("-q", "--quality", default="balanced", choices=preset_mod.QUALITY_CHOICES)
    p.add_argument("-f", "--force", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--json", action="store_true")
    p.add_argument("--quiet", action="store_true")
    p.add_argument("--progress", default="auto", choices=MODES)
    p.set_defaults(func=cmd_split)

    # -------------------------------------------------------------------- gif
    p = add("gif", help="make a smooth, palette-optimised GIF")
    p.add_argument("input", metavar="INPUT", type=_path_value)
    p.add_argument("-o", "--output", type=_path_value)
    p.add_argument("--start", type=_time_value)
    p.add_argument("--end", type=_time_value)
    p.add_argument("--duration", type=_time_value)
    p.add_argument("--fps", type=float, default=12)
    p.add_argument("--width", type=int, default=720)
    p.add_argument("--colors", type=int, default=256)
    p.add_argument("--loop", type=int, default=0, help="0 = loop forever")
    p.add_argument("--tonemap", action="store_true",
                   help="convert an HDR source to SDR (required for HDR)")
    p.add_argument("-f", "--force", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--json", action="store_true")
    p.add_argument("--quiet", action="store_true")
    p.add_argument("--progress", default="auto", choices=MODES)
    p.set_defaults(func=cmd_gif)

    # ------------------------------------------------------------------ thumb
    p = add("thumb", help="grab a still or build a contact sheet")
    p.add_argument("input", metavar="INPUT", type=_path_value)
    p.add_argument("-o", "--output", type=_path_value)
    p.add_argument("--at", type=_time_value, help="timestamp (default: 10%% of the clip)")
    p.add_argument("--grid", nargs="?", const="3x3", type=_nonempty_value,
                   help="contact sheet, e.g. 3x3 or 9")
    p.add_argument("--every", type=_time_value, help="seconds between contact-sheet frames (implies --grid)")
    p.add_argument("--width", type=int, default=480, help="tile/frame width")
    p.add_argument("--smart", action="store_true", help="pick scene changes for the contact sheet")
    p.add_argument("--tonemap", action="store_true",
                   help="convert an HDR source to SDR (required for HDR)")
    p.add_argument("-f", "--force", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--json", action="store_true")
    p.add_argument("--quiet", action="store_true")
    p.add_argument("--progress", default="auto", choices=MODES)
    p.set_defaults(func=cmd_thumb)

    # ------------------------------------------------------------------ audio
    p = add("audio", help="extract, convert or loudness-normalise audio")
    p.add_argument("inputs", nargs="+", metavar="INPUT", type=_path_value)
    p.add_argument("-o", "--output", type=_path_value, help="output file (or folder)")
    p.add_argument("--codec", help="audio codec (aac, libmp3lame, libopus, flac...)")
    p.add_argument("--bitrate", help="audio bitrate, e.g. 192k")
    p.add_argument("--target-size", help="target file size, e.g. 25M")
    p.add_argument("--target-bitrate", help="target audio bitrate, e.g. 128k")
    p.add_argument("--normalize", action="store_true", help="EBU R128 loudness normalisation")
    p.add_argument("--target-lufs", type=float, default=None,
                   help="target loudness (default -16; implies --normalize)")
    p.add_argument("--channels", type=int, help="output channel count")
    p.add_argument("--sample-rate", type=int, help="output sample rate")
    p.add_argument("--track", type=int,
                   help="audio track to extract, starting at 1 (default 1)")
    p.add_argument("--start", type=_time_value)
    p.add_argument("--end", type=_time_value)
    p.add_argument("--duration", type=_time_value)
    p.add_argument("-f", "--force", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--json", action="store_true")
    p.add_argument("--quiet", action="store_true")
    p.add_argument("--progress", default="auto", choices=MODES)
    p.set_defaults(func=cmd_audio)

    # ----------------------------------------------------------------- concat
    p = add("concat", help="join clips safely")
    p.add_argument("inputs", nargs="+", metavar="INPUT", type=_path_value,
                   help="files, or a .txt list")
    p.add_argument("-o", "--output", type=_path_value)
    p.add_argument("--reencode", action="store_true", help="join mismatched inputs")
    p.add_argument("--strip-metadata", action="store_true",
                   help="drop tags, chapters and data tracks before joining")
    p.add_argument("-p", "--preset", default="web")
    p.add_argument("-q", "--quality", default="balanced", choices=preset_mod.QUALITY_CHOICES)
    p.add_argument("-f", "--force", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--json", action="store_true")
    p.add_argument("--quiet", action="store_true")
    p.add_argument("--progress", default="auto", choices=MODES)
    p.set_defaults(func=cmd_concat)

    # ------------------------------------------------------------------ batch
    p = add("batch", help="convert many files in parallel, with a resumable manifest")
    p.add_argument("inputs", nargs="+", metavar="INPUT", type=_path_value)
    p.add_argument("-o", "--outdir", type=_path_value, default=conf["output_dir"] or "kestrel-batch")
    p.add_argument("-p", "--preset", default=conf["preset"])
    p.add_argument("-q", "--quality", default=conf["quality"], choices=preset_mod.QUALITY_CHOICES)
    p.add_argument("-j", "--workers", type=int, default=int(conf.get("workers", 2)))
    p.add_argument("--target-size", metavar="SIZE",
                   help="cap each output at a size, e.g. 25M (two passes per file)")
    p.add_argument("--target-bitrate", metavar="RATE",
                   help="encode each output at a bitrate, e.g. 4M")
    p.add_argument("--tonemap", action="store_true",
                   help="convert HDR sources to SDR")
    p.add_argument("--recursive", action="store_true",
                   help="scan folders and their subfolders")
    p.add_argument("--resume", action="store_true", help="skip outputs already recorded as done")
    p.add_argument("-f", "--force", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--json", action="store_true")
    p.add_argument("--quiet", action="store_true")
    p.set_defaults(func=cmd_batch)

    # ------------------------------------------------------------------ watch
    p = add("watch", help="watch a folder and convert new media automatically")
    p.add_argument("input_dir", metavar="DIR", type=_path_value)
    p.add_argument("-o", "--outdir", type=_path_value, default="kestrel-watch")
    p.add_argument("-p", "--preset", default=conf["preset"])
    p.add_argument("-q", "--quality", default=conf["quality"], choices=preset_mod.QUALITY_CHOICES)
    p.add_argument("--target-size", metavar="SIZE",
                   help="cap each converted file at a size, e.g. 25M (two passes per file)")
    p.add_argument("--target-bitrate", metavar="RATE",
                   help="encode each converted file at a bitrate, e.g. 4M")
    p.add_argument("--tonemap", action="store_true",
                   help="convert HDR sources to SDR")
    p.add_argument("--interval", type=float, default=2.0, help="poll interval in seconds")
    p.add_argument("--settle", type=float, default=2.0,
                   help="wait this long after a file changes (continuous watch only)")
    p.add_argument("--once", action="store_true", help="scan once and exit")
    p.add_argument("--dry-run", action="store_true",
                   help="preview a one-shot scan without encoding (needs --once)")
    p.add_argument("--recursive", action="store_true")
    p.add_argument("-f", "--force", action="store_true")
    p.add_argument("--json", action="store_true",
                   help="emit one JSON object per line for each file and a final summary")
    p.add_argument("--quiet", action="store_true")
    p.set_defaults(func=cmd_watch)

    # ----------------------------------------------------------------- recipe
    p = add("recipe", help="run a declarative JSON pipeline")
    p.add_argument("recipe", metavar="FILE", type=_path_value)
    p.add_argument("--var", action="append", default=[], metavar="KEY=VALUE")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--keep-work", action="store_true")
    p.add_argument("--json", action="store_true")
    p.add_argument("--quiet", action="store_true")
    p.set_defaults(func=cmd_recipe)

    # ---------------------------------------------------------------- compare
    p = add("compare", help="measure quality with VMAF, SSIM or PSNR")
    p.add_argument("reference", metavar="REFERENCE", type=_path_value)
    p.add_argument("encoded", metavar="ENCODED", type=_path_value)
    p.add_argument("--metric", default="auto", choices=("auto", "vmaf", "ssim", "psnr"))
    p.add_argument("--json", action="store_true")
    p.add_argument("--quiet", action="store_true")
    p.set_defaults(func=cmd_compare)

    # ------------------------------------------------------------------- bench
    p = add("bench", help="benchmark presets on a short sample")
    p.add_argument("input", metavar="INPUT", type=_path_value)
    p.add_argument("--presets", nargs="+", default=["preview", "web", "archive"])
    p.add_argument("--seconds", type=float, default=3.0)
    p.add_argument("--resolution", type=_nonempty_value)
    p.add_argument("-q", "--quality", default="balanced", choices=preset_mod.QUALITY_CHOICES)
    p.add_argument("--tonemap", action="store_true",
                   help="convert an HDR source to SDR for each preset")
    p.add_argument("--json", action="store_true")
    p.add_argument("--quiet", action="store_true")
    p.set_defaults(func=cmd_bench)

    # ------------------------------------------------------------------ doctor
    p = add("doctor", help="check the engine and its capabilities")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_doctor)

    # ----------------------------------------------------------------- presets
    p = add("presets", help="list conversion recipes")
    p.add_argument("name", nargs="?", type=_nonempty_value)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_presets)

    # ------------------------------------------------------------------ config
    p = add("config", help="show or change persistent defaults")
    p.add_argument("action", nargs="?", default="show", choices=("show", "path", "init", "get", "set"))
    p.add_argument("key", nargs="?", type=_nonempty_value)
    p.add_argument("value", nargs="?")
    p.add_argument("--json", action="store_true", help="print a machine-readable document")
    p.set_defaults(func=cmd_config)

    # ------------------------------------------------------------------ studio
    p = add("studio", help="open the local drag-and-drop Kestrel Studio")
    p.add_argument("--port", type=int, default=int(conf.get("studio_port", 8765)))
    p.add_argument("--host", type=_host_value, default=conf.get("studio_host", "127.0.0.1"))
    p.add_argument("--dir", type=_path_value,
                   default=conf.get("studio_dir") or str(Path.cwd() / "kestrel-output"))
    p.add_argument("--no-open", action="store_true", help="do not open a browser")
    p.set_defaults(func=cmd_studio)

    # -------------------------------------------------------------- completion
    p = add("completion", help="print a shell completion script")
    p.add_argument("shell", choices=("bash", "zsh", "fish"))
    p.set_defaults(func=cmd_completion)

    # ------------------------------------------------------------------- engine
    p = add("engine", help="run the media engine directly",
            description="Run the bundled media engine directly, passing every argument through.",
            epilog="Example: kestrel engine -hide_banner -encoders. Use `--` before "
                   "arguments that should reach the engine instead of Kestrel.")
    p.add_argument("args", nargs=argparse.REMAINDER)
    p.set_defaults(func=cmd_engine)

    # ------------------------------------------------------------------ version
    p = add("version", help="show version details")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_version)

    # ------------------------------------------------------------------ explain
    p = add("explain", help="explain an FFmpeg command in plain English")
    p.add_argument("--json", action="store_true")
    p.add_argument("args", nargs=argparse.REMAINDER)
    p.set_defaults(func=cmd_explain)
    return parser


# --------------------------------------------------------------------------
# handlers
# --------------------------------------------------------------------------
def cmd_convert(args) -> int:
    config = _config()
    output = expand_user(args.output) if args.output else None
    outdir = expand_user(args.outdir) if args.outdir else None
    if not output and not outdir and config.get("output_dir"):
        outdir = expand_user(config["output_dir"])
    opts = ConvertOptions(
        inputs=[expand_user(p) for p in args.inputs],
        output=output, output_is_dir=_is_output_dir(args.output),
        outdir=outdir, preset=args.preset, quality=args.quality,
        codec=args.codec, crf=args.crf, resolution=args.resolution, fps=args.fps,
        audio_codec=args.audio_codec, audio_bitrate=args.audio_bitrate, no_audio=args.no_audio,
        start=args.start, end=args.end, duration=args.duration,
        target_size=args.target_size, target_bitrate=args.target_bitrate,
        at=args.at, force=args.force, dry_run=args.dry_run, json=args.json,
        quiet=args.quiet, verbose=getattr(args, "verbose", False), hw=args.hw,
        loudnorm=args.loudnorm or args.loudnorm_target is not None,
        loudnorm_target=args.loudnorm_target if args.loudnorm_target is not None else -16.0,
        burn_subtitles=args.burn_subtitles, subtitle_file=args.subtitle_file,
        subtitle_track=args.subtitle_track,
        tonemap=args.tonemap, rotate=args.rotate, flip=args.flip, speed=args.speed,
        metadata=args.metadata, strip_metadata=args.strip_metadata,
        faststart=args.faststart, two_pass=args.two_pass, progress=args.progress,
        explain=args.explain, log_file=expand_user(args.log) if args.log else None,
    )
    return run_convert(_engine(args), opts, _palette(args))


def cmd_probe(args) -> int:
    return probe_paths(_engine(args), _probe_inputs(args.inputs),
                       as_json=args.json, summary=args.summary)


def cmd_trim(args) -> int:
    return trim(_engine(args), TrimOptions(
        inputs=_expand_inputs(args.inputs),
        output=expand_user(args.output) if args.output else None,
        output_is_dir=_is_output_dir(args.output),
        start=args.start, end=args.end, duration=args.duration, copy=not args.reencode,
        preset=args.preset, quality=args.quality, tonemap=args.tonemap,
        force=args.force, dry_run=args.dry_run,
        json=args.json, quiet=args.quiet, progress=args.progress,
    ), _palette(args))


def cmd_split(args) -> int:
    return split(_engine(args), SplitOptions(
        input=expand_user(args.input),
        outdir=expand_user(args.outdir),
        every=args.every, parts=args.parts, reencode=args.reencode,
        preset=args.preset, quality=args.quality, tonemap=args.tonemap,
        force=args.force,
        dry_run=args.dry_run, json=args.json, quiet=args.quiet,
        progress=args.progress,
    ), _palette(args))


def cmd_gif(args) -> int:
    return gif(_engine(args), GifOptions(
        input=expand_user(args.input),
        output=expand_user(args.output) if args.output else None,
        output_is_dir=_is_output_dir(args.output),
        start=args.start, end=args.end, duration=args.duration, fps=args.fps,
        width=args.width, colors=args.colors, loop=args.loop,
        tonemap=args.tonemap, force=args.force,
        dry_run=args.dry_run, json=args.json, quiet=args.quiet, progress=args.progress,
    ), _palette(args))


def cmd_thumb(args) -> int:
    return thumb(_engine(args), ThumbOptions(
        input=expand_user(args.input),
        output=expand_user(args.output) if args.output else None,
        output_is_dir=_is_output_dir(args.output),
        at=args.at, grid=args.grid, every=args.every, width=args.width,
        smart=args.smart, tonemap=args.tonemap, force=args.force,
        dry_run=args.dry_run, json=args.json, quiet=args.quiet,
        progress=args.progress,
    ), _palette(args))


def cmd_audio(args) -> int:
    return audio(_engine(args), AudioOptions(
        inputs=_expand_inputs(args.inputs),
        output=expand_user(args.output) if args.output else None,
        output_is_dir=_is_output_dir(args.output),
        codec=args.codec, bitrate=args.bitrate,
        target_size=args.target_size, target_bitrate=args.target_bitrate,
        normalize=args.normalize or args.target_lufs is not None,
        target_lufs=args.target_lufs if args.target_lufs is not None else -16.0,
        channels=args.channels, sample_rate=args.sample_rate, track=args.track,
        start=args.start, end=args.end, duration=args.duration, force=args.force,
        dry_run=args.dry_run, json=args.json, quiet=args.quiet, progress=args.progress,
    ), _palette(args))


def cmd_concat(args) -> int:
    return concat(_engine(args), ConcatOptions(
        inputs=[expand_user(p) for p in args.inputs],
        output=expand_user(args.output) if args.output else None,
        output_is_dir=_is_output_dir(args.output),
        reencode=args.reencode, strip_metadata=args.strip_metadata,
        preset=args.preset, quality=args.quality,
        force=args.force, dry_run=args.dry_run, json=args.json, quiet=args.quiet,
        progress=args.progress,
    ), _palette(args))


def cmd_batch(args) -> int:
    outdir = expand_user(args.outdir)
    inputs = _expand_inputs(args.inputs, expand_dirs=True,
                            recursive=args.recursive)
    base = None
    if args.recursive:
        out_resolved = safe_resolve(outdir)
        roots = [expand_user(pattern) for pattern in args.inputs]
        roots = [root for root in roots if root.is_dir()]
        for root in roots:
            if safe_resolve(root) == out_resolved:
                raise KestrelError(
                    "the output folder is the same as the scanned folder",
                    "choose a separate output folder so new encodes are not "
                    "scanned again")
        # A recursive scan reaches its own output folder on the next run.
        # Skip that tree the way watch does, so earlier results are never
        # queued as new sources (or mistaken for inputs in the overwrite
        # check).
        inputs = [path for path in inputs
                  if out_resolved not in safe_resolve(path).parents]
        if len(roots) == 1:
            base = roots[0]
        elif roots:
            try:
                base = Path(os.path.commonpath(
                    [os.path.abspath(str(root)) for root in roots]))
            except ValueError:
                # Different drives or an otherwise unjoinable set: fall back
                # to the common parent of the files that were found.
                base = None
    return batch(_engine(args), BatchOptions(
        inputs=inputs, outdir=outdir, base=base,
        preset=args.preset, quality=args.quality, target_size=args.target_size,
        target_bitrate=args.target_bitrate, tonemap=args.tonemap,
        workers=args.workers,
        resume=args.resume, force=args.force, dry_run=args.dry_run,
        json=args.json, quiet=args.quiet,
    ), _palette(args))


def cmd_watch(args) -> int:
    return watch_media(_engine(args), WatchOptions(
        input_dir=expand_user(args.input_dir), outdir=expand_user(args.outdir),
        preset=args.preset, quality=args.quality, target_size=args.target_size,
        target_bitrate=args.target_bitrate, tonemap=args.tonemap,
        interval=args.interval, settle=args.settle, once=args.once,
        recursive=args.recursive, force=args.force, dry_run=args.dry_run,
        json=args.json, quiet=args.quiet,
    ), _palette(args))


def cmd_recipe(args) -> int:
    variables: dict[str, str] = {}
    for item in args.var:
        if "=" not in item:
            raise KestrelError(
                f"--var expects KEY=VALUE, got {item!r}",
                "use --var NAME=VALUE, such as --var name=demo")
        key, _, value = item.partition("=")
        validate_variable_name(key, "--var name")
        variables[key] = value
    return run_recipe(_engine(args), expand_user(args.recipe), variables, _palette(args),
                      dry_run=args.dry_run, keep_work=args.keep_work, quiet=args.quiet,
                      as_json=args.json)


def cmd_compare(args) -> int:
    return compare(_engine(args), CompareOptions(
        reference=expand_user(args.reference), encoded=expand_user(args.encoded),
        metric=args.metric, json=args.json, quiet=args.quiet,
    ), _palette(args))


def cmd_bench(args) -> int:
    return bench(_engine(args), BenchOptions(
        input=expand_user(args.input), presets=args.presets, seconds=args.seconds,
        resolution=args.resolution, quality=args.quality, tonemap=args.tonemap,
        json=args.json, quiet=args.quiet,
    ), _palette(args))


def cmd_doctor(args) -> int:
    engine = _engine(args)
    info = engine.capabilities()
    if args.json:
        print(json.dumps(info, indent=2))
        return 0 if info.get("usable", True) else 1
    print(engine.describe(info))
    missing = [name for group in ("encoders", "filters") for name, ok in info[group].items() if not ok]
    print()
    if not info.get("usable", True):
        reasons = []
        if info.get("version") == "unknown engine":
            reasons.append("the engine did not report a version")
        if not any(info["encoders"].values()):
            reasons.append("the engine reported no supported encoders")
        if not info.get("probe_usable", True):
            reasons.append("the probe did not report a version")
        detail = "; ".join(reasons) or "a required component is missing"
        print(_palette(args).red(f"  ✗ this installation is not usable: {detail}."))
        print(_palette(args).dim("    reinstall Kestrel, or point KESTREL_ENGINE and KESTREL_PROBE at working binaries."))
        return 1
    if missing:
        print(_palette(args).amber(f"  {len(missing)} optional feature(s) missing; presets that need them fail cleanly."))
    else:
        print(_palette(args).green("  ✓ everything Kestrel's presets use is available."))
    return 0


def cmd_presets(args) -> int:
    palette = _palette(args)
    if args.name:
        preset = preset_mod.get_checked(args.name)
        if args.json:
            print(json.dumps({**preset.public(), "crf": preset.crf, "extra": list(preset.extra)}, indent=2))
            return 0
        print(f"{palette.amber(preset.name)}  {preset.summary}")
        print(f"  container  {preset.container}")
        if preset.video_codec:
            print(f"  video      {preset.video_codec}")
        if preset.crf:
            print("  quality    " + " · ".join(f"{key} CRF {value}" for key, value in preset.crf.items()))
        if preset.audio_codec:
            print(f"  audio      {preset.audio_codec}" + (f" @ {preset.audio_bitrate}" if preset.audio_bitrate else ""))
        if preset.max_width:
            print(f"  cap        {preset.max_width}x{preset.max_height}")
        return 0
    if args.json:
        print(json.dumps({name: preset.public() for name, preset in preset_mod.PRESETS.items()}, indent=2))
        return 0
    print(palette.bold("Kestrel presets"))
    for category, items in preset_mod.grouped().items():
        print(f"\n  {palette.amber(category.upper())}")
        for preset in items:
            print(f"    {palette.cyan(preset.name.ljust(12))} {preset.summary}")
    print()
    print(palette.dim("  quality: high / balanced / small    cap: --resolution 1080p    target: --target-size 25M"))
    return 0


def cmd_config(args) -> int:
    palette = _palette(args)
    as_json = bool(getattr(args, "json", False))
    # The parser accepts an optional KEY and VALUE for every action so that
    # `config set KEY VALUE` works. Refuse the combinations that would make
    # the extra word a silent no-op.
    if args.action in ("show", "path", "init") and (
            args.key is not None or args.value is not None):
        raise KestrelError(
            f"config {args.action} takes no KEY or VALUE",
            "use `config get KEY` to inspect one value or `config set KEY VALUE` to change one")
    if args.action == "get" and args.value is not None:
        raise KestrelError(
            "config get takes one KEY",
            "quote a key without spaces; use `config set KEY VALUE` to change a setting")
    if args.action == "path":
        path = config_mod.config_path()
        print(json.dumps({"path": str(path)}, indent=2) if as_json else path)
        return 0
    if args.action == "init":
        try:
            path = config_mod.save(config_mod.load())
        except (OSError, ValueError) as exc:
            raise KestrelError(str(exc),
                              "check permissions or point KESTREL_CONFIG at a writable file") from None
        if as_json:
            print(json.dumps({"path": str(path), "created": True}, indent=2))
        else:
            print(f"wrote {path}")
        return 0
    if args.action == "get":
        values = _config()
        if args.key:
            text = args.key.strip()
            key = config_mod.ALIASES.get(text, text)
            if key not in values:
                raise KestrelError(
                    f"unknown config key {key!r}",
                    "run `kestrel config get` to list every key")
            if as_json:
                print(json.dumps({"key": key, "value": values[key]}, indent=2))
            else:
                print(values[key])
        elif as_json:
            print(json.dumps({"config": values}, indent=2))
        else:
            for key, value in values.items():
                print(f"{key} = {value}")
        return 0
    if args.action == "set":
        if not args.key or args.value is None:
            raise KestrelError("config set needs KEY VALUE", "example: kestrel config set preset web")
        key = args.key.strip()
        # Validate before writing so a bad value gets a value hint. A later
        # ValueError from set_value is then a filesystem failure, not a bad
        # setting; it must not be described with that setting's hint.
        try:
            config_mod.validate_value(key, args.value)
        except KeyError as exc:
            message = exc.args[0] if exc.args else str(exc)
            raise KestrelError(
                message, "run `kestrel config get` to list every key") from None
        except ValueError as exc:
            canonical = config_mod.ALIASES.get(key, key)
            raise KestrelError(
                str(exc),
                _CONFIG_HINTS.get(
                    canonical,
                    "fix the value, or run `kestrel config get` to see the current settings"),
            ) from None
        try:
            path = config_mod.set_value(key, args.value)
        except KeyError as exc:
            message = exc.args[0] if exc.args else str(exc)
            raise KestrelError(
                message, "run `kestrel config get` to list every key") from None
        except ValueError as exc:
            raise KestrelError(
                str(exc),
                "choose a writable config path with KESTREL_CONFIG, or check "
                "the folder permissions",
            ) from None
        if as_json:
            values = _config()
            key = config_mod.ALIASES.get(key, key)
            print(json.dumps({"path": str(path), "key": key,
                              "value": values.get(key), "config": values}, indent=2))
        else:
            print(f"updated {path}")
        return 0
    path = config_mod.config_path()
    values = _config()
    if as_json:
        print(json.dumps({"path": str(path), "config": values}, indent=2))
        return 0
    print(palette.amber("Kestrel configuration") + f"  {path}")
    for key, value in values.items():
        print(f"  {key.ljust(14)} {value}")
    return 0


def cmd_studio(args) -> int:
    from .studio import serve
    return serve(host=args.host, port=args.port, directory=expand_user(args.dir),
                 open_browser=not args.no_open, engine=_engine(args))


def cmd_completion(args) -> int:
    from .completion import get
    print(get(args.shell), end="")
    return 0


def cmd_engine(args) -> int:
    engine = _engine(args)
    tokens = list(args.args)
    if tokens and tokens[0] == "--":
        tokens = tokens[1:]
    if not tokens:
        raise KestrelError("no engine arguments",
                          "try: kestrel engine -- -version")
    command = [str(engine.path), *tokens]
    try:
        return subprocess.call(command, env=engine.subprocess_env())
    except KeyboardInterrupt:
        return 130
    except OSError as exc:
        raise KestrelError(
            f"could not start the engine: {exc.strerror or exc}",
            "check --engine or KESTREL_ENGINE points to a working executable") from None


def cmd_version(args) -> int:
    palette = _palette(args)
    try:
        engine = _engine(args)
        version = engine.version()
        engine_info = {"version": version, "path": str(engine.path),
                       "branded": engine.is_branded(),
                       "usable": version != "unknown engine"}
    except KestrelError:
        engine_info = None
    if args.json:
        print(json.dumps({"name": BRAND, "version": __version__, "tagline": TAGLINE,
                          "engine": engine_info}, indent=2))
        return 0
    print(f"{palette.amber(BRAND)} {__version__}")
    print(palette.dim(TAGLINE))
    if engine_info:
        print()
        print(f"engine  {engine_info['version']}")
        print(f"path    {engine_info['path']}")
        if not engine_info["usable"]:
            print(palette.yellow("status  unusable (the engine did not report a version)"))
            print(palette.dim("        run `kestrel doctor` for details"))
    else:
        print()
        print(palette.yellow("engine  not found — set KESTREL_ENGINE or install the bundled build"))
    return 0


def cmd_explain(args) -> int:
    tokens = [token for token in args.args if token != "--json"]
    if tokens and tokens[0] == "--":
        tokens = tokens[1:]
    if not tokens:
        raise KestrelError("nothing to explain",
                          "try: kestrel explain -- -i in.mp4 -c:v libx264 out.mp4")
    # The engine's help marks which options consume a value, so a muxer
    # option such as `-avoid_negative_ts make_zero` cannot make `make_zero`
    # look like an output file. Explaining text never needs an engine: the
    # static list still covers the common flags when none is installed.
    value_flags: frozenset[str] = frozenset()
    try:
        value_flags = frozenset(_engine(args).option_value_names())
    except KestrelError:
        pass
    return run_explain(tokens, args.json, _palette(args), value_flags)


def banner(palette: Palette) -> str:
    art = [
        "        ▄▄▄▄▄▄▄▄▄▄▄▄        ",
        "     ▄██████████████████▄     ",
        "   ▄██████▀▀▀▀▀▀▀▀▀██████▄   ",
        "  ██████▀   ▄▄▄▄▄▄   ▀██████  ",
        " ██████    ████████    ██████ ",
        " ██████▄   ▀██████▀   ▄██████ ",
        "  ███████▄▄   ▀▀   ▄▄███████  ",
        "   ▀██████████▄▄██████████▀   ",
        "     ▀██████████████████▀     ",
        "        ▀▀▀▀▀▀▀▀▀▀▀▀        ",
    ]
    width = 50
    lines = [palette.amber(line.center(width)) for line in art]
    lines += ["", palette.bold(BRAND.upper().center(width)),
              palette.dim(TAGLINE.center(width)), palette.dim(f"v{__version__}".center(width))]
    return "\n".join(lines)


def _interrupt_on_sigterm(signum, frame) -> None:
    # Treat a polite termination request like Ctrl-C so temporary outputs and
    # engine processes are cleaned up instead of being left behind.
    raise KeyboardInterrupt


def main(argv: list[str] | None = None) -> int:
    _prepare_standard_streams()
    if hasattr(signal, "SIGTERM"):
        try:
            signal.signal(signal.SIGTERM, _interrupt_on_sigterm)
        except (OSError, ValueError):  # not the main thread, or unsupported
            pass
    argv = list(sys.argv[1:] if argv is None else argv)
    known = {"convert", "compress", "probe", "trim", "gif", "thumb", "audio", "concat",
             "batch", "watch", "recipe", "compare", "bench", "doctor", "presets",
             "config", "studio", "completion", "engine", "version", "explain"}
    if argv and not argv[0].startswith("-") and argv[0] not in known:
        try:
            implicit_input = expand_user(argv[0]).exists()
        except KestrelError as exc:
            print(f"kestrel: error: {exc.message}", file=sys.stderr)
            if exc.hint:
                print(f"  hint: {exc.hint}", file=sys.stderr)
            return exc.code
        if implicit_input:
            argv = ["convert", *argv]
    if argv and argv[0] == "explain":
        # `explain` takes a whole FFmpeg command, including option-like tokens.
        # Pull Kestrel's own flags out wherever they appear and protect the
        # command with `--` so `kestrel explain -i in.mp4 ...` works like the
        # documented form.
        rest = list(argv[1:])
        flags = []
        for name in ("--json", "--no-color", "--verbose"):
            if name in rest:
                flags.append(name)
                rest = [token for token in rest if token != name]
        if rest and rest[0] not in ("--", "-h", "--help") and rest[0].startswith("-"):
            rest.insert(0, "--")
        argv = ["explain"] + flags + rest
    if argv and argv[0] == "engine":
        # Engine arguments belong to the engine, not to Kestrel's parser.
        # `kestrel engine --help` still asks Kestrel for help; everything else
        # (including a leading -version) is passed straight through.
        rest = argv[1:]
        if rest and rest[0] not in ("--", "-h", "--help"):
            argv = ["engine", "--", *rest]
    parser = build_parser()
    args = parser.parse_args(argv)
    palette = _palette(args)

    if args.version:
        print(f"{BRAND} {__version__}")
        return 0
    if not getattr(args, "command", None):
        print(banner(palette))
        print()
        print("  " + palette.dim("A faster, safer, more explanatory media toolkit."))
        print()
        print("  " + palette.bold("Quick start"))
        print("    kestrel convert clip.mov clip.mp4 --preset web")
        print("    kestrel compress clip.mov --target-size 25M")
        print("    kestrel probe clip.mp4")
        print("    kestrel gif clip.mp4 --start 2 --duration 5")
        print("    kestrel studio")
        print()
        print("  " + palette.dim("kestrel --help · kestrel presets · kestrel doctor"))
        return 0

    try:
        return args.func(args)
    except KestrelError as exc:
        print(exc.render(palette), file=sys.stderr)
        if getattr(args, "verbose", False) and exc.log:
            print(palette.dim(exc.log), file=sys.stderr)
        return exc.code
    except ValueError as exc:
        print(f"{palette.red('kestrel: error:')} {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\n  interrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
