# wx Smoke Screenshot Baselines

The five approved baselines for Text, Graphics, and File I/O come from a fresh
GitHub Actions run of the corrected `tests/native/wx_smoke.py` driver:

- `text-before-clear.png`
- `text-after-clear.png`
- `graphics-shapes.png`
- `graphics-background.png`
- `fileio-roundtrip.png`

Approved evidence:

- Repository: `n1ywb-1/ucblogo-code`
- Pull request: `n1ywb-1/ucblogo-code#2`
- Workflow run: `47336343193`
- Job: `Build and Test (libwxgtk3.2-dev)`
- Artifact: `wx-smoke-and-unit-test-results-libwxgtk3.2-dev`
- Artifact ID: `15841018933`
- Commit: `03e9260b032fa723f7866234a7b4aa9a5a3f405b`
- Runner: `ubuntu-latest`, reported as Ubuntu `26.04.1`, image
  `ubuntu-26.04` version `20261129.15.1`
- wx package matrix: `libwxgtk3.2-dev`
- Xvfb: `2:21.1.22-1ubuntu1.3`
- xauth: `1:1.1.2-1.1build1`
- x11-apps: `7.7+11build4`
- x11-utils: `7.7+7build1`
- Pillow system package: `python3-pil` `12.1.1-2ubuntu1.6`
- Xvfb geometry: `1024x768x24`
- Captures: 1024x768 RGB, non-interlaced PNG

The run failed because baselines were intentionally absent before approval.
The artifact captures were reviewed and approved as the five CI-owned
baselines. Normal test runs shall never refresh these files. No local
workstation capture or frozen-`wasm` PNG is substituted.

No HTML-string/literal-markup PNG belongs in the PR 1 baseline set.

`diagnostics/example-graphics-shapes-invalid.png` and
`diagnostics/example-graphics-shapes-diff.png` are a review example generated
by adding one small colored line to a copy of the Graphics shapes baseline and
running `wx_smoke.compare_screenshots`. They show the rejected input and its
amplified `0.016276%` visual diff. Neither is a baseline or a passing expected
capture.
