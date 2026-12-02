# Kestrel vs raw FFmpeg

FFmpeg is extraordinary infrastructure. It is also a toolbox with thousands of
sharp edges. Kestrel does not replace it; it packages the common jobs so the
sharp edges are not the first thing you meet.

## The same job, both ways

### Web video

```sh
# FFmpeg
ffmpeg -i holiday.mov -c:v libx264 -preset medium -crf 22 -profile:v high \
  -pix_fmt yuv420p -vf scale='min(1920,iw)':-2 -c:a aac -b:a 160k \
  -movflags +faststart -map_metadata 0 holiday.mp4

# Kestrel
kestrel convert holiday.mov -o holiday.mp4 --preset web
```

Kestrel also checks that the output container accepts H.264, refuses to
overwrite `holiday.mp4`, writes atomically, and reports ETA and realtime speed.

### Fitting an upload limit

```sh
# FFmpeg: you must compute the bitrate and run two passes
ffmpeg -i talk.mov -c:v libx264 -b:v 1180k -maxrate 1770k -bufsize 3540k \
  -pass 1 -an -f null /dev/null
ffmpeg -i talk.mov -c:v libx264 -b:v 1180k -maxrate 1770k -bufsize 3540k \
  -pass 2 -c:a aac -b:a 128k talk.mp4

# Kestrel
kestrel compress talk.mov -o talk.mp4 --target-size 25M
```

Kestrel accounts for the audio track, the trimmed duration and container
overhead, then verifies the result and prints whether the target was hit.

### Vertical social cut

```sh
# FFmpeg
ffmpeg -ss 12 -t 30 -i master.mov \
  -vf "scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920" \
  -c:v libx264 -crf 23 -c:a aac -b:a 128k -movflags +faststart short.mp4

# Kestrel
kestrel convert master.mov -o short.mp4 --preset social --start 12 --duration 30
```

### Contact sheet

```sh
# FFmpeg
ffmpeg -i clip.mp4 -vf "fps=1/5,scale=480:-2,tile=4x3" -frames:v 1 sheet.jpg

# Kestrel
kestrel thumb clip.mp4 -o sheet.jpg --grid 4x3
```

### Quality measurement

```sh
# FFmpeg (and then parse the log yourself)
ffmpeg -i source.mov -i encoded.mp4 -lavfi libvmaf -f null -

# Kestrel
kestrel compare source.mov encoded.mp4 --metric vmaf
#   VMAF  97.51  visually transparent
```

## Feature comparison

| Capability | FFmpeg | Kestrel |
|---|---|---|
| Codec coverage | Everything | Everything (same engine) |
| Named recipes | — | 17 presets |
| Quality axis | Manual CRF | `--quality high/balanced/small` |
| Size-target encode | Manual maths | `--target-size 25M` |
| Overwrite protection | No | Yes, by default |
| Atomic outputs | No | Yes |
| Progress + ETA | `-progress` stream | Bar, ETA, speed, JSON events |
| Actionable errors | Muxer noise | One sentence + hint |
| Trim | `-ss` placement rules | Lossless by default |
| GIF | Palette graph | One command |
| Contact sheet | `fps` + `tile` graph | `--grid`, `--smart` |
| Audio normalisation | loudnorm graph | `--normalize --target-lufs` |
| Batch | Shell loop | Parallel, resumable, manifest |
| Folder watch | inotify glue | `kestrel watch` |
| Declarative pipelines | — | JSON recipes |
| Quality metrics | Filter graphs | VMAF/SSIM/PSNR + verdict |
| Command explanation | Man pages | `kestrel explain` |
| Engine inventory | `-encoders`, `-filters` | `kestrel doctor` |
| GUI | — | Local studio |
| Scripting | Shell | `--json`, stable results |

## What Kestrel deliberately does not do

- It does not hide the engine. `--dry-run`, `--explain`, `--verbose` and
  `kestrel engine -- …` are always available.
- It does not reimplement codecs, filters or muxers.
- It does not upload, phone home, or require an account.
- It does not guess when a target is impossible; it stops and explains why.

## When to use raw FFmpeg

Use FFmpeg directly when you need a filter or muxer combination the front-end
does not model, when you are debugging codec behaviour, or when you are writing
a filter graph for a one-off experiment. Kestrel's `engine` subcommand and
`--dry-run` output are designed to make that transition easy.
