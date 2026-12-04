# wx Smoke Screenshot Baselines

PR 1 shall use no frozen-`wasm` baseline PNG as an approved upstream baseline.

The five baselines for Text, Graphics, and File I/O shall be created only by a
fresh CI run using the corrected `tests/native/wx_smoke.py` driver:

- `text-before-clear.png`
- `text-after-clear.png`
- `graphics-shapes.png`
- `graphics-background.png`
- `fileio-roundtrip.png`

The five files shall remain absent until a maintainer approves a fresh
CI-owned run. A normal test run shall not refresh or write them, and a local
workstation screenshot shall not be substituted.

Once approved, this README shall record the CI run, commit, runner, wx package,
Xvfb geometry, and 1024x768 RGB provenance. No HTML-string/literal-markup PNG
belongs in the PR 1 baseline set.
