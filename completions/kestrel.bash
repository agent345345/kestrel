# bash completion for kestrel
_kestrel() {
    local cur prev words cword
    _init_completion || return
    local commands="convert compress probe trim gif thumb audio concat batch watch recipe compare bench explain doctor presets config studio completion version"
    local options="--preset --quality --output --outdir --resolution --fps --codec --crf --audio-codec --audio-bitrate --no-audio --start --end --duration --target-size --target-bitrate --hw --loudnorm --burn-subtitles --tonemap --force --dry-run --json --quiet --verbose --explain --progress"
    local presets="auto web web-4k social square mobile preview archive archive-h264 av1 vp9 cinema hdr audio podcast gif thumbnail"
    if [[ $cword -eq 1 ]]; then
        COMPREPLY=( $(compgen -W "$commands" -- "$cur") )
        return
    fi
    case "${words[1]}" in
        presets|doctor|version|studio|completion)
            COMPREPLY=( $(compgen -W "$options" -- "$cur") )
            ;;
        convert|compress|trim|gif|thumb|audio|batch|watch|recipe|compare|bench)
            if [[ "$prev" == "--preset" || "$prev" == "-p" ]]; then
                COMPREPLY=( $(compgen -W "$presets" -- "$cur") )
            elif [[ "$cur" == -* ]]; then
                COMPREPLY=( $(compgen -W "$options" -- "$cur") )
            else
                COMPREPLY=( $(compgen -f -- "$cur") )
            fi
            ;;
    esac
}
complete -F _kestrel kestrel
