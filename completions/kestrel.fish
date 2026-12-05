# fish completion for kestrel
complete -c kestrel -f -n '__fish_use_subcommand' -a convert
complete -c kestrel -f -n '__fish_use_subcommand' -a compress
complete -c kestrel -f -n '__fish_use_subcommand' -a probe
complete -c kestrel -f -n '__fish_use_subcommand' -a trim
complete -c kestrel -f -n '__fish_use_subcommand' -a split
complete -c kestrel -f -n '__fish_use_subcommand' -a gif
complete -c kestrel -f -n '__fish_use_subcommand' -a thumb
complete -c kestrel -f -n '__fish_use_subcommand' -a audio
complete -c kestrel -f -n '__fish_use_subcommand' -a concat
complete -c kestrel -f -n '__fish_use_subcommand' -a batch
complete -c kestrel -f -n '__fish_use_subcommand' -a watch
complete -c kestrel -f -n '__fish_use_subcommand' -a recipe
complete -c kestrel -f -n '__fish_use_subcommand' -a compare
complete -c kestrel -f -n '__fish_use_subcommand' -a bench
complete -c kestrel -f -n '__fish_use_subcommand' -a explain
complete -c kestrel -f -n '__fish_use_subcommand' -a doctor
complete -c kestrel -f -n '__fish_use_subcommand' -a presets
complete -c kestrel -f -n '__fish_use_subcommand' -a config
complete -c kestrel -f -n '__fish_use_subcommand' -a studio
complete -c kestrel -f -n '__fish_use_subcommand' -a completion
complete -c kestrel -f -n '__fish_use_subcommand' -a engine
complete -c kestrel -f -n '__fish_use_subcommand' -a version
complete -c kestrel -l at
complete -c kestrel -l audio-bitrate
complete -c kestrel -l audio-codec
complete -c kestrel -l bitrate
complete -c kestrel -l burn-subtitles
complete -c kestrel -l channels
complete -c kestrel -l codec
complete -c kestrel -l colors
complete -c kestrel -l crf
complete -c kestrel -l dir
complete -c kestrel -l dry-run
complete -c kestrel -l duration
complete -c kestrel -l end
complete -c kestrel -l engine
complete -c kestrel -l every
complete -c kestrel -l explain
complete -c kestrel -l faststart
complete -c kestrel -l no-faststart
complete -c kestrel -l flip
complete -c kestrel -l fps
complete -c kestrel -l grid
complete -c kestrel -l host
complete -c kestrel -l hw
complete -c kestrel -l interval
complete -c kestrel -l json
complete -c kestrel -l keep-work
complete -c kestrel -l log
complete -c kestrel -l loop
complete -c kestrel -l loudnorm
complete -c kestrel -l loudnorm-target
complete -c kestrel -l metadata
complete -c kestrel -l metric
complete -c kestrel -l no-audio
complete -c kestrel -l no-color
complete -c kestrel -l no-open
complete -c kestrel -l normalize
complete -c kestrel -l once
complete -c kestrel -l parts
complete -c kestrel -l port
complete -c kestrel -l probe
complete -c kestrel -l progress
complete -c kestrel -l quiet
complete -c kestrel -l recursive
complete -c kestrel -l reencode
complete -c kestrel -l resolution
complete -c kestrel -l resume
complete -c kestrel -l rotate
complete -c kestrel -l sample-rate
complete -c kestrel -l seconds
complete -c kestrel -l settle
complete -c kestrel -l smart
complete -c kestrel -l speed
complete -c kestrel -l start
complete -c kestrel -l strip-metadata
complete -c kestrel -l subtitle-file
complete -c kestrel -l subtitle-track
complete -c kestrel -l summary
complete -c kestrel -l target-bitrate
complete -c kestrel -l target-lufs
complete -c kestrel -l target-size
complete -c kestrel -l tonemap
complete -c kestrel -l track
complete -c kestrel -l two-pass
complete -c kestrel -l var
complete -c kestrel -l verbose
complete -c kestrel -l version
complete -c kestrel -l width
complete -c kestrel -s f -l force -d 'replace an existing output'
complete -c kestrel -s o -l output -r -d 'output file or folder'
complete -c kestrel -l outdir -r -d 'folder for generated outputs'
complete -c kestrel -n '__fish_seen_subcommand_from convert compress trim split gif thumb audio concat batch watch bench' -s p -l preset -x -a 'archive archive-h264 audio auto av1 cinema gif hdr mobile podcast preview social square thumbnail vp9 web web-4k' -d 'conversion preset'
complete -c kestrel -n '__fish_seen_subcommand_from bench' -l presets -x -a 'archive archive-h264 audio auto av1 cinema gif hdr mobile podcast preview social square thumbnail vp9 web web-4k' -d 'presets to benchmark'
complete -c kestrel -n '__fish_seen_subcommand_from convert compress trim split batch watch concat bench' -s q -l quality -x -a 'high balanced small' -d 'quality target'
complete -c kestrel -n '__fish_seen_subcommand_from batch' -s j -l workers -r -d 'parallel jobs'
complete -c kestrel -n '__fish_seen_subcommand_from completion' -a 'bash zsh fish'
complete -c kestrel -n '__fish_seen_subcommand_from config' -a 'show path init get set'
