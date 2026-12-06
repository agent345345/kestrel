"""Declarative media pipelines: repeatable recipes instead of shell history."""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import tempfile
from pathlib import Path

from . import commands
from .commands import AudioOptions, GifOptions, ThumbOptions, TrimOptions
from .engine import Engine, KestrelError
from .probe import summarize
from .util import Palette, expand_user, human_bytes, safe_resolve


VARIABLE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")

COMMON_STEP_FIELDS = {"op", "input", "output"}
RECIPE_FIELDS = {"name", "input", "output", "vars", "steps"}
STEP_FIELDS: dict[str, set[str]] = {
    "convert": {
        "preset", "quality", "codec", "crf", "resolution", "fps", "audio_codec",
        "audio_bitrate", "no_audio", "start", "end", "duration", "target_size",
        "target_bitrate", "hw", "loudnorm", "loudnorm_target", "burn_subtitles",
        "subtitle_file", "subtitle_track", "tonemap", "rotate", "flip", "speed",
        "metadata",
        "strip_metadata", "faststart", "two_pass",
    },
    "trim": {"start", "end", "duration", "copy", "preset", "quality",
             "tonemap"},
    "audio": {"codec", "bitrate", "target_size", "target_bitrate", "normalize",
              "target_lufs", "track", "channels", "sample_rate", "start", "end",
              "duration"},
    "gif": {"start", "end", "duration", "fps", "width", "colors", "loop",
            "tonemap"},
    "thumb": {"at", "grid", "every", "width", "smart", "tonemap"},
    "engine": {"args"},
}


def validate_variable_name(name: str, where: str = "variable") -> None:
    if not VARIABLE_NAME.fullmatch(name):
        raise KestrelError(
            f"{where} {name!r} is not a valid variable name",
            "start with a letter or underscore and use only letters, digits and underscores")


MAX_RECIPE_DEPTH = 64


def _refuse_deep_nesting(value) -> None:
    """Refuse absurdly nested JSON before recursive validation can overflow.

    JSON is untrusted input. A document nested thousands of levels deep makes
    the recursive NUL and variable walks hit Python's recursion limit, which
    used to escape as a raw ``RecursionError`` traceback. Ordinary recipes are
    only a handful of levels deep, so a hard limit keeps the walk safe and
    gives the author a useful message.
    """
    stack: list[tuple[object, int]] = [(value, 0)]
    while stack:
        item, depth = stack.pop()
        if depth > MAX_RECIPE_DEPTH:
            raise KestrelError(
                "recipe is nested too deeply",
                "keep steps, variables and metadata as ordinary JSON objects and lists")
        if isinstance(item, dict):
            stack.extend((child, depth + 1) for child in item.values())
        elif isinstance(item, list):
            stack.extend((child, depth + 1) for child in item)


def _reject_nul(value) -> None:
    """Refuse NUL characters before a path or engine argument can reach execve."""
    if isinstance(value, str):
        if "\x00" in value:
            raise KestrelError(
                "recipe contains a NUL character",
                "remove \\u0000 escapes from paths, variables and step arguments")
    elif isinstance(value, list):
        for item in value:
            _reject_nul(item)
    elif isinstance(value, dict):
        for key, item in value.items():
            _reject_nul(key)
            _reject_nul(item)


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


def _step_string(step: dict, index: int, key: str) -> str | None:
    value = step.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise KestrelError(f"step {index}: `{key}` must be a string",
                          "quote the value as a JSON string")
    if not value.strip():
        raise KestrelError(
            f"step {index}: `{key}` must not be empty",
            "omit the field to use its default, or give it a value")
    return value


def _step_text(step: dict, index: int, key: str,
               allow_blank: bool = False) -> str | None:
    """A CLI-style text value, accepting a JSON number as its printed form.

    Fields such as times, sizes and bitrates are strings on the command line
    (``2.5``, ``25M``, ``128k``), but writing ``"duration": 2.5`` in JSON is
    natural. Normalising it to ``"2.5"`` keeps the recipe and CLI paths
    identical. Lists, objects and booleans are refused: they cannot become a
    meaningful media setting and used to reach the engine as a Python object.

    ``allow_blank`` leaves an empty string to the command that owns the field,
    so it can explain that a time needs a value or a bitrate needs ``128k``
    rather than repeating a generic recipe error.
    """
    value = step.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise KestrelError(f"step {index}: `{key}` must be a string or number",
                          "quote the value as a JSON string")
    if isinstance(value, float):
        if not math.isfinite(value):
            raise KestrelError(f"step {index}: `{key}` is not a finite number",
                              "use an ordinary media setting")
        # `str` keeps every significant digit; a fixed 6-digit format would
        # silently move a long timestamp by up to a tenth of a second.
        text = str(int(value)) if value.is_integer() else str(value)
    else:
        text = str(value)
    if not text.strip() and not allow_blank:
        raise KestrelError(
            f"step {index}: `{key}` must not be empty",
            "omit the field to use its default, or give it a value")
    return text


def _step_number(step: dict, index: int, key: str, default=None, whole: bool = False):
    value = step.get(key)
    if value is None:
        # An explicit JSON null means "use the default", just like an absent
        # field; passing None into the command would compare a number with
        # None and crash.
        return default
    kind = "a whole number" if whole else "a number"
    example = "3" if whole else "24"
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise KestrelError(f"step {index}: `{key}` must be {kind}",
                          f"use a JSON number such as {example}")
    try:
        number = float(value)
        if not math.isfinite(number):
            raise ValueError
        if whole:
            if number != int(number):
                raise KestrelError(
                    f"step {index}: `{key}` must be a whole number",
                    "use a value such as 3, not a fraction")
            return int(number)
        return number
    except OverflowError:
        raise KestrelError(
            f"step {index}: `{key}` is too large for a media setting",
            f"choose a smaller value such as {example}") from None
    except (TypeError, ValueError):
        raise KestrelError(f"step {index}: `{key}` must be {kind}",
                          f"use a JSON number such as {example}") from None


def _step_bool(step: dict, index: int, key: str, default: bool = False) -> bool:
    value = step.get(key, default)
    if value is None:
        # An explicit JSON null means "use the default", matching numeric and
        # string fields; passing None into the command would compare a bool
        # with None and fail as if the author had written a real value.
        return default
    if not isinstance(value, bool):
        raise KestrelError(f"step {index}: `{key}` must be true or false",
                          "use true or false without quotes")
    return value


def _step_string_list(step: dict, index: int, key: str) -> list[str]:
    value = step.get(key)
    if value is None:
        return []
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise KestrelError(f"step {index}: `{key}` must be a list of strings",
                          'use a JSON list such as ["key=value"]')
    return value


def load_recipe(path: Path, cli_vars: dict[str, str]) -> tuple[dict, dict[str, str]]:
    if not path.exists():
        raise KestrelError(f"recipe not found: {path}",
                          "check the path, or see docs/recipes.md for the format")
    if not path.is_file():
        raise KestrelError(f"not a recipe file: {path}", "pass a JSON file")
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise KestrelError(f"cannot read recipe {path.name}: {exc.strerror or exc}",
                          "check permissions or choose another file") from None
    except UnicodeDecodeError:
        raise KestrelError(f"recipe {path.name} is not UTF-8 text",
                          "save it as UTF-8 JSON; see docs/recipes.md") from None
    try:
        recipe = json.loads(text)
    except json.JSONDecodeError as exc:
        raise KestrelError(f"cannot parse recipe {path.name}: {exc}",
                          "recipes are JSON; see docs/recipes.md") from exc
    except RecursionError:
        raise KestrelError(
            "recipe is nested too deeply",
            "keep steps, variables and metadata as ordinary JSON objects and lists") from None
    except ValueError as exc:
        raise KestrelError(
            f"recipe {path.name} contains a number that is too large",
            "use an ordinary media setting; absurdly long integers are not valid settings") from exc
    if not isinstance(recipe, dict) or "steps" not in recipe:
        raise KestrelError("a recipe needs a `steps` list", "see docs/recipes.md for the format")
    _refuse_deep_nesting(recipe)
    _reject_nul(recipe)
    _reject_nul(cli_vars)
    name = recipe.get("name")
    if name is not None and (not isinstance(name, str) or not name.strip()):
        raise KestrelError(
            "recipe `name` must be a non-empty string",
            'use a human label such as "episode-delivery", or remove it')
    raw_vars = recipe.get("vars")
    if raw_vars is None:
        raw_vars = {}
    if not isinstance(raw_vars, dict):
        raise KestrelError("recipe vars must be an object",
                          'use {"name": "value"} pairs')
    for key, value in raw_vars.items():
        validate_variable_name(str(key), "recipe variable")
        # Variables are substituted into file names and engine arguments as
        # text. A nested object would otherwise become Python's repr (for
        # example "{'a': 1}") and silently reach a path. Non-finite JSON
        # numbers (NaN/Infinity) are accepted by Python's decoder but are not
        # useful settings, so refuse them too.
        if isinstance(value, bool):
            continue
        if isinstance(value, (int, float)):
            if isinstance(value, float) and not math.isfinite(value):
                raise KestrelError(
                    f"recipe variable {key!r} must be a finite number",
                    "use ordinary text or a finite number")
            continue
        if not isinstance(value, str):
            raise KestrelError(
                f"recipe variable {key!r} must be text, a number or true/false",
                "quote the value, or pass a scalar; nested objects and lists "
                "cannot be substituted into paths or arguments")
    if "work" in raw_vars or "work" in cli_vars:
        raise KestrelError(
            "`work` is reserved for Kestrel's temporary folder",
            "use another variable name, or pass --keep-work to keep intermediates")
    if "work" in recipe:
        raise KestrelError(
            "`work` is reserved for Kestrel's temporary folder",
            "remove the top-level work field; write intermediates to $work")
    unknown = sorted(set(recipe) - RECIPE_FIELDS)
    if unknown:
        raise KestrelError(
            f"unknown recipe field {unknown[0]!r}",
            f"allowed fields: {', '.join(sorted(RECIPE_FIELDS))}")
    variables = {str(key): str(value) for key, value in raw_vars.items()}
    variables.update(cli_vars)
    work = Path(tempfile.mkdtemp(prefix="kestrel-recipe-"))
    variables.setdefault("work", str(work))
    base = path.parent
    try:
        # Make relative paths relative to the recipe, not the caller's cwd.
        for key in ("input", "output"):
            if key in recipe and recipe[key] is not None and not isinstance(recipe[key], str):
                raise KestrelError(f"recipe `{key}` must be a path string",
                                  "quote the path as a JSON string")
            if key in recipe and isinstance(recipe[key], str):
                if not recipe[key].strip():
                    raise KestrelError(
                        f"recipe `{key}` must not be empty",
                        "give a file path, or remove the field to use the default")
                recipe[key] = _expand(recipe[key], variables)
                recipe[key] = str(safe_resolve(base / recipe[key]) if not Path(recipe[key]).is_absolute() else Path(recipe[key]))
    except BaseException:
        # A recipe that fails before run_recipe owns the work folder must not
        # leave that folder behind.
        shutil.rmtree(work, ignore_errors=True)
        raise
    return recipe, variables


def run_recipe(engine: Engine, recipe_path: Path, cli_vars: dict[str, str], palette: Palette,
               dry_run: bool = False, keep_work: bool = False, quiet: bool = False,
               as_json: bool = False) -> int:
    recipe, variables = load_recipe(recipe_path, cli_vars)
    base = recipe_path.parent
    work = Path(variables.get("work", ""))
    results = []
    try:
        steps = recipe.get("steps")
        if not isinstance(steps, list):
            raise KestrelError("`steps` must be a list", "see docs/recipes.md for the format")
        if not steps:
            raise KestrelError("the recipe has no steps", "add at least one step to `steps`")
        default_input = recipe.get("input")
        default_output = recipe.get("output")
        previous = Path(default_input) if default_input else None
        planned: set[Path] = set()
        planned_keys: set[str] = set()
        last_info: dict | None = None

        # Files that exist before the run are sources. A later step must not
        # write over one of them just because it is not that step's own input.
        protected: set[Path] = set()

        def protect(value) -> None:
            if not isinstance(value, str) or not value.strip():
                return
            candidate = Path(value)
            if not candidate.is_absolute():
                candidate = safe_resolve(base / candidate)
            if candidate.exists():
                protected.add(safe_resolve(candidate))

        protect(default_input)
        # The recipe file itself is an input too: an engine escape hatch must
        # not be able to replace it with media or overwrite it by accident.
        protected.add(safe_resolve(recipe_path))
        for raw_step in steps:
            try:
                preview_step = _expand(raw_step, variables)
            except KestrelError:
                continue  # the main loop reports the malformed step
            if isinstance(preview_step, dict):
                protect(preview_step.get("input"))
                protect(preview_step.get("subtitle_file"))

        def guard_output(candidate: Path | None, index: int) -> None:
            if candidate is None:
                return
            resolved = safe_resolve(candidate)
            if candidate.is_dir():
                raise KestrelError(
                    f"step {index}: output {candidate} is a folder",
                    "give a file path, or remove the folder")
            if resolved in protected:
                raise KestrelError(
                    f"step {index}: output {candidate} would overwrite a recipe source",
                    "choose another output path, or put intermediates in $work; "
                    "a recipe never replaces the files it reads")
            key = os.path.normcase(str(resolved))
            if key in planned_keys:
                raise KestrelError(
                    f"step {index}: output {candidate} was already written by an earlier step",
                    "give every step a distinct output, or put intermediates in $work")
            planned_keys.add(key)

        for index, raw_step in enumerate(steps, 1):
            step = _expand(raw_step, variables)
            if not isinstance(step, dict):
                raise KestrelError(f"step {index} is not an object",
                                  'use a JSON object with an op, such as {"op": "convert"}')
            if step.get("input") is not None and not isinstance(step.get("input"), str):
                raise KestrelError(f"step {index}: `input` must be a path string",
                                  "quote the path as a JSON string")
            if step.get("output") is not None and not isinstance(step.get("output"), str):
                raise KestrelError(f"step {index}: `output` must be a path string",
                                  "quote the path as a JSON string")
            for key, hint in (
                ("input", "give a file path, or omit it to reuse the previous output"),
                ("output", "give a file path, or omit it for a generated name"),
            ):
                value = step.get(key)
                if isinstance(value, str) and not value.strip():
                    raise KestrelError(f"step {index}: `{key}` must not be empty", hint)
            op = str(step.get("op", "convert")).lower()
            if op not in {"convert", "thumb", "gif", "audio", "trim", "engine"}:
                raise KestrelError(f"step {index}: unknown op {op!r}",
                                  "use convert, thumb, gif, audio, trim or engine")
            unknown = sorted(set(step) - COMMON_STEP_FIELDS - STEP_FIELDS[op])
            if unknown:
                raise KestrelError(
                    f"step {index}: unknown {op} field {unknown[0]!r}",
                    "allowed fields: "
                    f"{', '.join(sorted(COMMON_STEP_FIELDS | STEP_FIELDS[op]))}")
            step_input = step.get("input") or (str(previous) if previous else None)
            if not step_input:
                raise KestrelError(f"step {index} has no input",
                                  "set a recipe-level input or a per-step input")
            input_path = Path(step_input)
            if not input_path.is_absolute():
                input_path = safe_resolve(base / input_path)
            if input_path.exists():
                step_info = summarize(engine, input_path)
            elif dry_run and input_path in planned and last_info is not None:
                # The previous step will create this path; plan with its
                # source's probe report instead of demanding the file now.
                step_info = last_info
            else:
                raise KestrelError(
                    f"step {index} input does not exist: {input_path}",
                    "check the path relative to the recipe, or use a previous "
                    "step's output")
            last_info = step_info
            output = step.get("output")
            if output is None and index == len(steps) and default_output:
                # A recipe-level output is the default destination for the
                # final step. An explicit per-step output always wins.
                output = Path(default_output)
            if output:
                output = Path(output)
                if not output.is_absolute():
                    output = safe_resolve(base / output)
            if not quiet and not as_json:
                print(f"\n{palette.amber(f'[{index}/{len(steps)}]')} {palette.bold(op)}  {input_path.name}")
            step_quiet = not dry_run or as_json

            if op == "convert":
                from .convert import ConvertOptions, build_plan, _execute
                subtitle_file = _step_string(step, index, "subtitle_file")
                if subtitle_file:
                    subtitle_path = expand_user(subtitle_file)
                    if not subtitle_path.is_absolute():
                        subtitle_path = safe_resolve(base / subtitle_path)
                    subtitle_file = str(subtitle_path)
                opts = ConvertOptions(
                    inputs=[input_path], output=output,
                    preset=_step_string(step, index, "preset") or "auto",
                    quality=_step_string(step, index, "quality") or "balanced",
                    codec=_step_text(step, index, "codec"),
                    crf=_step_number(step, index, "crf", whole=True),
                    resolution=_step_text(step, index, "resolution", allow_blank=True),
                    fps=_step_number(step, index, "fps"),
                    audio_codec=_step_text(step, index, "audio_codec"),
                    audio_bitrate=_step_text(step, index, "audio_bitrate"),
                    no_audio=_step_bool(step, index, "no_audio"),
                    start=_step_text(step, index, "start", allow_blank=True),
                    output_is_exact=True,
                    end=_step_text(step, index, "end", allow_blank=True),
                    duration=_step_text(step, index, "duration", allow_blank=True),
                    target_size=_step_text(step, index, "target_size"),
                    target_bitrate=_step_text(step, index, "target_bitrate"),
                    hw=_step_string(step, index, "hw") or "none",
                    loudnorm=_step_bool(step, index, "loudnorm"),
                    loudnorm_target=_step_number(step, index, "loudnorm_target", -16.0),
                    burn_subtitles=_step_bool(step, index, "burn_subtitles"),
                    subtitle_file=subtitle_file,
                    subtitle_track=_step_number(step, index, "subtitle_track",
                                                whole=True),
                    tonemap=_step_bool(step, index, "tonemap"),
                    rotate=_step_number(step, index, "rotate", whole=True),
                    flip=_step_string(step, index, "flip"),
                    speed=_step_number(step, index, "speed"),
                    metadata=_step_string_list(step, index, "metadata"),
                    strip_metadata=_step_bool(step, index, "strip_metadata"),
                    faststart=step.get("faststart"), two_pass=_step_bool(step, index, "two_pass"),
                    force=True, dry_run=dry_run, quiet=True, progress="none",
                )
                if opts.faststart is not None and not isinstance(opts.faststart, bool):
                    raise KestrelError(f"step {index}: `faststart` must be true or false",
                                      "use true or false without quotes")
                from .presets import get
                try:
                    preset = get(opts.preset)
                except KeyError as exc:
                    raise KestrelError(exc.args[0], "run `kestrel presets` to list recipes") from None
                if preset.name == "auto":
                    from .convert import resolve_auto
                    preset = resolve_auto(engine, input_path, opts, probe_info=step_info)
                    opts.preset = preset.name
                plan = build_plan(engine, input_path, preset, opts, probe_info=step_info)
                guard_output(plan.output, index)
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
                if plan.warnings:
                    result["warnings"] = list(plan.warnings)
                    if not quiet and not as_json:
                        for message in plan.warnings:
                            print(f"  {palette.amber('warning:')} {message}")
                previous = plan.output
            elif op == "thumb":
                if not output:
                    output = input_path.with_name(f"{input_path.stem}-thumb.jpg")
                guard_output(output, index)
                opts = ThumbOptions(input=input_path, output=output,
                                    at=_step_text(step, index, "at", allow_blank=True),
                                    grid=_step_text(step, index, "grid"),
                                    every=_step_text(step, index, "every", allow_blank=True),
                                    width=_step_number(step, index, "width", 480, whole=True),
                                    smart=_step_bool(step, index, "smart"),
                                    tonemap=_step_bool(step, index, "tonemap"),
                                    force=True, dry_run=dry_run, json=False, quiet=step_quiet)
                commands.thumb(engine, opts, palette, probe_info=step_info)
                result = {"step": index, "op": op, "output": str(output), "dry_run": dry_run}
                previous = output
            elif op == "gif":
                if not output:
                    output = input_path.with_suffix(".gif")
                guard_output(output, index)
                opts = GifOptions(input=input_path, output=output,
                                  start=_step_text(step, index, "start", allow_blank=True),
                                  end=_step_text(step, index, "end", allow_blank=True),
                                  duration=_step_text(step, index, "duration", allow_blank=True),
                                  fps=_step_number(step, index, "fps", 12),
                                  width=_step_number(step, index, "width", 720, whole=True),
                                  colors=_step_number(step, index, "colors", 256, whole=True),
                                  loop=_step_number(step, index, "loop", 0, whole=True),
                                  tonemap=_step_bool(step, index, "tonemap"),
                                  force=True, dry_run=dry_run, json=False, quiet=step_quiet)
                commands.gif(engine, opts, palette, probe_info=step_info)
                result = {"step": index, "op": op, "output": str(output), "dry_run": dry_run}
                previous = output
            elif op == "audio":
                if not output:
                    output = input_path.with_suffix(".m4a")
                guard_output(output, index)
                step_warnings: list[str] = []
                opts = AudioOptions(inputs=[input_path], output=output,
                                    codec=_step_text(step, index, "codec"),
                                    bitrate=_step_text(step, index, "bitrate"),
                                    target_size=_step_text(step, index, "target_size"),
                                    target_bitrate=_step_text(step, index, "target_bitrate"),
                                    normalize=_step_bool(step, index, "normalize"),
                                    target_lufs=_step_number(step, index, "target_lufs", -16.0),
                                    track=_step_number(step, index, "track", whole=True),
                                    channels=_step_number(step, index, "channels", whole=True),
                                    sample_rate=_step_number(step, index, "sample_rate", whole=True),
                                    start=_step_text(step, index, "start", allow_blank=True),
                                    end=_step_text(step, index, "end", allow_blank=True),
                                    duration=_step_text(step, index, "duration", allow_blank=True),
                                    force=True, dry_run=dry_run,
                                    json=False, quiet=step_quiet, progress="none")
                commands.audio(engine, opts, palette, probe_info=step_info,
                               warnings_out=step_warnings)
                result = {"step": index, "op": op, "output": str(output), "dry_run": dry_run}
                if step_warnings:
                    result["warnings"] = step_warnings
                    if not quiet and not as_json:
                        for message in step_warnings:
                            print(f"  {palette.amber('warning:')} {message}")
                previous = output
            elif op == "trim":
                if not output:
                    output = input_path.with_name(f"{input_path.stem}-trim{input_path.suffix}")
                guard_output(output, index)
                step_warnings: list[str] = []
                opts = TrimOptions(inputs=[input_path], output=output,
                                   start=_step_text(step, index, "start", allow_blank=True),
                                   end=_step_text(step, index, "end", allow_blank=True),
                                   duration=_step_text(step, index, "duration", allow_blank=True),
                                   copy=_step_bool(step, index, "copy", True),
                                   preset=_step_string(step, index, "preset") or "auto",
                                   quality=_step_string(step, index, "quality") or "balanced",
                                   tonemap=_step_bool(step, index, "tonemap"),
                                   force=True, dry_run=dry_run, json=False,
                                   quiet=step_quiet, progress="none")
                commands.trim(engine, opts, palette, probe_info=step_info,
                              warnings_out=step_warnings)
                result = {"step": index, "op": op, "output": str(output), "dry_run": dry_run}
                if step_warnings:
                    result["warnings"] = step_warnings
                    if not quiet and not as_json:
                        for message in step_warnings:
                            print(f"  {palette.amber('warning:')} {message}")
                previous = output
            elif op == "engine":
                raw = step.get("args")
                if not isinstance(raw, list):
                    raise KestrelError(f"step {index}: engine steps need an `args` list",
                                      "use a JSON list of strings or numbers")
                if not raw:
                    raise KestrelError(f"step {index}: engine steps need at least one argument",
                                      "give the engine command a flag such as -version")
                if not output:
                    raise KestrelError(f"step {index}: engine steps need an `output`",
                                      "add an `output` file path to the engine step")
                if safe_resolve(output) == safe_resolve(input_path):
                    raise KestrelError(
                        f"step {index}: input and output are the same file",
                        "give the engine step a different output path; "
                        "the atomic writer would replace its own input")
                guard_output(output, index)
                from .commands import _atomic_run
                duration = step_info.get("duration") or 0
                expanded: list[str] = []
                for item in raw:
                    if isinstance(item, bool) or not isinstance(item, (str, int, float)):
                        raise KestrelError(
                            f"step {index}: engine args must be strings or numbers",
                            "quote paths and flags; nested objects cannot become engine arguments")
                    expanded.append(str(item).replace("{input}", str(input_path))
                                    .replace("{output}", str(output)))
                if expanded[-1] == str(output):
                    command = expanded
                elif str(output) in expanded:
                    raise KestrelError(
                        f"step {index}: `{{output}}` must be the final argument",
                        "the atomic writer replaces the final path with its temporary file; "
                        "omit the placeholder to have the output appended automatically")
                else:
                    command = [*expanded, str(output)]
                if dry_run:
                    from .util import shell_join
                    if not as_json and not quiet:
                        print(shell_join(engine.build_command(command)))
                    result = {"step": index, "op": op, "dry_run": True,
                              "output": str(output),
                              "command": engine.build_command(command)}
                else:
                    _atomic_run(engine, command, output, int(duration * 1e6),
                                palette, True, "none")
                    result = {"step": index, "op": op, "output": str(output), "dry_run": dry_run}
                previous = output
            else:
                raise KestrelError(f"step {index}: unknown op {op!r}",
                                  "use convert, thumb, gif, audio, trim or engine")
            if previous is not None:
                planned.add(safe_resolve(previous))
            results.append(result)
            if not quiet and not as_json and not dry_run:
                # The deliverable can disappear between steps if another
                # process cleans the folder; a missing size is not an error.
                try:
                    size = Path(result.get("output", "")).stat().st_size
                except OSError:
                    size = None
                if size:
                    print(f"  {palette.green('✓')} {Path(result['output']).name}  {human_bytes(size)}")
    finally:
        if (not keep_work and work.exists()
                and str(work).startswith(tempfile.gettempdir())):
            import shutil
            shutil.rmtree(work, ignore_errors=True)
    if as_json:
        print(json.dumps({"recipe": str(recipe_path), "name": recipe.get("name"),
                          "steps": results}, indent=2, ensure_ascii=False))
    elif not quiet:
        print(f"\n  {palette.amber('Kestrel')} {palette.dim('·')} recipe complete · {len(results)} step(s)")
    return 0
