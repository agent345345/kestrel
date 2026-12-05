"""Subtitle stream planning shared by trim, split, concat and convert.

Stream copy can keep subtitle packets untouched, but a destination container
does not always store the source codec.  Text subtitles can be repackaged into
another text codec; bitmap subtitles need OCR, so they are refused.  A windowed
copy cannot repackage at all because FFmpeg's subtitle re-encoder reads past the
requested end and emits later cues.
"""

from __future__ import annotations

from .engine import KestrelError

TEXT_SUBTITLE_CODECS = {
    "subrip", "srt", "ass", "ssa", "webvtt", "mov_text", "text",
    "microdvd", "sami", "realtext", "jacosub", "mpl2", "pjs", "stl",
    "subviewer", "subviewer1", "vplayer",
}

# The `subtitles` filter renders through libass, which accepts the ASS/SSA,
# SubRip, WebVTT and MP4 timed-text forms but not every text codec FFmpeg can
# decode. Burning one it cannot open fails with "Error initializing filters";
# callers refuse those codecs before encoding instead.
BURNABLE_SUBTITLE_CODECS = {"subrip", "ass", "ssa", "webvtt", "mov_text"}

# Picture subtitles need OCR before a text renderer can draw them.
BITMAP_SUBTITLE_CODECS = {
    "hdmv_pgs_subtitle", "dvd_subtitle", "dvb_subtitle", "xsub",
}

# suffix -> (text codec to transcode into, codecs the container stores as-is)
SUBTITLE_TARGETS: dict[str, tuple[str | None, set[str]]] = {
    ".mp4": ("mov_text", {"mov_text"}),
    ".m4v": ("mov_text", {"mov_text"}),
    ".mov": ("mov_text", {"mov_text"}),
    ".3gp": ("mov_text", {"mov_text"}),
    ".mkv": ("srt", {"subrip", "ass", "ssa", "webvtt",
                     "hdmv_pgs_subtitle", "dvd_subtitle", "dvb_subtitle"}),
    ".mka": ("srt", {"subrip", "ass", "ssa", "webvtt",
                     "hdmv_pgs_subtitle", "dvd_subtitle", "dvb_subtitle"}),
    ".webm": ("webvtt", {"webvtt"}),
    ".ts": (None, {"dvb_subtitle", "hdmv_pgs_subtitle"}),
    ".m2ts": (None, {"dvb_subtitle", "hdmv_pgs_subtitle"}),
    ".mts": (None, {"dvb_subtitle", "hdmv_pgs_subtitle"}),
    ".avi": (None, {"xsub"}),
    ".mpg": (None, {"dvd_subtitle"}),
    ".mpeg": (None, {"dvd_subtitle"}),
}


def subtitle_hint(codec: str | None = None) -> str:
    if codec == "xsub":
        return ("choose an .avi output to copy XSUB subtitles, or burn them in "
                "with `kestrel convert --burn-subtitles`")
    return ("choose a .mkv output to copy the subtitles, or burn them in with "
            "`kestrel convert --burn-subtitles`")


def subtitle_homes(codec: str) -> str:
    """Name the output containers that store a subtitle codec without conversion."""
    homes = [suffix for suffix, (_, native) in SUBTITLE_TARGETS.items()
             if codec in native]
    if not homes:
        return ""
    if len(homes) == 1:
        return homes[0]
    return ", ".join(homes[:-1]) + " or " + homes[-1]


def subtitle_copy_args(info: dict, suffix: str,
                       windowed: bool = False) -> list[str]:
    """Plan subtitle streams for a remux into a different container.

    Text subtitles are repackaged into a text codec the destination can store
    (mov_text for MP4, SubRip for Matroska, WebVTT for WebM). Bitmap subtitles
    cannot be converted to text without OCR, so an incompatible destination is
    refused with a hint instead of failing inside the muxer.

    A windowed stream copy cannot safely repackage subtitles: FFmpeg's subtitle
    re-encoder reads past the requested end and emits later events, which would
    stretch the cut.  Such a cut is refused unless the output container already
    stores the source codec, so a full-file remux remains available for
    conversion.
    """
    tracks = info.get("subtitle_tracks") or []
    if not isinstance(tracks, list) or not tracks:
        return []
    suffix = suffix.lower()
    name = str(info.get("name") or "the input")
    config = SUBTITLE_TARGETS.get(suffix)
    if config is None:
        count = len(tracks)
        first_codec = str((tracks[0] or {}).get("codec") or "?")
        raise KestrelError(
            f"{name} has {count} subtitle track{'s' if count != 1 else ''}, "
            f"which {suffix or 'the chosen output'} cannot store",
            subtitle_hint(first_codec))
    target, native = config
    args: list[str] = []
    for index, track in enumerate(tracks):
        codec = str((track or {}).get("codec") or "?")
        if codec in native:
            continue
        if target and codec in TEXT_SUBTITLE_CODECS:
            if windowed:
                homes = subtitle_homes(codec)
                raise KestrelError(
                    f"{name} has {codec} subtitles, and a windowed stream "
                    f"copy cannot retime them for {suffix}",
                    f"choose an output that stores {codec} ({homes}), or "
                    "burn the subtitles in with `kestrel convert "
                    "--burn-subtitles`")
            args += [f"-c:s:{index}", target]
            continue
        if codec == "?":
            raise KestrelError(
                f"{name} has a subtitle track whose codec cannot be read",
                "run `kestrel probe` on the file, or choose a .mkv output")
        kind = "text" if codec in TEXT_SUBTITLE_CODECS else "bitmap"
        raise KestrelError(
            f"{name} has {kind} subtitles ({codec}), which {suffix} cannot "
            "store" + ("" if target else " or convert to text"),
            subtitle_hint(codec))
    return args
