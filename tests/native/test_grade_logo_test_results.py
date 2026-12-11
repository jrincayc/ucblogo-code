"""Tests for the native Logo test-result grader.

These tests cover setup failures, malformed reports, individual statuses,
aggregate exit behavior, and GitHub Actions annotation formatting.
"""

import importlib.util
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from typing import Protocol, Sequence, cast
from unittest.mock import patch


class ResultRecordProtocol(Protocol):
    """Typing contract for one parsed result record."""

    status: str


class ReportIssueProtocol(Protocol):
    """Typing contract for one parsed report issue."""

    message: str
    line_number: int | None


class ReportProtocol(Protocol):
    """Typing contract for a parsed Logo result report."""

    records: tuple[ResultRecordProtocol, ...]
    issues: tuple[ReportIssueProtocol, ...]
    passed_count: int
    failed_count: int
    error_count: int
    issue_count: int


class ExitStatusProtocol(Protocol):
    """Typing contract for the grader exit-status enum."""

    SUCCESS: int
    FAILURE: int
    CLI_ERROR: int


class GraderModuleProtocol(Protocol):
    """Typing contract for the dynamic grader module import."""

    ExitStatus: ExitStatusProtocol

    def main(self, argv: Sequence[str] | None = None) -> int:
        """Return the grader command status."""

    def parse_report(self, path: Path) -> ReportProtocol:
        """Parse one Logo result report."""


ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "grade-logo-test-results.py"
SPEC = importlib.util.spec_from_file_location(
    "grade_logo_test_results",
    SCRIPT,
)
if SPEC is None or SPEC.loader is None:
    raise RuntimeError("unable to load grade-logo-test-results.py")
MODULE = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)
GRADER = cast(GraderModuleProtocol, MODULE)
main = GRADER.main
parse_report = GRADER.parse_report
ExitStatus = GRADER.ExitStatus


class GradeLogoTestResultsTests(unittest.TestCase):
    """Verify grading behavior independently of native Logo builds."""

    def write_report(self, directory: Path, text: str) -> Path:
        """Write one report and return its path."""
        path = directory / "logo-unit-test-results.txt"
        path.write_text(text, encoding="utf-8", newline="")
        return path

    def test_exit_status_enum_is_defined(self) -> None:
        """Expose meaningful names for the grader CLI exit statuses."""
        self.assertEqual(ExitStatus.SUCCESS, 0)
        self.assertEqual(ExitStatus.FAILURE, 1)
        self.assertEqual(ExitStatus.CLI_ERROR, 2)

    def test_parses_ok_failed_and_error(self) -> None:
        """Recognize the three exact Logo result statuses."""
        with tempfile.TemporaryDirectory() as name:
            path = self.write_report(
                Path(name),
                (
                    "Tests.Pass... Ok\n"
                    "Tests.Fail... Failed\n"
                    "Tests.Broken... Error\n"
                ),
            )
            report = parse_report(path)

        self.assertEqual(report.passed_count, 1)
        self.assertEqual(report.failed_count, 1)
        self.assertEqual(report.error_count, 1)
        self.assertEqual(report.issue_count, 0)
        self.assertEqual(
            [record.status for record in report.records],
            ["Ok", "Failed", "Error"],
        )

    def test_ignores_non_result_header_and_completion_text(self) -> None:
        """Ignore text that does not contain an exact result record."""
        with tempfile.TemporaryDirectory() as name:
            path = self.write_report(
                Path(name),
                (
                    "Logo Unit Tests\n"
                    "Tests.Pass... Ok\n"
                    "All tests complete\n"
                ),
            )
            report = parse_report(path)

        self.assertEqual(report.passed_count, 1)
        self.assertEqual(report.issue_count, 0)

    def test_rejects_unknown_status(self) -> None:
        """Reject an ellipsis line with an unknown status."""
        with tempfile.TemporaryDirectory() as name:
            path = self.write_report(
                Path(name),
                "Tests.Unknown... XFail\n",
            )
            report = parse_report(path)

        self.assertEqual(report.issue_count, 1)
        self.assertIn("unknown status", report.issues[0].message.casefold())

    def test_rejects_malformed_status_line(self) -> None:
        """Reject extra statuses or text on one result line."""
        with tempfile.TemporaryDirectory() as name:
            path = self.write_report(
                Path(name),
                "Tests.Mixed... Failed Error\n",
            )
            report = parse_report(path)

        self.assertEqual(report.issue_count, 1)
        self.assertIn("malformed", report.issues[0].message.casefold())

    def test_rejects_malformed_test_prefixes(self) -> None:
        """Reject records with wrong test prefixes."""
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            for status in ("Ok", "Failed", "Error"):
                path = self.write_report(
                    directory,
                    (
                        "Tests.Valid... Ok\n"
                        f"Test.Typo... {status}\n"
                    ),
                )
                report = parse_report(path)

                self.assertEqual(report.passed_count, 1)
                self.assertEqual(report.issue_count, 1)
                self.assertIn(
                    "malformed",
                    report.issues[0].message.casefold(),
                )
                self.assertEqual(
                    main([str(path)]),
                    ExitStatus.FAILURE,
                )

    def test_rejects_arbitrary_prefixes_with_known_statuses(self) -> None:
        """Reject result-like lines regardless of their test prefix."""
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            for status in ("Ok", "Failed", "Error"):
                path = self.write_report(
                    directory,
                    (
                        "Tests.Valid... Ok\n"
                        f"Typo.Corrupt... {status}\n"
                    ),
                )
                report = parse_report(path)

                self.assertEqual(report.passed_count, 1)
                self.assertEqual(report.issue_count, 1)
                self.assertIn(
                    "malformed",
                    report.issues[0].message.casefold(),
                )
                self.assertEqual(
                    main([str(path)]),
                    ExitStatus.FAILURE,
                )

    def test_rejects_arbitrary_prefix_with_missing_status(self) -> None:
        """Reject arbitrary ellipsis prefixes even without a status."""
        with tempfile.TemporaryDirectory() as name:
            for suffix in ("", "   "):
                path = self.write_report(
                    Path(name),
                    (
                        "Tests.Valid... Ok\n"
                        f"Typo.Corrupt...{suffix}\n"
                    ),
                )
                report = parse_report(path)

                self.assertEqual(report.passed_count, 1)
                self.assertEqual(report.issue_count, 1)
                self.assertIn(
                    "malformed",
                    report.issues[0].message.casefold(),
                )
                self.assertEqual(
                    main([str(path)]),
                    ExitStatus.FAILURE,
                )

    def test_rejects_malformed_spacing_and_missing_ellipsis(self) -> None:
        """Reject spacing and separator variants that never match exactly."""
        cases = (
            "Tests.Valid   ... Ok",
            "Tests.Valid ... Ok",
            "Tests.Valid...Ok",
            "Typo.Corrupt Ok",
            "Typo.Corrupt.. Ok",
        )
        with tempfile.TemporaryDirectory() as name:
            for malformed in cases:
                path = self.write_report(
                    Path(name),
                    (
                        "Tests.Valid... Ok\n"
                        f"{malformed}\n"
                    ),
                )
                report = parse_report(path)

                self.assertEqual(report.passed_count, 1)
                self.assertEqual(report.issue_count, 1)
                self.assertIn(
                    "malformed",
                    report.issues[0].message.casefold(),
                )
                self.assertEqual(
                    main([str(path)]),
                    ExitStatus.FAILURE,
                )

    def test_rejects_test_line_missing_ellipsis(self) -> None:
        """Reject a test-like line that lacks the ellipsis separator."""
        with tempfile.TemporaryDirectory() as name:
            path = self.write_report(
                Path(name),
                "Tests.Pass Ok\n",
            )
            report = parse_report(path)

        self.assertEqual(report.issue_count, 1)
        self.assertIn("malformed", report.issues[0].message.casefold())

    def test_rejects_test_line_missing_name(self) -> None:
        """Reject a result line whose test name is empty."""
        with tempfile.TemporaryDirectory() as name:
            path = self.write_report(
                Path(name),
                "Tests... Ok\n",
            )
            report = parse_report(path)

        self.assertEqual(report.issue_count, 1)
        self.assertIn("malformed", report.issues[0].message.casefold())

    def test_rejects_missing_report(self) -> None:
        """Report a missing result file as setup failure."""
        with tempfile.TemporaryDirectory() as name:
            missing = Path(name) / "missing.txt"
            report = parse_report(missing)

        self.assertEqual(report.issue_count, 1)
        self.assertIn("missing", report.issues[0].message.casefold())

    def test_rejects_empty_report(self) -> None:
        """Report an empty result file as setup failure."""
        with tempfile.TemporaryDirectory() as name:
            path = self.write_report(Path(name), "")
            report = parse_report(path)

        self.assertEqual(report.issue_count, 1)
        self.assertIn("empty", report.issues[0].message.casefold())

    def test_rejects_no_result_lines(self) -> None:
        """Reject nonempty text that contains no usable results."""
        with tempfile.TemporaryDirectory() as name:
            path = self.write_report(
                Path(name),
                "Logo Unit Tests\nAll tests complete\n",
            )
            report = parse_report(path)

        self.assertEqual(report.issue_count, 1)
        self.assertIn("no result", report.issues[0].message.casefold())

    def test_rejects_invalid_utf8(self) -> None:
        """Reject reports that cannot be decoded as UTF-8."""
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / "logo-unit-test-results.txt"
            path.write_bytes(b"Tests.Pass... Ok\n\xff")
            report = parse_report(path)

        self.assertEqual(report.issue_count, 1)
        self.assertIn("utf-8", report.issues[0].message.casefold())
        self.assertEqual(report.issues[0].line_number, 2)

    def test_rejects_unreadable_report(self) -> None:
        """Report filesystem read failures as setup failures."""
        with tempfile.TemporaryDirectory() as name:
            path = self.write_report(
                Path(name),
                "Tests.Pass... Ok\n",
            )
            with patch.object(
                Path,
                "read_bytes",
                side_effect=OSError("permission denied"),
            ):
                report = parse_report(path)

        self.assertEqual(report.issue_count, 1)
        self.assertIn("unable to read", report.issues[0].message.casefold())

    def test_normalizes_crlf_and_whitespace(self) -> None:
        """Trim line whitespace and accept CRLF report files."""
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / "logo-unit-test-results.txt"
            path.write_bytes(
                b"  Tests.Pass... Ok  \r\n"
                b"Tests.Fail... Failed\r\n"
            )
            report = parse_report(path)

        self.assertEqual(report.passed_count, 1)
        self.assertEqual(report.failed_count, 1)
        self.assertEqual(report.issue_count, 0)

    def test_multiline_expected_error_not_a_status(self) -> None:
        """Do not reinterpret ordinary multiline expected-error text."""
        with tempfile.TemporaryDirectory() as name:
            path = self.write_report(
                Path(name),
                (
                    "Tests.Multiline... Ok\n"
                    "Expected error text: Failed\n"
                    "Expected line two: Error\n"
                ),
            )
            report = parse_report(path)

        self.assertEqual(report.passed_count, 1)
        self.assertEqual(report.issue_count, 0)

    def test_all_ok_exit_status_is_zero(self) -> None:
        """Return 0 only when every result is Ok."""
        with tempfile.TemporaryDirectory() as name:
            path = self.write_report(
                Path(name),
                "Tests.One... Ok\nTests.Two... Ok\n",
            )
            self.assertEqual(main([str(path)]), ExitStatus.SUCCESS)

    def test_failed_error_and_mixed_reports_fail(self) -> None:
        """Return 1 for Failed, Error, and mixed reports."""
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            cases = (
                "Tests.One... Failed\n",
                "Tests.One... Error\n",
                "Tests.One... Ok\nTests.Two... Failed\n",
            )
            for text in cases:
                path = self.write_report(directory, text)
                self.assertEqual(main([str(path)]), ExitStatus.FAILURE)

    def test_missing_empty_and_malformed_reports_fail(self) -> None:
        """Return 1 for setup and malformed report failures."""
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            missing = directory / "missing.txt"
            empty = self.write_report(directory, "")
            malformed = self.write_report(
                directory,
                "Tests.Bad... Unknown\n",
            )

            self.assertEqual(main([str(missing)]), ExitStatus.FAILURE)
            self.assertEqual(main([str(empty)]), ExitStatus.FAILURE)
            self.assertEqual(main([str(malformed)]), ExitStatus.FAILURE)

    def test_aggregate_multiple_files(self) -> None:
        """Aggregate pass/failure across multiple result files."""
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            first = self.write_report(
                directory,
                "Tests.One... Ok\n",
            )
            second = directory / "second.txt"
            second.write_text(
                "Tests.Two... Ok\n",
                encoding="utf-8",
                newline="",
            )

            self.assertEqual(
                main([str(first), str(second)]),
                ExitStatus.SUCCESS,
            )

    def test_cli_misuse_returns_two(self) -> None:
        """Return 2 for CLI misuse and unknown arguments."""
        self.assertEqual(main([]), ExitStatus.CLI_ERROR)
        self.assertEqual(
            main(["--not-a-real-option"]),
            ExitStatus.CLI_ERROR,
        )

    def test_github_actions_annotations(self) -> None:
        """Emit an error annotation for Failed and Error records."""
        with tempfile.TemporaryDirectory() as name:
            path = self.write_report(
                Path(name),
                "Tests.Fail... Failed\nTests.Broken... Error\n",
            )
            output = StringIO()
            with redirect_stdout(output):
                status = main(["--github-actions", str(path)])

        self.assertEqual(status, ExitStatus.FAILURE)
        text = output.getvalue()
        self.assertIn("::error file=", text)
        self.assertIn("Tests.Fail... Failed", text)
        self.assertIn("Tests.Broken... Error", text)

    def test_github_actions_issue_annotation(self) -> None:
        """Emit an error annotation for a setup or malformed-report issue."""
        with tempfile.TemporaryDirectory() as name:
            path = self.write_report(Path(name), "")
            output = StringIO()
            with redirect_stdout(output):
                status = main(["--github-actions", str(path)])

        self.assertEqual(status, ExitStatus.FAILURE)
        text = output.getvalue()
        self.assertIn("::error file=", text)
        self.assertIn("empty result file", text)


def suite() -> unittest.TestSuite:
    """Register the grader test cases explicitly."""
    loader = unittest.TestLoader()
    return loader.loadTestsFromTestCase(GradeLogoTestResultsTests)


if __name__ == "__main__":
    unittest.TextTestRunner(verbosity=2).run(suite())
