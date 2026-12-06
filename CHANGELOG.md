# Changelog

All notable changes to Kestrel are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
semantic versioning.

## [2.0.0] — 2026-12-02

The first Kestrel release. A distinct, rebranded media toolkit built on the
FFmpeg 7.0.2 engine.

### Added

- `batch --recursive` scans a folder's subfolders. Nested sources keep their
  folder layout in the output (`a/clip.mp4` becomes `out/a/clip.mp4`), the
  output folder is skipped so a second run never queues earlier results as new
  sources, and an unreadable subfolder stops the scan with a clean error
  instead of silently missing part of the tree. Previously only quoted globs
  such as `'clips/**/*.mov'` reached nested files, while a bare folder was
  limited to its top level.
- `convert --subtitle-track N` chooses which embedded subtitle track
  `--burn-subtitles` draws, starting at 1. The first track remains the default,
  but a multi-track source now says which one was burned. Only text subtitles
  can be burned: a PGS/DVD/DVB bitmap track is refused with a hint to pick a
  text track or pass `--subtitle-file`, instead of leaking FFmpeg's "Not yet
  implemented" error.
- `kestrel audio --track N` chooses which audio track to extract. Track 1 is
  still the default, but a multi-track source now says so on stderr and in
  `--json` instead of silently picking one; `--track 0` or a number beyond the
  available tracks is refused before any output is written.
- `probe --json` now lists `video_tracks`, `audio_tracks` and `data_tracks`
  alongside the existing subtitle and attachment lists. A data track is
  marked `chapter: true` when it is MP4's redundant chapter track rather than
  a timecode or telemetry stream. The human report names multi-track sources
  so a second camera angle or language track is visible without `--json`.
- `audio` recipe steps accept `track` alongside the other audio fields, and
  Studio job cards show the same subtitle, attachment and track warnings that
  the command line prints.
- `convert` names extra video tracks and timed data tracks that cannot follow
  the transcode, instead of dropping them silently. The first picture track is
  converted; timecode and telemetry tracks are dropped with a warning because
  re-encoding invalidates their timestamps, while chapters are still copied.
  Audio-preset conversion warns when it uses the first of several audio tracks.
- Recipe `convert` steps print and expose the same subtitle, attachment,
  video-track and data-track warnings in human and JSON output.
- `kestrel audio` accepts `--target-size` and `--target-bitrate`, budgeting
  over the audio actually encoded and refusing conflicts with `--bitrate`,
  lossless output and sizes no codec can reach. Audio recipe steps accept the
  same `target_size` and `target_bitrate` fields.
- An empty `--target-size`, `--target-bitrate`, `--audio-bitrate` or `--bitrate`
  value is refused with a hint instead of silently disabling the budget.
- Empty output, folder, log, engine, probe and input paths are refused instead
  of falling back to a generated name or the bundled engine; a blank Studio
  host is refused rather than binding every network interface. An explicitly
  empty `--grid` is refused while a bare `--grid` still means 3x3.
- Empty time windows (`--start`, `--end`, `--duration`, `--at`, `--every`)
  and resolutions are refused instead of being treated as if the flag was
  omitted; recipe steps validate the same fields. An empty audio `--codec`
  no longer falls back to the container default.
- `compare` refuses a still image against a timed clip instead of scoring only
  the opening frames; still-to-still comparisons still work.
- Blank recipe path fields (`input`, `output`, step paths) are refused instead
  of falling back to the previous input or a generated name; blank `hw`,
  `flip`, `subtitle_file` and thumb `grid` values are refused too.
- A relative `subtitle_file` in a recipe is resolved against the recipe's own
  folder like every other path, so a recipe kept beside its captions no longer
  fails with "subtitle file not found" when run from another directory.
- A recipe-level `output` now means the default destination for the final step
  when that step omits its own `output`; previously the path was resolved and
  then silently ignored. An explicit step output still wins.
- Recipe `vars` must be an object even when empty: `[]`, `""`, `0` and `false`
  are refused instead of being treated as if the field was omitted. Each
  variable value must be text, a finite number or true/false; a nested object
  or list used to become its Python repr (for example `{'a': 1}`) inside paths
  and engine arguments, and `NaN`/`Infinity` were accepted by the JSON decoder.
  A recipe `name` must now be a non-empty string instead of any JSON value.
- Two recipe steps can no longer write the same output path. The second step
  silently replaced the first step's result; it now fails with "already
  written by an earlier step" and suggests distinct outputs or `$work`.
- Unknown top-level recipe fields are refused with the allowed list, so a
  misspelled `output` or `vars` no longer leaves the recipe running with the
  field silently ignored.
- `config set studio_host` and `studio --host` reject URLs, paths, `host:port`
  strings and bracketed IPv6 up front instead of storing a value that fails
  when the server tries to bind.
- `config` actions that take no value refuse a stray word instead of ignoring
  it: `config show junk`, `config path junk`, `config init junk` and
  `config get KEY extra` now exit `2`, and a refused `init` does not create
  the configuration file.
- `install.sh` requires an absolute `--prefix` and refuses option-like values,
  so a relative prefix such as `..` cannot install outside the intended tree.
- A NUL character (`\u0000`) in a recipe is refused with a clear message before
  any step runs, instead of surfacing as `embedded null byte` or an `lstat`
  error midway through the pipeline. Config values refuse NUL as well.
- Config values also refuse raw newlines and other control characters instead
  of writing a TOML file that Kestrel can no longer parse. The small fallback
  parser used on Python 3.9/3.10 now decodes quoted escapes and ignores `#`
  inside strings, so a saved path containing a backslash, quote or hash
  survives a round trip.
- An invalid-UTF-8 config file is now reported by path as "not valid UTF-8
  text" instead of surfacing a raw `'utf-8' codec can't decode` error, and a
  failed `config set` leaves the unreadable file untouched for repair.
- The Studio folder browser skips a broken symlink or a file removed
  mid-listing instead of returning a 500 for the whole folder, and an
  explicitly blank `dir` query is refused instead of listing the home folder.
- Studio job paths, probe paths, browse folders and upload names that contain a
  NUL byte are now refused with a 400 and a clear message. Before, the stat or
  open call raised a raw "embedded null byte" error that escaped as a 500.
- A Studio request body that is not valid UTF-8 is reported as invalid JSON
  instead of escaping as a 500 from the JSON decoder.
- Studio uploads reserve their file name with an exclusive create, so two
  simultaneous uploads with the same name get `(2)` instead of overwriting
  each other.
- `bench --presets thumbnail` now benchmarks a still frame instead of always
  failing with "--start/--end/--duration do not apply to a still frame"; the
  sample length is applied only to timed presets.
- `work` is reserved for the recipe's own temporary folder. Defining it at the
  top level, in `vars` or with `--var work=...` is refused, so cleanup can no
  longer delete an unrelated folder under `/tmp` that the user pointed it at,
  and a top-level `work` path is no longer resolved and ignored.
- Multi-input `convert` now refuses a generated output name that lands on a
  different input. Before, `convert a.mov a.mp4 --outdir . --force` encoded
  `a.mov` over the existing `a.mp4`; the guard also follows symlinked inputs.
- The Studio file list builds its rows with text nodes instead of HTML, so a
  file on disk named like `<img onerror=...>.mp4` is shown as text rather than
  running script in the local page.
- A recipe step can no longer write over a file that existed before the run.
  Previously a later step could target the recipe's original input, or an
  earlier step could consume a file that a later step still needed, even
  though each step could not overwrite its own input. External
  `subtitle_file` paths are protected in the same way.
- Local inputs must now be regular files. A folder, FIFO or device node is
  refused before probing, so passing a named pipe can no longer block the
  command forever. URLs are still accepted by `probe`.
- `install.sh` resolves `--prefix` through `.`, `..` and symlinks before use
  and refuses the filesystem root, so a prefix such as `//` or `/..` can no
  longer slip past the root guard and install into — or uninstall from — the
  real top-level folders.
- Probe diagnostics now decode the engine's output leniently. A corrupt file
  whose name is not valid UTF-8 used to fail with a decoding message instead
  of reporting that the media could not be read.
- Engine and probe version banners, and the encoder, filter and format
  capability lists, are decoded with replacement too. A binary that prints a
  byte sequence which is not valid UTF-8 used to make `version` and `doctor`
  fail with `'utf-8' codec can't decode...` instead of showing the banner.
- `probe` now really streams URLs, as documented. The command wrapped every
  argument in a `Path`, which rewrote `https://host/a.mp4` to
  `https:/host/a.mp4` and failed with "no such file" before the engine ever
  saw the URL. URL titles and suffixes are derived without local filesystem
  access, so a stream has no misleading local size or extension checks, and
  an HTTP error now suggests checking the URL instead of the file's encoding.
- Timestamp components can no longer be negative. A value such as `1:-30`
  used to be accepted as 30 seconds because only the total was checked; each
  component is now validated.
- A time whose colon-separated component is too large for a float, such as a
  hundreds-of-digits hour field, is now refused with the finite-number
  message. The component arithmetic used to raise `OverflowError` and print a
  traceback instead of a usage error.
- Absurdly large numbers in recipes and probe metadata are refused or shown as
  unknown instead of leaking `OverflowError`. A huge `start`/`duration` value
  now gets the time parser's finite-number message, other recipe numbers say
  the field is too large for a media setting, and non-finite or oversized
  duration, bitrate, size, frame-rate and rotation metadata no longer crashes
  the probe's human-readable output.
- A probe duration that is finite but impossible, such as `1e308` seconds, is
  treated as unknown. Turning it into microseconds used to raise
  `OverflowError` and abort a `convert`, `trim` or `concat` plan with a
  traceback; the command now proceeds with no duration information.
- A hand-edited config with `studio_port = inf`, a huge `1e400`, or another
  non-finite TOML float no longer prints an `OverflowError` traceback.
  Integer settings now require a whole number: `true` is no longer silently
  read as `1`, and `2.9` is no longer truncated to `2`. Such a config produces
  the usual warning, `config show` falls back to the safe default, and
  `config set` rewrites a clean file.
- Batch, watch, Studio and recipe outputs are now exact paths. If a folder
  (or a symlink to one) already occupies the computed output name, the job is
  refused instead of silently writing a generated file inside that folder —
  which could redirect the write outside the output tree and made the manifest
  or watch state record a path that was not the file actually written.
- A batch manifest or watch state whose recorded output path cannot be
  resolved (for example a hand-edited NUL) is now treated as stale instead of
  aborting the whole run with a raw path error.
- stdout now escapes unpaired surrogate bytes from non-UTF-8 file names, so
  `probe --json` and the other JSON commands stay valid UTF-8 instead of
  emitting raw invalid bytes.
- Watch now treats the `output` field in `.kestrel-watch.json` as untrusted:
  it must resolve inside the watch's output folder and must not be one of the
  watched inputs. A stale or edited state file can no longer point an encode
  at a source or an unrelated file.
- Batch resume now re-encodes when a job's generated output name has changed,
  for example after a same-named source is added to another folder. It used to
  skip the job because the old output still existed, leaving the expected new
  file missing.
- `convert --log` now checks the destination before encoding: a folder path, a
  path whose parent is a file, or a path that would overwrite an input,
  subtitle file or output is refused before any media is written, instead of
  raising a traceback or replacing a file after the encode.
- Dry runs now also refuse a missing output folder whose nearest existing
  ancestor is a file, matching what the real run would fail on later.
- `compare --metric psnr` reports an identical pair as `inf` instead of
  failing with "the engine returned no score"; finite PSNR values still parse.
- An explicitly empty `config get` key or `presets` name is refused instead of
  falling back to showing every setting or every preset; config key names
  ignore surrounding whitespace like their values.
- Studio job fine-tuning rejects blank strings for resolution, targets, times
  and audio bitrate instead of silently clearing the option.
- `probe` refuses a folder with a hint to pass files, instead of reporting a
  generic unreadable-media error.
- `concat` list errors distinguish an empty or one-entry list from a missing
  path, and a folder entry is refused as not a media file. A NUL byte in a
  list path is refused by name instead of reaching a stat call and appearing
  as a missing file with an invisible control byte.
- `bench` refuses a folder input, an empty `--resolution` or a malformed size
  once instead of repeating the same failure in every preset row.
- `batch` and `watch` accept `--target-bitrate`, matching `convert` for
  streaming ladders and other fixed-rate jobs. It is mutually exclusive with
  `--target-size` and validated before any folder is scanned.
- `watch --once --dry-run` previews which files would be converted without
  encoding or changing watch state, and the JSON stream now includes
  `planned` events and a `planned` summary count.
- `watch --json` emits stable newline-delimited events (`converted`, `failed`,
  `skipped`) plus a final `summary` for one-shot scans, so cron and CI can
  consume watch results without parsing human output.
- 17 presets across delivery, archive, cinema, HDR, AV1/VP9, audio and stills,
  with `high` / `balanced` / `small` quality variants.
- Exact-aspect `social` (9:16) and `square` (1:1) crops that fill the frame.
- Target-size and target-bitrate encoding with two passes, duration-aware
  budgeting and a hit/miss report.
- Atomic output writes, overwrite refusal, dry-run and explain modes.
- Live progress with ETA, bar/plain/JSON reporters and multi-pass weighting.
- `trim`, `split`, `gif`, `thumb` (single frame, contact sheet, scene picks),
  `audio`, `concat`, `batch`, `watch`, `compare` (VMAF/SSIM/PSNR) and `bench`.
- `kestrel split` cuts one clip into numbered equal (`--parts N`) or
  fixed-length (`--every 30`) parts, checks every destination before writing,
  and keeps stream copy fast or re-encodes with `--reencode` for exact
  boundaries.
- Batch outputs that preserve directory layout and disambiguate duplicate
  stems instead of overwriting one another.
- Multi-input `convert --outdir` keeps duplicate output names distinct instead
  of overwriting earlier results.
- Multi-input `trim` and `audio` require an output folder and disambiguate
  duplicate names; `concat` creates missing output folders.
- `kestrel batch --target-size` and `kestrel watch --target-size`, applying a
  per-file two-pass size cap.
- Size targets for lossy audio, with clear refusals for lossless audio, GIF and
  still outputs instead of silently ignoring the cap.
- Make-like batch resume: changed sources are re-encoded, unchanged ones skipped.
- Batch resume also notices preset, quality and size-target changes; `--force`
  overrides `--resume` to redo every job.
- Watch outputs with the same collision-safe naming and stable ownership across
  rescans.
- Declarative JSON recipes with variables, per-step inputs and `$work`.
- `probe` expands shell globs itself, so quoted patterns like `'clips/*.mp4'`
  work the same way as in `convert` and `trim`.
- `config --json` prints the config path, values and updated keys as a
  parseable document for scripts and editors.
- `doctor`, `presets`, `config`, shell completions and a local studio.
- Brand assets (mark, logo, social preview), man page, docs and examples.
- Self-contained Linux x86-64 release tarball with the rebranded
  `Kestrel Media Engine` and `Kestrel Probe`.
- A corresponding-source archive with the complete Kestrel source, unmodified
  FFmpeg 7.0.2 source, build configuration and rebrand tool.

### Changed

- The `auto` preset keeps an audio-only input audio when the requested
  container can hold video (`.mp4`, `.mov`, `.mkv`, `.webm`, `.avi`) and picks
  a compatible codec — AAC, Opus or MP3 — instead of failing with "has no
  video track". All-audio `.mkv`, `.webm`, `.mov` and `.avi` outputs now work.
- `concat` stream-copy now refuses inputs with different frame rates instead of
  writing a file with stretched timestamps. `--reencode` still joins them by
  normalising every clip to the first clip's frame rate.
- `concat --reencode` now joins audio-only files through an audio concat
  filter, normalising sample rate and channel layout to the first clip. A
  video preset picks the output container's usual audio codec, and `-p audio`
  honours its bitrate. Mixing timed video with audio-only files is still
  refused.
- `compare` now scales a same-aspect encode at a different size (a 1080p
  delivery against a 4K master, for example) back to the reference size and
  records the resize in the result, instead of refusing to compare. Cropped or
  otherwise differently shaped videos are still refused because a score across
  mismatched geometry would be misleading.
- `batch` accepts a folder and expands it to the media files directly inside;
  quoted recursive globs still cover subfolders.
- The front-end began from Aurora Prism and was substantially extended for
  Kestrel; provenance and attribution are recorded in `NOTICE` and
  `CONTRIBUTORS.md`.
- The bundled engine modifies only equal-length program-identity banners;
  codec, filter, muxer and rate-control code is unchanged. Corresponding
  source and the patch script are documented in `engine/README.md`.
- AVI outputs use MP3 audio, which AVI players handle more reliably than AAC.

### Fixed

- Stream copying legacy media into its own container no longer refuses the
  container's native audio. The narrow-container table listed common codecs
  and PCM but not WMA, so a normal `.wmv` cut to `.wmv` or `.avi` failed with
  "stream copy cannot put wmav2 audio in a .wmv file" even though the ASF and
  AVI muxers accept WMA. WMA is now allowed in both containers, and an
  audio-only `.wma` can be cut to `.wma` instead of reporting that its own
  container cannot promise WMA audio. FLV likewise accepts its own PCM, SWF
  ADPCM, Speex and Nellymoser audio, not only AAC and MP3, so an old Flash
  capture can be trimmed or split without a re-encode.
- Stream copying a WAV with float, 8-bit or A-law/mu-law PCM no longer
  refuses its own container. The audio-only allow list named only 16-, 24-
  and 32-bit little-endian integer PCM, so a plain lossless cut of a float
  master failed even though the WAV muxer stores those samples unchanged.
- Matroska audio (`.mka`) now accepts the audio Matroska really holds.
  AC-3, E-AC-3, DTS, TrueHD, MP2, WMA, Speex, TTA, WavPack, ADPCM and
  32/64-bit little-endian PCM were all refused because the audio-only path
  reused the narrow preset table. ADPCM SWF stays refused: the Matroska
  muxer writes it but the result cannot be decoded.
- AIFF is no longer refused for its own native PCM. A plain 16-bit WAV cut
  to `.aif` failed because the audio-only table had no AIFF entry. AIFF now
  keeps big-endian 16/24/32-bit and float PCM, 8-bit and A-law/mu-law
  samples, plus 16-bit little-endian (AIFF-C sowt). Little-endian 24/32-bit
  and float samples are still refused: the muxer accepts them but writes a
  header its own demuxer cannot read.
- Short MPEG-PS audio cuts are readable again. A `.mpg` or `.mpeg` output
  used FFmpeg's default MPEG-1 System muxer, which accepted AC-3 with a
  warning; an audio-only cut under about 0.33 s was written without a
  complete trailing pack and could not be probed, even though the encode
  exited 0. Kestrel now names the MPEG-2 program-stream (`vob`) muxer for
  those suffixes, so AC-3/DTS are legal and a 0.2 s AC-3 cut reopens.
- `.m4v` conversions no longer promise MP3 or FLAC audio. The `.m4v`
  extension selects the iPod muxer, which stores AAC and ALAC but rejects
  the codecs the plain `.mp4` muxer accepts; validation let them through and
  the encode failed inside the muxer. A dry run now refuses them up front
  and still accepts AAC or ALAC.
- `kestrel audio` can write Matroska audio. `.mka` already worked with
  `trim` and `convert`, but the audio command's output table did not know it
  and refused with "cannot write .mka audio files". It now defaults to Opus
  and accepts the codecs Matroska can store, including FLAC, ALAC, AC-3,
  E-AC-3, MP2, MP3, Vorbis, WMA, TTA, WavPack and the PCM layouts Matroska
  can tag, while keeping per-track language and title tags. Big-endian
  64-bit/float and signed 8-bit PCM have no Matroska WAV tag, so they are
  refused before the muxer rejects them. TTA, WavPack and every PCM layout
  now count as lossless, so bitrate and size targets are refused instead of
  asking for a rate the encoder ignores. `convert`'s automatic preset also
  recognizes `.mka`, so a video converted to Matroska audio extracts its
  sound instead of being refused as a video container, and Studio accepts
  `.mka` uploads.
- Audio-only Matroska copies use the same broad audio table as `.mka`. A
  one-track AC-3 `.mkv` trimmed to another `.mkv` was refused because the
  `.mkv` audio table lists only the encoders Kestrel's own presets choose.
  The stream-copy check now covers every track and asks the Matroska muxer's
  real limit, so AC-3, DTS, TrueHD, WMA, Speex, TTA, WavPack, ADPCM and the
  taggable PCM layouts copy into an audio-only `.mkv`, while unsupported PCM
  is refused up front instead of failing with "No wav codec tag found".
- A too-large audio size target now names the real reason and a usable next
  step. A 1 KiB target over a 1 ms window used to say "too large for 0.0s of
  audio"; it now prints the actual window (`0.001s`) and suggests keeping more
  of the clip instead of the backwards advice to trim it.
- A watch state file containing a non-finite number no longer crashes the
  watcher. JSON such as `"generation": 1e999` loads as infinity, and
  `int(infinity)` raised an uncaught `OverflowError` before any source was
  read. A non-finite generation now rebuilds the cache with a warning, a
  non-finite retry time is treated as overdue instead of postponing the file
  forever, and a non-finite `attempts` value restarts the backoff.
- Absurd video targets are refused before encoding. A bitrate above about
  715M overflowed FFmpeg's signed 32-bit `-bufsize` (Kestrel uses a 3×
  buffer), so the encoder never opened and the failure surfaced as "the
  encode produced no frames". Video targets are now capped at 700M, and a
  size target such as `--target-size 25M` over a 0.1-second window is refused
  as too large for that window, with a hint to use a smaller size or keep
  more of the clip.
- `kestrel studio --host ::1` now starts. The printed URL and Host checks
  already understood bracketed IPv6 addresses, but the HTTP server always
  created an IPv4 socket and failed with "Address family for hostname not
  supported". A bare IPv6 literal now selects an IPv6 listener; `127.0.0.1`
  and host names keep the IPv4 behaviour.
- Studio keeps its Host check when the server binds a loopback alias other
  than the `127.0.0.1` literal, such as `127.0.0.2`, a full IPv6 loopback
  address, `localhost.` or `ip6-localhost`. The old check compared the
  spelling of `--host`, so those binds looked like LAN servers and turned
  DNS-rebinding protection off. The bound address now decides.
- Short GIF windows now keep a frame. The duration limit used to be applied
  before reading the input, so a window such as `--duration 0.03` could end
  before the first decoded frame reached the palette filters and fail with
  the gif muxer's raw "Error writing trailer". The limit now applies to the
  filtered output; a start after the final frame is reported as "the GIF
  encoder received no frames" with a hint to choose an earlier start or grab
  the frame with `kestrel thumb`.
- A time window shorter than 1 millisecond is now refused. `kestrel gif
  --duration 0.0000001` formatted the limit as `-t 0.000000`, which FFmpeg
  reads before `-i` as "no limit", so it silently encoded the whole clip; a
  tiny `trim` window failed later with a raw "Invalid argument", and a 0.1 ms
  AAC extraction wrote a file with no samples. The hint asks for at least
  0.001 seconds.
- `compare --metric vmaf` now escapes its temporary report path for both the
  filtergraph and the filter's own option parser. A `TMPDIR` containing a
  comma, colon, apostrophe or bracket made the report unreachable, so an
  otherwise valid comparison failed with "Invalid argument" or "unreadable
  VMAF report".
- A concat list entry is now matched literally before it is trimmed. If both
  `clip.mp4` and `clip.mp4 ` existed, a list line asking for the latter
  silently joined the former; indented lines still resolve to the trimmed
  name when no file with the literal spaces exists.
- Burning subtitles now works when the subtitle or source file name contains
  an apostrophe, colon, comma, bracket, semicolon or equals sign. Those names
  were passed through one escaping layer instead of two, so the filter
  dropped the apostrophe or read `=` as a new option and failed with "No such
  file" or "Option not found".
- `thumb --every` with an extremely small interval no longer escapes as a
  raw `OverflowError`; it is refused because more frames than one 10×10 sheet
  can hold were requested.
- A still image held as a GIF for an enormous `--duration` is refused before
  the frame count overflows, with a 100,000-frame ceiling and a hint to lower
  `--fps` or shorten the hold. Hand-written times beyond 31 years are refused
  everywhere with a clean message instead of reaching float overflow.
- A conversion whose `--fps` is too low to produce a frame is now refused
  before encoding, with the minimum rate for that window in the hint.
  FFmpeg's fps filter emits nothing when the window holds less than half an
  output frame; the old path encoded the whole file and then failed with an
  empty video track or "Nothing was written". `--speed` is accounted for,
  because it changes the output duration the rate applies to. FFmpeg's
  `Nothing was written into output file` failure remains a clean Kestrel
  error for other causes, and component tags and heap addresses are stripped
  from one-line engine errors (the full log remains available with
  `--verbose`). The same cleanup applies to probe, keyframe and
  subtitle-timing failures, not just encodes.
- `convert --preset gif` keeps the first frame of a short window. It put `-t`
  before the input, which limited how many packets were read, so a 0.2 s
  1 fps GIF reached palettegen with no frames and failed with "GIF encoder
  received no frames". The window now limits the filtered output instead,
  matching the standalone `gif` command.
- An explicit video preset on an audio file whose only picture is embedded
  cover art is now refused before encoding. The artwork is one packet, not a
  timed picture, so the old plan failed inside the muxer with a tag error that
  blamed the container; the hint points at `thumb`, `audio` or an audio preset.
- An output name longer than the filesystem allows now gets a hint to
  shorten the name or path instead of a misleading suggestion to fix folder
  permissions.
- `explain` now flags an output that names one of its inputs as a danger.
  FFmpeg truncates the output before reading, so `-i clip.mp4 ... clip.mp4`
  can destroy the source before the first frame; relative and absolute
  spellings of the same path are recognised.
- A recipe that writes an intermediate to a stable path still refuses to
  replace it when re-run unchanged; the error now points at `$work`, and the
  re-run behaviour is documented. Intermediates belong in the per-run
  `$work` folder rather than a path that becomes a protected source next time.
- `batch --resume` no longer overwrites a file at a newly planned output path.
  A done manifest entry only authorises replacing the exact output it recorded;
  changing the preset from one container to another (`.mp4` to `.ogg`) could
  claim the new name and replace an unrelated file there without `--force`.
  The ordinary overwrite guard now refuses it with a hint.
- Recipes accept JSON numbers for options the command line receives as text,
  such as `"start": 2.5`, `"target_bitrate": 123` or `"grid": 4`. A numeric
  audio target bitrate used to reach the engine as a Python integer and crash
  with a `TypeError` while printing the dry-run command. Booleans, lists,
  objects and infinite numbers are now refused by the recipe loader with a
  step-specific hint, and non-finite numeric fields are rejected instead of
  being formatted into a filter.
- `watch` now re-plans the output name when a preset change also changes the
  container. Changing from `-p audio` (`.ogg`) to `-p mobile` (`.mp4`) used to
  reuse the old path and fail with "libx264 cannot be stored in a .ogg
  file"; the same happened when a source was replaced by audio or a still
  under the `auto` preset. The new result is written to the newly planned
  name and the previous output is kept with a warning, never deleted. Both
  directions of the change are covered end to end.
- A continuous `watch` now backs off after a failed conversion instead of
  decoding the same broken file on every poll. The delay starts at 5 seconds
  and doubles to 5 minutes; touching the source, changing the settings or
  restarting with `--force` retries immediately. The failure says when the
  next attempt happens and the JSON `failed` event reports `retry_in`.
  `--once` still retries every run and exits 1 so cron notices the error.
- `watch` line-buffers standard output, so a piped log or NDJSON event stream
  appears immediately instead of waiting for Python's block buffer to fill.
  Stopping a continuous JSON watch now emits a final `{"event": "stopped"}`
  object; it used to print a human `stopped.` line into the JSON stream.
- `explain` now learns which options consume a value from the bundled
  engine's own `-h full` table. Muxer flags such as
  `-avoid_negative_ts make_zero`, `-fflags +genpts`,
  `-flags +global_header` and `-max_interleave_delta 0` used to leave their
  arguments in the output list, so a command with one real output was shown
  as writing two files and the option was described as a pass-through.
  Value-less switches such as `-y`, `-n` and `-hide_banner` still never eat
  the input that follows; when no engine is installed a fixed list covers
  the common flags and shows the same single output.
- Stream-copy `trim`, `split` and `concat` now check each destination's
  actual codec families before writing. An H.264/AAC file copied to `.mpg`,
  `.ogv` or `.mxf` used to reach the muxer and fail with a raw
  `Could not write header` or `Unsupported codec id`, leaving an empty
  output; the same was true for Theora or ProRes into `.mp4`/`.m4v`,
  VP9 or Opus into `.mov`, HEVC into `.m4v`/`.3gp`, and Opus into `.avi` or
  `.wmv`. Each now gets a Kestrel error naming the codec and what the
  container holds, plus a hint that does not suggest `--reencode` into a
  container Kestrel cannot write. MPEG-PS keeps MPEG/AC-3/DTS/PCM sound, Ogg
  keeps Theora with Vorbis or Opus, MXF keeps MPEG-2/DV with PCM, and
  MP4/M4V/MOV/WMV/FLV/3GP/AVI are checked too. A video track written to
  `.wma`, `.aif`/`.aiff` or `.mka` is refused the same way, while their
  audio-only paths are unchanged. A muxer rejection that no static table can
  predict (HEVC with MP2 in ASF, for example) is translated to the same clean
  error instead of leaking FFmpeg's header line. VP8 is now accepted for a
  WebM stream copy. Regression coverage keeps valid MPEG-PS, Ogg, MXF, VP8
  WebM, MP4, MOV and AVI copies working and checks the refusals leave no file
  behind.
- Stream-copy `concat` now writes each input's duration into its concat list
  instead of letting the demuxer infer it from the last timestamp. MPEG-TS
  and MPEG-PS audio parts overlapped by one audio frame at every seam: a
  three-part join reported 0.725 s of valid timestamps for 1.024 s of sound,
  while every sample still decoded. That made the join look short and could
  refuse a late cut. A 3×1 s MPEG-PS split joined back to only 0.96 s of
  timestamps. The list now preserves the final packet's duration, so split
  parts concatenate back to the source length with no backwards timestamps.
  Regression coverage joins both an audio-only MPEG-TS and an MPEG-PS split.
- Audio-only conversion now follows the output container instead of always
  trying the audio preset's Opus encoder. MPEG-PS (`.mpg`/`.mpeg`) picks MP2,
  while audio-only `convert`, `trim --reencode`, `concat --reencode` and
  generated `.ts`, `.m2ts`, `.mts`, `.ogv`, `.mka`, `.mp4`, `.mkv` and `.avi`
  outputs choose a codec their muxer accepts. A destination that cannot hold
  the selected codec — `.wmv`, `.flv`, `.3gp`, `.mxf`, `.wma`,
  `.aif`/`.aiff` or `.alac` — is refused with a Kestrel hint before anything
  is written, instead of failing mid-encode with a raw muxer error and an
  empty output. Stream-copy `trim`, `split` and `concat` now compare the
  source audio codec with the destination too: copying Opus, AAC or FLAC into
  an MPEG-PS, ASF, MXF or AIFF muxer is refused with a hint before the output
  is created, instead of a raw `Could not write header` error. Regression
  coverage checks MP2 selection for MPEG-PS, a
  re-encoded late cut, a clean Opus-in-PS refusal, a clean `.wmv` refusal, an
  audio-only join into an MPEG-PS file, and an Opus stream copy into MPEG-PS
  being refused.
- An audio-only MPEG-TS/PS capture now reports its real duration. Those
  containers derive duration from PCRs, which can stop about 0.2 s before the
  final audio packets; `probe` showed a shorter clip than the file contained,
  `split` dropped that tail from the last part, and `trim --start` refused a
  start that still had sound. Kestrel decodes only the final second of audio
  to find the true end and keeps the metadata value if that decode fails.
  Regression coverage checks the reported duration, a late trim, and the
  summed length of split parts.
- Stream-copy `trim` and `split` now refuse a window that starts on a
  keyframe stored out of presentation order, such as an open-GOP HEVC
  keyframe whose decode timestamp precedes it. Copying from that
  presentation time skipped reference frames and started the sound before
  the picture, producing broken or out-of-sync parts. The refusal names the
  keyframe time and suggests `--reencode`, whose decoded seek is exact.
  Closed-GOP clips, including ordinary H.264 files, still copy as before.
- Windowed stream copy of an MPEG-PS file is now refused with a hint to use
  `--reencode` or remux to MPEG-TS. Its demuxer seeks audio and video by
  different amounts: an input-side seek ran the sound more than a second
  ahead of the picture, while an output-side seek copied only the first
  video packet. `trim` and `split` no longer write either kind of broken
  file; re-encoded PS cuts and parts stay in sync.
- Stream-copy `trim` of an MPEG-TS/PS capture started the picture at the
  requested keyframe but attached up to a fraction of a second of earlier
  audio, so the sound ran ahead of the picture. The keyframe seek now happens
  after the input, which keeps both streams on the same frame. A regression
  test compares the first audio and video packet timestamps.
- Studio's upload tiles now show the frame at one second for an MPEG-TS/PS
  preview. An input-side seek returns no frame on those captures, and the
  old fallback quietly used the opening frame instead; the thumbnailer now
  retries the seek after the input before falling back.
- Stream-copy `split` of an MPEG-TS/PS capture ignored every snapped boundary:
  those demuxers cannot reliably seek back before the input, so equal parts
  came out as roughly 1s/2s/3s with duplicated frames and a lost tail. Parts
  now seek after the input and start exactly at their keyframe. Requested
  boundaries also snap to the nearest usable keyframe rather than always the
  one before, so an offset keyframe phase no longer turns three equal parts
  into a 1s/2s/3s split. A regression test checks each part's length and a
  joined copy against the source.
- Stream-copy `trim` of an MPEG-TS/PS capture could break off as a 0.02 s
  fragment when `--start` came after its last keyframe. Those demuxers seek
  by byte estimate and cannot back up to the keyframe the way MP4 and Matroska
  can. Kestrel now locates the last video keyframe at or before `--start` and
  seeks there, so the cut contains the requested tail plus the documented
  keyframe pre-roll; a source with no video keyframe is refused with a hint
  to use `--reencode`.
- A time-windowed conversion of an MPEG-TS/PS capture could exit successfully
  with a file that had sound but no picture. Those containers have no seek
  index, and `-ss` before `-i` sometimes lands past the last decodable video
  packet. Convert, trim/split re-encodes, GIF, thumbnail and audio extraction
  now decode such inputs from the start and seek on the output side. The
  finished file is also read back and refused if a stream the conversion
  promised (picture or sound) is absent, so a silent decoder failure can no
  longer be published as success. Regression tests cover the seeked TS
  conversion, GIF, thumbnail and split parts.
- Studio refusals (a cross-origin POST, or an upload rejected before its body
  was read) left the HTTP/1.1 connection open, so the unread body could be
  parsed as a second request without an `Origin` header and slip past the
  same-origin check. A rejected request now sends `Connection: close` and
  closes the socket; a raw-socket regression test covers the attempt.
- `probe` described the first video stream even when it was embedded cover
  art, so a container whose artwork preceded the feature looked audio-only:
  `has_real_video` was false and commands could treat the picture as
  artwork. The primary timed picture is now chosen first, with cover art
  used only when it is the sole picture. `--summary` labels such a picture
  as `cover art` instead of printing its dimensions as if it were video.
- `trim --reencode` and `split --reencode` named generated outputs after a
  `.ts`/`.m2ts` input and then refused to write that container, leaving no
  usable default output. They now choose `.mp4` for `auto`/`web` or the
  preset's own container when the input suffix is not writable. An explicit
  unsupported output filename is still refused cleanly.
- Every MPEG-TS file with the usual SDT service table crashed the bundled
  engine with a segmentation fault while it converted the broadcaster's
  service name through the host's glibc gconv modules. The static engine now
  runs with gconv loading disabled, so iconv falls back to raw bytes and TS
  inputs probe, convert and stream-copy normally. A regression test covers
  probe, convert and the raw `engine` escape hatch.
- `explain` read `-c:v` before `-c` regardless of command order. A later
  `-c copy` therefore produced a summary claiming video was encoded when
  FFmpeg would copy it, and the pipeline stage was wrong too. Codec flags now
  resolve in command order like the engine, including the `-codec` alias. A
  multi-input command with an output `-ss` after the last input is also
  flagged, while a seek before its own input is left alone. A `+faststart`
  target URL with a query string is no longer mistaken for a non-MP4 output.
- A `--target-size` encode ignored embedded Matroska attachments, embedded
  cover art and bitmap subtitle tracks while keeping them, so the file could
  exceed its cap. `probe` now reports each attachment's size, and a size
  target reserves it exactly, refusing with a minimum-size hint when the
  attachments alone cannot fit. Cover art and bitmap subtitles (PGS/DVD/DVB)
  are refused for size targets because their bytes are not budgeted: pass
  `--strip-metadata`, choose a container that drops the tracks with a
  warning, or use `--target-bitrate`.
- Two-pass size and bitrate targets could fail near the end with the raw
  FFmpeg error "Incomplete MB-tree stats file" on ordinary Matroska sources.
  AAC priming gives such files a slightly negative start, and the null first
  pass and the real muxer dropped or duplicated different frames, shifting
  every later statistics entry. Both passes now pass source timestamps
  through unchanged.
- A `--target-size` budget reserved the bitrate of one audio track while
  video conversion kept every track, so a multi-language source could exceed
  the requested cap. All retained tracks are now budgeted.
- `compare` now refuses clips with different display rotation before running
  the engine. FFmpeg auto-rotated one input, swapped the dimensions inside the
  filter graph and surfaced a generic "Conversion failed!" hint instead of a
  Kestrel explanation.
- `compare` refused mismatched shapes but still scored clips with different
  frame rates, pairing each reference frame with a frame from a different
  moment in time. A real rate change is now refused with a hint to encode at
  the reference rate or compare a same-rate file.
- `batch` could overwrite one of its own inputs with another input's output
  when the first input already lived inside the output folder. Every planned
  output is now checked against every input, and `--force` cannot bypass that
  guard.
- `concat --reencode` silently flattened HDR clips through the default SDR
  preset, unlike `convert`. It now requires `--preset hdr` for HDR input,
  refuses to mix HDR and SDR clips, and refuses the `hdr` preset for all-SDR
  inputs. The HDR join keeps 10-bit HEVC and its colour tags.
- `trim --reencode` and `split --reencode` now accept `--tonemap` for HDR
  sources. Before, their HDR refusal told users to pass `--tonemap` even
  though neither command offered it. Without `--reencode`, `--tonemap` is
  refused rather than ignored.
- `convert --codec aac` used to accept an audio encoder as the video encoder
  and only fail when the muxer rejected the result. Encoder names are now
  checked against the engine's video/audio table, so a mismatched kind is
  refused before encoding. `--codec copy`, `--audio-codec copy` and `none`
  explain that `convert` re-encodes and point at `kestrel trim` for a
  lossless cut, while `h264`, `HEVC`, `mp3` and case mistakes such as `AAC`
  suggest the real encoder name. Asking for a codec the target container
  cannot hold no longer tells you to "try .mkv" when the target already is
  Matroska; it names codecs the container accepts.
- Recipes accept `tonemap` on `trim`, `gif` and `thumb` steps. The field was
  documented by the allowed-field list but dropped before reaching the
  command, so HDR recipes could not opt into tone mapping.
- `split --reencode --tonemap` now works without an explicit `--preset`.
  Auto preset selection ignored the tone-map request, chose `hdr`, and then
  refused it as contradictory; trim already handled the same request.
- `trim --reencode --dry-run` no longer prints a green checkmark and a blank
  size as if it had written the output. A dry run stays a preview.
- `config set` on an unwritable path now explains how to choose a writable
  location instead of showing the hint for the setting being changed. The
  setting hint is still used for an invalid value.
- `batch`, `watch` and `bench` accept `--tonemap` for HDR sources. Their HDR
  refusal previously told users to add `--tonemap`, which none of the commands
  offered. For batch and watch, tone mapping is recorded in the resume
  settings, so changing it re-encodes instead of skipping output made under
  the other policy.
- `--preset hdr` no longer passes x265's private HDR parameters to a different
  encoder chosen with `--codec`. Such an override now warns that the result
  keeps HDR colour tags but is not the preset's HDR10 HEVC master.
- Command-line mistakes used to print argparse's bare `usage:` dump with no
  next step. Unknown flags, missing values, missing arguments and invalid
  choices now use Kestrel's `kestrel: error:` plus `hint:` format, naming the
  offending option and the accepted values or the command's `--help`.
- `compare` used to score an HDR file against an SDR file as if they shared a
  colour space; identical pixels with different HDR tags scored only 0.959
  SSIM and looked like a real quality loss. A mixed HDR/SDR comparison is now
  refused with a tone-map hint, while two HDR files get a note that the
  metrics are not calibrated for HDR.
- `explain` used to mistake the value of options such as `-force_key_frames`,
  `-sseof`, stream-qualified `-filter:v:0` and common HLS/segment settings
  for an output file name. Those values are now parsed as option values, so
  the output list and safety checks describe what the command really does.
  It also no longer warns that `-loop 1` can encode forever when that flag is
  the GIF muxer's play count rather than an input image loop.
- `gif --colors 2` used to fail with a raw "Error opening output files:
  Invalid argument". The palette generator reserves one slot for transparency
  by default, leaving too few colours; a two-colour GIF now turns that
  reservation off and writes a real two-colour animation, for clips and still
  images alike.
- `gif` and `thumb` used to flatten an HDR source into SDR output without a
  word, unlike `convert`. They now refuse HDR input with a hint to pass
  `--tonemap`; that chain runs before palette generation or contact-sheet
  tiling. `--tonemap` on an SDR source warns and is skipped in normal output,
  dry-run previews and JSON.
- Studio thumbnails now tone-map HDR sources before writing the preview tile.
  Before, the browser showed a washed-out SDR frame even though the job
  itself kept HDR, so the preview did not represent the file.
- `--tonemap` on an SDR source used to die inside zscale with a raw
  "no path between colorspaces" error and no output. It now warns that the
  source is already SDR, skips the filter chain and encodes normally. HDR
  sources are no longer flattened silently by an SDR preset: `--preset web`
  (and every other non-HDR preset) refuses HDR input with a hint to add
  `--tonemap` or keep `--preset hdr`, because an 8-bit file with HDR tags
  plays washed out. The `hdr` preset also refuses SDR input and refuses
  `--tonemap`, which would tag SDR pictures as HDR10. `auto` now chooses the
  `hdr` preset for HDR input written to `.mkv`, `.mp4`, `.m4v`, `.mov`,
  `.ts` or `.m2ts` instead of picking `archive` for `.mkv` and losing HDR
  signalling.
- Burning a bitmap subtitle track (PGS, DVD or DVB) used to fail inside FFmpeg
  with `Not yet implemented in FFmpeg, patches welcome`. It is now refused
  before encoding with a clean hint naming a text track or `--subtitle-file`.
  `--subtitle-track` also refuses zero, out-of-range and external-file uses
  cleanly instead of ignoring the flag.
- An external `--subtitle-file` is probed before encoding instead of being fed
  blindly to the burn filter. PGS/DVD/DVB pictures and text formats libass
  cannot draw (SAMI) now produce a clean `.srt/.ass/.vtt` hint; previously they
  failed with `Not yet implemented` or `Error initializing filters`. A corrupt
  subtitle file gets a burn-specific error rather than an opaque probe message.
- A time-windowed `audio` extraction or audio-preset `convert` no longer copies
  the source chapter table into the cut. The markers used to keep their old
  timestamps, and an MP4 chapter track could stretch the reported format
  duration past the sound; the cut now drops them with a warning. A full-file
  extraction still keeps them where the container can (MP4/M4A, MP3,
  Ogg/Opus, Matroska, WebM) and warns before AAC, FLAC or WAV drops them.
- Time-windowed output no longer carries stale chapter timestamps. `convert`,
  `trim` and `split` now drop chapter markers — and MP4's separate chapter
  track — whenever they cut a window; a full-file conversion still keeps them.
  `trim` and `split` refuse other data tracks, such as timecode, for stream
  copy instead of copying timestamps that no longer describe the output.
  `convert --strip-metadata` now actually removes chapters as its help text
  promised; before, `-map_metadata -1` dropped tags but chapters survived.
  Whole-file `trim` also remuxes MP4 chapters into Matroska now, instead of
  failing on the redundant chapter track; the chapter list is preserved.
- Stream-copy `trim` now stops at the requested end after seeking to the
  previous keyframe. The cut still includes the keyframe pre-roll at the
  start, but that pre-roll is no longer added to the requested length. In
  Matroska a 0.5s cut could previously run to the end of the source; MP4
  instead hid the pre-roll in negative timestamps.
- Stream-copy `split` now snaps boundaries to real keyframes and refuses a
  layout it cannot cut cleanly. Parts used to duplicate pre-roll frames in the
  next part (Matroska reported a 1s part as 2s) or start MP4 parts mid-GOP
  behind hidden negative timestamps. Parts are now contiguous, keyframe-
  aligned and together contain every source frame exactly once. A request
  with more boundaries than usable keyframes is refused before anything is
  written; the message says how many parts the keyframes can support and
  points at a longer `--every`, fewer `--parts` or `--reencode`.
- `split` and `trim` no longer mistake embedded cover art for a video track.
  An audio file with album art was refused with "cannot put a video track in
  a .m4a file"; it now splits and cuts as audio, copying the artwork into each
  part. Re-encoded parts and audio conversions keep the artwork too, unless
  `--strip-metadata` is passed. Artwork survives in MP4, M4V, M4A, MP3 and
  FLAC output; cutting an album to a container that cannot hold it keeps the
  sound and warns instead of writing a stray one-frame video track. `concat`
  also joins audio with cover art now, keeping one copy in a compatible output
  container instead of failing in the muxer; re-encoded joins keep it too.
  `probe --json` marks such streams with `attached_pic: true`, and the human
  report labels them `cover art`.
  `thumb` and the `thumbnail` preset extract the artwork as a still image
  (so `kestrel convert album.m4a -o cover.jpg` now works like plain FFmpeg
  instead of reporting success with no output), while `gif`, the `gif` preset
  and `compare` refuse it with a clean hint instead of a raw engine error.
- Windowed `trim` and `split` no longer lose Matroska file attachments such as
  subtitle fonts: the cuts and parts keep them, bytes included, in `.mkv` and
  `.mka` output. Other containers cannot store a TTF attachment, so they keep
  picture and sound, drop the attachment and warn; a full MKV-to-MP4 remux
  with a font used to fail inside the muxer instead. `probe` now reports
  `attachments` and `attachment_tracks`, and `concat` names the attachment in
  its refusal instead of saying "a attachment track".
- Stream copy no longer dies in the muxer when a subtitle codec does not fit
  the output container. A whole-file remux repackages text subtitles —
  SubRip to `mov_text` for MP4/MOV, `mov_text` to SubRip for Matroska, and
  text to WebVTT for WebM — while matching codecs are copied untouched.
  Bitmap subtitles such as PGS are kept in Matroska but refused for a
  container that cannot store them, with a `.mkv` or `--burn-subtitles` hint.
  `concat` has no window and repackages the same way; `split` keeps subtitle
  tracks in every part.
- A windowed cut refuses cross-container subtitle conversion instead of
  emitting a broken file. FFmpeg's subtitle re-encoder reads past `--to`, so
  a 1s MKV-to-MP4 cut could include cues from later in the source and report
  a subtitle track several seconds longer than the picture. The cut now stops
  with a hint to keep a container that stores the source codec or burn the
  subtitles in; a full-file remux still converts normally.
- `convert` no longer drops subtitle tracks without a word. A full-file
  conversion keeps them: codecs the output stores are copied untouched, and
  text subtitles are repackaged (`mov_text`, SubRip or WebVTT). Matroska
  output also keeps file attachments such as subtitle fonts. A windowed
  cross-container conversion cannot retime converted subtitles safely, so it
  drops them with a warning naming the source container and
  `--burn-subtitles`; attachments that the destination cannot store get the
  same warning instead of vanishing silently. Target-size two-pass runs keep
  the subtitle and attachment maps in the second pass. `trim --reencode`
  prints the warnings, and batch and watch keep them in their manifests and
  JSON events.
- Audio-only stream-copy cuts now seek after the input. An Ogg or Opus trim
  could start at a coarse page boundary and add up to half a second of extra
  sound, so a requested 1s cut decoded as 1.5s. The requested window is now
  honoured for AAC, MP3, Ogg, Opus, WAV and ALAC, within packet granularity;
  `audio` uses the same seek placement whenever its input has no timed video.
  FLAC stream copy is refused for a cut or split because the muxer keeps the
  source duration in the file header: a 1s part reported 2s. `--reencode` is
  lossless for FLAC and writes a truthful duration.
- `concat` now refuses chapter markers and data tracks instead of mishandling
  them. Stream copy dropped all chapters and any data track, while re-encoding
  copied only the first clip's chapters with times that did not describe the
  rest of the join. Both modes now stop with an error naming the input. The
  new `--strip-metadata` flag drops tags, chapters and data tracks explicitly
  before joining, for users who want that trade-off.
- A FLAC file joined by stream copy now fails with a hint to use `--reencode`
  instead of silently keeping the first clip's duration in its header. Two
  1-second FLACs produced a file that decoded to 2 seconds but reported 1
  second to `probe` and to players, so half the join could be skipped or
  shown as missing. FLAC re-encoding is lossless; joining the same tracks into
  `.mka`/`.mkv` is unaffected because Matroska carries its own duration.
- `probe` now actually asks the engine for chapter markers. The report already
  had a chapter field and the human display already printed it, but the probe
  command never requested chapters, so a film with named chapters always
  showed `chapters 0`. The count and the human `chapters` line now match the
  file, and `--json` includes a `chapter_list` with each usable chapter's
  start, end and title.
- `concat` no longer drops tracks without a word. Stream copy maps streams by
  position, so a second audio track or a subtitle track in only one clip used
  to vanish from the join; it is now refused, while clips that share the same
  extra tracks keep them. `--reencode` carries one video and one audio track
  and now refuses inputs with subtitle tracks or additional tracks instead of
  quietly keeping only the first of each.
- `convert --log` with several inputs is now refused. Each job wrote the same
  log path, so only the last run survived and the other records vanished
  without a word. `batch` still writes a combined manifest, and a single
  input keeps its log.
- A hand-edited config file is no longer silently misleading. A misspelled or
  unsupported key now prints a warning naming it and, when possible, the
  closest valid setting (`preste` suggests `preset`). The `output`, `port` and
  `host` aliases accepted by `config set` now also work in the file. An array
  or table where a single text value belongs is refused instead of becoming a
  folder named `['a', 'b']`, and one invalid value now falls back only for
  that setting instead of discarding every other valid setting.
- `batch --json` now writes the "ignoring unreadable batch manifest" warning
  to stderr. It previously shared stdout with the result document, so a
  damaged manifest made the JSON unparseable even though the rebuild
  succeeded. Watch already behaved this way.
- A config value containing bytes that are not valid UTF-8 (for example an
  `output_dir` pasted from a shell with a broken byte) is refused with a
  message naming the setting and a hint, instead of leaking Python's
  `UnicodeEncodeError` while saving the file.
- Deeply nested JSON no longer escapes as a `RecursionError` from caches and
  request bodies. A batch manifest or watch state file nested beyond Python's
  parser budget is treated as damaged: Kestrel warns and rebuilds it. A
  Studio request body gets the normal "invalid JSON request" 400. A malformed
  VMAF report or probe payload is reported as a clean engine error.
- Recipe steps now treat JSON `null` as "use the default" for every optional
  field. `quality: null` previously failed as "unknown quality None" even
  though `preset: null` and numeric nulls worked, and booleans such as
  `copy`, `smart` and `no_audio` refused null outright. An explicitly empty
  string is still refused.
- Symlink-loop paths no longer crash the front-end on Python 3.9–3.12, where
  `Path.resolve()` raises `OSError`/`RuntimeError`. Path comparisons and
  deduplication now use a loop-safe resolver, so `batch`, `probe`, `convert`,
  `watch`, recipes and Studio report the unusable path through their ordinary
  existence or folder checks. A source-contract test keeps raw user-path
  `resolve()` calls out of the package.
- A recipe whose JSON is nested thousands of levels deep is now refused with
  "recipe is nested too deeply" and a hint, instead of letting the recursive
  NUL/variable walks exhaust Python's recursion limit and print a raw
  `RecursionError` traceback.
- `batch --resume` now re-encodes a job whose output disappears in the gap
  between the resume check and reading its size, instead of raising
  `FileNotFoundError` and losing the whole batch. A mocked deletion in the
  regression reproduces the race.
- `thumb --at TIME` and the thumbnail preset now refuse a time past the end of
  the clip with a hint, instead of quietly grabbing the last frame. Times
  inside the clip, including the last frame, behave as before.
- `batch` and `watch` failures now print their hint in human output instead of
  only the error. Failed watch events include `"hint"`, and batch JSON results
  and manifest entries keep it too, so unattended runs say what to fix. An
  unreadable input during a batch now also suggests checking permissions.
- Every literal `KestrelError` in the package now carries a hint, enforced by a
  source-contract test. Studio request rejections (no files, a folder instead
  of a file, unknown preset or quality, malformed JSON, empty upload) and a
  malformed `--var` now explain what to send instead of stating only the
  failure.
- Recipe type errors now carry a hint describing the expected JSON shape:
  quoted strings for paths and names, `true`/`false` for booleans, a list for
  `metadata`, and a list of strings or numbers for engine `args`. Missing
  engine outputs and missing step inputs also say what to add or check.
- GIF colours, GIF frame rate and GIF/thumbnail width rejections now carry a
  hint naming the usable range or an example value. `--rotate`, `--flip` and
  a conversion `--fps` rejection do the same when reached through recipes or
  the Studio API. A regression covers the CLI-visible cases.
- `config set` rejections and `config get` with an unknown key now include a
  concrete hint (the usable range, the preset list, or the command that lists
  every key). They previously printed only the constraint and exited `2`.
- `kestrel bench` now keeps the hint from a failed preset in both the JSON row
  (`"hint"`) and the human table. Choosing a video preset for an audio file
  used to say only "has no video track", dropping the explanation that
  `--preset audio` is the right choice.
- Studio now reports a missing, unreadable or replaced `index.html` as a clean
  JSON 500 with a reinstall hint, and an upload whose file vanishes before it
  is measured still succeeds with an unknown size. A failed cleanup while
  deleting a partial upload can no longer hide the original error.
- Studio's Host-header parser now rejects malformed bracketed values such as
  `[::1]evil` or `[::1` and non-numeric ports. It used to slice at the first
  `]` and treat those values as the loopback address. Valid hosts, including
  `[::1]:8765`, are unchanged.
- A malformed or absurdly large `--target-size` (for example `nope`, or a
  number above 1 PiB) now gets a clean Kestrel error with a size hint in
  every caller, including Studio jobs. `convert` used to print the bare
  `ValueError` text with no hint.
- `kestrel explain` now refuses an unparseable single-string command (an
  unclosed quote or trailing backslash) with a clean "cannot parse" error and
  a quoting hint. It used to print shlex's bare `No closing quotation` message
  with no explanation.
- A full or unwritable temporary folder (`TMPDIR`) is now a clean "cannot
  create a temporary ..." error for engine runs, stream-copy `concat` and
  VMAF comparison. Each used to leak an `OSError` traceback before doing any
  work. The error names the failing operation and points at `TMPDIR`.
- If the Studio inbox becomes unreadable after the server starts, `/api/info`
  no longer returns a 500 with a raw `Permission denied` string. The page
  still loads with presets and an empty file list, shows an `inbox_warning`
  naming the folder to fix, and lists only regular files with a media suffix.
  The old handler could also offer a folder named `clip.mp4` as an upload.
- `probe` now refuses a malformed URL such as `http://[::1` with a clean
  "invalid URL" error and a URL-syntax hint. It used to print urllib's bare
  `Invalid IPv6 URL` message without telling you what to change.
- `convert --log` now refuses a named pipe, device or dangling symlink before
  encoding. A FIFO at the log path used to hang the command after the media
  was already written, waiting for a reader that never came.
- If the output path changes while an encode is running (for example another
  process creates a folder there), the final rename now fails with a clean
  "cannot write" error and removes the temporary file. It used to leak an
  `OSError` traceback from `os.replace`.
- `kestrel studio --dir DIR` now refuses a regular file named `inbox` inside
  DIR with a clean "Studio inbox is not a folder" error. Creating the inbox
  used to raise a bare `FileExistsError` traceback before the server started.
- `batch --resume` and `watch` no longer treat a folder, pipe or device at a
  recorded output path as a finished encode. They report the special file
  through the existing overwrite guard and exit 1, instead of skipping the job
  as already done while leaving a pipe where the media should be.
- A malformed Studio request target (such as `http://[::1`) or a malformed
  `Origin` header is now answered with a clean JSON 400 or 403. A `urlparse`
  ValueError used to escape the handler, print a server traceback and drop the
  connection without a response.
- Recipe fields that must be whole numbers (`crf`, `width`, `colors`, `loop`,
  `channels`, `sample_rate`, `rotate`) now refuse a fractional value such as
  `719.9` instead of silently truncating it to 719. A whole value written as
  `719.0` is still accepted.
- A probe frame rate that is a JSON object (or another non-string, non-number
  value) no longer raises `TypeError` in `Fraction`; booleans and containers
  are treated as unknown, while ordinary rational strings and numbers still
  work.
- A path containing an unknown `~user` (for example `~nosuchuser/clip.mp4`)
  is now refused with a clean error and a hint to check the name, instead of
  leaking pathlib's `RuntimeError` traceback. Every path option, the recipe
  path, implicit convert detection, Studio path lookups and
  `KESTREL_ENGINE`/`KESTREL_PROBE` go through the same safe expansion.
- A recipe numeric field explicitly set to JSON `null` now uses its normal
  default instead of passing `None` into the command. A GIF step with
  `width`, `fps`, `colors` or `loop` set to null and a thumbnail step with a
  null `width` used to crash while comparing numbers; they now produce the
  documented defaults.
- A probe stream whose `tags` value is JSON null no longer crashes the
  rotation parser with `AttributeError`; null tags are treated as having no
  rotation, and a valid `rotate` tag still works.
- Numeric zero times in a recipe are no longer treated as if the option were
  absent: a `thumb` step with `at: 0` grabs the first frame instead of the 10%
  fallback, `every: 0` is refused, and `at: 0` combined with a grid or `smart`
  is reported as contradictory. An explicit `start` or `end` of zero on a
  still-image GIF is likewise refused instead of silently ignored.
- A recipe contact-sheet step with `grid: 0` (or another invalid tile count)
  is now refused instead of silently making a single thumbnail. `_parse_grid`
  only defaults when the grid is absent, so explicit zero, negative and blank
  counts fail cleanly.
- Probe text fields with the wrong type (format and codec names, profile, pixel
  format, colour tags, language and title) are treated as unknown and shown as
  `?` instead of raising `AttributeError` in the report or compatibility notes.
- Stream-copy `concat` now refuses a source whose name contains a newline or
  carriage return, because FFmpeg's line-based concat list cannot represent it
  and used to fail with a misleading "corrupt file" hint. The error suggests
  renaming the file or `--reencode`, which passes names directly.
- Probe reports with the wrong structure (a top-level list, non-object streams,
  non-object tags, side data or chapters) are refused as malformed metadata
  with a hint to check `KESTREL_PROBE`, instead of crashing with an
  `AttributeError`.
- `compare --metric vmaf` now reports a missing or malformed engine report as a
  clean error that suggests SSIM or PSNR, instead of a Python traceback or a
  bare JSON parser message. Odd report shapes and non-numeric scores are
  treated as no score rather than crashing.
- `--force` no longer replaces a named pipe, socket or device at the output
  path. Only ordinary files are overwritten, so a live special file cannot be
  silently unlinked by a conversion.
- `kestrel engine` now reports a file that exists but cannot start (wrong
  executable format, missing interpreter or lost execute permission) as a
  clean error with a hint instead of a Python traceback.
- A recursive `watch` no longer treats an unreadable subfolder as empty. The
  scan stops with a clear permission error, so media in that subtree cannot
  be ignored silently.
- An unreadable input folder no longer crashes `batch` with a Python traceback
  or lets `watch --once` report a successful scan of nothing. Both now stop
  with a clear permission error.
- Audio metadata that cannot be real is no longer trusted. A file whose WAV
  header claims a one-gigahertz sample rate used to make `concat --reencode`
  normalise to that rate and, worse, assemble an "empty" join of almost no
  samples. Impossible rates or channel counts are now shown as unknown by
  `probe`, and `concat` refuses such an input for both stream copy and
  re-encode instead of writing a valid-looking file with no sound.
- Studio's folder browser no longer offers pipes or device nodes as media
  files, and thumbnailing refuses a non-regular input before starting the
  engine. Selecting a pipe with a media suffix could block a request thread
  forever while the engine waited to open it.
- `probe` now treats a zero, negative or absurdly high frame rate as unknown
  metadata. Such a value used to be displayed as if it were real and, with
  `concat --reencode`, built an invalid `fps` filter instead of normalising
  the join.
- Studio's media endpoint now reports an output that was replaced by a folder,
  pipe or device as `404 output is not a regular file` instead of opening it and
  returning a server error (or blocking forever on a FIFO). A normal output is
  still served with byte-range support.
- Input paths that name an existing file are now used literally. A quoted path
  such as `take[1].mp4` used to be treated as a glob and could silently select
  `take1.mp4`, so `probe`, `convert`, `trim`, `gif`, `thumb`, `audio`, `concat`
  and `batch` read the wrong file. Genuine globs still expand when the path
  does not exist as typed.
- `concat` stream copy now refuses inputs whose colour metadata differs:
  HDR versus SDR, or a different transfer, primaries, matrix or range. Joining
  them used to succeed with the first clip's tags applied to every frame, so
  the second half played with the wrong colours or brightness. `probe --json`
  now also reports `color_range` so the mismatch is visible. Tone-map an HDR
  clip with `kestrel convert --tonemap` before joining it to SDR material.
- `concat` stream copy now refuses inputs whose matching tracks carry
  different language tags. The concat demuxer applies the first clip's stream
  labels to every segment, so joining an English-tagged episode with a Spanish
  one used to produce a file whose second half was silently mislabelled. Pass
  `--strip-metadata` when dropping the labels is intentional.
- `concat` stream copy now preserves track disposition flags (`default`,
  `forced` and the other flags) when every input agrees. The concat demuxer
  used to drop them outright, so even joining a file with itself turned a
  forced subtitle track into an unflagged one. Inputs whose matching tracks
  disagree are refused instead of applying the first clip's flags to every
  segment. `probe --json` now exposes each track's `disposition` string, and
  `--strip-metadata` drops the flags deliberately.
- `audio` now warns when the selected track has a language tag or title that
  the output container cannot store. MP3, FLAC, WAV and raw AAC drop both,
  while MP4/M4A keeps only the language tag; Ogg/Opus keep both. The warning
  names the label and points at `.ogg`/`.opus` instead of silently producing
  an untagged extraction.
- Windowed conversions now warn before dropping chapter markers. Direct
  `convert --start/--duration`, `trim --reencode` and `split --reencode` used
  to remove the chapter table silently while the batch and audio paths warned;
  the warning is included in `--json` output. Stream-copy `trim` with a window
  and stream-copy `split` now warn when chapters are dropped and report it in
  JSON instead of relying on the documentation alone.
- Recipe `audio` and `trim` steps no longer swallow warnings. Those commands
  run quietly inside a recipe, so chapter drops and per-track label losses
  used to vanish; the messages now appear in normal output and in each step's
  `warnings` array under `recipe --json`. Dry-run results include warnings
  that are already known.
- Stream-copy `split` no longer cuts subtitle cues in half. A cue crossing a
  part boundary was copied whole, stretching that part's Matroska duration;
  concatenating the parts then offset the next part and skipped video. Split
  now chooses a keyframe outside every subtitle cue (or the nearest cue edge
  when re-encoding), reports the moved boundary, and refuses when no safe
  boundary exists. `trim` and `split` also include cover-art and attachment
  losses in their normal and `--json` warnings instead of printing them only
  on a non-quiet run.
- Studio jobs for clips shorter than one second now get a thumbnail. The
  first attempt seeks to one second, which lands past the end; FFmpeg can
  exit successfully without writing a frame, and the old fallback only ran
  when the engine returned an error. The thumbnailer now retries from the
  start when the image is missing or empty and never caches a zero-byte file.
- `thumb --grid N` renders exactly N frames for a bare tile count. Previously
  a count such as 7 filled a complete 3×3 sheet with two extra frames. An
  explicit `COLSxROWS` grid still fills every cell. Single-frame and still
  thumbnails also run quietly by default instead of printing a meaningless
  0% progress line, while contact-sheet progress now tracks the clip.
- A recipe `engine` step can no longer write to the path it is reading, and
  no recipe step can overwrite the recipe JSON itself. The escape hatch used
  to bypass the input/output and source protection checks that every typed op
  gets. A deliverable that disappears before the step summary also no longer
  raises a raw `OSError`.
- `convert` with `auto` now recognises an `.aac` output as audio. It used to
  choose the video recipe and fail with a misleading "libx264 cannot be stored
  in a .aac file (try .mkv instead)" instead of extracting AAC audio.
- `thumb --grid` no longer clamps sampling to 25 fps, which silently left
  cells blank on short clips: a 0.2-second clip with `--grid 3x3` filled only
  four of nine tiles. `thumb --every` now sizes the default sheet to hold
  every sampled frame instead of keeping only the first nine, and an explicit
  grid that cannot hold them is refused with a hint rather than dropping
  samples.
- `convert --target-size` used to reserve a guessed 128 kbit/s for audio even
  when the preset encoded lossless FLAC or PCM, so the archive, `archive-h264`,
  `hdr` and `cinema` presets could overshoot the ceiling by a wide margin (a
  10-second clip with FLAC audio missed a 1 MiB target by 34%). The
  combination is now refused with a hint to add `--audio-codec aac`, pass
  `--no-audio`, or target the video rate with `--target-bitrate`, matching the
  audio-only command. The video budget now also reserves the same bitrate the
  plan actually encodes.
- An explicit `--hw nvenc`, `--hw qsv` or `--hw videotoolbox` that the engine
  cannot satisfy used to fall back to software silently. The fallback is now a
  warning in normal output, dry-run previews and the `--json` result, so a
  slow encode is explained instead of looking like a hardware run.
- `watch` now records the source's nanosecond modification time and size, so
  a replaced file whose old mtime was preserved by a sync tool is re-encoded.
  Older watch state without the new fields keeps its previous float-mtime
  behaviour and is upgraded on the next successful conversion.
- `convert --burn-subtitles --subtitle-file FILE -o FILE --force` used to
  overwrite the external subtitle input. The output guard now treats the
  subtitle file as a source, and also checks every media input rather than
  only the first. A finished output that is moved or removed before it can be
  measured is reported cleanly instead of raising a raw `OSError`.
- Stream-copy `split` no longer duplicates frames when a source's timeline
  starts before zero. Matroska commonly begins audio 21 ms early for AAC
  priming; keyframe times were absolute while `-ss` is relative to that
  origin, so each part began one keyframe early. Keyframe and subtitle times
  are now normalised to the container origin, keeping parts contiguous and
  preserving the source frame count when they are joined.
- `concat` treats track titles like language tags: a join no longer applies
  the first clip's commentary title to every segment. `--reencode` used to
  drop language, title and disposition from the result entirely; it now keeps
  them when the inputs agree and refuses disagreements unless
  `--strip-metadata` is passed.
- `concat` stream copy now refuses inputs whose audio channel layouts differ.
  Joining a 5.1 clip with a 5.1(side) clip used to succeed and label the second
  half with the first clip's layout, so those channels played through the wrong
  speakers. `--reencode` normalises the layout.
- `concat` stream copy now refuses inputs whose pixel formats or rotation
  differ. Joining an 8-bit clip with a 10-bit clip used to succeed and write a
  file that played, but decoded the second half incorrectly because the first
  clip's stream parameters were used throughout. Differing rotations likewise
  showed part of the join in the wrong orientation. Both are refused with a
  `--reencode` hint that normalises the clips.
- Studio now treats an absurdly long `Range` offset as a valid but
  unsatisfiable range (HTTP 416) or a clamp to the file size, and a request
  body with an integer too long for Python's JSON parser as `400 invalid JSON`
  instead of logging a server error. Recipe JSON with such an integer is
  refused with a clear "number that is too large" message, and probe metadata
  with one is reported as malformed instead of escaping as a raw parser error.
- `trim` stream copy uses `-to` for the end, so a cut stops at the requested
  end even when the seek lands on an earlier keyframe. The pre-roll is kept
  with normalised timestamps rather than leaving MP4 with hidden negative
  packets or Matroska with a stretched file. When that extra material makes
  the cut longer than requested, Kestrel now warns with the requested and
  actual lengths and suggests `--reencode`; `--json` reports `duration`,
  `requested_duration`, `preroll` and `warnings`. `--reencode` starts exactly
  at `--start`.
- `--speed` now adjusts size and bitrate targets to the shortened output, and
  a `--duration` longer than the source no longer inflates the budget window.
  An audio target that would need more than 1536 kbit/s is refused. Progress
  now tracks the shortened output instead of stopping at 1/speed of the bar.
  `--speed` also keeps every source frame now: FFmpeg's default frame-rate
  guess had been discarding half the frames of a 2x clip (and duplicating
  frames for slow motion). `--fps` is applied after the retime as the final
  output rate, and two-pass size targets share the same variable-timestamp
  policy instead of failing with "Nothing was written" when combined with
  `--speed`. Burned subtitles are now drawn before `setpts`, so cues move with
  the retimed picture instead of staying at their source times. Copied
  subtitle tracks are
  dropped with a warning because they cannot be retimed and used to stretch the
  output; `--burn-subtitles` keeps them. Chapter markers are dropped with a
  warning in video and audio conversions instead of being copied stale.
- Burning subtitles with `--start` now lines the cues up with the trimmed
  window. Input seeking rebased the picture to zero while the burn filter read
  cue times from the source timeline, so every cue in a trimmed clip was
  silently missing. External and embedded tracks work, including with
  `--speed`.
- Studio now resolves the `auto` preset for each uploaded file instead of
  applying the generic H.264 recipe to everything, so audio uploads stay
  audio and photos stay photos.
- Engine processes are handed back as soon as they finish, closing their
  progress pipes instead of leaving one open per Studio job.
- With `-p auto`, a still image written through `--outdir` or by `batch` and
  `watch` keeps a still-image name and stays a photo instead of becoming a
  one-frame video. `batch` and `watch` preserve `.jpg`, `.jpeg`, `.png` and
  `.webp`; BMP and TIFF sources become JPEG. A video size/bitrate target is
  ignored for those stills in `batch`, `watch` and Studio instead of failing
  them.
- The `thumbnail` preset now re-encodes a still image directly instead of
  seeking into it and producing an empty file; `--at` is refused for a
  still-image input.
- `kestrel thumb` resizes a still image directly instead of failing with an
  empty output. `--at` and contact-sheet options are refused for stills.
- An `-o` path ending in `/` now means a folder for `convert`, `trim`, `gif`,
  `thumb`, `audio` and `concat`, and is created if missing. `concat` writes
  `concat.mp4` inside it. Before, the trailing slash was lost and the command
  reported a missing extension.
- Recipe variable names are validated in the recipe and on `--var`, so a typo
  such as `--var bad-name=x` is refused instead of silently unused.
- Recipe steps now refuse fields the operation does not accept, so a typo such
  as `"resoluton": "720p"` fails with the allowed field list instead of
  silently running at the default size.
- Studio jobs accept a target bitrate, so the web UI can match
  `batch --target-bitrate`. Size and bitrate targets are mutually exclusive,
  just as they are on the command line.
- Recipe `trim` steps pass `quality` through when `copy` is false instead of
  silently encoding at the balanced default.
- `thumb` now accepts the same `--progress` modes as the other media
  commands, so a long contact sheet can report progress.
- `version` reports an engine that exits unsuccessfully as unusable instead of
  printing its stray output as a version; `--json` includes the `usable` flag.
- Config changes are written to a temporary file and atomically renamed, so a
  failed or interrupted `config set` leaves the previous file intact.
- `doctor` treats a probe that cannot report a version as an unusable
  installation instead of reporting an all-clear and letting every later
  probe command fail.
- `kestrel engine` passes option-like arguments without requiring `--`, while
  `engine --help` shows Kestrel's own help. The `version` command is now
  documented and listed alongside the others.
- `explain` no longer treats Kestrel's own `--no-color` or `--verbose` flags
  as part of the FFmpeg command when they follow the subcommand.
- Recipe `engine` steps no longer pass the output path twice when the
  documented `{output}` placeholder is used. A misplaced placeholder is
  refused, and `--dry-run` shows the complete command including the output.
- Recipe `--dry-run` now previews multi-step pipelines whose intermediate
  files do not exist yet, and it prints engine commands for trim, GIF,
  thumbnail and audio steps instead of staying silent.
- A missing or non-executable engine path now exits `127` as documented, so a
  script can tell an installation problem from bad arguments.
- `watch` now keeps the symlink's own name when a media symlink inside the
  watched folder points outside it, instead of crashing on the unresolvable
  relative path.
- `--end` and `--duration` are refused together on `convert`, `trim`, `gif`
  and `audio`, so a contradictory time window cannot silently prefer one.
- `config set` now ignores surrounding whitespace and accepts enumerated
  values case-insensitively, consistently with its documented preset handling.
  A whitespace-only or empty `studio_host` is refused instead of silently
  binding the studio to every interface, and pasted paths are stored without
  accidental leading or trailing spaces.
- Size targets and progress now budget for the clip time actually left after
  `--start`, and a `--duration` that runs past the end no longer inflates the
  estimate.
- Studio's fine tuning has separate End and Duration fields, and the request
  is refused if both are filled. Previously only an absolute end time could be
  sent, so entering a duration there silently trimmed to the wrong point when
  a start was also set.
- A permission error while probing now says the input file must be readable,
  instead of wrongly suggesting that the output directory is not writable.
- A corrupt or empty input now suggests checking the download or source,
  instead of the circular advice to run `kestrel probe` while probing.
- `batch` keeps a symlinked source's own name and folder layout; a target
  outside the input tree no longer turns sibling outputs into deeply nested
  absolute paths.
- The install script reports a missing `--prefix` directory with usage and
  exit `2` instead of failing silently on a bad `shift`.
- Recipe `engine` steps now refuse a nested object or boolean in `args`
  instead of stringifying it into an argument the engine cannot understand.
- Studio's media endpoint now honours suffix byte ranges, clamps oversized end
  offsets, and answers unsatisfiable ranges with `416` and
  `Content-Range: bytes */SIZE` instead of a malformed or empty `206`.
- The `explain` table no longer contains an empty placeholder flag entry.
- `explain` now notices value-less flags such as `-vn`, `-an` and `-shortest`.
  Before, its preset checks compared the flag's missing value with `None`, so a
  filtered stream that was also dropped produced no warning and a looped image
  was told to add `-shortest` even when it was already there.
- A metadata tag with an empty key such as `=value` is refused up front instead
  of being passed through as a silent no-op; `title=` is still accepted to
  clear a tag.
- A recipe that fails while resolving its top-level `input`, `output` or
  `work` path no longer leaves its temporary work folder behind.
- `--dry-run` is now side-effect-free for `convert`, `trim`, `gif`, `thumb`,
  `audio`, `concat`, `batch` and `watch`: it validates the destination but does
  not create output folders or write watch state. A file where a folder
  belongs is refused by every command, not only `convert` and `concat`, and a
  broken or looping symlink on the output path is now refused during the
  preview instead of passing and failing only when the real run tries mkdir.
- `audio song.m4a` and `gif animation.gif` no longer choose the input itself
  as the default output; they write `song-kestrel.m4a` or
  `animation-kestrel.gif`, matching `convert`.
- A broken config file now produces one warning per run instead of the same
  warning twice while parsing defaults and then showing the values.
- `config set preset` now accepts the same aliases as `-p` (`webm`, `mp3`,
  `hevc` and so on) and stores the canonical preset name; the lookup is also
  case-insensitive.
- `batch` now refuses an output folder that is also a source folder even when
  the extensions differ, so a second run cannot pick up its own outputs as new
  sources. This matches `watch` and the documented safety rule.
- `watch` now refuses an output folder that contains the watched folder; it
  would otherwise exclude every source from the scan and silently do nothing.
- `convert -o FILE` with no extension now explains that a media extension is
  required and points at `--outdir`, instead of reporting a blank format.
- `batch` and `watch` now treat a manifest or state file that is not UTF-8 as
  damaged and rebuild it with a warning, instead of aborting the run.
- `recipe` reports a non-UTF-8 recipe cleanly, and a recipe saved with a UTF-8
  BOM now loads normally. Batch, watch, concat lists and config files also
  accept a BOM.
- A failed early recipe validation now removes its temporary work directory.
- `concat` reports a missing, non-file or non-UTF-8 `.txt` list cleanly
  instead of raising a traceback, and list paths resolve relative to the list.
- Audio-only output now validates `--target-bitrate` against the 8k–1536k
  audio range instead of passing values such as `4M` to a lossy encoder that
  silently clamps them.
- `trim` now refuses still images with a pointer to `convert`/`thumb` instead
  of reporting that a PNG video cannot be copied into a PNG file.
- `concat` now explains mixed stream layouts ("some inputs have video and
  some do not") and refuses still images instead of reporting a misleading
  codec/resolution mismatch.
- `concat` now validates the output container before a stream copy: H.264 or
  AAC into WebM and video tracks into audio-only containers are refused with a
  `--reencode` hint instead of failing in the muxer.
- The `gif` preset now refuses non-`.gif` outputs and the `thumbnail` preset
  refuses video or GIF extensions. Previously a mismatched name could make
  the muxer pick a different codec and produce an H.264 "GIF" or a tiny MP4
  still.
- Video output validates an explicit `--audio-codec` against the container:
  AAC in WebM is refused with Opus/Vorbis alternatives instead of failing at
  the muxer, and lossless audio overrides no longer inherit a lossy default
  bitrate.
- The audio preset now refuses codec/container mismatches such as AAC in an
  MP3 or FLAC in an M4A before encoding, matching `kestrel audio`. `.m4a`
  accepts lossless ALAC, and lossless codecs no longer inherit a lossy
  default bitrate that made the command fail.
- On audio-only output, an explicit `--audio-bitrate` with `--target-size` is
  refused instead of being silently replaced by the bitrate the size budget
  computes.
- `install.sh` turns a permission failure into a short error with the writable
  `--prefix` and `sudo` options, instead of a raw `install: cannot create
  directory` message.
- `batch` and `watch` validate `--target-size` before scanning or creating the
  output folder. A typo or zero size is a single usage error instead of a
  per-file failure, and `watch` no longer accepts it silently on an empty
  folder.
- A size or bitrate target with an AV1, ProRes or hardware encoder is refused
  with a hint instead of quietly switching the encode to H.264. Targets stay
  on presets based on H.264, HEVC or VP9, which support reliable rate control;
  their plan summary now reports the bitrate instead of a CRF number that was
  not used.
- An explicit `--crf` combined with `--target-size` or `--target-bitrate` is
  refused. The old plan reported the CRF in its summary while encoding with
  the target bitrate.
- Video-only options on audio output (`--codec`, `--crf`, `--hw`, `--rotate`,
  `--flip`, `--tonemap`, `--two-pass`) are refused with a pointer to the audio
  equivalent instead of being accepted and ignored. GIF and still output
  refuse `--codec`, `--crf`, `--hw` and metadata options the same way.
  Metadata tags now reach audio output, subtitle burning is refused there,
  and `--faststart` is applied to M4A and MP4 audio output rather than being
  silently dropped.
- `config set` reports an unknown key without wrapping the message in stray
  quotes.
- Configuration no longer advertises `theme`, `overwrite` or `keep_metadata`.
  Those keys were stored but never affected any command; `config set` now
  refuses them and `config show` lists only settings that change behaviour.
- `watch --once` exits 1 when a file fails to convert, matching `batch`, so
  cron and CI jobs no longer report success after an error. A continuous
  watch keeps running and reports each failure.
- `kestrel audio` validates explicit bitrates like `convert` does: values
  outside 8k–1536k are refused, and a bitrate on lossless FLAC or PCM output
  is refused instead of being passed to the encoder and ignored.
- `convert` refuses audio options on files without audio (`--loudnorm`,
  `--audio-codec`, `--audio-bitrate`), `--no-audio` combined with those
  options, and audio overrides on GIF/still output instead of ignoring them.
  `--faststart` is refused for containers other than MP4, MOV and M4A.
- `trim` and `concat` refuse a non-default `--preset` or `--quality` when
  stream-copying (no `--reencode`), instead of silently ignoring the request
  and producing an untranscoded file.
- `thumb` refuses conflicting frame-picking options instead of silently
  ignoring one: `--at` cannot be combined with `--grid`, `--every` or
  `--smart`, and `--smart` cannot be combined with `--grid` or `--every`.
  A smart contact sheet on a clip with no scene changes now explains that and
  suggests `--grid` or `--at`, rather than reporting no output.
- Shell completions now cover every CLI option in bash, zsh and fish. The zsh
  script previously offered no options at all, and all three scripts missed
  flags such as `--rotate`, `--speed`, `--two-pass`, `--workers` and the
  boolean `--no-faststart`. Preset, quality and config-key candidates come
  from the live tables, so they cannot drift from the CLI.
- The `gif` preset now applies `--rotate`, `--flip`, `--tonemap`, `--speed`
  and subtitle burning before palette generation instead of silently dropping
  them.
- The `thumbnail` preset no longer silently ignores `--start`, `--end`,
  `--duration`, `--fps` or `--speed`: it refuses them with a hint to use
  `--at TIME`. `--rotate`, `--flip`, `--tonemap` and subtitle burning now
  apply to the grabbed still instead of being dropped.
- Bitrates outside the usable range are refused before the engine runs:
  audio must stay within 8k–1536k and video targets within 8k–1000M. Values
  such as `--audio-bitrate 1` previously reached the encoder and failed with
  an opaque empty-output error. `--target-bitrate` is now honoured for
  audio-only outputs (it sets the audio bitrate) and refused for lossless
  audio, instead of being silently ignored. A bitrate on lossless audio inside
  a video container (for example `-p archive --audio-bitrate 128k`) is also
  refused instead of being passed to FLAC and ignored. A `--target-bitrate` on
  GIF or still output is refused rather than silently dropped.
- `bench --presets auto` now resolves the input against the `auto` rules before
  encoding, so an audio-only file benchmarks `audio` (and reports its Opus
  codec) instead of failing with "has no video track". The JSON row records
  `requested: "auto"` alongside the resolved preset.
- A read-only or otherwise unwritable output folder now produces a clear
  `cannot write to ...` error instead of a `PermissionError` traceback.
- A batch manifest or watch state path that is a directory (or otherwise
  unwritable) now produces a clear `cannot write ...` error instead of a
  traceback, and leaves the encoded output intact.
- SIGTERM is handled like Ctrl-C: the running engine is stopped, temporary
  output is removed, and batch/Studio jobs are cancelled. Previously a
  termination signal left a zero-byte `.kestrel-*` file and an orphaned
  engine process behind.
- Studio shortens very long upload filenames to fit filesystem limits and
  removes a partial upload when the disk write fails, reporting a clean error
  instead of a server error.
- Ctrl-C in `kestrel studio` now stops the active encode immediately and
  cancels queued jobs instead of waiting for the encode to finish.
- Ctrl-C during an encode now removes the partial `.kestrel-*` temporary file
  instead of leaving it next to the destination. The same cleanup covers
  interrupted GIF, thumbnail, trim, audio and batch/watch jobs. An interrupted
  parallel `batch` also stops its running engines and drops queued jobs instead
  of waiting for every active encode to finish.
- Reinstalling or upgrading with `install.sh` no longer nests `docs/docs`,
  `brand/brand`, `examples/examples` or `engine/engine` under the installed
  documentation folder; old copies are replaced cleanly.
- Oversized or non-finite time and size values are rejected with a clear
  `kestrel: error` instead of a traceback or an opaque FFmpeg failure.
  `parse_time` now refuses negative, infinite and `nan` durations, and
  `parse_size` caps budgets at 1 PiB.
- A config path that points at a directory or an unreadable file now produces
  a warning and safe defaults for ordinary commands, and a clean error for
  `config set`/`config init`, instead of a traceback. An unwritable config
  location is reported the same way.
- `batch` and `watch` now recover from a damaged JSON manifest/state file:
  invalid structure or entries are dropped with a warning and the file is
  rebuilt, instead of a traceback. `watch --quiet` also suppresses the startup
  banner and stop message, leaving only errors.
- Recipe fields are type-checked: wrong JSON types for `vars`, input/output
  paths, `codec`, `resolution`, `crf`, `metadata`, audio bitrate/channels,
  subtitle paths and step options produce a clear error instead of a
  traceback. The same checks cover option values passed through the API.
- An unmatched glob now reports `no files match 'pattern'` with a hint instead
  of treating the pattern as a literal missing file.
- Studio returns a clean 400 for malformed job and probe payloads (a non-list
  `paths`, numeric paths, non-string options, or a non-boolean `no_audio`)
  instead of a 500 error or character-wise path handling. Malformed
  `Content-Length` headers and stray `/thumb` or `/media` routes are also
  rejected cleanly rather than raising a server error.
- `batch` and `watch` with the default `auto` preset now name audio-only
  outputs `.ogg` instead of writing Opus audio into a `.mp4` file.
- `concat --reencode` now keeps the first clip's frame rate. Previously a
  `setpts`/`fps` filter ordering slip silently resampled every join to 25 fps,
  dropping frames even when all inputs were 30 or 50 fps.
- `batch --workers` is checked against 1–64 instead of silently treating `0`
  as serial; the worker count is now honoured without an undocumented cap.
- `watch --settle nan` reports that a finite number is required instead of
  saying a non-negative infinity is "negative".
- `thumb --every` with an interval too long for the clip reports "yields no
  frames" with a hint instead of an opaque engine no-output error.
- `convert -p audio --no-audio` is now refused instead of quietly producing
  an audio file; `--fps` and `--resolution` with the audio preset are refused
  too. `--at` is refused outside the thumbnail preset instead of being ignored.
- `convert -o FILE --outdir DIR` is refused instead of silently ignoring the
  explicit output filename.
- A recipe step with an unknown `op` is reported by name instead of a
  misleading "has no input" message.
- The studio rejects a JSON request body that is not an object with a clear
  `400` message instead of a generic server error.
- An explicitly empty preset name is now refused instead of silently meaning
  `auto`, so `bench --presets ''` and `convert -p ''` fail with a hint.
- `studio` flushes its startup banner, so `--port 0` reports the chosen port
  even when output is redirected to a file or captured by a script.
- `--dry-run --json` now prints pure JSON for `convert`, `trim`, `gif`,
  `thumb`, `audio`, `concat` and `batch`; the human-readable command preview
  no longer contaminates machine output.
- `kestrel explain` accepts `--json` before or after the command, and
  `kestrel explain -i ...` works without a `--` separator.
- `gif` turns a still image into a static GIF held for `--duration` seconds
  (default 1) instead of failing with an opaque trailer error; `--start` and
  `--end` are refused because a still has no timeline. `convert --preset gif`
  handles stills the same way.
- `concat` stream copy now refuses inputs that disagree on audio presence,
  codec, sample rate or channels. Mixing AAC and MP3 previously "succeeded"
  but produced a corrupt, wildly long file; use `--reencode` to normalise.
- `bench` now exits `1` when any selected preset fails (for example an
  audio-only input or an invalid resolution) instead of reporting failure
  with a success exit code.
- `trim` and `concat` reject non-media outputs such as `.txt` or `.xyz` with
  a hint, instead of an opaque engine header error.
- `--start` at or past the end of a clip is refused by `convert`, `trim`,
  `gif` and `audio`; previously it could emit an empty file or return the
  full-length source.
- `--target-size` together with `--target-bitrate`, and `--two-pass` without
  either, now fail with a clear hint instead of silently ignoring one flag.
- `kestrel engine` with no arguments prints a usage hint instead of dumping
  the engine's own help and exiting `1`.
- Every encoding command now refuses an output path that is one of its own
  inputs, even with `--force`; previously `trim` and `concat` could quietly
  replace the source file with the new encode.
- `batch` refuses an output folder that would overwrite its input files,
  before any job runs, instead of partially converting in place.
- `thumb` and `gif` explain that the input needs a video track when handed an
  audio-only file, rather than surfacing an opaque FFmpeg stream error.
- `trim` stream copy now checks that the target container can actually hold
  the source codecs (H.264 cannot go into WebM, AAC cannot go into MP3) and
  suggests `--reencode`, `gif`, `audio` or `thumb` instead of failing inside
  FFmpeg.
- The default `auto` preset now really inspects the output extension, as
  documented: `.webm` becomes VP9/Opus, `.mkv` an archival HEVC/FLAC file,
  `.mp3`/`.m4a`/`.wav`/`.flac` audio only, `.gif` an animation and image
  extensions a still. Before, every `auto` output tried H.264 and common
  targets such as WebM failed.
- `config set` validates ranges and choices (`workers` 1–64, `studio_port`
  1–65535, `preset`, `quality`, `progress`), and a hand-edited invalid config
  warns and falls back to defaults instead of breaking a later command.
  `config set` can also repair such a file without editing it by hand.
- `--subtitle-file` is validated before encoding and implies subtitle burning,
  so a lone file path is no longer silently ignored.
- `watch` rejects a zero/negative `--interval` or negative `--settle` instead
  of busy-looping or crashing inside `time.sleep`.
- `bench` rejects unknown presets and non-positive `--seconds` before starting
  an encode.
- `studio` rejects out-of-range ports cleanly, prints the actual ephemeral port
  when `--port 0` is used, and brackets IPv6 URLs correctly.
- Output paths that exist as regular files now fail with a clear "not a
  folder" message in `convert`, `batch`, `watch` and `studio` instead of a
  `FileExistsError` traceback; missing or unreadable recipes report a clean
  error too.
- Extensionless `trim`, `concat`, `gif` and `thumb` outputs, non-GIF GIF
  outputs, non-image thumbnail outputs, out-of-range GIF loop counts and
  invalid `--every` values are refused before the engine runs.
- `thumb --every T` now builds a contact sheet as documented instead of
  silently ignoring the interval.
- `--loudnorm-target` and `--target-lufs` now imply normalisation instead of
  being silently ignored when the enable flag was omitted; targets outside
  -70…-5 LUFS are rejected.
- `kestrel audio` rejects unknown output extensions, codecs that cannot live
  in the chosen container, unavailable encoders, malformed bitrates, channel
  counts outside 1–8 and sample rates outside 8000–192000 Hz before encoding.
- Resolutions outside 16–16384 pixels are refused with a clear hint instead
  of being passed to the scaler.
- Explicitly configured engine/probe paths (`--engine`, `--probe`,
  `KESTREL_ENGINE`, `KESTREL_PROBE`) must exist and be executable; Kestrel
  fails with a clear error instead of silently falling back to the bundled
  binary. `doctor` exits `1` for an unusable engine.
- Conversion rejects CRF values outside the encoder's range, malformed
  bitrates and unavailable audio encoders before the engine runs.
- Thumbnail grids validate `--grid` (and reject impossible widths) with an
  actionable message; `--grid 6` now produces the expected 3×2 sheet instead
  of a 2×2 one. GIF widths are validated too.
- Studio refuses cross-origin requests and DNS-rebinding Host headers, and
  sends CSP, frame and referrer protections; the local server is no longer a
  CSRF target for pages visited in the same browser.
- `compare` now compares the shared window when durations differ and reports
  the shorter range, instead of returning a misleading score for mismatched
  timelines.
- `explain` no longer claims a video filter is ignored when only the audio
  stream is copied (and vice versa).
- Concat re-encoding normalises mismatched resolutions, frame rates, pixel
  formats and audio parameters instead of failing at the concat filter; clips
  without audio are filled with silence rather than muting the whole join.
- Unknown preset names in `presets`, `batch`, `watch`, `trim`, `concat` and
  recipes fail with an actionable error instead of a traceback; unknown
  quality names are rejected instead of silently using the balanced default.
- Size targets choose a container-compatible two-pass codec (H.264, HEVC or
  VP9) instead of trying to write H.264 into WebM; under-budget encodes count
  as hits rather than misses.
- `probe` no longer penalises audio-only files or still images for having no
  video codec; audio and image compatibility notes are accurate.
- Invalid speed, frame-rate and resolution values are rejected before the
  engine runs; numeric recipe values supplied as variables are coerced.
- Release tarballs keep `engine/README.md` and `engine/verify.sh` under
  `engine/` rather than flattening them into the archive root.
- `install.sh` installs the engine provenance docs with the rest of the
  documentation.
- Watch re-encodes edited sources, files whose settings changed, and outputs
  deleted from disk; `--force` redoes unchanged files once.
- Watch waits for files being copied to settle, and survives files that vanish
  between a scan and their stat call.
- Square and vertical presets crop to the exact requested aspect ratio.
- Interrupted studio uploads are removed instead of left as partial files, and
  non-loopback binds print a warning.
- Concurrent studio submissions reserve distinct output names instead of
  racing to overwrite the same file.
- ProRes presets use `-qscale:v` rather than an invalid `-crf`.
- Target-size encoding budgets the trimmed duration and forces a compatible
  H.264 encoder when needed.

[2.0.0]: https://github.com/agent345345/kestrel/releases/tag/v2.0.0
