"""Tests for the native terminal PTY smoke harness."""

from pathlib import Path
import sys
import tempfile
import termios
import unittest

import pty_terminal


class PtyTerminalTests(unittest.TestCase):
    """Verify PTY setup, report, and redirected-stdio helpers."""

    def test_detects_logo_prompt(self) -> None:
        """Recognize a normal prompt with surrounding startup text."""
        output = b"UCB Logo\nWelcome\n? "
        self.assertTrue(pty_terminal.detect_prompt(output))

    def test_rejects_output_without_prompt(self) -> None:
        """Reject PTY output that contains no prompt."""
        self.assertFalse(pty_terminal.detect_prompt(b"UCB Logo startup"))

    def test_charmode_detection(self) -> None:
        """Detect ICANON being disabled in charmode."""
        attrs = [0, 0, 0, termios.ICANON]
        self.assertFalse(pty_terminal.charmode_enabled(attrs))

        raw_attrs = [0, 0, 0, 0]
        self.assertTrue(pty_terminal.charmode_enabled(raw_attrs))

    def test_termios_restoration_detection(self) -> None:
        """Detect cooked mode restoration after charmode."""
        restored = [0, 0, 0, termios.ICANON]
        self.assertTrue(pty_terminal.termios_restored(restored))

        not_restored = [0, 0, 0, 0]
        self.assertFalse(pty_terminal.termios_restored(not_restored))

    def test_report_line_format(self) -> None:
        """Create an exact individual report line."""
        line = pty_terminal.make_report_line(
            "PTY.Prompt",
            "Ok",
            "prompt observed",
        )
        self.assertEqual(
            line,
            "PTY.Prompt... Ok",
        )

    def test_redirected_command_success(self) -> None:
        """Run redirected stdin/stdout through argument arrays."""
        observation = pty_terminal.run_redirected_command(
            [
                sys.executable,
                "-c",
                (
                    "import sys; "
                    "sys.stdout.write('REDIRECTED:' + sys.stdin.read())"
                ),
            ],
            "REDIRECTED_OK",
            timeout=5,
        )
        self.assertFalse(observation.timed_out)
        self.assertEqual(observation.status, 0)
        self.assertIn("REDIRECTED_OK", observation.stdout)

    def test_redirected_command_timeout(self) -> None:
        """Record a timeout without launching a shell."""
        observation = pty_terminal.run_redirected_command(
            [
                sys.executable,
                "-c",
                "import time; time.sleep(2)",
            ],
            "",
            timeout=0.05,
        )
        self.assertTrue(observation.timed_out)

    def test_missing_executable_is_setup_failure(self) -> None:
        """Return setup status and write an individual setup result."""
        with tempfile.TemporaryDirectory() as name:
            executable = Path(name) / "missing-ucblogo"
            report = Path(name) / "pty-results.txt"
            status = pty_terminal.main(
                [str(executable), "--report", str(report)],
            )
            text = report.read_text(encoding="utf-8")

        self.assertEqual(status, 2)
        self.assertIn("PTY.Setup... Error", text)

    def test_report_must_be_writable_setup_failure(self) -> None:
        """Return setup status for an unwritable report target."""
        with tempfile.TemporaryDirectory() as name:
            report = Path(name) / "missing" / "pty-results.txt"
            status = pty_terminal.main(
                [sys.executable, "--report", str(report)],
            )

        self.assertEqual(status, 2)


def suite() -> unittest.TestSuite:
    """Register the PTY smoke test cases explicitly."""
    loader = unittest.TestLoader()
    return loader.loadTestsFromTestCase(PtyTerminalTests)


if __name__ == "__main__":
    unittest.TextTestRunner(verbosity=2).run(suite())
