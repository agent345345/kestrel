"""Plain-English explanations and safety checks for arbitrary FFmpeg commands.

`kestrel explain` is the feature FFmpeg never had: it reads a command the way a
seasoned engineer would and tells you what it actually does — including the
mistakes that would otherwise cost you an hour.
"""

from __future__ import annotations

import json
import os
import re
import shlex
from dataclasses import dataclass, field

from .engine import KestrelError
from .util import Palette

CODEC_NAMES = {
    "copy": "stream copy (no re-encode)",
    "libx264": "H.264 via x264",
    "libx265": "H.265/HEVC via x265",
    "h264": "H.264 (may be a hardware encoder)",
    "hevc": "H.265/HEVC",
    "libvpx": "VP8",
    "libvpx-vp9": "VP9",
    "libaom-av1": "AV1 via libaom",
    "libsvtav1": "AV1 via SVT-AV1",
    "librav1e": "AV1 via rav1e",
    "aac": "AAC",
    "libopus": "Opus",
    "libvorbis": "Vorbis",
    "libmp3lame": "MP3 (LAME)",
    "flac": "FLAC (lossless)",
    "pcm_s16le": "16-bit PCM (uncompressed)",
    "mjpeg": "Motion JPEG",
    "png": "PNG (lossless)",
    "gif": "GIF",
    "ass": "ASS subtitles",
    "srt": "SubRip subtitles",
    "mov_text": "MP4 timed text",
}

FILTER_NAMES = {
    "scale": "resizing",
    "crop": "cropping",
    "fps": "changing the frame rate",
    "subtitles": "burning in subtitles",
    "ass": "rendering ASS/SSA subtitles",
    "loudnorm": "normalising loudness (EBU R128)",
    "dynaudnorm": "normalising volume dynamically",
    "eq": "adjusting brightness/contrast/saturation",
    "hflip": "mirroring horizontally",
    "vflip": "mirroring vertically",
    "transpose": "rotating by 90°",
    "overlay": "compositing one video over another",
    "fade": "fading in or out",
    "trim": "keeping a time window",
    "setpts": "changing playback speed",
    "atempo": "changing audio speed without a pitch shift",
    "palettegen": "building an optimal GIF palette",
    "paletteuse": "applying the GIF palette",
    "concat": "joining segments",
    "drawtext": "drawing text on the picture",
    "scale2ref": "resizing relative to another input",
    "zscale": "high-quality colour-space conversion",
    "tonemap": "converting HDR to SDR",
    "select": "keeping only matching frames",
    "tile": "arranging frames into a grid",
    "null": "passing video through unchanged",
    "anull": "passing audio through unchanged",
}

VALUE_FLAGS = {
    "-i", "-o", "-c", "-c:v", "-c:a", "-c:s", "-codec", "-codec:v", "-codec:a",
    "-vcodec", "-acodec", "-scodec", "-crf", "-preset", "-tune", "-profile:v",
    "-profile", "-level", "-b:v", "-b:a", "-b", "-ab", "-ar", "-ac", "-r", "-s",
    "-vf", "-af", "-filter", "-filter:v", "-filter:a", "-filter_complex",
    "-map", "-ss", "-t", "-to", "-fs", "-frames:v", "-frames:a", "-vframes",
    "-aframes", "-pix_fmt", "-movflags", "-map_metadata", "-metadata", "-metadata:s:v",
    "-metadata:s:a", "-f", "-muxdelay", "-muxpreload", "-pass", "-passlogfile",
    "-threads", "-loglevel", "-v", "-hwaccel", "-hwaccel_device", "-init_hw_device",
    "-g", "-keyint_min", "-sc_threshold", "-x264-params", "-x265-params", "-svtav1-params",
    "-qp", "-q:v", "-q:a", "-aspect", "-display_rotation", "-itsoffset", "-itsscale",
    "-stream_loop", "-loop", "-max_muxing_queue_size", "-mpegts_copyts",
    "-hls_time", "-hls_playlist_type", "-hls_segment_filename", "-hls_list_size",
    "-progress", "-vsync", "-async", "-fps_mode", "-hwaccel_output_format",
    "-qscale", "-qscale:v", "-qscale:a", "-compression_level", "-cpu-used",
    "-deadline", "-row-mt", "-frame-parallel", "-lag-in-frames", "-tile-columns",
    "-auto-alt-ref", "-arnr-maxframes", "-metadata:s", "-metadata:s:t",
    "-fragment_duration", "-seg_duration", "-window_size", "-extra_window_size",
    "-maxrate", "-minrate", "-bufsize", "-gop_size", "-color_primaries",
    "-color_trc", "-colorspace", "-color_range", "-channel_layout", "-sample_fmt",
    "-start_number", "-pattern_type", "-gifflags", "-lavfi", "-filter_script",
    "-filter_complex_script", "-attach", "-disposition", "-bsf", "-bsf:v",
    "-bsf:a", "-tag", "-tag:v", "-tag:a",
    "-spatial_codecs", "-tile_columns", "-tile_rows", "-pred", "-temporal_unit",
    # Common options that used to be mistaken for output file names.
    "-sseof", "-force_key_frames", "-fpsmax", "-enc_time_base", "-map_chapters",
    "-avoid_negative_ts", "-fflags", "-flags", "-max_interleave_delta",
    "-xerror", "-err_detect", "-rtbufsize", "-analyzeduration", "-probesize",
    "-thread_queue_size", "-copytb", "-max_error_rate", "-max_alloc",
    "-muxing_queue_data_threshold", "-dts_delta_threshold",
    "-dts_error_threshold", "-readrate", "-readrate_initial_burst", "-isync",
    "-dump_attachment", "-time_base", "-timecode", "-streamid", "-program",
    "-target", "-stats_period", "-sdp_file", "-vstats_file",
    "-filter_hw_device", "-adrift_threshold", "-ch_layout", "-canvas_size",
    "-atag", "-vtag", "-stag", "-q", "-aq", "-abort_on", "-frames", "-dframes",
    "-dcodec", "-pre", "-vpre", "-apre", "-spre", "-fpre",
    "-segment_time", "-segment_format", "-segment_list", "-segment_list_type",
    "-segment_time_delta", "-segment_times", "-segment_frames",
    "-reset_timestamps", "-x264opts", "-master_pl_name", "-var_stream_map",
    "-hls_flags", "-hls_segment_type", "-hls_base_url", "-hls_key_info_file",
    "-dash_segment_type",
}

# Stream-qualified spellings such as `-c:v:0`, `-filter:a:1` or
# `-metadata:s:v` take a value just like their unqualified form.
STREAM_QUALIFIED_VALUE = re.compile(
    r"^-(?:c|codec|filter|b|ab|ar|ac|map|metadata|disposition|bsf|tag|frames)"
    r"(?::[A-Za-z0-9_]+)*$")


def _takes_value(flag: str, extra_value_flags: frozenset[str] = frozenset()) -> bool:
    if flag in BOOLEAN_FLAGS:
        # `-y` and `-n` also exist as codec AVOptions with an argument, and
        # `-hide_banner` is shown with one in the engine help. Their CLI form
        # never consumes the next token.
        return False
    return (flag in VALUE_FLAGS or flag in extra_value_flags
            or bool(STREAM_QUALIFIED_VALUE.match(flag)))


BOOLEAN_FLAGS = {
    "-y", "-n", "-hide_banner", "-nostdin", "-nostats", "-stats", "-shortest",
    "-an", "-vn", "-sn", "-dn", "-re", "-copyts", "-start_at_zero",
    "-copyinkf", "-shortest_buf_duration", "-autorotate", "-noautorotate", "-deinterlace",
    "-ignore_unknown", "-copy_unknown", "-accurate_seek", "-noaccurate_seek",
    "-faststart", "-print_graphs", "-benchmark",
}

FLAG_DOCS = {
    "-i": ("Read this file/URL as an input.", "io"),
    "-y": ("Overwrite the output without asking.", "io"),
    "-n": ("Never overwrite; fail if the output exists.", "io"),
    "-hide_banner": ("Suppress the version/configuration banner.", "ui"),
    "-loglevel": ("How much the engine logs (quiet, error, warning, info, verbose, debug).", "ui"),
    "-ss": ("Seek to a timestamp. Before -i is fast (keyframe seek); after -i is frame-accurate but slower.", "time"),
    "-t": ("Stop after this much time (or write this much, as an output option).", "time"),
    "-to": ("Stop at this timestamp (output option).", "time"),
    "-fs": ("Stop writing once the output reaches this size.", "time"),
    "-r": ("Output frame rate (duplicates/drops frames as needed).", "video"),
    "-s": ("Output resolution, e.g. 1920x1080.", "video"),
    "-vf": ("Video filter chain. Commas chain filters; semicolons start parallel branches.", "filter"),
    "-af": ("Audio filter chain.", "filter"),
    "-filter_complex": ("A multi-input/multi-output filter graph — powerful, but easy to make unreadable.", "filter"),
    "-c": ("Select the codec for all streams; 'copy' passes the stream through untouched.", "codec"),
    "-c:v": ("Video codec. 'copy' avoids re-encoding completely.", "codec"),
    "-c:a": ("Audio codec. 'copy' avoids re-encoding completely.", "codec"),
    "-c:s": ("Subtitle codec.", "codec"),
    "-vcodec": ("Legacy alias for -c:v.", "codec"),
    "-acodec": ("Legacy alias for -c:a.", "codec"),
    "-crf": ("Constant Rate Factor: quality target where lower = better and bigger. Typical: 18–28.", "quality"),
    "-preset": ("Encoder speed/efficiency trade-off (ultrafast … veryslow). Slower = smaller at the same quality.", "quality"),
    "-tune": ("Tune the encoder for content (film, animation, grain, zerolatency …).", "quality"),
    "-b:v": ("Target video bitrate, e.g. 2M. Ignored by CRF unless it also constrains quality.", "quality"),
    "-b:a": ("Target audio bitrate, e.g. 128k.", "quality"),
    "-pix_fmt": ("Pixel format. yuv420p is the compatibility safe choice for 8-bit SDR.", "video"),
    "-movflags": ("MP4/MOV muxer flags. +faststart moves the index to the front for streaming.", "io"),
    "-map": ("Choose which input streams go to the output. 0:v = all video from input 0; 0:a? tolerates missing audio.", "io"),
    "-map_metadata": ("Copy metadata (tags, creation time) from an input. Use -1 to strip all metadata.", "io"),
    "-metadata": ("Set a metadata tag, e.g. title=My Film.", "io"),
    "-an": ("Drop audio entirely.", "stream"),
    "-vn": ("Drop video entirely.", "stream"),
    "-sn": ("Drop subtitles entirely.", "stream"),
    "-dn": ("Drop data streams entirely.", "stream"),
    "-f": ("Force the container/muxer, e.g. mp4, matroska, hls, null.", "io"),
    "-shortest": ("Finish when the shortest input ends. Essential with looped images.", "time"),
    "-stream_loop": ("Loop an input N times (-1 = forever).", "time"),
    "-re": ("Read input at native speed — needed when streaming to a live destination.", "io"),
    "-threads": ("CPU threads for encoding/decoding (0 = auto).", "performance"),
    "-hwaccel": ("Hardware decoding acceleration (cuda, vaapi, qsv, videotoolbox …).", "performance"),
    "-progress": ("Emit machine-readable key=value progress to a URL (pipe:1 for stdout).", "ui"),
    "-nostats": ("Hide the default progress line.", "ui"),
    "-x264-params": ("Raw x264 options, e.g. keyint=48:min-keyint=48.", "quality"),
    "-x265-params": ("Raw x265 options, e.g. log-level=error.", "quality"),
    "-maxrate": ("Cap the instantaneous bitrate (requires -bufsize for best results).", "quality"),
    "-bufsize": ("Decoder buffer size for rate control.", "quality"),
    "-g": ("GOP length: maximum distance between keyframes.", "video"),
    "-aspect": ("Set the display aspect ratio.", "video"),
    "-loop": ("Loop a GIF/image input (0 = forever for GIF output).", "time"),
    "-q:v": ("Fixed quality scale for some encoders (lower is better; 2 is visually lossless JPEG).", "quality"),
}

CATEGORY_ORDER = {
    "io": "Input & output",
    "time": "Timing",
    "video": "Picture",
    "codec": "Codecs",
    "quality": "Quality & speed",
    "filter": "Filters",
    "stream": "Stream selection",
    "performance": "Performance",
    "ui": "Logging & UI",
}


@dataclass
class ParsedCommand:
    inputs: list[str] = field(default_factory=list)
    outputs: list[str] = field(default_factory=list)
    options: list[tuple[str, str | None]] = field(default_factory=list)
    raw: list[str] = field(default_factory=list)
    input_positions: list[int] = field(default_factory=list)
    seek_positions: list[int] = field(default_factory=list)
    output_positions: list[int] = field(default_factory=list)


def _unquote(value: str) -> str:
    return value.strip("'\"")


def parse_argv(argv: list[str],
               extra_value_flags: frozenset[str] | set[str] = frozenset()) -> ParsedCommand:
    if len(argv) == 1 and " " in argv[0]:
        try:
            argv = shlex.split(argv[0])
        except ValueError as exc:
            # An unclosed quote or a trailing backslash is a typo, not a
            # reason to print shlex's bare message without a hint.
            raise KestrelError(
                f"cannot parse the ffmpeg command: {exc}",
                "check the quotes and backslashes, or pass each argument "
                "separately after `--`",
            ) from None
    tokens = list(argv)
    if tokens and tokens[0] in ("ffmpeg", "kestrel", "avconv"):
        tokens = tokens[1:]
    parsed = ParsedCommand(raw=tokens)
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token == "--":
            index += 1
            continue
        if token.startswith("-") and token != "-":
            flag = token
            value: str | None = None
            if _takes_value(flag, extra_value_flags) and index + 1 < len(tokens):
                value = tokens[index + 1]
                index += 2
            else:
                index += 1
            if flag == "-i" and value is not None:
                parsed.inputs.append(value)
                parsed.input_positions.append(len(parsed.options))
            if flag == "-ss" and value is not None:
                parsed.seek_positions.append(len(parsed.options))
            parsed.options.append((flag, value))
        else:
            parsed.outputs.append(token)
            parsed.output_positions.append(len(parsed.options))
            index += 1

    # The final positional is the output; earlier positionals are extra outputs.
    if parsed.outputs:
        # ffmpeg allows multiple outputs; keep all, the last is the primary
        pass
    return parsed


def _friendly_codec(name: str) -> str:
    return CODEC_NAMES.get(name, name)


def _filters_in(spec: str) -> list[str]:
    names: list[str] = []
    for match in re.finditer(r"(?:^|[;,\[])([a-zA-Z0-9_]+)(?==|,|;|\]|$)", spec):
        name = match.group(1)
        if name in FILTER_NAMES or name in {"null", "anull"}:
            names.append(name)
    return list(dict.fromkeys(names))


def _describe_option(flag: str, value: str | None) -> str:
    if flag in ("-c:v", "-c:a", "-c:s", "-vcodec", "-acodec") and value:
        if value == "copy":
            return "Pass this stream through without re-encoding (fast, but no quality or size change)."
        return f"Encode with {_friendly_codec(value)}."
    if flag in ("-vf", "-af", "-filter_complex") and value:
        names = _filters_in(value)
        if names:
            return "Apply: " + ", ".join(FILTER_NAMES.get(n, n) for n in names) + "."
    if flag == "-crf" and value:
        try:
            crf = int(value)
            verdict = ("visually lossless-ish" if crf <= 18 else "high quality" if crf <= 23
                       else "balanced" if crf <= 28 else "small, with possible visible artefacts")
            return f"Constant quality {crf} — {verdict}. Lower is better and bigger (18–28 is the useful range)."
        except ValueError:
            pass
    if flag in FLAG_DOCS:
        return FLAG_DOCS[flag][0]
    return "Passed through to the engine."


def analyse(argv: list[str],
            extra_value_flags: frozenset[str] | set[str] = frozenset()) -> dict:
    parsed = parse_argv(argv, extra_value_flags)
    inputs = parsed.inputs
    outputs = parsed.outputs
    if not inputs:
        raise KestrelError("no input found", "an ffmpeg command needs -i INPUT")

    # Resolve the last acquired option for a flag (ffmpeg semantics: last wins).
    def last(flag: str) -> str | None:
        for f, v in reversed(parsed.options):
            if f == flag:
                return v
        return None

    def has(flag: str) -> bool:
        """True when a value-less flag appears, even though its value is None."""
        return any(f == flag for f, _ in parsed.options)

    def last_codec(*flags: str) -> str | None:
        # `-c` applies to every stream type, so a later `-c copy` overrides an
        # earlier `-c:v libx264` (and vice versa). Resolve by command order
        # instead of letting the more specific flag always win.
        for flag, value in reversed(parsed.options):
            if flag in flags:
                return value
        return None

    video_codec = last_codec("-c", "-c:v", "-codec", "-codec:v", "-vcodec")
    audio_codec = last_codec("-c", "-c:a", "-codec", "-codec:a", "-acodec")
    crf = last("-crf")
    preset = last("-preset")
    vf = last("-vf") or last("-filter:v")
    af = last("-af") or last("-filter:a")

    parts: list[str] = []
    if outputs:
        source = ", ".join(_pretty_path(i) for i in inputs)
        parts.append(f"Take {source} and write {_pretty_path(outputs[-1])}")
    else:
        parts.append(f"Read {', '.join(_pretty_path(i) for i in inputs)}")

    if video_codec == "copy":
        parts.append("copying the video stream without re-encoding")
    elif video_codec:
        parts.append(f"encoding video as {_friendly_codec(video_codec)}" + (f" at CRF {crf}" if crf else ""))
    if audio_codec == "copy":
        parts.append("copying audio")
    elif audio_codec:
        parts.append(f"encoding audio as {_friendly_codec(audio_codec)}")
    if vf:
        names = _filters_in(vf)
        if names:
            parts.append("applying " + ", ".join(FILTER_NAMES.get(n, n) for n in names))
    if preset:
        parts.append(f"at the {preset} encoder preset")

    summary = ", ".join(parts) + "."

    warnings: list[dict[str, str]] = []

    # ffmpeg opens an output with truncation before it reads the input. Naming
    # the same file for both therefore destroys the source before a frame is
    # decoded; this is one of the few mistakes with no recovery path.
    overwritten = [output for output in outputs
                   if any(_same_local_file(source, output) for source in inputs)]
    if overwritten:
        warnings.append({
            "level": "danger",
            "message": f"{_pretty_path(overwritten[0])} is both an input and an output; "
                       "ffmpeg truncates it before reading.",
            "hint": "Write to a new file and replace the original deliberately "
                    "afterwards. The source cannot be recovered once encoding starts.",
        })

    filters = bool(last("-filter_complex"))
    video_copy = video_codec == "copy"
    audio_copy = audio_codec == "copy"
    if (video_copy and (vf or filters)) or (audio_copy and (af or filters)):
        warnings.append({
            "level": "danger",
            "message": "Filters are ignored when their stream is copied.",
            "hint": "Remove the copy flag (for example `-c:v copy`), or drop the filter. "
                    "You cannot edit compressed frames without re-encoding.",
        })
    if has("-vn") and vf:
        warnings.append({"level": "warning", "message": "-vn drops video but a video filter was requested.",
                         "hint": "The filter will not run; remove one of them."})
    if has("-an") and af:
        warnings.append({"level": "warning", "message": "-an drops audio but an audio filter was requested.",
                         "hint": "The filter will not run; remove one of them."})
    if parsed.input_positions and parsed.seek_positions:
        trailing_seeks = [
            position for position in parsed.seek_positions
            if not any(input_position > position
                       for input_position in parsed.input_positions)
        ]
        if trailing_seeks:
            warnings.append({
                "level": "tip",
                "message": "-ss appears after -i with no later input, so it seeks in the output and decodes from the start for an exact seek.",
                "hint": "Move -ss before -i for fast keyframe seeking (slightly less precise).",
            })
    if preset == "ultrafast":
        warnings.append({"level": "tip", "message": "`ultrafast` sacrifices compression for speed.",
                         "hint": "Files can be 2–5× larger. `veryfast` is usually a better default."})
    if crf:
        try:
            if int(crf) == 0:
                warnings.append({"level": "warning", "message": "CRF 0 means lossless (for x264/x265) and produces very large files.",
                                 "hint": "Use CRF 18–23 for visually lossless distribution."})
            elif int(crf) > 35:
                warnings.append({"level": "tip", "message": f"CRF {crf} is very aggressive; expect visible blockiness.",
                                 "hint": "Try 23–28 for small but clean files."})
        except ValueError:
            pass
    if "-map" in [f for f, _ in parsed.options] and any(v == "0" for f, v in parsed.options if f == "-map"):
        warnings.append({"level": "tip", "message": "`-map 0` selects every stream, including data/attachments that some containers reject.",
                         "hint": "Prefer `-map 0:v:0 -map 0:a?` to take the main tracks only."})
    if last("-movflags") and "+faststart" in (last("-movflags") or ""):
        ext = _output_extension(outputs[-1]) if outputs else ""
        if ext and ext not in ("mp4", "mov", "m4a", "m4v"):
            warnings.append({"level": "warning", "message": f"+faststart only applies to MP4/MOV, but the output is .{ext}.",
                             "hint": "It will be ignored; use an .mp4 or .mov container."})
    if last("-to") and last("-t"):
        warnings.append({"level": "warning", "message": "Both -to and -t were given; the shorter one wins in confusing ways.",
                         "hint": "Use just one of them."})
    # `-loop 1` before an input loops an image; after the last input it is
    # the GIF muxer's play count and cannot make the encode run forever.
    last_input = max(parsed.input_positions) if parsed.input_positions else -1
    looping_image = any(
        value == "1" and position < last_input
        for position, (flag, value) in enumerate(parsed.options)
        if flag == "-loop")
    if looping_image and not has("-shortest") and not last("-t"):
        warnings.append({"level": "danger", "message": "A looped image without -shortest or -t can encode forever.",
                         "hint": "Add `-shortest` (or a duration) to stop when the audio ends."})
    if last("-f") == "rawvideo" and outputs and outputs[-1] in ("-", "/dev/stdout"):
        warnings.append({"level": "tip", "message": "Raw video to stdout is enormous and needs the exact width/height/pix_fmt on the reading side.",
                         "hint": "Consider a compressed codec or a pipe-friendly format like nut/mpegts."})
    if parsed.outputs and len(parsed.outputs) > 1:
        warnings.append({"level": "tip", "message": "Several outputs are written in one run; options apply to the next output only.",
                         "hint": "Check that each output repeats its own codec settings."})

    option_rows = []
    for flag, value in parsed.options:
        option_rows.append({
            "flag": flag,
            "value": value,
            "category": FLAG_DOCS.get(flag, ("", "other"))[1],
            "explanation": _describe_option(flag, value),
        })

    pipeline = ["demux", "decode"]
    if vf or af or last("-filter_complex"):
        pipeline.append("filter")
    if video_codec == "copy" and audio_codec in (None, "copy"):
        pipeline.append("copy")
    else:
        pipeline.append("encode")
    pipeline.append("mux")

    return {
        "summary": summary,
        "inputs": inputs,
        "outputs": outputs,
        "options": option_rows,
        "warnings": warnings,
        "pipeline": pipeline,
    }


def _pretty_path(value: str) -> str:
    """Render a path/URL compactly for prose."""
    if "://" in value:
        return value
    from pathlib import Path
    name = Path(value).name
    return name or value


def _same_local_file(left: str, right: str) -> bool:
    """Compare two tokens as local file names, not URLs or pipes.

    ``file:`` is FFmpeg's explicit local-protocol prefix, so it is stripped
    before resolving. Anything with a URL scheme, a pipe or a bare ``-`` is a
    stream and can never name the same regular file as another token.
    """
    def local(value: str) -> str | None:
        if not value or value == "-" or "://" in value:
            return None
        if value.startswith(("pipe:", "fd:", "async:", "unix:")):
            return None
        if value.startswith("file:"):
            value = value[5:]
            if not value or value == "-":
                return None
        try:
            return os.path.realpath(value)
        except (OSError, ValueError):
            return None

    source = local(left)
    target = local(right)
    return source is not None and source == target


def _output_extension(value: str) -> str:
    """Return an output's container suffix, ignoring URL queries and fragments."""
    if "://" in value:
        from urllib.parse import urlsplit
        try:
            value = urlsplit(value).path
        except ValueError:
            return ""
    name = value.rsplit("/", 1)[-1]
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


def render(report: dict, palette: Palette | None = None) -> str:
    p = palette or Palette()
    lines: list[str] = []
    lines.append(p.bold("What this command does"))
    lines.append("")
    summary = report["summary"]
    # Soft-wrap the summary to the terminal width.
    import textwrap
    for line in textwrap.wrap(summary, width=92):
        lines.append("  " + line)
    lines.append("")
    if report["inputs"]:
        lines.append(f"  {p.dim('input')}   " + ", ".join(report["inputs"]))
    if report["outputs"]:
        lines.append(f"  {p.dim('output')}  " + ", ".join(report["outputs"]))
    lines.append(f"  {p.dim('pipeline')} " + p.cyan(" → ".join(report["pipeline"])))
    lines.append("")

    grouped: dict[str, list[dict]] = {}
    for row in report["options"]:
        grouped.setdefault(row["category"], []).append(row)
    lines.append(p.bold("Options, translated"))
    for category in list(CATEGORY_ORDER) + ["other"]:
        rows = grouped.get(category)
        if not rows:
            continue
        lines.append("")
        lines.append("  " + p.magenta(CATEGORY_ORDER.get(category, "Other")))
        for row in rows:
            flag = row["flag"] + (f" {row['value']}" if row["value"] is not None else "")
            lines.append(f"    {p.cyan(flag):<28} {row['explanation']}")

    if report["warnings"]:
        lines.append("")
        lines.append(p.bold("Worth knowing"))
        icons = {"danger": p.red("✗"), "warning": p.yellow("!"), "tip": p.blue("→")}
        for warning in report["warnings"]:
            lines.append(f"  {icons.get(warning['level'], '·')} {warning['message']}")
            lines.append(f"    {p.dim(warning['hint'])}")
    else:
        lines.append("")
        lines.append(f"  {p.green('✓')} No common foot-guns spotted.")
    return "\n".join(lines)


def run(argv: list[str], as_json: bool, palette: Palette,
        extra_value_flags: frozenset[str] | set[str] = frozenset()) -> int:
    report = analyse(argv, extra_value_flags)
    if as_json:
        print(json.dumps(report, indent=2))
    else:
        print(render(report, palette))
    return 0
