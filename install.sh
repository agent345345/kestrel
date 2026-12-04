#!/usr/bin/env bash
# Install Kestrel from a release tarball or a source checkout.
set -euo pipefail

PREFIX="/usr/local"
ACTION="install"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

usage() {
  cat <<'EOF'
usage: ./install.sh [--prefix DIR] [--uninstall]

  --prefix DIR   install under DIR (default: /usr/local)
  --uninstall    remove an installation made with the same prefix
  -h, --help     show this help

Examples:
  ./install.sh --prefix "$HOME/.local"
  sudo ./install.sh
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --prefix)
      if [[ $# -lt 2 || -z "${2:-}" || "${2:-}" == -* ]]; then
        echo "error: --prefix needs a directory" >&2
        usage >&2
        exit 2
      fi
      PREFIX="$2"; shift 2 ;;
    --prefix=*)
      PREFIX="${1#*=}"
      if [[ -z "$PREFIX" || "$PREFIX" == -* ]]; then
        echo "error: --prefix needs a directory" >&2
        usage >&2
        exit 2
      fi
      shift ;;
    --uninstall) ACTION="uninstall"; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "error: unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
done

if [[ "$PREFIX" != /* ]]; then
  echo "error: --prefix must be an absolute path: $PREFIX" >&2
  echo "  hint: use an absolute folder such as \"$HOME/.local\"" >&2
  exit 2
fi

# Resolve ./, .. and symlinks before the root guard. Otherwise `//` or `/..`
# would pass the literal "/" check and address the real root.
if ! PREFIX="$(realpath -m -- "$PREFIX" 2>/dev/null)"; then
  echo "error: cannot resolve --prefix: $PREFIX" >&2
  exit 2
fi

if [[ -z "$PREFIX" || "$PREFIX" == "/" ]]; then
  echo "error: refusing to install into '$PREFIX'" >&2
  exit 2
fi

BIN="$PREFIX/bin"
LIB="$PREFIX/lib/kestrel"
MAN="$PREFIX/share/man/man1"
DOC="$PREFIX/share/doc/kestrel"
BASH_COMPLETION="$PREFIX/share/bash-completion/completions"
ZSH_COMPLETION="$PREFIX/share/zsh/site-functions"
FISH_COMPLETION="$PREFIX/share/fish/vendor_completions.d"

if [[ "$ACTION" == "uninstall" ]]; then
  rm -f "$BIN/kestrel" "$MAN/kestrel.1" \
        "$BASH_COMPLETION/kestrel" "$ZSH_COMPLETION/_kestrel" \
        "$FISH_COMPLETION/kestrel.fish"
  rm -rf "$LIB" "$DOC"
  echo "removed Kestrel from $PREFIX"
  exit 0
fi

for file in bin/kestrel kestrel/cli.py; do
  if [[ ! -e "$ROOT/$file" ]]; then
    echo "error: $ROOT does not look like a Kestrel release (missing $file)" >&2
    exit 1
  fi
done

if [[ ! -x "$ROOT/bin/kestrel-core" ]]; then
  echo "warning: no bundled engine at bin/kestrel-core; set KESTREL_ENGINE before use" >&2
fi

if ! install -d "$BIN" "$LIB" "$MAN" "$DOC" 2>/dev/null; then
  echo "error: cannot create the installation folders under $PREFIX" >&2
  echo "  hint: choose a writable prefix such as \"$HOME/.local\"," >&2
  echo "        or run with sudo for /usr/local" >&2
  exit 2
fi
install -m 0755 "$ROOT/bin/kestrel" "$BIN/kestrel"
rm -rf "$LIB/kestrel" "$LIB/bin"
cp -R "$ROOT/kestrel" "$LIB/kestrel"
find "$LIB/kestrel" -type d -name __pycache__ -prune -exec rm -rf {} + 2>/dev/null || true

if [[ -d "$ROOT/bin" ]]; then
  install -d "$LIB/bin"
  for engine in kestrel-core kestrel-probe; do
    if [[ -f "$ROOT/bin/$engine" ]]; then
      install -m 0755 "$ROOT/bin/$engine" "$LIB/bin/$engine"
    fi
  done
fi

for doc in README.md CHANGELOG.md LICENSE NOTICE CONTRIBUTORS.md VERSION; do
  [[ -f "$ROOT/$doc" ]] && install -m 0644 "$ROOT/$doc" "$DOC/$doc"
done
# Replace earlier copies on upgrade instead of nesting a second copy inside
# them (docs/docs, brand/brand) and leaving stale files behind.
rm -rf "$DOC/docs" "$DOC/brand" "$DOC/examples" "$DOC/engine"
[[ -d "$ROOT/docs" ]] && cp -R "$ROOT/docs" "$DOC/docs"
[[ -d "$ROOT/brand" ]] && cp -R "$ROOT/brand" "$DOC/brand"
[[ -d "$ROOT/examples" ]] && cp -R "$ROOT/examples" "$DOC/examples"
[[ -d "$ROOT/engine" ]] && cp -R "$ROOT/engine" "$DOC/engine"

[[ -f "$ROOT/man/kestrel.1" ]] && install -m 0644 "$ROOT/man/kestrel.1" "$MAN/kestrel.1"

if [[ -f "$ROOT/completions/kestrel.bash" ]]; then
  install -d "$BASH_COMPLETION"
  install -m 0644 "$ROOT/completions/kestrel.bash" "$BASH_COMPLETION/kestrel"
fi
if [[ -f "$ROOT/completions/_kestrel" ]]; then
  install -d "$ZSH_COMPLETION"
  install -m 0644 "$ROOT/completions/_kestrel" "$ZSH_COMPLETION/_kestrel"
fi
if [[ -f "$ROOT/completions/kestrel.fish" ]]; then
  install -d "$FISH_COMPLETION"
  install -m 0644 "$ROOT/completions/kestrel.fish" "$FISH_COMPLETION/kestrel.fish"
fi

echo "installed Kestrel to $PREFIX"
echo "  launcher   $BIN/kestrel"
echo "  engine     $LIB/bin/kestrel-core"
echo "  docs       $DOC"
if ! command -v kestrel >/dev/null 2>&1; then
  echo
  echo "note: $BIN is not on PATH; add it or use $BIN/kestrel"
fi
echo
echo "run: kestrel doctor"
