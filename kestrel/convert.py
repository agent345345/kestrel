"""The `kestrel convert` engine: intent in, sensible command out."""

from __future__ import annotations

import json
import math
import os
import re
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass, field, replace
from pathlib import Path

from . import BRAND, presets as preset_mod
from .engine import Engine, KestrelError, ensure_dir
from .presets import Preset
from .probe import summarize
from .progress import Reporter
from .subtitles import (
    BITMAP_SUBTITLE_CODECS,
    BURNABLE_SUBTITLE_CODECS,
    TEXT_SUBTITLE_CODECS,
    subtitle_copy_args,
)
from .util import (
    ATTACHMENT_CONTAINERS,
    CHAPTER_CONTAINERS,
    COVER_ART_CONTAINERS,
    MAX_STILL_GIF_FRAMES,
    MAX_VIDEO_BITRATE_KBPS,
    Palette,
    default_output,
    ensure_even,
    expand_user,
    has_real_video,
    human_bytes,
    is_still_image,
    parse_size,
    parse_time,
    safe_resolve,
    shell_join,
    temp_output,
)


@dataclass
class Plan:
    commands: list[list[str]]
    weights: list[float]
    output: Path
    duration_us: int
    headline: str
    details: list[tuple[str, str]] = field(default_factory=list)
    target_bytes: int | None = None
    cleanup: list[Path] = field(default_factory=list)
    preset_name: str = ""
    warnings: list[str] = field(default_factory=list)
    # Tracks the finished file must contain. A decode that quietly yields no
    # frames for one stream used to leave a successful file missing its video
    # or sound; _execute checks these before publishing the output.
    expect_video: bool = False
    expect_audio: bool = False


@dataclass
class ConvertOptions:
    inputs: list[Path]
    output: Path | None = None
    output_is_dir: bool = False
    # Callers such as batch, watch and recipes compute a precise output path.
    # If something already exists there (especially a directory or a symlink
    # to one), refuse it rather than treating it as a destination folder and
    # silently writing somewhere else.
    output_is_exact: bool = False
    outdir: Path | None = None
    preset: str = "auto"
    quality: str = "balanced"
    codec: str | None = None
    crf: int | None = None
    resolution: str | None = None
    fps: float | None = None
    audio_codec: str | None = None
    audio_bitrate: str | None = None
    no_audio: bool = False
    start: str | None = None
    end: str | None = None
    duration: str | None = None
    target_size: str | None = None
    target_bitrate: str | None = None
    at: str | None = None
    force: bool = False
    dry_run: bool = False
    json: bool = False
    quiet: bool = False
    verbose: bool = False
    hw: str = "none"
    loudnorm: bool = False
    loudnorm_target: float = -16.0
    burn_subtitles: bool = False
    subtitle_file: str | None = None
    subtitle_track: int | None = None
    tonemap: bool = False
    rotate: int | None = None
    flip: str | None = None
    speed: float | None = None
    metadata: list[str] = field(default_factory=list)
    strip_metadata: bool = False
    faststart: bool | None = None
    two_pass: bool = False
    progress: str = "auto"
    explain: bool = False
    log_file: Path | None = None


def _resolve_dims(width: int, height: int, cap_w: int | None, cap_h: int | None) -> tuple[int, int] | None:
    if not width or not height or not cap_w or not cap_h:
        return None
    ratio = min(cap_w / width, cap_h / height, 1.0)
    if ratio >= 1.0:
        return None
    if cap_w / width <= cap_h / height:
        target_w = ensure_even(max(2, round(width * ratio)))
        return target_w, -2
    target_h = ensure_even(max(2, round(height * ratio)))
    return -2, target_h


def _resolution_override(value: str) -> tuple[int, int] | None:
    if not isinstance(value, str):
        raise KestrelError("resolution must be text such as 1080p or 1280x720",
                          "pass a name or pixel size as a string")
    text = value.lower().strip().replace("×", "x")
    if not text:
        raise KestrelError("resolution needs a value, such as 1080p",
                          "give a name such as 720p, or pixels such as 1280x720")
    names = {"480p": (854, 480), "720p": (1280, 720), "1080p": (1920, 1080),
             "1440p": (2560, 1440), "4k": (3840, 2160), "2160p": (3840, 2160)}
    if text in names:
        return names[text]
    if "x" in text:
        try:
            w, h = (int(part) for part in text.split("x", 1))
        except ValueError:
            pass
        else:
            if w > 0 and h > 0:
                if w < 16 or h < 16 or w > 16384 or h > 16384:
                    raise KestrelError(
                        f"resolution {w}×{h} is outside the supported range",
                        "use dimensions between 16 and 16384 pixels, such as 1920x1080",
                    )
                return w, h
    raise KestrelError(f"cannot understand resolution {value!r}",
                      "try 1080p, 720p, 1280x720 or 4k")


def _time_arg(value: str | float | int, flag: str) -> float:
    """Parse a time option, refusing a blank value that would silently vanish."""
    if not str(value).strip():
        raise KestrelError(f"{flag} needs a time value",
                          "use 90, 1:30, 00:01:30 or 2m30s")
    try:
        return parse_time(value)
    except ValueError as exc:
        raise KestrelError(str(exc), f"check the value after {flag}") from None


def _time_window(opts: ConvertOptions) -> tuple[float, float | None, list[str]]:
    if opts.end is not None and opts.duration is not None:
        raise KestrelError("--end and --duration cannot be combined",
                          "use --end for a stop time, or --duration for a length")
    start = _time_arg(opts.start, "--start") if opts.start is not None else 0.0
    duration = _time_arg(opts.duration, "--duration") if opts.duration is not None else None
    end = _time_arg(opts.end, "--end") if opts.end is not None else None
    args: list[str] = []
    if start:
        args += ["-ss", f"{start:.6f}"]
    if duration is None and end is not None:
        duration = max(0.0, end - start)
    if duration is not None:
        if duration <= 0:
            raise KestrelError("the trim window is empty", "check --start/--end/--duration")
        # A sub-millisecond window has no useful frame. Worse, it used to
        # format as `-t 0.000000`; before -i FFmpeg reads that as "no limit",
        # so a tiny request could encode more than asked for, or produce a
        # zero-frame file. Refuse the window instead.
        if duration < 0.001:
            raise KestrelError(
                "the selected window is shorter than 1 millisecond",
                "use at least 0.001 seconds so the engine has a frame to keep")
        args += ["-t", f"{duration:.6f}"]
    return start, duration, args


# Containers whose demuxer has no seek index. An input-side -ss can land past
# the last decodable video packet (or rely on a byte estimate that overshoots
# on short clips), silently yielding a sound-only file even though the engine
# exits 0. These decode from the beginning and seek on the output side.
UNSEEKABLE_INPUTS = {"mpegts", "mpeg"}


def _seek_after_input(info: dict) -> bool:
    """True when a seek must be placed after -i instead of before it."""
    return str(info.get("format") or "").lower() in UNSEEKABLE_INPUTS


def _kept_seconds(duration_s: float, start: float, duration: float | None,
                  speed: float | None) -> float:
    """Seconds actually produced by a trim plus speed change."""
    # A trim cannot produce more than the source has left after the seek
    # point, even when --duration asks for longer than that.
    remaining = max(0.0, (duration_s or 0.0) - start)
    if duration is not None:
        kept = min(duration, remaining) if duration_s else duration
    else:
        kept = remaining
    return kept / (speed or 1.0)


def _parse_bitrate(value: str | None, fallback: float = 128.0) -> float:
    if not value:
        return fallback
    text = str(value).strip().lower()
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([kmg]?)", text)
    if not match:
        return fallback
    amount = float(match.group(1))
    unit = match.group(2)
    return amount * {"": 1.0, "k": 1.0, "m": 1000.0, "g": 1000_000.0}[unit]


def _valid_bitrate(value: str) -> bool:
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([kmg]?)", str(value).strip().lower())
    return bool(match) and float(match.group(1)) > 0


def _valid_lufs(value) -> bool:
    try:
        return -70.0 <= float(value) <= -5.0
    except (TypeError, ValueError):
        return False


def _metadata_tag(item: str) -> str:
    """Return a metadata assignment, refusing a missing or empty tag name."""
    key, sep, _value = item.partition("=")
    if not sep or not key.strip():
        raise KestrelError(
            f"metadata must be key=value with a non-empty key, got {item!r}",
            "use a tag such as title=My film; values may be empty")
    return item


def _output_for(input_path: Path, preset: Preset, opts: ConvertOptions) -> Path:
    suffix = preset.container
    if opts.output:
        out = expand_user(opts.output)
        if not opts.output_is_exact and (
                opts.output_is_dir or len(opts.inputs) > 1 or out.is_dir()):
            return out / default_output(input_path, suffix).name
        return out
    if opts.outdir:
        return expand_user(opts.outdir) / default_output(input_path, suffix).name
    return default_output(input_path, suffix)


def _tonemap_filter(video: dict) -> str:
    """HDR-to-SDR filter chain with explicit input colour metadata.

    zscale needs to know how to read the HDR transfer.  Files often carry the
    transfer but omit primaries or the matrix; spell out the HDR defaults so
    the chain works instead of failing with a raw "no path between
    colorspaces" error.
    """
    names = re.compile(r"[a-zA-Z0-9-]+")

    def colour(key: str, fallback: str) -> str:
        value = str(video.get(key) or "")
        return value if names.fullmatch(value) else fallback

    return (
        "zscale="
        f"tin={colour('color_transfer', 'smpte2084')}:"
        f"min={colour('color_space', 'bt2020nc')}:"
        f"pin={colour('color_primaries', 'bt2020')}:"
        "t=linear:npl=100,"
        "format=gbrpf32le,"
        "zscale=p=bt709,"
        "tonemap=tonemap=hable:desat=0,"
        "zscale=t=bt709:m=bt709:r=tv,"
        "format=yuv420p"
    )


def _check_fps_can_emit(fps: float, duration_us: int,
                        speed: float | None) -> None:
    """Refuse a frame rate that produces no frame for this window.

    The fps filter emits nothing when the window holds less than half an
    output frame interval. The encode then exits 0 but the muxer writes no
    video track, so the failure surfaces after all the work is done.
    """
    if not fps or not duration_us:
        return
    seconds = duration_us / 1_000_000 / (speed or 1.0)
    if seconds <= 0 or fps * seconds >= 0.5:
        return
    minimum = math.ceil((0.5 / seconds) * 1000) / 1000
    raise KestrelError(
        f"--fps {fps:g} is too low for a {seconds:g}s clip",
        f"at least {minimum:g} fps is needed to produce a video frame; "
        "raise --fps or keep more of the clip")


def _video_filter(dims: tuple[int, int] | None, fps: float | None, preset: Preset,
                  opts: ConvertOptions, video: dict,
                  start: float = 0.0) -> str | None:
    parts: list[str] = []
    if opts.tonemap and video.get("hdr") and not video.get("attached_pic"):
        parts.append(_tonemap_filter(video))
    if dims:
        w, h = dims
        if preset.aspect and w > 0 and h > 0:
            # Social/square presets promise exact dimensions.  Fill the frame
            # from the centre (crop) by default, or letterbox with fit="pad".
            if preset.fit == "pad":
                parts.append(f"scale={w}:{h}:force_original_aspect_ratio=decrease:flags=lanczos")
                parts.append(f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=black")
            else:
                parts.append(f"scale={w}:{h}:force_original_aspect_ratio=increase:flags=lanczos")
                parts.append(f"crop={w}:{h}")
        else:
            parts.append(f"scale={w}:{h}:flags=lanczos")
    if opts.rotate:
        if opts.rotate == 90:
            parts.append("transpose=1")
        elif opts.rotate == 180:
            parts.append("transpose=1,transpose=1")
        elif opts.rotate == 270:
            parts.append("transpose=2")
        else:
            raise KestrelError("--rotate must be 90, 180 or 270",
                              "rotate clockwise by 90, 180 or 270 degrees")
    if opts.flip == "h":
        parts.append("hflip")
    elif opts.flip == "v":
        parts.append("vflip")
    elif opts.flip:
        raise KestrelError("--flip must be h or v",
                          "use h to mirror horizontally or v to flip vertically")
    if opts.burn_subtitles:
        subtitle_source = opts.subtitle_file or str(opts.inputs[0])
        # Two parsers read this string: the filtergraph tokenizer first, then
        # the filter's own option parser. Inside the outer single quotes a
        # backslash is literal, so the option-layer escapes for ":", ",", "["
        # and "]" pass through unchanged. An apostrophe cannot stay inside
        # the quotes at all: close them, write the option-layer "\\'" escape
        # (the double backslash survives graph tokenising), then reopen.
        escaped = (subtitle_source.replace("\\", "\\\\")
                   .replace("'", "'\\\\\\''")
                   .replace(":", "\\:").replace(",", "\\,")
                   .replace("[", "\\[").replace("]", "\\]"))
        if opts.subtitle_file:
            selector = ""
        else:
            # The filter's si option is zero-based among subtitle streams.
            selector = f":si={(opts.subtitle_track or 1) - 1}"
        if start:
            # Input seeking rebases the picture to zero but the subtitles
            # filter still reads cue times from the source timeline, so a
            # cue at 5.6 s would never meet a two-second window starting at
            # 5 s. Move the picture forward for the filter, then back.
            parts.append(f"setpts=PTS+{start:g}/TB")
        # Name the option explicitly: with the implicit first-option form an
        # "=" in the path starts a new key and the filter reports "Option not
        # found" instead of reading the file.
        parts.append(f"subtitles=filename='{escaped}'{selector}")
        if start:
            parts.append(f"setpts=PTS-{start:g}/TB")
    if opts.speed and opts.speed != 1.0:
        # Burn first, then retime: the subtitles filter reads the source
        # timeline, so a cue at 0.6 s must be drawn before setpts turns it
        # into 0.3 s. Reversing the order leaves cues at their old times.
        parts.append(f"setpts=PTS/{opts.speed:g}")
    if fps:
        # --fps names the final output rate, which is independent of how
        # much --speed retimed the source. Keeping this after setpts means
        # --fps 24 --speed 2 delivers 24 fps rather than 48.
        parts.append(f"fps={fps:g}")
    if parts:
        return ",".join(parts)
    return None


def _atempo_chain(speed: float) -> list[str]:
    parts: list[str] = []
    remaining = speed
    while remaining > 2.0:
        parts.append("atempo=2.0")
        remaining /= 2.0
    while remaining < 0.5:
        parts.append("atempo=0.5")
        remaining /= 0.5
    if abs(remaining - 1.0) > 1e-6:
        parts.append(f"atempo={remaining:.6g}")
    return parts


def _audio_filter(opts: ConvertOptions) -> str | None:
    parts: list[str] = []
    if opts.loudnorm:
        parts.append(f"loudnorm=I={opts.loudnorm_target:g}:TP=-1.5:LRA=11")
    if opts.speed and opts.speed != 1.0:
        parts.extend(_atempo_chain(opts.speed))
    return ",".join(parts) if parts else None


def _require_encoder(engine: Engine, name: str, kind: str) -> None:
    """Refuse a missing, mistyped or stream-copy encoder cleanly."""
    label = "video" if kind == "V" else "audio"
    article = "a" if kind == "V" else "an"
    example = ("libx264, libx265 or libvpx-vp9" if kind == "V"
               else "aac, libopus or libmp3lame")
    lowered = name.strip().lower()
    if lowered == "copy":
        raise KestrelError(
            f"convert cannot stream-copy the {label}; it always re-encodes it",
            "use `kestrel trim` for a lossless cut, or name an encoder such as "
            + ("libx264" if kind == "V" else "aac"))
    if lowered in ("none", "null"):
        raise KestrelError(
            f"`none` is not a {label} encoder name",
            f"drop the flag to keep the preset encoder, or name one such as "
            f"{example}")
    if not engine.has_encoder(name):
        suggestion = engine.encoder_suggestion(name, kind)
        hint = (f"try `{suggestion}`, or run `kestrel doctor` to list available "
                "encoders" if suggestion
                else f"choose {article} {label} encoder such as {example}, or "
                "run `kestrel doctor`")
        raise KestrelError(f"this engine has no {name} {label} encoder", hint)
    if kind not in engine.encoder_types(name):
        other = "audio" if kind == "V" else "video"
        other_article = "an" if other == "audio" else "a"
        raise KestrelError(
            f"{name} is {other_article} {other} encoder, not {article} {label} encoder",
            f"choose {article} {label} encoder such as {example}")


def _hardware_args(codec: str, crf: int) -> list[str]:
    if codec.endswith("_nvenc"):
        return ["-preset", "p5", "-rc", "vbr", "-cq", str(crf), "-b:v", "0"]
    if codec.endswith("_qsv"):
        return ["-global_quality", str(crf), "-b:v", "0"]
    if codec.endswith("_videotoolbox"):
        return ["-q:v", str(crf)]
    return []


def _is_hardware_encoder(codec: str) -> bool:
    """True for encoder names that already run on a GPU or media engine."""
    return codec.endswith(("_nvenc", "_qsv", "_videotoolbox", "_vaapi",
                           "_amf", "_v4l2m2m", "_mediacodec"))


def _choose_encoder(engine: Engine, preset: Preset, opts: ConvertOptions,
                    details: list[tuple[str, str]],
                    warnings: list[str] | None = None) -> tuple[str, list[str], int | None]:
    codec = opts.codec or preset.video_codec or "libx264"
    crf = opts.crf if opts.crf is not None else preset_mod.crf_for(preset, opts.quality)
    extra: list[str] = []
    if opts.hw and opts.hw != "none":
        hardware = engine.hardware_encoder(codec, opts.hw)
        if hardware:
            details.append(("acceleration", f"{hardware} (hardware)"))
            if crf is not None:
                extra += _hardware_args(hardware, crf)
            codec = hardware
        else:
            details.append(("acceleration", f"unavailable for {codec}; using software"))
            # An explicit backend is a request, not a hint. `auto` may fall
            # back quietly, but choosing NVENC/QSV/VideoToolbox and silently
            # getting a software encode would hide why the run is slow.
            if (warnings is not None and opts.hw not in ("auto", "none")
                    and not _is_hardware_encoder(codec)):
                warnings.append(
                    f"--hw {opts.hw} was requested, but this engine has no "
                    f"matching {opts.hw} encoder for {codec}; encoding with "
                    "software instead")
    return codec, extra, crf


def resolve_auto(engine: Engine, input_path: Path, opts: ConvertOptions,
                 probe_info: dict | None = None) -> Preset:
    """Choose a preset from the output extension and the shape of the input."""
    suffix = (opts.output.suffix if opts.output else "").lower()
    by_suffix = {
        ".webm": "vp9", ".mkv": "archive", ".mov": "web", ".gif": "gif",
        ".mp3": "podcast", ".wav": "audio", ".flac": "audio", ".ogg": "audio",
        ".opus": "audio", ".m4a": "podcast", ".aac": "audio",
        ".mka": "audio",
        ".jpg": "thumbnail", ".jpeg": "thumbnail", ".png": "thumbnail",
        ".webp": "thumbnail",
    }
    info = probe_info if probe_info is not None else summarize(engine, input_path)
    has_video = has_real_video(info)
    if (has_video and info["video"].get("hdr") and not opts.tonemap
            and suffix in ("", ".mkv", ".mp4", ".m4v", ".mov", ".ts", ".m2ts")):
        # Keep HDR unless the user asked for SDR.  Other suffixes fall through
        # to a suffix-specific preset, where build_plan can explain that an
        # SDR delivery needs an explicit --tonemap.
        return preset_mod.get("hdr")
    if suffix in by_suffix:
        preset = preset_mod.get(by_suffix[suffix])
        # A container can carry audio alone.  `song.wav -o song.webm` should
        # make an Opus WebM, not fail because the chosen video recipe expects
        # a picture.
        if preset.kind == "av" and not has_video:
            return preset_mod.get("audio")
        return preset
    if not has_video:
        return preset_mod.get("audio")
    # Generated names have no suffix to steer the choice.  A photo should stay
    # a photo instead of becoming a one-frame video; an explicit video
    # extension still asks for a video.
    if not suffix and is_still_image(info):
        return preset_mod.get("thumbnail")
    video = info["video"]
    width, height = video.get("width") or 0, video.get("height") or 0
    if width and height:
        ratio = width / height
        if ratio < 0.85:
            return preset_mod.get("social")
        if 0.95 <= ratio <= 1.05:
            return preset_mod.get("square")
    return preset_mod.get("web")


def build_plan(engine: Engine, input_path: Path, preset: Preset, opts: ConvertOptions,
               probe_info: dict | None = None) -> Plan:
    if opts.subtitle_file:
        if not isinstance(opts.subtitle_file, str):
            raise KestrelError("subtitle_file must be a path string",
                              "pass an .srt, .ass or .vtt file")
        subtitle_path = expand_user(opts.subtitle_file)
        if not subtitle_path.exists():
            raise KestrelError(f"subtitle file not found: {subtitle_path}",
                              "check the path, or drop --burn-subtitles")
        if not subtitle_path.is_file():
            raise KestrelError(f"not a subtitle file: {subtitle_path}",
                              "pass an .srt, .ass or .vtt file")
        try:
            subtitle_info = summarize(engine, subtitle_path)
        except KestrelError as exc:
            raise KestrelError(
                f"cannot burn {subtitle_path.name}: {exc.message}",
                "pass a text .srt, .ass/.ssa or .vtt file") from None
        subtitle_tracks = [
            track for track in (subtitle_info.get("subtitle_tracks") or [])
            if isinstance(track, dict)
        ]
        if not subtitle_tracks:
            raise KestrelError(
                f"{subtitle_path.name} has no subtitle stream to burn",
                "pass a text .srt, .ass/.ssa or .vtt file")
        subtitle_codec = str(subtitle_tracks[0].get("codec") or "?")
        if subtitle_codec not in BURNABLE_SUBTITLE_CODECS:
            if subtitle_codec in BITMAP_SUBTITLE_CODECS:
                description = (f"bitmap subtitles ({subtitle_codec})")
            elif subtitle_codec == "?":
                description = "subtitles whose codec cannot be read"
            else:
                description = (f"{subtitle_codec} subtitles, a text format "
                               "libass cannot draw")
            raise KestrelError(
                f"{subtitle_path.name} has {description}, which the burn "
                "filter cannot use",
                "pass a text .srt, .ass/.ssa or .vtt file")
        opts = replace(opts, burn_subtitles=True, subtitle_file=str(subtitle_path))
    if opts.quality not in preset_mod.QUALITY_CHOICES:
        raise KestrelError(f"unknown quality {opts.quality!r}",
                          "choose high, balanced or small")
    if opts.hw not in ("auto", "none", "nvenc", "qsv", "videotoolbox"):
        raise KestrelError(f"unknown hardware preference {opts.hw!r}",
                          "choose auto, none, nvenc, qsv or videotoolbox")
    if opts.codec is not None and (not isinstance(opts.codec, str) or not opts.codec.strip()):
        raise KestrelError(f"cannot understand codec {opts.codec!r}",
                          "use an encoder name such as libx264 or libvpx-vp9")
    if opts.audio_codec is not None and (not isinstance(opts.audio_codec, str)
                                         or not opts.audio_codec.strip()):
        raise KestrelError(f"cannot understand audio codec {opts.audio_codec!r}",
                          "use an encoder name such as aac or libopus")
    if opts.metadata:
        if (not isinstance(opts.metadata, (list, tuple))
                or any(not isinstance(item, str) for item in opts.metadata)):
            raise KestrelError("metadata must be a list of key=value strings",
                              'for example ["title=My film"]')
        for item in opts.metadata:
            _metadata_tag(item)
    normalised = {}
    if opts.speed is not None:
        try:
            speed = float(opts.speed)
        except (TypeError, ValueError):
            raise KestrelError(f"cannot understand speed {opts.speed!r}",
                              "use a number between 0.25 and 4") from None
        if not 0.25 <= speed <= 4.0:
            raise KestrelError("--speed must be between 0.25 and 4",
                              "use 0.5 for half speed or 2 for double")
        normalised["speed"] = speed
    if opts.fps is not None:
        try:
            fps = float(opts.fps)
        except (TypeError, ValueError):
            raise KestrelError(f"cannot understand frame rate {opts.fps!r}",
                              "use a number such as 24 or 29.97") from None
        if not 0 < fps <= 240:
            raise KestrelError("--fps must be greater than 0 and at most 240",
                              "use a frame rate such as 24 or 29.97")
        normalised["fps"] = fps
    if normalised:
        opts = replace(opts, **normalised)
    if opts.resolution is not None:
        _resolution_override(opts.resolution)
    if opts.at is not None:
        _time_arg(opts.at, "--at")
    if preset.name == "auto":
        preset = resolve_auto(engine, input_path, opts)
    if opts.crf is not None:
        limit = 63 if preset.video_codec in ("libaom-av1", "libsvtav1", "libvpx-vp9") else 51
        if isinstance(opts.crf, bool) or not isinstance(opts.crf, (int, float, str)):
            raise KestrelError(f"cannot understand CRF {opts.crf!r}",
                              "use a whole number such as 22")
        try:
            crf = int(opts.crf)
        except (TypeError, ValueError):
            raise KestrelError(f"cannot understand CRF {opts.crf!r}",
                              "use a whole number such as 22") from None
        if not 0 <= crf <= limit:
            raise KestrelError(f"CRF must be between 0 and {limit} for this encoder",
                              "18–28 is the useful range; lower is better and bigger")
        opts = replace(opts, crf=crf)
    if opts.audio_codec:
        _require_encoder(engine, opts.audio_codec, "A")
    for label, value, example, noun in (
        ("--audio-bitrate", opts.audio_bitrate, "192k", "a bitrate"),
        ("--target-size", opts.target_size, "25M", "a size"),
        ("--target-bitrate", opts.target_bitrate, "4M", "a bitrate"),
    ):
        if value is not None and not str(value).strip():
            raise KestrelError(f"{label} needs {noun}, such as {example}",
                              "drop the flag, or give it a number")
    if opts.audio_bitrate is not None and not isinstance(opts.audio_bitrate, str):
        raise KestrelError(f"cannot understand audio bitrate {opts.audio_bitrate!r}",
                          "use 128k, 192k or 320k")
    if opts.audio_bitrate and not _valid_bitrate(opts.audio_bitrate):
        raise KestrelError(f"cannot understand audio bitrate {opts.audio_bitrate!r}",
                          "use 128k, 192k or 320k")
    if opts.audio_bitrate and not 8 <= _parse_bitrate(opts.audio_bitrate) <= 1536:
        raise KestrelError(f"audio bitrate {opts.audio_bitrate} is outside the usable range",
                          "choose between 8k and 1536k, such as 128k or 320k")
    if opts.target_bitrate and not _valid_bitrate(opts.target_bitrate):
        raise KestrelError(f"cannot understand bitrate {opts.target_bitrate!r}",
                          "use 800k, 4M or 2.5M")
    if (opts.target_bitrate
            and not 8 <= _parse_bitrate(opts.target_bitrate) <= MAX_VIDEO_BITRATE_KBPS):
        raise KestrelError(f"bitrate {opts.target_bitrate} is outside the usable range",
                          "choose between 8k and 700M, such as 800k, 4M or 20M")
    if opts.target_size is not None:
        try:
            parse_size(opts.target_size)
        except (TypeError, ValueError) as exc:
            # parse_size raises ValueError; keep it from escaping as a bare
            # message from main (and from becoming an opaque Studio job error).
            raise KestrelError(str(exc), "use a size such as 25M or 700MB") from None
    if not _valid_lufs(opts.loudnorm_target):
        raise KestrelError("loudness target must be between -70 and -5 LUFS",
                          "use -16 for podcasts or -14 for streaming")
    if float(opts.loudnorm_target) != -16.0 and not opts.loudnorm:
        opts = replace(opts, loudnorm=True)
    if opts.target_size and opts.target_bitrate:
        raise KestrelError("--target-size and --target-bitrate are mutually exclusive",
                          "keep one budget: size for upload caps, bitrate for streaming")
    if opts.two_pass and not (opts.target_size or opts.target_bitrate):
        raise KestrelError("--two-pass needs a bitrate or size target",
                          "add --target-bitrate 4M or --target-size 25M, or drop --two-pass")
    if opts.crf is not None and (opts.target_size or opts.target_bitrate):
        raise KestrelError("--crf cannot be combined with a bitrate or size target",
                          "keep --crf for constant quality, or drop it and let "
                          "the target pick the bitrate")
    if opts.no_audio and (opts.audio_codec or opts.audio_bitrate or opts.loudnorm):
        raise KestrelError("--no-audio cannot be combined with audio options",
                          "drop --no-audio, or remove --audio-codec, --audio-bitrate "
                          "and --loudnorm")
    info = probe_info if probe_info is not None else summarize(engine, input_path)
    if opts.at and preset.kind != "thumbnail":
        raise KestrelError("--at only applies to the thumbnail preset",
                          "use --preset thumbnail to grab a frame, or --start to trim video")
    if opts.burn_subtitles and not opts.subtitle_file and not info.get("subtitles"):
        raise KestrelError(f"{input_path.name} has no subtitle stream",
                          "pass --subtitle-file FILE to burn an external subtitle")
    output = _output_for(input_path, preset, opts)
    suffix = output.suffix.lower()
    if not suffix:
        raise KestrelError(
            f"output needs a file extension: {output}",
            "use -o clip.mp4, or --outdir DIR to choose a folder")
    if opts.faststart is True and suffix not in (".mp4", ".mov", ".m4a"):
        raise KestrelError(
            f"--faststart only applies to MP4, MOV and M4A output, not {suffix}",
            "drop --faststart, or choose an .mp4/.mov/.m4a output")
    start, duration, time_args = _time_window(opts)
    # A seeked MPEG-TS/PS must decode from the start; placing its window after
    # -i also keeps -t from cutting the input before the seek point.
    post_time_args: list[str] = []
    if start and _seek_after_input(info):
        time_args = []
        post_time_args = ["-ss", f"{start:.6f}"]
        if duration is not None:
            post_time_args += ["-t", f"{duration:.6f}"]
    duration_s = info.get("duration") or 0.0
    if start and duration_s and start >= duration_s:
        raise KestrelError(
            f"start {start:g}s is beyond the end of {input_path.name} ({duration_s:g}s)",
            "choose a start inside the clip or reset it to 0")
    if duration is not None:
        remaining = max(0.0, duration_s - start) if duration_s else duration
        duration_us = int(min(duration, remaining) * 1_000_000)
    else:
        duration_us = int(max(0.0, duration_s - start) * 1_000_000)
    video = info.get("video")
    audio = info.get("audio")
    if preset.kind in ("gif", "thumbnail"):
        if opts.audio_codec or opts.audio_bitrate or opts.loudnorm:
            raise KestrelError(f"audio options do not apply to {preset.kind} output",
                              "drop --audio-codec, --audio-bitrate and --loudnorm, "
                              "or choose a video or audio preset")
        if opts.codec:
            hint = ("choose the still format with the output extension "
                    "(.jpg, .png or .webp)" if preset.kind == "thumbnail"
                    else "GIFs always use the palette encoder")
            raise KestrelError(f"--codec does not apply to {preset.kind} output", hint)
        if opts.crf is not None:
            hint = ("choose a .png output for a lossless still, or drop --crf"
                    if preset.kind == "thumbnail"
                    else "GIF quality follows --resolution and --fps, or drop --crf")
            raise KestrelError(f"--crf does not apply to {preset.kind} output", hint)
        if opts.hw != "none":
            raise KestrelError(f"--hw does not apply to {preset.kind} output",
                              "hardware acceleration only covers video encoding")
        if opts.metadata or opts.strip_metadata:
            raise KestrelError(f"metadata options do not apply to {preset.kind} output",
                              "drop --metadata and --strip-metadata, or choose "
                              "a video or audio output")
    elif not audio:
        if opts.loudnorm:
            raise KestrelError(f"{input_path.name} has no audio track to normalise",
                              "drop --loudnorm, or choose a file with audio")
        if opts.audio_codec or opts.audio_bitrate:
            raise KestrelError(f"{input_path.name} has no audio track",
                              "drop --audio-codec and --audio-bitrate, or choose "
                              "a file with audio")
    details: list[tuple[str, str]] = [
        ("input", str(input_path)),
        ("output", str(output)),
        ("preset", f"{preset.name} — {preset.summary}"),
    ]
    warnings: list[str] = []
    hdr_source = bool(video and video.get("hdr")
                       and not video.get("attached_pic"))
    if opts.tonemap and video and not hdr_source:
        warnings.append(
            f"{input_path.name} is already SDR; --tonemap has nothing to "
            "tone-map and is skipped")
    if video and preset.name == "hdr":
        if not hdr_source:
            raise KestrelError(
                f"the hdr preset needs an HDR source, but {input_path.name} "
                "is SDR",
                "use --preset archive or web for an SDR master")
        if opts.tonemap:
            raise KestrelError(
                "--tonemap converts HDR to SDR, but the hdr preset keeps HDR",
                "drop --tonemap to keep HDR, or choose an SDR preset such as web")
    elif hdr_source and not opts.tonemap and preset.kind != "audio":
        if preset.kind in ("gif", "thumbnail"):
            hint = ("add --tonemap to flatten the HDR picture to SDR before "
                    f"making a {preset.kind}")
        else:
            hint = ("add --tonemap for a correct SDR copy, or use --preset "
                    "hdr with a .mkv or .mp4 output to keep HDR")
        raise KestrelError(
            f"{input_path.name} is HDR; --preset {preset.name} would convert "
            "it to SDR without tone mapping", hint)
    if opts.subtitle_track is not None:
        track_number = opts.subtitle_track
        if (isinstance(track_number, bool) or not isinstance(track_number, int)
                or track_number < 1):
            raise KestrelError(
                f"subtitle track {track_number!r} is not a usable track number",
                "subtitle tracks start at 1; use --subtitle-track 1 for the "
                "first track")
        if opts.subtitle_file:
            raise KestrelError(
                "--subtitle-track does not apply to --subtitle-file",
                "drop --subtitle-track; an external subtitle file has only one "
                "subtitle stream")
        if not opts.burn_subtitles:
            raise KestrelError(
                "--subtitle-track only applies when burning subtitles",
                "add --burn-subtitles, or drop --subtitle-track")
    if (opts.burn_subtitles and preset.kind != "audio"
            and not opts.subtitle_file):
        tracks = [track for track in (info.get("subtitle_tracks") or [])
                  if isinstance(track, dict)]
        count = len(tracks) or int(info.get("subtitles") or 0)
        chosen = opts.subtitle_track if opts.subtitle_track is not None else 1
        if chosen > count:
            raise KestrelError(
                f"{input_path.name} has {count} subtitle track"
                f"{'s' if count != 1 else ''}; there is no track {chosen}",
                "choose --subtitle-track 1" + (f" to {count}" if count > 1 else ""))
        codec = str((tracks[chosen - 1] if chosen <= len(tracks) else {})
                    .get("codec") or "?")
        if codec == "?":
            raise KestrelError(
                f"the codec of {input_path.name} subtitle track {chosen} "
                "cannot be read",
                "run `kestrel probe` on the file, or burn a text subtitle file "
                "with --subtitle-file")
        if codec not in BURNABLE_SUBTITLE_CODECS:
            text_tracks = [
                str(index + 1) for index, track in enumerate(tracks)
                if str(track.get("codec") or "") in BURNABLE_SUBTITLE_CODECS
            ]
            if text_tracks:
                hint = (f"use --subtitle-track {text_tracks[0]} to burn the "
                        "text track, or pass a text .srt/.ass/.vtt file with "
                        "--subtitle-file")
            elif codec in BITMAP_SUBTITLE_CODECS:
                hint = ("pass a text .srt/.ass/.vtt file with --subtitle-file; "
                        "bitmap subtitles are pictures and need OCR to become "
                        "text")
            else:
                hint = ("pass a text .srt/.ass/.vtt file with --subtitle-file; "
                        "this subtitle codec cannot be drawn by the burn "
                        "filter")
            if codec in BITMAP_SUBTITLE_CODECS:
                description = f"{codec}, a bitmap subtitle"
            else:
                description = f"{codec}, a text format libass cannot draw"
            raise KestrelError(
                f"{input_path.name} subtitle track {chosen} is {description}, "
                "which the burn filter cannot use",
                hint)
        if opts.subtitle_track is None and count > 1:
            warnings.append(
                f"{input_path.name} has {count} subtitle tracks; burning track "
                "1 (use --subtitle-track to choose another)")

    # ------------------------------------------------------------- audio only
    if preset.kind == "audio":
        if opts.no_audio:
            raise KestrelError("--no-audio cannot be combined with an audio preset",
                              "use `kestrel audio` to extract sound, or choose a video preset")
        if opts.fps is not None:
            raise KestrelError("--fps does not apply to audio output",
                              "choose a video preset to change the frame rate")
        if opts.resolution:
            raise KestrelError("--resolution does not apply to audio output",
                              "choose a video preset to resize the picture")
        if opts.codec:
            raise KestrelError("--codec does not apply to audio output",
                              "use --audio-codec, for example aac or libopus")
        if opts.crf is not None:
            raise KestrelError("--crf is a video quality setting",
                              "use --audio-bitrate 192k or --target-bitrate 128k")
        if opts.hw != "none":
            raise KestrelError("--hw does not apply to audio output",
                              "hardware acceleration only covers video encoders")
        if opts.rotate or opts.flip or opts.tonemap:
            raise KestrelError("picture options do not apply to audio output",
                              "drop --rotate, --flip and --tonemap")
        if opts.two_pass:
            raise KestrelError("--two-pass does not apply to audio output",
                              "audio rate control uses a single pass")
        if opts.burn_subtitles:
            raise KestrelError("subtitle burn does not apply to audio output",
                              "drop --burn-subtitles and --subtitle-file, or "
                              "choose a video preset")
        if not audio:
            raise KestrelError(f"{input_path.name} has no audio track", "try a different input file")
        audio_tracks = info.get("audio_tracks")
        if isinstance(audio_tracks, list) and len(audio_tracks) > 1:
            warnings.append(
                f"{input_path.name} has {len(audio_tracks)} audio tracks; "
                "the audio output uses the first one (use `kestrel audio "
                "--track` to extract another)")
        if suffix not in preset_mod.AUDIO_IN_CONTAINERS:
            # Without this, an audio preset fell through to its Opus encoder
            # for any extension and the muxer rejected it mid-encode: the
            # user saw an FFmpeg error and a refused output with no hint.
            if suffix == ".alac":
                hint = "use an .m4a output with --audio-codec alac"
            else:
                hint = ("choose an audio container such as .m4a, .mp3, "
                        ".mka, .opus, .ogg, .flac or .wav, or a video "
                        "container such as .mp4 or .mkv")
            raise KestrelError(
                f"cannot write audio-only {suffix} files", hint)
        codec, bitrate = preset_mod.audio_for_container(preset, suffix)
        if opts.audio_codec:
            codec = opts.audio_codec
            if (codec in preset_mod.LOSSLESS_AUDIO
                    and not (opts.audio_bitrate or opts.target_bitrate
                             or opts.target_size)):
                bitrate = None
        container_error = preset_mod.audio_container_error(codec, suffix)
        if container_error:
            raise KestrelError(container_error,
                              "choose another output extension or audio codec")
        if opts.audio_bitrate:
            bitrate = opts.audio_bitrate
        if opts.target_bitrate:
            if opts.audio_bitrate:
                raise KestrelError(
                    "--target-bitrate and --audio-bitrate both set the audio bitrate",
                    "keep one, or drop --audio-bitrate")
            if not 8 <= _parse_bitrate(opts.target_bitrate) <= 1536:
                raise KestrelError(
                    f"audio target bitrate {opts.target_bitrate} is outside the usable range",
                    "choose between 8k and 1536k, such as 128k or 320k")
            bitrate = opts.target_bitrate
        if opts.target_size and opts.audio_bitrate:
            raise KestrelError(
                "--target-size and --audio-bitrate both set the audio bitrate",
                "keep one, or drop --audio-bitrate and let the size target "
                "pick the bitrate")
        lossless = preset_mod.LOSSLESS_AUDIO
        if bitrate and codec in lossless:
            raise KestrelError(
                f"{codec} is lossless and has no bitrate target",
                "choose a lossy .m4a, .mp3, .mka, .opus or .ogg output, "
                "or drop the bitrate")
        target_bytes = parse_size(opts.target_size) if opts.target_size else None
        if target_bytes is not None:
            if codec in lossless:
                raise KestrelError(
                    f"{codec} is lossless and cannot hit a size target",
                    "choose a lossy container such as .m4a, .mp3, .mka, "
                    ".opus or .ogg, or drop --target-size")
            kept = _kept_seconds(duration_s, start, duration, opts.speed)
            if kept <= 0:
                raise KestrelError("cannot target a file size without a known duration",
                                  "trim with --duration or use a bitrate instead")
            target_kbps = (max(1024, target_bytes * 0.95 - 2048) * 8 / 1000.0) / kept
            if target_kbps < 16:
                raise KestrelError(
                    f"{human_bytes(target_bytes)} is too small for {kept:g}s of audio",
                    "try a larger --target-size")
            if target_kbps > 1536:
                raise KestrelError(
                    f"{human_bytes(target_bytes)} is too large for {kept:g}s of audio",
                    "use a smaller --target-size, or keep more of the clip")
            bitrate = f"{max(16, int(target_kbps))}k"
            details.append(("target", f"{human_bytes(target_bytes)} at ~{target_kbps:.0f} kbit/s"))
        video = info.get("video") or {}
        cover_index = video.get("index")
        # Map the one artwork stream the probe reported, not every video
        # stream: an odd file with both cover art and a timed picture must
        # still produce audio-only output.
        cover = (bool(video.get("attached_pic"))
                 and isinstance(cover_index, int)
                 and not isinstance(cover_index, bool)
                 and suffix in COVER_ART_CONTAINERS
                 and not opts.strip_metadata)
        if target_bytes is not None and cover:
            raise KestrelError(
                "--target-size cannot budget embedded cover art",
                "pass --strip-metadata to drop the artwork, or use "
                "--target-bitrate")
        if has_real_video(info) or bool(video.get("attached_pic")):
            args = [*time_args, "-i", str(input_path), *post_time_args]
        else:
            # A plain audio container can only seek to a coarse page; a seek
            # after the input keeps the requested window.
            args = ["-i", str(input_path)]
            if start:
                args += ["-ss", f"{start:.6f}"]
            if duration is not None:
                args += ["-t", f"{duration:.6f}"]
        if not cover:
            args += ["-vn"]
        args += ["-map", "0:a:0"]
        if cover:
            args += ["-map", f"0:{cover_index}", "-c:v", "copy",
                     "-disposition:v", "attached_pic"]
        args += ["-c:a", codec]
        if bitrate:
            args += ["-b:a", bitrate]
        af = _audio_filter(opts)
        if af:
            args += ["-af", af]
            details.append(("audio filter", af))
        if opts.strip_metadata:
            args += ["-map_metadata", "-1", "-map_chapters", "-1"]
        else:
            args += ["-map_metadata", "0"]
            windowed = bool(start) or duration is not None
            speed_changed = bool(opts.speed and opts.speed != 1.0)
            if windowed or speed_changed:
                # The sound is rebased but the chapter table is not; dropping
                # it avoids stale markers and a stretched reported duration.
                args += ["-map_chapters", "-1"]
                if info.get("chapters"):
                    count = info["chapters"]
                    if speed_changed:
                        warnings.append(
                            f"{input_path.name} has {count} chapter marker"
                            f"{'s' if count != 1 else ''}; --speed changes "
                            "their timeline, so they will be dropped")
                    else:
                        warnings.append(
                            f"{input_path.name} has {count} chapter marker"
                            f"{'s' if count != 1 else ''}; a time-windowed audio "
                            "conversion drops them rather than leaving stale timestamps")
            elif info.get("chapters") and suffix not in CHAPTER_CONTAINERS:
                count = info["chapters"]
                warnings.append(
                    f"{input_path.name} has {count} chapter marker"
                    f"{'s' if count != 1 else ''}; {suffix} cannot store them, "
                    "so they will be dropped")
        for item in (opts.metadata or []):
            args += ["-metadata", item]
        faststart = opts.faststart if opts.faststart is not None else preset.faststart
        if faststart and suffix in (".mp4", ".mov", ".m4a"):
            args += ["-movflags", "+faststart"]
        args += [*preset_mod.mpeg_ps_muxer_args(suffix), str(output)]
        if target_bytes is not None:
            headline = f"Hit {human_bytes(target_bytes)} with {str(codec).replace('lib', '')} audio"
        else:
            headline = f"Extract {str(codec).replace('lib', '')} audio at {opts.audio_bitrate or bitrate or 'source quality'}"
        return Plan([args], [1.0], output, duration_us, headline, details,
                    preset_name=preset.name, warnings=warnings,
                    expect_audio=True)

    # -------------------------------------------------------------- thumbnail
    if opts.target_size and preset.kind in ("gif", "thumbnail"):
        raise KestrelError(f"--target-size does not apply to {preset.kind} output",
                          "use --resolution or --fps for GIFs, or the preset's quality "
                          "for stills")
    if opts.target_bitrate and preset.kind in ("gif", "thumbnail"):
        raise KestrelError(f"--target-bitrate does not apply to {preset.kind} output",
                          "use --resolution or --fps for GIFs, or the preset's quality "
                          "for stills")
    if preset.kind == "thumbnail":
        if suffix not in (".jpg", ".jpeg", ".png", ".webp"):
            raise KestrelError(
                f"the thumbnail preset needs a still-image output, not {suffix}",
                "choose .jpg, .png or .webp, or use a video preset")
        if not video:
            raise KestrelError(f"{input_path.name} has no video track", "thumbnails need a video stream")
        if opts.start or opts.end or opts.duration:
            raise KestrelError(
                "--start/--end/--duration do not apply to a still frame",
                "use --at TIME to choose the frame to grab")
        if opts.fps is not None:
            raise KestrelError("--fps does not apply to a still frame",
                              "use --at TIME to choose the frame to grab")
        if opts.speed is not None and opts.speed != 1.0:
            raise KestrelError("--speed does not apply to a still frame",
                              "use --at TIME to choose the frame to grab")
        artwork = bool(video.get("attached_pic")) and not has_real_video(info)
        if artwork:
            if opts.at:
                raise KestrelError(
                    "--at does not apply to embedded cover art",
                    "the artwork has only one frame; drop --at")
            index = video.get("index")
            selector = (f"0:{index}" if isinstance(index, int)
                        and not isinstance(index, bool) else "0:v:0")
            args = ["-i", str(input_path), "-frames:v", "1", "-an",
                    "-map", selector, "-q:v", "2"]
            details.append(("frame", "the embedded cover art"))
            headline = "Extract the embedded cover art"
        elif is_still_image(info):
            if opts.at:
                raise KestrelError(
                    "--at does not apply to a still image",
                    "the image has only one frame; drop --at")
            args = ["-i", str(input_path), "-frames:v", "1", "-an",
                    "-map", "0:v:0", "-q:v", "2"]
            details.append(("frame", "the image's only frame"))
            headline = "Re-encode the still image"
        else:
            at = parse_time(opts.at) if opts.at else (duration_s * 0.1 if duration_s else 0)
            if duration_s and at > duration_s:
                raise KestrelError(
                    f"--at {at:g}s is beyond the end of {input_path.name} ({duration_s:g}s)",
                    "choose a time inside the clip, or omit --at to use 10% of the duration")
            at = min(at, max(0.0, duration_s - 0.05)) if duration_s else at
            if _seek_after_input(info):
                seek = ["-i", str(input_path), "-ss", f"{at:.3f}"]
            else:
                seek = ["-ss", f"{at:.3f}", "-i", str(input_path)]
            args = [*seek, "-frames:v", "1", "-an",
                    "-map", "0:v:0", "-q:v", "2"]
            details.append(("frame at", f"{at:.3f}s"))
            headline = f"Grab a still frame at {at:.2f}s"
        dims = _resolution_override(opts.resolution) if opts.resolution else None
        vf = _video_filter(dims, None, preset, opts, video)
        if vf:
            args += ["-vf", vf]
        args += [str(output)]
        return Plan([args], [1.0], output, 0, headline, details,
                    preset_name=preset.name, warnings=warnings,
                    expect_video=True)

    # ------------------------------------------------------------------- GIF
    if preset.kind == "gif":
        if suffix != ".gif":
            raise KestrelError(
                f"the gif preset needs a .gif output, not {suffix}",
                "choose an .gif name, or use a video preset")
        if not video:
            raise KestrelError(f"{input_path.name} has no video track", "GIFs need a video stream")
        if (video or {}).get("attached_pic"):
            raise KestrelError(
                f"{input_path.name} has only embedded cover art, not a video track",
                "use `kestrel thumb` to extract the artwork, or `kestrel audio` "
                "for the sound")
        fps = opts.fps or preset.gif_fps
        width = 720
        if opts.resolution:
            width = _resolution_override(opts.resolution)[0]
        visual = _video_filter(None, None, preset, opts, video, start=start)
        prefix = f"{visual}," if visual else ""
        if opts.speed and opts.speed != 1.0:
            details.append(("speed", f"{opts.speed:g}×"))
        if is_still_image(info):
            if opts.start or opts.end:
                raise KestrelError("--start/--end do not apply to a still image",
                                  "use --duration to set how long the GIF holds")
            hold = duration if duration is not None else 1.0
            frame_count = hold * fps
            if (not math.isfinite(frame_count)
                    or frame_count > MAX_STILL_GIF_FRAMES):
                raise KestrelError(
                    f"--duration {hold:g}s at {fps:g} fps is too long for a still GIF",
                    f"a held still is limited to {MAX_STILL_GIF_FRAMES:,} frames; "
                    "shorten --duration or lower --fps")
            frames = max(1, int(round(frame_count)))
            vf = (
                f"{prefix}tpad=stop_mode=clone:stop_duration={hold:g},fps={fps:g},"
                f"scale={width}:-1:flags=lanczos,"
                "split[s0][s1];[s0]palettegen=stats_mode=diff[p];[s1][p]paletteuse=dither=bayer:bayer_scale=5"
            )
            args = ["-i", str(input_path), "-map", "0:v:0", "-an", "-vf", vf,
                    "-frames:v", str(frames), "-loop", "0", str(output)]
            details.append(("animation", f"still image held {hold:g}s at {fps:g} fps"))
            headline = f"Hold a still image for {hold:g}s as a GIF"
            return Plan([args], [1.0], output, int(hold * 1_000_000), headline,
                        details, preset_name=preset.name, warnings=warnings,
                        expect_video=True)
        vf = (
            f"{prefix}fps={fps:g},scale={width}:-1:flags=lanczos,"
            "split[s0][s1];[s0]palettegen=stats_mode=diff[p];[s1][p]paletteuse=dither=bayer:bayer_scale=5"
        )
        gif_time_args = list(time_args)
        gif_post_args = list(post_time_args)
        if not _seek_after_input(info):
            # Limit the filtered output, not the packets read. `-t` before
            # `-i` starves a short window: a 0.2 s 1 fps GIF reached
            # palettegen with no frame and failed with "received no frames".
            gif_time_args = ["-ss", f"{start:.6f}"] if start else []
            gif_post_args = (["-t", f"{duration:.6f}"]
                             if duration is not None else [])
        args = [*gif_time_args, "-i", str(input_path), *gif_post_args,
                "-map", "0:v:0", "-an", "-vf", vf,
                "-loop", "0", str(output)]
        details.append(("animation", f"{fps:g} fps, {width}px wide, palette-optimised"))
        headline = f"Animate to GIF at {fps:g} fps and {width}px wide"
        return Plan([args], [1.0], output, duration_us, headline, details,
                    preset_name=preset.name, warnings=warnings,
                    expect_video=True)

    # -------------------------------------------------------- regular transcode
    if not video:
        raise KestrelError(f"{input_path.name} has no video track",
                          "for audio files use `--preset audio`")
    if video.get("attached_pic") and not has_real_video(info):
        # An album cover is a single packet, not a timed picture. Mapping it
        # into a video encoder used to fail later with a muxer tag error that
        # pointed at the wrong flag.
        raise KestrelError(
            f"{input_path.name} has only embedded cover art, not a timed video",
            "use `kestrel thumb` to extract the artwork, `kestrel audio` to "
            "work with the sound, or choose an audio preset")
    # A transcode maps the first video stream. Extra camera angles or
    # picture-in-picture tracks cannot be re-encoded into the same output
    # without inventing a layout, so name them instead of dropping them
    # silently. Data tracks (timecode, telemetry) describe the old frames and
    # would be stale after re-encoding; chapters are preserved separately.
    video_tracks = [track for track in (info.get("video_tracks") or [])
                    if isinstance(track, dict) and not track.get("attached_pic")]
    if len(video_tracks) > 1:
        warnings.append(
            f"{input_path.name} has {len(video_tracks)} video tracks; only the "
            f"first is converted and {len(video_tracks) - 1} will be dropped")
    if not opts.strip_metadata:
        data_tracks = [track for track in (info.get("data_tracks") or [])
                       if isinstance(track, dict) and not track.get("chapter")]
        if data_tracks:
            warnings.append(
                f"{input_path.name} has {len(data_tracks)} data track"
                f"{'s' if len(data_tracks) != 1 else ''} such as timecode or "
                "telemetry; they describe the old frames and will be dropped")
    if suffix not in preset_mod.CONTAINER_CODECS:
        raise KestrelError(f"cannot write {suffix} files",
                          "choose .mp4, .mkv, .webm, .mov, .gif, .jpg or an audio extension")

    codec, hw_args, crf = _choose_encoder(engine, preset, opts, details,
                                          warnings)
    _require_encoder(engine, codec, "V")
    if (preset.name == "hdr" and codec != "libx265"
            and not codec.startswith("hevc_")):
        warnings.append(
            f"--codec {codec} replaces the hdr preset's HEVC encoder; the "
            "output keeps its HDR colour tags but is not an HDR10 HEVC master")
    container_error = preset_mod.validate_container(codec, suffix)
    if container_error:
        hint = ("choose a codec Matroska can hold, or change the output extension"
                if suffix == ".mkv" else
                "use .mkv for broad codec support, or pick a compatible preset")
        raise KestrelError(container_error, hint)
    details.append(("video", codec))

    # Subtitles and Matroska attachments are separate streams: a transcode of
    # the picture and sound can carry them too. Text subtitles may need a
    # codec the destination understands; a windowed convert cannot repackage
    # them safely, and unsupported tracks are dropped with a warning instead
    # of disappearing without a word.
    subtitle_args: list[str] = []
    keep_subtitles = False
    speed_changed = bool(opts.speed and opts.speed != 1.0)
    if info.get("subtitle_tracks") and not opts.burn_subtitles:
        if speed_changed:
            count = len(info.get("subtitle_tracks") or []) or int(
                info.get("subtitles") or 0)
            warnings.append(
                f"{input_path.name} has {count} subtitle track"
                f"{'s' if count != 1 else ''}; --speed changes the timeline "
                "and copied subtitles would be out of sync, so they will be "
                "dropped (use --burn-subtitles to draw them into the retimed "
                "picture)")
        else:
            try:
                subtitle_args = subtitle_copy_args(
                    info, suffix, windowed=bool(start or duration is not None))
            except KestrelError as exc:
                detail = exc.message
                if exc.hint:
                    detail += f" ({exc.hint})"
                warnings.append(f"subtitle tracks will be dropped: {detail}")
            else:
                keep_subtitles = True

    attachment_count = int(info.get("attachments") or 0)
    keep_attachments = attachment_count > 0 and not opts.strip_metadata
    if keep_attachments and suffix not in ATTACHMENT_CONTAINERS:
        warnings.append(
            f"{attachment_count} attached file"
            f"{'s' if attachment_count != 1 else ''} such as subtitle fonts "
            f"cannot be stored in {suffix}; they will be dropped "
            "(use a .mkv output to keep them)")

    args: list[str] = [*time_args, "-i", str(input_path), *post_time_args,
                       "-map", "0:v:0"]
    if opts.no_audio or not audio:
        args += ["-an"]
    else:
        args += ["-map", "0:a?"]
    if keep_subtitles:
        args += ["-map", "0:s?"]
    if keep_attachments and suffix in ATTACHMENT_CONTAINERS:
        args += ["-map", "0:t?", "-c:t", "copy"]

    cap_w, cap_h = preset.max_width, preset.max_height
    src_w, src_h = video.get("width") or 0, video.get("height") or 0
    dims = _resolve_dims(src_w, src_h, cap_w, cap_h)
    if preset.aspect:
        # Exact-frame presets: choose the target box, then crop/fill to it.
        if opts.resolution:
            requested = _resolution_override(opts.resolution)
            width, height = requested
            if preset.aspect <= 0.9 and width > height:
                width, height = height, width
            elif preset.aspect >= 1.1 and height > width:
                width, height = height, width
            elif abs(preset.aspect - 1.0) < 0.01:
                side = min(width, height)
                width = height = side
            dims = (ensure_even(max(2, width)), ensure_even(max(2, height)))
        elif cap_w and cap_h:
            dims = (ensure_even(cap_w), ensure_even(cap_h))
    elif opts.resolution:
        requested = _resolution_override(opts.resolution)
        if requested and src_w and src_h:
            ratio = min(requested[0] / src_w, requested[1] / src_h, 1.0)
            if ratio < 1.0:
                if requested[0] / src_w <= requested[1] / src_h:
                    dims = (ensure_even(max(2, round(src_w * ratio))), -2)
                else:
                    dims = (-2, ensure_even(max(2, round(src_h * ratio))))
            else:
                dims = None
        elif requested:
            dims = requested
    if opts.fps is not None:
        _check_fps_can_emit(opts.fps, duration_us, opts.speed)
    vf = _video_filter(dims, opts.fps, preset, opts, video, start=start)
    if vf:
        args += ["-vf", vf]
        details.append(("filter", vf))

    if preset.name == "cinema" or codec == "prores_ks":
        args += ["-c:v", codec]
        if crf is not None:
            args += ["-qscale:v", str(max(1, min(31, int(crf))))]
            details.append(("quality", f"qscale {crf} ({opts.quality})"))
    else:
        args += ["-c:v", codec]
        if crf is not None:
            args += ["-crf", str(crf)]
            if codec in ("libaom-av1", "libsvtav1", "libvpx-vp9"):
                args += ["-b:v", "0"]
            details.append(("quality", f"CRF {crf} ({opts.quality})"))
        if preset.encoder_preset and codec in ("libx264", "libx265"):
            args += ["-preset", preset.encoder_preset]
        if preset.encoder_preset and codec in ("libaom-av1", "libsvtav1") and preset.encoder_preset.isdigit():
            args += ["-cpu-used", preset.encoder_preset]
        args += hw_args
    if preset.pix_fmt:
        args += ["-pix_fmt", preset.pix_fmt]
    # Preset extras are private options for the preset's own encoder. Passing
    # x265's parameters to libx264, an AV1 encoder or a hardware HEVC wrapper
    # is at best ignored and at worst an engine error.
    if codec == preset.video_codec:
        args += list(preset.extra)

    if not opts.no_audio and audio:
        acodec, abitrate = preset_mod.audio_for_container(preset, suffix)
        if opts.audio_codec:
            acodec = opts.audio_codec
        if opts.audio_bitrate:
            abitrate = opts.audio_bitrate
        if acodec:
            container_error = preset_mod.audio_container_error(acodec, suffix)
            if container_error:
                raise KestrelError(
                    container_error,
                    "choose a compatible audio codec or output extension")
        if acodec in preset_mod.LOSSLESS_AUDIO and opts.audio_bitrate is None:
            abitrate = None
        if opts.audio_bitrate and acodec in preset_mod.LOSSLESS_AUDIO:
            raise KestrelError(
                f"{acodec} is lossless and has no bitrate target",
                "drop --audio-bitrate or choose an AAC/Opus audio output")
        if acodec:
            args += ["-c:a", acodec]
            if abitrate:
                args += ["-b:a", abitrate]
            af = _audio_filter(opts)
            if af:
                args += ["-af", af]
                details.append(("audio filter", af))
            if opts.loudnorm:
                args += ["-ar", "48000"]
            details.append(("audio", f"{acodec}{' @ ' + abitrate if abitrate else ''}"))

    if keep_subtitles:
        # The video and audio are re-encoded, so without an explicit subtitle
        # codec FFmpeg would re-encode subtitles to the container's default
        # (SubRip became ASS in Matroska). Copy them, then override only the
        # tracks that need a codec the destination can store.
        args += ["-c:s", "copy", *subtitle_args]
    extra_media_args: list[str] = []
    if keep_subtitles:
        extra_media_args += ["-map", "0:s?", "-c:s", "copy"]
    if keep_attachments and suffix in ATTACHMENT_CONTAINERS:
        extra_media_args += ["-map", "0:t?", "-c:t", "copy"]
    extra_media_args += subtitle_args

    if opts.strip_metadata:
        args += ["-map_metadata", "-1", "-map_chapters", "-1"]
    else:
        args += ["-map_metadata", "0"]
        # A cut or speed change alters what every chapter timestamp means.
        # FFmpeg shifts entries but keeps ones that now fall outside the
        # clip, producing zero-length or out-of-range markers. Drop them.
        if speed_changed:
            args += ["-map_chapters", "-1"]
            if info.get("chapters"):
                count = info["chapters"]
                warnings.append(
                    f"{input_path.name} has {count} chapter marker"
                    f"{'s' if count != 1 else ''}; --speed changes their "
                    "timeline, so they will be dropped")
        else:
            windowed = bool(start) or duration is not None
            args += ["-map_chapters", "-1" if windowed else "0"]
            if windowed and info.get("chapters"):
                count = info["chapters"]
                warnings.append(
                    f"{input_path.name} has {count} chapter marker"
                    f"{'s' if count != 1 else ''}; a time-windowed video "
                    "conversion drops them rather than leaving stale timestamps")
    if speed_changed:
        args += ["-fps_mode", "vfr"]
    for item in (opts.metadata or []):
        args += ["-metadata", _metadata_tag(item)]
    faststart = opts.faststart if opts.faststart is not None else preset.faststart
    if faststart and suffix in (".mp4", ".mov", ".m4a"):
        args += ["-movflags", "+faststart"]
    args += [*preset_mod.mpeg_ps_muxer_args(suffix), str(output)]

    if crf is not None and codec == "prores_ks":
        headline = f"ProRes 422 (qscale {crf})"
    elif crf is not None:
        headline = f"{codec.replace('lib', '')} video (CRF {crf})"
    else:
        headline = preset.summary
    if audio and not opts.no_audio:
        headline += " + audio"
    plan = Plan([args], [1.0], output, duration_us, headline, details,
                preset_name=preset.name, warnings=warnings,
                expect_video=True,
                expect_audio=bool(audio) and not opts.no_audio)

    # ------------------------------------------------------- target bitrate / size
    target_bytes = parse_size(opts.target_size) if opts.target_size else None
    target_kbps = _parse_bitrate(opts.target_bitrate) if opts.target_bitrate else None
    if target_bytes is not None:
        if not duration_s:
            raise KestrelError("cannot target a file size without a known duration",
                              "trim with --duration or use --crf")
        if keep_subtitles:
            bitmap_tracks = sorted({
                str(track.get("codec") or "")
                for track in (info.get("subtitle_tracks") or [])
                if isinstance(track, dict)
                and str(track.get("codec") or "") in BITMAP_SUBTITLE_CODECS
            })
            if bitmap_tracks:
                raise KestrelError(
                    "--target-size cannot budget bitmap subtitle tracks "
                    f"({', '.join(bitmap_tracks)})",
                    "use --target-bitrate, or write a container such as .mp4 "
                    "that cannot store them so they are dropped with a warning")
        # Use the duration actually being encoded, not the whole source.
        window_s = _kept_seconds(duration_s, start, duration, opts.speed)
        kept = max(0.1, window_s)
        attachment_kbps = 0.0
        if keep_attachments and suffix in ATTACHMENT_CONTAINERS:
            attachment_bytes = 0
            unknown_attachments = 0
            for track in info.get("attachment_tracks") or []:
                size = track.get("size") if isinstance(track, dict) else None
                if (isinstance(size, int) and not isinstance(size, bool)
                        and size >= 0):
                    attachment_bytes += size
                else:
                    unknown_attachments += 1
            if unknown_attachments:
                raise KestrelError(
                    "--target-size cannot budget embedded attachments whose "
                    "size is unknown",
                    "pass --strip-metadata to drop them, or use --target-bitrate")
            # Matroska copies attachments byte for byte, and the probe reports
            # each payload's size as extradata_size. Reserve it so the file
            # still honours the requested cap.
            attachment_kbps = attachment_bytes * 8 / 1000.0 / kept
        if audio and not opts.no_audio:
            # Budget the same audio codec and bitrate that will actually be
            # encoded. A lossless track (FLAC, PCM, ALAC) has no bitrate to
            # reserve, so a size target cannot be honoured; the audio-only
            # command refuses the same combination instead of guessing.
            budget_codec, budget_rate = preset_mod.audio_for_container(preset, suffix)
            if opts.audio_codec:
                budget_codec = opts.audio_codec
            if budget_codec in preset_mod.LOSSLESS_AUDIO and opts.audio_bitrate is None:
                raise KestrelError(
                    f"--target-size cannot budget lossless {budget_codec} audio",
                    "add --audio-codec aac (or opus) so the audio size is known, "
                    "pass --no-audio, or use --target-bitrate for the video rate")
            audio_kbps = _parse_bitrate(opts.audio_bitrate or budget_rate, 128.0)
            # Video conversion keeps every audio track, so the size budget
            # must reserve every track at that bitrate. Reserving one let a
            # multi-language source push the file over its cap.
            audio_tracks = info.get("audio_tracks")
            if isinstance(audio_tracks, list) and audio_tracks:
                audio_kbps *= len(audio_tracks)
        else:
            audio_kbps = 0.0
        total_kbps = (target_bytes * 8 / 1000.0) / kept * 0.985
        target_kbps = total_kbps - audio_kbps - attachment_kbps - 8.0
        if target_kbps > MAX_VIDEO_BITRATE_KBPS:
            # A small size over a very short window implies a bitrate the
            # rate-control buffer cannot represent; FFmpeg then fails to open
            # the encoder and the user only sees "no frames". Say why.
            raise KestrelError(
                f"{human_bytes(target_bytes)} is too large for {window_s:g}s of video",
                "use a smaller --target-size, or keep more of the clip")
        if target_kbps < 80:
            needed = int((audio_kbps + attachment_kbps + 80) * 1000 / 8 * kept)
            raise KestrelError(f"{human_bytes(target_bytes)} is too small for {kept:.1f}s of video",
                              f"try at least {human_bytes(needed)}")
        _check_target_codec(codec)
        container_error = preset_mod.validate_container(codec, suffix)
        if container_error:
            raise KestrelError(container_error,
                              "choose a compatible container or drop --target-size")
        if not engine.has_encoder(codec):
            raise KestrelError(f"this engine has no {codec} encoder for target sizing",
                              "run `kestrel doctor` or drop --target-size")
        if target_kbps < 80:
            raise KestrelError("the requested bitrate is too low for usable video",
                              "relax --target-size or use a higher target bitrate")
        codec_label = {"libx264": "H.264", "libx265": "HEVC", "libvpx-vp9": "VP9"}[codec]
        plan.headline = (f"Hit {human_bytes(target_bytes)} with 2-pass {codec_label} "
                         f"@ ~{target_kbps:.0f} kbit/s")
    if target_kbps is not None:
        _check_target_codec(codec)
        container_error = preset_mod.validate_container(codec, suffix)
        if container_error:
            raise KestrelError(container_error,
                              "choose a compatible container or drop the bitrate target")
        if not engine.has_encoder(codec):
            raise KestrelError(f"this engine has no {codec} encoder for target sizing",
                              "run `kestrel doctor` or drop the bitrate target")
        if target_bytes is None:
            codec_label = {"libx264": "H.264", "libx265": "HEVC",
                           "libvpx-vp9": "VP9"}[codec]
            mode = "2-pass " if opts.two_pass else ""
            plan.headline = (f"Aim for ~{target_kbps:.0f} kbit/s with {mode}"
                             f"{codec_label}")
        plan = _target_plan(engine, input_path, preset, opts, codec, vf, time_args,
                            post_time_args, duration_s, target_kbps, target_bytes, audio,
                            bool(start or duration is not None
                                 or (opts.speed and opts.speed != 1.0)), plan,
                            extra_media_args=extra_media_args)
    return plan


def _check_target_codec(codec: str) -> None:
    """Refuse codecs that target sizing cannot drive reliably."""
    if codec in ("libx264", "libx265", "libvpx-vp9"):
        return
    if codec.endswith(("_nvenc", "_qsv", "_videotoolbox")):
        raise KestrelError("hardware encoders cannot hit a bitrate or size target",
                          "drop --hw, or drop the target and use --crf")
    raise KestrelError(f"{codec} cannot hit a bitrate or size target",
                      "use a preset based on H.264, HEVC or VP9, or drop the "
                      "target and use --crf")


def _target_plan(engine: Engine, input_path: Path, preset: Preset, opts: ConvertOptions,
                 codec: str, vf: str | None, time_args: list[str],
                 post_time_args: list[str], duration_s: float,
                 target_kbps: float, target_bytes: int | None, audio: dict | None,
                 drop_chapters: bool, base_plan: Plan,
                 extra_media_args: list[str] | None = None) -> Plan:
    output = base_plan.output
    suffix = output.suffix.lower()
    passlog = output.parent / f".kestrel-pass-{os.getpid()}-{uuid.uuid4().hex[:6]}"
    common = [*time_args, "-i", str(input_path), *post_time_args,
              "-map", "0:v:0"]
    if vf:
        common += ["-vf", vf]
    common += ["-c:v", codec, "-b:v", f"{max(1, int(target_kbps))}k",
               "-maxrate", f"{max(1, int(target_kbps * 1.5))}k",
               "-bufsize", f"{max(1, int(target_kbps * 3))}k",
               "-passlogfile", str(passlog)]
    if preset.encoder_preset and codec in ("libx264", "libx265"):
        common += ["-preset", preset.encoder_preset]
    if preset.pix_fmt:
        common += ["-pix_fmt", preset.pix_fmt]
    if opts.speed and opts.speed != 1.0:
        common += ["-fps_mode", "vfr"]
    two_pass = bool(opts.two_pass or target_bytes is not None)
    if two_pass and not (opts.speed and opts.speed != 1.0):
        # Frame-sync "auto" can drop or duplicate different frames in the
        # null first pass and the real muxer. x264 then reads the stats file
        # out of step and fails near the end with an incomplete MB-tree.
        # Pass the same timestamps to both passes: AAC priming (and other
        # negative start times) made ordinary MKVs fail this way.
        common += ["-fps_mode", "passthrough"]
    if two_pass:
        first = [*common, "-pass", "1", "-an", "-f", "null", os.devnull]
        second = [*common, "-pass", "2"]
    else:
        first = None
        second = [*common]
    if audio and not opts.no_audio:
        acodec, abitrate = preset_mod.audio_for_container(preset, suffix)
        if opts.audio_codec:
            acodec = opts.audio_codec
        if opts.audio_bitrate:
            abitrate = opts.audio_bitrate
        if acodec in preset_mod.LOSSLESS_AUDIO and opts.audio_bitrate is None:
            abitrate = None
        second += ["-map", "0:a?", "-c:a", acodec or "aac"]
        if abitrate:
            second += ["-b:a", abitrate]
        af = _audio_filter(opts)
        if af:
            second += ["-af", af]
    else:
        second += ["-an"]
    if extra_media_args:
        second += extra_media_args
    if opts.strip_metadata:
        second += ["-map_metadata", "-1", "-map_chapters", "-1"]
    else:
        second += ["-map_metadata", "0"]
        second += ["-map_chapters", "-1" if drop_chapters else "0"]
    for item in (opts.metadata or []):
        second += ["-metadata", _metadata_tag(item)]
    faststart = opts.faststart if opts.faststart is not None else preset.faststart
    if faststart and suffix in (".mp4", ".mov", ".m4a"):
        second += ["-movflags", "+faststart"]
    second += [*preset_mod.mpeg_ps_muxer_args(suffix), str(output)]
    commands = [first, second] if first else [second]
    weights = [0.45, 0.55] if first else [1.0]
    cleanup = [Path(f"{passlog}-0.log"), Path(f"{passlog}-0.log.mbtree")]
    details = [(name, value) for name, value in base_plan.details if name != "quality"]
    details.append(("rate control",
                    f"{'2-pass' if first else 'single-pass'} {target_kbps:.0f} kbit/s"))
    if target_bytes is not None:
        details.append(("target", human_bytes(target_bytes)))
    return Plan(commands, weights, output, base_plan.duration_us, base_plan.headline,
                details, target_bytes=target_bytes, cleanup=cleanup,
                preset_name=base_plan.preset_name,
                warnings=list(base_plan.warnings),
                expect_video=base_plan.expect_video,
                expect_audio=base_plan.expect_audio)


def _validate_log_destination(path: Path | None) -> None:
    """Catch a log path that cannot become a file before any encoding starts."""
    if path is None:
        return
    if path.exists() and path.is_dir():
        raise KestrelError(f"log path is a folder: {path}",
                          "choose a file name such as run.json, or drop --log")
    if not path.is_file() and (path.exists() or path.is_symlink()):
        # A pipe or device would block or swallow the log, and a dangling
        # symlink would make write_text create a file at its target.
        raise KestrelError(f"log path is not a regular file: {path}",
                          "choose a file name such as run.json, or drop --log")
    if path.parent.exists() and not path.parent.is_dir():
        raise KestrelError(f"log folder is a file: {path.parent}",
                          "choose a different --log path, or drop --log")


def _verify_streams(engine: Engine, path: Path, plan: Plan,
                    opts: ConvertOptions | None = None) -> None:
    """Refuse a successful exit whose file lost an expected track.

    An input without a seek index can decode zero video frames for the
    requested window while audio still writes, so the engine exits 0 and the
    file is not empty. Reading the finished file back catches that instead of
    publishing a silently sound-only result.
    """
    if not (plan.expect_video or plan.expect_audio):
        return
    try:
        info = summarize(engine, path)
    except KestrelError as exc:
        raise KestrelError(
            "the encode finished but its output could not be read back",
            "check the input with `kestrel probe` and try again") from exc
    missing = []
    if plan.expect_video and not info.get("video"):
        missing.append("video")
    if plan.expect_audio and not info.get("audio"):
        missing.append("audio")
    if missing:
        joined = " and ".join(missing)
        hint = ("the requested window could not be decoded; try a different "
                "--start/--duration, or re-encode the source first")
        # A low --fps can finish successfully yet write no video packets.
        # Blaming the window sends the user to the wrong flag.
        fps: float | None = None
        if opts is not None and opts.fps is not None:
            try:
                fps = float(opts.fps)
            except (TypeError, ValueError, OverflowError):
                fps = None
        if ("video" in missing and fps is not None and math.isfinite(fps)
                and fps > 0 and plan.duration_us
                and fps * plan.duration_us < 1_000_000):
            hint = ("at this --fps the window contains less than one video "
                    "frame; raise --fps or lengthen --duration")
        raise KestrelError(
            f"the encode produced a file without its {joined} track", hint)


def _execute(engine: Engine, plan: Plan, opts: ConvertOptions, palette: Palette,
             silent: bool = False, on_progress=None) -> dict:
    output = plan.output
    if output.is_dir():
        raise KestrelError(
            f"output path is a folder: {output}",
            "rename or remove the folder, or choose a different output name")
    if output.exists() and not output.is_file():
        # A pipe, socket or device can look like a file by name. Replacing it
        # would silently break whatever is using it, so --force only ever
        # replaces ordinary files.
        raise KestrelError(
            f"output path is not a regular file: {output}",
            "remove the special file, or choose a different output name")
    if output.exists() and not opts.force:
        raise KestrelError(f"{output} already exists",
                          "choose another name with -o, or pass --force to replace it")
    resolved_output = safe_resolve(output)
    for source in opts.inputs:
        if resolved_output == safe_resolve(Path(source)):
            raise KestrelError("input and output are the same file",
                              "pick another output name")
    if opts.subtitle_file:
        # An external subtitle file is an input too: burning it into the
        # output must not consume the only copy, even with --force.
        if resolved_output == safe_resolve(expand_user(opts.subtitle_file)):
            raise KestrelError("input and output are the same file",
                              "pick another output name so the subtitle file is kept")
    # A dry run validates the destination but does not create it: previewing
    # must leave the filesystem unchanged.
    ensure_dir(output.parent, create=not opts.dry_run)
    if opts.dry_run:
        if not opts.json and not opts.quiet:
            for command in plan.commands:
                print(shell_join(engine.build_command(command)))
        preview = {"dry_run": True, "output": str(output),
                   "commands": [engine.build_command(command) for command in plan.commands],
                   "details": plan.details}
        if plan.warnings:
            preview["warnings"] = list(plan.warnings)
        return preview

    tmp = temp_output(output)
    commands: list[list[str]] = []
    for command in plan.commands:
        if command[-1] == str(output):
            commands.append(command[:-1] + [str(tmp)])
        else:
            commands.append(command)
    started = time.monotonic()
    report_mode = "none" if silent or opts.json or opts.quiet else opts.progress
    # A speed change shortens the file; progress compares against the
    # duration actually being written, not the source window.
    progress_us = int(plan.duration_us / (opts.speed or 1.0)) if plan.duration_us else 0
    reporter = Reporter(report_mode, progress_us, palette=palette)
    reporter.start(engine.build_command(commands[-1]), str(output))
    try:
        for index, (command, weight) in enumerate(zip(commands, plan.weights)):
            base = sum(plan.weights[:index])
            stage = f"pass{index + 1}" if len(commands) > 1 else "encode"

            def callback(update, base=base, weight=weight, stage=stage):
                scaled = base * 100.0 + (update.percent or 0.0) / 100.0 * weight * 100.0
                update.percent = scaled
                update.stage = stage
                if on_progress:
                    on_progress(scaled, update, index + 1, len(commands))
                reporter.update(update, stage=stage, percent=scaled)

            engine.run(command, total_us=progress_us, on_progress=callback,
                       stage=stage, progress=(report_mode != "none"))
        elapsed = time.monotonic() - started
        if not tmp.exists() or tmp.stat().st_size == 0:
            raise KestrelError("the engine reported success but produced no output",
                              "the input may be empty; try `kestrel probe`")
        _verify_streams(engine, tmp, plan, opts)
        try:
            tmp.replace(output)
        except OSError as exc:
            # A folder, permission change or removal at the destination while
            # the encode was running must not escape as a traceback.
            raise KestrelError(
                f"cannot write {output}: {exc.strerror or exc}",
                "the output path changed during encoding; check the folder and try again",
            ) from None
        reporter.finish(True)
    except BaseException:
        # Also covers Ctrl-C: never leave a partial .kestrel-*.mp4 behind.
        reporter.finish(False)
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        raise
    finally:
        for leftover in plan.cleanup:
            try:
                leftover.unlink()
            except OSError:
                pass

    try:
        written = output.stat().st_size
    except OSError as exc:
        # The replace succeeded, but another process may have moved or
        # removed the finished file before it could be measured. Report that
        # instead of leaking a bare FileNotFoundError traceback.
        raise KestrelError(
            f"cannot read the finished output {output}: {exc.strerror or exc}",
            "the file was moved or removed as the run finished; check the "
            "output folder") from None
    result = {
        "input": str(opts.inputs[0]) if len(opts.inputs) == 1 else None,
        "output": str(output),
        "size": written,
        "size_human": human_bytes(written),
        "seconds": round(elapsed, 2),
        "headline": plan.headline,
        "preset": plan.preset_name or opts.preset,
        "quality": opts.quality,
        "target": plan.target_bytes,
    }
    if plan.warnings:
        result["warnings"] = list(plan.warnings)
    try:
        after = summarize(engine, output)
        result["duration"] = after.get("duration")
        result["video"] = after.get("video")
        result["audio"] = after.get("audio")
        if result["duration"] and plan.duration_us:
            speed = (plan.duration_us / 1e6) / max(elapsed, 0.001)
            result["speed"] = round(speed, 2)
    except KestrelError:
        pass
    if plan.target_bytes:
        # A size target is a ceiling; undershooting is fine, minor container
        # overhead is tolerated.
        result["target_hit"] = result["size"] <= plan.target_bytes * 1.10
    if opts.log_file:
        try:
            # Check again right before writing: the log path may have been
            # replaced by a pipe during a long encode.
            _validate_log_destination(opts.log_file)
            ensure_dir(opts.log_file.parent, "log folder")
            opts.log_file.write_text(json.dumps(result, indent=2) + "\n",
                                     encoding="utf-8")
        except KestrelError as exc:
            raise KestrelError(
                f"media written to {output}, but the run log could not be saved: "
                f"{exc.message}",
                exc.hint or "choose a writable --log path, or drop --log") from None
        except OSError as exc:
            raise KestrelError(
                f"media written to {output}, but the run log could not be saved: "
                f"{exc.strerror or exc}",
                "choose a writable --log path, or drop --log") from None
    return result


def _print_plan(engine: Engine, plan: Plan, palette: Palette, explain: bool = False) -> None:
    print(f"  {palette.dim('→')} {plan.output}")
    print(f"  {palette.dim(plan.headline)}")
    for key, value in plan.details:
        print(f"    {palette.dim(key.ljust(12))} {value}")
    if explain:
        print()
        print(palette.bold("  Engine command"))
        for command in plan.commands:
            full = engine.build_command(command)
            print("   ", palette.dim(shell_join(full)))
        print()
        print(palette.dim("  Flags that matter:"))
        print(f"    {palette.amber('-c:v')} encoder     {palette.amber('-crf')} quality (lower is better)")
        print(f"    {palette.amber('-preset')} speed    {palette.amber('-movflags +faststart')} web-friendly MP4")
        print(f"    {palette.amber('-map')} streams      {palette.amber('-map_metadata')} tags/chapters")


def _same_path(left: Path, right: Path) -> bool:
    try:
        if left.exists() and right.exists() and os.path.samefile(left, right):
            return True
    except OSError:
        pass
    return safe_resolve(left) == safe_resolve(right)


def _available_output(candidate: Path, source: Path, used: set[str]) -> Path:
    """Pick a sibling name when two inputs would produce the same output."""
    if str(safe_resolve(candidate)) not in used:
        return candidate
    tag = source.suffix.lstrip(".").lower() or "source"
    tagged = candidate.with_name(f"{candidate.stem}-{tag}{candidate.suffix}")
    counter = 2
    while str(safe_resolve(tagged)) in used:
        tagged = candidate.with_name(f"{candidate.stem}-{tag}-{counter}{candidate.suffix}")
        counter += 1
    return tagged


def run(engine: Engine, opts: ConvertOptions, palette: Palette) -> int:
    if opts.quality not in preset_mod.QUALITY_CHOICES:
        raise KestrelError(f"unknown quality {opts.quality!r}", "choose high, balanced or small")
    if not opts.inputs:
        raise KestrelError("no input files", "usage: kestrel convert INPUT [-o OUTPUT] --preset web")
    if opts.output and opts.outdir:
        raise KestrelError("-o and --outdir cannot be combined",
                          "use -o for one output, or --outdir for generated names")
    for path in opts.inputs:
        if not path.exists():
            raise KestrelError(f"no such file: {path}", "check the path and quote names with spaces")
    if (len(opts.inputs) > 1 and opts.output and not opts.outdir
            and not opts.output_is_dir and not opts.output.is_dir()):
        raise KestrelError("several inputs need an output folder",
                          "use --outdir DIR or pass a directory to -o")
    if opts.speed is not None and not (0.25 <= opts.speed <= 4.0):
        raise KestrelError("--speed must be between 0.25 and 4", "use 0.5 for half speed or 2 for double")
    _validate_log_destination(opts.log_file)

    results: list[dict] = []
    used_outputs: set[str] = set()
    jobs: list[tuple[Path, Preset, Path]] = []
    for input_path in opts.inputs:
        try:
            preset = preset_mod.get(opts.preset)
        except KeyError as exc:
            raise KestrelError(exc.args[0],
                              f"available presets: {', '.join(preset_mod.names())}") from None
        if preset.name == "auto":
            preset = resolve_auto(engine, input_path, opts)
        provisional = _output_for(input_path, preset, opts)
        chosen = _available_output(provisional, input_path, used_outputs)
        # A generated name can land on a different input (for example
        # a.mov and a.mp4 sharing an --outdir). --force must never turn that
        # into silent data loss. An explicit -o file keeps its own, more
        # specific same-file check in _execute.
        explicit_file = bool(opts.output and not opts.output_is_dir
                             and not opts.output.is_dir())
        if not explicit_file:
            for source in opts.inputs:
                if _same_path(source, chosen):
                    raise KestrelError(
                        f"generated output {chosen} would overwrite input {source}",
                        "choose a separate --outdir, or rename one of the inputs")
        used_outputs.add(str(safe_resolve(chosen)))
        jobs.append((input_path, preset, chosen))

    if opts.log_file is not None:
        # The log is written after the media, so a colliding path would turn
        # a source (or the fresh output) into JSON. Check every job before
        # the first byte is encoded.
        for source in opts.inputs:
            if _same_path(source, opts.log_file):
                raise KestrelError(
                    f"log path would overwrite input {source}",
                    "choose another --log path, or drop --log")
        if opts.subtitle_file and _same_path(Path(opts.subtitle_file), opts.log_file):
            raise KestrelError(
                "log path would overwrite the subtitle file",
                "choose another --log path, or drop --log")
        for _, _, chosen in jobs:
            if _same_path(chosen, opts.log_file):
                raise KestrelError(
                    f"log path is the same as the output: {chosen}",
                    "choose another --log path, or drop --log")
        # A run log describes one output. With several inputs each job would
        # write the same file and only the last record would survive, so
        # refuse rather than silently discarding the other runs. Check the
        # more specific collisions above first, since they name the file at
        # risk.
        if len(opts.inputs) > 1:
            raise KestrelError(
                "--log records one run, but several inputs were given",
                "run each input separately, or use `kestrel batch` for a "
                "combined manifest")

    for input_path, preset, chosen in jobs:
        local_opts = replace(opts, inputs=[input_path], output=chosen,
                             output_is_dir=False)
        plan = build_plan(engine, input_path, preset, local_opts)
        if not opts.json and not opts.quiet:
            if len(opts.inputs) > 1:
                print(f"\n{palette.bold(input_path.name)}")
            if opts.explain or opts.dry_run:
                _print_plan(engine, plan, palette, explain=opts.explain)
            else:
                print(f"  {palette.dim('→')} {plan.output}", flush=True)
                print(f"  {palette.dim(plan.headline)}", flush=True)
        if plan.warnings and not opts.quiet:
            stream = sys.stderr if opts.json else sys.stdout
            for message in plan.warnings:
                print(palette.amber(f"  warning: {message}"), file=stream)
        result = _execute(engine, plan, local_opts, palette)
        results.append(result)
        if opts.json or opts.quiet or result.get("dry_run"):
            continue
        print(
            f"  {palette.green('✓')} done in {result['seconds']:.1f}s"
            f"  {palette.dim('·')} {result['size_human']}"
            + (f"  {palette.dim('·')} {result.get('speed', 0):.2f}× realtime" if result.get("speed") else "")
        )
        if result.get("target"):
            delta = (result["size"] - result["target"]) / result["target"] * 100
            print(f"  {palette.dim('target')} {human_bytes(result['target'])}  {palette.green('hit') if result.get('target_hit') else palette.amber(f'{delta:+.1f}%')}")

    if opts.json:
        print(json.dumps(results if len(results) > 1 else results[0], indent=2, ensure_ascii=False))
    elif not opts.quiet and not opts.dry_run and len(results) == 1 and results[0].get("size"):
        print(f"\n  {palette.amber(BRAND)} {palette.dim('·')} {results[0]['size_human']} written")
    return 0
