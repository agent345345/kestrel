# Presets

Presets are opinionated recipes: container, codec, quality numbers, audio,
resolution policy and muxing flags in one short name. They are the main reason
Kestrel commands are shorter than their FFmpeg equivalents.

```sh
kestrel presets               # list, grouped by intent
kestrel presets web           # explain one
kestrel presets --json        # machine-readable catalogue
```

Quality is a second axis: `--quality high` (bigger, cleaner), `balanced`
(default), or `small` (smaller, more artefacts).

## Delivery

| Preset | Container | Video | Audio | Cap | CRF high/balanced/small |
|---|---|---|---|---|---|
| `web` | `.mp4` | H.264 High | AAC 160k | 1920×1080 | 19 / 22 / 26 |
| `web-4k` | `.mp4` | H.264 High | AAC 192k | 3840×2160 | 18 / 21 / 25 |
| `social` | `.mp4` | H.264 High | AAC 128k | 1080×1920 crop | 20 / 23 / 27 |
| `square` | `.mp4` | H.264 High | AAC 128k | 1080×1080 crop | 20 / 23 / 27 |
| `mobile` | `.mp4` | H.264 Main | AAC 96k | 1280×720 | 23 / 26 / 29 |
| `preview` | `.mp4` | H.264 Main | AAC 96k | 1280×720 | 24 / 28 / 32 |

All delivery presets set `yuv420p` and `+faststart`. `social` and `square`
fill the frame from the centre; pass `--resolution WxH` to choose a different
exact size.

`preview` uses the `veryfast` encoder preset and is meant for review links, not
for masters.

## Archive

| Preset | Container | Video | Audio | Notes |
|---|---|---|---|---|
| `archive` | `.mkv` | HEVC (libx265) | FLAC | CRF 18 / 20 / 23, metadata preserved |
| `archive-h264` | `.mkv` | H.264 High | FLAC | CRF 15 / 18 / 21, maximum compatibility |
| `cinema` | `.mov` | ProRes 422 | PCM s16le | qscale 6 / 9 / 12, editing master |
| `hdr` | `.mkv` | HEVC 10-bit | FLAC | HDR10 metadata, CRF 17 / 20 / 24 |

`archive` and `hdr` use `-x265-params log-level=error` so a successful run is
quiet. `hdr` sets `hdr10=1` and `yuv420p10le`; use it for HDR sources. It
refuses an SDR source, and it refuses `--tonemap` because that would label SDR
pictures as HDR10. To flatten to SDR, choose an SDR preset and pass
`--tonemap`.

## Codec experiments

| Preset | Container | Video | Audio | CRF high/balanced/small |
|---|---|---|---|---|
| `av1` | `.mp4` | libaom AV1 | AAC 128k | 28 / 32 / 38 |
| `vp9` | `.webm` | libvpx VP9 | Opus 128k | 30 / 34 / 40 |

AV1 is slow but small; `--quality small` is a useful first pass, and
`kestrel bench` will tell you how slow on this machine. VP9 + Opus is the
royalty-free web pair.

## Audio and images

| Preset | Container | Codec | Default |
|---|---|---|---|
| `audio` | `.ogg` | Opus | 128k |
| `podcast` | `.mp3` | LAME MP3 | 128k |
| `gif` | `.gif` | palette GIF | 12 fps, 720 px wide |
| `thumbnail` | `.jpg` | MJPEG | frame at 10% |

`kestrel audio` and `kestrel gif` expose the same recipes with more knobs; the
`convert` presets are for the one-liner.

## auto

`auto` looks at the output extension first, then the input:

- HDR video (and no `--tonemap`) written to `.mkv`, `.mp4`, `.m4v`, `.mov`,
  `.ts` or `.m2ts` → `hdr`. Other extensions keep the SDR preset named below
  and ask for an explicit `--tonemap`.
- `.webm` → `vp9`, `.mkv` → `archive`, `.mov` → `web`, `.mp3` → `podcast`,
  `.m4a` → `podcast`, `.wav`/`.flac`/`.opus`/`.ogg`/`.aac`/`.mka` → `audio`,
  `.gif` → `gif`, `.jpg`/`.png`/`.webp` → `thumbnail`.
- No video stream → `audio`.
- Portrait (ratio < 0.85) → `social`, square (0.95–1.05) → `square`.
- Otherwise → `web`.

Each input in a batch is resolved independently.

## Aliases

`webm`→`vp9`, `hevc`/`h265`→`archive`, `mp3`→`podcast`, `opus`→`audio`,
`jpg`/`still`→`thumbnail`, `reels`/`shorts`→`social`, `draft`→`preview`,
`4k`→`web-4k`.

## Adding a preset

Presets live in `kestrel/presets.py` as frozen dataclasses. Add an entry to
`PRESETS`, choose a category, and add a container compatibility entry if the
muxer is new. Then add a test that builds the plan with `--dry-run`.
