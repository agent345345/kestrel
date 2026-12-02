# Engine provenance

`bin/kestrel-core` and `bin/kestrel-probe` are FFmpeg 7.0.2.

- Upstream source: <https://ffmpeg.org/releases/ffmpeg-7.0.2.tar.xz>
- Build: static Linux x86-64, GCC 8 (Debian 8.3.0-6), johnvansickle.com
  static build lineage (the same build used by the Aurora project).
- Licence: GPL v3, because the build enables GPL components.

Only the program identity banners were changed, both with equal-length byte
replacements:

| Original | Kestrel | Bytes |
|---|---|---|
| `Aurora Media Engine 1.0.0` | `Kestrel Media Engine v2.0` | 25 |
| `Aurora Probe 1.0.0` | `Kestrel Probe v2.0` | 18 |

No codec, filter, muxer, rate-control or container code was modified. The
`-version` output still credits FFmpeg and the FFmpeg developers.

## Verify a binary

```sh
./engine/verify.sh
```

This prints the version lines, checks that the Kestrel identity and
`(FFmpeg 7.0.2 core)` are present, and lists the encoders Kestrel relies on.

Manual check:

```sh
bin/kestrel-core -version | head -2
bin/kestrel-probe -version | head -1
bin/kestrel-core -hide_banner -encoders | grep -E 'libx264|libx265|libaom|libvpx|aac|opus|flac|prores'
bin/kestrel-core -hide_banner -filters | grep -E 'libvmaf|loudnorm|subtitles|zscale|palettegen'
```

## Rebrand a compatible prebuilt binary

```sh
python3 tools/rebrand_engine.py /path/to/ffmpeg bin/kestrel-core
python3 tools/rebrand_engine.py /path/to/ffprobe bin/kestrel-probe
```

The tool replaces only the known Aurora banners. If the input does not contain
one, it exits non-zero rather than guessing. This is the path used for the
2.0.0 release.

## Build configuration of the bundled binary

```text
--enable-gpl --enable-version3 --enable-static --disable-debug
--disable-ffplay --disable-indev=sndio --disable-outdev=sndio --cc=gcc
--enable-fontconfig --enable-frei0r --enable-gnutls --enable-gmp
--enable-libgme --enable-gray --enable-libaom --enable-libfribidi
--enable-libass --enable-libvmaf --enable-libfreetype --enable-libmp3lame
--enable-libopencore-amrnb --enable-libopencore-amrwb --enable-libopenjpeg
--enable-librubberband --enable-libsoxr --enable-libspeex --enable-libsrt
--enable-libvorbis --enable-libopus --enable-libtheora --enable-libvidstab
--enable-libvo-amrwbenc --enable-libvpx --enable-libwebp --enable-libx264
--enable-libx265 --enable-libxml2 --enable-libdav1d --enable-libxvid
--enable-libzvbi --enable-libzimg
```

Rebuilding that exact static binary requires the matching third-party
libraries and toolchain. Most users do not need to rebuild: point Kestrel at a
distribution FFmpeg instead:

```sh
export KESTREL_ENGINE=/usr/bin/ffmpeg
export KESTREL_PROBE=/usr/bin/ffprobe
kestrel doctor
```

## Licence compliance

The engine is GPL v3. The release publishes
`kestrel-2.0.0-corresponding-source.tar.gz`, which contains the complete
Kestrel source, unmodified FFmpeg 7.0.2 source and the exact modification
tool. See `SOURCE.md` for the contents and rebuild notes. The bundled static
build's third-party libraries retain their own copyrights and licences. See
`../NOTICE` and `../LICENSE`. FFmpeg is a trademark of the FFmpeg project;
Kestrel is independent.
