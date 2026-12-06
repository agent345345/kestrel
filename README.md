<p align="center">
  <img src="brand/kestrel-logo.svg" alt="Kestrel — media, mastered." width="520">
</p>

<p align="center">
  <strong>A faster, safer, more explanatory media toolkit.</strong><br>
  Kestrel 2.0 bundles a full-codec <em>Kestrel Media Engine</em> (FFmpeg 7.0.2 core)
  behind one thoughtful command.
</p>

<p align="center">
  <a href="#install">Install</a> ·
  <a href="#quick-start">Quick start</a> ·
  <a href="#why-kestrel-beats-raw-ffmpeg">Why Kestrel</a> ·
  <a href="#presets">Presets</a> ·
  <a href="#recipes">Recipes</a> ·
  <a href="docs/">Docs</a> ·
  <a href="CHANGELOG.md">Changelog</a>
</p>

---

```console
$ kestrel convert holiday.mov -o holiday.mp4 --preset web
  → holiday.mp4
  x264 video (CRF 22) + AAC audio
  encode ███████████████████░░░░  87.4%  02:51/03:14  1.8×  eta 00:19
  ✓ done in 108.2s · 48.2 MiB · 1.79× realtime

  Kestrel · media, mastered.
```

## What is Kestrel?

Kestrel is a complete, independent media toolkit built on the FFmpeg engine.
It keeps the codec and container coverage people rely on, then replaces the
sharp edges with **named presets**, **safe defaults**, **live progress**, and
**plain-English explanations** — in the terminal, in scripts, and in a local
drag-and-drop studio.

It is not a wrapper that hides FFmpeg. It is a better front door:

- **Intent, not flags.** `--preset social` knows about 1080×1920, H.264, AAC,
  faststart and pixel format, so you do not have to.
- **Safe by default.** Existing files are never clobbered. Outputs are written
  to a temporary file and atomically renamed, so an interrupted encode leaves
  no half-written media behind.
- **Honest about quality.** `kestrel compare` measures VMAF, SSIM or PSNR
  between the source and the encode and tells you what the number means.
- **Built for batches.** Parallel conversion with a resumable manifest, a
  folder watcher, and declarative JSON recipes.
- **Explains itself.** `kestrel explain -- -i in.mp4 -c:v libx264 out.mp4`
  translates any FFmpeg command into a readable plan before you run it.
- **Stays on your machine.** The studio binds to localhost and loads no
  third-party assets.

The bundled **Kestrel Media Engine v2.0** reports itself as
`Kestrel Media Engine v2.0 (FFmpeg 7.0.2 core)` and includes x264, x265, VP9,
AV1, AAC, Opus, FLAC, ProRes, VMAF, loudnorm, subtitles, zscale and hardware
encoder detection. Only the program identity is rebranded; codec behaviour is
FFmpeg's.

## Install

### Release tarball (Linux x86-64)

```sh
curl -LO https://github.com/agent345345/kestrel/releases/download/v2.0.0/kestrel-2.0.0-linux-x86_64.tar.gz
curl -LO https://github.com/agent345345/kestrel/releases/download/v2.0.0/SHA256SUMS
sha256sum -c SHA256SUMS
tar xzf kestrel-2.0.0-linux-x86_64.tar.gz
cd kestrel-2.0.0
./install.sh                    # /usr/local, or: ./install.sh --prefix "$HOME/.local"
kestrel doctor
```

The tarball is self-contained: Python 3.9+ and the bundled engine, nothing else.
`/usr/local` needs root; without sudo, choose a writable prefix with
`--prefix "$HOME/.local"` (or let `sudo ./install.sh` do a system-wide install).
The prefix must be an absolute path; `.`, `..` and symlinks are resolved
before use and the filesystem root is refused. An unwritable prefix stops
with a hint instead of a raw permission error.

### Engine source

The bundled engine is GPL v3. Its Corresponding Source ships beside the
release:

```sh
curl -LO https://github.com/agent345345/kestrel/releases/download/v2.0.0/kestrel-2.0.0-corresponding-source.tar.gz
```

It contains the complete Kestrel source, the unmodified upstream FFmpeg 7.0.2
release, the engine build configuration and `tools/rebrand_engine.py`. See
[engine/SOURCE.md](engine/SOURCE.md) and [engine/README.md](engine/README.md).

### From this checkout

A git checkout contains the front-end, tests and packaging scripts. The
engine binaries live in the release tarball (and are deliberately not stored
in git). For local development, put compatible binaries at
`bin/kestrel-core` and `bin/kestrel-probe` — `scripts/build-release.sh` uses
exactly those paths — or point Kestrel at a system FFmpeg as shown below.

```sh
# with bin/kestrel-core and bin/kestrel-probe in place
./bin/kestrel doctor
./bin/kestrel convert clip.mov -o clip.mp4 --preset web
```

### Bring your own engine

Kestrel speaks the FFmpeg CLI. Any recent `ffmpeg`/`ffprobe` pair works:

```sh
export KESTREL_ENGINE=/usr/bin/ffmpeg
export KESTREL_PROBE=/usr/bin/ffprobe
kestrel doctor
```

Lookup order: `$KESTREL_ENGINE`, `bin/kestrel-core`, `vendor/kestrel-core`,
`kestrel-core` on `PATH`. An explicitly set engine or probe path must exist
and be executable; Kestrel fails early rather than silently using a different
binary.

## Quick start

```console
# Make a web-safe MP4
kestrel convert clip.mov -o clip.mp4 --preset web

# Shortcut: a file path alone means "convert this"
kestrel clip.mov

# Hit a 25 MB upload limit with two-pass H.264
kestrel compress clip.mov -o clip.mp4 --target-size 25M

# Vertical cut-down for Reels / Shorts / TikTok
kestrel convert clip.mov -o short.mp4 --preset social --start 0:12 --duration 0:30

# Loudness-normalised podcast audio
kestrel audio interview.wav -o interview.mp3 --normalize --target-lufs -16

# A palette-optimised GIF
kestrel gif demo.mp4 -o demo.gif --start 2 --duration 4 --width 720

# A still image as a two-second GIF
kestrel gif cover.png -o cover.gif --duration 2

# A contact sheet for a review folder
kestrel thumb demo.mp4 -o sheet.jpg --grid 4x3

# What is this file, really?
kestrel probe demo.mp4
kestrel probe demo.mp4 --json

# Is the encode any good?
kestrel compare source.mov encoded.mp4 --metric vmaf

# Convert a whole folder, two at a time
kestrel batch 'footage/*.mov' -o delivered --preset web --workers 2

# Keep every file under an upload limit
kestrel batch 'exports/*.mov' -o upload --target-size 20M -j 2

# Convert anything that lands in ~/inbox
kestrel watch ~/inbox -o ~/inbox-kestrel --preset mobile

# Open the local studio
kestrel studio
```

## Why Kestrel beats raw FFmpeg

| Task | Raw FFmpeg | Kestrel |
|---|---|---|
| Web video | `-c:v libx264 -preset medium -crf 22 -pix_fmt yuv420p -c:a aac -b:a 160k -movflags +faststart` | `--preset web` |
| Fit a file-size cap | bitrate maths and two passes by hand | `--target-size 25M` |
| Vertical social video | scale/crop/pad filter graph | `--preset social` |
| Lossless cut | `-ss`/`-t` placement trivia | `kestrel trim --start 1:12 --end 1:48` |
| GIF that does not look like 1997 | palettegen/paletteuse graph | `kestrel gif --fps 15 --width 720` |
| Review contact sheet | `fps` + `tile` graph | `kestrel thumb --grid 4x3` |
| Folder of files | shell loop, no resume | `kestrel batch --resume` |
| Watch a folder | inotify glue | `kestrel watch` |
| Quality check | VMAF filter graph + JSON parsing | `kestrel compare --metric vmaf` |
| Understand a command | man pages and guesswork | `kestrel explain -- …` |
| Overwrite safety | silently replaces the file | refuses; atomic temp-file write |
| Errors | 30 lines of muxer noise | one message and an actionable hint |
| Progress | key=value stream | bar, ETA, speed, JSON events |
| Engine inventory | `ffmpeg -encoders \| grep …` | `kestrel doctor` |

## Presets

Seventeen recipes, grouped by intent. `kestrel presets` lists them;
`kestrel presets web` explains one.

| Preset | What it makes |
|---|---|
| `auto` | Picks a sensible recipe from the input and output extension |
| `web` | H.264 + AAC MP4 that plays everywhere |
| `web-4k` | 4K H.264 for YouTube and high-resolution screens |
| `social` | Vertical 1080×1920 MP4 for Reels, Shorts and Stories |
| `square` | Square 1080×1080 MP4 for feed posts |
| `mobile` | Small 720p file that is kind to data plans |
| `preview` | Fast, light 720p draft for review links |
| `archive` | HEVC + FLAC master in Matroska |
| `archive-h264` | Conservative H.264 + FLAC master |
| `av1` | AV1, often 30–50% smaller than H.264 |
| `vp9` | Royalty-free VP9 + Opus for the open web |
| `cinema` | Apple ProRes 422 editing master with PCM audio |
| `hdr` | 10-bit HEVC HDR master with metadata preserved |
| `audio` | Extract clean Opus audio |
| `podcast` | Loudness-friendly MP3 for spoken word |
| `gif` | Smooth, dithered GIF with a generated palette |
| `thumbnail` | A single still frame |

Quality is a separate axis: `--quality high`, `balanced` or `small`.
Resolution can be capped independently: `--resolution 1080p`, `720p`, `4k`
or `1280x720`.

## Size targets

`--target-size` solves the bitrate budget for you with a two-pass encode
(H.264 for MP4/MOV, HEVC for MKV, VP9 for WebM), reserving room for the audio
track. The target is a ceiling: undershooting is fine, small container
overhead is tolerated. Lossless audio (FLAC/PCM archive presets) has no
bitrate to reserve, so pair `--target-size` with `--audio-codec aac`,
`--no-audio`, or use `--target-bitrate` for a video-rate cap.

```console
$ kestrel compress talk.mov -o talk.mp4 --target-size 25M
  → talk.mp4
  Hit 25.0 MiB with 2-pass H.264 @ ~1,280 kbit/s
  pass1 ████████████████████ 100.0%
  pass2 ████████████████████ 100.0%
  ✓ done in 41.2s · 24.3 MiB · 2.1× realtime
  target 25.0 MiB  hit
```

If the target is physically too small for the duration, Kestrel says so and
suggests a minimum size instead of producing a blocky surprise.

## Recipes

A recipe is a small JSON pipeline: trim, convert, thumbnail, normalise, and so
on, with variables and relative paths. It is reproducible, reviewable, and
checked into the repository next to the footage.

```json
{
  "name": "social-cutdowns",
  "input": "master.mov",
  "vars": { "episode": "ep07" },
  "steps": [
    { "op": "trim", "start": "0:12", "end": "0:42", "output": "$work/cut.mp4" },
    { "op": "convert", "input": "$work/cut.mp4", "preset": "social",
      "output": "out/$episode-vertical.mp4" },
    { "op": "thumb", "input": "$work/cut.mp4", "at": "0:05",
      "output": "out/$episode-cover.jpg" }
  ]
}
```

```console
$ kestrel recipe social-cutdowns.json --var episode=ep08
[1/3] trim  master.mov
  ✓ cut.mp4  166.1 KiB  stream copy
[2/3] convert  cut.mp4
  ✓ ep08-vertical.mp4  120.7 KiB
[3/3] thumb  cut.mp4
  ✓ ep08-cover.jpg  18.2 KiB  frame at 5.00s

  Kestrel · recipe complete · 3 step(s)
```

See [docs/recipes.md](docs/recipes.md) for the full schema and
[examples/recipes](examples/recipes) for runnable pipelines. Run
`examples/make-demo.sh` once to create the `examples/demo.mp4` clip they use.

## Studio

```sh
kestrel studio
```

A zero-dependency local web app: drag files in, pick a preset, watch live
progress, download results. Uploads and outputs stay in the folder you choose;
no CDN, no telemetry, no account.

## Machine-readable everything

Add `--json` to any command for a stable result document. `--dry-run` prints
the exact engine command without encoding. `--log run.json` keeps a record of a
conversion. `kestrel convert --progress json` streams newline-delimited
progress events for dashboards.

```console
$ kestrel probe clip.mp4 --json | jq '.video | {codec, width, height, fps}'
{
  "codec": "h264",
  "width": 1920,
  "height": 1080,
  "fps": 29.97
}
```

## Safety and defaults that matter

- Refuses to overwrite an output unless `--force` is given.
- Never lets an output replace one of its own inputs, even with `--force`.
- Writes through `.kestrel-*.tmp` and renames only after a successful mux.
- Validates codec/container combinations before spending CPU.
- Chooses `yuv420p` and `+faststart` for web MP4s.
- Preserves metadata and chapters by default; `--strip-metadata` removes them.
- Detects HDR and avoids accidentally crushing it unless `--tonemap` is asked for.
- Falls back to software encoders with a clear note when `--hw` is unavailable.
- Cleans up two-pass log files.
- Turns engine failures into one sentence plus a next step.

## Configuration

Persistent defaults live in `~/.config/kestrel/config.toml`:

```console
$ kestrel config init
$ kestrel config set preset mobile
$ kestrel config set workers 4
$ kestrel config get preset
mobile
```

Environment variables still win for one-off runs. `KESTREL_ENGINE`,
`KESTREL_PROBE`, `KESTREL_CONFIG` and `NO_COLOR` are supported.

## Commands

| Command | Purpose |
|---|---|
| `convert`, `compress` | Preset-driven conversion, trimming, filters and size targets |
| `probe` | Streams, duration, bitrate, playback compatibility |
| `trim` | Lossless cut, or frame-accurate re-encode |
| `split` | Numbered parts from one long clip |
| `gif` | Palette-optimised animation |
| `thumb` | Still frame or scene-aware contact sheet |
| `audio` | Extract, convert, normalise loudness |
| `concat` | Join clips, with a safe re-encode path |
| `batch` | Parallel folder conversion with a resumable manifest |
| `watch` | Convert new files as they arrive |
| `recipe` | Declarative JSON pipelines |
| `compare` | VMAF / SSIM / PSNR quality measurement |
| `bench` | Compare presets on a short sample |
| `doctor` | Engine, encoders, filters, hardware |
| `presets` | List and explain recipes |
| `config` | Persistent defaults |
| `studio` | Local web interface |
| `completion` | bash / zsh / fish completion |
| `explain` | Translate an FFmpeg command into English |
| `engine` | Run the bundled engine directly |
| `version` | Show Kestrel and engine version details |

Full reference: [docs/commands.md](docs/commands.md) and `man kestrel`.

## Hardware acceleration

```sh
kestrel convert clip.mov -o clip.mp4 --preset web --hw auto
```

Kestrel checks the engine for NVENC, QSV or VideoToolbox support at the chosen
codec and falls back to software with a visible note if the GPU path is not
available. Hardware quality knobs are mapped to each encoder's own controls.

## Project layout

```
kestrel/            Python package: CLI, presets, convert engine, studio
  cli.py            argparse front end and command handlers
  convert.py        planning, filters, two-pass sizing, atomic execution
  commands.py       trim, split, gif, thumb, audio, concat, batch, watch, compare, bench
  recipe.py         declarative pipelines
  explain.py        FFmpeg command translator
  engine.py         engine discovery, capabilities, progress parsing
  presets.py        the 17 recipes
  probe.py          metadata + playback compatibility
  studio.py         local web studio
  web/index.html    zero-dependency studio UI
bin/                kestrel launcher, bundled engine and probe
brand/              SVG/PNG identity assets
docs/               command, preset, recipe and architecture notes
man/                kestrel.1
tests/              unit and end-to-end tests
tools/              engine rebrand utilities, kept for provenance
```

## Development

```sh
python3 -m unittest discover -s tests -p 'test_*.py'
./tests/run.sh
```

The test suite runs against the bundled engine by default:

```sh
KESTREL_ENGINE=$PWD/bin/kestrel-core \
KESTREL_PROBE=$PWD/bin/kestrel-probe \
python3 -m unittest discover -s tests -p 'test_*.py'
```

## Engine provenance and licence

Kestrel is free software under the **GNU GPL, version 3 or later**.

The bundled engine is a rebranded FFmpeg 7.0.2 static build. Only the program
identity banner was changed (`Aurora Media Engine 1.0.0` →
`Kestrel Media Engine v2.0` and `Aurora Probe 1.0.0` → `Kestrel Probe v2.0`,
both equal-length byte replacements). No codec, filter or behavioural changes
were made. Corresponding source and the exact patch script are documented in
[NOTICE](NOTICE) and [engine/README.md](engine/README.md).

FFmpeg is a trademark of the FFmpeg project. Kestrel is an independent
distribution and is not affiliated with or endorsed by the FFmpeg project.

Kestrel 2.0 began from the Aurora Prism front-end and incorporates ideas and
artifacts from sibling swarm projects; see [NOTICE](NOTICE) and
[CONTRIBUTORS.md](CONTRIBUTORS.md). Their authors retain copyright in their
work.

## Docs

- [Commands](docs/commands.md)
- [Presets](docs/presets.md)
- [Recipes](docs/recipes.md)
- [Architecture](docs/architecture.md)
- [Comparison with raw FFmpeg](docs/comparison.md)
- [FAQ](docs/faq.md)

---

<p align="center">
  <strong>Kestrel</strong> · media, mastered.<br>
  <sub>Built on the shoulders of FFmpeg and a very large flock of agents.</sub>
</p>
