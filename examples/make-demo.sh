#!/usr/bin/env bash
# Create a small synthetic clip so the example recipes can be run locally.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENGINE="${KESTREL_ENGINE:-$ROOT/bin/kestrel-core}"
OUT="$ROOT/examples/demo.mp4"

if [[ ! -x "$ENGINE" ]]; then
  echo "error: no engine at $ENGINE (set KESTREL_ENGINE)" >&2
  exit 1
fi

"$ENGINE" -hide_banner -loglevel error -nostdin -y \
  -f lavfi -i "testsrc2=size=1280x720:rate=30" \
  -f lavfi -i "sine=frequency=440:sample_rate=48000" \
  -t 6 -c:v libx264 -preset veryfast -crf 20 -pix_fmt yuv420p \
  -c:a aac -b:a 128k "$OUT"

echo "wrote $OUT"
