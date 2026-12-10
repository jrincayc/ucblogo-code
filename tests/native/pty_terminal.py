#!/usr/bin/env python3
"""Run native UCB Logo Unix PTY and redirected-stdio smoke checks."""

from __future__ import annotations

import argparse
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import fcntl
import os
from pathlib import Path
import pty
import select
import signal
import subprocess
import struct
import sys
import termios
import time


DEFAULT_TIMEOUT = 10.0


@dataclass(frozen=True)
class CheckResult:
    """One PTY smoke result for the individual report."""

    name: str
    status: str
    message: str


@dataclass(frozen=True)
class CommandObservation:
    """Captured redirected-command process result."""

    status: int
    stdout: str
    stderr: str
    timed_out: bool


def detect_prompt(output: bytes) -> bool:
    """Return whether PTY output contains a Logo prompt."""
    return b"?" in output


def charmode_enabled(attrs: Sequence[int]) -> bool:
    """Return whether canonical-input mode is disabled."""
    if len(attrs) <= 3:
        return False
    return (attrs[3] & termios.ICANON) == 0


def termios_restored(attrs: Sequence[int]) -> bool:
    """Return whether canonical-input mode has been restored."""
    if len(attrs) <= 3:
        return False
    return (attrs[3] & termios.ICANON) != 0


def make_report_line(name: str, status: str, message: str) -> str:
    """Create one individual PTY report line."""
    del message
    return f"{name}... {status}"


def run_redirected_command(
    command: Sequence[str],
    input_text: str,
    timeout: float = DEFAULT_TIMEOUT,
    environment: Mapping[str, str] | None = None,
) -> CommandObservation:
    """Run a command with argument arrays and redirected standard I/O."""
    try:
        result = subprocess.run(
            list(command),
            input=input_text,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            check=False,
            env=dict(environment) if environment is not None else None,
        )
    except subprocess.TimeoutExpired as error:
        stdout = error.stdout if isinstance(error.stdout, str) else ""
        stderr = error.stderr if isinstance(error.stderr, str) else ""
        return CommandObservation(
            status=-1,
            stdout=stdout,
            stderr=stderr,
            timed_out=True,
        )
    except OSError as error:
        return CommandObservation(
            status=-1,
            stdout="",
            stderr=str(error),
            timed_out=False,
        )
    return CommandObservation(
        status=result.returncode,
        stdout=result.stdout,
        stderr=result.stderr,
        timed_out=False,
    )


def set_controlling_terminal(slave_fd: int) -> None:
    """Set a PTY slave as the controlling terminal for a child process."""
    os.setsid()
    fcntl.ioctl(slave_fd, termios.TIOCSCTTY, 0)


def open_pty_process(
    command: Sequence[str],
    timeout: float,
) -> tuple[int, subprocess.Popen[bytes]]:
    """Open a controlling PTY and start an executable."""
    del timeout
    master_fd, slave_fd = pty.openpty()
    fcntl.ioctl(
        slave_fd,
        termios.TIOCSWINSZ,
        struct.pack("HHHH", 24, 80, 0, 0),
    )

    environment = os.environ.copy()
    executable = Path(command[0]).resolve()
    if "LOGOLIB" not in environment:
        environment["LOGOLIB"] = str(executable.parent / "logolib")
    process = subprocess.Popen(
        list(command),
        stdin=slave_fd,
        stdout=slave_fd,
        stderr=slave_fd,
        close_fds=True,
        env=environment,
        preexec_fn=lambda: set_controlling_terminal(slave_fd),
    )
    os.close(slave_fd)
    return master_fd, process


def read_pty_output(
    master_fd: int,
    process: subprocess.Popen[bytes],
    timeout: float,
    needle: bytes | None = None,
) -> bytes:
    """Read PTY output until a needle, timeout, or process exit."""
    output = bytearray()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        readable, _, _ = select.select([master_fd], [], [], 0.1)
        if not readable:
            if needle is not None and needle in output:
                break
            continue
        try:
            chunk = os.read(master_fd, 4096)
        except OSError:
            break
        if not chunk:
            break
        output.extend(chunk)
        if needle is not None and needle in output:
            break
    return bytes(output)


def terminate_process(
    process: subprocess.Popen[bytes],
) -> None:
    """Terminate a PTY child without using process-name kills."""
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=1)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=1)


def run_prompt_check(
    executable: Path,
    timeout: float,
) -> CheckResult:
    """Verify startup prompt and interactive evaluation."""
    try:
        master_fd, process = open_pty_process(
            [str(executable)],
            timeout,
        )
    except OSError as error:
        return CheckResult(
            "PTY.Prompt",
            "Error",
            f"PTY setup failed: {error}",
        )

    try:
        output = read_pty_output(
            master_fd,
            process,
            timeout,
            b"?",
        )
        if not detect_prompt(output):
            return CheckResult(
                "PTY.Prompt",
                "Failed",
                "interactive prompt was not observed",
            )
        os.write(
            master_fd,
            b'print "PTY_PROMPT_OK"\nbye\n',
        )
        output += read_pty_output(
            master_fd,
            process,
            timeout,
        )
        text = output.decode("utf-8", errors="replace")
        if "PTY_PROMPT_OK" not in text:
            return CheckResult(
                "PTY.Prompt",
                "Failed",
                "Logo prompt accepted no interactive input",
            )
        return CheckResult(
            "PTY.Prompt",
            "Ok",
            "interactive prompt observed",
        )
    except OSError as error:
        return CheckResult(
            "PTY.Prompt",
            "Error",
            f"PTY prompt setup failed: {error}",
        )
    finally:
        terminate_process(process)
        os.close(master_fd)


def run_charmode_check(
    executable: Path,
    timeout: float,
) -> tuple[CheckResult, CheckResult]:
    """Verify charmode entry and termios restoration."""
    try:
        master_fd, process = open_pty_process(
            [str(executable)],
            timeout,
        )
    except OSError as error:
        return (
            CheckResult(
                "PTY.CharMode",
                "Error",
                f"PTY setup failed: {error}",
            ),
            CheckResult(
                "PTY.Termios",
                "Error",
                f"PTY setup failed: {error}",
            ),
        )

    try:
        output = read_pty_output(master_fd, process, timeout, b"?")
        if not detect_prompt(output):
            return (
                CheckResult(
                    "PTY.CharMode",
                    "Failed",
                    "prompt not observed before charmode",
                ),
                CheckResult(
                    "PTY.Termios",
                    "Failed",
                    "termios not verified",
                ),
            )

        os.write(master_fd, b"print readchar\n")
        time.sleep(0.2)
        try:
            charmode_attrs = termios.tcgetattr(master_fd)
        except termios.error as error:
            return (
                CheckResult(
                    "PTY.CharMode",
                    "Error",
                    f"termios read failed: {error}",
                ),
                CheckResult(
                    "PTY.Termios",
                    "Error",
                    f"termios read failed: {error}",
                ),
            )

        charmode_result = CheckResult(
            "PTY.CharMode",
            "Ok" if charmode_enabled(charmode_attrs) else "Failed",
            (
                "canonical mode disabled"
                if charmode_enabled(charmode_attrs)
                else "canonical mode remained enabled"
            ),
        )

        os.write(master_fd, b"X")
        time.sleep(0.2)
        try:
            restored_attrs = termios.tcgetattr(master_fd)
        except termios.error as error:
            termios_result = CheckResult(
                "PTY.Termios",
                "Error",
                f"termios read failed: {error}",
            )
        else:
            termios_result = CheckResult(
                "PTY.Termios",
                "Ok" if termios_restored(restored_attrs) else "Failed",
                (
                    "canonical mode restored"
                    if termios_restored(restored_attrs)
                    else "canonical mode remained disabled"
                ),
            )

        os.write(master_fd, b"\nbye\n")
        read_pty_output(master_fd, process, timeout)
        return charmode_result, termios_result
    except OSError as error:
        return (
            CheckResult(
                "PTY.CharMode",
                "Error",
                f"PTY charmode setup failed: {error}",
            ),
            CheckResult(
                "PTY.Termios",
                "Error",
                f"PTY termios setup failed: {error}",
            ),
        )
    finally:
        terminate_process(process)
        os.close(master_fd)


def run_ctrl_c_check(
    executable: Path,
    timeout: float,
) -> CheckResult:
    """Verify Ctrl-C handling leaves the interpreter usable."""
    try:
        master_fd, process = open_pty_process(
            [str(executable)],
            timeout,
        )
    except OSError as error:
        return CheckResult(
            "PTY.CtrlC",
            "Error",
            f"PTY setup failed: {error}",
        )

    try:
        output = read_pty_output(master_fd, process, timeout, b"?")
        if not detect_prompt(output):
            return CheckResult(
                "PTY.CtrlC",
                "Failed",
                "prompt not observed before Ctrl-C",
            )
        os.write(master_fd, b'forever [print "PTY_LOOP"]\n')
        time.sleep(0.5)
        os.write(master_fd, b"\x03")
        time.sleep(0.2)
        os.write(
            master_fd,
            b'print "PTY_CTRL_C_OK"\nbye\n',
        )
        output += read_pty_output(master_fd, process, timeout)
        text = output.decode("utf-8", errors="replace")
        if process.poll() is not None:
            exit_status = process.returncode
            accepted_statuses = (
                0,
                -signal.SIGINT,
                128 + signal.SIGINT,
            )
            if exit_status in accepted_statuses:
                return CheckResult(
                    "PTY.CtrlC",
                    "Ok",
                    f"interpreter handled Ctrl-C and exited {exit_status}",
                )
            return CheckResult(
                "PTY.CtrlC",
                "Failed",
                f"interpreter exited unexpectedly after Ctrl-C: "
                f"{exit_status}",
            )
        if "PTY_CTRL_C_OK" not in text:
            return CheckResult(
                "PTY.CtrlC",
                "Failed",
                "interpreter did not accept input after Ctrl-C",
            )
        return CheckResult(
            "PTY.CtrlC",
            "Ok",
            "interpreter remained usable after Ctrl-C",
        )
    except OSError as error:
        return CheckResult(
            "PTY.CtrlC",
            "Error",
            f"PTY Ctrl-C setup failed: {error}",
        )
    finally:
        terminate_process(process)
        os.close(master_fd)


def run_redirected_check(
    executable: Path,
    timeout: float,
) -> CheckResult:
    """Verify redirected stdin/stdout without a controlling terminal."""
    environment = os.environ.copy()
    resolved = executable.resolve()
    if "LOGOLIB" not in environment:
        environment["LOGOLIB"] = str(resolved.parent / "logolib")
    observation = run_redirected_command(
        [str(executable)],
        'print "PTY_REDIRECTED_OK"\nbye\n',
        timeout,
        environment,
    )
    if observation.timed_out:
        return CheckResult(
            "PTY.RedirectedStdio",
            "Failed",
            "redirected process timed out",
        )
    if observation.status != 0:
        return CheckResult(
            "PTY.RedirectedStdio",
            "Failed",
            f"redirected process exited {observation.status}",
        )
    if "PTY_REDIRECTED_OK" not in observation.stdout:
        return CheckResult(
            "PTY.RedirectedStdio",
            "Failed",
            "redirected output marker was not observed",
        )
    return CheckResult(
        "PTY.RedirectedStdio",
        "Ok",
        "redirected stdin/stdout process completed",
    )


def write_report(
    report: Path,
    results: Sequence[CheckResult],
) -> bool:
    """Write individual PTY report lines, returning success."""
    if not report.parent.is_dir():
        return False
    text = "\n".join(
        make_report_line(result.name, result.status, result.message)
        for result in results
    )
    try:
        report.write_text(text + "\n", encoding="utf-8")
    except OSError:
        return False
    return True


def build_parser() -> argparse.ArgumentParser:
    """Build the PTY smoke command-line parser."""
    parser = argparse.ArgumentParser(
        description="Run UCB Logo Unix PTY and redirected-stdio smoke checks",
    )
    parser.add_argument("executable", type=Path)
    parser.add_argument(
        "--report",
        type=Path,
        help="write individual PTY result lines",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT,
        help="per-check timeout in seconds",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the PTY smoke and return 0, 1, or setup status 2."""
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as error:
        if isinstance(error.code, int):
            return error.code
        if error.code is None:
            return 0
        return 2

    executable: Path = args.executable
    report: Path | None = args.report
    timeout: float = args.timeout

    if not executable.is_file() or not os.access(executable, os.X_OK):
        setup_results: tuple[CheckResult, ...] = (
            CheckResult(
                "PTY.Setup",
                "Error",
                f"executable missing or not runnable: {executable}",
            ),
        )
        if report is not None:
            if not write_report(report, setup_results):
                print(
                    f"PTY.Setup... Error: report path unwritable: {report}",
                    file=sys.stderr,
                )
        else:
            print(make_report_line(
                setup_results[0].name,
                setup_results[0].status,
                setup_results[0].message,
            ))
        return 2

    if report is not None and not report.parent.is_dir():
        print(
            f"PTY.Setup... Error: report parent missing: {report}",
            file=sys.stderr,
        )
        return 2

    charmode, termios_result = run_charmode_check(
        executable,
        timeout,
    )
    results = (
        run_prompt_check(executable, timeout),
        charmode,
        termios_result,
        run_ctrl_c_check(executable, timeout),
        run_redirected_check(executable, timeout),
    )

    for result in results:
        print(make_report_line(
            result.name,
            result.status,
            result.message,
        ))
        if result.status != "Ok":
            print(f"{result.name}: {result.message}", file=sys.stderr)

    if report is not None:
        if not write_report(report, results):
            print(
                f"PTY.Setup... Error: report path unwritable: {report}",
                file=sys.stderr,
            )
            return 2

    if any(result.status in ("Failed", "Error") for result in results):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
