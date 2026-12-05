# bash completion for kestrel
_kestrel() {
    local cur prev words cword
    _init_completion || return
    local commands="convert compress probe trim split gif thumb audio concat batch watch recipe compare bench explain doctor presets config studio completion engine version"
    local options="--at --audio-bitrate --audio-codec --bitrate --burn-subtitles --channels --codec --colors --crf --dir --dry-run --duration --end --engine --every --explain --faststart --no-faststart --flip --fps --force --grid --host --hw --interval --json --keep-work --log --loop --loudnorm --loudnorm-target --metadata --metric --no-audio --no-color --no-open --normalize --once --outdir --output --parts --port --preset --presets --probe --progress --quality --quiet --recursive --reencode --resolution --resume --rotate --sample-rate --seconds --settle --smart --speed --start --strip-metadata --subtitle-file --subtitle-track --summary --target-bitrate --target-lufs --target-size --tonemap --track --two-pass --var --verbose --version --width --workers"
    local presets="archive archive-h264 audio auto av1 cinema gif hdr mobile podcast preview social square thumbnail vp9 web web-4k"
    local qualities="high balanced small"
    local actions="show path init get set"
    local keys="host output output_dir port preset progress quality studio_dir studio_host studio_port workers"
    local shells="bash zsh fish"
    COMPREPLY=()
    if [[ $cword -eq 1 ]]; then
        COMPREPLY=( $(compgen -W "$commands" -- "$cur") )
        return
    fi
    case "$prev" in
        --preset|-p)
            COMPREPLY=( $(compgen -W "$presets" -- "$cur") )
            return
            ;;
        --quality|-q)
            COMPREPLY=( $(compgen -W "$qualities" -- "$cur") )
            return
            ;;
        --dir|--outdir)
            COMPREPLY=( $(compgen -d -- "$cur") )
            return
            ;;
        --output|-o|--engine|--probe|--subtitle-file|--log)
            COMPREPLY=( $(compgen -f -- "$cur") )
            return
            ;;
    esac
    case "${words[1]}" in
        completion)
            if [[ "$cur" == -* ]]; then
                COMPREPLY=( $(compgen -W "$options" -- "$cur") )
            else
                COMPREPLY=( $(compgen -W "$shells" -- "$cur") )
            fi
            ;;
        presets)
            if [[ "$cur" == -* ]]; then
                COMPREPLY=( $(compgen -W "$options" -- "$cur") )
            else
                COMPREPLY=( $(compgen -W "$presets" -- "$cur") )
            fi
            ;;
        config)
            if [[ "$cur" == -* ]]; then
                COMPREPLY=( $(compgen -W "$options" -- "$cur") )
            elif [[ $cword -eq 2 ]]; then
                COMPREPLY=( $(compgen -W "$actions" -- "$cur") )
            elif [[ "${words[2]}" == get || "${words[2]}" == set ]] && [[ $cword -eq 3 ]]; then
                COMPREPLY=( $(compgen -W "$keys" -- "$cur") )
            fi
            ;;
        doctor|version|studio)
            if [[ "$cur" == -* ]]; then
                COMPREPLY=( $(compgen -W "$options" -- "$cur") )
            fi
            ;;
        watch)
            if [[ "$cur" == -* ]]; then
                COMPREPLY=( $(compgen -W "$options" -- "$cur") )
            else
                COMPREPLY=( $(compgen -d -- "$cur") )
            fi
            ;;
        *)
            if [[ "$cur" == -* ]]; then
                COMPREPLY=( $(compgen -W "$options" -- "$cur") )
            else
                COMPREPLY=( $(compgen -f -- "$cur") )
            fi
            ;;
    esac
}
complete -F _kestrel kestrel
