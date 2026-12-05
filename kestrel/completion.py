"""Shell completions, generated without a framework."""

from __future__ import annotations

from . import config as config_mod
from . import presets as preset_mod

COMMANDS = [
    "convert", "compress", "probe", "trim", "split", "gif", "thumb", "audio",
    "concat", "batch", "watch", "recipe", "compare", "bench", "explain",
    "doctor", "presets", "config", "studio", "completion", "engine", "version",
]
# Keep this list in step with the CLI.  CompletionTests compares it against
# every --option argparse accepts, so a new flag cannot silently go missing.
OPTIONS = [
    "--at", "--audio-bitrate", "--audio-codec", "--bitrate",
    "--burn-subtitles", "--channels", "--codec", "--colors", "--crf", "--dir",
    "--dry-run", "--duration", "--end", "--engine", "--every", "--explain",
    "--faststart", "--no-faststart", "--flip", "--fps", "--force", "--grid",
    "--host", "--hw", "--interval", "--json", "--keep-work", "--log", "--loop",
    "--loudnorm", "--loudnorm-target", "--metadata", "--metric", "--no-audio",
    "--no-color", "--no-open", "--normalize", "--once", "--outdir", "--output",
    "--parts", "--port", "--preset", "--presets", "--probe", "--progress",
    "--quality",
    "--quiet", "--recursive", "--reencode", "--resolution", "--resume",
    "--rotate", "--sample-rate", "--seconds", "--settle", "--smart", "--speed",
    "--start", "--strip-metadata", "--subtitle-file", "--subtitle-track",
    "--summary",
    "--target-bitrate", "--target-lufs", "--target-size", "--tonemap",
    "--track", "--two-pass", "--var", "--verbose", "--version", "--width",
    "--workers",
]
PRESETS = preset_mod.names()
QUALITIES = list(preset_mod.QUALITY_CHOICES)
CONFIG_ACTIONS = ["show", "path", "init", "get", "set"]
CONFIG_KEYS = sorted(set(config_mod.DEFAULTS) | set(config_mod.ALIASES))
SHELLS = ["bash", "zsh", "fish"]


def _words(values) -> str:
    return " ".join(values)


def bash() -> str:
    commands = _words(COMMANDS)
    options = _words(OPTIONS)
    presets = _words(PRESETS)
    qualities = _words(QUALITIES)
    actions = _words(CONFIG_ACTIONS)
    keys = _words(CONFIG_KEYS)
    shells = _words(SHELLS)
    return f"""# bash completion for kestrel
_kestrel() {{
    local cur prev words cword
    _init_completion || return
    local commands="{commands}"
    local options="{options}"
    local presets="{presets}"
    local qualities="{qualities}"
    local actions="{actions}"
    local keys="{keys}"
    local shells="{shells}"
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
    case "${{words[1]}}" in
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
            elif [[ "${{words[2]}}" == get || "${{words[2]}}" == set ]] && [[ $cword -eq 3 ]]; then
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
}}
complete -F _kestrel kestrel
"""


def zsh() -> str:
    commands = _words(COMMANDS)
    options = _words(OPTIONS)
    presets = _words(PRESETS)
    qualities = _words(QUALITIES)
    actions = _words(CONFIG_ACTIONS)
    keys = _words(CONFIG_KEYS)
    shells = _words(SHELLS)
    return f"""#compdef kestrel
# zsh completion for kestrel
_kestrel() {{
  local -a commands options presets qualities actions keys shells
  commands=({commands})
  options=({options})
  presets=({presets})
  qualities=({qualities})
  actions=({actions})
  keys=({keys})
  shells=({shells})
  if (( CURRENT == 2 )); then
    _describe 'command' commands
    return
  fi
  case $words[2] in
    completion)
      if [[ $words[CURRENT] == -* ]]; then
        compadd -- $options
      else
        compadd -- $shells
      fi
      ;;
    presets)
      if [[ $words[CURRENT] == -* ]]; then
        compadd -- $options
      else
        _describe 'preset' presets
      fi
      ;;
    config)
      if [[ $words[CURRENT] == -* ]]; then
        compadd -- $options
      elif (( CURRENT == 3 )); then
        _describe 'action' actions
      elif [[ $words[3] == get || $words[3] == set ]] && (( CURRENT == 4 )); then
        _describe 'key' keys
      fi
      ;;
    doctor|version|studio)
      [[ $words[CURRENT] == -* ]] && compadd -- $options
      ;;
    *)
      case $words[CURRENT-1] in
        --preset|-p) _describe 'preset' presets ;;
        --quality|-q) _describe 'quality' qualities ;;
        --dir|--outdir) _files -/ ;;
        --output|-o|--engine|--probe|--subtitle-file|--log) _files ;;
        *)
          if [[ $words[CURRENT] == -* ]]; then
            compadd -- $options
          else
            _files
          fi
          ;;
      esac
      ;;
  esac
}}
_kestrel "$@"
"""


def fish() -> str:
    lines = ["# fish completion for kestrel"]
    for command in COMMANDS:
        lines.append(f"complete -c kestrel -f -n '__fish_use_subcommand' -a {command}")
    rich = {"--force", "--output", "--outdir", "--preset", "--presets",
            "--quality", "--workers"}
    for option in OPTIONS:
        if option not in rich:
            lines.append(f"complete -c kestrel -l {option[2:]}")
    lines.extend([
        "complete -c kestrel -s f -l force -d 'replace an existing output'",
        "complete -c kestrel -s o -l output -r -d 'output file or folder'",
        "complete -c kestrel -l outdir -r -d 'folder for generated outputs'",
        f"complete -c kestrel -n '__fish_seen_subcommand_from convert compress trim split gif thumb audio concat batch watch bench' -s p -l preset -x -a '{_words(PRESETS)}' -d 'conversion preset'",
        f"complete -c kestrel -n '__fish_seen_subcommand_from bench' -l presets -x -a '{_words(PRESETS)}' -d 'presets to benchmark'",
        f"complete -c kestrel -n '__fish_seen_subcommand_from convert compress trim split batch watch concat bench' -s q -l quality -x -a '{_words(QUALITIES)}' -d 'quality target'",
        "complete -c kestrel -n '__fish_seen_subcommand_from batch' -s j -l workers -r -d 'parallel jobs'",
        f"complete -c kestrel -n '__fish_seen_subcommand_from completion' -a '{_words(SHELLS)}'",
        f"complete -c kestrel -n '__fish_seen_subcommand_from config' -a '{_words(CONFIG_ACTIONS)}'",
    ])
    return "\n".join(lines) + "\n"


def get(shell: str) -> str:
    return {"bash": bash, "zsh": zsh, "fish": fish}[shell]()
