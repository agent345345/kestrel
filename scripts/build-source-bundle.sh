#!/usr/bin/env bash
# Build the GPL corresponding-source archive for the bundled engine.
#
# The archive contains the complete tracked Kestrel source plus an unmodified
# upstream FFmpeg 7.0.2 release tarball. Set FFMPEG_SOURCE to that tarball (for
# example /path/to/ffmpeg-7.0.2.tar.xz); the script also looks in
# vendor/ffmpeg-7.0.2.tar.xz.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VERSION="$(cat "$ROOT/VERSION")"
NAME="kestrel-$VERSION-source"
DIST="$ROOT/dist"
STAGE="$DIST/$NAME"
BUNDLE="$DIST/kestrel-$VERSION-corresponding-source.tar.gz"

cd "$ROOT"

FFMPEG_SOURCE="${FFMPEG_SOURCE:-}"
if [[ -z "$FFMPEG_SOURCE" && -f "$ROOT/vendor/ffmpeg-7.0.2.tar.xz" ]]; then
  FFMPEG_SOURCE="$ROOT/vendor/ffmpeg-7.0.2.tar.xz"
fi
if [[ -z "$FFMPEG_SOURCE" || ! -f "$FFMPEG_SOURCE" ]]; then
  echo "error: set FFMPEG_SOURCE=/path/to/ffmpeg-7.0.2.tar.xz" >&2
  exit 1
fi

if [[ ! -f "$ROOT/engine/SOURCE.md" ]]; then
  echo "error: missing engine/SOURCE.md" >&2
  exit 1
fi
if [[ -n "$(git status --porcelain 2>/dev/null)" ]]; then
  echo "warning: working tree has uncommitted changes; the archive uses HEAD" >&2
fi

rm -rf "$STAGE"
mkdir -p "$DIST"
git archive --format=tar --prefix="$NAME/" HEAD | tar -xf - -C "$DIST"
mkdir -p "$STAGE/engine/upstream"
cp "$FFMPEG_SOURCE" "$STAGE/engine/upstream/ffmpeg-7.0.2.tar.xz"
(
  cd "$STAGE/engine/upstream"
  sha256sum ffmpeg-7.0.2.tar.xz > SHA256SUMS
)

# Deterministic archive, matching the release tarball's conventions.
tar --sort=name --owner=0 --group=0 --numeric-owner \
    --mtime='UTC 2026-12-01' -C "$DIST" -czf "$BUNDLE" "$NAME"
rm -rf "$STAGE"

(
  cd "$DIST"
  sha256sum kestrel-*.tar.gz > SHA256SUMS
)

echo "wrote $BUNDLE"
du -h "$BUNDLE" | cut -f1 | sed 's/^/size: /'
echo "wrote $DIST/SHA256SUMS"
cat "$DIST/SHA256SUMS"
