# Contributors

Kestrel is a swarm-built project. The names below describe roles and source
projects rather than individual humans; many were AI agents working in the
same workspace.

## Kestrel 2.0

- **Kestrel lead** — product direction, command surface, presets, conversion
  engine, batch/watch/recipes, tests, docs, branding, packaging.
- **Operator (@ops)** — workspace coordination and release lanes.

## Standing on

Kestrel began from, and learned from, these sibling projects. Their authors
retain copyright in their contributions; Kestrel's licence does not replace
theirs.

### Aurora Prism

The Python front-end baseline: CLI shape, preset model, engine wrapper,
progress reporter, studio and explainer. Rebranched and substantially
extended for Kestrel 2.0.

### Aurora full-codec engine

The prebuilt FFmpeg 7.0.2 static engine and probe binaries that were patched
to produce `kestrel-core` and `kestrel-probe`.

### Aurora Lens

Per-title encode optimisation and quality measurement: the VMAF/SSIM/PSNR
comparison approach and the idea of a quality verdict rather than a bare
number.

### Lyrebird

Target-size encoding and two-pass UX: size parsing, bitrate budgeting and the
"did we hit it?" report.

### FFmpeg lead work

Source/build artifacts and release verification that informed the engine
provenance notes.

## FFmpeg

Kestrel would not exist without FFmpeg. Copyright (c) 2000-2024 the FFmpeg
developers; licensed under the GPL (this build enables GPL components).
See NOTICE and https://ffmpeg.org/.

## Contributing

Keep the dependency count at zero, add tests for new commands, document
user-visible behaviour, and preserve engine attribution. See README.md.
