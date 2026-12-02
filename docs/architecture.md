# Architecture

Kestrel is a Python front-end over an unmodified-behaviour FFmpeg engine. Every
feature is built from four primitives: **probe**, **plan**, **run**, **report**.

```
CLI / Studio / Recipes
        │
        ▼
   ConvertOptions            intent (preset, quality, target, filters)
        │
        ▼
   build_plan()               validates input, chooses encoder and filters,
        │                     resolves output, constructs argv
        ▼
   Engine.run()               spawns kestrel-core, reads -progress pipe,
        │                     streams JSON events, captures the log tail
        ▼
   atomic write               temp file → fsync → rename
        │
        ▼
   summarize()                probe the result, add size/speed/quality facts
```

## Modules

| Module | Responsibility |
|---|---|
| `cli.py` | argparse tree, command handlers, friendly errors, banner |
| `convert.py` | planning, presets, filters, two-pass sizing, atomic execution |
| `commands.py` | trim, gif, thumb, audio, concat, batch, watch, compare, bench |
| `recipe.py` | JSON pipeline loader and executor |
| `presets.py` | frozen preset definitions and container/codec validation |
| `engine.py` | engine discovery, capability probes, progress parsing, errors |
| `probe.py` | metadata extraction and playback-compatibility notes |
| `progress.py` | bar / plain / JSON reporters and ETA smoothing |
| `studio.py` | local HTTP server, job queue, upload/download API |
| `ui.py` | terminal banner and small presentation helpers |
| `config.py` | TOML defaults in `~/.config/kestrel/config.toml` |
| `completion.py` | bash, zsh and fish scripts generated from command lists |
| `explain.py` | FFmpeg argv → plain-English explanation |

Everything outside `engine.py` is engine-agnostic. If a binary accepts the
FFmpeg CLI and writes `-progress` key/value pairs, Kestrel can drive it.

## Plan first

`build_plan()` never runs the engine. It returns:

- `commands`: one argv list, or two for a two-pass encode
- `weights`: how progress is split across passes
- `output`: the final path
- `duration_us`: expected output duration, used for ETA
- `headline` and `details`: the human explanation
- `cleanup`: two-pass log files to remove
- `target_bytes`: used to verify a size target

This makes `--dry-run` exact, `--explain` honest, and tests fast: assert on the
plan instead of encoding a file.

## Progress

The engine is invoked with `-progress pipe:1 -nostats`. Kestrel parses
`out_time_us`, `speed`, `fps` and `progress=end`, then:

- renders a bar with ETA on a TTY,
- prints 10% milestones in a pipe,
- or emits newline-delimited JSON events (`start`, `progress`, `done`) for
  dashboards.

Two-pass encodes map each pass onto a slice of one bar (45% / 55%) so the user
sees a single job, not two.

## Atomic outputs

For every command that writes a deliverable:

1. Build the command with a unique sibling temp path.
2. Run the engine.
3. Check the temp file exists and is non-empty.
4. `Path.replace()` onto the destination.

If the engine fails, is interrupted, or produces nothing, the temp file is
removed and the destination is untouched. Existing destinations are refused
before any work starts unless `--force` is set.

## Engine discovery

Order: `$KESTREL_ENGINE`, `bin/kestrel-core`, `vendor/kestrel-core`,
`kestrel-core` on `PATH`, then an `ffmpeg` fallback. The probe follows the same
pattern with `$KESTREL_PROBE` and `kestrel-probe`/`ffprobe`.

`doctor` probes the engine once for encoders (`-encoders`), filters
(`-filters`), version, and hardware encoders. The results are cached per
process.

## Error model

Expected failures raise `KestrelError(message, hint, code)`. The CLI prints one
line plus a hint and never a traceback. `--verbose` adds the last lines of the
engine log. Unexpected exceptions are left alone so bugs remain debuggable.

## Studio

`studio.py` uses `http.server.ThreadingHTTPServer` and one worker thread for
encode jobs. The page is a single HTML file with inline CSS/JS; no external
requests. Uploads are capped at 8 GiB and restricted to a media/subtitle
extension allowlist. Job state lives in memory; outputs are written to the
selected folder.

## Why Python

The front-end is deliberately dependency-free and readable. Startup is a few
tens of milliseconds, the same code runs on any Linux with Python 3.9+, and a
distributor can audit every flag Kestrel builds. The heavy lifting stays in
the engine, where it belongs.

## Testing

- Unit tests cover parsing, presets, config, completion, planning and filters.
- End-to-end tests generate a tiny synthetic clip with the engine, then run
  convert, trim, gif, thumb, audio, batch, compare and recipe against it.
- A `--dry-run` regression test asserts exact argv for critical presets.
