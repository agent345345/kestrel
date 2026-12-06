"""Kestrel Studio — a local, zero-dependency web interface for the engine.

Everything stays on this machine: the server binds to localhost, uploads land
in the chosen output folder, and no third-party assets are loaded.
"""

from __future__ import annotations

import ipaddress
import json
import mimetypes
import os
import re
import shutil
import socket
import stat
import threading
import time
import urllib.parse
import uuid
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field, replace
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import BRAND, __version__
from .commands import output_suffix
from .convert import ConvertOptions, _execute, _tonemap_filter, build_plan, resolve_auto
from .engine import Engine, KestrelError, ensure_dir
from .presets import PRESETS
from .probe import summarize
from .util import Palette, expand_user, human_bytes, human_duration, safe_resolve

WEB_DIR = Path(__file__).resolve().parent / "web"
MAX_UPLOAD = 8 * 1024**3  # 8 GiB safety cap


def is_loopback_host(value: str | None) -> bool:
    """True for a loopback address or a reserved localhost name.

    Binding ``127.0.0.2`` or an IPv6 alias such as ``0:0:0:0:0:0:0:1``
    still keeps the server local-only, so the Host check must stay on.
    Only numeric addresses and RFC 6761 ``localhost`` names count: a
    regular host name is not resolved here, because the Host header is
    untrusted and a DNS lookup could block the request thread.
    """
    host = (value or "").strip().rstrip(".").lower()
    if not host:
        return False
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def studio_url(host: str, port: int) -> str:
    """Build a browsable URL, bracketing bare IPv6 addresses."""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"http://{host}:{port}/"


def header_hostname(value: str | None) -> str:
    """Extract the host from a Host header, handling IPv6 brackets and ports.

    The value is untrusted. An unclosed bracket, trailing junk after the
    bracket or a non-numeric port returns an empty host, which never matches
    the loopback allowlist. Slicing at the first ``]`` used to accept values
    such as ``[::1]evil`` as the loopback address.
    """
    host = (value or "").strip().lower()
    if host.startswith("["):
        end = host.find("]")
        if end < 0:
            return ""
        remainder = host[end + 1:]
        if remainder.startswith(":"):
            if not _ascii_digits(remainder[1:]):
                return ""
        elif remainder:
            return ""
        return host[1:end]
    if ":" in host:
        name, _, port = host.partition(":")
        if ":" in port or not _ascii_digits(port):
            return ""
        return name
    return host


def request_guard(headers, loopback_only: bool,
                  allowed_hosts: frozenset[str] | set[str] = frozenset()) -> str | None:
    """Refuse cross-origin writes and, on loopback binds, DNS-rebinding hosts.

    A local studio has no login.  Browsers will happily let any visited page
    POST to 127.0.0.1, so same-origin and Host checks are the lock on the door.
    ``allowed_hosts`` covers the configured bind name when it is a localhost
    alias (for example ``ip6-localhost``) that is not an IP literal.
    """
    host = (headers.get("Host") or "").strip().lower()
    if loopback_only:
        name = header_hostname(host)
        if not (is_loopback_host(name) or name in allowed_hosts):
            return "unexpected Host header; open Studio through the printed local URL"
    if (headers.get("Sec-Fetch-Site") or "").lower() == "cross-site":
        return "cross-origin requests are not allowed"
    origin = headers.get("Origin")
    if origin:
        try:
            parsed = urllib.parse.urlparse(origin)
        except ValueError:
            # Origin is an untrusted header; a malformed IPv6 literal must
            # be a clean refusal, not an uncaught urlparse error.
            return "invalid Origin header"
        if parsed.scheme not in ("http", "https") or parsed.netloc.lower() != host:
            return "cross-origin requests are not allowed"
    return None


def _ascii_digits(text: str) -> bool:
    """True for a non-empty run of ASCII digits.

    ``str.isdigit`` also accepts non-ASCII numerals, whose code points are
    not offset from ``"0"`` and would silently corrupt a byte offset.
    """
    return bool(text) and all("0" <= char <= "9" for char in text)


def _bounded_uint(text: str, cap: int) -> int:
    """Parse ASCII digits, stopping once the value is known to exceed ``cap``.

    HTTP headers are untrusted and Python refuses to convert integers longer
    than a few thousand digits. A range offset never needs more precision than
    the file size, so cap the work instead of letting ``int()`` raise.
    """
    value = 0
    for char in text:
        value = value * 10 + (ord(char) - 48)
        if value > cap:
            return cap + 1
    return value


def parse_byte_range(header: str | None, size: int) -> tuple[int, int, int] | None:
    """Parse one HTTP byte range into an inclusive ``(start, end, status)``.

    Returns ``None`` when the header should be ignored and the whole file
    served: no header, another unit, multiple ranges, or malformed syntax.
    A syntactically valid but unsatisfiable range returns status 416.
    """
    if not header:
        return None
    unit, sep, spec = header.partition("=")
    if not sep or unit.strip().lower() != "bytes":
        return None
    spec = spec.strip()
    if "," in spec:
        return None  # multipart ranges are not worth supporting here
    begin, dash, finish = spec.partition("-")
    if not dash:
        return None
    begin, finish = begin.strip(), finish.strip()
    cap = max(size, 0)
    if begin == "":
        if not _ascii_digits(finish):
            return None
        suffix = _bounded_uint(finish, cap)
        if suffix <= 0 or size <= 0:
            return (0, -1, 416)
        return (max(size - suffix, 0), size - 1, 206)
    if not _ascii_digits(begin):
        return None
    start = _bounded_uint(begin, cap)
    if finish == "":
        end = size - 1
    elif _ascii_digits(finish):
        end = _bounded_uint(finish, cap)
    else:
        return None
    if size <= 0 or start >= size:
        return (0, -1, 416)
    end = min(end, size - 1)
    if end < start:
        return (0, -1, 416)
    return (start, end, 206)


def _refuse_nul(value: str, where: str) -> None:
    """A NUL is not a path byte; refuse it before a stat or open raises."""
    if "\x00" in value:
        raise KestrelError(f"{where} contains a NUL character",
                          "remove the NUL byte and try again")


def requested_paths(payload: dict) -> list[Path]:
    """Validate the paths array from a Studio job request."""
    raw = payload.get("paths")
    if raw is None:
        raw = []
    if not isinstance(raw, list):
        raise KestrelError("paths must be a list of file paths",
                          'send {"paths": ["clip.mp4"]}')
    paths: list[Path] = []
    for value in raw:
        if not isinstance(value, str) or not value.strip():
            raise KestrelError("each path must be a non-empty string",
                              'send {"paths": ["clip.mp4"]}')
        _refuse_nul(value, "path")
        path = expand_user(value)
        if not path.exists():
            raise KestrelError(f"no such file: {path}", "upload it first or pick another path")
        if not path.is_file():
            raise KestrelError(f"not a file: {path}",
                              "choose a regular media file, not a folder or device")
        paths.append(path)
    if not paths:
        raise KestrelError("choose at least one file",
                          "add a file path before starting a job")
    return paths


def requested_probe_path(payload: dict) -> Path:
    """Validate the single path sent to /api/probe."""
    value = payload.get("path")
    if not isinstance(value, str) or not value.strip():
        raise KestrelError("path must be a file path",
                          'send {"path": "clip.mp4"}')
    _refuse_nul(value, "path")
    return expand_user(value)


def requested_job(payload: dict) -> tuple[str, str, dict]:
    """Validate preset, quality and conversion options for a Studio job."""
    preset = payload.get("preset", "web")
    if not isinstance(preset, str) or preset not in PRESETS:
        raise KestrelError(
            f"unknown preset: {preset}",
            "choose from " + ", ".join(sorted(PRESETS)))
    quality = payload.get("quality", "balanced")
    if not isinstance(quality, str) or quality not in ("high", "balanced", "small"):
        raise KestrelError(f"unknown quality: {quality}",
                          "choose high, balanced or small")
    options: dict = {}
    for key in ("resolution", "target_size", "target_bitrate", "start", "end", "duration",
                "audio_bitrate"):
        value = payload.get(key)
        if value is None:
            options[key] = None
            continue
        if not isinstance(value, str):
            raise KestrelError(f"{key} must be a string",
                              'for example "1080p", "25M" or "0:30"')
        if not value.strip():
            raise KestrelError(f"{key} must not be empty",
                              "omit the field to use the default, or give it a value")
        options[key] = value
    if options.get("target_size") and options.get("target_bitrate"):
        raise KestrelError("target_size and target_bitrate are mutually exclusive",
                          "keep one budget: size for upload caps, bitrate for streaming")
    if options.get("end") and options.get("duration"):
        raise KestrelError("end and duration are mutually exclusive",
                          "use end for a stop time, or duration for a length")
    no_audio = payload.get("no_audio", False)
    if not isinstance(no_audio, bool):
        raise KestrelError("no_audio must be true or false",
                          'send {"no_audio": true} to drop sound')
    options["no_audio"] = no_audio
    return preset, quality, options


ALLOWED_EXTENSIONS = {
    ".mp4", ".m4v", ".mov", ".mkv", ".webm", ".avi", ".wmv", ".flv", ".ts", ".m2ts",
    ".mpg", ".mpeg", ".ogv", ".3gp", ".mts", ".mxf", ".gif", ".jpg", ".jpeg", ".png",
    ".webp", ".bmp", ".tif", ".tiff", ".mp3", ".wav", ".flac", ".ogg", ".opus", ".m4a",
    ".aac", ".wma", ".aiff", ".aif", ".mka", ".srt", ".ass", ".vtt",
}


@dataclass
class Job:
    id: str
    input: str
    name: str
    output: str
    preset: str
    quality: str
    status: str = "queued"
    percent: float = 0.0
    speed: float | None = None
    stage: str = ""
    error: str = ""
    hint: str = ""
    created: float = field(default_factory=time.time)
    finished: float | None = None
    size: int | None = None
    duration: float | None = None
    seconds: float | None = None
    warnings: list[str] = field(default_factory=list)

    def public(self) -> dict:
        data = asdict(self)
        data["size_human"] = human_bytes(self.size) if self.size else None
        data["duration_human"] = human_duration(self.duration) if self.duration else None
        data["download"] = f"/api/jobs/{self.id}/media" if self.status == "done" else None
        data["thumb"] = f"/api/jobs/{self.id}/thumb"
        return data


class Studio:
    def __init__(self, engine: Engine, directory: Path):
        self.engine = engine
        self.directory = directory
        self.inbox = directory / "inbox"
        # A file (or a broken link) named "inbox" inside --dir would raise a
        # bare FileExistsError and end the server with a traceback.
        ensure_dir(self.inbox, "Studio inbox")
        self.jobs: dict[str, Job] = {}
        self.order: list[str] = []
        self.lock = threading.Lock()
        self.output_lock = threading.Lock()
        self.reserved_outputs: set[str] = set()
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="kestrel-job")
        self.thumb_cache: dict[str, Path] = {}
        self._thumb_lock = threading.Lock()
        self._upload_lock = threading.Lock()

    # ------------------------------------------------------------------ jobs
    def unique_output(self, input_path: Path, preset_name: str) -> Path:
        from .util import default_output
        preset = PRESETS[preset_name]
        base = default_output(input_path, output_suffix(self.engine, input_path, preset))
        with self.output_lock:
            target = self.directory / base.name
            for index in range(1, 1000):
                candidate = target if index == 1 else self.directory / f"{base.stem} ({index}){base.suffix}"
                key = str(safe_resolve(candidate))
                if not candidate.exists() and key not in self.reserved_outputs:
                    self.reserved_outputs.add(key)
                    return candidate
            target = self.directory / f"{base.stem}-{uuid.uuid4().hex[:6]}{base.suffix}"
            self.reserved_outputs.add(str(safe_resolve(target)))
            return target

    def submit(self, paths: list[Path], preset: str, quality: str, options: dict) -> list[Job]:
        created: list[Job] = []
        for path in paths:
            output = self.unique_output(path, preset)
            job = Job(id=uuid.uuid4().hex[:10], input=str(path), name=path.name,
                      output=str(output), preset=preset, quality=quality)
            with self.lock:
                self.jobs[job.id] = job
                self.order.insert(0, job.id)
            self.pool.submit(self._work, job, options)
            created.append(job)
        return created

    def _work(self, job: Job, options: dict) -> None:
        job.status = "running"
        job.stage = "preparing"
        opts = ConvertOptions(
            inputs=[Path(job.input)],
            output=Path(job.output),
            preset=job.preset,
            quality=job.quality,
            resolution=options.get("resolution") or None,
            target_size=options.get("target_size") or None,
            target_bitrate=options.get("target_bitrate") or None,
            start=options.get("start") or None,
            end=options.get("end") or None,
            duration=options.get("duration") or None,
            audio_bitrate=options.get("audio_bitrate") or None,
            no_audio=bool(options.get("no_audio")),
            output_is_exact=True,
            force=True,
            json=True,
            quiet=True,
        )
        started = time.monotonic()
        try:
            preset = PRESETS[job.preset]
            if preset.name == "auto":
                preset = resolve_auto(self.engine, Path(job.input), opts)
            run_opts = opts
            if PRESETS[job.preset].name == "auto" and preset.kind == "thumbnail":
                run_opts = replace(opts, target_size=None, target_bitrate=None)
            plan = build_plan(self.engine, Path(job.input), preset, run_opts)
            job.duration = plan.duration_us / 1e6 if plan.duration_us else None

            def on_progress(percent, update, pass_index, pass_count):
                job.percent = round(percent, 1)
                job.speed = update.speed
                job.stage = f"pass {pass_index}/{pass_count}" if pass_count > 1 else "encoding"

            result = _execute(self.engine, plan, run_opts, Palette(enabled=False), silent=True,
                              on_progress=on_progress)
            job.status = "done"
            job.percent = 100.0
            job.size = result.get("size")
            job.duration = result.get("duration") or job.duration
            job.seconds = result.get("seconds")
            job.warnings = list(result.get("warnings") or [])
            job.stage = "complete"
        except KestrelError as exc:
            job.status = "error"
            job.error = exc.message
            job.hint = exc.hint or ""
        except Exception as exc:  # noqa: BLE001 - never let a job kill the server
            job.status = "error"
            job.error = f"unexpected failure: {exc}"
            job.hint = "check the engine log with `kestrel convert` in a terminal"
        finally:
            job.finished = time.time()

    def job_list(self) -> list[dict]:
        with self.lock:
            return [self.jobs[job_id].public() for job_id in self.order[:60]]

    def get(self, job_id: str) -> Job | None:
        return self.jobs.get(job_id)

    def shutdown(self) -> None:
        """Stop queued work and any engine process a worker is still running."""
        self.pool.shutdown(wait=False, cancel_futures=True)
        if self.engine is not None:
            self.engine.cancel()

    # ------------------------------------------------------------ thumbnails
    def thumbnail(self, job: Job) -> Path | None:
        source = Path(job.input)
        # The thumbnailer calls the engine directly, unlike a normal job that
        # probes first. Opening a FIFO or device there would block a server
        # thread forever, so only regular files may reach it.
        try:
            source_ok = source.is_file()
            source_stat = source.stat() if source_ok else None
        except OSError:
            source_stat = None
        if source_stat is None:
            return None
        key = f"{source}:{source_stat.st_mtime}"
        with self._thumb_lock:
            cached = self.thumb_cache.get(key)
        if cached and cached.is_file():
            return cached
        cache_dir = self.directory / ".thumbnails"
        try:
            cache_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            return None
        target = cache_dir / f"{uuid.uuid4().hex[:12]}.jpg"

        # An HDR preview must be tone-mapped, or the Studio tile shows washed
        # out colour that does not represent the source. Probe failures leave
        # the filter off; the engine call below then reports a normal error.
        prefix = ""
        try:
            info = summarize(self.engine, source)
        except KestrelError:
            info = {}
        video = info.get("video") or {}
        if video.get("hdr") and not video.get("attached_pic"):
            prefix = f"{_tonemap_filter(video)},"

        def usable() -> bool:
            try:
                return target.is_file() and target.stat().st_size > 0
            except OSError:
                return False

        def discard() -> None:
            try:
                target.unlink()
            except OSError:
                pass

        # A clip shorter than one second makes the seek land past the end.
        # FFmpeg can then exit successfully without writing a frame, so a
        # missing or empty target is just as much a failure as a nonzero exit.
        # An MPEG-TS/PS capture also ignores an input-side seek, so try the
        # seek after -i before settling for the opening frame.
        attempts = (
            ["-ss", "1", "-i", str(source)],
            ["-i", str(source), "-ss", "1"],
            ["-i", str(source)],
        )
        for index, source_args in enumerate(attempts):
            try:
                args = [*source_args, "-frames:v", "1",
                        "-vf", f"{prefix}scale=480:-2:flags=lanczos",
                        "-q:v", "4", "-y", str(target)]
                self.engine.run(args, progress=False)
            except KestrelError:
                if index + 1 == len(attempts):
                    discard()
                    return None
                continue
            if usable():
                with self._thumb_lock:
                    self.thumb_cache[key] = target
                return target
            discard()
        return None

    # --------------------------------------------------------------- uploads
    def save_upload(self, filename: str, stream, length: int) -> Path:
        _refuse_nul(filename, "upload name")
        name = Path(filename).name
        name = re.sub(r"[^A-Za-z0-9._() \-]+", "_", name).strip() or f"upload-{int(time.time())}"
        stem, suffix = Path(name).stem, Path(name).suffix.lower()
        if suffix not in ALLOWED_EXTENSIONS:
            raise KestrelError(f"{suffix or 'that file type'} is not a media format",
                              f"supported: {', '.join(sorted(ALLOWED_EXTENSIONS))}")
        # Keep the actual file name comfortably inside common 255-byte limits.
        stem = stem[:120].strip(" .") or f"upload-{int(time.time())}"
        target = None
        try:
            # Reserve the name with an exclusive create so two uploads with the
            # same file name cannot both choose it and overwrite each other.
            with self._upload_lock:
                candidate = self.inbox / f"{stem}{suffix}"
                index = 2
                while True:
                    try:
                        handle = open(candidate, "xb")
                        target = candidate
                        break
                    except FileExistsError:
                        candidate = self.inbox / f"{stem} ({index}){suffix}"
                        index += 1
            remaining = length
            with handle:
                while remaining > 0:
                    chunk = stream.read(min(1024 * 1024, remaining))
                    if not chunk:
                        break
                    handle.write(chunk)
                    remaining -= len(chunk)
        except OSError as exc:
            if target is not None:
                try:
                    target.unlink(missing_ok=True)
                except OSError:
                    # A second permission error while cleaning up must not
                    # hide the original upload failure.
                    pass
            raise KestrelError(
                f"could not save the upload: {exc.strerror or exc}",
                "check free disk space and permissions for the studio folder") from None
        if remaining:
            try:
                target.unlink(missing_ok=True)
            except OSError:
                pass
            raise KestrelError("upload ended before the whole file arrived",
                              "check the connection and try again")
        return target


class Handler(BaseHTTPRequestHandler):
    server_version = f"KestrelStudio/{__version__}"
    protocol_version = "HTTP/1.1"
    studio: Studio
    loopback_only = True
    allowed_hosts: frozenset[str] = frozenset()

    def log_message(self, fmt: str, *args) -> None:
        if os.environ.get("KESTREL_DEBUG"):
            super().log_message(fmt, *args)

    def _guard(self) -> bool:
        problem = request_guard(self.headers, self.loopback_only,
                                self.allowed_hosts)
        if problem:
            self._error(problem, "open the Studio URL printed in the terminal", 403)
            return False
        return True

    # ------------------------------------------------------------- utilities
    def _send(self, status: int, body: bytes, content_type: str = "application/json",
              headers: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data: blob:; media-src 'self' blob:; "
            "style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; "
            "connect-src 'self'; frame-ancestors 'none'",
        )
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, payload, status: int = 200, headers: dict | None = None) -> None:
        self._send(status, json.dumps(payload).encode(), "application/json",
                   headers=headers)

    def _error(self, message: str, hint: str = "", status: int = 400) -> None:
        # A refusal can happen before the request body is read (a cross-origin
        # POST, or an upload whose name is rejected). Keeping the connection
        # alive would let the unread body be parsed as a second request, so a
        # page that was refused once could smuggle a write past the origin
        # check. Close instead; it is a local UI, not a proxy.
        self.close_connection = True
        self._json({"error": message, "hint": hint}, status,
                   headers={"Connection": "close"})

    def _content_length(self) -> int:
        raw = self.headers.get("Content-Length")
        if raw in (None, ""):
            return 0
        try:
            length = int(raw)
        except (TypeError, ValueError):
            raise KestrelError("invalid Content-Length header",
                              "send the number of bytes in the request body") from None
        if length < 0:
            raise KestrelError("invalid Content-Length header",
                              "Content-Length cannot be negative")
        return length

    def _body(self) -> bytes:
        length = self._content_length()
        if length > MAX_UPLOAD:
            raise KestrelError("upload is too large", "8 GiB is the per-file limit")
        return self.rfile.read(length) if length else b""

    def _target(self) -> tuple[str, dict[str, list[str]]]:
        """Split a request target into path and query, refusing bad URLs.

        ``BaseHTTPRequestHandler`` hands over the raw request target. An
        absolute form with a malformed IPv6 literal makes urlparse raise
        ValueError, which would otherwise escape the handler and print a
        server traceback.
        """
        try:
            parsed = urllib.parse.urlparse(self.path)
        except ValueError:
            raise KestrelError(
                "invalid request URL",
                "use a normal request path such as /api/info",
            ) from None
        return parsed.path, urllib.parse.parse_qs(parsed.query, keep_blank_values=True)

    def _json_body(self) -> dict:
        raw = self._body()
        try:
            payload = json.loads(raw or b"{}")
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError,
                RecursionError):
            # A request body is untrusted bytes. Invalid UTF-8, malformed
            # JSON, an integer too long for Python's parser and JSON nested
            # beyond the parser's recursion budget are all bad requests, not
            # server faults.
            raise KestrelError("invalid JSON request",
                              "send a JSON object in the request body") from None
        if not isinstance(payload, dict):
            raise KestrelError("JSON request must be an object",
                              'send a named object such as {"paths": [...]}') from None
        return payload

    # ---------------------------------------------------------------- routing
    def do_GET(self) -> None:  # noqa: N802
        if not self._guard():
            return
        try:
            path, query = self._target()
            if path in ("/", "/index.html"):
                self._serve_index()
            elif path == "/api/info":
                uploads: list[str] = []
                inbox_warning = ""
                try:
                    for entry in sorted(self.studio.inbox.iterdir()):
                        if entry.suffix.lower() not in ALLOWED_EXTENSIONS:
                            continue
                        try:
                            details = entry.stat()
                        except OSError:
                            continue
                        # A folder or pipe that happens to end in .mp4 is
                        # not an uploaded file; offering it would fail later.
                        if stat.S_ISREG(details.st_mode):
                            uploads.append(str(entry))
                except OSError as exc:
                    # The inbox was usable at startup; permissions or the
                    # mount can change later. Keep the rest of Studio usable
                    # and tell the page why the list is empty.
                    inbox_warning = (
                        f"the inbox is not readable: {exc.strerror or exc}; "
                        f"check permissions on {self.studio.inbox}")
                payload = {
                    "brand": BRAND,
                    "version": __version__,
                    "engine": self.studio.engine.version(),
                    "engine_path": str(self.studio.engine.path),
                    "directory": str(self.studio.directory),
                    "presets": {name: {"summary": p.summary, "container": p.container,
                                       "codec": p.video_codec, "kind": p.kind}
                                for name, p in PRESETS.items()},
                    "uploads": uploads[:200],
                }
                if inbox_warning:
                    payload["inbox_warning"] = inbox_warning
                self._json(payload)
            elif path == "/api/jobs":
                self._json({"jobs": self.studio.job_list()})
            elif re.fullmatch(r"/api/jobs/[0-9a-f]+", path):
                job = self.studio.get(path.rsplit("/", 1)[-1])
                if job:
                    self._json(job.public())
                else:
                    self._error("no such job", status=404)
            elif re.fullmatch(r"/api/jobs/[0-9a-f]+/thumb", path):
                self._serve_thumb(path)
            elif re.fullmatch(r"/api/jobs/[0-9a-f]+/media", path):
                self._serve_media(path)
            elif path == "/api/browse":
                self._serve_browse(query)
            else:
                self._error("not found", status=404)
        except KestrelError as exc:
            self._error(exc.message, exc.hint or "", 400)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:  # noqa: BLE001
            self._error(f"server error: {exc}", status=500)

    def do_HEAD(self) -> None:  # noqa: N802
        self.do_GET()

    def do_POST(self) -> None:  # noqa: N802
        if not self._guard():
            return
        try:
            path, _query = self._target()
            if path == "/api/upload":
                self._upload()
            elif path == "/api/jobs":
                self._create_jobs()
            elif path == "/api/probe":
                payload = self._json_body()
                info = summarize(self.studio.engine, requested_probe_path(payload))
                self._json(info)
            else:
                self._error("not found", status=404)
        except KestrelError as exc:
            self._error(exc.message, exc.hint or "", 400)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:  # noqa: BLE001
            self._error(f"server error: {exc}", status=500)

    def do_DELETE(self) -> None:  # noqa: N802
        if not self._guard():
            return
        try:
            path, _query = self._target()
            if path.startswith("/api/jobs/"):
                job_id = path.rsplit("/", 1)[-1]
                with self.studio.lock:
                    job = self.studio.jobs.pop(job_id, None)
                    if job_id in self.studio.order:
                        self.studio.order.remove(job_id)
                if job:
                    self._json({"removed": job_id})
                else:
                    self._error("no such job", status=404)
            else:
                self._error("not found", status=404)
        except KestrelError as exc:
            self._error(exc.message, exc.hint or "", 400)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:  # noqa: BLE001
            self._error(f"server error: {exc}", status=500)

    # --------------------------------------------------------------- handlers
    def _serve_index(self) -> None:
        index = WEB_DIR / "index.html"
        if not index.is_file():
            self._error("Studio UI is missing", "reinstall Kestrel Studio", 500)
            return
        try:
            body = index.read_bytes()
        except OSError as exc:
            # A corrupt install can leave index.html unreadable or replaced
            # by a directory; answer with JSON, not a raw server error.
            self._error(
                f"cannot read the Studio UI: {exc.strerror or exc}",
                "reinstall Kestrel Studio",
                status=500,
            )
            return
        self._send(200, body, "text/html; charset=utf-8")

    def _serve_thumb(self, path: str) -> None:
        job = self.studio.get(path.split("/")[3])
        if not job:
            self._error("no such job", status=404)
            return
        thumb = self.studio.thumbnail(job)
        if not thumb or not thumb.is_file():
            self._error("no thumbnail", status=404)
            return
        try:
            body = thumb.read_bytes()
        except OSError:
            self._error("no thumbnail", status=404)
            return
        self._send(200, body, "image/jpeg")

    def _serve_media(self, path: str) -> None:
        job = self.studio.get(path.split("/")[3])
        if not job or job.status != "done":
            self._error("no finished media for this job", status=404)
            return
        media = Path(job.output)
        try:
            mode = media.stat().st_mode
        except FileNotFoundError:
            self._error("output file is gone", status=404)
            return
        except OSError:
            self._error("cannot read the output file", status=404)
            return
        if not stat.S_ISREG(mode):
            # A job output can be replaced by a folder, pipe or device after
            # it finishes. Opening that as a file used to raise a 500 (or
            # block forever on a FIFO); report it as missing media instead.
            self._error("output is not a regular file",
                        "the job output was replaced; encode the file again", status=404)
            return
        try:
            handle = open(media, "rb")
        except OSError:
            self._error("output file is gone", status=404)
            return
        with handle:
            try:
                size = os.fstat(handle.fileno()).st_size
            except OSError:
                self._error("output file is gone", status=404)
                return
            content_type = mimetypes.guess_type(media.name)[0] or "application/octet-stream"
            parsed = None if self.command == "HEAD" else parse_byte_range(
                self.headers.get("Range"), size)
            if parsed and parsed[2] == 416:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            start, end, status = parsed or (0, size - 1, 200)
            length = max(0, end - start + 1)
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(length))
            if status == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()
            if self.command == "HEAD":
                return
            handle.seek(start)
            remaining = length
            while remaining > 0:
                chunk = handle.read(min(1024 * 256, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)

    def _serve_browse(self, query: dict) -> None:
        if "dir" in query and not (query.get("dir") or [""])[0].strip():
            raise KestrelError("folder path must not be empty",
                              "omit dir to list your home folder")
        requested = (query.get("dir") or [""])[0]
        _refuse_nul(requested, "folder path")
        base = expand_user(requested) if requested else Path.home()
        if not base.is_dir():
            self._error("not a folder", status=404)
            return
        entries = []
        try:
            for item in sorted(base.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))[:300]:
                if item.name.startswith("."):
                    continue
                if item.is_dir():
                    entries.append({"name": item.name, "path": str(item), "type": "dir"})
                elif item.suffix.lower() in ALLOWED_EXTENSIONS:
                    try:
                        details = item.stat()
                    except OSError:
                        # A broken symlink or a file removed mid-listing must
                        # not make the whole folder unreadable.
                        continue
                    if not stat.S_ISREG(details.st_mode):
                        # Pipes and device nodes can look like media by name
                        # but would block or stream forever when opened.
                        continue
                    entries.append({"name": item.name, "path": str(item), "type": "file",
                                    "size": details.st_size})
        except PermissionError:
            self._error("permission denied", status=403)
            return
        except OSError as exc:
            self._error(f"cannot read folder: {exc.strerror or exc}", status=400)
            return
        self._json({"dir": str(base), "parent": str(base.parent), "entries": entries})

    def _upload(self) -> None:
        filename = self.headers.get("X-Filename") or "upload"
        length = self._content_length()
        if length <= 0:
            raise KestrelError("empty upload",
                              "choose a file with content")
        if length > MAX_UPLOAD:
            raise KestrelError("upload too large", "8 GiB per-file limit")
        target = self.studio.save_upload(urllib.parse.unquote(filename), self.rfile, length)
        try:
            size = target.stat().st_size
        except OSError:
            # The upload is safely on disk; a file removed or replaced in the
            # tiny gap before stat should not turn a completed upload into a
            # 500 that invites the client to upload it again.
            size = None
        self._json({"path": str(target), "name": target.name, "size": size})

    def _create_jobs(self) -> None:
        payload = self._json_body()
        paths = requested_paths(payload)
        preset, quality, options = requested_job(payload)
        jobs = self.studio.submit(paths, preset, quality, options)
        self._json({"jobs": [job.public() for job in jobs]}, status=202)


def configure_bind(server, handler, host: str) -> bool:
    """Apply the Host check based on the address actually bound.

    The spelling of ``--host`` is not enough: ``127.0.0.2`` and an
    unbracketed full IPv6 loopback address are local-only too, while a
    host name may resolve elsewhere. The bound sockaddr is authoritative.
    """
    bound_host = str(server.server_address[0]).split("%", 1)[0]
    loopback_only = is_loopback_host(bound_host)
    handler.loopback_only = loopback_only
    handler.allowed_hosts = frozenset(
        name for name in (header_hostname(host),) if name)
    return loopback_only


def build_server(host: str, port: int, handler) -> ThreadingHTTPServer:
    """Create the Studio server with the address family ``host`` needs.

    ``ThreadingHTTPServer`` is an IPv4 server by default. A bare IPv6
    address such as ``::1`` then failed with "Address family for hostname
    not supported", even though Studio prints a bracketed IPv6 URL and the
    Host check accepts it. Choose the family from the literal; names keep
    the existing IPv4 behaviour.
    """
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    bound = type("BoundStudioServer", (ThreadingHTTPServer,),
                 {"address_family": family})
    return bound((host, port), handler)


def serve(host: str, port: int, directory: Path, open_browser: bool, engine: Engine) -> int:
    if not 0 <= port <= 65535:
        raise KestrelError("--port must be between 0 and 65535",
                          "use 8765, or 0 to pick a free port")
    directory = safe_resolve(expand_user(directory))
    try:
        ensure_dir(directory, "studio folder")
    except OSError as exc:
        raise KestrelError(f"cannot create the output folder: {exc}", "pick a writable --dir") from exc
    studio = Studio(engine, directory)
    handler = type("BoundHandler", (Handler,), {"studio": studio})
    try:
        httpd = build_server(host, port, handler)
    except OSError as exc:
        raise KestrelError(f"cannot listen on {host}:{port}: {exc}",
                          "choose another port with --port, or check the --host address") from exc
    # 127.0.0.2, a full IPv6 loopback address and names such as localhost
    # all deserve the Host check, or a public DNS name can be rebound to the
    # loopback address and drive the studio.
    loopback_only = configure_bind(httpd, handler, host)
    httpd.daemon_threads = True
    url = studio_url(host, httpd.server_address[1])
    p = Palette()
    print(p.amber("\n  KESTREL"))
    print(p.dim("  media, mastered.\n"))
    if not loopback_only:
        print(p.amber(f"  warning  {host} is not loopback: anyone who can reach "
                      "this port can browse and convert local files."))
    print(f"  {p.cyan('local')}    {url}")
    print(f"  {p.cyan('output')}   {directory}")
    print(f"  {p.cyan('engine')}   {engine.path}")
    print(p.dim("\n  Ctrl-C to stop.\n"), flush=True)
    if open_browser:
        threading.Timer(0.6, lambda: _open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n  stopped.")
    finally:
        httpd.server_close()
        studio.shutdown()
    return 0


def _open(url: str) -> None:
    try:
        webbrowser.open(url)
    except Exception:  # noqa: BLE001
        pass
