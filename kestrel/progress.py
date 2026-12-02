"""Progress reporting: a real bar on a TTY, clean milestones in a pipe, or JSON."""

from __future__ import annotations

import json
import shutil
import sys
import time
from typing import TextIO

from .util import Palette, human_duration, human_speed

MODES = ("auto", "bar", "plain", "json", "none")


class Reporter:
    """Render one or more engine passes as a single, honest progress stream."""

    def __init__(
        self,
        mode: str = "auto",
        total_us: int = 0,
        label: str = "encode",
        palette: Palette | None = None,
        stream: TextIO | None = None,
        quiet: bool = False,
    ):
        if mode not in MODES:
            mode = "auto"
        self.palette = palette or Palette()
        self.stream = stream or sys.stderr
        if quiet:
            mode = "none"
        if mode == "auto":
            mode = "bar" if self.stream.isatty() else "plain"
        self.mode = mode
        self.total_us = max(0, int(total_us or 0))
        self.label = label
        self.started = time.monotonic()
        self.last_render = 0.0
        self.last_percent = -1.0
        self.last_milestone = -1
        self._eta: float | None = None
        self._speed: float | None = None
        self.width = max(16, min(32, shutil.get_terminal_size((80, 20)).columns // 3))
        self._active = False

    # ------------------------------------------------------------------ events
    def start(self, command: list[str] | None = None, output: str | None = None) -> None:
        self._active = True
        self.started = time.monotonic()
        if self.mode == "json":
            self.event("start", command=command, output=output, duration=self.total_us / 1e6 if self.total_us else None)

    def event(self, name: str, **fields) -> None:
        if self.mode != "json":
            return
        payload = {"event": name, "time": round(time.time(), 3)}
        payload.update({key: value for key, value in fields.items() if value is not None})
        try:
            self.stream.write(json.dumps(payload, ensure_ascii=False) + "\n")
            self.stream.flush()
        except (BrokenPipeError, OSError):
            self.mode = "none"

    def update(self, update, stage: str | None = None, percent: float | None = None) -> None:
        if self.mode == "none":
            return
        pct = percent if percent is not None else (update.percent or 0.0)
        pct = max(0.0, min(100.0, pct))
        if update.speed:
            self._speed = update.speed
        eta = None
        if self._speed and self.total_us and pct > 1:
            remaining = max(0.0, (self.total_us / 1e6) - update.out_time_us / 1e6) / self._speed
            eta = remaining
            self._eta = remaining if self._eta is None else self._eta * 0.7 + remaining * 0.3

        if self.mode == "json":
            self.event(
                "progress", percent=round(pct, 2), stage=stage or update.stage,
                speed=round(self._speed, 3) if self._speed else None,
                eta=round(eta, 1) if eta is not None else None,
                out_time=round(update.out_time_us / 1e6, 2) if update.out_time_us else None,
                fps=round(update.fps, 2) if update.fps else None,
            )
            return

        now = time.monotonic()
        if self.mode == "bar":
            if now - self.last_render < 0.075 and pct < 100:
                return
            self.last_render = now
            self._render_bar(pct, update, eta)
        else:
            milestone = int(pct // 10)
            if milestone > self.last_milestone or pct >= 100:
                self.last_milestone = milestone
                pieces = [f"  {self.palette.dim(stage or update.stage)} {pct:5.1f}%"]
                if update.out_time_us:
                    pieces.append(f"{human_duration(update.out_time_us / 1e6)}/"
                                  f"{human_duration(self.total_us / 1e6) if self.total_us else '?'}")
                if self._speed:
                    pieces.append(human_speed(self._speed))
                self._write("  ".join(pieces) + "\n")

    def _render_bar(self, pct: float, update, eta: float | None) -> None:
        filled = int(self.width * pct / 100.0)
        bar = "█" * filled + "░" * (self.width - filled)
        stage = (update.stage or self.label).ljust(5)
        ratio = f"{human_duration(update.out_time_us / 1e6)}/{human_duration(self.total_us / 1e6) if self.total_us else '?'}"
        eta_text = f"  eta {human_duration(eta)}" if eta is not None and eta > 1 else ""
        line = (
            f"\r  {self.palette.amber(stage)} "
            f"{self.palette.teal(bar)} "
            f"{pct:5.1f}%  {ratio}  {human_speed(self._speed)}{eta_text}   "
        )
        self._write(line)

    def _write(self, text: str) -> None:
        try:
            self.stream.write(text)
            self.stream.flush()
        except (BrokenPipeError, OSError):
            self.mode = "none"

    def finish(self, success: bool = True) -> None:
        if not self._active:
            return
        self._active = False
        if self.mode == "json":
            self.event("end", ok=success, seconds=round(time.monotonic() - self.started, 2))
            return
        if self.mode == "bar":
            if success:
                self._write("\r" + " " * max(1, shutil.get_terminal_size((80, 20)).columns - 1) + "\r")
            else:
                self._write("\n")
        self.last_percent = 100.0 if success else self.last_percent


class Spinner:
    """A tiny spinner for operations that do not expose progress (probe, concat)."""

    FRAMES = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")

    def __init__(self, message: str, enabled: bool | None = None, stream: TextIO | None = None):
        self.message = message
        self.stream = stream or sys.stderr
        self.enabled = self.stream.isatty() if enabled is None else enabled
        self.index = 0
        self.last = 0.0

    def tick(self) -> None:
        if not self.enabled:
            return
        now = time.monotonic()
        if now - self.last < 0.08:
            return
        self.last = now
        frame = self.FRAMES[self.index % len(self.FRAMES)]
        self.index += 1
        self.stream.write(f"\r  {frame} {self.message}   ")
        self.stream.flush()

    def done(self, message: str | None = None) -> None:
        if not self.enabled:
            return
        self.stream.write("\r" + " " * (len(self.message) + 8) + "\r")
        if message:
            self.stream.write(f"  {message}\n")
        self.stream.flush()
