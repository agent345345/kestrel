# Command reference

Every command accepts `--no-color`, `--verbose`, `--engine PATH` and
`--probe PATH`. `--verbose` shows the engine's own log on failure.

Exit codes: `0` success, `2` invalid usage or refused operation, `127` engine
not found, `130` interrupted. A batch returns `1` if any job failed.

No command will replace one of its own input files with an output, even when
`--force` is given; choose another output name or folder.

Local inputs must be regular files. Folders, named pipes and device nodes are
refused before probing: a FIFO would otherwise block the probe (and the whole
command) forever. `probe` still accepts URLs, which the engine streams.

- [convert / compress](#convert--compress)
- [probe](#probe)
- [trim](#trim)
- [split](#split)
- [gif](#gif)
- [thumb](#thumb)
- [audio](#audio)
- [concat](#concat)
- [batch](#batch)
- [watch](#watch)
- [recipe](#recipe)
- [compare](#compare)
- [bench](#bench)
- [doctor](#doctor)
- [presets](#presets)
- [config](#config)
- [studio](#studio)
- [completion](#completion)
- [explain](#explain)
- [engine](#engine)
- [version](#version)

## Global behaviour

- Temporary files used for engine logging, concat lists and VMAF reports live
  in the system temp folder. If it is unwritable or full, the command stops
  with a clean "cannot create a temporary ..." error and a hint to check
  `TMPDIR` and free space, instead of leaking an `OSError` traceback.
- Outputs are written to a sibling temporary file and renamed only on success.
  If the destination disappears or becomes a folder while a long encode is
  running, the rename fails with a clean error and the temporary file is
  removed instead of leaving a traceback.
- An existing output is refused unless `--force` is passed. `--force` replaces
  ordinary files only: a pipe, socket or device at the output path is refused,
  so a live special file is never silently unlinked.
- An output path ending in `/` is treated as a folder and created as needed,
  even if it does not exist yet. This works for `-o` on `convert`, `trim`,
  `gif`, `thumb`, `audio` and `concat`.
- A malformed command line — an unknown flag, a flag with no value, a missing
  required argument or a value outside a fixed choice — is printed in the
  same `kestrel: error:` plus `hint:` style as every other failure, instead
  of argparse's bare usage dump.
- An explicitly empty path (`-o ""`, `--outdir ""`, `--dir ""`, `--log ""`,
  `--engine ""`, `--probe ""`, or a blank input path) is refused instead of
  falling back to a generated name or the bundled engine. A blank Studio
  `--host` is refused because it would otherwise listen on every interface.
- An input path that exists exactly as typed is used literally, so a quoted
  name such as `take[1].mp4` never selects `take1.mp4` by glob accident.
  Paths that do not exist are expanded as shell-style globs when they contain
  `*`, `?` or `[`. A leading `~` or `~user` is expanded first; an unknown
  user is refused with a hint to check the name instead of a pathlib
  traceback. This applies to every path option, the recipe path, the Studio
  folder browser and `KESTREL_ENGINE`/`KESTREL_PROBE`.
- A path that is a symlink loop is treated as unusable rather than crashing
  the Python 3.9–3.12 front-end: path comparisons use an absolute fallback,
  and the normal existence, file and folder checks report the path with a
  hint. A looping output name is still just a name for a new file; writing it
  replaces the unusable link and never touches a link target.
- An explicitly empty time (`--start ""`, `--end ""`, `--duration ""`,
  `--at ""`, `--every ""`) or resolution (`--resolution ""`) is refused
  instead of being treated as if the flag were absent; recipe fields are
  checked the same way. A time beyond 31 years is outside any real clip and
  is refused with a hint rather than overflowing a progress calculation.
  `--grid ""` is refused while a bare `--grid` keeps
  its documented 3x3 default.
- `--dry-run` describes the planned work and does not encode or create output
  folders. It still refuses an existing file where a folder is required,
  including an ancestor of a folder that does not exist yet. With
  `--json`, the document is the only thing on stdout so tools can parse it.
- For every command with a time window, `--end` and `--duration` are two ways
  to set the stop point and cannot be combined; passing both is refused.
  A window shorter than 1 millisecond is refused too: a zero formatted limit
  before `-i` means "no limit" to FFmpeg, which could turn a tiny GIF request
  into the whole clip, and sub-millisecond audio can contain no samples at
  all. Use at least 0.001 seconds.
- A `--duration` longer than the clip needs is harmless: Kestrel encodes only
  what remains after `--start`, and size budgets and progress use that same
  remaining length.
- `--json` prints a result document on stdout; progress goes to stderr.
- `--quiet` suppresses everything except errors.
- `--progress auto|bar|plain|json|none` overrides progress. `auto` uses a bar
  on a TTY and 10% milestones in a pipe. `json` emits one JSON object per line.
  With `--speed`, progress follows the shortened output rather than the source
  length.
- `--log FILE` (convert) writes a JSON record of the run. The destination is
  checked before encoding, so a folder path is refused instead of crashing
  after the media has been written. A pipe or device is refused because it
  would block or swallow the log, and a dangling symlink is refused because
  writing through it would create a file at the link target. A log path that
  names an input, a subtitle file or one of the outputs is refused too,
  because the log would otherwise replace that file with JSON. With several
  inputs, `--log` is refused: one record cannot describe every output, and
  writing the same path for each job would leave only the last run. Use
  `batch` for a combined manifest, or run each input separately.
- Ctrl-C and SIGTERM stop cleanly: the engine is killed, temporary outputs are
  removed, and the exit status is `130`. Parallel batch and Studio cancel
  queued work as well.

## convert / compress

```sh
kestrel convert INPUT... [-o OUTPUT | --outdir DIR] [options]
kestrel compress INPUT -o OUTPUT --target-size 25M
```

`compress` is an alias of `convert`.

| Option | Meaning |
|---|---|
| `-p, --preset NAME` | Recipe from `kestrel presets` (default `auto`) |
| `-q, --quality high\|balanced\|small` | Quality axis inside the preset |
| `--codec`, `--crf` | Override the preset's encoder or quality number |
| `--resolution 1080p\|720p\|4k\|WxH` | Cap or force output size (16–16384 px) |
| `--fps N` | Output frame rate |
| `--audio-codec`, `--audio-bitrate` | Override audio encoding |
| `--no-audio` | Drop audio |
| `--start`, `--end`, `--duration` | Trim while converting |
| `--target-size 25M` | Two-pass video or single-pass lossy-audio budget |
| `--target-bitrate 4M` | Bitrate target; for audio-only output it sets the audio bitrate (not with `--target-size`) |
| `--two-pass` | Force two passes for a bitrate or size target |
| `--hw auto\|none\|nvenc\|qsv\|videotoolbox` | Hardware encoder preference; an explicit backend that this engine lacks falls back to software with a warning |
| `--loudnorm`, `--loudnorm-target -16` | EBU R128 normalisation; target implies `--loudnorm` (-70…-5 LUFS) |
| `--burn-subtitles`, `--subtitle-file FILE`, `--subtitle-track N` | Burn embedded or external subtitles; a file alone implies burn, and `N` picks an embedded track (1-based) |
| `--tonemap` | Convert HDR to SDR; on an SDR source it warns and is skipped |
| `--rotate 90\|180\|270`, `--flip h\|v` | Geometry |
| `--speed 0.25…4` | Retime video and audio |
| `--metadata KEY=VALUE` | Set a tag (repeatable) |
| `--strip-metadata` | Remove tags and chapters |
| `--faststart / --no-faststart` | MP4/MOV/M4A index placement; `--faststart` elsewhere is refused |
| `--at TIME` | Frame time for the `thumbnail` preset |
| `-f, --force` | Replace an existing output |
| `--dry-run`, `--explain`, `--json`, `--quiet`, `--log FILE` | Inspection and output |

`--speed` changes what every timestamp means. Every frame is kept and its
timestamp is retimed, which raises the effective frame rate for a speed-up and
lowers it for slow motion; `--fps` then resamples to the final rate you ask for.
A rate too low to produce at least one frame for the window is refused before
encoding (a 1-second clip needs 0.5 fps or more), and `--speed` changes the
window the rate applies to. Burned subtitles are drawn before the picture is
retimed, so a cue keeps its place relative to the action.
Burned subtitles also follow `--start`: input seeking rebases the picture to
zero while cue times stay on the source timeline, so Kestrel shifts the picture
forward for the burn filter and back afterwards. The filter reads the path
through two parsers, so Kestrel escapes apostrophes, colons, commas, brackets
and semicolons itself; a subtitle or source file with those characters in its
name still burns normally, as does one with an equals sign.
An MPEG-TS or MPEG-PS capture has no seek index, so a seek before the input
can land past its last decodable video packet. Kestrel decodes those files
from the beginning and applies `--start`/`--duration` on the output side
instead. The finished file is then checked for the picture and sound tracks
the conversion promised; if a stream decoded no frames, Kestrel reports the
missing track and deletes the partial result rather than publishing a
sound-only "video".
Copied subtitle tracks cannot be retimed by `setpts`; they would play at their
old times and can make the output longer than its picture, so they are dropped
with a warning that points at `--burn-subtitles`. Chapter markers are dropped
with a warning too, in both video and audio conversions, rather than leaving
markers that point past the end of the shortened file.

Unknown presets or qualities, CRF values outside the encoder's range,
malformed bitrates, resolutions outside 16–16384 px and unavailable audio
encoders are rejected before the engine runs, with a hint rather than an
FFmpeg error. Audio bitrates must stay within 8k–1536k and video targets
within 8k–700M; out-of-range values are refused instead of producing an
empty file. The 700M ceiling comes from FFmpeg's signed 32-bit rate-control
buffer: a higher target cannot open the encoder. A size target that implies
more than 700M over the selected window is refused as too large for that
window, with a hint to use a smaller size or keep more of the clip. GIF colours, GIF frame rate and GIF/thumbnail width are likewise
range-checked up front, with a hint naming the usable values. A loudness target outside -70…-5 LUFS is refused too. A bitrate
on lossless audio (FLAC, ALAC or PCM) is refused rather than silently ignored.
`--target-size` and `--target-bitrate` cannot be combined, `--two-pass`
needs one of them, and an explicit `--crf` cannot be combined with either
target. A size target cannot budget lossless FLAC, ALAC or PCM audio: the
archive, `archive-h264`, `hdr` and `cinema` presets are refused until the
audio is replaced with a lossy codec (`--audio-codec aac`) or dropped
(`--no-audio`), or the target is changed to `--target-bitrate`. On audio
output, an explicit `--audio-bitrate` cannot be combined
with either target: both set the audio bitrate, so Kestrel refuses instead
of ignoring one. A target replaces the preset's quality number with rate
control. Passing a target flag with an empty value is refused rather than
treated as if the flag were absent. A malformed target size (for example
`--target-size nope`) or one above 1 PiB is refused with a size hint before
planning, including inside Studio jobs, instead of leaking a bare parse
error.
Targets need an H.264, HEVC or VP9 preset; AV1, ProRes and hardware encoders
are refused instead of being quietly replaced with H.264. With `--speed`,
size and rate targets are computed over the shortened output, so a 2× clip
needs twice the bitrate for the same file size; an audio budget that would
need more than 1536 kbit/s is refused. A size target budgets every audio
track that is kept, not only the first, and both two-pass runs pass source
timestamps through unchanged so a clip that starts slightly before zero
(AAC priming in Matroska, for example) keeps its statistics in step. A size
target reserves the exact size of Matroska attachments it keeps and refuses
with a minimum-size hint when they alone cannot fit. Embedded cover art and
bitmap subtitle tracks (PGS/DVD/DVB) are refused because their bytes are not
budgeted: pass `--strip-metadata` to drop artwork, choose a container that
drops the tracks with a warning, or use `--target-bitrate`.
`--start` beyond the clip's duration is refused
instead of producing an empty or full-length file. On audio-only input,
`--start` is applied after the container read, so Ogg and Opus conversions
land inside the requested window. `-o` and `--outdir`
cannot be combined. An output filename needs a media extension; use
`--outdir DIR` or `-o DIR/` for a folder. A missing extension is refused with
that hint instead of a blank format error. Contradictory options are refused: `--at` outside the
thumbnail preset, and `--no-audio`, `--fps` or `--resolution` with an audio
preset. Audio overrides (`--audio-codec`, `--audio-bitrate`, `--loudnorm`) on
a file with no audio track are refused, and `--no-audio` cannot be combined
with them. An HDR source converted with an SDR preset is refused unless you
pass `--tonemap`: flattening it silently would leave washed-out colour and
HDR tags on an 8-bit file. `--tonemap` on an already-SDR source warns and is
skipped instead of failing in `zscale`. The `hdr` preset itself needs an HDR
source and refuses `--tonemap`, which would tag SDR pictures as HDR10. With
`auto`, HDR input chooses `hdr` for `.mkv`, `.mp4`, `.m4v`, `.mov`, `.ts` and
`.m2ts` output; other extensions ask for an explicit `--tonemap`.
Audio output refuses video-only options (`--codec`, `--crf`,
`--hw`, `--rotate`, `--flip`, `--tonemap`, `--two-pass`, subtitle burning)
and points at the audio equivalent where one exists. It also refuses an
audio codec the chosen extension cannot store, such as AAC in an MP3, and
accepts lossless ALAC in `.m4a` without appending a bitrate. Video output
applies the same check to an explicit `--audio-codec`: AAC in WebM is refused
with Opus/Vorbis alternatives, and lossless overrides such as FLAC in MKV or
ALAC in MP4 never get a bogus default bitrate. `--codec` and `--audio-codec`
take encoder names, not stream selectors: `copy` is refused because both
commands re-encode, `none` is not an encoder, and an audio encoder passed to
`--codec` (or a video encoder to `--audio-codec`) is refused before a command
is built. Near misses such as `h264`, `HEVC`, `mp3` or `AAC` suggest the real
encoder name instead of only reporting that it is missing. Metadata options do apply to
audio output; a tag needs a non-empty key (`title=`) but its value may be
empty. Converting a video keeps its subtitle tracks instead of dropping them:
a codec the output container stores is copied untouched, and a full-file
conversion repackages text subtitles (`mov_text` for MP4/MOV, SubRip for
Matroska, WebVTT for WebM). A windowed cross-container conversion cannot
retime converted subtitles safely, so it drops them with a warning and points
at the source container or `--burn-subtitles`. Bitmap subtitles such as PGS
need OCR and are dropped with the same warning when the destination cannot
store them. `--burn-subtitles` burns the first embedded subtitle track by
default and says so when there are several; `--subtitle-track N` picks another
(1-based). Only text subtitles can be burned: choosing a PGS/DVD/DVB bitmap
track is refused with a hint naming a text track or `--subtitle-file`, instead
of passing FFmpeg's "Not yet implemented" error through. An external
`--subtitle-file` is probed the same way: PGS/DVD/DVB pictures, and text
formats libass cannot draw such as SAMI, are refused before encoding with a
`.srt/.ass/.vtt` hint. An external subtitle file is an input, so the output
can never name the same path, even with `--force`. The flag requires
`--burn-subtitles` and cannot be combined with `--subtitle-file`. Matroska
output also keeps file
attachments such as subtitle fonts; other containers warn before dropping
them. A time-windowed audio-preset conversion drops chapters for the same
reason and warns when there were any; a full-file conversion warns when the
chosen container cannot store them. Extra video tracks (camera angles,
picture-in-picture) are not dropped
silently either: the first is transcoded and the rest are named in a
warning. Timed data tracks such as timecode or telemetry are dropped with a
warning after re-encoding, because their timestamps describe the old frames;
MP4's chapter track is not counted because chapters are copied separately.
`--strip-metadata` still drops tags, chapters and attachments; an explicit
`--metadata` value is written after the strip, so it can replace a dropped tag.
Converting an audio file keeps its embedded cover art when the output
container can hold it (`.mp4`, `.m4v`, `.m4a`, `.mp3` or `.flac`);
`--strip-metadata` drops it along with the tags. An explicit video preset
cannot turn one artwork packet into a timed picture: it is refused with a
hint to use `thumb` for the artwork, `audio` for the sound, or an audio
preset. The `auto` preset already treats the file as audio. GIF and still outputs refuse
audio overrides as well as
`--codec`, `--crf`, `--hw`, `--metadata` and `--strip-metadata`; `--rotate`,
`--flip`, `--tonemap` and `--speed` still apply to GIFs, and geometry and
subtitles still apply to stills. The `gif` preset only writes `.gif`, and the
`thumbnail` preset only writes `.jpg`, `.png` or `.webp`; a mismatched
extension is refused instead of letting the muxer choose a different codec. `--faststart` is refused for containers
other than MP4, MOV and M4A, and places the index first in M4A or MP4 audio
output. With `auto`, an audio-only
input written to a video-capable container
(`.mp4`, `.mov`, `.mkv`, `.webm`, `.avi`, `.mpg`, `.mpeg`, `.ts`, `.m2ts`,
`.mts`, `.ogv` or `.mka`) stays audio-only and uses a codec the container
supports: AAC, Opus or MP3, MP2 for MPEG-PS, and PCM where that is the only
kind the muxer takes. An extension that cannot hold the chosen codec, such as
`.wmv`, `.flv`, `.3gp`, `.mxf`, `.wma`, `.aif`/`.aiff` or `.alac`, is refused
with a Kestrel hint before anything is written instead of failing inside the
muxer mid-encode. Audio extensions choose the audio recipe, including `.aac`
(plain AAC), `.m4a`, `.mp3`, `.flac`, `.wav`, `.ogg`, `.opus` and `.mka`.
Matroska audio defaults to Opus; an explicit `--codec` can also choose FLAC,
ALAC, AC-3, E-AC-3, MP2, MP3, Vorbis, WMA, TTA, WavPack or the PCM layouts
Matroska can tag, and keeps per-track language and title tags. With `auto`,
a still image written with `--outdir` (or any
generated name) stays a still image instead of becoming a one-frame video; an
explicit video extension still asks for a video. For the `thumbnail` preset,
`--start`, `--end`, `--duration`, `--fps` and `--speed` are refused; use
`--at TIME` to pick the frame. A still-image input has only one frame, so
`--at` is refused there and the image is re-encoded directly. An audio file
whose only picture is embedded cover art also has one frame: the preset
extracts the artwork, and `--at` is refused with the same hint. `--rotate`,
`--flip`, `--tonemap` and subtitle burning apply to the still.
For the `gif` preset, `--rotate`, `--flip`, `--tonemap`, `--speed` and
subtitle burning are applied before palette generation; an audio file with
only cover art is refused because one artwork frame cannot become an
animation (use `thumb` for the picture or `audio` for the sound).

Examples:

```sh
# Web master, capped at 1080p
kestrel convert master.mov -o web.mp4 --preset web --resolution 1080p

# 25 MB upload, keeping the first 90 seconds
kestrel compress master.mov -o pitch.mp4 --target-size 25M --duration 1:30

# Burn an external subtitle file and normalise loudness
kestrel convert raw.mkv -o final.mp4 --burn-subtitles --subtitle-file subs.srt --loudnorm

# Explain every decision without encoding
kestrel convert raw.mkv -o final.mp4 --preset archive --explain --dry-run

# Convert a folder of takes; duplicate names get distinct outputs
kestrel convert takes/a/clip.mp4 takes/b/clip.mp4 --outdir encoded -p web
```

A size target works for video and lossy audio. Lossless audio, GIF and still
outputs refuse the option with an explanation instead of silently ignoring it.
A bitrate target is likewise refused for GIFs and stills.

When several inputs would produce the same name in `--outdir`, Kestrel keeps
the first and disambiguates later ones with their source extension
(`clip-kestrel.mp4`, `clip-kestrel-mp4.mp4`) instead of overwriting. A
generated name is also checked against every input: if it would land on
another source (for example `a.mov` and `a.mp4` sharing one `--outdir`), the
run is refused even with `--force` rather than replacing that source.

## probe

```sh
kestrel probe INPUT... [--json] [--summary]
```

Prints container, duration, size, bitrate, video and audio stream details,
the chapter count, and a playback-compatibility score with notes (for example "10-bit HEVC is not
universe on the web"). `--summary` prints one line per file; `--json` returns
the full metadata document, including a `chapter_list` with each usable
chapter's start, end and title. A video stream that is really embedded cover
art is marked `attached_pic: true` and labelled `cover art` in the human
report; audio commands treat it as artwork rather than as a timed picture.
An audio-only MPEG-TS/PS capture reports the end of its last decoded audio
frame: their PCR-based duration can stop before the final sound, which would
otherwise make a late `--start` look out of range and shorten the last part
of a split. If that tail cannot be decoded, the container's own duration is
kept rather than guessing.
File attachments such as subtitle fonts are counted in `attachments` and
listed in `attachment_tracks` with their codec, filename, MIME type and size
in bytes; the human report adds an `attachments N file(s)` line. `video_tracks` and
`audio_tracks` list every picture and sound stream, including a
`video_tracks[].attached_pic` flag for cover art. The `video` entry and the
human report always describe the primary timed picture, even if an attached
picture appears earlier in the container; only a file whose sole picture is
cover art reports the artwork. A `--summary` line says `cover art` instead of
printing the artwork's dimensions as if it were video. Each track list also reports
`language`, `title` and a `disposition` string such as `default`, `forced` or
`default+forced`, so the flags that decide which track a player picks are
visible. `data_tracks` lists timecode,
telemetry and similar streams; its `chapter` flag marks MP4's redundant
chapter track, which the chapter list already represents.
Shell globs are expanded by Kestrel, so a quoted
pattern such as `'clips/*.mp4'` works too. MPEG-TS files are read even when
they carry the usual SDT service table; the static engine's charset lookup is
kept away from incompatible host gconv modules so it falls back cleanly
instead of crashing. A folder is refused with a hint to
pass files instead of probing the directory itself. An `http://`, `https://`
or other URL is streamed by the engine instead of being treated as a local
path. A malformed URL (for example an unclosed IPv6 bracket) is refused
with a hint to fix the URL syntax before the engine is contacted. Metadata
that is not a usable number — infinite, not-a-number, absurdly
large, a zero/negative frame rate, a frame rate that is not a string or
number, a sample rate beyond 768 kHz, or a channel count beyond 512 — is
shown as unknown instead of breaking the report or feeding an invalid filter
to `concat`. A report with the wrong JSON shape (a
list at the top level, streams that are not objects, or tags/side data that are
not objects) is refused as malformed metadata with a hint to check
`KESTREL_PROBE`, instead of crashing on an unexpected type. A text field with
the wrong type (for example a codec name that is a list) is treated as unknown
and shown as `?` rather than breaking the report; a missing or null tag object
is treated as having no tags.

## trim

```sh
kestrel trim INPUT... [-o OUTPUT] --start 0:12 --end 0:42 [--reencode] [--preset web]
```

Stream copy by default: fast and lossless, but a cut can only begin at a
keyframe. The output starts at the keyframe at or before `--start`, so it may
include up to one keyframe interval of extra material before the requested
point; `--end` and `--duration` still stop at the requested end. An MPEG-TS
or MPEG-PS capture has no seek index and its byte seek can miss that
keyframe, so for MPEG-TS Kestrel finds the last video keyframe at or before
`--start` itself and seeks there on the output side, after the input. An
MPEG-PS output is named explicitly with the MPEG-2 program-stream muxer
(`vob`) rather than FFmpeg's default MPEG-1 System muxer: AC-3 and DTS are
MPEG-2 features, and a short audio-only AC-3 cut under three packs was
otherwise written but could not be reopened. An input-side seek starts the
picture at that keyframe but can leave slightly earlier audio attached,
putting the sound ahead of the picture; seeking
after the input keeps both streams on the same frame. If the source has no
video keyframe at all, the stream copy is refused with a hint to use
`--reencode`. A keyframe whose decode timestamp precedes its presentation
timestamp (open-GOP HEVC, for example) cannot be copied starting at its
presentation time without skipping reference frames and starting the sound
early, so that cut is refused with a hint to use `--reencode` instead of
writing a broken file. MPEG-PS seeking moves its audio and video by different
amounts, so a windowed stream copy of an MPEG-PS file is refused with a
hint to use `--reencode` or remux to MPEG-TS first. An audio-only stream copy
keeps the source codec, so the destination must hold it: copying Opus, AAC or
FLAC into an MPEG-PS file is refused with a hint to choose another extension
or re-encode to MP2. AIFF keeps the PCM layouts it can read back (16-bit
little- or big-endian, 24/32-bit big-endian, big-endian float, 8-bit and
A-law/mu-law); little-endian 24/32-bit and float samples are refused because
the muxer writes a header its own demuxer cannot read. Matroska audio
(`.mka`) accepts the broad set it really holds, including AC-3, E-AC-3, DTS,
TrueHD, WMA, Speex, TTA, WavPack, ADPCM and the PCM layouts Matroska can
tag; an audio-only `.mkv` uses the same table rather than the narrower
encoder list. Big-endian 64-bit/float and signed 8-bit PCM have no Matroska
tag and are refused up front. A video stream copy checks the destination's
own limits too: MPEG-PS keeps MPEG, AC-3, DTS or PCM sound, Ogg keeps
Theora with Vorbis or Opus, MXF keeps MPEG-2 or DV with PCM, and MP4, M4V,
MOV, WMV,
FLV, 3GP and AVI each accept only their own video and audio families. A
mismatched codec is refused before the muxer fails, and a combination the
muxer rejects anyway is reported as a Kestrel error rather than a raw
`Could not write header`. When that
pre-roll makes the cut longer than requested, Kestrel says so, naming the
requested and actual lengths; `--json` adds `duration`,
`requested_duration`, `preroll` and `warnings`. Use `--reencode` when the cut
must start exactly at `--start`. `--tonemap` also needs `--reencode`: it
converts an HDR source to SDR with the usual colour chain, and without a
re-encode the request is refused instead of being ignored. Audio-only
files seek after the input instead, so Ogg and Opus cuts land inside the
requested window instead of at a coarse page boundary; audio cuts are still
packet-aligned, so their length can differ by one or two frames. FLAC
stream-copy cuts are refused because the muxer keeps the source length in the
file header (a 1s cut would claim the original duration); `--reencode` is
lossless for FLAC and writes a correct header, and also gives frame-accurate
boundaries and applies a preset. When `--reencode` generates the output name
and the input container cannot be written (for example `.ts` or `.m2ts`), it
uses `.mp4` for `auto`/`web` or the preset's own container instead of naming a
file it will refuse. A cut drops chapter
markers and MP4's separate chapter track, because their timestamps no longer
describe the new file, and warns when the source had any; a trim with no
window is only a remux and keeps its chapters. Other data tracks, such as timecode or telemetry, are
refused for stream copy instead of being copied with stale timestamps; use
`--reencode` to rebuild the output from picture and sound. Subtitle tracks are
kept. A whole-file remux can repackage text subtitles into a codec the output
container understands (`mov_text` for MP4/MOV, SubRip for Matroska, WebVTT for
WebM). A windowed cut refuses that conversion instead: FFmpeg's subtitle
re-encoder reads past the requested end, so later cues would leak into the cut
and stretch its subtitle track. Choose a container that already stores the
source codec (`.mkv` for SubRip, MP4/MOV for `mov_text`) or burn the subtitles
in with `kestrel convert --burn-subtitles`. Bitmap subtitles such as PGS cannot
be converted to text without OCR, so an incompatible destination is refused
with the same hint. A cue that begins inside the window keeps its original
duration, so it may extend a little past the last video frame; stream copy
never rewrites subtitle timing. Embedded cover art
in an audio file is artwork, not a timed picture, so it does not stop the audio
from being trimmed. Artwork is kept in MP4, M4V, M4A, MP3 and FLAC output;
when the destination container cannot store it (for example `.mkv` or
`.wav`), stream copy drops it with a warning and keeps the sound instead of
writing a stray one-frame video track. Matroska output keeps file attachments
such as subtitle fonts, for both a windowed cut and a whole-file remux; other
containers cannot store a TTF attachment, so the output keeps picture and
sound, drops the attachments and warns instead of failing in the muxer. Still
images are refused because they are not timed clips; use `convert` or `thumb`
for those. Passing
a non-default `--preset` or `--quality` without `--reencode` is refused instead
of being ignored. Stream copy also checks the target container and refuses
impossible combinations (for example H.264 into WebM, or AAC into MP3) with a
hint to re-encode or use `gif`/`audio`/`thumb`. With several inputs, `-o` must
be an existing folder; duplicate names are disambiguated with the source
extension instead of overwriting. An explicit output filename needs a media
extension such as `.mp4`, `.mkv` or `.webm`. A `--start` at or past the end of
the clip is refused rather than producing an empty cut.

## split

```sh
kestrel split INPUT -o PARTS/ --parts 3
kestrel split INPUT -o PARTS/ --every 10:00 [--reencode] [--preset web]
```

Cuts one timed clip into numbered parts, named after the input
(`clip-part001.mp4`, `clip-part002.mp4`, …). Choose `--parts N` for N equal
lengths or `--every T` for fixed-length parts; the two are mutually exclusive.
Every destination is checked before the first part is written, so an existing
part refuses the whole split unless `--force` is given, and the output folder
is not created for a request that is already invalid. The final part always
has a useful length: a tiny trailing remainder is refused with a hint.

Stream copy is the default: fast and lossless, but parts can only begin at
keyframes. Kestrel snaps each requested boundary to the nearest usable video
keyframe (the earlier one wins a tie), which keeps equal parts balanced even
when the keyframe phase is offset from zero. On an MPEG-TS capture the parts
seek after the input, because that demuxer cannot reliably seek back to the
snapped keyframe from before it. A snapped keyframe whose decode timestamp
precedes its presentation timestamp (open-GOP HEVC, for example) cannot be
copied without skipping reference frames and starting the sound early, so
that split is refused with a hint to use `--reencode`. MPEG-PS seeking moves
audio and video by different amounts, so a stream-copied split of an MPEG-PS
file is refused with a hint to use `--reencode` or remux to MPEG-TS first.
An audio-only split keeps the source codec, so a source codec the destination
cannot hold is refused before any part is written. A video split checks the
same container limits as `trim`: MPEG-PS, Ogg, MXF, MP4, M4V, MOV, WMV, FLV,
3GP and AVI accept only their own codec families, and audio-only suffixes
refuse a video track.
Parts stay
contiguous — no frame is duplicated or lost — so their lengths can differ
from the request. If there are more
requested boundaries than usable keyframes, `split` refuses before writing
anything and reports how many parts the keyframes can support, suggesting a
longer `--every`, fewer `--parts` or `--reencode`; a clip with a single
keyframe at the start cannot be divided without transcoding. Subtitle packets
are copied whole, so a boundary inside a cue would stretch that part's
reported duration and make a later concatenation skip the opening of the next
part. Kestrel therefore chooses a keyframe outside every subtitle cue; with
`--reencode` it can use the nearest cue edge instead. A moved boundary is
reported in the warnings (also in `--json`), and if no safe boundary exists
the split is refused before writing. Packet timestamps are normalised by the
container's start time before snapping and seeking, so a Matroska file whose
audio starts a few milliseconds before zero (AAC priming) does not make a
part start one keyframe early and duplicate frames. Parts drop
chapter markers and MP4's chapter track, with a warning when the source had
any (also reported in `--json` as `warnings`), and inputs with other data
tracks are refused rather than carrying stale timestamps. Subtitle tracks are kept in
each part; stream-copied parts use the input container, so their codecs need no conversion.
Audio-only parts seek after
the input so Ogg and Opus do not pick up sound before the requested boundary.
FLAC stream-copy splits are refused because each part would report the source
duration in its header; `--reencode` is lossless for FLAC. `--reencode`
re-encodes each part with `--preset` and `--quality` for frame-accurate
boundaries, and `--tonemap` converts an HDR source to SDR; `--tonemap`
without `--reencode` is refused instead of ignored. A non-default preset or quality
without `--reencode` is refused instead of ignored. When a re-encoded input
container cannot be written (for example `.ts` or `.m2ts`), the parts use
`.mp4` for `auto`/`web` or the preset's own container. An audio file with embedded
cover art is split as audio, with the artwork copied into each part. Matroska
parts keep file attachments such as subtitle fonts; other containers cannot
store them, so a stream-copy split drops them with a warning. The input must
be a timed video or audio clip with a readable duration; GIFs and still
images are refused with a pointer to `convert`, `gif` or `thumb`.

## gif

```sh
kestrel gif INPUT [-o OUTPUT] [--start T] [--duration T] [--fps 12] [--width 720] [--colors 256] [--loop 0]
```

Generates a palette from the clip, then dithers with it. `--loop 0` loops
forever; `--loop 3` plays four times (`-1`…`65535`). Lower `--colors` for
smaller files. The output must be a `.gif`, and the input must have a video
track (use `audio` for sound-only files). A start past the end is refused.
Without `-o`, an existing `.gif` input produces `name-kestrel.gif` rather than
replacing the source. An HDR source is refused because GIF is an SDR format;
pass `--tonemap` to convert the picture before palette generation. On an
already-SDR source `--tonemap` warns and is skipped.
The duration limit is applied to the filtered frames rather than to the
input read, so a very short window still keeps its first frame. A start after
the clip's final frame cannot produce a GIF and is refused with a hint to
choose an earlier start or grab that frame with `kestrel thumb`.
A still image becomes a static GIF held for `--duration` seconds (default 1);
`--start` and `--end` do not apply to stills. A hand-written hold is capped at
100,000 frames at the chosen `--fps`, since a still is cloned for its whole
length and a huge duration would otherwise try to build an impossible
animation; shorten the hold or lower the frame rate. An audio file whose only
video stream is embedded cover art is refused, pointing at `thumb` to extract
the artwork and `audio` to work with the sound.

## thumb

```sh
kestrel thumb INPUT [-o OUTPUT] [--at T | --grid 3x3 | --smart] [--width 480] [--every T]
```

- default: one frame at 10% of the duration, or `--at`. A time past the end
  of the clip is refused with a hint instead of silently grabbing the last
  frame; `--at` cannot be combined with `--grid`, `--every` or `--smart`,
  which build contact sheets. Embedded cover art in an audio file is
  extracted as a still image; the contact-sheet options and `--at` are
  refused because there is only one picture.
- `--grid 3x3` or `--grid 9`: evenly spaced contact sheet. A bare tile count
  fills the nearest rectangle (`6` becomes 3×2), and a count that leaves spare
  cells (`7` in a 3×3 grid) renders exactly that many frames and leaves the
  rest blank; up to 100 tiles. An explicit `COLSxROWS` grid fills every cell
  by sampling fast enough for the clip, even when that repeats a source frame.
- `--every T`: place a frame every T seconds on a contact sheet. Without
  `--grid`, the sheet grows to the smallest rectangle that holds every
  sampled frame (up to 10×10); a longer clip sampled so finely that the
  frames cannot fit one sheet is refused instead of truncated. With an
  explicit grid, more samples than cells are refused with a hint, and
  unused cells stay blank. Cannot be combined with `--smart`. An interval
  that would yield no frames, or only one, is refused with a hint, and an
  interval so small that the count itself overflows is reported as more
  frames than one sheet can hold instead of as an internal error.
- `--smart`: picks scene changes (up to six frames). Cannot be combined with
  `--grid` or `--every`, which choose frames on a fixed schedule. A clip with
  no scene changes reports that clearly and suggests `--grid` or `--at`.
- An HDR source is refused because stills and contact sheets are SDR; pass
  `--tonemap` to convert the frames before scaling and tiling. On an
  already-SDR source `--tonemap` warns and is skipped.
- `--width` must be between 16 and 3840 pixels. An explicit `-o` needs an
  image extension such as `.jpg`, `.png` or `.webp`. The input must have a
  video track; sound-only files belong to `audio`. A still-image input is
  resized directly; `--at` and the contact-sheet options (`--grid`, `--every`,
  `--smart`) are refused because the image has only one frame. A tile count
  must be between 1 and 100; a zero, negative or blank count is refused,
  including when it comes from a recipe, instead of silently making one frame.
- `--progress auto|bar|plain|json|none` also works here. Contact sheets
  report progress against the clip they decode; a still image or single frame
  runs quietly by default because it finishes before a bar can render. Pass
  an explicit `--progress` mode to see its events anyway.

## audio

```sh
kestrel audio INPUT... [-o OUTPUT] [--codec aac|libmp3lame|libopus|flac|pcm_s16le]
                        [--bitrate 192k | --target-bitrate 128k | --target-size 25M]
                        [--normalize] [--target-lufs -16]
                        [--track N] [--channels N] [--sample-rate N]
                        [--start/--end/--duration]
```

The output extension picks a sensible codec; overrides are explicit. An
explicitly empty `--codec` is refused instead of falling back to the container
default. Without
`-o`, an input that already has the chosen extension (for example a `.m4a`
source and a `.m4a` output) produces `song-kestrel.m4a` instead of replacing
the source. With
`--normalize`, loudness is brought to the target LUFS, true peak is held at
-1.5 dBTP and the sample rate defaults to 48 kHz. A bare `--target-lufs -14`
also turns normalisation on. Unknown output extensions and codecs that cannot
be stored in the chosen container (for example FLAC in an MP3) are refused up
front, as are channel counts outside 1–8 and sample rates outside
8000–192000 Hz. Explicit bitrates, including `--target-bitrate`, must stay
within 8k–1536k and are refused on lossless FLAC, ALAC or PCM output; lossless
codecs never inherit a lossy default bitrate. `--target-size` budgets a
single-pass average bitrate over the audio actually encoded, so a `--start`
point and a duration reaching past the end are accounted for. It refuses
lossless output, sizes too small or too large for the clip, and cannot be
combined with `--bitrate` or `--target-bitrate` because all three set the same
rate. `.m4a` accepts AAC or ALAC. `.mka` defaults to Opus and accepts the
broader Matroska audio set (FLAC, ALAC, AC-3, E-AC-3, MP2, MP3, Vorbis, WMA,
TTA, WavPack and the PCM layouts Matroska can tag). Audio-only inputs seek
after the container read, so an Ogg or Opus `--start` lands inside the
requested window instead of at a coarse page boundary. A source with
several audio tracks extracts track 1 by default and says so; `--track N`
picks another, and a number outside the available range is refused before
any output is written. The selected track's language and title follow it
when the output can store them: Ogg/Opus and Matroska keep both, MP4/M4A
keeps the language tag, and MP3, FLAC, WAV and raw AAC cannot store either,
so Kestrel warns before dropping a meaningful label
instead of leaving the extraction silently untagged. A
full-file extraction keeps chapters when the container can store them
(MP4/M4A, MP3, Ogg/Opus, Matroska and WebM); AAC, FLAC and WAV drop them with
a warning. A time-windowed extraction drops them with a warning too, because
the sound is rebased but the source chapter table is not.
`audio` extracts the sound only; use `convert` when embedded cover art should
follow the audio into the new file.
Several inputs need an existing output folder
with `-o`; outputs that would share a name are disambiguated with the source
extension.

## concat

```sh
kestrel concat A.mp4 B.mp4 ... -o joined.mp4 [--reencode] [-p web]
kestrel concat list.txt -o joined.mp4 [--strip-metadata]
```

`concat` refuses inputs with chapter markers or tracks other than video, audio
and subtitles — including file attachments such as subtitle fonts — because it
does not merge chapters and cannot carry attachments or data tracks such as
timecode and telemetry. Pass `--strip-metadata` to drop tags, chapters,
attachments and data tracks before joining; this is the explicit way to accept
that loss.
Chapter markers used to disappear from a stream copy, while a re-encode copied
only the first clip's chapters, so the default is now a clean error.

Stream copy requires matching codecs, resolutions, frame rates, pixel formats,
orientation and colour metadata and is refused otherwise; mismatched frame
rates would distort timing, and mixing pixel formats, rotations or HDR/SDR
tags would corrupt or miscolour part of the join, so use `--reencode` to
normalise them. Stream copy also records each clip's real duration in the
concat list, so the final packet of one part is not dropped at the seam:
MPEG-TS and MPEG-PS audio parts join back to their full length instead of
overlapping by one frame per boundary. A re-encode of HDR clips requires
`--preset hdr`; a non-HDR
preset is refused instead of quietly flattening them, and mixing HDR with SDR
is refused. The `hdr` preset likewise refuses all-SDR inputs. It also requires every clip to carry the same tracks in the
same order. A second audio track or a subtitle track present in only one clip
is refused, because the concat demuxer maps streams by position and used to
drop the extra track without a word; clips that share the same extra tracks
keep them. Track language tags and titles are part of that layout too: the
concat demuxer labels every segment with the first clip's tags, so joining an
English-tagged track with a Spanish-tagged one is refused instead of
mislabelling half the join. Disposition flags such as `default` and `forced`
are checked the same way. When every input agrees, the join keeps them, so a
forced subtitle track does not arrive unflagged and a commentary title is not
lost; when they differ, the join is refused rather than applying the first
clip's labels or flags to every segment. `--reencode` follows the same rule
even though it creates a fresh video and audio track: matching labels and flags
are carried onto the result, and mismatched ones are refused instead of being
silently dropped. Pass `--strip-metadata` when dropping labels and flags is
intentional.
Matching text subtitle tracks are repackaged for the output
container when their codec does not fit, as a whole-file `trim` does; a join
has no window to retime, so this stays safe. An incompatible
bitmap subtitle is refused with a `.mkv`/burn hint instead of a muxer error.
An audio-only join treats embedded cover art as artwork rather than
a track that must match; the result keeps one copy of the cover when the output
container can hold it (MP4, M4V, M4A, MP3 or FLAC), unless `--strip-metadata`
is passed, which drops the artwork too. A `.flac` output refuses stream copy:
the muxer keeps the first clip's total-sample count in the file header, so the
join decodes to its full length but every header reader reports only the first
part's duration. `--reencode` is lossless and writes a truthful header. Joining
FLAC into `.mka` or `.mkv` is safe because Matroska carries the duration in its
own container. Passing a non-default
`--preset` or `--quality`
without `--reencode` is refused instead of being ignored. It also requires
every input to agree on audio presence, codec, sample rate, channel count and
channel layout; mixing AAC with MP3 (or a silent clip with an audible one) is
refused rather than producing a corrupt file. An input whose sample rate or
channel count is missing or impossible is refused even with `--reencode`: the
bogus header also makes FFmpeg see almost no audio, so the join would look
valid while carrying an empty track. Repair that file first. Mixing files with
and without a
video track is reported as such, and still images are refused because they are
not timed clips. Stream copy also checks the
output container: H.264 video or AAC audio into `.webm` is refused with a
`--reencode` hint instead of failing inside the muxer, a video track is
refused for audio-only containers, and MPEG-PS, Ogg, MXF, MP4, M4V, MOV,
WMV, FLV, 3GP and AVI are checked against the codec families they actually
hold. `--reencode` joins mismatched
inputs through a concat filter: every clip is
scaled and letterboxed to the first clip's frame size (capped by the preset),
then normalised to the first clip's frame rate, pixel format, sample rate and
channel layout. The filter graph carries one video and one audio track, so an
input with subtitle tracks or additional video/audio tracks is refused rather
than silently losing them. Burn the subtitles in or remove the extra tracks
first, or use stream copy with clips that share the full layout. Clips without audio are filled with silence so the join stays
in sync. Audio-only inputs are joined too: sample rate and channel layout are
normalised to the first clip, `-p audio` keeps its bitrate, and a video preset
uses the output container's usual audio codec (MP2 for MPEG-PS, for example).
A container that cannot hold the selected codec is refused with a hint before
the join starts. Mixing timed video with
audio-only files is still refused; convert the sound first or join it on its
own.
A `.txt` list contains one path per line; `#` starts a comment, and relative
paths are resolved against the list file's folder. UTF-8 with or without a BOM
is accepted. Spaces around a path are significant when that exact file name
exists; a line is only trimmed when the literal name does not, so an indented
list still works without silently joining a same-named file that lacks the
spaces. A missing list, a directory
named like one, or a file that is not UTF-8 text is refused with a clear error
instead of crashing. An empty or one-entry list says it needs at least two
paths, a missing entry names the file, and a folder entry is refused as not a
media file. Stream copy cannot represent a file name containing a newline or
carriage return because the concat list is line-based; such a name is refused
with a hint to rename it or use `--reencode`, which passes the names directly.
Missing output
folders are created automatically, and the output filename needs a video or
audio container such as `.mp4`, `.mkv`, `.webm`, `.mov` or `.m4a`. The list and
every input are checked before encoding starts.

## batch

```sh
kestrel batch 'clips/*.mov' -o delivered -p web -j 4 [--target-size 25M | --target-bitrate 4M] [--tonemap] [--recursive] [--resume] [--dry-run]
```

Runs conversions in parallel, writes `kestrel-batch.json` in the output folder,
and with `--resume` skips jobs already recorded as done. Inputs may be files,
quoted globs, or a folder, which expands to the media files directly inside it.
Add `--recursive` to scan that folder's subfolders too; nested sources keep
their folder layout (`a/clip.mp4` becomes `out/a/clip.mp4`). A recursive scan
skips the output folder, so a second run never treats earlier results as new
sources; the output folder must still differ from the scanned folder, which is
refused rather than producing a confusing empty scan. An unreadable folder —
at any depth with `--recursive` — stops the run with a clear error instead of
being reported as an empty one. Resume is make-like:
the output must still exist as a regular file at the same path, the source's
size and modification time must
match the recorded run, and the preset, quality, size/bitrate target and
`--tonemap` choice must still be the same, so edited files, changed settings
or a shifted generated name are encoded again. If a recorded output disappears in the instant
between the resume check and being measured, the job is encoded again instead
of failing the batch. `--force`
overrides `--resume` and redoes every job. A changed preset that plans a
different container is a different path, not the output the manifest recorded:
an existing file there is left alone and the job fails with the ordinary
"already exists" hint rather than being replaced silently. Pass `--force` to
replace it deliberately. If the manifest is damaged
(including a file that is not UTF-8, or JSON nested too deeply for Python's
parser) or contains invalid entries, Kestrel warns and rebuilds it instead of
failing. With `--json` that warning goes to stderr, so stdout stays one valid
JSON document.
A failure does not
stop the other jobs; the summary reports both counts and the exit code is `1`
if anything failed. A failed job prints the error and its hint, and the JSON
result and manifest entry keep the hint as well, so unattended runs retain the
next step rather than only the symptom. `--target-size` applies the two-pass size budget to every
file independently, which is useful for per-file upload limits, while
`--target-bitrate` gives every file a fixed rate for streaming ladders. They
are mutually exclusive, and an invalid value is refused before the folder is
scanned. `--tonemap` converts HDR sources to SDR; an HDR file with an SDR
preset is refused without it. `-j/--workers`
accepts 1–64 parallel encodes. Ctrl-C stops the active encodes, cancels work
that has not started yet, and exits with status 130; rerun with `--resume` to
pick up where it stopped.

Inputs from one folder keep plain basenames (`clip.mp4`). Inputs from several
folders keep their layout relative to the common parent
(`a/clip.mp4`, `b/clip.mp4`), and sources whose names would still collide get
their source extension appended (`clip-mov.mp4`, `clip-mkv.mp4`). A symlinked
source keeps the link's own name; if its target sits outside the input tree,
the output stays beside its siblings instead of reproducing the absolute
target path. Output
subdirectories are created automatically. The output folder must differ from
the folder holding the sources, and every planned output is checked against
every input, so a batch can never overwrite its inputs, even with `--force`.
With the default `auto` preset, audio-only sources keep an audio name such as
`song.ogg` instead of being written to a `.mp4` file, and still images keep a
still-image name such as `photo.jpg` instead of becoming one-frame videos. A
video size or bitrate target is ignored for those stills rather than failing
them, so a mixed folder still converts cleanly.

## watch

```sh
kestrel watch ~/inbox -o ~/inbox-kestrel -p mobile [--target-size 25M | --target-bitrate 4M] [--tonemap] [--recursive] [--interval 2] [--settle 2] [--once [--dry-run]]
```

Polls a folder, converts new or changed media, and keeps state in
`.kestrel-watch.json` in the output folder. The watched folder must be
readable: an unreadable one is refused at startup instead of reporting a
successful scan of zero files. The output folder must not be the
watched folder or one of its parents: either choice would hide every source
from the scan. A damaged state file (including a
file that is not UTF-8, JSON nested too deeply for Python's parser, or a
non-finite number such as `1e999`) is rebuilt with a warning instead of
stopping the watch. A recorded output is only reused
when it resolves inside this output folder and is not one of the watched
inputs; a stale or edited path is discarded and a safe planned name is chosen.
Edited sources are re-encoded even
though an output already exists, as are outputs deleted on disk. Change
detection compares the source's nanosecond modification time and size, not a
rounded timestamp, so a sync tool that preserves mtimes cannot hide a replaced
file's new content. An output
replaced by a folder, pipe or device is reported as an error instead of being
accepted as a finished encode. Changing the
preset, quality, size/bitrate target or `--tonemap` choice re-encodes files
this watch produced; `--force`
redoes them once even when nothing changed. When a settings or source change
also changes the container — `-p audio` writing `.ogg`, then `-p mobile`
writing `.mp4`, or a source replaced by an audio-only file under `auto` — the
new result goes to the newly planned name instead of failing on the old
extension. The previous output is left in place with a warning rather than
deleted; a watch never removes media it did not just write. Outputs Kestrel
did not create are left alone unless `--force` is given. `--once` performs a
single scan, which is useful in cron. `--interval` must be greater than zero
(up to an hour) and `--settle` cannot be negative.

Recursive watches preserve the input layout (`a/clip.mp4` becomes
`out/a/clip.mp4`), and sources that would otherwise share an output name are
disambiguated with their source extension (`clip.mov` → `clip-mov.mp4`,
`clip.mkv` → `clip-mkv.mp4`) instead of silently overwriting one another.
A recursive scan also reports an unreadable subfolder instead of silently
skipping the media inside it, so a permission problem cannot make files
disappear from the watch.
With the default `auto` preset, audio-only sources keep an audio name such as
`song.ogg`, and still images keep a still-image name such as `photo.jpg`; the
size/bitrate target is ignored for those stills.
`--target-size` applies the same per-file two-pass cap as `kestrel batch`, and
`--target-bitrate` applies the same fixed per-file rate; they are mutually
exclusive. A malformed or zero target fails at startup, even when the folder is
empty. `--tonemap` converts HDR sources to SDR and follows the same rule as
`batch`; without it, an HDR file and an SDR preset fail with a hint naming
the flag.
A continuous watch waits `--settle` seconds (default 2) after the last write
before converting, so a file still being copied is not picked up half-written.
`--once` ignores the settling delay and processes what is already present.
A one-shot scan exits 1 when any file failed to convert, so cron and CI can
notice errors; a continuous watch keeps running and reports each failure.
Repeated failures of the same unchanged file back off from 5 seconds up to
5 minutes instead of retrying every poll and filling the log; touching the
source or restarting with `--force` retries immediately. A failed event
includes `retry_in` (seconds) when the watch is continuous. Standard output is
line-buffered, so a piped log and its newline-delimited JSON events appear
promptly.
`--once --dry-run` previews that scan without encoding, creating the output
folder or changing watch state, which is useful for checking a preset or folder
layout before letting the watch run.
`--json` turns stdout into newline-delimited JSON: one `planned`, `converted`,
`failed` or `skipped` object per file, then a `summary` object with `scanned`,
`converted`, `planned`, `failed` and `skipped` counts. A failed event includes
its `hint` when one is available, and human output prints that hint on the
next line. The human banner is
suppressed and state-recovery warnings go to stderr, so every stdout line stays
parseable; stopping a continuous JSON watch with Ctrl-C emits a final
`{"event": "stopped"}` object instead of the human "stopped." line.

## recipe

```sh
kestrel recipe pipeline.json [--var key=value] [--dry-run] [--keep-work] [--json]
```

Runs a declarative JSON pipeline. See [recipes.md](recipes.md).

## compare

```sh
kestrel compare REFERENCE ENCODED [--metric auto|vmaf|ssim|psnr] [--json]
```

A matching-resolution encode is compared directly. When the encode has the same
shape at a different size — for example a 1080p file against a 4K master — it
is scaled back to the reference size and the result notes the resize. A
different frame shape (a crop) or display rotation is refused, because a score
across mismatched geometry would be misleading. A different frame rate is
refused as well: frame metrics pair frames by position, so 24 fps against
30 fps would score different moments rather than the same picture. A still
image can be compared with another still image, but mixing a one-frame image
with a timed clip is refused because the score would only cover the opening
frames. Embedded cover art is
not a timed picture, so an audio file is refused with a pointer to `thumb`
for extracting the artwork. An HDR reference and an SDR encode are refused
because the metrics would compare different transfer curves; tone-map the
reference first. Two HDR files can be compared, with a note that the scores
are not calibrated for HDR and are best read as relative. `auto` uses VMAF when the
engine has
libvmaf, otherwise SSIM. When the durations differ, only the shared window is
compared and the result says so rather than producing a meaningless score. The
temporary VMAF report path is escaped for both filter parsers, so a `TMPDIR`
containing spaces, commas, colons or apostrophes does not break the
comparison. If the engine still finishes without writing a readable VMAF
report, the comparison fails with a clear error that suggests `--metric ssim`
or `--metric psnr` instead of exposing a parser or file error. Scores are
interpreted as:

| Metric | Transparent | Good | Visible loss |
|---|---|---|---|
| VMAF | ≥ 95 | ≥ 90 | < 90 |
| SSIM | ≥ 0.98 | ≥ 0.95 | < 0.95 |
| PSNR | — | higher is better | — |

PSNR is reported as `inf` when the files are identical (the JSON `score` is
the string `"inf"`); a finite score means the encode changed pixels.

## bench

```sh
kestrel bench INPUT [--presets preview web archive] [--seconds 3] [--resolution 720p] [--tonemap]
```

Encodes a short sample with each preset and reports wall time, realtime speed,
size and codec. Temporary outputs are discarded. `--seconds` must be greater
than zero, and unknown preset names fail before any encoding starts. A folder
input, an empty `--resolution` or a malformed size is refused once up front
instead of repeating the same failure for every preset. `auto` is
resolved against the input first, so an audio-only file benchmarks the audio
preset instead of failing for a missing video track; the JSON row records both
the requested name (`auto`) and the resolved preset. The `thumbnail` preset
benchmarks a single still frame, so the sample length does not apply to it. A
preset that cannot encode the input is reported as `failed`, keeping the
original hint in both the JSON row and the human table (for example, a video
preset on audio explains that `--preset audio` is the right choice); the exit
code is `1` if any selected preset failed. An HDR input with an SDR preset
needs `--tonemap`, which benchmarks the tone-mapped delivery instead of
repeating an unusable hint for every row.

## doctor

```sh
kestrel doctor [--json]
```

Reports the engine and probe paths and versions, branding status, encoder and
filter availability, hardware encoder detection, and anything optional that is
missing. Both binaries must report a version for the installation to count as
usable. This is the first command to run when something looks wrong. It exits
`1` when the engine reports no version or no encoders, or the probe reports no
version.

## presets

```sh
kestrel presets [NAME] [--json]
```

Lists the recipes, or explains one in detail: container, codec, CRF values,
audio bitrate and resolution cap.

## config

```sh
kestrel config [show|path|init|get [KEY]|set KEY VALUE]
```

Reads and writes `~/.config/kestrel/config.toml`. Environment variables and
command-line flags still win. Keys: `preset`, `quality`, `workers`,
`output_dir`, `studio_dir`, `studio_port`, `studio_host`, `progress`. Values
are checked when set: `workers` must be 1–64, `studio_port` 1–65535, and
`preset`, `quality` and `progress` must name supported values. `workers` and
`studio_port` must be whole numbers; a TOML boolean, fraction or infinity is
refused instead of being coerced to `1` or truncated. Preset aliases
such as `webm` or `mp3` are accepted and stored under their canonical name.
Enumerated values are case-insensitive and surrounding whitespace is ignored,
so `" WEB "` becomes `web` and a pasted path cannot silently gain a trailing
space. Config key names are trimmed too. A rejected value or unknown key exits
`2` with a hint naming the usable range or the command that lists valid keys.
A config value must be valid UTF-8 text: a shell argument containing bytes
that are not UTF-8 is refused with a message naming the setting, instead of
failing later with a codec error while saving. A NUL character is refused in
a config value, since it cannot be used in a
folder or host name. `studio_host`
must be a bindable name or address: a hostname, an IPv4
literal, or an IPv6 literal written without brackets. URLs, paths and
`host:port` strings are refused, as are blank values. Empty
`output_dir` and `studio_dir` mean use the built-in default. A hand-edited
file with an invalid value produces a warning naming the setting and Kestrel
continues with the default for that setting while keeping the others; a table
or array where a single text value belongs is refused rather than becoming a
folder named `['a', 'b']`. A UTF-8 BOM from a Windows editor is accepted. Only
settings that change behaviour are stored. Unknown keys are reported in a
warning on stderr, with the closest valid key when there is one, and then
ignored; `config set` refuses a key it does not know. The `output`, `port` and
`host` aliases accepted by `config set` also work when hand-edited. Warnings
go to stderr, so `--json` output stays one parseable document. Changes are
written atomically, so a failed save leaves the previous file intact. Add `--json` to `show`,
`get`, `set`, `path` or `init` for a parseable document. Actions that take no
value refuse a stray word instead of ignoring it: `config show junk`,
`config path junk`, `config init junk` and `config get KEY extra` all exit `2`,
and a refused `init` does not create the file.

## studio

```sh
kestrel studio [--port 8765] [--host 127.0.0.1] [--dir DIR] [--no-open]
```

Starts the local drag-and-drop studio. Binds to localhost by default; uploads
and outputs stay in `--dir`. If `--dir` already contains an ordinary file named
`inbox`, Studio refuses to start with a hint instead of failing on the folder
creation. The `auto` preset resolves per uploaded file,
just as it does in `batch` and `watch`: audio-only files stay audio, still
images stay images and ignore a video size target, and video is sized to its
shape. Fine tuning accepts a target size or target bitrate (not both), along
with resolution, a start point plus either an end time or a duration (not
both), and an audio bitrate. A blank fine-tuning value is refused instead of
being silently ignored, matching the command line. `--port 0` picks a free
port, and the printed URL shows the real port even when output is redirected
to a log. The URL is correct for IPv6 hosts. The server checks Host and Origin headers so a
web page you happen to visit cannot drive your local studio, and sends
clickjacking/CSP headers. A malformed Host value (an unclosed IPv6 bracket,
trailing junk such as `[::1]evil`, or a non-numeric port) is refused instead
of being mistaken for a loopback address. A request body nested beyond
Python's JSON recursion limit is a clean JSON 400 like any other malformed
body, not a server traceback and a dropped connection. A malformed absolute
request target (for example a bad IPv6 literal) or a malformed Origin header
gets a clean JSON 400 or 403 instead of a server traceback and a dropped
connection. A rejected request also closes its connection: a cross-origin
POST is refused before its body is read, and keeping HTTP/1.1 alive would let
those unread bytes be parsed as a second, apparently local request. Every rejected Studio
request includes both an `error` and a `hint`: an unknown preset lists the
accepted names, and a non-file path explains that a regular media file is
required. The `--host` value must be a name or address, not a
URL or a `host:port` string; write IPv6 addresses without brackets. A bare
IPv6 literal binds an IPv6 socket; `127.0.0.1` and host names keep the IPv4
one. The bound address decides whether the Host check stays on: `127.0.0.2`,
a full IPv6 loopback literal, `localhost.` and a local alias such as
`ip6-localhost` are still local-only, so they keep the protection. If you
point `--host` at a non-loopback address,
Kestrel prints a warning because the studio has no authentication. The folder
browser skips broken symlinks, files that vanish mid-listing and non-regular
entries such as pipes or device nodes instead of failing the whole request;
an explicitly blank folder path is refused while omitting it lists your home
folder. Thumbnailing also refuses a non-regular input before starting the
engine, so a pipe in the inbox cannot block a request thread. An MPEG-TS/PS
preview tries the seek after the input as well, so the tile shows the frame
at one second instead of silently falling back to the opening frame. Uploaded names are reduced to a safe file
name inside the inbox, and a duplicate name gets `(2)`, `(3)` and so on
instead of overwriting the earlier upload. The file list shows names as plain
text, so a file called `<img onerror=...>.mp4` cannot run script in the page.
Interrupted uploads are removed instead of being left as partial media files,
and Ctrl-C stops the active encode and cancels queued jobs. A missing,
unreadable or replaced `index.html` produces a clean JSON 500 with a reinstall
hint rather than a raw server error. If an uploaded file disappears in the
instant between being saved and being measured, the upload still succeeds
with an unknown size instead of returning a misleading 500. If the inbox
becomes unreadable after startup (for example its permissions change), the
page still loads: `/api/info` returns the presets with an empty upload list
and an `inbox_warning` explaining which folder to fix. Only regular files
with a media suffix are listed, so a folder named like a video is not offered
as an upload. Downloading a
finished job requires its output to still be a regular file: if the path was
replaced by a folder, pipe or device, Studio reports a 404 instead of a server
error or a blocked request.

## completion

```sh
kestrel completion bash > ~/.local/share/bash-completion/completions/kestrel
kestrel completion zsh  > ~/.zfunc/_kestrel
kestrel completion fish > ~/.config/fish/completions/kestrel.fish
```

The scripts are generated from the same command, option, preset and config
tables the CLI uses, so every flag is offered in all three shells. `--preset`
and `--quality` complete their allowed values, `config get`/`config set`
complete setting names, and `watch` completes folders.

## explain

```sh
kestrel explain -- -i in.mp4 -c:v libx264 -crf 22 -movflags +faststart out.mp4
```

Translates an FFmpeg command into sections: input/output, codecs, quality,
filters, muxing and flags that matter. `--json` prints a stable document for
tools and may appear before or after the command; `--` is optional. Kestrel's
own `--no-color` and `--verbose` flags are also recognised on either side of
the command instead of being shown as engine options. A command supplied as
one quoted string is split with shell-like quoting; an unclosed quote or a
trailing backslash is refused with a hint to fix the quoting or pass each
argument separately. Option values are kept out of the output list, including
stream-qualified spellings such as `-filter:v:0` and expressions such as
`-force_key_frames expr:...`. The bundled engine's own `-h full` table tells
the parser which options consume a value, so muxer flags such as
`-avoid_negative_ts make_zero`, `-fflags +genpts` and
`-max_interleave_delta 0` are translated instead of having their arguments
reported as output files. A fixed list covers common flags when no engine is
installed, and genuine value-less switches such as `-y` and `-hide_banner`
never consume the token after them. `-loop 1` before an input is reported as a
looping image warning, while `-loop 1` after the input is understood as the
GIF play count. Codec flags follow FFmpeg's command order rather than flag
specificity: `-c:v libx264 -c copy` copies both streams, while
`-c copy -c:v libx264` encodes the video and copies the audio. An `-ss` with
no input after it is reported as an output seek, but a seek placed before its
own input in a multi-input command is not mistaken for one. An output that
names an input — including a different spelling of the same path — is reported
as a danger: FFmpeg opens the output with truncation before it reads, so the
source can be destroyed before the first frame is decoded.

## engine

```sh
kestrel engine -- -hide_banner -encoders
kestrel engine -hide_banner -encoders
```

Runs the bundled engine directly, passing every argument through. The `--`
separator is optional, but keep it when an argument would otherwise be read as
Kestrel's own help request (`-h`/`--help`). This is the escape hatch for codec
features the front-end does not model yet. `kestrel engine --help` describes
this command; `kestrel engine -- --help` shows the engine's own help. A file
that exists and is marked executable but cannot actually start (wrong binary
format or a missing interpreter) is reported as a clean error with a hint.

## version

```sh
kestrel version [--json]
```

Prints the product name, version, tagline, and — when an engine can be found —
its banner and path. `--json` emits `name`, `version`, `tagline` and an
`engine` object with `version`, `path`, `branded` and `usable`. The engine
object is `null` when no engine is installed. An unusable engine is reported
honestly (`usable: false`) with a pointer to `kestrel doctor`; this command
still exits `0` so scripts can inspect the document.
