# Engine source bundle

This directory documents the source behind the bundled **Kestrel Media
Engine v2.0** and **Kestrel Probe v2.0**. The release also publishes a
`kestrel-2.0.0-corresponding-source.tar.gz` archive containing this whole
source tree plus the unmodified upstream FFmpeg release.

## What the binaries are

`bin/kestrel-core` and `bin/kestrel-probe` in the release tarball are the
FFmpeg 7.0.2 static Linux x86-64 build (johnvansickle.com lineage, the same
build used by the Aurora project), with only the embedded program-identity
banners changed:

| Original | Kestrel | Bytes |
|---|---|---|
| `Aurora Media Engine 1.0.0` | `Kestrel Media Engine v2.0` | 25 |
| `Aurora Probe 1.0.0` | `Kestrel Probe v2.0` | 18 |

Both replacements are equal-length byte edits. No codec, filter, muxer,
rate-control or container code was modified. The `-version` output still
credits FFmpeg and the FFmpeg developers.

## What the source bundle contains

- `engine/upstream/ffmpeg-7.0.2.tar.xz` — unmodified upstream FFmpeg 7.0.2
  source, exactly as published at <https://ffmpeg.org/releases/ffmpeg-7.0.2.tar.xz>
  (10,795,332 bytes, SHA-256
  `8646515b638a3ad303e23af6a3587734447cb8fc0a0c064ecdb8e95c4fd8b389`).
- The complete Kestrel front-end source at this release: `kestrel/`, `docs/`,
  `tests/`, packaging, completions, brand assets and examples.
- `engine/README.md` — the static build configuration and verification steps.
- `engine/verify.sh` — checks the shipped engine and probe identities.
- `tools/rebrand_engine.py` — reproduces the exact banner change.
- `NOTICE`, `LICENSE` and `CONTRIBUTORS.md`.

## Rebuilding

The shipped engine is a static build with many third-party libraries enabled;
the exact binary is not bit-for-bit reproducible without the same library
snapshots and toolchain. To rebuild a functionally equivalent engine:

1. Unpack `engine/upstream/ffmpeg-7.0.2.tar.xz`.
2. Configure with the flags recorded in `engine/README.md`, providing the
   matching third-party libraries.
3. Build `ffmpeg` and `ffprobe`.
4. Run `tools/rebrand_engine.py` on each binary and place the results at
   `bin/kestrel-core` and `bin/kestrel-probe`.
5. Run `engine/verify.sh` and the Kestrel test suite.

Kestrel uses only the stable FFmpeg CLI contract, so a distribution FFmpeg can
also be used directly with `KESTREL_ENGINE` and `KESTREL_PROBE`.

## Third-party libraries

The static build links, among others: libx264, libx265, libvpx, libaom,
libdav1d, libopus, libvorbis, libmp3lame, libass, libfreetype, libgnutls,
libsrt, libzimg, libvidstab, libwebp, libtheora and libspeex. Each retains its
own copyright and licence; their upstream projects publish the corresponding
source. If you need a specific third-party source snapshot used by the shipped
static build and cannot obtain it upstream, open an issue in the Kestrel
repository and we will provide it.

## Licence

FFmpeg is licensed under the GNU General Public License v3 for this build
because GPL components are enabled. The Kestrel front-end is GPL-3.0-or-later.
See `../NOTICE` and `../LICENSE`. FFmpeg is a trademark of the FFmpeg project;
Kestrel is independent.
