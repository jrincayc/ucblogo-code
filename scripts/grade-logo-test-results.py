#!/usr/bin/env python3
"""Grade native UCB Logo unit-test result reports."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from enum import IntEnum
from pathlib import Path


VALID_STATUSES = frozenset({"Ok", "Failed", "Error"})
FAILURE_STATUSES = frozenset({"Failed", "Error"})


class ExitStatus(IntEnum):
    """Exit statuses returned by the native result grader."""

    SUCCESS = 0
    FAILURE = 1
    CLI_ERROR = 2


@dataclass(frozen=True)
class ResultRecord:
    """One individually graded Logo test result."""

    name: str
    status: str
    line_number: int
    path: Path


@dataclass(frozen=True)
class ReportIssue:
    """One setup or malformed-report problem."""

    message: str
    path: Path
    line_number: int | None = None


@dataclass(frozen=True)
class Report:
    """Parsed results and issues for one result file."""

    path: Path
    records: tuple[ResultRecord, ...]
    issues: tuple[ReportIssue, ...]

    @property
    def passed_count(self) -> int:
        """Return the number of Ok records."""
        return sum(record.status == "Ok" for record in self.records)

    @property
    def failed_count(self) -> int:
        """Return the number of Failed records."""
        return sum(record.status == "Failed" for record in self.records)

    @property
    def error_count(self) -> int:
        """Return the number of Error records."""
        return sum(record.status == "Error" for record in self.records)

    @property
    def issue_count(self) -> int:
        """Return the number of report issues."""
        return len(self.issues)


def parse_report(path: Path) -> Report:
    """Parse one result file and distinguish setup from result failures."""
    if not path.is_file():
        return Report(
            path=path,
            records=(),
            issues=(
                ReportIssue(
                    message=f"missing result file: {path}",
                    path=path,
                ),
            ),
        )

    try:
        raw = path.read_bytes()
    except OSError as error:
        detail = error.strerror or str(error)
        return Report(
            path=path,
            records=(),
            issues=(
                ReportIssue(
                    message=f"unable to read result file: {path}: {detail}",
                    path=path,
                ),
            ),
        )

    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as error:
        return Report(
            path=path,
            records=(),
            issues=(
                ReportIssue(
                    message=f"invalid UTF-8 result file: {path}",
                    path=path,
                    line_number=len(raw[: error.start].splitlines()) + 1,
                ),
            ),
        )

    if not text.strip():
        return Report(
            path=path,
            records=(),
            issues=(
                ReportIssue(
                    message=f"empty result file: {path}",
                    path=path,
                ),
            ),
        )

    records: list[ResultRecord] = []
    issues: list[ReportIssue] = []
    for line_number, original in enumerate(text.splitlines(), start=1):
        line = original.strip()
        name_text, separator, status_text = line.partition("...")
        name = name_text.strip()
        status = status_text.strip()

        if not separator:
            if line.startswith(("Tests.", "Test.", "UnitTest.", "UnitTests.")):
                issues.append(
                    ReportIssue(
                        message=f"malformed result line: {line}",
                        path=path,
                        line_number=line_number,
                    )
                )
            else:
                words = line.rsplit(None, 1)
                if len(words) == 2 and (
                    (
                        words[-1] in VALID_STATUSES
                        and ":" not in words[0]
                    )
                    or "." in words[0]
                ):
                    issues.append(
                        ReportIssue(
                            message=f"malformed result line: {line}",
                            path=path,
                            line_number=line_number,
                        )
                    )
            continue

        if not line.startswith("Tests."):
            issues.append(
                ReportIssue(
                    message=f"malformed result line: {line}",
                    path=path,
                    line_number=line_number,
                )
            )
            continue

        if (
            not separator
            or not name.startswith("Tests.")
            or len(name_text) == len("Tests.")
            or any(character.isspace() for character in name_text)
            or not status_text.startswith((" ", "\t"))
        ):
            issues.append(
                ReportIssue(
                    message=f"malformed result line: {line}",
                    path=path,
                    line_number=line_number,
                )
            )
            continue

        if status in VALID_STATUSES:
            records.append(
                ResultRecord(
                    name=name,
                    status=status,
                    line_number=line_number,
                    path=path,
                )
            )
            continue

        status_words = status.split()
        if len(status_words) > 1:
            message = f"malformed result line: {line}"
        elif status_words:
            message = f"unknown status on result line: {line}"
        else:
            message = f"malformed result line: {line}"
        issues.append(
            ReportIssue(
                message=message,
                path=path,
                line_number=line_number,
            )
        )

    if not records and not issues:
        issues.append(
            ReportIssue(
                message=f"no result lines in file: {path}",
                path=path,
            )
        )

    return Report(
        path=path,
        records=tuple(records),
        issues=tuple(issues),
    )


def escape_annotation_text(value: str) -> str:
    """Escape text embedded in a GitHub Actions annotation."""
    return (
        value.replace("%", "%25")
        .replace("\r", "%0D")
        .replace("\n", "%0A")
        .replace(":", "%3A")
        .replace(",", "%2C")
    )


def escape_annotation_property(value: str) -> str:
    """Escape a file or property value in a GitHub Actions annotation."""
    return escape_annotation_text(value).replace(" ", "%20")


def print_github_annotations(reports: Sequence[Report]) -> None:
    """Print individual Failed, Error, and report-issue annotations."""
    for report in reports:
        for record in report.records:
            if record.status not in FAILURE_STATUSES:
                continue
            path = escape_annotation_property(str(record.path))
            message = escape_annotation_text(
                f"{record.name}... {record.status}"
            )
            print(
                f"::error file={path},"
                f"line={record.line_number}::{message}"
            )

        for issue in report.issues:
            path = escape_annotation_property(str(issue.path))
            line_number = issue.line_number or 1
            message = escape_annotation_text(issue.message)
            print(
                f"::error file={path},"
                f"line={line_number}::{message}"
            )


def print_summary(reports: Sequence[Report]) -> None:
    """Print per-file and aggregate individual result counts."""
    passed = sum(report.passed_count for report in reports)
    failed = sum(report.failed_count for report in reports)
    errored = sum(report.error_count for report in reports)
    issues = sum(report.issue_count for report in reports)

    for report in reports:
        print(
            f"{report.path}: "
            f"{report.passed_count} passed, "
            f"{report.failed_count} failed, "
            f"{report.error_count} error"
        )
    print(
        f"Aggregate: {passed} passed, {failed} failed, "
        f"{errored} error, {issues} issue"
    )


def build_parser() -> argparse.ArgumentParser:
    """Build the result grader command-line parser."""
    parser = argparse.ArgumentParser(
        description=(
            "Grade native UCB Logo unit-test result files by "
            "individual Ok, Failed, and Error records."
        )
    )
    parser.add_argument(
        "--github-actions",
        action="store_true",
        help="emit GitHub Actions error annotations",
    )
    parser.add_argument(
        "files",
        nargs="+",
        type=Path,
        help="one or more Logo result files",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> ExitStatus:
    """Run the grader and return a named CLI exit status."""
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as error:
        if error.code is None:
            return ExitStatus.SUCCESS
        if isinstance(error.code, int):
            try:
                return ExitStatus(error.code)
            except ValueError:
                pass
        return ExitStatus.CLI_ERROR

    reports = tuple(parse_report(path) for path in args.files)
    if args.github_actions:
        print_github_annotations(reports)
    print_summary(reports)

    if any(report.issue_count for report in reports):
        return ExitStatus.FAILURE
    if any(
        record.status in FAILURE_STATUSES
        for report in reports
        for record in report.records
    ):
        return ExitStatus.FAILURE
    if not any(report.records for report in reports):
        return ExitStatus.FAILURE
    return ExitStatus.SUCCESS


if __name__ == "__main__":
    sys.exit(main())
