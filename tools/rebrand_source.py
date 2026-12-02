#!/usr/bin/env python3
"""One-shot source rebrand: Aurora Prism -> Kestrel.

Kept in the repository for provenance.  It rewrites product names, env vars
and binary names while leaving FFmpeg attribution intact.
"""
from __future__ import annotations

import sys
from pathlib import Path

REPLACEMENTS = [
    ("aurora_prism", "kestrel"),
    ("Aurora Prism", "Kestrel"),
    ("Aurora Studio", "Kestrel Studio"),
    ("Aurora Media Engine", "Kestrel Media Engine"),
    ("Aurora", "Kestrel"),
    ("aurora-prism", "kestrel"),
    ("aurora-engine", "kestrel-engine"),
    ("aurora-probe", "kestrel-probe"),
    ("aurora-core", "kestrel-core"),
    ("AURORA_ENGINE", "KESTREL_ENGINE"),
    ("AURORA_PROBE", "KESTREL_PROBE"),
    ("AURORA_STUDIO_DIR", "KESTREL_STUDIO_DIR"),
    ("a-aurora", "a-kestrel"),
    ("aurora-output", "kestrel-output"),
    ("aurora:", "kestrel:"),
    ("AuroraStudio", "KestrelStudio"),
]


def main(root: Path) -> int:
    changed = 0
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.suffix not in {".py", ".html", ".sh", ".md", ".toml"}:
            continue
        if "__pycache__" in path.parts:
            continue
        text = path.read_text(encoding="utf-8")
        updated = text
        for old, new in REPLACEMENTS:
            updated = updated.replace(old, new)
        if updated != text:
            path.write_text(updated, encoding="utf-8")
            changed += 1
    print(f"rebranded {changed} file(s) under {root}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(Path(sys.argv[1] if len(sys.argv) > 1 else ".")))
