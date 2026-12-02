"""Shell completions, generated without a framework."""

from __future__ import annotations

COMMANDS = [
    "convert", "compress", "probe", "trim", "gif", "thumb", "audio", "concat",
    "batch", "watch", "recipe", "compare", "bench", "explain", "doctor",
    "presets", "config", "studio", "completion", "version",
]
OPTIONS = [
    "--preset", "--quality", "--output", "--outdir", "--resolution", "--fps",
    "--codec", "--crf", "--audio-codec", "--audio-bitrate", "--no-audio",
    "--start", "--end", "--duration", "--target-size", "--target-bitrate",
    "--hw", "--loudnorm", "--burn-subtitles", "--tonemap", "--force",
    "--dry-run", "--json", "--quiet", "--verbose", "--explain", "--progress",
]
PRESETS = [
    "auto", "web", "web-4k", "social", "square", "mobile", "preview",
    "archive", "archive-h264", "av1", "vp9", "cinema", "hdr", "audio",
    "podcast", "gif", "thumbnail",
]


def bash() -> str:
    commands = " ".join(COMMANDS)
    options = " ".join(OPTIONS)
    presets = " ".join(PRESETS)
    return f"""# bash completion for kestrel
_kestrel() {{
    local cur prev words cword
    _init_completion || return
    local commands="{commands}"
    local options="{options}"
    local presets="{presets}"
    if [[ $cword -eq 1 ]]; then
        COMPREPLY=( $(compgen -W "$commands" -- "$cur") )
        return
    fi
    case "${{words[1]}}" in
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
}}
complete -F _kestrel kestrel
"""


def zsh() -> str:
    commands = " ".join(COMMANDS)
    presets = " ".join(PRESETS)
    return f"""#compdef kestrel
# zsh completion for kestrel
_kestrel() {{
  local -a commands presets
  commands=({commands})
  presets=({presets})
  if (( CURRENT == 2 )); then
    _describe 'command' commands
    return
  fi
  case $words[2] in
    convert|compress|trim|gif|thumb|audio|batch|watch|recipe|compare|bench)
      if [[ $words[CURRENT-1] == --preset ]]; then
        _describe 'preset' presets
      else
        _files
      fi
      ;;
  esac
}}
_kestrel "$@"
"""


def fish() -> str:
    lines = ["# fish completion for kestrel"]
    for command in COMMANDS:
        lines.append(f"complete -c kestrel -n '__fish_use_subcommand' -a {command}")
    for option in OPTIONS:
        lines.append(f"complete -c kestrel -l {option[2:]}")
    for preset in PRESETS:
        lines.append(f"complete -c kestrel -n '__fish_seen_subcommand_from convert compress trim gif thumb audio' "
                     f"-l preset -a {preset}")
    return "\n".join(lines) + "\n"


def get(shell: str) -> str:
    return {"bash": bash, "zsh": zsh, "fish": fish}[shell]()
