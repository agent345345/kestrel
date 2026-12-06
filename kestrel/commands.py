"""Intent-first commands that sit on top of the conversion engine.

Everything here is deliberately engine-agnostic: a command builds an argument
list, runs it through the same progress/error/atomic-write path, and returns a
JSON-friendly result.
"""

from __future__ import annotations

import bisect
import json
import math
import os
import re
import shutil
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field, replace
from pathlib import Path

from . import presets as preset_mod
from .convert import (
    ConvertOptions,
    _available_output,
    _execute,
    _parse_bitrate,
    _resolution_override,
    _seek_after_input,
    _time_arg,
    _tonemap_filter,
    _valid_bitrate,
    _valid_lufs,
    build_plan,
    resolve_auto,
)
from .engine import Engine, KestrelError, ensure_dir
from .presets import Preset, get_checked, names as preset_names
from .probe import summarize
from .progress import Reporter, Spinner
from .subtitles import subtitle_copy_args as _subtitle_copy_args
from .util import (
    ATTACHMENT_CONTAINERS,
    CHAPTER_CONTAINERS,
    COVER_ART_CONTAINERS,
    MAX_STILL_GIF_FRAMES,
    MAX_VIDEO_BITRATE_KBPS,
    Palette,
    atomic_write_text,
    default_output,
    ensure_even,
    expand_user,
    ffconcat_quote,
    filter_option_value,
    has_real_video,
    human_bytes,
    human_duration,
    is_still_image,
    parse_size,
    parse_time,
    safe_resolve,
    shell_join,
    temp_output,
)

MEDIA_EXTENSIONS = {
    ".mp4", ".m4v", ".mov", ".mkv", ".webm", ".avi", ".wmv", ".flv", ".ts",
    ".m2ts", ".mpg", ".mpeg", ".ogv", ".3gp", ".mts", ".mxf", ".gif", ".jpg",
    ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".mp3", ".wav", ".flac",
    ".ogg", ".opus", ".m4a", ".aac", ".wma", ".aiff", ".aif", ".mka",
}


def _reencode_suffix(input_path: Path, preset_name: str) -> str:
    """Pick a writable container when a generated name would be refused.

    Stream copy may keep any input container, but conversion only writes the
    codecs in ``CONTAINER_CODECS``. A ``.ts``/``.m2ts`` source would otherwise
    give build_plan an output extension it refuses.
    """
    suffix = input_path.suffix.lower()
    if suffix in preset_mod.CONTAINER_CODECS:
        return suffix
    if not preset_name or preset_name == "auto":
        return ".mp4"
    return get_checked(preset_name).container


def _output_path(input_path: Path, output: Path | None, suffix: str, tag: str,
                 output_is_dir: bool = False) -> Path:
    if output:
        out = expand_user(output)
        if output_is_dir or out.is_dir():
            return out / f"{input_path.stem}{tag}{suffix}"
        return out
    if tag:
        return input_path.with_name(f"{input_path.stem}{tag}{suffix}")
    candidate = input_path.with_name(f"{input_path.stem}{suffix}")
    # Never choose the input itself as the default.  This matters for
    # `kestrel gif anim.gif` and `kestrel audio song.m4a`; a different
    # extension such as clip.mp4 -> clip.gif keeps the plain name.
    if _same_file(input_path, candidate):
        return default_output(input_path, suffix)
    return candidate


def _validate_multi_output(inputs: list[Path], output: Path | None,
                           output_is_dir: bool = False) -> None:
    """Several inputs need a real folder, not one file that would be overwritten."""
    if (len(inputs) > 1 and output is not None and not output_is_dir
            and not output.is_dir()):
        raise KestrelError("several inputs need an output folder",
                          "pass an existing folder to -o, or run one file at a time")


def _same_file(left: Path, right: Path) -> bool:
    try:
        if left.exists() and right.exists() and os.path.samefile(left, right):
            return True
    except OSError:
        pass
    return safe_resolve(left) == safe_resolve(right)


def _refuse_input_overwrite(inputs: list[Path], output: Path) -> None:
    """Never let an output replace one of its sources, even with --force."""
    for source in inputs:
        if _same_file(Path(source), output):
            raise KestrelError("input and output are the same file",
                              "pick another output name or folder")


def _window(start: str | None, end: str | None, duration: str | None) -> tuple[float, float | None, list[str]]:
    if end is not None and duration is not None:
        raise KestrelError("--end and --duration cannot be combined",
                          "use --end for a stop time, or --duration for a length")
    start_s = _time_arg(start, "--start") if start is not None else 0.0
    duration_s = _time_arg(duration, "--duration") if duration is not None else None
    end_s = _time_arg(end, "--end") if end is not None else None
    if duration_s is None and end_s is not None:
        duration_s = max(0.0, end_s - start_s)
    if duration_s is not None and duration_s <= 0:
        raise KestrelError("the trim window is empty", "check --start/--end/--duration")
    if duration_s is not None and duration_s < 0.001:
        # A sub-millisecond window has no useful frame. Worse, it used to
        # format as `-t 0.000000`; before -i FFmpeg reads that as "no limit",
        # so `gif --duration 0.0000001` encoded the whole clip, while a tiny
        # audio window could produce a file with no samples at all. Refuse
        # the window instead of writing the wrong file.
        raise KestrelError(
            "the selected window is shorter than 1 millisecond",
            "use at least 0.001 seconds so the engine has a frame to keep")
    args: list[str] = []
    if start_s:
        args += ["-ss", f"{start_s:.6f}"]
    if duration_s is not None:
        args += ["-t", f"{duration_s:.6f}"]
    return start_s, duration_s, args


def _check_start(start: float, info: dict, name: str) -> None:
    """Reject a start past the end instead of emitting an empty or full file."""
    clip_duration = info.get("duration") or 0.0
    if start and clip_duration and start >= clip_duration:
        raise KestrelError(
            f"start {start:g}s is beyond the end of {name} ({clip_duration:g}s)",
            "choose a start inside the clip or reset it to 0")


def _input_info(engine: Engine, path: Path, probe_info: dict | None = None) -> dict:
    """Probe a real file, or reuse a plan's report for an unwritten output.

    Recipe dry runs chain steps whose intermediate files do not exist yet;
    the previous step's probe report is a good enough stand-in for planning.
    """
    if probe_info is not None:
        return probe_info
    if not path.exists():
        raise KestrelError(f"no such file: {path}", "check the path and try again")
    if not path.is_file():
        # A FIFO or device node would block the probe or the encode forever,
        # so refuse it up front with the same message used for folders.
        raise KestrelError(f"not a media file: {path}",
                          "pass a media file, not a folder, pipe or device")
    return summarize(engine, path)


def _run_engine(engine: Engine, args: list[str], total_us: int, palette: Palette,
                mode: str = "auto", label: str = "encode") -> object:
    reporter = Reporter(mode, total_us, label=label, palette=palette)
    reporter.start(engine.build_command(args))
    result = engine.run(
        args, total_us=total_us or None,
        on_progress=lambda update: reporter.update(update),
        stage=label, progress=(reporter.mode != "none"),
    )
    reporter.finish(True)
    return result


def _atomic_run(engine: Engine, args: list[str], output: Path, total_us: int,
                palette: Palette, force: bool, mode: str = "auto") -> object:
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
    if output.exists() and not force:
        raise KestrelError(f"{output} already exists",
                          "choose another name, or pass --force to replace it")
    ensure_dir(output.parent)
    tmp = temp_output(output)
    command = args[:-1] + [str(tmp)]
    try:
        result = _run_engine(engine, command, total_us, palette, mode)
        if not tmp.exists() or tmp.stat().st_size == 0:
            raise KestrelError("the engine produced no output", "check the input with `kestrel probe`")
        try:
            tmp.replace(output)
        except OSError as exc:
            # Another process can replace the destination with a folder or
            # remove the folder while a long encode runs. os.replace then
            # raises a bare OSError; report the changed path instead.
            raise KestrelError(
                f"cannot write {output}: {exc.strerror or exc}",
                "the output path changed during encoding; check the folder and try again",
            ) from None
        return result
    except BaseException as exc:
        # Also covers Ctrl-C: never leave a partial .kestrel-*.mp4 behind.
        try:
            tmp.unlink()
        except OSError:
            pass
        if isinstance(exc, KestrelError):
            friendly = _muxer_error(exc.message, exc.log, output.suffix)
            if friendly:
                raise KestrelError(friendly,
                                   _stream_copy_hint(output.suffix),
                                   log=exc.log) from None
        raise


def _duration_us(info: dict, start: float, duration: float | None) -> int:
    total = info.get("duration") or 0.0
    remaining = max(0.0, total - start)
    if duration is not None:
        total = min(duration, remaining) if total else duration
    else:
        total = remaining
    return int(total * 1_000_000)


# --------------------------------------------------------------------------
# trim
# --------------------------------------------------------------------------
@dataclass
class TrimOptions:
    inputs: list[Path]
    output: Path | None = None
    output_is_dir: bool = False
    start: str | None = None
    end: str | None = None
    duration: str | None = None
    copy: bool = True
    preset: str = "auto"
    quality: str = "balanced"
    tonemap: bool = False
    force: bool = False
    dry_run: bool = False
    json: bool = False
    quiet: bool = False
    progress: str = "auto"


def _chapter_track_indices(streams: list) -> set[int]:
    """Return stream indices used only to store chapter markers.

    MP4 keeps chapters in an extra ``bin_data`` track whose handler is
    ``SubtitleHandler``. That track is redundant with FFmpeg's chapter list
    and cannot be copied into Matroska; dropping it while keeping
    ``-map_chapters 0`` preserves the chapters themselves.
    """
    found: set[int] = set()
    for stream in streams:
        if not isinstance(stream, dict) or stream.get("codec_type") != "data":
            continue
        tags = stream.get("tags")
        handler = tags.get("handler_name") if isinstance(tags, dict) else None
        label = str(handler or "").lower()
        index = stream.get("index")
        # QuickTime stores chapters in a 'text' sample-entry data track;
        # FFmpeg also labels the handler "SubtitleHandler". Accept either so
        # a file remuxed through another tool is still recognised.
        chapter_like = (stream.get("codec_tag_string") == "text"
                        or "subtitle" in label or "chapter" in label)
        if chapter_like and isinstance(index, int):
            found.add(index)
    return found


def _is_attached_pic(stream: dict) -> bool:
    disposition = stream.get("disposition")
    return (bool(disposition.get("attached_pic"))
            if isinstance(disposition, dict) else False)


def _trim_copy_report(engine: Engine, output: Path, requested: float,
                      start: float, info: dict) -> dict:
    """Describe how a keyframe-aligned cut compared with the request.

    A stream-copy seek can only begin at a keyframe, so a cut may include
    picture from before --start. This used to be visible only in the output
    duration. Report it explicitly, and keep the JSON result machine-readable.
    """
    if not start or requested <= 0 or not has_real_video(info):
        return {}
    try:
        made = summarize(engine, output)
    except KestrelError:
        # The copy itself succeeded. A failed follow-up probe should not turn
        # that success into an error; it only means the comparison is unknown.
        return {}
    actual = made.get("duration")
    if (not isinstance(actual, (int, float)) or isinstance(actual, bool)
            or not math.isfinite(actual)):
        return {}
    actual = float(actual)
    result: dict = {"duration": round(actual, 6),
                    "requested_duration": round(requested, 6)}
    preroll = actual - requested
    if preroll > 0.15:
        result["preroll"] = round(preroll, 6)
        result["warnings"] = [
            f"stream copy starts at an earlier keyframe, so this cut runs "
            f"{actual:.2f}s instead of {requested:.2f}s; pass --reencode "
            "for an exact cut"]
    return result


def _window_stream_map(engine: Engine, path: Path,
                       keep_cover: bool = True,
                       keep_attachments: bool = False) -> list[str]:
    """Map picture, sound, subtitles and supported attachments for a cut.

    The separate MP4 chapter track is removed by selecting stream types.
    Other data tracks carry real information (timecode, telemetry) that a cut
    cannot retime reliably, so refuse them instead of losing them silently.
    When the destination cannot store cover art, map streams by index and
    leave attached pictures out instead of turning them into a video track.
    Font and file attachments are copied only into containers that can store
    them; callers warn when a cut has to drop them.
    """
    doc = engine.probe_json(path)
    streams = doc.get("streams")
    if not isinstance(streams, list):
        streams = []
    chapters = _chapter_track_indices(streams)
    for stream in streams:
        if not isinstance(stream, dict) or stream.get("codec_type") != "data":
            continue
        if stream.get("index") in chapters:
            continue
        codec = stream.get("codec_name") or "data"
        raise KestrelError(
            f"{path.name} has a {codec} data track, which a time-window cut "
            "cannot carry",
            "use --reencode to rebuild the output from picture and sound")
    if keep_cover:
        args = ["-map", "0:v?", "-map", "0:a?", "-map", "0:s?"]
        if keep_attachments:
            args += ["-map", "0:t?"]
        return args
    wanted = {"video", "audio", "subtitle"}
    if keep_attachments:
        wanted.add("attachment")
    args: list[str] = []
    for stream in streams:
        if not isinstance(stream, dict):
            continue
        kind = stream.get("codec_type")
        index = stream.get("index")
        if kind not in wanted:
            continue
        if not isinstance(index, int) or isinstance(index, bool):
            continue
        if kind == "video" and _is_attached_pic(stream):
            continue
        args += ["-map", f"0:{index}"]
    if args:
        return args
    fallback = ["-map", "0:a?", "-map", "0:s?"]
    if keep_attachments:
        fallback += ["-map", "0:t?"]
    return fallback


def _full_stream_map(engine: Engine, path: Path,
                     keep_cover: bool = True,
                     keep_attachments: bool = True) -> list[str]:
    """Map a whole-file remux, dropping only the redundant chapter track.

    Mapping ``0`` copies the MP4 chapter track as a data stream, which makes
    Matroska muxing fail even though the chapters themselves could be written
    as metadata. Select every real stream by index instead. Cover art is left
    out when the destination container cannot store it as album art, and
    attachments are left out when the container cannot store them either.
    """
    doc = engine.probe_json(path)
    streams = doc.get("streams")
    if not isinstance(streams, list):
        return ["-map", "0"]
    chapters = _chapter_track_indices(streams)
    if not chapters and keep_cover and keep_attachments:
        return ["-map", "0"]
    args: list[str] = []
    for stream in streams:
        if not isinstance(stream, dict):
            continue
        index = stream.get("index")
        if not isinstance(index, int) or index in chapters:
            continue
        if not keep_cover and stream.get("codec_type") == "video" \
                and _is_attached_pic(stream):
            continue
        if not keep_attachments and stream.get("codec_type") == "attachment":
            continue
        args += ["-map", f"0:{index}"]
    return args or ["-map", "0"]


_AIFF_COPY_AUDIO = {
    # AIFF stores big-endian PCM; 16-bit little-endian is also written as
    # AIFF-C sowt. The muxer accepts these layouts but writes an unreadable
    # header for 24/32-bit little-endian and float samples, so those stay out.
    "pcm_s16le", "pcm_s16be", "pcm_s24be", "pcm_s32be", "pcm_f32be",
    "pcm_f64be", "pcm_s8", "pcm_u8", "pcm_alaw", "pcm_mulaw",
}

_MKA_COPY_AUDIO = {
    # Matroska audio is the universal audio container. The generic table only
    # named the codecs used by Kestrel's own presets, so cutting an AC-3,
    # DTS, TrueHD or 32-bit PCM track out of an MKV was refused even though
    # the Matroska muxer writes and reads all of them. This list was measured
    # against the bundled engine; adpcm_swf is left out because Matroska
    # accepts it but produces a file the decoder cannot read.
    "aac", "alac", "ac3", "eac3", "dts", "truehd", "flac", "mp2", "mp3",
    "opus", "vorbis", "speex", "tta", "wavpack",
    "wmav1", "wmav2", "wmapro", "wmalossless",
    "adpcm_ms", "adpcm_ima_wav", "adpcm_yamaha",
    # Integer 16/24-bit PCM works in either byte order, and 32-bit big-endian
    # is tagged too; big-endian 64-bit/float and signed 8-bit PCM have no
    # Matroska WAV tag, so they are refused before the muxer sees them.
    "pcm_s16le", "pcm_s16be", "pcm_s24le", "pcm_s24be",
    "pcm_s32le", "pcm_s32be", "pcm_s64le",
    "pcm_f32le", "pcm_f64le", "pcm_u8", "pcm_alaw", "pcm_mulaw",
}


def _stream_copy_problem(info: dict, suffix: str) -> str | None:
    """Explain why a stream copy cannot target this container, before FFmpeg fails."""
    suffix = suffix.lower()
    video = (info.get("video") or {}).get("codec") if has_real_video(info) else None
    audio = (info.get("audio") or {}).get("codec")
    audio_codecs = {str(track.get("codec")) for track in
                    (info.get("audio_tracks") or [])
                    if isinstance(track, dict) and track.get("codec")}
    if not audio_codecs and audio:
        audio_codecs = {str(audio)}
    if suffix in {".gif", ".jpg", ".jpeg", ".png", ".webp"}:
        if not video:
            return f"stream copy cannot make a {suffix} file without a video track"
        return f"stream copy cannot turn a {video} video into a {suffix} file"
    if suffix in preset_mod.AUDIO_ONLY_SUFFIXES:
        if video:
            return f"stream copy cannot put a video track in a {suffix} file"
        allowed = {
            ".mp3": {"mp3"}, ".m4a": {"aac", "alac"}, ".aac": {"aac"},
            ".flac": {"flac"},
            # WAV is the native home of every little-endian PCM sample
            # format its muxer accepts, not just 16/24/32-bit integers.
            ".wav": {"pcm_s16le", "pcm_s24le", "pcm_s32le", "pcm_f32le",
                     "pcm_f64le", "pcm_u8", "pcm_alaw", "pcm_mulaw"},
            ".ogg": {"opus", "vorbis"}, ".opus": {"opus"},
            # WMA is the native audio of the ASF/WMA container family.
            ".wma": {"wmav1", "wmav2", "wmapro", "wmalossless"},
            ".aif": _AIFF_COPY_AUDIO, ".aiff": _AIFF_COPY_AUDIO,
            ".mka": _MKA_COPY_AUDIO,
        }.get(suffix)
        if allowed is not None:
            # Check every track, not just the first: a second unsupported
            # track otherwise reached the muxer and produced a generic error.
            for codec in sorted(audio_codecs):
                if codec not in allowed:
                    return (f"stream copy cannot put {codec} audio in a "
                            f"{suffix} file")
    if suffix == ".webm":
        if video and video not in ("vp8", "vp9", "av1"):
            return f"WebM stream copy needs VP8, VP9 or AV1 video, not {video}"
        unsupported = sorted(audio_codecs - {"opus", "vorbis"})
        if unsupported:
            return (f"WebM stream copy needs Opus or Vorbis audio, not "
                    f"{unsupported[0]}")
    if video:
        # MPEG-PS, Ogg and MXF only carry a narrow codec set. Their muxers
        # used to fail with a raw "Could not write header" or "Unsupported
        # codec id" after the output was created.
        problem = preset_mod.stream_copy_codec_error(video, audio_codecs, suffix)
        if problem:
            return problem
    pure_audio = {".mp3", ".m4a", ".aac", ".flac", ".wav", ".ogg", ".opus",
                  ".wma", ".aif", ".aiff", ".mka"}
    if not video and audio_codecs and suffix not in pure_audio:
        # Audio-only copies keep the source codec, so the destination must
        # hold that codec. Checking only the extension let Opus, AAC or FLAC
        # reach an MPEG-PS/ASF/MXF/AIFF muxer, which failed with a raw
        # "Could not write header" after the output was created.
        for codec in sorted(audio_codecs):
            if suffix == ".mkv":
                # An audio-only .mkv is the same Matroska muxer as .mka.
                # AUDIO_IN_CONTAINERS[".mkv"] lists the narrower encoders
                # Kestrel's own presets choose, not the container's limit.
                if codec not in _MKA_COPY_AUDIO:
                    return (f"stream copy cannot put {codec} audio in a "
                            ".mkv file")
                continue
            problem = preset_mod.copy_audio_problem(codec, suffix)
            if problem:
                return problem
    return None


def _stream_copy_hint(suffix: str) -> str:
    """Suggest a remedy that can actually write the requested container."""
    if suffix.lower() in preset_mod.CONTAINER_CODECS:
        return ("use --reencode to normalise the streams, or choose an output "
                "extension that matches the inputs")
    return ("use --reencode to normalise the streams, or choose a container "
            "that holds the source codec")


# Muxer failures that can still slip past the static policy: for example a
# valid HEVC track and a valid MPEG audio track that the ASF muxer cannot
# combine.  Keep the engine log for --verbose, but show a Kestrel message
# instead of FFmpeg's "Could not write header" line.
_MUXER_ERRORS = (
    (re.compile(r"Could not find tag for codec (\S+) in stream", re.I),
     "{0} cannot be stored in a {suffix} file"),
    (re.compile(r"Unsupported codec id in stream", re.I),
     "the output container cannot hold one of the source codecs"),
    (re.compile(r"could not find essence container", re.I),
     "the output container cannot hold one of the source codecs"),
    (re.compile(r"Could not write header \(incorrect codec parameters", re.I),
     "the output container cannot hold the source codecs"),
    (re.compile(r"only supported in MP4", re.I),
     "this codec is only supported in an MP4 container"),
    (re.compile(r"Unsupported audio codec[^\n]*Must be one of", re.I),
     "the output container does not accept this audio codec"),
    (re.compile(r"does not support sample rate", re.I),
     "the output container does not accept this audio sample rate"),
    (re.compile(r"Video codec (\S+) not compatible with", re.I),
     "{0} video cannot be stored in a {suffix} file"),
)


def _muxer_error(message: str, log: str, suffix: str) -> str | None:
    text = "\n".join(part for part in (message, log) if part)
    for pattern, template in _MUXER_ERRORS:
        match = pattern.search(text)
        if match:
            codec = match.group(1) if match.groups() else ""
            return template.format(codec, suffix=suffix.lower())
    return None


def _plain_audio(info: dict) -> bool:
    """True for a sound-only input with no embedded cover art."""
    video = info.get("video") or {}
    return (bool(info.get("audio")) and not has_real_video(info)
            and not bool(video.get("attached_pic")))


def _stream_copy_window_problem(info: dict, suffix: str) -> str | None:
    """Explain why a shortened stream copy cannot describe itself correctly."""
    if (not has_real_video(info) and info.get("audio")
            and suffix.lower() == ".flac"):
        # The FLAC muxer keeps the source STREAMINFO total-sample count when
        # packets are copied, so a 1 s cut still reports the original length.
        # Re-encoding FLAC is lossless and writes a truthful header.
        return ("FLAC stream copy keeps the source duration in the file header, "
                "so a cut would report the wrong length")
    return None


def _reordered_keyframe_at(marks: list[tuple[float, float]],
                           target: float) -> bool:
    """True when the keyframe at ``target`` decodes before it is presented.

    Codecs with leading pictures (open-GOP HEVC, for example) store a
    keyframe's decode timestamp before its presentation timestamp. A stream
    copy seeks by timestamp, so starting at the keyframe's presentation time
    skips the keyframe in decode order: the picture breaks up or starts late
    while the sound begins at the seek point. There is no copy-time option
    that realigns both streams, so callers refuse the cut and offer a
    re-encode.
    """
    for presented, decoded in marks:
        if abs(presented - target) <= 1e-3:
            return decoded < presented - 1e-3
    return False


def trim(engine: Engine, opts: TrimOptions, palette: Palette,
         probe_info: dict | None = None,
         warnings_out: list[str] | None = None) -> int:
    if opts.copy and (opts.preset not in (None, "auto")
                      or opts.quality not in (None, "balanced")):
        raise KestrelError("--preset and --quality only apply with --reencode",
                          "add --reencode to transcode, or drop the preset "
                          "for a stream copy")
    if opts.copy and opts.tonemap:
        raise KestrelError(
            "--tonemap needs --reencode",
            "add --reencode to convert HDR to SDR, or drop --tonemap for a "
            "stream copy")
    _validate_multi_output(opts.inputs, opts.output, opts.output_is_dir)
    results = []
    used_outputs: set[str] = set()
    single = len(opts.inputs) == 1
    for input_path in opts.inputs:
        info = _input_info(engine, input_path, probe_info if single else None)
        if is_still_image(info):
            raise KestrelError(
                f"{input_path.name} is a still image, not a timed clip",
                "use `kestrel convert` or `kestrel thumb` for still images")
        start, duration, _time_args = _window(opts.start, opts.end, opts.duration)
        _check_start(start, info, input_path.name)
        suffix = (input_path.suffix or ".mp4") if opts.copy else _reencode_suffix(
            input_path, opts.preset)
        output = _available_output(
            _output_path(input_path, opts.output, suffix, "-trim", opts.output_is_dir),
            input_path, used_outputs)
        if not output.suffix:
            raise KestrelError("trim output needs a file extension",
                              "use -o cut.mp4, cut.mkv or another media format")
        if output.suffix.lower() not in MEDIA_EXTENSIONS:
            raise KestrelError(f"cannot write {output.suffix} files",
                              "choose .mp4, .mkv, .webm, .mov, .gif, .jpg or an audio extension")
        _refuse_input_overwrite(opts.inputs, output)
        used_outputs.add(str(safe_resolve(output)))
        ensure_dir(output.parent, create=not opts.dry_run)
        requested_us = _duration_us(info, start, duration)
        run_us = requested_us

        if opts.copy:
            copy_warnings: list[str] = []
            # MPEG-TS/PS demuxers seek by byte estimate and cannot reliably
            # back up to the keyframe before --start. A cut requested after
            # the last keyframe used to break off after one packet, so find
            # the real keyframe and seek there instead.
            # MPEG-PS is worse: its byte seek moves audio and video by
            # different amounts, so an input-side seek runs the sound more
            # than a second ahead, while an output-side seek copies only the
            # first video packet. Refuse rather than write a desynced cut.
            if (start and has_real_video(info)
                    and str(info.get("format") or "").lower() == "mpeg"):
                raise KestrelError(
                    f"stream copy cannot trim {input_path.name} at "
                    f"{start:g}s: MPEG-PS seeking does not keep the audio "
                    "and video together",
                    "use --reencode for an exact cut, or remux to MPEG-TS "
                    "first")
            seek_from = start
            if (start and has_real_video(info)
                    and _seek_after_input(info)):
                timeline = engine.timeline_start(input_path)
                marks = engine.video_keyframe_marks(input_path,
                                                    origin=timeline)
                if not marks:
                    raise KestrelError(
                        f"stream copy cannot trim {input_path.name}: no video "
                        "keyframes were found",
                        "use --reencode to cut at an exact time")
                keyframes = [presented for presented, _ in marks]
                earlier = [time for time in keyframes
                           if time <= start + 1e-6]
                seek_from = min(earlier[-1] if earlier else 0.0, start)
                if (seek_from > 1e-6
                        and _reordered_keyframe_at(marks, seek_from)):
                    raise KestrelError(
                        f"stream copy cannot trim {input_path.name} at "
                        f"{start:g}s: the video keyframe at {seek_from:.2f}s "
                        "is stored out of presentation order, so the copy "
                        "would start its sound before the picture",
                        "use --reencode for an exact cut")
                if seek_from < start - 1e-6:
                    copy_warnings.append(
                        f"{input_path.name} has no keyframe at {start:g}s; the "
                        f"stream copy starts at the previous keyframe "
                        f"({seek_from:.2f}s) and includes that pre-roll. Use "
                        "--reencode for a frame-accurate cut")
                run_us = _duration_us(
                    info, seek_from,
                    (start + duration - seek_from) if duration is not None
                    else None)
            if ((start or duration is not None) and info.get("chapters")):
                count = info["chapters"]
                copy_warnings.append(
                    f"{input_path.name} has {count} chapter marker"
                    f"{'s' if count != 1 else ''}; a time-windowed stream copy "
                    "drops them rather than leaving stale timestamps")
            problem = _stream_copy_problem(info, output.suffix)
            if problem:
                raise KestrelError(problem,
                                  _stream_copy_hint(output.suffix))
            keep_cover = output.suffix.lower() in COVER_ART_CONTAINERS
            if ((info.get("video") or {}).get("attached_pic")
                    and not keep_cover):
                copy_warnings.append(
                    f"{output.suffix} cannot store embedded cover art; the "
                    "cut will be audio-only")
            keep_attachments = output.suffix.lower() in ATTACHMENT_CONTAINERS
            if info.get("attachments") and not keep_attachments:
                count = info["attachments"]
                copy_warnings.append(
                    f"{output.suffix} cannot store {count} attached "
                    "file(s) such as subtitle fonts; the output will drop "
                    "them")
            subtitle_args = _subtitle_copy_args(
                info, output.suffix, windowed=duration is not None)
            # A stream copy can only start at a keyframe, so the seek lands
            # before --start and brings a little pre-roll with it. Use `-to`
            # for the end: it is measured on the original timeline, so the
            # cut stops at the requested end instead of adding the pre-roll
            # to the requested length. `make_zero` then gives every muxer
            # the same clean timestamps instead of leaving MP4 with hidden
            # negative packets and Matroska with a stretched file.
            audio_only = not has_real_video(info)
            attached = bool((info.get("video") or {}).get("attached_pic"))
            if (start or duration is not None) and audio_only:
                cut_problem = _stream_copy_window_problem(info, output.suffix)
                if cut_problem:
                    raise KestrelError(
                        cut_problem,
                        "use --reencode; FLAC re-encoding is lossless")
            # A seek after -i keeps plain audio cuts inside the requested
            # window. An MPEG-TS/PS demuxer also seeks video by byte estimate:
            # seeking before -i there starts the picture at the requested
            # keyframe but leaves up to a frame of earlier audio attached, so
            # the sound runs ahead of the picture. Decode from the start and
            # seek on the output side for those captures too. With cover art,
            # seeking before the input keeps the single artwork packet; its
            # container seek is accurate anyway.
            seek_after_input = ((audio_only and not attached)
                                or (has_real_video(info)
                                    and _seek_after_input(info)))
            args: list[str] = []
            if seek_after_input:
                # Seeking before -i can land on a container page boundary, so
                # an Ogg/Opus cut used to gain up to half a second of sound.
                args += ["-i", str(input_path)]
                seek_at = start if audio_only else seek_from
                if seek_at:
                    args += ["-ss", f"{seek_at:.6f}"]
                if duration is not None:
                    if start and not audio_only:
                        # Stop on the original timeline, after the pre-roll,
                        # so the cut still ends at the requested point.
                        args += ["-to", f"{start + duration:.6f}"]
                    else:
                        args += ["-t", f"{duration:.6f}"]
            else:
                if seek_from:
                    args += ["-ss", f"{seek_from:.6f}"]
                if duration is not None:
                    if start:
                        args += ["-to", f"{start + duration:.6f}"]
                    else:
                        args += ["-t", f"{duration:.6f}"]
                args += ["-i", str(input_path)]
            if start or duration is not None:
                # A cut changes chapter timestamps, and MP4's chapter track
                # cannot be copied into Matroska. Keep A/V/S, drop chapters.
                args += _window_stream_map(engine, input_path,
                                           keep_cover=keep_cover,
                                           keep_attachments=keep_attachments)
                args += ["-map_chapters", "-1"]
            else:
                args += _full_stream_map(engine, input_path,
                                         keep_cover=keep_cover,
                                         keep_attachments=keep_attachments)
            if start:
                # A seek starts before --start at the previous keyframe, so
                # normalise its negative timestamps for every container.
                args += ["-avoid_negative_ts", "make_zero"]
            args += ["-c", "copy", *subtitle_args,
                     *preset_mod.mpeg_ps_muxer_args(output.suffix), str(output)]
            if opts.dry_run:
                if not opts.json and not opts.quiet:
                    print(shell_join(engine.build_command(args)))
                planned = {"dry_run": True, "output": str(output),
                           "commands": [engine.build_command(args)]}
                if copy_warnings:
                    planned["warnings"] = list(copy_warnings)
                    if warnings_out is not None:
                        warnings_out.extend(copy_warnings)
                    if not opts.quiet and not opts.json:
                        for message in copy_warnings:
                            print(f"  {palette.amber('warning:')} {message}")
                results.append(planned)
                continue
            _atomic_run(engine, args, output, run_us, palette, opts.force,
                        "none" if opts.quiet or opts.json else opts.progress)
        else:
            conv = ConvertOptions(
                inputs=[input_path], output=output, preset=opts.preset,
                quality=opts.quality, start=opts.start, end=opts.end,
                duration=opts.duration, tonemap=opts.tonemap, force=opts.force,
                dry_run=opts.dry_run,
                json=opts.json, quiet=opts.quiet, verbose=False,
                progress="none" if opts.quiet or opts.json else opts.progress,
            )
            preset = get_checked(opts.preset)
            if preset.name == "auto":
                preset = resolve_auto(engine, input_path, conv)
                conv.preset = preset.name
            plan = build_plan(engine, input_path, preset, conv)
            if warnings_out is not None:
                warnings_out.extend(plan.warnings)
            result = _execute(engine, plan, conv, palette, silent=opts.quiet or opts.json)
            if plan.warnings and not opts.json and not opts.quiet:
                for message in plan.warnings:
                    print(f"  {palette.amber('warning:')} {message}")
            results.append(result)
            if (not opts.json and not opts.quiet
                    and not result.get("dry_run")):
                print(f"  {palette.green('✓')} {output.name}  {result.get('size_human', '')}")
            continue

        size = output.stat().st_size if output.exists() else 0
        result = {"input": str(input_path), "output": str(output), "size": size,
                  "size_human": human_bytes(size), "copy": True}
        report = _trim_copy_report(engine, output, requested_us / 1_000_000,
                                   start, info)
        if copy_warnings:
            report["warnings"] = [*copy_warnings,
                                  *report.get("warnings", ())]
        if warnings_out is not None:
            warnings_out.extend(report.get("warnings", ()))
        result.update(report)
        for message in report.get("warnings", ()):
            if not opts.quiet:
                stream = sys.stderr if opts.json else sys.stdout
                print(f"  {palette.amber('warning:')} {message}", file=stream)
        results.append(result)
        if not opts.json and not opts.quiet:
            print(f"  {palette.green('✓')} {output.name}  {human_bytes(size)}  {palette.dim('stream copy')}")
    if opts.json:
        print(json.dumps(results if len(results) > 1 else results[0], indent=2, ensure_ascii=False))
    return 0


# --------------------------------------------------------------------------
# split
# --------------------------------------------------------------------------
@dataclass
class SplitOptions:
    input: Path
    outdir: Path
    every: str | None = None
    parts: int | None = None
    reencode: bool = False
    preset: str = "auto"
    quality: str = "balanced"
    tonemap: bool = False
    force: bool = False
    dry_run: bool = False
    json: bool = False
    quiet: bool = False
    progress: str = "auto"


def _split_windows(duration: float, every: str | None,
                   parts: int | None) -> list[tuple[float, float]]:
    """Return the ``(start, length)`` window for each part of a split."""
    if every is None and parts is None:
        raise KestrelError(
            "split needs --every or --parts",
            "use --every 60 for one-minute parts, or --parts 3 for three equal parts")
    if every is not None and parts is not None:
        raise KestrelError(
            "--every and --parts are mutually exclusive",
            "choose a fixed part length or a number of equal parts")
    if parts is not None:
        if isinstance(parts, bool) or not isinstance(parts, int) or not 2 <= parts <= 500:
            raise KestrelError("--parts must be a whole number between 2 and 500",
                              "use --parts 3 for three equal parts")
        length = duration / parts
        if length < 0.04:
            raise KestrelError(
                f"--parts {parts} would make each part shorter than 0.04 seconds",
                "use fewer parts")
        return [(index * length, min(length, duration - index * length))
                for index in range(parts)]
    try:
        interval = parse_time(every)
    except (TypeError, ValueError) as exc:
        raise KestrelError(f"cannot understand --every {every!r}",
                          "use seconds or a timestamp such as 30, 0:30 or 5m") from exc
    if not math.isfinite(interval) or interval <= 0:
        raise KestrelError("--every must be greater than zero and finite",
                          "use 30 or 0:30")
    if interval < 0.04:
        raise KestrelError("--every must be at least 0.04 seconds",
                          "use 1 or 0:01")
    quotient = duration / interval
    count = math.ceil(quotient)
    # Binary floating point can report N + 1e-14 for a duration that is an
    # exact multiple of the interval. Treat that as N parts instead of adding
    # an empty one, which would then be refused as a tiny tail.
    epsilon = max(1e-9, abs(quotient) * 1e-15)
    if count > 1 and quotient - (count - 1) <= epsilon:
        count -= 1
    if count < 2:
        raise KestrelError(
            f"--every {every} would make only one part from a {duration:g}s clip",
            "choose a shorter interval, or use --parts 2")
    if count > 500:
        raise KestrelError(
            f"--every {every} would make more than 500 parts from a {duration:g}s clip",
            "use a longer interval, or --parts N")
    windows = [(index * interval, min(interval, duration - index * interval))
               for index in range(count)]
    # A tiny trailing remainder (a few frames) is not a useful part and often
    # too short for the container to hold. Refuse before writing any parts.
    if windows[-1][1] < 0.04:
        raise KestrelError(
            f"--every {every} would leave a final part of only "
            f"{windows[-1][1]:.3g} seconds",
            "use a slightly shorter interval, or --parts N for equal parts")
    return windows


CUE_EPSILON = 1e-6


def _merge_cue_intervals(cues: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """Sort overlapping subtitle cue intervals into a disjoint list."""
    ordered = sorted((start, end) for start, end in cues if end > start)
    merged: list[tuple[float, float]] = []
    for start, end in ordered:
        if (merged and start < merged[-1][1] - CUE_EPSILON):
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _cue_at(value: float, cues: list[tuple[float, float]],
            starts: list[float]) -> tuple[float, float] | None:
    """Return the cue strictly containing ``value``, if any.

    A boundary exactly at a cue start or end is safe: the cue belongs wholly
    to one part rather than being cut in half.
    """
    if not cues:
        return None
    index = bisect.bisect_right(starts, value) - 1
    if index < 0:
        return None
    start, end = cues[index]
    if start + CUE_EPSILON < value < end - CUE_EPSILON:
        return (start, end)
    return None


def _avoid_cue_splits(windows: list[tuple[float, float]],
                      cues: list[tuple[float, float]], name: str,
                      warnings: list[str] | None = None) -> list[tuple[float, float]]:
    """Move exact split boundaries so no copied subtitle cue is cut in half.

    Subtitle packets are copied whole, so a cue crossing a boundary stretches
    that part's container duration; concatenating the parts would then offset
    the next part and leave a gap. Re-encoded and audio-only splits can choose
    any boundary, so use the nearest cue edge instead.
    """
    cues = _merge_cue_intervals(cues)
    if not cues:
        return windows
    starts = [start for start, _end in cues]
    total = windows[-1][0] + windows[-1][1]
    requests = [start for start, _length in windows[1:]]
    chosen_starts = [0.0]
    for position, request in enumerate(requests):
        remaining = len(requests) - position - 1
        lower = chosen_starts[-1] + 0.04
        upper = total - (remaining + 1) * 0.04 + 1e-6
        cue = _cue_at(request, cues, starts)
        if cue is None:
            chosen = request
        else:
            options: list[float] = []
            for start, end in cues:
                for value in (start, end):
                    if (lower <= value <= upper
                            and _cue_at(value, cues, starts) is None):
                        options.append(value)
            if not options:
                raise KestrelError(
                    f"a subtitle cue at {cue[0]:g}-{cue[1]:g}s crosses the "
                    f"split boundary at {request:g}s in {name}",
                    "choose a different --parts or --every, or burn the "
                    "subtitles into the picture with `kestrel convert "
                    "--burn-subtitles`")
            chosen = min(options, key=lambda value: (abs(value - request), value))
            if warnings is not None:
                warnings.append(
                    f"subtitle cue at {cue[0]:g}-{cue[1]:g}s crosses the "
                    f"requested part boundary at {request:g}s; moved it to "
                    f"{chosen:g}s so the cue stays whole")
        chosen_starts.append(chosen)
    adjusted: list[tuple[float, float]] = []
    for index, start in enumerate(chosen_starts):
        stop = (chosen_starts[index + 1] if index + 1 < len(chosen_starts)
                else total)
        adjusted.append((start, stop - start))
    return adjusted


def _snap_split_windows(windows: list[tuple[float, float]],
                        keyframes: list[float], name: str,
                        cues: list[tuple[float, float]] | None = None,
                        warnings: list[str] | None = None) -> list[tuple[float, float]]:
    """Turn requested split points into contiguous keyframe-aligned windows.

    A stream copy can only start at a keyframe. Each requested boundary snaps
    to the nearest usable keyframe, which keeps equal parts balanced even when
    the keyframe phase is offset from zero; the earlier keyframe wins a tie.
    Parts remain strictly increasing and contiguous, so together they hold
    every source frame exactly once.

    Subtitle cues are copied whole, so a keyframe inside a cue is not usable:
    that choice would stretch the part and make a later concatenation skip
    video. Prefer a keyframe outside every cue, nearest to the requested edge.
    """
    total = windows[-1][0] + windows[-1][1]
    requests = [start for start, _length in windows[1:]]
    merged_cues = _merge_cue_intervals(cues or [])
    cue_starts = [start for start, _end in merged_cues]
    # The opening part already starts at the first keyframe, and a keyframe
    # too close to either end cannot bound a useful part. Leave those out.
    base = min(keyframes)
    inside = sorted({
        round(value, 6) for value in keyframes
        if value >= base + 0.04 and value < total - 0.04
    })
    safe = [value for value in inside
            if _cue_at(value, merged_cues, cue_starts) is None]
    if len(safe) < len(requests):
        if len(inside) >= len(requests):
            detail = ("its subtitle cues leave too few keyframes outside a "
                      "cue to bound every requested part")
        elif inside:
            detail = (f"its video has only {len(inside)} keyframe(s) inside "
                      f"the clip, enough for at most {len(inside) + 1} parts")
        else:
            detail = "its video has no keyframes inside the clip"
        raise KestrelError(
            f"stream copy cannot split {name} into {len(windows)} parts: {detail}",
            "use a longer --every or fewer --parts, or add --reencode for "
            "frame-accurate parts")
    starts = [0.0]
    previous = -1
    for position, request in enumerate(requests):
        remaining = len(requests) - position - 1
        last = len(safe) - remaining - 1
        candidates = [
            (index, value) for index, value in enumerate(safe)
            if index > previous
            and index <= last
            and value >= starts[-1] + 0.04
            and value <= total - (remaining + 1) * 0.04 + 1e-6
        ]
        if not candidates:
            raise KestrelError(
                f"stream copy cannot split {name}: its keyframes are too "
                f"close together near {request:g}s to make every requested part",
                "use fewer --parts, a longer --every, or add --reencode for "
                "frame-accurate parts")
        cue = _cue_at(request, merged_cues, cue_starts)
        if cue is not None:
            index, chosen = min(candidates,
                                key=lambda item: (abs(item[1] - request),
                                                  item[1]))
            if warnings is not None:
                warnings.append(
                    f"subtitle cue at {cue[0]:g}-{cue[1]:g}s crosses the "
                    f"requested part boundary at {request:g}s; using the "
                    f"keyframe at {chosen:g}s instead so the cue stays whole")
        else:
            # Snap to the nearest keyframe rather than always the one before
            # the request. With a keyframe phase that is offset from zero,
            # always rounding down can put a boundary almost a whole GOP
            # early, turning equal parts into 1s/2s/3s. Contiguity is kept
            # either way because the parts share their boundaries.
            index, chosen = min(
                candidates, key=lambda item: (abs(item[1] - request),
                                              item[1]))
        starts.append(chosen)
        previous = index
    snapped: list[tuple[float, float]] = []
    for index, start in enumerate(starts):
        stop = starts[index + 1] if index + 1 < len(starts) else total
        snapped.append((start, stop - start))
    return snapped


def _split_args(opts: SplitOptions, output: Path, start: float, length: float,
                stream_map: list[str],
                seek_after_input: bool = False,
                subtitle_args: list[str] | None = None) -> list[str]:
    args: list[str] = []
    if seek_after_input:
        # Seek after -i so a plain audio cut lands inside the requested window
        # instead of at a coarse container page boundary.
        args += ["-i", str(opts.input)]
        if start:
            args += ["-ss", f"{start:.6f}"]
        args += ["-t", f"{length:.6f}"]
    else:
        if start:
            args += ["-ss", f"{start:.6f}"]
        args += ["-t", f"{length:.6f}", "-i", str(opts.input)]
    args += stream_map
    args += ["-map_chapters", "-1"]
    if start:
        # Part boundaries are exact keyframes, but the muxers still differ on
        # tiny timestamp offsets. Normalise them so every container starts at
        # zero instead of exposing negative or pre-roll timestamps.
        args += ["-avoid_negative_ts", "make_zero"]
    args += ["-c", "copy", *(subtitle_args or []),
             *preset_mod.mpeg_ps_muxer_args(output.suffix), str(output)]
    return args


def split(engine: Engine, opts: SplitOptions, palette: Palette,
          probe_info: dict | None = None) -> int:
    if not opts.reencode and (opts.preset not in (None, "auto")
                              or opts.quality not in (None, "balanced")):
        raise KestrelError("--preset and --quality only apply with --reencode",
                          "add --reencode to transcode each part, or drop the preset")
    if not opts.reencode and opts.tonemap:
        raise KestrelError(
            "--tonemap needs --reencode",
            "add --reencode to convert HDR to SDR, or drop --tonemap for "
            "stream-copied parts")
    info = _input_info(engine, opts.input, probe_info)
    if is_still_image(info):
        raise KestrelError(
            f"{opts.input.name} is a still image, not a timed clip",
            "use `kestrel convert` or `kestrel thumb` for still images")
    duration = info.get("duration") or 0.0
    if not duration:
        raise KestrelError(
            f"{opts.input.name} has no duration",
            "split needs a timed clip whose length can be read; try `kestrel probe`")
    suffix = opts.input.suffix.lower()
    if suffix == ".gif":
        raise KestrelError(
            "cannot split a GIF into GIF parts",
            "convert it to MP4 first, or use `kestrel gif` for a new animation")
    if suffix not in MEDIA_EXTENSIONS or suffix in {
            ".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}:
        raise KestrelError(f"cannot split {suffix or 'extensionless'} files",
                          "use a video or audio file such as clip.mp4 or song.m4a")
    windows = _split_windows(duration, opts.every, opts.parts)
    warnings: list[str] = []
    # Keyframe and subtitle packet times are absolute, while split windows
    # and -ss are relative to the container origin.
    timeline = engine.timeline_start(opts.input)
    cues = (engine.subtitle_cues(opts.input, origin=timeline)
            if info.get("subtitle_tracks") else [])
    stream_map: list[str] = []
    subtitle_args: list[str] = []
    if not opts.reencode:
        problem = _stream_copy_problem(info, suffix)
        if problem:
            raise KestrelError(problem, _stream_copy_hint(suffix))
        # MPEG-PS seeking moves audio and video by different amounts, so a
        # stream-copied part cannot stay in sync; an output-side seek copies
        # only the first video packet. Re-encoding is the usable path.
        if (has_real_video(info)
                and str(info.get("format") or "").lower() == "mpeg"):
            raise KestrelError(
                f"stream copy cannot split {opts.input.name}: MPEG-PS "
                "seeking does not keep the audio and video together",
                "use --reencode to transcode each part, or remux to MPEG-TS "
                "first")
        subtitle_args = _subtitle_copy_args(info, suffix, windowed=True)
        cut_problem = _stream_copy_window_problem(info, suffix)
        if cut_problem:
            raise KestrelError(cut_problem,
                              "use --reencode; FLAC re-encoding is lossless")
        if info.get("chapters"):
            chapters = info["chapters"]
            warnings.append(
                f"{opts.input.name} has {chapters} chapter "
                f"marker{'s' if chapters != 1 else ''}; split parts "
                "drop them rather than leaving stale timestamps")
        keep_cover = suffix in COVER_ART_CONTAINERS
        if ((info.get("video") or {}).get("attached_pic")
                and not keep_cover):
            warnings.append(
                f"{suffix} cannot store embedded cover art; "
                "the parts will be audio-only")
        keep_attachments = suffix in ATTACHMENT_CONTAINERS
        if info.get("attachments") and not keep_attachments:
            count = info["attachments"]
            warnings.append(
                f"{suffix} cannot store {count} attached file(s) "
                "such as subtitle fonts; the parts will drop them")
        # Chapter tracks are dropped with the chapters; other data tracks
        # cannot be retimed per part, so refuse them before writing. The
        # stream map also leaves cover art out when this container cannot
        # keep it as artwork, and keeps attachments only in Matroska.
        stream_map = _window_stream_map(engine, opts.input,
                                        keep_cover=keep_cover,
                                        keep_attachments=keep_attachments)
        if has_real_video(info):
            marks = engine.video_keyframe_marks(opts.input, origin=timeline)
            if not marks:
                raise KestrelError(
                    f"stream copy cannot split {opts.input.name}: no video "
                    "keyframes were found",
                    "use --reencode to make frame-accurate parts")
            keyframes = [presented for presented, _ in marks]
            windows = _snap_split_windows(windows, keyframes, opts.input.name,
                                          cues=cues, warnings=warnings)
            for part_start, _length in windows[1:]:
                if _reordered_keyframe_at(marks, part_start):
                    raise KestrelError(
                        f"stream copy cannot split {opts.input.name} at "
                        f"{part_start:.2f}s: the video keyframe there is stored "
                        "out of presentation order, so the part would start "
                        "its sound before the picture",
                        "use --reencode to make frame-accurate parts")
        else:
            windows = _avoid_cue_splits(windows, cues, opts.input.name,
                                        warnings)
        if warnings and not opts.quiet:
            stream = sys.stderr if opts.json else sys.stdout
            for message in warnings:
                print(palette.amber(f"  warning: {message}"), file=stream)
    digits = max(3, len(str(len(windows))))
    output_suffix = suffix if not opts.reencode else _reencode_suffix(
        opts.input, opts.preset)
    outputs: list[tuple[Path, float, float]] = []
    for index, (start, length) in enumerate(windows, 1):
        output = opts.outdir / f"{opts.input.stem}-part{index:0{digits}d}{output_suffix}"
        _refuse_input_overwrite([opts.input], output)
        if output.is_dir():
            raise KestrelError(f"output path is a folder: {output}",
                              "choose a different output folder")
        if not opts.dry_run and output.exists() and not opts.force:
            # Check every part before encoding any of them, so a collision
            # cannot leave half of the split already written.
            raise KestrelError(
                f"{output} already exists",
                "choose another folder, or pass --force to replace the parts")
        outputs.append((output, start, length))
    # Only create the destination once the split itself is known to be valid;
    # a refused request leaves the filesystem untouched.
    ensure_dir(opts.outdir, "split output folder", create=not opts.dry_run)
    preset = None
    if opts.reencode:
        preset = get_checked(opts.preset)
        if preset.name == "auto":
            probe_opts = ConvertOptions(inputs=[opts.input], output=outputs[0][0],
                                        preset=opts.preset, quality=opts.quality,
                                        tonemap=opts.tonemap, output_is_exact=True)
            preset = resolve_auto(engine, opts.input, probe_opts, probe_info=info)
        if cues and preset.kind != "audio":
            adjusted = _avoid_cue_splits(windows, cues, opts.input.name,
                                         warnings)
            if adjusted != windows:
                windows = adjusted
                outputs = [(output, windows[index][0], windows[index][1])
                           for index, (output, _start, _length)
                           in enumerate(outputs)]
        elif cues:
            count = len(info.get("subtitle_tracks") or []) or int(
                info.get("subtitles") or 0)
            warnings.append(
                f"{opts.input.name} has {count} subtitle track"
                f"{'s' if count != 1 else ''}; the audio preset writes sound "
                "only, so the parts will drop them")
        if warnings and not opts.quiet:
            stream = sys.stderr if opts.json else sys.stdout
            for message in warnings:
                print(palette.amber(f"  warning: {message}"), file=stream)
    if opts.dry_run:
        previews = []
        for output, start, length in outputs:
            if opts.reencode:
                conv = ConvertOptions(
                    inputs=[opts.input], output=output, preset=preset.name,
                    quality=opts.quality, start=f"{start:.6f}",
                    duration=f"{length:.6f}", tonemap=opts.tonemap,
                    output_is_exact=True, force=opts.force, quiet=True,
                    json=True, progress="none")
                plan = build_plan(engine, opts.input, preset, conv, probe_info=info)
                for message in plan.warnings:
                    if message not in warnings:
                        warnings.append(message)
                commands = [engine.build_command(command) for command in plan.commands]
            else:
                commands = [engine.build_command(
                    _split_args(opts, output, start, length, stream_map,
                                seek_after_input=(_plain_audio(info)
                                                  or _seek_after_input(info)),
                                subtitle_args=subtitle_args))]
            previews.append({"output": str(output), "start": start,
                             "duration": length, "commands": commands})
        if opts.json:
            print(json.dumps({"input": str(opts.input), "parts": len(previews),
                              "dry_run": True, "warnings": warnings,
                              "outputs": previews}, indent=2))
        elif not opts.quiet:
            for preview in previews:
                print("\n".join(shell_join(command)
                                for command in preview["commands"]))
        return 0
    results = []
    seen_warnings: set[str] = set()
    for index, (output, start, length) in enumerate(outputs, 1):
        if not opts.json and not opts.quiet:
            print(f"\n{index}/{len(outputs)}  {output.name}")
        if opts.reencode:
            conv = ConvertOptions(
                inputs=[opts.input], output=output, preset=preset.name,
                quality=opts.quality, start=f"{start:.6f}",
                duration=f"{length:.6f}", tonemap=opts.tonemap,
                output_is_exact=True, force=opts.force, quiet=True, json=True,
                progress="none" if opts.quiet or opts.json else opts.progress)
            plan = build_plan(engine, opts.input, preset, conv, probe_info=info)
            for message in plan.warnings:
                if message not in warnings:
                    warnings.append(message)
            result = _execute(engine, plan, conv, palette, silent=True)
            result.update({"output": str(output), "part": index,
                           "parts": len(outputs), "start": start,
                           "duration": length})
            if not opts.json and not opts.quiet:
                for message in plan.warnings:
                    if message in seen_warnings:
                        continue
                    seen_warnings.add(message)
                    print(f"  {palette.amber('warning:')} {message}")
        else:
            _atomic_run(engine, _split_args(opts, output, start, length,
                                            stream_map,
                                            seek_after_input=(_plain_audio(info)
                                                              or _seek_after_input(info)),
                                            subtitle_args=subtitle_args),
                        output,
                        int(length * 1_000_000), palette, opts.force,
                        "none" if opts.quiet or opts.json else opts.progress)
            size = output.stat().st_size
            result = {"input": str(opts.input), "output": str(output),
                      "part": index, "parts": len(outputs), "start": start,
                      "duration": length, "size": size,
                      "size_human": human_bytes(size), "copy": True}
        results.append(result)
        if not opts.json and not opts.quiet:
            print(f"  {palette.green('✓')} {output.name}  {result.get('size_human', '')}"
                  f"  {palette.dim('stream copy' if not opts.reencode else 're-encoded')}")
    if opts.json:
        print(json.dumps({"input": str(opts.input), "parts": len(results),
                          "warnings": warnings, "outputs": results}, indent=2))
    elif not opts.quiet:
        print(f"\n  {palette.amber(f'{len(results)} parts')} {palette.dim('written to')} {opts.outdir}")
    return 0


# --------------------------------------------------------------------------
# gif
# --------------------------------------------------------------------------
@dataclass
class GifOptions:
    input: Path
    output: Path | None = None
    output_is_dir: bool = False
    start: str | None = None
    end: str | None = None
    duration: str | None = None
    fps: float = 12
    width: int = 720
    colors: int = 256
    loop: int = 0
    tonemap: bool = False
    force: bool = False
    dry_run: bool = False
    json: bool = False
    quiet: bool = False
    progress: str = "auto"


def gif(engine: Engine, opts: GifOptions, palette: Palette,
        probe_info: dict | None = None) -> int:
    if not (2 <= opts.colors <= 256):
        raise KestrelError("--colors must be between 2 and 256",
                          "use at least 2 and at most 256 colours")
    if not (1 <= opts.fps <= 60):
        raise KestrelError("--fps must be between 1 and 60",
                          "use a GIF frame rate such as 12 or 24")
    if not -1 <= opts.loop <= 65535:
        raise KestrelError("--loop must be between -1 and 65535",
                          "use 0 to loop forever or a small count such as 3")
    if not (16 <= opts.width <= 3840):
        raise KestrelError("--width must be between 16 and 3840 pixels",
                          "use a width such as 720 or 1280")
    info = _input_info(engine, opts.input, probe_info)
    if not info.get("video"):
        raise KestrelError(f"{opts.input.name} has no video track",
                          "GIFs need a video stream; try `kestrel audio` for sound")
    if (info.get("video") or {}).get("attached_pic"):
        raise KestrelError(
            f"{opts.input.name} has only embedded cover art, not a video track",
            "use `kestrel thumb` to extract the artwork, or `kestrel audio` "
            "for the sound")
    still = is_still_image(info)
    video = info.get("video") or {}
    hdr = bool(video.get("hdr")) and not video.get("attached_pic")
    if hdr and not opts.tonemap:
        raise KestrelError(
            f"{opts.input.name} is HDR; a GIF is an SDR format",
            "add --tonemap to convert the picture to SDR before making the GIF")
    warnings: list[str] = []
    if opts.tonemap and not hdr:
        warnings.append(
            f"{opts.input.name} is already SDR; --tonemap has nothing to "
            "tone-map and is skipped")
    prefix = f"{_tonemap_filter(video)}," if hdr and opts.tonemap else ""
    if not still and not info.get("duration"):
        raise KestrelError(f"{opts.input.name} has no duration",
                          "GIFs need a video clip; use `kestrel convert` for still images")
    if still and (opts.start is not None or opts.end is not None):
        raise KestrelError("--start/--end do not apply to a still image",
                          "use --duration to set how long the GIF holds")
    start, duration, time_args = _window(None if still else opts.start,
                                         None if still else opts.end, opts.duration)
    post_time_args: list[str] = []
    if duration is not None and not still:
        # `-t` before -i limits how many packets are read. On a short window
        # the first frame can straddle that cut and never reach the filter
        # chain, so palettegen gets nothing and the gif muxer fails with a
        # raw "Error writing trailer". Seek before the input, but limit the
        # filtered output instead.
        time_args = ["-ss", f"{start:.6f}"] if start else []
        post_time_args = ["-t", f"{duration:.6f}"]
    if start and _seek_after_input(info):
        # An unindexed MPEG-TS/PS cannot seek before -i; decoding from the
        # start and seeking on the output side produces real frames.
        time_args = []
        post_time_args = ["-ss", f"{start:.6f}"]
        if duration is not None:
            post_time_args += ["-t", f"{duration:.6f}"]
    _check_start(start, info, opts.input.name)
    output = _output_path(opts.input, opts.output, ".gif", "",
                          opts.output_is_dir)
    if output.suffix.lower() != ".gif":
        raise KestrelError("GIF output needs a .gif extension",
                          "use -o animation.gif")
    _refuse_input_overwrite([opts.input], output)
    ensure_dir(output.parent, create=not opts.dry_run)
    if still:
        hold = duration if duration is not None else 1.0
        frame_count = hold * opts.fps
        if (not math.isfinite(frame_count)
                or frame_count > MAX_STILL_GIF_FRAMES):
            raise KestrelError(
                f"--duration {hold:g}s at {opts.fps:g} fps is too long for a still GIF",
                f"a held still is limited to {MAX_STILL_GIF_FRAMES:,} frames; "
                "shorten --duration or lower --fps")
        frames = max(1, int(round(frame_count)))
        palettegen = f"palettegen=max_colors={opts.colors}:stats_mode=diff"
        if opts.colors == 2:
            # palettegen reserves one slot for transparency by default, and
            # refuses a two-colour palette when only one slot is left.
            palettegen += ":reserve_transparent=0"
        vf = (
            f"{prefix}tpad=stop_mode=clone:stop_duration={hold:g},fps={opts.fps:g},"
            f"scale={opts.width}:-1:flags=lanczos,"
            f"split[s0][s1];[s0]{palettegen}[p];"
            "[s1][p]paletteuse=dither=bayer:bayer_scale=5:diff_mode=rectangle"
        )
        args = ["-i", str(opts.input), "-map", "0:v:0", "-an", "-vf", vf,
                "-frames:v", str(frames), "-loop", str(opts.loop), str(output)]
        total_us = int(hold * 1_000_000)
    else:
        palettegen = f"palettegen=max_colors={opts.colors}:stats_mode=diff"
        if opts.colors == 2:
            palettegen += ":reserve_transparent=0"
        vf = (
            f"{prefix}fps={opts.fps:g},scale={opts.width}:-1:flags=lanczos,"
            f"split[s0][s1];[s0]{palettegen}[p];"
            "[s1][p]paletteuse=dither=bayer:bayer_scale=5:diff_mode=rectangle"
        )
        args = [*time_args, "-i", str(opts.input), *post_time_args,
                "-map", "0:v:0", "-an", "-vf", vf,
                "-loop", str(opts.loop), str(output)]
        total_us = _duration_us(info, start, duration)
    if warnings and not opts.quiet:
        stream = sys.stderr if opts.json else sys.stdout
        for message in warnings:
            print(palette.amber(f"  warning: {message}"), file=stream)
    if opts.dry_run:
        if not opts.json and not opts.quiet:
            print(shell_join(engine.build_command(args)))
        if opts.json:
            preview = {"dry_run": True, "output": str(output),
                       "command": engine.build_command(args)}
            if warnings:
                preview["warnings"] = list(warnings)
            print(json.dumps(preview, indent=2))
        return 0
    _atomic_run(engine, args, output, total_us, palette, opts.force,
                "none" if opts.quiet or opts.json else opts.progress)
    result = {"input": str(opts.input), "output": str(output), "size": output.stat().st_size,
              "size_human": human_bytes(output.stat().st_size), "fps": opts.fps, "width": opts.width}
    if warnings:
        result["warnings"] = list(warnings)
    if opts.json:
        print(json.dumps(result, indent=2))
    elif not opts.quiet:
        print(f"  {palette.green('✓')} {output.name}  {result['size_human']}  {palette.dim(f'{opts.fps:g} fps · {opts.width}px')}")
    return 0


# --------------------------------------------------------------------------
# thumbnails
# --------------------------------------------------------------------------
@dataclass
class ThumbOptions:
    input: Path
    output: Path | None = None
    output_is_dir: bool = False
    at: str | None = None
    grid: str | None = None
    every: str | None = None
    width: int = 480
    smart: bool = False
    tonemap: bool = False
    force: bool = False
    dry_run: bool = False
    json: bool = False
    quiet: bool = False
    progress: str = "auto"


def _parse_grid(value: str | int | None, duration: float) -> tuple[int, int]:
    if value is None:
        return 3, 3
    text = str(value).lower().strip()
    if "x" in text:
        cols, _, rows = text.partition("x")
        try:
            columns, lines = int(cols), int(rows)
        except ValueError:
            raise KestrelError(f"cannot understand grid {value!r}",
                              "use a tile count such as 9, or COLSxROWS such as 3x3") from None
        if columns < 1 or lines < 1 or columns * lines > 100:
            raise KestrelError("grid must be between 1x1 and 100 tiles",
                              "for example 3x3 gives nine frames")
        return columns, lines
    try:
        count = int(text)
    except ValueError:
        raise KestrelError(f"cannot understand grid {value!r}",
                          "use a tile count such as 9, or COLSxROWS such as 3x3") from None
    if count < 1 or count > 100:
        raise KestrelError("grid must be between 1 and 100 tiles",
                          "for example 9 gives a 3x3 contact sheet")
    return _grid_shape(count)


def _grid_shape(count: int) -> tuple[int, int]:
    """Nearest square-ish tile shape that can hold ``count`` frames."""
    columns = int(count ** 0.5)
    if columns * columns < count:
        columns += 1
    lines = (count + columns - 1) // columns
    return columns, lines


def thumb(engine: Engine, opts: ThumbOptions, palette: Palette,
          probe_info: dict | None = None) -> int:
    if not (16 <= opts.width <= 3840):
        raise KestrelError("--width must be between 16 and 3840 pixels",
                          "use a width such as 720 or 1280")
    if opts.at is not None:
        _time_arg(opts.at, "--at")
    if opts.every is not None:
        _time_arg(opts.every, "--every")
    if opts.at is not None and (opts.grid is not None or opts.every is not None
                                or opts.smart):
        raise KestrelError("--at does not apply to a contact sheet",
                          "drop --at, or use one frame without --grid/--every/--smart")
    if opts.smart and (opts.grid is not None or opts.every is not None):
        raise KestrelError("--smart cannot be combined with --grid or --every",
                          "use --smart alone for scene picks, or --grid for fixed frames")
    info = _input_info(engine, opts.input, probe_info)
    if not info.get("video"):
        raise KestrelError(f"{opts.input.name} has no video track",
                          "thumbnails need a video stream; try `kestrel audio` for sound")
    video = info.get("video") or {}
    artwork = bool(video.get("attached_pic"))
    still = is_still_image(info) or artwork
    hdr = bool(video.get("hdr")) and not artwork
    if hdr and not opts.tonemap:
        raise KestrelError(
            f"{opts.input.name} is HDR; a still or contact sheet is SDR",
            "add --tonemap to convert the picture to SDR first")
    warnings: list[str] = []
    if opts.tonemap and not hdr:
        warnings.append(
            f"{opts.input.name} is already SDR; --tonemap has nothing to "
            "tone-map and is skipped")
    prefix = f"{_tonemap_filter(video)}," if hdr and opts.tonemap else ""
    if still and (opts.grid is not None or opts.every is not None or opts.smart):
        raise KestrelError(
            "contact sheets need a timed clip",
            "a still image or embedded cover art has only one frame; drop "
            "--grid, --every and --smart")
    if still and opts.at is not None:
        raise KestrelError("--at does not apply to a still image",
                          "the image has only one frame; drop --at")
    duration = info.get("duration") or 0.0
    contact_sheet = opts.grid is not None or opts.every is not None
    output = _output_path(opts.input, opts.output, ".jpg",
                          "-contact" if contact_sheet else "-thumb",
                          opts.output_is_dir)
    if output.suffix.lower() not in {".jpg", ".jpeg", ".png", ".webp"}:
        raise KestrelError("thumbnail output needs an image extension",
                          "use .jpg, .png or .webp")
    _refuse_input_overwrite([opts.input], output)
    ensure_dir(output.parent, create=not opts.dry_run)
    args: list[str]
    total_us = 0

    if contact_sheet:
        cols, rows = (_parse_grid(opts.grid, duration)
                      if opts.grid is not None else (3, 3))
        capacity = cols * rows
        # A bare tile count such as `--grid 7` asks for seven frames, not a
        # full 3x3 sheet with two extra frames the user never requested.
        requested = capacity
        if opts.grid is not None and "x" not in str(opts.grid).lower():
            try:
                requested = int(str(opts.grid).strip())
            except ValueError:
                requested = capacity
        cells = min(requested, capacity)
        if opts.every is not None:
            try:
                interval = parse_time(opts.every)
            except ValueError as exc:
                raise KestrelError(f"cannot understand --every {opts.every!r}",
                                  "use seconds or a timestamp such as 2, 0:02 or 250ms") from exc
            if not math.isfinite(interval) or interval <= 0:
                raise KestrelError("--every must be greater than zero",
                                  "use a value such as 2 or 0:02")
            if duration <= 0:
                raise KestrelError("--every needs a clip with a known duration",
                                  "use --at for a single frame, or --smart for scene picks")
            if interval > duration:
                raise KestrelError(
                    f"--every {opts.every} yields no frames in a {duration:g}s clip",
                    "use a smaller interval, or --at for a single frame")
            quotient = duration / interval
            if not math.isfinite(quotient):
                # The smallest parseable intervals underflow the division to
                # infinity; int(math.ceil(inf)) used to escape as an
                # OverflowError traceback before any file was touched.
                raise KestrelError(
                    f"--every {opts.every} would sample more frames than a "
                    "10×10 sheet can hold",
                    "use a longer --every so every sampled frame fits in one sheet")
            count = int(math.ceil(quotient))
            if count < 2:
                raise KestrelError(
                    f"--every {opts.every} yields only one frame in a {duration:g}s clip",
                    "use a smaller interval, or --at for a single frame")
            if opts.grid is None:
                # Size the sheet around every sampled frame instead of
                # silently keeping the first nine. A 10-frame sheet is
                # friendlier than dropping the tenth frame without a word.
                if count > 100:
                    raise KestrelError(
                        f"--every {opts.every} yields {count} frames, more "
                        "than one 10×10 sheet can hold",
                        "use a longer --every so every sampled frame fits "
                        "in one sheet")
                cols, rows = _grid_shape(count)
                capacity = cols * rows
                cells = count
            elif count > cells:
                raise KestrelError(
                    f"--every {opts.every} yields {count} frames, but the "
                    f"{cols}×{rows} sheet holds {cells}",
                    "use a longer --every, a larger --grid, or drop --grid "
                    "to size the sheet automatically")
        else:
            interval = duration / cells if duration else 1.0
        tiled = f"tile={cols}x{rows}"
        if cells < capacity:
            tiled += f":nb_frames={cells}"
        vf = (f"{prefix}fps=1/{interval:.6f},scale={opts.width}:-2:flags=lanczos,"
              f"{tiled}:padding=4:margin=4:color=white")
        args = ["-i", str(opts.input), "-map", "0:v:0", "-an", "-vf", vf,
                "-frames:v", "1", "-q:v", "3", str(output)]
        label = (f"{cols}×{rows} contact sheet" if cells == capacity
                 else f"{cells}-frame {cols}×{rows} contact sheet")
        total_us = int(duration * 1_000_000) if duration else 0
    elif opts.smart:
        vf = (f"{prefix}select='gt(scene,0.30)',scale={opts.width}:-2:flags=lanczos,"
              "tile=3x2:padding=4:margin=4:color=white")
        args = ["-i", str(opts.input), "-map", "0:v:0", "-an", "-vf", vf,
                "-frames:v", "1", "-q:v", "3", str(output)]
        label = "scene-aware contact sheet"
        total_us = int(duration * 1_000_000) if duration else 0
    elif still:
        args = ["-i", str(opts.input), "-map", "0:v:0", "-an",
                "-frames:v", "1",
                "-vf", f"{prefix}scale={opts.width}:-2:flags=lanczos",
                "-q:v", "2", str(output)]
        label = "embedded cover art" if artwork else "resized still image"
    else:
        at = (parse_time(opts.at) if opts.at is not None
              else (duration * 0.1 if duration else 0))
        if duration and at > duration:
            raise KestrelError(
                f"--at {at:g}s is beyond the end of {opts.input.name} ({duration:g}s)",
                "choose a time inside the clip, or omit --at to use 10% of the duration")
        at = min(at, max(0.0, duration - 0.05)) if duration else at
        if _seek_after_input(info):
            seek = ["-i", str(opts.input), "-ss", f"{at:.3f}"]
        else:
            seek = ["-ss", f"{at:.3f}", "-i", str(opts.input)]
        args = [*seek, "-map", "0:v:0", "-an",
                "-frames:v", "1",
                "-vf", f"{prefix}scale={opts.width}:-2:flags=lanczos",
                "-q:v", "2", str(output)]
        label = f"frame at {at:.2f}s"
    if warnings and not opts.quiet:
        stream = sys.stderr if opts.json else sys.stdout
        for message in warnings:
            print(palette.amber(f"  warning: {message}"), file=stream)
    if opts.dry_run:
        if not opts.json and not opts.quiet:
            print(shell_join(engine.build_command(args)))
        if opts.json:
            preview = {"dry_run": True, "output": str(output),
                       "command": engine.build_command(args)}
            if warnings:
                preview["warnings"] = list(warnings)
            print(json.dumps(preview, indent=2))
        return 0
    progress = "none" if opts.quiet or opts.json else opts.progress
    if progress == "auto" and not (contact_sheet or opts.smart):
        # A still image or one frame finishes before a bar can render and has
        # no meaningful percentage; keep the default quiet. An explicit
        # --progress mode is still honored.
        progress = "none"
    if opts.smart:
        try:
            _atomic_run(engine, args, output, total_us, palette, opts.force, progress)
        except KestrelError as exc:
            if exc.message == "the engine produced no output":
                raise KestrelError(
                    f"no scene changes were found in {opts.input.name}",
                    "use --grid for a fixed contact sheet, or --at for one frame") from exc
            raise
    else:
        _atomic_run(engine, args, output, total_us, palette, opts.force, progress)
    result = {"input": str(opts.input), "output": str(output), "size": output.stat().st_size,
              "size_human": human_bytes(output.stat().st_size), "description": label}
    if warnings:
        result["warnings"] = list(warnings)
    if opts.json:
        print(json.dumps(result, indent=2))
    elif not opts.quiet:
        print(f"  {palette.green('✓')} {output.name}  {result['size_human']}  {palette.dim(label)}")
    return 0


# --------------------------------------------------------------------------
# audio extraction / normalisation
# --------------------------------------------------------------------------
@dataclass
class AudioOptions:
    inputs: list[Path]
    output: Path | None = None
    output_is_dir: bool = False
    codec: str | None = None
    bitrate: str | None = None
    target_size: str | None = None
    target_bitrate: str | None = None
    normalize: bool = False
    target_lufs: float = -16.0
    channels: int | None = None
    sample_rate: int | None = None
    track: int | None = None
    start: str | None = None
    end: str | None = None
    duration: str | None = None
    force: bool = False
    dry_run: bool = False
    json: bool = False
    quiet: bool = False
    progress: str = "auto"


AUDIO_CODECS = preset_mod.AUDIO_CODECS
AUDIO_CONTAINER_CODECS = preset_mod.AUDIO_CONTAINER_CODECS


def _audio_settings(opts: AudioOptions) -> tuple[str, str, str | None]:
    """Validate audio output options once and return suffix, codec and bitrate."""
    suffix = (opts.output.suffix if opts.output and not opts.output_is_dir
              and not opts.output.is_dir() else ".m4a").lower()
    if suffix not in AUDIO_CONTAINER_CODECS:
        raise KestrelError(
            f"cannot write {suffix or 'extensionless'} audio files",
            "choose .m4a, .mp3, .mka, .opus, .ogg, .flac or .wav",
        )
    codec, default_bitrate = AUDIO_CODECS[suffix]
    if opts.codec is not None:
        if not isinstance(opts.codec, str):
            raise KestrelError(f"cannot understand audio codec {opts.codec!r}",
                              "use an encoder name such as aac or libopus")
        if not opts.codec.strip():
            raise KestrelError("--codec must not be empty",
                              "use an encoder name such as aac or libopus, or drop the flag")
        codec = opts.codec
    if not isinstance(codec, str) or not codec.strip():
        raise KestrelError(f"cannot understand audio codec {codec!r}",
                          "use an encoder name such as aac or libopus")
    allowed = AUDIO_CONTAINER_CODECS[suffix]
    if codec.strip().lower() == "copy":
        raise KestrelError(
            f"`audio` re-encodes the soundtrack, so `copy` is not a {suffix} codec",
            f"choose {', '.join(sorted(allowed))} for {suffix}, or use "
            "`kestrel trim` for a lossless remux",
        )
    if codec.strip().lower() == "none":
        raise KestrelError(
            "`none` is not an audio encoder name",
            f"choose {', '.join(sorted(allowed))} for {suffix}",
        )
    if codec not in allowed:
        raise KestrelError(
            f"{codec} cannot be stored in a {suffix} file",
            f"choose {', '.join(sorted(allowed))} for {suffix}",
        )
    if opts.target_size and opts.target_bitrate:
        raise KestrelError(
            "--target-size and --target-bitrate are mutually exclusive",
            "keep one budget: size for upload caps, bitrate for streaming")
    if opts.bitrate and (opts.target_size or opts.target_bitrate):
        raise KestrelError(
            "--bitrate and a target both set the audio bitrate",
            "keep one of --bitrate, --target-bitrate or --target-size")
    if opts.target_size is not None:
        _validate_target_size(opts.target_size)
        if codec in preset_mod.LOSSLESS_AUDIO:
            raise KestrelError(f"{codec} is lossless and cannot hit a size target",
                              "choose a lossy .m4a, .mp3, .mka, .opus or .ogg "
                              "output, or drop --target-size")
    if opts.target_bitrate is not None:
        if not str(opts.target_bitrate).strip():
            raise KestrelError("--target-bitrate needs a bitrate, such as 128k",
                              "give a bitrate or drop the flag")
        if not _valid_bitrate(opts.target_bitrate):
            raise KestrelError(f"cannot understand bitrate {opts.target_bitrate!r}",
                              "use 128k, 192k or 320k")
        if not 8 <= _parse_bitrate(opts.target_bitrate) <= 1536:
            raise KestrelError(
                f"audio target bitrate {opts.target_bitrate} is outside the usable range",
                "choose between 8k and 1536k, such as 128k or 320k")
        if codec in preset_mod.LOSSLESS_AUDIO:
            raise KestrelError(f"{codec} is lossless and has no bitrate target",
                              "choose a lossy .m4a, .mp3, .mka, .opus or .ogg "
                              "output, or drop --target-bitrate")
    if codec in preset_mod.LOSSLESS_AUDIO and opts.bitrate is None:
        default_bitrate = None
    bitrate = opts.target_bitrate or opts.bitrate or default_bitrate
    if opts.bitrate is not None:
        if not isinstance(opts.bitrate, str):
            raise KestrelError(f"cannot understand audio bitrate {opts.bitrate!r}",
                              "use 128k, 192k or 320k")
        if not opts.bitrate.strip():
            raise KestrelError("--bitrate needs a bitrate, such as 192k",
                              "give a bitrate or drop the flag")
        if not _valid_bitrate(opts.bitrate):
            raise KestrelError(f"cannot understand audio bitrate {opts.bitrate!r}",
                              "use 128k, 192k or 320k")
        if not 8 <= _parse_bitrate(opts.bitrate) <= 1536:
            raise KestrelError(f"audio bitrate {opts.bitrate} is outside the usable range",
                              "choose between 8k and 1536k, such as 128k or 320k")
        if codec in preset_mod.LOSSLESS_AUDIO:
            raise KestrelError(f"{codec} is lossless and has no bitrate target",
                              "drop --bitrate, or choose a lossy .m4a, .mp3, "
                              ".mka, .opus or .ogg output")
    if not _valid_lufs(opts.target_lufs):
        raise KestrelError("loudness target must be between -70 and -5 LUFS",
                          "use -16 for podcasts or -14 for streaming")
    if opts.channels is not None:
        if isinstance(opts.channels, bool) or not isinstance(opts.channels, (int, str)):
            raise KestrelError("--channels must be a whole number",
                              "use 1 for mono, 2 for stereo")
        try:
            channels = int(opts.channels)
        except (TypeError, ValueError):
            raise KestrelError("--channels must be a whole number",
                              "use 1 for mono, 2 for stereo") from None
        if not 1 <= channels <= 8:
            raise KestrelError("--channels must be between 1 and 8",
                              "use 1 for mono, 2 for stereo")
        opts.channels = channels
    if opts.sample_rate is not None:
        if isinstance(opts.sample_rate, bool) or not isinstance(opts.sample_rate, (int, str)):
            raise KestrelError("--sample-rate must be a whole number",
                              "use 44100 or 48000 for ordinary audio")
        try:
            sample_rate = int(opts.sample_rate)
        except (TypeError, ValueError):
            raise KestrelError("--sample-rate must be a whole number",
                              "use 44100 or 48000 for ordinary audio") from None
        if not 8000 <= sample_rate <= 192000:
            raise KestrelError("--sample-rate must be between 8000 and 192000 Hz",
                              "use 44100 or 48000 for ordinary audio")
        opts.sample_rate = sample_rate
    return suffix, codec, bitrate


# Per-track labels each audio container can actually store. MP4 keeps a
# language tag but not a title; MP3, FLAC, WAV and raw AAC store neither;
# Ogg and Opus keep both as Vorbis comments.
AUDIO_TRACK_TAG_CONTAINERS = {
    ".m4a": {"language"},
    ".aac": set(),
    ".mp3": set(),
    ".opus": {"language", "title"},
    ".ogg": {"language", "title"},
    ".flac": set(),
    ".wav": set(),
    ".mka": {"language", "title"},
}


def audio(engine: Engine, opts: AudioOptions, palette: Palette,
          probe_info: dict | None = None,
          warnings_out: list[str] | None = None) -> int:
    _validate_multi_output(opts.inputs, opts.output, opts.output_is_dir)
    if opts.track is not None:
        if isinstance(opts.track, bool) or not isinstance(opts.track, int) or opts.track < 1:
            raise KestrelError("--track needs a track number starting at 1",
                              "use --track 1 for the first audio track")
    suffix, codec, bitrate = _audio_settings(opts)
    if not engine.has_encoder(codec):
        raise KestrelError(f"this engine has no {codec} audio encoder",
                          "run `kestrel doctor` to list available encoders")
    results = []
    used_outputs: set[str] = set()
    single = len(opts.inputs) == 1
    for input_path in opts.inputs:
        info = _input_info(engine, input_path, probe_info if single else None)
        if not info.get("audio"):
            raise KestrelError(f"{input_path.name} has no audio track", "try a different input file")
        tracks = info.get("audio_tracks")
        count = len(tracks) if isinstance(tracks, list) and tracks else 1
        track = opts.track if opts.track is not None else 1
        if track > count:
            raise KestrelError(
                f"{input_path.name} has {count} audio track{'s' if count != 1 else ''}; "
                f"there is no track {track}",
                f"choose --track 1" + (f" to {count}" if count > 1 else ""))
        warnings: list[str] = []
        if count > 1 and opts.track is None:
            warnings.append(
                f"{input_path.name} has {count} audio tracks; extracting track 1 "
                "(use --track to choose another)")
        output = _available_output(
            _output_path(input_path, opts.output, suffix, "", opts.output_is_dir),
            input_path, used_outputs)
        _refuse_input_overwrite(opts.inputs, output)
        used_outputs.add(str(safe_resolve(output)))
        ensure_dir(output.parent, create=not opts.dry_run)
        start, duration, time_args = _window(opts.start, opts.end, opts.duration)
        _check_start(start, info, input_path.name)
        windowed = bool(start) or duration is not None
        if info.get("chapters"):
            chapters = info["chapters"]
            if windowed:
                warnings.append(
                    f"{input_path.name} has {chapters} chapter marker"
                    f"{'s' if chapters != 1 else ''}; a time-windowed extraction "
                    "drops them rather than leaving stale timestamps")
            elif suffix not in CHAPTER_CONTAINERS:
                warnings.append(
                    f"{input_path.name} has {chapters} chapter marker"
                    f"{'s' if chapters != 1 else ''}; {suffix} cannot store "
                    "them, so they will be dropped")
        selected = (tracks[track - 1]
                    if isinstance(tracks, list) and len(tracks) >= track
                    else (info.get("audio") or {}))
        language = str(selected.get("language") or "").strip().lower()
        if language in ("", "und", "unknown"):
            language = ""
        title = str(selected.get("title") or "").strip()
        stored = AUDIO_TRACK_TAG_CONTAINERS.get(suffix, set())
        lost = []
        if language and "language" not in stored:
            lost.append("a language tag")
        if title and "title" not in stored:
            lost.append("a title")
        if lost:
            warnings.append(
                f"{input_path.name} track {track} has "
                f"{' and '.join(lost)} that {suffix} cannot store; use .ogg "
                "or .opus to keep per-track labels")
        if warnings_out is not None:
            warnings_out.extend(warnings)
        file_bitrate = bitrate
        if opts.target_size:
            target_bytes = parse_size(opts.target_size)
            kept = _duration_us(info, start, duration) / 1_000_000
            if kept <= 0:
                raise KestrelError(
                    "cannot target a file size without a known duration",
                    "use --bitrate or --target-bitrate instead")
            target_kbps = (max(1024, target_bytes * 0.95 - 2048) * 8 / 1000.0) / kept
            if target_kbps < 16:
                raise KestrelError(
                    f"{human_bytes(target_bytes)} is too small for {kept:g}s of audio",
                    "try a larger --target-size")
            if target_kbps > 1536:
                raise KestrelError(
                    f"{human_bytes(target_bytes)} is too large for {kept:g}s of audio",
                    "use a smaller --target-size, or keep more of the clip")
            file_bitrate = f"{max(16, int(target_kbps))}k"
        if has_real_video(info):
            if start and _seek_after_input(info):
                # An unindexed MPEG-TS/PS cannot seek before -i; decode from
                # the start and drop the window on the output side.
                args = ["-i", str(input_path), "-ss", f"{start:.6f}"]
                if duration is not None:
                    args += ["-t", f"{duration:.6f}"]
            else:
                args = [*time_args, "-i", str(input_path)]
        else:
            # Audio-only sources land on coarse container pages when they are
            # seeked before -i; seek after the input so Ogg/Opus extraction
            # honours the requested window.
            args = ["-i", str(input_path)]
            if start:
                args += ["-ss", f"{start:.6f}"]
            if duration is not None:
                args += ["-t", f"{duration:.6f}"]
        args += ["-vn", "-map", f"0:a:{track - 1}", "-c:a", codec]
        if file_bitrate:
            args += ["-b:a", file_bitrate]
        af: list[str] = []
        if opts.normalize:
            af.append(f"loudnorm=I={opts.target_lufs:g}:TP=-1.5:LRA=11")
            args += ["-ar", str(opts.sample_rate or 48000)]
        elif opts.sample_rate:
            args += ["-ar", str(opts.sample_rate)]
        if af:
            args += ["-af", ",".join(af)]
        if opts.channels:
            args += ["-ac", str(opts.channels)]
        args += ["-map_metadata", "0"]
        if windowed:
            # A cut rebases the sound but not the chapter table; copying it
            # leaves chapters pointing at the old timeline and can stretch the
            # reported format duration. The audio itself stays the right length.
            args += ["-map_chapters", "-1"]
        args += [str(output)]
        total_us = _duration_us(info, start, duration)
        if warnings and not opts.quiet:
            stream = sys.stderr if opts.json else sys.stdout
            for message in warnings:
                print(palette.amber(f"  warning: {message}"), file=stream)
        if opts.dry_run:
            if not opts.json and not opts.quiet:
                print(shell_join(engine.build_command(args)))
            planned = {"dry_run": True, "output": str(output),
                       "command": engine.build_command(args)}
            if warnings:
                planned["warnings"] = warnings
            results.append(planned)
            continue
        _atomic_run(engine, args, output, total_us, palette, opts.force,
                    "none" if opts.quiet or opts.json else opts.progress)
        result = {"input": str(input_path), "output": str(output),
                  "size": output.stat().st_size, "size_human": human_bytes(output.stat().st_size),
                  "codec": codec, "normalized": opts.normalize}
        if warnings:
            result["warnings"] = warnings
        results.append(result)
        if not opts.json and not opts.quiet:
            note = " · loudness-normalised" if opts.normalize else ""
            print(f"  {palette.green('✓')} {output.name}  {result['size_human']}{palette.dim(note)}")
    if opts.json:
        print(json.dumps(results if len(results) > 1 else results[0], indent=2, ensure_ascii=False))
    return 0


# --------------------------------------------------------------------------
# concat
# --------------------------------------------------------------------------
@dataclass
class _LayoutMismatch:
    detail: str
    keys: set[str]


def _layout_difference(expected: list[dict], actual: list[dict],
                       ignore: set[str] | None = None) -> _LayoutMismatch | None:
    """Describe how one input's full track layout differs from the first."""
    ignored = ignore or set()
    if len(expected) != len(actual):
        return _LayoutMismatch(
            f"{len(actual)} track{'s' if len(actual) != 1 else ''} "
            f"instead of {len(expected)}", {"tracks"})
    for index, (first, other) in enumerate(zip(expected, actual), 1):
        first_cmp = {key: value for key, value in first.items()
                     if key not in ignored}
        other_cmp = {key: value for key, value in other.items()
                     if key not in ignored}
        if first_cmp == other_cmp:
            continue
        details = []
        keys: set[str] = set()
        for key in ("type", "codec", "width", "height", "pix_fmt", "fps",
                    "rotation", "sample_rate", "channels", "layout",
                    "language", "title", "disposition"):
            if key in ignored:
                continue
            if key in first or key in other:
                if first.get(key) != other.get(key):
                    details.append(f"{key} {other.get(key)!r} vs {first.get(key)!r}")
                    keys.add(key)
        return _LayoutMismatch(f"track {index} differs ({', '.join(details)})",
                               keys)
    return None


def _layout_track_counts(layout: list[dict]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for entry in layout:
        kind = str(entry.get("type") or "?")
        counts[kind] = counts.get(kind, 0) + 1
    return counts


def _label_mismatch(first: dict, other: dict,
                    ignore: set[str] | None = None) -> _LayoutMismatch | None:
    """Compare only the tags and flags that concat cannot merge."""
    ignored = ignore or set()
    details = []
    keys: set[str] = set()
    for key in ("language", "title", "disposition"):
        if key in ignored:
            continue
        if first.get(key) != other.get(key):
            details.append(f"{key} {other.get(key)!r} vs {first.get(key)!r}")
            keys.add(key)
    return _LayoutMismatch(f"track differs ({', '.join(details)})", keys) if details else None


def _layout_metadata_args(layout: list[dict]) -> list[str]:
    """Carry the reference clip's track labels and flags into a re-encode.

    The concat filter creates fresh streams, so unlike the demuxer path it
    inherits neither tags nor dispositions. Set them on the mapped outputs.
    """
    args: list[str] = []
    for kind, spec in (("video", "v"), ("audio", "a")):
        entry = next((item for item in layout
                      if item.get("type") == kind
                      and not item.get("attached_pic")), None)
        if entry is None:
            continue
        for key in ("language", "title"):
            value = entry.get(key)
            if value:
                args += [f"-metadata:s:{spec}:0", f"{key}={value}"]
        flags = entry.get("disposition")
        if flags:
            args += [f"-disposition:{spec}:0", str(flags)]
    return args


def _layout_disposition_args(layout: list[dict]) -> list[str]:
    """Carry the first clip's track flags into a stream-copy join.

    The concat demuxer drops dispositions, so a default or forced subtitle
    track arrived unflagged even when every input agreed. Ordinals are counted
    per media type because audio-only joins map only audio and subtitle
    streams, while a normal join maps every stream.
    """
    specs = {"video": "v", "audio": "a", "subtitle": "s"}
    seen = {"video": 0, "audio": 0, "subtitle": 0}
    args: list[str] = []
    for entry in layout:
        kind = str(entry.get("type") or "")
        spec = specs.get(kind)
        if spec is None:
            continue
        ordinal = seen[kind]
        seen[kind] = ordinal + 1
        if entry.get("attached_pic"):
            continue
        flags = entry.get("disposition")
        if flags:
            args += [f"-disposition:{spec}:{ordinal}", str(flags)]
    return args


def _cover_art_source(infos: list[dict], suffix: str) -> int | None:
    """Pick one input whose cover art can be kept in an audio-only join."""
    if suffix.lower() not in COVER_ART_CONTAINERS:
        return None
    for index, info in enumerate(infos):
        video = info.get("video") or {}
        if video.get("attached_pic"):
            return index
    return None


@dataclass
class ConcatOptions:
    inputs: list[Path]
    output: Path | None = None
    output_is_dir: bool = False
    reencode: bool = False
    strip_metadata: bool = False
    preset: str = "web"
    quality: str = "balanced"
    force: bool = False
    dry_run: bool = False
    json: bool = False
    quiet: bool = False
    progress: str = "auto"


def _read_concat_list(path: Path) -> list[Path]:
    if not path.exists():
        raise KestrelError(
            f"concat list not found: {path}",
            "check the path, or pass the media files directly")
    if not path.is_file():
        raise KestrelError(
            f"not a concat list file: {path}",
            "pass a text file with one path per line")
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise KestrelError(
            f"cannot read concat list {path.name}: {exc.strerror or exc}",
            "check permissions or choose another file") from None
    except UnicodeDecodeError:
        raise KestrelError(
            f"concat list {path.name} is not UTF-8 text",
            "save it as UTF-8, with one path per line") from None
    def resolve(text: str) -> Path:
        candidate = Path(text)
        return candidate if candidate.is_absolute() else path.parent / candidate

    lines = text.splitlines()
    items: list[Path] = []
    for line in lines:
        entry = line.strip()
        if not entry or line.lstrip().startswith("#"):
            continue
        if "\x00" in line:
            raise KestrelError(
                f"concat list {path.name} contains a NUL character",
                "remove the NUL byte; list one plain text path per line")
        # A file name may legitimately start or end with a space, while a
        # list is also often indented for readability. Prefer the literal
        # line when it names something, then fall back to the trimmed form.
        # Using only the trimmed form silently joined clip.mp4 when the list
        # asked for "clip.mp4 " and both existed.
        candidate = resolve(line)
        if not candidate.exists() and line != entry:
            candidate = resolve(entry)
        items.append(candidate)
    return items


def concat(engine: Engine, opts: ConcatOptions, palette: Palette) -> int:
    if not opts.reencode and (opts.preset not in (None, "web")
                              or opts.quality not in (None, "balanced")):
        raise KestrelError("--preset and --quality only apply with --reencode",
                          "add --reencode to transcode, or drop the preset "
                          "for a stream copy")
    if len(opts.inputs) == 1 and opts.inputs[0].suffix.lower() in (".txt", ".list", ".concat"):
        listed = True
        inputs = _read_concat_list(opts.inputs[0])
    else:
        listed = False
        inputs = list(opts.inputs)
    # Check individual paths first so a short list containing a missing file
    # names that file instead of complaining about the number of entries.
    for path in inputs:
        if not path.exists():
            raise KestrelError(f"no such file: {path}",
                              "check the list paths" if listed
                              else "check the path and try again")
        if not path.is_file():
            raise KestrelError(f"not a media file: {path}",
                              "list video or audio files, not folders")
    if len(inputs) < 2:
        if listed:
            raise KestrelError(
                f"concat list {opts.inputs[0].name} needs at least two paths",
                "add another media path to the list, one per line")
        raise KestrelError("concat needs at least two inputs", "pass several files, or a .txt list")
    if not opts.reencode:
        for path in inputs:
            if "\n" in str(path) or "\r" in str(path):
                raise KestrelError(
                    "cannot stream-copy a file with a line break in its name: "
                    f"{path.name!r}",
                    "rename the file, or use --reencode, which joins without "
                    "a concat list")
    if opts.output:
        folder = expand_user(opts.output)
        output = folder / "concat.mp4" if opts.output_is_dir else folder
    else:
        output = Path("concat.mp4")
    if not output.suffix:
        raise KestrelError("concat output needs a file extension",
                          "use -o joined.mp4 (or .mkv, .webm, .mov)")
    if output.suffix.lower() not in MEDIA_EXTENSIONS or output.suffix.lower() in {
            ".gif", ".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}:
        raise KestrelError("concat output needs a video or audio container",
                          "use -o joined.mp4 (or .mkv, .webm, .mov, .m4a)")
    ensure_dir(output.parent, create=not opts.dry_run)
    if output.exists() and not opts.force:
        raise KestrelError(f"{output} already exists", "choose another name, or pass --force")
    _refuse_input_overwrite(inputs, output)
    if not opts.reencode and output.suffix.lower() == ".flac":
        # FLAC's STREAMINFO total-sample count survives a packet copy. The
        # joined file decodes to its full length, but every header reader
        # (including `kestrel probe`) reports only the first clip's duration,
        # so players truncate or show half the audio. Re-encoding is lossless.
        raise KestrelError(
            "FLAC stream copy keeps the first file's duration in the file header, "
            "so the joined file would report the wrong length",
            "use --reencode; FLAC re-encoding is lossless")
    infos = [summarize(engine, path, detail=True) for path in inputs]
    stills = [path for path, info in zip(inputs, infos) if is_still_image(info)]
    if stills:
        raise KestrelError(
            f"{stills[0].name} is a still image, not a timed clip",
            "turn stills into video first, or concatenate video/audio files")
    total_duration = sum((info.get("duration") or 0.0) for info in infos)
    total_us = int(total_duration * 1_000_000)
    # Cover art is a video stream in the container but not a track that has to
    # match between episodes. Leave it out of layout comparisons; audio-only
    # joins can keep one copy from the first input that has it.
    layouts = [
        [entry for entry in (info.get("stream_layout") or [])
         if not entry.get("attached_pic")]
        for info in infos
    ]

    if not opts.strip_metadata:
        for path, info, layout in zip(inputs, infos, layouts):
            chapters = int(info.get("chapters") or 0)
            if chapters:
                raise KestrelError(
                    f"{path.name} has {chapters} chapter "
                    f"marker{'s' if chapters != 1 else ''}, and concat does "
                    "not merge them",
                    "pass --strip-metadata to drop chapters, tags, attachments "
                    "and data tracks before joining")
            kinds = sorted({
                str(entry.get("type") or "unknown")
                for entry in layout
                if entry.get("type") not in ("video", "audio", "subtitle")
            })
            if kinds:
                if len(kinds) == 1:
                    article = "an" if kinds[0][:1].lower() in "aeiou" else "a"
                    what = f"{article} {kinds[0]} track"
                else:
                    what = f"{'/'.join(kinds)} tracks"
                raise KestrelError(
                    f"{path.name} has {what}, which concat cannot carry",
                    "pass --strip-metadata to drop chapters, tags, attachments "
                    "and data tracks before joining")

    reencode_tag_args: list[str] = []
    if opts.reencode:
        # The filter graph carries one video and one audio track. Copying
        # extra tracks is not possible there, so refuse instead of silently
        # dropping them the way a plain -map [outv] would.
        for path, layout in zip(inputs, layouts):
            counts = _layout_track_counts(layout)
            if counts.get("subtitle"):
                raise KestrelError(
                    f"{path.name} has {counts['subtitle']} subtitle "
                    f"track{'s' if counts['subtitle'] != 1 else ''}, which "
                    "--reencode cannot carry",
                    "burn the subtitles into the picture first, or stream-copy "
                    "clips that share the same full track layout")
            if counts.get("audio", 0) > 1:
                raise KestrelError(
                    f"{path.name} has {counts['audio']} audio tracks, but "
                    "--reencode keeps one",
                    "remove the extra audio tracks first, or stream-copy clips "
                    "that share the same full track layout")
            if counts.get("video", 0) > 1:
                raise KestrelError(
                    f"{path.name} has {counts['video']} video tracks, but "
                    "--reencode keeps one",
                    "remove the extra video tracks first, or stream-copy clips "
                    "that share the same full track layout")
        # Re-encoding creates one fresh track per kind. Like the stream-copy
        # path it can only carry one set of labels and flags, so a mismatched
        # join would mislabel the whole output. Refuse unless the labels are
        # explicitly stripped, and carry the labels when every clip agrees.
        if not opts.strip_metadata:
            reference: list[dict] = []
            for kind, label in (("video", "video"), ("audio", "audio")):
                candidates = []
                for path, layout in zip(inputs, layouts):
                    entry = next((item for item in layout
                                  if item.get("type") == kind
                                  and not item.get("attached_pic")), None)
                    if entry is not None:
                        candidates.append((path, entry))
                if len(candidates) < 2:
                    if candidates:
                        reference.append(candidates[0][1])
                    continue
                reference.append(candidates[0][1])
                for path, entry in candidates[1:]:
                    # A single output track makes default/forced flags
                    # meaningless; only labels can be misapplied.
                    difference = _label_mismatch(candidates[0][1], entry,
                                                 ignore={"disposition"})
                    if difference:
                        raise KestrelError(
                            f"{path.name} has a different {label} track label: "
                            f"{difference.detail}",
                            "--reencode creates one fresh track and cannot "
                            "merge labels or flags; align them, or pass "
                            "--strip-metadata to drop them")
            reencode_tag_args = _layout_metadata_args(reference)

    if not opts.reencode:
        first = infos[0].get("video") or {}
        first_audio = infos[0].get("audio") or {}
        first_has_video = has_real_video(infos[0])
        problem = _stream_copy_problem(infos[0], output.suffix)
        if problem:
            raise KestrelError(problem, _stream_copy_hint(output.suffix))
        for info in infos[1:]:
            video = info.get("video") or {}
            if has_real_video(info) != first_has_video:
                raise KestrelError(
                    "some inputs have video and some do not",
                    "concat needs the same streams in every file; use --reencode "
                    "for video, or remove audio-only files")
            if first_has_video and (video.get("codec") != first.get("codec")
                                    or video.get("width") != first.get("width")
                                    or video.get("height") != first.get("height")):
                raise KestrelError("the inputs do not share codec/resolution",
                                  "use `--reencode` to join mismatched files safely")
            if first_has_video and video.get("pix_fmt") != first.get("pix_fmt"):
                raise KestrelError(
                    "the inputs do not share a pixel format",
                    f"{first.get('pix_fmt') or 'unknown'} vs "
                    f"{video.get('pix_fmt') or 'unknown'} would be decoded with the "
                    "first clip's colour layout and corrupt the join; use "
                    "`--reencode` to convert every clip to one pixel format")
            if first_has_video and bool(video.get("hdr")) != bool(first.get("hdr")):
                raise KestrelError(
                    "some inputs are HDR and some are SDR",
                    "stream copy cannot change colour interpretation between clips; "
                    "tone-map the HDR clip with `kestrel convert --tonemap` first, "
                    "or deliver the two ranges separately")
            if first_has_video:
                for key, label in (
                    ("color_transfer", "transfer"),
                    ("color_primaries", "primaries"),
                    ("color_space", "matrix"),
                    ("color_range", "range"),
                ):
                    first_value, next_value = first.get(key), video.get(key)
                    if first_value and next_value and first_value != next_value:
                        raise KestrelError(
                            "the inputs do not share colour metadata",
                            f"{label} {first_value} vs {next_value} would show one "
                            "clip with the wrong colours; re-encode them to a "
                            "common colour space before joining")
            if first_has_video and video.get("rotation") != first.get("rotation"):
                raise KestrelError(
                    "the inputs are rotated differently",
                    "stream copy would show one clip with the wrong orientation; "
                    "use `--reencode` to normalise rotation")
            first_fps, next_fps = first.get("fps"), video.get("fps")
            if first_has_video and first_fps and next_fps and abs(float(first_fps) - float(next_fps)) > 0.01:
                raise KestrelError(
                    "the inputs do not share a frame rate",
                    f"{first_fps:g} fps vs {next_fps:g} fps would distort timing when "
                    "stream-copied; use `--reencode` to normalise the frame rate")
            audio = info.get("audio") or {}
            if bool(audio) != bool(first_audio):
                raise KestrelError("some inputs have audio and some do not",
                                  "use `--reencode` to add silence and keep the join in sync")
            if audio and (not first_audio.get("sample_rate")
                          or not audio.get("sample_rate")
                          or not first_audio.get("channels")
                          or not audio.get("channels")):
                # Both sides can carry the same broken header, so equality
                # alone is not enough. A 1 GHz WAV used to pass this check and
                # be copied with its nonsense rate intact.
                raise KestrelError(
                    "the inputs have unreadable audio format metadata",
                    "stream copy cannot verify their sample rate and channels; "
                    "the file header is broken, so repair or replace the source")
            if audio and any(audio.get(key) != first_audio.get(key)
                             for key in ("codec", "sample_rate", "channels")):
                raise KestrelError("the inputs do not share audio format",
                                  "use `--reencode` to normalise codec, sample rate and channels")
            first_layout, next_layout = first_audio.get("layout"), audio.get("layout")
            if first_layout and next_layout and first_layout != next_layout:
                raise KestrelError(
                    "the inputs do not share a channel layout",
                    f"{first_layout} vs {next_layout} would relabel one clip's "
                    "channels and put sound in the wrong speakers; use "
                    "`--reencode` to normalise the layout")
        # The checks above only compare the first video and audio track. The
        # concat demuxer maps streams by position, so a second audio or
        # subtitle track in only one clip was previously dropped without a
        # word. Require the whole layout to match instead.
        ignored = ({"language", "title", "disposition"}
                   if opts.strip_metadata else None)
        for path, layout in zip(inputs[1:], layouts[1:]):
            difference = _layout_difference(layouts[0], layout, ignore=ignored)
            if difference:
                if difference.keys <= {"language", "title", "disposition"}:
                    hint = ("stream copy keeps the first clip's track labels "
                            "and flags for every segment; align them, or pass "
                            "--strip-metadata to drop them")
                else:
                    hint = ("stream copy preserves tracks by position and "
                            "cannot drop or reorder them; remove the extra "
                            "track first, or stream-copy clips that share the "
                            "same full layout")
                raise KestrelError(
                    f"{path.name} has a different track layout: "
                    f"{difference.detail}", hint)
        subtitle_args = _subtitle_copy_args(infos[0], output.suffix)
        disposition_args = ([] if opts.strip_metadata
                            else _layout_disposition_args(
                                infos[0].get("stream_layout") or []))
        # Keep the concat list in the system temp folder.  The entries are
        # absolute paths, and this keeps --dry-run free to run before the
        # output folder exists.
        listfile: Path | None = None
        try:
            with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False,
                                             encoding="utf-8") as handle:
                listfile = Path(handle.name)
                for path, info in zip(inputs, infos):
                    handle.write(f"file '{ffconcat_quote(safe_resolve(path))}'\n")
                    # Without an explicit duration the concat demuxer derives
                    # the next offset from the last timestamp and drops the
                    # final packet's duration. MPEG-TS/PS audio has no packet
                    # duration in the container, so every seam then overlapped
                    # by one frame: probe reported the join short and some
                    # players skipped the seam frame.
                    duration = info.get("duration")
                    if (isinstance(duration, (int, float))
                            and 0 < float(duration) < 1e9):
                        handle.write(f"duration {float(duration):.6f}\n")
        except OSError as exc:
            if listfile is not None:
                try:
                    listfile.unlink()
                except OSError:
                    pass
            raise KestrelError(
                f"cannot create the concat list: {exc.strerror or exc}",
                "check the temporary folder and free space (TMPDIR)",
            ) from None
        try:
            args = ["-f", "concat", "-safe", "0", "-i", str(listfile)]
            if not first_has_video:
                # The concat demuxer would expose every part's cover art as a
                # separate video stream. Keep one copy from a real input
                # instead, and let the joined audio carry the timing.
                cover = (None if opts.strip_metadata
                         else _cover_art_source(infos, output.suffix))
                if cover is not None:
                    args += ["-i", str(inputs[cover])]
                args += ["-map", "0:a?", "-map", "0:s?"]
                if cover is not None:
                    args += ["-map", "1:v?", "-disposition:v", "attached_pic"]
            elif opts.strip_metadata:
                args += ["-map", "0:v?", "-map", "0:a?", "-map", "0:s?"]
            else:
                args += ["-map", "0"]
            if opts.strip_metadata:
                args += ["-map_metadata", "-1", "-map_chapters", "-1"]
            args += ["-c", "copy", *subtitle_args, *disposition_args,
                     "-avoid_negative_ts", "make_zero",
                     *preset_mod.mpeg_ps_muxer_args(output.suffix), str(output)]
            if opts.dry_run:
                if not opts.json and not opts.quiet:
                    print(shell_join(engine.build_command(args)))
            else:
                _atomic_run(engine, args, output, total_us, palette, True,
                            "none" if opts.quiet or opts.json else opts.progress)
        finally:
            try:
                listfile.unlink()
            except OSError:
                pass
    else:
        preset = get_checked(opts.preset)
        if opts.quality not in preset_mod.QUALITY_CHOICES:
            raise KestrelError(f"unknown quality {opts.quality!r}",
                              "choose high, balanced or small")
        suffix = output.suffix.lower()
        if not any(has_real_video(info) for info in infos):
            # Audio-only inputs join through the audio concat filter; mixed
            # sample rates and channel counts normalise to the first clip.
            if preset.kind in ("thumbnail", "gif"):
                raise KestrelError("--reencode needs an audio or video preset",
                                  "try --preset audio or web")
            for path, info in zip(inputs, infos):
                if not info.get("audio"):
                    raise KestrelError(
                        f"{path.name} has no audio track",
                        "concat needs audio in every file; remove the silent file")
                audio_meta = info["audio"]
                if not (audio_meta.get("sample_rate") and audio_meta.get("channels")):
                    # The rate and channel count also determine how many
                    # samples the file contains. Re-encoding a header that
                    # claims 1 GHz would emit an empty track, so refuse.
                    raise KestrelError(
                        f"{path.name} has unreadable audio metadata",
                        "its sample rate or channel count is missing or "
                        "impossible; repair the file before joining")
            acodec, abitrate = preset_mod.audio_only_for_container(preset, suffix)
            acodec = acodec or "aac"
            if suffix not in preset_mod.AUDIO_IN_CONTAINERS:
                raise KestrelError(
                    f"cannot write audio-only {suffix} files",
                    "choose .mp4, .mkv, .mpg, .ts or an audio container such "
                    "as .m4a, .mp3, .mka, .opus, .ogg, .flac or .wav")
            audio_error = preset_mod.audio_container_error(acodec, suffix)
            if audio_error:
                raise KestrelError(audio_error,
                                  "choose a matching output extension or preset")
            if not engine.has_encoder(acodec):
                raise KestrelError(
                    f"this engine has no {acodec} audio encoder",
                    "run `kestrel doctor` to list available encoders")
            first_audio = infos[0]["audio"]
            sample_rate = int(first_audio.get("sample_rate") or 48000)
            layout = first_audio.get("layout") or {
                1: "mono", 2: "stereo", 6: "5.1", 8: "7.1",
            }.get(int(first_audio.get("channels") or 2), "stereo")
            chains = [
                f"[{index}:a:0]aresample={sample_rate}:async=1,"
                f"aformat=sample_fmts=fltp:channel_layouts={layout},"
                f"asetpts=PTS-STARTPTS[a{index}]"
                for index in range(len(inputs))
            ]
            joined = "".join(f"[a{index}]" for index in range(len(inputs)))
            chains.append(f"{joined}concat=n={len(inputs)}:v=0:a=1[outa]")
            args = []
            for path in inputs:
                args += ["-i", str(path)]
            cover = (None if opts.strip_metadata
                     else _cover_art_source(infos, suffix))
            if cover is not None:
                # Keep one cover image; the audio filter graph only produces
                # the joined sound.
                args += ["-i", str(inputs[cover])]
            args += ["-filter_complex", ";".join(chains), "-map", "[outa]"]
            if cover is not None:
                args += ["-map", f"{len(inputs)}:v?",
                         "-disposition:v", "attached_pic", "-c:v", "copy"]
            args += ["-c:a", acodec]
            if abitrate:
                args += ["-b:a", abitrate]
        else:
            if preset.kind in ("audio", "thumbnail", "gif"):
                raise KestrelError("--reencode needs a video preset",
                                  "try --preset web or archive")
            for path, info in zip(inputs, infos):
                if not has_real_video(info):
                    raise KestrelError(
                        f"{path.name} has no video track",
                        "concat joins video; remove audio-only files or convert them first")
            hdr_flags = [bool((info.get("video") or {}).get("hdr"))
                         for info in infos]
            if any(hdr_flags):
                if not all(hdr_flags):
                    raise KestrelError(
                        "some inputs are HDR and some are SDR",
                        "re-encoding cannot combine the two ranges; tone-map "
                        "the HDR clips with `kestrel convert --tonemap` first, "
                        "or keep them as separate deliveries")
                if preset.name != "hdr":
                    raise KestrelError(
                        "the inputs are HDR, but this preset re-encodes to SDR",
                        "add `--preset hdr` to keep HDR, or tone-map the clips "
                        "first with `kestrel convert --tonemap`")
            elif preset.name == "hdr":
                raise KestrelError(
                    "the inputs are SDR, but the hdr preset needs HDR input",
                    "drop `--preset hdr`, or use HDR source clips")
            codec = preset.video_codec or "libx264"
            container_error = preset_mod.validate_container(codec, suffix)
            if container_error:
                raise KestrelError(container_error,
                                  "choose a matching output extension or a different preset")

            # The concat filter requires every segment to share resolution, pixel
            # format, frame rate and audio parameters.  Normalise all inputs to the
            # first clip instead of letting FFmpeg fail halfway through.
            first = infos[0]["video"]
            width = int(first.get("width") or 0)
            height = int(first.get("height") or 0)
            if not width or not height:
                raise KestrelError(f"cannot read the frame size of {inputs[0].name}",
                                  "probe the file or try a different input")
            ratio = 1.0
            if preset.max_width and width > preset.max_width:
                ratio = min(ratio, preset.max_width / width)
            if preset.max_height and height > preset.max_height:
                ratio = min(ratio, preset.max_height / height)
            width = ensure_even(max(2, round(width * ratio)))
            height = ensure_even(max(2, round(height * ratio)))

            fps = first.get("fps")
            fps_filter = f",fps={float(fps):g}" if fps else ""
            source_formats = {(info.get("video") or {}).get("pix_fmt") for info in infos}
            pix_fmt = preset.pix_fmt
            if pix_fmt is None and len(source_formats) == 1 and None not in source_formats:
                pix_fmt = source_formats.pop()
            pix_fmt = pix_fmt or "yuv420p"

            audio_present = [bool(info.get("audio")) for info in infos]
            has_audio = any(audio_present)
            chains: list[str] = []
            for index, info in enumerate(infos):
                # setpts must come before fps: doing it the other way round makes
                # the concat filter fall back to 25 fps and drop frames.
                chains.append(
                    f"[{index}:v:0]scale={width}:{height}:force_original_aspect_ratio=decrease:flags=lanczos,"
                    f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1,"
                    f"setpts=PTS-STARTPTS{fps_filter},format={pix_fmt}[v{index}]"
                )
                if not has_audio:
                    continue
                if audio_present[index]:
                    chains.append(
                        f"[{index}:a:0]aresample=48000:async=1,"
                        f"aformat=sample_fmts=fltp:channel_layouts=stereo,"
                        f"asetpts=PTS-STARTPTS[a{index}]"
                    )
                else:
                    # Keep the joined file's timeline intact by filling gaps with
                    # silence rather than dropping audio for every clip.
                    silence = max(0.1, info.get("duration") or 0.0)
                    chains.append(
                        f"anullsrc=r=48000:cl=stereo,atrim=duration={silence:.3f},"
                        f"asetpts=PTS-STARTPTS[a{index}]"
                    )
            joined = ("".join(f"[v{index}][a{index}]" for index in range(len(inputs)))
                      if has_audio else "".join(f"[v{index}]" for index in range(len(inputs))))
            chains.append(f"{joined}concat=n={len(inputs)}:v=1:a={1 if has_audio else 0}"
                          "[outv]" + ("[outa]" if has_audio else ""))

            args = []
            for path in inputs:
                args += ["-i", str(path)]
            args += ["-filter_complex", ";".join(chains), "-map", "[outv]"]
            if has_audio:
                args += ["-map", "[outa]"]
            crf = preset_mod.crf_for(preset, opts.quality)
            args += ["-c:v", codec]
            if crf is not None:
                args += ["-crf", str(crf)]
                if codec in ("libaom-av1", "libsvtav1", "libvpx-vp9"):
                    args += ["-b:v", "0"]
            if preset.encoder_preset and codec in ("libx264", "libx265"):
                args += ["-preset", preset.encoder_preset]
            if preset.encoder_preset and codec in ("libaom-av1", "libsvtav1") and preset.encoder_preset.isdigit():
                args += ["-cpu-used", preset.encoder_preset]
            args += ["-pix_fmt", pix_fmt]
            args += list(preset.extra)
            if has_audio:
                acodec, abitrate = preset_mod.audio_for_container(preset, suffix)
                acodec = acodec or "aac"
                audio_error = preset_mod.validate_container(acodec, suffix)
                if audio_error:
                    raise KestrelError(audio_error,
                                      "choose a matching output extension or preset")
                args += ["-c:a", acodec]
                if abitrate:
                    args += ["-b:a", abitrate]
        args += reencode_tag_args
        if opts.strip_metadata:
            args += ["-map_metadata", "-1", "-map_chapters", "-1"]
        if suffix in (".mp4", ".m4v", ".mov"):
            args += ["-movflags", "+faststart"]
        args += [*preset_mod.mpeg_ps_muxer_args(suffix), str(output)]
        if opts.dry_run:
            if not opts.json and not opts.quiet:
                print(shell_join(engine.build_command(args)))
        else:
            _atomic_run(engine, args, output, total_us, palette, True,
                        "none" if opts.quiet or opts.json else opts.progress)

    result = {"inputs": [str(path) for path in inputs], "output": str(output),
              "dry_run": opts.dry_run, "duration": total_duration}
    if not opts.dry_run:
        result["size"] = output.stat().st_size
        result["size_human"] = human_bytes(output.stat().st_size)
    if opts.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    elif not opts.quiet and not opts.dry_run:
        print(f"  {palette.green('✓')} {output.name}  {result['size_human']}  {palette.dim(f'{len(inputs)} clips · {human_duration(total_duration)}')}")
    return 0


# --------------------------------------------------------------------------
# batch
# --------------------------------------------------------------------------
@dataclass
class BatchOptions:
    inputs: list[Path]
    outdir: Path
    preset: str = "auto"
    quality: str = "balanced"
    target_size: str | None = None
    target_bitrate: str | None = None
    tonemap: bool = False
    workers: int = 2
    resume: bool = False
    force: bool = False
    dry_run: bool = False
    json: bool = False
    quiet: bool = False
    # Layout root for a recursive scan: nested sources keep their folder path
    # relative to this root even when only a deep subfolder contains media.
    base: Path | None = None


_AUDIO_SUFFIXES = {
    ".aac", ".aif", ".aiff", ".alac", ".flac", ".m4a", ".mka", ".mp3",
    ".oga", ".ogg", ".opus", ".wav", ".wma",
}
_STILL_SUFFIXES = {
    ".bmp", ".jpeg", ".jpg", ".png", ".tif", ".tiff", ".webp",
}
_THUMBNAIL_SUFFIXES = {".jpeg", ".jpg", ".png", ".webp"}


def output_suffix(engine: Engine, path: Path, preset: Preset) -> str:
    """Output extension for one input; auto keeps audio audio and photos still."""
    if preset.name != "auto":
        return preset.container
    source = path.suffix.lower()
    if source not in _AUDIO_SUFFIXES and source not in _STILL_SUFFIXES:
        return preset.container
    try:
        info = summarize(engine, path)
    except KestrelError:
        # A broken file will fail its own job with the real error.
        return preset.container
    if is_still_image(info):
        if source in _THUMBNAIL_SUFFIXES:
            return source
        return preset_mod.get("thumbnail").container
    if not info.get("video"):
        return preset_mod.get("audio").container
    return preset.container


def batch_output_paths(inputs: list[Path], outdir: Path, suffix: str | list[str],
                       base: Path | None = None) -> list[Path]:
    """Choose collision-safe outputs, preserving a useful relative layout.

    Inputs from one folder keep plain basenames. Inputs from several folders
    keep their path relative to the common parent, so ``a/clip.mov`` and
    ``b/clip.mov`` become ``out/a/clip.mp4`` and ``out/b/clip.mp4`` instead of
    overwriting one another. If two sources still collide, the source suffix is
    added (``clip-mov.mp4`` / ``clip-mkv.mp4``).

    ``suffix`` is one container for every output, or a list with one suffix per
    input (the auto preset uses this to keep audio as audio).
    ``base`` overrides the common parent, which lets callers such as the folder
    watcher keep paths relative to the watched root even when only part of the
    tree currently contains media.
    """
    resolved = [safe_resolve(p) for p in inputs]
    if isinstance(suffix, str):
        suffixes = [suffix] * len(resolved)
    else:
        suffixes = list(suffix)
    if len(suffixes) != len(resolved):
        raise ValueError("suffix list must match the number of inputs")
    if base is not None:
        common: Path | None = safe_resolve(Path(base))
    else:
        try:
            # Compare the paths as the user gave them, not their symlink
            # targets: one link to another drive must not turn every sibling
            # output into a copy of the absolute path.
            common = Path(os.path.commonpath(
                [os.path.abspath(str(p.parent)) for p in inputs]))
        except ValueError:
            common = None
    candidates: list[Path] = []
    for original, path, file_suffix in zip(inputs, resolved, suffixes):
        original_abs = Path(os.path.abspath(original))
        relative: Path | None = None
        if common is not None and path.parent != common:
            try:
                relative = path.relative_to(common)
            except ValueError:
                # A symlink inside a watched folder can point outside it.
                # Keep its own name instead of crashing on the unresolvable
                # relative path.
                try:
                    relative = original_abs.relative_to(common)
                except ValueError:
                    relative = None
        if relative is None:
            relative = Path(original.name)
        else:
            # Preserve the source folder layout but keep the name the user
            # sees, even when the final component is a symlink.
            relative = relative.with_name(original.name)
        candidates.append((outdir / relative).with_suffix(file_suffix))
    seen: set[str] = set()
    counts: dict[str, int] = {}
    for candidate in candidates:
        key = str(candidate).casefold()
        counts[key] = counts.get(key, 0) + 1
    outputs: list[Path] = []
    for path, candidate in zip(resolved, candidates):
        key = str(candidate).casefold()
        if counts[key] > 1:
            tag = path.suffix.lstrip(".").lower() or "source"
            candidate = candidate.with_name(f"{candidate.stem}-{tag}{candidate.suffix}")
            key = str(candidate).casefold()
        if key in seen:
            tag = path.suffix.lstrip(".").lower() or "source"
            counter = 2
            while str(candidate).casefold() in seen:
                candidate = candidate.with_name(
                    f"{candidate.stem}-{counter}{candidate.suffix}")
                counter += 1
            key = str(candidate).casefold()
        seen.add(key)
        outputs.append(candidate)
    return outputs


def _settings_match(recorded: dict, current: dict) -> bool:
    """True when a stored settings document matches the current one.

    Fields added to the settings schema default to None, so an older manifest
    or watch state that predates a field keeps its resume behaviour instead of
    re-encoding the whole folder after an upgrade. Boolean fields added later
    default to false, so a missing key means false rather than a mismatch.
    """
    for key, value in current.items():
        stored = recorded.get(key)
        if stored == value:
            continue
        if isinstance(value, bool) and stored is None and value is False:
            continue
        return False
    return True


def batch_job_is_current(previous: dict | None, input_path: Path, output: Path,
                         settings: dict | None = None) -> bool:
    """True when a previous successful job still matches the source and settings.

    Resume is make-like: a done job is only skipped while its output exists,
    the source has not changed since that run, and the encode settings still
    match. Older manifests without source or settings metadata are considered
    current so an upgrade does not silently redo a whole folder.
    """
    if (not isinstance(previous, dict) or previous.get("status") != "done"
            or not output.is_file()):
        # A folder, pipe or device at the recorded path is not a finished
        # encode. Treat it as stale so the normal overwrite guard can report
        # the special file instead of silently skipping the job as done.
        return False
    # The same input can gain a different output name when another source is
    # added to the run (for example a/ clip.mp4 becoming out/a/clip.mp4).
    # Skipping then would report success while the expected file is missing.
    # A very old manifest without an output field keeps its prior behaviour.
    recorded_output = previous.get("output")
    if recorded_output is not None:
        if not isinstance(recorded_output, str) or not recorded_output:
            return False
        try:
            if safe_resolve(Path(recorded_output)) != safe_resolve(output):
                return False
        except (OSError, ValueError):
            # A hand-edited or damaged manifest is data, not an instruction:
            # an unresolvable path means the job is not current.
            return False
    if settings is not None:
        recorded = previous.get("settings")
        if isinstance(recorded, dict) and not _settings_match(recorded, settings):
            return False
    try:
        stat = input_path.stat()
    except OSError:
        return False
    recorded_mtime = previous.get("input_mtime_ns")
    if recorded_mtime is not None and recorded_mtime != stat.st_mtime_ns:
        return False
    recorded_size = previous.get("input_size")
    if recorded_size is not None and recorded_size != stat.st_size:
        return False
    return True


def _batch_owns_output(previous: dict | None, output: Path) -> bool:
    """True when a finished job may replace this output under ``--resume``.

    A recorded, resolvable output must be the same path. A changed preset or
    container computes a different name; that new path can already hold an
    unrelated file (or an older result from the other preset), so it goes
    through the ordinary overwrite guard instead of being replaced silently.
    Older manifests without an output field, and damaged NUL paths, keep the
    pre-existing behaviour: the job belongs to the CLI-computed path.
    """
    if not isinstance(previous, dict) or previous.get("status") != "done":
        return False
    recorded = previous.get("output")
    if not isinstance(recorded, str) or not recorded.strip():
        # A very old manifest has no output field. Keep its prior behaviour:
        # the CLI-computed path is the job's output.
        return True
    try:
        recorded_path = safe_resolve(Path(recorded))
    except (OSError, ValueError):
        # NUL bytes and other unresolvable paths are damaged cache data, not
        # an instruction. Ignore the recorded name and redo the job at the
        # path the current command planned.
        return True
    return recorded_path == safe_resolve(output)


def _validate_target_size(value: str | None) -> None:
    if value is None:
        return
    if not str(value).strip():
        raise KestrelError("--target-size needs a size, such as 25M",
                          "give a size or drop the flag")
    try:
        size = parse_size(value)
    except ValueError as exc:
        raise KestrelError(str(exc), "use a size such as 25M or 700MB") from None
    if size < 1:
        raise KestrelError("--target-size must be greater than zero",
                          "use a size such as 25M or 700MB")


def _validate_target_bitrate(value: str | None) -> None:
    if value is None:
        return
    if not str(value).strip():
        raise KestrelError("--target-bitrate needs a bitrate, such as 4M",
                          "give a bitrate or drop the flag")
    if not _valid_bitrate(value):
        raise KestrelError(f"cannot understand bitrate {value!r}",
                          "use 800k, 4M or 2.5M")
    if not 8 <= _parse_bitrate(value) <= MAX_VIDEO_BITRATE_KBPS:
        raise KestrelError(f"bitrate {value} is outside the usable range",
                          "choose between 8k and 700M, such as 800k or 4M")


def _validate_targets(size: str | None, bitrate: str | None) -> None:
    _validate_target_size(size)
    _validate_target_bitrate(bitrate)
    if size and bitrate:
        raise KestrelError(
            "--target-size and --target-bitrate are mutually exclusive",
            "keep one budget: size for upload caps, bitrate for streaming")


def batch(engine: Engine, opts: BatchOptions, palette: Palette) -> int:
    if not opts.inputs:
        raise KestrelError("no media files found",
                          "pass files, a folder, or a quoted glob such as `clips/*.mov`")
    if not 1 <= opts.workers <= 64:
        raise KestrelError("--workers must be between 1 and 64",
                          "use 1 to encode one at a time, or 4 for a typical machine")
    _validate_targets(opts.target_size, opts.target_bitrate)
    preset = get_checked(opts.preset)
    for input_path in opts.inputs:
        if not input_path.exists():
            raise KestrelError(f"no such file: {input_path}", "check the glob or path")
    if safe_resolve(opts.outdir) in {safe_resolve(path).parent for path in opts.inputs}:
        raise KestrelError(
            "output folder would overwrite the source files",
            "choose a separate -o folder such as ./converted")
    if preset.name == "auto":
        suffixes = [output_suffix(engine, path, preset) for path in opts.inputs]
    else:
        suffixes = preset.container
    jobs: list[tuple[Path, Path]] = []
    input_paths = {safe_resolve(path) for path in opts.inputs}
    for input_path, output in zip(opts.inputs,
                                  batch_output_paths(opts.inputs, opts.outdir, suffixes,
                                                     base=opts.base)):
        resolved_output = safe_resolve(output)
        # An output may only be compared with its own source by accident: one
        # input can already live inside the output folder, so another input's
        # planned output can land on it. Check every output against every
        # source before anything is encoded; --force must never overwrite a
        # source either.
        if resolved_output in input_paths:
            raise KestrelError(
                f"batch output would overwrite an input file: {output}",
                "choose an output folder outside the source tree, or rename "
                "one of the inputs")
        jobs.append((input_path, output))

    # A dry run validates the destination but must not create it.
    ensure_dir(opts.outdir, create=not opts.dry_run)
    if opts.dry_run:
        if not opts.json and not opts.quiet:
            for input_path, output in jobs:
                print(f"{input_path} -> {output}")
        if opts.json:
            print(json.dumps({"dry_run": True, "jobs": [{"input": str(i), "output": str(o)} for i, o in jobs]}, indent=2))
        return 0

    manifest_path = opts.outdir / "kestrel-batch.json"
    manifest: dict = {"version": 1, "started": time.time(),
                      "target_size": opts.target_size,
                      "target_bitrate": opts.target_bitrate, "jobs": {}}
    rebuilt = False
    if manifest_path.exists():
        try:
            loaded = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            # A manifest is a cache, not an instruction. Absurdly deep JSON
            # exhausts the parser's recursion budget; rebuild it instead of
            # failing the whole batch with a traceback.
            loaded = None
        if isinstance(loaded, dict):
            manifest = loaded
        else:
            rebuilt = True
    recorded_jobs = manifest.get("jobs")
    if not isinstance(recorded_jobs, dict):
        recorded_jobs = {}
        rebuilt = True
    clean_jobs = {key: value for key, value in recorded_jobs.items()
                  if isinstance(key, str) and isinstance(value, dict)}
    if len(clean_jobs) != len(recorded_jobs):
        rebuilt = True
    manifest["jobs"] = clean_jobs
    if rebuilt and not opts.quiet:
        # --json promises one document on stdout. A recovery warning is
        # diagnostic, so keep it beside the errors on stderr instead of
        # turning the JSON into an unparseable stream.
        stream = sys.stderr if opts.json else sys.stdout
        print(palette.amber("  warning: ignoring unreadable batch manifest; rebuilding it"),
              file=stream)
    lock = threading.Lock()
    results: list[dict] = []
    settings = {"preset": opts.preset, "quality": opts.quality,
                "target_size": opts.target_size,
                "target_bitrate": opts.target_bitrate,
                "tonemap": opts.tonemap}

    def work(input_path: Path, output: Path) -> dict:
        key = str(safe_resolve(input_path))
        with lock:
            previous = manifest["jobs"].get(key)
        if opts.resume and not opts.force and batch_job_is_current(previous, input_path,
                                                                  output, settings):
            try:
                size = output.stat().st_size
            except OSError:
                # The output vanished between the current check and this
                # stat. Treat the job as stale and encode it again rather
                # than failing the whole batch with a traceback.
                pass
            else:
                return {"input": str(input_path), "output": str(output),
                        "status": "skipped", "size": size}
        # A done job from an earlier run owns the output it recorded; with
        # --resume the source or settings changed, so replace that file rather
        # than failing the overwrite guard. A different planned path (a preset
        # change) is not owned: it may hold an unrelated file and must be
        # guarded normally.
        reencode_owned = bool(opts.resume
                              and _batch_owns_output(previous, output))
        try:
            input_stat = input_path.stat()
        except OSError as exc:
            hint = "check permissions and that the file still exists"
            result = {"input": str(input_path), "output": str(output), "status": "error",
                      "error": str(exc), "hint": hint}
            with lock:
                manifest["jobs"][key] = {"input": str(input_path), "output": str(output),
                                         "status": "error", "error": str(exc),
                                         "hint": hint, "updated": time.time()}
                atomic_write_text(manifest_path, json.dumps(manifest, indent=2))
            result["status"] = "error"
            return result
        ensure_dir(output.parent)
        conv = ConvertOptions(
            inputs=[input_path], output=output, preset=opts.preset, quality=opts.quality,
            target_size=opts.target_size, target_bitrate=opts.target_bitrate,
            tonemap=opts.tonemap, output_is_exact=True,
            force=opts.force or reencode_owned,
            quiet=True, json=True, progress="none",
        )
        try:
            chosen = preset
            if chosen.name == "auto":
                chosen = resolve_auto(engine, input_path, conv)
                conv.preset = chosen.name
            run_opts = conv
            if preset.name == "auto" and chosen.kind == "thumbnail":
                # Auto turned a photo into a still; a video size or bitrate
                # budget has no meaning there, so keep the photo out of it.
                run_opts = replace(conv, target_size=None, target_bitrate=None)
            plan = build_plan(engine, input_path, chosen, run_opts)
            result = _execute(engine, plan, run_opts, palette, silent=True)
            status = "done"
            error = None
        except KestrelError as exc:
            result = {"input": str(input_path), "output": str(output), "status": "error",
                      "error": exc.message, "hint": exc.hint}
            status, error = "error", exc.message
        entry = {"input": str(input_path), "output": str(output),
                 "status": status, "error": error,
                 "hint": result.get("hint"),
                 "settings": settings,
                 "input_mtime_ns": input_stat.st_mtime_ns,
                 "input_size": input_stat.st_size,
                 "updated": time.time(),
                 "size": result.get("size")}
        if result.get("warnings"):
            entry["warnings"] = result["warnings"]
        with lock:
            manifest["jobs"][key] = entry
            atomic_write_text(manifest_path, json.dumps(manifest, indent=2))
        result["status"] = status
        return result

    started = time.monotonic()
    if opts.workers <= 1:
        for input_path, output in jobs:
            result = work(input_path, output)
            results.append(result)
            _print_batch_line(result, palette, opts.quiet or opts.json, opts.outdir)
    else:
        pool = ThreadPoolExecutor(max_workers=opts.workers)
        futures: dict = {}
        try:
            futures = {pool.submit(work, input_path, output): (input_path, output)
                       for input_path, output in jobs}
            for future in as_completed(futures):
                result = future.result()
                results.append(result)
                _print_batch_line(result, palette, opts.quiet or opts.json, opts.outdir)
        except KeyboardInterrupt:
            # Worker threads do not get Ctrl-C; cancel queued jobs and stop
            # the engine processes that are already running.
            for future in futures:
                future.cancel()
            engine.cancel()
            if not opts.quiet:
                print(palette.dim("\n  interrupted; stopping running jobs"))
            return 130
        finally:
            pool.shutdown(wait=True)
    elapsed = time.monotonic() - started
    ok = sum(1 for result in results if result["status"] in ("done", "skipped"))
    failed = len(results) - ok
    summary = {"total": len(results), "ok": ok, "failed": failed,
               "seconds": round(elapsed, 2), "manifest": str(manifest_path),
               "results": results}
    if opts.json:
        print(json.dumps(summary, indent=2, ensure_ascii=False))
    elif not opts.quiet:
        color = palette.green if failed == 0 else palette.amber
        print(f"\n  {color(f'{ok} ok')}" + (f" · {palette.red(f'{failed} failed')}" if failed else "")
              + palette.dim(f" · {elapsed:.1f}s · manifest {manifest_path.name}"))
    return 0 if failed == 0 else 1


def _print_batch_line(result: dict, palette: Palette, quiet: bool,
                      root: Path | None = None) -> None:
    if quiet:
        return
    output = Path(result["output"])
    name = str(output)
    if root is not None:
        try:
            name = str(safe_resolve(output).relative_to(safe_resolve(root)))
        except ValueError:
            name = output.name
    if result["status"] == "error":
        print(f"  {palette.red('✗')} {name}  {result.get('error', 'failed')}")
        if result.get("hint"):
            print(palette.dim(f"             {result['hint']}"))
    elif result["status"] == "skipped":
        print(f"  {palette.dim('·')} {name}  {palette.dim('already done')}")
    else:
        print(f"  {palette.green('✓')} {name}  {result.get('size_human', human_bytes(result.get('size')))}")


# --------------------------------------------------------------------------
# watch
# --------------------------------------------------------------------------
# A continuous watch retries a failed source with a growing delay. Without
# this, an unreadable file was decoded again every interval, filling the log
# with the same failure forever.
_WATCH_RETRY_BASE = 5.0
_WATCH_RETRY_MAX = 300.0


def _watch_retry_delay(attempts: int) -> float:
    exponent = min(max(attempts - 1, 0), 16)
    return min(_WATCH_RETRY_MAX, _WATCH_RETRY_BASE * (2 ** exponent))


def _watch_retry_text(seconds: float) -> str:
    if seconds >= 60 and seconds % 60 == 0:
        return f"{seconds / 60:g} minutes"
    return f"{seconds:g} seconds"


@dataclass
class WatchOptions:
    input_dir: Path
    outdir: Path
    preset: str = "auto"
    quality: str = "balanced"
    target_size: str | None = None
    target_bitrate: str | None = None
    tonemap: bool = False
    interval: float = 2.0
    settle: float = 2.0
    once: bool = False
    recursive: bool = False
    force: bool = False
    dry_run: bool = False
    json: bool = False
    quiet: bool = False


def _scan_failure(exc: OSError) -> None:
    """Turn a folder-walk error into a clean Kestrel error.

    pathlib's glob silently skips a directory it cannot open, which is
    indistinguishable from an empty one. A recursive watch must say that it
    cannot see part of the tree instead of quietly missing new media there.
    """
    location = exc.filename or "the watched folder"
    raise KestrelError(
        f"cannot read folder {location}: {exc.strerror or exc}",
        "check the folder permissions, or watch another folder")


def _media_files(root: Path, recursive: bool) -> list[Path]:
    def wanted(path: Path) -> bool:
        return (path.is_file() and path.suffix.lower() in MEDIA_EXTENSIONS
                and not path.name.startswith("."))

    if recursive:
        found: list[Path] = []
        # os.walk reports a real error for a folder it cannot list, and does
        # not follow directory symlinks (so a link loop cannot trap the scan).
        for directory, _subfolders, filenames in os.walk(
                root, onerror=_scan_failure):
            for name in filenames:
                path = Path(directory) / name
                if wanted(path):
                    found.append(path)
        return sorted(found)
    try:
        entries = list(root.iterdir())
    except OSError as exc:
        _scan_failure(exc)
    return sorted(path for path in entries if wanted(path))


def watch(engine: Engine, opts: WatchOptions, palette: Palette) -> int:
    # A watcher runs indefinitely and is commonly piped to a log file. Python
    # block-buffers a pipe, so without this the log and its NDJSON events can
    # sit invisible for minutes.
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except (AttributeError, OSError, ValueError):
        pass
    if not math.isfinite(opts.interval) or not 0 < opts.interval <= 3600:
        raise KestrelError("--interval must be greater than zero and at most 3600 seconds",
                          "use 1 or 2 seconds")
    if not math.isfinite(opts.settle) or opts.settle < 0:
        raise KestrelError("--settle must be a finite number of seconds",
                          "use 0 to encode immediately, or 2 for a short quiet period")
    if opts.dry_run and not opts.once:
        raise KestrelError("--dry-run needs --once",
                          "add --once to preview a single scan and exit")
    if not opts.input_dir.is_dir():
        raise KestrelError(f"not a folder: {opts.input_dir}", "pass an existing folder to watch")
    try:
        # pathlib's glob silently yields nothing for a folder it cannot open,
        # so a one-shot watch would report a successful scan of zero files.
        # Ask for the first entry now and surface the real error instead.
        next(opts.input_dir.iterdir(), None)
    except OSError as exc:
        raise KestrelError(
            f"cannot read folder {opts.input_dir}: {exc.strerror or exc}",
            "check the folder permissions, or watch another folder") from None
    _validate_targets(opts.target_size, opts.target_bitrate)
    if safe_resolve(opts.outdir) == safe_resolve(opts.input_dir):
        raise KestrelError("the output folder is the same as the watched folder",
                          "choose a separate output folder so new encodes are not watched again")
    if safe_resolve(opts.outdir) in safe_resolve(opts.input_dir).parents:
        raise KestrelError(
            "the output folder contains the watched folder",
            "choose a folder outside the watched tree so no sources are skipped as old outputs")
    ensure_dir(opts.outdir, create=not opts.dry_run)
    state_path = opts.outdir / ".kestrel-watch.json"
    state: dict = {"processed": {}}
    rebuilt = False
    if state_path.exists():
        try:
            loaded = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            # A watch state file is a cache, not an instruction. Deeply nested
            # JSON exhausts the parser's recursion budget; rebuild it instead
            # of stopping the watcher with a traceback.
            loaded = None
        if isinstance(loaded, dict):
            state = loaded
        else:
            rebuilt = True
    processed = state.get("processed")
    if not isinstance(processed, dict):
        processed = {}
        rebuilt = True
    clean = {}
    for key, meta in processed.items():
        if not isinstance(key, str) or not isinstance(meta, dict):
            rebuilt = True
            continue
        output = meta.get("output")
        if output is not None and not isinstance(output, str):
            rebuilt = True
            continue
        settings_meta = meta.get("settings")
        if settings_meta is not None and not isinstance(settings_meta, dict):
            rebuilt = True
            continue
        clean[key] = meta
    if len(clean) != len(processed):
        rebuilt = True
    processed = clean
    state["processed"] = processed
    try:
        generation = int(state.get("generation", 0)) + 1
    except (TypeError, ValueError, OverflowError):
        # JSON `1e999` loads as infinity; int(inf) raises OverflowError,
        # which used to escape as a traceback before any source was read.
        generation = 1
        rebuilt = True
    owners: dict[str, str] = {}
    for key, meta in list(processed.items()):
        stored = meta.get("output")
        if not stored:
            continue
        try:
            resolved = str(safe_resolve(Path(stored)))
        except (OSError, ValueError):
            # The state file is ordinary JSON on disk. An unresolvable path
            # cannot own an output: drop the entry and rebuild instead of
            # failing before this scan can encode anything.
            rebuilt = True
            processed.pop(key, None)
            continue
        owners[resolved] = key
    if rebuilt and not opts.quiet:
        stream = sys.stderr if opts.json else sys.stdout
        print(palette.amber("  warning: ignoring unreadable watch state; rebuilding it"),
              file=stream)
    preset = get_checked(opts.preset)
    outdir_resolved = safe_resolve(opts.outdir)
    # Auto naming needs to know whether an audio-looking input really has no
    # video.  Cache that answer for the current mtime so a continuous watch
    # does not spawn a probe for every file on every poll.
    suffix_cache: dict[tuple[str, int], str] = {}

    def suffix_for(path: Path) -> str:
        suffix = path.suffix.lower()
        if preset.name != "auto" or (suffix not in _AUDIO_SUFFIXES
                                     and suffix not in _STILL_SUFFIXES):
            return preset.container
        try:
            key = (str(safe_resolve(path)), path.stat().st_mtime_ns)
        except OSError:
            return preset.container
        cached = suffix_cache.get(key)
        if cached is None:
            cached = output_suffix(engine, path, preset)
            suffix_cache[key] = cached
        return cached

    settings = {"preset": opts.preset, "quality": opts.quality,
                "target_size": opts.target_size,
                "target_bitrate": opts.target_bitrate,
                "tonemap": opts.tonemap}
    # One force generation per process.  --force redoes every file once, then
    # normal mtime tracking takes over again on the next scan.
    state["generation"] = generation
    if not opts.quiet and not opts.json:
        print(palette.amber(f"  watching {opts.input_dir}") + palette.dim(f"  ->  {opts.outdir}  ·  Ctrl-C to stop"))
    failures = 0
    converted = 0
    skipped = 0
    previewed = 0
    try:
        while True:
            found = [path for path in _media_files(opts.input_dir, opts.recursive)
                     if outdir_resolved not in safe_resolve(path).parents]
            planned = dict(zip(found, batch_output_paths(
                found, opts.outdir, [suffix_for(path) for path in found],
                base=opts.input_dir)))
            for path in found:
                key = str(safe_resolve(path))
                try:
                    file_stat = path.stat()
                except OSError:
                    skipped += 1
                    continue
                stamp = file_stat.st_mtime
                stamp_ns = file_stat.st_mtime_ns
                file_size = file_stat.st_size
                # A continuous watch waits for copies to settle; a one-shot
                # scan (cron, tests, CI) processes what is already there.
                if not opts.once and opts.settle > 0 and time.time() - stamp < opts.settle:
                    continue
                entry = processed.get(key, {})
                stored = entry.get("output")
                output: Path | None = None
                if stored:
                    try:
                        candidate = Path(stored)
                        resolved = safe_resolve(candidate)
                    except (OSError, ValueError):
                        candidate, resolved = None, None
                    inside = (resolved is not None
                              and outdir_resolved in resolved.parents)
                    duplicated = (resolved is not None
                                  and owners.get(str(resolved)) not in (None, key))
                    collides_input = False
                    if resolved is not None:
                        for source in found:
                            try:
                                if safe_resolve(source) == resolved:
                                    collides_input = True
                                    break
                            except OSError:
                                continue
                    if (inside and not duplicated and not collides_input
                            and candidate is not None and not candidate.is_dir()):
                        output = candidate
                    else:
                        # A state file is ordinary JSON on disk. Never let a
                        # stale or edited `output` point an encode outside
                        # this watch's folder or onto one of its inputs.
                        if resolved is not None and owners.get(str(resolved)) == key:
                            owners.pop(str(resolved), None)
                        entry = {}
                        processed.pop(key, None)
                changed = entry.get("mtime") != stamp
                if not changed and entry.get("mtime_ns") is not None:
                    # Batch has always compared nanosecond mtimes and sizes;
                    # a watch entry used to store only the float mtime, which
                    # can collide for two writes in the same moment. Older
                    # entries keep working because the extra fields are
                    # compared only when present.
                    changed = entry.get("mtime_ns") != stamp_ns
                if not changed and entry.get("source_size") is not None:
                    changed = entry.get("source_size") != file_size
                owns_output = (bool(output) and entry.get("status") in ("done", "error"))
                recorded_settings = entry.get("settings")
                stale = (owns_output and isinstance(recorded_settings, dict)
                         and not _settings_match(recorded_settings, settings))
                forced = bool(opts.force and entry.get("generation") != generation)
                # A recorded output is only finished when it is still a
                # regular file. A folder, pipe or device must reach _execute's
                # overwrite guard, not be reported as an already-done job.
                missing = bool(output) and not output.is_file()
                if not changed and not stale and not forced and not missing:
                    skipped += 1
                    continue
                retry_wait = 0.0
                if (not opts.once and not changed and not stale and not forced
                        and entry.get("status") == "error" and missing):
                    try:
                        retry_at = float(entry.get("retry_at") or 0)
                    except (TypeError, ValueError):
                        retry_at = 0.0
                    if not math.isfinite(retry_at):
                        # Infinity in the editable cache would otherwise
                        # postpone this source forever.
                        retry_at = 0.0
                    retry_wait = retry_at - time.time()
                    if retry_wait > 0:
                        skipped += 1
                        continue
                # A preset change can change the container; a source replaced
                # by audio or a still can change it under the auto preset.
                # Reusing the old path then fails ("libx264 cannot be stored
                # in a .ogg file"). Move to the newly planned name and keep
                # the old file: a watch never deletes media it did not just
                # write, and deleting a previous result needs an explicit
                # decision from the user.
                previous_output = None
                if output is not None and (changed or stale or missing):
                    try:
                        moved = safe_resolve(output) != safe_resolve(planned[path])
                    except (OSError, ValueError):
                        moved = True
                    if moved:
                        previous_output = output
                        output = None
                if output is None:
                    output = planned[path]
                    owner = owners.get(str(safe_resolve(output)))
                    if owner not in (None, key):
                        tag = path.suffix.lstrip(".").lower() or "source"
                        candidate = output.with_name(f"{output.stem}-{tag}{output.suffix}")
                        counter = 2
                        while (str(safe_resolve(candidate)) in owners
                               and owners[str(safe_resolve(candidate))] != key):
                            candidate = candidate.with_name(
                                f"{candidate.stem}-{counter}{candidate.suffix}")
                            counter += 1
                        output = candidate
                owners[str(safe_resolve(output))] = key
                if (output.exists() and not output.is_dir()
                        and not (opts.force or missing
                                 or (owns_output and (changed or stale)))):
                    processed[key] = {"mtime": stamp, "mtime_ns": stamp_ns,
                                      "source_size": file_size, "status": "exists",
                                      "output": str(safe_resolve(output)),
                                      "settings": settings, "generation": generation}
                    skipped += 1
                    if opts.json:
                        print(json.dumps({"event": "skipped", "reason": "output exists",
                                          "input": str(safe_resolve(path)),
                                          "output": str(safe_resolve(output))},
                                         ensure_ascii=False))
                    continue
                if opts.dry_run:
                    previewed += 1
                    if opts.json:
                        print(json.dumps({"event": "planned",
                                          "input": str(safe_resolve(path)),
                                          "output": str(safe_resolve(output))},
                                         ensure_ascii=False))
                    elif not opts.quiet:
                        print(f"  {path} -> {output}")
                    continue
                ensure_dir(output.parent)
                conv = ConvertOptions(inputs=[path], output=output, preset=opts.preset,
                                      quality=opts.quality, target_size=opts.target_size,
                                      target_bitrate=opts.target_bitrate,
                                      tonemap=opts.tonemap, output_is_exact=True,
                                      force=True, quiet=True,
                                      json=True, progress="none")
                try:
                    chosen = preset
                    if chosen.name == "auto":
                        chosen = resolve_auto(engine, path, conv)
                        conv.preset = chosen.name
                    run_opts = conv
                    if preset.name == "auto" and chosen.kind == "thumbnail":
                        run_opts = replace(conv, target_size=None,
                                           target_bitrate=None)
                    plan = build_plan(engine, path, chosen, run_opts)
                    result = _execute(engine, plan, run_opts, palette, silent=True)
                    warnings = list(result.get("warnings") or [])
                    if previous_output is not None and previous_output.is_file():
                        warnings.append(
                            f"kept the previous output {previous_output.name} "
                            "because the target changed")
                    entry = {"mtime": stamp, "mtime_ns": stamp_ns,
                             "source_size": file_size, "status": "done",
                             "output": str(safe_resolve(output)),
                             "settings": settings, "generation": generation,
                             "size": result.get("size")}
                    if warnings:
                        entry["warnings"] = warnings
                    processed[key] = entry
                    converted += 1
                    if opts.json:
                        payload = {"event": "converted",
                                   "input": str(safe_resolve(path)),
                                   "output": str(safe_resolve(output)),
                                   "size": result.get("size"),
                                   "size_human": result.get("size_human", "")}
                        if warnings:
                            payload["warnings"] = warnings
                        print(json.dumps(payload, ensure_ascii=False))
                    elif not opts.quiet:
                        try:
                            shown_in = path.relative_to(opts.input_dir)
                        except ValueError:
                            shown_in = path
                        try:
                            shown_out = output.relative_to(opts.outdir)
                        except ValueError:
                            shown_out = output
                        print(f"  {palette.green('✓')} {shown_in} -> {shown_out}  {result.get('size_human', '')}")
                        for message in warnings:
                            print(f"  {palette.amber('warning:')} {message}")
                except KestrelError as exc:
                    try:
                        previous_attempts = int(entry.get("attempts", 0))
                    except (TypeError, ValueError, OverflowError):
                        # The state file is editable JSON; `1e999` is
                        # infinity and int() refuses it. Start the backoff
                        # over instead of crashing the watcher.
                        previous_attempts = 0
                    # New content deserves a fresh backoff; a repeated failure
                    # of the same file waits longer each time. A one-shot
                    # scan is normally run by cron and exits after reporting,
                    # so it starts fresh instead of inflating the next
                    # continuous watch's delay.
                    attempts = (1 if (opts.once or changed or stale)
                                else previous_attempts + 1)
                    delay = _watch_retry_delay(attempts)
                    processed[key] = {"mtime": stamp, "mtime_ns": stamp_ns,
                                      "source_size": file_size, "status": "error",
                                      "output": str(safe_resolve(output)),
                                      "settings": settings, "generation": generation,
                                      "attempts": attempts,
                                      "retry_at": time.time() + delay,
                                      "error": exc.message, "hint": exc.hint}
                    failures += 1
                    if opts.json:
                        payload = {"event": "failed",
                                   "input": str(safe_resolve(path)),
                                   "output": str(safe_resolve(output)),
                                   "error": exc.message}
                        if exc.hint:
                            payload["hint"] = exc.hint
                        if not opts.once:
                            payload["retry_in"] = round(delay, 1)
                        print(json.dumps(payload, ensure_ascii=False))
                    else:
                        print(f"  {palette.red('✗')} {path.name}  {exc.message}")
                        if exc.hint:
                            print(palette.dim(f"             {exc.hint}"))
                        if not opts.once:
                            print(palette.dim(
                                f"             retrying in "
                                f"{_watch_retry_text(delay)}; touch the source "
                                "or restart with --force to retry sooner"))
                atomic_write_text(state_path, json.dumps(state, indent=2))
            if opts.once:
                if opts.json:
                    print(json.dumps({"event": "summary", "scanned": len(found),
                                      "converted": converted, "planned": previewed,
                                      "failed": failures, "skipped": skipped},
                                     ensure_ascii=False))
                break
            time.sleep(max(0.25, opts.interval))
    except KeyboardInterrupt:
        if opts.json:
            # NDJSON consumers cannot parse the human "stopped." line.
            print(json.dumps({"event": "stopped"}, ensure_ascii=False))
        elif not opts.quiet:
            print(palette.dim("\n  stopped."))
    return 1 if opts.once and failures else 0


# --------------------------------------------------------------------------
# quality comparison
# --------------------------------------------------------------------------
@dataclass
class CompareOptions:
    reference: Path
    encoded: Path
    metric: str = "auto"
    json: bool = False
    quiet: bool = False


def compare(engine: Engine, opts: CompareOptions, palette: Palette) -> int:
    for path in (opts.reference, opts.encoded):
        if not path.exists():
            raise KestrelError(f"no such file: {path}", "check both paths")
        if not path.is_file():
            raise KestrelError(f"not a media file: {path}",
                              "compare two media files, not folders, pipes or devices")
    ref_info = summarize(engine, opts.reference)
    enc_info = summarize(engine, opts.encoded)
    rv = ref_info.get("video") or {}
    ev = enc_info.get("video") or {}
    if rv.get("attached_pic") or ev.get("attached_pic"):
        raise KestrelError(
            "compare needs timed pictures, not embedded cover art",
            "compare video encodes; use `kestrel thumb` to extract album art")
    if not rv or not ev:
        raise KestrelError("both files need a video stream", "compare video encodes")
    ref_still = is_still_image(ref_info)
    enc_still = is_still_image(enc_info)
    if ref_still != enc_still:
        # A one-frame still and a moving clip only share their first frames;
        # scoring that overlap would call every still a bad encode.
        raise KestrelError(
            "compare two videos, or two still images, not a video and a still",
            f"{opts.reference.name} is a still image; {opts.encoded.name} is a "
            "timed clip" if ref_still else
            f"{opts.reference.name} is a timed clip; {opts.encoded.name} is a "
            "still image")
    ref_w, ref_h = rv.get("width") or 0, rv.get("height") or 0
    enc_w, enc_h = ev.get("width") or 0, ev.get("height") or 0
    if not ref_w or not ref_h or not enc_w or not enc_h:
        raise KestrelError("could not read the video dimensions",
                          "check that both files are complete, readable videos")
    notes: list[str] = []
    ref_fps = rv.get("fps")
    enc_fps = ev.get("fps")
    if not ref_still and ref_fps and enc_fps:
        # Frame metrics pair frames by position, so a different rate silently
        # compares different moments in the two clips. The small tolerance
        # absorbs metadata rounding (23.976 vs 23.98) but not a real rate
        # change such as 24 vs 30.
        if abs(ref_fps - enc_fps) > max(0.01, min(ref_fps, enc_fps) * 0.0005):
            raise KestrelError(
                "the videos have different frame rates, so a frame-by-frame "
                "score would compare different moments",
                f"reference is {ref_fps:g} fps, encoded is {enc_fps:g} fps; "
                "match the frame rate with `--fps` when encoding, or compare "
                "a same-rate encode")
    ref_rotation = rv.get("rotation") or 0
    enc_rotation = ev.get("rotation") or 0
    if not ref_still and ref_rotation != enc_rotation:
        # FFmpeg autorotates each input by its metadata, so comparing a
        # rotated file with an upright one either swaps the dimensions inside
        # the filter graph or compares the wrong picture. Refuse before the
        # engine prints a generic conversion failure.
        ref_label = (f"rotated {ref_rotation}°" if ref_rotation
                     else "not rotated")
        enc_label = (f"rotated {enc_rotation}°" if enc_rotation
                     else "not rotated")
        raise KestrelError(
            "the videos have different display rotation, so a quality score "
            "would compare different pictures",
            f"reference is {ref_label}, encoded is {enc_label}; rotate one "
            "to match before comparing")
    ref_hdr = bool(rv.get("hdr"))
    enc_hdr = bool(ev.get("hdr"))
    if ref_hdr != enc_hdr:
        raise KestrelError(
            "one file is HDR and the other is SDR, so a quality score would "
            "compare different colour spaces",
            "compare two HDR files, or tone-map the reference with "
            "`kestrel convert --tonemap` before comparing")
    if ref_hdr and enc_hdr:
        notes.append(
            "both files are HDR; these metrics are not calibrated for HDR, "
            "so treat scores as relative")
    scale_dist = ""
    if (ref_w, ref_h) != (enc_w, enc_h):
        # Quality metrics need equal frame sizes.  A same-aspect resize is
        # exactly what delivery ladders do, so compare it automatically; a
        # different aspect (a crop, letterbox, or rotation) would make the
        # score misleading, so keep the hard error for that case.
        ref_aspect = ref_w / ref_h
        enc_aspect = enc_w / enc_h
        if abs(ref_aspect - enc_aspect) / ref_aspect > 0.02:
            raise KestrelError(
                "the videos have different shapes, so they cannot be compared fairly",
                f"reference is {ref_w}x{ref_h} ({ref_aspect:.3f}:1), encoded is "
                f"{enc_w}x{enc_h} ({enc_aspect:.3f}:1); crop or pad one to match "
                "before comparing")
        scale_dist = f"scale={ref_w}:{ref_h}:flags=bicubic,setsar=1"
        notes.append(f"scaled encoded {enc_w}x{enc_h} to {ref_w}x{ref_h} for comparison")
    metric = opts.metric.lower()
    if metric == "auto":
        metric = "vmaf" if engine.has_filter("libvmaf") else "ssim"
    if metric == "vmaf" and not engine.has_filter("libvmaf"):
        raise KestrelError("this engine has no libvmaf filter", "use `--metric ssim` or `--metric psnr`")

    # VMAF/SSIM/PSNR compare frame by frame.  Different lengths would either
    # fail or produce a meaningless score, so compare the shared window and
    # say so.
    ref_duration = ref_info.get("duration") or 0.0
    enc_duration = enc_info.get("duration") or 0.0
    limit: list[str] = []
    if ref_duration and enc_duration:
        shorter, longer = min(ref_duration, enc_duration), max(ref_duration, enc_duration)
        if longer - shorter > max(0.1, longer * 0.02):
            limit = ["-t", f"{shorter:.3f}"]
            notes.append(
                f"durations differ ({human_duration(ref_duration)} vs "
                f"{human_duration(enc_duration)}); compared the first "
                f"{human_duration(shorter)}")
    note = "; ".join(notes) if notes else None
    dist_chain = (scale_dist + "," if scale_dist else "") + "setpts=PTS-STARTPTS"
    ref_chain = "setpts=PTS-STARTPTS"

    started = time.monotonic()
    log_path = None
    if metric == "vmaf":
        try:
            handle, name = tempfile.mkstemp(suffix=".json", prefix="kestrel-vmaf-")
        except OSError as exc:
            raise KestrelError(
                f"cannot create a temporary VMAF report: {exc.strerror or exc}",
                "check the temporary folder and free space (TMPDIR)",
            ) from None
        os.close(handle)
        log_path = Path(name)
        # A temporary folder may legitimately contain a comma, colon,
        # apostrophe or brackets. Each needs the filtergraph and option
        # layers escaped, or the report is written somewhere else and the
        # comparison fails with a misleading "unreadable VMAF report".
        escaped = filter_option_value(str(log_path))
        lavfi = (f"[0:v]{ref_chain}[ref];[1:v]{dist_chain}[dist];"
                 f"[dist][ref]libvmaf=log_fmt=json:log_path={escaped}:n_threads=2")
        args = [*limit, "-i", str(opts.reference), *limit, "-i", str(opts.encoded),
                "-lavfi", lavfi, "-f", "null", "-"]
        try:
            result = engine.run(args, progress=False)
            try:
                text = log_path.read_text(encoding="utf-8")
            except OSError:
                raise KestrelError(
                    "the engine did not write a VMAF report",
                    "try `--metric ssim` or `--metric psnr`; if this keeps "
                    "happening, reinstall Kestrel") from None
            try:
                data = json.loads(text)
            except (ValueError, RecursionError):
                raise KestrelError(
                    "the engine wrote an unreadable VMAF report",
                    "try `--metric ssim` or `--metric psnr`; if this keeps "
                    "happening, reinstall Kestrel") from None
            if not isinstance(data, dict):
                raise KestrelError(
                    "the engine wrote an unreadable VMAF report",
                    "try `--metric ssim` or `--metric psnr`; if this keeps "
                    "happening, reinstall Kestrel")
            pooled = data.get("pooled_metrics")
            pooled = pooled if isinstance(pooled, dict) else {}
            vmaf = pooled.get("vmaf") or pooled.get("VMAF") or {}
            if not isinstance(vmaf, dict):
                vmaf = {}
            score = vmaf.get("mean")
            report_frames = data.get("frames")
            report_frames = report_frames if isinstance(report_frames, list) else []
            if score is None and report_frames:
                scores = []
                for frame in report_frames:
                    metrics = frame.get("metrics") if isinstance(frame, dict) else None
                    value = metrics.get("vmaf") if isinstance(metrics, dict) else None
                    try:
                        scores.append(float(value))
                    except (TypeError, ValueError):
                        continue
                scores = [value for value in scores if not math.isnan(value)]
                score = sum(scores) / len(scores) if scores else None
            frames = len(report_frames)
            if score is not None:
                try:
                    score = float(score)
                except (TypeError, ValueError):
                    score = None
                else:
                    if math.isnan(score):
                        score = None
        finally:
            try:
                if log_path:
                    log_path.unlink()
            except OSError:
                pass
    elif metric == "ssim":
        args = [*limit, "-i", str(opts.reference), *limit, "-i", str(opts.encoded),
                "-lavfi", f"[0:v]{ref_chain}[ref];[1:v]{dist_chain}[dist];[ref][dist]ssim",
                "-f", "null", "-"]
        previous = engine.verbose
        engine.verbose = True
        try:
            result = engine.run(args, progress=False)
        finally:
            engine.verbose = previous
        match = re.search(r"All:([0-9.]+)", result.stderr)
        score = float(match.group(1)) if match else None
        frames = None
    elif metric == "psnr":
        args = [*limit, "-i", str(opts.reference), *limit, "-i", str(opts.encoded),
                "-lavfi", f"[0:v]{ref_chain}[ref];[1:v]{dist_chain}[dist];[ref][dist]psnr",
                "-f", "null", "-"]
        previous = engine.verbose
        engine.verbose = True
        try:
            result = engine.run(args, progress=False)
        finally:
            engine.verbose = previous
        match = re.search(r"average:(inf|[0-9.]+)", result.stderr, re.IGNORECASE)
        score = float(match.group(1)) if match else None
        frames = None
    else:
        raise KestrelError(f"unknown metric {opts.metric!r}", "choose auto, vmaf, ssim or psnr")
    if score is None:
        raise KestrelError("the engine returned no score", "try another metric or check the files have matching frames")
    verdict = ""
    if metric == "vmaf":
        verdict = "visually transparent" if score >= 95 else ("good" if score >= 90 else "visible loss")
    elif metric == "ssim":
        verdict = "visually transparent" if score >= 0.98 else ("good" if score >= 0.95 else "visible loss")
    payload = {
        "reference": str(opts.reference), "encoded": str(opts.encoded),
        "metric": metric,
        "score": "inf" if math.isinf(score) else round(float(score), 4),
        "frames": frames,
        "seconds": round(time.monotonic() - started, 2), "verdict": verdict,
    }
    if note:
        payload["note"] = note
    if opts.json:
        print(json.dumps(payload, indent=2))
    elif not opts.quiet:
        if math.isinf(score):
            shown = "inf"
        else:
            shown = f"{score:.2f}" if metric == "vmaf" else f"{score:.4f}"
        print(f"  {palette.amber(metric.upper())}  {palette.bold(shown)}  {palette.dim(verdict)}")
        print(palette.dim(f"  {opts.reference.name} vs {opts.encoded.name} · {payload['seconds']}s"))
        if note:
            print(palette.dim(f"  note: {note}"))
    return 0


# --------------------------------------------------------------------------
# bench
# --------------------------------------------------------------------------
@dataclass
class BenchOptions:
    input: Path
    presets: list[str]
    seconds: float = 3.0
    resolution: str | None = None
    quality: str = "balanced"
    tonemap: bool = False
    json: bool = False
    quiet: bool = False


def bench(engine: Engine, opts: BenchOptions, palette: Palette) -> int:
    if not opts.input.exists():
        raise KestrelError(f"no such file: {opts.input}", "check the path")
    if not opts.input.is_file():
        raise KestrelError(f"not a media file: {opts.input}",
                          "pass a video or audio file, not a folder")
    if opts.resolution is not None:
        if not opts.resolution.strip():
            raise KestrelError("--resolution needs a value, such as 1080p",
                              "give a resolution or drop the flag")
        _resolution_override(opts.resolution)
    if not math.isfinite(opts.seconds) or not 0 < opts.seconds <= 3600:
        raise KestrelError("--seconds must be greater than zero and at most 3600",
                          "use 3 for a quick sample or 10 for a steadier one")
    selected = [get_checked(name) for name in opts.presets]
    results = []
    with tempfile.TemporaryDirectory(prefix="kestrel-bench-") as tmp:
        for preset in selected:
            output = Path(tmp) / f"{preset.name}{preset.container}"
            conv = ConvertOptions(
                inputs=[opts.input], output=output, preset=preset.name,
                quality=opts.quality, resolution=opts.resolution,
                tonemap=opts.tonemap, force=True, quiet=True, json=True,
                progress="none",
            )
            requested = preset.name
            try:
                if preset.name == "auto":
                    from .convert import resolve_auto
                    preset = resolve_auto(engine, opts.input, conv)
                    conv.preset = preset.name
                    conv.output = Path(tmp) / f"{preset.name}{preset.container}"
                # A still-frame preset takes one frame and refuses a time
                # window; the sample length only applies to timed outputs.
                if preset.kind != "thumbnail":
                    conv.duration = f"{opts.seconds:g}"
                plan = build_plan(engine, opts.input, preset, conv)
                result = _execute(engine, plan, conv, palette, silent=True)
                results.append({"preset": preset.name, "requested": requested,
                                "seconds": result["seconds"],
                                "speed": result.get("speed"), "size": result.get("size"),
                                "size_human": result.get("size_human"),
                                "codec": ((result.get("video") or result.get("audio") or {})
                                          .get("codec"))})
            except KestrelError as exc:
                row = {"preset": requested, "error": exc.message}
                if exc.hint:
                    row["hint"] = exc.hint
                results.append(row)
    if opts.json:
        print(json.dumps(results, indent=2))
    elif not opts.quiet:
        print(palette.bold(f"  Benchmark · {opts.input.name} · {opts.seconds:g}s sample"))
        print(palette.dim("  preset      time     speed      size     codec"))
        for row in results:
            if row.get("error"):
                print(f"  {row['preset']:<10}  {palette.red('failed')}   {row['error']}")
                if row.get("hint"):
                    print(palette.dim(f"             {row['hint']}"))
                continue
            print(f"  {row['preset']:<10}  {row['seconds']:6.2f}s  "
                  f"{(row.get('speed') or 0):5.2f}×  {row.get('size_human') or '?':>8}  "
                  f"{row.get('codec') or '?'}")
        failed = sum(1 for row in results if row.get("error"))
        if failed:
            print(palette.red(f"  {failed} of {len(results)} presets failed"))
    return 0 if all(not row.get("error") for row in results) else 1
