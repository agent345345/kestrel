#!/usr/bin/env bash
# Assemble a self-contained release tarball and checksums.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VERSION="$(cat "$ROOT/VERSION")"
NAME="kestrel-$VERSION"
DIST="$ROOT/dist"
STAGE="$DIST/$NAME"
TARBALL="$DIST/$NAME-linux-x86_64.tar.gz"

cd "$ROOT"

for required in bin/kestrel bin/kestrel-core bin/kestrel-probe kestrel/cli.py README.md NOTICE LICENSE; do
  if [[ ! -e "$required" ]]; then
    echo "error: missing $required" >&2
    exit 1
  fi
done

if [[ ! -x bin/kestrel-core ]]; then
  echo "error: bin/kestrel-core is not executable" >&2
  exit 1
fi

rm -rf "$STAGE"
mkdir -p "$STAGE"

copy() {
  local src="$1"
  if [[ -e "$src" ]]; then
    cp -R "$src" "$STAGE/"
  fi
}

copy kestrel
copy bin
copy docs
copy man
copy completions
copy brand
copy examples
copy tools

# Engine provenance belongs under engine/, not at the archive root.
mkdir -p "$STAGE/engine"
for item in engine/README.md engine/SOURCE.md engine/verify.sh; do
  if [[ -f "$item" ]]; then
    cp "$item" "$STAGE/engine/"
  fi
done

for item in README.md CHANGELOG.md LICENSE NOTICE CONTRIBUTORS.md VERSION install.sh pyproject.toml; do
  copy "$item"
done

# Runtime artifacts and caches never belong in a release.
find "$STAGE" -type d -name __pycache__ -prune -exec rm -rf {} + 2>/dev/null || true
find "$STAGE" -type f -name '*.pyc' -delete
rm -rf "$STAGE/examples/recipes/out" "$STAGE/examples/demo.mp4" "$STAGE/.tmp"
rm -f "$STAGE/engine/"*.orig
chmod +x "$STAGE/install.sh" "$STAGE/bin/kestrel" "$STAGE/engine/verify.sh" \
         "$STAGE/tools/rebrand_engine.py" 2>/dev/null || true

# Keep the archive deterministic enough for reproducible checksums.
tar --sort=name --owner=0 --group=0 --numeric-owner \
    --mtime='UTC 2026-12-01' -C "$DIST" -czf "$TARBALL" "$NAME"

rm -rf "$STAGE"
( cd "$DIST" && sha256sum kestrel-*.tar.gz > SHA256SUMS )

echo "wrote $TARBALL"
du -h "$TARBALL" | cut -f1 | sed 's/^/size: /'
echo "wrote $DIST/SHA256SUMS"
