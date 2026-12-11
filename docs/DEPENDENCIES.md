# Dependencies and Build-Derivative Governance

## 1. Main project vs dependency

- **Main project**: `D:\work\test\NewBlackbox`
  - Product, engine, tools, docs, acceptance reports and commits live here.
  - Stable surface entry point: `tools/nb.py`.
- **Runtime/build dependency**: `D:\work\test\frida-c` (branch `stock-6.3.9`)
  - Supplies the Android Gadget/GumJS runtime.
  - Ships `frida-java-bridge@6.3.9` **exactly as published on npm** — no fork patch.
  - Pinned by commit in `deps.lock`.
- **Historical task entry only**: `C:\Users\Administrator\Documents\Codex\2026-11-24\unidbg-xa0-x20-x20`

This plan deliberately does **not** introduce a git submodule and does **not**
maintain a patch series for the dependency. A previous attempt patched
`android.js` to add a process-wide Java Bridge owner (the "P18" fix); it was
retired because the same failures reproduce on the official Frida 16.7.19
server. Upstream does not support replacing one method from multiple scripts.
Current facts: [`UPSTREAM_MULTI_SCRIPT_LIMIT.md`](UPSTREAM_MULTI_SCRIPT_LIMIT.md).

## 2. Govern build derivatives, not repository boundaries

The failure mode to avoid is hand-maintained generated files:

- `artifacts/instrumentation-standard-arm64/_engine/bindings/gumjs/runtime-priv/node_modules/.../android.js`
- `artifacts/instrumentation-standard-arm64/_engine/bindings/gumjs/runtime-priv/out-qjs/java.js`
- `artifacts/instrumentation-standard-arm64/_engine/bindings/gumjs/gumquickscript-java.h`

These are **build outputs**, regenerated from the npm source in
`frida-c/deps/npm-gumjs-runtime/node_modules/frida-java-bridge/lib/android.js`
plus one deliberate, documented overlay.

### Build-chain contract

`frida-c` guarantees:

1. `generate-runtime.py` mirrors the vendored `node_modules` tree into
   `runtime-priv/node_modules` on every generation (no stale `frida-compile`
   shim shortcut).
2. The same script overlays a **20-line ARM32 tolerance patch** on `android.js`
   (a `try/catch` around `Instruction.parse` and `ThumbRelocator.readOne`, so
   padding after `noreturn` on API 33+ arm32 no longer aborts block recompiles).
   This is why the generated copy intentionally differs from the npm source.
3. `subprojects/frida-gum/bindings/gumjs/CMakeLists.txt` lists the vendored JS
   files in the custom command `DEPENDS`.

Consequence: a normal build regenerates `runtime-priv/` and
`gumquickscript-java.h`; never hand-edit them.

## 3. deps.lock

`D:\work\test\NewBlackbox\deps.lock` pins:

- `frida_c.commit` / `frida_c.branch`: the dependency commit and branch
  (`stock-6.3.9`).
- `runtime_source.sha256`: hash of the npm source `android.js`.
  Current value: `5F3CA540…C8F615` (npm 6.3.9, unmodified).
- `runtime_source.patch_series`: `none`, with the reason spelled out.
- `generated_hashes.android_js_normalized`: hash of the generated derivative
  **after the overlay and with line endings normalized** (`DD97B319…74FD2E`),
  pinned separately from the source hash.
- `offset_spec`: `api33-arm64:jni16/quick24`.
- Generated derivative paths (`android.js`, `java.js`, `java_qjs`,
  `gumquickscript_java_h`, `instrumentation_so`).
- Required exported symbols (`engine_jbs_*`) and generated markers.
- Canonical build command.

The lock is machine-readable metadata, not a source mirror and not a patch set.

## 4. nb doctor

`tools/nb.py doctor` validates the local contract (12 checks):

- `deps.lock` parses and has required fields.
- `frida-c` is at the pinned HEAD and its worktree is clean (untracked scratch
  under `work/`, `tests/`, `__pycache__/` is gitignored).
- Source `android.js` hash matches `runtime_source.sha256`.
- Generated `android.js` EOL-normalized hash matches
  `generated_hashes.android_js_normalized` (it is **not** expected to equal the
  source, because of the ARM32 overlay).
- Required generated derivatives exist and are at least as new as the source.
- Generated `java.js` contains the runtime markers
  `artQuickToInterpreterBridge`, `replacedMethods`,
  `Unable to find method invocation in ART` (literal strings that survive the
  bundle's identifier mangling).
- The instrumentation SO and `exports.map` contain the `engine_jbs_*` symbols.

```powershell
& 'D:\work\test\NewBlackbox\.venv\Scripts\python.exe' `
  'D:\work\test\NewBlackbox\tools\nb.py' doctor `
  --workspace 'D:\work\test\NewBlackbox' `
  --output 'D:\work\test\NewBlackbox\artifacts\nb-doctor-baseline.json'
```

Expected exit code: `0` on PASS, `2` on FAIL. Tamper tests (wrong
`runtime_source.sha256`, wrong `frida_c.commit`) must fail cleanly.

## 5. Build command

The four flags are a set; dropping any one produces a plausible-looking build
that cannot pass the acceptance stages:

```powershell
<base-python> tools\build.py --target engine --instrumentation --standard-gadget --probe --control
```

- without `--probe --control`: the fixture never writes a probe report
  (`probe_requested:false`), and every stage dies with
  `Fresh fixture did not initialize`;
- without `--instrumentation --standard-gadget`: no `libfrida-gadget` is mapped
  into the fixture, resident tasks never start, and P18 reports
  `resident state never matched pid`;
- `--standard-gadget` requires `--instrumentation` (asserted in `build.py`).

Use the base interpreter, not the verify venv, on this machine: the endpoint
security product blocks the venv launcher when it spawns Java (see HANDOVER §5).

## 6. Measured results

- 2026-12-11, stock 6.3.9 baseline: `tools/nb.py doctor` → **PASS**, 12/12,
  exit 0 (`frida_c_head` = `79398ac8`, source `5F3CA540…`, generated
  `DD97B319…`).
- Tamper lock with a wrong source hash → FAIL (`source_android_js_hash`,
  `generated_android_js_hash`); wrong `frida_c.commit` → FAIL (`frida_c_head`).
- Poison test (historically): poisoning the generated `android.js` and running a
  normal build restored the derivative. The equivalent check now is the pinned
  `generated_hashes.android_js_normalized` value.
- Full regression: 33 stages, criterion `artifacts/regression-summary.json` →
  `failures=[]` / `allpass=true`. Two P18 stages are intentional xfail (upstream
  multi-script limit); they count as passing but keep `passed=false`, so read
  `status`, not `passed`.
- Machine preparation is executable, not documented-only: `tools/bootstrap_env.py`
  discovers the SDK, writes `local.properties`, creates the verify venv and pins
  `frida==16.7.19`; `tools/build.py` performs the same SDK discovery on its own.
  Stage `F0-env` runs the read-only variant (`--check`) on every regression pass.
- Summary report: `artifacts/final-dependency-governance-summary.json`.

Local forensics material (`frida-c/work/`, downloaded blobs, probe scripts) is
scratch: it is gitignored and never part of the build.
