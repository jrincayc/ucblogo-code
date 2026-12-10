#!/usr/bin/env python3
"""Authenticated Xvfb screenshot smoke test for native wx UCBLogo.

Only the executable and report-directory CLI arguments are externally
supplied. Scene and Logo strings are static repository data, subprocesses use
argument arrays, and no external text is interpolated into shell or Logo
source.
"""

import atexit
import contextlib
import io
import multiprocessing
import os
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import FrameType
from typing import (
    BinaryIO,
    Mapping,
    NoReturn,
    Protocol,
    Sequence,
    TextIO,
    TypedDict,
    cast,
)

from PIL import Image, ImageChops, ImageGrab


SCREEN = "1024x768x24"
FIRST_DISPLAY = 90
START_TIMEOUT = 30.0
STAGE_TIMEOUT = 30.0
EXIT_TIMEOUT = 10.0
SETTLE = 1.0
POLL_INTERVAL = 1.0
CAPTURE_TIMEOUT = 30.0
VISUAL_MISMATCH_TOLERANCE = 0.005
BASELINE_DIR = Path(__file__).resolve().parent / "wx-smoke-baseline"
BASELINE_IMAGES = {
    "text-before-clear.png",
    "text-after-clear.png",
    "graphics-shapes.png",
    "graphics-background.png",
    "fileio-roundtrip.png",
}

# Ack protocol:
# - Python creates the runtime marker as a regular file in the UCBLogo cwd.
# - The PRELUDE writes "ready" to that file after its scene commands complete.
# - Python also creates a ".ack" sibling in a pending state before waiting.
# - Python atomically replaces the runtime ".ack" with "ready" after capture.
# - The report-directory "acknowledgements" copy is diagnostic only; it is
#   never read by UCBLogo or used as the runtime source of truth.
# - A marker timeout, process exit, or malformed marker is reported separately.
PRELUDE = """\
to snap :marker
openwrite :marker
setwrite :marker
print "ready
setwrite []
close :marker
localmake "ackfile word :marker ".ack
localmake "acknowledged "false
repeat 1200 [
if not :acknowledged [
openread :ackfile
setread :ackfile
localmake "acknowledged equalp readword "ready
setread []
close :ackfile
if not :acknowledged [wait 3]
]
]
end
"""

# Keep scenes declarative: the five-stage inventory, names, and baseline set
# are acceptance-contract data. Unit test classes isolate behavior and
# fixtures; named scene functions would duplicate this explicit inventory
# without a practical maintenance benefit.
SCENES = {
    "text": [
        ("before-clear", [
            "print \"|<&> and 'it''s a \"quote\" test|",
            "print [a b c]",
            "show [x y]",
            "print [multi line: first]",
            "print [multi line: second]",
        ]),
        ("after-clear", [
            "cleartext",
            "setcursor [10 5]",
            "print [after setcursor 10 5]",
        ]),
    ],
    "graphics": [
        ("shapes", [
            "fd 100 rt 90 fd 100",
            "setpencolor 4",
            "label [hello]",
            "repeat 36 [fd 10 rt 10]",
        ]),
        ("background", [
            "setbackground 7",
        ]),
    ],
    "fileio": [
        ("roundtrip", [
            "openwrite \"data.txt",
            "setwrite \"data.txt",
            "print \"|<&>|",
            "setwrite []",
            "close \"data.txt",
            "openread \"data.txt",
            "setread \"data.txt",
            "make \"w readword",
            "setread []",
            "close \"data.txt",
            "(print [read back:] :w)",
        ]),
    ],
}

PathInput = str | os.PathLike[str]
StageDefinition = tuple[str, list[str]]


class ManagedProcess(Protocol):
    """Process operations needed by the smoke lifecycle."""

    pid: int
    returncode: int | None

    def poll(self) -> int | None:
        """Return the current status or ``None`` while running."""

    def wait(self, timeout: float | None = None) -> int:
        """Wait for termination."""


class CaptureProcess(Protocol):
    """Multiprocessing child operations used by the capture supervisor."""

    @property
    def exitcode(self) -> int | None:
        """Return the child exit code."""

    def is_alive(self) -> bool:
        """Return whether the capture child is running."""

    def join(self, timeout: float | None = None) -> None:
        """Wait for capture-child exit."""

    def terminate(self) -> None:
        """Request graceful child termination."""

    def kill(self) -> None:
        """Force child termination."""


class StageStatus(TypedDict):
    """Structured state for one captured stage."""

    scene: str
    stage: str
    name: str
    status: str
    reason: str | None
    baseline: str
    capture: str | None
    diff: str | None
    mismatch: float | None


class SceneResult(TypedDict):
    """Structured result for one scene."""

    name: str
    error: str | None
    stages: list[StageStatus]
    pngs: list[str]


ACTIVE_PROCESSES: set[ManagedProcess] = set()
ACTIVE_CAPTURE_PROCESSES: set[CaptureProcess] = set()
ACTIVE_TEMP_DIRS: set[Path] = set()
REPORT_DIRECTORY_IDENTITIES: dict[Path, tuple[int, int]] = {}


class XvfbStartError(RuntimeError):
    """Xvfb could not create an authenticated display."""


class ScreenCaptureError(RuntimeError):
    """Pillow could not capture the requested X display."""


class SmokeProtocolError(RuntimeError):
    """The smoke marker or acknowledgement protocol was invalid."""


class ReportPathError(RuntimeError):
    """A report path, report entry, or prepared report root was unsafe."""


class TeeTextIO(io.TextIOBase):
    """Mirror console text into the report console log."""

    def __init__(self, *streams: TextIO) -> None:
        self.streams = streams

    def write(self, text: str) -> int:
        for stream in self.streams:
            stream.write(text)
        return len(text)

    def flush(self) -> None:
        for stream in self.streams:
            stream.flush()


def _capture_once(display: str, env: Mapping[str, str]) -> Image.Image:
    """Capture a display through Pillow XCB with the intended authority."""
    previous_authority = os.environ.get("XAUTHORITY")
    try:
        authority = env.get("XAUTHORITY")
        if authority:
            os.environ["XAUTHORITY"] = authority
        else:
            os.environ.pop("XAUTHORITY", None)
        image = ImageGrab.grab(xdisplay=display)
        return image if image.mode == "RGB" else image.convert("RGB")
    except OSError as error:
        raise ScreenCaptureError(
            "Pillow XCB capture failed for %s: %s" % (display, error)
        ) from error
    finally:
        if previous_authority is None:
            os.environ.pop("XAUTHORITY", None)
        else:
            os.environ["XAUTHORITY"] = previous_authority


def _capture_worker(
    display: str,
    env: Mapping[str, str],
    output_path: Path,
    error_path: Path,
) -> None:
    """Capture in a child so a hung XCB backend can be terminated."""
    try:
        _capture_once(display, env).save(output_path)
    except Exception as error:
        error_path.write_text(repr(error), encoding="utf-8")


def reject_symlink_components(path: PathInput) -> Path:
    """Return an absolute path after rejecting every symlink component."""
    absolute = Path(os.path.abspath(os.fspath(path)))
    current = Path(absolute.anchor)
    try:
        for component in absolute.parts[1:]:
            current = current / component
            if current.is_symlink():
                raise ReportPathError(
                    "path component must not be a symlink: %s" % current
                )
    except OSError as error:
        raise ReportPathError(
            "could not inspect path components for %s: %s"
            % (absolute, error)
        ) from error
    return absolute


def capture(display: str, env: Mapping[str, str]) -> Image.Image:
    """Capture within a bounded child process and return the RGB image."""
    with tempfile.TemporaryDirectory(prefix="wxsmoke-capture-") as directory:
        root = Path(directory)
        output_path = root / "capture.png"
        error_path = root / "error.txt"
        context = multiprocessing.get_context("fork")
        child = context.Process(
            target=_capture_worker,
            args=(display, dict(env), output_path, error_path),
        )
        child.start()
        ACTIVE_CAPTURE_PROCESSES.add(child)
        try:
            child.join(CAPTURE_TIMEOUT)
            if child.is_alive():
                _stop_capture_child(child)
                raise ScreenCaptureError(
                    "Pillow XCB capture timed out after %.1f seconds"
                    % CAPTURE_TIMEOUT
                )
            if error_path.exists():
                raise ScreenCaptureError(
                    "Pillow XCB capture failed: " + error_path.read_text(
                        encoding="utf-8"
                    )
                )
            if child.exitcode != 0 or not output_path.is_file():
                raise ScreenCaptureError(
                    "Pillow XCB capture child exited with %r"
                    % child.exitcode
                )
            with Image.open(output_path) as captured:
                return captured.copy()
        finally:
            if child.is_alive():
                _stop_capture_child(child)
            ACTIVE_CAPTURE_PROCESSES.discard(child)


def _stop_capture_child(child: CaptureProcess) -> None:
    """Terminate a bounded capture child without assuming process-group IDs."""
    child.terminate()
    child.join(5)
    if child.is_alive():
        child.kill()
        child.join(5)


def compare_screenshots(
    actual_path: PathInput,
    baseline_path: PathInput,
    diff_path: PathInput,
) -> tuple[str | None, float | None]:
    """Require matching RGB size and mode, within the visual pixel tolerance."""
    with Image.open(Path(actual_path)) as actual_image:
        if actual_image.mode != "RGB":
            return (
                "visual diff mode mismatch: actual mode %s"
                % actual_image.mode,
                None,
            )
        actual = actual_image.copy()

    with Image.open(Path(baseline_path)) as baseline_image:
        if baseline_image.mode != "RGB":
            return (
                "visual diff mode mismatch: baseline mode %s"
                % baseline_image.mode,
                None,
            )
        baseline = baseline_image.copy()

    if actual.size != baseline.size:
        return (
            "visual diff size mismatch: %s vs %s"
            % (actual.size, baseline.size),
            None,
        )

    diff = ImageChops.difference(actual, baseline)
    red, green, blue = diff.split()
    difference = ImageChops.lighter(ImageChops.lighter(red, green), blue)
    differing_pixels = sum(difference.histogram()[1:])
    changed_ratio = differing_pixels / (actual.width * actual.height)

    if changed_ratio > VISUAL_MISMATCH_TOLERANCE:
        amplified = diff.point(lambda value: min(255, value * 4))
        amplified.save(Path(diff_path))
        return (
            "visual diff changed %.6f%% of pixels (limit 0.500000%%; see %s)"
            % (changed_ratio * 100, diff_path),
            changed_ratio,
        )
    return None, changed_ratio


def create_xauthority(
    authority_path: Path,
    display: str,
    env: Mapping[str, str],
) -> str:
    """Create a private random MIT-cookie authority entry."""
    try:
        authority_path = reject_symlink_components(authority_path)
    except (OSError, RuntimeError) as error:
        raise XvfbStartError(str(error)) from error
    try:
        authority_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise XvfbStartError(
            "could not create Xauthority parent: %s" % error
        ) from error
    try:
        existing = authority_path.lstat()
    except FileNotFoundError:
        existing = None
    except OSError as error:
        raise XvfbStartError(
            "could not inspect Xauthority: %s" % error
        ) from error
    if existing is not None and not stat.S_ISREG(existing.st_mode):
        raise XvfbStartError(
            "Xauthority must be a private regular file"
        )

    flags = os.O_WRONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    if existing is not None:
        flags |= os.O_TRUNC
    else:
        flags |= os.O_CREAT | os.O_EXCL
    try:
        descriptor = os.open(authority_path, flags, 0o600)
        try:
            file_status = os.fstat(descriptor)
            if not stat.S_ISREG(file_status.st_mode):
                raise XvfbStartError(
                    "Xauthority must be a private regular file"
                )
            os.fchmod(descriptor, 0o600)
        except (OSError, XvfbStartError) as error:
            if isinstance(error, XvfbStartError):
                raise
            raise XvfbStartError(
                "Xauthority must be a private regular file: %s" % error
            ) from error
        finally:
            os.close(descriptor)
    except XvfbStartError:
        raise
    except OSError as error:
        raise XvfbStartError(
            "Xauthority must be a private regular file: %s" % error
        ) from error
    cookie = secrets.token_hex(16)
    try:
        result = subprocess.run(
            [
                "xauth",
                "-f",
                str(authority_path),
                "add",
                display,
                "MIT-MAGIC-COOKIE-1",
                cookie,
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise XvfbStartError(
            "could not run xauth for %s: %s" % (display, error)
        ) from error
    if result.returncode != 0:
        raise XvfbStartError(
            "could not create Xauthority for %s: %s"
            % (display, result.stderr.strip() or "unknown xauth error")
        )
    return cookie


def start_xvfb(
    log_path: PathInput,
    authority_path: Path,
    env: Mapping[str, str],
) -> tuple[subprocess.Popen[bytes], str, BinaryIO]:
    """Start authenticated Xvfb on the first available display."""
    log_path = Path(log_path)
    authority_path = Path(authority_path)
    try:
        log = log_path.open("wb")
    except OSError as error:
        raise XvfbStartError(
            "could not open Xvfb log %s: %s" % (log_path, error)
        ) from error
    for display_number in range(FIRST_DISPLAY, FIRST_DISPLAY + 100):
        display = ":%d" % display_number
        lock_path = Path("/tmp/.X%d-lock" % display_number)
        socket_path = Path("/tmp/.X11-unix/X%d" % display_number)
        if lock_path.exists() or socket_path.exists():
            continue

        create_xauthority(authority_path, display, env)
        display_env = dict(env, XAUTHORITY=str(authority_path))
        try:
            proc = subprocess.Popen(
                [
                    "Xvfb",
                    display,
                    "-screen",
                    "0",
                    SCREEN,
                    "-nolisten",
                    "tcp",
                    "-auth",
                    str(authority_path),
                ],
                env=display_env,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=log,
                start_new_session=True,
            )
        except OSError as error:
            log.close()
            raise XvfbStartError(
                "could not start Xvfb on %s: %s" % (display, error)
            ) from error
        ACTIVE_PROCESSES.add(proc)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and proc.poll() is None:
            if socket_path.exists():
                return proc, display, log
            time.sleep(POLL_INTERVAL)
        stop(proc)
    log.close()
    raise XvfbStartError("could not start authenticated Xvfb")


def stop(proc: ManagedProcess) -> None:
    """Terminate one owned process group with bounded TERM/KILL escalation."""
    if proc.poll() is None:
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(proc.pid, sig)
            except ProcessLookupError:
                break
            try:
                proc.wait(timeout=5)
                break
            except subprocess.TimeoutExpired:
                pass
    try:
        proc.wait(timeout=1)
    except subprocess.TimeoutExpired:
        pass
    ACTIVE_PROCESSES.discard(proc)


@atexit.register
def stop_active_processes() -> None:
    """Best-effort cleanup for task-owned processes and directories."""
    for proc in list(ACTIVE_PROCESSES):
        stop(proc)
    for child in list(ACTIVE_CAPTURE_PROCESSES):
        if child.is_alive():
            _stop_capture_child(child)
        ACTIVE_CAPTURE_PROCESSES.discard(child)
    for directory in list(ACTIVE_TEMP_DIRS):
        shutil.rmtree(directory, ignore_errors=True)
        ACTIVE_TEMP_DIRS.discard(directory)


def exit_on_signal(signum: int, _frame: FrameType | None) -> NoReturn:
    """Turn catchable termination into normal Python cleanup."""
    raise SystemExit(128 + signum)


def install_signal_handlers() -> None:
    """Convert catchable task termination into orderly Python cleanup."""
    signal.signal(signal.SIGINT, exit_on_signal)
    signal.signal(signal.SIGTERM, exit_on_signal)


def marker_ready(path: PathInput) -> bool:
    """Return whether a stage marker contains the ready token."""
    try:
        with open(path, "r", encoding="utf-8") as marker_file:
            return marker_file.read().strip() == "ready"
    except OSError:
        return False


def wait_for_stage_marker(
    marker_path: PathInput,
    proc: ManagedProcess,
    timeout: float,
) -> tuple[bool, str | None]:
    """Wait for a stage marker or a process/timeout failure."""
    deadline = time.monotonic() + timeout
    while not marker_ready(marker_path):
        return_code = proc.poll()
        if return_code is not None:
            return False, "app " + describe_exit(return_code)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False, "stage marker timeout"
        time.sleep(min(POLL_INTERVAL, remaining))
    return True, None


def describe_exit(return_code: int) -> str:
    """Describe a process return code."""
    if return_code < 0:
        return "crashed (signal %d)" % -return_code
    return "exited with status %d" % return_code


def wait_for_process_exit(
    proc: ManagedProcess,
    timeout: float,
) -> tuple[int | None, str | None]:
    """Wait for normal exit and distinguish a process that remains open."""
    try:
        return_code = proc.wait(timeout=timeout)
        return return_code, None
    except subprocess.TimeoutExpired:
        return None, "app remained open after script completion and bye"


def fill_unattempted_stages(
    stage_statuses: list[StageStatus],
    scene_name: str,
    stages: Sequence[StageDefinition],
    start_index: int,
    baselines_dir: PathInput,
    reason: str,
) -> None:
    """Add explicit failed/unattempted rows for later stages."""
    for index in range(start_index, len(stages)):
        label = stages[index][0]
        stage_name = scene_name + "-" + label
        stage_statuses.append({
            "scene": scene_name,
            "stage": label,
            "name": stage_name,
            "status": "Failed",
            "reason": "not attempted: " + reason,
            "baseline": str(Path(baselines_dir) / (stage_name + ".png")),
            "capture": None,
            "diff": None,
            "mismatch": None,
        })


def window_listing(display: str) -> str:
    """Capture a human-readable X window listing for diagnostics."""
    result = subprocess.run(
        ["xwininfo", "-root", "-tree", "-display", display],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    return result.stdout


def prepare_report_directory(outdir: PathInput) -> None:
    """Create a clean runtime report tree without touching source baselines."""
    outdir = reject_symlink_components(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    outdir.chmod(0o700)
    root_status = os.lstat(outdir)
    if (
        not stat.S_ISDIR(root_status.st_mode)
        or root_status.st_uid != os.getuid()
        or stat.S_IMODE(root_status.st_mode) & 0o077
    ):
        raise ReportPathError(
            "report output must be an owner-only private directory: %s"
            % outdir
        )
    REPORT_DIRECTORY_IDENTITIES[outdir] = (
        root_status.st_dev,
        root_status.st_ino,
    )
    subdirectories = ("baselines", "captures", "diffs", "scripts", "logs")
    for name in subdirectories:
        directory = outdir / name
        reject_symlink_components(directory)
        directory.mkdir(parents=True, exist_ok=True)

    acknowledgements_dir = outdir / "scripts" / "acknowledgements"
    reject_symlink_components(acknowledgements_dir)
    acknowledgements_dir.mkdir(parents=True, exist_ok=True)

    for name in subdirectories:
        for entry in (outdir / name).iterdir():
            reject_symlink_components(entry)
            if name == "scripts" and entry == acknowledgements_dir:
                continue
            entry_status = os.lstat(entry)
            if not stat.S_ISREG(entry_status.st_mode):
                raise ReportPathError(
                    "report entry must be a regular file: %s" % entry
                )
            entry.unlink()

    for entry in acknowledgements_dir.iterdir():
        reject_symlink_components(entry)
        entry_status = os.lstat(entry)
        if not stat.S_ISREG(entry_status.st_mode):
            raise ReportPathError(
                "acknowledgement entry must be a regular file: %s"
                % entry
            )
        entry.unlink()

    for name in ("console.log", "results.txt", "artifact-index.md"):
        path = outdir / name
        reject_symlink_components(path)
        if path.exists():
            path_status = os.lstat(path)
            if not stat.S_ISREG(path_status.st_mode):
                raise ReportPathError(
                    "report output must be a regular file: %s" % path
                )
            path.unlink()


def verify_report_directory(outdir: PathInput) -> None:
    """Reject a report root replacement after preparation."""
    root = reject_symlink_components(outdir)
    expected = REPORT_DIRECTORY_IDENTITIES.get(root)
    if expected is None:
        raise ReportPathError("report directory was not prepared: %s" % root)
    current = os.lstat(root)
    if (current.st_dev, current.st_ino) != expected:
        raise ReportPathError(
            "report directory changed after preparation: %s" % root
        )


def copy_baselines(outdir: PathInput) -> list[str]:
    """Copy approved baselines and return exact missing names."""
    verify_report_directory(outdir)
    baselines_dir = Path(outdir) / "baselines"
    missing = []
    for image_name in sorted(BASELINE_IMAGES):
        source = Path(BASELINE_DIR) / image_name
        destination = baselines_dir / image_name
        if source.is_file():
            shutil.copy2(source, destination)
        else:
            missing.append(image_name)
    return missing


def write_acknowledgement(
    marker_path: PathInput,
    scripts_dir: PathInput,
    stage_name: str,
    ready: bool,
) -> None:
    """Write the diagnostic mirror and runtime acknowledgement.

    The ``ready`` runtime acknowledgement is atomically replaced. The mirror
    under the report directory is diagnostic and is never protocol state.
    """
    if not isinstance(ready, bool):
        raise SmokeProtocolError("acknowledgement ready state must be boolean")
    if not stage_name or "/" in stage_name or "\\" in stage_name:
        raise SmokeProtocolError("acknowledgement stage name is invalid")
    verify_report_directory(Path(scripts_dir).parent)
    contents = "ready\n" if ready else "pending\n"
    marker_path = Path(marker_path)
    mirror = (
        Path(scripts_dir)
        / "acknowledgements"
        / (stage_name + ".ack")
    )
    mirror.parent.mkdir(parents=True, exist_ok=True)
    with mirror.open("w", encoding="utf-8") as mirror_file:
        mirror_file.write(contents)

    ack_path = marker_path.with_name(marker_path.name + ".ack")
    if ready:
        temporary = ack_path.with_name(ack_path.name + ".tmp")
        with temporary.open("w", encoding="utf-8") as acknowledgement:
            acknowledgement.write(contents)
        os.replace(temporary, ack_path)
    else:
        with ack_path.open("w", encoding="utf-8") as acknowledgement:
            acknowledgement.write(contents)


def build_scene_script(
    name: str,
    stages: Sequence[StageDefinition],
    scripts_dir: PathInput,
    tmp: PathInput,
) -> tuple[Path, list[Path]]:
    """Build one scene script without absolute temporary paths."""
    tmp = Path(tmp)
    scripts_dir = Path(scripts_dir)
    verify_report_directory(scripts_dir.parent)
    lines = [PRELUDE]
    markers = []
    for label, body in stages:
        marker = tmp / (name + "-" + label)
        markers.append(marker)
        write_acknowledgement(marker, scripts_dir, name + "-" + label, False)
        lines += body
        lines.append("snap \"%s" % marker.name)
    lines += ["wait 60", "bye"]
    script = scripts_dir / (name + ".lg")
    script.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return script, markers


def run_scene(
    exe: PathInput,
    display: str,
    name: str,
    stages: Sequence[StageDefinition],
    outdir: PathInput,
    tmp: PathInput,
    env: Mapping[str, str],
) -> tuple[str | None, list[StageStatus], list[str]]:
    """Run, capture, compare, and report every stage in one scene."""
    outdir = Path(outdir)
    verify_report_directory(outdir)
    tmp = Path(tmp)
    captures_dir = outdir / "captures"
    diffs_dir = outdir / "diffs"
    scripts_dir = outdir / "scripts"
    logs_dir = outdir / "logs"
    baselines_dir = outdir / "baselines"
    script, markers = build_scene_script(name, stages, scripts_dir, tmp)

    log_path = logs_dir / (name + ".log")
    log = log_path.open("w", encoding="utf-8")
    proc = subprocess.Popen(
        [str(exe), str(script)],
        env=dict(env, DISPLAY=display),
        cwd=tmp,
        stdin=subprocess.DEVNULL,
        stdout=log,
        stderr=log,
        start_new_session=True,
    )
    ACTIVE_PROCESSES.add(proc)

    stage_statuses: list[StageStatus] = []
    png_paths: list[str] = []
    scene_errors: list[str] = []

    try:
        for index, ((label, _body), marker) in enumerate(zip(stages, markers)):
            timeout = START_TIMEOUT if index == 0 else STAGE_TIMEOUT
            reached, reason = wait_for_stage_marker(marker, proc, timeout)
            stage_name = name + "-" + label
            if not reached:
                shot = None
                reason = reason or "stage marker was not reached"
                if reason.startswith("app "):
                    detail = "app exited before stage %s: %s" % (label, reason)
                else:
                    shot = captures_dir / (stage_name + "-timeout.png")
                    try:
                        capture(display, env).save(shot)
                        png_paths.append(str(shot))
                    except ScreenCaptureError as capture_error:
                        shot = None
                        detail = (
                            "stage %s marker timeout and capture error: %r"
                            % (label, capture_error)
                        )
                    if shot is not None:
                        detail = "stage %s marker timeout (see %s)" % (
                            label,
                            shot,
                        )
                scene_errors.append(detail)
                stage_statuses.append({
                    "scene": name,
                    "stage": label,
                    "name": stage_name,
                    "status": "Failed",
                    "reason": detail,
                    "baseline": str(baselines_dir / (stage_name + ".png")),
                    "capture": str(shot) if shot else None,
                    "diff": None,
                    "mismatch": None,
                })
                fill_unattempted_stages(
                    stage_statuses,
                    name,
                    stages,
                    index + 1,
                    baselines_dir,
                    detail,
                )
                return "; ".join(scene_errors), stage_statuses, png_paths

            time.sleep(SETTLE)
            try:
                image = capture(display, env)
            except ScreenCaptureError as capture_error:
                detail = "screenshot capture failed at stage %s: %r" % (
                    label,
                    capture_error,
                )
                scene_errors.append(detail)
                stage_statuses.append({
                    "scene": name,
                    "stage": label,
                    "name": stage_name,
                    "status": "Failed",
                    "reason": detail,
                    "baseline": str(baselines_dir / (stage_name + ".png")),
                    "capture": None,
                    "diff": None,
                    "mismatch": None,
                })
                write_acknowledgement(
                    marker,
                    scripts_dir,
                    stage_name,
                    True,
                )
                continue

            capture_path = captures_dir / (stage_name + ".png")
            image.save(capture_path)
            png_paths.append(str(capture_path))
            stage_reason = None
            diff_path = None
            mismatch_ratio = None

            first_pixel = cast(
                tuple[int, int, int],
                image.getpixel((0, 0)),
            )
            reference = Image.new("RGB", image.size, first_pixel)
            if ImageChops.difference(image, reference).getbbox() is None:
                stage_reason = "screenshot %s is a single color" % label

            image_name = stage_name + ".png"
            baseline_path = baselines_dir / image_name
            if stage_reason is None:
                if image_name not in BASELINE_IMAGES:
                    pass
                elif not baseline_path.is_file():
                    stage_reason = (
                        "missing visual baseline: %s" % baseline_path
                    )
                else:
                    diff_path = diffs_dir / (stage_name + "-diff.png")
                    comparison_error, mismatch_ratio = compare_screenshots(
                        capture_path,
                        baseline_path,
                        diff_path,
                    )
                    if comparison_error:
                        stage_reason = comparison_error
                    else:
                        diff_path = None

            if stage_reason:
                scene_errors.append(stage_reason)
                status = "Failed"
            else:
                status = "Ok"

            stage_statuses.append({
                "scene": name,
                "stage": label,
                "name": stage_name,
                "status": status,
                "reason": stage_reason,
                "baseline": str(baseline_path),
                "capture": str(capture_path),
                "diff": str(diff_path) if stage_reason and diff_path else None,
                "mismatch": mismatch_ratio,
            })
            write_acknowledgement(marker, scripts_dir, stage_name, True)

        if proc.poll() is not None:
            return_code = proc.returncode
            assert return_code is not None
            detail = "app exited before bye: " + describe_exit(return_code)
            scene_errors.append(detail)
            return "; ".join(scene_errors), stage_statuses, png_paths

        final_return_code, exit_detail = wait_for_process_exit(
            proc,
            EXIT_TIMEOUT,
        )
        if exit_detail:
            scene_errors.append(exit_detail)
            return "; ".join(scene_errors), stage_statuses, png_paths

        if final_return_code != 0:
            assert final_return_code is not None
            detail = "app " + describe_exit(final_return_code) + " after bye"
            scene_errors.append(detail)

        error_text = "; ".join(scene_errors) if scene_errors else None
        return error_text, stage_statuses, png_paths
    finally:
        stop(proc)
        log.close()


def build_artifact_index(
    scene_results: Sequence[SceneResult],
    outdir: PathInput,
) -> str:
    """Build the relative-link Markdown artifact index."""
    verify_report_directory(outdir)
    lines = [
        "# wx Smoke Artifact Index",
        "",
        "| Scene | Stage | Status | Baseline | Capture | Diff | Mismatch |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for scene_result in scene_results:
        for stage in scene_result["stages"]:
            baseline = stage["baseline"]
            capture = stage["capture"]
            diff = stage["diff"]
            mismatch = stage["mismatch"]
            mismatch_text = (
                "%.6f%%" % (mismatch * 100)
                if mismatch is not None
                else "-"
            )

            baseline_link = "-"
            capture_link = "-"
            diff_link = "-"
            if baseline and os.path.isfile(baseline):
                baseline_link = "[PNG](%s)" % os.path.relpath(baseline, outdir)
            if capture and os.path.isfile(capture):
                capture_link = "[PNG](%s)" % os.path.relpath(capture, outdir)
            if diff and os.path.isfile(diff):
                diff_link = "[PNG](%s)" % os.path.relpath(diff, outdir)

            lines.append(
                "| %s | %s | %s | %s | %s | %s | %s |"
                % (
                    stage["scene"],
                    stage["stage"],
                    stage["status"],
                    baseline_link,
                    capture_link,
                    diff_link,
                    mismatch_text,
                )
            )

    for scene_result in scene_results:
        if scene_result["error"]:
            lines.extend([
                "",
                "## " + scene_result["name"] + " failure",
                "",
                "```text",
                scene_result["error"],
                "```",
            ])

    return "\n".join(lines) + "\n"


def write_results(
    outdir: PathInput,
    scene_results: Sequence[SceneResult],
) -> str:
    """Write and return the stable human-readable result summary."""
    verify_report_directory(outdir)
    lines = []
    for scene_result in scene_results:
        if scene_result["error"]:
            lines.append(
                "scene %s ... Failed: %s"
                % (scene_result["name"], scene_result["error"])
            )
        else:
            lines.append("scene %s ... Ok" % scene_result["name"])
        for stage in scene_result["stages"]:
            if stage["status"] == "Ok":
                lines.append(
                    "stage %s-%s ... Ok"
                    % (stage["scene"], stage["stage"])
                )
            else:
                lines.append(
                    "stage %s-%s ... Failed: %s"
                    % (
                        stage["scene"],
                        stage["stage"],
                        stage["reason"] or "unknown failure",
                    )
                )
    for scene_result in scene_results:
        for stage in scene_result["stages"]:
            if stage["capture"]:
                lines.append("png: " + stage["capture"])

    content = "\n".join(lines) + "\n"
    with (Path(outdir) / "results.txt").open(
        "w",
        encoding="utf-8",
    ) as results_file:
        results_file.write(content)
    return content


def write_preflight_report(outdir: PathInput, reason: str) -> None:
    """Write complete results and index files for a setup failure."""
    outdir = reject_symlink_components(outdir)
    if outdir in REPORT_DIRECTORY_IDENTITIES:
        verify_report_directory(outdir)
    else:
        prepare_report_directory(outdir)
    os.makedirs(outdir, exist_ok=True)
    scene_results: list[SceneResult] = [{
        "name": "preflight",
        "error": reason,
        "stages": [],
        "pngs": [],
    }]
    results_text = write_results(outdir, scene_results)
    index_text = build_artifact_index(scene_results, outdir)
    with (Path(outdir) / "artifact-index.md").open(
        "w",
        encoding="utf-8",
    ) as index_file:
        index_file.write(index_text)
    sys.stdout.write(results_text)
    sys.stdout.flush()


def run_main(exe: Path, outdir: Path) -> int:
    """Run all scenes and preserve diagnostics on every non-SIGKILL exit."""
    tmp: Path | None = None
    xvfb: subprocess.Popen[bytes] | None = None
    xvfb_log: BinaryIO | None = None
    try:
        missing_baselines = copy_baselines(outdir)
        tmp = Path(tempfile.mkdtemp(prefix="wxsmoke"))
        ACTIVE_TEMP_DIRS.add(tmp)
        home = tmp / "home"
        home.mkdir()
        authority_path = tmp / "Xauthority"
        env = dict(
            os.environ,
            HOME=str(home),
            XAUTHORITY=str(authority_path),
        )
        xvfb_log_path = Path(outdir) / "logs" / "xvfb.log"
        xvfb, display, xvfb_log = start_xvfb(
            xvfb_log_path,
            authority_path,
            env,
        )
    except Exception as setup_error:
        reason = "preflight setup failed: %r" % setup_error
        print(reason, file=sys.stderr)
        try:
            write_preflight_report(outdir, reason)
        finally:
            if xvfb is not None:
                stop(xvfb)
            if xvfb_log is not None:
                xvfb_log.close()
            if tmp is not None:
                shutil.rmtree(tmp, ignore_errors=True)
                ACTIVE_TEMP_DIRS.discard(tmp)
        return 2

    print(
        "Xvfb %s pid %d, work dir %s"
        % (display, xvfb.pid, tmp),
        file=sys.stderr,
    )

    assert tmp is not None
    assert xvfb is not None
    assert xvfb_log is not None
    scene_results: list[SceneResult] = []
    failed = bool(missing_baselines)
    try:
        for name, stages in SCENES.items():
            try:
                error, stage_statuses, png_paths = run_scene(
                    exe,
                    display,
                    name,
                    stages,
                    outdir,
                    tmp,
                    env,
                )
            except Exception as error_exception:
                error = "driver error: %r" % error_exception
                stage_statuses = []
                for label, _body in stages:
                    stage_statuses.append({
                        "scene": name,
                        "stage": label,
                        "name": name + "-" + label,
                        "status": "Failed",
                        "reason": "not attempted: " + error,
                        "baseline": str(
                            Path(outdir)
                            / "baselines"
                            / (name + "-" + label + ".png")
                        ),
                        "capture": None,
                        "diff": None,
                        "mismatch": None,
                    })
                png_paths = []
            scene_results.append({
                "name": name,
                "error": error,
                "stages": stage_statuses,
                "pngs": png_paths,
            })
            if error:
                failed = True
    finally:
        stop(xvfb)
        xvfb_log.close()

    if missing_baselines:
        missing_text = ", ".join(sorted(missing_baselines))
        for scene_result in scene_results:
            for stage in scene_result["stages"]:
                if stage["baseline"] and not Path(stage["baseline"]).is_file():
                    stage["status"] = "Failed"
                    original_reason = stage["reason"]
                    if original_reason:
                        if "missing visual baseline" not in original_reason:
                            stage["reason"] = (
                                original_reason + "; missing visual baseline"
                            )
                    else:
                        stage["reason"] = "missing visual baseline"

        missing_error = "missing visual baselines: " + missing_text
        scene_results.insert(0, {
            "name": "preflight",
            "error": missing_error,
            "stages": [],
            "pngs": [],
        })
        print("preflight ... Failed: " + missing_error, file=sys.stderr)

    results_text = write_results(outdir, scene_results)
    sys.stdout.write(results_text)
    sys.stdout.flush()

    index_text = build_artifact_index(scene_results, outdir)
    with (Path(outdir) / "artifact-index.md").open(
        "w",
        encoding="utf-8",
    ) as index_file:
        index_file.write(index_text)

    shutil.rmtree(tmp, ignore_errors=True)
    ACTIVE_TEMP_DIRS.discard(tmp)
    return 1 if failed else 0


def main() -> int:
    """Parse the driver command and own report console capture."""
    install_signal_handlers()
    exe = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("UCBLOGO")
    if not exe or not os.access(exe, os.X_OK):
        print(
            "usage: wx_smoke.py UCBLOGO [OUTDIR]  (or set $UCBLOGO)",
            file=sys.stderr,
        )
        return 2

    exe_path = Path(exe).resolve()
    requested_outdir = (
        Path(sys.argv[2])
        if len(sys.argv) > 2
        else Path("wx-smoke-screens")
    )
    try:
        outdir = reject_symlink_components(requested_outdir)
    except (OSError, RuntimeError) as error:
        print(
            "refusing unsafe report output directory: %s" % error,
            file=sys.stderr,
        )
        return 2
    try:
        prepare_report_directory(outdir)
    except (OSError, RuntimeError) as error:
        print(
            "could not prepare report output directory: %s" % error,
            file=sys.stderr,
        )
        return 2
    verify_report_directory(outdir)
    with (outdir / "console.log").open("w", encoding="utf-8") as console:
        stdout = cast(TextIO, TeeTextIO(sys.stdout, console))
        stderr = cast(TextIO, TeeTextIO(sys.stderr, console))
        with (
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
        ):
            return run_main(exe_path, outdir)


if __name__ == "__main__":
    sys.exit(main())
