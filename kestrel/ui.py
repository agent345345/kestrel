"""Terminal presentation: quiet, fast and readable."""

from __future__ import annotations

import shutil
import sys
import time

from .util import Palette, human_duration


class ProgressBar:
    """Renders conversion progress without depending on curses."""

    def __init__(self, total_us: int | None, label: str = "", palette: Palette | None = None,
                 enabled: bool | None = None):
        self.total_us = total_us or 0
        self.label = label
        self.palette = palette or Palette()
        self.enabled = sys.stderr.isatty() if enabled is None else enabled
        self.started = time.monotonic()
        self.last_percent = -1.0
        self.last_render = 0.0
        self.width = max(18, min(34, shutil.get_terminal_size((80, 20)).columns // 3))

    def _bar(self, percent: float) -> str:
        filled = int(self.width * percent / 100.0)
        return "█" * filled + "░" * (self.width - filled)

    def update(self, progress, stage: str | None = None) -> None:
        percent = progress.percent
        if percent is None:
            percent = 0.0
        now = time.monotonic()
        if self.enabled and now - self.last_render < 0.08 and percent < 100:
            return
        self.last_render = now
        elapsed = max(0.001, now - self.started)
        out_s = progress.out_time_us / 1_000_000.0
        speed = progress.speed
        eta = ""
        if speed and self.total_us and out_s > 0:
            remaining = max(0.0, (self.total_us / 1_000_000.0 - out_s)) / speed
            eta = f"  eta {human_duration(remaining)}"
        label = (stage or self.label).ljust(4)
        speed_text = f"{speed:.2f}×" if speed else "—"
        if self.enabled:
            line = (
                f"\r  {self.palette.magenta(label)} "
                f"{self.palette.cyan(self._bar(percent))} "
                f"{percent:5.1f}%  "
                f"{human_duration(out_s)}/{human_duration(self.total_us / 1e6) if self.total_us else '?'}  "
                f"{speed_text}{eta}   "
            )
            sys.stderr.write(line)
            sys.stderr.flush()
        elif percent - self.last_percent >= 10 or percent >= 100:
            self.last_percent = percent
            print(f"  {label} {percent:5.1f}%  {speed_text}", file=sys.stderr)

    def finish(self, success: bool = True) -> None:
        if self.enabled:
            if success:
                sys.stderr.write("\r" + " " * (shutil.get_terminal_size((80, 20)).columns - 1) + "\r")
            else:
                sys.stderr.write("\n")
            sys.stderr.flush()


def banner(palette: Palette, version: str) -> str:
    p = palette
    art = [
        "      ▄▄▄▄▄▄▄▄▄      ",
        "   ▄███████████████▄   ",
        "  ██████▀     ▀██████  ",
        " █████▀  ▄▄▄▄▄  ▀█████ ",
        " █████  ███████  █████ ",
        " █████▄  ▀▀▀▀▀  ▄█████ ",
        "  ██████▄▄   ▄▄██████  ",
        "   ▀███████████████▀   ",
        "      ▀▀▀▀▀▀▀▀▀      ",
    ]
    width = 52
    lines = [p.amber(line.center(width)) for line in art]
    lines.append("")
    lines.append(p.bold("KESTREL".center(width)))
    lines.append(p.dim("media, mastered.".center(width)))
    lines.append(p.dim(f"v{version}".center(width)))
    return "\n".join(lines)


def section(title: str, palette: Palette) -> str:
    return palette.bold(title)
