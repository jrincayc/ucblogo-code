#!/usr/bin/env python3
"""Focused unit tests for the native wx smoke driver."""

import os
import subprocess
import sys
import tempfile
import unittest

from PIL import Image

sys.path.insert(0, os.path.dirname(__file__))
import wx_smoke


class FakeProcess:
    def __init__(self, return_code=None, wait_result=0):
        self.return_code = return_code
        self.wait_result = wait_result
        self.pid = 12345

    def poll(self):
        return self.return_code

    def wait(self, timeout=None):
        if isinstance(self.wait_result, Exception):
            raise self.wait_result
        return self.wait_result


class WxSmokeComparisonTests(unittest.TestCase):
    def create_image(self, directory, name, size, color):
        path = os.path.join(directory, name)
        Image.new("RGB", size, color).save(path)
        return path

    def test_exact_matching_baseline(self):
        with tempfile.TemporaryDirectory() as directory:
            actual = self.create_image(
                directory,
                "actual.png",
                (32, 24),
                (10, 20, 30),
            )
            baseline = self.create_image(
                directory,
                "baseline.png",
                (32, 24),
                (10, 20, 30),
            )
            diff = os.path.join(directory, "diff.png")
            error, ratio = wx_smoke.compare_screenshots(
                actual,
                baseline,
                diff,
            )
            self.assertIsNone(error)
            self.assertEqual(ratio, 0.0)
            self.assertFalse(os.path.exists(diff))

    def test_same_size_pixel_mismatch(self):
        with tempfile.TemporaryDirectory() as directory:
            actual = self.create_image(
                directory,
                "actual.png",
                (2, 2),
                (255, 0, 0),
            )
            baseline = self.create_image(
                directory,
                "baseline.png",
                (2, 2),
                (0, 0, 255),
            )
            diff = os.path.join(directory, "diff.png")
            error, ratio = wx_smoke.compare_screenshots(
                actual,
                baseline,
                diff,
            )
            self.assertIn("visual diff changed", error)
            self.assertEqual(ratio, 1.0)
            self.assertTrue(os.path.isfile(diff))

    def test_size_mismatch(self):
        with tempfile.TemporaryDirectory() as directory:
            actual = self.create_image(
                directory,
                "actual.png",
                (3, 2),
                (10, 20, 30),
            )
            baseline = self.create_image(
                directory,
                "baseline.png",
                (2, 2),
                (10, 20, 30),
            )
            error, ratio = wx_smoke.compare_screenshots(
                actual,
                baseline,
                os.path.join(directory, "diff.png"),
            )
            self.assertIn("size mismatch", error)
            self.assertIsNone(ratio)

    def test_mode_mismatch(self):
        with tempfile.TemporaryDirectory() as directory:
            actual = os.path.join(directory, "actual.png")
            baseline = os.path.join(directory, "baseline.png")
            Image.new("L", (2, 2), 20).save(actual)
            Image.new("RGB", (2, 2), (20, 20, 20)).save(baseline)
            error, ratio = wx_smoke.compare_screenshots(
                actual,
                baseline,
                os.path.join(directory, "diff.png"),
            )
            self.assertIn("mode mismatch", error)
            self.assertIsNone(ratio)

    def test_missing_baseline(self):
        with tempfile.TemporaryDirectory() as directory:
            missing = os.path.join(directory, "missing.png")
            actual = self.create_image(
                directory,
                "actual.png",
                (2, 2),
                (10, 20, 30),
            )
            with self.assertRaises(FileNotFoundError):
                wx_smoke.compare_screenshots(
                    actual,
                    missing,
                    os.path.join(directory, "diff.png"),
                )


class WxSmokeLifecycleTests(unittest.TestCase):
    def test_pr1_scene_and_baseline_contract(self):
        self.assertEqual(
            set(wx_smoke.SCENES),
            {"text", "graphics", "fileio"},
        )
        self.assertEqual(
            {
                scene_name: [stage[0] for stage in stages]
                for scene_name, stages in wx_smoke.SCENES.items()
            },
            {
                "text": ["before-clear", "after-clear"],
                "graphics": ["shapes", "background"],
                "fileio": ["roundtrip"],
            },
        )
        self.assertEqual(
            wx_smoke.BASELINE_IMAGES,
            {
                "text-before-clear.png",
                "text-after-clear.png",
                "graphics-shapes.png",
                "graphics-background.png",
                "fileio-roundtrip.png",
            },
        )
        self.assertNotIn(
            "htmlstring-markup.png",
            wx_smoke.BASELINE_IMAGES,
        )

    def test_acknowledgement_pending_and_ready(self):
        with tempfile.TemporaryDirectory() as directory:
            scripts_dir = os.path.join(directory, "scripts")
            marker = os.path.join(directory, "marker")
            os.makedirs(scripts_dir)
            wx_smoke.write_acknowledgement(
                marker,
                scripts_dir,
                "text-before-clear",
                False,
            )
            ack_marker = marker + ".ack"
            mirror = os.path.join(
                scripts_dir,
                "acknowledgements",
                "text-before-clear.ack",
            )
            with open(ack_marker, "r", encoding="utf-8") as marker_file:
                self.assertEqual(marker_file.read().strip(), "pending")
            with open(mirror, "r", encoding="utf-8") as mirror_file:
                self.assertEqual(mirror_file.read().strip(), "pending")

            wx_smoke.write_acknowledgement(
                marker,
                scripts_dir,
                "text-before-clear",
                True,
            )
            with open(ack_marker, "r", encoding="utf-8") as marker_file:
                self.assertEqual(marker_file.read().strip(), "ready")
            with open(mirror, "r", encoding="utf-8") as mirror_file:
                self.assertEqual(mirror_file.read().strip(), "ready")

    def test_fill_unattempted_stages(self):
        with tempfile.TemporaryDirectory() as directory:
            statuses = []
            wx_smoke.fill_unattempted_stages(
                statuses,
                "text",
                wx_smoke.SCENES["text"],
                1,
                directory,
                "app exited",
            )
            self.assertEqual(len(statuses), 1)
            self.assertEqual(statuses[0]["stage"], "after-clear")
            self.assertEqual(statuses[0]["status"], "Failed")
            self.assertIn("not attempted", statuses[0]["reason"])

    def test_wait_for_process_exit_timeout(self):
        proc = FakeProcess(wait_result=subprocess.TimeoutExpired("app", 10))
        return_code, reason = wx_smoke.wait_for_process_exit(proc, 10)
        self.assertIsNone(return_code)
        self.assertIn("remained open", reason)

    def test_wait_for_process_exit_status(self):
        proc = FakeProcess(wait_result=0)
        return_code, reason = wx_smoke.wait_for_process_exit(proc, 10)
        self.assertEqual(return_code, 0)
        self.assertIsNone(reason)

    def test_write_preflight_report(self):
        with tempfile.TemporaryDirectory() as directory:
            wx_smoke.write_preflight_report(
                directory,
                "preflight setup failed: synthetic setup error",
            )
            results_path = os.path.join(directory, "results.txt")
            index_path = os.path.join(directory, "artifact-index.md")
            self.assertTrue(os.path.isfile(results_path))
            self.assertTrue(os.path.isfile(index_path))
            with open(results_path, "r", encoding="utf-8") as results_file:
                results = results_file.read()
            with open(index_path, "r", encoding="utf-8") as index_file:
                index = index_file.read()
            self.assertIn("scene preflight ... Failed", results)
            self.assertIn("preflight setup failed", index)

    def test_marker_ready_and_missing_marker(self):
        with tempfile.TemporaryDirectory() as directory:
            marker = os.path.join(directory, "marker")
            self.assertFalse(wx_smoke.marker_ready(marker))
            with open(marker, "w", encoding="utf-8") as marker_file:
                marker_file.write("ready\n")
            self.assertTrue(wx_smoke.marker_ready(marker))

    def test_wait_for_marker_ready(self):
        with tempfile.TemporaryDirectory() as directory:
            marker = os.path.join(directory, "marker")
            with open(marker, "w", encoding="utf-8") as marker_file:
                marker_file.write("ready\n")
            reached, reason = wx_smoke.wait_for_stage_marker(
                marker,
                FakeProcess(),
                0.1,
            )
            self.assertTrue(reached)
            self.assertIsNone(reason)

    def test_wait_for_marker_timeout(self):
        with tempfile.TemporaryDirectory() as directory:
            marker = os.path.join(directory, "marker")
            reached, reason = wx_smoke.wait_for_stage_marker(
                marker,
                FakeProcess(),
                0.01,
            )
            self.assertFalse(reached)
            self.assertEqual(reason, "stage marker timeout")

    def test_wait_for_marker_early_process_exit(self):
        with tempfile.TemporaryDirectory() as directory:
            marker = os.path.join(directory, "marker")
            reached, reason = wx_smoke.wait_for_stage_marker(
                marker,
                FakeProcess(return_code=-9),
                0.1,
            )
            self.assertFalse(reached)
            self.assertIn("crashed", reason)

    def test_describe_exit_status(self):
        self.assertEqual(wx_smoke.describe_exit(0), "exited with status 0")
        self.assertEqual(wx_smoke.describe_exit(7), "exited with status 7")
        self.assertEqual(wx_smoke.describe_exit(-15), "crashed (signal 15)")

    def test_prepare_report_directory_cleans_runtime_only(self):
        with tempfile.TemporaryDirectory() as directory:
            for subdirectory in ("baselines", "captures", "diffs", "scripts", "logs"):
                path = os.path.join(directory, subdirectory)
                os.makedirs(path)
                stale = os.path.join(path, "stale.txt")
                with open(stale, "w", encoding="utf-8") as stale_file:
                    stale_file.write("stale")

            wx_smoke.prepare_report_directory(directory)

            for subdirectory in ("baselines", "captures", "diffs", "scripts", "logs"):
                stale = os.path.join(directory, subdirectory, "stale.txt")
                self.assertFalse(os.path.exists(stale))

    def test_artifact_index_uses_relative_links(self):
        with tempfile.TemporaryDirectory() as directory:
            baseline = os.path.join(directory, "baselines")
            capture = os.path.join(directory, "captures")
            os.makedirs(baseline)
            os.makedirs(capture)
            baseline_path = os.path.join(baseline, "text-before-clear.png")
            capture_path = os.path.join(capture, "text-before-clear.png")
            Image.new("RGB", (2, 2), (1, 2, 3)).save(baseline_path)
            Image.new("RGB", (2, 2), (1, 2, 3)).save(capture_path)

            scene_results = [{
                "name": "text",
                "error": None,
                "stages": [{
                    "scene": "text",
                    "stage": "before-clear",
                    "name": "text-before-clear",
                    "status": "Ok",
                    "reason": None,
                    "baseline": baseline_path,
                    "capture": capture_path,
                    "diff": None,
                    "mismatch": 0.0,
                }],
            }]
            index = wx_smoke.build_artifact_index(scene_results, directory)
            self.assertIn("baselines/text-before-clear.png", index)
            self.assertIn("captures/text-before-clear.png", index)
            self.assertIn("| text | before-clear | Ok", index)

    def test_wait_timeout_exception_is_distinguishable(self):
        proc = FakeProcess(wait_result=subprocess.TimeoutExpired("app", 10))
        with self.assertRaises(subprocess.TimeoutExpired):
            proc.wait(timeout=10)


if __name__ == "__main__":
    unittest.main()
