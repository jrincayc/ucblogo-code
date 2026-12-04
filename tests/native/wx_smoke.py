#!/usr/bin/env python3
"""Xvfb screenshot smoke test for the native wx build of UCB Logo."""

import os
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import time

from PIL import Image, ImageChops


SCREEN = "1024x768x24"
FIRST_DISPLAY = 90
START_TIMEOUT = 30.0
STAGE_TIMEOUT = 30.0
EXIT_TIMEOUT = 10.0
SETTLE = 1.0
BASELINE_DIR = os.path.join(os.path.dirname(__file__), "wx-smoke-baseline")
BASELINE_IMAGES = {
    "text-before-clear.png",
    "text-after-clear.png",
    "graphics-shapes.png",
    "graphics-background.png",
    "fileio-roundtrip.png",
}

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
            "openwrite \"{tmp}/data.txt",
            "setwrite \"{tmp}/data.txt",
            "print \"|<&>|",
            "setwrite []",
            "close \"{tmp}/data.txt",
            "openread \"{tmp}/data.txt",
            "setread \"{tmp}/data.txt",
            "make \"w readword",
            "setread []",
            "close \"{tmp}/data.txt",
            "(print [read back:] :w)",
        ]),
    ],
}


def xwd_to_image(data):
    """Decode a 24/32-bpp ZPixmap xwd dump as an RGB Pillow image."""
    (hsize, _ver, _fmt, _depth, w, h, _xoff, byte_order, _bu, _bbo, _bp, bpp,
     bpl, _vclass, rmask, gmask, bmask, _bprgb, _cmapn, ncolors,
     *_rest) = struct.unpack(">25I", data[:100])
    if bpp not in (24, 32) or (rmask, gmask, bmask) != (0xFF0000, 0xFF00, 0xFF):
        raise ValueError(
            "unsupported xwd layout bpp=%d masks=%x/%x/%x"
            % (bpp, rmask, gmask, bmask)
        )
    start = hsize + ncolors * 12
    mode = {
        (24, 0): "BGR",
        (24, 1): "RGB",
        (32, 0): "BGRX",
        (32, 1): "XRGB",
    }[(bpp, byte_order)]
    return Image.frombytes(
        "RGB",
        (w, h),
        data[start:start + h * bpl],
        "raw",
        mode,
        bpl,
        1,
    )


def capture(display):
    result = subprocess.run(
        ["xwd", "-root", "-silent", "-display", display],
        capture_output=True,
        timeout=30,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(
            "xwd failed: " + result.stderr.decode(errors="replace")
        )
    return xwd_to_image(result.stdout)


def compare_screenshots(actual_path, baseline_path, diff_path):
    """Require exact RGB size, mode, and pixel data."""
    with Image.open(actual_path) as actual_image:
        if actual_image.mode != "RGB":
            return "visual diff mode mismatch: actual mode %s" % actual_image.mode, None
        actual = actual_image.copy()

    with Image.open(baseline_path) as baseline_image:
        if baseline_image.mode != "RGB":
            return "visual diff mode mismatch: baseline mode %s" % baseline_image.mode, None
        baseline = baseline_image.copy()

    if actual.size != baseline.size:
        return (
            "visual diff size mismatch: %s vs %s"
            % (actual.size, baseline.size),
            None,
        )

    diff = ImageChops.difference(actual, baseline)
    differing_pixels = sum(
        1
        for pixel in diff.getdata()
        if pixel != (0, 0, 0)
    )
    changed_ratio = differing_pixels / (actual.width * actual.height)

    if differing_pixels:
        amplified = diff.point(lambda value: min(255, value * 4))
        amplified.save(diff_path)
        return (
            "visual diff changed %.6f%% of pixels (limit 0.000000%%; see %s)"
            % (changed_ratio * 100, diff_path),
            changed_ratio,
        )
    return None, changed_ratio


def start_xvfb(log_path):
    for display_number in range(FIRST_DISPLAY, FIRST_DISPLAY + 100):
        lock_path = "/tmp/.X%d-lock" % display_number
        socket_path = "/tmp/.X11-unix/X%d" % display_number
        if os.path.exists(lock_path) or os.path.exists(socket_path):
            continue

        log = open(log_path, "wb")
        proc = subprocess.Popen(
            [
                "Xvfb",
                ":%d" % display_number,
                "-screen",
                "0",
                SCREEN,
                "-nolisten",
                "tcp",
            ],
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            start_new_session=True,
        )
        deadline = time.time() + 10
        while time.time() < deadline and proc.poll() is None:
            if os.path.exists(socket_path):
                return proc, ":%d" % display_number, log
            time.sleep(0.1)
        stop(proc)
        log.close()
    raise RuntimeError("could not start Xvfb")


def stop(proc):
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


def marker_ready(path):
    try:
        with open(path, "r", encoding="utf-8") as marker_file:
            return marker_file.read().strip() == "ready"
    except OSError:
        return False


def wait_for_stage_marker(marker_path, proc, timeout):
    deadline = time.time() + timeout
    while not marker_ready(marker_path):
        return_code = proc.poll()
        if return_code is not None:
            return False, "app " + describe_exit(return_code)
        if time.time() > deadline:
            return False, "stage marker timeout"
        time.sleep(0.1)
    return True, None


def describe_exit(return_code):
    if return_code < 0:
        return "crashed (signal %d)" % -return_code
    return "exited with status %d" % return_code


def wait_for_process_exit(proc, timeout):
    try:
        return_code = proc.wait(timeout=timeout)
        return return_code, None
    except subprocess.TimeoutExpired:
        return None, "app remained open after script completion and bye"


def fill_unattempted_stages(
    stage_statuses,
    scene_name,
    stages,
    start_index,
    baselines_dir,
    reason,
):
    for index in range(start_index, len(stages)):
        label = stages[index][0]
        stage_name = scene_name + "-" + label
        stage_statuses.append({
            "scene": scene_name,
            "stage": label,
            "name": stage_name,
            "status": "Failed",
            "reason": "not attempted: " + reason,
            "baseline": os.path.join(
                baselines_dir,
                stage_name + ".png",
            ),
            "capture": None,
            "diff": None,
            "mismatch": None,
        })


def window_listing(display):
    result = subprocess.run(
        ["xwininfo", "-root", "-tree", "-display", display],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    return result.stdout


def prepare_report_directory(outdir):
    subdirectories = ("baselines", "captures", "diffs", "scripts", "logs")
    for name in subdirectories:
        os.makedirs(os.path.join(outdir, name), exist_ok=True)

    acknowledgements_dir = os.path.join(
        outdir,
        "scripts",
        "acknowledgements",
    )
    os.makedirs(acknowledgements_dir, exist_ok=True)

    for name in subdirectories:
        directory = os.path.join(outdir, name)
        if name in ("baselines", "captures", "diffs", "scripts", "logs"):
            for entry in os.listdir(directory):
                path = os.path.join(directory, entry)
                if os.path.isfile(path):
                    os.unlink(path)

    for entry in os.listdir(acknowledgements_dir):
        path = os.path.join(acknowledgements_dir, entry)
        if os.path.isfile(path):
            os.unlink(path)

    for name in ("results.txt", "artifact-index.md"):
        path = os.path.join(outdir, name)
        if os.path.isfile(path):
            os.unlink(path)


def copy_baselines(outdir):
    baselines_dir = os.path.join(outdir, "baselines")
    missing = []
    for image_name in sorted(BASELINE_IMAGES):
        source = os.path.join(BASELINE_DIR, image_name)
        destination = os.path.join(baselines_dir, image_name)
        if os.path.isfile(source):
            shutil.copy2(source, destination)
        else:
            missing.append(image_name)
    return missing


def write_acknowledgement(marker_path, scripts_dir, stage_name, ready):
    contents = "ready\n" if ready else "pending\n"
    mirror = os.path.join(
        scripts_dir,
        "acknowledgements",
        stage_name + ".ack",
    )
    os.makedirs(os.path.dirname(mirror), exist_ok=True)
    with open(mirror, "w", encoding="utf-8") as mirror_file:
        mirror_file.write(contents)

    ack_path = marker_path + ".ack"
    if ready:
        temporary = ack_path + ".tmp"
        with open(temporary, "w", encoding="utf-8") as acknowledgement:
            acknowledgement.write(contents)
        os.replace(temporary, ack_path)
    else:
        with open(ack_path, "w", encoding="utf-8") as acknowledgement:
            acknowledgement.write(contents)


def run_scene(exe, display, name, stages, outdir, tmp, env):
    captures_dir = os.path.join(outdir, "captures")
    diffs_dir = os.path.join(outdir, "diffs")
    scripts_dir = os.path.join(outdir, "scripts")
    logs_dir = os.path.join(outdir, "logs")
    baselines_dir = os.path.join(outdir, "baselines")

    lines = [PRELUDE]
    markers = []
    for label, body in stages:
        marker = os.path.join(tmp, name + "-" + label)
        markers.append(marker)
        write_acknowledgement(marker, scripts_dir, name + "-" + label, False)
        lines += [line.format(tmp=tmp) for line in body]
        lines.append("snap \"%s" % marker)
    lines += ["wait 60", "bye"]

    script = os.path.join(scripts_dir, name + ".lg")
    with open(script, "w", encoding="utf-8") as script_file:
        script_file.write("\n".join(lines) + "\n")

    log_path = os.path.join(logs_dir, name + ".log")
    log = open(log_path, "w", encoding="utf-8")
    proc = subprocess.Popen(
        [exe, script],
        env=dict(env, DISPLAY=display),
        stdin=subprocess.DEVNULL,
        stdout=log,
        stderr=log,
        start_new_session=True,
    )

    stage_statuses = []
    png_paths = []
    scene_errors = []

    try:
        for index, ((label, _body), marker) in enumerate(zip(stages, markers)):
            timeout = START_TIMEOUT if index == 0 else STAGE_TIMEOUT
            reached, reason = wait_for_stage_marker(marker, proc, timeout)
            stage_name = name + "-" + label
            if not reached:
                if reason.startswith("app "):
                    detail = "app exited before stage %s: %s" % (label, reason)
                else:
                    shot = os.path.join(
                        captures_dir,
                        stage_name + "-timeout.png",
                    )
                    try:
                        capture(display).save(shot)
                        png_paths.append(shot)
                    except Exception as capture_error:
                        shot = None
                        detail = "stage %s marker timeout and capture error: %r" % (
                            label,
                            capture_error,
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
                    "baseline": os.path.join(
                        baselines_dir,
                        stage_name + ".png",
                    ),
                    "capture": shot if "shot" in locals() else None,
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
                image = capture(display)
            except Exception as capture_error:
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
                    "baseline": os.path.join(
                        baselines_dir,
                        stage_name + ".png",
                    ),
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

            capture_path = os.path.join(
                captures_dir,
                stage_name + ".png",
            )
            image.save(capture_path)
            png_paths.append(capture_path)
            stage_reason = None
            diff_path = None
            mismatch_ratio = None

            extrema = image.getextrema()
            if all(low == high for low, high in extrema):
                stage_reason = "screenshot %s is a single color" % label

            image_name = stage_name + ".png"
            baseline_path = os.path.join(baselines_dir, image_name)
            if stage_reason is None:
                if image_name not in BASELINE_IMAGES:
                    pass
                elif not os.path.isfile(baseline_path):
                    stage_reason = "missing visual baseline: %s" % baseline_path
                else:
                    diff_path = os.path.join(
                        diffs_dir,
                        stage_name + "-diff.png",
                    )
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
                "baseline": baseline_path,
                "capture": capture_path,
                "diff": diff_path if stage_reason and diff_path else None,
                "mismatch": mismatch_ratio,
            })
            write_acknowledgement(marker, scripts_dir, stage_name, True)

        if proc.poll() is not None:
            return_code = proc.returncode
            detail = "app exited before bye: " + describe_exit(return_code)
            scene_errors.append(detail)
            return "; ".join(scene_errors), stage_statuses, png_paths

        return_code, detail = wait_for_process_exit(proc, EXIT_TIMEOUT)
        if detail:
            scene_errors.append(detail)
            return "; ".join(scene_errors), stage_statuses, png_paths

        if return_code != 0:
            detail = "app " + describe_exit(return_code) + " after bye"
            scene_errors.append(detail)

        return "; ".join(scene_errors) if scene_errors else None, stage_statuses, png_paths
    finally:
        stop(proc)
        log.close()


def build_artifact_index(scene_results, outdir):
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


def write_results(outdir, scene_results):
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
    with open(
        os.path.join(outdir, "results.txt"),
        "w",
        encoding="utf-8",
    ) as results_file:
        results_file.write(content)
    return content


def write_preflight_report(outdir, reason):
    os.makedirs(outdir, exist_ok=True)
    scene_results = [{
        "name": "preflight",
        "error": reason,
        "stages": [],
        "pngs": [],
    }]
    results_text = write_results(outdir, scene_results)
    index_text = build_artifact_index(scene_results, outdir)
    with open(
        os.path.join(outdir, "artifact-index.md"),
        "w",
        encoding="utf-8",
    ) as index_file:
        index_file.write(index_text)
    sys.stdout.write(results_text)
    sys.stdout.flush()


def main():
    exe = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("UCBLOGO")
    if not exe or not os.access(exe, os.X_OK):
        print(
            "usage: wx_smoke.py UCBLOGO [OUTDIR]  (or set $UCBLOGO)",
            file=sys.stderr,
        )
        return 2

    exe = os.path.abspath(exe)
    outdir = os.path.abspath(
        sys.argv[2]
        if len(sys.argv) > 2
        else "wx-smoke-screens"
    )
    tmp = None
    xvfb = None
    xvfb_log = None
    try:
        prepare_report_directory(outdir)
        missing_baselines = copy_baselines(outdir)
        tmp = tempfile.mkdtemp(prefix="wxsmoke")
        env = dict(os.environ, HOME=os.path.join(tmp, "home"))
        os.makedirs(env["HOME"])
        xvfb_log_path = os.path.join(outdir, "logs", "xvfb.log")
        xvfb, display, xvfb_log = start_xvfb(xvfb_log_path)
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
        return 2

    print(
        "Xvfb %s pid %d, work dir %s"
        % (display, xvfb.pid, tmp),
        file=sys.stderr,
    )

    scene_results = []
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
                        "baseline": os.path.join(
                            outdir,
                            "baselines",
                            name + "-" + label + ".png",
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
                if stage["baseline"] and not os.path.isfile(stage["baseline"]):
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
    with open(
        os.path.join(outdir, "artifact-index.md"),
        "w",
        encoding="utf-8",
    ) as index_file:
        index_file.write(index_text)

    shutil.rmtree(tmp, ignore_errors=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
