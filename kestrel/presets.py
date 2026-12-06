"""Curated conversion recipes — the opposite of a 400-flag wall."""

from __future__ import annotations

from dataclasses import dataclass, field

QUALITY_CHOICES = ("high", "balanced", "small")

# Hardware encoders use quality knobs that are close enough to CRF to be useful.
HARDWARE_CODECS = {
    "h264_nvenc", "hevc_nvenc", "av1_nvenc",
    "h264_qsv", "hevc_qsv", "av1_qsv",
    "h264_videotoolbox", "hevc_videotoolbox",
    "h264_vaapi", "hevc_vaapi",
}


@dataclass(frozen=True)
class Preset:
    name: str
    summary: str
    container: str
    video_codec: str | None
    crf: dict[str, int]
    encoder_preset: str
    audio_codec: str | None
    audio_bitrate: str | None = None
    max_width: int | None = None
    max_height: int | None = None
    faststart: bool = False
    pix_fmt: str | None = "yuv420p"
    extra: tuple[str, ...] = ()
    kind: str = "av"
    category: str = "general"
    gif_fps: int = 12
    gif_width: int = 640
    tone_map: bool = False
    prefer_hw: bool = False
    aspect: float | None = None
    fit: str = "crop"

    def public(self) -> dict:
        return {
            "name": self.name,
            "summary": self.summary,
            "container": self.container,
            "codec": self.video_codec,
            "audio": self.audio_codec,
            "category": self.category,
            "kind": self.kind,
        }


PRESETS: dict[str, Preset] = {
    "auto": Preset(
        "auto", "Pick a sensible recipe from the input (recommended)",
        ".mp4", "libx264", {"high": 19, "balanced": 22, "small": 26},
        "medium", "aac", "160k", 1920, 1080, True, "yuv420p",
        ("-profile:v", "high"), category="smart",
    ),
    "web": Preset(
        "web", "H.264 + AAC MP4 that plays everywhere on the web",
        ".mp4", "libx264", {"high": 19, "balanced": 22, "small": 26},
        "medium", "aac", "160k", 1920, 1080, True, "yuv420p",
        ("-profile:v", "high"), category="delivery", prefer_hw=True,
    ),
    "web-4k": Preset(
        "web-4k", "4K H.264 for high-resolution screens and YouTube",
        ".mp4", "libx264", {"high": 18, "balanced": 21, "small": 25},
        "slow", "aac", "192k", 3840, 2160, True, "yuv420p",
        ("-profile:v", "high"), category="delivery",
    ),
    "social": Preset(
        "social", "Vertical 1080×1920 MP4 for Reels, Shorts and Stories",
        ".mp4", "libx264", {"high": 20, "balanced": 23, "small": 27},
        "medium", "aac", "128k", 1080, 1920, True, "yuv420p",
        ("-profile:v", "high"), category="delivery", prefer_hw=True, aspect=9 / 16,
    ),
    "square": Preset(
        "square", "Square 1080×1080 MP4 for feed posts",
        ".mp4", "libx264", {"high": 20, "balanced": 23, "small": 27},
        "medium", "aac", "128k", 1080, 1080, True, "yuv420p",
        ("-profile:v", "high"), category="delivery", prefer_hw=True, aspect=1.0,
    ),
    "mobile": Preset(
        "mobile", "Small 720p file that is kind to data plans",
        ".mp4", "libx264", {"high": 23, "balanced": 26, "small": 29},
        "medium", "aac", "96k", 1280, 720, True, "yuv420p",
        ("-profile:v", "main"), category="delivery", prefer_hw=True,
    ),
    "preview": Preset(
        "preview", "Fast, light 720p draft for review links",
        ".mp4", "libx264", {"high": 24, "balanced": 28, "small": 32},
        "veryfast", "aac", "96k", 1280, 720, True, "yuv420p",
        ("-profile:v", "main"), category="delivery", prefer_hw=True,
    ),
    "archive": Preset(
        "archive", "HEVC + FLAC master copy in Matroska",
        ".mkv", "libx265", {"high": 18, "balanced": 20, "small": 23},
        "medium", "flac", None, None, None, False, None,
        ("-x265-params", "log-level=error"), category="archive",
    ),
    "archive-h264": Preset(
        "archive-h264", "Conservative H.264 + FLAC master for maximum compatibility",
        ".mkv", "libx264", {"high": 15, "balanced": 18, "small": 21},
        "slow", "flac", None, None, None, False, "yuv420p",
        ("-profile:v", "high"), category="archive",
    ),
    "av1": Preset(
        "av1", "Next-gen AV1, often 30–50% smaller than H.264",
        ".mp4", "libaom-av1", {"high": 28, "balanced": 32, "small": 38},
        "6", "aac", "128k", 1920, 1080, True, "yuv420p",
        ("-row-mt", "1", "-cpu-used", "6", "-b:v", "0"), category="codec",
    ),
    "vp9": Preset(
        "vp9", "Royalty-free VP9 + Opus for the open web",
        ".webm", "libvpx-vp9", {"high": 30, "balanced": 34, "small": 40},
        "2", "libopus", "128k", 1920, 1080, False, "yuv420p",
        ("-row-mt", "1", "-cpu-used", "2", "-b:v", "0"), category="codec",
    ),
    "cinema": Preset(
        "cinema", "Apple ProRes 422 editing master with PCM audio",
        ".mov", "prores_ks", {"high": 6, "balanced": 9, "small": 12},
        "", "pcm_s16le", None, None, None, False, None,
        ("-profile:v", "3", "-vendor", "apl0"), category="archive",
    ),
    "hdr": Preset(
        "hdr", "10-bit HEVC HDR master with metadata preserved",
        ".mkv", "libx265", {"high": 17, "balanced": 20, "small": 24},
        "medium", "flac", None, None, None, False, "yuv420p10le",
        ("-x265-params", "log-level=error:hdr10=1"), category="archive",
    ),
    "audio": Preset(
        "audio", "Extract clean Opus audio (small and modern)",
        ".ogg", None, {}, "", "libopus", "128k", kind="audio", category="audio",
    ),
    "podcast": Preset(
        "podcast", "Loudness-friendly MP3 for spoken word",
        ".mp3", None, {}, "", "libmp3lame", "128k", kind="audio", category="audio",
    ),
    "gif": Preset(
        "gif", "Smooth, dithered GIF with a generated palette",
        ".gif", None, {}, "", None, None, kind="gif", category="animation",
    ),
    "thumbnail": Preset(
        "thumbnail", "A single beautiful still frame",
        ".jpg", None, {}, "", None, None, kind="thumbnail", category="image",
    ),
}

ALIASES = {
    "webm": "vp9",
    "hevc": "archive",
    "h265": "archive",
    "mp3": "podcast",
    "opus": "audio",
    "jpg": "thumbnail",
    "still": "thumbnail",
    "reels": "social",
    "shorts": "social",
    "draft": "preview",
    "4k": "web-4k",
}


def get(name: str) -> Preset:
    key = ("auto" if name is None else str(name)).lower().strip()
    key = ALIASES.get(key, key)
    try:
        return PRESETS[key]
    except KeyError:
        raise KeyError(f"unknown preset {name!r} (choose from {', '.join(sorted(PRESETS))})") from None


def get_checked(name: str) -> Preset:
    """Like get(), but raises KestrelError so CLIs never show a traceback."""
    from .engine import KestrelError
    try:
        return get(name)
    except KeyError as exc:
        raise KestrelError(exc.args[0],
                          f"available presets: {', '.join(sorted(PRESETS))}") from None


def names() -> list[str]:
    return sorted(PRESETS)


def crf_for(preset: Preset, quality: str) -> int | None:
    if not preset.crf:
        return None
    return preset.crf.get(quality, preset.crf["balanced"])


def audio_for_container(preset: Preset, suffix: str) -> tuple[str | None, str | None]:
    """Pick a sane audio codec for the container, even if the preset differs."""
    suffix = suffix.lower()
    if preset.kind == "audio":
        if suffix in (".mp3",):
            return "libmp3lame", preset.audio_bitrate or "192k"
        if suffix in (".m4a", ".aac", ".mp4", ".mov"):
            return "aac", preset.audio_bitrate or "192k"
        if suffix in (".wav",):
            return "pcm_s16le", None
        if suffix in (".flac",):
            return "flac", None
        if suffix in (".opus", ".ogg", ".ogv", ".webm", ".mkv"):
            return "libopus", preset.audio_bitrate or "128k"
        if suffix in (".avi",):
            return "libmp3lame", preset.audio_bitrate or "192k"
        if suffix in (".mpg", ".mpeg"):
            # MPEG-PS muxers only carry MPEG audio, PCM or AC-3; Opus is
            # refused by the muxer after the encode has already started.
            return "mp2", preset.audio_bitrate or "192k"
        return preset.audio_codec, preset.audio_bitrate
    if suffix in (".webm", ".ogv"):
        return "libopus", "128k"
    if suffix in (".mkv",):
        return preset.audio_codec or "aac", preset.audio_bitrate or "160k"
    if suffix in (".avi",):
        return "libmp3lame", preset.audio_bitrate or "192k"
    if suffix in (".mpg", ".mpeg"):
        return "mp2", preset.audio_bitrate or "192k"
    if suffix in (".mp3",):
        return "libmp3lame", "192k"
    if suffix in (".wav",):
        return "pcm_s16le", None
    if suffix in (".flac",):
        return "flac", None
    if suffix in (".m4a",):
        return "aac", preset.audio_bitrate or "160k"
    return preset.audio_codec, preset.audio_bitrate


AUDIO_CODECS = {
    ".m4a": ("aac", "192k"), ".aac": ("aac", "192k"),
    ".mp3": ("libmp3lame", "192k"), ".opus": ("libopus", "128k"),
    ".ogg": ("libopus", "128k"), ".flac": ("flac", None),
    ".wav": ("pcm_s16le", None), ".mka": ("libopus", "128k"),
}


def audio_only_for_container(preset: Preset, suffix: str) -> tuple[str | None, str | None]:
    """Pick an audio codec when joining audio-only files."""
    suffix = suffix.lower()
    if preset.kind == "audio":
        return audio_for_container(preset, suffix)
    codec, bitrate = audio_for_container(preset, suffix)
    allowed = AUDIO_CONTAINER_CODECS.get(suffix)
    if allowed is not None and codec not in allowed:
        return AUDIO_CODECS.get(suffix, (codec, bitrate))
    return codec, bitrate


# Codecs Kestrel is willing to write into each audio container.  This is a
# curated set: FFmpeg can sometimes force other combinations, but they are not
# portable enough to promise.
_MKA_AUDIO_ENCODERS = {
    # Matroska audio holds the broad audio family. Experimental encoders
    # (DTS, TrueHD) and Speex's 16 kHz-only encoder stay out so a default
    # source rate never reaches an encoder that cannot open.
    "aac", "alac", "ac3", "eac3", "flac", "mp2",
    "libmp3lame", "libopus", "libvorbis", "tta", "wavpack",
    "wmav1", "wmav2",
    # Matroska writes PCM through WAV codec tags. Integer 16/24/32-bit
    # samples work in either byte order, as do little-endian 64-bit and
    # float samples and unsigned 8-bit samples. Big-endian 64-bit/float and
    # signed 8-bit have no tag, so the muxer refuses them.
    "pcm_s16le", "pcm_s16be", "pcm_s24le", "pcm_s24be",
    "pcm_s32le", "pcm_s32be", "pcm_s64le",
    "pcm_f32le", "pcm_f64le", "pcm_u8",
}

AUDIO_CONTAINER_CODECS = {
    ".m4a": {"aac", "alac"}, ".aac": {"aac"},
    ".mp3": {"libmp3lame"},
    ".opus": {"libopus"}, ".ogg": {"libopus", "libvorbis"},
    ".flac": {"flac"},
    ".wav": {"pcm_s16le", "pcm_s24le"},
    ".mka": _MKA_AUDIO_ENCODERS,
}

LOSSLESS_AUDIO = {
    "flac", "alac", "tta", "wavpack",
    "pcm_s16le", "pcm_s24le", "pcm_s32le", "pcm_s64le",
    "pcm_s16be", "pcm_s24be", "pcm_s32be", "pcm_s64be",
    "pcm_f32le", "pcm_f32be", "pcm_f64le", "pcm_f64be",
    "pcm_s8", "pcm_u8",
}

# Audio codecs that make sense inside video containers.  The pure-audio
# entries are included so an audio preset writing .mp4 or .webm follows the
# same policy as a video preset.
AUDIO_IN_CONTAINERS = {
    **AUDIO_CONTAINER_CODECS,
    ".mp4": {"aac", "alac", "libmp3lame", "flac"},
    # The m4v extension picks the iPod muxer, which stores AAC and ALAC but
    # rejects MP3 and FLAC even though the plain .mp4 muxer takes them.
    ".m4v": {"aac", "alac"},
    ".mov": {"aac", "alac", "libmp3lame", "pcm_s16le", "pcm_s24le"},
    ".webm": {"libopus", "libvorbis"},
    ".mkv": {"aac", "alac", "libopus", "libvorbis", "libmp3lame", "flac",
             "pcm_s16le", "pcm_s24le"},
    ".avi": {"libmp3lame", "pcm_s16le"},
    ".mpg": {"mp2", "libmp3lame", "ac3"},
    ".mpeg": {"mp2", "libmp3lame", "ac3"},
    ".ogv": {"libopus", "libvorbis"},
    ".ts": {"aac", "libmp3lame", "ac3", "libopus", "mp2"},
    ".m2ts": {"aac", "libmp3lame", "ac3", "libopus", "mp2"},
    ".mts": {"aac", "libmp3lame", "ac3", "libopus", "mp2"},
}


def audio_container_error(codec: str, suffix: str) -> str | None:
    """Return why an audio codec cannot go in a container, or None."""
    suffix = suffix.lower()
    allowed = AUDIO_IN_CONTAINERS.get(suffix)
    if allowed is None or codec in allowed:
        return None
    return (f"{codec} cannot be stored in a {suffix} file "
            f"(choose {', '.join(sorted(allowed))})")


# A stream copy keeps the source codec, whose FFmpeg name differs from the
# encoder name the output policy uses.
COPY_AUDIO_NAMES = {
    "opus": "libopus",
    "vorbis": "libvorbis",
    "mp3": "libmp3lame",
}


def copy_audio_problem(codec: str, suffix: str) -> str | None:
    """Return why a copied source audio codec cannot go in a container."""
    suffix = suffix.lower()
    allowed = AUDIO_IN_CONTAINERS.get(suffix)
    if allowed is None:
        return (f"stream copy cannot promise {codec} audio in a {suffix} file")
    canonical = COPY_AUDIO_NAMES.get(codec, codec)
    if canonical in allowed:
        return None
    return (f"stream copy cannot put {codec} audio in a {suffix} file "
            f"(it holds {', '.join(sorted(allowed))})")


# Suffixes that name a sound-only format.  A stream copy keeps the source
# tracks, so a video track written here is either refused by the muxer or
# produces a mislabelled file.
AUDIO_ONLY_SUFFIXES = {
    ".mp3", ".m4a", ".aac", ".flac", ".wav", ".ogg", ".opus", ".wma",
    ".aif", ".aiff", ".mka",
}

_PCM_COPY_CODECS = {
    "pcm_s16le", "pcm_s16be", "pcm_s24le", "pcm_s24be", "pcm_s32le",
    "pcm_s32be", "pcm_f32le", "pcm_f32be", "pcm_f64le", "pcm_f64be",
    "pcm_alaw", "pcm_mulaw", "pcm_dvd", "pcm_s8", "pcm_u8",
}

# Stream-copy codec names (not encoder names) that the muxers accept.  These
# sets were measured against the bundled engine: some muxers take a much
# narrower set than their extension suggests, and without the checks FFmpeg
# fails inside the muxer with a raw "Could not write header" or "Unsupported
# codec id", after creating the output.
_MP4_VIDEO = {"h264", "hevc", "vp9", "av1", "mpeg4", "mpeg2video", "mjpeg", "vc1"}
_MP4_AUDIO = {
    "aac", "alac", "flac", "mp3", "mp2", "ac3", "eac3", "opus", "vorbis",
    *_PCM_COPY_CODECS,
}
_MOV_VIDEO = {
    "h264", "hevc", "theora", "prores", "mjpeg", "mpeg2video", "mpeg4",
    "dvvideo", "vc1",
}
_MOV_AUDIO = {
    "aac", "alac", "vorbis", "mp3", "mp2", "ac3", "eac3",
    *_PCM_COPY_CODECS,
}
_WMV_VIDEO = {
    "h264", "hevc", "vp8", "vp9", "av1", "theora", "prores", "mjpeg",
    "mpeg2video", "mpeg4", "wmv1", "wmv2", "wmv3", "msmpeg4v2", "msmpeg4",
}
_WMV_AUDIO = {
    # WMA is the native audio for ASF/WMV; leaving it out refused to stream
    # copy a perfectly ordinary .wmv back into .wmv.
    "wmav1", "wmav2", "wmapro", "wmalossless",
    "aac", "vorbis", "flac", "mp3", "mp2", "ac3", "eac3",
    *_PCM_COPY_CODECS,
}
_AVI_AUDIO = {
    # AVI can carry WMA and DTS in addition to the common MPEG/PCM codecs.
    "wmav1", "wmav2", "wmapro", "wmalossless", "dts", "adpcm_swf",
    "aac", "vorbis", "flac", "mp3", "mp2", "ac3", "eac3",
    *_PCM_COPY_CODECS,
}
STREAM_COPY_CODECS = {
    ".mpg": {"audio": {"mp1", "mp2", "mp3", "ac3", "dts", *_PCM_COPY_CODECS}},
    ".mpeg": {"audio": {"mp1", "mp2", "mp3", "ac3", "dts", *_PCM_COPY_CODECS}},
    ".ogv": {"video": {"theora"}, "audio": {"vorbis", "opus"}},
    ".mxf": {
        "video": {"mpeg2video", "dvvideo"},
        "audio": _PCM_COPY_CODECS,
    },
    ".mp4": {"video": _MP4_VIDEO, "audio": _MP4_AUDIO},
    ".m4v": {"video": {"h264", "mpeg4"}, "audio": {"aac", "ac3", "alac"}},
    ".mov": {"video": _MOV_VIDEO, "audio": _MOV_AUDIO},
    ".wmv": {"video": _WMV_VIDEO, "audio": _WMV_AUDIO},
    ".flv": {
        "video": {"h264", "hevc", "vp9", "av1", "flv1", "vp6a", "vp6f"},
        # FLV also carries uncompressed PCM, SWF ADPCM, Speex and
        # Nellymoser; old captures use these instead of AAC or MP3.
        "audio": {"aac", "mp3", "pcm_s16le", "pcm_s16be", "pcm_u8",
                  "pcm_mulaw", "pcm_alaw", "adpcm_swf", "speex",
                  "nellymoser"},
    },
    ".3gp": {
        "video": {"h264", "h263", "mpeg4"},
        "audio": {"aac", "amr_nb", "amr_wb"},
    },
    ".avi": {"audio": _AVI_AUDIO},
}

# Short descriptions are clearer than dumping the full PCM family into an
# error message.
STREAM_COPY_HOLDS = {
    ".mpg": "MPEG audio, AC-3, DTS or PCM sound",
    ".mpeg": "MPEG audio, AC-3, DTS or PCM sound",
    ".ogv": "Theora video and Vorbis or Opus audio",
    ".mxf": "MPEG-2 or DV video and PCM audio",
    ".mp4": "H.264, HEVC, VP9, AV1 or MPEG video and common audio",
    ".m4v": "H.264 or MPEG-4 video and AAC, AC-3 or ALAC audio",
    ".mov": "QuickTime video and common audio, but not Opus",
    ".wmv": "Windows Media video and audio, plus common codecs, but not Opus",
    ".flv": "Flash or modern video and common Flash audio",
    ".3gp": "H.264, H.263 or MPEG-4 video and AAC or AMR audio",
    ".avi": "common video and audio, but not Opus",
}


def stream_copy_codec_error(video: str | None, audio_codecs: set[str],
                            suffix: str) -> str | None:
    """Return why copied source codecs cannot go in a narrow container."""
    suffix = suffix.lower()
    rules = STREAM_COPY_CODECS.get(suffix)
    if rules is None:
        return None
    holds = STREAM_COPY_HOLDS.get(suffix, "")
    allowed_video = rules.get("video")
    if video and allowed_video is not None and video not in allowed_video:
        return (f"stream copy cannot put {video} video in a {suffix} file "
                f"({holds})")
    allowed_audio = rules.get("audio")
    if allowed_audio is not None:
        for codec in sorted(audio_codecs):
            if codec not in allowed_audio:
                return (f"stream copy cannot put {codec} audio in a {suffix} "
                        f"file ({holds})")
    return None


# A bare `.mpg`/`.mpeg` suffix selects FFmpeg's `mpeg` muxer, which writes
# MPEG-1 System streams. AC-3 and DTS are MPEG-2 program-stream features:
# FFmpeg warns when AC-3 is forced into MPEG-1, and an audio-only cut shorter
# than three packs (about 0.33 s) is written so the demuxer cannot reopen it.
# Name the `vob` muxer explicitly so `.mpg` always means an MPEG-2 program
# stream; it also reads short files back and still holds MPEG-1 video/MP2.
MPEG_PS_SUFFIXES = {".mpg", ".mpeg"}


def mpeg_ps_muxer_args(suffix: str) -> list[str]:
    """Return an explicit MPEG-2 program-stream muxer for .mpg/.mpeg."""
    return ["-f", "vob"] if suffix.lower() in MPEG_PS_SUFFIXES else []


CONTAINER_CODECS = {
    ".mp4": {"libx264", "libx265", "libaom-av1", "libsvtav1", "aac", "libmp3lame", "flac", *HARDWARE_CODECS},
    ".m4v": {"libx264", "libx265", "aac", *HARDWARE_CODECS},
    ".mov": {"libx264", "libx265", "prores_ks", "aac", "libmp3lame", "pcm_s16le", "pcm_s24le", *HARDWARE_CODECS},
    ".webm": {"libvpx-vp9", "libaom-av1", "libsvtav1", "libopus", "libvorbis"},
    ".mkv": {"libx264", "libx265", "libaom-av1", "libsvtav1", "libvpx-vp9", "prores_ks", "aac", "libopus", "flac", "libmp3lame", "pcm_s16le", *HARDWARE_CODECS},
    ".avi": {"libx264", "libmp3lame"},
    ".ogg": {"libopus", "libvorbis"},
    ".opus": {"libopus"},
    ".mp3": {"libmp3lame"},
    ".flac": {"flac"},
    ".wav": {"pcm_s16le", "pcm_s24le"},
    ".m4a": {"aac", "libmp3lame"},
    ".aac": {"aac"},
    ".jpg": {"mjpeg"},
    ".jpeg": {"mjpeg"},
    ".png": {"png"},
    ".webp": {"libwebp"},
    ".gif": {"gif"},
}


def validate_container(codec: str, suffix: str) -> str | None:
    allowed = CONTAINER_CODECS.get(suffix.lower())
    if allowed is None:
        return f"unknown output container {suffix!r} (try .mp4, .mkv, .webm, .mov, .mp3, .opus, .gif)"
    if codec not in allowed:
        if suffix.lower() == ".mkv":
            # "try .mkv instead" is circular when the output already is
            # Matroska; name codecs it can actually hold.
            choices = [name for name in (
                "libx264", "libx265", "libvpx-vp9", "prores_ks", "aac",
                "libopus", "flac", "pcm_s16le") if name in allowed]
            return (f"{codec} cannot be stored in a .mkv file "
                    f"(choose {', '.join(choices)})")
        return f"{codec} cannot be stored in a {suffix} file (try .mkv instead)"
    return None


def grouped() -> dict[str, list[Preset]]:
    groups: dict[str, list[Preset]] = {}
    for preset in PRESETS.values():
        groups.setdefault(preset.category, []).append(preset)
    for items in groups.values():
        items.sort(key=lambda p: p.name)
    return groups
