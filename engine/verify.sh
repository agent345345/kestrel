#!/usr/bin/env bash
# Verify that the bundled engine and probe are present, branded and capable.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENGINE="${KESTREL_ENGINE:-$ROOT/bin/kestrel-core}"
PROBE="${KESTREL_PROBE:-$ROOT/bin/kestrel-probe}"

fail=0
check() {
  if "$@" >/dev/null 2>&1; then
    return 0
  fi
  echo "FAIL: $*" >&2
  fail=1
}

echo "engine  $ENGINE"
"$ENGINE" -version 2>&1 | head -2
echo
echo "probe   $PROBE"
"$PROBE" -version 2>&1 | head -1
echo

"$ENGINE" -version 2>&1 | grep -q 'Kestrel Media Engine' \
  || { echo "FAIL: engine banner is not Kestrel" >&2; fail=1; }
"$ENGINE" -version 2>&1 | grep -q '(FFmpeg 7.0.2 core)' \
  || { echo "FAIL: FFmpeg attribution missing" >&2; fail=1; }
"$PROBE" -version 2>&1 | grep -q 'Kestrel Probe' \
  || { echo "FAIL: probe banner is not Kestrel" >&2; fail=1; }

encoders="$("$ENGINE" -hide_banner -encoders 2>/dev/null)"
for name in libx264 libx265 libaom-av1 libvpx-vp9 aac libopus flac prores_ks; do
  grep -q " $name " <<<"$encoders" || { echo "FAIL: missing encoder $name" >&2; fail=1; }
done

filters="$("$ENGINE" -hide_banner -filters 2>/dev/null)"
for name in libvmaf loudnorm subtitles zscale palettegen; do
  grep -q " $name " <<<"$filters" || { echo "FAIL: missing filter $name" >&2; fail=1; }
done

if [[ $fail -eq 0 ]]; then
  echo "OK: engine and probe look healthy."
fi
exit $fail
