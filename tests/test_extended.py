#!/usr/bin/env python3
"""Extended Kestrel tests: configuration, new commands and end-to-end paths."""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import wave
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from kestrel import completion, config, presets, util  # noqa: E402
from kestrel.commands import (  # noqa: E402
    _settings_match,
    _split_windows,
    _subtitle_copy_args,
    batch_job_is_current,
    batch_output_paths,
)
from kestrel.engine import Engine, EngineNotFound, KestrelError  # noqa: E402

ENGINE = os.environ.get("KESTREL_ENGINE")
PROBE = os.environ.get("KESTREL_PROBE")


def find_engine() -> Engine | None:
    try:
        return Engine(Path(ENGINE) if ENGINE else None, Path(PROBE) if PROBE else None)
    except EngineNotFound:
        return None


class PackagingTests(unittest.TestCase):
    def test_install_script_round_trip(self):
        (ROOT / ".tmp").mkdir(exist_ok=True)
        prefix = Path(tempfile.mkdtemp(prefix="kestrel-install-", dir=ROOT / ".tmp"))
        try:
            env = dict(os.environ)
            for key in ("KESTREL_ENGINE", "KESTREL_PROBE", "KESTREL_CONFIG"):
                env.pop(key, None)
            installed = subprocess.run(
                ["bash", str(ROOT / "install.sh"), "--prefix", str(prefix)],
                capture_output=True, text=True, timeout=120, env=env)
            self.assertEqual(installed.returncode, 0, installed.stderr)
            version = subprocess.run(
                [str(prefix / "bin" / "kestrel"), "version"],
                capture_output=True, text=True, timeout=60, env=env)
            self.assertEqual(version.returncode, 0, version.stderr)
            self.assertIn("Kestrel 2.0.0", version.stdout)
            probed = subprocess.run(
                [str(prefix / "bin" / "kestrel"), "probe",
                 str(ROOT / "tests" / "media" / "sample.mp4"), "--summary"],
                capture_output=True, text=True, timeout=60, env=env)
            self.assertEqual(probed.returncode, 0, probed.stderr)
            self.assertIn("sample.mp4", probed.stdout)
            removed = subprocess.run(
                ["bash", str(ROOT / "install.sh"), "--prefix", str(prefix), "--uninstall"],
                capture_output=True, text=True, timeout=60, env=env)
            self.assertEqual(removed.returncode, 0, removed.stderr)
            self.assertFalse((prefix / "bin" / "kestrel").exists())
            self.assertFalse((prefix / "lib" / "kestrel").exists())
        finally:
            shutil.rmtree(prefix, ignore_errors=True)


class ExtendedUtilTests(unittest.TestCase):
    def test_parse_time_forms(self):
        self.assertEqual(util.parse_time("1h2m3s"), 3723)
        self.assertEqual(util.parse_time("1:02:03"), 3723)
        self.assertAlmostEqual(util.parse_time("0.5"), 0.5)

    def test_parse_time_rejects_non_finite_and_negative_values(self):
        for value in ("9" * 400, "9" * 400 + ":00", "1:" + "9" * 400 + ":00",
                      "9" * 400 + ":00:00", 10**400, float("inf"), float("nan"), -1,
                      "1:-30", "1:-1:00", "0:-0.5"):
            with self.assertRaises(ValueError, msg=repr(value)[:20]) as caught:
                util.parse_time(value)
            self.assertNotIsInstance(caught.exception, OverflowError)
        with self.assertRaises(ValueError) as caught:
            util.parse_time("9" * 400 + ":00")
        self.assertIn("finite number", str(caught.exception))

    def test_human_formatters_survive_unusable_numbers(self):
        for formatter in (util.human_bytes, util.human_bitrate, util.human_duration):
            for value in (float("inf"), float("-inf"), float("nan"), 10**400):
                self.assertEqual(formatter(value), "?", (formatter.__name__, value))

    def test_probe_ignores_unusable_metadata_numbers(self):
        from kestrel import probe
        big = 10**400

        class FakeEngine:
            def __init__(self, raw):
                self.raw = raw

            def probe_json(self, path):
                return self.raw

        self.assertIsNone(probe._float("inf"))
        self.assertIsNone(probe._float("nan"))
        self.assertIsNone(probe._float("1e308"))
        self.assertIsNone(probe._float("-1"))
        self.assertIsNone(probe._int(big))
        self.assertIsNone(probe._fps(f"{big}/1"))
        self.assertIsNone(probe._fps("-30/1"))
        self.assertIsNone(probe._fps("0/1"))
        self.assertIsNone(probe._fps("10001/1"))
        self.assertAlmostEqual(probe._fps("30000/1001"), 29.97, places=2)
        self.assertIsNone(probe._sample_rate("0"))
        self.assertIsNone(probe._sample_rate("-48000"))
        self.assertIsNone(probe._sample_rate("1000000000"))
        self.assertEqual(probe._sample_rate("48000"), 48000)
        self.assertEqual(probe._sample_rate("768000"), 768000)
        self.assertIsNone(probe._channels("0"))
        self.assertIsNone(probe._channels("-2"))
        self.assertIsNone(probe._channels("65535"))
        self.assertEqual(probe._channels("2"), 2)
        self.assertEqual(probe._channels("512"), 512)
        self.assertIsNone(probe._rotation({"side_data_list": [{"rotation": big}]}))
        for duration in ("inf", "nan", "1e308", -1, big):
            raw = {
                "format": {"duration": duration, "size": big, "bit_rate": big},
                "streams": [{"codec_type": "video", "width": big, "height": 1,
                             "avg_frame_rate": f"{big}/1",
                             "side_data_list": [{"rotation": big}]}],
            }
            sample = ROOT / "tests" / "media" / "sample.mp4"
            info = probe.summarize(FakeEngine(raw), sample)
            self.assertIsNone(info["duration"], duration)
            self.assertIsNone(info["bitrate"], duration)
            self.assertEqual(info["size"], sample.stat().st_size, duration)
            self.assertIsNone(info["video"]["width"], duration)
            self.assertEqual(info["video"]["height"], 1, duration)
            self.assertIsNone(info["video"]["fps"], duration)
            self.assertIsNone(info["video"]["rotation"], duration)

    def test_parse_size_rejects_oversized_values(self):
        for value in ("9" * 400 + "G", 1 << 60, -5):
            with self.assertRaises(ValueError, msg=repr(value)[:20]):
                util.parse_size(value)
        self.assertEqual(util.parse_size("25M"), 25 * 1024**2)

    def test_human_duration(self):
        self.assertEqual(util.human_duration(0), "00:00")
        self.assertEqual(util.human_duration(3723), "1:02:03")
        self.assertEqual(util.human_duration(62.5), "01:02.500")

    def test_default_output_collision(self):
        self.assertEqual(util.default_output(Path("a.mp4"), ".mp4").name, "a-kestrel.mp4")

    def test_ffconcat_quote(self):
        self.assertEqual(util.ffconcat_quote("a'b.mp4"), "a'\\''b.mp4")

    def test_filter_option_value_escapes_both_parsers(self):
        # One layer for the filtergraph (comma, semicolon, brackets) and
        # another for the filter's option parser (colon, apostrophe,
        # backslash). Ordinary paths stay readable.
        self.assertEqual(util.filter_option_value("plain/path.json"),
                         "plain/path.json")
        self.assertEqual(util.filter_option_value("a,b:c'd[e]"),
                         r"a\,b\\:c\\\'d\[e\]")
        self.assertEqual(util.filter_option_value("back\\slash"),
                         r"back\\\\slash")

    def test_trim_budget_accounts_for_start_and_clip_end(self):
        from kestrel.commands import _duration_us
        from kestrel.convert import _kept_seconds
        self.assertEqual(_kept_seconds(10, 8, 5, None), 2)
        self.assertEqual(_kept_seconds(10, 8, None, None), 2)
        self.assertEqual(_kept_seconds(10, 8, 5, 2), 1)
        self.assertEqual(_kept_seconds(10, 0, 50, None), 10)
        self.assertEqual(_kept_seconds(0, 0, 5, None), 5)
        self.assertEqual(_duration_us({"duration": 10}, 8, 5), 2_000_000)
        self.assertEqual(_duration_us({"duration": 10}, 8, None), 2_000_000)
        self.assertEqual(_duration_us({"duration": 0}, 0, 5), 5_000_000)

    def test_subtitle_copy_plan_for_remuxes(self):
        text = {"name": "film.mkv", "subtitle_tracks": [
            {"codec": "subrip"}, {"codec": "ass"},
        ]}
        self.assertEqual(_subtitle_copy_args(text, ".mp4"),
                         ["-c:s:0", "mov_text", "-c:s:1", "mov_text"])
        self.assertEqual(_subtitle_copy_args(text, ".mkv"), [])
        self.assertEqual(_subtitle_copy_args(text, ".webm"),
                         ["-c:s:0", "webvtt", "-c:s:1", "webvtt"])

        mov_text = {"name": "film.mp4", "subtitle_tracks": [
            {"codec": "mov_text"},
        ]}
        self.assertEqual(_subtitle_copy_args(mov_text, ".mp4"), [])
        self.assertEqual(_subtitle_copy_args(mov_text, ".mkv"),
                         ["-c:s:0", "srt"])

        # A windowed cut cannot repackage a subtitle codec: FFmpeg's subtitle
        # re-encoder reads past the requested end, so later events would leak
        # into the cut and stretch the container.  Full-file remuxes still can.
        with self.assertRaises(KestrelError) as caught:
            _subtitle_copy_args(text, ".mp4", windowed=True)
        self.assertIn("windowed stream copy cannot retime", str(caught.exception))
        self.assertIn(".mkv", caught.exception.hint)
        self.assertIn("--burn-subtitles", caught.exception.hint)

        with self.assertRaises(KestrelError) as caught:
            _subtitle_copy_args(mov_text, ".mkv", windowed=True)
        self.assertIn(".mp4", caught.exception.hint)

        bitmap = {"name": "film.mkv", "subtitle_tracks": [
            {"codec": "hdmv_pgs_subtitle"},
        ]}
        with self.assertRaises(KestrelError) as caught:
            _subtitle_copy_args(bitmap, ".mp4")
        self.assertIn("bitmap", str(caught.exception))
        self.assertIn(".mkv", caught.exception.hint)

        with self.assertRaises(KestrelError) as caught:
            _subtitle_copy_args(text, ".avi")
        self.assertIn("subrip", str(caught.exception))
        self.assertIn(".mkv", caught.exception.hint)


class SplitWindowTests(unittest.TestCase):
    def test_exact_multiple_does_not_add_an_empty_tail(self):
        every = 44.59906534367812
        duration = every * 490
        windows = _split_windows(duration, repr(every), None)
        self.assertEqual(len(windows), 490)
        self.assertAlmostEqual(windows[-1][1], every, places=6)

    def test_tiny_trailing_part_is_refused(self):
        with self.assertRaises(KestrelError) as caught:
            _split_windows(10.523, "0.5", None)
        self.assertIn("final part", str(caught.exception))

    def test_parts_and_every_are_validated(self):
        for every, parts in ((None, None), ("1", 2), ("0", None),
                             (None, 1), (None, 501), ("0.01", None)):
            with self.subTest(every=every, parts=parts):
                with self.assertRaises(KestrelError):
                    _split_windows(10, every, parts)

    def test_parts_divide_the_duration_exactly(self):
        windows = _split_windows(10, None, 4)
        self.assertEqual([round(length, 6) for _, length in windows],
                         [2.5, 2.5, 2.5, 2.5])


class BatchNamingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="kestrel-batch-name-"))
        self.out = self.tmp / "out"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_single_folder_uses_plain_names(self):
        inputs = [self.tmp / "clips" / "a.mov", self.tmp / "clips" / "b.mov"]
        outputs = batch_output_paths(inputs, self.out, ".mp4")
        self.assertEqual([p.name for p in outputs], ["a.mp4", "b.mp4"])

    def test_different_folders_keep_relative_paths(self):
        inputs = [self.tmp / "a" / "clip.mov", self.tmp / "b" / "clip.mov"]
        outputs = batch_output_paths(inputs, self.out, ".mp4")
        self.assertEqual(outputs, [self.out / "a" / "clip.mp4",
                                   self.out / "b" / "clip.mp4"])

    def test_same_stem_different_extensions_are_disambiguated(self):
        inputs = [self.tmp / "clips" / "clip.mov", self.tmp / "clips" / "clip.mkv"]
        outputs = batch_output_paths(inputs, self.out, ".mp4")
        self.assertEqual([p.name for p in outputs],
                         ["clip-mov.mp4", "clip-mkv.mp4"])

    def test_nested_relative_layout(self):
        inputs = [self.tmp / "root" / "x" / "clip.mov",
                  self.tmp / "root" / "y" / "clip.mov"]
        outputs = batch_output_paths(inputs, self.out, ".mp4")
        self.assertEqual(outputs, [self.out / "x" / "clip.mp4",
                                   self.out / "y" / "clip.mp4"])

    def test_per_input_suffixes_keep_audio_and_video(self):
        inputs = [self.tmp / "clips" / "a.mov", self.tmp / "clips" / "b.m4a"]
        outputs = batch_output_paths(inputs, self.out, [".mp4", ".ogg"])
        self.assertEqual([p.name for p in outputs], ["a.mp4", "b.ogg"])

    def test_explicit_base_keeps_layout_for_partial_tree(self):
        inputs = [self.tmp / "root" / "x" / "clip.mov"]
        outputs = batch_output_paths(inputs, self.out, ".mp4", base=self.tmp / "root")
        self.assertEqual(outputs, [self.out / "x" / "clip.mp4"])

    def test_symlink_target_outside_the_tree_keeps_sibling_names(self):
        inbox = self.tmp / "in"
        inbox.mkdir()
        target = self.tmp / "outside.mp4"
        target.write_bytes(b"")
        (inbox / "link.mp4").symlink_to(target)
        inputs = [inbox / "other.mov", inbox / "link.mp4"]
        outputs = batch_output_paths(inputs, self.out, ".mp4")
        self.assertEqual(outputs, [self.out / "other.mp4", self.out / "link.mp4"])
        nested = [inbox / "nested" / "clip.mov", inbox / "nested" / "link.mp4"]
        outputs = batch_output_paths(nested, self.out, ".mp4", base=inbox)
        self.assertEqual(outputs, [self.out / "nested" / "clip.mp4",
                                   self.out / "nested" / "link.mp4"])


class BatchResumeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="kestrel-batch-resume-"))
        self.source = self.tmp / "clip.mp4"
        self.source.write_bytes(b"source")
        self.output = self.tmp / "out" / "clip.mp4"
        self.output.parent.mkdir()
        self.output.write_bytes(b"encoded")
        stat = self.source.stat()
        self.previous = {"status": "done", "input_mtime_ns": stat.st_mtime_ns,
                         "input_size": stat.st_size}

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_unchanged_source_is_current(self):
        self.previous["output"] = str(self.output)
        self.assertTrue(batch_job_is_current(self.previous, self.source, self.output))

    def test_output_name_change_is_not_current(self):
        self.previous["output"] = str(self.output)
        renamed = self.tmp / "out" / "a" / "clip.mp4"
        renamed.parent.mkdir()
        shutil.copy(self.output, renamed)
        self.assertFalse(batch_job_is_current(self.previous, self.source, renamed))
        self.assertTrue(batch_job_is_current(self.previous, self.source, self.output))

    def test_changed_mtime_is_not_current(self):
        stat = self.source.stat()
        os.utime(self.source, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))
        self.assertFalse(batch_job_is_current(self.previous, self.source, self.output))

    def test_changed_size_is_not_current(self):
        self.source.write_bytes(b"source changed")
        self.assertFalse(batch_job_is_current(self.previous, self.source, self.output))

    def test_missing_output_is_not_current(self):
        self.output.unlink()
        self.assertFalse(batch_job_is_current(self.previous, self.source, self.output))

    def test_legacy_manifest_without_metadata_is_current(self):
        self.assertTrue(batch_job_is_current({"status": "done"}, self.source, self.output))

    def test_matching_settings_are_current(self):
        self.previous["settings"] = {"preset": "mobile", "quality": "balanced",
                                     "target_size": None}
        self.assertTrue(batch_job_is_current(
            self.previous, self.source, self.output,
            {"preset": "mobile", "quality": "balanced", "target_size": None,
             "target_bitrate": None}))

    def test_changed_settings_are_not_current(self):
        self.previous["settings"] = {"preset": "mobile", "quality": "balanced",
                                     "target_size": None}
        self.assertFalse(batch_job_is_current(
            self.previous, self.source, self.output,
            {"preset": "web", "quality": "balanced", "target_size": None}))

    def test_legacy_manifest_without_settings_is_current(self):
        self.assertTrue(batch_job_is_current(
            self.previous, self.source, self.output,
            {"preset": "web", "quality": "small", "target_size": "25M"}))

    def test_new_boolean_setting_defaults_to_false_for_old_manifests(self):
        self.assertTrue(_settings_match({"preset": "web"},
                                        {"preset": "web", "tonemap": False}))
        # Turning tone mapping on or off is a real settings change.
        self.assertFalse(_settings_match({"preset": "web"},
                                         {"preset": "web", "tonemap": True}))
        self.assertFalse(_settings_match({"preset": "web", "tonemap": True},
                                         {"preset": "web", "tonemap": False}))
        self.assertTrue(_settings_match({"preset": "web", "tonemap": True},
                                        {"preset": "web", "tonemap": True}))


class AtomicOutputTests(unittest.TestCase):
    def test_engine_cancel_kills_only_running_processes(self):
        import threading
        from kestrel.engine import Engine

        class FakeProcess:
            def __init__(self, running):
                self.returncode = None if running else 0
                self.killed = False

            def poll(self):
                return self.returncode

            def kill(self):
                self.killed = True
                self.returncode = -9

        running, finished = FakeProcess(True), FakeProcess(False)
        engine = Engine.__new__(Engine)
        engine._active = {running, finished}
        engine._active_lock = threading.Lock()
        self.assertEqual(engine.cancel(), 1)
        self.assertTrue(running.killed)
        self.assertFalse(finished.killed)

    def test_interrupt_removes_partial_temp_output(self):
        from kestrel.commands import _atomic_run
        from kestrel.util import Palette

        tmp = Path(tempfile.mkdtemp(prefix="kestrel-atomic-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        output = tmp / "interrupted.mp4"

        class InterruptingEngine:
            def build_command(self, args, progress=True):
                return ["true", *args]

            def run(self, args, **kwargs):
                Path(args[-1]).write_bytes(b"partial encode")
                raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            _atomic_run(InterruptingEngine(), ["-i", "clip.mp4", str(output)],
                        output, 0, Palette(enabled=False), True, "none")
        self.assertFalse(output.exists())
        self.assertEqual(list(tmp.glob(".interrupted.kestrel-*")), [])

    def test_convert_interrupt_removes_partial_temp_output(self):
        from kestrel.convert import ConvertOptions, Plan, _execute
        from kestrel.util import Palette

        tmp = Path(tempfile.mkdtemp(prefix="kestrel-convert-atomic-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        source = tmp / "clip.mp4"
        source.write_bytes(b"source")
        output = tmp / "rendered.mp4"
        plan = Plan([[ "true", "-i", str(source), str(output)]], [1.0],
                    output, 0, "test encode")
        opts = ConvertOptions(inputs=[source], output=output, force=True,
                              quiet=True, progress="none")

        class InterruptingEngine:
            def build_command(self, args, progress=True):
                return ["true", *args]

            def run(self, args, **kwargs):
                Path(args[-1]).write_bytes(b"partial encode")
                raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            _execute(InterruptingEngine(), plan, opts, Palette(enabled=False))
        self.assertFalse(output.exists())
        self.assertEqual(list(tmp.glob(".rendered.kestrel-*")), [])

    def test_replace_failure_is_a_clean_error(self):
        from kestrel.commands import _atomic_run
        from kestrel.convert import ConvertOptions, Plan, _execute
        from kestrel.util import Palette

        tmp = Path(tempfile.mkdtemp(prefix="kestrel-replace-race-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        source = tmp / "clip.mp4"
        source.write_bytes(b"source")

        class RacingEngine:
            def __init__(self, destination: Path):
                self.destination = destination

            def build_command(self, args, progress=True):
                return ["true", *args]

            def run(self, args, **kwargs):
                Path(args[-1]).write_bytes(b"encoded")
                self.destination.mkdir()

        # concat/trim/gif/thumb/audio write through _atomic_run.
        output = tmp / "atomic.mp4"
        with self.assertRaises(KestrelError) as caught:
            _atomic_run(RacingEngine(output), ["-i", str(source), str(output)],
                        output, 0, Palette(enabled=False), True, "none")
        self.assertIn("cannot write", caught.exception.message)
        self.assertIn("changed during encoding", caught.exception.hint)
        self.assertTrue(output.is_dir())
        self.assertEqual(list(tmp.glob(".atomic.kestrel-*")), [])
        output.rmdir()

        # convert writes through _execute's own copy of the rename.
        output = tmp / "convert.mp4"
        plan = Plan([["true", "-i", str(source), str(output)]], [1.0],
                    output, 0, "test encode")
        opts = ConvertOptions(inputs=[source], output=output, force=True,
                              quiet=True, progress="none")
        with self.assertRaises(KestrelError) as caught:
            _execute(RacingEngine(output), plan, opts, Palette(enabled=False))
        self.assertIn("cannot write", caught.exception.message)
        self.assertIn("changed during encoding", caught.exception.hint)
        self.assertTrue(output.is_dir())
        self.assertEqual(list(tmp.glob(".convert.kestrel-*")), [])


    def test_engine_tempfile_failure_is_a_clean_error(self):
        engine = Engine.__new__(Engine)
        engine.path = Path("/bin/true")
        engine.verbose = False
        with mock.patch("kestrel.engine.tempfile.TemporaryFile",
                        side_effect=OSError(28, "No space left on device")):
            with self.assertRaises(KestrelError) as caught:
                engine.run(["-version"], progress=False)
        self.assertIn("cannot create a temporary file", caught.exception.message)
        self.assertIn("No space left on device", caught.exception.message)
        self.assertIn("TMPDIR", caught.exception.hint)


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="kestrel-config-"))
        self.path = self.tmp / "config.toml"
        self.env = mock.patch.dict(os.environ, {"KESTREL_CONFIG": str(self.path)})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_defaults_and_save(self):
        values = config.load()
        self.assertEqual(values["preset"], "auto")
        values["preset"] = "mobile"
        saved = config.save(values)
        self.assertEqual(saved, self.path)
        self.assertIn('preset = "mobile"', self.path.read_text())

    def test_failed_save_keeps_the_previous_config(self):
        config.set_value("workers", "3")
        before = self.path.read_text()
        with mock.patch("kestrel.config.os.replace", side_effect=OSError("disk full")):
            with self.assertRaises(ValueError) as caught:
                config.set_value("workers", "5")
        self.assertIn("disk full", str(caught.exception))
        self.assertEqual(self.path.read_text(), before)
        self.assertEqual(list(self.tmp.glob(".config.toml.*")), [])

    def test_nul_characters_are_refused(self):
        with self.assertRaises(ValueError) as caught:
            config.set_value("output_dir", "a\x00b")
        self.assertIn("NUL", str(caught.exception))
        self.path.write_text('output_dir = "a\\u0000b"\n', encoding="utf-8")
        with self.assertRaises(ValueError) as caught:
            config.load()
        self.assertIn("NUL", str(caught.exception))
        values = config.load(strict=False)
        self.assertEqual(values["output_dir"], config.DEFAULTS["output_dir"])

    def test_unencodable_config_values_name_the_setting(self):
        # A shell argument can carry bytes that are not UTF-8. The failure
        # must name the setting instead of leaking a UnicodeEncodeError.
        value = os.fsdecode(b"bad\xffpath")
        with self.assertRaises(ValueError) as caught:
            config.set_value("output_dir", value)
        message = str(caught.exception)
        self.assertIn("output_dir", message)
        self.assertIn("UTF-8", message)
        self.assertNotIn("codec can't encode", message)
        self.assertFalse(self.path.exists())

    def test_aliases_and_unknown_keys_are_reported(self):
        self.path.write_text(
            'preste = "web"\nworkers = 5\noutput = "/tmp/alias"\n'
            '[typo]\nx = 1\n',
            encoding="utf-8")
        names: list[str] = []
        values = config.load(unknown=names)
        self.assertEqual(values["workers"], 5)
        self.assertEqual(values["output_dir"], "/tmp/alias")
        self.assertEqual(values["preset"], config.DEFAULTS["preset"])
        self.assertEqual(sorted(names), ["preste", "typo"])
        self.assertEqual(config.key_suggestion("preste"), "preset")
        self.assertIsNone(config.key_suggestion("nonsense"))

    def test_structured_values_are_not_turned_into_text(self):
        for body, needle in (
                ('output_dir = ["a", "b"]\n', "output_dir"),
                ('output_dir = { x = 1 }\n', "output_dir"),
                ('preset = ["web"]\n', "preset"),
                ('studio_dir = ["x"]\n', "studio_dir")):
            self.path.write_text(body, encoding="utf-8")
            with self.assertRaises(ValueError, msg=body) as caught:
                config.load()
            self.assertIn(needle, str(caught.exception), body)
            values = config.load(strict=False)
            self.assertEqual(values[needle if needle in values else "preset"],
                             config.DEFAULTS[needle if needle in values else "preset"],
                             body)

    def test_lenient_load_keeps_valid_settings(self):
        self.path.write_text('workers = 0\nquality = "small"\n', encoding="utf-8")
        invalid: list[tuple[str, str]] = []
        values = config.load(strict=False, invalid=invalid)
        self.assertEqual(values["quality"], "small")
        self.assertEqual(values["workers"], config.DEFAULTS["workers"])
        self.assertEqual([key for key, _ in invalid], ["workers"])

    def test_control_characters_are_refused(self):
        for value in ("a\nb", "a\rb", "a\tb", "a\x1bb", "a\x7fb"):
            with self.assertRaises(ValueError, msg=repr(value)) as caught:
                config.set_value("output_dir", value)
            self.assertIn("control characters", str(caught.exception))
        self.assertFalse(self.path.exists())
        config.set_value("output_dir", "/tmp/out")
        with self.assertRaises(ValueError):
            config.set_value("output_dir", "a\nb")
        self.assertEqual(config.load()["output_dir"], "/tmp/out")

    def test_simple_parser_round_trips_escaped_paths(self):
        value = 'a\\b"c#d'
        config.set_value("output_dir", value)
        self.assertIn('#', self.path.read_text())
        with mock.patch.object(config, "tomllib", None):
            values = config.load()
        self.assertEqual(values["output_dir"], value)

    def test_invalid_utf8_config_names_the_file(self):
        self.path.write_bytes(b'output_dir = "\xff"\n')
        with self.assertRaises(ValueError) as caught:
            config.load()
        self.assertIn(str(self.path), str(caught.exception))
        self.assertIn("not valid UTF-8", str(caught.exception))
        self.assertNotIn("codec can't decode", str(caught.exception))
        # Even a lenient read cannot invent values from an undecodable file,
        # and a failed set must leave the file untouched rather than replace
        # a config the user may want to repair.
        with self.assertRaises(ValueError):
            config.load(strict=False)
        with self.assertRaises(ValueError) as caught:
            config.set_value("workers", "3")
        self.assertIn("not valid UTF-8", str(caught.exception))
        self.assertEqual(self.path.read_bytes(), b'output_dir = "\xff"\n')

    def test_set_alias_and_types(self):
        config.set_value("output", "/tmp/out")
        config.set_value("workers", "7")
        values = config.load()
        self.assertEqual(values["output_dir"], "/tmp/out")
        self.assertEqual(values["workers"], 7)

    def test_preset_aliases_are_stored_canonically(self):
        config.set_value("preset", "WebM")
        self.assertEqual(config.load()["preset"], "vp9")
        config.set_value("preset", "mp3")
        self.assertEqual(config.load()["preset"], "podcast")

    def test_surrounding_whitespace_is_ignored(self):
        config.set_value("preset", "  WEB  ")
        config.set_value("quality", " SMALL ")
        config.set_value("progress", " JSON ")
        config.set_value("output", " /tmp/out ")
        config.set_value("studio_dir", " /tmp/studio ")
        values = config.load()
        self.assertEqual(values["preset"], "web")
        self.assertEqual(values["quality"], "small")
        self.assertEqual(values["progress"], "json")
        self.assertEqual(values["output_dir"], "/tmp/out")
        self.assertEqual(values["studio_dir"], "/tmp/studio")
        self.path.write_text('output_dir = " /tmp/hand "\nquality = " SMALL "\n',
                             encoding="utf-8")
        values = config.load()
        self.assertEqual(values["output_dir"], "/tmp/hand")
        self.assertEqual(values["quality"], "small")

    def test_config_keys_ignore_surrounding_whitespace(self):
        config.set_value(" preset ", "mobile")
        self.assertEqual(config.load()["preset"], "mobile")

    def test_studio_host_must_be_usable(self):
        for value in ("", "   ", "local host", "http://x", "local/../x",
                      "127.0.0.1:8765", "[::1]", "::gg", "999.999.999.999",
                      "a..b", "-bad.example"):
            with self.assertRaises(ValueError, msg=repr(value)):
                config.set_value("studio_host", value)
        for value, expected in ((" 0.0.0.0 ", "0.0.0.0"), ("::1", "::1"),
                                ("localhost", "localhost"),
                                ("example.local", "example.local"),
                                ("fe80::1%eth0", "fe80::1%eth0")):
            config.set_value("studio_host", value)
            self.assertEqual(config.load()["studio_host"], expected)

    def test_unknown_key(self):
        with self.assertRaises(KeyError):
            config.set_value("nonsense", "1")

    def test_only_settings_that_change_behaviour_are_stored(self):
        for key in ("theme", "overwrite", "keep_metadata"):
            self.assertNotIn(key, config.DEFAULTS, key)
            with self.assertRaises(KeyError, msg=key):
                config.set_value(key, "true")

    def test_invalid_integer(self):
        with self.assertRaises(ValueError):
            config.set_value("workers", "many")

    def test_rejects_out_of_range_and_unknown_values(self):
        for key, value in (("workers", "0"), ("workers", "999"),
                           ("studio_port", "0"), ("studio_port", "70000"),
                           ("quality", "nope"), ("progress", "nope"),
                           ("preset", "nope")):
            with self.assertRaises(ValueError, msg=f"{key}={value}"):
                config.set_value(key, value)

    def test_hand_edited_values_are_validated(self):
        self.path.write_text('workers = 0\nquality = "balanced"\n', encoding="utf-8")
        with self.assertRaises(ValueError):
            config.load()
        self.path.write_text('quality = "nope"\n', encoding="utf-8")
        with self.assertRaises(ValueError):
            config.load()

    def test_whole_number_settings_refuse_floats_and_booleans(self):
        for body in ('studio_port = inf\n', 'workers = 1e400\n', 'workers = nan\n',
                     'workers = 2.9\n', 'studio_port = 8765.9\n',
                     'studio_port = true\n', 'workers = false\n'):
            self.path.write_text(body, encoding="utf-8")
            with self.assertRaises(ValueError, msg=body) as caught:
                config.load()
            self.assertIn("whole number", str(caught.exception), body)
            self.assertNotIsInstance(caught.exception, OverflowError, body)
        self.path.write_text('workers = 3.0\n', encoding="utf-8")
        self.assertEqual(config.load()["workers"], 3)

    def test_set_repairs_a_config_with_unusable_numbers(self):
        self.path.write_text('studio_port = inf\nworkers = 2.9\n', encoding="utf-8")
        config.set_value("workers", "3")
        values = config.load()
        self.assertEqual(values["workers"], 3)
        self.assertEqual(values["studio_port"], config.DEFAULTS["studio_port"])

    def test_bom_from_a_windows_editor_is_accepted(self):
        self.path.write_bytes(b'\xef\xbb\xbfworkers = 3\nquality = "small"\n')
        values = config.load()
        self.assertEqual(values["workers"], 3)
        self.assertEqual(values["quality"], "small")

    def test_set_repairs_an_invalid_file(self):
        self.path.write_text('workers = 0\nquality = "nope"\n', encoding="utf-8")
        config.set_value("workers", "3")
        values = config.load()
        self.assertEqual(values["workers"], 3)
        self.assertEqual(values["quality"], "balanced")


class InstallScriptTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="kestrel-install-"))
        self.release = self.tmp / "release"
        self.prefix = self.tmp / "prefix"
        for relative, body in (
            ("bin/kestrel", "#!/usr/bin/env bash\nexit 0\n"),
            ("kestrel/__init__.py", ""),
            ("kestrel/cli.py", ""),
            ("docs/commands.md", "# commands\n"),
            ("brand/mark.svg", "<svg/>\n"),
            ("examples/one.json", "{}\n"),
            ("engine/verify.sh", "#!/usr/bin/env bash\n"),
            ("man/kestrel.1", ".TH KESTREL 1\n"),
            ("completions/kestrel.bash", "# bash\n"),
            ("completions/_kestrel", "# zsh\n"),
            ("completions/kestrel.fish", "# fish\n"),
            ("README.md", "# Kestrel\n"),
            ("VERSION", "2.0.0\n"),
        ):
            path = self.release / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body)
        shutil.copy(ROOT / "install.sh", self.release / "install.sh")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def install(self, *extra, prefix=None):
        return subprocess.run(["bash", str(self.release / "install.sh"),
                               "--prefix", str(prefix or self.prefix), *extra],
                              text=True, capture_output=True)

    @unittest.skipIf(os.geteuid() == 0, "root can write anywhere")
    def test_unwritable_prefix_has_a_clear_hint(self):
        read_only = self.tmp / "read-only"
        read_only.mkdir()
        read_only.chmod(0o555)
        try:
            result = self.install(prefix=read_only)
        finally:
            read_only.chmod(0o755)
        self.assertEqual(result.returncode, 2)
        self.assertIn("cannot create the installation folders", result.stderr)
        self.assertIn("writable prefix", result.stderr)
        self.assertIn("sudo", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_missing_prefix_value_is_a_clear_error(self):
        result = subprocess.run(["bash", str(self.release / "install.sh"), "--prefix"],
                                text=True, capture_output=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn("--prefix needs a directory", result.stderr)
        self.assertIn("usage:", result.stderr)

    def test_relative_or_option_like_prefix_is_refused(self):
        for args in (["--prefix", ".."], ["--prefix", "."],
                     ["--prefix", "--uninstall"], ["--prefix=relative"],
                     ["--prefix=--uninstall"], ["--prefix="]):
            result = subprocess.run(["bash", str(self.release / "install.sh"), *args],
                                    text=True, capture_output=True, cwd=self.tmp)
            self.assertEqual(result.returncode, 2, args)
            self.assertTrue("needs a directory" in result.stderr
                            or "must be an absolute path" in result.stderr
                            or "refusing to install" in result.stderr, args)
            self.assertNotIn("Traceback", result.stderr, args)
        self.assertFalse((self.tmp / "bin").exists())
        self.assertFalse((self.tmp / "lib").exists())

    def test_prefix_is_canonicalized_before_use(self):
        actual = self.tmp / "actual-prefix"
        actual.mkdir()
        link = self.tmp / "prefix-link"
        link.symlink_to(actual)
        nested = self.tmp / "nested"
        nested.mkdir()
        odd = nested / ".." / "prefix-link"
        result = self.install(prefix=odd)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((actual / "bin" / "kestrel").exists())
        self.assertFalse((self.tmp / "bin").exists())
        removed = self.install("--uninstall", prefix=odd)
        self.assertEqual(removed.returncode, 0, removed.stderr)
        self.assertFalse((actual / "bin" / "kestrel").exists())

    def test_installed_launcher_loads_the_installed_package(self):
        shutil.rmtree(self.release / "kestrel")
        shutil.copytree(ROOT / "kestrel", self.release / "kestrel",
                        ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy(ROOT / "bin" / "kestrel", self.release / "bin" / "kestrel")
        (self.release / "bin" / "kestrel").chmod(0o755)
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)

        env = os.environ.copy()
        for key in ("KESTREL_ENGINE", "KESTREL_PROBE", "PYTHONPATH"):
            env.pop(key, None)
        installed = self.prefix / "bin" / "kestrel"
        version = subprocess.run([str(installed), "version", "--json"], text=True,
                                 capture_output=True, env=env, cwd=self.tmp)
        self.assertEqual(version.returncode, 0, version.stderr)
        payload = json.loads(version.stdout)
        self.assertEqual((payload["name"], payload["version"]), ("Kestrel", "2.0.0"))
        self.assertIsNone(payload["engine"])

        catalogue = subprocess.run([str(installed), "presets", "--json"], text=True,
                                   capture_output=True, env=env, cwd=self.tmp)
        self.assertEqual(catalogue.returncode, 0, catalogue.stderr)
        self.assertEqual(len(json.loads(catalogue.stdout)), 17)

    def test_reinstall_does_not_nest_document_folders(self):
        for attempt in (1, 2):
            result = self.install()
            self.assertEqual(result.returncode, 0, (attempt, result.stderr))
        doc = self.prefix / "share" / "doc" / "kestrel"
        self.assertTrue((doc / "docs" / "commands.md").exists())
        self.assertTrue((doc / "brand" / "mark.svg").exists())
        self.assertTrue((doc / "examples" / "one.json").exists())
        self.assertTrue((doc / "engine" / "verify.sh").exists())
        for name in ("docs", "brand", "examples", "engine"):
            self.assertFalse((doc / name / name).exists(), name)

    def test_uninstall_removes_programs_and_data(self):
        self.assertEqual(self.install().returncode, 0)
        result = self.install("--uninstall")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.prefix / "bin" / "kestrel").exists())
        self.assertFalse((self.prefix / "lib" / "kestrel").exists())
        self.assertFalse((self.prefix / "share" / "doc" / "kestrel").exists())
        self.assertFalse((self.prefix / "share" / "man" / "man1" / "kestrel.1").exists())


class CompletionTests(unittest.TestCase):
    def test_all_shells_mention_core_commands(self):
        for shell in ("bash", "zsh", "fish"):
            text = completion.get(shell)
            self.assertIn("convert", text)
            self.assertIn("recipe", text)
            self.assertIn("studio", text)

    def test_every_cli_option_is_completed(self):
        import argparse
        from kestrel.cli import build_parser

        parser = build_parser()
        found: set[str] = set()

        def walk(current):
            for action in current._actions:
                for option in action.option_strings:
                    if option.startswith("--") and option != "--help":
                        found.add(option)
                if isinstance(action, argparse._SubParsersAction):
                    for child in action.choices.values():
                        walk(child)

        walk(parser)
        self.assertEqual(found - set(completion.OPTIONS), set(),
                         "CLI options missing from completion")
        self.assertEqual(set(completion.OPTIONS) - found, set(),
                         "completion offers options the CLI does not accept")
        for shell in ("bash", "zsh", "fish"):
            text = completion.get(shell)
            for option in found:
                needle = f"-l {option[2:]}" if shell == "fish" else option
                self.assertIn(needle, text, f"{shell} completion lacks {option}")

    def test_completion_honours_the_live_preset_catalogue(self):
        self.assertEqual(completion.PRESETS, presets.names())
        for shell in ("bash", "zsh", "fish"):
            text = completion.get(shell)
            for preset in presets.names():
                self.assertIn(preset, text, f"{shell} completion lacks {preset}")

    def test_generated_scripts_parse(self):
        for shell in ("bash", "zsh", "fish"):
            if shutil.which(shell) is None:
                continue
            handle = tempfile.NamedTemporaryFile("w", suffix=f".{shell}", delete=False)
            try:
                handle.write(completion.get(shell))
                handle.close()
                result = subprocess.run([shell, "-n", handle.name],
                                        capture_output=True, text=True)
            finally:
                os.unlink(handle.name)
            self.assertEqual(result.returncode, 0,
                             f"{shell}: {result.stderr}")

    def test_checked_in_completions_match_the_generator(self):
        for shell, name in (("bash", "kestrel.bash"), ("zsh", "_kestrel"),
                            ("fish", "kestrel.fish")):
            path = ROOT / "completions" / name
            self.assertEqual(path.read_text(), completion.get(shell),
                             f"{name} is stale; run `make completions`")

    def test_unknown_shell(self):
        with self.assertRaises(KeyError):
            completion.get("powershell")


class PlanTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = find_engine()
        if cls.engine is None:
            raise unittest.SkipTest("no media engine available")
        (ROOT / ".tmp").mkdir(exist_ok=True)
        cls.tmp = Path(tempfile.mkdtemp(prefix="kestrel-plan-", dir=ROOT / ".tmp"))
        cls.sample = cls.tmp / "sample.mp4"
        subprocess.run([
            str(cls.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=24",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
            "-t", "1", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30",
            "-c:a", "aac", "-b:a", "64k", str(cls.sample),
        ], check=True, capture_output=True)
        # An HDR-tagged copy is enough to exercise preset and tone-map
        # decisions; the picture itself stays 8-bit so this costs no encode.
        cls.hdr_sample = cls.tmp / "hdr-sample.mkv"
        subprocess.run([
            str(cls.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(cls.sample), "-c", "copy", "-color_primaries", "bt2020",
            "-color_trc", "smpte2084", "-colorspace", "bt2020nc",
            str(cls.hdr_sample),
        ], check=True, capture_output=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_a_successful_encode_missing_a_track_is_refused(self):
        from kestrel.convert import Plan, _verify_streams
        sound = self.tmp / "sound-only.m4a"
        subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=0.3",
            "-c:a", "aac", str(sound),
        ], check=True, capture_output=True)
        with self.assertRaises(KestrelError) as caught:
            _verify_streams(self.engine, sound,
                            Plan([], [], sound, 0, "test", expect_video=True))
        self.assertIn("without its video track", caught.exception.message)
        self.assertTrue(caught.exception.hint)
        # The same file is fine when only sound was expected.
        _verify_streams(self.engine, sound,
                        Plan([], [], sound, 0, "test", expect_audio=True))
        _verify_streams(self.engine, self.sample,
                        Plan([], [], self.sample, 0, "test",
                             expect_video=True, expect_audio=True))

    def test_social_plan_crops_to_vertical(self):
        from kestrel.convert import ConvertOptions, build_plan
        opts = ConvertOptions(inputs=[self.sample], output=self.tmp / "social.mp4",
                              preset="social", resolution="180x320")
        plan = build_plan(self.engine, self.sample, presets.get("social"), opts)
        command = plan.commands[0]
        vf = command[command.index("-vf") + 1]
        self.assertIn("force_original_aspect_ratio=increase", vf)
        self.assertIn("crop=180:320", vf)

    def test_burn_refuses_bitmap_subtitles_with_a_hint(self):
        from kestrel.convert import ConvertOptions, build_plan
        from kestrel.probe import summarize
        info = summarize(self.engine, self.sample)
        info["subtitles"] = 2
        info["subtitle_tracks"] = [{"codec": "hdmv_pgs_subtitle"},
                                   {"codec": "subrip"}]
        opts = ConvertOptions(inputs=[self.sample],
                              output=self.tmp / "never-burn.mp4",
                              preset="web", burn_subtitles=True)
        with self.assertRaises(KestrelError) as caught:
            build_plan(self.engine, self.sample, presets.get("web"), opts,
                       probe_info=info)
        self.assertIn("bitmap subtitle", caught.exception.message)
        self.assertIn("--subtitle-track 2", caught.exception.hint)
        self.assertNotIn("FFmpeg", caught.exception.message)

        opts = ConvertOptions(inputs=[self.sample],
                              output=self.tmp / "never-burn.mp4",
                              preset="web", burn_subtitles=True,
                              subtitle_track=2)
        plan = build_plan(self.engine, self.sample, presets.get("web"), opts,
                          probe_info=info)
        self.assertIn(":si=1", plan.commands[0][plan.commands[0].index("-vf") + 1])

    def test_external_burn_refuses_bitmap_codecs(self):
        from kestrel.convert import ConvertOptions, build_plan
        from kestrel.probe import summarize
        fake = self.tmp / "picture.sup"
        fake.write_bytes(b"PG")
        info = summarize(self.engine, self.sample)
        for codec, needle in (("hdmv_pgs_subtitle", "bitmap subtitles"),
                              ("sami", "libass cannot draw")):
            opts = ConvertOptions(inputs=[self.sample],
                                  output=self.tmp / "never-burn.mp4",
                                  preset="web", burn_subtitles=True,
                                  subtitle_file=str(fake))
            with mock.patch("kestrel.convert.summarize",
                            return_value={"subtitle_tracks": [{"codec": codec}]}):
                with self.assertRaises(KestrelError) as caught:
                    build_plan(self.engine, self.sample, presets.get("web"),
                               opts, probe_info=info)
            self.assertIn(needle, caught.exception.message)
            self.assertIn(".srt", caught.exception.hint)

    def test_prores_uses_qscale(self):
        from kestrel.convert import ConvertOptions, build_plan
        opts = ConvertOptions(inputs=[self.sample], output=self.tmp / "cinema.mov",
                              preset="cinema")
        plan = build_plan(self.engine, self.sample, presets.get("cinema"), opts)
        command = plan.commands[0]
        self.assertIn("-qscale:v", command)
        self.assertNotIn("-crf", command)

    def test_contradictory_preset_options_are_refused(self):
        from kestrel.convert import ConvertOptions, build_plan
        from kestrel.engine import KestrelError
        cases = [
            ("audio", {"no_audio": True}, "never.m4a"),
            ("audio", {"fps": 24}, "never.m4a"),
            ("audio", {"resolution": "720p"}, "never.m4a"),
            ("web", {"at": "0.5"}, "never.mp4"),
        ]
        for preset, kwargs, name in cases:
            opts = ConvertOptions(inputs=[self.sample], output=self.tmp / name,
                                  preset=preset, **kwargs)
            with self.assertRaises(KestrelError, msg=(preset, kwargs)):
                build_plan(self.engine, self.sample, presets.get(preset), opts)

    def test_invalid_speed_and_resolution_are_rejected(self):
        from kestrel.convert import ConvertOptions, _resolution_override, build_plan
        from kestrel.engine import KestrelError
        for speed in (0, -1, 5, "fast"):
            opts = ConvertOptions(inputs=[self.sample], output=self.tmp / "never.mp4",
                                  preset="web", speed=speed)
            with self.assertRaises(KestrelError):
                build_plan(self.engine, self.sample, presets.get("web"), opts)
        for value in ("0x720", "-2x720", "1280x0", "wide", "99999x99999", "8x8",
                      "16385x720"):
            with self.assertRaises(KestrelError):
                _resolution_override(value)

    def test_loudness_target_implies_normalisation(self):
        from kestrel.convert import ConvertOptions, build_plan
        opts = ConvertOptions(inputs=[self.sample], output=self.tmp / "loud.mp4",
                              preset="web", loudnorm_target=-14.0)
        plan = build_plan(self.engine, self.sample, presets.get("web"), opts)
        self.assertIn("loudnorm=I=-14", " ".join(plan.commands[0]))

    def test_loudness_target_range_is_checked(self):
        from kestrel.convert import ConvertOptions, build_plan
        from kestrel.engine import KestrelError
        for value in (-100, -4, 0, 12):
            opts = ConvertOptions(inputs=[self.sample], output=self.tmp / "loud.mp4",
                                  preset="web", loudnorm=True, loudnorm_target=value)
            with self.assertRaises(KestrelError, msg=value):
                build_plan(self.engine, self.sample, presets.get("web"), opts)

    def test_string_speed_from_recipe_is_coerced(self):
        from kestrel.convert import ConvertOptions, build_plan
        opts = ConvertOptions(inputs=[self.sample], output=self.tmp / "fast.mp4",
                              preset="web", speed="2")
        plan = build_plan(self.engine, self.sample, presets.get("web"), opts)
        command = plan.commands[0]
        self.assertIn("setpts=PTS/2", command[command.index("-vf") + 1])

    def test_target_size_builds_two_passes(self):
        from kestrel.convert import ConvertOptions, build_plan
        opts = ConvertOptions(inputs=[self.sample], output=self.tmp / "target.mp4",
                              preset="web", target_size="40K")
        plan = build_plan(self.engine, self.sample, presets.get("web"), opts)
        self.assertEqual(len(plan.commands), 2)
        self.assertIn("-pass", plan.commands[0])
        self.assertIn("1", plan.commands[0])

    def test_target_size_headline_names_the_codec(self):
        from kestrel.convert import ConvertOptions, build_plan
        opts = ConvertOptions(inputs=[self.hdr_sample],
                              output=self.tmp / "target.mkv",
                              preset="hdr", target_size="120K",
                              audio_codec="aac")
        plan = build_plan(self.engine, self.hdr_sample, presets.get("hdr"), opts)
        self.assertIn("2-pass HEVC", plan.headline)
        # The same preset keeps lossless FLAC by default, which no size
        # target can budget. That combination is refused, not guessed.
        with self.assertRaises(KestrelError) as caught:
            build_plan(self.engine, self.hdr_sample, presets.get("hdr"),
                       ConvertOptions(inputs=[self.hdr_sample],
                                      output=self.tmp / "target.mkv",
                                      preset="hdr", target_size="120K"))
        self.assertIn("cannot budget lossless flac audio",
                      caught.exception.message)

    def test_audio_target_size_sets_bitrate(self):
        from kestrel.convert import ConvertOptions, build_plan
        opts = ConvertOptions(inputs=[self.sample], output=self.tmp / "sized.ogg",
                              preset="audio", target_size="16K")
        plan = build_plan(self.engine, self.sample, presets.get("audio"), opts)
        command = plan.commands[0]
        self.assertIn("-b:a", command)
        self.assertIn("Hit", plan.headline)

    def test_speed_shrinks_the_duration_budget(self):
        from kestrel.convert import ConvertOptions, build_plan
        from kestrel.engine import KestrelError
        opts = ConvertOptions(inputs=[self.sample], output=self.tmp / "fast.ogg",
                              preset="audio", target_size="100K", speed=2)
        plan = build_plan(self.engine, self.sample, presets.get("audio"), opts)
        command = plan.commands[0]
        self.assertEqual(command[command.index("-b:a") + 1], "1523k")
        too_big = ConvertOptions(inputs=[self.sample], output=self.tmp / "big.ogg",
                                 preset="audio", target_size="110K", speed=2)
        with self.assertRaises(KestrelError):
            build_plan(self.engine, self.sample, presets.get("audio"), too_big)

    def test_audio_target_size_refuses_lossless(self):
        from kestrel.convert import ConvertOptions, build_plan
        from kestrel.engine import KestrelError
        opts = ConvertOptions(inputs=[self.sample], output=self.tmp / "sized.flac",
                              preset="audio", target_size="16K")
        with self.assertRaises(KestrelError):
            build_plan(self.engine, self.sample, presets.get("audio"), opts)

    def test_target_size_refuses_stills_and_gifs(self):
        from kestrel.convert import ConvertOptions, build_plan
        from kestrel.engine import KestrelError
        for name, suffix in (("gif", ".gif"), ("thumbnail", ".jpg")):
            opts = ConvertOptions(inputs=[self.sample], output=self.tmp / f"out{suffix}",
                                  preset=name, target_size="40K")
            with self.assertRaises(KestrelError):
                build_plan(self.engine, self.sample, presets.get(name), opts)

    def test_unknown_container_is_refused(self):
        from kestrel.convert import ConvertOptions, build_plan
        opts = ConvertOptions(inputs=[self.sample], output=self.tmp / "out.xyz",
                              preset="web")
        with self.assertRaises(Exception):
            build_plan(self.engine, self.sample, presets.get("web"), opts)


class StudioRequestTests(unittest.TestCase):
    def test_byte_ranges_are_parsed_without_crashing(self):
        from kestrel.studio import parse_byte_range
        self.assertIsNone(parse_byte_range(None, 100))
        self.assertIsNone(parse_byte_range("items=0-1", 100))
        self.assertIsNone(parse_byte_range("bytes=0-1,5-6", 100))
        self.assertEqual(parse_byte_range("bytes=0-9", 100), (0, 9, 206))
        self.assertEqual(parse_byte_range("bytes=50-", 100), (50, 99, 206))
        self.assertEqual(parse_byte_range("bytes=-10", 100), (90, 99, 206))
        self.assertEqual(parse_byte_range("bytes=0-200", 100), (0, 99, 206))
        self.assertEqual(parse_byte_range("bytes=200-", 100), (0, -1, 416))
        # Python refuses to convert integers longer than a few thousand
        # digits; an untrusted header must not turn that into a 500.
        huge = "9" * 5000
        self.assertEqual(parse_byte_range("bytes=" + huge + "-", 100),
                         (0, -1, 416))
        self.assertEqual(parse_byte_range("bytes=0-" + huge, 100),
                         (0, 99, 206))
        self.assertEqual(parse_byte_range("bytes=-" + huge, 100),
                         (0, 99, 206))
        # Non-ASCII numerals are not byte offsets.
        self.assertIsNone(parse_byte_range("bytes=１２-", 100))

    def test_ipv6_host_binds_and_accepts_loopback_requests(self):
        # Studio advertises bracketed IPv6 URLs and its Host check knows
        # ::1, but ThreadingHTTPServer is IPv4-only by default: --host ::1
        # failed with "Address family for hostname not supported".
        import http.client
        from kestrel.studio import Handler, build_server

        handler = type("V6Handler", (Handler,),
                       {"studio": object(), "loopback_only": True})
        try:
            server = build_server("::1", 0, handler)
        except OSError as exc:
            self.skipTest(f"IPv6 loopback is unavailable: {exc}")
        self.assertEqual(server.address_family, socket.AF_INET6)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            connection = http.client.HTTPConnection("::1", port, timeout=10)
            try:
                connection.request("GET", "/api/nope",
                                   headers={"Host": f"[::1]:{port}"})
                response = connection.getresponse()
                body = response.read()
            finally:
                connection.close()
            # A 404 means the request passed the loopback Host guard; the
            # wrong address family cannot bind at all.
            self.assertEqual(response.status, 404, body)
            self.assertIn(b"not found", body)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_bound_loopback_alias_keeps_the_host_guard(self):
        # --host 127.0.0.2 is a loopback bind, but the old check compared
        # the spelling against "127.0.0.1", turned the Host guard off and
        # left the studio open to DNS rebinding. The bound address decides.
        from kestrel.studio import Handler, configure_bind, request_guard

        handler = type("AliasHandler", (Handler,), {"studio": object()})

        class FakeServer:
            def __init__(self, address):
                self.server_address = (address, 8765)

        self.assertTrue(configure_bind(FakeServer("127.0.0.2"), handler,
                                       "127.0.0.2"))
        self.assertTrue(handler.loopback_only)
        self.assertIsNone(request_guard(
            {"Host": "127.0.0.2:8765"}, handler.loopback_only,
            handler.allowed_hosts))
        self.assertIsNotNone(request_guard(
            {"Host": "evil.example:8765"}, handler.loopback_only,
            handler.allowed_hosts))

        # A name that was bound to ::1 stays usable by that name, while an
        # unrelated Host is still refused.
        self.assertTrue(configure_bind(FakeServer("::1"), handler,
                                       "ip6-localhost"))
        self.assertTrue(handler.loopback_only)
        self.assertIn("ip6-localhost", handler.allowed_hosts)
        self.assertIsNone(request_guard(
            {"Host": "ip6-localhost:8765"}, handler.loopback_only,
            handler.allowed_hosts))

        self.assertFalse(configure_bind(FakeServer("0.0.0.0"), handler,
                                        "0.0.0.0"))
        self.assertFalse(handler.loopback_only)

    def test_folder_browser_skips_pipes_and_devices(self):
        import urllib.parse
        import urllib.request
        from http.server import ThreadingHTTPServer
        from kestrel.studio import Handler

        if not hasattr(os, "mkfifo"):
            self.skipTest("this platform has no named pipes")
        with tempfile.TemporaryDirectory(prefix="kestrel-studio-browse-") as raw:
            folder = Path(raw)
            (folder / "clip.mp4").write_bytes(b"not really a video")
            os.mkfifo(folder / "pipe.mp4")
            handler = type("BoundHandler", (Handler,),
                           {"studio": object(), "loopback_only": True})
            server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                url = (f"http://127.0.0.1:{server.server_port}/api/browse?dir="
                       + urllib.parse.quote(str(folder)))
                with urllib.request.urlopen(url, timeout=10) as response:
                    payload = json.loads(response.read())
                names = {entry["name"] for entry in payload["entries"]}
                self.assertIn("clip.mp4", names)
                # A pipe with a media suffix must not be offered as a file:
                # selecting it would block or stream forever.
                self.assertNotIn("pipe.mp4", names)
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)

    def test_info_survives_an_unreadable_inbox(self):
        import urllib.request
        from http.server import ThreadingHTTPServer
        from kestrel.studio import Handler

        if os.geteuid() == 0:
            self.skipTest("root can read a mode-000 folder")
        with tempfile.TemporaryDirectory(prefix="kestrel-studio-info-") as raw:
            folder = Path(raw)
            inbox = folder / "inbox"
            inbox.mkdir()
            ready = inbox / "ready.mp4"
            ready.write_bytes(b"media")
            # A folder with a media suffix is not an upload.
            (inbox / "not-a-file.mp4").mkdir()

            class FakeEngine:
                path = folder / "kestrel-core"

                def version(self):
                    return "test engine"

            class FakeStudio:
                engine = FakeEngine()
                directory = folder

            fake = FakeStudio()
            fake.inbox = inbox
            handler = type("BoundHandler", (Handler,),
                           {"studio": fake, "loopback_only": True})
            server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            url = f"http://127.0.0.1:{server.server_port}/api/info"
            try:
                with urllib.request.urlopen(url, timeout=10) as response:
                    payload = json.loads(response.read())
                self.assertEqual(payload["uploads"], [str(ready)])
                self.assertNotIn("inbox_warning", payload)

                os.chmod(inbox, 0)
                try:
                    with urllib.request.urlopen(url, timeout=10) as response:
                        payload = json.loads(response.read())
                finally:
                    os.chmod(inbox, 0o755)
                # The studio still loads with presets; only the file list is
                # unavailable, and the page is told why.
                self.assertEqual(payload["uploads"], [])
                self.assertIn("not readable", payload["inbox_warning"])
                self.assertIn("check permissions", payload["inbox_warning"])
                self.assertIn("web", payload["presets"])
            finally:
                os.chmod(inbox, 0o755)
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)

    def test_studio_accepts_matroska_audio_uploads(self):
        import io
        from kestrel.studio import Studio

        with tempfile.TemporaryDirectory(prefix="kestrel-studio-mka-") as raw:
            studio = object.__new__(Studio)
            studio.inbox = Path(raw)
            studio._upload_lock = threading.Lock()
            saved = studio.save_upload("interview.mka", io.BytesIO(b"audio"), 5)
            self.assertEqual(saved.name, "interview.mka")
            self.assertEqual(saved.read_bytes(), b"audio")

    def test_upload_survives_a_file_vanishing_before_stat(self):
        import io
        from kestrel.studio import Handler

        with tempfile.TemporaryDirectory(prefix="kestrel-studio-upload-") as raw:
            target = Path(raw) / "clip.mp4"
            target.write_bytes(b"data")

            class FakeStudio:
                def save_upload(self, filename, stream, length):
                    assert stream.read(length) == b"data"
                    target.unlink()
                    return target

            handler = object.__new__(Handler)
            handler.studio = FakeStudio()
            handler.headers = {"X-Filename": "clip.mp4", "Content-Length": "4"}
            handler.rfile = io.BytesIO(b"data")
            calls = []
            handler._json = lambda payload, status=200: calls.append((payload, status))
            handler._upload()
        self.assertEqual(calls[0][1], 200)
        self.assertEqual(calls[0][0]["name"], "clip.mp4")
        self.assertIsNone(calls[0][0]["size"])

    def test_studio_request_rejections_explain_what_is_wrong(self):
        from kestrel.engine import KestrelError
        from kestrel.studio import requested_job, requested_paths

        with tempfile.TemporaryDirectory(prefix="kestrel-studio-hints-") as raw:
            folder = Path(raw)
            cases = (
                (lambda: requested_paths({"paths": [str(folder)]}),
                 "regular media file"),
                (lambda: requested_paths({"paths": []}),
                 "add a file path"),
                (lambda: requested_job({"preset": "nope"}),
                 "choose from"),
                (lambda: requested_job({"preset": "web", "quality": "nope"}),
                 "high, balanced or small"),
            )
            for call, text in cases:
                with self.assertRaises(KestrelError) as caught:
                    call()
                self.assertTrue(caught.exception.hint, text)
                self.assertIn(text, caught.exception.hint, text)

    def test_malformed_request_targets_are_bad_requests(self):
        import socket
        from http.server import ThreadingHTTPServer
        from kestrel.studio import Handler

        unhandled = []

        class RecordingServer(ThreadingHTTPServer):
            def handle_error(self, request, client_address):
                unhandled.append(sys.exc_info()[1])

        handler = type("BoundHandler", (Handler,),
                       {"studio": object(), "loopback_only": True})
        server = RecordingServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        host = f"127.0.0.1:{server.server_port}"

        def ask(target: str, method: str = "GET",
                headers: tuple[str, ...] = ()) -> tuple[bytes, bytes]:
            connection = socket.create_connection(("127.0.0.1", server.server_port),
                                                  timeout=10)
            try:
                lines = [f"{method} {target} HTTP/1.1", f"Host: {host}",
                         "Connection: close", *headers]
                connection.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
                data = b""
                while True:
                    chunk = connection.recv(4096)
                    if not chunk:
                        break
                    data += chunk
            finally:
                connection.close()
            return tuple(data.split(b"\r\n\r\n", 1))  # type: ignore[return-value]

        try:
            for method in ("GET", "POST", "DELETE"):
                status, body = ask("http://[::1", method)
                self.assertTrue(status.startswith(b"HTTP/1.1 400"),
                                (method, status))
                self.assertIn("invalid request URL", json.loads(body)["error"])
            status, body = ask("/api/info", headers=("Origin: http://[::1",))
            self.assertTrue(status.startswith(b"HTTP/1.1 403"), status)
            self.assertIn("invalid Origin header", json.loads(body)["error"])
            # urlparse used to raise ValueError outside the handler's try
            # block, which socketserver printed as a traceback and answered
            # with a dropped connection instead of a clean JSON error.
            self.assertEqual(unhandled, [])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_refused_origin_cannot_smuggle_a_second_request(self):
        import socket
        from http.server import ThreadingHTTPServer
        from kestrel.studio import Handler

        handler = type("BoundHandler", (Handler,),
                       {"studio": object(), "loopback_only": True})
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        host = f"127.0.0.1:{server.server_port}"
        # The body was never read when the Origin check refused the POST.
        # Unless the connection is closed, HTTP/1.1 parses those bytes as a
        # second request whose missing Origin makes it look local.
        smuggled = f"GET / HTTP/1.1\r\nHost: {host}\r\n\r\n"
        request = (f"POST /api/upload HTTP/1.1\r\nHost: {host}\r\n"
                   f"Origin: https://evil.example\r\n"
                   f"Content-Length: {len(smuggled)}\r\n\r\n{smuggled}")
        connection = socket.create_connection(("127.0.0.1", server.server_port),
                                              timeout=10)
        try:
            connection.sendall(request.encode())
            data = b""
            while True:
                chunk = connection.recv(4096)
                if not chunk:
                    break
                data += chunk
        finally:
            connection.close()
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
        self.assertEqual(data.count(b"HTTP/1.1"), 1, data)
        self.assertIn(b"cross-origin requests are not allowed", data)
        self.assertNotIn(b"<!DOCTYPE html", data)

    def test_media_endpoint_refuses_a_replaced_folder(self):
        import urllib.error
        import urllib.request
        from http.server import ThreadingHTTPServer
        from kestrel.studio import Handler, Job

        with tempfile.TemporaryDirectory(prefix="kestrel-studio-media-") as raw:
            folder = Path(raw)
            media = folder / "output.mp4"
            media.write_bytes(b"kestrel-media")
            job = Job(id="abc123", input=str(folder / "input.mp4"),
                      name="input.mp4", output=str(media), preset="web",
                      quality="balanced", status="done")

            class FakeStudio:
                def get(self, job_id):
                    return job if job_id == job.id else None

            handler = type("BoundHandler", (Handler,),
                           {"studio": FakeStudio(), "loopback_only": True})
            server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                url = f"http://127.0.0.1:{server.server_port}/api/jobs/{job.id}/media"
                with urllib.request.urlopen(url, timeout=10) as response:
                    self.assertEqual(response.status, 200)
                    self.assertEqual(response.read(), b"kestrel-media")
                ranged = urllib.request.Request(url, headers={"Range": "bytes=2-5"})
                with urllib.request.urlopen(ranged, timeout=10) as response:
                    self.assertEqual(response.status, 206)
                    self.assertEqual(response.headers["Content-Range"], "bytes 2-5/13")
                    self.assertEqual(response.read(), b"stre")
                # The output existed when the job finished but was replaced
                # by a folder before the browser asked for it.
                media.unlink()
                media.mkdir()
                with self.assertRaises(urllib.error.HTTPError) as caught:
                    urllib.request.urlopen(url, timeout=10)
                error = caught.exception
                self.assertEqual(error.code, 404)
                payload = json.loads(error.read())
                error.close()
                self.assertIn("not a regular file", payload["error"])
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)

    def test_json_body_rejects_oversized_integer_as_bad_request(self):
        from kestrel.studio import Handler
        handler = object.__new__(Handler)
        handler._body = lambda: b'{"x":' + b"9" * 5000 + b"}"
        with self.assertRaises(KestrelError) as caught:
            handler._json_body()
        self.assertIn("invalid JSON", caught.exception.message)

    def test_target_bitrate_is_accepted(self):
        from kestrel.studio import requested_job
        preset, quality, options = requested_job(
            {"preset": "web", "target_bitrate": "4M"})
        self.assertEqual(preset, "web")
        self.assertEqual(quality, "balanced")
        self.assertEqual(options["target_bitrate"], "4M")

    def test_target_size_and_bitrate_are_mutually_exclusive(self):
        from kestrel.studio import requested_job
        with self.assertRaises(KestrelError) as caught:
            requested_job({"target_size": "25M", "target_bitrate": "4M"})
        self.assertIn("mutually exclusive", caught.exception.message)

    def test_target_bitrate_must_be_a_string(self):
        from kestrel.studio import requested_job
        with self.assertRaises(KestrelError) as caught:
            requested_job({"target_bitrate": 4})
        self.assertIn("target_bitrate must be a string", caught.exception.message)

    def test_end_and_duration_are_mutually_exclusive(self):
        from kestrel.studio import requested_job
        with self.assertRaises(KestrelError) as caught:
            requested_job({"start": "0:05", "end": "0:20", "duration": "0:10"})
        self.assertIn("mutually exclusive", caught.exception.message)
        preset, quality, options = requested_job(
            {"start": "0:05", "duration": "0:10"})
        self.assertEqual(options["duration"], "0:10")
        self.assertIsNone(options["end"])

    def test_nul_paths_are_refused_cleanly(self):
        from kestrel.studio import requested_paths, requested_probe_path
        for call in (lambda: requested_paths({"paths": ["a\x00b.mp4"]}),
                     lambda: requested_probe_path({"path": "a\x00b.mp4"})):
            with self.assertRaises(KestrelError) as caught:
                call()
            self.assertIn("NUL", caught.exception.message)
            self.assertTrue(caught.exception.hint)

    def test_studio_ui_fields_match_the_script(self):
        text = (ROOT / "kestrel" / "web" / "index.html").read_text(encoding="utf-8")
        ids = set(re.findall(r'id="([A-Za-z0-9_-]+)"', text))
        referenced = set(re.findall(r'\$\("#([A-Za-z0-9_-]+)"\)', text))
        self.assertTrue(referenced)
        self.assertLessEqual(referenced, ids)
        self.assertIn('duration: $("#duration").value.trim()', text)
        # Names of files on disk are untrusted text. Markup built from them
        # would let a file named `<img onerror=...>.mp4` run script in the
        # Studio page, so the file list must use textContent.
        self.assertIn("label.textContent = file.name", text)
        self.assertIn("label.title = file.path", text)
        self.assertNotIn("row.innerHTML", text)
        self.assertNotIn('title="${file.path}"', text)


@unittest.skipIf(find_engine() is None, "no media engine available")
class ExtendedEndToEndTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = find_engine()
        (ROOT / ".tmp").mkdir(exist_ok=True)
        cls.tmp = Path(tempfile.mkdtemp(prefix="kestrel-e2e-", dir=ROOT / ".tmp"))
        cls.sample = cls.tmp / "sample.mp4"
        subprocess.run([
            str(cls.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=24",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
            "-t", "1", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30",
            # Dense keyframes let stream-copy split/cut tests exercise real
            # keyframe snapping instead of relying on one 1-second GOP.
            "-g", "2", "-keyint_min", "2", "-sc_threshold", "0",
            "-c:a", "aac", "-b:a", "64k", str(cls.sample),
        ], check=True, capture_output=True)
        # A tagged stream copy exercises HDR preset choices without an encode.
        cls.hdr_sample = cls.tmp / "hdr-sample.mkv"
        subprocess.run([
            str(cls.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(cls.sample), "-c", "copy", "-color_primaries", "bt2020",
            "-color_trc", "smpte2084", "-colorspace", "bt2020nc",
            str(cls.hdr_sample),
        ], check=True, capture_output=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def run_kestrel(self, *args: str, timeout: int = 120,
                    env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
        merged = dict(os.environ)
        merged["KESTREL_ENGINE"] = str(self.engine.path)
        merged["KESTREL_PROBE"] = str(self.engine.probe_path)
        merged["NO_COLOR"] = "1"
        if env:
            merged.update(env)
        return subprocess.run([sys.executable, str(ROOT / "bin" / "kestrel"), *args],
                              capture_output=True, text=True, env=merged, timeout=timeout)

    def probe(self, path: Path) -> dict:
        result = self.run_kestrel("probe", str(path), "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def timeline_origin(self, path: Path) -> float:
        result = subprocess.run([
            str(self.engine.probe_path), "-v", "error",
            "-show_entries", "format=start_time",
            "-of", "default=nw=1:nk=1", str(path),
        ], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        raw = result.stdout.strip()
        try:
            return float(raw) if raw else 0.0
        except ValueError:
            return 0.0

    def bright_pixel_count(self, path: Path, at: float) -> int:
        """Count near-white, low-chroma pixels in one decoded frame.

        Burned subtitle glyphs are neutral white or grey; testsrc2's colour
        bars are saturated, and heavy compression at 320x180 dims the glyph
        edges well below 240, so a flat high threshold would see nothing.
        """
        frame = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error",
            "-ss", f"{at:.3f}", "-i", str(path), "-frames:v", "1",
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
        ], capture_output=True)
        self.assertEqual(frame.returncode, 0, frame.stderr)
        pixels = frame.stdout
        count = 0
        for index in range(0, len(pixels), 3):
            red, green, blue = (pixels[index], pixels[index + 1],
                                pixels[index + 2])
            if (min(red, green, blue) >= 140
                    and max(red, green, blue) - min(red, green, blue) <= 30):
                count += 1
        return count

    def first_video_fingerprint(self, path: Path) -> str:
        """Decoded pixels of the first video frame, independent of container."""
        result = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error",
            "-i", str(path), "-map", "0:v:0", "-frames:v", "1",
            "-f", "framemd5", "-",
        ], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        frames = [line for line in result.stdout.splitlines()
                  if line and not line.startswith("#")]
        self.assertTrue(frames, "engine produced no frame fingerprint")
        return frames[0].rsplit(",", 1)[-1].strip()

    def video_frame_count(self, path: Path) -> int:
        result = subprocess.run([
            str(self.engine.probe_path), "-v", "error", "-select_streams",
            "v:0", "-count_frames", "-show_entries", "stream=nb_read_frames",
            "-of", "csv=p=0", str(path),
        ], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return int(result.stdout.strip())

    def sparse_clip(self, name: str, seconds: int = 2) -> Path:
        """A normal clip with one keyframe at the start and none after it."""
        path = self.tmp / name
        subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=24",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
            "-t", str(seconds), "-c:v", "libx264", "-preset", "ultrafast",
            "-crf", "30", "-g", "1000", "-keyint_min", "1000",
            "-sc_threshold", "0",
            "-c:a", "aac", "-b:a", "64k", str(path),
        ], check=True, capture_output=True)
        return path

    def test_version_and_doctor_json(self):
        version = self.run_kestrel("version", "--json")
        self.assertEqual(version.returncode, 0, version.stderr)
        payload = json.loads(version.stdout)
        self.assertEqual(payload["name"], "Kestrel")
        self.assertEqual(payload["version"], "2.0.0")
        doctor = self.run_kestrel("doctor", "--json")
        self.assertEqual(doctor.returncode, 0, doctor.stderr)
        info = json.loads(doctor.stdout)
        self.assertTrue(info["encoders"]["h264"])
        self.assertTrue(info["filters"]["scale"])
        self.assertTrue(info["probe_usable"], info["probe_version"])

    def test_version_reports_an_unusable_engine(self):
        fake = self.tmp / "unusable-engine"
        fake.write_text("#!/bin/sh\necho 'not really an engine'\nexit 1\n")
        fake.chmod(0o755)
        result = self.run_kestrel("version", "--json",
                                  env={"KESTREL_ENGINE": str(fake)})
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["engine"]["version"], "unknown engine")
        self.assertFalse(payload["engine"]["usable"])
        text = self.run_kestrel("version", env={"KESTREL_ENGINE": str(fake)})
        self.assertEqual(text.returncode, 0, text.stderr)
        self.assertIn("unusable", text.stdout)
        self.assertNotIn("Traceback", text.stderr)

    def test_non_utf8_engine_banner_is_decoded_leniently(self):
        fake = self.tmp / "latin-engine"
        fake.write_bytes(
            b"#!/bin/sh\n"
            b"case \"$*\" in\n"
            b"  *-version*) printf 'ffmpeg version \\377\\376 fake\\n'; exit 0 ;;\n"
            b"  *-encoders*) printf ' V..... libx264 fake\\377\\n'; exit 0 ;;\n"
            b"  *-filters*) printf ' T.. scale fake\\377\\n'; exit 0 ;;\n"
            b"  *-formats*) printf ' DE mp4 fake\\377\\n'; exit 0 ;;\n"
            b"  *) exit 1 ;;\n"
            b"esac\n")
        fake.chmod(0o755)
        env = {"KESTREL_ENGINE": str(fake), "KESTREL_PROBE": str(fake)}
        result = self.run_kestrel("doctor", "--json", env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertIn("fake", payload["version"])
        self.assertNotIn("codec can't decode", result.stderr)
        version = self.run_kestrel("version", "--json", env=env)
        self.assertEqual(version.returncode, 0, version.stderr)
        self.assertIn("fake", json.loads(version.stdout)["engine"]["version"])
        self.assertNotIn("codec can't decode", version.stderr)

    def test_doctor_rejects_an_unusable_probe(self):
        fake = self.tmp / "unusable-probe"
        fake.write_text("#!/bin/sh\necho 'not a probe'\nexit 1\n")
        fake.chmod(0o755)
        result = self.run_kestrel("doctor", "--json", env={"KESTREL_PROBE": str(fake)})
        self.assertEqual(result.returncode, 1, result.stderr)
        info = json.loads(result.stdout)
        self.assertEqual(info["probe_version"], "unknown probe")
        self.assertFalse(info["probe_usable"])
        self.assertFalse(info["usable"])
        self.assertTrue(info["encoders"]["h264"])
        text = self.run_kestrel("doctor", env={"KESTREL_PROBE": str(fake)})
        self.assertEqual(text.returncode, 1, text.stderr)
        self.assertIn("probe did not report a version", text.stdout)
        self.assertNotIn("Traceback", text.stderr)

    def test_probe_expands_globs(self):
        for name in ("glob-one.mp4", "glob-two.mp4"):
            shutil.copy(self.sample, self.tmp / name)
        result = self.run_kestrel("probe", str(self.tmp / "glob-*.mp4"), "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(sorted(item["name"] for item in payload),
                         ["glob-one.mp4", "glob-two.mp4"])
        missing = self.run_kestrel("probe", str(self.tmp / "absent-*.mp4"))
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn("no files match", missing.stderr)
        self.assertNotIn("Traceback", missing.stderr)

    def test_probe_and_convert_read_mpegts_service_tables(self):
        # A plain MPEG-TS begins with PAT/SDT tables. The static engine used
        # to segfault while converting the SDT service name through the host
        # gconv modules, making every TS unreadable. The wrapper now pins
        # GCONV_PATH so iconv falls back to raw bytes instead of crashing.
        source = self.tmp / "service-table.ts"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(self.sample), "-c", "copy", "-f", "mpegts", str(source),
        ], capture_output=True, text=True)
        self.assertEqual(made.returncode, 0, made.stderr)
        self.assertIn(b"Service01", source.read_bytes()[:2048])

        result = self.run_kestrel("probe", str(source), "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        info = json.loads(result.stdout)
        self.assertEqual(info["format"], "mpegts")
        self.assertEqual(info["video"]["codec"], "h264")
        self.assertEqual(info["audio"]["codec"], "aac")

        out = self.tmp / "service-table.mp4"
        result = self.run_kestrel("convert", str(source), "-o", str(out),
                                  "-p", "web", "--force")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.probe(out)["video"]["codec"], "h264")
        passthrough = self.run_kestrel(
            "engine", "--", "-hide_banner", "-loglevel", "error",
            "-i", str(source), "-f", "null", "-")
        self.assertEqual(passthrough.returncode, 0, passthrough.stderr)

    def test_seeked_mpegts_keeps_the_picture(self):
        # A raw MPEG-TS has no seek index: -ss before -i can land past the
        # last decodable video packet. Convert used to exit 0 with a file that
        # had sound but no picture, and GIF/thumbnail produced nothing.
        source = self.tmp / "seeked.ts"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(self.sample), "-c", "copy", "-f", "mpegts", str(source),
        ], capture_output=True, text=True)
        self.assertEqual(made.returncode, 0, made.stderr)

        out = self.tmp / "seeked.mp4"
        result = self.run_kestrel("convert", str(source), "-o", str(out),
                                  "-p", "web", "--start", "0.4",
                                  "--duration", "0.4", "--force", "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        info = self.probe(out)
        self.assertIsNotNone(info["video"], "the seek dropped the picture")
        self.assertIsNotNone(info["audio"])
        self.assertAlmostEqual(info["duration"], 0.4, delta=0.15)

        gif = self.tmp / "seeked.gif"
        result = self.run_kestrel("gif", str(source), "-o", str(gif),
                                  "--start", "0.4", "--duration", "0.3",
                                  "--force", "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIsNotNone(self.probe(gif)["video"])
        self.assertGreater(gif.stat().st_size, 0)

        thumb = self.tmp / "seeked.jpg"
        result = self.run_kestrel("thumb", str(source), "-o", str(thumb),
                                  "--at", "0.4", "--force", "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertGreater(thumb.stat().st_size, 0)
        self.assertIsNotNone(self.probe(thumb)["video"])

    def test_stream_copy_trim_of_mpegts_starts_at_a_real_keyframe(self):
        # A TS byte seek cannot reliably back up to the keyframe before
        # --start. A cut requested after the last keyframe used to exit 0
        # with a 0.02 s fragment instead of the requested tail.
        source = self.tmp / "trim-keyframe.ts"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(self.sample), "-c", "copy", "-f", "mpegts", str(source),
        ], capture_output=True, text=True)
        self.assertEqual(made.returncode, 0, made.stderr)
        duration = self.probe(source)["duration"]
        start = round(duration * 0.75, 3)
        out = self.tmp / "trim-keyframe-cut.ts"
        result = self.run_kestrel("trim", str(source), "-o", str(out),
                                  "--start", str(start), "--duration", "0.3",
                                  "--force", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        info = self.probe(out)
        self.assertIsNotNone(info["video"], "the stream copy lost the picture")
        self.assertIsNotNone(info["audio"])
        # The old fragment was far shorter than either the request or the
        # remaining tail; a keyframe-aligned copy returns real material.
        self.assertGreater(info["duration"], 0.3, payload)
        self.assertGreater(payload["duration"], 0.3, payload)
        self.assertIn("previous keyframe", " ".join(payload.get("warnings", [])))

    def test_stream_copy_split_of_mpegts_stays_contiguous(self):
        # TS byte seeks used to ignore the snapped keyframe, so equal parts
        # came out as roughly 1s/2s/3s with duplicated frames. Seeking after
        # the input and snapping to the nearest keyframe fixes both.
        dense = self.tmp / "dense-ts-src.mp4"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=24",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
            "-t", "6", "-c:v", "libx264", "-preset", "ultrafast",
            "-crf", "30", "-g", "24", "-keyint_min", "24",
            "-sc_threshold", "0", "-c:a", "aac", "-b:a", "64k", str(dense),
        ], capture_output=True, text=True)
        self.assertEqual(made.returncode, 0, made.stderr)
        source = self.tmp / "dense-split.ts"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(dense), "-c", "copy", "-f", "mpegts", str(source),
        ], capture_output=True, text=True)
        self.assertEqual(made.returncode, 0, made.stderr)
        source_duration = self.probe(source)["duration"]

        outdir = self.tmp / "dense-ts-parts"
        result = self.run_kestrel("split", str(source), "-o", str(outdir),
                                  "--parts", "3", "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        parts = sorted(outdir.glob("dense-split-part*.ts"))
        self.assertEqual(len(parts), 3)
        durations = []
        for part in parts:
            info = self.probe(part)
            self.assertIsNotNone(info["video"], part.name)
            self.assertIsNotNone(info["audio"], part.name)
            self.assertGreater(info["duration"], 1.6, part.name)
            self.assertLess(info["duration"], 2.4, part.name)
            durations.append(info["duration"])
        self.assertAlmostEqual(sum(durations), source_duration, delta=0.2)

        joined = self.tmp / "dense-split-joined.ts"
        result = self.run_kestrel("concat", *map(str, parts), "-o", str(joined),
                                  "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertAlmostEqual(self.probe(joined)["duration"],
                               source_duration, delta=0.2)

    def test_stream_copy_trim_of_mpegts_keeps_audio_with_its_picture(self):
        # Seeking an unindexed TS before -i started the picture at the right
        # keyframe but pulled in earlier audio, so the sound ran ahead of the
        # picture by a fraction of a second. The seek must happen after -i.
        source = self.tmp / "trim-sync.ts"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=24",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
            "-t", "4", "-c:v", "libx264", "-preset", "ultrafast",
            "-crf", "30", "-g", "24", "-keyint_min", "24",
            "-sc_threshold", "0", "-c:a", "aac", "-b:a", "64k",
            "-f", "mpegts", str(source),
        ], capture_output=True, text=True)
        self.assertEqual(made.returncode, 0, made.stderr)
        out = self.tmp / "trim-sync-cut.ts"
        result = self.run_kestrel("trim", str(source), "-o", str(out),
                                  "--start", "2.5", "--duration", "0.5",
                                  "--force", "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        info = self.probe(out)
        self.assertIsNotNone(info["video"], "the stream copy lost the picture")
        self.assertIsNotNone(info["audio"])

        def first_packet(kind: str) -> float:
            probe = subprocess.run([
                str(self.engine.probe_path), "-v", "error", "-select_streams",
                f"{kind}:0", "-show_entries", "packet=pts_time",
                "-of", "csv=p=0", str(out),
            ], capture_output=True, text=True,
                env=self.engine.subprocess_env())
            self.assertEqual(probe.returncode, 0, probe.stderr)
            return float(probe.stdout.splitlines()[0].rstrip(","))

        # The streams are muxed from the same keyframe, so their first
        # timestamps must not drift apart by an audio frame's worth of sound.
        self.assertLess(abs(first_packet("a") - first_packet("v")), 0.08)

    def test_stream_copy_refuses_an_out_of_order_keyframe(self):
        # HEVC can store a keyframe's decode timestamp before its
        # presentation timestamp (open GOP / leading pictures). Seeking to the
        # presentation time then skips the keyframe in decode order: the copy
        # used to start its sound before the picture, or emit frames that
        # could not be decoded. trim and split now refuse instead of writing
        # a broken part; --reencode is the exact path.
        encoders = subprocess.run([
            str(self.engine.path), "-hide_banner", "-encoders",
        ], capture_output=True, text=True, env=self.engine.subprocess_env())
        if "libx265" not in (encoders.stdout + encoders.stderr):
            self.skipTest("libx265 is not available")

        source = self.tmp / "open-gop.ts"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=24",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
            "-t", "3", "-c:v", "libx265", "-preset", "ultrafast",
            "-crf", "32", "-x265-params",
            "keyint=24:min-keyint=24:scenecut=0:open-gop=1",
            "-c:a", "aac", "-b:a", "64k", "-f", "mpegts", str(source),
        ], capture_output=True, text=True,
            env=self.engine.subprocess_env())
        self.assertEqual(made.returncode, 0, made.stderr)

        cut = self.tmp / "open-gop-cut.ts"
        result = self.run_kestrel("trim", str(source), "-o", str(cut),
                                  "--start", "1.5", "--duration", "0.5",
                                  "--force")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("out of presentation order", result.stderr)
        self.assertIn("--reencode", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertFalse(cut.exists())

        outdir = self.tmp / "open-gop-parts"
        result = self.run_kestrel("split", str(source), "-o", str(outdir),
                                  "--parts", "2", "--force")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("out of presentation order", result.stderr)
        self.assertIn("--reencode", result.stderr)
        self.assertFalse(outdir.exists())

        exact = self.tmp / "open-gop-exact.mp4"
        result = self.run_kestrel("trim", str(source), "-o", str(exact),
                                  "--start", "1.5", "--duration", "0.5",
                                  "--reencode", "--preset", "web",
                                  "--force", "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        info = self.probe(exact)
        self.assertIsNotNone(info["video"])
        self.assertIsNotNone(info["audio"])
        self.assertAlmostEqual(info["duration"], 0.5, delta=0.1)

    def test_stream_copy_keeps_native_wma_audio(self):
        # WMA is the native audio of its own audio-only container. The
        # audio-only allow list had no `.wma` entry, so a plain cut was
        # refused as though WMA could not live in a .wma file.
        source = self.tmp / "native.wma"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i",
            "sine=frequency=440:sample_rate=44100:duration=1",
            "-c:a", "wmav2", "-f", "asf", str(source),
        ], capture_output=True, text=True,
            env=self.engine.subprocess_env())
        self.assertEqual(made.returncode, 0, made.stderr)
        cut = self.tmp / "native-cut.wma"
        result = self.run_kestrel("trim", str(source), "-o", str(cut),
                                  "--start", "0.4", "--duration", "0.4",
                                  "--force", "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        info = self.probe(cut)
        self.assertEqual((info.get("audio") or {}).get("codec"), "wmav2")
        self.assertAlmostEqual(info["duration"], 0.4, delta=0.1)

    def test_stream_copy_keeps_native_wav_sample_formats(self):
        # WAV is the native container for float, 8-bit and companded PCM.
        # The audio-only allow list only named 16-, 24- and 32-bit integer
        # PCM, so a valid float master was refused a plain lossless cut.
        for codec in ("pcm_f32le", "pcm_u8", "pcm_alaw"):
            source = self.tmp / f"native-{codec}.wav"
            made = subprocess.run([
                str(self.engine.path), "-hide_banner", "-loglevel", "error",
                "-y", "-f", "lavfi", "-i",
                "sine=frequency=440:sample_rate=44100:duration=1",
                "-c:a", codec, "-f", "wav", str(source),
            ], capture_output=True, text=True,
                env=self.engine.subprocess_env())
            self.assertEqual(made.returncode, 0, made.stderr)
            cut = self.tmp / f"native-{codec}-cut.wav"
            result = self.run_kestrel("trim", str(source), "-o", str(cut),
                                      "--duration", "0.5", "--force", "--quiet")
            self.assertEqual(result.returncode, 0, result.stderr)
            info = self.probe(cut)
            self.assertEqual((info.get("audio") or {}).get("codec"), codec)
            self.assertAlmostEqual(info["duration"], 0.5, delta=0.08)

    def test_stream_copy_aiff_keeps_only_readable_pcm_layouts(self):
        # AIFF is the native home of big-endian PCM, and its muxer also writes
        # 16-bit little-endian as AIFF-C sowt. The audio-only table had no
        # `.aif` entry at all, so even a plain 16-bit WAV was refused.
        for codec in ("pcm_s16le", "pcm_u8"):
            source = self.tmp / f"aiff-{codec}.wav"
            made = subprocess.run([
                str(self.engine.path), "-hide_banner", "-loglevel", "error",
                "-y", "-f", "lavfi", "-i",
                "sine=frequency=440:sample_rate=44100:duration=1",
                "-c:a", codec, "-f", "wav", str(source),
            ], capture_output=True, text=True,
                env=self.engine.subprocess_env())
            self.assertEqual(made.returncode, 0, made.stderr)
            cut = self.tmp / f"aiff-{codec}.aif"
            result = self.run_kestrel("trim", str(source), "-o", str(cut),
                                      "--duration", "0.5", "--force", "--quiet")
            self.assertEqual(result.returncode, 0, result.stderr)
            info = self.probe(cut)
            self.assertEqual((info.get("audio") or {}).get("codec"), codec)
            self.assertAlmostEqual(info["duration"], 0.5, delta=0.1)

        # The AIFF muxer accepts these samples but writes a header its own
        # demuxer cannot read, so the copy is refused before a broken file.
        source = self.tmp / "aiff-float.wav"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i",
            "sine=frequency=440:sample_rate=44100:duration=1",
            "-c:a", "pcm_f32le", "-f", "wav", str(source),
        ], capture_output=True, text=True,
            env=self.engine.subprocess_env())
        self.assertEqual(made.returncode, 0, made.stderr)
        cut = self.tmp / "aiff-float.aif"
        result = self.run_kestrel("trim", str(source), "-o", str(cut),
                                  "--duration", "0.5", "--force", "--quiet")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("cannot put pcm_f32le audio in a .aif file", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertFalse(cut.exists())

    def test_stream_copy_keeps_matroska_audio_family(self):
        # Matroska audio holds far more than Kestrel's own presets write.
        # Cutting AC-3, DTS, TrueHD or 32/64-bit PCM out of an MKV used to
        # fail before the muxer even ran.
        sources = {
            "ac3": ("native-ac3.mkv", ["-c:a", "ac3"], "matroska"),
            "pcm_s32le": ("native-s32.wav", ["-c:a", "pcm_s32le"], "wav"),
        }
        for codec, (name, codec_args, container) in sources.items():
            source = self.tmp / name
            made = subprocess.run([
                str(self.engine.path), "-hide_banner", "-loglevel", "error",
                "-y", "-f", "lavfi", "-i",
                "sine=frequency=440:sample_rate=44100:duration=1",
                *codec_args, "-f", container, str(source),
            ], capture_output=True, text=True,
                env=self.engine.subprocess_env())
            self.assertEqual(made.returncode, 0, made.stderr)
            cut = self.tmp / f"native-{codec}.mka"
            result = self.run_kestrel("trim", str(source), "-o", str(cut),
                                      "--duration", "0.5", "--force", "--quiet")
            self.assertEqual(result.returncode, 0, result.stderr)
            info = self.probe(cut)
            self.assertEqual((info.get("audio") or {}).get("codec"), codec)
            self.assertAlmostEqual(info["duration"], 0.5, delta=0.1)

        # Matroska accepts ADPCM SWF but writes a file its decoder cannot
        # read; that combination must stay refused rather than become a
        # silently broken .mka.
        source = self.tmp / "native-swf.flv"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i",
            "sine=frequency=440:sample_rate=22050:duration=1",
            "-c:a", "adpcm_swf", "-f", "flv", str(source),
        ], capture_output=True, text=True,
            env=self.engine.subprocess_env())
        self.assertEqual(made.returncode, 0, made.stderr)
        cut = self.tmp / "native-swf.mka"
        result = self.run_kestrel("trim", str(source), "-o", str(cut),
                                  "--duration", "0.5", "--force", "--quiet")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("cannot put adpcm_swf audio in a .mka file", result.stderr)
        self.assertFalse(cut.exists())

        # An audio-only .mkv uses the same Matroska muxer as .mka. It used
        # to be checked against the narrow encoder list, so cutting an AC-3
        # MKV into an audio-only MKV was refused even though .mka took it.
        ac3 = self.tmp / "native-ac3.mkv"
        mkv_cut = self.tmp / "native-ac3-cut.mkv"
        result = self.run_kestrel("trim", str(ac3), "-o", str(mkv_cut),
                                  "--duration", "0.5", "--force", "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        info = self.probe(mkv_cut)
        self.assertEqual((info.get("audio") or {}).get("codec"), "ac3")
        self.assertAlmostEqual(info["duration"], 0.5, delta=0.1)

        # Matroska has no WAV tag for big-endian float PCM. The copy must be
        # refused with a Kestrel message instead of reaching the muxer and
        # printing "No wav codec tag found".
        float_be = self.tmp / "native-f32be.aif"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i",
            "sine=frequency=440:sample_rate=44100:duration=0.5",
            "-c:a", "pcm_f32be", "-f", "aiff", str(float_be),
        ], capture_output=True, text=True,
            env=self.engine.subprocess_env())
        self.assertEqual(made.returncode, 0, made.stderr)
        for suffix in (".mka", ".mkv"):
            out = self.tmp / f"native-f32be-cut{suffix}"
            result = self.run_kestrel("trim", str(float_be), "-o", str(out),
                                      "--duration", "0.3", "--quiet")
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn("stream copy cannot put pcm_f32be audio",
                          result.stderr)
            self.assertIn("hint:", result.stderr)
            self.assertNotIn("No wav codec tag", result.stderr)
            self.assertNotIn("Traceback", result.stderr)
            self.assertFalse(out.exists())

    def test_audio_only_mpegts_trim_and_split_keep_the_requested_tone(self):
        # Audio-only MPEG-TS has no video keyframes to snap to, so trim and
        # split take the plain audio path: seek after -i and copy. That path
        # was only checked by hand; this guards the tone that lands in each
        # window and the contiguous length of every part.
        source = self.tmp / "tones.ts"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "sine=frequency=600:sample_rate=48000:duration=1",
            "-f", "lavfi", "-i", "sine=frequency=800:sample_rate=48000:duration=1",
            "-f", "lavfi", "-i", "sine=frequency=1000:sample_rate=48000:duration=1",
            "-filter_complex", "[0:a][1:a][2:a]concat=n=3:v=0:a=1[a]",
            "-map", "[a]", "-c:a", "aac", "-b:a", "96k",
            "-f", "mpegts", str(source),
        ], capture_output=True, text=True,
            env=self.engine.subprocess_env())
        self.assertEqual(made.returncode, 0, made.stderr)
        source_info = self.probe(source)
        self.assertFalse(source_info.get("video"))
        self.assertIsNotNone(source_info.get("audio"))
        # MPEG-TS duration metadata stops at the last PCR, about 0.2 s
        # before the final audio packets. Probe must report the real end or
        # split drops that tail and a late trim refuses a start that exists.
        self.assertAlmostEqual(source_info["duration"], 3.0, delta=0.06)

        def tone_at(path: Path, at: float) -> float:
            wav = path.with_name(path.name + ".tone.wav")
            decoded = subprocess.run([
                str(self.engine.path), "-hide_banner", "-loglevel", "error",
                "-y", "-i", str(path), "-vn", "-ac", "1", "-ar", "48000",
                "-f", "wav", str(wav),
            ], capture_output=True, text=True,
                env=self.engine.subprocess_env())
            self.assertEqual(decoded.returncode, 0, decoded.stderr)
            with wave.open(str(wav), "rb") as handle:
                frames = handle.getnframes()
                samples = struct.unpack(f"<{frames}h", handle.readframes(frames))
            window = samples[int(at * 48000):int((at + 0.2) * 48000)]
            crossings = sum(1 for index in range(1, len(window))
                            if window[index - 1] < 0 <= window[index])
            return crossings / 0.2

        cut = self.tmp / "tones-cut.ts"
        result = self.run_kestrel("trim", str(source), "-o", str(cut),
                                  "--start", "1.5", "--duration", "0.5",
                                  "--force", "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        cut_info = self.probe(cut)
        self.assertIsNotNone(cut_info.get("audio"))
        self.assertFalse(cut_info.get("video"))
        self.assertAlmostEqual(tone_at(cut, 0.2), 800, delta=40)

        late = self.tmp / "tones-late.ts"
        result = self.run_kestrel("trim", str(source), "-o", str(late),
                                  "--start", "2.9", "--duration", "0.1",
                                  "--force", "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertGreater(self.probe(late)["duration"], 0.05)

        outdir = self.tmp / "tone-parts"
        result = self.run_kestrel("split", str(source), "-o", str(outdir),
                                  "--parts", "3", "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        parts = sorted(outdir.glob("tones-part*.ts"))
        self.assertEqual(len(parts), 3)
        expected = [600, 800, 1000]
        total = 0.0
        for part, frequency in zip(parts, expected):
            info = self.probe(part)
            self.assertIsNotNone(info.get("audio"), part.name)
            self.assertFalse(info.get("video"), part.name)
            self.assertGreater(info["duration"], 0.7, part.name)
            self.assertLess(info["duration"], 1.3, part.name)
            self.assertAlmostEqual(tone_at(part, 0.2), frequency, delta=40,
                                   msg=part.name)
            total += info["duration"]
        self.assertAlmostEqual(total, source_info["duration"], delta=0.15)

        joined = self.tmp / "tones-joined.ts"
        result = self.run_kestrel("concat", *[str(part) for part in parts],
                                  "-o", str(joined), "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        joined_info = self.probe(joined)
        self.assertAlmostEqual(joined_info["duration"], total, delta=0.15)
        for at, frequency in ((0.2, 600), (1.2, 800), (2.2, 1000)):
            self.assertAlmostEqual(tone_at(joined, at), frequency, delta=40,
                                   msg=f"joined tone at {at}s")

    def test_audio_only_containers_choose_mp2_and_refuse_unmuxable_codecs(self):
        # MPEG-PS muxers only carry MPEG audio, PCM or AC-3, and ASF/FLV/
        # 3GP/MXF cannot hold the audio preset's Opus at all. Every
        # extension used to fall through to Opus, so the muxer failed after
        # the encode began and Kestrel showed the raw FFmpeg error. MPEG-PS
        # must pick MP2, and a container that cannot hold the requested
        # codec must be refused with a Kestrel hint before anything is
        # written.
        first = self.tmp / "container-a.wav"
        second = self.tmp / "container-b.wav"
        for path, frequency in ((first, 440), (second, 660)):
            made = subprocess.run([
                str(self.engine.path), "-hide_banner", "-loglevel", "error",
                "-y", "-f", "lavfi", "-i",
                f"sine=frequency={frequency}:sample_rate=48000:duration=0.6",
                "-c:a", "pcm_s16le", str(path),
            ], capture_output=True, text=True,
                env=self.engine.subprocess_env())
            self.assertEqual(made.returncode, 0, made.stderr)

        ps = self.tmp / "container.mpg"
        result = self.run_kestrel("convert", str(first), "-o", str(ps),
                                  "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        info = self.probe(ps)
        self.assertFalse(info.get("video"))
        self.assertEqual((info.get("audio") or {}).get("codec"), "mp2")
        self.assertAlmostEqual(info["duration"], 0.6, delta=0.08)

        cut = self.tmp / "container-cut.mpg"
        result = self.run_kestrel("trim", str(first), "-o", str(cut),
                                  "--start", "0.1", "--duration", "0.2",
                                  "--reencode", "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertAlmostEqual(self.probe(cut)["duration"], 0.2, delta=0.08)

        wrong = self.tmp / "container-opus.mpg"
        result = self.run_kestrel("convert", str(first), "-o", str(wrong),
                                  "--audio-codec", "libopus")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("cannot be stored in a .mpg file", result.stderr)
        self.assertIn("hint:", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertFalse(wrong.exists())

        refused = self.tmp / "container.wmv"
        result = self.run_kestrel("convert", str(first), "-o", str(refused),
                                  "--quiet")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("cannot write audio-only .wmv files", result.stderr)
        self.assertIn("hint:", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertFalse(refused.exists())

        joined = self.tmp / "container-joined.mpg"
        result = self.run_kestrel("concat", str(first), str(second),
                                  "-o", str(joined), "--reencode", "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        info = self.probe(joined)
        self.assertEqual((info.get("audio") or {}).get("codec"), "mp2")
        self.assertAlmostEqual(info["duration"], 1.2, delta=0.1)

        # A stream copy keeps the source codec, so an Opus file cannot become
        # an MPEG-PS file even though re-encoding it to MP2 is supported.
        opus = self.tmp / "container.opus"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error",
            "-y", "-f", "lavfi", "-i",
            "sine=frequency=330:sample_rate=48000:duration=0.6",
            "-c:a", "libopus", str(opus),
        ], capture_output=True, text=True,
            env=self.engine.subprocess_env())
        self.assertEqual(made.returncode, 0, made.stderr)

        copied = self.tmp / "container-copy.mpg"
        result = self.run_kestrel("trim", str(opus), "-o", str(copied),
                                  "--start", "0.2", "--duration", "0.3",
                                  "--quiet")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("stream copy cannot put opus audio in a .mpg file",
                      result.stderr)
        self.assertIn("hint:", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertFalse(copied.exists())

        mka = self.tmp / "container.mka"
        result = self.run_kestrel("trim", str(first), "-o", str(mka),
                                  "--start", "0.1", "--duration", "0.2",
                                  "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIsNotNone(self.probe(mka).get("audio"))

    def test_stream_copy_concat_keeps_mpegps_audio_seams_contiguous(self):
        # The concat demuxer drops each input's final packet duration unless
        # the list states it. MPEG-PS audio then overlapped by one frame at
        # every seam: three 0.336 s parts joined to only 0.96 s of valid
        # timestamps even though every sample still decoded. Probe reported
        # the join short and a late seek could be refused, so the list now
        # names each part's duration.
        source = self.tmp / "seam.mpg"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i",
            "sine=frequency=440:sample_rate=48000:duration=1.0",
            "-c:a", "mp2", "-b:a", "192k", "-f", "vob", str(source),
        ], capture_output=True, text=True,
            env=self.engine.subprocess_env())
        self.assertEqual(made.returncode, 0, made.stderr)

        outdir = self.tmp / "seam-parts"
        result = self.run_kestrel("split", str(source), "-o", str(outdir),
                                  "--parts", "3", "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        parts = sorted(outdir.glob("seam-part*.mpg"))
        self.assertEqual(len(parts), 3)
        total = 0.0
        for part in parts:
            info = self.probe(part)
            self.assertIsNotNone(info.get("audio"), part.name)
            total += info["duration"]
        self.assertAlmostEqual(total, 1.008, delta=0.04)

        joined = self.tmp / "seam-joined.mpg"
        result = self.run_kestrel("concat", *[str(part) for part in parts],
                                  "-o", str(joined), "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertAlmostEqual(self.probe(joined)["duration"], total,
                               delta=0.04)

    def test_short_ac3_mpegps_copy_reopens(self):
        # A bare `.mpg` suffix selected FFmpeg's `mpeg` muxer, which writes
        # MPEG-1 System. A short audio-only AC-3 cut left less than three
        # packs in the file; FFmpeg exited 0 but the result could not be
        # probed. Kestrel now names the vob muxer, which writes MPEG-2 PS
        # and also reads back a 0.2 s AC-3 cut.
        source = self.tmp / "short-ac3.mkv"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i",
            "sine=frequency=440:sample_rate=44100:duration=0.3",
            "-c:a", "ac3", "-f", "matroska", str(source),
        ], capture_output=True, text=True,
            env=self.engine.subprocess_env())
        self.assertEqual(made.returncode, 0, made.stderr)

        for suffix in (".mpg", ".mpeg"):
            cut = self.tmp / f"short-ac3{suffix}"
            result = self.run_kestrel("trim", str(source), "-o", str(cut),
                                      "--duration", "0.2", "--force", "--quiet")
            self.assertEqual(result.returncode, 0, result.stderr)
            info = self.probe(cut)
            self.assertEqual((info.get("audio") or {}).get("codec"), "ac3")
            self.assertAlmostEqual(info["duration"], 0.2, delta=0.08)
            decoded = subprocess.run([
                str(self.engine.path), "-hide_banner", "-loglevel", "error",
                "-y", "-i", str(cut), "-f", "null", "-",
            ], capture_output=True, text=True,
                env=self.engine.subprocess_env())
            self.assertEqual(decoded.returncode, 0, decoded.stderr)

        preview = self.run_kestrel("trim", str(source), "-o",
                                   str(self.tmp / "short-preview.mpg"),
                                   "--duration", "0.2", "--dry-run")
        self.assertEqual(preview.returncode, 0, preview.stderr)
        self.assertIn("-f vob", preview.stdout)
        self.assertFalse((self.tmp / "short-preview.mpg").exists())

    def test_stream_copy_refuses_codecs_narrow_containers_cannot_hold(self):
        # MPEG-PS holds only MPEG/AC-3/DTS/PCM audio, Ogg holds Theora plus
        # Vorbis/Opus, and MXF holds MPEG-2/DV plus PCM. Copying H.264/AAC or
        # MP2 into them used to reach the muxer and fail with a raw
        # "Could not write header" or "Unsupported codec id", creating an
        # empty output. The refusal must come from Kestrel first.
        mp4 = self.tmp / "narrow.mp4"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=24",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
            "-t", "1", "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-f", "mp4", str(mp4),
        ], capture_output=True, text=True,
            env=self.engine.subprocess_env())
        self.assertEqual(made.returncode, 0, made.stderr)

        cases = {
            "narrow.mpg": "cannot put aac audio in a .mpg file",
            "narrow.mxf": "cannot put h264 video in a .mxf file",
            "narrow.ogv": "cannot put h264 video in a .ogv file",
            "narrow.aif": "cannot put a video track in a .aif file",
            "narrow.wma": "cannot put a video track in a .wma file",
        }
        for name, message in cases.items():
            out = self.tmp / name
            result = self.run_kestrel("trim", str(mp4), "-o", str(out),
                                      "--start", "0.1", "--duration", "0.2")
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn(message, result.stderr)
            self.assertIn("hint:", result.stderr)
            self.assertNotIn("Traceback", result.stderr)
            self.assertNotIn("Could not write header", result.stderr)
            self.assertNotIn("Unsupported codec id", result.stderr)
            self.assertFalse(out.exists(), name)

        # The narrow containers still accept their own codecs.
        mpeg2 = self.tmp / "narrow-mpeg2.mpg"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=24",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
            "-t", "1", "-c:v", "mpeg2video", "-q:v", "5",
            "-c:a", "mp2", "-f", "mpeg", str(mpeg2),
        ], capture_output=True, text=True,
            env=self.engine.subprocess_env())
        self.assertEqual(made.returncode, 0, made.stderr)
        copied = self.tmp / "narrow-mpeg2-copy.mpg"
        result = self.run_kestrel("trim", str(mpeg2), "-o", str(copied),
                                  "--duration", "0.4", "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        info = self.probe(copied)
        self.assertEqual(info["video"]["codec"], "mpeg2video")
        self.assertEqual(info["audio"]["codec"], "mp2")

        mxf = self.tmp / "narrow-mpeg2.mxf"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=24",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
            "-t", "1", "-c:v", "mpeg2video", "-q:v", "5",
            "-c:a", "pcm_s16le", "-f", "mxf", str(mxf),
        ], capture_output=True, text=True,
            env=self.engine.subprocess_env())
        self.assertEqual(made.returncode, 0, made.stderr)
        copied = self.tmp / "narrow-mxf-copy.mxf"
        result = self.run_kestrel("trim", str(mxf), "-o", str(copied),
                                  "--duration", "0.4", "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        info = self.probe(copied)
        self.assertEqual(info["video"]["codec"], "mpeg2video")
        self.assertEqual(info["audio"]["codec"], "pcm_s16le")

        ogv = self.tmp / "narrow-theora.ogv"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=24",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
            "-t", "1", "-c:v", "libtheora", "-c:a", "libopus",
            "-f", "ogg", str(ogv),
        ], capture_output=True, text=True,
            env=self.engine.subprocess_env())
        self.assertEqual(made.returncode, 0, made.stderr)
        copied = self.tmp / "narrow-theora-copy.ogv"
        result = self.run_kestrel("trim", str(ogv), "-o", str(copied),
                                  "--duration", "0.4", "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        info = self.probe(copied)
        self.assertEqual(info["video"]["codec"], "theora")
        self.assertEqual(info["audio"]["codec"], "opus")

        # WMA is the native audio for ASF/WMV. The narrow-container table
        # left it out, so copying a normal .wmv to .wmv was refused as if
        # WMA could not live in its own container.
        wmv = self.tmp / "narrow-wmv2.wmv"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=24",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
            "-t", "1", "-c:v", "wmv2", "-c:a", "wmav2",
            "-f", "asf", str(wmv),
        ], capture_output=True, text=True,
            env=self.engine.subprocess_env())
        self.assertEqual(made.returncode, 0, made.stderr)
        copied = self.tmp / "narrow-wmv2-copy.wmv"
        result = self.run_kestrel("trim", str(wmv), "-o", str(copied),
                                  "--duration", "0.4", "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        info = self.probe(copied)
        self.assertEqual(info["video"]["codec"], "wmv2")
        self.assertEqual(info["audio"]["codec"], "wmav2")

        # AVI also carries WMA, even though it is not MPEG audio or PCM.
        remuxed = self.tmp / "narrow-wmv2-copy.avi"
        result = self.run_kestrel("trim", str(wmv), "-o", str(remuxed),
                                  "--duration", "0.4", "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        info = self.probe(remuxed)
        self.assertEqual(info["video"]["codec"], "wmv2")
        self.assertEqual(info["audio"]["codec"], "wmav2")

        # FLV's original sound formats are PCM and ADPCM, not just AAC/MP3.
        pcm_flv = self.tmp / "narrow-pcm.flv"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=24",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100",
            "-t", "1", "-c:v", "flv", "-c:a", "pcm_s16le",
            "-f", "flv", str(pcm_flv),
        ], capture_output=True, text=True,
            env=self.engine.subprocess_env())
        self.assertEqual(made.returncode, 0, made.stderr)
        copied = self.tmp / "narrow-pcm-copy.flv"
        result = self.run_kestrel("trim", str(pcm_flv), "-o", str(copied),
                                  "--duration", "0.4", "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        info = self.probe(copied)
        self.assertEqual(info["video"]["codec"], "flv1")
        self.assertEqual(info["audio"]["codec"], "pcm_s16le")

        # The same Theora source is refused by containers that cannot hold
        # it, instead of the mp4/ipod/3gp muxers printing a raw tag error.
        for ext in ("mp4", "m4v", "3gp"):
            rejected = self.tmp / f"narrow-theora.{ext}"
            result = self.run_kestrel("trim", str(ogv), "-o", str(rejected),
                                      "--duration", "0.3")
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn(f"cannot put theora video in a .{ext} file",
                          result.stderr)
            self.assertIn("hint:", result.stderr)
            self.assertNotIn("Could not find tag", result.stderr)
            self.assertFalse(rejected.exists())

        # VP8 is valid WebM and must not be refused by the webm policy.
        vp8 = self.tmp / "narrow-vp8.webm"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=24",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
            "-t", "0.8", "-c:v", "libvpx", "-c:a", "libopus",
            "-f", "webm", str(vp8),
        ], capture_output=True, text=True,
            env=self.engine.subprocess_env())
        self.assertEqual(made.returncode, 0, made.stderr)
        copied = self.tmp / "narrow-vp8-copy.webm"
        result = self.run_kestrel("trim", str(vp8), "-o", str(copied),
                                  "--duration", "0.4", "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.probe(copied)["video"]["codec"], "vp8")

        # A valid HEVC track plus a valid MP2 track is still not a legal ASF
        # combination. This slips past the static map, so the engine's raw
        # "Could not write header" must be translated and the temp removed.
        hevc = self.tmp / "narrow-hevc.mkv"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "testsrc2=size=256x144:rate=24",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
            "-t", "0.5", "-c:v", "libx265", "-c:a", "mp2",
            "-f", "matroska", str(hevc),
        ], capture_output=True, text=True,
            env=self.engine.subprocess_env())
        self.assertEqual(made.returncode, 0, made.stderr)
        rejected = self.tmp / "narrow-hevc.wmv"
        result = self.run_kestrel("trim", str(hevc), "-o", str(rejected),
                                  "--duration", "0.3")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("cannot hold the source codecs", result.stderr)
        self.assertIn("hint:", result.stderr)
        self.assertNotIn("Could not write header", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertFalse(rejected.exists())

        # MXF cannot take MPEG audio even when the video is valid.
        rejected = self.tmp / "narrow-mxf-mp2.mxf"
        result = self.run_kestrel("trim", str(mpeg2), "-o", str(rejected),
                                  "--duration", "0.4")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("cannot put mp2 audio in a .mxf file", result.stderr)
        self.assertIn("PCM audio", result.stderr)
        self.assertFalse(rejected.exists())

    def test_stream_copy_of_mpegps_refuses_a_windowed_cut(self):
        # MPEG-PS seeks its audio and video by different amounts. A copied
        # window used to exit 0 with the sound far ahead of the picture, so
        # both trim and split must refuse before writing anything.
        source = self.tmp / "windowed.mpg"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=24",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
            "-t", "3", "-c:v", "mpeg2video", "-q:v", "5", "-g", "24",
            "-c:a", "mp2", "-b:a", "128k", "-f", "mpeg", str(source),
        ], capture_output=True, text=True)
        self.assertEqual(made.returncode, 0, made.stderr)

        cut = self.tmp / "windowed-cut.mpg"
        result = self.run_kestrel("trim", str(source), "-o", str(cut),
                                  "--start", "1", "--duration", "0.5",
                                  "--force")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("MPEG-PS", result.stderr)
        self.assertIn("--reencode", result.stderr)
        self.assertFalse(cut.exists())

        outdir = self.tmp / "windowed-parts"
        result = self.run_kestrel("split", str(source), "-o", str(outdir),
                                  "--parts", "2", "--force")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("MPEG-PS", result.stderr)
        self.assertIn("--reencode", result.stderr)
        self.assertFalse(outdir.exists())

        # A cut from the start needs no seek, so stream copy still works;
        # re-encoding is the supported path for a real window.
        full = self.tmp / "windowed-full.mpg"
        result = self.run_kestrel("trim", str(source), "-o", str(full),
                                  "--duration", "1", "--force", "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        info = self.probe(full)
        self.assertIsNotNone(info["video"])
        self.assertIsNotNone(info["audio"])

        exact = self.tmp / "windowed-exact.mp4"
        result = self.run_kestrel("trim", str(source), "-o", str(exact),
                                  "--start", "1", "--duration", "0.5",
                                  "--reencode", "--preset", "web",
                                  "--force", "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertAlmostEqual(self.probe(exact)["duration"], 0.5, delta=0.1)

        outdir = self.tmp / "windowed-reparts"
        result = self.run_kestrel("split", str(source), "-o", str(outdir),
                                  "--parts", "2", "--reencode",
                                  "--preset", "web", "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        parts = sorted(outdir.glob("windowed-part*.mp4"))
        self.assertEqual(len(parts), 2)
        for part in parts:
            info = self.probe(part)
            self.assertIsNotNone(info["video"], part.name)
            self.assertIsNotNone(info["audio"], part.name)

    def test_literal_glob_characters_in_a_filename_are_not_expanded(self):
        named = self.tmp / "take[1].mp4"
        decoy = self.tmp / "take1.mp4"
        shutil.copy(self.sample, named)
        shutil.copy(self.sample, decoy)
        # Brackets in an existing path are part of the name, not a character
        # class that quietly selects a different file.
        result = self.run_kestrel("probe", str(named), "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["name"], "take[1].mp4")
        # A genuine pattern still expands to every match.
        result = self.run_kestrel("probe", str(self.tmp / "take*.mp4"), "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(sorted(item["name"] for item in json.loads(result.stdout)),
                         ["take1.mp4", "take[1].mp4"])

    def test_tilde_globs_expand_under_the_given_home(self):
        clips = self.tmp / "home" / "clips"
        clips.mkdir(parents=True)
        shutil.copy(self.sample, clips / "one.mp4")
        result = self.run_kestrel("probe", "~/clips/*.mp4", "--json",
                                  env={"HOME": str(self.tmp / "home")})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["name"], "one.mp4")

    def test_unknown_tilde_user_is_a_clean_error(self):
        missing = "~kestrel-no-such-user"
        cases = [
            ("probe", f"{missing}/clip.mp4"),
            ("convert", f"{missing}/clip.mp4", str(self.tmp / "out.mp4")),
            ("convert", str(self.sample), "-o", f"{missing}/out.mp4"),
            ("recipe", f"{missing}/recipe.json"),
            ("batch", f"{missing}/clips", "-o", str(self.tmp / "batch-out")),
            # An unknown command-looking token goes through implicit convert.
            (f"{missing}/clip.mp4",),
        ]
        for args in cases:
            result = self.run_kestrel(*args)
            self.assertEqual(result.returncode, 2, (args, result.stderr))
            self.assertIn("cannot expand home folder", result.stderr, args)
            self.assertIn("check the ~user name", result.stderr, args)
            self.assertNotIn("Traceback", result.stderr, args)
        doctor = self.run_kestrel(
            "doctor", env={"KESTREL_ENGINE": f"{missing}/ffmpeg"})
        self.assertEqual(doctor.returncode, 2, doctor.stderr)
        self.assertIn("cannot expand home folder", doctor.stderr)
        self.assertNotIn("Traceback", doctor.stderr)

    @unittest.skipIf(getattr(os, "geteuid", lambda: 1)() == 0,
                     "root can read a chmod 000 file")
    def test_probe_permission_error_points_at_the_input(self):
        locked = self.tmp / "locked-probe.mp4"
        shutil.copy(self.sample, locked)
        locked.chmod(0)
        try:
            result = self.run_kestrel("probe", str(locked))
        finally:
            locked.chmod(0o644)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("Permission denied", result.stderr)
        self.assertIn("readable", result.stderr)
        self.assertNotIn("output directory", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_probe_error_survives_a_non_utf8_filename(self):
        name = os.fsdecode(b"broken-\xff.mp4")
        path = self.tmp / name
        try:
            path.write_bytes(b"")
        except (OSError, UnicodeError):
            self.skipTest("this filesystem cannot store that name")
        with self.assertRaises(KestrelError) as caught:
            self.engine.probe_json(path)
        self.assertIn("cannot read", caught.exception.message)
        self.assertNotIn("codec can't decode", caught.exception.message)
        self.assertTrue(caught.exception.hint)

    def test_probe_json_is_valid_utf8_for_a_non_utf8_name(self):
        name = os.fsdecode(b"clip-\xff.mp4")
        path = self.tmp / name
        try:
            shutil.copy(self.sample, path)
        except (OSError, UnicodeError):
            self.skipTest("this filesystem cannot store that name")
        env = dict(os.environ)
        env["KESTREL_ENGINE"] = str(self.engine.path)
        env["KESTREL_PROBE"] = str(self.engine.probe_path)
        env["NO_COLOR"] = "1"
        result = subprocess.run(
            [sys.executable, str(ROOT / "bin" / "kestrel"), "probe", str(path), "--json"],
            capture_output=True, env=env, timeout=60)
        self.assertEqual(result.returncode, 0,
                         result.stderr.decode("utf-8", "replace"))
        # A lone surrogate must be written as a JSON escape, not as a raw
        # invalid byte. Text-mode capture would fail on the old output.
        self.assertNotIn(b"\xff", result.stdout)
        payload = json.loads(result.stdout.decode("utf-8"))
        self.assertEqual(payload["name"], name)

    def test_probe_streams_a_url_without_normalising_the_scheme(self):
        from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
        from functools import partial

        class QuietHandler(SimpleHTTPRequestHandler):
            def log_message(self, *args, **kwargs):
                pass

        handler = partial(QuietHandler, directory=str(self.sample.parent))
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/{self.sample.name}"
            result = self.run_kestrel("probe", url, "--json")
            self.assertEqual(result.returncode, 0, result.stderr)
            payload = json.loads(result.stdout)
            self.assertEqual(payload["path"], url)
            self.assertEqual(payload["name"], self.sample.name)
            self.assertEqual(payload["video"]["codec"], "h264")
            self.assertNotIn("http:/127.0.0.1", result.stdout)
            missing = f"http://127.0.0.1:{server.server_port}/missing.mp4"
            refused = self.run_kestrel("probe", missing)
            self.assertEqual(refused.returncode, 2, refused.stderr)
            self.assertIn("Server returned 404", refused.stderr)
            self.assertIn("URL is correct", refused.stderr)
            self.assertNotIn("complete and supported", refused.stderr)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_probe_refuses_a_malformed_url_cleanly(self):
        for url in ("http://[::1", "http://[bad]"):
            result = self.run_kestrel("probe", url, "--json")
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn("invalid URL", result.stderr)
            self.assertIn("check for a stray bracket", result.stderr)
            self.assertNotIn("Traceback", result.stderr)

    def test_probe_refuses_a_folder(self):
        result = self.run_kestrel("probe", str(self.tmp))
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("not a media file", result.stderr)
        self.assertIn("pass a media file", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_non_regular_inputs_are_refused_without_blocking(self):
        if not hasattr(os, "mkfifo"):
            self.skipTest("this platform has no named pipes")
        pipe = self.tmp / "pipe.mp4"
        os.mkfifo(pipe)
        cases = [
            ("convert", str(pipe), "-o", str(self.tmp / "pipe-out.mp4"), "--dry-run"),
            ("probe", str(pipe)),
            ("compare", str(pipe), str(self.sample)),
            ("trim", str(pipe), "-o", str(self.tmp / "pipe-trim.mp4"), "--dry-run"),
        ]
        for args in cases:
            # A regression would block on opening the FIFO; the helper timeout
            # turns that into a failed test instead of a hung suite.
            result = self.run_kestrel(*args, timeout=20)
            self.assertEqual(result.returncode, 2, (args, result.stderr))
            self.assertIn("not a media file", result.stderr, args)
            self.assertNotIn("Traceback", result.stderr, args)

    def test_force_never_replaces_a_special_output(self):
        if not hasattr(os, "mkfifo"):
            self.skipTest("this platform has no named pipes")
        pipe = self.tmp / "special-output.mp4"
        os.mkfifo(pipe)
        for command, extra in (
            ("convert", ["--preset", "mobile"]),
            ("trim", ["--start", "0", "--end", "1"]),
        ):
            result = self.run_kestrel(command, str(self.sample), *extra,
                                      "-o", str(pipe), "--force", timeout=20)
            self.assertEqual(result.returncode, 2, (command, result.stderr))
            self.assertIn("not a regular file", result.stderr, command)
            self.assertNotIn("Traceback", result.stderr, command)
            self.assertTrue(pipe.exists(), command)
            self.assertFalse(pipe.is_file(), command)

    def test_probe_reports_chapter_markers(self):
        metadata = self.tmp / "probe-chapters.txt"
        metadata.write_text(
            ";FFMETADATA1\n"
            "[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=1000\ntitle=Intro\n"
            "[CHAPTER]\nTIMEBASE=1/1000\nSTART=1000\nEND=2000\ntitle=Main\n",
            encoding="utf-8")
        chaptered = self.tmp / "probe-chapters.mp4"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(self.sample), "-i", str(metadata), "-map", "0",
            "-map_metadata", "1", "-map_chapters", "1", "-c", "copy",
            str(chaptered),
        ], capture_output=True, text=True)
        self.assertEqual(made.returncode, 0, made.stderr)
        self.assertEqual(
            len(json.loads(subprocess.run([
                str(self.engine.probe_path), "-v", "error", "-show_chapters",
                "-print_format", "json", str(chaptered),
            ], capture_output=True, text=True).stdout)["chapters"]), 2)

        reported = self.run_kestrel("probe", str(chaptered), "--json")
        self.assertEqual(reported.returncode, 0, reported.stderr)
        payload = json.loads(reported.stdout)
        self.assertEqual(payload["chapters"], 2)
        self.assertEqual(
            [(chapter["start"], chapter["title"])
             for chapter in payload["chapter_list"]],
            [(0.0, "Intro"), (1.0, "Main")])
        self.assertEqual(len(payload["video_tracks"]), 1)
        self.assertEqual(payload["video_tracks"][0]["codec"], "h264")
        self.assertEqual(len(payload["audio_tracks"]), 1)
        self.assertTrue(any(track["chapter"] for track in payload["data_tracks"]))
        human = self.run_kestrel("probe", str(chaptered))
        self.assertEqual(human.returncode, 0, human.stderr)
        self.assertIn("chapters", human.stdout)
        self.assertIn("2", human.stdout)
        self.assertNotIn("Traceback", human.stderr)

        full = self.tmp / "chapters-full.mkv"
        kept = self.run_kestrel("convert", str(chaptered), "-o", str(full),
                                "--preset", "web", "--quiet")
        self.assertEqual(kept.returncode, 0, kept.stderr)
        self.assertEqual(self.probe(full)["chapters"], 2)

        # --speed changes every chapter timestamp. Copying the table used to
        # leave markers pointing past the end of the shortened file.
        for preset, suffix in (("web", ".mkv"), ("audio", ".m4a")):
            sped = self.tmp / f"chapters-speed-{preset}{suffix}"
            result = self.run_kestrel("convert", str(chaptered), "-o",
                                      str(sped), "--preset", preset,
                                      "--speed", "2", "--json")
            self.assertEqual(result.returncode, 0, result.stderr)
            warnings = json.loads(result.stdout).get("warnings", [])
            self.assertTrue(any("--speed changes their timeline" in item
                                for item in warnings), warnings)
            self.assertEqual(self.probe(sped)["chapters"], 0, preset)

        stripped = self.tmp / "chapters-stripped.mkv"
        removed = self.run_kestrel("convert", str(chaptered), "-o", str(stripped),
                                   "--preset", "web", "--strip-metadata",
                                   "--quiet")
        self.assertEqual(removed.returncode, 0, removed.stderr)
        self.assertEqual(self.probe(stripped)["chapters"], 0)

        # A full-file stream copy is a remux, not a cut: it keeps chapters
        # while dropping the redundant MP4 chapter track that Matroska cannot
        # hold as a data stream.
        full_trim = self.tmp / "chapters-trim-full.mkv"
        kept = self.run_kestrel("trim", str(chaptered), "-o", str(full_trim),
                                "--quiet")
        self.assertEqual(kept.returncode, 0, kept.stderr)
        self.assertEqual(self.probe(full_trim)["chapters"], 2)

        windowed = self.tmp / "chapters-window.mkv"
        cut = self.run_kestrel("convert", str(chaptered), "-o", str(windowed),
                               "--start", "0.4", "--duration", "0.3",
                               "--preset", "web", "--quiet")
        self.assertEqual(cut.returncode, 0, cut.stderr)
        self.assertEqual(self.probe(windowed)["chapters"], 0)

        # Audio extraction keeps chapters in a full-file copy, but a cut
        # cannot rebase the chapter table; stale markers used to stretch the
        # reported format duration. The cut drops them and says so.
        audio_full = self.tmp / "chapters-audio-full.m4a"
        full_audio = self.run_kestrel("audio", str(chaptered), "-o",
                                      str(audio_full), "--json")
        self.assertEqual(full_audio.returncode, 0, full_audio.stderr)
        self.assertNotIn("warnings", json.loads(full_audio.stdout))
        self.assertEqual(self.probe(audio_full)["chapters"], 2)
        # FLAC cannot store chapters; a full extraction says so instead of
        # accepting and then silently dropping them in the muxer.
        audio_flac = self.tmp / "chapters-audio-full.flac"
        flac_result = self.run_kestrel("audio", str(chaptered), "-o",
                                       str(audio_flac), "--json")
        self.assertEqual(flac_result.returncode, 0, flac_result.stderr)
        flac_warnings = json.loads(flac_result.stdout).get("warnings", [])
        self.assertTrue(any("cannot store them" in item
                            for item in flac_warnings), flac_warnings)
        self.assertEqual(self.probe(audio_flac)["chapters"], 0)
        preset_flac = self.tmp / "chapters-audio-preset.flac"
        preset_full = self.run_kestrel("convert", str(chaptered), "-o",
                                       str(preset_flac), "--preset", "audio",
                                       "--json")
        self.assertEqual(preset_full.returncode, 0, preset_full.stderr)
        preset_warnings = json.loads(preset_full.stdout).get("warnings", [])
        self.assertTrue(any("cannot store them" in item
                            for item in preset_warnings), preset_warnings)
        self.assertEqual(self.probe(preset_flac)["chapters"], 0)
        audio_cut = self.tmp / "chapters-audio-cut.m4a"
        cut_audio = self.run_kestrel("audio", str(chaptered), "-o",
                                     str(audio_cut), "--start", "0.4",
                                     "--duration", "0.3", "--json")
        self.assertEqual(cut_audio.returncode, 0, cut_audio.stderr)
        audio_warnings = json.loads(cut_audio.stdout).get("warnings", [])
        self.assertTrue(any("chapter marker" in item for item in audio_warnings),
                        audio_warnings)
        audio_info = self.probe(audio_cut)
        self.assertEqual(audio_info["chapters"], 0)
        self.assertFalse(any(track["chapter"]
                             for track in audio_info["data_tracks"]))
        self.assertAlmostEqual(audio_info["duration"], 0.3, delta=0.1)
        audio_preset = self.tmp / "chapters-audio-preset.m4a"
        preset_cut = self.run_kestrel("convert", str(chaptered), "-o",
                                      str(audio_preset), "--preset", "audio",
                                      "--start", "0.4", "--duration", "0.3",
                                      "--json")
        self.assertEqual(preset_cut.returncode, 0, preset_cut.stderr)
        preset_warnings = json.loads(preset_cut.stdout).get("warnings", [])
        self.assertTrue(any("chapter marker" in item
                            for item in preset_warnings), preset_warnings)
        self.assertEqual(self.probe(audio_preset)["chapters"], 0)

        trimmed = self.tmp / "chapters-trim.mkv"
        cut = self.run_kestrel("trim", str(chaptered), "-o", str(trimmed),
                               "--start", "0.4", "--duration", "0.3", "--quiet")
        self.assertEqual(cut.returncode, 0, cut.stderr)
        self.assertEqual(self.probe(trimmed)["chapters"], 0)

        trim_json = self.run_kestrel(
            "trim", str(chaptered), "-o", str(self.tmp / "chapters-trim-json.mkv"),
            "--start", "0.4", "--duration", "0.3", "--json")
        self.assertEqual(trim_json.returncode, 0, trim_json.stderr)
        trim_warnings = json.loads(trim_json.stdout).get("warnings", [])
        self.assertTrue(any("chapter marker" in item
                            for item in trim_warnings), trim_warnings)

        video_cut = self.run_kestrel(
            "convert", str(chaptered), "-o", str(self.tmp / "chapters-video.mkv"),
            "--start", "0.4", "--duration", "0.3", "--json")
        self.assertEqual(video_cut.returncode, 0, video_cut.stderr)
        video_warnings = json.loads(video_cut.stdout).get("warnings", [])
        self.assertTrue(any("chapter marker" in item
                            for item in video_warnings), video_warnings)

        outdir = self.tmp / "chapters-parts"
        split = self.run_kestrel("split", str(chaptered), "-o", str(outdir),
                                 "--parts", "2", "--quiet")
        self.assertEqual(split.returncode, 0, split.stderr)
        parts = sorted(outdir.glob("probe-chapters-part*"))
        self.assertEqual(len(parts), 2)
        for part in parts:
            self.assertEqual(self.probe(part)["chapters"], 0)

        # Splitting is windowed, so the chapter table cannot be carried. Say
        # so instead of dropping it silently, and report it in JSON too.
        json_dir = self.tmp / "chapters-parts-json"
        split_json = self.run_kestrel("split", str(chaptered), "-o",
                                      str(json_dir), "--parts", "2", "--json")
        self.assertEqual(split_json.returncode, 0, split_json.stderr)
        payload = json.loads(split_json.stdout)
        self.assertTrue(any("chapter marker" in item
                            for item in payload.get("warnings", [])), payload)
        self.assertIn("chapter marker", split_json.stderr)

        reencode_dir = self.tmp / "chapters-parts-reencode"
        reencode = self.run_kestrel("split", str(chaptered), "-o",
                                    str(reencode_dir), "--parts", "2",
                                    "--reencode", "--preset", "web", "--json")
        self.assertEqual(reencode.returncode, 0, reencode.stderr)
        payload = json.loads(reencode.stdout)
        self.assertTrue(any("chapter marker" in item
                            for item in payload.get("warnings", [])), payload)

        # A recipe trim step runs the command quietly; its warning must still
        # reach the recipe result instead of disappearing.
        recipe_path = self.tmp / "chapters-recipe.json"
        recipe_path.write_text(json.dumps({
            "input": str(chaptered),
            "steps": [{"op": "trim", "start": "0.4", "duration": "0.3",
                       "output": str(self.tmp / "chapters-recipe.mkv")}],
        }), encoding="utf-8")
        recipe = self.run_kestrel("recipe", str(recipe_path), "--json")
        self.assertEqual(recipe.returncode, 0, recipe.stderr)
        steps = json.loads(recipe.stdout)["steps"]
        self.assertTrue(any("chapter marker" in item
                            for item in steps[0].get("warnings", [])), steps)

    def test_probe_invalid_file_hint_is_not_circular(self):
        empty = self.tmp / "empty-probe.mp4"
        empty.write_bytes(b"")
        result = self.run_kestrel("probe", str(empty))
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("Invalid data", result.stderr)
        self.assertIn("not really a media file", result.stderr)
        self.assertNotIn("try `kestrel probe`", result.stderr)

    def test_probe_error_strips_ffmpeg_component_tags(self):
        # ffprobe prefixes diagnostics with a component and heap address.
        # The one-line Kestrel error should read as a sentence; the tagged
        # form belongs only in the full log.
        probe = self.tmp / "tagged-probe"
        probe.write_text(
            "#!/bin/sh\n"
            "echo '[mov,mp4,m4a,3gp,3g2,mj2 @ 0x55d0c0ffee00] "
            "moov atom not found' >&2\n"
            "exit 1\n")
        probe.chmod(0o755)
        result = self.run_kestrel(
            "probe", str(self.sample),
            env={"KESTREL_PROBE": str(probe)})
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("cannot read", result.stderr)
        self.assertIn("moov atom not found", result.stderr)
        self.assertNotIn("[mov,mp4", result.stderr)
        self.assertNotIn("0x55d0", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_probe_refuses_structurally_malformed_metadata(self):
        probe = self.tmp / "malformed-probe"
        probe.write_text("#!/bin/sh\nprintf '%s\\n' \"$FAKE_PROBE_JSON\"\n")
        probe.chmod(0o755)
        payloads = [
            "[1, 2, 3]",
            '{"format": [], "streams": []}',
            '{"format": {}, "streams": "abc"}',
            '{"format": {}, "streams": [null]}',
            '{"format": {}, "streams": [{"codec_type": "video", "tags": []}]}',
            '{"format": {}, "streams": [{"codec_type": "video", '
            '"side_data_list": [1]}]}',
            '{"format": {}, "streams": [], "chapters": 5}',
        ]
        for payload in payloads:
            result = self.run_kestrel(
                "probe", str(self.sample), "--json",
                env={"KESTREL_PROBE": str(probe),
                     "FAKE_PROBE_JSON": payload})
            self.assertEqual(result.returncode, 2, (payload, result.stderr))
            self.assertIn("malformed metadata", result.stderr, payload)
            self.assertIn("KESTREL_PROBE", result.stderr, payload)
            self.assertNotIn("Traceback", result.stderr, payload)

    def test_probe_tolerates_wrong_scalar_types(self):
        probe = self.tmp / "scalar-probe"
        probe.write_text("#!/bin/sh\nprintf '%s\\n' \"$FAKE_PROBE_JSON\"\n")
        probe.chmod(0o755)
        cases = [
            ('{"format": {"format_name": ["mp4"]}, "streams": []}',
             ("format",), None),
            ('{"format": {"format_long_name": {"x": 1}}, "streams": []}',
             ("container",), "?"),
            ('{"format": {}, "streams": [{"codec_type": "video", '
             '"codec_name": ["h264"]}]}', ("video", "codec"), "?"),
            ('{"format": {}, "streams": [{"codec_type": "audio", '
             '"codec_name": ["aac"]}]}', ("audio", "codec"), "?"),
            ('{"format": {}, "streams": [{"codec_type": "video", '
             '"codec_name": "h264", "tags": {"language": ["en"]}}]}',
             ("video", "language"), None),
            ('{"format": {}, "streams": [{"codec_type": "video", '
             '"codec_name": "h264", "tags": null}]}',
             ("video", "rotation"), None),
            ('{"format": {}, "streams": [{"codec_type": "video", '
             '"avg_frame_rate": {"x": 1}}]}',
             ("video", "fps"), None),
        ]
        for payload, keys, expected in cases:
            result = self.run_kestrel(
                "probe", str(self.sample), "--json",
                env={"KESTREL_PROBE": str(probe),
                     "FAKE_PROBE_JSON": payload})
            self.assertEqual(result.returncode, 0, (payload, result.stderr))
            self.assertNotIn("Traceback", result.stderr, payload)
            value = json.loads(result.stdout)
            for key in keys:
                value = value[key]
            self.assertEqual(value, expected, payload)

    def test_huge_metadata_duration_does_not_crash_convert(self):
        probe = self.tmp / "huge-duration-probe"
        probe.write_text(
            "#!/bin/sh\n"
            "cat <<'JSON'\n"
            '{"format":{"duration":"1e308","size":371292,'
            '"format_name":"mov,mp4,m4a,3gp,3g2,mj2"},'
            '"streams":[{"codec_type":"video","codec_name":"h264",'
            '"width":640,"height":360,"avg_frame_rate":"30/1"}]}\n'
            "JSON\n")
        probe.chmod(0o755)
        output = self.tmp / "huge-duration.mp4"
        result = self.run_kestrel("convert", str(self.sample), "-o", str(output),
                                  "--preset", "web", "--dry-run",
                                  env={"KESTREL_PROBE": str(probe)})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertFalse(output.exists())

    def test_unreadable_config_location_is_a_clean_error(self):
        directory = self.tmp / "config-is-a-directory"
        directory.mkdir()
        env = {"KESTREL_CONFIG": str(directory)}
        shown = self.run_kestrel("config", "show", env=env)
        self.assertEqual(shown.returncode, 0, shown.stderr)
        self.assertIn("cannot read", shown.stderr)
        self.assertEqual(shown.stderr.count("cannot read"), 1, shown.stderr)
        self.assertNotIn("Traceback", shown.stderr)
        for action in (("config", "set", "preset", "web"),
                       ("config", "init")):
            result = self.run_kestrel(*action, env=env)
            self.assertNotEqual(result.returncode, 0, action)
            self.assertIn("cannot read", result.stderr, action)
            self.assertNotIn("Traceback", result.stderr, action)

    def test_config_with_infinite_number_warns_and_can_be_repaired(self):
        config = self.tmp / "infinite-config.toml"
        config.write_text("studio_port = inf\n", encoding="utf-8")
        env = {"KESTREL_CONFIG": str(config)}
        shown = self.run_kestrel("config", "show", env=env)
        self.assertEqual(shown.returncode, 0, shown.stderr)
        self.assertIn("whole number", shown.stderr)
        self.assertIn("8765", shown.stdout)
        self.assertNotIn("Traceback", shown.stderr)
        repaired = self.run_kestrel("config", "set", "workers", "3", env=env)
        self.assertEqual(repaired.returncode, 0, repaired.stderr)
        self.assertNotIn("Traceback", repaired.stderr)
        values = config.read_text(encoding="utf-8")
        self.assertIn("studio_port = 8765", values)
        self.assertIn("workers = 3", values)

    def test_config_typo_warns_but_keeps_valid_settings(self):
        config = self.tmp / "typo-config.toml"
        config.write_text(
            'preste = "web"\nworkers = 5\nquality = "small"\n'
            'output = "/tmp/alias"\n[typo]\nx = 1\n',
            encoding="utf-8")
        shown = self.run_kestrel("config", "show", "--json",
                                 env={"KESTREL_CONFIG": str(config)})
        self.assertEqual(shown.returncode, 0, shown.stderr)
        payload = json.loads(shown.stdout)
        self.assertEqual(payload["config"]["workers"], 5)
        self.assertEqual(payload["config"]["quality"], "small")
        self.assertEqual(payload["config"]["output_dir"], "/tmp/alias")
        self.assertIn("preste", shown.stderr)
        self.assertIn("did you mean 'preset'", shown.stderr)
        self.assertIn("typo", shown.stderr)
        self.assertNotIn("Traceback", shown.stderr)

    def test_one_invalid_config_value_keeps_the_other_settings(self):
        config = self.tmp / "partial-config.toml"
        config.write_text('workers = 0\nquality = "small"\n', encoding="utf-8")
        shown = self.run_kestrel("config", "show", "--json",
                                 env={"KESTREL_CONFIG": str(config)})
        self.assertEqual(shown.returncode, 0, shown.stderr)
        payload = json.loads(shown.stdout)
        self.assertEqual(payload["config"]["workers"], 2)
        self.assertEqual(payload["config"]["quality"], "small")
        self.assertIn("workers", shown.stderr)
        self.assertIn("using the default", shown.stderr)
        self.assertNotIn("Traceback", shown.stderr)

    def test_config_json_round_trip(self):
        config = self.tmp / "kestrel-config.toml"
        env = {"KESTREL_CONFIG": str(config)}
        result = self.run_kestrel("config", "set", "quality", "small", "--json", env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["key"], "quality")
        self.assertEqual(payload["value"], "small")
        shown = self.run_kestrel("config", "show", "--json", env=env)
        self.assertEqual(shown.returncode, 0, shown.stderr)
        self.assertEqual(json.loads(shown.stdout)["config"]["quality"], "small")
        single = self.run_kestrel("config", "get", "quality", "--json", env=env)
        self.assertEqual(json.loads(single.stdout)["value"], "small")
        path = self.run_kestrel("config", "path", "--json", env=env)
        self.assertEqual(json.loads(path.stdout)["path"], str(config))

    def test_config_actions_refuse_unused_words(self):
        config = self.tmp / "stray-config.toml"
        env = {"KESTREL_CONFIG": str(config)}
        for args in (("config", "show", "junk"),
                     ("config", "path", "junk"),
                     ("config", "init", "junk"),
                     ("config", "get", "quality", "extra")):
            result = self.run_kestrel(*args, env=env)
            self.assertEqual(result.returncode, 2, (args, result.stderr))
            self.assertIn("config ", result.stderr, args)
            self.assertNotIn("Traceback", result.stderr, args)
        # `config init junk` must not create a file before refusing the word.
        self.assertFalse(config.exists())
        created = self.run_kestrel("config", "init", env=env)
        self.assertEqual(created.returncode, 0, created.stderr)
        self.assertTrue(config.exists())

    def test_config_rejections_carry_a_hint(self):
        config = self.tmp / "hint-config.toml"
        env = {"KESTREL_CONFIG": str(config)}
        cases = (
            (("config", "set", "workers", "0"), "choose a whole number"),
            (("config", "set", "port", "0"), "choose a port"),
            (("config", "set", "preset", "nope"), "run `kestrel presets`"),
            (("config", "get", "nope"), "run `kestrel config get`"),
        )
        for args, hint in cases:
            result = self.run_kestrel(*args, env=env)
            self.assertEqual(result.returncode, 2, (args, result.stderr))
            self.assertIn("hint:", result.stderr, args)
            self.assertIn(hint, result.stderr, args)
            self.assertNotIn("Traceback", result.stderr, args)
        self.assertFalse(config.exists())

    def test_config_set_unknown_key_has_a_clean_message(self):
        config = self.tmp / "unknown-config.toml"
        result = self.run_kestrel("config", "set", "theme", "dark",
                                  env={"KESTREL_CONFIG": str(config)})
        self.assertEqual(result.returncode, 2)
        self.assertIn("unknown config key 'theme'", result.stderr)
        self.assertNotIn('error: "', result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_log_with_several_inputs_is_refused(self):
        first = self.tmp / "log-many-a.mp4"
        second = self.tmp / "log-many-b.mp4"
        shutil.copy(self.sample, first)
        shutil.copy(self.sample, second)
        log = self.tmp / "log-many.json"
        outdir = self.tmp / "log-many-out"
        result = self.run_kestrel(
            "convert", str(first), str(second), "--outdir", str(outdir),
            "--log", str(log), "--duration", "0.2", "--dry-run")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("--log records one run", result.stderr)
        self.assertIn("kestrel batch", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertFalse(log.exists())
        self.assertFalse(outdir.exists())

    def test_log_destination_is_checked_before_encoding(self):
        folder = self.tmp / "log-folder"
        folder.mkdir()
        output = self.tmp / "log-out.mp4"
        result = self.run_kestrel("convert", str(self.sample), "-o", str(output),
                                  "--log", str(folder), "--dry-run")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("log path is a folder", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertFalse(output.exists())

        parent_file = self.tmp / "log-parent"
        parent_file.write_text("not a folder")
        result = self.run_kestrel("convert", str(self.sample), "-o", str(output),
                                  "--log", str(parent_file / "run.json"), "--dry-run")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("log folder is a file", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

        logs = self.tmp / "logs"
        result = self.run_kestrel("convert", str(self.sample), "-o", str(output),
                                  "--log", str(logs / "dry.json"), "--dry-run",
                                  "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(logs.exists())
        result = self.run_kestrel("convert", str(self.sample), "-o", str(output),
                                  "--log", str(logs / "run.json"), "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(output.exists())
        record = json.loads((logs / "run.json").read_text())
        self.assertEqual(record["output"], str(output))

    def test_log_destination_refuses_a_pipe(self):
        if not hasattr(os, "mkfifo"):
            self.skipTest("this platform has no named pipes")
        fifo = self.tmp / "run-log.fifo"
        os.mkfifo(fifo)
        output = self.tmp / "log-fifo-out.mp4"
        result = self.run_kestrel("convert", str(self.sample), "-o", str(output),
                                  "--log", str(fifo), "--dry-run")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("log path is not a regular file", result.stderr)
        self.assertIn("choose a file name", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertFalse(output.exists())

    def test_log_destination_refuses_a_dangling_symlink(self):
        link = self.tmp / "run-log.json"
        target = self.tmp / "missing-log-target.json"
        try:
            os.symlink(target, link)
        except (OSError, NotImplementedError):
            self.skipTest("this platform cannot create symlinks")
        output = self.tmp / "log-link-out.mp4"
        result = self.run_kestrel("convert", str(self.sample), "-o", str(output),
                                  "--log", str(link), "--dry-run")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("log path is not a regular file", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertFalse(target.exists())
        self.assertFalse(output.exists())

    def test_dry_run_json_is_machine_readable(self):
        sample = str(self.sample)
        cases = [
            ("convert", sample, "-o", str(self.tmp / "dry.mp4")),
            ("trim", sample, "-o", str(self.tmp / "dry-trim.mp4"), "--duration", "0.2"),
            ("gif", sample, "-o", str(self.tmp / "dry.gif"), "--duration", "0.2"),
            ("thumb", sample, "-o", str(self.tmp / "dry.jpg")),
            ("audio", sample, "-o", str(self.tmp / "dry.m4a")),
            ("concat", sample, sample, "-o", str(self.tmp / "dry-join.mp4")),
            ("batch", sample, "-o", str(self.tmp / "dry-batch")),
        ]
        for args in cases:
            result = self.run_kestrel(*args, "--dry-run", "--json")
            self.assertEqual(result.returncode, 0, (args, result.stderr))
            try:
                json.loads(result.stdout)
            except json.JSONDecodeError as exc:
                self.fail(f"{args[0]} --dry-run --json printed non-JSON: {exc}: {result.stdout[:120]}")

    def test_dry_run_does_not_create_output_folders(self):
        root = self.tmp / "dry-side-effects"
        watch_in = self.tmp / "dry-watch-in"
        watch_in.mkdir()
        shutil.copy(self.sample, watch_in / "clip.mp4")
        cases = [
            ("convert", str(self.sample), "-o", str(root / "convert" / "out.mp4"),
             "-p", "web"),
            ("trim", str(self.sample), "-o", str(root / "trim" / "out.mp4"),
             "--duration", "0.2"),
            ("gif", str(self.sample), "-o", str(root / "gif" / "out.gif"),
             "--duration", "0.2"),
            ("thumb", str(self.sample), "-o", str(root / "thumb" / "out.jpg")),
            ("audio", str(self.sample), "-o", str(root / "audio" / "out.m4a")),
            ("concat", str(self.sample), str(self.sample),
             "-o", str(root / "concat" / "out.mp4")),
            ("batch", str(self.sample), "-o", str(root / "batch")),
            ("watch", str(watch_in), "-o", str(root / "watch"), "--once"),
        ]
        for args in cases:
            result = self.run_kestrel(*args, "--dry-run")
            self.assertEqual(result.returncode, 0, (args, result.stderr))
            self.assertFalse(root.exists(), args)
            self.assertNotIn("Traceback", result.stderr, args)

        blocker = self.tmp / "dry-blocker"
        blocker.write_text("not a folder")
        blockers = [
            ("convert", str(self.sample), "-o", str(blocker / "out.mp4"),
             "-p", "web"),
            ("trim", str(self.sample), "-o", str(blocker / "out.mp4"),
             "--duration", "0.2"),
            ("gif", str(self.sample), "-o", str(blocker / "out.gif"),
             "--duration", "0.2"),
            ("thumb", str(self.sample), "-o", str(blocker / "out.jpg")),
            ("audio", str(self.sample), "-o", str(blocker / "out.m4a")),
            ("concat", str(self.sample), str(self.sample),
             "-o", str(blocker / "out.mp4")),
            ("batch", str(self.sample), "-o", str(blocker)),
            ("watch", str(watch_in), "-o", str(blocker), "--once"),
        ]
        for args in blockers:
            result = self.run_kestrel(*args, "--dry-run")
            self.assertEqual(result.returncode, 2, (args, result.stderr))
            self.assertIn("not a folder", result.stderr, args)
            self.assertNotIn("Traceback", result.stderr, args)

        nested = [
            ("convert", str(self.sample), "-o", str(blocker / "sub" / "out.mp4"),
             "-p", "web"),
            ("trim", str(self.sample), "-o", str(blocker / "sub" / "out.mp4"),
             "--duration", "0.2"),
            ("gif", str(self.sample), "-o", str(blocker / "sub" / "out.gif"),
             "--duration", "0.2"),
            ("thumb", str(self.sample), "-o", str(blocker / "sub" / "out.jpg")),
            ("audio", str(self.sample), "-o", str(blocker / "sub" / "out.m4a")),
            ("concat", str(self.sample), str(self.sample),
             "-o", str(blocker / "sub" / "out.mp4")),
            ("batch", str(self.sample), "-o", str(blocker / "sub")),
            ("watch", str(watch_in), "-o", str(blocker / "sub"), "--once"),
        ]
        for args in nested:
            result = self.run_kestrel(*args, "--dry-run")
            self.assertEqual(result.returncode, 2, (args, result.stderr))
            self.assertIn("not a folder", result.stderr, args)
            self.assertNotIn("Traceback", result.stderr, args)

        broken = self.tmp / "dry-broken-link"
        try:
            os.symlink(self.tmp / "missing-target", broken)
        except (OSError, NotImplementedError):
            return
        linked = [
            ("convert", str(self.sample), "-o", str(broken / "out.mp4"),
             "-p", "web"),
            ("trim", str(self.sample), "-o", str(broken / "out.mp4"),
             "--duration", "0.2"),
            ("batch", str(self.sample), "-o", str(broken)),
            ("watch", str(watch_in), "-o", str(broken), "--once"),
        ]
        for args in linked:
            result = self.run_kestrel(*args, "--dry-run")
            self.assertEqual(result.returncode, 2, (args, result.stderr))
            self.assertIn("not a folder", result.stderr, args)
            self.assertNotIn("Traceback", result.stderr, args)
            self.assertFalse(broken.exists(), args)

    def test_trailing_slash_output_creates_a_folder(self):
        root = self.tmp / "slash-output"
        sample = str(self.sample)
        cases = [
            ("convert", (sample, "-o", str(root / "convert") + "/", "-p", "web"),
             "sample-kestrel.mp4"),
            ("trim", (sample, "-o", str(root / "trim") + "/", "--duration", "0.2"),
             "sample-trim.mp4"),
            ("gif", (sample, "-o", str(root / "gif") + "/", "--duration", "0.2"),
             "sample.gif"),
            ("thumb", (sample, "-o", str(root / "thumb") + "/"), "sample-thumb.jpg"),
            ("audio", (sample, "-o", str(root / "audio") + "/", "--duration", "0.2"),
             "sample.m4a"),
            ("concat", (sample, sample, "-o", str(root / "concat") + "/"),
             "concat.mp4"),
        ]
        for command, args, name in cases:
            result = self.run_kestrel(command, *args)
            self.assertEqual(result.returncode, 0, (command, result.stderr))
            self.assertTrue((root / command / name).is_file(),
                            (command, sorted(p.name for p in root.rglob("*"))))
            self.assertNotIn("Traceback", result.stderr, command)

        pair = root / "pair"
        pair.mkdir()
        shutil.copy(self.sample, pair / "a.mp4")
        shutil.copy(self.sample, pair / "b.mp4")
        multi = root / "multi"
        result = self.run_kestrel("convert", str(pair / "a.mp4"),
                                  str(pair / "b.mp4"), "-o", str(multi) + "/",
                                  "-p", "mobile")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((multi / "a-kestrel.mp4").is_file())
        self.assertTrue((multi / "b-kestrel.mp4").is_file())

        dry = root / "dry"
        result = self.run_kestrel("convert", sample, "-o", str(dry) + "/",
                                  "-p", "web", "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(dry.exists())

    def test_speed_progress_uses_the_shorter_output(self):
        result = self.run_kestrel("convert", str(self.sample),
                                  "-o", str(self.tmp / "speed-progress.mp4"),
                                  "-p", "web", "--speed", "2",
                                  "--progress", "plain")
        self.assertEqual(result.returncode, 0, result.stderr)
        percentages = [float(value) for value in
                       re.findall(r"(\d+(?:\.\d+)?)%", result.stderr)]
        self.assertTrue(percentages, result.stderr)
        self.assertGreater(percentages[-1], 60.0, percentages)

    def test_explain_json_works_anywhere(self):
        command = ("-i", "in.mov", "-c:v", "libx264", "out.mp4")
        first = self.run_kestrel("explain", "--json", "--", *command)
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertIn("summary", json.loads(first.stdout))
        last = self.run_kestrel("explain", "--", *command, "--json")
        self.assertEqual(last.returncode, 0, last.stderr)
        self.assertIn("summary", json.loads(last.stdout))

    def test_explain_keeps_kestrel_flags_out_of_the_command(self):
        command = ("-i", "in.mov", "-c:v", "libx264", "out.mp4")
        result = self.run_kestrel("explain", "--no-color", "--", *command)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("H.264", result.stdout)
        self.assertNotIn("--no-color", result.stdout)
        self.assertNotIn("Passed through to the engine", result.stdout)
        verbose = self.run_kestrel("explain", "--", *command, "--verbose")
        self.assertEqual(verbose.returncode, 0, verbose.stderr)
        self.assertNotIn("--verbose", verbose.stdout)

    def test_explain_refuses_unparseable_quotes_cleanly(self):
        for text in ("ffmpeg -i 'unterminated", "ffmpeg -i \\"):
            result = self.run_kestrel("explain", "--", text)
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn("cannot parse the ffmpeg command", result.stderr)
            self.assertIn("check the quotes and backslashes", result.stderr)
            self.assertNotIn("Traceback", result.stderr)
        valid = self.run_kestrel(
            "explain", "--",
            "ffmpeg -i in.mp4 -c:v libx264 -crf 23 out.mp4")
        self.assertEqual(valid.returncode, 0, valid.stderr)
        self.assertIn("H.264", valid.stdout)

    def test_explain_notices_value_less_flags(self):
        def warnings(*command):
            result = self.run_kestrel("explain", "--json", "--", *command)
            self.assertEqual(result.returncode, 0, result.stderr)
            return [item["message"] for item in json.loads(result.stdout)["warnings"]]

        video = warnings("-i", "in.mp4", "-vn", "-vf", "scale=1280:-2", "out.mp4")
        self.assertTrue(any("drops video" in message for message in video), video)
        audio = warnings("-i", "in.mp4", "-an", "-af", "volume=2", "out.mp4")
        self.assertTrue(any("drops audio" in message for message in audio), audio)
        looped = "-loop", "1", "-i", "cover.png", "-i", "song.mp3", "out.mp4"
        self.assertTrue(any("encode forever" in message
                            for message in warnings(*looped)))
        stopped = "-loop", "1", "-i", "cover.png", "-shortest", "-i", "song.mp3", "out.mp4"
        self.assertFalse(any("encode forever" in message
                             for message in warnings(*stopped)))
        gif_loop = warnings("-i", "in.mp4", "-loop", "1", "out.gif")
        self.assertFalse(any("encode forever" in message
                             for message in gif_loop), gif_loop)

    def test_explain_flags_an_output_that_replaces_an_input(self):
        def warnings(*command):
            result = self.run_kestrel("explain", "--json", "--", *command)
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)["warnings"]

        same = warnings("-y", "-i", "clip.mp4", "-c:v", "libx264", "clip.mp4")
        self.assertTrue(any("both an input and an output" in item["message"]
                            for item in same), same)
        self.assertTrue(any(item["level"] == "danger" for item in same), same)
        # A different spelling of the same path is still the same file.
        relative = warnings("-i", "clips/a.mp4", "-c", "copy", "./clips/a.mp4")
        self.assertTrue(any("both an input and an output" in item["message"]
                            for item in relative), relative)
        # Separate files, streams and URLs are not collisions.
        for command in (("-i", "in.mp4", "out.mp4"),
                        ("-i", "-", "out.mp4"),
                        ("-i", "https://example.com/in.mp4", "-c", "copy",
                         "https://example.com/out.mp4")):
            self.assertFalse(any("both an input and an output" in item["message"]
                                 for item in warnings(*command)), command)

    def test_explain_keeps_option_values_out_of_the_outputs(self):
        command = ("-sseof", "-3", "-i", "in.mp4",
                   "-filter:v:0", "scale=1280:-2",
                   "-force_key_frames", "expr:gte(t,n_forced*2)",
                   "-c:v:0", "libx264", "out.mp4")
        result = self.run_kestrel("explain", "--json", "--", *command)
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(data["outputs"], ["out.mp4"])
        flags = [row["flag"] for row in data["options"]]
        self.assertIn("-sseof", flags)
        self.assertIn("-force_key_frames", flags)
        self.assertIn("-filter:v:0", flags)
        self.assertNotIn("expr:gte(t,n_forced*2)", data["outputs"])

    def test_explain_learns_which_engine_options_take_a_value(self):
        # Each of these options consumes its argument in FFmpeg. Treating the
        # argument as a positional used to print "make_zero, out.mp4" as two
        # outputs and to hide the option's real meaning.
        cases = (
            ("-avoid_negative_ts", "make_zero"),
            ("-fflags", "+genpts"),
            ("-flags", "+global_header"),
            ("-max_interleave_delta", "0"),
            ("-xerror", "1"),
            ("-a53cc", "1"),
        )
        for flag, value in cases:
            result = self.run_kestrel(
                "explain", "--json", "--", "-i", "in.mp4", flag, value,
                "out.mp4")
            self.assertEqual(result.returncode, 0, (flag, result.stderr))
            data = json.loads(result.stdout)
            self.assertEqual(data["outputs"], ["out.mp4"], flag)
            self.assertIn(flag, [row["flag"] for row in data["options"]], flag)
            self.assertNotIn(value, data["outputs"], flag)

        # A value-less global flag must still not eat the input that follows.
        result = self.run_kestrel(
            "explain", "--json", "--", "-hide_banner", "-y", "-i", "in.mp4",
            "-fflags", "+genpts", "out.mp4")
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(data["inputs"], ["in.mp4"])
        self.assertEqual(data["outputs"], ["out.mp4"])

    def test_presets_and_completion(self):
        catalogue = self.run_kestrel("presets", "--json")
        self.assertEqual(catalogue.returncode, 0, catalogue.stderr)
        data = json.loads(catalogue.stdout)
        self.assertIn("social", data)
        self.assertIn("web", data)
        bash = self.run_kestrel("completion", "bash")
        self.assertEqual(bash.returncode, 0)
        self.assertIn("complete -F _kestrel kestrel", bash.stdout)

    def test_invalid_preset_and_quality_are_clean_errors(self):
        bad = self.run_kestrel("presets", "nope")
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn("unknown preset", bad.stderr)
        self.assertNotIn("Traceback", bad.stderr)
        bad = self.run_kestrel("batch", str(self.sample), "-o", str(self.tmp / "bad-preset"),
                               "-p", "nope")
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn("unknown preset", bad.stderr)
        self.assertNotIn("Traceback", bad.stderr)
        recipe = self.tmp / "bad-quality.json"
        recipe.write_text(json.dumps({
            "input": str(self.sample),
            "steps": [{"op": "convert", "preset": "web", "quality": "amazing",
                       "output": str(self.tmp / "never.mp4")}],
        }))
        bad = self.run_kestrel("recipe", str(recipe), "--dry-run")
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn("unknown quality", bad.stderr)
        self.assertNotIn("Traceback", bad.stderr)
        recipe = self.tmp / "bad-op.json"
        recipe.write_text(json.dumps({"steps": [{"op": "bogus"}]}))
        bad = self.run_kestrel("recipe", str(recipe), "--dry-run")
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn("unknown op 'bogus'", bad.stderr)
        self.assertNotIn("Traceback", bad.stderr)

        # A misspelled option is refused instead of silently running with the
        # default, which would look like the recipe worked.
        recipe = self.tmp / "typo-field.json"
        recipe.write_text(json.dumps({
            "input": str(self.sample),
            "steps": [{"op": "convert", "preset": "web", "resoluton": "720p",
                       "output": str(self.tmp / "typo.mp4")}],
        }))
        bad = self.run_kestrel("recipe", str(recipe), "--dry-run")
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn("unknown convert field 'resoluton'", bad.stderr)
        self.assertNotIn("Traceback", bad.stderr)

    def test_recipe_field_types_are_clean_errors(self):
        cases = [
            ("vars", {"vars": [1], "steps": [{"op": "convert"}]}),
            ("recipe-input", {"input": 5, "steps": [{"op": "convert"}]}),
            ("steps", {"steps": "nope"}),
            ("step-input", {"steps": [{"op": "convert", "input": 5}]}),
            ("step-output", {"steps": [{"op": "convert", "input": str(self.sample),
                                       "output": 5}]}),
            ("codec", {"input": str(self.sample),
                       "steps": [{"op": "convert", "codec": ["x"]}]}),
            ("audio-codec", {"input": str(self.sample),
                             "steps": [{"op": "convert", "audio_codec": 5}]}),
            ("resolution", {"input": str(self.sample),
                            "steps": [{"op": "convert", "resolution": 1080}]}),
            ("crf", {"input": str(self.sample),
                     "steps": [{"op": "convert", "crf": ["x"]}]}),
            ("metadata", {"input": str(self.sample),
                          "steps": [{"op": "convert", "metadata": [5]}]}),
            ("audio-bitrate", {"input": str(self.sample),
                               "steps": [{"op": "audio", "bitrate": 5}]}),
            ("channels", {"input": str(self.sample),
                          "steps": [{"op": "audio", "channels": "abc"}]}),
            ("subtitle", {"input": str(self.sample),
                          "steps": [{"op": "convert", "subtitle_file": 5}]}),
            ("engine-arg", {"input": str(self.sample),
                            "steps": [{"op": "engine", "args": [{"x": 1}],
                                       "output": str(self.tmp / "bad-engine.mp4")}]}),
        ]
        for name, payload in cases:
            recipe = self.tmp / f"bad-type-{name}.json"
            recipe.write_text(json.dumps(payload))
            result = self.run_kestrel("recipe", str(recipe), "--dry-run")
            self.assertNotEqual(result.returncode, 0, name)
            self.assertNotIn("Traceback", result.stderr, name)
            self.assertIn("kestrel: error", result.stderr, name)
            self.assertIn("hint:", result.stderr, name)

    def test_recipe_accepts_numbers_where_the_cli_takes_text(self):
        # A JSON number for a time, size or bitrate is natural. It used to be
        # passed to the engine as a Python int, which crashed while printing
        # the dry-run command (`audio target_bitrate: 123`).
        recipe = self.tmp / "numeric-text.json"
        recipe.write_text(json.dumps({
            "input": str(self.sample),
            "steps": [
                {"op": "trim", "start": 0.1, "duration": 0.4,
                 "copy": False, "preset": "mobile",
                 "output": str(self.tmp / "numeric-trim.mp4")},
                {"op": "audio", "input": str(self.tmp / "numeric-trim.mp4"),
                 "target_bitrate": 123,
                 "output": str(self.tmp / "numeric-audio.m4a")},
                {"op": "thumb", "input": str(self.tmp / "numeric-trim.mp4"),
                 "grid": 4, "output": str(self.tmp / "numeric-grid.jpg")},
            ],
        }))
        result = self.run_kestrel("recipe", str(recipe), "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("-b:a 123", result.stdout)
        self.assertIn("tile=2x2", result.stdout)
        self.assertNotIn("Traceback", result.stderr)

        # Booleans and non-finite numbers are not text settings. They must be
        # refused with a hint instead of becoming 1 or infinity in Python.
        bad = self.tmp / "numeric-bool.json"
        bad.write_text(json.dumps({
            "input": str(self.sample),
            "steps": [{"op": "convert", "start": True,
                       "output": str(self.tmp / "numeric-bool.mp4")}],
        }))
        rejected = self.run_kestrel("recipe", str(bad), "--dry-run")
        self.assertEqual(rejected.returncode, 2, rejected.stderr)
        self.assertIn("`start` must be a string or number", rejected.stderr)
        self.assertIn("hint:", rejected.stderr)
        self.assertNotIn("Traceback", rejected.stderr)

        infinite = self.tmp / "numeric-infinite.json"
        infinite.write_text(
            '{"input": "%s", "steps": [{"op": "gif", "duration": 1e400, '
            '"output": "%s"}]}' % (self.sample, self.tmp / "numeric-inf.gif"))
        rejected = self.run_kestrel("recipe", str(infinite), "--dry-run")
        self.assertEqual(rejected.returncode, 2, rejected.stderr)
        self.assertIn("not a finite number", rejected.stderr)
        self.assertNotIn("Traceback", rejected.stderr)

        # Text conversion keeps every significant digit instead of rounding a
        # long timestamp or fractional size to six digits.
        from kestrel.recipe import _step_text
        self.assertEqual(_step_text({"x": 123.456789}, 1, "x"), "123.456789")
        self.assertEqual(_step_text({"x": 128.0}, 1, "x"), "128")

    def test_recipe_type_rejections_explain_the_format(self):
        cases = (
            ({"input": str(self.sample),
              "steps": [{"op": "convert", "output": "x.mp4",
                         "faststart": "yes"}]},
             "use true or false without quotes"),
            ({"input": str(self.sample), "steps": [42]},
             "use a JSON object with an op"),
            ({"input": str(self.sample),
              "steps": [{"op": "engine", "output": "x.mp4", "args": "x"}]},
             "use a JSON list of strings or numbers"),
            ({"input": str(self.sample),
              "steps": [{"op": "engine", "output": "x.mp4", "args": []}]},
             "give the engine command a flag"),
            ({"input": str(self.sample),
              "steps": [{"op": "engine", "args": ["-version"]}]},
             "add an `output` file path"),
            ({"steps": [{"op": "convert", "input": "definitely-gone.mp4"}]},
             "check the path relative to the recipe"),
        )
        for index, (payload, hint) in enumerate(cases):
            recipe = self.tmp / f"bad-shape-{index}.json"
            recipe.write_text(json.dumps(payload))
            result = self.run_kestrel("recipe", str(recipe), "--dry-run")
            self.assertEqual(result.returncode, 2, (index, result.stderr))
            self.assertIn("hint:", result.stderr, index)
            self.assertIn(hint, result.stderr, index)
            self.assertNotIn("Traceback", result.stderr, index)

    def test_recipe_refuses_absurd_json_integers_cleanly(self):
        recipe = self.tmp / "huge-int.json"
        recipe.write_text('{"steps":[{"op":"engine","args":['
                          + "9" * 5000 + '],"output":"out.mp4"}]}')
        result = self.run_kestrel("recipe", str(recipe), "--dry-run")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("number that is too large", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_trim_copy_with_start_respects_duration(self):
        out = self.tmp / "cut-start.mp4"
        result = self.run_kestrel("trim", str(self.sample), "-o", str(out),
                                  "--start", "0.4", "--duration", "0.3")
        self.assertEqual(result.returncode, 0, result.stderr)
        duration = self.probe(out)["duration"]
        # Regression: `make_zero` used to expose the keyframe pre-roll and
        # stretch a 0.3s cut into most of the remaining clip.
        self.assertGreater(duration, 0.2)
        self.assertLess(duration, 0.5)

    def test_trim_copy_reports_keyframe_preroll_and_reencode_is_exact(self):
        sparse = self.sparse_clip("preroll-trim.mp4")
        out = self.tmp / "preroll-cut.mp4"
        result = self.run_kestrel("trim", str(sparse), "-o", str(out),
                                  "--start", "1", "--duration", "0.5")
        self.assertEqual(result.returncode, 0, result.stderr)
        combined = result.stdout + result.stderr
        self.assertIn("earlier keyframe", combined)
        self.assertIn("--reencode", combined)
        self.assertGreater(self.probe(out)["duration"], 1.4)

        # JSON callers get the same warning, plus the actual and requested
        # lengths, instead of having to diff the file themselves.
        json_out = self.tmp / "preroll-cut-json.mp4"
        result = self.run_kestrel("trim", str(sparse), "-o", str(json_out),
                                  "--start", "1", "--duration", "0.5", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertAlmostEqual(payload["requested_duration"], 0.5, delta=0.01)
        self.assertGreater(payload["duration"], 1.4)
        self.assertGreater(payload["preroll"], 0.9)
        self.assertTrue(payload["warnings"], payload)
        self.assertIn("keyframe", payload["warnings"][0])

        # --reencode is the exact path, so it must not carry the warning.
        exact = self.tmp / "preroll-exact.mp4"
        result = self.run_kestrel("trim", str(sparse), "-o", str(exact),
                                  "--start", "1", "--duration", "0.5",
                                  "--reencode", "--preset", "web")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("earlier keyframe", result.stdout + result.stderr)
        self.assertAlmostEqual(self.probe(exact)["duration"], 0.5, delta=0.1)

    def test_trim_copy_without_start_keeps_the_first_frame(self):
        out = self.tmp / "cut-duration.mp4"
        result = self.run_kestrel("trim", str(self.sample), "-o", str(out),
                                  "--duration", "0.5", "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        # Regression: `make_zero` with an input-side `-t` dropped frame zero
        # and padded the cut to 0.533s for a 0.5s request.
        self.assertEqual(self.first_video_fingerprint(out),
                         self.first_video_fingerprint(self.sample))
        self.assertLess(self.probe(out)["duration"], 0.525)

    def test_trim_copy_stops_at_requested_end_after_keyframe_preroll(self):
        sparse = self.sparse_clip("sparse-trim.mp4")
        out = self.tmp / "sparse-cut.mkv"
        result = self.run_kestrel("trim", str(sparse), "-o", str(out),
                                  "--start", "1", "--duration", "0.5", "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        info = self.probe(out)
        # The cut starts at the only keyframe (0s) and therefore includes
        # one second of pre-roll, but it must stop at 1.5s, not run to the
        # end of the 2s source as Matroska's default timestamp handling did.
        self.assertGreater(info["duration"], 1.4)
        self.assertLess(info["duration"], 1.7)
        self.assertEqual(info["chapters"], 0)
        self.assertEqual(self.first_video_fingerprint(out),
                         self.first_video_fingerprint(sparse))
        packets = subprocess.run([
            str(self.engine.probe_path), "-v", "error", "-select_streams",
            "v:0", "-show_entries", "packet=pts_time", "-of", "csv=p=0",
            str(out),
        ], capture_output=True, text=True)
        self.assertEqual(packets.returncode, 0, packets.stderr)
        self.assertGreaterEqual(float(packets.stdout.splitlines()[0]), 0.0)

    def test_split_copy_refuses_more_parts_than_keyframes(self):
        outdir = self.tmp / "too-many-parts"
        refused = self.run_kestrel("split", str(self.sample), "-o", str(outdir),
                                   "--every", "0.05", "--quiet")
        self.assertEqual(refused.returncode, 2, refused.stderr)
        self.assertIn("20 parts", refused.stderr)
        self.assertIn("keyframe", refused.stderr)
        self.assertIn("enough for at most", refused.stderr)
        self.assertIn("--reencode", refused.stderr)
        self.assertNotIn("Traceback", refused.stderr)
        self.assertFalse(outdir.exists())

    def test_audio_cuts_respect_the_window_and_flac_is_honest(self):
        opus = self.tmp / "tone.opus"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=2",
            "-c:a", "libopus", "-b:a", "96k", str(opus),
        ], capture_output=True, text=True)
        self.assertEqual(made.returncode, 0, made.stderr)

        # Seeking before the input used to land on an Ogg page boundary and
        # turn a 1s cut into 1.5s of sound.
        cut = self.tmp / "tone-cut.opus"
        result = self.run_kestrel("trim", str(opus), "-o", str(cut),
                                  "--start", "0.5", "--duration", "1",
                                  "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertAlmostEqual(self.probe(cut)["duration"], 1.0, delta=0.1)

        outdir = self.tmp / "tone-parts"
        result = self.run_kestrel("split", str(opus), "-o", str(outdir),
                                  "--parts", "2", "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        for part in sorted(outdir.glob("tone-part*.opus")):
            self.assertAlmostEqual(self.probe(part)["duration"], 1.0,
                                   delta=0.12)

        extracted = self.tmp / "tone-audio.opus"
        result = self.run_kestrel("audio", str(opus), "-o", str(extracted),
                                  "--start", "0.5", "--duration", "1",
                                  "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertAlmostEqual(self.probe(extracted)["duration"], 1.0,
                               delta=0.1)

        converted = self.tmp / "tone-convert.opus"
        result = self.run_kestrel("convert", str(opus), "-o", str(converted),
                                  "--preset", "audio", "--start", "0.5",
                                  "--duration", "1", "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertAlmostEqual(self.probe(converted)["duration"], 1.0,
                               delta=0.1)

        # FLAC's muxer keeps the source total-sample count when packets are
        # copied, so a stream-copy cut would report the original length.
        flac = self.tmp / "tone.flac"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=2",
            "-c:a", "flac", str(flac),
        ], capture_output=True, text=True)
        self.assertEqual(made.returncode, 0, made.stderr)
        refused = self.tmp / "tone-cut.flac"
        result = self.run_kestrel("trim", str(flac), "-o", str(refused),
                                  "--start", "0.5", "--duration", "1")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("FLAC", result.stderr)
        self.assertIn("lossless", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertFalse(refused.exists())

        refused_dir = self.tmp / "flac-parts"
        result = self.run_kestrel("split", str(flac), "-o", str(refused_dir),
                                  "--parts", "2")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("FLAC", result.stderr)
        self.assertFalse(refused_dir.exists())

        # Re-encoding FLAC is lossless and produces a truthful header.
        result = self.run_kestrel("trim", str(flac), "-o", str(refused),
                                  "--start", "0.5", "--duration", "1",
                                  "--reencode", "--preset", "audio",
                                  "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertAlmostEqual(self.probe(refused)["duration"], 1.0,
                               delta=0.15)

    def test_cover_art_does_not_block_audio_edits(self):
        audio = self.tmp / "cover-base.m4a"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=2",
            "-c:a", "aac", "-b:a", "96k", str(audio),
        ], capture_output=True, text=True)
        self.assertEqual(made.returncode, 0, made.stderr)
        cover = self.tmp / "cover.jpg"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "color=c=red:s=320x320", "-frames:v", "1",
            str(cover),
        ], capture_output=True, text=True)
        self.assertEqual(made.returncode, 0, made.stderr)
        covered = self.tmp / "covered.m4a"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(audio), "-i", str(cover), "-map", "0:a", "-map", "1:v",
            "-c", "copy", "-disposition:v", "attached_pic", str(covered),
        ], capture_output=True, text=True)
        self.assertEqual(made.returncode, 0, made.stderr)
        info = self.probe(covered)
        self.assertTrue(info["video"]["attached_pic"])
        self.assertIsInstance(info["video"]["index"], int)
        self.assertEqual(info["compatibility"]["score"], 100)

        outdir = self.tmp / "cover-parts"
        split = self.run_kestrel("split", str(covered), "-o", str(outdir),
                                 "--parts", "2", "--quiet")
        self.assertEqual(split.returncode, 0, split.stderr)
        parts = sorted(outdir.glob("covered-part*.m4a"))
        self.assertEqual(len(parts), 2)
        for part in parts:
            info = self.probe(part)
            self.assertTrue(info["video"]["attached_pic"])
            self.assertAlmostEqual(info["duration"], 1.0, delta=0.15)

        cut = self.tmp / "covered-cut.m4a"
        trimmed = self.run_kestrel("trim", str(covered), "-o", str(cut),
                                   "--start", "0.4", "--duration", "0.8",
                                   "--quiet")
        self.assertEqual(trimmed.returncode, 0, trimmed.stderr)
        info = self.probe(cut)
        self.assertTrue(info["video"]["attached_pic"])
        self.assertAlmostEqual(info["duration"], 0.8, delta=0.15)

        # Joining an episode with cover art and one without used to fail in
        # the muxer; the joined audio keeps one copy of the artwork.
        joined = self.tmp / "cover-joined.m4a"
        result = self.run_kestrel("concat", str(covered), str(audio),
                                  "-o", str(joined), "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        info = self.probe(joined)
        self.assertTrue(info["video"]["attached_pic"])
        self.assertAlmostEqual(info["duration"], 4.0, delta=0.2)

        stripped_join = self.tmp / "cover-joined-strip.m4a"
        result = self.run_kestrel("concat", str(covered), str(audio),
                                  "-o", str(stripped_join),
                                  "--strip-metadata", "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.probe(stripped_join)["video"])

        reencoded = self.tmp / "cover-joined-re.m4a"
        result = self.run_kestrel("concat", str(covered), str(audio),
                                  "-o", str(reencoded), "--reencode",
                                  "--preset", "audio", "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        info = self.probe(reencoded)
        self.assertTrue(info["video"]["attached_pic"])
        self.assertAlmostEqual(info["duration"], 4.0, delta=0.2)

        # Re-encoding parts is audio work too, and must not lose the artwork.
        encoded_parts = self.tmp / "cover-parts-re"
        result = self.run_kestrel("split", str(covered), "-o",
                                  str(encoded_parts), "--parts", "2",
                                  "--reencode", "--preset", "audio", "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        parts = sorted(encoded_parts.glob("covered-part*.m4a"))
        self.assertEqual(len(parts), 2)
        for part in parts:
            info = self.probe(part)
            self.assertTrue(info["video"]["attached_pic"])
            self.assertAlmostEqual(info["duration"], 1.0, delta=0.15)

        # Automatic preset selection sees an audio file, and converting an
        # album keeps its cover; --strip-metadata is the explicit way to
        # drop it.
        converted = self.tmp / "covered-convert.m4a"
        result = self.run_kestrel("convert", str(covered), "-o",
                                  str(converted), "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        info = self.probe(converted)
        self.assertTrue(info["video"]["attached_pic"])
        self.assertAlmostEqual(info["duration"], 2.0, delta=0.2)

        stripped = self.tmp / "covered-stripped.m4a"
        result = self.run_kestrel("convert", str(covered), "-o", str(stripped),
                                  "--preset", "audio", "--strip-metadata",
                                  "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.probe(stripped)["video"])

        # FLAC can hold the picture, so converting to it keeps the artwork.
        flac = self.tmp / "covered.flac"
        result = self.run_kestrel("convert", str(covered), "-o", str(flac),
                                  "--preset", "audio", "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.probe(flac)["video"]["attached_pic"])

        # A container that cannot store the artwork must not get a bogus
        # one-frame video track; the sound is kept and the loss is announced.
        moved = self.tmp / "covered-cut.mkv"
        result = self.run_kestrel("trim", str(covered), "-o", str(moved),
                                  "--start", "0.4", "--duration", "0.8")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("cover art", result.stdout)
        info = self.probe(moved)
        self.assertFalse(info["video"])
        self.assertAlmostEqual(info["duration"], 0.8, delta=0.15)

        # The same loss belongs in --json and in a dry-run preview; a quiet
        # script must not have to scrape stderr to learn the artwork went.
        moved_json = self.tmp / "covered-cut-json.mkv"
        result = self.run_kestrel("trim", str(covered), "-o", str(moved_json),
                                  "--start", "0.4", "--duration", "0.8",
                                  "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertTrue(any("cover art" in item
                            for item in payload.get("warnings", [])), payload)

        preview = self.run_kestrel(
            "trim", str(covered), "-o", str(self.tmp / "covered-cut-dry.mkv"),
            "--start", "0.4", "--duration", "0.8", "--dry-run", "--json")
        self.assertEqual(preview.returncode, 0, preview.stderr)
        preview_payload = json.loads(preview.stdout)
        self.assertTrue(any("cover art" in item
                            for item in preview_payload.get("warnings", [])),
                        preview_payload)

        # Album art can be pulled out as an image, while commands that need a
        # timed picture refuse it with a useful hint instead of a raw error.
        art = self.tmp / "cover-art.jpg"
        result = self.run_kestrel("thumb", str(covered), "-o", str(art),
                                  "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        art_info = self.probe(art)
        self.assertEqual((art_info["video"]["width"],
                          art_info["video"]["height"]), (480, 480))

        animated = self.tmp / "cover.gif"
        result = self.run_kestrel("gif", str(covered), "-o", str(animated),
                                  "--quiet")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("cover art", result.stderr)
        self.assertIn("thumb", result.stderr)

        # A still-image request on an album extracts the artwork, matching
        # `thumb` and plain FFmpeg instead of failing after an empty seek.
        cover_preset = self.tmp / "cover-preset.jpg"
        result = self.run_kestrel("convert", str(covered), "-o",
                                  str(cover_preset), "--preset", "thumbnail",
                                  "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        preset_info = self.probe(cover_preset)
        self.assertEqual((preset_info["video"]["width"],
                          preset_info["video"]["height"]), (320, 320))

        auto_cover = self.tmp / "cover-auto.jpg"
        result = self.run_kestrel("convert", str(covered), "-o",
                                  str(auto_cover), "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        auto_info = self.probe(auto_cover)
        self.assertEqual((auto_info["video"]["width"],
                          auto_info["video"]["height"]), (320, 320))

        refused_gif = self.tmp / "cover-preset.gif"
        result = self.run_kestrel("convert", str(covered), "-o",
                                  str(refused_gif), "--preset", "gif")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("cover art", result.stderr)
        self.assertIn("thumb", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertFalse(refused_gif.exists())
        self.assertFalse(animated.exists())

        # A video preset cannot turn one artwork packet into a timed picture.
        # It used to plan a transcode and fail with a muxer tag error that
        # blamed the container.
        refused_video = self.tmp / "cover-preset.mp4"
        for extra in ((), ("--no-audio",)):
            result = self.run_kestrel("convert", str(covered), "-o",
                                      str(refused_video), "--preset", "web",
                                      *extra)
            self.assertEqual(result.returncode, 2,
                             (extra, result.stdout + result.stderr))
            self.assertIn("only embedded cover art", result.stderr, extra)
            self.assertIn("thumb", result.stderr, extra)
            self.assertIn("audio preset", result.stderr, extra)
            self.assertNotIn("Traceback", result.stderr, extra)
            self.assertNotIn("could not be stored", result.stderr, extra)
            self.assertFalse(refused_video.exists(), extra)

        result = self.run_kestrel("compare", str(covered), str(covered),
                                  "--quiet")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("cover art", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

        human = self.run_kestrel("probe", str(covered))
        self.assertEqual(human.returncode, 0, human.stderr)
        self.assertIn("cover art", human.stdout)

    def test_window_cuts_keep_font_attachments_in_matroska(self):
        base = self.tmp / "attach-base.mkv"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=24:duration=3",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=3",
            "-c:v", "libx264", "-preset", "ultrafast", "-g", "2",
            "-keyint_min", "2", "-sc_threshold", "0",
            "-c:a", "aac", "-b:a", "96k", "-shortest", str(base),
        ], capture_output=True, text=True)
        self.assertEqual(made.returncode, 0, made.stderr)
        font = self.tmp / "font.ttf"
        payload = b"KESTREL-FONT-SENTINEL\n"
        font.write_bytes(payload)
        source = self.tmp / "attach-source.mkv"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(base), "-attach", str(font),
            "-metadata:s:t:0", "mimetype=application/x-truetype-font",
            "-metadata:s:t:0", "filename=font.ttf", "-c", "copy", str(source),
        ], capture_output=True, text=True)
        self.assertEqual(made.returncode, 0, made.stderr)

        info = self.probe(source)
        self.assertEqual(info["attachments"], 1)
        self.assertEqual(info["attachment_tracks"][0]["filename"], "font.ttf")
        self.assertEqual(info["attachment_tracks"][0]["size"], len(payload))
        human = self.run_kestrel("probe", str(source))
        self.assertEqual(human.returncode, 0, human.stderr)
        self.assertIn("attachments 1", human.stdout)

        def assert_attachment(path: Path) -> None:
            found = self.probe(path)
            self.assertEqual(found["attachments"], 1, str(path))
            self.assertEqual(found["attachment_tracks"][0]["filename"],
                             "font.ttf")
            dumped = self.tmp / f"dumped-{path.stem}.ttf"
            result = subprocess.run([
                str(self.engine.path), "-hide_banner", "-loglevel", "error",
                "-dump_attachment:t:0", str(dumped), "-i", str(path),
                "-f", "null", "-",
            ], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(dumped.read_bytes(), payload)

        # A full or time-windowed remux into Matroska keeps the attachment
        # bytes, not only the stream stub.
        full = self.tmp / "attach-full.mkv"
        result = self.run_kestrel("trim", str(source), "-o", str(full),
                                  "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        assert_attachment(full)

        cut = self.tmp / "attach-cut.mkv"
        result = self.run_kestrel("trim", str(source), "-o", str(cut),
                                  "--start", "1", "--duration", "1",
                                  "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        assert_attachment(cut)
        self.assertAlmostEqual(self.probe(cut)["duration"], 1.0, delta=0.15)

        parts = self.tmp / "attach-parts"
        result = self.run_kestrel("split", str(source), "-o", str(parts),
                                  "--parts", "2", "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        pieces = sorted(parts.glob("attach-source-part*.mkv"))
        self.assertEqual(len(pieces), 2)
        for piece in pieces:
            assert_attachment(piece)

        # MP4 cannot carry a TTF attachment. It used to fail in the muxer
        # on a full remux and silently drop the file on a cut; both now keep
        # the picture and sound, drop the attachment and say so.
        mp4 = self.tmp / "attach-full.mp4"
        result = self.run_kestrel("trim", str(source), "-o", str(mp4))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("attached", result.stdout)
        self.assertIn("fonts", result.stdout)
        self.assertEqual(self.probe(mp4)["attachments"], 0)

        cut_mp4 = self.tmp / "attach-cut.mp4"
        result = self.run_kestrel("trim", str(source), "-o", str(cut_mp4),
                                  "--start", "1", "--duration", "1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("attached", result.stdout)
        self.assertEqual(self.probe(cut_mp4)["attachments"], 0)
        self.assertAlmostEqual(self.probe(cut_mp4)["duration"], 1.0,
                               delta=0.15)
        self.assertNotIn("Traceback", result.stderr)

        cut_json = self.tmp / "attach-cut-json.mp4"
        result = self.run_kestrel("trim", str(source), "-o", str(cut_json),
                                  "--start", "1", "--duration", "1", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertTrue(any("attached file" in item
                            for item in payload.get("warnings", [])), payload)

    def test_stream_copy_repackages_text_subtitles(self):
        captions = self.tmp / "subs.srt"
        captions.write_text(
            "1\n00:00:00,500 --> 00:00:00,900\nBefore window\n\n"
            "2\n00:00:01,200 --> 00:00:01,800\nInside window\n\n"
            "3\n00:00:02,200 --> 00:00:02,700\nAfter window\n",
            encoding="utf-8")
        source = self.tmp / "subs-source.mkv"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=24:duration=3",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=3",
            "-i", str(captions), "-map", "0:v", "-map", "1:a", "-map", "2:s",
            "-c:v", "libx264", "-preset", "ultrafast", "-g", "2",
            "-keyint_min", "2", "-sc_threshold", "0",
            "-c:a", "aac", "-b:a", "96k", "-c:s", "srt", "-shortest",
            str(source),
        ], capture_output=True, text=True)
        self.assertEqual(made.returncode, 0, made.stderr)
        self.assertEqual(self.probe(source)["subtitle_tracks"][0]["codec"],
                         "subrip")

        def subtitle_text(path: Path) -> str:
            out = self.tmp / f"text-{path.stem}.srt"
            result = subprocess.run([
                str(self.engine.path), "-hide_banner", "-loglevel", "error",
                "-y", "-i", str(path), "-map", "0:s:0", str(out),
            ], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            return out.read_text(encoding="utf-8")

        # A windowed cut into Matroska keeps SubRip untouched, and cues that
        # fall outside the window are dropped rather than leaking into the cut.
        cut_mkv = self.tmp / "subs-cut.mkv"
        result = self.run_kestrel("trim", str(source), "-o", str(cut_mkv),
                                  "--start", "1", "--duration", "1",
                                  "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.probe(cut_mkv)["subtitle_tracks"][0]["codec"],
                         "subrip")
        cut_text = subtitle_text(cut_mkv)
        self.assertIn("Inside window", cut_text)
        self.assertNotIn("Before window", cut_text)
        self.assertNotIn("After window", cut_text)

        # MP4 cannot store SubRip.  Repackaging would make FFmpeg's subtitle
        # re-encoder read past --to, emitting later cues and a subtitle track
        # longer than the picture, so the windowed cut is refused instead.
        cut_mp4 = self.tmp / "subs-cut.mp4"
        result = self.run_kestrel("trim", str(source), "-o", str(cut_mp4),
                                  "--start", "1", "--duration", "1")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("windowed stream copy cannot retime", result.stderr)
        self.assertIn(".mkv", result.stderr)
        self.assertIn("--burn-subtitles", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertFalse(cut_mp4.exists())

        # A whole-file remux has no window to retime, so the same text is
        # repackaged as mov_text and every cue survives.
        full = self.tmp / "subs-full.mp4"
        result = self.run_kestrel("trim", str(source), "-o", str(full),
                                  "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.probe(full)["subtitle_tracks"][0]["codec"],
                         "mov_text")
        full_text = subtitle_text(full)
        for line in ("Before window", "Inside window", "After window"):
            self.assertIn(line, full_text)

        # The reverse conversion is refused for a windowed cut too, whether
        # the source container is MP4 or Matroska.
        back_cut = self.tmp / "subs-back-cut.mkv"
        result = self.run_kestrel("trim", str(full), "-o", str(back_cut),
                                  "--start", "0.5", "--duration", "1")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("windowed stream copy cannot retime", result.stderr)
        self.assertIn(".mp4", result.stderr)
        self.assertFalse(back_cut.exists())

        # Matroska cannot copy mov_text; a full remux repackages it as SubRip.
        back = self.tmp / "subs-back.mkv"
        result = self.run_kestrel("trim", str(full), "-o", str(back),
                                  "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.probe(back)["subtitle_tracks"][0]["codec"],
                         "subrip")
        back_text = subtitle_text(back)
        for line in ("Before window", "Inside window", "After window"):
            self.assertIn(line, back_text)

        # A stream-copy join has no window to retime, so both directions are
        # still repackaged and every cue from every segment survives.
        joined_mp4 = self.tmp / "subs-join.mp4"
        result = self.run_kestrel("concat", str(source), str(source),
                                  "-o", str(joined_mp4), "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            self.probe(joined_mp4)["subtitle_tracks"][0]["codec"], "mov_text")
        joined_text = subtitle_text(joined_mp4)
        self.assertEqual(joined_text.count("Inside window"), 2)

        joined_mkv = self.tmp / "subs-join.mkv"
        result = self.run_kestrel("concat", str(full), str(full),
                                  "-o", str(joined_mkv), "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            self.probe(joined_mkv)["subtitle_tracks"][0]["codec"], "subrip")
        joined_back_text = subtitle_text(joined_mkv)
        self.assertEqual(joined_back_text.count("Inside window"), 2)

        # AVI cannot carry text subtitles; refuse cleanly and point at MKV
        # or burning instead of letting the muxer print a codec error.
        refused = self.tmp / "subs.avi"
        result = self.run_kestrel("trim", str(source), "-o", str(refused),
                                  "--start", "1", "--duration", "1")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("text subtitles", result.stderr)
        self.assertIn(".mkv", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertFalse(refused.exists())

        dry = self.run_kestrel("trim", str(source), "-o",
                               str(self.tmp / "subs-dry.mkv"),
                               "--start", "1", "--duration", "1", "--dry-run")
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertIn("-c copy", dry.stdout)
        self.assertNotIn("-c:s", dry.stdout)

        refused_dry = self.run_kestrel(
            "trim", str(source), "-o", str(self.tmp / "subs-dry.mp4"),
            "--start", "1", "--duration", "1", "--dry-run")
        self.assertEqual(refused_dry.returncode, 2, refused_dry.stderr)
        self.assertIn("windowed stream copy cannot retime", refused_dry.stderr)

        full_dry = self.run_kestrel("trim", str(source), "-o",
                                    str(self.tmp / "subs-full-dry.mp4"),
                                    "--dry-run")
        self.assertEqual(full_dry.returncode, 0, full_dry.stderr)
        self.assertIn("-c:s:0 mov_text", full_dry.stdout)

    def test_convert_keeps_subtitles_and_names_dropped_tracks(self):
        captions = self.tmp / "convert-subs.srt"
        captions.write_text(
            "1\n00:00:00,500 --> 00:00:00,900\nBefore window\n\n"
            "2\n00:00:01,200 --> 00:00:01,800\nInside window\n\n"
            "3\n00:00:02,200 --> 00:00:02,700\nAfter window\n",
            encoding="utf-8")
        font = self.tmp / "convert-font.ttf"
        font.write_bytes(b"FONT-SENTINEL\n")
        source = self.tmp / "convert-source.mkv"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=24:duration=3",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=3",
            "-i", str(captions), "-map", "0:v", "-map", "1:a", "-map", "2:s",
            "-c:v", "libx264", "-preset", "ultrafast", "-g", "2",
            "-keyint_min", "2", "-sc_threshold", "0",
            "-c:a", "aac", "-b:a", "96k", "-c:s", "srt", "-shortest",
            "-attach", str(font),
            "-metadata:s:t:0", "mimetype=application/x-truetype-font",
            "-metadata:s:t:0", "filename=font.ttf", str(source),
        ], capture_output=True, text=True)
        self.assertEqual(made.returncode, 0, made.stderr)
        self.assertEqual(self.probe(source)["attachments"], 1)

        def subtitle_text(path: Path) -> str:
            out = self.tmp / f"convert-text-{path.stem}.srt"
            result = subprocess.run([
                str(self.engine.path), "-hide_banner", "-loglevel", "error",
                "-y", "-i", str(path), "-map", "0:s:0", str(out),
            ], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            return out.read_text(encoding="utf-8")

        # A full-file conversion keeps text subtitles and reports the
        # attachment that MP4 cannot store instead of losing it silently.
        full_mp4 = self.tmp / "convert-full.mp4"
        result = self.run_kestrel("convert", str(source), "-o", str(full_mp4),
                                  "--preset", "web", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertTrue(any("attached file" in item
                            for item in payload.get("warnings", [])))
        self.assertIn("attached file", result.stderr)
        info = self.probe(full_mp4)
        self.assertEqual(info["subtitle_tracks"][0]["codec"], "mov_text")
        self.assertEqual(info["attachments"], 0)
        text = subtitle_text(full_mp4)
        self.assertEqual(text.count("-->"), 3)

        # Matroska output keeps both the SubRip track untouched and the
        # attachment payload byte for byte.
        full_mkv = self.tmp / "convert-full.mkv"
        result = self.run_kestrel("convert", str(source), "-o", str(full_mkv),
                                  "--preset", "web", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertNotIn("warnings", payload)
        info = self.probe(full_mkv)
        self.assertEqual(info["subtitle_tracks"][0]["codec"], "subrip")
        self.assertEqual(info["attachments"], 1)
        self.assertEqual(subtitle_text(full_mkv).count("-->"), 3)
        dumped = self.tmp / "convert-dumped.ttf"
        dump = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "quiet", "-y",
            "-dump_attachment:t:0", str(dumped), "-i", str(full_mkv),
            "-f", "null", "-",
        ], capture_output=True, text=True)
        self.assertEqual(dump.returncode, 0, dump.stderr)
        self.assertEqual(dumped.read_bytes(), font.read_bytes())

        # A windowed cross-container conversion cannot retime subtitles, so
        # it drops them with a warning that names the safer options.
        cut = self.tmp / "convert-cut.mp4"
        result = self.run_kestrel("convert", str(source), "-o", str(cut),
                                  "--preset", "web", "--start", "1",
                                  "--duration", "1", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        warnings = payload.get("warnings", [])
        self.assertTrue(any("subtitle tracks will be dropped" in item
                            for item in warnings), warnings)
        self.assertTrue(any("--burn-subtitles" in item for item in warnings),
                        warnings)
        self.assertIn("subtitle tracks will be dropped", result.stderr)
        info = self.probe(cut)
        self.assertEqual(info["subtitle_tracks"], [])
        self.assertEqual(info["attachments"], 0)
        self.assertAlmostEqual(info["duration"], 1.0, delta=0.15)

        # The same window into Matroska stores both codecs natively, so the
        # tracks are copied and no warning is needed.
        cut_mkv = self.tmp / "convert-cut.mkv"
        result = self.run_kestrel("convert", str(source), "-o", str(cut_mkv),
                                  "--preset", "web", "--start", "1",
                                  "--duration", "1", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertNotIn("warnings", payload)
        info = self.probe(cut_mkv)
        self.assertEqual(info["subtitle_tracks"][0]["codec"], "subrip")
        self.assertEqual(info["attachments"], 1)

        # Target sizing rebuilds the second pass; the stream maps and copy
        # codec must survive that rebuild.
        dry = self.run_kestrel("convert", str(source), "-o",
                               str(self.tmp / "convert-target.mkv"),
                               "--preset", "web", "--target-size", "1M",
                               "--dry-run")
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertIn("-map '0:s?'", dry.stdout)
        self.assertIn("-c:s copy", dry.stdout)
        self.assertIn("-map '0:t?'", dry.stdout)
        self.assertIn("-c:t copy", dry.stdout)

        # A recipe convert step goes through build_plan directly, so it must
        # print and expose the same warnings as a plain convert run.
        recipe_path = self.tmp / "convert-warning-recipe.json"
        recipe_out = self.tmp / "convert-warning-recipe.mp4"
        recipe_path.write_text(json.dumps({
            "name": "warn",
            "steps": [{"op": "convert", "input": str(source),
                       "output": str(recipe_out), "preset": "web"}],
        }), encoding="utf-8")
        recipe = self.run_kestrel("recipe", str(recipe_path))
        self.assertEqual(recipe.returncode, 0, recipe.stderr)
        self.assertIn("attached file", recipe.stdout)
        recipe = self.run_kestrel("recipe", str(recipe_path), "--json")
        self.assertEqual(recipe.returncode, 0, recipe.stderr)
        steps = json.loads(recipe.stdout)["steps"]
        self.assertTrue(any("attached file" in item
                            for item in steps[0].get("warnings", [])), steps)

        # trim --reencode goes through the same planner, so its JSON result
        # names the same dropped tracks instead of losing them silently.
        reencoded = self.tmp / "convert-trim.mp4"
        result = self.run_kestrel("trim", str(source), "-o", str(reencoded),
                                  "--start", "1", "--duration", "1",
                                  "--reencode", "--preset", "web", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        warnings = payload.get("warnings", [])
        self.assertTrue(any("subtitle tracks will be dropped" in item
                            for item in warnings), warnings)
        self.assertTrue(any("attached file" in item for item in warnings),
                        warnings)
        self.assertEqual(self.probe(reencoded)["subtitle_tracks"], [])

    def test_convert_names_extra_video_and_stale_data_tracks(self):
        two_video = self.tmp / "convert-two-video.mkv"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=24:duration=1",
            "-f", "lavfi", "-i", "testsrc=size=160x120:rate=24:duration=1",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=1",
            "-map", "0:v", "-map", "1:v", "-map", "2:a",
            "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
            "-b:a", "96k", "-shortest", str(two_video),
        ], capture_output=True, text=True)
        self.assertEqual(made.returncode, 0, made.stderr)
        source = self.probe(two_video)
        self.assertEqual(len(source["video_tracks"]), 2)
        human = self.run_kestrel("probe", str(two_video))
        self.assertEqual(human.returncode, 0, human.stderr)
        self.assertIn("2 video tracks", human.stdout)

        converted = self.tmp / "convert-two-video.mp4"
        result = self.run_kestrel("convert", str(two_video), "-o",
                                  str(converted), "--preset", "web", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        warnings = json.loads(result.stdout).get("warnings", [])
        self.assertTrue(any("2 video tracks" in item for item in warnings),
                        warnings)
        self.assertTrue(any("1 will be dropped" in item for item in warnings),
                        warnings)
        self.assertEqual(len(self.probe(converted)["video_tracks"]), 1)

        # A chapter track is metadata, not a timed data track: converting a
        # chaptered, timecoded MP4 keeps the chapters but names the single
        # stale timecode track it cannot carry.
        metadata = self.tmp / "convert-data-chapters.txt"
        metadata.write_text(
            ";FFMETADATA1\n"
            "[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=1000\ntitle=Intro\n"
            "[CHAPTER]\nTIMEBASE=1/1000\nSTART=1000\nEND=2000\ntitle=Main\n",
            encoding="utf-8")
        timecoded = self.tmp / "convert-timecode.mp4"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(self.sample), "-f", "ffmetadata", "-i", str(metadata),
            "-map", "0", "-map_metadata", "1", "-map_chapters", "1",
            "-c", "copy", "-timecode", "01:00:00:00", str(timecoded),
        ], capture_output=True, text=True)
        self.assertEqual(made.returncode, 0, made.stderr)
        source = self.probe(timecoded)
        self.assertEqual(source["chapters"], 2)
        self.assertEqual(sum(1 for track in source["data_tracks"]
                             if track["chapter"]), 1)
        self.assertEqual(sum(1 for track in source["data_tracks"]
                             if not track["chapter"]), 1)

        remuxed = self.tmp / "convert-timecode.mkv"
        result = self.run_kestrel("convert", str(timecoded), "-o", str(remuxed),
                                  "--preset", "web", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        warnings = json.loads(result.stdout).get("warnings", [])
        data_warnings = [item for item in warnings if "data track" in item]
        self.assertEqual(len(data_warnings), 1, warnings)
        self.assertIn("1 data track", data_warnings[0])
        info = self.probe(remuxed)
        self.assertEqual(info["chapters"], 2)
        self.assertEqual(info["data_tracks"], [])

    def test_split_copy_refuses_sparse_keyframes_and_reencode_works(self):
        sparse = self.sparse_clip("sparse-split.mp4")
        outdir = self.tmp / "sparse-parts"
        refused = self.run_kestrel("split", str(sparse), "-o", str(outdir),
                                   "--parts", "2", "--quiet")
        self.assertEqual(refused.returncode, 2, refused.stderr)
        self.assertIn("keyframe", refused.stderr)
        self.assertIn("--reencode", refused.stderr)
        self.assertNotIn("Traceback", refused.stderr)
        self.assertFalse(outdir.exists())

        encoded = self.run_kestrel("split", str(sparse), "-o", str(outdir),
                                   "--parts", "2", "--reencode", "--preset",
                                   "web", "--quiet")
        self.assertEqual(encoded.returncode, 0, encoded.stderr)
        for name in ("sparse-split-part001.mp4", "sparse-split-part002.mp4"):
            duration = self.probe(outdir / name)["duration"]
            self.assertAlmostEqual(duration, 1.0, delta=0.15)

    def test_trim_and_split_refuse_unretimeable_data_tracks(self):
        timecode = self.tmp / "window-timecode.mp4"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(self.sample), "-timecode", "01:00:00:00", "-c", "copy",
            str(timecode),
        ], capture_output=True, text=True)
        self.assertEqual(made.returncode, 0, made.stderr)
        raw = subprocess.run([
            str(self.engine.probe_path), "-v", "error", "-show_streams",
            "-of", "json", str(timecode),
        ], capture_output=True, text=True)
        self.assertEqual(raw.returncode, 0, raw.stderr)
        self.assertIn("data", [stream.get("codec_type")
                               for stream in json.loads(raw.stdout)["streams"]])

        cut = self.tmp / "window-timecode-cut.mkv"
        refused = self.run_kestrel("trim", str(timecode), "-o", str(cut),
                                   "--start", "0.2", "--duration", "0.2")
        self.assertEqual(refused.returncode, 2, refused.stderr)
        self.assertIn("data track", refused.stderr)
        self.assertIn("--reencode", refused.stderr)
        self.assertNotIn("Traceback", refused.stderr)
        self.assertFalse(cut.exists())

        outdir = self.tmp / "window-timecode-parts"
        refused = self.run_kestrel("split", str(timecode), "-o", str(outdir),
                                   "--parts", "2", "--quiet")
        self.assertEqual(refused.returncode, 2, refused.stderr)
        self.assertIn("data track", refused.stderr)
        self.assertIn("--reencode", refused.stderr)
        self.assertNotIn("Traceback", refused.stderr)
        self.assertFalse(outdir.exists())

    def test_split_keeps_subtitle_cues_whole(self):
        captions = self.tmp / "split-cues.srt"
        captions.write_text(
            "1\n00:00:00,500 --> 00:00:00,900\nBefore\n\n"
            "2\n00:00:01,200 --> 00:00:01,800\nMiddle\n\n"
            "3\n00:00:02,200 --> 00:00:02,700\nAfter\n",
            encoding="utf-8")
        source = self.tmp / "split-cues.mkv"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=24:duration=3",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=3",
            "-i", str(captions), "-map", "0:v", "-map", "1:a", "-map", "2:s",
            "-c:v", "libx264", "-preset", "ultrafast", "-g", "2",
            "-keyint_min", "2", "-sc_threshold", "0",
            "-c:a", "aac", "-b:a", "96k", "-c:s", "srt", "-shortest",
            str(source),
        ], capture_output=True, text=True)
        self.assertEqual(made.returncode, 0, made.stderr)

        def subtitle_text(path: Path) -> str:
            out = self.tmp / f"split-cues-{path.stem}.srt"
            extracted = subprocess.run([
                str(self.engine.path), "-hide_banner", "-loglevel", "error",
                "-y", "-i", str(path), "-map", "0:s:0", str(out),
            ], capture_output=True, text=True)
            self.assertEqual(extracted.returncode, 0, extracted.stderr)
            return out.read_text(encoding="utf-8")

        # The equal-parts boundary falls inside the middle cue. Copying that
        # packet whole used to stretch part 1, so concatenating the parts
        # skipped video. The boundary must move to a keyframe outside it.
        outdir = self.tmp / "split-cues-parts"
        result = self.run_kestrel("split", str(source), "-o", str(outdir),
                                  "--parts", "2", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        warnings = payload.get("warnings", [])
        self.assertTrue(any("subtitle cue" in item and "stays whole" in item
                            for item in warnings), warnings)
        parts = sorted(outdir.glob("split-cues-part*.mkv"))
        self.assertEqual(len(parts), 2)
        origin = self.timeline_origin(source)
        cue_start, cue_end = 1.2 - origin, 1.8 - origin
        boundary = payload["outputs"][1]["start"]
        self.assertFalse(cue_start < boundary < cue_end, boundary)
        self.assertIn("Before", subtitle_text(parts[0]))
        self.assertNotIn("Middle", subtitle_text(parts[0]))
        self.assertIn("Middle", subtitle_text(parts[1]))
        self.assertIn("After", subtitle_text(parts[1]))

        joined = self.tmp / "split-cues-joined.mkv"
        result = self.run_kestrel("concat", str(parts[0]), str(parts[1]),
                                  "-o", str(joined), "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        # A cue crossing the boundary used to stretch part 1 by half a
        # second, which made the join skip the first half-second of part 2.
        self.assertAlmostEqual(self.probe(joined)["duration"],
                               self.probe(source)["duration"], delta=0.2)

        # Re-encoding can choose any boundary, so it uses the nearest cue
        # edge and reports the move instead of leaving an overlapping cue.
        encoded_dir = self.tmp / "split-cues-reencoded"
        result = self.run_kestrel("split", str(source), "-o", str(encoded_dir),
                                  "--parts", "2", "--reencode", "--preset",
                                  "web", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        warnings = payload.get("warnings", [])
        self.assertTrue(any("subtitle cue" in item and "stays whole" in item
                            for item in warnings), warnings)
        encoded_boundary = payload["outputs"][1]["start"]
        self.assertFalse(cue_start < encoded_boundary < cue_end, encoded_boundary)

    def test_split_copy_parts_are_contiguous_keyframes_in_matroska(self):
        source = self.tmp / "dense-split.mkv"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(self.sample), "-map", "0", "-c", "copy", str(source),
        ], capture_output=True, text=True)
        self.assertEqual(made.returncode, 0, made.stderr)
        outdir = self.tmp / "dense-parts"
        result = self.run_kestrel("split", str(source), "-o", str(outdir),
                                  "--parts", "2", "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        parts = sorted(outdir.glob("dense-split-part*.mkv"))
        self.assertEqual(len(parts), 2)
        durations = [self.probe(part)["duration"] for part in parts]
        for value in durations:
            self.assertGreater(value, 0.4)
            self.assertLess(value, 0.6)
        self.assertEqual(sum(self.video_frame_count(part) for part in parts),
                         self.video_frame_count(source))
        self.assertEqual([self.probe(part)["chapters"] for part in parts],
                         [0, 0])

    def test_split_handles_a_negative_timeline_origin(self):
        # Matroska often starts audio 21 ms before zero for AAC priming.
        # Keyframe packet times are absolute while -ss is relative to that
        # origin, so the old split seeked one keyframe early and duplicated
        # frames at every boundary.
        source = self.tmp / "primed-split.mkv"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=24:duration=3",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=3",
            "-map", "0:v", "-map", "1:a", "-c:v", "libx264",
            "-preset", "ultrafast", "-g", "2", "-keyint_min", "2",
            "-sc_threshold", "0", "-c:a", "aac", "-b:a", "96k",
            "-shortest", str(source),
        ], capture_output=True, text=True)
        self.assertEqual(made.returncode, 0, made.stderr)
        self.assertLess(self.timeline_origin(source), 0)
        source_frames = self.video_frame_count(source)

        outdir = self.tmp / "primed-parts"
        result = self.run_kestrel("split", str(source), "-o", str(outdir),
                                  "--parts", "2", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        parts = sorted(outdir.glob("primed-split-part*.mkv"))
        self.assertEqual(len(parts), 2)
        self.assertEqual(sum(self.video_frame_count(part) for part in parts),
                         source_frames)
        for part in parts:
            self.assertGreaterEqual(payload["outputs"][parts.index(part)]["start"],
                                    0.0)

        joined = self.tmp / "primed-joined.mkv"
        result = self.run_kestrel("concat", str(parts[0]), str(parts[1]),
                                  "-o", str(joined), "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.video_frame_count(joined), source_frames)
        self.assertAlmostEqual(self.probe(joined)["duration"],
                               self.probe(source)["duration"], delta=0.15)

    def test_split_parts_are_numbered_and_balanced(self):
        outdir = self.tmp / "split-parts"
        result = self.run_kestrel("split", str(self.sample), "-o", str(outdir),
                                  "--parts", "2", "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        parts = sorted(outdir.glob("sample-part*.mp4"))
        self.assertEqual([path.name for path in parts],
                         ["sample-part001.mp4", "sample-part002.mp4"])
        self.assertEqual(self.first_video_fingerprint(parts[0]),
                         self.first_video_fingerprint(self.sample))
        durations = [self.probe(path)["duration"] for path in parts]
        for value in durations:
            self.assertGreater(value, 0.4)
            self.assertLess(value, 0.7)
        self.assertAlmostEqual(sum(durations), 1.0, delta=0.25)

    def test_split_every_dry_run_writes_nothing(self):
        outdir = self.tmp / "split-dry"
        result = self.run_kestrel("split", str(self.sample), "-o", str(outdir),
                                  "--every", "0.5", "--dry-run", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["parts"], 2)
        self.assertTrue(all(part["duration"] == 0.5
                            for part in payload["outputs"]))
        self.assertFalse(outdir.exists())

    def test_split_dry_run_prints_runnable_commands(self):
        outdir = self.tmp / "split-print"
        result = self.run_kestrel("split", str(self.sample), "-o", str(outdir),
                                  "--parts", "2", "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("sample-part001.mp4", result.stdout)
        self.assertIn("sample-part002.mp4", result.stdout)
        self.assertFalse(outdir.exists())

        reencode = self.run_kestrel("split", str(self.sample), "-o", str(outdir),
                                    "--parts", "2", "--reencode", "--preset",
                                    "web", "--dry-run")
        self.assertEqual(reencode.returncode, 0, reencode.stderr)
        self.assertIn("sample-part001.mp4", reencode.stdout)
        self.assertEqual(reencode.stdout.count("kestrel-core"), 2,
                         reencode.stdout)

    def test_split_refuses_bad_requests_without_writing(self):
        outdir = self.tmp / "split-bad"
        cases = [
            (["--dry-run"], "needs --every or --parts"),
            (["--parts", "1"], "between 2 and 500"),
            (["--parts", "2", "--every", "0.5"], "mutually exclusive"),
            (["--every", "0"], "greater than zero"),
            (["--every", "0.49"], "final part"),
            (["--parts", "2", "--preset", "web"], "only apply with --reencode"),
        ]
        for extra, expected in cases:
            with self.subTest(extra=extra):
                result = self.run_kestrel("split", str(self.sample),
                                          "-o", str(outdir), *extra)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(expected, result.stderr)
                self.assertFalse(outdir.exists())

    def test_split_refuses_existing_part_before_writing_any(self):
        outdir = self.tmp / "split-existing"
        outdir.mkdir()
        first = outdir / "sample-part001.mp4"
        first.write_bytes(b"keep me")
        result = self.run_kestrel("split", str(self.sample), "-o", str(outdir),
                                  "--parts", "2", "--quiet")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("already exists", result.stderr)
        self.assertEqual(first.read_bytes(), b"keep me")
        self.assertFalse((outdir / "sample-part002.mp4").exists())

        forced = self.run_kestrel("split", str(self.sample), "-o", str(outdir),
                                  "--parts", "2", "--force", "--quiet")
        self.assertEqual(forced.returncode, 0, forced.stderr)
        self.assertGreater(first.stat().st_size, len(b"keep me"))
        self.assertTrue((outdir / "sample-part002.mp4").is_file())

    def test_split_reencode_gives_exact_parts(self):
        outdir = self.tmp / "split-reencode"
        result = self.run_kestrel("split", str(self.sample), "-o", str(outdir),
                                  "--parts", "2", "--reencode", "--preset", "web",
                                  "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        for name in ("sample-part001.mp4", "sample-part002.mp4"):
            duration = self.probe(outdir / name)["duration"]
            self.assertAlmostEqual(duration, 0.5, delta=0.1)
        self.assertTrue(self.sample.exists())

    def test_trim_and_split_reencode_ts_pick_a_writable_container(self):
        source = self.tmp / "writable-container.ts"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(self.sample), "-c", "copy", "-f", "mpegts", str(source),
        ], capture_output=True, text=True)
        self.assertEqual(made.returncode, 0, made.stderr)

        trimmed = self.run_kestrel("trim", str(source), "--duration", "0.5",
                                   "--reencode", "-p", "web", "--force")
        self.assertEqual(trimmed.returncode, 0, trimmed.stderr)
        cut = self.tmp / "writable-container-trim.mp4"
        self.assertTrue(cut.is_file(), trimmed.stdout)
        self.assertAlmostEqual(self.probe(cut)["duration"], 0.5, delta=0.1)
        self.assertIsNotNone(self.probe(cut)["video"])

        outdir = self.tmp / "writable-split"
        split = self.run_kestrel("split", str(source), "-o", str(outdir),
                                 "--parts", "2", "--reencode", "-p", "web",
                                 "--force")
        self.assertEqual(split.returncode, 0, split.stderr)
        self.assertEqual(
            sorted(path.name for path in outdir.glob("writable-container-part*")),
            ["writable-container-part001.mp4",
             "writable-container-part002.mp4"])
        # The second part begins after zero, so it exercises an output-side
        # seek on an unindexed TS; it used to contain only sound.
        for part in sorted(outdir.glob("writable-container-part*")):
            self.assertIsNotNone(self.probe(part)["video"], part.name)

        refused = self.run_kestrel("trim", str(source), "-o",
                                   str(self.tmp / "explicit.ts"),
                                   "--reencode", "-p", "web", "--force")
        self.assertEqual(refused.returncode, 2)
        self.assertIn("cannot write .ts files", refused.stderr)
        self.assertNotIn("Traceback", refused.stderr)


        out = self.tmp / "cut.mp4"
        result = self.run_kestrel("trim", str(self.sample), "-o", str(out),
                                  "--start", "0.2", "--duration", "0.4")
        self.assertEqual(result.returncode, 0, result.stderr)
        duration = self.probe(out)["duration"]
        self.assertAlmostEqual(duration, 0.4, delta=0.25)

    def test_end_and_duration_are_mutually_exclusive(self):
        for command, name in (("convert", "window.mp4"), ("trim", "window.mp4"),
                              ("gif", "window.gif"), ("audio", "window.m4a")):
            result = self.run_kestrel(command, str(self.sample),
                                      "-o", str(self.tmp / name),
                                      "--start", "0.1", "--end", "0.5",
                                      "--duration", "0.2", "--dry-run")
            self.assertEqual(result.returncode, 2, command)
            self.assertIn("--end and --duration cannot be combined",
                          result.stderr, command)
            self.assertNotIn("Traceback", result.stderr, command)

    def test_sub_millisecond_windows_are_refused(self):
        # A sub-millisecond window used to become `-t 0.000000`; before `-i`
        # that means "no limit", so `kestrel gif --duration 0.0000001`
        # encoded the entire clip, and an AAC extraction of 0.0001s wrote a
        # file with no samples. `trim` leaked a raw "Invalid argument" too.
        for command, name in (("convert", "tiny.mp4"), ("trim", "tiny.mp4"),
                              ("gif", "tiny.gif"), ("audio", "tiny.m4a")):
            for extra in (("--duration", "0.0000001"),
                          ("--duration", "0.0001"),
                          ("--duration", "0.000999"),
                          ("--start", "0.2", "--duration", "0.0005"),
                          ("--start", "0.2", "--end", "0.2005"),
                          ("--end", "0.0005")):
                result = self.run_kestrel(command, str(self.sample), "-o",
                                          str(self.tmp / name), *extra,
                                          "--dry-run")
                self.assertEqual(result.returncode, 2,
                                 (command, extra, result.stderr))
                self.assertIn("shorter than 1 millisecond", result.stderr,
                              (command, extra))
                self.assertNotIn("Traceback", result.stderr, (command, extra))
        accepted = self.run_kestrel("trim", str(self.sample), "-o",
                                    str(self.tmp / "one-millisecond.mp4"),
                                    "--start", "0.2", "--duration", "0.001",
                                    "--dry-run")
        self.assertEqual(accepted.returncode, 0, accepted.stderr)

    def test_trim_refuses_still_images(self):
        still = self.tmp / "trim-still.png"
        made = self.run_kestrel("thumb", str(self.sample), "-o", str(still),
                                "--at", "0.1", "--force")
        self.assertEqual(made.returncode, 0, made.stderr)
        for extra in ((), ("--reencode",)):
            result = self.run_kestrel("trim", str(still), "-o",
                                      str(self.tmp / "trim-still-out.mp4"),
                                      "--duration", "0.2", "--force", *extra)
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn("is a still image, not a timed clip", result.stderr)
            self.assertIn("kestrel thumb", result.stderr)
            self.assertNotIn("Traceback", result.stderr)

    def test_trim_and_concat_refuse_presets_without_reencode(self):
        for args, needle in (
            (("trim", str(self.sample), "-o", str(self.tmp / "preset-cut.mp4"),
              "--duration", "0.2", "-p", "web"), "--preset and --quality only apply"),
            (("trim", str(self.sample), "-o", str(self.tmp / "quality-cut.mp4"),
              "--duration", "0.2", "-q", "high"), "--preset and --quality only apply"),
            (("concat", str(self.sample), str(self.sample),
              "-o", str(self.tmp / "preset-join.mp4"), "-p", "archive"),
             "--preset and --quality only apply"),
            (("concat", str(self.sample), str(self.sample),
              "-o", str(self.tmp / "quality-join.mp4"), "-q", "small"),
             "--preset and --quality only apply"),
        ):
            result = self.run_kestrel(*args, "--force")
            self.assertEqual(result.returncode, 2, args)
            self.assertIn(needle, result.stderr, args)
            self.assertNotIn("Traceback", result.stderr)

    def test_audio_options_on_silent_or_still_outputs_are_refused(self):
        silent = self.tmp / "silent.mp4"
        subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=24", "-t", "0.5",
            "-c:v", "libx264", "-preset", "ultrafast", str(silent),
        ], check=True, capture_output=True)
        for args in (("--loudnorm",), ("--audio-codec", "libopus"),
                     ("--audio-bitrate", "96k")):
            result = self.run_kestrel("convert", str(silent), "-o",
                                      str(self.tmp / "never.mkv"), *args,
                                      "--dry-run")
            self.assertEqual(result.returncode, 2, args)
            self.assertIn("no audio track", result.stderr, args)
            self.assertNotIn("Traceback", result.stderr, args)
        conflict = self.run_kestrel("convert", str(self.sample), "-o",
                                    str(self.tmp / "never.mp4"), "--no-audio",
                                    "--loudnorm", "--dry-run")
        self.assertEqual(conflict.returncode, 2)
        self.assertIn("--no-audio cannot be combined", conflict.stderr)
        gif = self.run_kestrel("convert", str(self.sample), "-o",
                               str(self.tmp / "never.gif"), "-p", "gif",
                               "--audio-bitrate", "96k", "--duration", "0.2",
                               "--dry-run")
        self.assertEqual(gif.returncode, 2)
        self.assertIn("do not apply to gif output", gif.stderr)
        for suffix in ("mkv", "gif", "jpg"):
            unsupported = self.run_kestrel("convert", str(self.sample), "-o",
                                           str(self.tmp / f"faststart.{suffix}"),
                                           "--faststart", "--dry-run")
            self.assertEqual(unsupported.returncode, 2, suffix)
            self.assertIn("--faststart only applies", unsupported.stderr, suffix)
        mp4 = self.run_kestrel("convert", str(self.sample), "-o",
                               str(self.tmp / "faststart.mp4"),
                               "--faststart", "--dry-run")
        self.assertEqual(mp4.returncode, 0, mp4.stderr)
        self.assertIn("+faststart", mp4.stdout)

    def test_video_options_are_refused_on_audio_and_still_outputs(self):
        for args, needle in (
            ("--codec libx265", "--codec does not apply to audio output"),
            ("--crf 22", "--crf is a video quality setting"),
            ("--hw nvenc", "--hw does not apply to audio output"),
            ("--rotate 90", "picture options do not apply"),
            ("--flip h", "picture options do not apply"),
            ("--tonemap", "picture options do not apply"),
        ):
            result = self.run_kestrel("convert", str(self.sample), "-o",
                                      str(self.tmp / "never.m4a"), "-p", "audio",
                                      *args.split(), "--dry-run")
            self.assertEqual(result.returncode, 2, args)
            self.assertIn(needle, result.stderr, args)
            self.assertNotIn("Traceback", result.stderr, args)
        twice = self.run_kestrel("convert", str(self.sample), "-o",
                                 str(self.tmp / "never.m4a"), "-p", "audio",
                                 "--target-bitrate", "128k", "--two-pass",
                                 "--dry-run")
        self.assertEqual(twice.returncode, 2)
        self.assertIn("--two-pass does not apply to audio output", twice.stderr)
        audio = self.run_kestrel("convert", str(self.sample), "-o",
                                 str(self.tmp / "audio-faststart.m4a"), "-p", "audio",
                                 "--audio-bitrate", "96k", "--faststart", "--dry-run")
        self.assertEqual(audio.returncode, 0, audio.stderr)
        self.assertIn("+faststart", audio.stdout)
        for preset, suffix in (("gif", "gif"), ("thumbnail", "jpg")):
            for args, needle in (
                ("--codec libx265", "--codec does not apply to"),
                ("--crf 30", "--crf does not apply to"),
                ("--hw nvenc", "--hw does not apply to"),
                ("--metadata title=x", "metadata options do not apply"),
                ("--strip-metadata", "metadata options do not apply"),
            ):
                result = self.run_kestrel("convert", str(self.sample), "-o",
                                          str(self.tmp / f"never.{suffix}"),
                                          "-p", preset, *args.split(), "--dry-run")
                self.assertEqual(result.returncode, 2, (preset, args))
                self.assertIn(needle, result.stderr, (preset, args))
                self.assertNotIn("Traceback", result.stderr, (preset, args))
        gif_rotate = self.run_kestrel("convert", str(self.sample), "-o",
                                      str(self.tmp / "rotated.gif"), "-p", "gif",
                                      "--rotate", "90", "--duration", "0.2", "--dry-run")
        self.assertEqual(gif_rotate.returncode, 0, gif_rotate.stderr)
        still_rotate = self.run_kestrel("convert", str(self.sample), "-o",
                                        str(self.tmp / "rotated.jpg"),
                                        "-p", "thumbnail", "--rotate", "90", "--dry-run")
        self.assertEqual(still_rotate.returncode, 0, still_rotate.stderr)

    def test_unavailable_explicit_hardware_fallback_is_reported(self):
        backend = next(
            (name for name in ("nvenc", "qsv", "videotoolbox")
             if self.engine.hardware_encoder("libx264", name) is None),
            None)
        if backend is None:
            self.skipTest("this engine has every explicit hardware backend")
        output = self.tmp / f"hw-fallback-{backend}.mp4"
        result = self.run_kestrel("convert", str(self.sample), "-o",
                                  str(output), "--preset", "web",
                                  "--hw", backend, "--duration", "0.5")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"--hw {backend} was requested", result.stdout)
        self.assertIn("encoding with software", result.stdout)
        self.assertTrue(output.exists())

        json_output = self.tmp / f"hw-fallback-{backend}.json.mp4"
        result = self.run_kestrel("convert", str(self.sample), "-o",
                                  str(json_output), "--preset", "web",
                                  "--hw", backend, "--duration", "0.5", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertIn("warnings", payload)
        self.assertTrue(any(f"--hw {backend} was requested" in message
                            for message in payload["warnings"]))
        self.assertNotIn("Traceback", result.stderr)

        preview = self.run_kestrel("convert", str(self.sample), "-o",
                                   str(self.tmp / f"hw-preview-{backend}.mp4"),
                                   "--preset", "web", "--hw", backend,
                                   "--duration", "0.5", "--dry-run", "--json")
        self.assertEqual(preview.returncode, 0, preview.stderr)
        preview_payload = json.loads(preview.stdout)
        self.assertTrue(any(f"--hw {backend} was requested" in message
                            for message in preview_payload.get("warnings", [])))

    def test_audio_output_applies_metadata_and_refuses_subtitle_burn(self):
        tagged = self.run_kestrel("convert", str(self.sample), "-o",
                                  str(self.tmp / "tagged.m4a"), "-p", "audio",
                                  "--metadata", "title=Hello", "--dry-run")
        self.assertEqual(tagged.returncode, 0, tagged.stderr)
        self.assertIn("-map_metadata 0", tagged.stdout)
        self.assertIn("-metadata title=Hello", tagged.stdout)
        stripped = self.run_kestrel("convert", str(self.sample), "-o",
                                    str(self.tmp / "stripped.m4a"), "-p", "audio",
                                    "--strip-metadata", "--metadata", "title=Hello",
                                    "--dry-run")
        self.assertEqual(stripped.returncode, 0, stripped.stderr)
        self.assertIn("-map_metadata -1", stripped.stdout)
        self.assertIn("-metadata title=Hello", stripped.stdout)
        malformed = self.run_kestrel("convert", str(self.sample), "-o",
                                     str(self.tmp / "bad-tag.m4a"), "-p", "audio",
                                     "--metadata", "not-a-pair", "--dry-run")
        self.assertEqual(malformed.returncode, 2)
        self.assertIn("metadata must be key=value", malformed.stderr)
        empty_key = self.run_kestrel("convert", str(self.sample), "-o",
                                     str(self.tmp / "empty-key.m4a"), "-p", "audio",
                                     "--metadata", "=value", "--dry-run")
        self.assertEqual(empty_key.returncode, 2)
        self.assertIn("non-empty key", empty_key.stderr)
        empty_value = self.run_kestrel("convert", str(self.sample), "-o",
                                       str(self.tmp / "empty-value.m4a"), "-p", "audio",
                                       "--metadata", "title=", "--dry-run")
        self.assertEqual(empty_value.returncode, 0, empty_value.stderr)
        self.assertIn("-metadata title=", empty_value.stdout)
        subs = self.tmp / "audio-subs.srt"
        subs.write_text("1\n00:00:00,000 --> 00:00:00,400\nhello\n")
        burned = self.run_kestrel("convert", str(self.sample), "-o",
                                  str(self.tmp / "burned.m4a"), "-p", "audio",
                                  "--burn-subtitles", "--subtitle-file", str(subs),
                                  "--dry-run")
        self.assertEqual(burned.returncode, 2)
        self.assertIn("subtitle burn does not apply to audio output", burned.stderr)
        self.assertNotIn("Traceback", burned.stderr)

    def test_targets_refuse_codecs_that_cannot_hit_them(self):
        for args, suffix, needle in (
            (("-p", "av1", "--target-size", "500k"), "mp4",
             "libaom-av1 cannot hit a bitrate or size target"),
            (("-p", "cinema", "--target-bitrate", "500k"), "mov",
             "prores_ks cannot hit a bitrate or size target"),
            (("--codec", "libaom-av1", "--target-size", "500k"), "mp4",
             "libaom-av1 cannot hit a bitrate or size target"),
        ):
            result = self.run_kestrel("convert", str(self.sample), "-o",
                                      str(self.tmp / f"target.{suffix}"), *args,
                                      "--dry-run")
            self.assertEqual(result.returncode, 2, args)
            self.assertIn(needle, result.stderr, args)
            self.assertIn("H.264, HEVC or VP9", result.stderr, args)
            self.assertNotIn("Traceback", result.stderr, args)
        bitrate = self.run_kestrel("convert", str(self.sample), "-o",
                                   str(self.tmp / "target-ok.mp4"), "-p", "web",
                                   "--target-bitrate", "500k", "--dry-run")
        self.assertEqual(bitrate.returncode, 0, bitrate.stderr)
        self.assertIn("Aim for ~500 kbit/s with H.264", bitrate.stdout)
        self.assertIn("rate control", bitrate.stdout)
        self.assertNotIn("CRF", bitrate.stdout)
        sized = self.run_kestrel("convert", str(self.sample), "-o",
                                 str(self.tmp / "target-ok.mkv"), "-p", "archive",
                                 "--target-size", "500k", "--audio-codec", "aac",
                                 "--dry-run")
        self.assertEqual(sized.returncode, 0, sized.stderr)
        self.assertIn("2-pass HEVC", sized.stdout)
        self.assertIn("rate control", sized.stdout)
        self.assertNotIn("CRF", sized.stdout)
        # Archive presets encode FLAC by default. Their lossless audio has no
        # bitrate to reserve, so a size target is refused instead of being
        # allowed to overshoot.
        lossless = self.run_kestrel("convert", str(self.sample), "-o",
                                    str(self.tmp / "target-lossless.mkv"),
                                    "-p", "archive", "--target-size", "500k",
                                    "--dry-run")
        self.assertEqual(lossless.returncode, 2, lossless.stderr)
        self.assertIn("cannot budget lossless flac audio", lossless.stderr)
        self.assertIn("--audio-codec aac", lossless.stderr)
        self.assertNotIn("Traceback", lossless.stderr)

    def test_crf_and_a_bitrate_target_are_mutually_exclusive(self):
        for args in (("--crf", "22", "--target-size", "500k"),
                     ("--crf", "22", "--target-bitrate", "500k")):
            result = self.run_kestrel("convert", str(self.sample), "-o",
                                      str(self.tmp / "crf-target.mp4"), *args,
                                      "--dry-run")
            self.assertEqual(result.returncode, 2, args)
            self.assertIn("--crf cannot be combined", result.stderr, args)
            self.assertNotIn("Traceback", result.stderr, args)
        for args in (("--crf", "22"), ("--target-size", "500k")):
            result = self.run_kestrel("convert", str(self.sample), "-o",
                                      str(self.tmp / "single-target.mp4"), *args,
                                      "--dry-run")
            self.assertEqual(result.returncode, 0, (args, result.stderr))

    def test_audio_bitrate_cannot_compete_with_a_size_budget(self):
        result = self.run_kestrel("convert", str(self.sample), "-o",
                                  str(self.tmp / "audio-size.m4a"), "-p", "audio",
                                  "--audio-bitrate", "64k", "--target-size", "100k",
                                  "--dry-run")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("--target-size and --audio-bitrate", result.stderr)
        self.assertIn("keep one", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        ok = self.run_kestrel("convert", str(self.sample), "-o",
                              str(self.tmp / "audio-size-ok.m4a"), "-p", "audio",
                              "--target-size", "100k", "--dry-run")
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertIn("at ~", ok.stdout)
        self.assertNotIn("64k", ok.stdout)

    def test_video_audio_codecs_match_the_container(self):
        bad = self.run_kestrel("convert", str(self.sample), "-o",
                               str(self.tmp / "aac.webm"), "-p", "vp9",
                               "--audio-codec", "aac", "--dry-run")
        self.assertEqual(bad.returncode, 2, bad.stderr)
        self.assertIn("aac cannot be stored in a .webm file", bad.stderr)
        self.assertIn("libopus", bad.stderr)
        self.assertNotIn("Traceback", bad.stderr)
        good = self.run_kestrel("convert", str(self.sample), "-o",
                                str(self.tmp / "opus.webm"), "-p", "vp9",
                                "--audio-codec", "libopus", "--dry-run")
        self.assertEqual(good.returncode, 0, good.stderr)
        self.assertIn("-c:a libopus", good.stdout)

        # `.m4v` is written by the iPod muxer, which takes AAC and ALAC but
        # not MP3 or FLAC. Those used to pass validation and fail at mux time.
        for codec in ("flac", "libmp3lame"):
            bad = self.run_kestrel("convert", str(self.sample), "-o",
                                   str(self.tmp / "bad.m4v"), "-p", "web",
                                   "--audio-codec", codec, "--dry-run")
            self.assertEqual(bad.returncode, 2, bad.stderr)
            self.assertIn(f"{codec} cannot be stored in a .m4v file",
                          bad.stderr)
            self.assertIn("aac", bad.stderr)
            self.assertNotIn("Traceback", bad.stderr)
        alac = self.run_kestrel("convert", str(self.sample), "-o",
                                str(self.tmp / "alac.m4v"), "-p", "web",
                                "--audio-codec", "alac", "--dry-run")
        self.assertEqual(alac.returncode, 0, alac.stderr)
        self.assertIn("-c:a alac", alac.stdout)

    def test_codec_options_name_and_type_encoders_clearly(self):
        cases = (
            ("--codec", "aac", "is an audio encoder, not a video encoder",
             "video encoder such as"),
            ("--codec", "libopus", "is an audio encoder, not a video encoder",
             "video encoder such as"),
            ("--audio-codec", "libx264",
             "is a video encoder, not an audio encoder",
             "audio encoder such as"),
            ("--codec", "h264", "try `libx264`", "no h264 video encoder"),
            ("--codec", "HEVC", "try `libx265`", "no HEVC video encoder"),
            ("--audio-codec", "AAC", "try `aac`", "no AAC audio encoder"),
        )
        for flag, value, expected, also in cases:
            result = self.run_kestrel(
                "convert", str(self.sample), "-o", str(self.tmp / "codec.mkv"),
                "--preset", "web", "--dry-run", flag, value)
            self.assertEqual(result.returncode, 2, (flag, value, result.stderr))
            self.assertIn(expected, result.stderr, (flag, value))
            self.assertIn(also, result.stderr, (flag, value))
            self.assertNotIn("Traceback", result.stderr, (flag, value))

        for flag in ("--codec", "--audio-codec"):
            result = self.run_kestrel(
                "convert", str(self.sample), "-o", str(self.tmp / "copy.mkv"),
                "--preset", "web", "--dry-run", flag, "copy")
            self.assertEqual(result.returncode, 2, (flag, result.stderr))
            self.assertIn("stream-copy", result.stderr, flag)
            self.assertIn("kestrel trim", result.stderr, flag)
            self.assertNotIn("Traceback", result.stderr, flag)

        for flag in ("--codec", "--audio-codec"):
            result = self.run_kestrel(
                "convert", str(self.sample), "-o", str(self.tmp / "none.mkv"),
                "--preset", "web", "--dry-run", flag, "none")
            self.assertEqual(result.returncode, 2, (flag, result.stderr))
            self.assertIn("`none` is not a", result.stderr, flag)
            self.assertNotIn("Traceback", result.stderr, flag)

        wrong_container = self.run_kestrel(
            "convert", str(self.sample), "-o", str(self.tmp / "png.mkv"),
            "--preset", "web", "--codec", "png", "--dry-run")
        self.assertEqual(wrong_container.returncode, 2, wrong_container.stderr)
        self.assertIn("png cannot be stored in a .mkv file", wrong_container.stderr)
        self.assertIn("choose libx264", wrong_container.stderr)
        self.assertNotIn("try .mkv instead", wrong_container.stderr)
        self.assertNotIn("Traceback", wrong_container.stderr)
        for suffix, preset, codec in (("mp4", "web", "alac"),
                                      ("mkv", "archive", "flac")):
            result = self.run_kestrel("convert", str(self.sample), "-o",
                                      str(self.tmp / f"lossless.{suffix}"),
                                      "-p", preset, "--audio-codec", codec,
                                      "--dry-run")
            self.assertEqual(result.returncode, 0, (suffix, result.stderr))
            self.assertIn(f"-c:a {codec}", result.stdout)
            self.assertNotIn("-b:a", result.stdout)
            bitrate = self.run_kestrel("convert", str(self.sample), "-o",
                                       str(self.tmp / f"lossy.{suffix}"),
                                       "-p", preset, "--audio-codec", codec,
                                       "--audio-bitrate", "128k", "--dry-run")
            self.assertEqual(bitrate.returncode, 2, (suffix, bitrate.stderr))
            self.assertIn("lossless and has no bitrate target", bitrate.stderr)
        sized = self.run_kestrel("convert", str(self.sample), "-o",
                                 str(self.tmp / "lossless-target.mp4"),
                                 "-p", "web", "--audio-codec", "alac",
                                 "--target-size", "100k", "--dry-run")
        self.assertEqual(sized.returncode, 2, sized.stderr)
        self.assertIn("cannot budget lossless alac audio", sized.stderr)
        self.assertIn("--audio-codec aac", sized.stderr)
        self.assertNotIn("-b:a", sized.stderr)
        self.assertNotIn("Traceback", sized.stderr)

    def test_auto_preset_treats_aac_as_audio(self):
        out = self.tmp / "auto-aac.aac"
        result = self.run_kestrel("convert", str(self.sample), "-o", str(out),
                                  "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("-c:a aac", result.stdout)
        result = self.run_kestrel("convert", str(self.sample), "-o", str(out),
                                  "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(data["preset"], "audio")
        self.assertEqual(data["audio"]["codec"], "aac")
        self.assertIsNone(data["video"])

    def test_auto_preset_extracts_audio_to_matroska(self):
        # `.mka` is a pure audio container. With an output extension that
        # `auto` did not know, a video input picked a video preset and the
        # conversion was refused instead of extracting the sound.
        out = self.tmp / "auto-extract.mka"
        result = self.run_kestrel("convert", str(self.sample), "-o", str(out),
                                  "--force")
        self.assertEqual(result.returncode, 0, result.stderr)
        info = self.probe(out)
        self.assertFalse(info.get("video"))
        self.assertEqual((info.get("audio") or {}).get("codec"), "opus")
        self.assertAlmostEqual(info["duration"], 1.0, delta=0.2)

    def test_audio_command_writes_matroska_audio(self):
        # .mka was a first-class trim/convert output, but the audio command's
        # own container table rejected it as an unknown extension.
        default = self.tmp / "matroska-default.mka"
        result = self.run_kestrel("audio", str(self.sample), "-o", str(default),
                                  "--duration", "0.4", "--force", "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        info = self.probe(default)
        self.assertEqual((info.get("audio") or {}).get("codec"), "opus")
        self.assertAlmostEqual(info["duration"], 0.4, delta=0.12)

        for codec in ("flac", "pcm_s32le"):
            out = self.tmp / f"matroska-{codec}.mka"
            result = self.run_kestrel("audio", str(self.sample), "-o", str(out),
                                      "--codec", codec, "--duration", "0.4",
                                      "--force", "--quiet")
            self.assertEqual(result.returncode, 0, result.stderr)
            info = self.probe(out)
            self.assertEqual((info.get("audio") or {}).get("codec"), codec)

        # 32-bit PCM is lossless, so asking for a size target stays refused
        # instead of writing a nominal --bitrate that the encoder ignores.
        sized = self.run_kestrel("audio", str(self.sample), "-o",
                                 str(self.tmp / "matroska-sized.mka"),
                                 "--codec", "pcm_s32le", "--target-size", "16K",
                                 "--dry-run")
        self.assertEqual(sized.returncode, 2, sized.stderr)
        self.assertIn("lossless and cannot hit a size target", sized.stderr)
        self.assertNotIn("Traceback", sized.stderr)

        # Matroska tags integer 16/24/32-bit PCM in either byte order, but
        # not big-endian 64-bit/float or signed 8-bit samples. Those must be
        # refused before the muxer rejects the output.
        for codec in ("pcm_f32be", "pcm_f64be", "pcm_s64be", "pcm_s8"):
            bad = self.run_kestrel("audio", str(self.sample), "-o",
                                   str(self.tmp / f"matroska-{codec}.mka"),
                                   "--codec", codec, "--dry-run")
            self.assertEqual(bad.returncode, 2, bad.stderr)
            self.assertIn(f"{codec} cannot be stored in a .mka file",
                          bad.stderr)
            self.assertNotIn("Traceback", bad.stderr)

    def test_audio_preset_refuses_unstorable_codecs_and_supports_alac(self):
        for suffix, codec, choice in (("mp3", "aac", "libmp3lame"),
                                      ("flac", "aac", "flac")):
            result = self.run_kestrel("convert", str(self.sample), "-o",
                                      str(self.tmp / f"bad-codec.{suffix}"),
                                      "-p", "audio", "--audio-codec", codec,
                                      "--dry-run")
            self.assertEqual(result.returncode, 2, suffix)
            self.assertIn(f"{codec} cannot be stored in a .{suffix} file",
                          result.stderr)
            self.assertIn(f"choose {choice}", result.stderr)
            self.assertNotIn("Traceback", result.stderr)
        for name, args, codec_flag, bitrate_flag in (
            ("convert", ("convert", str(self.sample), "-o",
                         str(self.tmp / "alac-convert.m4a"), "-p", "audio"),
             "--audio-codec", "--audio-bitrate"),
            ("audio", ("audio", str(self.sample), "-o",
                       str(self.tmp / "alac-audio.m4a")),
             "--codec", "--bitrate"),
        ):
            result = self.run_kestrel(*args, codec_flag, "alac", "--dry-run")
            self.assertEqual(result.returncode, 0, (name, result.stderr))
            self.assertIn("-c:a alac", result.stdout, name)
            self.assertNotIn("-b:a", result.stdout, name)
            lossy = self.run_kestrel(*args, codec_flag, "alac",
                                     bitrate_flag, "128k", "--dry-run")
            self.assertEqual(lossy.returncode, 2, name)
            self.assertIn("lossless and has no bitrate target", lossy.stderr)
            self.assertNotIn("Traceback", lossy.stderr)

    def test_audio_target_bitrate_stays_in_audio_range(self):
        sound = self.tmp / "audio-target.m4a"
        made = self.run_kestrel("audio", str(self.sample), "-o", str(sound),
                                "--duration", "0.3", "--force")
        self.assertEqual(made.returncode, 0, made.stderr)
        for rate in ("4M", "2000k"):
            result = self.run_kestrel("convert", str(sound), "-o",
                                      str(self.tmp / f"audio-target-{rate}.mp3"),
                                      "-p", "audio", "--target-bitrate", rate,
                                      "--dry-run")
            self.assertEqual(result.returncode, 2, rate)
            self.assertIn("audio target bitrate", result.stderr, rate)
            self.assertIn("8k and 1536k", result.stderr, rate)
            self.assertNotIn("Traceback", result.stderr, rate)
        good = self.run_kestrel("convert", str(sound), "-o",
                                str(self.tmp / "audio-target-good.mp3"),
                                "-p", "audio", "--target-bitrate", "128k",
                                "--dry-run")
        self.assertEqual(good.returncode, 0, good.stderr)
        self.assertIn("-b:a 128k", good.stdout)

    def test_audio_bitrate_ranges_are_validated(self):
        for bitrate in ("1", "999G"):
            result = self.run_kestrel("audio", str(self.sample), "-o",
                                      str(self.tmp / "bad.m4a"), "--bitrate", bitrate,
                                      "--dry-run")
            self.assertEqual(result.returncode, 2, bitrate)
            self.assertIn("outside the usable range", result.stderr, bitrate)
            self.assertNotIn("Traceback", result.stderr, bitrate)
        lossless = self.run_kestrel("audio", str(self.sample), "-o",
                                    str(self.tmp / "bad.flac"), "--bitrate", "128k",
                                    "--dry-run")
        self.assertEqual(lossless.returncode, 2)
        self.assertIn("lossless", lossless.stderr)
        valid = self.run_kestrel("audio", str(self.sample), "-o",
                                 str(self.tmp / "good.m4a"), "--bitrate", "96k",
                                 "--dry-run")
        self.assertEqual(valid.returncode, 0, valid.stderr)
        self.assertIn("-b:a 96k", valid.stdout)

    def test_gif_and_thumbnail_presets_need_matching_extensions(self):
        for preset, suffix, needle in (
            ("gif", "mp4", "the gif preset needs a .gif output"),
            ("gif", "jpg", "the gif preset needs a .gif output"),
            ("thumbnail", "mp4", "the thumbnail preset needs a still-image output"),
            ("thumbnail", "gif", "the thumbnail preset needs a still-image output"),
        ):
            result = self.run_kestrel("convert", str(self.sample), "-o",
                                      str(self.tmp / f"wrong-{preset}.{suffix}"),
                                      "-p", preset, "--dry-run")
            self.assertEqual(result.returncode, 2, (preset, suffix))
            self.assertIn(needle, result.stderr, (preset, suffix))
            self.assertNotIn("Traceback", result.stderr, (preset, suffix))
        gif = self.run_kestrel("convert", str(self.sample), "-o",
                               str(self.tmp / "kind.gif"), "-p", "gif",
                               "--duration", "0.2", "--dry-run")
        self.assertEqual(gif.returncode, 0, gif.stderr)
        still = self.run_kestrel("convert", str(self.sample), "-o",
                                 str(self.tmp / "kind.png"), "-p", "thumbnail",
                                 "--at", "0.1", "--dry-run")
        self.assertEqual(still.returncode, 0, still.stderr)

    def test_gif_and_contact_sheet(self):
        gif = self.tmp / "anim.gif"
        sheet = self.tmp / "sheet.jpg"
        result = self.run_kestrel("gif", str(self.sample), "-o", str(gif),
                                  "--duration", "0.4", "--width", "160", "--fps", "8")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertGreater(gif.stat().st_size, 500)
        result = self.run_kestrel("thumb", str(self.sample), "-o", str(sheet),
                                  "--grid", "2x2", "--width", "160")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertGreater(sheet.stat().st_size, 500)

    def test_short_gif_windows_keep_a_frame_and_eof_gets_a_hint(self):
        # `-t` before -i limited the packets read, and on a short window the
        # first frame could straddle that cut: a 30 ms GIF failed with a raw
        # "Error writing trailer" instead of showing a frame.
        for index, start in enumerate(("0", "0.2", "0.5", "0.8")):
            out = self.tmp / f"short-gif-{index}.gif"
            result = self.run_kestrel("gif", str(self.sample), "-o", str(out),
                                      "--start", start, "--duration", "0.03",
                                      "--width", "80", "--fps", "8", "--force")
            self.assertEqual(result.returncode, 0, (start, result.stderr))
            self.assertGreater(out.stat().st_size, 100, start)

        # A window starting after the last frame cannot produce a GIF. The
        # gif muxer's raw trailer error becomes a clean Kestrel message.
        out = self.tmp / "gif-past-last.gif"
        result = self.run_kestrel("gif", str(self.sample), "-o", str(out),
                                  "--start", "0.99", "--duration", "0.1",
                                  "--force")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("GIF encoder received no frames", result.stderr)
        self.assertIn("kestrel thumb", result.stderr)
        self.assertNotIn("Error writing trailer", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertFalse(out.exists())

    def test_two_colour_gif_works_for_clips_and_stills(self):
        clip_gif = self.tmp / "two-colour.gif"
        result = self.run_kestrel("gif", str(self.sample), "-o", str(clip_gif),
                                  "--duration", "0.3", "--colors", "2",
                                  "--width", "80", "--force")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertGreater(clip_gif.stat().st_size, 100)
        still = self.tmp / "two-colour.png"
        result = self.run_kestrel("thumb", str(self.sample), "-o", str(still),
                                  "--force")
        self.assertEqual(result.returncode, 0, result.stderr)
        still_gif = self.tmp / "two-colour-still.gif"
        result = self.run_kestrel("gif", str(still), "-o", str(still_gif),
                                  "--duration", "0.2", "--colors", "2",
                                  "--width", "80", "--force")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertGreater(still_gif.stat().st_size, 100)

    def test_convert_refuses_a_frame_rate_that_cannot_emit_a_frame(self):
        # The fps filter emits nothing when a 1s window holds less than half
        # an output frame. The encode used to run to completion, then fail
        # with an empty video track (or the engine's raw "Nothing was
        # written" line). Refuse it before doing any work.
        tiny = "0." + "0" * 323 + "5"
        out = self.tmp / "no-frames.mp4"
        for fps in (tiny, "0.1", "0.49"):
            result = self.run_kestrel("convert", str(self.sample), "-o",
                                      str(out), "--fps", fps, "--force")
            self.assertEqual(result.returncode, 2, fps + result.stderr)
            self.assertIn("is too low for a 1s clip", result.stderr)
            self.assertIn("at least 0.5 fps", result.stderr)
            self.assertIn("--fps", result.stderr)
            self.assertNotIn("Nothing was written", result.stderr)
            self.assertNotIn("encode produced no frames", result.stderr)
            self.assertNotIn("requested window could not be decoded", result.stderr)
            self.assertNotIn("Traceback", result.stderr)
            self.assertFalse(out.exists())

        # Half a frame is enough for one frame, and --speed changes the
        # duration the rate applies to: 0.4 fps over a 1s clip slowed to
        # 0.5x is two seconds of output, so it can emit a frame.
        for extra in (("--fps", "0.5"), ("--fps", "0.4", "--speed", "0.5")):
            result = self.run_kestrel("convert", str(self.sample), "-o",
                                      str(self.tmp / "fps-ok.mp4"),
                                      *extra, "--dry-run")
            self.assertEqual(result.returncode, 0, str(extra) + result.stderr)
        # The same rate again doubled is only half a second of output.
        result = self.run_kestrel("convert", str(self.sample), "-o",
                                  str(self.tmp / "fps-fast.mp4"),
                                  "--fps", "0.5", "--speed", "2", "--dry-run")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("too low for a 0.5s clip", result.stderr)

    def test_convert_short_gif_windows_keep_a_frame(self):
        # `-t` before -i limited the packets read, so a 0.2s 1 fps GIF
        # reached palettegen with no frame. The window must limit the
        # filtered output instead.
        for fps in ("1", "8"):
            out = self.tmp / f"convert-short-{fps}.gif"
            result = self.run_kestrel(
                "convert", str(self.sample), "-o", str(out),
                "--preset", "gif", "--start", "0.2", "--duration", "0.2",
                "--fps", fps, "--resolution", "80x60", "--force")
            self.assertEqual(result.returncode, 0, fps + result.stderr)
            self.assertGreater(out.stat().st_size, 100, fps)
            self.assertNotIn("received no frames", result.stderr)

    def test_still_gif_refuses_an_unbuildable_hold(self):
        still = self.tmp / "hold-still.png"
        result = self.run_kestrel("thumb", str(self.sample), "-o", str(still),
                                  "--force")
        self.assertEqual(result.returncode, 0, result.stderr)
        huge = "1" + "0" * 308
        for args in (
            ("gif", str(still), "-o", str(self.tmp / "huge.gif"),
             "--duration", huge, "--dry-run"),
            ("convert", str(still), "-o", str(self.tmp / "huge-convert.gif"),
             "--preset", "gif", "--duration", huge, "--dry-run"),
        ):
            result = self.run_kestrel(*args)
            self.assertEqual(result.returncode, 2, (args, result.stderr))
            self.assertIn("at most 31 years", result.stderr, args)
            self.assertNotIn("Traceback", result.stderr, args)
            self.assertNotIn("OverflowError", result.stderr, args)
        # A time below the global ceiling can still ask for more frames than
        # a held still should ever build.
        result = self.run_kestrel("gif", str(still), "-o",
                                  str(self.tmp / "long.gif"),
                                  "--duration", "100000", "--fps", "12",
                                  "--dry-run")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("too long for a still GIF", result.stderr)
        self.assertIn("limited to 100,000 frames", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertNotIn("OverflowError", result.stderr)
        self.assertFalse((self.tmp / "huge.gif").exists())
        self.assertFalse((self.tmp / "huge-convert.gif").exists())

    def test_gif_and_thumb_bounds_explain_their_ranges(self):
        cases = (
            (("gif", str(self.sample), "-o", str(self.tmp / "bad.gif"),
              "--colors", "1", "--dry-run"), "at least 2 and at most 256 colours"),
            (("gif", str(self.sample), "-o", str(self.tmp / "bad.gif"),
              "--fps", "0", "--dry-run"), "GIF frame rate such as 12 or 24"),
            (("gif", str(self.sample), "-o", str(self.tmp / "bad.gif"),
              "--width", "10", "--dry-run"), "width such as 720 or 1280"),
            (("thumb", str(self.sample), "-o", str(self.tmp / "bad.jpg"),
              "--width", "10", "--dry-run"), "width such as 720 or 1280"),
            (("convert", str(self.sample), "-o", str(self.tmp / "bad.mp4"),
              "--fps", "0", "--dry-run"), "frame rate such as 24 or 29.97"),
        )
        for args, hint in cases:
            result = self.run_kestrel(*args)
            self.assertEqual(result.returncode, 2, (args, result.stderr))
            self.assertIn("hint:", result.stderr, args)
            self.assertIn(hint, result.stderr, args)
            self.assertNotIn("Traceback", result.stderr, args)

    def test_thumb_refuses_an_at_time_past_the_end(self):
        for args in (
            ("thumb", str(self.sample), "-o", str(self.tmp / "past.jpg"),
             "--at", "99", "--dry-run"),
            ("convert", str(self.sample), "-o", str(self.tmp / "past.jpg"),
             "-p", "thumbnail", "--at", "99", "--dry-run"),
        ):
            result = self.run_kestrel(*args)
            self.assertEqual(result.returncode, 2, (args, result.stderr))
            self.assertIn("beyond the end", result.stderr, args)
            self.assertIn("omit --at", result.stderr, args)
            self.assertNotIn("Traceback", result.stderr, args)
            self.assertFalse((self.tmp / "past.jpg").exists(), args)
        # A time inside the clip, including the last frame, still works.
        inside = self.run_kestrel("thumb", str(self.sample), "-o",
                                  str(self.tmp / "past.jpg"), "--at", "0.5",
                                  "--dry-run")
        self.assertEqual(inside.returncode, 0, inside.stderr)

    def test_thumb_grid_count_limits_tiles(self):
        # A bare count is the number of frames the user asked for. Seven used
        # to fill a full 3x3 sheet with two extra frames despite the label
        # saying seven (or the nearest rectangle). Keep the spare cells blank.
        result = self.run_kestrel("thumb", str(self.sample), "-o",
                                  str(self.tmp / "seven.jpg"), "--grid", "7",
                                  "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("nb_frames=7", result.stdout)

        output = self.tmp / "seven-tiles.jpg"
        result = self.run_kestrel("thumb", str(self.sample), "-o", str(output),
                                  "--grid", "7", "--force")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("7-frame 3×3 contact sheet", result.stdout)
        self.assertTrue(output.is_file())

        # An explicit COLSxROWS grid still fills every cell.
        result = self.run_kestrel("thumb", str(self.sample), "-o",
                                  str(self.tmp / "nine.jpg"), "--grid", "3x3",
                                  "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("nb_frames", result.stdout)

    def test_thumb_every_implies_contact_sheet(self):
        result = self.run_kestrel("thumb", str(self.sample), "--every", "0.2", "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        # A 1-second clip sampled every 0.2s yields five frames: the sheet
        # shrinks to a tidy 3x2 instead of padding a 3x3 with four blanks.
        self.assertIn("tile=3x2", result.stdout)
        self.assertIn("nb_frames=5", result.stdout)
        self.assertIn("-contact.jpg", result.stdout)
        sheet = self.tmp / "every-sheet.jpg"
        result = self.run_kestrel("thumb", str(self.sample), "-o", str(sheet),
                                  "--every", "0.2", "--force")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertGreater(sheet.stat().st_size, 500)
        self.assertIn("5-frame 3×2 contact sheet", result.stdout)
        result = self.run_kestrel("thumb", str(self.sample), "--every", "1000", "--force")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("yields no frames", result.stderr)
        result = self.run_kestrel("thumb", str(self.sample), "--every", "0", "--force")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("greater than zero", result.stderr)
        result = self.run_kestrel("thumb", str(self.sample), "--every", "0.2",
                                  "--smart", "--force")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("cannot be combined", result.stderr)

    def test_thumb_every_never_drops_samples(self):
        # Ten samples do not fit a fixed 3x3 sheet. Refuse before writing
        # rather than silently keeping the first nine frames.
        out = self.tmp / "every-cramped.jpg"
        result = self.run_kestrel("thumb", str(self.sample), "-o", str(out),
                                  "--every", "0.1", "--grid", "3x3")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("yields 10 frames", result.stderr)
        self.assertIn("holds 9", result.stderr)
        self.assertIn("drop --grid", result.stderr)
        self.assertFalse(out.exists())
        self.assertNotIn("Traceback", result.stderr)

        # More samples than one 100-cell sheet can hold are refused too.
        result = self.run_kestrel("thumb", str(self.sample), "-o",
                                  str(self.tmp / "every-dense.jpg"),
                                  "--every", "0.005")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("more than one 10×10 sheet", result.stderr)
        self.assertIn("longer --every", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

        # The smallest subnormal interval makes duration/interval overflow to
        # infinity. That used to reach int(math.ceil(...)) and print a raw
        # OverflowError traceback instead of refusing the sample rate.
        tiny = "0." + "0" * 323 + "5"
        self.assertEqual(float(tiny), 5e-324)
        result = self.run_kestrel("thumb", str(self.sample), "-o",
                                  str(self.tmp / "every-tiny.jpg"),
                                  "--every", tiny)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("more frames than a 10×10 sheet", result.stderr)
        self.assertIn("longer --every", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertFalse((self.tmp / "every-tiny.jpg").exists())

    def test_thumb_grid_keeps_sampling_short_clips(self):
        clip = self.tmp / "short-grid.mp4"
        subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30:duration=0.2",
            "-c:v", "libx264", "-preset", "ultrafast", str(clip),
        ], check=True, capture_output=True, text=True)
        out = self.tmp / "short-grid.jpg"
        result = self.run_kestrel("thumb", str(clip), "-o", str(out),
                                  "--grid", "3x3", "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        # Nine cells over 0.2s needs 45 fps; clamping to 25 fps used to leave
        # four cells blank even though the grid promises to fill them.
        self.assertIn("fps=1/0.022222", result.stdout)
        self.assertNotIn("nb_frames", result.stdout)

    def test_studio_refuses_a_file_at_the_inbox_path(self):
        folder = self.tmp / "studio-inbox-file"
        folder.mkdir()
        (folder / "inbox").write_text("not a folder", encoding="utf-8")
        result = self.run_kestrel("studio", "--dir", str(folder),
                                  "--port", "0", "--no-open", timeout=20)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("Studio inbox is not a folder", result.stderr)
        self.assertIn("remove the file", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_studio_auto_resolves_each_input(self):
        from kestrel.studio import Job, Studio
        studio = Studio(self.engine, self.tmp / "studio-auto")
        try:
            song = studio.inbox / "song.m4a"
            result = self.run_kestrel("audio", str(self.sample), "-o", str(song),
                                      "--duration", "0.4")
            self.assertEqual(result.returncode, 0, result.stderr)
            photo = studio.inbox / "photo.jpg"
            result = self.run_kestrel("thumb", str(self.sample), "-o", str(photo))
            self.assertEqual(result.returncode, 0, result.stderr)
            clip = studio.inbox / "clip.mp4"
            shutil.copy(self.sample, clip)

            jobs = {}
            for source in (song, photo, clip):
                job = Job(id=source.stem, input=str(source), name=source.name,
                          output=str(studio.unique_output(source, "auto")),
                          preset="auto", quality="balanced")
                studio._work(job, {"target_size": "80K"} if source == photo else {})
                jobs[source.name] = job
            self.assertEqual(Path(jobs["song.m4a"].output).suffix, ".ogg")
            self.assertEqual(Path(jobs["photo.jpg"].output).suffix, ".jpg")
            self.assertEqual(Path(jobs["clip.mp4"].output).suffix, ".mp4")
            for job in jobs.values():
                self.assertEqual(job.status, "done", (job.name, job.error))
                self.assertTrue(Path(job.output).is_file(), job.output)
            self.assertIsNone(self.probe(Path(jobs["song.m4a"].output)).get("video"))
            self.assertFalse(Path(jobs["photo.jpg"].output).name.endswith(".mp4"))
        finally:
            studio.pool.shutdown()

    def test_studio_thumbnail_falls_back_for_short_clips(self):
        from kestrel.studio import Job, Studio
        studio = Studio(self.engine, self.tmp / "studio-short")
        try:
            clip = studio.inbox / "short.mp4"
            made = subprocess.run([
                str(self.engine.path), "-hide_banner", "-loglevel", "error",
                "-y", "-f", "lavfi", "-i",
                "testsrc2=size=160x90:rate=24:duration=0.4",
                "-c:v", "libx264", "-preset", "ultrafast", str(clip),
            ], capture_output=True, text=True)
            self.assertEqual(made.returncode, 0, made.stderr)
            job = Job(id="short", input=str(clip), name=clip.name,
                      output=str(studio.directory / "short-out.mp4"),
                      preset="web", quality="balanced")
            # A seek to one second lands past the end of this clip. The engine
            # can exit successfully without writing a frame, which used to
            # leave the Studio tile permanently blank. The thumbnailer must
            # retry from the start and cache only a non-empty image.
            thumb = studio.thumbnail(job)
            self.assertIsNotNone(thumb)
            self.assertTrue(thumb.is_file())
            self.assertGreater(thumb.stat().st_size, 0)
            self.assertEqual(studio.thumbnail(job), thumb)
        finally:
            studio.pool.shutdown()

    def test_studio_thumbnail_seeks_inside_an_mpegts_preview(self):
        from kestrel.studio import Job, Studio
        studio = Studio(self.engine, self.tmp / "studio-ts")
        try:
            source = studio.inbox / "preview.ts"
            made = subprocess.run([
                str(self.engine.path), "-hide_banner", "-loglevel", "error",
                "-y", "-f", "lavfi", "-i",
                "testsrc2=size=320x180:rate=24:duration=3",
                "-c:v", "libx264", "-preset", "ultrafast", "-g", "24",
                "-f", "mpegts", str(source),
            ], capture_output=True, text=True)
            self.assertEqual(made.returncode, 0, made.stderr)
            job = Job(id="preview", input=str(source), name=source.name,
                      output=str(studio.directory / "preview-out.mp4"),
                      preset="web", quality="balanced")
            thumb = studio.thumbnail(job)
            self.assertIsNotNone(thumb)
            control = studio.directory / "preview-first.jpg"
            # The same first frame the old fallback would have shown.
            self.engine.run([
                "-i", str(source), "-frames:v", "1",
                "-vf", "scale=480:-2:flags=lanczos", "-q:v", "4",
                "-y", str(control),
            ], progress=False)
            self.assertNotEqual(thumb.read_bytes(), control.read_bytes(),
                                "the TS preview fell back to frame zero")
        finally:
            studio.pool.shutdown()

    def test_studio_thumbnail_tonemaps_hdr_sources(self):
        from kestrel.studio import Job, Studio
        studio = Studio(self.engine, self.tmp / "studio-hdr")
        try:
            hdr = studio.inbox / "hdr.mp4"
            shutil.copyfile(self.hdr_sample, hdr)
            job = Job(id="hdr", input=str(hdr), name=hdr.name,
                      output=str(studio.directory / "hdr-out.mp4"),
                      preset="web", quality="balanced")
            with mock.patch.object(self.engine, "run",
                                   wraps=self.engine.run) as run:
                thumb = studio.thumbnail(job)
            self.assertIsNotNone(thumb)
            self.assertTrue(thumb.is_file())
            commands = [" ".join(call.args[0]) for call in run.call_args_list]
            self.assertTrue(commands)
            self.assertTrue(any("zscale=tin=smpte2084" in command
                                for command in commands), commands)
        finally:
            studio.pool.shutdown()

    def test_studio_thumbnail_skips_non_regular_inputs(self):
        from kestrel.studio import Job, Studio
        if not hasattr(os, "mkfifo"):
            self.skipTest("this platform has no named pipes")
        studio = Studio(self.engine, self.tmp / "studio-pipe")
        try:
            pipe = studio.inbox / "pipe.mp4"
            os.mkfifo(pipe)
            job = Job(id="pipe", input=str(pipe), name=pipe.name,
                      output=str(studio.directory / "pipe-out.mp4"),
                      preset="web", quality="balanced")
            with mock.patch.object(self.engine, "run") as run:
                # Opening the pipe in the engine would block forever, so the
                # thumbnailer must refuse it before starting a process.
                self.assertIsNone(studio.thumbnail(job))
                run.assert_not_called()
        finally:
            studio.pool.shutdown()

    def test_recipe_trim_passes_quality_through(self):
        from kestrel import recipe as recipe_mod
        from kestrel.util import Palette
        recipe = self.tmp / "trim-quality.json"
        recipe.write_text(json.dumps({
            "input": str(self.sample),
            "steps": [{"op": "trim", "copy": False, "preset": "web",
                       "quality": "small",
                       "output": str(self.tmp / "trim-quality.mp4")}],
        }))
        captured = {}

        def fake_trim(engine, opts, palette, probe_info=None,
                      warnings_out=None):
            captured.update(opts.__dict__)
            return 0

        with mock.patch.object(recipe_mod.commands, "trim", fake_trim):
            code = recipe_mod.run_recipe(self.engine, recipe, {}, Palette(enabled=False),
                                         quiet=True)
        self.assertEqual(code, 0)
        self.assertEqual(captured["quality"], "small")
        self.assertFalse(captured["copy"])

    def test_studio_job_honors_target_bitrate(self):
        from kestrel.studio import Job, Studio
        studio = Studio(self.engine, self.tmp / "studio-bitrate")
        try:
            clip = studio.inbox / "clip.mp4"
            shutil.copy(self.sample, clip)
            job = Job(id="bitrate", input=str(clip), name=clip.name,
                      output=str(studio.unique_output(clip, "web")),
                      preset="web", quality="balanced")
            studio._work(job, {"target_bitrate": "200k"})
            self.assertEqual(job.status, "done", job.error)
            self.assertTrue(Path(job.output).is_file())
            self.assertTrue(self.probe(Path(job.output)).get("video"))
        finally:
            studio.pool.shutdown()

    def test_thumb_honors_progress_mode(self):
        output = self.tmp / "thumb-progress.jpg"
        result = self.run_kestrel("thumb", str(self.sample), "-o", str(output),
                                  "--progress", "json", "--force")
        self.assertEqual(result.returncode, 0, result.stderr)
        events = [json.loads(line) for line in result.stderr.splitlines()
                  if line.startswith("{")]
        self.assertTrue(any(event.get("event") == "start" for event in events),
                        result.stderr)
        self.assertEqual(events[-1].get("event"), "end")

    def test_thumb_resizes_a_still_image(self):
        photo = self.tmp / "still-source.jpg"
        self.assertEqual(self.run_kestrel("thumb", str(self.sample), "-o",
                                          str(photo)).returncode, 0)
        resized = self.tmp / "still-resized.jpg"
        result = self.run_kestrel("thumb", str(photo), "-o", str(resized),
                                  "--width", "160")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("resized still image", result.stdout)
        self.assertEqual(self.probe(resized)["video"]["width"], 160)
        for args, needle in (
            (("--grid", "3x3"), "contact sheets need a timed clip"),
            (("--every", "1"), "contact sheets need a timed clip"),
            (("--smart",), "contact sheets need a timed clip"),
            (("--at", "0.1"), "--at does not apply to a still image"),
        ):
            result = self.run_kestrel("thumb", str(photo), "-o",
                                      str(self.tmp / "nope.jpg"), *args)
            self.assertEqual(result.returncode, 2, (args, result.stderr))
            self.assertIn(needle, result.stderr, args)
            self.assertNotIn("Traceback", result.stderr, args)

    def test_smart_thumbnails_explain_static_clips(self):
        static = self.tmp / "static.mp4"
        subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "color=c=black:s=160x90:r=24", "-t", "1",
            "-c:v", "libx264", "-preset", "ultrafast", str(static),
        ], check=True, capture_output=True)
        result = self.run_kestrel("thumb", str(static),
                                  "-o", str(self.tmp / "static.jpg"),
                                  "--smart", "--force")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no scene changes", result.stderr)
        self.assertIn("--grid", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_smart_thumbnails_pick_scene_changes(self):
        scene = self.tmp / "scene.mp4"
        subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "color=c=black:s=160x90:r=24:d=1",
            "-f", "lavfi", "-i", "color=c=white:s=160x90:r=24:d=1",
            "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0",
            "-c:v", "libx264", "-preset", "ultrafast", str(scene),
        ], check=True, capture_output=True)
        sheet = self.tmp / "scene.jpg"
        result = self.run_kestrel("thumb", str(scene), "-o", str(sheet),
                                  "--smart", "--force")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertGreater(sheet.stat().st_size, 500)

    def test_concat_lists_resolve_relative_paths_and_fail_cleanly(self):
        folder = self.tmp / "concat-lists"
        folder.mkdir()
        shutil.copy(self.sample, folder / "a.mp4")
        shutil.copy(self.sample, folder / "b.mp4")
        listfile = folder / "clips.txt"
        listfile.write_bytes(b"\xef\xbb\xbf# two clips\n\na.mp4\nb.mp4\n")
        joined = self.tmp / "joined-list.mp4"
        result = self.run_kestrel("concat", str(listfile), "-o", str(joined),
                                  "--force")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertAlmostEqual(self.probe(joined)["duration"], 2.0, delta=0.3)

        missing = self.run_kestrel("concat", str(folder / "missing.txt"),
                                   "-o", str(self.tmp / "missing-list.mp4"))
        self.assertEqual(missing.returncode, 2, missing.stderr)
        self.assertIn("concat list not found", missing.stderr)
        directory = folder / "folder.txt"
        directory.mkdir()
        not_file = self.run_kestrel("concat", str(directory), "-o",
                                    str(self.tmp / "directory-list.mp4"))
        self.assertEqual(not_file.returncode, 2, not_file.stderr)
        self.assertIn("not a concat list file", not_file.stderr)
        binary = folder / "binary.txt"
        binary.write_bytes(b"\xff\xfe\x00\x00")
        invalid = self.run_kestrel("concat", str(binary), "-o",
                                   str(self.tmp / "binary-list.mp4"))
        self.assertEqual(invalid.returncode, 2, invalid.stderr)
        self.assertIn("is not UTF-8 text", invalid.stderr)
        for result in (missing, not_file, invalid):
            self.assertNotIn("Traceback", result.stderr)

        empty = folder / "empty.txt"
        empty.write_text("# no entries yet\n\n")
        result = self.run_kestrel("concat", str(empty), "-o",
                                  str(self.tmp / "empty-list.mp4"))
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("needs at least two paths", result.stderr)
        self.assertIn("add another media path", result.stderr)
        one = folder / "one.txt"
        one.write_text("a.mp4\n")
        result = self.run_kestrel("concat", str(one), "-o",
                                  str(self.tmp / "one-list.mp4"))
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("needs at least two paths", result.stderr)
        short_missing = folder / "short-missing.txt"
        short_missing.write_text("absent.mp4\n")
        result = self.run_kestrel("concat", str(short_missing), "-o",
                                  str(self.tmp / "short-missing.mp4"))
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("no such file", result.stderr)
        self.assertNotIn("needs at least two", result.stderr)
        folder_entry = folder / "folder-entry.txt"
        folder_entry.write_text(".\n")
        result = self.run_kestrel("concat", str(folder_entry), "-o",
                                  str(self.tmp / "folder-entry.mp4"))
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("not a media file", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        nul_entry = folder / "nul-entry.txt"
        nul_entry.write_bytes(b"a.mp4\nb\x00.mp4\n")
        result = self.run_kestrel("concat", str(nul_entry), "-o",
                                  str(self.tmp / "nul-list.mp4"), "--dry-run")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("contains a NUL character", result.stderr)
        self.assertIn("plain text path", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_concat_list_keeps_significant_spaces(self):
        folder = self.tmp / "concat-space-list"
        folder.mkdir()

        def make_clip(path, colour):
            made = subprocess.run([
                str(self.engine.path), "-hide_banner", "-loglevel", "error",
                "-y", "-f", "lavfi", "-i",
                f"color=c={colour}:s=64x64:d=1:r=10", "-c:v", "libx264",
                "-pix_fmt", "yuv420p", str(path),
            ], capture_output=True, text=True)
            self.assertEqual(made.returncode, 0, made.stderr)

        # Both names exist; the list asks for the one with a trailing space.
        # Trimming the line used to join the blue clip without a word.
        make_clip(folder / "clip.mp4", "blue")
        make_clip(folder / "red.mp4", "red")
        os.replace(folder / "red.mp4", folder / "clip.mp4 ")
        listfile = folder / "space.txt"
        listfile.write_text(f"{folder}/clip.mp4 \n{folder}/clip.mp4 \n",
                            encoding="utf-8")
        joined = self.tmp / "joined-space.mp4"
        result = self.run_kestrel("concat", str(listfile), "-o", str(joined),
                                  "--force", "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        frame = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error",
            "-i", str(joined), "-vf", "scale=1:1:flags=area,format=rgb24",
            "-frames:v", "1", "-f", "rawvideo", "-",
        ], capture_output=True)
        self.assertEqual(frame.returncode, 0, frame.stderr)
        self.assertGreater(frame.stdout[0], 200)   # red
        self.assertLess(frame.stdout[2], 60)

        # Indentation is still accepted when only the trimmed name exists:
        # the literal line is tried first, then the trimmed form.
        indented = folder / "indented.txt"
        indented.write_text("  clip.mp4\n  clip.mp4\n", encoding="utf-8")
        result = self.run_kestrel("concat", str(indented), "-o",
                                  str(self.tmp / "joined-indented.mp4"),
                                  "--force", "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_concat_stream_copy_checks_audio(self):
        aac = self.tmp / "aac.m4a"
        mp3 = self.tmp / "mp3.mp3"
        self.assertEqual(self.run_kestrel("audio", str(self.sample), "-o", str(aac),
                                          "--duration", "0.3", "--force").returncode, 0)
        self.assertEqual(self.run_kestrel("audio", str(self.sample), "-o", str(mp3),
                                          "--duration", "0.3", "--force").returncode, 0)
        result = self.run_kestrel("concat", str(aac), str(mp3),
                                  "-o", str(self.tmp / "mixed.m4a"), "--force")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("share audio format", result.stderr)
        mute = self.tmp / "mute.mp4"
        self.assertEqual(self.run_kestrel("convert", str(self.sample), "-o", str(mute),
                                          "--no-audio", "--force").returncode, 0)
        result = self.run_kestrel("concat", str(self.sample), str(mute),
                                  "-o", str(self.tmp / "silent-half.mp4"), "--force")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("some inputs have audio", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_concat_refuses_flac_stream_copy_duration_header(self):
        # FLAC's STREAMINFO says how many samples the file holds. The muxer
        # keeps the first clip's count across a packet copy, so the joined
        # file decodes to its full length but every header reader reports
        # half of it. Re-encoding writes a truthful header.
        first = self.tmp / "concat-first.flac"
        second = self.tmp / "concat-second.flac"
        for path in (first, second):
            result = self.run_kestrel("audio", str(self.sample), "-o", str(path),
                                      "--codec", "flac", "--duration", "0.4",
                                      "--force")
            self.assertEqual(result.returncode, 0, result.stderr)
        out = self.tmp / "concat-joined.flac"
        result = self.run_kestrel("concat", str(first), str(second),
                                  "-o", str(out), "--force")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("FLAC stream copy", result.stderr)
        self.assertIn("wrong length", result.stderr)
        self.assertIn("--reencode", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertFalse(out.exists())

        # Matroska stores its own duration, so the same copy is safe there.
        mka = self.tmp / "concat-joined.mka"
        result = self.run_kestrel("concat", str(first), str(second),
                                  "-o", str(mka), "--force")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertAlmostEqual(self.probe(mka)["duration"], 0.8, delta=0.2)

        # The suggested re-encode is lossless and restores a truthful
        # duration in the FLAC header.
        reencoded = self.tmp / "concat-joined-reencoded.flac"
        result = self.run_kestrel("concat", str(first), str(second),
                                  "-o", str(reencoded), "--reencode", "--force")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertAlmostEqual(self.probe(reencoded)["duration"], 0.8, delta=0.2)

    def test_concat_refuses_chapters_and_data_tracks(self):
        metadata = self.tmp / "concat-chapters.txt"
        metadata.write_text(
            ";FFMETADATA1\n"
            "[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=1000\ntitle=Intro\n"
            "[CHAPTER]\nTIMEBASE=1/1000\nSTART=1000\nEND=2000\ntitle=Main\n",
            encoding="utf-8")
        chaptered = self.tmp / "concat-chapters.mkv"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(self.sample), "-i", str(metadata), "-map", "0",
            "-map_metadata", "1", "-map_chapters", "1", "-c", "copy",
            str(chaptered),
        ], capture_output=True, text=True)
        self.assertEqual(made.returncode, 0, made.stderr)
        self.assertEqual(self.probe(chaptered)["chapters"], 2)

        timecode = self.tmp / "concat-timecode.mp4"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(self.sample), "-timecode", "01:00:00:00", "-c", "copy",
            str(timecode),
        ], capture_output=True, text=True)
        self.assertEqual(made.returncode, 0, made.stderr)
        self.assertEqual(self.probe(timecode)["streams"], 3)

        for source, needle in (
                (chaptered, "chapter marker"),
                (timecode, "data track"),
        ):
            for extra in ((), ("--reencode",)):
                refused = self.run_kestrel(
                    "concat", str(source), str(source), "-o",
                    str(self.tmp / "concat-lossy.mkv"), "--dry-run", *extra)
                self.assertEqual(refused.returncode, 2, refused.stderr)
                self.assertIn(needle, refused.stderr)
                self.assertIn("--strip-metadata", refused.stderr)
                self.assertNotIn("Traceback", refused.stderr)
                self.assertFalse((self.tmp / "concat-lossy.mkv").exists())

        stripped = self.tmp / "concat-stripped.mkv"
        kept = self.run_kestrel("concat", str(chaptered), str(chaptered),
                                "-o", str(stripped), "--strip-metadata",
                                "--force")
        self.assertEqual(kept.returncode, 0, kept.stderr)
        self.assertEqual(self.probe(stripped)["chapters"], 0)

        stripped_mp4 = self.tmp / "concat-stripped.mp4"
        kept = self.run_kestrel("concat", str(timecode), str(timecode),
                                "-o", str(stripped_mp4), "--strip-metadata",
                                "--force")
        self.assertEqual(kept.returncode, 0, kept.stderr)
        info = self.probe(stripped_mp4)
        self.assertEqual(info["streams"], 2)
        self.assertEqual(info["chapters"], 0)

        dry = self.run_kestrel("concat", str(timecode), str(timecode), "-o",
                               str(self.tmp / "concat-stripped-re.mkv"),
                               "--reencode", "--strip-metadata", "--dry-run")
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertIn("-map_chapters -1", dry.stdout)

    def test_concat_track_layouts_are_never_silently_dropped(self):
        captions = self.tmp / "layout-captions.srt"
        captions.write_text("1\n00:00:00,000 --> 00:00:01,000\nHello\n",
                            encoding="utf-8")
        with_subs = self.tmp / "layout-subs.mp4"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(self.sample), "-i", str(captions), "-map", "0",
            "-map", "1:0", "-c", "copy", "-c:s", "mov_text", str(with_subs),
        ], capture_output=True, text=True)
        self.assertEqual(made.returncode, 0, made.stderr)
        self.assertEqual(self.probe(with_subs)["subtitles"], 1)

        two_audio = self.tmp / "layout-two-audio.mp4"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(self.sample), "-map", "0:v:0", "-map", "0:a:0",
            "-map", "0:a:0", "-c", "copy", str(two_audio),
        ], capture_output=True, text=True)
        self.assertEqual(made.returncode, 0, made.stderr)
        self.assertEqual(self.probe(two_audio)["streams"], 3)

        for first, second, needle in (
                (self.sample, with_subs, "different track layout"),
                (self.sample, two_audio, "different track layout"),
                (two_audio, with_subs, "track 3 differs"),
        ):
            refused = self.run_kestrel(
                "concat", str(first), str(second), "-o",
                str(self.tmp / "layout-refused.mp4"), "--dry-run")
            self.assertEqual(refused.returncode, 2, refused.stderr)
            self.assertIn(needle, refused.stderr)
            self.assertNotIn("Traceback", refused.stderr)
            self.assertFalse((self.tmp / "layout-refused.mp4").exists())

        for source, needle in (
                (with_subs, "cannot carry"),
                (two_audio, "--reencode keeps one"),
        ):
            refused = self.run_kestrel(
                "concat", str(source), str(source), "-o",
                str(self.tmp / "layout-reencoded.mp4"), "--reencode", "--dry-run")
            self.assertEqual(refused.returncode, 2, refused.stderr)
            self.assertIn(needle, refused.stderr)
            self.assertIn("stream-copy clips", refused.stderr)
            self.assertNotIn("Traceback", refused.stderr)

        # Matching layouts keep their extra tracks on a stream copy; the
        # refusal above must not turn into a blanket ban.
        joined = self.tmp / "layout-preserved.mp4"
        copied = self.run_kestrel("concat", str(with_subs), str(with_subs),
                                  "-o", str(joined), "--force")
        self.assertEqual(copied.returncode, 0, copied.stderr)
        self.assertEqual(self.probe(joined)["subtitles"], 1)
        self.assertEqual(self.probe(joined)["streams"], 3)

    def test_concat_refuses_mismatched_track_languages(self):
        captions = self.tmp / "language.srt"
        captions.write_text("1\n00:00:00,000 --> 00:00:00,800\nHello\n",
                            encoding="utf-8")
        tagged = {}
        for name, language in (("english", "eng"), ("spanish", "spa")):
            path = self.tmp / f"language-{name}.mkv"
            made = subprocess.run([
                str(self.engine.path), "-hide_banner", "-loglevel", "error",
                "-y", "-i", str(self.sample), "-i", str(captions), "-map",
                "0", "-map", "1:0", "-c", "copy",
                "-metadata:s:a:0", f"language={language}",
                "-metadata:s:s:0", f"language={language}", str(path),
            ], capture_output=True, text=True)
            self.assertEqual(made.returncode, 0, made.stderr)
            info = self.probe(path)
            self.assertEqual(info["audio_tracks"][0]["language"], language)
            self.assertEqual(info["subtitle_tracks"][0]["language"], language)
            tagged[name] = path

        refused = self.run_kestrel(
            "concat", str(tagged["english"]), str(tagged["spanish"]),
            "-o", str(self.tmp / "language-joined.mkv"), "--dry-run")
        self.assertEqual(refused.returncode, 2, refused.stderr)
        self.assertIn("language 'spa' vs 'eng'", refused.stderr)
        self.assertIn("--strip-metadata", refused.stderr)
        self.assertNotIn("Traceback", refused.stderr)

        # A same-language join is still safe, and an explicit metadata strip
        # is the escape hatch when the labels themselves are unwanted.
        same = self.run_kestrel(
            "concat", str(tagged["english"]), str(tagged["english"]),
            "-o", str(self.tmp / "language-same.mkv"), "--dry-run")
        self.assertEqual(same.returncode, 0, same.stderr)

        stripped = self.tmp / "language-stripped.mkv"
        result = self.run_kestrel(
            "concat", str(tagged["english"]), str(tagged["spanish"]),
            "-o", str(stripped), "--strip-metadata")
        self.assertEqual(result.returncode, 0, result.stderr)
        info = self.probe(stripped)
        self.assertIsNone(info["audio_tracks"][0]["language"])
        self.assertIsNone(info["subtitle_tracks"][0]["language"])

    def test_concat_preserves_dispositions_and_refuses_mismatches(self):
        captions = self.tmp / "disposition.srt"
        captions.write_text("1\n00:00:00,000 --> 00:00:00,800\nHello\n",
                            encoding="utf-8")
        tagged = {}
        for name, flag in (("default", "default"), ("forced", "forced")):
            path = self.tmp / f"disposition-{name}.mkv"
            made = subprocess.run([
                str(self.engine.path), "-hide_banner", "-loglevel", "error",
                "-y", "-i", str(self.sample), "-i", str(captions), "-map",
                "0", "-map", "1:0", "-c", "copy",
                "-disposition:a:0", "default",
                "-disposition:s:0", flag, str(path),
            ], capture_output=True, text=True)
            self.assertEqual(made.returncode, 0, made.stderr)
            info = self.probe(path)
            self.assertEqual(info["audio_tracks"][0]["disposition"], "default")
            self.assertEqual(info["subtitle_tracks"][0]["disposition"], flag)
            tagged[name] = path

        refused = self.run_kestrel(
            "concat", str(tagged["default"]), str(tagged["forced"]),
            "-o", str(self.tmp / "disposition-joined.mkv"), "--dry-run")
        self.assertEqual(refused.returncode, 2, refused.stderr)
        self.assertIn("disposition 'forced' vs 'default'", refused.stderr)
        self.assertIn("--strip-metadata", refused.stderr)
        self.assertNotIn("Traceback", refused.stderr)

        stripped = self.tmp / "disposition-stripped.mkv"
        result = self.run_kestrel(
            "concat", str(tagged["default"]), str(tagged["forced"]),
            "-o", str(stripped), "--strip-metadata")
        self.assertEqual(result.returncode, 0, result.stderr)
        info = self.probe(stripped)
        self.assertEqual(info["audio_tracks"][0]["disposition"], "")
        self.assertEqual(info["subtitle_tracks"][0]["disposition"], "")

        # The concat demuxer used to drop dispositions even when every input
        # agreed. A matching forced track must stay forced after the join.
        joined = self.tmp / "disposition-matching.mkv"
        result = self.run_kestrel(
            "concat", str(tagged["forced"]), str(tagged["forced"]),
            "-o", str(joined))
        self.assertEqual(result.returncode, 0, result.stderr)
        info = self.probe(joined)
        self.assertEqual(info["audio_tracks"][0]["disposition"], "default")
        self.assertEqual(info["subtitle_tracks"][0]["disposition"], "forced")

    def test_concat_refuses_mismatched_track_titles(self):
        tagged = {}
        for name, title in (("english", "English commentary"),
                            ("spanish", "Spanish commentary")):
            path = self.tmp / f"title-{name}.mkv"
            made = subprocess.run([
                str(self.engine.path), "-hide_banner", "-loglevel", "error",
                "-y", "-i", str(self.sample), "-map", "0", "-c", "copy",
                "-metadata:s:a:0", "language=eng",
                "-metadata:s:a:0", f"title={title}",
                "-disposition:a:0", "default", str(path),
            ], capture_output=True, text=True)
            self.assertEqual(made.returncode, 0, made.stderr)
            info = self.probe(path)
            self.assertEqual(info["audio_tracks"][0]["title"], title)
            self.assertEqual(info["audio_tracks"][0]["disposition"], "default")
            tagged[name] = path

        # The demuxer path labels every segment with the first clip's title.
        refused = self.run_kestrel(
            "concat", str(tagged["english"]), str(tagged["spanish"]),
            "-o", str(self.tmp / "title-joined.mkv"), "--dry-run")
        self.assertEqual(refused.returncode, 2, refused.stderr)
        self.assertIn("title 'Spanish commentary' vs 'English commentary'",
                      refused.stderr)
        self.assertIn("--strip-metadata", refused.stderr)
        self.assertNotIn("Traceback", refused.stderr)

        # The filter path creates one fresh track, so it must not apply one
        # clip's title to the whole join either.
        reencode = self.run_kestrel(
            "concat", str(tagged["english"]), str(tagged["spanish"]),
            "-o", str(self.tmp / "title-reencoded.mkv"), "--reencode",
            "--dry-run")
        self.assertEqual(reencode.returncode, 2, reencode.stderr)
        self.assertIn("different audio track label", reencode.stderr)
        self.assertIn("--strip-metadata", reencode.stderr)

        # Matching labels survive a re-encode instead of being dropped.
        joined = self.tmp / "title-matching.mkv"
        result = self.run_kestrel(
            "concat", str(tagged["english"]), str(tagged["english"]),
            "-o", str(joined), "--reencode")
        self.assertEqual(result.returncode, 0, result.stderr)
        info = self.probe(joined)
        self.assertEqual(info["audio_tracks"][0]["language"], "eng")
        self.assertEqual(info["audio_tracks"][0]["title"],
                         "English commentary")
        self.assertEqual(info["audio_tracks"][0]["disposition"], "default")

    def test_concat_stream_copy_checks_channel_layout(self):
        first = self.tmp / "layout-51.wav"
        second = self.tmp / "layout-51-side.wav"
        for path, layout in ((first, "5.1"), (second, "5.1(side)")):
            made = subprocess.run([
                str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i",
                f"anullsrc=channel_layout={layout}:sample_rate=48000",
                "-t", "0.3", "-c:a", "pcm_s16le", str(path),
            ], capture_output=True, text=True)
            self.assertEqual(made.returncode, 0, made.stderr)
            self.assertEqual(self.probe(path)["audio"]["layout"], layout)
        result = self.run_kestrel("concat", str(first), str(second),
                                  "-o", str(self.tmp / "mixed-layout.wav"),
                                  "--force")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("do not share a channel layout", result.stderr)
        self.assertIn("5.1(side)", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        joined = self.tmp / "mixed-layout-reencoded.wav"
        result = self.run_kestrel("concat", str(first), str(second),
                                  "-o", str(joined), "--reencode", "-p", "audio",
                                  "--force")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.probe(joined)["audio"]["layout"], "5.1")

    def test_concat_reencode_ignores_impossible_audio_metadata(self):
        base = self.tmp / "impossible-rate-base.wav"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
            "-t", "0.3", "-c:a", "pcm_s16le", str(base),
        ], capture_output=True, text=True)
        self.assertEqual(made.returncode, 0, made.stderr)
        # A WAV header can claim any 32-bit sample rate. One gigahertz is
        # structurally readable but not usable audio, and used to flow into
        # concat's aresample filter and into the output file.
        data = bytearray(base.read_bytes())
        data[24:28] = (1_000_000_000).to_bytes(4, "little")
        broken = self.tmp / "impossible-rate.wav"
        broken.write_bytes(data)
        second = self.tmp / "impossible-rate-b.wav"
        shutil.copyfile(broken, second)
        info = self.probe(broken)
        self.assertIsNone(info["audio"]["sample_rate"])
        self.assertEqual(info["audio"]["channels"], 1)

        refused = self.run_kestrel("concat", str(broken), str(second), "-o",
                                   str(self.tmp / "impossible-copy.wav"), "--force")
        self.assertEqual(refused.returncode, 2, refused.stderr)
        self.assertIn("unreadable audio", refused.stderr)
        self.assertNotIn("Traceback", refused.stderr)

        # Re-encoding cannot recover the real sample count either: the bogus
        # rate also makes FFmpeg see almost no audio. Refuse rather than write
        # a valid-looking file with an empty track.
        reencode = self.run_kestrel("concat", str(broken), str(second), "-o",
                                    str(self.tmp / "impossible-reencoded.wav"),
                                    "--reencode", "-p", "audio", "--force")
        self.assertEqual(reencode.returncode, 2, reencode.stderr)
        self.assertIn("unreadable audio", reencode.stderr)
        self.assertNotIn("Traceback", reencode.stderr)
        self.assertFalse((self.tmp / "impossible-reencoded.wav").exists())

    def test_concat_reencode_audio_only(self):
        first = self.tmp / "join-audio-a.m4a"
        second = self.tmp / "join-audio-b.mp3"
        self.assertEqual(self.run_kestrel("audio", str(self.sample), "-o", str(first),
                                          "--duration", "0.3", "--channels", "2",
                                          "--force").returncode, 0)
        self.assertEqual(self.run_kestrel("audio", str(self.sample), "-o", str(second),
                                          "--duration", "0.3", "--channels", "1",
                                          "--sample-rate", "44100",
                                          "--force").returncode, 0)
        joined = self.tmp / "join-audio.m4a"
        dry = self.run_kestrel("concat", str(first), str(second), "-o", str(joined),
                               "--reencode", "--dry-run")
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertIn("concat=n=2:v=0:a=1", dry.stdout)
        self.assertIn("-c:a aac", dry.stdout)
        result = self.run_kestrel("concat", str(first), str(second), "-o", str(joined),
                                  "--reencode")
        self.assertEqual(result.returncode, 0, result.stderr)
        info = self.probe(joined)
        self.assertFalse(info["video"])
        self.assertTrue(info["audio"])
        self.assertEqual(info["audio"]["sample_rate"], 48000)
        self.assertEqual(info["audio"]["channels"], 2)
        self.assertAlmostEqual(info["duration"], 0.6, delta=0.2)

        # A video preset still chooses a codec the audio container can hold.
        opus = self.run_kestrel("concat", str(first), str(second), "-o",
                                str(self.tmp / "join-audio.opus"), "--reencode",
                                "--dry-run")
        self.assertEqual(opus.returncode, 0, opus.stderr)
        self.assertIn("-c:a libopus", opus.stdout)

        # Mixing timed video with audio-only files stays refused, and image
        # presets are not a way to join sound.
        mixed = self.run_kestrel("concat", str(self.sample), str(first), "-o",
                                 str(self.tmp / "join-mixed.mp4"), "--reencode")
        self.assertEqual(mixed.returncode, 2)
        self.assertIn("has no video track", mixed.stderr)
        self.assertNotIn("Traceback", mixed.stderr)
        image = self.run_kestrel("concat", str(first), str(second), "-o",
                                 str(self.tmp / "join-audio-image.m4a"),
                                 "--reencode", "-p", "thumbnail", "--force")
        self.assertEqual(image.returncode, 2)
        self.assertIn("audio or video preset", image.stderr)
        self.assertNotIn("Traceback", image.stderr)

    def test_concat_stream_copy_checks_container(self):
        result = self.run_kestrel("concat", str(self.sample), str(self.sample),
                                  "-o", str(self.tmp / "container-check.webm"),
                                  "--dry-run")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("WebM stream copy needs VP8, VP9 or AV1 video", result.stderr)
        self.assertIn("--reencode", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        good = self.run_kestrel("concat", str(self.sample), str(self.sample),
                                "-o", str(self.tmp / "container-check.mp4"),
                                "--dry-run")
        self.assertEqual(good.returncode, 0, good.stderr)
        self.assertIn("-c copy", good.stdout)

    def test_concat_rejects_mixed_streams_and_stills(self):
        sound = self.tmp / "concat-layout.m4a"
        self.assertEqual(self.run_kestrel("audio", str(self.sample), "-o",
                                          str(sound), "--duration", "0.3",
                                          "--force").returncode, 0)
        for inputs in ((self.sample, sound), (sound, self.sample)):
            result = self.run_kestrel("concat", *(str(path) for path in inputs),
                                      "-o", str(self.tmp / "mixed-streams.mp4"),
                                      "--force")
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn("some inputs have video and some do not",
                          result.stderr)
            self.assertNotIn("Traceback", result.stderr)
        still = self.tmp / "concat-still.png"
        made = self.run_kestrel("thumb", str(self.sample), "-o", str(still),
                                "--at", "0.1", "--force")
        self.assertEqual(made.returncode, 0, made.stderr)
        for extra in ((), ("--reencode",)):
            result = self.run_kestrel("concat", str(self.sample), str(still),
                                      "-o", str(self.tmp / "mixed-still.mp4"),
                                      "--force", *extra)
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn("is a still image, not a timed clip", result.stderr)
            self.assertNotIn("Traceback", result.stderr)

    def test_concat_stream_copy_checks_frame_rate(self):
        faster = self.tmp / "faster-30.mp4"
        made = self.run_kestrel("convert", str(self.sample), "-o", str(faster),
                                "--fps", "30", "--force")
        self.assertEqual(made.returncode, 0, made.stderr)
        result = self.run_kestrel("concat", str(self.sample), str(faster),
                                  "-o", str(self.tmp / "mixed-fps.mp4"), "--force")
        self.assertEqual(result.returncode, 2)
        self.assertIn("share a frame rate", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        joined = self.tmp / "mixed-fps-reencoded.mp4"
        result = self.run_kestrel("concat", str(self.sample), str(faster),
                                  "-o", str(joined), "--reencode", "--force")
        self.assertEqual(result.returncode, 0, result.stderr)
        info = self.probe(joined)
        self.assertAlmostEqual(float(info["video"]["fps"]), 24.0, delta=0.1)
        self.assertAlmostEqual(info["duration"], 2.0, delta=0.3)

    def test_concat_stream_copy_checks_pixel_format_and_rotation(self):
        tenbit = self.tmp / "tenbit-24.mp4"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=24",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
            "-t", "1", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30",
            "-pix_fmt", "yuv420p10le", "-c:a", "aac", "-b:a", "64k", str(tenbit),
        ], capture_output=True, text=True)
        self.assertEqual(made.returncode, 0, made.stderr)
        self.assertEqual(self.probe(tenbit)["video"]["pix_fmt"], "yuv420p10le")
        result = self.run_kestrel("concat", str(self.sample), str(tenbit),
                                  "-o", str(self.tmp / "mixed-depth.mp4"), "--force")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("do not share a pixel format", result.stderr)
        self.assertIn("yuv420p10le", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        joined = self.tmp / "mixed-depth-reencoded.mp4"
        result = self.run_kestrel("concat", str(self.sample), str(tenbit),
                                  "-o", str(joined), "--reencode", "--force")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.probe(joined)["video"]["pix_fmt"], "yuv420p")

        rotated = self.tmp / "rotated.mp4"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-display_rotation", "90", "-i", str(self.sample), "-c", "copy",
            str(rotated),
        ], capture_output=True, text=True)
        self.assertEqual(made.returncode, 0, made.stderr)
        self.assertEqual(self.probe(rotated)["video"]["rotation"], 90)
        result = self.run_kestrel("concat", str(self.sample), str(rotated),
                                  "-o", str(self.tmp / "mixed-rotation.mp4"),
                                  "--force")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("rotated differently", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_tonemap_on_sdr_is_skipped_with_a_warning(self):
        out = self.tmp / "sdr-tonemap.mp4"
        dry = self.run_kestrel("convert", str(self.sample), "-o", str(out),
                               "--preset", "web", "--tonemap", "--dry-run")
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertIn("already SDR", dry.stdout)
        self.assertNotIn("zscale", dry.stdout)
        result = self.run_kestrel("convert", str(self.sample), "-o", str(out),
                                  "--preset", "web", "--tonemap", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertTrue(any("already SDR" in warning
                            for warning in data["warnings"]), data["warnings"])
        self.assertFalse(data["video"]["hdr"])

    def test_gif_and_thumb_require_tonemap_for_hdr(self):
        hdr = self.hdr_sample
        self.assertTrue(self.probe(hdr)["video"]["hdr"])

        for command, suffix in (("gif", ".gif"), ("thumb", ".jpg")):
            refused = self.run_kestrel(
                command, str(hdr), "-o",
                str(self.tmp / f"hdr-refused{suffix}"), "--dry-run")
            self.assertEqual(refused.returncode, 2, refused.stderr)
            self.assertIn("is HDR", refused.stderr)
            self.assertIn("--tonemap", refused.stderr)
            self.assertNotIn("Traceback", refused.stderr)

        gif = self.tmp / "hdr-toned.gif"
        dry = self.run_kestrel("gif", str(hdr), "-o", str(gif),
                               "--tonemap", "--duration", "0.3", "--dry-run")
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertIn("zscale=tin=smpte2084", dry.stdout)
        result = self.run_kestrel("gif", str(hdr), "-o", str(gif),
                                  "--tonemap", "--duration", "0.3",
                                  "--width", "80", "--force")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertGreater(gif.stat().st_size, 100)

        sheet = self.tmp / "hdr-sheet.jpg"
        result = self.run_kestrel("thumb", str(hdr), "-o", str(sheet),
                                  "--tonemap", "--grid", "2x2",
                                  "--width", "80", "--force")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.probe(sheet).get("video") or {}).get("hdr"))

        warned = self.run_kestrel("thumb", str(self.sample), "-o",
                                  str(self.tmp / "sdr-toned.jpg"),
                                  "--tonemap", "--json")
        self.assertEqual(warned.returncode, 0, warned.stderr)
        data = json.loads(warned.stdout)
        self.assertTrue(any("already SDR" in warning
                            for warning in data["warnings"]), data["warnings"])

    def test_hdr_sources_need_tonemap_or_the_hdr_preset(self):
        hdr = self.hdr_sample
        self.assertTrue(self.probe(hdr)["video"]["hdr"])

        refused = self.run_kestrel("convert", str(hdr), "-o",
                                   str(self.tmp / "hdr-web.mp4"),
                                   "--preset", "web", "--dry-run")
        self.assertEqual(refused.returncode, 2, refused.stderr)
        self.assertIn("is HDR", refused.stderr)
        self.assertIn("without tone mapping", refused.stderr)
        self.assertIn("--tonemap", refused.stderr)
        self.assertNotIn("Traceback", refused.stderr)

        still = self.run_kestrel("convert", str(hdr), "-o",
                                 str(self.tmp / "hdr-still.jpg"),
                                 "--preset", "thumbnail", "--dry-run")
        self.assertEqual(still.returncode, 2, still.stderr)
        self.assertIn("flatten", still.stderr)

        contradictory = self.run_kestrel("convert", str(hdr), "-o",
                                         str(self.tmp / "hdr-keep.mkv"),
                                         "--preset", "hdr", "--tonemap",
                                         "--dry-run")
        self.assertEqual(contradictory.returncode, 2, contradictory.stderr)
        self.assertIn("--tonemap converts HDR to SDR", contradictory.stderr)

        wrong_source = self.run_kestrel("convert", str(self.sample), "-o",
                                        str(self.tmp / "sdr-as-hdr.mkv"),
                                        "--preset", "hdr", "--dry-run")
        self.assertEqual(wrong_source.returncode, 2, wrong_source.stderr)
        self.assertIn("needs an HDR source", wrong_source.stderr)

        kept = self.run_kestrel("convert", str(hdr), "-o",
                                str(self.tmp / "hdr-kept.mkv"),
                                "--preset", "auto", "--dry-run")
        self.assertEqual(kept.returncode, 0, kept.stderr)
        self.assertIn("preset       hdr", kept.stdout)
        self.assertIn("hdr10=1", kept.stdout)

        toned_dry = self.run_kestrel("convert", str(hdr), "-o",
                                     str(self.tmp / "hdr-toned.mp4"),
                                     "--preset", "web", "--tonemap", "--dry-run")
        self.assertEqual(toned_dry.returncode, 0, toned_dry.stderr)
        self.assertIn("zscale=tin=smpte2084:min=bt2020nc:pin=bt2020",
                      toned_dry.stdout)
        toned = self.run_kestrel("convert", str(hdr), "-o",
                                 str(self.tmp / "hdr-toned.mp4"),
                                 "--preset", "web", "--tonemap", "--json")
        self.assertEqual(toned.returncode, 0, toned.stderr)
        data = json.loads(toned.stdout)
        self.assertFalse(data["video"]["hdr"])
        self.assertEqual(data["video"]["color_transfer"], "bt709")

    def test_trim_dry_run_does_not_report_a_finished_output(self):
        output = self.tmp / "trim-preview.mp4"
        result = self.run_kestrel(
            "trim", str(self.sample), "-o", str(output), "--start", "0",
            "--duration", "0.2", "--reencode", "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("-c:v", result.stdout)
        self.assertNotIn("✓", result.stdout)
        self.assertFalse(output.exists())

    def test_hdr_preset_extras_only_go_to_their_encoder(self):
        default = self.run_kestrel(
            "convert", str(self.hdr_sample), "-o",
            str(self.tmp / "hdr-default.mkv"), "--preset", "hdr", "--dry-run")
        self.assertEqual(default.returncode, 0, default.stderr)
        self.assertIn("-x265-params", default.stdout)
        self.assertNotIn("not an HDR10 HEVC master", default.stdout)

        override = self.run_kestrel(
            "convert", str(self.hdr_sample), "-o",
            str(self.tmp / "hdr-x264.mkv"), "--preset", "hdr",
            "--codec", "libx264", "--dry-run")
        self.assertEqual(override.returncode, 0, override.stderr)
        self.assertIn("-c:v libx264", override.stdout)
        self.assertIn("-pix_fmt yuv420p10le", override.stdout)
        self.assertNotIn("-x265-params", override.stdout)
        self.assertIn("not an HDR10 HEVC master", override.stdout)
        self.assertNotIn("Traceback", override.stderr)

    def test_trim_and_split_tonemap_hdr_with_reencode(self):
        hdr = self.hdr_sample
        trimmed = self.run_kestrel(
            "trim", str(hdr), "-o", str(self.tmp / "trim-toned.mkv"),
            "--start", "0", "--duration", "0.3", "--reencode",
            "--preset", "web", "--tonemap", "--json")
        self.assertEqual(trimmed.returncode, 0, trimmed.stderr)
        video = json.loads(trimmed.stdout)["video"]
        self.assertFalse(video["hdr"])
        self.assertEqual(video["color_transfer"], "bt709")

        split_dry = self.run_kestrel(
            "split", str(hdr), "--parts", "2", "--outdir",
            str(self.tmp / "split-toned"), "--reencode", "--preset", "web",
            "--tonemap", "--dry-run")
        self.assertEqual(split_dry.returncode, 0, split_dry.stderr)
        self.assertIn("zscale=tin=smpte2084:min=bt2020nc:pin=bt2020",
                      split_dry.stdout)

        # With no explicit preset, auto must see --tonemap and pick an SDR
        # preset. It used to pick `hdr` and then refuse its own choice.
        split_auto = self.run_kestrel(
            "split", str(hdr), "--parts", "2", "--outdir",
            str(self.tmp / "split-toned-auto"), "--reencode", "--tonemap",
            "--dry-run")
        self.assertEqual(split_auto.returncode, 0, split_auto.stderr)
        self.assertIn("zscale=tin=smpte2084", split_auto.stdout)
        self.assertNotIn("the hdr preset keeps HDR", split_auto.stderr)

        for command, args in (
            ("trim", ("trim", str(hdr), "-o", str(self.tmp / "copy-toned.mkv"),
                      "--start", "0", "--tonemap", "--dry-run")),
            ("split", ("split", str(hdr), "--parts", "2", "--outdir",
                       str(self.tmp / "copy-toned"), "--tonemap", "--dry-run")),
        ):
            refused = self.run_kestrel(*args)
            self.assertEqual(refused.returncode, 2, (command, refused.stderr))
            self.assertIn("--tonemap needs --reencode", refused.stderr, command)
            self.assertNotIn("Traceback", refused.stderr, command)

    def test_concat_stream_copy_checks_colour_metadata(self):
        def make(name, pix_fmt, *colour):
            path = self.tmp / name
            made = subprocess.run([
                str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=24",
                "-t", "0.5", "-c:v", "libx264", "-preset", "ultrafast",
                "-crf", "31", "-pix_fmt", pix_fmt, *colour, str(path),
            ], capture_output=True, text=True)
            self.assertEqual(made.returncode, 0, made.stderr)
            return path

        sd = make("colour-sdr.mp4", "yuv420p10le", "-color_primaries",
                  "bt709", "-color_trc", "bt709", "-colorspace", "bt709",
                  "-color_range", "tv")
        hdr = make("colour-hdr.mp4", "yuv420p10le", "-color_primaries",
                   "bt2020", "-color_trc", "smpte2084", "-colorspace",
                   "bt2020nc", "-color_range", "tv")
        self.assertFalse(self.probe(sd)["video"]["hdr"])
        self.assertTrue(self.probe(hdr)["video"]["hdr"])
        result = self.run_kestrel("concat", str(sd), str(hdr),
                                  "-o", str(self.tmp / "mixed-hdr.mp4"),
                                  "--force")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("some inputs are HDR and some are SDR", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

        limited = make("colour-tv.mp4", "yuv420p10le", "-color_primaries",
                       "bt709", "-color_trc", "bt709", "-colorspace",
                       "bt709", "-color_range", "tv")
        full = make("colour-pc.mp4", "yuv420p10le", "-color_primaries",
                    "bt709", "-color_trc", "bt709", "-colorspace",
                    "bt709", "-color_range", "pc")
        self.assertEqual(self.probe(full)["video"]["color_range"], "pc")
        result = self.run_kestrel("concat", str(limited), str(full),
                                  "-o", str(self.tmp / "mixed-range.mp4"),
                                  "--force")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("do not share colour metadata", result.stderr)
        self.assertIn("range tv vs pc", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_concat_reencode_keeps_hdr_only_with_the_hdr_preset(self):
        hdr = self.hdr_sample
        refused = self.run_kestrel(
            "concat", str(hdr), str(hdr), "-o",
            str(self.tmp / "hdr-concat.mkv"), "--reencode", "--dry-run")
        self.assertEqual(refused.returncode, 2, refused.stderr)
        self.assertIn("inputs are HDR", refused.stderr)
        self.assertIn("--preset hdr", refused.stderr)
        self.assertNotIn("Traceback", refused.stderr)

        mixed = self.run_kestrel(
            "concat", str(hdr), str(self.sample), "-o",
            str(self.tmp / "hdr-mixed-concat.mkv"), "--reencode",
            "--preset", "hdr", "--dry-run")
        self.assertEqual(mixed.returncode, 2, mixed.stderr)
        self.assertIn("some inputs are HDR and some are SDR", mixed.stderr)

        wrong_source = self.run_kestrel(
            "concat", str(self.sample), str(self.sample), "-o",
            str(self.tmp / "sdr-hdr-concat.mkv"), "--reencode",
            "--preset", "hdr", "--dry-run")
        self.assertEqual(wrong_source.returncode, 2, wrong_source.stderr)
        self.assertIn("needs HDR input", wrong_source.stderr)

        kept = self.run_kestrel(
            "concat", str(hdr), str(hdr), "-o",
            str(self.tmp / "hdr-concat.mkv"), "--reencode",
            "--preset", "hdr", "--force")
        self.assertEqual(kept.returncode, 0, kept.stderr)
        video = self.probe(self.tmp / "hdr-concat.mkv")["video"]
        self.assertTrue(video["hdr"])
        self.assertEqual(video["pix_fmt"], "yuv420p10le")

    def test_concat_reencode_keeps_first_frame_rate(self):
        first = self.tmp / "first-30.mp4"
        second = self.tmp / "second-15.mp4"
        self.assertEqual(self.run_kestrel("convert", str(self.sample), "-o", str(first),
                                          "--resolution", "160x90", "--fps", "30",
                                          "--force").returncode, 0)
        self.assertEqual(self.run_kestrel("convert", str(self.sample), "-o", str(second),
                                          "--resolution", "240x136", "--fps", "15",
                                          "--no-audio", "--force").returncode, 0)
        joined = self.tmp / "joined-30.mp4"
        result = self.run_kestrel("concat", str(first), str(second), "-o", str(joined),
                                  "--reencode", "--force")
        self.assertEqual(result.returncode, 0, result.stderr)
        info = self.probe(joined)
        self.assertEqual((info["video"]["width"], info["video"]["height"]), (160, 90))
        self.assertAlmostEqual(float(info["video"]["fps"]), 30.0, delta=0.1)
        self.assertTrue(info["audio"])
        self.assertAlmostEqual(info["duration"], 2.0, delta=0.2)

    def test_bench_failures_set_the_exit_code(self):
        sound = self.tmp / "bench-sound.m4a"
        result = self.run_kestrel("audio", str(self.sample), "-o", str(sound),
                                  "--duration", "0.3", "--force")
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.run_kestrel("bench", str(sound), "--presets", "web", "--seconds", "1")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("no video track", result.stdout)
        self.assertIn("1 of 1 presets failed", result.stdout)

    def test_bench_rejects_folders_and_bad_resolution_up_front(self):
        result = self.run_kestrel("bench", str(self.tmp), "--seconds", "0.1")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("not a media file", result.stderr)
        result = self.run_kestrel("bench", str(self.sample), "--seconds", "0.1",
                                  "--resolution", "")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("must not be empty", result.stderr)
        result = self.run_kestrel("bench", str(self.sample), "--seconds", "0.1",
                                  "--resolution", "0x0")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("cannot understand resolution", result.stderr)
        result = self.run_kestrel("bench", str(self.sample), "--seconds", "0.1",
                                  "--resolution", "320x180", "--presets", "preview",
                                  "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)[0]["codec"], "h264")

    def test_output_and_outdir_cannot_be_combined(self):
        result = self.run_kestrel("convert", str(self.sample),
                                  "-o", str(self.tmp / "one.mp4"),
                                  "--outdir", str(self.tmp / "outbox"), "--force")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("cannot be combined", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertFalse((self.tmp / "one.mp4").exists())

    def test_generated_output_cannot_replace_another_input(self):
        folder = self.tmp / "collide"
        folder.mkdir()
        first = folder / "a.mov"
        second = folder / "a.mp4"
        shutil.copy(self.sample, first)
        shutil.copy(self.sample, second)
        before = (first.read_bytes(), second.read_bytes())
        result = self.run_kestrel("convert", str(first), str(second),
                                  "--outdir", str(folder), "--preset", "web",
                                  "--force")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("would overwrite input", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertEqual((first.read_bytes(), second.read_bytes()), before)
        # A generated name can also land on a symlink to another input.
        link = folder / "link.mp4"
        os.symlink(second, link)
        source = folder / "link.mov"
        shutil.copy(self.sample, source)
        result = self.run_kestrel("convert", str(source), str(link),
                                  "--outdir", str(folder), "--preset", "web",
                                  "--force")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("would overwrite input", result.stderr)
        self.assertEqual(second.read_bytes(), before[1])

    def test_log_cannot_overwrite_a_source_or_output(self):
        folder = self.tmp / "log-guard"
        folder.mkdir()
        source = folder / "source.mp4"
        second = folder / "second.mp4"
        shutil.copy(self.sample, source)
        shutil.copy(self.sample, second)
        before = (source.read_bytes(), second.read_bytes())
        out = folder / "out.mp4"
        cases = [
            ((source, "-o", out, "--log", source), "would overwrite input"),
            ((source, "-o", out, "--log", out), "same as the output"),
            ((source, second, "--outdir", folder, "--log", second),
             "would overwrite input"),
        ]
        for paths, needle in cases:
            args = [str(path) for path in paths]
            result = self.run_kestrel("convert", *args, "--preset", "web",
                                      "--force", "--quiet")
            self.assertEqual(result.returncode, 2, (args, result.stderr))
            self.assertIn(needle, result.stderr, args)
            self.assertNotIn("Traceback", result.stderr, args)
            self.assertEqual((source.read_bytes(), second.read_bytes()), before)
            self.assertFalse(out.exists())
        # A symlink to a source is the same file even though its name differs.
        link = folder / "log-link.json"
        os.symlink(source, link)
        result = self.run_kestrel("convert", str(source), "-o", str(out),
                                  "--preset", "web", "--log", str(link),
                                  "--force", "--quiet")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("would overwrite input", result.stderr)
        self.assertEqual(source.read_bytes(), before[0])
        self.assertFalse(out.exists())

    def test_non_media_outputs_get_a_hint(self):
        result = self.run_kestrel("trim", str(self.sample), "-o", str(self.tmp / "cut.txt"),
                                  "--duration", "0.2", "--force")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("cannot write .txt files", result.stderr)
        result = self.run_kestrel("concat", str(self.sample), str(self.sample),
                                  "-o", str(self.tmp / "joined.xyz"), "--force")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("video or audio container", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_start_beyond_end_is_refused(self):
        cases = [
            (("trim", str(self.sample), "-o", str(self.tmp / "late.mp4"),
              "--start", "99", "--duration", "1"), "trim"),
            (("gif", str(self.sample), "-o", str(self.tmp / "late.gif"),
              "--start", "99", "--duration", "1"), "gif"),
            (("audio", str(self.sample), "-o", str(self.tmp / "late.mp3"),
              "--start", "99", "--duration", "1"), "audio"),
            (("convert", str(self.sample), "-o", str(self.tmp / "late-conv.mp4"),
              "--start", "99"), "convert"),
        ]
        for args, label in cases:
            result = self.run_kestrel(*args)
            self.assertNotEqual(result.returncode, 0, label)
            self.assertIn("beyond the end", result.stderr, label)
            self.assertNotIn("Traceback", result.stderr, label)

    def test_target_budget_flags_are_checked(self):
        result = self.run_kestrel("convert", str(self.sample), "-o", str(self.tmp / "both.mp4"),
                                  "--target-size", "1M", "--target-bitrate", "2M", "--dry-run")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("mutually exclusive", result.stderr)
        result = self.run_kestrel("convert", str(self.sample), "-o", str(self.tmp / "pass.mp4"),
                                  "--two-pass", "--dry-run")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("needs a bitrate or size target", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_engine_passthrough_requires_arguments(self):
        result = self.run_kestrel("engine")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no engine arguments", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        result = self.run_kestrel("engine", "--", "-version")
        self.assertEqual(result.returncode, 0)
        self.assertIn("Kestrel Media Engine", result.stdout)

    def test_engine_passthrough_needs_no_separator(self):
        result = self.run_kestrel("engine", "-version")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Kestrel Media Engine", result.stdout)
        help_result = self.run_kestrel("engine", "--help")
        self.assertEqual(help_result.returncode, 0)
        self.assertIn("usage: kestrel engine", help_result.stdout)
        self.assertIn("passing every argument through", help_result.stdout)

    def test_engine_passthrough_reports_a_broken_executable(self):
        broken = self.tmp / "broken-engine"
        broken.write_text("this is an executable-looking text file\n")
        broken.chmod(0o755)
        result = self.run_kestrel("engine", "--", "-version",
                                  env={"KESTREL_ENGINE": str(broken)})
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("could not start the engine", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_commands_refuse_to_overwrite_inputs(self):
        folder = self.tmp / "guard-in"
        folder.mkdir()
        source = folder / self.sample.name
        shutil.copy2(self.sample, source)
        before = source.read_bytes()
        cases = [
            ("convert", str(source), "-o", str(source), "--force", "--dry-run"),
            ("trim", str(source), "-o", str(source), "--duration", "0.2", "--force"),
            ("concat", str(source), str(source), "-o", str(source), "--force"),
        ]
        for args in cases:
            result = self.run_kestrel(*args)
            self.assertNotEqual(result.returncode, 0, args)
            self.assertIn("input and output are the same file", result.stderr, args)
            self.assertNotIn("Traceback", result.stderr, args)
        self.assertEqual(source.read_bytes(), before)
        sound = self.tmp / "sound.m4a"
        self.assertEqual(self.run_kestrel("audio", str(source), "-o", str(sound),
                                          "--duration", "0.3", "--force").returncode, 0)
        result = self.run_kestrel("audio", str(sound), "-o", str(sound), "--force")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("input and output are the same file", result.stderr)

    def test_convert_never_overwrites_an_external_subtitle_file(self):
        captions = self.tmp / "burn-source.mkv"
        srt = self.tmp / "burn-source.srt"
        srt.write_text("1\n00:00:00,200 --> 00:00:01,200\nHello\n",
                       encoding="utf-8")
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(srt), "-c:s", "srt", str(captions),
        ], capture_output=True, text=True)
        self.assertEqual(made.returncode, 0, made.stderr)
        before = captions.read_bytes()
        result = self.run_kestrel(
            "convert", str(self.sample), "-o", str(captions),
            "--preset", "web", "--burn-subtitles",
            "--subtitle-file", str(captions), "--force")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("input and output are the same file", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(captions.read_bytes(), before)
        self.assertEqual(self.probe(captions).get("subtitles"), 1)

    def test_default_audio_and_gif_outputs_do_not_replace_inputs(self):
        folder = self.tmp / "default-names"
        folder.mkdir()
        clip = folder / "clip.mp4"
        shutil.copy(self.sample, clip)
        result = self.run_kestrel("audio", str(clip), "--duration", "0.2")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((folder / "clip.m4a").exists())
        self.assertFalse((folder / "clip-kestrel.m4a").exists())
        result = self.run_kestrel("gif", str(clip), "--duration", "0.2")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((folder / "clip.gif").exists())
        self.assertFalse((folder / "clip-kestrel.gif").exists())

        sound = self.tmp / "song.m4a"
        self.assertEqual(self.run_kestrel("audio", str(self.sample), "-o", str(sound),
                                          "--duration", "0.3", "--force").returncode, 0)
        before = sound.read_bytes()
        result = self.run_kestrel("audio", str(sound), "--duration", "0.2")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.tmp / "song-kestrel.m4a").exists())
        self.assertEqual(sound.read_bytes(), before)

        animation = self.tmp / "loop.gif"
        self.assertEqual(self.run_kestrel("gif", str(self.sample), "-o", str(animation),
                                          "--duration", "0.2", "--force").returncode, 0)
        before = animation.read_bytes()
        result = self.run_kestrel("gif", str(animation), "--duration", "0.2")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.tmp / "loop-kestrel.gif").exists())
        self.assertEqual(animation.read_bytes(), before)

    def test_thumb_and_gif_need_a_video_track(self):
        sound = self.tmp / "sound.m4a"
        result = self.run_kestrel("audio", str(self.sample), "-o", str(sound),
                                  "--duration", "0.3", "--force")
        self.assertEqual(result.returncode, 0, result.stderr)
        cases = [
            (("thumb", str(sound), "-o", str(self.tmp / "still.jpg"), "--force"),
             "thumbnails need a video stream"),
            (("gif", str(sound), "-o", str(self.tmp / "loop.gif"), "--duration", "0.1",
              "--force"), "GIFs need a video stream"),
        ]
        for args, needle in cases:
            result = self.run_kestrel(*args)
            self.assertNotEqual(result.returncode, 0, args)
            self.assertIn("no video track", result.stderr, args)
            self.assertIn(needle, result.stderr, args)
            self.assertNotIn("Traceback", result.stderr, args)
        still = self.tmp / "still.png"
        result = self.run_kestrel("thumb", str(self.sample), "-o", str(still), "--force")
        self.assertEqual(result.returncode, 0, result.stderr)
        still_gif = self.tmp / "still.gif"
        result = self.run_kestrel("gif", str(still), "-o", str(still_gif),
                                  "--duration", "0.3", "--force")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertGreater(still_gif.stat().st_size, 100)
        result = self.run_kestrel("convert", str(still), "-o", str(self.tmp / "still-convert.gif"),
                                  "--preset", "gif", "--force")
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.run_kestrel("gif", str(still), "-o", str(self.tmp / "bad-still.gif"),
                                  "--start", "0.1", "--force")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("do not apply to a still image", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_batch_refuses_an_output_that_matches_another_input(self):
        outdir = self.tmp / "batch-collide-out"
        (outdir / "a").mkdir(parents=True)
        (self.tmp / "a").mkdir()
        first = outdir / "a" / "clip.mp4"
        second = self.tmp / "a" / "clip.mp4"
        shutil.copy2(self.sample, first)
        shutil.copy2(self.sample, second)
        first_before = first.read_bytes()
        second_before = second.read_bytes()
        result = self.run_kestrel(
            "batch", str(first), str(second), "-o", str(outdir),
            "--preset", "web", "--force", "-j", "1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("would overwrite an input file", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(first.read_bytes(), first_before)
        self.assertEqual(second.read_bytes(), second_before)
        self.assertFalse((outdir / "kestrel-batch.json").exists())

    def test_batch_refuses_to_overwrite_sources(self):
        folder = self.tmp / "batch-in"
        folder.mkdir()
        source = folder / self.sample.name
        shutil.copy2(self.sample, source)
        before = source.read_bytes()
        result = self.run_kestrel("batch", str(folder), "-o", str(folder), "--force")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("would overwrite the source files", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(source.read_bytes(), before)
        self.assertFalse((folder / "kestrel-batch.json").exists())
        mixed = self.tmp / "batch-in-mixed"
        mixed.mkdir()
        shutil.copy2(self.sample, mixed / "clip.mov")
        result = self.run_kestrel("batch", str(mixed), "-o", str(mixed),
                                  "-p", "mobile", "--force")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("would overwrite the source files", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertFalse((mixed / "clip.mp4").exists())

    def test_trim_stream_copy_checks_container(self):
        result = self.run_kestrel("trim", str(self.sample), "-o", str(self.tmp / "cut.webm"),
                                  "--duration", "0.2", "--force")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("WebM stream copy needs VP8, VP9 or AV1", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        sound = self.tmp / "sound.m4a"
        result = self.run_kestrel("audio", str(self.sample), "-o", str(sound),
                                  "--duration", "0.2", "--force")
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.run_kestrel("trim", str(sound), "-o", str(self.tmp / "cut.mp3"),
                                  "--duration", "0.1", "--force")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("aac audio in a .mp3", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_auto_preset_follows_output_extension(self):
        cases = [
            ("out.webm", "libvpx-vp9"),
            ("out.mkv", "libx265"),
            ("out.mp3", "-c:a libmp3lame"),
            ("out.mka", "-c:a libopus"),
            ("out.gif", "palettegen"),
        ]
        for name, needle in cases:
            result = self.run_kestrel("convert", str(self.sample), "-o", str(self.tmp / name),
                                      "--dry-run")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(needle, result.stdout, name)
        result = self.run_kestrel("convert", str(self.sample), "-o", str(self.tmp / "explicit.webm"),
                                  "--preset", "auto", "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("libvpx-vp9", result.stdout)

    def test_auto_keeps_audio_only_input_audio_in_video_containers(self):
        sound = self.tmp / "auto-sound.m4a"
        made = self.run_kestrel("audio", str(self.sample), "-o", str(sound),
                                "--duration", "0.3", "--force")
        self.assertEqual(made.returncode, 0, made.stderr)
        expected = {"mp4": "aac", "m4a": "aac", "mkv": "opus",
                    "webm": "opus", "mov": "aac", "avi": "mp3"}
        for extension, codec in expected.items():
            output = self.tmp / f"auto-audio.{extension}"
            result = self.run_kestrel("convert", str(sound), "-o", str(output),
                                      "--force")
            self.assertEqual(result.returncode, 0, f"{extension}: {result.stderr}")
            info = self.probe(output)
            self.assertTrue(info.get("audio"), extension)
            self.assertFalse(info.get("video"), extension)
            self.assertEqual(info["audio"].get("codec"), codec, extension)

    def test_extensionless_outputs_get_a_hint(self):
        cases = [
            (("convert", str(self.sample), "-o", str(self.tmp / "movie"),
              "--force"), "file extension"),
            (("trim", str(self.sample), "-o", str(self.tmp / "cut"),
              "--duration", "0.2", "--force"), "file extension"),
            (("concat", str(self.sample), str(self.sample),
              "-o", str(self.tmp / "joined"), "--force"), "file extension"),
            (("gif", str(self.sample), "-o", str(self.tmp / "anim"),
              "--duration", "0.2", "--force"), "gif extension"),
            (("thumb", str(self.sample), "-o", str(self.tmp / "still"),
              "--force"), "image extension"),
        ]
        for args, needle in cases:
            result = self.run_kestrel(*args)
            self.assertNotEqual(result.returncode, 0, args)
            self.assertIn(needle, result.stderr, args)
            self.assertNotIn("Traceback", result.stderr, args)

    def test_bad_output_folder_and_missing_recipe(self):
        blocker = self.tmp / "output-blocker"
        blocker.write_text("not a folder")
        result = self.run_kestrel("convert", str(self.sample), "--outdir", str(blocker))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not a folder", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        result = self.run_kestrel("batch", str(self.sample), "-o", str(blocker))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not a folder", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        result = self.run_kestrel("recipe", str(self.tmp / "missing.json"))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("recipe not found", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_gif_loop_range_is_checked(self):
        for value in ("-5", "65536"):
            result = self.run_kestrel("gif", str(self.sample), "-o", str(self.tmp / "loop.gif"),
                                      "--loop", value, "--duration", "0.3", "--force")
            self.assertNotEqual(result.returncode, 0, value)
            self.assertIn("between -1 and 65535", result.stderr, value)
            self.assertNotIn("Traceback", result.stderr, value)

    def test_subtitle_file_implies_burn(self):
        subtitles = self.tmp / "subs.srt"
        subtitles.write_text("1\n00:00:00,000 --> 00:00:00,800\nHello Kestrel\n",
                             encoding="utf-8")
        result = self.run_kestrel("convert", str(self.sample),
                                  "-o", str(self.tmp / "subbed.mp4"),
                                  "--subtitle-file", str(subtitles), "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("subtitles=", result.stdout)

    def test_subtitle_track_selection_burns_the_chosen_stream(self):
        first = self.tmp / "subtitle-track-one.srt"
        second = self.tmp / "subtitle-track-two.srt"
        first.write_text(
            "1\n00:00:00,100 --> 00:00:00,900\nALPHA\n", encoding="utf-8")
        second.write_text(
            "1\n00:00:00,100 --> 00:00:00,900\nOMEGA\n", encoding="utf-8")
        source = self.tmp / "two-subtitle-tracks.mkv"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(self.sample), "-i", str(first), "-i", str(second),
            "-map", "0", "-map", "1", "-map", "2", "-c", "copy", str(source),
        ], capture_output=True, text=True)
        self.assertEqual(made.returncode, 0, made.stderr)
        info = self.probe(source)
        self.assertEqual([track["codec"] for track in info["subtitle_tracks"]],
                         ["subrip", "subrip"])

        # The first embedded track is still the default, but the plan now
        # says so instead of silently choosing one of several tracks.
        default_out = self.tmp / "burn-track-one.mp4"
        result = self.run_kestrel("convert", str(source), "-o", str(default_out),
                                  "--preset", "web", "--burn-subtitles", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        warnings = json.loads(result.stdout).get("warnings", [])
        self.assertTrue(any("burning track 1" in item for item in warnings),
                        warnings)

        chosen_out = self.tmp / "burn-track-two.mp4"
        dry = self.run_kestrel("convert", str(source), "-o", str(chosen_out),
                               "--preset", "web", "--burn-subtitles",
                               "--subtitle-track", "2", "--dry-run")
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertIn(":si=1", dry.stdout)
        result = self.run_kestrel("convert", str(source), "-o", str(chosen_out),
                                  "--preset", "web", "--burn-subtitles",
                                  "--subtitle-track", "2", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("warnings", json.loads(result.stdout))

        def frame_hash(path: Path, at: float) -> str:
            frame = subprocess.run([
                str(self.engine.path), "-hide_banner", "-loglevel", "error",
                "-ss", f"{at:.3f}", "-i", str(path), "-map", "0:v:0",
                "-frames:v", "1", "-f", "framemd5", "-",
            ], capture_output=True, text=True)
            self.assertEqual(frame.returncode, 0, frame.stderr)
            lines = [line for line in frame.stdout.splitlines()
                     if line and not line.startswith("#")]
            self.assertTrue(lines, "engine produced no frame fingerprint")
            return lines[-1].rsplit(",", 1)[-1].strip()

        # Both cues cover the same instant with different words. If the si
        # selector were ignored, the two burns would be identical.
        self.assertNotEqual(frame_hash(default_out, 0.4),
                            frame_hash(chosen_out, 0.4))

        # A recipe carries the same choice through build_plan.
        recipe = self.tmp / "burn-track-two.json"
        recipe.write_text(json.dumps({
            "input": str(source),
            "steps": [{"op": "convert", "burn_subtitles": True,
                       "subtitle_track": 2,
                       "output": str(self.tmp / "burn-recipe.mp4")}],
        }), encoding="utf-8")
        recipe_dry = self.run_kestrel("recipe", str(recipe), "--dry-run")
        self.assertEqual(recipe_dry.returncode, 0, recipe_dry.stderr)
        self.assertIn(":si=1", recipe_dry.stdout)

        # Bad track numbers and contradictory burn options are clean errors,
        # not an argparse crash or an ignored flag.
        cases = [
            (("--subtitle-track", "0", "--burn-subtitles"), "start at 1"),
            (("--subtitle-track", "3", "--burn-subtitles"), "there is no track 3"),
            (("--subtitle-track", "2"), "only applies when burning"),
            (("--subtitle-track", "2", "--burn-subtitles",
              "--subtitle-file", str(first)), "does not apply to --subtitle-file"),
        ]
        for extra, needle in cases:
            result = self.run_kestrel("convert", str(source), "-o",
                                      str(self.tmp / "never-burn.mp4"), *extra)
            self.assertEqual(result.returncode, 2, (extra, result.stderr))
            self.assertIn(needle, result.stderr, extra)
            self.assertNotIn("Traceback", result.stderr, extra)

    def test_speed_retimes_burned_subtitles_and_drops_copied_ones(self):
        subtitles = self.tmp / "speed.srt"
        subtitles.write_text(
            "1\n00:00:00,600 --> 00:00:00,900\nSPEED\n", encoding="utf-8")
        source = self.tmp / "speed-subtitles.mkv"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(self.sample), "-i", str(subtitles),
            "-map", "0", "-map", "1", "-c", "copy", str(source),
        ], capture_output=True, text=True)
        self.assertEqual(made.returncode, 0, made.stderr)
        self.assertEqual(len(self.probe(source)["subtitle_tracks"]), 1)

        # Copied subtitles are not retimed by setpts; leaving them would make
        # the output longer than its picture. Drop them and point at burning.
        dropped = self.tmp / "speed-dropped.mkv"
        result = self.run_kestrel("convert", str(source), "-o", str(dropped),
                                  "--preset", "web", "--speed", "2", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        warnings = json.loads(result.stdout).get("warnings", [])
        self.assertTrue(any("--speed changes the timeline" in item
                            and "out of sync" in item for item in warnings),
                        warnings)
        self.assertEqual(self.probe(dropped)["subtitle_tracks"], [])

        # Burning happens before setpts: the 0.6-0.9 s cue must appear at
        # 0.3-0.45 s in the sped output, not back at 0.6 s.
        burned = self.tmp / "speed-burned.mp4"
        result = self.run_kestrel("convert", str(source), "-o", str(burned),
                                  "--preset", "web", "--speed", "2",
                                  "--burn-subtitles", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertLess(self.bright_pixel_count(burned, 0.1), 20)
        self.assertGreater(self.bright_pixel_count(burned, 0.35), 20)
        self.assertLess(self.bright_pixel_count(burned, 0.5), 20)

    def test_speed_preserves_every_frame_and_target_sizing_agrees(self):
        source_frames = self.probe(self.sample)["video"]["frames"]
        self.assertTrue(source_frames)

        preserved = self.tmp / "speed-preserved.mp4"
        result = self.run_kestrel("convert", str(self.sample), "-o",
                                  str(preserved), "--preset", "web",
                                  "--speed", "2")
        self.assertEqual(result.returncode, 0, result.stderr)
        kept = self.probe(preserved)
        # A 2x clip must keep all its frames with new timestamps. The default
        # FFmpeg vsync guessed 25 fps and threw every other frame away.
        self.assertEqual(kept["video"]["frames"], source_frames)
        self.assertGreater(kept["video"]["fps"], 40)
        self.assertAlmostEqual(kept["duration"], 0.5, delta=0.1)

        # --fps is the final rate, so it belongs after the speed transform:
        # 24 source fps at 2x is 48, but --fps 12 asks for a 12 fps result.
        explicit = self.tmp / "speed-explicit-fps.mp4"
        result = self.run_kestrel("convert", str(self.sample), "-o",
                                  str(explicit), "--preset", "web",
                                  "--speed", "2", "--fps", "12")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.probe(explicit)["video"]["fps"], 12.0)

        # Two-pass target sizing built its commands separately and used to
        # fail with "Nothing was written" because pass 1 and pass 2 guessed
        # different time bases. Both passes now share the VFR policy.
        sized = self.tmp / "speed-sized.mp4"
        result = self.run_kestrel("convert", str(self.sample), "-o", str(sized),
                                  "--preset", "web", "--start", "0.2",
                                  "--duration", "0.6", "--speed", "2",
                                  "--target-size", "30K")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Nothing was written", result.stderr)
        self.assertTrue(sized.is_file())
        sized_info = self.probe(sized)
        self.assertGreaterEqual(sized_info["video"]["frames"], 12)
        self.assertAlmostEqual(sized_info["duration"], 0.3, delta=0.1)

    def test_burn_aligns_subtitles_with_a_trimmed_window(self):
        subtitles = self.tmp / "window.srt"
        subtitles.write_text(
            "1\n00:00:00,600 --> 00:00:00,900\nWINDOW\n", encoding="utf-8")
        source = self.tmp / "window-subtitles.mkv"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(self.sample), "-i", str(subtitles),
            "-map", "0", "-map", "1", "-c", "copy", str(source),
        ], capture_output=True, text=True)
        self.assertEqual(made.returncode, 0, made.stderr)

        # Input seeking rebases the picture to zero, but the subtitles filter
        # reads cue times from the source timeline. The 0.6-0.9 s cue must
        # appear at 0.2-0.5 s in a window starting at 0.4 s, not disappear.
        for label, extra in (("external", ["--subtitle-file", str(subtitles)]),
                             ("embedded", [])):
            trimmed = self.tmp / f"window-burned-{label}.mp4"
            input_path = self.sample if label == "external" else source
            result = self.run_kestrel("convert", str(input_path), "-o",
                                      str(trimmed), "--preset", "web",
                                      "--start", "0.4", "--duration", "0.5",
                                      "--burn-subtitles", *extra)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertLess(self.bright_pixel_count(trimmed, 0.1), 20, label)
            self.assertGreater(self.bright_pixel_count(trimmed, 0.3), 20, label)
            self.assertLess(self.bright_pixel_count(trimmed, 0.55), 20, label)

        # The same cue plus --speed 2 must land at 0.1-0.25 s: the window
        # shift happens around the burn, and setpts runs last.
        sped = self.tmp / "window-burned-speed.mp4"
        result = self.run_kestrel("convert", str(self.sample), "-o", str(sped),
                                  "--preset", "web", "--start", "0.4",
                                  "--duration", "0.5", "--speed", "2",
                                  "--burn-subtitles", "--subtitle-file",
                                  str(subtitles))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertLess(self.bright_pixel_count(sped, 0.05), 20)
        self.assertGreater(self.bright_pixel_count(sped, 0.15), 20)
        self.assertLess(self.bright_pixel_count(sped, 0.3), 20)

    def test_burn_subtitles_from_hostile_file_names(self):
        # The filtergraph and the filter's option parser both read the path.
        # An apostrophe used to end the quoted section and "=" used to start a
        # new option, so a perfectly valid file name failed with a confusing
        # engine error. Colons, commas, brackets and semicolons are easy to
        # hit in real download names too.
        tricky = self.tmp / "cap'tion: [a], b=c;d.srt"
        tricky.write_text(
            "1\n00:00:00,100 --> 00:00:00,400\nHOSTILE NAME\n",
            encoding="utf-8")
        target = self.tmp / "hostile-burn.mp4"
        result = self.run_kestrel("convert", str(self.sample), "-o", str(target),
                                  "--preset", "web", "--duration", "0.5",
                                  "--burn-subtitles", "--subtitle-file",
                                  str(tricky))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Error initializing filters", result.stderr)
        self.assertLess(self.bright_pixel_count(target, 0.05), 20)
        self.assertGreater(self.bright_pixel_count(target, 0.2), 20)

        # The embedded form uses the input's own name in the same filter, so
        # it needs the same treatment.
        source = self.tmp / "source'=: [x].mkv"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(self.sample), "-i", str(tricky),
            "-map", "0", "-map", "1", "-c", "copy", str(source),
        ], capture_output=True, text=True)
        self.assertEqual(made.returncode, 0, made.stderr)
        embedded = self.tmp / "hostile-embedded.mp4"
        result = self.run_kestrel("convert", str(source), "-o", str(embedded),
                                  "--preset", "web", "--duration", "0.5",
                                  "--burn-subtitles")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Error initializing filters", result.stderr)
        self.assertGreater(self.bright_pixel_count(embedded, 0.2), 20)

    def test_external_bitmap_or_unrenderable_subtitles_are_refused(self):
        sami = self.tmp / "captions.smi"
        sami.write_text(
            "<SAMI>\n<BODY>\n<SYNC Start=100><P>Hello</P></SYNC>\n"
            "<SYNC Start=900><P>&nbsp;</P></SYNC>\n</BODY>\n</SAMI>\n",
            encoding="utf-8")
        target = self.tmp / "never-sami.mp4"
        result = self.run_kestrel("convert", str(self.sample), "-o", str(target),
                                  "--preset", "web", "--subtitle-file",
                                  str(sami), "--json")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("sami subtitles", result.stderr)
        self.assertIn("libass cannot draw", result.stderr)
        self.assertIn(".srt", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertNotIn("Error initializing filters", result.stderr)
        self.assertFalse(target.exists())

        broken = self.tmp / "broken.sub"
        broken.write_bytes(b"\x00\x00\x01\xba not really subtitles")
        result = self.run_kestrel("convert", str(self.sample), "-o", str(target),
                                  "--preset", "web", "--subtitle-file",
                                  str(broken))
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("cannot burn broken.sub", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertFalse(target.exists())

    def test_huge_time_component_is_a_clean_error(self):
        result = self.run_kestrel("trim", str(self.sample),
                                  "-o", str(self.tmp / "huge-time.mp4"),
                                  "--start", "9" * 400 + ":00", "--dry-run")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("finite number", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertNotIn("OverflowError", result.stderr)

    def test_watch_and_bench_reject_bad_intervals(self):
        result = self.run_kestrel("watch", str(self.tmp), "--once", "--interval", "0")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--interval", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        result = self.run_kestrel("watch", str(self.tmp), "--once", "--settle", "-2")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--settle", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        result = self.run_kestrel("watch", str(self.tmp), "--once", "--settle", "nan")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("finite", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        for workers in ("0", "65"):
            result = self.run_kestrel("batch", str(self.sample), "-o",
                                      str(self.tmp / f"workers-{workers}"),
                                      "--workers", workers)
            self.assertNotEqual(result.returncode, 0, workers)
            self.assertIn("--workers", result.stderr, workers)
            self.assertNotIn("Traceback", result.stderr, workers)
        result = self.run_kestrel("bench", str(self.sample), "--seconds", "0",
                                  "--presets", "web")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--seconds", result.stderr)
        result = self.run_kestrel("bench", str(self.sample), "--presets", "nope")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unknown preset", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_audio_normalisation(self):
        out = self.tmp / "audio.m4a"
        result = self.run_kestrel("audio", str(self.sample), "-o", str(out),
                                  "--normalize", "--duration", "0.4")
        self.assertEqual(result.returncode, 0, result.stderr)
        info = self.probe(out)
        self.assertTrue(info["audio"])
        # A bare loudness target is enough to request normalisation.
        implied = self.tmp / "audio-implied.m4a"
        result = self.run_kestrel("audio", str(self.sample), "-o", str(implied),
                                  "--target-lufs", "-14", "--duration", "0.3")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(implied.exists())

    def test_audio_track_selection_is_explicit(self):
        multi = self.tmp / "audio-tracks.mka"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=1",
            "-f", "lavfi", "-i", "sine=frequency=880:sample_rate=48000:duration=1",
            "-map", "0:a", "-map", "1:a", "-c:a", "aac", "-b:a", "96k",
            "-metadata:s:a:0", "language=eng",
            "-metadata:s:a:0", "title=Main mix",
            "-metadata:s:a:1", "language=spa",
            "-metadata:s:a:1", "title=Commentary",
            str(multi),
        ], capture_output=True, text=True)
        self.assertEqual(made.returncode, 0, made.stderr)
        tracks = self.probe(multi)["audio_tracks"]
        self.assertEqual(len(tracks), 2)
        human = self.run_kestrel("probe", str(multi))
        self.assertEqual(human.returncode, 0, human.stderr)
        self.assertIn("2 audio tracks", human.stdout)

        # The first track stays the default, but a multi-track source says so
        # in its JSON result and on stderr instead of silently choosing one.
        default = self.tmp / "audio-track-default.m4a"
        result = self.run_kestrel("audio", str(multi), "-o", str(default),
                                  "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        warnings = payload.get("warnings", [])
        self.assertTrue(any("2 audio tracks" in item for item in warnings),
                        warnings)
        self.assertIn("2 audio tracks", result.stderr)

        dry = self.run_kestrel("audio", str(multi), "-o",
                               str(self.tmp / "audio-track-dry.m4a"),
                               "--track", "2", "--dry-run")
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertIn("-map 0:a:1", dry.stdout)

        # Per-track labels follow the track only where the container can hold
        # them; otherwise say which label is about to disappear.
        tagged = self.tmp / "audio-track-tagged.m4a"
        result = self.run_kestrel("audio", str(multi), "-o", str(tagged),
                                  "--track", "2", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        warnings = json.loads(result.stdout).get("warnings", [])
        self.assertTrue(any("title" in item and ".m4a cannot store" in item
                            for item in warnings), warnings)
        info = self.probe(tagged)["audio_tracks"][0]
        self.assertEqual(info["language"], "spa")
        self.assertIsNone(info["title"])

        ogg = self.tmp / "audio-track-tagged.ogg"
        result = self.run_kestrel("audio", str(multi), "-o", str(ogg),
                                  "--track", "2", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        warnings = json.loads(result.stdout).get("warnings", [])
        self.assertFalse(any("cannot store" in item for item in warnings),
                         warnings)
        info = self.probe(ogg)["audio_tracks"][0]
        self.assertEqual(info["language"], "spa")
        self.assertEqual(info["title"], "Commentary")

        mp3 = self.tmp / "audio-track-tagged.mp3"
        result = self.run_kestrel("audio", str(multi), "-o", str(mp3),
                                  "--track", "2", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        warnings = json.loads(result.stdout).get("warnings", [])
        self.assertTrue(any("language tag" in item and "title" in item
                            for item in warnings), warnings)
        info = self.probe(mp3)["audio_tracks"][0]
        self.assertIsNone(info["language"])
        self.assertIsNone(info["title"])

        # The audio preset of `convert` has the same limit and says so; the
        # dedicated `audio --track` path is the way to pick the other track.
        converted = self.tmp / "audio-track-convert.m4a"
        result = self.run_kestrel("convert", str(multi), "-o", str(converted),
                                  "--preset", "audio", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        warnings = json.loads(result.stdout).get("warnings", [])
        self.assertTrue(any("audio --track" in item for item in warnings),
                        warnings)

        def pcm_md5(path: Path, track: int = 0) -> str:
            decoded = subprocess.run([
                str(self.engine.path), "-hide_banner", "-loglevel", "error",
                "-i", str(path), "-map", f"0:a:{track}", "-c:a", "pcm_s16le",
                "-f", "md5", "-",
            ], capture_output=True, text=True)
            self.assertEqual(decoded.returncode, 0, decoded.stderr)
            return decoded.stdout.strip()

        # A lossless extraction of track 2 must decode to exactly the same
        # samples as asking the engine for stream 1 directly.
        second = self.tmp / "audio-track-second.flac"
        result = self.run_kestrel("audio", str(multi), "-o", str(second),
                                  "--codec", "flac", "--track", "2", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        warnings = json.loads(result.stdout).get("warnings", [])
        self.assertFalse(any("extracting track 1" in item for item in warnings),
                         warnings)
        self.assertTrue(any("cannot store" in item for item in warnings),
                        warnings)
        first = self.tmp / "audio-track-first.flac"
        result = self.run_kestrel("audio", str(multi), "-o", str(first),
                                  "--codec", "flac", "--track", "1", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        direct = self.tmp / "audio-track-direct.flac"
        extracted = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(multi), "-map", "0:a:1", "-c:a", "flac", str(direct),
        ], capture_output=True, text=True)
        self.assertEqual(extracted.returncode, 0, extracted.stderr)
        self.assertEqual(pcm_md5(second), pcm_md5(direct))
        self.assertNotEqual(pcm_md5(first), pcm_md5(second))

        # A recipe audio step carries the same track choice into the planner.
        recipe = self.tmp / "audio-track-recipe.json"
        recipe.write_text(json.dumps({
            "input": str(multi),
            "steps": [{"op": "audio", "track": 2, "codec": "flac",
                       "output": str(self.tmp / "audio-track-recipe.flac")}],
        }), encoding="utf-8")
        dry_recipe = self.run_kestrel("recipe", str(recipe), "--dry-run")
        self.assertEqual(dry_recipe.returncode, 0, dry_recipe.stderr)
        self.assertIn("-map 0:a:1", dry_recipe.stdout)

        # The real recipe step runs the audio command quietly, but the label
        # warning still belongs in the recipe's own result.
        real_recipe = self.run_kestrel("recipe", str(recipe), "--json")
        self.assertEqual(real_recipe.returncode, 0, real_recipe.stderr)
        steps = json.loads(real_recipe.stdout)["steps"]
        self.assertTrue(any("cannot store" in item
                            for item in steps[0].get("warnings", [])), steps)
        self.assertIsNone(self.probe(
            self.tmp / "audio-track-recipe.flac")["audio_tracks"][0]["title"])

        # Out-of-range and zero track numbers are clean refusals, not an
        # engine failure after the output path was created.
        for value, needle in (("3", "there is no track 3"), ("0", "starting at 1")):
            missing = self.tmp / f"audio-track-{value}.m4a"
            result = self.run_kestrel("audio", str(multi), "-o", str(missing),
                                      "--track", value)
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn(needle, result.stderr)
            self.assertNotIn("Traceback", result.stderr)
            self.assertFalse(missing.exists())

    def test_audio_rejects_impossible_options(self):
        base = self.tmp / "audio-invalid"
        cases = [
            ("-o", str(base) + ".xyz", "cannot write .xyz"),
            ("-o", str(base) + ".mp3", "--codec", "flac", "cannot be stored"),
            ("-o", str(base) + ".m4a", "--channels", "0", "--force", "between 1 and 8"),
            ("-o", str(base) + ".m4a", "--sample-rate", "1", "--force", "between 8000"),
            ("-o", str(base) + ".m4a", "--bitrate", "nope", "--force", "audio bitrate"),
            ("-o", str(base) + ".m4a", "--target-lufs", "999", "--force", "loudness target"),
            ("-o", str(base) + ".m4a", "--codec", "copy", "--force",
             "re-encodes the soundtrack"),
            ("-o", str(base) + ".m4a", "--codec", "none", "--force",
             "not an audio encoder name"),
        ]
        for case in cases:
            *args, needle = case
            result = self.run_kestrel("audio", str(self.sample), *args)
            self.assertNotEqual(result.returncode, 0, case)
            self.assertIn(needle, result.stderr, case)
            self.assertNotIn("Traceback", result.stderr, case)

    def test_audio_targets_size_and_bitrate(self):
        sampled = self.tmp / "audio-target-command.m4a"
        result = self.run_kestrel("audio", str(self.sample), "-o", str(sampled),
                                  "--target-bitrate", "96k", "--duration", "0.5",
                                  "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("-b:a 96k", result.stdout)
        sized = self.tmp / "audio-target-size.m4a"
        result = self.run_kestrel("audio", str(self.sample), "-o", str(sized),
                                  "--target-size", "30K", "--duration", "0.5")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertLessEqual(sized.stat().st_size, 30 * 1024)
        # A start plus an over-long duration budgets only what is encoded.
        tail = self.tmp / "audio-target-tail.m4a"
        result = self.run_kestrel("audio", str(self.sample), "-o", str(tail),
                                  "--start", "0.6", "--duration", "5",
                                  "--target-size", "12K")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertLessEqual(tail.stat().st_size, 12 * 1024)
        self.assertAlmostEqual(self.probe(tail)["duration"], 0.4, delta=0.2)

    def test_audio_targets_refuse_competing_or_impossible_values(self):
        base = self.tmp / "audio-target-invalid"
        cases = [
            ("-o", str(base) + ".m4a", "--target-size", "20K",
             "--target-bitrate", "96k", "mutually exclusive"),
            ("-o", str(base) + ".m4a", "--bitrate", "128k",
             "--target-size", "20K", "both set the audio bitrate"),
            ("-o", str(base) + ".m4a", "--bitrate", "128k",
             "--target-bitrate", "96k", "both set the audio bitrate"),
            ("-o", str(base) + ".flac", "--target-size", "20K", "lossless"),
            ("-o", str(base) + ".flac", "--target-bitrate", "96k", "lossless"),
            ("-o", str(base) + ".m4a", "--target-bitrate", "7k", "usable range"),
            ("-o", str(base) + ".m4a", "--target-bitrate", "1537k", "usable range"),
            ("-o", str(base) + ".m4a", "--target-size", "1K", "too small"),
            ("-o", str(base) + ".m4a", "--target-size", "10M", "too large"),
            ("-o", str(base) + ".m4a", "--target-size", "1K",
             "--duration", "0.001", "0.001s of audio"),
            ("-o", str(base) + ".m4a", "--target-size", "", "needs a size"),
            ("-o", str(base) + ".m4a", "--target-bitrate", "", "needs a bitrate"),
            ("-o", str(base) + ".m4a", "--bitrate", "", "needs a bitrate"),
        ]
        for case in cases:
            *args, needle = case
            result = self.run_kestrel("audio", str(self.sample), *args, "--dry-run")
            self.assertEqual(result.returncode, 2, case)
            self.assertIn(needle, result.stderr, case)
            self.assertNotIn("Traceback", result.stderr, case)

    def test_audio_disambiguates_default_outputs(self):
        inbox = self.tmp / "audio-collisions"
        inbox.mkdir()
        shutil.copy(self.sample, inbox / "clip.mp4")
        shutil.copy(self.sample, inbox / "clip.mov")
        result = self.run_kestrel("audio", str(inbox / "clip.mp4"), str(inbox / "clip.mov"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((inbox / "clip.m4a").exists())
        self.assertTrue((inbox / "clip-mov.m4a").exists())
        refused = self.run_kestrel("audio", str(inbox / "clip.mp4"),
                                   str(inbox / "clip.mov"),
                                   "-o", str(self.tmp / "one.m4a"))
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("output folder", refused.stderr)

    def test_trim_disambiguates_multi_inputs(self):
        inbox = self.tmp / "trim-collisions"
        for folder in ("a", "b"):
            (inbox / folder).mkdir(parents=True)
            shutil.copy(self.sample, inbox / folder / "clip.mp4")
        outdir = self.tmp / "trim-collision-out"
        outdir.mkdir()
        result = self.run_kestrel("trim", str(inbox / "a" / "clip.mp4"),
                                  str(inbox / "b" / "clip.mp4"),
                                  "-o", str(outdir), "--duration", "0.3")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((outdir / "clip-trim.mp4").exists())
        self.assertTrue((outdir / "clip-trim-mp4.mp4").exists())

    def test_concat_stream_copy(self):
        second = self.tmp / "second.mp4"
        shutil.copy(self.sample, second)
        out = self.tmp / "joined.mp4"
        result = self.run_kestrel("concat", str(self.sample), str(second), "-o", str(out))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertAlmostEqual(self.probe(out)["duration"], 2.0, delta=0.3)

    def test_concat_stream_copy_refuses_line_breaks_in_names(self):
        for name in ("line\nbreak.mp4", "carriage\rreturn.mp4"):
            path = self.tmp / name
            shutil.copy(self.sample, path)
            result = self.run_kestrel("concat", str(path), str(path),
                                      "-o", str(self.tmp / "line-break.mp4"),
                                      "--force")
            self.assertEqual(result.returncode, 2, (name, result.stderr))
            self.assertIn("line break", result.stderr, name)
            self.assertIn("--reencode", result.stderr, name)
            self.assertNotIn("Invalid data", result.stderr, name)
            self.assertNotIn("Traceback", result.stderr, name)
        # The suggested alternative passes names directly to the filter graph,
        # so it must actually work for the same file.
        newline = self.tmp / "line\nbreak.mp4"
        joined = self.tmp / "line-break-join.mp4"
        result = self.run_kestrel("concat", str(newline), str(newline),
                                  "-o", str(joined), "--reencode", "--force")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertGreater(joined.stat().st_size, 0)

    def test_concat_creates_output_folder(self):
        second = self.tmp / "nested-second.mp4"
        shutil.copy(self.sample, second)
        out = self.tmp / "concat-nested" / "deeper" / "joined.mp4"
        result = self.run_kestrel("concat", str(self.sample), str(second), "-o", str(out))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(out.exists())
        self.assertAlmostEqual(self.probe(out)["duration"], 2.0, delta=0.3)

    def test_concat_reencode_normalises_mismatched_inputs(self):
        other = self.tmp / "mismatch.mp4"
        subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30",
            "-f", "lavfi", "-i", "sine=frequency=550:sample_rate=44100",
            "-t", "1", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30",
            "-c:a", "aac", "-b:a", "64k", str(other),
        ], check=True, capture_output=True)
        out = self.tmp / "joined-reencoded.mp4"
        result = self.run_kestrel("concat", str(self.sample), str(other),
                                  "-o", str(out), "--reencode")
        self.assertEqual(result.returncode, 0, result.stderr)
        info = self.probe(out)
        self.assertEqual((info["video"]["width"], info["video"]["height"]), (320, 180))
        self.assertAlmostEqual(info["duration"], 2.0, delta=0.3)
        self.assertEqual(info["audio"]["codec"], "aac")

    def test_concat_reencode_fills_missing_audio_with_silence(self):
        silent = self.tmp / "silent.mp4"
        subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=25",
            "-t", "1", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30",
            str(silent),
        ], check=True, capture_output=True)
        out = self.tmp / "joined-silent.mp4"
        result = self.run_kestrel("concat", str(self.sample), str(silent),
                                  "-o", str(out), "--reencode")
        self.assertEqual(result.returncode, 0, result.stderr)
        info = self.probe(out)
        self.assertIsNotNone(info["audio"])
        self.assertAlmostEqual(info["duration"], 2.0, delta=0.3)

    def test_concat_reencode_rejects_audio_only_input(self):
        audio = self.tmp / "voice.m4a"
        subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
            "-t", "1", "-c:a", "aac", str(audio),
        ], check=True, capture_output=True)
        result = self.run_kestrel("concat", str(self.sample), str(audio),
                                  "-o", str(self.tmp / "never.mp4"), "--reencode")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no video track", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_batch_accepts_a_folder(self):
        inbox = self.tmp / "batch-folder"
        inbox.mkdir()
        shutil.copy(self.sample, inbox / "one.mp4")
        shutil.copy(self.sample, inbox / "two.mp4")
        outdir = self.tmp / "batch-folder-out"
        result = self.run_kestrel("batch", str(inbox), "-o", str(outdir), "-p", "mobile")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(sorted(p.name for p in outdir.glob("*.mp4")), ["one.mp4", "two.mp4"])

    def test_batch_recursive_keeps_layout_and_skips_its_output_tree(self):
        root = self.tmp / "batch-tree"
        (root / "a").mkdir(parents=True)
        (root / "b" / "deeper").mkdir(parents=True)
        shutil.copy(self.sample, root / "a" / "clip.mp4")
        shutil.copy(self.sample, root / "b" / "deeper" / "clip.mp4")
        outdir = root / "converted"

        # Without --recursive only the top level is scanned; this tree has no
        # media there, so the run must say so instead of silently doing less.
        flat = self.run_kestrel("batch", str(root), "-o",
                                str(self.tmp / "batch-tree-flat"), "-p", "mobile")
        self.assertEqual(flat.returncode, 2, flat.stderr)
        self.assertIn("no media files found", flat.stderr)

        result = self.run_kestrel("batch", str(root), "-o", str(outdir),
                                  "--recursive", "-p", "mobile", "-j", "1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((outdir / "a" / "clip.mp4").is_file())
        self.assertTrue((outdir / "b" / "deeper" / "clip.mp4").is_file())

        # The output folder is inside the scanned tree. A second pass must
        # still see exactly the two sources, never its own encoded files.
        again = self.run_kestrel("batch", str(root), "-o", str(outdir),
                                 "--recursive", "--force", "-p", "mobile",
                                 "-j", "1", "--json")
        self.assertEqual(again.returncode, 0, again.stderr)
        rows = json.loads(again.stdout)["results"]
        self.assertEqual(len(rows), 2, rows)
        for row in rows:
            self.assertNotIn(str(outdir), row["input"])

    def test_batch_recursive_refuses_the_output_folder_as_scan_root(self):
        root = self.tmp / "batch-tree-same"
        (root / "nested").mkdir(parents=True)
        shutil.copy(self.sample, root / "nested" / "clip.mp4")
        result = self.run_kestrel("batch", str(root), "-o", str(root),
                                  "--recursive", "-p", "mobile")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("same as the scanned folder", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_recursive_batch_reports_an_unreadable_subfolder(self):
        if os.geteuid() == 0:
            self.skipTest("root ignores folder permission bits")
        root = self.tmp / "batch-locked-tree"
        (root / "open").mkdir(parents=True)
        (root / "locked").mkdir()
        shutil.copy(self.sample, root / "open" / "clip.mp4")
        shutil.copy(self.sample, root / "locked" / "hidden.mp4")
        locked = root / "locked"
        locked.chmod(0)
        try:
            if os.access(locked, os.R_OK):
                self.skipTest("this filesystem does not enforce folder permissions")
            outdir = self.tmp / "batch-locked-tree-out"
            result = self.run_kestrel("batch", str(root), "-o", str(outdir),
                                      "--recursive", "-p", "mobile")
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn("cannot read folder", result.stderr)
            self.assertIn("locked", result.stderr)
            self.assertNotIn("Traceback", result.stderr)
            # Do not half-convert the readable sibling while another folder
            # in the same scan cannot be read.
            self.assertFalse(list(outdir.rglob("*.mp4")))
        finally:
            locked.chmod(0o755)

    def test_batch_auto_names_audio_outputs_as_audio(self):
        song = self.tmp / "batch-song.m4a"
        self.assertEqual(self.run_kestrel("audio", str(self.sample), "-o", str(song),
                                          "--duration", "0.4", "--force").returncode, 0)
        outdir = self.tmp / "batch-auto-out"
        result = self.run_kestrel("batch", str(self.sample), str(song),
                                  "-o", str(outdir), "--json", "-j", "1")
        self.assertEqual(result.returncode, 0, result.stderr)
        outputs = {Path(row["input"]).name: Path(row["output"])
                   for row in json.loads(result.stdout)["results"]}
        self.assertEqual(outputs[song.name].suffix, ".ogg")
        self.assertEqual(outputs[self.sample.name].suffix, ".mp4")
        self.assertTrue(outputs[song.name].exists())
        self.assertFalse((outdir / "batch-song.mp4").exists())
        info = self.probe(outputs[song.name])
        self.assertIsNone(info["video"])
        self.assertTrue(info["audio"])

    def test_auto_keeps_stills_still(self):
        photo = self.tmp / "auto-photo.jpg"
        result = self.run_kestrel("thumb", str(self.sample), "-o", str(photo))
        self.assertEqual(result.returncode, 0, result.stderr)
        png = self.tmp / "auto-photo.png"
        result = self.run_kestrel("thumb", str(self.sample), "-o", str(png))
        self.assertEqual(result.returncode, 0, result.stderr)

        outdir = self.tmp / "auto-photo-out"
        result = self.run_kestrel("convert", str(photo), "--outdir", str(outdir),
                                  "-p", "auto")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((outdir / "auto-photo-kestrel.jpg").is_file(),
                        sorted(path.name for path in outdir.rglob("*")))
        self.assertFalse((outdir / "auto-photo.mp4").exists())

        at = self.run_kestrel("convert", str(photo), "-o",
                              str(self.tmp / "at-still.jpg"),
                              "-p", "thumbnail", "--at", "0.1")
        self.assertEqual(at.returncode, 2, at.stderr)
        self.assertIn("--at does not apply to a still image", at.stderr)
        self.assertNotIn("Traceback", at.stderr)

        inbox = self.tmp / "auto-still-inbox"
        inbox.mkdir()
        shutil.copy(photo, inbox / "photo.jpg")
        shutil.copy(png, inbox / "graphic.png")
        shutil.copy(self.sample, inbox / "clip.mp4")
        batch_out = self.tmp / "auto-still-batch"
        result = self.run_kestrel("batch", str(inbox), "-o", str(batch_out),
                                  "-p", "auto", "-j", "1")
        self.assertEqual(result.returncode, 0, result.stderr)
        for name in ("photo.jpg", "graphic.png", "clip.mp4"):
            self.assertTrue((batch_out / name).is_file(), name)
        self.assertFalse((batch_out / "photo.mp4").exists())
        self.assertFalse((batch_out / "graphic.mp4").exists())

        watch_out = self.tmp / "auto-still-watch"
        result = self.run_kestrel("watch", str(inbox), "-o", str(watch_out),
                                  "-p", "auto", "--once")
        self.assertEqual(result.returncode, 0, result.stderr)
        for name in ("photo.jpg", "graphic.png", "clip.mp4"):
            self.assertTrue((watch_out / name).is_file(), name)
        self.assertFalse((watch_out / "photo.mp4").exists())

        # A video size budget cannot apply to a photo; auto ignores it there
        # instead of failing the stills in an otherwise video batch.
        sized_out = self.tmp / "auto-still-sized"
        result = self.run_kestrel("batch", str(inbox), "-o", str(sized_out),
                                  "-p", "auto", "--target-size", "80K", "-j", "1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((sized_out / "photo.jpg").is_file())
        self.assertTrue((sized_out / "clip.mp4").is_file())
        sized_watch = self.tmp / "auto-still-sized-watch"
        result = self.run_kestrel("watch", str(inbox), "-o", str(sized_watch),
                                  "-p", "auto", "--target-size", "80K", "--once")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((sized_watch / "photo.jpg").is_file())
        self.assertTrue((sized_watch / "clip.mp4").is_file())

    def test_batch_reports_an_empty_folder(self):
        empty = self.tmp / "batch-empty"
        empty.mkdir()
        result = self.run_kestrel("batch", str(empty), "-o", str(self.tmp / "batch-empty-out"))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no media files found", result.stderr)

    def test_unreadable_input_folder_fails_without_a_traceback(self):
        if os.geteuid() == 0:
            self.skipTest("root ignores folder permission bits")
        inbox = self.tmp / "locked-inbox"
        inbox.mkdir()
        inbox.chmod(0)
        try:
            if os.access(inbox, os.R_OK):
                self.skipTest("this filesystem does not enforce folder permissions")
            for command, extra in (
                ("batch", ["-o", str(self.tmp / "locked-batch-out")]),
                ("watch", ["-o", str(self.tmp / "locked-watch-out"), "--once"]),
            ):
                result = self.run_kestrel(command, str(inbox), *extra)
                self.assertEqual(result.returncode, 2, (command, result.stderr))
                self.assertIn("cannot read folder", result.stderr, command)
                self.assertNotIn("Traceback", result.stderr, command)
        finally:
            inbox.chmod(0o755)

    def test_recursive_watch_reports_an_unreadable_subfolder(self):
        if os.geteuid() == 0:
            self.skipTest("root ignores folder permission bits")
        inbox = self.tmp / "watch-locked-subfolder"
        (inbox / "open").mkdir(parents=True)
        (inbox / "locked").mkdir()
        shutil.copy(self.sample, inbox / "open" / "clip.mp4")
        shutil.copy(self.sample, inbox / "locked" / "hidden.mp4")
        locked = inbox / "locked"
        locked.chmod(0)
        try:
            if os.access(locked, os.R_OK):
                self.skipTest("this filesystem does not enforce folder permissions")
            outdir = self.tmp / "watch-locked-subfolder-out"
            result = self.run_kestrel("watch", str(inbox), "-o", str(outdir),
                                      "--recursive", "--once", "-p", "mobile")
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn("cannot read folder", result.stderr)
            self.assertIn("locked", result.stderr)
            self.assertNotIn("Traceback", result.stderr)
            # The readable sibling must not be half-converted while a folder
            # in the same scan cannot be read.
            self.assertFalse(list(outdir.rglob("*.mp4")))
        finally:
            locked.chmod(0o755)

    def test_batch_manifest_and_resume(self):
        outdir = self.tmp / "batch"
        result = self.run_kestrel("batch", str(self.sample), "-o", str(outdir),
                                  "-p", "mobile", "--workers", "2", "--resume")
        self.assertEqual(result.returncode, 0, result.stderr)
        outputs = list(outdir.glob("*.mp4"))
        self.assertEqual(len(outputs), 1)
        manifest = json.loads((outdir / "kestrel-batch.json").read_text())
        self.assertEqual(len(manifest["jobs"]), 1)

    def test_batch_resume_reacts_to_output_name_shifts(self):
        inbox = self.tmp / "batch-shift"
        (inbox / "a").mkdir(parents=True)
        clip_a = inbox / "a" / "clip.mp4"
        shutil.copy(self.sample, clip_a)
        outdir = self.tmp / "batch-shift-out"
        first = self.run_kestrel("batch", str(clip_a), "-o", str(outdir),
                                 "-p", "mobile", "--resume", "--json")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(json.loads(first.stdout)["results"][0]["status"], "done")
        self.assertTrue((outdir / "clip.mp4").exists())
        # Adding a sibling with the same name changes the layout of every
        # output. Resume must not skip the first job in its old location.
        (inbox / "b").mkdir()
        clip_b = inbox / "b" / "clip.mp4"
        shutil.copy(self.sample, clip_b)
        second = self.run_kestrel("batch", str(clip_a), str(clip_b),
                                  "-o", str(outdir), "-p", "mobile",
                                  "--resume", "--json", "-j", "1")
        self.assertEqual(second.returncode, 0, second.stderr)
        statuses = [item["status"] for item in json.loads(second.stdout)["results"]]
        self.assertEqual(statuses, ["done", "done"])
        self.assertTrue((outdir / "a" / "clip.mp4").exists())
        self.assertTrue((outdir / "b" / "clip.mp4").exists())
        third = self.run_kestrel("batch", str(clip_a), str(clip_b),
                                 "-o", str(outdir), "-p", "mobile",
                                 "--resume", "--json", "-j", "1")
        self.assertEqual(third.returncode, 0, third.stderr)
        self.assertEqual([item["status"] for item in json.loads(third.stdout)["results"]],
                         ["skipped", "skipped"])

    def test_batch_recovers_from_corrupt_manifest(self):
        inbox = self.tmp / "batch-corrupt"
        inbox.mkdir()
        clip = inbox / "clip.mp4"
        shutil.copy(self.sample, clip)
        outdir = self.tmp / "batch-corrupt-out"
        outdir.mkdir()
        (outdir / "kestrel-batch.json").write_text("[]")
        first = self.run_kestrel("batch", str(clip), "-o", str(outdir),
                                 "-p", "mobile", "--resume")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertIn("ignoring unreadable batch manifest", first.stdout)
        self.assertTrue((outdir / "clip.mp4").exists())
        manifest = json.loads((outdir / "kestrel-batch.json").read_text())
        self.assertIsInstance(manifest["jobs"], dict)
        self.assertEqual(len(manifest["jobs"]), 1)
        (outdir / "kestrel-batch.json").write_text('{"jobs": {"bad": 5}}')
        second = self.run_kestrel("batch", str(clip), "-o", str(outdir),
                                  "-p", "mobile", "--resume", "--force")
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertNotIn("Traceback", second.stderr)
        rebuilt = json.loads((outdir / "kestrel-batch.json").read_text())
        self.assertEqual(len(rebuilt["jobs"]), 1)
        (outdir / "kestrel-batch.json").write_bytes(b"\xff\xfe\x00\x00")
        third = self.run_kestrel("batch", str(clip), "-o", str(outdir),
                                 "-p", "mobile", "--resume", "--force")
        self.assertEqual(third.returncode, 0, third.stderr)
        self.assertIn("ignoring unreadable batch manifest", third.stdout)
        self.assertNotIn("Traceback", third.stderr)
        self.assertEqual(len(json.loads(
            (outdir / "kestrel-batch.json").read_text())["jobs"]), 1)

    def test_batch_json_stays_valid_when_the_manifest_is_rebuilt(self):
        inbox = self.tmp / "batch-json-warning"
        inbox.mkdir()
        shutil.copy(self.sample, inbox / "clip.mp4")
        outdir = self.tmp / "batch-json-warning-out"
        outdir.mkdir()
        (outdir / "kestrel-batch.json").write_text("{not json")
        result = self.run_kestrel("batch", str(inbox), "-o", str(outdir),
                                  "--resume", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ignoring unreadable batch manifest", result.stderr)
        self.assertNotIn("ignoring unreadable batch manifest", result.stdout)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["ok"], 1)
        self.assertEqual(payload["results"][0]["status"], "done")

    def test_batch_and_watch_ignore_deeply_nested_state_json(self):
        # json.loads raises RecursionError before the old ValueError handler
        # could rebuild the cache, which escaped as a traceback.
        deep = "[" * 100000 + "]" * 100000
        inbox = self.tmp / "deep-json-inbox"
        inbox.mkdir()
        shutil.copy(self.sample, inbox / "clip.mp4")
        outdir = self.tmp / "deep-json-out"
        outdir.mkdir()
        (outdir / "kestrel-batch.json").write_text(deep)
        batch = self.run_kestrel("batch", str(inbox), "-o", str(outdir),
                                 "--resume")
        self.assertEqual(batch.returncode, 0, batch.stderr)
        self.assertIn("ignoring unreadable batch manifest", batch.stdout)
        self.assertNotIn("Traceback", batch.stderr)
        self.assertTrue((outdir / "clip.mp4").is_file())

        watch_out = self.tmp / "deep-json-watch-out"
        watch_out.mkdir()
        (watch_out / ".kestrel-watch.json").write_text(deep)
        watch = self.run_kestrel("watch", str(inbox), "-o", str(watch_out),
                                 "--once")
        self.assertEqual(watch.returncode, 0, watch.stderr)
        self.assertIn("ignoring unreadable watch state", watch.stdout)
        self.assertNotIn("Traceback", watch.stderr)
        self.assertTrue((watch_out / "clip.mp4").is_file())
        self.assertEqual(len(json.loads(
            (watch_out / ".kestrel-watch.json").read_text())["processed"]), 1)

    def test_batch_ignores_unresolvable_manifest_output(self):
        inbox = self.tmp / "batch-state-nul"
        inbox.mkdir()
        clip = inbox / "clip.mp4"
        shutil.copy(self.sample, clip)
        outdir = self.tmp / "batch-state-nul-out"
        first = self.run_kestrel("batch", str(clip), "-o", str(outdir),
                                 "-p", "mobile", "--resume", "--json")
        self.assertEqual(first.returncode, 0, first.stderr)
        manifest_path = outdir / "kestrel-batch.json"
        manifest = json.loads(manifest_path.read_text())
        job = next(iter(manifest["jobs"].values()))
        job["output"] = "\u0000not-a-path"
        manifest_path.write_text(json.dumps(manifest))
        second = self.run_kestrel("batch", str(clip), "-o", str(outdir),
                                  "-p", "mobile", "--resume", "--json")
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertNotIn("Traceback", second.stderr)
        self.assertEqual(json.loads(second.stdout)["results"][0]["status"], "done")
        rebuilt = json.loads(manifest_path.read_text())
        stored = next(iter(rebuilt["jobs"].values()))["output"]
        self.assertEqual(Path(stored).resolve(), (outdir / "clip.mp4").resolve())

    def test_watch_ignores_a_non_finite_generation(self):
        # JSON `1e999` loads as infinity. int(infinity) raises OverflowError,
        # which escaped as a traceback before the watcher read any source.
        inbox = self.tmp / "watch-inf-generation-in"
        inbox.mkdir()
        shutil.copy(self.sample, inbox / "clip.mp4")
        outdir = self.tmp / "watch-inf-generation-out"
        outdir.mkdir()
        state_path = outdir / ".kestrel-watch.json"
        state_path.write_text('{"generation": 1e999, "processed": {}}')
        result = self.run_kestrel("watch", str(inbox), "-o", str(outdir),
                                  "--once")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ignoring unreadable watch state", result.stdout)
        self.assertNotIn("Traceback", result.stderr)
        self.assertTrue((outdir / "clip.mp4").is_file())
        rebuilt = json.loads(state_path.read_text())
        self.assertEqual(rebuilt["generation"], 1)
        self.assertEqual(len(rebuilt["processed"]), 1)

    def test_batch_refuses_a_folder_at_the_output_path(self):
        inbox = self.tmp / "batch-folder-output"
        inbox.mkdir()
        clip = inbox / "clip.mp4"
        shutil.copy(self.sample, clip)
        before = clip.read_bytes()
        outdir = self.tmp / "batch-folder-output-out"
        (outdir / "clip.mp4").mkdir(parents=True)
        result = self.run_kestrel("batch", str(clip), "-o", str(outdir),
                                  "-p", "mobile", "--force", "--json")
        self.assertEqual(result.returncode, 1, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["results"][0]["status"], "error")
        self.assertIn("folder", payload["results"][0]["error"])
        self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(clip.read_bytes(), before)
        self.assertFalse((outdir / "clip.mp4" / "clip-kestrel.mp4").exists())

    def test_batch_does_not_follow_a_symlinked_output_folder(self):
        inbox = self.tmp / "batch-symlink-output"
        inbox.mkdir()
        clip = inbox / "clip.mp4"
        shutil.copy(self.sample, clip)
        before = clip.read_bytes()
        outdir = self.tmp / "batch-symlink-output-out"
        outdir.mkdir()
        try:
            os.symlink(inbox, outdir / "clip.mp4", target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("this platform cannot create directory symlinks")
        result = self.run_kestrel("batch", str(clip), "-o", str(outdir),
                                  "-p", "mobile", "--force", "--json")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("folder", json.loads(result.stdout)["results"][0]["error"])
        self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(clip.read_bytes(), before)
        self.assertFalse((inbox / "clip-kestrel.mp4").exists())

    def test_batch_resume_does_not_skip_a_folder_output(self):
        inbox = self.tmp / "batch-folder-resume"
        inbox.mkdir()
        clip = inbox / "clip.mp4"
        shutil.copy(self.sample, clip)
        outdir = self.tmp / "batch-folder-resume-out"
        first = self.run_kestrel("batch", str(clip), "-o", str(outdir),
                                 "-p", "mobile", "--resume", "--json")
        self.assertEqual(first.returncode, 0, first.stderr)
        output = outdir / "clip.mp4"
        output.unlink()
        output.mkdir()
        second = self.run_kestrel("batch", str(clip), "-o", str(outdir),
                                  "-p", "mobile", "--resume", "--json")
        self.assertEqual(second.returncode, 1, second.stderr)
        self.assertEqual(json.loads(second.stdout)["results"][0]["status"], "error")
        self.assertIn("folder", json.loads(second.stdout)["results"][0]["error"])
        self.assertNotIn("Traceback", second.stderr)

    def test_batch_resume_does_not_skip_a_special_output(self):
        if not hasattr(os, "mkfifo"):
            self.skipTest("this platform has no named pipes")
        inbox = self.tmp / "batch-special-resume"
        inbox.mkdir()
        clip = inbox / "clip.mp4"
        shutil.copy(self.sample, clip)
        outdir = self.tmp / "batch-special-resume-out"
        first = self.run_kestrel("batch", str(clip), "-o", str(outdir),
                                 "-p", "mobile", "--resume", "--json")
        self.assertEqual(first.returncode, 0, first.stderr)
        output = outdir / "clip.mp4"
        output.unlink()
        os.mkfifo(output)
        try:
            second = self.run_kestrel("batch", str(clip), "-o", str(outdir),
                                      "-p", "mobile", "--resume", "--json")
            self.assertEqual(second.returncode, 1, second.stderr)
            result = json.loads(second.stdout)["results"][0]
            self.assertEqual(result["status"], "error")
            self.assertIn("not a regular file", result["error"])
            self.assertNotIn("Traceback", second.stderr)
        finally:
            output.unlink(missing_ok=True)
        # Once the pipe is gone the recorded job is stale and can be rebuilt.
        third = self.run_kestrel("batch", str(clip), "-o", str(outdir),
                                 "-p", "mobile", "--resume", "--json")
        self.assertEqual(third.returncode, 0, third.stderr)
        self.assertEqual(json.loads(third.stdout)["results"][0]["status"], "done")
        self.assertTrue(output.is_file())

    def test_watch_refuses_a_folder_at_the_output_path(self):
        inbox = self.tmp / "watch-folder-output"
        inbox.mkdir()
        clip = inbox / "clip.mp4"
        shutil.copy(self.sample, clip)
        before = clip.read_bytes()
        outdir = self.tmp / "watch-folder-output-out"
        (outdir / "clip.mp4").mkdir(parents=True)
        result = self.run_kestrel("watch", str(inbox), "-o", str(outdir),
                                  "--once", "--force", "--json")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("output path is a folder", result.stdout)
        self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(clip.read_bytes(), before)
        self.assertFalse((outdir / "clip.mp4" / "clip-kestrel.mp4").exists())

    def test_batch_resume_reencodes_changed_source(self):
        inbox = self.tmp / "resume"
        inbox.mkdir()
        clip = inbox / "clip.mp4"
        shutil.copy(self.sample, clip)
        outdir = self.tmp / "resume-out"
        first = self.run_kestrel("batch", str(clip), "-o", str(outdir),
                                 "-p", "mobile", "--resume", "--json")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(json.loads(first.stdout)["results"][0]["status"], "done")
        stat = clip.stat()
        os.utime(clip, ns=(stat.st_atime_ns, stat.st_mtime_ns + 2_000_000_000))
        second = self.run_kestrel("batch", str(clip), "-o", str(outdir),
                                  "-p", "mobile", "--resume", "--json")
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(json.loads(second.stdout)["results"][0]["status"], "done")
        third = self.run_kestrel("batch", str(clip), "-o", str(outdir),
                                 "-p", "mobile", "--resume", "--json")
        self.assertEqual(third.returncode, 0, third.stderr)
        self.assertEqual(json.loads(third.stdout)["results"][0]["status"], "skipped")

    def test_batch_resume_reencodes_when_output_vanishes_after_the_check(self):
        from kestrel import commands as commands_mod
        from kestrel.util import Palette

        inbox = self.tmp / "resume-vanish"
        inbox.mkdir()
        clip = inbox / "clip.mp4"
        shutil.copy(self.sample, clip)
        outdir = self.tmp / "resume-vanish-out"
        outdir.mkdir()
        output = outdir / "clip.mp4"
        output.write_bytes(b"stale output")

        def vanish(_previous, _input_path, _output, _settings):
            # Simulate another process removing the output in the gap between
            # the resume check and reading its size.
            output.unlink(missing_ok=True)
            return True

        opts = commands_mod.BatchOptions(
            inputs=[clip], outdir=outdir, preset="mobile", workers=1,
            resume=True, quiet=True)
        with mock.patch.object(commands_mod, "batch_job_is_current", vanish):
            code = commands_mod.batch(self.engine, opts, Palette(enabled=False))
        self.assertEqual(code, 0)
        self.assertTrue(output.is_file())
        self.assertGreater(output.stat().st_size, 1000)
        self.assertNotEqual(output.read_bytes(), b"stale output")

    def test_batch_resume_does_not_overwrite_a_new_containers_file(self):
        inbox = self.tmp / "batch-container-change"
        inbox.mkdir()
        clip = inbox / "clip.mp4"
        shutil.copy(self.sample, clip)
        outdir = self.tmp / "batch-container-change-out"
        first = self.run_kestrel("batch", str(clip), "-o", str(outdir),
                                 "-p", "mobile", "--resume", "--json")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertTrue((outdir / "clip.mp4").is_file())

        # The audio preset plans clip.ogg. The manifest's done job recorded
        # clip.mp4, so resume must not claim clip.ogg and overwrite a file it
        # never wrote. The ordinary overwrite guard refuses it instead.
        foreign = outdir / "clip.ogg"
        foreign.write_bytes(b"DO NOT TOUCH\n")
        second = self.run_kestrel("batch", str(clip), "-o", str(outdir),
                                  "-p", "audio", "--resume", "--json")
        self.assertEqual(second.returncode, 1, second.stdout + second.stderr)
        result = json.loads(second.stdout)["results"][0]
        self.assertEqual(result["status"], "error")
        self.assertIn("already exists", result["error"])
        self.assertEqual(foreign.read_bytes(), b"DO NOT TOUCH\n")
        self.assertIn("--force", result.get("hint", ""))

        # An explicit --force is still the way to replace it.
        third = self.run_kestrel("batch", str(clip), "-o", str(outdir),
                                 "-p", "audio", "--resume", "--force", "--json")
        self.assertEqual(third.returncode, 0, third.stderr)
        self.assertEqual(json.loads(third.stdout)["results"][0]["status"], "done")
        info = self.probe(foreign)
        self.assertFalse(info["video"])
        self.assertTrue(info["audio"])

    def test_batch_resume_honours_changed_settings_and_force(self):
        inbox = self.tmp / "resume-settings"
        inbox.mkdir()
        clip = inbox / "clip.mp4"
        shutil.copy(self.sample, clip)
        outdir = self.tmp / "resume-settings-out"
        first = self.run_kestrel("batch", str(clip), "-o", str(outdir),
                                 "-p", "mobile", "--resume", "--json")
        self.assertEqual(first.returncode, 0, first.stderr)
        manifest = json.loads((outdir / "kestrel-batch.json").read_text())
        job = next(iter(manifest["jobs"].values()))
        self.assertEqual(job["settings"]["preset"], "mobile")
        second = self.run_kestrel("batch", str(clip), "-o", str(outdir),
                                  "-p", "web", "--resume", "--json")
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(json.loads(second.stdout)["results"][0]["status"], "done")
        third = self.run_kestrel("batch", str(clip), "-o", str(outdir),
                                 "-p", "web", "--resume", "--json")
        self.assertEqual(third.returncode, 0, third.stderr)
        self.assertEqual(json.loads(third.stdout)["results"][0]["status"], "skipped")
        fourth = self.run_kestrel("batch", str(clip), "-o", str(outdir),
                                  "-p", "web", "--resume", "--force", "--json")
        self.assertEqual(fourth.returncode, 0, fourth.stderr)
        self.assertEqual(json.loads(fourth.stdout)["results"][0]["status"], "done")

    def test_target_size_webm_uses_vp9(self):
        out = self.tmp / "sized.webm"
        result = self.run_kestrel("compress", str(self.sample), "-o", str(out),
                                  "-p", "vp9", "--target-size", "150K", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(data["video"]["codec"], "vp9")
        self.assertTrue(data["target_hit"])
        self.assertLessEqual(data["size"], int(150 * 1024 * 1.10))

    def test_target_size_refuses_lossless_audio_presets(self):
        for preset, suffix in (("archive", "mkv"), ("archive-h264", "mkv"),
                               ("cinema", "mov")):
            out = self.tmp / f"lossless-target-{preset}.{suffix}"
            result = self.run_kestrel("convert", str(self.sample), "-o",
                                      str(out), "--preset", preset,
                                      "--target-size", "1M")
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn("cannot budget lossless", result.stderr, preset)
            self.assertIn("--audio-codec aac", result.stderr, preset)
            self.assertIn("--target-bitrate", result.stderr, preset)
            self.assertNotIn("Traceback", result.stderr, preset)
            self.assertFalse(out.exists(), preset)

    def test_target_size_works_with_a_lossy_audio_replacement(self):
        out = self.tmp / "sized-archive-aac.mkv"
        result = self.run_kestrel("compress", str(self.sample), "-o", str(out),
                                  "-p", "archive", "--target-size", "150K",
                                  "--audio-codec", "aac", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(data["video"]["codec"], "hevc")
        self.assertTrue(data["target_hit"], data)
        self.assertLessEqual(data["size"], int(150 * 1024 * 1.10))

        silent = self.tmp / "sized-archive-silent.mkv"
        result = self.run_kestrel("compress", str(self.sample), "-o", str(silent),
                                  "-p", "archive", "--target-size", "150K",
                                  "--no-audio", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIsNone(json.loads(result.stdout).get("audio"))

    def _make_negative_start_target_source(self, tracks: int) -> Path:
        """A Matroska clip whose AAC priming puts the timeline below zero."""
        source = self.tmp / f"target-negative-start-{tracks}.mkv"
        command = [str(self.engine.path), "-hide_banner", "-loglevel", "error",
                   "-y", "-f", "lavfi",
                   "-i", "testsrc2=size=320x180:rate=24:duration=5"]
        for index in range(tracks):
            command += ["-f", "lavfi",
                        f"-i", f"sine=frequency={440 + index * 220}:duration=5"]
        command += ["-map", "0:v"]
        for index in range(tracks):
            command += ["-map", f"{index + 1}:a"]
        command += ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "28",
                    "-c:a", "aac", "-b:a", "64k", str(source)]
        made = subprocess.run(command, capture_output=True, text=True)
        self.assertEqual(made.returncode, 0, made.stderr)
        return source

    def test_target_size_refuses_kept_cover_art(self):
        cover = self.tmp / "target-cover.png"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "color=c=red:s=64x64:d=1", "-frames:v", "1",
            str(cover),
        ], capture_output=True, text=True)
        self.assertEqual(made.returncode, 0, made.stderr)
        plain = self.tmp / "target-cover-source.m4a"
        result = self.run_kestrel("audio", str(self.sample), "-o", str(plain),
                                  "--duration", "0.5", "--force")
        self.assertEqual(result.returncode, 0, result.stderr)
        tagged = self.tmp / "target-cover-art.m4a"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(plain), "-i", str(cover), "-map", "0", "-map", "1",
            "-c", "copy", "-disposition:v", "attached_pic", str(tagged),
        ], capture_output=True, text=True)
        self.assertEqual(made.returncode, 0, made.stderr)
        self.assertTrue(self.probe(tagged)["video"]["attached_pic"])

        out = self.tmp / "target-cover-refused.m4a"
        result = self.run_kestrel("convert", str(tagged), "-o", str(out),
                                  "-p", "audio", "--target-size", "20K",
                                  "--force")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("cannot budget embedded cover art", result.stderr)
        self.assertIn("--strip-metadata", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertFalse(out.exists())

        stripped = self.tmp / "target-cover-stripped.m4a"
        result = self.run_kestrel("convert", str(tagged), "-o", str(stripped),
                                  "-p", "audio", "--target-size", "20K",
                                  "--strip-metadata", "--force")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIsNone(self.probe(stripped).get("video"))

    def test_target_size_budgets_kept_attachments(self):
        base = self._make_negative_start_target_source(1)
        attachment = self.tmp / "target-font.bin"
        attachment.write_bytes(b"\0" * 300000)
        source = self.tmp / "target-attachment.mkv"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(base), "-map", "0", "-c", "copy",
            "-attach", str(attachment),
            "-metadata:s:t", "mimetype=application/x-truetype-font",
            "-metadata:s:t", "filename=font.ttf", str(source),
        ], capture_output=True, text=True)
        self.assertEqual(made.returncode, 0, made.stderr)
        info = self.probe(source)
        self.assertEqual(info["attachments"], 1)
        self.assertEqual(info["attachment_tracks"][0]["size"], 300000)

        kept = self.tmp / "target-attachment-kept.mkv"
        result = self.run_kestrel("convert", str(source), "-o", str(kept),
                                  "-p", "web", "--target-size", "2M",
                                  "--force", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertTrue(payload["target_hit"], payload)
        self.assertLessEqual(payload["size"], 2 * 1024 * 1024)
        self.assertEqual(self.probe(kept)["attachments"], 1)

        too_small = self.tmp / "target-attachment-too-small.mkv"
        result = self.run_kestrel("convert", str(source), "-o", str(too_small),
                                  "-p", "web", "--target-size", "200K",
                                  "--force")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("too small", result.stderr)
        self.assertIn("try at least", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertFalse(too_small.exists())

        stripped = self.tmp / "target-attachment-stripped.mkv"
        result = self.run_kestrel("convert", str(source), "-o", str(stripped),
                                  "-p", "web", "--target-size", "200K",
                                  "--strip-metadata", "--force")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.probe(stripped)["attachments"], 0)

    def test_target_size_refuses_kept_bitmap_subtitles(self):
        from kestrel.convert import ConvertOptions, build_plan
        from kestrel.probe import summarize
        info = summarize(self.engine, self.sample)
        info["subtitles"] = 1
        info["subtitle_tracks"] = [{"codec": "hdmv_pgs_subtitle"}]
        opts = ConvertOptions(inputs=[self.sample],
                              output=self.tmp / "target-pgs.mkv",
                              preset="web", target_size="500K")
        with self.assertRaises(KestrelError) as caught:
            build_plan(self.engine, self.sample, presets.get("web"), opts,
                       probe_info=info)
        self.assertIn("bitmap subtitle tracks", caught.exception.message)
        self.assertIn("hdmv_pgs_subtitle", caught.exception.message)
        self.assertIn("--target-bitrate", caught.exception.hint)

        # A container that cannot store PGS drops the track with a warning,
        # so the size target is still usable.
        opts = ConvertOptions(inputs=[self.sample],
                              output=self.tmp / "target-pgs.mp4",
                              preset="web", target_size="500K")
        plan = build_plan(self.engine, self.sample, presets.get("web"), opts,
                          probe_info=info)
        self.assertTrue(any("subtitle tracks will be dropped" in warning
                            for warning in plan.warnings))

    def test_target_size_handles_a_negative_start_timeline(self):
        source = self._make_negative_start_target_source(1)
        origin = subprocess.run([
            str(self.engine.probe_path), "-v", "error",
            "-show_entries", "format=start_time",
            "-of", "default=nw=1:nk=1", str(source),
        ], capture_output=True, text=True)
        self.assertEqual(origin.returncode, 0, origin.stderr)
        self.assertLess(float(origin.stdout.strip()), 0,
                        "fixture no longer starts before zero")
        out = self.tmp / "target-negative-start.mp4"
        result = self.run_kestrel("convert", str(source), "-o", str(out),
                                  "-p", "web", "--target-size", "400K",
                                  "--force")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(out.is_file())
        self.assertNotIn("Incomplete MB-tree", result.stderr)
        self.assertNotIn("Conversion failed", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_target_size_budgets_every_retained_audio_track(self):
        source = self._make_negative_start_target_source(2)
        out = self.tmp / "target-two-audio-tracks.mp4"
        result = self.run_kestrel("convert", str(source), "-o", str(out),
                                  "-p", "web", "--target-size", "500K",
                                  "--force", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertTrue(payload["target_hit"], payload)
        # The budget is a total-file cap: one audio track's bitrate for every
        # track that is kept, not just the first one.
        self.assertLessEqual(payload["size"], 500 * 1024)
        info = self.probe(out)
        self.assertEqual(len(info["audio_tracks"]), 2)
        self.assertNotIn("Traceback", result.stderr)

    def test_batch_target_size(self):
        outdir = self.tmp / "batch-sized"
        result = self.run_kestrel("batch", str(self.sample), "-o", str(outdir),
                                  "-p", "mobile", "--target-size", "120K", "-j", "1")
        self.assertEqual(result.returncode, 0, result.stderr)
        outputs = list(outdir.glob("*.mp4"))
        self.assertEqual(len(outputs), 1)
        self.assertLessEqual(outputs[0].stat().st_size, 130 * 1024)

    def test_batch_failure_keeps_its_hint(self):
        inbox = self.tmp / "batch-hint"
        inbox.mkdir()
        shutil.copy(self.sample, inbox / "clip.mp4")
        human = self.run_kestrel("batch", str(inbox), "-o",
                                 str(self.tmp / "batch-hint-out"),
                                 "--target-size", "1k")
        self.assertEqual(human.returncode, 1, human.stderr)
        self.assertIn("too small", human.stdout)
        self.assertIn("try at least", human.stdout)
        machine = self.run_kestrel("batch", str(inbox), "-o",
                                   str(self.tmp / "batch-hint-out"),
                                   "--target-size", "1k", "--json")
        self.assertEqual(machine.returncode, 1, machine.stderr)
        row = json.loads(machine.stdout)["results"][0]
        self.assertIn("too small", row["error"])
        self.assertIn("try at least", row["hint"])
        self.assertNotIn("Traceback", machine.stderr)
        manifest = json.loads(
            (self.tmp / "batch-hint-out" / "kestrel-batch.json").read_text())
        entry = next(iter(manifest["jobs"].values()))
        self.assertIn("try at least", entry["hint"])

    def test_batch_and_watch_tonemap_hdr_sources(self):
        batch_out = self.tmp / "batch-tonemap"
        result = self.run_kestrel(
            "batch", str(self.hdr_sample), "-o", str(batch_out),
            "-p", "web", "--tonemap", "-j", "1", "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        batch_video = self.probe(batch_out / "hdr-sample.mp4")["video"]
        self.assertFalse(batch_video["hdr"])
        self.assertEqual(batch_video["color_transfer"], "bt709")

        inbox = self.tmp / "watch-tonemap-in"
        inbox.mkdir()
        shutil.copy(self.hdr_sample, inbox / "clip.mkv")
        watch_out = self.tmp / "watch-tonemap"
        result = self.run_kestrel(
            "watch", str(inbox), "-o", str(watch_out), "--once",
            "-p", "web", "--tonemap", "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        watch_video = self.probe(watch_out / "clip.mp4")["video"]
        self.assertFalse(watch_video["hdr"])
        self.assertEqual(watch_video["color_transfer"], "bt709")

    def test_batch_and_watch_target_bitrate(self):
        inbox = self.tmp / "bitrate-in"
        inbox.mkdir()
        shutil.copy(self.sample, inbox / "clip.mp4")
        rates = {}
        for rate in ("200k", "800k"):
            outdir = self.tmp / f"batch-bitrate-{rate}"
            result = self.run_kestrel("batch", str(inbox / "clip.mp4"), "-o",
                                      str(outdir), "--target-bitrate", rate,
                                      "-p", "web", "-j", "1", "--force", "--quiet")
            self.assertEqual(result.returncode, 0, result.stderr)
            rates[rate] = self.probe(outdir / "clip.mp4")["bitrate"]
        self.assertGreater(rates["800k"], rates["200k"] * 1.5)
        watch_out = self.tmp / "watch-bitrate"
        watched = self.run_kestrel("watch", str(inbox), "-o", str(watch_out),
                                   "--once", "--target-bitrate", "400k",
                                   "-p", "web")
        self.assertEqual(watched.returncode, 0, watched.stderr)
        self.assertGreater(self.probe(watch_out / "clip.mp4")["bitrate"], 0)

    def test_batch_and_watch_reject_invalid_target_bitrates(self):
        empty = self.tmp / "empty-target-bitrate"
        empty.mkdir()
        for rate, needle in (("nope", "cannot understand bitrate"),
                             ("1", "outside the usable range"),
                             ("716M", "outside the usable range")):
            watch_out = self.tmp / f"watch-target-rate-{rate}"
            result = self.run_kestrel("watch", str(empty), "-o",
                                      str(watch_out), "--once",
                                      "--target-bitrate", rate, "--quiet")
            self.assertEqual(result.returncode, 2, rate)
            self.assertIn(needle, result.stderr, rate)
            self.assertFalse(watch_out.exists(), rate)
            batch_out = self.tmp / f"batch-target-rate-{rate}"
            result = self.run_kestrel("batch", str(self.sample), "-o",
                                      str(batch_out), "--target-bitrate", rate,
                                      "--quiet")
            self.assertEqual(result.returncode, 2, rate)
            self.assertIn(needle, result.stderr, rate)
            self.assertFalse(batch_out.exists(), rate)
            self.assertNotIn("Traceback", result.stderr, rate)
        for command in (("watch", str(empty), "-o",
                         str(self.tmp / "watch-both-targets"), "--once"),
                        ("batch", str(self.sample), "-o",
                         str(self.tmp / "batch-both-targets"))):
            result = self.run_kestrel(*command, "--target-size", "1M",
                                      "--target-bitrate", "2M", "--quiet")
            self.assertEqual(result.returncode, 2, command[0])
            self.assertIn("mutually exclusive", result.stderr, command[0])

    def test_absurd_video_targets_are_refused_before_encoding(self):
        # A 3x -bufsize buffer overflows FFmpeg's signed 32-bit option above
        # about 715M. The encoder then never opens and the user saw only
        # "the encode produced no frames".
        huge_rate = self.tmp / "huge-rate.mp4"
        result = self.run_kestrel(
            "convert", str(self.sample), "-o", str(huge_rate),
            "--target-bitrate", "716M", "--force", "--dry-run")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("outside the usable range", result.stderr)
        self.assertIn("700M", result.stderr)
        self.assertFalse(huge_rate.exists())
        self.assertNotIn("no frames", result.stderr)

        huge_size = self.tmp / "huge-size.mp4"
        result = self.run_kestrel(
            "convert", str(self.sample), "-o", str(huge_size),
            "--target-size", "100M", "--dry-run")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("too large for 1s of video", result.stderr)
        self.assertIn("smaller --target-size", result.stderr)
        self.assertFalse(huge_size.exists())
        self.assertNotIn("Traceback", result.stderr)

        short_size = self.tmp / "short-huge-size.mp4"
        result = self.run_kestrel(
            "convert", str(self.sample), "-o", str(short_size),
            "--start", "0", "--duration", "0.1",
            "--target-size", "25M", "--dry-run")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("too large for 0.1s of video", result.stderr)
        self.assertFalse(short_size.exists())

        # The boundary and a size just under the ceiling still work.
        accepted = self.tmp / "accepted-target.mp4"
        result = self.run_kestrel(
            "convert", str(self.sample), "-o", str(accepted),
            "--target-bitrate", "700M", "--start", "0", "--duration", "0.2",
            "--force", "--quiet")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(accepted.is_file())
        result = self.run_kestrel(
            "convert", str(self.sample), "-o", str(self.tmp / "planned.mp4"),
            "--target-size", "80M", "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_batch_preserves_same_stem_inputs(self):
        inbox = self.tmp / "same-stem"
        for folder in ("a", "b"):
            (inbox / folder).mkdir(parents=True)
            shutil.copy(self.sample, inbox / folder / "clip.mp4")
        outdir = self.tmp / "same-stem-out"
        result = self.run_kestrel("batch", str(inbox / "a" / "clip.mp4"),
                                  str(inbox / "b" / "clip.mp4"),
                                  "-o", str(outdir), "-p", "mobile", "-j", "2")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((outdir / "a" / "clip.mp4").exists())
        self.assertTrue((outdir / "b" / "clip.mp4").exists())

    def test_convert_disambiguates_same_stem_inputs(self):
        inbox = self.tmp / "convert-same-stem"
        (inbox / "a").mkdir(parents=True)
        (inbox / "b").mkdir()
        shutil.copy(self.sample, inbox / "a" / "clip.mp4")
        shutil.copy(self.sample, inbox / "b" / "clip.mp4")
        outdir = self.tmp / "convert-same-stem-out"
        result = self.run_kestrel("convert", str(inbox / "a" / "clip.mp4"),
                                  str(inbox / "b" / "clip.mp4"),
                                  "--outdir", str(outdir), "-p", "mobile")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((outdir / "clip-kestrel.mp4").exists())
        self.assertTrue((outdir / "clip-kestrel-mp4.mp4").exists())

    def test_watch_once(self):
        inbox = self.tmp / "inbox"
        inbox.mkdir()
        shutil.copy(self.sample, inbox / "new.mp4")
        outdir = self.tmp / "watched"
        result = self.run_kestrel("watch", str(inbox), "-o", str(outdir),
                                  "--once", "-p", "mobile", "--settle", "60")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((outdir / "new.mp4").exists())
        self.assertTrue((outdir / ".kestrel-watch.json").exists())

    def test_watch_dry_run_previews_without_encoding(self):
        inbox = self.tmp / "watch-dry"
        inbox.mkdir()
        shutil.copy(self.sample, inbox / "clip.mp4")
        outdir = self.tmp / "watch-dry-out"
        preview = self.run_kestrel("watch", str(inbox), "-o", str(outdir),
                                   "--once", "--dry-run", "-p", "mobile",
                                   "--json")
        self.assertEqual(preview.returncode, 0, preview.stderr)
        events = [json.loads(line) for line in preview.stdout.splitlines()]
        self.assertEqual([event["event"] for event in events],
                         ["planned", "summary"])
        self.assertEqual(events[0]["output"],
                         str((outdir / "clip.mp4").resolve()))
        self.assertEqual(events[1]["planned"], 1)
        self.assertFalse(outdir.exists())
        self.assertFalse((outdir / "clip.mp4").exists())
        self.assertFalse((outdir / ".kestrel-watch.json").exists())

        missing_once = self.run_kestrel("watch", str(inbox), "-o", str(outdir),
                                        "--dry-run", "--json")
        self.assertEqual(missing_once.returncode, 2, missing_once.stderr)
        self.assertIn("--dry-run needs --once", missing_once.stderr)

        real = self.run_kestrel("watch", str(inbox), "-o", str(outdir),
                                "--once", "-p", "mobile", "--quiet")
        self.assertEqual(real.returncode, 0, real.stderr)
        after = self.run_kestrel("watch", str(inbox), "-o", str(outdir),
                                 "--once", "--dry-run", "-p", "mobile",
                                 "--json")
        self.assertEqual(after.returncode, 0, after.stderr)
        summary = json.loads(after.stdout.splitlines()[-1])
        self.assertEqual(summary["planned"], 0)
        self.assertEqual(summary["skipped"], 1)

    def test_watch_json_emits_ndjson(self):
        inbox = self.tmp / "watch-json"
        inbox.mkdir()
        shutil.copy(self.sample, inbox / "clip.mp4")
        outdir = self.tmp / "watch-json-out"
        first = self.run_kestrel("watch", str(inbox), "-o", str(outdir),
                                 "--once", "-p", "mobile", "--json")
        self.assertEqual(first.returncode, 0, first.stderr)
        events = [json.loads(line) for line in first.stdout.splitlines()]
        self.assertEqual([event["event"] for event in events],
                         ["converted", "summary"])
        self.assertEqual(events[0]["input"],
                         str((inbox / "clip.mp4").resolve()))
        self.assertEqual(events[0]["output"],
                         str((outdir / "clip.mp4").resolve()))
        self.assertGreater(events[0]["size"], 0)
        self.assertEqual(events[1]["converted"], 1)
        self.assertEqual(events[1]["failed"], 0)
        self.assertNotIn("watching", first.stdout)

        second = self.run_kestrel("watch", str(inbox), "-o", str(outdir),
                                  "--once", "-p", "mobile", "--json")
        self.assertEqual(second.returncode, 0, second.stderr)
        events = [json.loads(line) for line in second.stdout.splitlines()]
        self.assertEqual([event["event"] for event in events], ["summary"])
        self.assertEqual(events[0]["skipped"], 1)
        self.assertEqual(events[0]["converted"], 0)

        failed = self.run_kestrel("watch", str(inbox), "-o",
                                  str(self.tmp / "watch-json-fail"),
                                  "--once", "--target-size", "1k", "--json")
        self.assertEqual(failed.returncode, 1, failed.stderr)
        events = [json.loads(line) for line in failed.stdout.splitlines()]
        self.assertEqual(events[0]["event"], "failed")
        self.assertIn("too small", events[0]["error"])
        self.assertIn("try at least", events[0]["hint"])
        self.assertEqual(events[-1]["event"], "summary")
        self.assertEqual(events[-1]["failed"], 1)
        self.assertNotIn("Traceback", failed.stderr)

    def test_watch_once_reports_failure(self):
        inbox = self.tmp / "watch-fail"
        inbox.mkdir()
        shutil.copy(self.sample, inbox / "clip.mp4")
        outdir = self.tmp / "watch-fail-out"
        result = self.run_kestrel("watch", str(inbox), "-o", str(outdir),
                                  "--once", "--target-size", "1k", "--quiet")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("too small", result.stdout)
        self.assertIn("try at least", result.stdout)
        self.assertNotIn("Traceback", result.stderr)

    def test_watch_recovers_from_corrupt_state(self):
        inbox = self.tmp / "watch-corrupt"
        inbox.mkdir()
        shutil.copy(self.sample, inbox / "clip.mp4")
        outdir = self.tmp / "watch-corrupt-out"
        outdir.mkdir()
        state_path = outdir / ".kestrel-watch.json"
        state_path.write_text("[]")
        first = self.run_kestrel("watch", str(inbox), "-o", str(outdir),
                                 "--once", "--quiet")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(first.stdout, "")
        self.assertNotIn("Traceback", first.stderr)
        self.assertTrue((outdir / "clip.mp4").exists())
        state = json.loads(state_path.read_text())
        self.assertIsInstance(state["processed"], dict)
        self.assertEqual(len(state["processed"]), 1)
        state_path.write_text('{"processed": {"bad": 5}}')
        second = self.run_kestrel("watch", str(inbox), "-o", str(outdir),
                                  "--once", "--quiet", "--force")
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertNotIn("Traceback", second.stderr)
        rebuilt = json.loads(state_path.read_text())
        self.assertEqual(len(rebuilt["processed"]), 1)
        state_path.write_bytes(b"\xff\xfe\x00\x00")
        third = self.run_kestrel("watch", str(inbox), "-o", str(outdir),
                                 "--once", "--quiet", "--force")
        self.assertEqual(third.returncode, 0, third.stderr)
        self.assertNotIn("Traceback", third.stderr)
        recovered = json.loads(state_path.read_text())
        self.assertEqual(len(recovered["processed"]), 1)

    def test_watch_recovers_from_unresolvable_state_output(self):
        inbox = self.tmp / "watch-state-nul"
        inbox.mkdir()
        clip = inbox / "clip.mp4"
        shutil.copy(self.sample, clip)
        outdir = self.tmp / "watch-state-nul-out"
        first = self.run_kestrel("watch", str(inbox), "-o", str(outdir), "--once")
        self.assertEqual(first.returncode, 0, first.stderr)
        state_path = outdir / ".kestrel-watch.json"
        state = json.loads(state_path.read_text())
        entry = next(iter(state["processed"].values()))
        entry["output"] = "\u0000not-a-path"
        state_path.write_text(json.dumps(state))
        (outdir / "clip.mp4").unlink()
        second = self.run_kestrel("watch", str(inbox), "-o", str(outdir), "--once")
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertNotIn("Traceback", second.stderr)
        self.assertIn("ignoring unreadable watch state", second.stdout)
        self.assertTrue((outdir / "clip.mp4").is_file())
        rebuilt = json.loads(state_path.read_text())
        stored = next(iter(rebuilt["processed"].values()))["output"]
        self.assertEqual(Path(stored).resolve(), (outdir / "clip.mp4").resolve())

    def test_watch_ignores_state_outputs_outside_its_folder(self):
        inbox = self.tmp / "watch-state-paths"
        inbox.mkdir()
        clip = inbox / "clip.mp4"
        other = inbox / "other.mp4"
        shutil.copy(self.sample, clip)
        shutil.copy(self.sample, other)
        precious = self.tmp / "precious.mp4"
        shutil.copy(self.sample, precious)
        clip_before = clip.read_bytes()
        other_before = other.read_bytes()
        precious_before = precious.read_bytes()
        outdir = self.tmp / "watch-state-paths-out"
        outdir.mkdir()
        settings = {"preset": "mobile", "quality": "balanced",
                    "target_size": None, "target_bitrate": None}
        state = {"generation": 1, "processed": {
            str(clip.resolve()): {
                "mtime": clip.stat().st_mtime, "status": "done",
                "output": str(other), "settings": settings},
            str(other.resolve()): {
                "mtime": other.stat().st_mtime, "status": "done",
                "output": str(precious), "settings": settings},
        }}
        (outdir / ".kestrel-watch.json").write_text(json.dumps(state))
        result = self.run_kestrel("watch", str(inbox), "-o", str(outdir),
                                  "--once", "-p", "mobile", "--force", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        # State paths are untrusted input: they must not turn a watched source
        # or an unrelated file into an encode target.
        self.assertEqual(clip.read_bytes(), clip_before)
        self.assertEqual(other.read_bytes(), other_before)
        self.assertEqual(precious.read_bytes(), precious_before)
        self.assertTrue((outdir / "clip.mp4").exists())
        self.assertTrue((outdir / "other.mp4").exists())

    def test_unwritable_output_folder_is_a_clean_error(self):
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            self.skipTest("root can write to a 0500 folder")
        outdir = self.tmp / "readonly-out"
        outdir.mkdir()
        os.chmod(outdir, 0o500)
        self.addCleanup(os.chmod, outdir, 0o700)
        result = self.run_kestrel("convert", str(self.sample),
                                  "-o", str(outdir / "out.mp4"))
        self.assertEqual(result.returncode, 2)
        self.assertIn("cannot write to", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_overlong_output_name_gets_a_name_hint(self):
        # The OS reports ENAMETOOLONG when a 255-byte file name limit is
        # exceeded. Blaming the folder's permissions sends the user to the
        # wrong place; point at the name itself.
        from kestrel.util import temp_output
        target = self.tmp / ("x" * 300 + ".mp4")
        with mock.patch("kestrel.util.tempfile.mkstemp",
                        side_effect=OSError(36, "File name too long")):
            with self.assertRaises(KestrelError) as caught:
                temp_output(target)
        self.assertIn("File name too long", caught.exception.message)
        self.assertIn("255 bytes", caught.exception.hint)
        self.assertNotIn("permissions", caught.exception.hint)

    def test_state_paths_that_are_directories_fail_cleanly(self):
        inbox = self.tmp / "state-dir-in"
        inbox.mkdir()
        clip = inbox / "clip.mp4"
        shutil.copy(self.sample, clip)
        batch_out = self.tmp / "state-dir-batch"
        batch_out.mkdir()
        (batch_out / "kestrel-batch.json").mkdir()
        batch_run = self.run_kestrel("batch", str(clip), "-o", str(batch_out),
                                     "-p", "mobile")
        self.assertEqual(batch_run.returncode, 2)
        self.assertIn("cannot write", batch_run.stderr)
        self.assertIn("Is a directory", batch_run.stderr)
        self.assertNotIn("Traceback", batch_run.stderr)
        watch_out = self.tmp / "state-dir-watch"
        watch_out.mkdir()
        (watch_out / ".kestrel-watch.json").mkdir()
        watch_run = self.run_kestrel("watch", str(inbox), "-o", str(watch_out),
                                     "--once", "--quiet")
        self.assertEqual(watch_run.returncode, 2)
        self.assertIn("cannot write", watch_run.stderr)
        self.assertNotIn("Traceback", watch_run.stderr)

    def test_watch_auto_keeps_audio_outputs_audio(self):
        inbox = self.tmp / "watch-auto"
        inbox.mkdir()
        song = inbox / "song.m4a"
        self.assertEqual(self.run_kestrel("audio", str(self.sample), "-o", str(song),
                                          "--duration", "0.4", "--force").returncode, 0)
        outdir = self.tmp / "watch-auto-out"
        result = self.run_kestrel("watch", str(inbox), "-o", str(outdir),
                                  "--once", "-p", "auto")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((outdir / "song.ogg").exists())
        self.assertFalse((outdir / "song.mp4").exists())

    def test_watch_refuses_to_write_into_the_watched_folder(self):
        inbox = self.tmp / "watch-same-dir"
        inbox.mkdir()
        shutil.copy(self.sample, inbox / "clip.mp4")
        result = self.run_kestrel("watch", str(inbox), "-o", str(inbox),
                                  "--once", "-p", "mobile")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("same as the watched folder", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

        # An output folder above the watched folder would hide every source
        # from the scan, so it is refused instead of silently doing nothing.
        nested = self.tmp / "watch-ancestor" / "inbox"
        nested.mkdir(parents=True)
        shutil.copy(self.sample, nested / "clip.mp4")
        result = self.run_kestrel("watch", str(nested), "-o",
                                  str(nested.parent), "--once", "-p", "mobile")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("output folder contains the watched folder", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_watch_target_size(self):
        inbox = self.tmp / "watch-sized"
        inbox.mkdir()
        shutil.copy(self.sample, inbox / "clip.mp4")
        outdir = self.tmp / "watch-sized-out"
        result = self.run_kestrel("watch", str(inbox), "-o", str(outdir),
                                  "--once", "-p", "mobile", "--target-size", "120K")
        self.assertEqual(result.returncode, 0, result.stderr)
        output = outdir / "clip.mp4"
        self.assertTrue(output.exists())
        self.assertLessEqual(output.stat().st_size, 130 * 1024)

    def test_batch_and_watch_reject_invalid_target_sizes_before_scanning(self):
        empty = self.tmp / "empty-target-size"
        empty.mkdir()
        for size, needle in (("nope", "cannot understand size"),
                             ("0", "greater than zero")):
            outdir = self.tmp / f"watch-target-{size}"
            result = self.run_kestrel("watch", str(empty), "-o", str(outdir),
                                      "--once", "--target-size", size, "--quiet")
            self.assertEqual(result.returncode, 2, size)
            self.assertIn(needle, result.stderr, size)
            self.assertFalse(outdir.exists(), size)
            batch_out = self.tmp / f"batch-target-{size}"
            result = self.run_kestrel("batch", str(self.sample), "-o",
                                      str(batch_out), "--target-size", size, "--quiet")
            self.assertEqual(result.returncode, 2, size)
            self.assertIn(needle, result.stderr, size)
            self.assertFalse(batch_out.exists(), size)
            self.assertNotIn("Traceback", result.stderr, size)

    def test_convert_rejects_an_invalid_target_size_with_a_hint(self):
        for size, needle in (("nope", "cannot understand size"),
                             ("999999999999999999999999", "too large")):
            result = self.run_kestrel("convert", str(self.sample), "-o",
                                      str(self.tmp / "bad-target-size.mp4"),
                                      "--target-size", size, "--dry-run")
            self.assertEqual(result.returncode, 2, size)
            self.assertIn(needle, result.stderr, size)
            self.assertIn("use a size such as 25M or 700MB", result.stderr, size)
            self.assertNotIn("Traceback", result.stderr, size)
            self.assertFalse((self.tmp / "bad-target-size.mp4").exists(), size)

    def test_watch_reprocesses_changes_settings_force_and_missing_outputs(self):
        inbox = self.tmp / "watch-reprocess"
        inbox.mkdir()
        clip = inbox / "clip.mp4"
        shutil.copy(self.sample, clip)
        outdir = self.tmp / "watch-reprocess-out"
        output = outdir / "clip.mp4"
        state_path = outdir / ".kestrel-watch.json"

        first = self.run_kestrel("watch", str(inbox), "-o", str(outdir),
                                 "--once", "-p", "mobile")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertTrue(output.exists())
        entry = json.loads(state_path.read_text())["processed"][str(clip.resolve())]
        self.assertEqual(entry["status"], "done")
        self.assertEqual(entry["settings"]["preset"], "mobile")

        # An edited source is re-encoded even though the output already exists.
        os.utime(output, ns=(1_000_000_000, 1_000_000_000))
        stat = clip.stat()
        os.utime(clip, ns=(stat.st_atime_ns, stat.st_mtime_ns + 2_000_000_000))
        second = self.run_kestrel("watch", str(inbox), "-o", str(outdir),
                                  "--once", "-p", "mobile")
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertGreater(output.stat().st_mtime_ns, 1_000_000_000)

        # Changed settings re-encode existing, untouched sources.
        os.utime(output, ns=(1_000_000_000, 1_000_000_000))
        third = self.run_kestrel("watch", str(inbox), "-o", str(outdir),
                                 "--once", "-p", "web")
        self.assertEqual(third.returncode, 0, third.stderr)
        self.assertGreater(output.stat().st_mtime_ns, 1_000_000_000)
        entry = json.loads(state_path.read_text())["processed"][str(clip.resolve())]
        self.assertEqual(entry["settings"]["preset"], "web")

        # --force redoes the same settings once.
        os.utime(output, ns=(1_000_000_000, 1_000_000_000))
        fourth = self.run_kestrel("watch", str(inbox), "-o", str(outdir),
                                  "--once", "-p", "web", "--force")
        self.assertEqual(fourth.returncode, 0, fourth.stderr)
        self.assertGreater(output.stat().st_mtime_ns, 1_000_000_000)

        # A deleted output is rebuilt on the next scan.
        output.unlink()
        fifth = self.run_kestrel("watch", str(inbox), "-o", str(outdir),
                                 "--once", "-p", "web")
        self.assertEqual(fifth.returncode, 0, fifth.stderr)
        self.assertTrue(output.exists())

        # A done output replaced by a pipe must not be accepted as finished.
        if hasattr(os, "mkfifo"):
            output.unlink()
            os.mkfifo(output)
            try:
                sixth = self.run_kestrel("watch", str(inbox), "-o", str(outdir),
                                         "--once", "-p", "web")
                self.assertEqual(sixth.returncode, 1, sixth.stderr)
                self.assertIn("not a regular file", sixth.stdout)
                self.assertNotIn("Traceback", sixth.stderr)
            finally:
                output.unlink(missing_ok=True)
            seventh = self.run_kestrel("watch", str(inbox), "-o", str(outdir),
                                       "--once", "-p", "web")
            self.assertEqual(seventh.returncode, 0, seventh.stderr)
            self.assertTrue(output.is_file())

    def test_watch_preset_change_can_change_the_container(self):
        inbox = self.tmp / "watch-container-change"
        inbox.mkdir()
        clip = inbox / "clip.mp4"
        shutil.copy(self.sample, clip)
        outdir = self.tmp / "watch-container-change-out"
        state_path = outdir / ".kestrel-watch.json"

        first = self.run_kestrel("watch", str(inbox), "-o", str(outdir),
                                 "--once", "-p", "audio", "--quiet")
        self.assertEqual(first.returncode, 0, first.stderr)
        old_audio = outdir / "clip.ogg"
        self.assertTrue(old_audio.is_file())

        # The audio preset wrote .ogg; switching to a video preset must not
        # keep that path and fail with "libx264 cannot be stored in a .ogg
        # file". The new result goes to .mp4 and the old file is kept.
        second = self.run_kestrel("watch", str(inbox), "-o", str(outdir),
                                  "--once", "-p", "mobile", "--quiet")
        self.assertEqual(second.returncode, 0, second.stderr)
        video = outdir / "clip.mp4"
        self.assertTrue(video.is_file())
        self.assertTrue(old_audio.is_file())
        entry = json.loads(state_path.read_text())["processed"][str(clip.resolve())]
        self.assertEqual(entry["output"], str(video.resolve()))
        self.assertIn("kept the previous output clip.ogg",
                      " ".join(entry.get("warnings", [])))
        info = self.probe(video)
        self.assertTrue(info["video"])
        self.assertTrue(info["audio"])

        # Switching back replaces the old audio output by name but keeps the
        # video file, and produces a real audio-only Ogg.
        third = self.run_kestrel("watch", str(inbox), "-o", str(outdir),
                                 "--once", "-p", "audio", "--quiet")
        self.assertEqual(third.returncode, 0, third.stderr)
        self.assertTrue(old_audio.is_file())
        self.assertTrue(video.is_file())
        entry = json.loads(state_path.read_text())["processed"][str(clip.resolve())]
        self.assertEqual(entry["output"], str(old_audio.resolve()))
        self.assertIn("kept the previous output clip.mp4",
                      " ".join(entry.get("warnings", [])))
        tail = self.probe(old_audio)
        self.assertFalse(tail["video"])
        self.assertTrue(tail["audio"])

    def test_watch_continuous_backs_off_after_a_failure(self):
        inbox = self.tmp / "watch-backoff"
        inbox.mkdir()
        bad = inbox / "bad.mp4"
        bad.write_text("not a media file\n")
        outdir = self.tmp / "watch-backoff-out"
        merged = dict(os.environ)
        merged["KESTREL_ENGINE"] = str(self.engine.path)
        merged["KESTREL_PROBE"] = str(self.engine.probe_path)
        merged["NO_COLOR"] = "1"
        lines: list[str] = []

        def read_output() -> None:
            assert proc.stdout is not None
            for line in proc.stdout:
                lines.append(line)

        proc = subprocess.Popen(
            [sys.executable, str(ROOT / "bin" / "kestrel"), "watch",
             str(inbox), "-o", str(outdir), "--interval", "0.25",
             "--settle", "0"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            bufsize=1, env=merged)
        reader = threading.Thread(target=read_output, daemon=True)
        reader.start()
        try:
            deadline = time.time() + 20
            while time.time() < deadline:
                if any("retrying in" in line for line in lines):
                    break
                time.sleep(0.05)
            self.assertTrue(any("✗" in line for line in lines), "".join(lines))
            self.assertTrue(any("retrying in 5 seconds" in line
                                for line in lines), "".join(lines))
            # Two more polls would retry the same broken file without the
            # backoff; with it, only the first failure is reported yet.
            time.sleep(1.0)
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            reader.join(timeout=5)
            if proc.stdout is not None:
                proc.stdout.close()
        text = "".join(lines)
        self.assertEqual(text.count("✗"), 1, text)
        state = json.loads((outdir / ".kestrel-watch.json").read_text())
        entry = state["processed"][str(bad.resolve())]
        self.assertEqual(entry["status"], "error")
        self.assertEqual(entry["attempts"], 1)
        self.assertGreater(entry["retry_at"], time.time())

    def test_watch_json_stays_parseable_when_stopped(self):
        inbox = self.tmp / "watch-json-stop"
        inbox.mkdir()
        (inbox / "bad.mp4").write_text("not a media file\n")
        outdir = self.tmp / "watch-json-stop-out"
        merged = dict(os.environ)
        merged["KESTREL_ENGINE"] = str(self.engine.path)
        merged["KESTREL_PROBE"] = str(self.engine.probe_path)
        merged["NO_COLOR"] = "1"
        lines: list[str] = []

        def read_output() -> None:
            assert proc.stdout is not None
            for line in proc.stdout:
                lines.append(line)

        proc = subprocess.Popen(
            [sys.executable, str(ROOT / "bin" / "kestrel"), "watch",
             str(inbox), "-o", str(outdir), "--interval", "0.25",
             "--settle", "0", "--json"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            bufsize=1, env=merged)
        reader = threading.Thread(target=read_output, daemon=True)
        reader.start()
        try:
            deadline = time.time() + 20
            while time.time() < deadline:
                if any('"event": "failed"' in line for line in lines):
                    break
                time.sleep(0.05)
            self.assertTrue(any('"event": "failed"' in line for line in lines),
                            "".join(lines))
            time.sleep(0.2)
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            reader.join(timeout=5)
            if proc.stdout is not None:
                proc.stdout.close()
        text = "".join(lines)
        events = [json.loads(line) for line in text.splitlines() if line.strip()]
        self.assertEqual([event["event"] for event in events],
                         ["failed", "stopped"], text)
        self.assertEqual(events[0]["retry_in"], 5.0)

    def test_watch_detects_a_replaced_source_with_a_preserved_mtime(self):
        inbox = self.tmp / "watch-preserved-mtime"
        inbox.mkdir()
        clip = inbox / "clip.mp4"
        shutil.copy(self.sample, clip)
        outdir = self.tmp / "watch-preserved-mtime-out"
        output = outdir / "clip.mp4"
        first = self.run_kestrel("watch", str(inbox), "-o", str(outdir),
                                 "--once", "--quiet")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertTrue(output.exists())
        original = clip.stat()
        entry = json.loads((outdir / ".kestrel-watch.json").read_text())[
            "processed"][str(clip.resolve())]
        self.assertEqual(entry["mtime_ns"], original.st_mtime_ns)
        self.assertEqual(entry["source_size"], original.st_size)

        # Replace the media with a different valid clip but put the old
        # timestamp back, as a sync tool that preserves mtimes would. The
        # float mtime alone cannot see this; the recorded size can.
        replacement = self.tmp / "watch-replacement.mp4"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=24:duration=0.6",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            str(replacement),
        ], capture_output=True, text=True)
        self.assertEqual(made.returncode, 0, made.stderr)
        shutil.copyfile(replacement, clip)
        os.utime(clip, ns=(original.st_atime_ns, original.st_mtime_ns))
        self.assertEqual(clip.stat().st_mtime_ns, original.st_mtime_ns)
        self.assertNotEqual(clip.stat().st_size, original.st_size)
        os.utime(output, ns=(1_000_000_000, 1_000_000_000))

        second = self.run_kestrel("watch", str(inbox), "-o", str(outdir),
                                  "--once", "--quiet")
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertGreater(output.stat().st_mtime_ns, 1_000_000_000)
        refreshed = json.loads((outdir / ".kestrel-watch.json").read_text())[
            "processed"][str(clip.resolve())]
        self.assertEqual(refreshed["source_size"], clip.stat().st_size)

    def test_watch_disambiguates_same_stem_inputs(self):
        inbox = self.tmp / "watch-same-stem"
        inbox.mkdir()
        shutil.copy(self.sample, inbox / "clip.mov")
        shutil.copy(self.sample, inbox / "clip.mkv")
        outdir = self.tmp / "watch-same-stem-out"
        result = self.run_kestrel("watch", str(inbox), "-o", str(outdir),
                                  "--once", "-p", "mobile")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((outdir / "clip-mov.mp4").exists())
        self.assertTrue((outdir / "clip-mkv.mp4").exists())

    def test_watch_recursive_keeps_layout(self):
        inbox = self.tmp / "watch-tree"
        for folder in ("a", "b"):
            (inbox / folder).mkdir(parents=True)
            shutil.copy(self.sample, inbox / folder / "clip.mp4")
        outdir = self.tmp / "watch-tree-out"
        result = self.run_kestrel("watch", str(inbox), "-o", str(outdir),
                                  "--once", "--recursive", "-p", "mobile")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((outdir / "a" / "clip.mp4").exists())
        self.assertTrue((outdir / "b" / "clip.mp4").exists())

    def test_watch_handles_symlinked_media_outside_the_tree(self):
        inbox = self.tmp / "watch-symlink"
        inbox.mkdir()
        (inbox / "link.mp4").symlink_to(self.sample)
        outdir = self.tmp / "watch-symlink-out"
        preview = self.run_kestrel("watch", str(inbox), "-o", str(outdir),
                                   "--once", "--dry-run", "-p", "mobile", "--json")
        self.assertEqual(preview.returncode, 0, preview.stderr)
        planned = json.loads(preview.stdout.splitlines()[0])
        self.assertEqual(planned["output"], str((outdir / "link.mp4").resolve()))
        real = self.run_kestrel("watch", str(inbox), "-o", str(outdir),
                                "--once", "-p", "mobile", "--quiet")
        self.assertEqual(real.returncode, 0, real.stderr)
        self.assertTrue((outdir / "link.mp4").exists())

    def test_symlink_loop_paths_are_clean_errors(self):
        loop = self.tmp / "loop.mp4"
        loop.symlink_to(loop)
        for args in (
            ("batch", str(loop), "-o", str(self.tmp / "loop-out"), "--dry-run"),
            ("probe", str(loop)),
        ):
            result = self.run_kestrel(*args)
            self.assertEqual(result.returncode, 2, (args, result.stderr))
            self.assertIn("no such file", result.stderr, args)
            self.assertNotIn("Traceback", result.stderr, args)
            self.assertNotIn("Symlink loop", result.stderr, args)

        # A looping output name is not a usable file. Previewing it must not
        # crash before the plan is printed, on any supported Python version.
        outloop = self.tmp / "outloop.mp4"
        outloop.symlink_to(outloop)
        preview = self.run_kestrel("convert", str(self.sample), "-o", str(outloop),
                                   "--dry-run")
        self.assertEqual(preview.returncode, 0, preview.stderr)
        self.assertNotIn("Traceback", preview.stderr)
        self.assertTrue(outloop.is_symlink())

        # A folder-shaped loop is refused like any other path that cannot be
        # a folder, without a traceback.
        folderloop = self.tmp / "folderloop"
        folderloop.symlink_to(folderloop)
        inbox = self.tmp / "loop-inbox"
        inbox.mkdir()
        shutil.copy(self.sample, inbox / "clip.mp4")
        result = self.run_kestrel("watch", str(inbox), "-o", str(folderloop),
                                  "--once", "--dry-run")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("not a folder", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_compare_and_bench(self):
        encoded = self.tmp / "encoded.mp4"
        self.assertEqual(self.run_kestrel("convert", str(self.sample), "-o", str(encoded),
                                           "--preset", "web", "--quality", "small").returncode, 0)
        result = self.run_kestrel("compare", str(self.sample), str(encoded),
                                  "--metric", "ssim", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["metric"], "ssim")
        self.assertGreater(payload["score"], 0.0)
        identical = self.run_kestrel("compare", str(self.sample), str(self.sample),
                                     "--metric", "psnr", "--json")
        self.assertEqual(identical.returncode, 0, identical.stderr)
        self.assertEqual(json.loads(identical.stdout)["score"], "inf")
        psnr = self.run_kestrel("compare", str(self.sample), str(encoded),
                                "--metric", "psnr", "--json")
        self.assertEqual(psnr.returncode, 0, psnr.stderr)
        self.assertGreater(json.loads(psnr.stdout)["score"], 0.0)
        bench = self.run_kestrel("bench", str(self.sample), "--presets", "preview",
                                 "--seconds", "0.4", "--json")
        self.assertEqual(bench.returncode, 0, bench.stderr)
        rows = json.loads(bench.stdout)
        self.assertEqual(rows[0]["preset"], "preview")
        still_bench = self.run_kestrel("bench", str(self.sample), "--presets", "thumbnail",
                                       "--seconds", "0.4", "--json")
        self.assertEqual(still_bench.returncode, 0, still_bench.stderr)
        still_rows = json.loads(still_bench.stdout)
        self.assertEqual(still_rows[0]["preset"], "thumbnail")
        self.assertNotIn("error", still_rows[0])

    def test_parser_failures_use_kestrel_error_style(self):
        cases = (
            (("completion", "nope"),
             "unknown value 'nope' for shell",
             "choose from bash, zsh, fish"),
            (("bench", str(self.sample), "--quality", "nope"),
             "unknown value 'nope' for -q/--quality",
             "choose from high, balanced, small"),
            (("convert", str(self.sample), "--output"),
             "needs a value", "give a value"),
            (("convert", str(self.sample), "--frobnicate"),
             "unknown option or extra argument: --frobnicate",
             "kestrel --help"),
            (("convert",),
             "missing required argument: INPUT",
             "kestrel convert --help"),
            (("audio", str(self.sample), "--channels", "nan"),
             "--channels needs an int, not 'nan'",
             "check the value"),
        )
        for args, needle, hint in cases:
            result = self.run_kestrel(*args)
            self.assertEqual(result.returncode, 2, (args, result.stderr))
            self.assertIn(needle, result.stderr, args)
            self.assertIn(hint, result.stderr, args)
            self.assertIn("hint:", result.stderr, args)
            self.assertNotIn("usage:", result.stderr, args)
            self.assertNotIn("Traceback", result.stderr, args)

    def test_compare_refuses_mixed_hdr_and_notes_hdr_scores(self):
        mixed = self.run_kestrel("compare", str(self.hdr_sample),
                                 str(self.sample), "--metric", "ssim",
                                 "--json")
        self.assertEqual(mixed.returncode, 2, mixed.stderr)
        self.assertIn("one file is HDR and the other is SDR", mixed.stderr)
        self.assertIn("--tonemap", mixed.stderr)
        self.assertNotIn("Traceback", mixed.stderr)

        same = self.run_kestrel("compare", str(self.hdr_sample),
                                str(self.hdr_sample), "--metric", "ssim",
                                "--json")
        self.assertEqual(same.returncode, 0, same.stderr)
        payload = json.loads(same.stdout)
        self.assertEqual(payload["score"], 1.0)
        self.assertIn("not calibrated for HDR", payload.get("note", ""))

    def test_bench_reports_failure_hints(self):
        audio = self.tmp / "bench-audio-only.m4a"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(self.sample), "-vn", "-t", "0.5", "-c:a", "aac", str(audio),
        ], capture_output=True, text=True)
        self.assertEqual(made.returncode, 0, made.stderr)
        result = self.run_kestrel("bench", str(audio), "--presets", "web",
                                  "--seconds", "0.2", "--json")
        self.assertEqual(result.returncode, 1, result.stderr)
        row = json.loads(result.stdout)[0]
        self.assertIn("no video track", row["error"])
        self.assertIn("--preset audio", row["hint"])
        human = self.run_kestrel("bench", str(audio), "--presets", "web",
                                 "--seconds", "0.2")
        self.assertEqual(human.returncode, 1, human.stderr)
        self.assertIn("for audio files use `--preset audio`", human.stdout)

    def test_bench_tonemaps_hdr_sources(self):
        refused = self.run_kestrel("bench", str(self.hdr_sample),
                                   "--presets", "web", "--seconds", "0.2",
                                   "--json")
        self.assertEqual(refused.returncode, 1, refused.stderr)
        row = json.loads(refused.stdout)[0]
        self.assertIn("HDR", row["error"])
        self.assertIn("--tonemap", row["hint"])
        self.assertNotIn("Traceback", refused.stderr)

        toned = self.run_kestrel("bench", str(self.hdr_sample),
                                 "--presets", "web", "--seconds", "0.2",
                                 "--tonemap", "--json")
        self.assertEqual(toned.returncode, 0, toned.stderr)
        row = json.loads(toned.stdout)[0]
        self.assertNotIn("error", row)
        self.assertEqual(row["preset"], "web")
        self.assertTrue(row["codec"])

    def test_compare_scales_a_same_aspect_delivery_encode(self):
        small = self.tmp / "compare-small.mp4"
        made = self.run_kestrel("convert", str(self.sample), "-o", str(small),
                                "--resolution", "160x90", "--force")
        self.assertEqual(made.returncode, 0, made.stderr)
        result = self.run_kestrel("compare", str(self.sample), str(small),
                                  "--metric", "ssim", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertIn("scaled encoded 160x90 to 320x180", payload.get("note", ""))
        self.assertGreater(payload["score"], 0.0)

    def test_concat_tempfile_failure_is_a_clean_error(self):
        from kestrel.commands import ConcatOptions, concat
        from kestrel.util import Palette

        folder = self.tmp / "concat-tempfail"
        folder.mkdir()
        first, second = folder / "a.mp4", folder / "b.mp4"
        shutil.copy(self.sample, first)
        shutil.copy(self.sample, second)
        opts = ConcatOptions(inputs=[first, second],
                             output=self.tmp / "concat-tempfail.mp4",
                             dry_run=True, quiet=True)
        with mock.patch("kestrel.commands.tempfile.NamedTemporaryFile",
                        side_effect=OSError(28, "No space left on device")):
            with self.assertRaises(KestrelError) as caught:
                concat(self.engine, opts, Palette(enabled=False))
        self.assertIn("cannot create the concat list", caught.exception.message)
        self.assertIn("No space left on device", caught.exception.message)
        self.assertIn("TMPDIR", caught.exception.hint)

    def test_compare_tempfile_failure_is_a_clean_error(self):
        from kestrel.commands import CompareOptions, compare
        from kestrel.util import Palette

        folder = self.tmp / "vmaf-tempfail"
        folder.mkdir()
        first, second = folder / "a.mp4", folder / "b.mp4"
        shutil.copy(self.sample, first)
        shutil.copy(self.sample, second)
        opts = CompareOptions(reference=first, encoded=second, metric="vmaf",
                              quiet=True)
        with mock.patch("kestrel.commands.tempfile.mkstemp",
                        side_effect=OSError(28, "No space left on device")):
            with self.assertRaises(KestrelError) as caught:
                compare(self.engine, opts, Palette(enabled=False))
        self.assertIn("cannot create a temporary VMAF report",
                      caught.exception.message)
        self.assertIn("TMPDIR", caught.exception.hint)

    def test_compare_refuses_a_different_frame_shape(self):
        square = self.tmp / "compare-square.mp4"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(self.sample), "-vf", "crop=180:180", "-an",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30", str(square),
        ], capture_output=True, text=True)
        self.assertEqual(made.returncode, 0, made.stderr)
        result = self.run_kestrel("compare", str(self.sample), str(square),
                                  "--metric", "ssim")
        self.assertEqual(result.returncode, 2)
        self.assertIn("different shapes", result.stderr)
        self.assertIn("crop or pad", result.stderr)

    def test_compare_refuses_a_different_display_rotation(self):
        rotated = self.tmp / "compare-rotated.mp4"
        made = subprocess.run([
            str(self.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-display_rotation", "90", "-i", str(self.sample), "-c", "copy",
            str(rotated),
        ], capture_output=True, text=True)
        if made.returncode != 0:
            self.skipTest(f"this engine cannot set display rotation: {made.stderr}")
        result = self.run_kestrel("compare", str(rotated), str(self.sample),
                                  "--metric", "ssim")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("different display rotation", result.stderr)
        self.assertIn("rotate one", result.stderr)
        self.assertNotIn("Conversion failed", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_compare_refuses_a_different_frame_rate(self):
        faster = self.tmp / "compare-30fps.mp4"
        made = self.run_kestrel("convert", str(self.sample), "-o", str(faster),
                                "--fps", "30", "--force")
        self.assertEqual(made.returncode, 0, made.stderr)
        result = self.run_kestrel("compare", str(self.sample), str(faster),
                                  "--metric", "ssim")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("different frame rates", result.stderr)
        self.assertIn("same-rate encode", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_compare_refuses_a_video_against_a_still(self):
        cover = self.tmp / "compare-cover.jpg"
        made = self.run_kestrel("thumb", str(self.sample), "-o", str(cover),
                                "--force")
        self.assertEqual(made.returncode, 0, made.stderr)
        for reference, encoded in ((self.sample, cover), (cover, self.sample)):
            result = self.run_kestrel("compare", str(reference), str(encoded),
                                      "--metric", "ssim")
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn("not a video and a still", result.stderr)
            self.assertIn("timed clip", result.stderr)
            self.assertNotIn("Traceback", result.stderr)
        two_stills = self.run_kestrel("compare", str(cover), str(cover),
                                      "--metric", "ssim", "--json")
        self.assertEqual(two_stills.returncode, 0, two_stills.stderr)
        self.assertGreater(json.loads(two_stills.stdout)["score"], 0.99)

    def test_bench_resolves_auto_for_video_and_audio(self):
        video = self.run_kestrel("bench", str(self.sample), "--presets", "auto",
                                 "--seconds", "0.3", "--json")
        self.assertEqual(video.returncode, 0, video.stderr)
        row = json.loads(video.stdout)[0]
        self.assertEqual(row["requested"], "auto")
        self.assertEqual(row["preset"], "web")
        self.assertEqual(row["codec"], "h264")
        sound = self.tmp / "bench-auto.m4a"
        made = self.run_kestrel("audio", str(self.sample), "-o", str(sound),
                                "--duration", "0.3", "--force")
        self.assertEqual(made.returncode, 0, made.stderr)
        audio = self.run_kestrel("bench", str(sound), "--presets", "auto",
                                 "--seconds", "0.3", "--json")
        self.assertEqual(audio.returncode, 0, audio.stderr)
        row = json.loads(audio.stdout)[0]
        self.assertEqual(row["requested"], "auto")
        self.assertEqual(row["preset"], "audio")
        self.assertEqual(row["codec"], "opus")

    def test_compare_limits_to_the_shorter_duration(self):
        cut = self.tmp / "compare-cut.mp4"
        made = self.run_kestrel("trim", str(self.sample), "-o", str(cut),
                                "--duration", "0.4", "--force")
        self.assertEqual(made.returncode, 0, made.stderr)
        result = self.run_kestrel("compare", str(self.sample), str(cut),
                                  "--metric", "ssim", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertIn("durations differ", payload.get("note", ""))
        self.assertGreater(payload["score"], 0.5)

    def test_compare_reports_a_broken_vmaf_report(self):
        if not self.engine.has_filter("libvmaf"):
            self.skipTest("this engine has no libvmaf filter")
        for label, damage, expected in (
            ("missing", 'rm -f "$path"', "did not write a VMAF report"),
            ("malformed", "printf 'not json\\n' > \"$path\"",
             "unreadable VMAF report"),
        ):
            wrapper = self.tmp / f"vmaf-{label}-engine"
            wrapper.write_text(
                "#!/bin/sh\n"
                f"{shlex.quote(str(self.engine.path))} \"$@\"\n"
                "rc=$?\n"
                "for arg in \"$@\"; do\n"
                "    case \"$arg\" in\n"
                "        *log_path=*)\n"
                "            path=${arg#*log_path=}\n"
                "            path=${path%%:*}\n"
                f"            {damage}\n"
                "            ;;\n"
                "    esac\n"
                "done\n"
                "exit $rc\n")
            wrapper.chmod(0o755)
            result = self.run_kestrel("compare", str(self.sample), str(self.sample),
                                      "--metric", "vmaf",
                                      env={"KESTREL_ENGINE": str(wrapper)})
            self.assertEqual(result.returncode, 2, (label, result.stderr))
            self.assertIn(expected, result.stderr, label)
            self.assertIn("--metric ssim", result.stderr, label)
            self.assertNotIn("Traceback", result.stderr, label)

    def test_compare_vmaf_survives_special_characters_in_tmpdir(self):
        if not self.engine.has_filter("libvmaf"):
            self.skipTest("this engine has no libvmaf filter")
        # The report path is written into a filter option. A comma or bracket
        # used to split the filtergraph and a colon or apostrophe confused
        # the option parser, so the comparison failed with "unreadable VMAF
        # report" whenever TMPDIR contained punctuation.
        reference = self.tmp / "vmaf-ref.mp4"
        shutil.copy(self.sample, reference)
        for label in ("comma,dir", "colon:dir", "apos'dir", "brack[et]dir"):
            folder = self.tmp / "vmaf-tmp" / label
            folder.mkdir(parents=True)
            result = self.run_kestrel("compare", str(reference), str(reference),
                                      "--metric", "vmaf", "--json",
                                      env={"TMPDIR": str(folder)})
            self.assertEqual(result.returncode, 0, (label, result.stderr))
            self.assertGreater(json.loads(result.stdout)["score"], 90, label)

    def test_bitrate_targets_are_bounded_and_honoured_for_audio(self):
        for option, value, needle in (
            ("--audio-bitrate", "1", "outside the usable range"),
            ("--audio-bitrate", "999G", "outside the usable range"),
            ("--target-bitrate", "1", "outside the usable range"),
            ("--target-bitrate", "999G", "outside the usable range"),
        ):
            result = self.run_kestrel("convert", str(self.sample),
                                      "-o", str(self.tmp / "bitrate.mp4"),
                                      option, value, "--dry-run")
            self.assertEqual(result.returncode, 2, f"{option} {value}")
            self.assertIn(needle, result.stderr, f"{option} {value}")
            self.assertNotIn("Traceback", result.stderr)
        audio = self.run_kestrel("convert", str(self.sample),
                                 "-o", str(self.tmp / "bitrate.ogg"),
                                 "--target-bitrate", "96k", "--dry-run")
        self.assertEqual(audio.returncode, 0, audio.stderr)
        self.assertIn("-b:a 96k", audio.stdout)
        lossless = self.run_kestrel("convert", str(self.sample),
                                    "-o", str(self.tmp / "bitrate.flac"),
                                    "--audio-bitrate", "128k", "--dry-run")
        self.assertEqual(lossless.returncode, 2)
        self.assertIn("lossless", lossless.stderr)
        archive = self.run_kestrel("convert", str(self.sample), "-p", "archive",
                                   "-o", str(self.tmp / "bitrate-archive.mkv"),
                                   "--audio-bitrate", "128k", "--dry-run")
        self.assertEqual(archive.returncode, 2)
        self.assertIn("lossless", archive.stderr)
        for extension in ("gif", "jpg"):
            ignored = self.run_kestrel("convert", str(self.sample),
                                       "-o", str(self.tmp / f"bitrate.{extension}"),
                                       "--target-bitrate", "1M", "--dry-run")
            self.assertEqual(ignored.returncode, 2, extension)
            self.assertIn("does not apply", ignored.stderr, extension)

    def test_empty_target_values_are_refused_not_ignored(self):
        cases = [
            ("convert", str(self.tmp / "empty-target.mp4"),
             "--target-size", "", "needs a size"),
            ("convert", str(self.tmp / "empty-target.mp4"),
             "--target-bitrate", "", "needs a bitrate"),
            ("convert", str(self.tmp / "empty-target.mp4"),
             "--audio-bitrate", "", "needs a bitrate"),
            ("batch", str(self.tmp / "empty-batch"),
             "--target-size", "", "needs a size"),
            ("batch", str(self.tmp / "empty-batch"),
             "--target-bitrate", "", "needs a bitrate"),
        ]
        for command, output, option, value, needle in cases:
            result = self.run_kestrel(command, str(self.sample), "-o", output,
                                      option, value, "--dry-run")
            self.assertEqual(result.returncode, 2, (command, option))
            self.assertIn(needle, result.stderr, (command, option))
            self.assertNotIn("Traceback", result.stderr, (command, option))

    def test_empty_paths_and_studio_hosts_are_refused(self):
        cases = [
            ("convert", str(self.sample), "-o", ""),
            ("convert", str(self.sample), "--outdir", ""),
            ("convert", str(self.sample), "-o", str(self.tmp / "x.mp4"),
             "--log", ""),
            ("convert", str(self.sample), "-o", str(self.tmp / "x.mp4"),
             "--subtitle-file", ""),
            ("trim", str(self.sample), "-o", ""),
            ("gif", str(self.sample), "-o", ""),
            ("thumb", str(self.sample), "-o", ""),
            ("audio", str(self.sample), "-o", ""),
            ("concat", str(self.sample), "-o", ""),
            ("batch", str(self.sample), "-o", ""),
            ("watch", str(self.tmp), "-o", ""),
            ("studio", "--dir", "", "--no-open"),
            ("studio", "--host", "", "--no-open"),
            ("studio", "--host", " ", "--no-open"),
            ("--engine", "", "version"),
            ("--probe", "", "version"),
            ("convert", "", "--dry-run"),
            ("watch", "", "--once", "--dry-run"),
            ("recipe", "", "--dry-run"),
            ("compare", "", str(self.sample)),
            ("bench", "", "--seconds", "0.1"),
            ("thumb", str(self.sample), "-o", str(self.tmp / "grid.jpg"),
             "--grid", ""),
            ("config", "get", ""),
            ("config", "set", "", "web"),
            ("presets", ""),
        ]
        for case in cases:
            result = self.run_kestrel(*case)
            self.assertEqual(result.returncode, 2, case)
            needle = "host must be" if "--host" in case else "must not be empty"
            self.assertIn(needle, result.stderr, case)
            self.assertNotIn("Traceback", result.stderr, case)
        result = self.run_kestrel("thumb", str(self.sample), "-o",
                                  str(self.tmp / "grid-bare.jpg"), "--grid",
                                  "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_studio_host_rejects_unbindable_addresses(self):
        cases = [
            ("http://x", "not a URL"),
            ("127.0.0.1:8765", "pass the port"),
            ("[::1]", "without brackets"),
            ("local host", "cannot contain whitespace"),
        ]
        for host, needle in cases:
            result = self.run_kestrel("studio", "--host", host, "--no-open",
                                      "--dir", str(self.tmp / "studio-host"))
            self.assertEqual(result.returncode, 2, (host, result.stderr))
            self.assertIn(needle, result.stderr, host)
            self.assertNotIn("Traceback", result.stderr, host)
        config_path = self.tmp / "host-config.toml"
        result = self.run_kestrel("config", "set", "studio_host", "http://x",
                                  env={"KESTREL_CONFIG": str(config_path)})
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("not a URL", result.stderr)
        self.assertFalse(config_path.exists())

    def test_empty_time_and_resolution_values_are_refused(self):
        output = str(self.tmp / "empty-value.mp4")
        cases = [
            ("convert", str(self.sample), "-o", output, "--start", ""),
            ("convert", str(self.sample), "-o", output, "--end", ""),
            ("convert", str(self.sample), "-o", output, "--duration", ""),
            ("convert", str(self.sample), "-o", output, "--at", ""),
            ("convert", str(self.sample), "-o", output, "--resolution", ""),
            ("trim", str(self.sample), "-o", output, "--start", ""),
            ("gif", str(self.sample), "-o", str(self.tmp / "empty.gif"),
             "--duration", ""),
            ("audio", str(self.sample), "-o", str(self.tmp / "empty.m4a"),
             "--end", ""),
            ("audio", str(self.sample), "-o", str(self.tmp / "empty.m4a"),
             "--codec", ""),
            ("audio", str(self.sample), "-o", str(self.tmp / "empty.m4a"),
             "--codec", "  "),
            ("thumb", str(self.sample), "-o", str(self.tmp / "empty.jpg"),
             "--at", ""),
            ("thumb", str(self.sample), "-o", str(self.tmp / "empty.jpg"),
             "--every", ""),
            ("bench", str(self.sample), "--seconds", "0.1", "--resolution", ""),
        ]
        for case in cases:
            result = self.run_kestrel(*case)
            self.assertEqual(result.returncode, 2, case)
            self.assertIn("must not be empty", result.stderr, case)
            self.assertNotIn("Traceback", result.stderr, case)

    def test_recipe_refuses_blank_time_and_resolution_fields(self):
        for field, needle in (("start", "needs a time value"),
                              ("resolution", "needs a value")):
            recipe = self.tmp / f"blank-{field}.json"
            recipe.write_text(json.dumps({
                "input": str(self.sample),
                "steps": [{"op": "convert", field: "",
                           "output": str(self.tmp / f"blank-{field}.mp4")}],
            }))
            result = self.run_kestrel("recipe", str(recipe), "--dry-run")
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn(needle, result.stderr)
            self.assertNotIn("Traceback", result.stderr)

    def test_recipe_work_variable_is_reserved(self):
        keep = self.tmp / "keep-work"
        keep.mkdir()
        marker = keep / "important.txt"
        marker.write_text("keep me")
        recipe = self.tmp / "override-work.json"
        recipe.write_text(json.dumps({
            "input": str(self.sample), "vars": {"work": str(keep)},
            "steps": [{"op": "convert", "preset": "web",
                       "output": "$work/out.mp4"}]}))
        result = self.run_kestrel("recipe", str(recipe), "--dry-run")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("reserved", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertTrue(marker.exists())
        recipe.write_text(json.dumps({
            "input": str(self.sample),
            "steps": [{"op": "convert", "preset": "web",
                       "output": "$work/out.mp4"}]}))
        result = self.run_kestrel("recipe", str(recipe), "--dry-run",
                                  "--var", f"work={keep}")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("reserved", result.stderr)
        self.assertTrue(marker.exists())
        recipe.write_text(json.dumps({
            "input": str(self.sample), "work": str(keep),
            "steps": [{"op": "convert", "preset": "web",
                       "output": "$work/out.mp4"}]}))
        result = self.run_kestrel("recipe", str(recipe), "--dry-run")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("reserved", result.stderr)
        self.assertIn("top-level work", result.stderr)
        self.assertTrue(marker.exists())

    def test_recipe_level_output_and_relative_subtitles(self):
        folder = self.tmp / "recipe-defaults"
        folder.mkdir()
        captions = folder / "captions.srt"
        captions.write_text("1\n00:00:00,000 --> 00:00:01,500\nhello\n")
        final = folder / "out" / "final.mp4"
        recipe = folder / "recipe.json"
        recipe.write_text(json.dumps({
            "input": str(self.sample),
            "output": "out/final.mp4",
            "steps": [{"op": "convert", "preset": "web", "quality": "small",
                       "burn_subtitles": True, "subtitle_file": "captions.srt"}],
        }))
        dry = self.run_kestrel("recipe", str(recipe), "--dry-run", "--json")
        self.assertEqual(dry.returncode, 0, dry.stderr)
        planned = json.loads(dry.stdout)["steps"][0]
        self.assertEqual(planned["output"], str(final))
        commands = " ".join(item for command in planned["commands"] for item in command)
        self.assertIn(str(captions), commands)
        self.assertFalse(final.exists())
        result = self.run_kestrel("recipe", str(recipe), "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(final.exists())

        # An output on the final step is more specific than the recipe default.
        step_wise = folder / "out" / "step.mp4"
        recipe.write_text(json.dumps({
            "input": str(self.sample),
            "output": "out/default.mp4",
            "steps": [{"op": "convert", "preset": "web", "quality": "small",
                       "output": "out/step.mp4"}],
        }))
        dry = self.run_kestrel("recipe", str(recipe), "--dry-run", "--json")
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertEqual(json.loads(dry.stdout)["steps"][0]["output"], str(step_wise))

    def test_recipe_vars_must_be_an_object_even_when_empty(self):
        recipe = self.tmp / "recipe-empty-vars.json"
        for value in ([], "", 0, False):
            recipe.write_text(json.dumps({
                "vars": value, "input": str(self.sample),
                "steps": [{"op": "convert", "preset": "web",
                           "output": str(self.tmp / "empty-vars.mp4")}],
            }))
            result = self.run_kestrel("recipe", str(recipe), "--dry-run")
            self.assertEqual(result.returncode, 2, (value, result.stderr))
            self.assertIn("recipe vars must be an object", result.stderr)
            self.assertNotIn("Traceback", result.stderr)

    def test_recipe_name_and_vars_are_scalar(self):
        recipe = self.tmp / "recipe-scalar-fields.json"
        valid = {
            "name": "episode-delivery",
            "input": str(self.sample),
            "vars": {"episode": 7, "draft": False},
            "steps": [{"op": "convert", "preset": "web",
                       "output": "$work/ep$episode.mp4"}],
        }
        recipe.write_text(json.dumps(valid))
        result = self.run_kestrel("recipe", str(recipe), "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ep7.mp4", result.stdout)

        cases = [
            ("name-object", {"name": {"label": "x"}},
             "`name` must be a non-empty string"),
            ("name-number", {"name": 7}, "`name` must be a non-empty string"),
            ("name-blank", {"name": "  "}, "`name` must be a non-empty string"),
            ("vars-object", {"vars": {"slug": {"a": 1}}},
             "must be text, a number or true/false"),
            ("vars-list", {"vars": {"slug": ["a"]}},
             "must be text, a number or true/false"),
            ("vars-null", {"vars": {"slug": None}},
             "must be text, a number or true/false"),
            ("vars-nan", {"vars": {"slug": float("nan")}},
             "must be a finite number"),
            ("vars-inf", {"vars": {"slug": float("inf")}},
             "must be a finite number"),
        ]
        for name, overrides, needle in cases:
            payload = dict(valid)
            payload.update(overrides)
            # A NaN or Infinity is emitted as the bare JSON token, exactly as
            # a hand-written file could contain it, and Python accepts both.
            recipe.write_text(json.dumps(payload))
            result = self.run_kestrel("recipe", str(recipe), "--dry-run")
            self.assertEqual(result.returncode, 2, (name, result.stderr))
            self.assertIn(needle, result.stderr, name)
            self.assertNotIn("Traceback", result.stderr, name)

    def test_recipe_refuses_duplicate_step_outputs(self):
        # Two steps writing one path would silently replace the first result.
        # Each step must own its output; intermediates belong in $work.
        recipe = self.tmp / "recipe-duplicate-output.json"
        recipe.write_text(json.dumps({
            "input": str(self.sample),
            "steps": [
                {"op": "convert", "preset": "web",
                 "output": "$work/same.mp4"},
                {"op": "convert", "preset": "mobile",
                 "output": "$work/same.mp4"},
            ],
        }))
        result = self.run_kestrel("recipe", str(recipe), "--dry-run")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("already written by an earlier step", result.stderr)
        self.assertIn("distinct output", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_recipe_huge_numbers_are_refused_cleanly(self):
        big = int("9" * 400)
        recipe = self.tmp / "recipe-huge-number.json"
        cases = (
            ({"op": "trim", "start": big}, "finite number"),
            ({"op": "convert", "preset": "web", "fps": big}, "too large"),
            ({"op": "gif", "fps": big}, "too large"),
        )
        for index, (step, needle) in enumerate(cases):
            step = dict(step)
            step["output"] = str(self.tmp / f"huge-{index}.mp4")
            recipe.write_text(json.dumps({"input": str(self.sample),
                                          "steps": [step]}))
            result = self.run_kestrel("recipe", str(recipe), "--dry-run")
            self.assertEqual(result.returncode, 2, (step, result.stderr))
            self.assertIn(needle, result.stderr, step)
            self.assertNotIn("Traceback", result.stderr, step)
            self.assertNotIn("OverflowError", result.stderr, step)

    def test_recipe_refuses_unknown_top_level_fields(self):
        recipe = self.tmp / "recipe-unknown-top.json"
        recipe.write_text(json.dumps({
            "input": str(self.sample), "outpt": str(self.tmp / "typo.mp4"),
            "steps": [{"op": "convert", "preset": "web"}],
        }))
        result = self.run_kestrel("recipe", str(recipe), "--dry-run")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("unknown recipe field 'outpt'", result.stderr)
        self.assertIn("allowed fields", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_recipe_never_overwrites_a_source(self):
        source = self.tmp / "recipe-source.mp4"
        other = self.tmp / "recipe-other.mp4"
        shutil.copy(self.sample, source)
        shutil.copy(self.sample, other)
        source_before = source.read_bytes()
        other_before = other.read_bytes()
        recipe = self.tmp / "overwrite-source.json"
        recipe.write_text(json.dumps({
            "input": str(source),
            "steps": [
                {"op": "trim", "output": "$work/step.mp4", "duration": "0.2",
                 "copy": False},
                {"op": "convert", "input": "$work/step.mp4", "preset": "web",
                 "output": str(source)},
            ]}))
        result = self.run_kestrel("recipe", str(recipe), "--dry-run", "--quiet")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("would overwrite a recipe source", result.stderr)
        self.assertIn("$work", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(source.read_bytes(), source_before)
        # An input listed by a later step is a source too, so an earlier step
        # cannot consume it before that step runs.
        recipe.write_text(json.dumps({
            "input": str(source),
            "steps": [
                {"op": "trim", "output": str(other), "duration": "0.2",
                 "copy": False},
                {"op": "convert", "input": str(other), "preset": "web",
                 "output": str(self.tmp / "recipe-final.mp4")},
            ]}))
        result = self.run_kestrel("recipe", str(recipe), "--dry-run", "--quiet")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("would overwrite a recipe source", result.stderr)
        self.assertEqual(other.read_bytes(), other_before)
        # An external subtitle is read by the step that burns it, so no step
        # may replace it with an output.
        captions = self.tmp / "recipe-captions.srt"
        captions.write_text("1\n00:00:00,000 --> 00:00:01,000\nhello\n")
        captions_before = captions.read_bytes()
        recipe.write_text(json.dumps({
            "input": str(source),
            "steps": [
                {"op": "convert", "preset": "web", "burn_subtitles": True,
                 "subtitle_file": "recipe-captions.srt",
                 "output": "$work/burned.mp4"},
                {"op": "engine", "args": ["-i", "{input}", "-c", "copy",
                                          "{output}"],
                 "output": "recipe-captions.srt"},
            ]}))
        result = self.run_kestrel("recipe", str(recipe), "--dry-run", "--quiet")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("would overwrite a recipe source", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(captions.read_bytes(), captions_before)

    def test_recipe_engine_step_cannot_replace_its_own_input(self):
        intermediate = self.tmp / "recipe-engine-mid.mp4"
        recipe = self.tmp / "engine-self-input.json"
        recipe.write_text(json.dumps({
            "input": str(self.sample),
            "steps": [
                {"op": "trim", "duration": "0.2", "copy": False,
                 "output": str(intermediate)},
                {"op": "engine", "input": str(intermediate),
                 "args": ["-i", "{input}", "-c", "copy", "{output}"],
                 "output": str(intermediate)},
            ]}))
        result = self.run_kestrel("recipe", str(recipe), "--quiet")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("input and output are the same file", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        # The first step's deliverable is untouched: the refused engine step
        # must not use its atomic writer to replace the file it is reading.
        self.assertTrue(intermediate.is_file())
        self.assertTrue(self.probe(intermediate).get("video"))

        # The recipe JSON is a source too; an escape-hatch output must not
        # replace the instructions that are currently running.
        recipe.write_text(json.dumps({
            "input": str(self.sample),
            "steps": [{"op": "engine", "args": ["-i", "{input}", "-an"],
                       "output": str(recipe)}],
        }))
        recipe_before = recipe.read_bytes()
        result = self.run_kestrel("recipe", str(recipe), "--dry-run", "--quiet")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("would overwrite a recipe source", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(recipe.read_bytes(), recipe_before)

    def test_recipe_refuses_a_folder_output(self):
        folder = self.tmp / "recipe-folder.mp4"
        folder.mkdir()
        recipe = self.tmp / "folder-output.json"
        recipe.write_text(json.dumps({
            "input": str(self.sample),
            "steps": [{"op": "convert", "preset": "web",
                       "output": str(folder)}]}))
        result = self.run_kestrel("recipe", str(recipe), "--dry-run", "--quiet")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("is a folder", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(list(folder.iterdir()), [])

    def test_recipe_refuses_nul_characters(self):
        cases = [
            {"input": str(self.sample),
             "steps": [{"op": "engine", "args": ["-i", "{input}", "arg\u0000x"],
                        "output": str(self.tmp / "nul.mp4")}]},
            {"input": str(self.sample),
             "vars": {"name": "out\u0000put"},
             "steps": [{"op": "convert", "preset": "web",
                        "output": str(self.tmp / "nul-var.mp4")}]},
            {"input": str(self.sample),
             "steps": [{"op": "convert", "preset": "web",
                        "metadata": ["title=a\u0000b"],
                        "output": str(self.tmp / "nul-meta.mp4")}]},
        ]
        for index, document in enumerate(cases):
            recipe = self.tmp / f"nul-{index}.json"
            recipe.write_text(json.dumps(document))
            result = self.run_kestrel("recipe", str(recipe), "--dry-run")
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn("contains a NUL character", result.stderr)
            self.assertNotIn("Traceback", result.stderr)

    def test_recipe_refuses_blank_path_fields(self):
        cases = [
            ({"input": "", "steps": [{"op": "convert", "input": str(self.sample),
                                      "output": str(self.tmp / "a.mp4")}]},
             "recipe `input` must not be empty"),
            ({"input": str(self.sample),
              "steps": [{"op": "convert", "output": ""}]},
             "`output` must not be empty"),
            ({"input": str(self.sample),
              "steps": [{"op": "convert", "input": "  ",
                         "output": str(self.tmp / "b.mp4")}]},
             "`input` must not be empty"),
        ]
        for index, (document, needle) in enumerate(cases):
            recipe = self.tmp / f"blank-path-{index}.json"
            recipe.write_text(json.dumps(document))
            result = self.run_kestrel("recipe", str(recipe), "--dry-run")
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn(needle, result.stderr)
            self.assertNotIn("Traceback", result.stderr)

    def test_recipe_refuses_blank_option_fields(self):
        cases = [
            ({"op": "convert", "hw": "", "output": str(self.tmp / "hw.mp4")},
             "`hw` must not be empty"),
            ({"op": "convert", "flip": "  ", "output": str(self.tmp / "flip.mp4")},
             "`flip` must not be empty"),
            ({"op": "convert", "subtitle_file": "",
              "output": str(self.tmp / "subs.mp4")},
             "`subtitle_file` must not be empty"),
            ({"op": "thumb", "grid": "", "output": str(self.tmp / "grid.jpg")},
             "`grid` must not be empty"),
        ]
        for index, (step, needle) in enumerate(cases):
            recipe = self.tmp / f"blank-option-{index}.json"
            recipe.write_text(json.dumps(
                {"input": str(self.sample), "steps": [step]}))
            result = self.run_kestrel("recipe", str(recipe), "--dry-run")
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn(needle, result.stderr)
            self.assertNotIn("Traceback", result.stderr)

        valid = self.tmp / "valid-options.json"
        valid.write_text(json.dumps({
            "input": str(self.sample),
            "steps": [
                {"op": "convert", "hw": "none", "flip": "h",
                 "output": str(self.tmp / "valid-flip.mp4")},
                {"op": "thumb", "grid": "2x2",
                 "output": str(self.tmp / "valid-grid.jpg")},
            ],
        }))
        result = self.run_kestrel("recipe", str(valid), "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_recipe_null_numeric_fields_use_defaults(self):
        cases = [
            ("gif", {"width": None, "fps": None, "colors": None,
                     "loop": None},
             ("scale=720", "fps=12"), ".gif"),
            ("thumb", {"width": None}, ("scale=480",), ".jpg"),
        ]
        for index, (op, fields, needles, suffix) in enumerate(cases):
            step = {"op": op, "output": str(self.tmp / f"null-default{index}{suffix}")}
            step.update(fields)
            recipe = self.tmp / f"null-default-{index}.json"
            recipe.write_text(json.dumps({
                "input": str(self.sample), "steps": [step]}))
            result = self.run_kestrel("recipe", str(recipe), "--dry-run")
            self.assertEqual(result.returncode, 0, (op, result.stderr))
            for needle in needles:
                self.assertIn(needle, result.stdout, (op, needle))
            self.assertNotIn("Traceback", result.stderr, op)

    def test_recipe_null_means_default_for_every_optional_field(self):
        # Null used to work for numbers and preset, but quality failed as
        # "unknown quality None" and booleans failed type validation.
        step = {
            "op": "convert",
            "output": str(self.tmp / "null-all.mp4"),
            "preset": None, "quality": None, "codec": None,
            "resolution": None, "audio_codec": None, "audio_bitrate": None,
            "start": None, "end": None, "duration": None, "fps": None,
            "target_size": None, "target_bitrate": None, "hw": None,
            "no_audio": None, "loudnorm": None, "loudnorm_target": None,
            "burn_subtitles": None, "subtitle_file": None, "tonemap": None,
            "rotate": None, "flip": None, "speed": None, "metadata": None,
            "strip_metadata": None, "faststart": None, "two_pass": None,
        }
        recipe = self.tmp / "null-all.json"
        recipe.write_text(json.dumps({"input": str(self.sample), "steps": [step]}))
        result = self.run_kestrel("recipe", str(recipe), "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("unknown quality", result.stderr)
        self.assertNotIn("-an", result.stdout)

        # A boolean whose default is true must stay true when written null.
        trim = self.tmp / "null-copy.json"
        trim.write_text(json.dumps({
            "input": str(self.sample),
            "steps": [{"op": "trim", "start": 0, "end": 0.5, "copy": None,
                       "output": str(self.tmp / "null-copy.mp4")}],
        }))
        copied = self.run_kestrel("recipe", str(trim), "--dry-run")
        self.assertEqual(copied.returncode, 0, copied.stderr)
        self.assertIn("-c copy", copied.stdout)

        # Re-encoding trim uses the same preset and quality defaults.
        reencoded = self.tmp / "null-trim-quality.json"
        reencoded.write_text(json.dumps({
            "input": str(self.sample),
            "steps": [{"op": "trim", "start": 0, "end": 0.5, "copy": False,
                       "preset": None, "quality": None,
                       "output": str(self.tmp / "null-trim-quality.mp4")}],
        }))
        result = self.run_kestrel("recipe", str(reencoded), "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("libx264", result.stdout)

        # An explicit empty string is still bad input, not a default.
        empty = self.tmp / "empty-quality.json"
        empty.write_text(json.dumps({
            "input": str(self.sample),
            "steps": [{"op": "convert", "quality": "",
                       "output": str(self.tmp / "empty-quality.mp4")}],
        }))
        refused = self.run_kestrel("recipe", str(empty), "--dry-run")
        self.assertEqual(refused.returncode, 2, refused.stderr)
        self.assertIn("`quality` must not be empty", refused.stderr)
        self.assertNotIn("Traceback", refused.stderr)

    def test_config_write_failure_gets_a_filesystem_hint(self):
        env = {"KESTREL_CONFIG": "/proc/kestrel-config.toml"}
        result = self.run_kestrel("config", "set", "preset", "web", env=env)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("cannot write /proc/kestrel-config.toml", result.stderr)
        self.assertIn("KESTREL_CONFIG", result.stderr)
        self.assertIn("folder permissions", result.stderr)
        self.assertNotIn("kestrel presets", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

        # A bad value still gets the setting's own hint.
        bad = self.run_kestrel("config", "set", "preset", "nope", env=env)
        self.assertEqual(bad.returncode, 2, bad.stderr)
        self.assertIn("kestrel presets", bad.stderr)
        self.assertNotIn("Traceback", bad.stderr)

    def test_recipe_tonemap_fields_reach_the_commands(self):
        # STEP_FIELDS validated these names but dropped the values before they
        # reached TrimOptions/GifOptions/ThumbOptions, so an HDR recipe could
        # not opt into the tone mapping its CLI command supports.
        hdr = self.hdr_sample
        trim = self.tmp / "recipe-tonemap-trim.json"
        trim.write_text(json.dumps({
            "input": str(hdr),
            "steps": [{"op": "trim", "start": "0", "duration": "0.3",
                       "copy": False, "preset": "web", "tonemap": True,
                       "output": str(self.tmp / "recipe-tonemap-trim.mkv")}],
        }))
        result = self.run_kestrel("recipe", str(trim), "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("zscale=tin=smpte2084:min=bt2020nc:pin=bt2020",
                      result.stdout)

        copied = self.tmp / "recipe-tonemap-copy.json"
        copied.write_text(json.dumps({
            "input": str(hdr),
            "steps": [{"op": "trim", "start": "0", "duration": "0.3",
                       "copy": True, "tonemap": True,
                       "output": str(self.tmp / "recipe-tonemap-copy.mkv")}],
        }))
        refused = self.run_kestrel("recipe", str(copied), "--dry-run")
        self.assertEqual(refused.returncode, 2, refused.stderr)
        self.assertIn("--tonemap needs --reencode", refused.stderr)

        for op, suffix in (("gif", ".gif"), ("thumb", ".jpg")):
            plain = self.tmp / f"recipe-{op}-hdr.json"
            plain.write_text(json.dumps({
                "input": str(hdr),
                "steps": [{"op": op,
                           "output": str(self.tmp / f"recipe-{op}-hdr{suffix}")}],
            }))
            missing = self.run_kestrel("recipe", str(plain), "--dry-run")
            self.assertEqual(missing.returncode, 2, (op, missing.stderr))
            self.assertIn("HDR", missing.stderr, op)
            self.assertIn("--tonemap", missing.stderr, op)
            self.assertNotIn("Traceback", missing.stderr, op)

            toned = self.tmp / f"recipe-{op}-toned.json"
            toned.write_text(json.dumps({
                "input": str(hdr),
                "steps": [{"op": op, "tonemap": True,
                           "output": str(self.tmp / f"recipe-{op}-toned{suffix}")}],
            }))
            allowed = self.run_kestrel("recipe", str(toned), "--dry-run")
            self.assertEqual(allowed.returncode, 0, (op, allowed.stderr))
            self.assertIn("zscale=tin=smpte2084", allowed.stdout, op)

    def test_recipe_refuses_fractional_whole_numbers(self):
        cases = [
            ("gif", "width", 719.9, ".gif"),
            ("gif", "colors", "255.5", ".gif"),
            ("thumb", "width", 480.5, ".jpg"),
            ("convert", "crf", 22.5, ".mp4"),
            ("audio", "sample_rate", 48000.5, ".m4a"),
            ("audio", "channels", 2.5, ".m4a"),
        ]
        for index, (op, field, value, suffix) in enumerate(cases):
            step = {"op": op, field: value,
                    "output": str(self.tmp / f"fraction-{index}{suffix}")}
            recipe = self.tmp / f"fraction-{index}.json"
            recipe.write_text(json.dumps({
                "input": str(self.sample), "steps": [step]}))
            result = self.run_kestrel("recipe", str(recipe), "--dry-run")
            self.assertEqual(result.returncode, 2, (op, field, result.stderr))
            self.assertIn("must be a whole number", result.stderr, (op, field))
            self.assertIn("not a fraction", result.stderr, (op, field))
            self.assertNotIn("Traceback", result.stderr, (op, field))
        # A whole value written with a decimal point is still whole.
        gif = self.tmp / "whole-decimal.json"
        gif.write_text(json.dumps({
            "input": str(self.sample),
            "steps": [{"op": "gif", "width": 719.0,
                       "output": str(self.tmp / "whole-decimal.gif")}]}))
        result = self.run_kestrel("recipe", str(gif), "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("scale=719", result.stdout)

    def test_recipe_refuses_zero_grid_instead_of_single_frame(self):
        recipe = self.tmp / "zero-grid.json"
        recipe.write_text(json.dumps({
            "input": str(self.sample),
            "steps": [{"op": "thumb", "grid": 0,
                       "output": str(self.tmp / "zero-grid.jpg")}],
        }))
        result = self.run_kestrel("recipe", str(recipe), "--dry-run")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("grid must be between 1 and 100", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_recipe_numeric_zero_times_are_not_treated_as_absent(self):
        at_zero = self.tmp / "at-zero.json"
        at_zero.write_text(json.dumps({
            "input": str(self.sample),
            "steps": [{"op": "thumb", "at": 0,
                       "output": str(self.tmp / "at-zero.jpg")}],
        }))
        result = self.run_kestrel("recipe", str(at_zero), "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("-ss 0.000", result.stdout)
        # A two-second clip puts the old "absent" fallback at 0.2s.
        self.assertNotIn("0.200", result.stdout)

        contradictions = [
            ({"op": "thumb", "at": 0, "grid": "3x3"},
             "--at does not apply to a contact sheet"),
            ({"op": "thumb", "every": 0},
             "--every must be greater than zero"),
            ({"op": "thumb", "smart": True, "every": 0},
             "--smart cannot be combined with --grid or --every"),
        ]
        for index, (step, needle) in enumerate(contradictions):
            step["output"] = str(self.tmp / f"zero-time-{index}.jpg")
            recipe = self.tmp / f"zero-time-{index}.json"
            recipe.write_text(json.dumps({
                "input": str(self.sample), "steps": [step]}))
            result = self.run_kestrel("recipe", str(recipe), "--dry-run")
            self.assertEqual(result.returncode, 2, (step, result.stderr))
            self.assertIn(needle, result.stderr, step)
            self.assertNotIn("Traceback", result.stderr, step)

    def test_recipe_engine_step_appends_output_once(self):
        from kestrel import recipe as recipe_mod
        from kestrel.util import Palette
        output = self.tmp / "engine-step.mp4"
        captured = {}

        def fake_atomic(engine, args, out, total_us, palette, force, mode="none"):
            captured["args"] = list(args)
            captured["output"] = out
            return object()

        for args in (["-i", "{input}", "-c:v", "libx264", "-an", "{output}"],
                     ["-i", "{input}", "-c:v", "libx264", "-an"]):
            captured.clear()
            recipe = self.tmp / "engine-step.json"
            recipe.write_text(json.dumps({
                "input": str(self.sample),
                "steps": [{"op": "engine", "args": args, "output": str(output)}],
            }))
            with mock.patch.object(recipe_mod.commands, "_atomic_run", fake_atomic):
                code = recipe_mod.run_recipe(self.engine, recipe, {}, Palette(enabled=False),
                                             quiet=True)
            self.assertEqual(code, 0)
            self.assertEqual(captured["output"], output)
            self.assertEqual(captured["args"].count(str(output)), 1)
            self.assertEqual(captured["args"][-1], str(output))

    def test_recipe_engine_rejects_a_misplaced_output_placeholder(self):
        from kestrel import recipe as recipe_mod
        from kestrel.util import Palette
        recipe = self.tmp / "engine-placement.json"
        recipe.write_text(json.dumps({
            "input": str(self.sample),
            "steps": [{"op": "engine", "args": ["-i", "{input}", "{output}", "-an"],
                       "output": str(self.tmp / "placement.mp4")}],
        }))
        with self.assertRaises(KestrelError) as caught:
            recipe_mod.run_recipe(self.engine, recipe, {}, Palette(enabled=False), quiet=True)
        self.assertIn("must be the final argument", caught.exception.message)

    def test_recipe_dry_run_previews_missing_intermediates(self):
        out = self.tmp / "dry-chain"
        recipe = self.tmp / "dry-chain.json"
        recipe.write_text(json.dumps({
            "input": str(self.sample),
            "steps": [
                {"op": "trim", "duration": "0.3", "output": str(out / "cut.mp4")},
                {"op": "convert", "preset": "web", "output": str(out / "web.mp4")},
                {"op": "thumb", "at": "0.1", "output": str(out / "poster.jpg")},
                {"op": "gif", "duration": "0.2", "output": str(out / "anim.gif")},
                {"op": "audio", "output": str(out / "sound.m4a")},
            ],
        }))
        result = self.run_kestrel("recipe", str(recipe), "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.count("kestrel-core"), 5, result.stdout)
        self.assertFalse(out.exists())

    def test_recipe_dry_run_still_refuses_a_missing_source(self):
        recipe = self.tmp / "dry-missing.json"
        recipe.write_text(json.dumps({
            "steps": [{"op": "convert", "input": str(self.tmp / "missing.mp4"),
                       "output": str(self.tmp / "missing-out.mp4")}],
        }))
        result = self.run_kestrel("recipe", str(recipe), "--dry-run")
        self.assertEqual(result.returncode, 2)
        self.assertIn("input does not exist", result.stderr)

    def test_recipe_steps(self):
        cut = self.tmp / "recipe-cut.mp4"
        jpg = self.tmp / "recipe-cover.jpg"
        recipe = self.tmp / "recipe.json"
        recipe.write_text(json.dumps({
            "name": "test",
            "input": str(self.sample),
            "steps": [
                {"op": "trim", "start": "0.1", "duration": "0.3", "output": str(cut)},
                {"op": "thumb", "input": str(cut), "at": "0.1", "output": str(jpg)},
            ],
        }))
        result = self.run_kestrel("recipe", str(recipe), "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(cut.exists())
        self.assertTrue(jpg.exists())

    def test_recipe_audio_step_uses_size_and_bitrate_targets(self):
        sized = self.tmp / "recipe-audio-sized.m4a"
        recipe = self.tmp / "recipe-audio-target.json"
        recipe.write_text(json.dumps({
            "input": str(self.sample),
            "steps": [{"op": "audio", "target_size": "30K", "duration": "0.5",
                       "output": str(sized)}],
        }))
        dry = self.run_kestrel("recipe", str(recipe), "--dry-run")
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertIn("-b:a", dry.stdout)
        self.assertFalse(sized.exists())
        result = self.run_kestrel("recipe", str(recipe), "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(sized.exists())
        self.assertLessEqual(sized.stat().st_size, 30 * 1024)

        fixed = self.tmp / "recipe-audio-fixed.m4a"
        recipe.write_text(json.dumps({
            "input": str(self.sample),
            "steps": [{"op": "audio", "target_bitrate": "96k", "duration": "0.3",
                       "output": str(fixed)}],
        }))
        dry = self.run_kestrel("recipe", str(recipe), "--dry-run")
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertIn("-b:a 96k", dry.stdout)

        conflict = self.tmp / "recipe-audio-conflict.m4a"
        recipe.write_text(json.dumps({
            "input": str(self.sample),
            "steps": [{"op": "audio", "target_size": "30K",
                       "target_bitrate": "96k", "output": str(conflict)}],
        }))
        result = self.run_kestrel("recipe", str(recipe), "--dry-run")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("mutually exclusive", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_recipe_variables_override_and_validate_names(self):
        recipe = self.tmp / "recipe-vars.json"
        recipe.write_text(json.dumps({
            "input": str(self.sample),
            "vars": {"slug": "default"},
            "steps": [{"op": "convert", "preset": "web",
                       "output": "$work/$slug.mp4"}],
        }))
        result = self.run_kestrel("recipe", str(recipe), "--var", "slug=ep07",
                                  "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ep07.mp4", result.stdout)
        self.assertNotIn("default.mp4", result.stdout)

        result = self.run_kestrel("recipe", str(recipe), "--var", "novalue",
                                  "--dry-run")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("use --var NAME=VALUE", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

        result = self.run_kestrel("recipe", str(recipe), "--var", "bad-name=x",
                                  "--dry-run")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("not a valid variable name", result.stderr)
        self.assertIn("--var name", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

        bad = self.tmp / "recipe-bad-var.json"
        bad.write_text(json.dumps({
            "input": str(self.sample),
            "vars": {"not-a-name": "x"},
            "steps": [{"op": "convert", "preset": "web",
                       "output": "$work/out.mp4"}],
        }))
        result = self.run_kestrel("recipe", str(bad), "--dry-run")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("recipe variable 'not-a-name'", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_recipe_handles_bom_and_rejects_non_utf8(self):
        bad = self.tmp / "recipe-binary.json"
        bad.write_bytes(b"\xff\xfe\x00\x00")
        result = self.run_kestrel("recipe", str(bad))
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("not UTF-8 text", result.stderr)
        self.assertIn("hint:", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

        good = self.tmp / "recipe-bom.json"
        document = {"steps": [{"op": "thumb", "input": str(self.sample),
                               "output": str(self.tmp / "recipe-bom.jpg"),
                               "at": "0.1"}]}
        good.write_bytes(b"\xef\xbb\xbf" + json.dumps(document).encode())
        result = self.run_kestrel("recipe", str(good), "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_recipe_refuses_extremely_deep_json(self):
        # JSON is untrusted input. Before the depth guard, the recursive NUL
        # and variable walks hit Python's recursion limit and printed a raw
        # RecursionError traceback instead of a Kestrel error.
        deep = self.tmp / "recipe-deep.json"
        deep.write_text('{"steps": ' + '[' * 2000 + ']' * 2000 + '}',
                        encoding="utf-8")
        result = self.run_kestrel("recipe", str(deep), "--dry-run")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("nested too deeply", result.stderr)
        self.assertIn("hint:", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertNotIn("RecursionError", result.stderr)

    def test_invalid_recipe_cleans_its_work_directory(self):
        from kestrel import recipe as recipe_mod
        work_root = self.tmp / "recipe-work"
        work_root.mkdir()
        created = []

        def fake_mkdtemp(*_args, **_kwargs):
            path = work_root / f"work-{len(created)}"
            path.mkdir()
            created.append(path)
            return str(path)

        broken = self.tmp / "recipe-broken.json"
        documents = [
            {"steps": "not a list"},
            {"input": 5, "steps": [{"op": "convert"}]},
        ]
        with mock.patch.object(recipe_mod.tempfile, "mkdtemp", fake_mkdtemp), \
                mock.patch.object(recipe_mod.tempfile, "gettempdir",
                                  lambda: str(work_root)):
            for document in documents:
                broken.write_text(json.dumps(document), encoding="utf-8")
                with self.assertRaises(KestrelError):
                    recipe_mod.run_recipe(None, broken, {}, util.Palette(enabled=False))
        self.assertEqual(len(created), 2)
        for path in created:
            self.assertFalse(path.exists())

    def test_social_output_is_exact_size(self):
        out = self.tmp / "vertical.mp4"
        result = self.run_kestrel("convert", str(self.sample), "-o", str(out),
                                  "--preset", "social", "--resolution", "180x320",
                                  "--duration", "0.4")
        self.assertEqual(result.returncode, 0, result.stderr)
        info = self.probe(out)
        self.assertEqual((info["video"]["width"], info["video"]["height"]), (180, 320))

    def test_config_roundtrip(self):
        path = self.tmp / "config.toml"
        env = mock.patch.dict(os.environ, {"KESTREL_CONFIG": str(path)})
        env.start()
        try:
            result = self.run_kestrel("config", "set", "preset", "mobile")
            self.assertEqual(result.returncode, 0, result.stderr)
            result = self.run_kestrel("config", "get", "preset")
            self.assertEqual(result.stdout.strip(), "mobile")
            result = self.run_kestrel("config", "set", " quality ", " small ")
            self.assertEqual(result.returncode, 0, result.stderr)
            result = self.run_kestrel("config", "get", " quality ")
            self.assertEqual(result.stdout.strip(), "small")
        finally:
            env.stop()

    def test_errors_are_actionable(self):
        result = self.run_kestrel("convert", str(self.tmp / "missing.mp4"))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no such file", result.stderr)
        self.assertIn("hint:", result.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
