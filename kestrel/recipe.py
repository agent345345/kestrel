"""Declarative media pipelines: repeatable recipes instead of shell history."""

from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path

from . import commands
from .commands import AudioOptions, GifOptions, ThumbOptions, TrimOptions
from .engine import Engine, KestrelError
from .util import Palette, human_bytes


def _expand(value, variables: dict[str, str]):
    if isinstance(value, str):
        def replace(match):
            key = match.group(1) or match.group(2)
            if key not in variables:
                raise KestrelError(f"unknown recipe variable {key!r}",
                                  "define it with --var key=value or in the recipe's vars")
            return variables[key]
        return re.sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)", replace, value)
    if isinstance(value, list):
        return [_expand(item, variables) for item in value]
    if isinstance(value, dict):
        return {key: _expand(item, variables) for key, item in value.items()}
    return value


def load_recipe(path: Path, cli_vars: dict[str, str]) -> tuple[dict, dict[str, str]]:
    if not path.exists():
        raise KestrelError(f"recipe not found: {path}",
                          "check the path, or see docs/recipes.md for the format")
    if not path.is_file():
        raise KestrelError(f"not a recipe file: {path}", "pass a JSON file")
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise KestrelError(f"cannot read recipe {path.name}: {exc.strerror or exc}",
                          "check permissions or choose another file") from None
    try:
        recipe = json.loads(text)
    except json.JSONDecodeError as exc:
        raise KestrelError(f"cannot parse recipe {path.name}: {exc}",
                          "recipes are JSON; see docs/recipes.md") from exc
    if not isinstance(recipe, dict) or "steps" not in recipe:
        raise KestrelError("a recipe needs a `steps` list", "see docs/recipes.md for the format")
    variables = {str(key): str(value) for key, value in (recipe.get("vars") or {}).items()}
    variables.update(cli_vars)
    work = Path(tempfile.mkdtemp(prefix="kestrel-recipe-"))
    variables.setdefault("work", str(work))
    base = path.parent
    # Make relative paths relative to the recipe, not the caller's cwd.
    for key in ("input", "output", "work"):
        if key in recipe and isinstance(recipe[key], str):
            recipe[key] = _expand(recipe[key], variables)
            if key != "work":
                recipe[key] = str((base / recipe[key]).resolve() if not Path(recipe[key]).is_absolute() else Path(recipe[key]))
    return recipe, variables


def run_recipe(engine: Engine, recipe_path: Path, cli_vars: dict[str, str], palette: Palette,
               dry_run: bool = False, keep_work: bool = False, quiet: bool = False,
               as_json: bool = False) -> int:
    recipe, variables = load_recipe(recipe_path, cli_vars)
    base = recipe_path.parent
    steps = recipe.get("steps")
    if not isinstance(steps, list) or not steps:
        raise KestrelError("the recipe has no steps", "add at least one step to `steps`")
    default_input = recipe.get("input")
    previous = Path(default_input) if default_input else None
    results = []
    try:
        for index, raw_step in enumerate(steps, 1):
            step = _expand(raw_step, variables)
            if not isinstance(step, dict):
                raise KestrelError(f"step {index} is not an object")
            op = str(step.get("op", "convert")).lower()
            if op not in {"convert", "thumb", "gif", "audio", "trim", "engine"}:
                raise KestrelError(f"step {index}: unknown op {op!r}",
                                  "use convert, thumb, gif, audio, trim or engine")
            step_input = step.get("input") or (str(previous) if previous else None)
            if not step_input:
                raise KestrelError(f"step {index} has no input",
                                  "set a recipe-level input or a per-step input")
            input_path = Path(step_input)
            if not input_path.is_absolute():
                input_path = (base / input_path).resolve()
            if not input_path.exists():
                raise KestrelError(f"step {index} input does not exist: {input_path}")
            output = step.get("output")
            if output:
                output = Path(output)
                if not output.is_absolute():
                    output = (base / output).resolve()
            if not quiet and not as_json:
                print(f"\n{palette.amber(f'[{index}/{len(steps)}]')} {palette.bold(op)}  {input_path.name}")

            if op == "convert":
                from .convert import ConvertOptions, build_plan, _execute
                opts = ConvertOptions(
                    inputs=[input_path], output=output, preset=step.get("preset", "auto"),
                    quality=step.get("quality", "balanced"),
                    codec=step.get("codec"), crf=step.get("crf"),
                    resolution=step.get("resolution"), fps=step.get("fps"),
                    audio_codec=step.get("audio_codec"), audio_bitrate=step.get("audio_bitrate"),
                    no_audio=bool(step.get("no_audio")), start=step.get("start"),
                    end=step.get("end"), duration=step.get("duration"),
                    target_size=step.get("target_size"), target_bitrate=step.get("target_bitrate"),
                    hw=step.get("hw", "none"), loudnorm=bool(step.get("loudnorm")),
                    loudnorm_target=float(step.get("loudnorm_target", -16.0)),
                    burn_subtitles=bool(step.get("burn_subtitles")),
                    subtitle_file=step.get("subtitle_file"), tonemap=bool(step.get("tonemap")),
                    rotate=step.get("rotate"), flip=step.get("flip"), speed=step.get("speed"),
                    metadata=list(step.get("metadata") or []),
                    strip_metadata=bool(step.get("strip_metadata")),
                    faststart=step.get("faststart"), two_pass=bool(step.get("two_pass")),
                    force=True, dry_run=dry_run, quiet=True, progress="none",
                )
                from .presets import get
                try:
                    preset = get(opts.preset)
                except KeyError as exc:
                    raise KestrelError(exc.args[0], "run `kestrel presets` to list recipes") from None
                if preset.name == "auto":
                    from .convert import resolve_auto
                    preset = resolve_auto(engine, input_path, opts)
                    opts.preset = preset.name
                plan = build_plan(engine, input_path, preset, opts)
                if dry_run:
                    from .util import shell_join
                    if not as_json and not quiet:
                        for command in plan.commands:
                            print(shell_join(engine.build_command(command)))
                    result = {"step": index, "op": op, "dry_run": True,
                              "output": str(plan.output), "commands": [engine.build_command(c) for c in plan.commands]}
                else:
                    result = _execute(engine, plan, opts, palette, silent=True)
                    result.update({"step": index, "op": op})
                previous = plan.output
            elif op == "thumb":
                if not output:
                    output = input_path.with_name(f"{input_path.stem}-thumb.jpg")
                opts = ThumbOptions(input=input_path, output=output, at=step.get("at"),
                                    grid=step.get("grid"), every=step.get("every"),
                                    width=int(step.get("width", 480)), smart=bool(step.get("smart")),
                                    force=True, dry_run=dry_run, json=False, quiet=True)
                commands.thumb(engine, opts, palette)
                result = {"step": index, "op": op, "output": str(output), "dry_run": dry_run}
                previous = output
            elif op == "gif":
                if not output:
                    output = input_path.with_suffix(".gif")
                opts = GifOptions(input=input_path, output=output, start=step.get("start"),
                                  end=step.get("end"), duration=step.get("duration"),
                                  fps=float(step.get("fps", 12)), width=int(step.get("width", 720)),
                                  colors=int(step.get("colors", 256)), loop=int(step.get("loop", 0)),
                                  force=True, dry_run=dry_run, json=False, quiet=True)
                commands.gif(engine, opts, palette)
                result = {"step": index, "op": op, "output": str(output), "dry_run": dry_run}
                previous = output
            elif op == "audio":
                if not output:
                    output = input_path.with_suffix(".m4a")
                opts = AudioOptions(inputs=[input_path], output=output,
                                    codec=step.get("codec"), bitrate=step.get("bitrate"),
                                    normalize=bool(step.get("normalize")),
                                    target_lufs=float(step.get("target_lufs", -16.0)),
                                    channels=step.get("channels"), sample_rate=step.get("sample_rate"),
                                    start=step.get("start"), end=step.get("end"),
                                    duration=step.get("duration"), force=True, dry_run=dry_run,
                                    json=False, quiet=True, progress="none")
                commands.audio(engine, opts, palette)
                result = {"step": index, "op": op, "output": str(output), "dry_run": dry_run}
                previous = output
            elif op == "trim":
                if not output:
                    output = input_path.with_name(f"{input_path.stem}-trim{input_path.suffix}")
                opts = TrimOptions(inputs=[input_path], output=output, start=step.get("start"),
                                   end=step.get("end"), duration=step.get("duration"),
                                   copy=bool(step.get("copy", True)), preset=step.get("preset", "auto"),
                                   force=True, dry_run=dry_run, json=False,
                                   quiet=True, progress="none")
                commands.trim(engine, opts, palette)
                result = {"step": index, "op": op, "output": str(output), "dry_run": dry_run}
                previous = output
            elif op == "engine":
                raw = step.get("args")
                if not isinstance(raw, list):
                    raise KestrelError(f"step {index}: engine steps need an `args` list")
                if not output:
                    raise KestrelError(f"step {index}: engine steps need an `output`")
                from .commands import _atomic_run
                from .probe import summarize
                info = summarize(engine, input_path)
                duration = info.get("duration") or 0
                expanded = [str(item).replace("{input}", str(input_path)).replace("{output}", str(output))
                            for item in raw]
                if dry_run:
                    if not as_json and not quiet:
                        print(" ".join(expanded))
                else:
                    _atomic_run(engine, [*expanded, str(output)], output, int(duration * 1e6),
                                palette, True, "none")
                result = {"step": index, "op": op, "output": str(output), "dry_run": dry_run}
                previous = output
            else:
                raise KestrelError(f"step {index}: unknown op {op!r}",
                                  "use convert, thumb, gif, audio, trim or engine")
            results.append(result)
            if not quiet and not as_json and not dry_run:
                size = Path(result.get("output", "")).stat().st_size if Path(result.get("output", "")).exists() else None
                if size:
                    print(f"  {palette.green('✓')} {Path(result['output']).name}  {human_bytes(size)}")
    finally:
        if not keep_work:
            work = Path(variables.get("work", ""))
            if work.exists() and str(work).startswith(tempfile.gettempdir()):
                import shutil
                shutil.rmtree(work, ignore_errors=True)
    if as_json:
        print(json.dumps({"recipe": str(recipe_path), "name": recipe.get("name"),
                          "steps": results}, indent=2, ensure_ascii=False))
    elif not quiet:
        print(f"\n  {palette.amber('Kestrel')} {palette.dim('·')} recipe complete · {len(results)} step(s)")
    return 0
