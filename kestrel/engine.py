"""Find, inspect and drive the underlying media engine."""

from __future__ import annotations

import json
import math
import os
import platform
import re
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .util import Palette, engine_candidates, expand_user, human_bitrate, probe_candidates


class KestrelError(Exception):
    """An expected failure that should be shown without a traceback."""

    def __init__(self, message: str, hint: str | None = None, code: int = 2, log: str = ""):
        super().__init__(message)
        self.message = message
        self.hint = hint
        self.code = code
        self.log = log

    def render(self, palette: Palette | None = None) -> str:
        p = palette or Palette(enabled=False)
        text = f"{p.red('kestrel: error:')} {self.message}"
        if self.hint:
            text += f"\n  {p.amber('hint:')} {self.hint}"
        return text


class EngineNotFound(KestrelError):
    def __init__(self):
        super().__init__(
            "no media engine found",
            "install Kestrel with its bundled engine, or set KESTREL_ENGINE=/path/to/kestrel-core",
            code=127,
        )


def ensure_dir(path: Path, label: str = "output folder", create: bool = True) -> None:
    """Create a directory, turning common filesystem errors into clear hints.

    ``create=False`` validates an existing path without touching the
    filesystem; dry runs use it to catch a file where a folder belongs.
    """
    if not create:
        # Walk up to the nearest existing ancestor: a missing folder path is
        # fine for a dry run, but an ancestor that is a file can never become
        # one, so previewing it must fail just like the real run would.
        probe = path
        while probe != probe.parent:
            # A broken symlink reports exists() == False but cannot become a
            # folder: mkdir(parents=True) fails on it. A symlink loop behaves
            # the same way, so treat any non-directory link as a blocker.
            if probe.is_symlink() and not probe.is_dir():
                raise KestrelError(f"{label} is not a folder: {path}",
                                  "remove the file or choose a different path")
            if probe.exists():
                if not probe.is_dir():
                    raise KestrelError(f"{label} is not a folder: {path}",
                                      "remove the file or choose a different path")
                return
            probe = probe.parent
        if probe.exists() and not probe.is_dir():
            raise KestrelError(f"{label} is not a folder: {path}",
                              "remove the file or choose a different path")
        return
    try:
        path.mkdir(parents=True, exist_ok=True)
    except FileExistsError:
        raise KestrelError(f"{label} is not a folder: {path}",
                          "remove the file or choose a different path") from None
    except OSError as exc:
        raise KestrelError(f"cannot create {label} {path}: {exc.strerror or exc}",
                          "choose a writable path") from None
    if not path.is_dir():
        raise KestrelError(f"{label} is not a folder: {path}",
                          "remove the file or choose a different path")


@dataclass
class RunResult:
    ok: bool
    returncode: int
    stderr: str
    seconds: float
    output: Path | None = None


@dataclass
class ProgressUpdate:
    percent: float | None = None
    out_time_us: int = 0
    speed: float | None = None
    fps: float | None = None
    bitrate: str | None = None
    frame: int | None = None
    stage: str = "encoding"


HINTS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"Unknown encoder '([^']+)'"),
     "that encoder is not in this engine build; run `kestrel doctor` to list what is available"),
    (re.compile(r"Unknown decoder '([^']+)'"),
     "this engine cannot decode that format; try re-encoding the source elsewhere first"),
    (re.compile(r"No such file or directory", re.I),
     "check the input path — quote paths that contain spaces"),
    (re.compile(r"Invalid data found when processing input", re.I),
     "the file is empty, corrupt or not really a media file; check the download or source"),
    (re.compile(r"moov atom not found", re.I),
     "the MP4 was not finalised (interrupted download/recording); re-download or repair it"),
    (re.compile(r"height not divisible by 2|width not divisible by 2", re.I),
     "the encoder needs even dimensions; add `--resolution 1080p` or scale to an even size"),
    (re.compile(r"Permission denied", re.I),
     "the output directory is not writable; pick another with `-o`"),
    (re.compile(r"No space left on device", re.I),
     "free some disk space or write to another drive"),
    (re.compile(r"Stream map '([^']+)' matches no streams", re.I),
     "the stream selector does not exist in this file; `kestrel probe` shows what is there"),
    (re.compile(r"Could not find tag for codec (\w+) in stream #\d+", re.I),
     "that codec cannot be stored in the chosen container; try .mkv or .webm"),
    (re.compile(r"Subtitle encoding currently only possible from text to text", re.I),
     "burn the subtitle into the picture instead of converting it (use `--burn-subtitles`)"),
    (re.compile(r"Nothing was written into output file", re.I),
     "no frames reached the output; check --start/--duration, --fps and "
     "the source's frame rate"),
    (re.compile(r"Error writing trailer: Invalid argument", re.I),
     "the requested window produced no frames; choose an earlier --start, "
     "or grab the final frame with `kestrel thumb`"),
    (re.compile(r"Error while opening encoder", re.I),
     "an encoder option is invalid for this codec; try a preset, e.g. `--preset web`"),
    (re.compile(r"Protocol not found", re.I),
     "the input URL scheme is unsupported (this build may lack https/rtmp support)"),
    (re.compile(r"Output file #\d+ does not contain any stream", re.I),
     "nothing was selected for output; remove `-map`/`-vn`/`-an` conflicts"),
    (re.compile(r"No such filter|Filter not found", re.I),
     "this build is missing a filter that the chosen option needs; run `kestrel doctor`"),
    (re.compile(r"Conversion failed", re.I),
     "the engine stopped early; re-run with `--verbose` to see the full log"),
]


def explain_error(stderr: str) -> str | None:
    for pattern, hint in HINTS:
        if pattern.search(stderr):
            return hint
    return None


ERROR_MESSAGES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"Nothing was written into output file", re.I),
     "the encode produced no frames"),
    (re.compile(r"Error writing trailer: Invalid argument", re.I),
     "the GIF encoder received no frames"),
]


def friendly_error_line(stderr: str, fallback: str) -> str:
    """Pick the useful last error line without FFmpeg's component tags.

    FFmpeg prefixes many messages with ``[out#0/mp4 @ 0x...]``. The full log
    is still kept for ``--verbose``; the one-line Kestrel error should read
    as a sentence rather than a heap address.
    """
    lines = [line.strip() for line in stderr.splitlines() if line.strip()]
    last = lines[-1] if lines else fallback
    last = re.sub(r"^(?:\[[^\]]+ @ 0x[0-9a-fA-F]+\]\s*)+", "", last)
    for pattern, message in ERROR_MESSAGES:
        if pattern.search(stderr):
            return message
    return last or fallback


HW_MAP = {
    "libx264": ("h264_nvenc", "h264_qsv", "h264_videotoolbox", "h264_vaapi"),
    "libx265": ("hevc_nvenc", "hevc_qsv", "hevc_videotoolbox", "hevc_vaapi"),
    "libaom-av1": ("av1_nvenc", "av1_qsv"),
    "libsvtav1": ("av1_nvenc", "av1_qsv"),
}

BUNDLED_ENCODERS = {
    "h264": "libx264",
    "h265": "libx265",
    "vp9": "libvpx-vp9",
    "av1": "libaom-av1",
    "aac": "aac",
    "opus": "libopus",
    "mp3": "libmp3lame",
    "flac": "flac",
    "prores": "prores_ks",
}

BUNDLED_FILTERS = {
    "scale": "scale",
    "subtitles": "subtitles",
    "loudnorm": "loudnorm",
    "palettegen": "palettegen",
    "vmaf": "libvmaf",
    "tonemap": "tonemap",
    "zscale": "zscale",
    "drawtext": "drawtext",
}


# Friendly names people use for the encoders Kestrel ships.  FFmpeg only
# accepts the real encoder name, so a near miss should suggest one of these
# instead of only saying that the engine has no such encoder.
ENCODER_ALIASES = {
    "h264": ("libx264",),
    "avc": ("libx264",),
    "x264": ("libx264",),
    "h265": ("libx265",),
    "hevc": ("libx265",),
    "x265": ("libx265",),
    "vp8": ("libvpx",),
    "vp9": ("libvpx-vp9",),
    "av1": ("libsvtav1", "libaom-av1"),
    "prores": ("prores_ks",),
    "prores422": ("prores_ks",),
    "mp3": ("libmp3lame",),
    "opus": ("libopus",),
    "vorbis": ("libvorbis",),
}


class Engine:
    """A thin, well-behaved wrapper around an ffmpeg-compatible binary."""

    def __init__(self, path: Path | None = None, probe: Path | None = None, verbose: bool = False):
        self.path = self._find(path)
        self.probe_path = self._find_probe(probe)
        self.verbose = verbose
        self._version: str | None = None
        self._probe_version: str | None = None
        self._encoders: dict[str, frozenset[str]] | None = None
        self._filters: set[str] | None = None
        self._formats: set[str] | None = None
        self._option_values: set[str] | None = None
        self._active: set[subprocess.Popen] = set()
        self._active_lock = threading.Lock()

    def subprocess_env(self) -> dict[str, str]:
        """Environment for engine processes.

        The shipped engine is statically linked against glibc. Its MPEG-TS
        demuxer parses the SDT service-name table with iconv, and a static
        binary that loads the host's gconv modules can crash on every TS with
        an SDT. Pointing GCONV_PATH at an impossible directory makes iconv
        fail cleanly and fall back to raw bytes; Kestrel ignores broadcaster
        service names anyway, so nothing user-visible is lost.
        """
        env = dict(os.environ)
        env["GCONV_PATH"] = os.path.join(os.devnull, "gconv")
        return env

    def _register_process(self, proc: subprocess.Popen) -> None:
        with self._active_lock:
            self._active = {item for item in self._active if item.poll() is None}
            self._active.add(proc)

    def _forget_process(self, proc: subprocess.Popen) -> None:
        """Drop a finished process and its pipe so long Studio sessions do not leak."""
        with self._active_lock:
            self._active.discard(proc)
        if proc.stdout is not None:
            try:
                proc.stdout.close()
            except OSError:
                pass

    def cancel(self) -> int:
        """Stop every engine process this instance is still running.

        Batch workers run in threads and do not receive Ctrl-C themselves, so
        the main thread calls this to unblock them instead of waiting for the
        active encodes to finish.
        """
        with self._active_lock:
            procs = [item for item in self._active if item.poll() is None]
        for proc in procs:
            try:
                proc.kill()
            except OSError:
                pass
        return len(procs)

    @staticmethod
    def _find(explicit: Path | None) -> Path:
        requested = str(explicit) if explicit else os.environ.get("KESTREL_ENGINE")
        if requested:
            candidate = expand_user(requested)
            if not candidate.exists():
                raise KestrelError(f"engine not found: {candidate}",
                                  "check --engine or unset KESTREL_ENGINE to use the bundled build",
                                  code=127)
            if not candidate.is_file() or not os.access(candidate, os.X_OK):
                raise KestrelError(f"engine is not executable: {candidate}",
                                  "fix its permissions or choose another binary",
                                  code=127)
        for candidate in engine_candidates(str(explicit) if explicit else None):
            if candidate.exists() and os.access(candidate, os.X_OK):
                return candidate
        raise EngineNotFound()

    def _find_probe(self, explicit: Path | None) -> Path:
        requested = str(explicit) if explicit else os.environ.get("KESTREL_PROBE")
        if requested:
            candidate = expand_user(requested)
            if not candidate.exists():
                raise KestrelError(f"probe not found: {candidate}",
                                  "check --probe or unset KESTREL_PROBE to use the bundled probe")
            if not candidate.is_file() or not os.access(candidate, os.X_OK):
                raise KestrelError(f"probe is not executable: {candidate}",
                                  "fix its permissions or choose another binary")
        for candidate in probe_candidates(self.path, str(explicit) if explicit else None):
            if candidate.exists() and os.access(candidate, os.X_OK):
                return candidate
        return self.path

    # ---------------------------------------------------------------- identity
    def version(self) -> str:
        if self._version is None:
            try:
                proc = subprocess.run([str(self.path), "-version"], capture_output=True,
                                      text=True, errors="replace", timeout=20,
                                      env=self.subprocess_env())
                first = ((proc.stdout or proc.stderr).splitlines()
                         if proc.returncode == 0 else [])
                self._version = first[0].strip() if first and first[0].strip() else "unknown engine"
            except (OSError, subprocess.SubprocessError):
                self._version = "unknown engine"
        return self._version

    def probe_version(self) -> str:
        """Report the probe's banner, or mark it unusable.

        Some commands can work with only an engine, but the toolkit as a whole
        depends on the probe to inspect media before planning work.  A probe
        that cannot even print a version would fail every input it is given.
        """
        if self._probe_version is None:
            try:
                proc = subprocess.run([str(self.probe_path), "-version"],
                                      capture_output=True, text=True,
                                      errors="replace", timeout=20,
                                      env=self.subprocess_env())
                first = ((proc.stdout or proc.stderr).splitlines()
                         if proc.returncode == 0 else [])
                self._probe_version = (first[0].strip()
                                       if first and first[0].strip() else "unknown probe")
            except (OSError, subprocess.SubprocessError):
                self._probe_version = "unknown probe"
        return self._probe_version

    def probe_usable(self) -> bool:
        return self.probe_version() != "unknown probe"

    def is_branded(self) -> bool:
        return "kestrel" in self.version().lower()

    def encoder_kinds(self) -> dict[str, frozenset[str]]:
        """Map each encoder name to the stream kinds it can produce.

        A video encoder is not legal for ``-c:a`` and vice versa.  FFmpeg's
        own error for that mistake is confusing, so Kestrel checks the kind
        from its ``-encoders`` table before building a command.
        """
        if self._encoders is None:
            kinds: dict[str, set[str]] = {}
            try:
                proc = subprocess.run([str(self.path), "-hide_banner", "-encoders"],
                                      capture_output=True, text=True,
                                      errors="replace", timeout=30,
                                      env=self.subprocess_env())
                for line in proc.stdout.splitlines():
                    match = re.match(r"^\s*([VAS])[.A-Z]{5}\s+(\S+)", line)
                    if match:
                        kind, name = match.groups()
                        kinds.setdefault(name, set()).add(kind)
            except (OSError, subprocess.SubprocessError):
                pass
            self._encoders = {name: frozenset(found)
                              for name, found in kinds.items()}
        return self._encoders

    def encoder_names(self) -> set[str]:
        return set(self.encoder_kinds())

    def encoder_types(self, name: str) -> frozenset[str]:
        return self.encoder_kinds().get(name, frozenset())

    def encoder_suggestion(self, name: str, kind: str | None = None) -> str | None:
        """Return a close available encoder name for a misspelling or alias."""
        available = [encoder for encoder, kinds in self.encoder_kinds().items()
                     if kind is None or kind in kinds]
        lowered = name.strip().lower()
        for candidate in available:
            if candidate.lower() == lowered:
                return candidate
        for candidate in ENCODER_ALIASES.get(lowered, ()):
            if candidate in available:
                return candidate

        def normalise(value: str) -> str:
            value = value.strip().lower()
            if value.startswith("lib"):
                value = value[3:]
            return re.sub(r"[^a-z0-9]", "", value)

        wanted = normalise(name)
        if not wanted:
            return None
        matches = [candidate for candidate in available
                   if normalise(candidate) == wanted]
        if len(matches) == 1:
            return matches[0]
        return None

    def filter_names(self) -> set[str]:
        if self._filters is None:
            names: set[str] = set()
            try:
                proc = subprocess.run([str(self.path), "-hide_banner", "-filters"],
                                      capture_output=True, text=True,
                                      errors="replace", timeout=30,
                                      env=self.subprocess_env())
                for line in proc.stdout.splitlines():
                    match = re.match(r"^\s*[TSC.]{3}\s+(\S+)", line)
                    if match:
                        names.add(match.group(1))
            except (OSError, subprocess.SubprocessError):
                pass
            self._filters = names
        return self._filters

    def format_names(self) -> set[str]:
        if self._formats is None:
            names: set[str] = set()
            try:
                proc = subprocess.run([str(self.path), "-hide_banner", "-formats"],
                                      capture_output=True, text=True,
                                      errors="replace", timeout=30,
                                      env=self.subprocess_env())
                for line in proc.stdout.splitlines():
                    match = re.match(r"^\s*[D ]{2}[E ]{1}\s+(\S+)", line)
                    if match:
                        names.update(match.group(1).split(","))
            except (OSError, subprocess.SubprocessError):
                pass
            self._formats = names
        return self._formats

    def option_value_names(self) -> set[str]:
        """Options that consume the next argument, learned from `-h full`.

        `kestrel explain` parses arbitrary ffmpeg commands, including muxer
        options it does not model. The engine's own help marks a value with
        `<...>`; without this list an option such as
        `-avoid_negative_ts make_zero` makes `make_zero` look like an output
        filename. Names that also appear as bare flags are dropped: `-y` is
        both a global overwrite switch and a codec AVOption.
        """
        if self._option_values is None:
            valued: set[str] = set()
            bare: set[str] = set()
            try:
                proc = subprocess.run(
                    [str(self.path), "-hide_banner", "-h", "full"],
                    capture_output=True, text=True, errors="replace",
                    timeout=30, env=self.subprocess_env())
                for line in proc.stdout.splitlines():
                    match = re.match(
                        r"^\s*(-[A-Za-z0-9_.]+)(?:\[[^]]*\])?\s+<[^>]+>",
                        line)
                    if match:
                        valued.add(match.group(1))
                        continue
                    match = re.match(
                        r"^\s*(-[A-Za-z0-9_.]+)(?:\[[^]]*\])?\s{2,}\S",
                        line)
                    if match:
                        bare.add(match.group(1))
            except (OSError, subprocess.SubprocessError):
                pass
            self._option_values = valued - bare
        return self._option_values

    def has_encoder(self, name: str) -> bool:
        return name in self.encoder_names()

    def has_filter(self, name: str) -> bool:
        return name in self.filter_names()

    def hardware_encoder(self, codec: str, backend: str = "auto") -> str | None:
        """Return a usable hardware encoder for a software codec, if any."""
        choices = HW_MAP.get(codec, ())
        if backend not in ("auto", "none", ""):
            choices = tuple(name for name in choices if backend in name)
        if backend == "none":
            return None
        for name in choices:
            if name in self.encoder_names():
                return name
        return None

    def hardware_summary(self) -> dict[str, str]:
        found: dict[str, str] = {}
        for software, choices in HW_MAP.items():
            for name in choices:
                if name in self.encoder_names():
                    found[software] = name
                    break
        return found

    # ------------------------------------------------------------------ probing
    def probe_json(self, path: Path | str) -> dict:
        text = str(path)
        name = Path(text).name or text
        cmd = [
            str(self.probe_path), "-v", "error", "-print_format", "json",
            "-show_format", "-show_streams", "-show_chapters", str(path),
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, timeout=120,
                                  env=self.subprocess_env())
        except (OSError, subprocess.SubprocessError) as exc:
            raise KestrelError(f"could not run the probe: {exc}",
                              "set KESTREL_PROBE to a working ffprobe-compatible binary") from exc
        # FFprobe echoes the file name in diagnostics. A local name may hold
        # bytes that are not valid UTF-8, so decode leniently instead of
        # turning a useful media error into a codec complaint.
        stdout = proc.stdout.decode("utf-8", "replace")
        stderr = proc.stderr.decode("utf-8", "replace")
        if proc.returncode != 0 or not stdout.strip():
            detail = friendly_error_line(stderr, "unknown error")
            hint = explain_error(stderr)
            if re.search(r"Permission denied", stderr, re.I):
                # Probing only reads: unlike an encode failure, the problem
                # cannot be the output folder.
                hint = ("check that the file is readable; fix its permissions "
                        "or copy it somewhere readable")
            elif re.search(r"Server returned [45]\d\d", stderr):
                # The engine streams URLs itself; only a remote fetch reports
                # an HTTP status, so a local-file hint would mislead.
                hint = ("check the URL is correct and that the server allows "
                        "this client to fetch it")
            raise KestrelError(f"cannot read {name}: {detail}",
                              hint or "check the file is complete and supported")
        try:
            return json.loads(stdout)
        except (json.JSONDecodeError, ValueError, RecursionError) as exc:
            raise KestrelError("the probe returned malformed metadata", str(exc)) from exc

    def last_audio_end(self, path: Path | str,
                       seek_back: float = 1.0) -> float | None:
        """Return the absolute end timestamp of the last decoded audio frame.

        MPEG-TS/PS duration metadata is anchored to PCRs and can stop before
        the final audio packets, making an audio-only capture look a few
        frames shorter than the sound it contains. Decoding only the final
        second keeps that correction cheap even for long recordings, and
        avoids relying on the probe's container-seek path.
        """
        text = str(path)
        cmd = [
            str(self.path), "-hide_banner", "-nostdin", "-loglevel", "info",
            "-sseof", f"-{max(0.1, seek_back):g}", "-copyts",
            "-i", text, "-map", "0:a", "-af", "ashowinfo",
            "-f", "null", "-",
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, timeout=120,
                                  env=self.subprocess_env())
        except (OSError, subprocess.SubprocessError):
            return None
        if proc.returncode != 0:
            return None
        stderr = proc.stderr.decode("utf-8", "replace")
        end: float | None = None
        for line in stderr.splitlines():
            match = re.search(
                r"pts_time:([0-9.]+).*?rate:(\d+) nb_samples:(\d+)", line)
            if match is None:
                continue
            try:
                presented = float(match.group(1))
                rate = int(match.group(2))
                samples = int(match.group(3))
            except ValueError:
                continue
            if rate <= 0 or not math.isfinite(presented):
                continue
            finish = presented + samples / rate
            if end is None or finish > end:
                end = finish
        return end

    def timeline_start(self, path: Path | str) -> float:
        """Return a container's first presentation time in seconds.

        Packet timestamps from ffprobe are absolute, while ``-ss`` is
        interpreted relative to the container's origin. Matroska commonly
        starts audio slightly before zero for encoder priming; ignoring that
        offset makes a seek land a keyframe early and duplicates frames.
        """
        text = str(path)
        name = Path(text).name or text
        cmd = [
            str(self.probe_path), "-v", "error",
            "-show_entries", "format=start_time",
            "-of", "default=nw=1:nk=1", text,
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, timeout=120,
                                  env=self.subprocess_env())
        except (OSError, subprocess.SubprocessError) as exc:
            raise KestrelError(
                f"could not read the timeline origin of {name}: {exc}",
                "set KESTREL_PROBE to a working ffprobe-compatible binary") from exc
        stdout = proc.stdout.decode("utf-8", "replace")
        stderr = proc.stderr.decode("utf-8", "replace")
        if proc.returncode != 0:
            detail = friendly_error_line(stderr, "unknown error")
            raise KestrelError(
                f"cannot read the timeline origin of {name}: {detail}",
                explain_error(stderr)
                or "check the file is complete and supported") from None
        raw = stdout.strip().splitlines()[-1].strip() if stdout.strip() else ""
        try:
            value = float(raw)
        except (TypeError, ValueError):
            return 0.0
        return value if math.isfinite(value) else 0.0

    def video_keyframe_marks(self, path: Path | str,
                             origin: float = 0.0) -> list[tuple[float, float]]:
        """Return each video keyframe's presentation and decode times.

        Stream-copy cuts can only begin at keyframes. Knowing where they are
        lets `split` produce contiguous, non-overlapping parts instead of
        quietly duplicating the frames before each cut. Times are normalized
        to the container's origin so they can be compared with ``-ss`` values.

        The decode time matters for codecs with B-frame reordering: a seek
        aimed at the presentation time can skip the keyframe because its
        decode timestamp is earlier, so callers use the pair to refuse a
        copy that would start its sound before the picture.
        """
        text = str(path)
        name = Path(text).name or text
        cmd = [
            str(self.probe_path), "-v", "error", "-select_streams", "v:0",
            "-show_entries", "packet=pts_time,dts_time,flags", "-of",
            "csv=p=0", text,
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, timeout=120,
                                  env=self.subprocess_env())
        except (OSError, subprocess.SubprocessError) as exc:
            raise KestrelError(
                f"could not read keyframes from {name}: {exc}",
                "set KESTREL_PROBE to a working ffprobe-compatible binary") from exc
        stdout = proc.stdout.decode("utf-8", "replace")
        stderr = proc.stderr.decode("utf-8", "replace")
        if proc.returncode != 0:
            detail = friendly_error_line(stderr, "unknown error")
            raise KestrelError(
                f"cannot read keyframes from {name}: {detail}",
                explain_error(stderr)
                or "check the file is complete and supported") from None
        marks: list[tuple[float, float]] = []
        for line in stdout.splitlines():
            fields = line.strip().split(",")
            if len(fields) < 3 or "K" not in fields[2]:
                continue
            try:
                presented = float(fields[0]) - origin
            except ValueError:
                continue
            try:
                decoded = float(fields[1]) - origin
            except ValueError:
                # A container without decode timestamps cannot show
                # reordering; treating the keyframe as in order keeps it
                # usable instead of dropping every boundary.
                decoded = presented
            if (math.isfinite(presented) and math.isfinite(decoded)
                    and presented >= -1e-6):
                marks.append((max(0.0, presented), decoded))
        marks.sort()
        return marks

    def video_keyframes(self, path: Path | str,
                        origin: float = 0.0) -> list[float]:
        """Return video keyframe presentation times, sorted."""
        return [presented for presented, _ in
                self.video_keyframe_marks(path, origin=origin)]

    def subtitle_cues(self, path: Path | str,
                      origin: float = 0.0) -> list[tuple[float, float]]:
        """Return subtitle packet intervals as ``(start, end)`` seconds.

        Stream-copy splits carry subtitle packets whole. A cue that crosses a
        part boundary therefore extends that part beyond its video and makes
        concatenated parts overlap; knowing the cue windows lets `split` move
        the boundary instead of producing a broken join.
        """
        text = str(path)
        name = Path(text).name or text
        cmd = [
            str(self.probe_path), "-v", "error", "-select_streams", "s",
            "-show_entries", "packet=pts_time,duration_time",
            "-of", "csv=p=0", text,
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, timeout=120,
                                  env=self.subprocess_env())
        except (OSError, subprocess.SubprocessError) as exc:
            raise KestrelError(
                f"could not read subtitle timing from {name}: {exc}",
                "set KESTREL_PROBE to a working ffprobe-compatible binary") from exc
        stdout = proc.stdout.decode("utf-8", "replace")
        stderr = proc.stderr.decode("utf-8", "replace")
        if proc.returncode != 0:
            detail = friendly_error_line(stderr, "unknown error")
            raise KestrelError(
                f"cannot read subtitle timing from {name}: {detail}",
                explain_error(stderr)
                or "check the file is complete and supported") from None
        cues: list[tuple[float, float]] = []
        for line in stdout.splitlines():
            fields = line.strip().split(",")
            if len(fields) < 2:
                continue
            try:
                raw_start = float(fields[0])
                duration = float(fields[1])
            except ValueError:
                continue
            if (not math.isfinite(raw_start) or not math.isfinite(duration)
                    or duration <= 0):
                continue
            raw_end = raw_start + duration
            if not math.isfinite(raw_end) or raw_end <= origin + 1e-6:
                continue
            start = max(0.0, raw_start - origin)
            end = raw_end - origin
            if end > start:
                cues.append((start, end))
        cues.sort()
        return cues

    # ------------------------------------------------------------------- running
    def build_command(self, args: list[str], progress: bool = True) -> list[str]:
        base = [str(self.path), "-hide_banner", "-nostdin", "-y"]
        if not self.verbose:
            base += ["-loglevel", "error"]
        if progress:
            base += ["-progress", "pipe:1", "-nostats"]
        return base + args

    def run(
        self,
        args: list[str],
        total_us: int | None = None,
        on_progress: Callable[[ProgressUpdate], None] | None = None,
        stage: str = "encoding",
        progress: bool = True,
        timeout: float | None = None,
    ) -> RunResult:
        """Run the engine, streaming structured progress and surfacing helpful errors."""
        command = self.build_command(args, progress=progress)
        started = time.monotonic()
        try:
            errfile = tempfile.TemporaryFile(mode="w+b")
        except OSError as exc:
            raise KestrelError(
                f"cannot create a temporary file for the engine: {exc.strerror or exc}",
                "check the temporary folder and free space (TMPDIR)",
            ) from None
        with errfile:
            try:
                proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=errfile,
                                        text=True, errors="replace", bufsize=1,
                                        env=self.subprocess_env())
            except OSError as exc:
                raise KestrelError(f"could not start the engine: {exc}", "check KESTREL_ENGINE") from exc

            self._register_process(proc)
            update = ProgressUpdate(stage=stage)
            assert proc.stdout is not None
            try:
                for line in proc.stdout:
                    line = line.strip()
                    if "=" not in line:
                        continue
                    key, _, value = line.partition("=")
                    if key in ("out_time_us", "out_time_ms"):  # some builds mislabel microseconds
                        try:
                            update.out_time_us = int(value)
                        except ValueError:
                            continue
                    elif key == "speed":
                        match = re.match(r"([\d.]+)x", value)
                        if match:
                            update.speed = float(match.group(1))
                    elif key == "fps":
                        try:
                            update.fps = float(value)
                        except ValueError:
                            pass
                    elif key == "bitrate":
                        update.bitrate = value
                    elif key == "frame":
                        try:
                            update.frame = int(value)
                        except ValueError:
                            pass
                    elif key == "progress":
                        if total_us and total_us > 0:
                            update.percent = max(0.0, min(100.0, update.out_time_us / total_us * 100.0))
                        if on_progress:
                            on_progress(update)
                        if value == "end":
                            update.percent = 100.0 if total_us else update.percent
                proc.wait(timeout=timeout)
            except KeyboardInterrupt:
                proc.kill()
                proc.wait()
                raise
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                raise KestrelError("the engine timed out", f"increase the timeout or try a smaller input")
            except BaseException:
                proc.kill()
                proc.wait()
                raise
            finally:
                self._forget_process(proc)
            elapsed = time.monotonic() - started
            errfile.seek(0)
            stderr = errfile.read().decode("utf-8", "replace").strip()
            if proc.returncode != 0:
                last = friendly_error_line(
                    stderr, f"engine exited with {proc.returncode}")
                raise KestrelError(last, explain_error(stderr), log=stderr)
            return RunResult(True, proc.returncode, stderr, elapsed)

    def run_simple(self, args: list[str], timeout: float = 120) -> str:
        proc = subprocess.run([str(self.path), "-hide_banner", *args],
                              capture_output=True, text=True,
                              errors="replace", timeout=timeout,
                              env=self.subprocess_env())
        if proc.returncode != 0:
            stderr = proc.stderr.strip()
            raise KestrelError(friendly_error_line(stderr, "engine failed"),
                              explain_error(stderr), log=stderr)
        return proc.stdout

    # ------------------------------------------------------------------ doctor
    def capabilities(self) -> dict:
        encoders = self.encoder_names()
        filters = self.filter_names()
        version = self.version()
        probe_version = self.probe_version()
        probe_usable = probe_version != "unknown probe"
        return {
            "engine": str(self.path),
            "probe": str(self.probe_path),
            "version": version,
            "probe_version": probe_version,
            "probe_usable": probe_usable,
            "usable": bool(encoders) and version != "unknown engine" and probe_usable,
            "branded": self.is_branded(),
            "python": platform.python_version(),
            "platform": platform.platform(),
            "encoders": {label: codec in encoders for label, codec in BUNDLED_ENCODERS.items()},
            "filters": {label: name in filters for label, name in BUNDLED_FILTERS.items()},
            "hardware": self.hardware_summary(),
        }

    def doctor(self) -> dict:
        return self.capabilities()

    def describe(self, info: dict) -> str:
        p = Palette()
        lines = []
        lines.append(f"{p.amber('engine')}   {info['engine']}")
        lines.append(f"{p.amber('probe')}    {info['probe']}")
        lines.append(f"{p.amber('version')}  {info['version']}")
        if "probe_version" in info:
            if info.get("probe_usable"):
                lines.append(f"  {p.green('✓')} {info['probe_version']}")
            else:
                lines.append(f"  {p.yellow('·')} probe did not report a version")
        if info.get("branded"):
            lines.append(f"  {p.green('✓')} Kestrel branding active")
        else:
            lines.append(f"  {p.yellow('·')} upstream-compatible engine (set KESTREL_ENGINE to use the bundled build)")
        lines.append("")
        lines.append(p.bold("Encoders"))
        for name, ok in info["encoders"].items():
            lines.append(f"  {p.green('✓') if ok else p.dim('·')} {name:7} {'available' if ok else 'missing'}")
        lines.append("")
        lines.append(p.bold("Filters"))
        for name, ok in info["filters"].items():
            lines.append(f"  {p.green('✓') if ok else p.dim('·')} {name:11} {'available' if ok else 'missing'}")
        if info.get("hardware"):
            lines.append("")
            lines.append(p.bold("Hardware acceleration"))
            for software, hw in info["hardware"].items():
                lines.append(f"  {p.green('✓')} {software} -> {hw}")
        return "\n".join(lines)
