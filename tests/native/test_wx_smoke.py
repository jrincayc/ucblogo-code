#!/usr/bin/env python3
"""Focused unit tests for the native wx smoke driver.

Unittest classes isolate review concerns and fixtures. The production
``SCENES`` mapping stays declarative because exact scene names and stages are
part of the visual-baseline contract; named functions are added only for shared
behavior. Subprocesses use argument arrays, scene text is repository-owned
static data, and only executable/report paths are accepted as CLI inputs.
"""

import io
import multiprocessing
import os
import re
import signal
import time
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image, ImageGrab

sys.path.insert(0, os.path.dirname(__file__))
import wx_smoke


class FakeProcess:
    def __init__(
        self,
        return_code: int | None = None,
        wait_result: int | Exception = 0,
    ) -> None:
        self.returncode = return_code
        self.wait_result = wait_result
        self.pid = 12345

    def poll(self) -> int | None:
        return self.returncode

    def wait(self, timeout: float | None = None) -> int:
        if isinstance(self.wait_result, Exception):
            raise self.wait_result
        return self.wait_result


class WxSmokeComparisonTests(unittest.TestCase):
    def create_image(
        self,
        directory: str,
        name: str,
        size: tuple[int, int],
        color: tuple[int, int, int],
    ) -> str:
        path = os.path.join(directory, name)
        Image.new("RGB", size, color).save(path)
        return path

    def test_exact_matching_baseline(self) -> None:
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

    def test_same_size_pixel_mismatch(self) -> None:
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
            assert error is not None
            self.assertIn("visual diff changed", error)
            self.assertEqual(ratio, 1.0)
            self.assertTrue(os.path.isfile(diff))

    def test_size_mismatch(self) -> None:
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
            assert error is not None
            self.assertIn("size mismatch", error)
            self.assertIsNone(ratio)

    def test_mode_mismatch(self) -> None:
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
            assert error is not None
            self.assertIn("mode mismatch", error)
            self.assertIsNone(ratio)

    def test_missing_baseline(self) -> None:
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


class WxSmokePathProtocolTests(unittest.TestCase):
    def test_external_values_are_never_shell_or_logo_interpolated(
        self,
    ) -> None:
        source = Path(wx_smoke.__file__).read_text(encoding="utf-8")
        self.assertNotIn("shell=True", source)
        self.assertNotIn("os.system(", source)
        self.assertNotIn('line.format(tmp=tmp)', source)
        for name, stages in wx_smoke.SCENES.items():
            self.assertFalse("/tmp" in name)
            for _label, body in stages:
                for line in body:
                    self.assertNotIn("{tmp}", line)

    def test_build_scene_script_uses_fixed_relative_paths(self) -> None:
        with tempfile.TemporaryDirectory(
            prefix="hostile [path]; & "
        ) as directory:
            root = Path(directory)
            scripts = root / "scripts"
            wx_smoke.prepare_report_directory(root)
            scene = list(wx_smoke.SCENES["fileio"])
            script, markers = wx_smoke.build_scene_script(
                "fileio",
                scene,
                scripts,
                root,
            )
            source = script.read_text(encoding="utf-8")
            self.assertNotIn(str(root), source)
            self.assertIn('openwrite "data.txt', source)
            self.assertTrue(all(marker.parent == root for marker in markers))

    def test_fileio_scene_preserves_literal_marker_output(self) -> None:
        fileio_lines = [
            line
            for _label, body in wx_smoke.SCENES["fileio"]
            for line in body
        ]
        self.assertIn('print "|<&>|', fileio_lines)
        self.assertNotIn("htmlstring-markup.png", wx_smoke.BASELINE_IMAGES)

    def test_acknowledgement_accepts_paths_and_is_atomic_ready(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            scripts = root / "scripts"
            marker = root / "fileio-roundtrip"
            wx_smoke.prepare_report_directory(root)
            wx_smoke.write_acknowledgement(
                marker,
                scripts,
                "fileio-roundtrip",
                False,
            )
            self.assertEqual(
                marker.with_suffix(".ack").read_text(),
                "pending\n",
            )
            wx_smoke.write_acknowledgement(
                marker,
                scripts,
                "fileio-roundtrip",
                True,
            )
            self.assertEqual(marker.with_suffix(".ack").read_text(), "ready\n")
            self.assertFalse(
                marker.with_name(marker.name + ".ack.tmp").exists()
            )

    def test_acknowledgement_rejects_invalid_state_and_stage_name(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            wx_smoke.prepare_report_directory(root)
            scripts = root / "scripts"
            marker = root / "text-before-clear"
            with self.assertRaises(wx_smoke.SmokeProtocolError):
                wx_smoke.write_acknowledgement(
                    marker,
                    scripts,
                    "text/bad",
                    True,
                )

    def test_marker_mirror_is_separate_from_runtime_state(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            scripts = root / "scripts"
            marker = root / "text-before-clear"
            wx_smoke.prepare_report_directory(root)
            wx_smoke.write_acknowledgement(
                marker,
                scripts,
                "text-before-clear",
                False,
            )
            self.assertEqual(
                marker.with_suffix(".ack").read_text(encoding="utf-8"),
                "pending\n",
            )
            mirror = (
                scripts
                / "acknowledgements"
                / "text-before-clear.ack"
            )
            self.assertEqual(mirror.read_text(encoding="utf-8"), "pending\n")
            mirror.write_text("tampered\n", encoding="utf-8")
            self.assertEqual(
                marker.with_suffix(".ack").read_text(encoding="utf-8"),
                "pending\n",
            )

    def test_wait_polling_never_sleeps_past_deadline(self) -> None:
        proc = FakeProcess()
        with mock.patch.object(wx_smoke, "marker_ready", return_value=False):
            with mock.patch.object(
                time,
                "monotonic",
                side_effect=[0.0, 0.995, 1.0],
            ):
                with mock.patch.object(time, "sleep") as sleep:
                    reached, reason = wx_smoke.wait_for_stage_marker(
                        "missing",
                        proc,
                        1.0,
                    )
        self.assertFalse(reached)
        self.assertEqual(reason, "stage marker timeout")
        self.assertTrue(sleep.call_args_list)
        self.assertTrue(
            all(
                call.args[0] <= 0.006
                for call in sleep.call_args_list
            )
        )


class WxSmokeCaptureContractTests(unittest.TestCase):
    def test_capture_uses_xcb_display_and_environment(self) -> None:
        image = Image.new("RGB", (16, 9), (1, 2, 3))
        env = {"XAUTHORITY": "/private/authority"}
        captured: dict[str, str] = {}

        def grab(**kwargs: object) -> Image.Image:
            captured.update(os.environ)
            return image

        with mock.patch.object(ImageGrab, "grab", side_effect=grab) as grabber:
            actual = wx_smoke._capture_once(":91", env)
        grabber.assert_called_once_with(xdisplay=":91")
        self.assertEqual(captured["XAUTHORITY"], "/private/authority")
        self.assertEqual(actual.mode, "RGB")

    def test_capture_failure_is_specific(self) -> None:
        with mock.patch.object(
            ImageGrab,
            "grab",
            side_effect=OSError("XCB unavailable"),
        ):
            with self.assertRaises(wx_smoke.ScreenCaptureError):
                wx_smoke._capture_once(
                    ":91",
                    {"XAUTHORITY": "/private/authority"},
                )

    def test_capture_mode_must_be_rgb(self) -> None:
        image = Image.new("L", (16, 9), 10)
        with mock.patch.object(ImageGrab, "grab", return_value=image):
            actual = wx_smoke._capture_once(":91", {})
        self.assertEqual(actual.mode, "RGB")

    def test_capture_timeout_terminates_child(self) -> None:
        child = mock.Mock()
        child.is_alive.side_effect = [True, True, False]
        child.exitcode = None
        context = mock.Mock()
        context.Process.return_value = child
        with mock.patch.object(
            multiprocessing,
            "get_context",
            return_value=context,
        ):
            with self.assertRaisesRegex(
                wx_smoke.ScreenCaptureError,
                "timed out",
            ):
                wx_smoke.capture(":91", {})
        child.terminate.assert_called_once_with()
        child.kill.assert_called_once_with()

    def test_capture_signal_cleanup_terminates_child(self) -> None:
        child = mock.Mock()
        child.is_alive.side_effect = [True, False]
        child.join.side_effect = [SystemExit(143), None]
        child.exitcode = None
        context = mock.Mock()
        context.Process.return_value = child
        with mock.patch.object(
            multiprocessing,
            "get_context",
            return_value=context,
        ):
            with self.assertRaises(SystemExit):
                wx_smoke.capture(":91", {})
        child.terminate.assert_called_once_with()
        child.kill.assert_not_called()

    def test_changed_pixel_count_avoids_deprecated_getdata(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            actual = root / "actual.png"
            baseline = root / "baseline.png"
            diff = root / "diff.png"
            Image.new("RGB", (2, 1), (255, 0, 0)).save(actual)
            Image.new("RGB", (2, 1), (0, 0, 255)).save(baseline)
            with mock.patch.object(
                Image.Image,
                "getdata",
                side_effect=AssertionError("deprecated path used"),
            ):
                error, ratio = wx_smoke.compare_screenshots(
                    actual,
                    baseline,
                    diff,
                )
        assert error is not None
        self.assertIn("visual diff changed", error)
        self.assertEqual(ratio, 1.0)


class WxSmokeReportTests(unittest.TestCase):
    def test_report_schema_and_failure_rows_are_exact(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            wx_smoke.prepare_report_directory(root)
            scene_results: list[wx_smoke.SceneResult] = [{
                "name": "text",
                "error": "stage timed out",
                "stages": [{
                    "scene": "text",
                    "stage": "before-clear",
                    "name": "text-before-clear",
                    "status": "Failed",
                    "reason": "stage timed out",
                    "baseline": str(
                        root / "baselines" / "text-before-clear.png"
                    ),
                    "capture": str(
                        root
                        / "captures"
                        / "text-before-clear-timeout.png"
                    ),
                    "diff": None,
                    "mismatch": None,
                }],
                "pngs": [],
            }]
            content = wx_smoke.write_results(root, scene_results)
        self.assertIn("scene text ... Failed: stage timed out", content)
        self.assertIn(
            "stage text-before-clear ... Failed: stage timed out",
            content,
        )
        self.assertIn("png: ", content)

    def test_prepare_report_directory_owns_console_log(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            root.mkdir(exist_ok=True)
            console = root / "console.log"
            console.write_text("stale", encoding="utf-8")
            wx_smoke.prepare_report_directory(root)
            self.assertFalse(console.exists())

    def test_report_preparation_rejects_nonregular_output_file(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            wx_smoke.prepare_report_directory(root)
            console = root / "console.log"
            os.mkfifo(console)
            with self.assertRaises(RuntimeError):
                wx_smoke.prepare_report_directory(root)

    def test_report_directory_rejects_symlinked_output_and_subdirectory(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            real_output = root / "real-output"
            real_output.mkdir()
            linked_output = root / "linked-output"
            linked_output.symlink_to(real_output, target_is_directory=True)
            with self.assertRaises(RuntimeError):
                wx_smoke.prepare_report_directory(linked_output)

            output = root / "output"
            output.mkdir()
            linked_baselines = output / "baselines"
            linked_baselines.symlink_to(
                root / "outside",
                target_is_directory=True,
            )
            with self.assertRaises(RuntimeError):
                wx_smoke.prepare_report_directory(output)

            dangling_output = root / "dangling-output"
            dangling_output.mkdir()
            (dangling_output / "console.log").symlink_to(
                root / "missing-console.log"
            )
            with self.assertRaises(RuntimeError):
                wx_smoke.prepare_report_directory(dangling_output)

            dangling_parent = root / "dangling-parent"
            dangling_parent.symlink_to(root / "missing-parent")
            with self.assertRaises(RuntimeError):
                wx_smoke.prepare_report_directory(
                    dangling_parent / "report"
                )

    def test_main_rejects_symlinked_output_before_resolving_it(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            real_output = root / "real-output"
            real_output.mkdir()
            linked_output = root / "linked-output"
            linked_output.symlink_to(real_output, target_is_directory=True)
            executable = root / "ucblogo"
            executable.touch(mode=0o700)
            with mock.patch.object(
                sys,
                "argv",
                ["wx_smoke.py", str(executable), str(linked_output)],
            ), mock.patch.object(
                os,
                "access",
                return_value=True,
            ):
                self.assertEqual(wx_smoke.main(), 2)

    def test_main_normalizes_report_setup_permission_error(self) -> None:
        executable = Path("/tmp/ucblogo")
        with mock.patch.object(
            sys,
            "argv",
            ["wx_smoke.py", str(executable), "/tmp/report"],
        ), mock.patch.object(
            os,
            "access",
            return_value=True,
        ), mock.patch.object(
            wx_smoke,
            "prepare_report_directory",
            side_effect=PermissionError("denied"),
        ):
            self.assertEqual(wx_smoke.main(), 2)

    def test_report_root_replacement_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "report"
            root.mkdir()
            wx_smoke.prepare_report_directory(root)
            moved = Path(directory) / "moved"
            root.rename(moved)
            root.mkdir()
            with self.assertRaises(RuntimeError):
                wx_smoke.copy_baselines(root)

    def test_main_rejects_symlinked_intermediate_component(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            outside = root / "outside"
            outside.mkdir()
            intermediate = root / "intermediate"
            intermediate.symlink_to(outside, target_is_directory=True)
            executable = root / "ucblogo"
            executable.touch(mode=0o700)
            with mock.patch.object(
                sys,
                "argv",
                [
                    "wx_smoke.py",
                    str(executable),
                    str(intermediate / "report"),
                ],
            ), mock.patch.object(
                os,
                "access",
                return_value=True,
            ):
                self.assertEqual(wx_smoke.main(), 2)

    def test_copy_baselines_reports_exact_missing_set(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source"
            output = Path(directory) / "output"
            source.mkdir()
            wx_smoke.prepare_report_directory(output)
            for name in sorted(wx_smoke.BASELINE_IMAGES)[:-1]:
                (source / name).write_bytes(b"png")
            with mock.patch.object(wx_smoke, "BASELINE_DIR", str(source)):
                missing = wx_smoke.copy_baselines(output)
        self.assertEqual(missing, [sorted(wx_smoke.BASELINE_IMAGES)[-1]])

    def test_workflow_uses_python_owned_smoke_setup(self) -> None:
        workflow = (
            Path(__file__).resolve().parents[2]
            / ".github"
            / "workflows"
            / "ci.yaml"
        ).read_text(encoding="utf-8")
        smoke_start = workflow.index("- name: Run wx Smoke Tests")
        smoke_end = workflow.index("- name: Archive Test Results")
        smoke_step = workflow[smoke_start:smoke_end]
        self.assertIn(
            "python3 -u tests/native/wx_smoke.py "
            '"$GITHUB_WORKSPACE/ucblogo" "$TMPDIR"',
            smoke_step,
        )
        for shell_owned in ("mkdir -p", "test -f", "cp --", "| tee"):
            self.assertNotIn(shell_owned, smoke_step)
        expected_unit_tests = """\
        xvfb-run
        -e /dev/stdout
        --auto-servernum
        $GITHUB_WORKSPACE/ucblogo UnitTests.lg
        -
        -f $GITHUB_WORKSPACE/logo-unit-test-results.txt
        -x
"""
        self.assertIn(expected_unit_tests, workflow)
        self.assertIn(
            "awk '/\\.\\.\\./ && ! /Ok$/{print \"::error::\"$0}' "
            "logo-unit-test-results.txt",
            workflow,
        )
        self.assertIn(
            'awk "/\\.\\.\\./ && ! /Ok$/{exit 1}" '
            "logo-unit-test-results.txt",
            workflow,
        )


class WxSmokeLifecycleTests(unittest.TestCase):
    def test_create_xauthority_is_private_and_random(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            authority = Path(directory) / "Xauthority"
            result = mock.Mock(returncode=0, stderr="")
            stdout = io.StringIO()
            stderr = io.StringIO()
            with mock.patch(
                "sys.stdout",
                stdout,
            ), mock.patch(
                "sys.stderr",
                stderr,
            ), mock.patch.object(
                subprocess,
                "run",
                return_value=result,
            ) as run:
                first_cookie = wx_smoke.create_xauthority(
                    authority,
                    ":91",
                    {"HOME": directory},
                )
                second_cookie = wx_smoke.create_xauthority(
                    authority,
                    ":91",
                    {"HOME": directory},
                )
            self.assertRegex(first_cookie, re.compile(r"^[0-9a-f]{32}$"))
            self.assertRegex(second_cookie, re.compile(r"^[0-9a-f]{32}$"))
            self.assertNotEqual(first_cookie, second_cookie)
            self.assertEqual(stat.S_IMODE(authority.stat().st_mode), 0o600)
            commands = [call.args[0] for call in run.call_args_list]
            self.assertTrue(
                all(
                    command[:3] == ["xauth", "-f", str(authority)]
                    for command in commands
                )
            )
            self.assertEqual(
                [command[4:6] for command in commands],
                [
                    [":91", "MIT-MAGIC-COOKIE-1"],
                    [":91", "MIT-MAGIC-COOKIE-1"],
                ],
            )
            self.assertEqual(commands[0][-1], first_cookie)
            self.assertEqual(commands[1][-1], second_cookie)
            combined_output = (
                stdout.getvalue() + stderr.getvalue() + result.stderr
            )
            self.assertNotIn(first_cookie, combined_output)
            self.assertNotIn(second_cookie, combined_output)

    def test_xauthority_failure_is_specific(self) -> None:
        failure = mock.Mock(returncode=1, stderr="bad authority")
        with tempfile.TemporaryDirectory() as directory:
            with mock.patch.object(
                subprocess,
                "run",
                return_value=failure,
            ):
                with self.assertRaises(wx_smoke.XvfbStartError):
                    wx_smoke.create_xauthority(
                        Path(directory) / "Xauthority",
                        ":91",
                        {"HOME": directory},
                    )

    def test_xauthority_rejects_symlink_target(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "authority-target"
            target.touch()
            authority = root / "Xauthority"
            authority.symlink_to(target)
            with self.assertRaises(wx_smoke.XvfbStartError):
                wx_smoke.create_xauthority(
                    authority,
                    ":91",
                    {"HOME": directory},
                )

    def test_xauthority_rejects_nonregular_file(self) -> None:
        with self.assertRaises(wx_smoke.XvfbStartError):
            wx_smoke.create_xauthority(
                Path("/dev/null"),
                ":91",
                {},
            )

    def test_xauthority_rejects_fifo_without_blocking(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            authority = Path(directory) / "Xauthority"
            os.mkfifo(authority)
            with self.assertRaises(wx_smoke.XvfbStartError):
                wx_smoke.create_xauthority(
                    authority,
                    ":91",
                    {"HOME": directory},
                )

    def test_xauthority_rejects_dangling_intermediate_component(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            intermediate = root / "missing-authority-parent"
            intermediate.symlink_to(root / "missing")
            with self.assertRaises(wx_smoke.XvfbStartError):
                wx_smoke.create_xauthority(
                    intermediate / "Xauthority",
                    ":91",
                    {"HOME": directory},
                )

    def test_xauthority_parent_creation_failure_is_specific(self) -> None:
        authority = Path("/cannot-create/Xauthority")
        with mock.patch.object(
            Path,
            "mkdir",
            side_effect=PermissionError("denied"),
        ):
            with self.assertRaises(wx_smoke.XvfbStartError):
                wx_smoke.create_xauthority(
                    authority,
                    ":91",
                    {},
                )

    def test_xauth_process_failure_is_specific(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with mock.patch.object(
                subprocess,
                "run",
                side_effect=FileNotFoundError("xauth"),
            ):
                with self.assertRaises(wx_smoke.XvfbStartError):
                    wx_smoke.create_xauthority(
                        Path(directory) / "Xauthority",
                        ":91",
                        {"HOME": directory},
                    )

    def test_xvfb_log_open_failure_is_specific(self) -> None:
        with mock.patch.object(
            Path,
            "open",
            side_effect=PermissionError("denied"),
        ):
            with self.assertRaises(wx_smoke.XvfbStartError):
                wx_smoke.start_xvfb(
                    Path("/cannot-open/xvfb.log"),
                    Path("/cannot-open/Xauthority"),
                    {},
                )

    def test_start_xvfb_uses_auth_and_propagates_environment(self) -> None:
        process = mock.Mock(pid=123, returncode=None)
        process.poll.return_value = None
        log = mock.MagicMock()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            authority = root / "Xauthority"
            log_path = root / "xvfb.log"
            with mock.patch.object(
                wx_smoke,
                "create_xauthority",
            ), mock.patch.object(
                subprocess,
                "Popen",
                return_value=process,
            ) as popen, mock.patch.object(
                Path,
                "open",
                return_value=log,
            ), mock.patch.object(
                Path,
                "exists",
                side_effect=[False, False, True],
            ):
                actual_process, display, actual_log = wx_smoke.start_xvfb(
                    log_path,
                    authority,
                    {"HOME": directory},
                )
            self.assertIs(actual_process, process)
            self.assertIs(actual_log, log)
            command = popen.call_args.args[0]
            self.assertIn("-auth", command)
            self.assertIn(str(authority), command)
            self.assertIn("-nolisten", command)
            self.assertIn(
                str(authority),
                popen.call_args.kwargs["env"]["XAUTHORITY"],
            )
            self.assertTrue(display.startswith(":"))

    def test_stop_tracks_process_group_and_registry(self) -> None:
        process = mock.Mock(pid=321, returncode=None)
        process.poll.return_value = None
        process.wait.side_effect = [0, 0]
        wx_smoke.ACTIVE_PROCESSES.add(process)
        with mock.patch.object(os, "killpg") as killpg:
            wx_smoke.stop(process)
        killpg.assert_called_once_with(321, signal.SIGTERM)
        self.assertNotIn(process, wx_smoke.ACTIVE_PROCESSES)

    def test_install_signal_handlers_are_owned(self) -> None:
        with mock.patch.object(signal, "signal") as install:
            wx_smoke.install_signal_handlers()
        installed = {call.args[0] for call in install.call_args_list}
        self.assertEqual(
            installed,
            {signal.SIGINT, signal.SIGTERM},
        )

    def test_pr1_scene_and_baseline_contract(self) -> None:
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

    def test_acknowledgement_pending_and_ready(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            scripts_dir = os.path.join(directory, "scripts")
            marker = os.path.join(directory, "marker")
            wx_smoke.prepare_report_directory(directory)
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

    def test_fill_unattempted_stages(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            statuses: list[wx_smoke.StageStatus] = []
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
            assert statuses[0]["reason"] is not None
            self.assertIn("not attempted", statuses[0]["reason"])

    def test_wait_for_process_exit_timeout(self) -> None:
        proc = FakeProcess(wait_result=subprocess.TimeoutExpired("app", 10))
        return_code, reason = wx_smoke.wait_for_process_exit(proc, 10)
        self.assertIsNone(return_code)
        assert reason is not None
        self.assertIn("remained open", reason)

    def test_wait_for_process_exit_status(self) -> None:
        proc = FakeProcess(wait_result=0)
        return_code, reason = wx_smoke.wait_for_process_exit(proc, 10)
        self.assertEqual(return_code, 0)
        self.assertIsNone(reason)

    def test_write_preflight_report(self) -> None:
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

    def test_marker_ready_and_missing_marker(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            marker = os.path.join(directory, "marker")
            self.assertFalse(wx_smoke.marker_ready(marker))
            with open(marker, "w", encoding="utf-8") as marker_file:
                marker_file.write("ready\n")
            self.assertTrue(wx_smoke.marker_ready(marker))

    def test_wait_for_marker_ready(self) -> None:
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

    def test_wait_for_marker_timeout(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            marker = os.path.join(directory, "marker")
            reached, reason = wx_smoke.wait_for_stage_marker(
                marker,
                FakeProcess(),
                0.01,
            )
            self.assertFalse(reached)
            self.assertEqual(reason, "stage marker timeout")

    def test_wait_for_marker_early_process_exit(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            marker = os.path.join(directory, "marker")
            reached, reason = wx_smoke.wait_for_stage_marker(
                marker,
                FakeProcess(return_code=-9),
                0.1,
            )
            self.assertFalse(reached)
            assert reason is not None
            self.assertIn("crashed", reason)

    def test_describe_exit_status(self) -> None:
        self.assertEqual(wx_smoke.describe_exit(0), "exited with status 0")
        self.assertEqual(wx_smoke.describe_exit(7), "exited with status 7")
        self.assertEqual(wx_smoke.describe_exit(-15), "crashed (signal 15)")

    def test_prepare_report_directory_cleans_runtime_only(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            subdirectories = (
                "baselines",
                "captures",
                "diffs",
                "scripts",
                "logs",
            )
            for subdirectory in subdirectories:
                path = os.path.join(directory, subdirectory)
                os.makedirs(path)
                stale = os.path.join(path, "stale.txt")
                with open(stale, "w", encoding="utf-8") as stale_file:
                    stale_file.write("stale")

            wx_smoke.prepare_report_directory(directory)

            for subdirectory in subdirectories:
                stale = os.path.join(directory, subdirectory, "stale.txt")
                self.assertFalse(os.path.exists(stale))

    def test_artifact_index_uses_relative_links(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            baseline = os.path.join(directory, "baselines")
            capture = os.path.join(directory, "captures")
            os.makedirs(baseline)
            os.makedirs(capture)
            baseline_path = os.path.join(baseline, "text-before-clear.png")
            capture_path = os.path.join(capture, "text-before-clear.png")
            Image.new("RGB", (2, 2), (1, 2, 3)).save(baseline_path)
            Image.new("RGB", (2, 2), (1, 2, 3)).save(capture_path)
            wx_smoke.prepare_report_directory(directory)
            Image.new("RGB", (2, 2), (1, 2, 3)).save(baseline_path)
            Image.new("RGB", (2, 2), (1, 2, 3)).save(capture_path)

            scene_results: list[wx_smoke.SceneResult] = [{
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
                "pngs": [capture_path],
            }]
            index = wx_smoke.build_artifact_index(scene_results, directory)
            self.assertIn("baselines/text-before-clear.png", index)
            self.assertIn("captures/text-before-clear.png", index)
            self.assertIn("| text | before-clear | Ok", index)

if __name__ == "__main__":
    unittest.main()
