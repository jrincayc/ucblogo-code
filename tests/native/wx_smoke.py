#!/usr/bin/env python3
"""Screenshot smoke test for wx UCBLogo.

Usage: xvfb-run -a -s "-screen 0 1024x768x24" \\
           python3 wx_smoke.py UCBLOGO OUTDIR

OUTDIR must be new or empty. Nothing in it is ever deleted.
To approve new baselines, copy the PNGs from OUTDIR into wx-smoke-baseline/.
"""

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from PIL import Image, ImageChops, ImageGrab

BASELINES = Path(__file__).resolve().parent / "wx-smoke-baseline"
TIMEOUT = 30  # seconds per screenshot, and for exit

# Each stage is (screenshot name, Logo code to run before taking it).
SCENES = {
    "text": [
        ("text-before-clear", r'''
print "|<&> and 'it''s a "quote" test|
print [a b c]
show [x y]
print [multi line: first]
print [multi line: second]'''),
        ("text-after-clear", '''
cleartext
setcursor [10 5]
print [after setcursor 10 5]'''),
    ],
    "graphics": [
        ("graphics-shapes", '''
fd 100 rt 90 fd 100
setpencolor 4
label [hello]
repeat 36 [fd 10 rt 10]'''),
        ("graphics-background", '''
setbackground 7'''),
    ],
    "fileio": [
        ("fileio-roundtrip", '''
openwrite "data.txt
setwrite "data.txt
print "|<&>|
setwrite []
close "data.txt
openread "data.txt
setread "data.txt
make "w readword
setread []
close "data.txt
(print [read back:] :w)'''),
    ],
}

# Logo creates the marker file, then waits until we delete it.
PRELUDE = '''to snap :marker
openwrite :marker
close :marker
while [filep :marker] [wait 3]
end
'''


def wait_for(marker, proc):
    deadline = time.monotonic() + TIMEOUT
    while not marker.exists():
        if proc.poll() is not None:
            raise RuntimeError(f"Logo exited early, status {proc.returncode}")
        if time.monotonic() > deadline:
            raise RuntimeError("timed out waiting for Logo")
        time.sleep(0.1)


def check(name, shot, outdir):
    """Return None if shot matches its baseline, else the reason."""
    baseline = BASELINES / f"{name}.png"
    if not baseline.is_file():
        return "no baseline"
    diff = ImageChops.difference(shot, Image.open(baseline).convert("RGB"))
    if shot.size != Image.open(baseline).size:
        return "size differs from baseline"
    if diff.getbbox() is None:
        return None
    diff.point(lambda v: min(255, v * 4)).save(outdir / f"{name}-diff.png")
    return "differs from baseline"


def run_scene(exe, scene, stages, outdir):
    """Run one Logo process; return the number of failed screenshots."""
    failures = 0
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        script = PRELUDE
        for name, code in stages:
            script += f'{code.strip()}\nsnap "{name}\n'
        (tmp / "scene.lg").write_text(script + "wait 60\nbye\n")

        with open(outdir / f"{scene}.log", "w") as log:
            proc = subprocess.Popen(
                [exe, "scene.lg"], cwd=tmp, env=dict(os.environ, HOME=str(tmp)),
                stdin=subprocess.DEVNULL, stdout=log, stderr=log)
            try:
                for name, _ in stages:
                    wait_for(tmp / name, proc)
                    time.sleep(1)  # let the window repaint
                    shot = ImageGrab.grab(
                        xdisplay=os.environ["DISPLAY"]).convert("RGB")
                    shot.save(outdir / f"{name}.png")
                    reason = check(name, shot, outdir)
                    failures += reason is not None
                    print(f"{name} ... {reason or 'Ok'}", flush=True)
                    (tmp / name).unlink()
                if proc.wait(TIMEOUT) != 0:
                    raise RuntimeError(f"Logo exit status {proc.returncode}")
            except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
                failures += 1
                print(f"{scene} ... Failed: {error}", flush=True)
            finally:
                proc.kill()
                proc.wait()
    return failures


def main():
    if len(sys.argv) != 3 or "DISPLAY" not in os.environ:
        sys.exit(__doc__)
    exe = Path(sys.argv[1]).resolve()
    outdir = Path(sys.argv[2])
    outdir.mkdir(parents=True, exist_ok=True)
    if any(outdir.iterdir()):
        sys.exit(f"{outdir} is not empty")
    failures = sum(run_scene(exe, scene, stages, outdir)
                   for scene, stages in SCENES.items())
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
