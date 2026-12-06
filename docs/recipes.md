# Recipes

A recipe is a JSON file describing a short pipeline. It exists so that a
repeatable job — trim, convert, thumbnail, loudness — can be reviewed and
versioned instead of living in someone's shell history.

```sh
kestrel recipe episode.json --var episode=ep07
kestrel recipe episode.json --dry-run        # print every engine command
kestrel recipe episode.json --keep-work      # keep intermediate files
```

## Schema

```json
{
  "name": "episode-delivery",
  "input": "masters/episode.mov",
  "vars": {
    "episode": "ep01",
    "loudness": "-16"
  },
  "steps": [
    { "op": "trim",    "start": "0:12", "end": "24:12", "output": "$work/cut.mov" },
    { "op": "convert", "preset": "web", "output": "out/$episode.mp4" },
    { "op": "audio",   "input": "$work/cut.mov", "normalize": true,
      "target_lufs": "$loudness", "output": "out/$episode.m4a" },
    { "op": "thumb",   "input": "$work/cut.mov", "at": "0:05",
      "output": "out/$episode.jpg" }
  ]
}
```

Top-level fields:

| Field | Meaning |
|---|---|
| `name` | Human label used in reports (a non-empty string) |
| `input` | Default input for the first step; resolved relative to the recipe |
| `output` | Default output for the final step when it omits `output` |
| `vars` | Default variables (text, a finite number or true/false); `--var key=value` overrides them |
| `steps` | Ordered list of operations (at least one) |

Unknown top-level fields are refused with the allowed list, so a misspelled
`output` or `vars` cannot be silently ignored.

Variables can be written `$name` or `${name}`. Names start with a letter or
underscore and contain only letters, digits and underscores; an invalid name
in the recipe or on `--var` is refused instead of being silently unusable.
A variable value must be text, a finite number or true/false: a nested object
or list would otherwise become its Python repr (such as `{'a': 1}`) inside a
path or engine argument, so it is refused before any step runs. `NaN` and
`Infinity` are refused too. Unknown variables are an error, not an empty
string. `--var` needs `NAME=VALUE`; a bare word is refused with the expected
form rather than being ignored. Relative paths in the
recipe are resolved against the
recipe file, not the caller's working directory, including `subtitle_file`.
Path fields (`input`, `output`, `subtitle_file` and per-step paths) and
string options such as `hw`, `flip` and `grid` must not be blank; omit a field
to use its default rather than setting it to an empty string. A recipe-level
`output` is the default destination for the final step; an explicit step
`output` wins. A NUL character (`\u0000`)
anywhere in the recipe is refused before any work starts: it cannot appear in
a file name or a process argument. Recipes are UTF-8 JSON; a UTF-8 BOM from a
Windows editor is accepted, but other encodings are refused with a clear
error.

`$work` is a fresh temporary directory, created for the run and removed at the
end unless `--keep-work` is passed. Intermediate files should go there. The
name is reserved: defining `work` at the top level, in `vars` or passing
`--var work=...` is refused, so cleanup can never remove a folder Kestrel did
not create.

Each step inherits the previous step's output as its input when `input` is
omitted. This makes simple chains short. A step never writes over a file that
existed before the run: the recipe input, the recipe JSON itself, every
per-step input and every external `subtitle_file` are protected, so a later
step cannot replace a source that an earlier step — or the other way around —
was told to read. Two steps also cannot name the same output: the second is
refused as "already written by an earlier step" rather than silently
replacing the first result. An `engine` step also refuses an output that resolves to its
own input, even when that intermediate file was created during the run.
Intermediate files belong in `$work`.

This protection is deliberately not relaxed on a second run: an intermediate
written to a stable path on the first run exists before the second, and the
later step that reads it makes it a protected source. Re-running such a recipe
unchanged therefore fails rather than silently overwriting the old
intermediate. Write intermediates under `$work` (or remove them yourself
before re-running) so every run starts clean; both hints are in the error.

## Operations

Each step is an object with an `op` and the fields that operation accepts.
Unknown fields are refused, so a misspelled option cannot be silently ignored
and leave the step running with a default. A field of the wrong JSON type also
fails with a hint showing the expected shape (`"quote the path as a JSON
string"`, `"use true or false without quotes"`, or a list example). A JSON
`null` means the field is absent, so its default applies: this covers strings,
numbers, booleans and lists (for example `"quality": null` is the normal
quality, and `"copy": null` keeps trim's stream-copy default). Numeric fields
must be finite numbers; an absurdly large value is refused with a clear
message instead of crashing the run.

Options the command line receives as text also accept a JSON number where that
is natural: `"start": 2.5`, `"target_bitrate": 128` or `"grid": 4` mean the
same as `"2.5"`, `"128k"`-style text and `"4"`. Booleans, lists and objects
are refused with a hint rather than passed to the engine as Python objects;
infinite numbers are refused too. A document nested thousands of levels
deep is refused as "nested too deeply": the recursive validation walks would
otherwise exhaust Python's recursion limit and print a traceback.

### `convert`

Every option from `kestrel convert` that makes sense in a pipeline is
available: `preset`, `quality`, `codec`, `crf`, `resolution`, `fps`,
`audio_codec`, `audio_bitrate`, `no_audio`, `start`, `end`, `duration`,
`target_size`, `target_bitrate`, `hw`, `loudnorm`, `loudnorm_target`,
`burn_subtitles`, `subtitle_file`, `subtitle_track`, `tonemap`, `rotate`,
`flip`, `speed`,
`metadata` (a list), `strip_metadata`, `faststart`, `two_pass`.

```json
{ "op": "convert", "preset": "social", "start": "0:10", "duration": "0:30",
  "output": "out/clip-vertical.mp4" }
```

### `trim`

`start`, `end`, `duration`, `copy` (default `true`), `preset`, `quality`,
`tonemap`. With `copy: false` the cut is frame-accurate and re-encoded;
`tonemap: true` converts an HDR source to SDR and needs `copy: false`.

### `audio`

`codec`, `bitrate`, `target_size`, `target_bitrate`, `normalize`, `target_lufs`,
`track`, `channels`, `sample_rate`, `start`, `end`, `duration`. A source with
several audio tracks uses track 1 unless `track` names another.

### `gif`

`start`, `end`, `duration`, `fps`, `width`, `colors`, `loop`, `tonemap`.
`tonemap: true` is required for HDR sources.

### `thumb`

`at`, `grid`, `every`, `width`, `smart`, `tonemap`. HDR sources need
`tonemap: true`.

Numeric `at` and `every` values are real times, not flags: `at: 0` grabs the
first frame, and `every: 0` is refused rather than silently replaced by a
default grid. A JSON `null` for a numeric field means "use the default" (for
example `"width": null` keeps the normal width); it is not passed to the
command as a missing number, and the same rule applies to every optional
field as described above. Fields that must be whole numbers (`crf`,
`width`, `colors`, `loop`, `channels`, `sample_rate`, `rotate`) refuse a
fraction such as `719.9` instead of silently truncating it.

### `engine`

An escape hatch: `args` is an argument list of strings or numbers with
`{input}` and optional `{output}` placeholders and `output` is required. If
`{output}` is used it
must be the final argument, because the atomic writer swaps that last path for
a temporary file; omit it and Kestrel appends the output itself. The command
is run through the same atomic writer, so a failure never leaves a partial
deliverable.

```json
{ "op": "engine",
  "args": ["-i", "{input}", "-c:v", "libx264", "-crf", "20"],
  "output": "out/raw.mp4" }
```

## Failure behaviour

Steps run in order and stop at the first failure. Each step is atomic, so
already-completed deliverables remain valid. `--dry-run` validates paths and
prints commands without writing anything. Warnings are not swallowed: when a
step has to drop chapter markers or per-track labels, the message is printed
during a normal run and attached to that step as `warnings` in `--json`
output. A dry run previews warnings whose loss is already known.

## Examples

See [examples/recipes](../examples/recipes) for:

- `web-delivery.json` — trim, web encode, poster frame.
- `social-pack.json` — vertical cut, square cut, two thumbnails.
- `archive-and-proxy.json` — HEVC archive plus a small review proxy.

The recipes read `examples/demo.mp4`, which is not shipped. Run
`examples/make-demo.sh` from the project root once to create it before trying
the examples.
