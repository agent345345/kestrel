"""Media probing with a human-first presentation."""

from __future__ import annotations

import json
import math
from fractions import Fraction
from pathlib import Path
from urllib.parse import urlsplit

from .engine import Engine, KestrelError
from .util import Palette, human_bitrate, human_bytes, human_duration

# Metadata beyond these magnitudes is not a real media property and cannot be
# used without risking an OverflowError downstream.
MAX_METADATA_INT = 1 << 63
MAX_METADATA_SECONDS = 1e9  # over 31 years; far beyond any real clip
MAX_METADATA_FPS = 10_000.0  # beyond high-speed cameras and unusable as a filter
MAX_METADATA_SAMPLE_RATE = 768_000  # beyond 768 kHz DXD PCM
MAX_METADATA_CHANNELS = 512  # far beyond any real channel layout


def _float(value) -> float | None:
    try:
        if value is None:
            return None
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(result) or not 0 <= result <= MAX_METADATA_SECONDS:
        return None
    return result


def _int(value) -> int | None:
    try:
        if value is None:
            return None
        result = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if abs(result) <= MAX_METADATA_INT else None


def _fps(value: str | None) -> float | None:
    if (not isinstance(value, (str, int, float)) or isinstance(value, bool)
            or not value or value in ("0/0", "N/A")):
        return None
    try:
        result = float(Fraction(value))
    except (TypeError, ValueError, ZeroDivisionError, OverflowError):
        return None
    # A frame rate must be positive. Zero or negative values are broken
    # metadata, and feeding them to concat's fps filter produces a bad
    # command; treat them as unknown instead.
    if not math.isfinite(result) or not 0 < result <= MAX_METADATA_FPS:
        return None
    return result


def _sample_rate(value) -> int | None:
    """Return a usable audio rate, or None for broken metadata."""
    result = _int(value)
    if result is None or not 1 <= result <= MAX_METADATA_SAMPLE_RATE:
        return None
    return result


def _channels(value) -> int | None:
    """Return a usable channel count, or None for broken metadata."""
    result = _int(value)
    if result is None or not 1 <= result <= MAX_METADATA_CHANNELS:
        return None
    return result


def _rotation(stream: dict) -> int | None:
    for side in stream.get("side_data_list") or []:
        if "rotation" in side:
            try:
                return int(float(side["rotation"])) % 360
            except (TypeError, ValueError, OverflowError):
                return None
    try:
        return int(float((stream.get("tags") or {}).get("rotate", 0))) % 360 or None
    except (TypeError, ValueError, OverflowError):
        return None


def _text(value) -> str | None:
    """Keep a probe string field only when it really is a string."""
    return value if isinstance(value, str) else None


def _chapter_time(value, time_base) -> float | None:
    """Convert a chapter offset plus time base into safe seconds."""
    try:
        seconds = float(Fraction(value) * Fraction(str(time_base)))
    except (TypeError, ValueError, ZeroDivisionError, OverflowError):
        return None
    return _float(seconds)


def _chapter_entries(chapters: list[dict]) -> list[dict]:
    entries: list[dict] = []
    for item in chapters:
        start = _float(item.get("start_time"))
        end = _float(item.get("end_time"))
        if start is None:
            start = _chapter_time(item.get("start"), item.get("time_base"))
        if end is None:
            end = _chapter_time(item.get("end"), item.get("time_base"))
        if start is None:
            continue
        tags = item.get("tags")
        title = _text(tags.get("title")) if isinstance(tags, dict) else None
        entries.append({"start": start, "end": end, "title": title})
    return entries


def _format_name(value: str | None) -> str:
    value = _text(value)
    if not value:
        return "?"
    aliases = {
        "mov,mp4,m4a,3gp,3g2,mj2": "MP4 / QuickTime",
        "matroska,webm": "Matroska / WebM",
        "mp3": "MP3",
        "ogg": "Ogg",
        "wav": "WAV",
        "flac": "FLAC",
    }
    return aliases.get(value, value.split(",")[0].upper())


def _is_url(value: Path | str) -> bool:
    text = str(value)
    scheme, separator, _rest = text.partition("://")
    return bool(separator and scheme
                and scheme[0].isalpha()
                and all(character.isalnum() or character in "+-." for character in scheme))


def _split_url(value: str):
    """Split a URL, turning urllib's bare ValueError into a Kestrel error."""
    try:
        return urlsplit(value)
    except ValueError as exc:
        raise KestrelError(
            f"invalid URL: {value} ({exc})",
            "check for a stray bracket or invalid host, "
            "for example http://[::1]/clip.mp4",
        ) from None


def _url_name(value: str) -> str:
    split = _split_url(value)
    path = split.path.rstrip("/")
    name = path.rsplit("/", 1)[-1]
    return name or split.netloc or value


def _suffix(value: str) -> str:
    text = str(value)
    if _is_url(text):
        text = _split_url(text).path
    return Path(text).suffix.lower()


def _malformed(detail: str) -> KestrelError:
    return KestrelError(
        "the probe returned malformed metadata",
        f"{detail}; check that KESTREL_PROBE points at a working "
        "ffprobe-compatible binary")


def _attached_pic(stream: dict) -> bool:
    disposition = stream.get("disposition")
    return bool(isinstance(disposition, dict)
                and disposition.get("attached_pic"))


def _primary_video(videos: list[dict]) -> dict | None:
    """Pick the picture a player would show, not an embedded cover.

    Most muxers append attached pictures after timed video, but track order is
    not guaranteed. Choosing the first non-cover video keeps a file whose
    artwork happens to precede the feature from looking audio-only.
    """
    for stream in videos:
        if not _attached_pic(stream):
            return stream
    return videos[0] if videos else None


def _disposition(stream: dict) -> str:
    """Return a stream's active disposition flags as a stable string.

    FFmpeg spells the flags with underscores and accepts them joined by ``+``
    on ``-disposition``. ``attached_pic`` is reported separately for video, so
    it is not repeated here.
    """
    disposition = stream.get("disposition")
    if not isinstance(disposition, dict):
        return ""
    return "+".join(sorted(
        name for name, active in disposition.items()
        if active and name != "attached_pic"))


def _layout_entry(stream: dict) -> dict:
    """Describe one stream precisely enough to compare two files' tracks."""
    kind = _text(stream.get("codec_type")) or "?"
    entry = {"type": kind, "codec": _text(stream.get("codec_name")) or "?"}
    tags = stream.get("tags")
    tags = tags if isinstance(tags, dict) else {}
    language = _text(tags.get("language"))
    title = _text(tags.get("title"))
    # Stream tags are not merged by concat: the first clip's label would be
    # applied to every segment. Normalise the tags so the layout comparison can
    # refuse two differently labelled tracks unless metadata is stripped.
    language = language.strip().lower() if language else ""
    # "und" is FFmpeg's explicit way of saying the language is unknown, so it
    # is equivalent to an absent tag when two tracks are compared.
    entry["language"] = None if language in ("", "und", "unknown") else language
    entry["title"] = title.strip() or None if title else None
    entry["disposition"] = _disposition(stream)
    if kind == "video":
        disposition = stream.get("disposition")
        entry.update({
            "width": _int(stream.get("width")),
            "height": _int(stream.get("height")),
            "pix_fmt": _text(stream.get("pix_fmt")),
            "fps": _fps(stream.get("avg_frame_rate")) or _fps(stream.get("r_frame_rate")),
            "rotation": _rotation(stream),
            "attached_pic": (bool(disposition.get("attached_pic"))
                             if isinstance(disposition, dict) else False),
        })
    elif kind == "audio":
        entry.update({
            "sample_rate": _sample_rate(stream.get("sample_rate")),
            "channels": _channels(stream.get("channels")),
            "layout": _text(stream.get("channel_layout")),
        })
    return entry


def summarize(engine: Engine, path: Path | str, detail: bool = False) -> dict:
    # A local folder, FIFO or device node is not media, and opening a FIFO or
    # device can block the probe (and the whole command) forever. URLs are
    # streamed by the probe and are exempt.
    local: Path | None = None
    if _is_url(path):
        name = _url_name(str(path))
    else:
        local = Path(path)
        if not local.exists():
            raise KestrelError(f"no such file: {local}", "check the path and try again")
        if not local.is_file():
            raise KestrelError(f"not a media file: {local}",
                              "pass a media file, not a folder, pipe or device")
        name = local.name
    raw = engine.probe_json(path)
    if not isinstance(raw, dict):
        raise _malformed("the report is not a JSON object")
    fmt_value = raw.get("format")
    fmt = {} if fmt_value is None else fmt_value
    if not isinstance(fmt, dict):
        raise _malformed("`format` is not a JSON object")
    streams_value = raw.get("streams")
    streams = [] if streams_value is None else streams_value
    if (not isinstance(streams, list)
            or any(not isinstance(stream, dict) for stream in streams)):
        raise _malformed("`streams` is not a list of JSON objects")
    for stream in streams:
        tags = stream.get("tags")
        if tags is not None and not isinstance(tags, dict):
            raise _malformed("a stream's `tags` is not a JSON object")
        side_data = stream.get("side_data_list")
        if side_data is not None and (
                not isinstance(side_data, list)
                or any(not isinstance(item, dict) for item in side_data)):
            raise _malformed("a stream's `side_data_list` is not a list of JSON objects")
    chapters_value = raw.get("chapters")
    chapters = [] if chapters_value is None else chapters_value
    if (not isinstance(chapters, list)
            or any(not isinstance(item, dict) for item in chapters)):
        raise _malformed("`chapters` is not a list of JSON objects")
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    videos = [s for s in streams if s.get("codec_type") == "video"]
    audios = [s for s in streams if s.get("codec_type") == "audio"]
    video = _primary_video(videos)
    data_streams = [s for s in streams if s.get("codec_type") == "data"]
    subtitles = [s for s in streams if s.get("codec_type") == "subtitle"]
    attachments = [s for s in streams if s.get("codec_type") == "attachment"]
    duration = None
    for value in (fmt.get("duration"), (video or {}).get("duration")):
        parsed = _float(value)
        if parsed is not None:
            duration = parsed
            break
    if (duration is not None and local is not None and not video
            and audio is not None
            and str(fmt.get("format_name") or "") in ("mpegts", "mpeg")):
        # A TS/PS duration comes from its PCRs and can end before the last
        # audio packets. That made an audio-only capture report a shorter
        # clip than it contains and refused a late --start. Read just the
        # tail to find the real final packet; keep the metadata value when
        # the tail cannot be read for any reason.
        origin = _float(fmt.get("start_time"))
        origin = origin if origin is not None else 0.0
        tail_start = origin + max(0.0, duration - 1.0)
        end = engine.last_packet_end(local, tail_start)
        if end is not None:
            refined = end - origin
            if math.isfinite(refined) and refined > duration:
                duration = refined
    size = _int(fmt.get("size"))
    if size is None and local is not None:
        try:
            size = local.stat().st_size
        except OSError:
            size = None
    result = {
        "path": str(path),
        "name": name,
        "container": (_text(fmt.get("format_long_name"))
                      or _format_name(fmt.get("format_name"))),
        "format": _text(fmt.get("format_name")),
        "duration": duration,
        "duration_human": human_duration(duration),
        "size": size,
        "size_human": human_bytes(size),
        "bitrate": _int(fmt.get("bit_rate")),
        "streams": len(streams),
        "video": None,
        "audio": None,
        "video_tracks": [
            {
                "index": _int(item.get("index")),
                "codec": _text(item.get("codec_name")) or "?",
                "width": _int(item.get("width")),
                "height": _int(item.get("height")),
                "fps": _fps(item.get("avg_frame_rate")) or _fps(item.get("r_frame_rate")),
                "attached_pic": _attached_pic(item),
                "language": _text((item.get("tags") or {}).get("language")),
                "title": _text((item.get("tags") or {}).get("title")),
                "disposition": _disposition(item),
            }
            for item in videos
        ],
        "audio_tracks": [
            {
                "index": _int(item.get("index")),
                "codec": _text(item.get("codec_name")) or "?",
                "sample_rate": _sample_rate(item.get("sample_rate")),
                "channels": _channels(item.get("channels")),
                "layout": _text(item.get("channel_layout")),
                "language": _text((item.get("tags") or {}).get("language")),
                "title": _text((item.get("tags") or {}).get("title")),
                "disposition": _disposition(item),
            }
            for item in audios
        ],
        "data_tracks": [
            {
                "index": _int(item.get("index")),
                "codec": _text(item.get("codec_name")) or "?",
                "tag": _text(item.get("codec_tag_string")),
                "chapter": bool(chapters
                                and _text(item.get("codec_name")) == "bin_data"
                                and _text(item.get("codec_tag_string")) == "text"),
            }
            for item in data_streams
        ],
        "subtitles": len(subtitles),
        "subtitle_tracks": [
            {
                "codec": _text(item.get("codec_name")) or "?",
                "language": _text((item.get("tags") or {}).get("language")),
                "title": _text((item.get("tags") or {}).get("title")),
                "disposition": _disposition(item),
            }
            for item in subtitles
        ],
        "chapters": len(chapters),
        "chapter_list": _chapter_entries(chapters),
        "attachments": len(attachments),
        "attachment_tracks": [
            {
                "codec": _text(item.get("codec_name")) or "?",
                "filename": _text((item.get("tags") or {}).get("filename")),
                "mimetype": _text((item.get("tags") or {}).get("mimetype")),
                "size": _int(item.get("extradata_size")),
            }
            for item in attachments
        ],
    }
    if video:
        tags = video.get("tags") or {}
        attached = _attached_pic(video)
        result["video"] = {
            "index": _int(video.get("index")),
            "codec": _text(video.get("codec_name")) or "?",
            "codec_long": _text(video.get("codec_long_name")),
            "profile": _text(video.get("profile")),
            "width": _int(video.get("width")),
            "height": _int(video.get("height")),
            "fps": _fps(video.get("avg_frame_rate")) or _fps(video.get("r_frame_rate")),
            "pix_fmt": _text(video.get("pix_fmt")),
            "bitrate": _int(video.get("bit_rate")),
            "frames": _int(video.get("nb_frames")),
            "duration": _float(video.get("duration")),
            "attached_pic": attached,
            "hdr": _text(video.get("color_transfer")) in ("smpte2084", "arib-std-b67"),
            "color_transfer": _text(video.get("color_transfer")),
            "color_primaries": _text(video.get("color_primaries")),
            "color_space": _text(video.get("color_space")),
            "color_range": _text(video.get("color_range")),
            "rotation": _rotation(video),
            "language": _text(tags.get("language")),
            "title": _text(tags.get("title")),
        }
    if audio:
        tags = audio.get("tags") or {}
        result["audio"] = {
            "codec": _text(audio.get("codec_name")) or "?",
            "codec_long": _text(audio.get("codec_long_name")),
            "sample_rate": _sample_rate(audio.get("sample_rate")),
            "channels": _channels(audio.get("channels")),
            "layout": _text(audio.get("channel_layout")),
            "bitrate": _int(audio.get("bit_rate")),
            "language": _text(tags.get("language")),
            "title": _text(tags.get("title")),
        }
    result["compatibility"] = compatibility(result)
    if detail:
        # Callers such as concat need every track, not only the first video
        # and audio stream. Public probe output stays as documented.
        result["stream_layout"] = [_layout_entry(stream) for stream in streams]
    return result


def compatibility(info: dict) -> dict:
    """A short, opinionated playability note for the 90% case."""
    video = info.get("video")
    video = video if isinstance(video, dict) else {}
    cover_art = bool(video.get("attached_pic"))
    if cover_art:
        # Album art is not a timed picture; playability depends on the audio.
        video = {}
    audio = info.get("audio")
    audio = audio if isinstance(audio, dict) else {}
    container = str(info.get("format") or "").lower()
    codec = str(video.get("codec") or "").lower()
    acodec = str(audio.get("codec") or "").lower()
    suffix = _suffix(str(info.get("path") or ""))
    notes: list[str] = []
    score = 100

    if suffix in (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".gif"):
        notes.append("Still image: browsers display this format directly.")
        return {"score": 100, "notes": notes}
    if not video and not audio:
        return {"score": 0, "notes": ["No audio or video streams were detected."]}
    if not video and audio:
        if acodec in ("aac", "mp3", "opus", "vorbis", "flac"):
            notes.append(f"Audio-only file: {acodec} plays in modern browsers and players.")
        else:
            notes.append(f"{acodec or 'unknown audio codec'} has limited browser support.")
            score -= 35
        if "mp3" in container and acodec == "mp3":
            notes.append("Universal: MP3 audio plays almost everywhere.")
        elif "ogg" in container and acodec == "opus":
            notes.append("Modern: Opus in Ogg is efficient and widely supported.")
        if cover_art:
            notes.append("Embedded cover art is album art; it does not affect playback.")
        return {"score": max(0, min(100, score)), "notes": notes}

    if codec in ("h264", "vp8", "vp9", "av1", "hevc", "h265"):
        if codec in ("hevc", "h265"):
            notes.append("HEVC plays on modern Apple/Android devices, but not every browser.")
            score -= 15
    else:
        notes.append(f"{codec or 'unknown video codec'} has limited browser support.")
        score -= 35
    if acodec and acodec not in ("aac", "mp3", "opus", "vorbis", "flac"):
        notes.append(f"{acodec} audio may not play in browsers.")
        score -= 20
    if "mp4" in container and codec == "h264" and (not acodec or acodec in ("aac", "mp3")):
        if acodec:
            notes.append("Universal: H.264/AAC in MP4 plays almost everywhere.")
        else:
            notes.append("Universal: H.264 video in MP4 plays almost everywhere.")
    if video.get("width") and video.get("height"):
        ratio = video["width"] / video["height"]
        if ratio > 1.2:
            notes.append("Landscape source; social presets will crop or pad to vertical.")
    if video.get("hdr"):
        notes.append("HDR source: use `--tonemap` for SDR players or `--preset hdr` to keep HDR.")
        score -= 5
    return {"score": max(0, min(100, score)), "notes": notes}


def render(info: dict, palette: Palette | None = None) -> str:
    p = palette or Palette()
    lines = [p.bold(info["name"]), f"  {p.dim('container')}  {info['container']}"]
    lines.append(
        f"  {p.dim('duration')}   {info['duration_human']}   "
        f"{p.dim('size')} {info['size_human']}   {p.dim('bitrate')} {human_bitrate(info['bitrate'])}"
    )
    video = info.get("video")
    if video:
        dimensions = f"{video['width']}x{video['height']}" if video.get("width") else "?"
        if video.get("attached_pic"):
            # Album art is a video stream to the container, but calling it
            # "video" in the report would suggest a timed picture.
            lines.append(
                f"  {p.cyan('cover art')} {video['codec']}  {dimensions}"
            )
        else:
            fps = f"{video['fps']:.3g} fps" if video.get("fps") else "?"
            extras = []
            if video.get("pix_fmt"):
                extras.append(str(video["pix_fmt"]))
            if video.get("hdr"):
                extras.append("HDR")
            if video.get("rotation"):
                extras.append(f"rotate {video['rotation']}°")
            suffix = "  " + "  ".join(extras) if extras else ""
            lines.append(
                f"  {p.cyan('video')}      {video['codec']}  {dimensions}  {fps}{suffix}".rstrip()
            )
        video_tracks = info.get("video_tracks") or []
        if len(video_tracks) > 1:
            lines.append(
                f"  {p.dim('tracks')}    {len(video_tracks)} video tracks; "
                "the report shows the primary picture")
    audio = info.get("audio")
    if audio:
        layout = audio.get("layout") or (f"{audio['channels']} ch" if audio.get("channels") else "?")
        language = f"  {audio['language']}" if audio.get("language") else ""
        lines.append(
            f"  {p.cyan('audio')}      {audio['codec']}  {audio.get('sample_rate') or '?'} Hz  "
            f"{layout}  {human_bitrate(audio.get('bitrate'))}{language}".rstrip()
        )
        audio_tracks = info.get("audio_tracks") or []
        if len(audio_tracks) > 1:
            lines.append(
                f"  {p.dim('tracks')}    {len(audio_tracks)} audio tracks; "
                "the report shows the first")
    if info.get("subtitles"):
        lines.append(f"  {p.cyan('subtitles')}  {info['subtitles']} track(s)")
    if info.get("attachments"):
        lines.append(
            f"  {p.cyan('attachments')} {info['attachments']} file(s)")
    if info.get("chapters"):
        lines.append(f"  {p.cyan('chapters')}   {info['chapters']}")
    compat = info.get("compatibility") or {}
    if compat.get("notes"):
        lines.append("")
        if compat["score"] >= 90:
            rating = p.green("universal")
        else:
            rating = p.amber(f"score {compat['score']}/100")
        lines.append(f"  {p.dim('playback')}   {rating}")
        for note in compat["notes"]:
            lines.append(f"    {p.dim('·')} {note}")
    return "\n".join(lines)


def one_line(info: dict) -> str:
    video = info.get("video") or {}
    audio = info.get("audio") or {}
    bits = [info.get("duration_human") or "?"]
    if video:
        if video.get("attached_pic"):
            bits.append("cover art")
        else:
            bits.append(f"{video.get('width')}x{video.get('height')}")
            bits.append(str(video.get("codec") or "?"))
    if audio:
        bits.append(str(audio.get("codec") or "?"))
    bits.append(info.get("size_human") or "?")
    return "  ".join(bits)


def probe_paths(engine: Engine, paths: list[Path | str],
                as_json: bool = False, summary: bool = False) -> int:
    infos = []
    for path in paths:
        # summarize() performs the local regular-file guard and exempts URLs,
        # which the engine streams.
        infos.append(summarize(engine, path))
    if as_json:
        print(json.dumps(infos if len(infos) > 1 else infos[0], indent=2, ensure_ascii=False))
        return 0
    if summary:
        for info in infos:
            print(f"{info['name']}  {one_line(info)}")
        return 0
    for index, info in enumerate(infos):
        if index:
            print()
        print(render(info))
    return 0
