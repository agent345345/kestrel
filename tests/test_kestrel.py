#!/usr/bin/env python3
"""Kestrel Studio test suite — stdlib only, no network, no external deps."""

from __future__ import annotations

import io
import json
import os
import selectors
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from kestrel import explain, presets, util  # noqa: E402
from kestrel.engine import Engine, EngineNotFound  # noqa: E402

ENGINE = os.environ.get("KESTREL_ENGINE")
PROBE = os.environ.get("KESTREL_PROBE")


def find_engine() -> Engine | None:
    try:
        return Engine(Path(ENGINE) if ENGINE else None, Path(PROBE) if PROBE else None)
    except EngineNotFound:
        return None


class UtilTests(unittest.TestCase):
    def test_time_formats(self):
        self.assertEqual(util.parse_time("90"), 90)
        self.assertEqual(util.parse_time("1:30"), 90)
        self.assertEqual(util.parse_time("00:01:30.5"), 90.5)
        self.assertAlmostEqual(util.parse_time("250ms"), 0.25)
        self.assertEqual(util.parse_time("2m"), 120)
        with self.assertRaises(ValueError):
            util.parse_time("soon")

    def test_size_formats(self):
        self.assertEqual(util.parse_size("25M"), 25 * 1024**2)
        self.assertEqual(util.parse_size("700MB"), 700 * 1000**2)
        self.assertEqual(util.parse_size(1024), 1024)
        with self.assertRaises(ValueError):
            util.parse_size("a lot")

    def test_default_output_never_overwrites_input(self):
        self.assertEqual(util.default_output(Path("a.mov"), ".mp4"), Path("a.mp4"))
        self.assertEqual(util.default_output(Path("a.mp4"), ".mp4"), Path("a-kestrel.mp4"))

    def test_human_bytes(self):
        self.assertEqual(util.human_bytes(1024), "1.0 KiB")
        self.assertEqual(util.human_bytes(0), "0 B")

    def test_safe_resolve_survives_a_symlink_loop(self):
        from unittest import mock

        # pathlib raises OSError (Python 3.12) or RuntimeError (earlier) for a
        # loop. Both must fall back to a plain absolute path rather than
        # escaping as a traceback.
        for error in (OSError(40, "Too many levels of symbolic links"),
                      RuntimeError("Symlink loop from 'loop.mp4'")):
            with mock.patch.object(Path, "resolve", side_effect=error):
                resolved = util.safe_resolve(Path("clips") / "loop.mp4")
            self.assertEqual(resolved, Path(os.path.abspath("clips/loop.mp4")))


class CommandValidationTests(unittest.TestCase):
    def test_grid_parsing(self):
        from kestrel.commands import _parse_grid
        from kestrel.engine import KestrelError
        self.assertEqual(_parse_grid("9", 60), (3, 3))
        self.assertEqual(_parse_grid("6", 60), (3, 2))
        self.assertEqual(_parse_grid("3x2", 60), (3, 2))
        self.assertEqual(_parse_grid(None, 60), (3, 3))
        for bad in ("nope", "3x", "0", "101", "0x2", "3x0", "", 0):
            with self.assertRaises(KestrelError, msg=bad):
                _parse_grid(bad, 60)


class ExplainTests(unittest.TestCase):
    def test_basic_transcode(self):
        report = explain.analyse(["-i", "in.mp4", "-c:v", "libx264", "-crf", "23", "out.mp4"])
        self.assertIn("in.mp4", report["summary"])
        self.assertIn("H.264", report["summary"])
        self.assertTrue(any(row["flag"] == "-crf" for row in report["options"]))
        self.assertEqual(report["pipeline"], ["demux", "decode", "encode", "mux"])

    def test_copy_plus_filter_is_flagged(self):
        report = explain.analyse(["-i", "in.mp4", "-c", "copy", "-vf", "scale=640:-2", "out.mp4"])
        messages = " ".join(w["message"] for w in report["warnings"])
        self.assertIn("Filters are ignored", messages)

    def test_audio_copy_does_not_flag_a_video_filter(self):
        report = explain.analyse(["-i", "in.mp4", "-c:v", "libx264", "-c:a", "copy",
                                  "-vf", "scale=640:-2", "out.mp4"])
        self.assertFalse(any("Filters are ignored" in w["message"] for w in report["warnings"]))

    def test_audio_copy_with_audio_filter_is_flagged(self):
        report = explain.analyse(["-i", "in.mp4", "-c:a", "copy", "-af", "volume=2", "out.mp4"])
        self.assertTrue(any("Filters are ignored" in w["message"] for w in report["warnings"]))

    def test_video_copy_does_not_flag_an_audio_filter(self):
        report = explain.analyse(["-i", "in.mp4", "-c:v", "copy", "-c:a", "aac",
                                  "-af", "volume=2", "out.mp4"])
        self.assertFalse(any("Filters are ignored" in w["message"] for w in report["warnings"]))

    def test_late_seek_tip(self):
        report = explain.analyse(["-i", "in.mp4", "-ss", "10", "out.mp4"])
        self.assertTrue(any("after -i" in w["message"] for w in report["warnings"]))

    def test_output_seek_after_the_last_input_is_flagged(self):
        report = explain.analyse(
            ["-ss", "1", "-i", "a.mp4", "-i", "b.mp4", "-ss", "2", "out.mp4"])
        self.assertTrue(any("after -i" in w["message"] for w in report["warnings"]))

    def test_seek_before_its_own_input_is_not_mistaken_for_output_seek(self):
        report = explain.analyse(
            ["-ss", "1", "-i", "a.mp4", "-ss", "2", "-i", "b.mp4", "out.mp4"])
        self.assertFalse(any("after -i" in w["message"] for w in report["warnings"]))

    def test_later_general_codec_flag_overrides_an_earlier_specific_one(self):
        report = explain.analyse(
            ["-i", "in.mp4", "-c:v", "libx264", "-c", "copy", "out.mp4"])
        self.assertIn("copying the video stream", report["summary"])
        self.assertIn("copying audio", report["summary"])
        self.assertNotIn("H.264", report["summary"])
        self.assertEqual(report["pipeline"], ["demux", "decode", "copy", "mux"])

    def test_later_specific_codec_flag_overrides_an_earlier_general_one(self):
        report = explain.analyse(
            ["-i", "in.mp4", "-c", "copy", "-c:v", "libx264", "out.mp4"])
        self.assertIn("H.264", report["summary"])
        self.assertIn("copying audio", report["summary"])
        self.assertEqual(report["pipeline"], ["demux", "decode", "encode", "mux"])

    def test_codec_alias_is_understood(self):
        report = explain.analyse(["-i", "in.mp4", "-codec", "copy", "out.mp4"])
        self.assertIn("copying the video stream", report["summary"])
        self.assertIn("copying audio", report["summary"])

    def test_faststart_url_query_does_not_look_like_a_container(self):
        def warnings(output):
            report = explain.analyse(
                ["-i", "in.mp4", "-c", "copy", "-movflags", "+faststart", output])
            return [item["message"] for item in report["warnings"]]

        self.assertFalse(any("faststart" in message for message in warnings(
            "https://cdn.example.com/out.mp4?token=abc")))
        self.assertFalse(any("faststart" in message for message in warnings(
            "https://cdn.example.com/out")))
        self.assertTrue(any("output is .mkv" in message for message in warnings(
            "https://cdn.example.com/out.mkv?token=abc")))

    def test_looped_image_warning(self):
        report = explain.analyse(["-loop", "1", "-i", "cover.jpg", "-f", "lavfi", "-i", "sine", "out.mp4"])
        self.assertTrue(any("encode forever" in w["message"] for w in report["warnings"]))

    def test_unknown_flag_does_not_crash(self):
        report = explain.analyse(["-i", "a.mp4", "-some-new-option", "value", "out.mp4"])
        self.assertTrue(report["options"])

    def test_quoted_command_string(self):
        report = explain.analyse(['ffmpeg -i "my clip.mov" -c:v libx264 out.mp4'])
        self.assertIn("my clip.mov", report["inputs"])

    def test_flag_docs_are_complete(self):
        for flag, (description, category) in explain.FLAG_DOCS.items():
            self.assertTrue(description.strip(), flag)
            self.assertIn(category, explain.CATEGORY_ORDER, flag)


class PresetTests(unittest.TestCase):
    def test_every_preset_has_a_container_and_summary(self):
        for name, preset in presets.PRESETS.items():
            self.assertTrue(preset.container.startswith("."), name)
            self.assertTrue(preset.summary, name)

    def test_crf_changes_with_quality(self):
        web = presets.PRESETS["web"]
        self.assertLess(presets.crf_for(web, "high"), presets.crf_for(web, "balanced"))
        self.assertLess(presets.crf_for(web, "balanced"), presets.crf_for(web, "small"))

    def test_container_validation(self):
        self.assertIsNone(presets.validate_container("libx264", ".mp4"))
        self.assertIsNotNone(presets.validate_container("libx264", ".webm"))

    def test_unknown_preset(self):
        with self.assertRaises(KeyError):
            presets.get("nope")

    def test_empty_preset_name_is_refused(self):
        with self.assertRaises(KeyError):
            presets.get("")
        with self.assertRaises(KeyError):
            presets.get("   ")
        self.assertEqual(presets.get(None).name, "auto")

    def test_get_checked_is_actionable(self):
        from kestrel.engine import KestrelError
        with self.assertRaises(KestrelError) as caught:
            presets.get_checked("nope")
        self.assertIn("unknown preset", caught.exception.message)
        self.assertIn("available presets", caught.exception.hint or "")


class CompatibilityTests(unittest.TestCase):
    def test_audio_only_is_not_penalised_for_missing_video(self):
        from kestrel.probe import compatibility
        result = compatibility({"path": "song.ogg", "format": "ogg",
                                "audio": {"codec": "opus"}, "video": None})
        self.assertEqual(result["score"], 100)
        self.assertTrue(any("Audio-only" in note for note in result["notes"]))

    def test_still_images_are_recognised(self):
        from kestrel.probe import compatibility
        result = compatibility({"path": "cover.jpg", "format": "image2",
                                "video": {"codec": "mjpeg", "width": 800, "height": 600},
                                "audio": None})
        self.assertEqual(result["score"], 100)
        self.assertFalse(any("limited browser support" in note for note in result["notes"]))

    def test_unknown_audio_codec_is_flagged(self):
        from kestrel.probe import compatibility
        result = compatibility({"path": "track.wma", "format": "asf",
                                "audio": {"codec": "wmav2"}, "video": None})
        self.assertLess(result["score"], 100)
        self.assertTrue(any("limited browser support" in note for note in result["notes"]))


class ProbeSelectionTests(unittest.TestCase):
    class _Engine:
        def __init__(self, streams):
            self.streams = streams

        def probe_json(self, path):
            return {"format": {"format_name": "mov,mp4", "duration": "2.0",
                               "size": "1000"},
                    "streams": self.streams}

    def test_cover_art_before_real_video_does_not_hide_the_picture(self):
        from kestrel.probe import one_line, summarize
        info = summarize(self._Engine([
            {"index": 0, "codec_type": "video", "codec_name": "mjpeg",
             "width": 320, "height": 180,
             "disposition": {"attached_pic": 1}},
            {"index": 1, "codec_type": "audio", "codec_name": "aac"},
            {"index": 2, "codec_type": "video", "codec_name": "h264",
             "width": 640, "height": 360, "avg_frame_rate": "30/1",
             "duration": "2.0"},
        ]), "https://example.com/mix.mp4")
        self.assertEqual(info["video"]["codec"], "h264")
        self.assertFalse(info["video"]["attached_pic"])
        self.assertTrue(info["video_tracks"][0]["attached_pic"])
        self.assertFalse(any("Audio-only" in note
                             for note in info["compatibility"]["notes"]))
        self.assertNotIn("cover art", one_line(info))

    def test_cover_only_file_still_reports_artwork(self):
        from kestrel.probe import one_line, summarize
        info = summarize(self._Engine([
            {"index": 0, "codec_type": "video", "codec_name": "mjpeg",
             "width": 320, "height": 180,
             "disposition": {"attached_pic": 1}},
            {"index": 1, "codec_type": "audio", "codec_name": "mp3"},
        ]), "https://example.com/song.mp3")
        self.assertTrue(info["video"]["attached_pic"])
        self.assertTrue(any("Audio-only" in note
                            for note in info["compatibility"]["notes"]))
        self.assertIn("cover art", one_line(info))


class EngineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = find_engine()
        if cls.engine is None:
            raise unittest.SkipTest("no media engine available")

    def test_version_and_capabilities(self):
        self.assertTrue(self.engine.version())
        self.assertTrue(self.engine.encoder_names())

    def test_encoder_probe(self):
        self.assertTrue(self.engine.has_encoder("libx264") or self.engine.has_encoder("h264"))


@unittest.skipIf(find_engine() is None, "no media engine available")
class EndToEndTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = find_engine()
        (ROOT / ".tmp").mkdir(exist_ok=True)
        cls.tmp = Path(tempfile.mkdtemp(prefix="kestrel-tests-", dir=ROOT / ".tmp"))
        cls.sample = cls.tmp / "sample.mp4"
        subprocess.run([
            str(cls.engine.path), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=24",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
            "-t", "1", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30",
            "-c:a", "aac", "-b:a", "64k", str(cls.sample),
        ], check=True, capture_output=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def run_kestrel(self, *args: str, timeout: int = 120) -> subprocess.CompletedProcess:
        env = dict(os.environ)
        env["KESTREL_ENGINE"] = str(self.engine.path)
        env["KESTREL_PROBE"] = str(self.engine.probe_path)
        env["NO_COLOR"] = "1"
        return subprocess.run([sys.executable, str(ROOT / "bin" / "kestrel"), *args],
                              capture_output=True, text=True, env=env, timeout=timeout)

    def test_probe_json(self):
        result = self.run_kestrel("probe", str(self.sample), "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        info = json.loads(result.stdout)
        self.assertEqual(info["video"]["width"], 320)
        self.assertGreater(info["duration"], 0)

    def test_convert_web(self):
        out = self.tmp / "web.mp4"
        result = self.run_kestrel("convert", str(self.sample), "-o", str(out), "--preset", "web", "--quality", "small")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(out.exists() and out.stat().st_size > 0)
        probe = self.run_kestrel("probe", str(out), "--json")
        self.assertEqual(probe.returncode, 0)

    def test_refuses_to_overwrite(self):
        out = self.tmp / "exists.mp4"
        out.write_bytes(b"not media")
        result = self.run_kestrel("convert", str(self.sample), "-o", str(out))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("already exists", result.stderr)

    def test_target_size(self):
        out = self.tmp / "small.mp4"
        result = self.run_kestrel("convert", str(self.sample), "-o", str(out),
                                 "--target-size", "40K", "--preset", "web")
        self.assertEqual(result.returncode, 0, result.stderr)
        size = out.stat().st_size
        self.assertLess(size, 70 * 1024)
        self.assertGreater(size, 10 * 1024)

    def test_thumbnail_and_gif(self):
        jpg = self.tmp / "still.jpg"
        gif = self.tmp / "anim.gif"
        self.assertEqual(self.run_kestrel("convert", str(self.sample), "-o", str(jpg), "--preset", "thumbnail").returncode, 0)
        self.assertEqual(self.run_kestrel("convert", str(self.sample), "-o", str(gif), "--preset", "gif", "--duration", "0.5").returncode, 0)
        self.assertGreater(jpg.stat().st_size, 1000)
        self.assertGreater(gif.stat().st_size, 1000)

    def test_thumbnail_refuses_motion_options(self):
        for option, value, needle in (
            ("--start", "0.2", "do not apply to a still frame"),
            ("--end", "0.8", "do not apply to a still frame"),
            ("--duration", "0.5", "do not apply to a still frame"),
            ("--fps", "30", "does not apply to a still frame"),
            ("--speed", "2", "does not apply to a still frame"),
        ):
            result = self.run_kestrel("convert", str(self.sample),
                                      "-o", str(self.tmp / "still.jpg"),
                                      "--preset", "thumbnail", option, value,
                                      "--dry-run")
            self.assertEqual(result.returncode, 2, option)
            self.assertIn(needle, result.stderr, option)
            self.assertNotIn("Traceback", result.stderr)

    def test_thumbnail_honours_geometry(self):
        result = self.run_kestrel("convert", str(self.sample),
                                  "-o", str(self.tmp / "still.jpg"),
                                  "--preset", "thumbnail", "--rotate", "90",
                                  "--flip", "h", "--dry-run", "--force")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("transpose=1", result.stdout)
        self.assertIn("hflip", result.stdout)

    def test_thumb_contact_sheet_flags_do_not_conflict(self):
        for options, needle in (
            (("--at", "0.2", "--grid", "2x2"), "--at does not apply"),
            (("--at", "0.2", "--every", "1"), "--at does not apply"),
            (("--at", "0.2", "--smart"), "--at does not apply"),
            (("--smart", "--grid", "2x2"), "--smart cannot be combined"),
            (("--smart", "--every", "1"), "--smart cannot be combined"),
        ):
            result = self.run_kestrel("thumb", str(self.sample),
                                      "-o", str(self.tmp / "sheet.jpg"),
                                      *options, "--dry-run", "--force")
            self.assertEqual(result.returncode, 2, options)
            self.assertIn(needle, result.stderr, options)
            self.assertNotIn("Traceback", result.stderr)

    def test_gif_honours_geometry_and_speed(self):
        result = self.run_kestrel("convert", str(self.sample),
                                  "-o", str(self.tmp / "geometry.gif"),
                                  "--preset", "gif", "--rotate", "90",
                                  "--flip", "h", "--speed", "2",
                                  "--duration", "0.4", "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("transpose=1", result.stdout)
        self.assertIn("hflip", result.stdout)
        self.assertIn("setpts=PTS/2", result.stdout)

    def test_dry_run_does_not_write(self):
        out = self.tmp / "never.mp4"
        result = self.run_kestrel("convert", str(self.sample), "-o", str(out), "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(out.exists())
        self.assertIn("-c:v", result.stdout)


    def test_invalid_engine_and_probe_paths_fail_loudly(self):
        env = dict(os.environ, NO_COLOR="1")
        env["KESTREL_ENGINE"] = str(self.tmp / "missing-engine")
        env["KESTREL_PROBE"] = str(self.engine.probe_path)
        result = subprocess.run([sys.executable, str(ROOT / "bin" / "kestrel"), "doctor"],
                                capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(result.returncode, 127)
        self.assertIn("engine not found", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        env["KESTREL_ENGINE"] = str(self.engine.path)
        env["KESTREL_PROBE"] = str(self.tmp / "missing-probe")
        result = subprocess.run([sys.executable, str(ROOT / "bin" / "kestrel"), "probe", str(self.sample)],
                                capture_output=True, text=True, env=env, timeout=60)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("probe not found", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_doctor_rejects_an_unusable_engine(self):
        fake = self.tmp / "fake-engine"
        fake.write_text("#!/bin/sh\nexit 1\n")
        fake.chmod(0o755)
        env = dict(os.environ, NO_COLOR="1", KESTREL_ENGINE=str(fake),
                   KESTREL_PROBE=str(fake))
        result = subprocess.run([sys.executable, str(ROOT / "bin" / "kestrel"), "doctor"],
                                capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(result.returncode, 1)
        self.assertIn("not usable", result.stdout)
        self.assertNotIn("Traceback", result.stderr)

    def test_rejects_invalid_encode_values(self):
        out = self.tmp / "never-invalid.mp4"
        cases = [
            (("--crf", "100"), "CRF must be between"),
            (("--crf", "-1"), "CRF must be between"),
            (("--audio-bitrate", "nope"), "audio bitrate"),
            (("--target-bitrate", "nope"), "bitrate"),
            (("--audio-codec", "nope"), "audio encoder"),
            (("--resolution", "99999x99999"), "outside the supported range"),
            (("--loudnorm-target", "999"), "loudness target"),
            (("--subtitle-file", str(self.tmp / "missing.srt")), "subtitle file not found"),
        ]
        for extra, needle in cases:
            result = self.run_kestrel("convert", str(self.sample), "-o", str(out),
                                      "--preset", "web", *extra, "--dry-run")
            self.assertNotEqual(result.returncode, 0, extra)
            self.assertIn(needle, result.stderr, extra)
            self.assertNotIn("Traceback", result.stderr, extra)
        vp9 = self.run_kestrel("convert", str(self.sample), "-o", str(self.tmp / "ok.webm"),
                               "--preset", "vp9", "--crf", "55", "--dry-run")
        self.assertEqual(vp9.returncode, 0, vp9.stderr)
        loud = self.run_kestrel("convert", str(self.sample), "-o", str(self.tmp / "loud.mp4"),
                                "--preset", "web", "--loudnorm-target", "-14", "--dry-run")
        self.assertEqual(loud.returncode, 0, loud.stderr)
        self.assertIn("loudnorm=I=-14", loud.stdout)

    def test_rejects_silly_thumbnail_and_gif_options(self):
        result = self.run_kestrel("thumb", str(self.sample), "--grid", "nope", "--force")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("cannot understand grid", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        result = self.run_kestrel("thumb", str(self.sample), "--width", "0", "--force")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("between 16 and 3840", result.stderr)
        result = self.run_kestrel("gif", str(self.sample), "--width", "99999",
                                  "--duration", "0.2", "--force")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("between 16 and 3840", result.stderr)

    def test_thumb_grid_6_is_three_by_two(self):
        result = self.run_kestrel("thumb", str(self.sample), "--grid", "6",
                                  "--dry-run", "--force")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("tile=3x2", result.stdout)


class StudioTests(unittest.TestCase):
    def test_import_and_routes(self):
        from kestrel import studio
        self.assertTrue(hasattr(studio, "Studio"))
        self.assertTrue((ROOT / "kestrel" / "web" / "index.html").exists())

    def test_studio_byte_ranges(self):
        from kestrel.studio import parse_byte_range
        self.assertIsNone(parse_byte_range(None, 10))
        self.assertIsNone(parse_byte_range("items=0-4", 10))
        self.assertIsNone(parse_byte_range("bytes=abc-def", 10))
        self.assertIsNone(parse_byte_range("bytes=1", 10))
        self.assertIsNone(parse_byte_range("bytes=0-1,4-5", 10))
        self.assertEqual(parse_byte_range("bytes=0-4", 10), (0, 4, 206))
        self.assertEqual(parse_byte_range("bytes=5-", 10), (5, 9, 206))
        self.assertEqual(parse_byte_range("bytes=0-99", 10), (0, 9, 206))
        self.assertEqual(parse_byte_range("bytes=-4", 10), (6, 9, 206))
        self.assertEqual(parse_byte_range("bytes=-99", 10), (0, 9, 206))
        for header in ("bytes=-0", "bytes=10-", "bytes=5-2"):
            self.assertEqual(parse_byte_range(header, 10)[2], 416, header)
        for header in ("bytes=0-", "bytes=0-1", "bytes=-1"):
            self.assertEqual(parse_byte_range(header, 0)[2], 416, header)

    def test_studio_media_ranges_and_unsatisfiable_requests(self):
        from kestrel import studio
        directory = Path(tempfile.mkdtemp(prefix="kestrel-studio-range-"))
        try:
            media = directory / "clip.mp4"
            media.write_bytes(b"0123456789")
            app = studio.Studio(None, directory)
            app.jobs["abc"] = studio.Job(id="abc", input="in.mp4", name="clip.mp4",
                                         output=str(media), preset="web",
                                         quality="balanced", status="done")

            def request(range_header: str):
                handler = object.__new__(studio.Handler)
                handler.studio = app
                handler.headers = {"Range": range_header}
                handler.command = "GET"
                handler.wfile = io.BytesIO()
                sent = []
                handler.send_response = lambda code, message=None: sent.append((code, []))
                handler.send_header = lambda name, value: sent[-1][1].append((name, value))
                handler.end_headers = lambda: None
                handler._serve_media("/api/jobs/abc/media")
                headers = dict(sent[0][1])
                return sent[0][0], headers, handler.wfile.getvalue()

            status, headers, body = request("bytes=-4")
            self.assertEqual(status, 206)
            self.assertEqual(headers["Content-Range"], "bytes 6-9/10")
            self.assertEqual(body, b"6789")
            status, headers, body = request("bytes=10-")
            self.assertEqual(status, 416)
            self.assertEqual(headers["Content-Range"], "bytes */10")
            self.assertEqual(body, b"")
        finally:
            shutil.rmtree(directory, ignore_errors=True)

    def test_studio_browse_skips_broken_entries(self):
        from kestrel import studio
        directory = Path(tempfile.mkdtemp(prefix="kestrel-studio-browse-"))
        try:
            (directory / "clip.mp4").write_bytes(b"data")
            (directory / "sub").mkdir()
            os.symlink(directory / "missing.mp4", directory / "broken.mp4")
            handler = object.__new__(studio.Handler)
            handler.studio = studio.Studio(None, directory)
            sent = {}
            handler._error = lambda message, hint="", status=400: sent.update(
                error=message, status=status)
            handler._json = lambda payload, status=200: sent.update(
                payload=payload, status=status)
            handler._serve_browse({"dir": [str(directory)]})
            self.assertEqual(sent["status"], 200, sent)
            names = [entry["name"] for entry in sent["payload"]["entries"]]
            self.assertIn("clip.mp4", names)
            self.assertIn("sub", names)
            self.assertNotIn("broken.mp4", names)
            from kestrel.engine import KestrelError
            with self.assertRaises(KestrelError) as caught:
                handler._serve_browse({"dir": ["  "]})
            self.assertIn("must not be empty", caught.exception.message)
            with self.assertRaises(KestrelError) as caught:
                handler._serve_browse({"dir": ["bad\x00path"]})
            self.assertIn("NUL", caught.exception.message)
        finally:
            shutil.rmtree(directory, ignore_errors=True)

    def test_uploads_stay_in_the_inbox_and_do_not_overwrite(self):
        from kestrel import studio
        directory = Path(tempfile.mkdtemp(prefix="kestrel-studio-dupes-"))
        try:
            app = studio.Studio(None, directory)
            first = app.save_upload("../../evil.mp4", io.BytesIO(b"one"), 3)
            second = app.save_upload("evil.mp4", io.BytesIO(b"two"), 3)
            self.assertEqual(first.parent, directory / "inbox")
            self.assertEqual(first.name, "evil.mp4")
            self.assertEqual(second.name, "evil (2).mp4")
            self.assertEqual(first.read_bytes(), b"one")
            self.assertEqual(second.read_bytes(), b"two")
            from kestrel.engine import KestrelError
            with self.assertRaises(KestrelError) as caught:
                app.save_upload("evil\x00.mp4", io.BytesIO(b"x"), 1)
            self.assertIn("NUL", caught.exception.message)
            self.assertEqual(sorted(path.name for path in (directory / "inbox").iterdir()),
                             ["evil (2).mp4", "evil.mp4"])
        finally:
            shutil.rmtree(directory, ignore_errors=True)

    def test_interrupted_upload_removes_partial_file(self):
        from kestrel import studio
        from kestrel.engine import KestrelError
        directory = Path(tempfile.mkdtemp(prefix="kestrel-studio-upload-"))
        try:
            app = studio.Studio(None, directory)
            with self.assertRaises(KestrelError):
                app.save_upload("clip.mp4", io.BytesIO(b"only part"), 1024)
            self.assertEqual(list((directory / "inbox").iterdir()), [])
        finally:
            shutil.rmtree(directory, ignore_errors=True)

    def test_non_utf8_json_body_is_a_bad_request(self):
        from kestrel import studio
        from kestrel.engine import KestrelError
        handler = object.__new__(studio.Handler)
        handler.headers = {"Content-Length": "1"}
        handler.rfile = io.BytesIO(b"\xff")
        with self.assertRaises(KestrelError) as caught:
            handler._json_body()
        self.assertIn("invalid JSON", caught.exception.message)
        handler.headers = {"Content-Length": "5"}
        handler.rfile = io.BytesIO(b'["x"]')
        with self.assertRaises(KestrelError) as caught:
            handler._json_body()
        self.assertIn("must be an object", caught.exception.message)
        deep = b"[" * 100000 + b"]" * 100000
        handler.headers = {"Content-Length": str(len(deep))}
        handler.rfile = io.BytesIO(deep)
        with self.assertRaises(KestrelError) as caught:
            handler._json_body()
        self.assertIn("invalid JSON", caught.exception.message)
        self.assertIn("JSON object", caught.exception.hint)

    def test_long_upload_names_are_shortened(self):
        from kestrel import studio
        directory = Path(tempfile.mkdtemp(prefix="kestrel-studio-long-"))
        try:
            app = studio.Studio(None, directory)
            target = app.save_upload("a" * 300 + ".mp4", io.BytesIO(b"data"), 4)
            self.assertEqual(target.suffix, ".mp4")
            self.assertLessEqual(len(target.name), 130)
            self.assertEqual(target.read_bytes(), b"data")
        finally:
            shutil.rmtree(directory, ignore_errors=True)

    def test_upload_write_error_removes_partial_file(self):
        from kestrel import studio
        from kestrel.engine import KestrelError
        directory = Path(tempfile.mkdtemp(prefix="kestrel-studio-disk-"))
        try:
            class FailingStream:
                def read(self, size):
                    raise OSError(28, "No space left on device")

            app = studio.Studio(None, directory)
            with self.assertRaises(KestrelError) as caught:
                app.save_upload("clip.mp4", FailingStream(), 10)
            self.assertIn("could not save the upload", caught.exception.message)
            self.assertEqual(list((directory / "inbox").iterdir()), [])
        finally:
            shutil.rmtree(directory, ignore_errors=True)

    def test_studio_url_brackets_ipv6_and_ports_are_checked(self):
        from kestrel.studio import serve, studio_url
        from kestrel.engine import KestrelError
        self.assertEqual(studio_url("::1", 8765), "http://[::1]:8765/")
        self.assertEqual(studio_url("127.0.0.1", 8765), "http://127.0.0.1:8765/")
        with self.assertRaises(KestrelError):
            serve("127.0.0.1", 99999, Path(tempfile.mkdtemp()), False, None)

    def test_studio_json_body_rejects_non_objects(self):
        from kestrel import studio
        from kestrel.engine import KestrelError
        handler = object.__new__(studio.Handler)
        for body in (b"[1, 2]", b'"text"', b"12"):
            handler.headers = {"Content-Length": str(len(body))}
            handler.rfile = io.BytesIO(body)
            with self.assertRaises(KestrelError):
                handler._json_body()

    def test_studio_request_validation(self):
        from kestrel import studio
        from kestrel.engine import KestrelError
        for payload, needle in (({"paths": 5}, "list"),
                                ({"paths": "clip.mp4"}, "list"),
                                ({"paths": [5]}, "string"),
                                ({"paths": [""]}, "string"),
                                ({"paths": []}, "at least one")):
            with self.assertRaises(KestrelError, msg=payload) as caught:
                studio.requested_paths(payload)
            self.assertIn(needle, caught.exception.message, payload)
        missing = Path(tempfile.gettempdir()) / "kestrel-missing-xyz.mp4"
        with self.assertRaises(KestrelError) as caught:
            studio.requested_paths({"paths": [str(missing)]})
        self.assertIn("no such file", caught.exception.message)
        for payload in ({"preset": []}, {"preset": 5}, {"quality": "huge"},
                        {"no_audio": "false"}, {"resolution": 1080},
                        {"resolution": ""}, {"start": "  "},
                        {"target_size": ""}, {"audio_bitrate": " "}):
            with self.assertRaises(KestrelError, msg=payload):
                studio.requested_job(payload)
        for payload in ({"path": 5}, {"path": "  "}, {}):
            with self.assertRaises(KestrelError, msg=payload):
                studio.requested_probe_path(payload)
        preset, quality, options = studio.requested_job({"preset": "web"})
        self.assertEqual((preset, quality), ("web", "balanced"))
        self.assertFalse(options["no_audio"])

    def test_studio_content_length_validation(self):
        from kestrel import studio
        from kestrel.engine import KestrelError
        handler = object.__new__(studio.Handler)
        for raw in ("abc", "-1", "1e3", " "):
            handler.headers = {"Content-Length": raw}
            with self.assertRaises(KestrelError, msg=raw):
                handler._content_length()
        handler.headers = {"Content-Length": "123"}
        self.assertEqual(handler._content_length(), 123)
        handler.headers = {}
        self.assertEqual(handler._content_length(), 0)

    def test_studio_shutdown_cancels_the_engine(self):
        from kestrel import studio
        directory = Path(tempfile.mkdtemp(prefix="kestrel-studio-stop-"))
        try:
            class FakeEngine:
                cancelled = False

                def cancel(self):
                    self.cancelled = True

            app = studio.Studio(FakeEngine(), directory)
            app.shutdown()
            self.assertTrue(app.engine.cancelled)
        finally:
            shutil.rmtree(directory, ignore_errors=True)

    def test_studio_port_zero_announces_the_bound_port(self):
        directory = Path(tempfile.mkdtemp(prefix="kestrel-studio-port-"))
        env = dict(os.environ)
        if ENGINE:
            env["KESTREL_ENGINE"] = ENGINE
        if PROBE:
            env["KESTREL_PROBE"] = PROBE
        proc = subprocess.Popen(
            [sys.executable, str(ROOT / "bin" / "kestrel"), "studio",
             "--port", "0", "--no-open", "--dir", str(directory)],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env)
        selector = selectors.DefaultSelector()
        selector.register(proc.stdout, selectors.EVENT_READ)
        captured = b""
        try:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                if not selector.select(timeout=0.5):
                    continue
                chunk = os.read(proc.stdout.fileno(), 4096)
                if not chunk:
                    break
                captured += chunk
                if b"local" in captured:
                    break
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
            selector.close()
            proc.stdout.close()
            shutil.rmtree(directory, ignore_errors=True)
        banner = captured.decode("utf-8", "replace")
        self.assertIn("local", banner)
        self.assertRegex(banner, r"http://127\.0\.0\.1:\d+/")
        self.assertNotIn(":0/", banner)

    def test_parallel_submissions_get_distinct_outputs(self):
        from kestrel import studio
        directory = Path(tempfile.mkdtemp(prefix="kestrel-studio-output-"))
        try:
            app = studio.Studio(None, directory)
            source = directory / "inbox" / "clip.mov"
            first = app.unique_output(source, "web")
            second = app.unique_output(source, "web")
            self.assertNotEqual(first, second)
            self.assertEqual(second.name, "clip (2).mp4")
        finally:
            shutil.rmtree(directory, ignore_errors=True)

    def test_studio_request_guard_blocks_cross_origin_and_rebinding(self):
        from kestrel.studio import (header_hostname, is_loopback_host,
                                    request_guard)
        self.assertEqual(header_hostname("[::1]:8765"), "::1")
        self.assertEqual(header_hostname("[::1]"), "::1")
        self.assertEqual(header_hostname("localhost:8765"), "localhost")
        # A malformed bracketed host must not be mistaken for loopback.
        for host in ("[::1", "[::1]evil", "[::1]evil.com", "[::1]:",
                     "127.0.0.1:port", "::1"):
            self.assertEqual(header_hostname(host), "", host)
            self.assertIsNotNone(request_guard({"Host": host}, True), host)
        # Every loopback spelling keeps the Host check; 127.0.0.2 used to
        # turn it off merely because it was not the 127.0.0.1 literal.
        for host in ("127.0.0.1", "127.0.0.2", "localhost", "localhost."):
            self.assertTrue(is_loopback_host(host), host)
            self.assertIsNone(request_guard({"Host": host + ":8765"}, True), host)
        for host in ("::1", "0:0:0:0:0:0:0:1"):
            self.assertTrue(is_loopback_host(host), host)
            self.assertIsNone(request_guard({"Host": f"[{host}]:8765"}, True), host)
        for host in ("0.0.0.0", "192.168.1.5", "evil.example", "::",
                     "notlocalhost"):
            self.assertFalse(is_loopback_host(host), host)
        self.assertIsNone(request_guard({"Host": "127.0.0.1:8765"}, True))
        self.assertIsNone(request_guard({"Host": "localhost:8765",
                                         "Sec-Fetch-Site": "same-origin"}, True))
        self.assertIsNone(request_guard({"Host": "127.0.0.1:8765",
                                         "Origin": "http://127.0.0.1:8765"}, True))
        self.assertIsNotNone(request_guard({"Host": "evil.example:8765"}, True))
        self.assertIsNone(request_guard({"Host": "127.0.0.2:8765"}, True,
                                        frozenset()))
        # The configured localhost alias is allowed by name, not by DNS.
        self.assertIsNone(request_guard({"Host": "ip6-localhost:8765"}, True,
                                        frozenset({"ip6-localhost"})))
        self.assertIsNotNone(request_guard({"Host": "ip6-localhost:8765"}, True))
        self.assertIsNotNone(request_guard({"Host": "127.0.0.1:8765",
                                            "Sec-Fetch-Site": "cross-site"}, True))
        self.assertIsNotNone(request_guard({"Host": "127.0.0.1:8765",
                                            "Origin": "http://evil.example"}, True))
        # A deliberate LAN bind accepts its own address.
        self.assertIsNone(request_guard({"Host": "192.168.1.5:8765"}, False))

    def test_studio_index_read_failure_is_a_clean_error(self):
        from unittest import mock
        from kestrel import studio

        with tempfile.TemporaryDirectory(prefix="kestrel-studio-index-") as raw:
            web = Path(raw)
            (web / "index.html").write_text("<html>test</html>")
            handler = object.__new__(studio.Handler)
            calls = []
            handler._error = lambda message, hint="", status=400: calls.append(
                (message, hint, status))
            handler._send = lambda *args, **kwargs: calls.append(("sent",))
            with mock.patch.object(studio, "WEB_DIR", web), \
                    mock.patch.object(Path, "read_bytes",
                                      side_effect=OSError(13, "Permission denied")):
                handler._serve_index()
        self.assertEqual(len(calls), 1, calls)
        self.assertIn("cannot read the Studio UI", calls[0][0])
        self.assertIn("Permission denied", calls[0][0])
        self.assertEqual(calls[0][1], "reinstall Kestrel Studio")
        self.assertEqual(calls[0][2], 500)


class SourceContractTests(unittest.TestCase):
    def test_every_literal_kestrel_error_has_a_hint(self):
        """A user-facing failure must say what to do next, not only what broke."""
        import ast

        missing = []
        for path in sorted((ROOT / "kestrel").glob("*.py")):
            text = path.read_text(encoding="utf-8")
            for node in ast.walk(ast.parse(text)):
                if (isinstance(node, ast.Raise)
                        and isinstance(node.exc, ast.Call)
                        and isinstance(node.exc.func, ast.Name)
                        and node.exc.func.id == "KestrelError"
                        and len(node.exc.args) < 2):
                    missing.append(f"{path.name}:{node.lineno}")
        self.assertEqual(missing, [],
                         "KestrelError without a hint: " + ", ".join(missing))

    def test_paths_resolve_through_the_loop_safe_helper(self):
        """Raw Path.resolve() crashes on a symlink loop before Python 3.13."""
        import ast

        offenders = []
        for path in sorted((ROOT / "kestrel").glob("*.py")):
            if path.name == "util.py":
                continue  # safe_resolve itself and the installed-module path
            text = path.read_text(encoding="utf-8")
            for node in ast.walk(ast.parse(text)):
                if (isinstance(node, ast.Call)
                        and isinstance(node.func, ast.Attribute)
                        and node.func.attr == "resolve"
                        and not node.args
                        and "__file__" not in ast.unparse(node)):
                    offenders.append(f"{path.name}:{node.lineno}")
        self.assertEqual(offenders, [],
                         "raw Path.resolve() on user data: " + ", ".join(offenders))


if __name__ == "__main__":
    unittest.main(verbosity=2)
