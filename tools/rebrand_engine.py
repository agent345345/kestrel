#!/usr/bin/env python3
"""Rebrand a prebuilt FFmpeg-compatible binary for Kestrel.

The engine is statically linked and stripped, so a source rebuild is the
preferred path (see engine/build-engine.sh).  This tool exists for release
packaging on machines where rebuilding the 80 MB static engine is not possible:
it replaces only known, NUL-terminated banner strings with equal-length
Kestrel strings.  The byte length is preserved exactly, so no neighbouring
.rodata is disturbed.

Usage:
    python3 tools/rebrand_engine.py SRC DST
"""
from __future__ import annotations

import sys
from pathlib import Path

REPLACEMENTS = [
    # 25 bytes in, 25 bytes out.  Keeps "(FFmpeg 7.0.2 core)" attribution.
    (b"Aurora Media Engine 1.0.0", b"Kestrel Media Engine v2.0"),
    # 18 bytes in, 18 bytes out.  The same patch works for either binary.
    (b"Aurora Probe 1.0.0", b"Kestrel Probe v2.0"),
]


def patch(data: bytes, source: Path) -> tuple[bytes, int]:
    total = 0
    for old, new in REPLACEMENTS:
        assert len(old) == len(new), (old, new)
        count = data.count(old)
        if count:
            data = data.replace(old, new)
            total += count
    if total == 0:
        raise SystemExit(f"error: no known Aurora banner found in {source}")
    return data, total


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(__doc__.strip(), file=sys.stderr)
        return 2
    source, destination = Path(argv[1]), Path(argv[2])
    data = source.read_bytes()
    patched, count = patch(data, source)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(patched)
    destination.chmod(0o755)
    print(f"rebranded {source.name} -> {destination} ({count} banner(s))")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
