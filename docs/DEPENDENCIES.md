# Dependencies and Build-Derivative Governance

## 1. Main project vs dependency

- **Main project**: `D:\work\test\NewBlackbox`
  - Product, engine, tools, docs, acceptance reports and commits live here.
  - Stable surface entry point: `tools/nb.py`.
- **Runtime/build dependency**: `D:\work\test\frida-c`
  - Supplies the Android Gadget/GumJS runtime and the patched `frida-java-bridge`
    owner implementation required by P18.
  - It is a normal component dependency pinned by commit in `deps.lock`.
- **Historical task entry only**: `C:\Users\Administrator\Documents\Codex\2026-11-24\unidbg-xa0-x20-x20`

This plan deliberately does **not** introduce a git submodule and does **not**
copy the dependency source into a patch directory. Those approaches would
reintroduce two sources of truth or require applying external patches by hand.

## 2. Govern build derivatives, not repository boundaries

The previous failure mode was not “two repositories” by itself. It was that
generated derivatives were being hand-maintained:

- `artifacts/instrumentation-standard-arm64/_engine/bindings/gumjs/runtime-priv/node_modules/.../android.js`
- `artifacts/instrumentation-standard-arm64/_engine/bindings/gumjs/runtime-priv/out-qjs/java.js`
- `artifacts/instrumentation-standard-arm64/_engine/bindings/gumjs/gumquickscript-java.h`

These are **build outputs**, not source. They are regenerated from the single
source file:

- `D:\work\test\frida-c\deps\npm-gumjs-runtime\node_modules\frida-java-bridge\lib\android.js`

### Build-chain contract

`frida-c` was changed so that:

1. `generate-runtime.py` mirrors the vendored `node_modules` tree into
   `runtime-priv/node_modules` on every generation, instead of skipping the copy
   when a stale `frida-compile` shim already exists.
2. `subprojects/frida-gum/bindings/gumjs/CMakeLists.txt` adds the vendored JS
   files (including `frida-java-bridge/lib/android.js`) to the custom command
   `DEPENDS`.

Consequence: touching or editing the deps `android.js` makes a normal build
regenerate `runtime-priv/` and `gumquickscript-java.h`. Manual syncing is no
longer part of the workflow.

Verified with a poison test:

- Generated `android.js` was poisoned to
  `BBBD58B60BAC4B7956DB0112E5C0434AFCCFDC2BD096917EB2D8FD0BC78AF9CE`.
- A normal `python tools/build.py --instrumentation --standard-gadget --probe --control --target engine`
  regenerated it.
- Source and generated hashes both returned to
  `22ABDE9C3B1F458C0336AA14A02BA233AFEB8A3E0A43D07FBB339850AFC36DCD`.

## 3. deps.lock

`D:\work\test\NewBlackbox\deps.lock` pins:

- `frida_c.commit`: the exact dependency commit that provides the runtime and
  build-chain contract.
- `runtime_source.android_js_path` and `runtime_source.sha256`: the single source
  for the patched Java Bridge runtime.
- `offset_spec`: `api33-arm64:jni16/quick24`.
- generated derivative paths.
- required exported symbols and generated markers.
- canonical build command.

The lock is machine-readable metadata, not a source mirror and not a patch set.

## 4. nb doctor

`tools/nb.py doctor` validates the local contract:

- `deps.lock` parses and has required fields.
- `frida-c` is at the pinned HEAD and its worktree is clean.
- Source `android.js` hash matches the lock.
- Generated `android.js` hash matches the source.
- Required generated derivatives exist and are at least as new as the source.
- Generated `java.js` contains the P18 markers:
  `engine_jbs_data`, `engine_jbs_fail`,
  `delete_replacement_method_if_owner`,
  `refusing to install client hooks`, `dlsym`.
- The instrumentation SO and `exports.map` contain the required
  `engine_jbs_*` symbols.

Example:

```powershell
& 'D:\work\test\frida-c\build-verify-client\Scripts\python.exe' `
  'D:\work\test\NewBlackbox\tools\nb.py' doctor `
  --workspace 'D:\work\test\NewBlackbox' `
  --output 'D:\work\test\NewBlackbox\artifacts\nb-doctor-baseline.json'
```

Expected exit code: `0` on PASS, `2` on FAIL.

Tamper tests are expected to fail cleanly:

- changing `runtime_source.sha256` in a temporary lock → FAIL on source hash;
- changing `frida_c.commit` in a temporary lock → FAIL on HEAD.

## 5. Build command

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force
python tools/build.py `
  -Instrumentation -StandardGadget -Probe -Control `
  -Target engine -SdkRoot 'D:\platform\Android\Sdk'
```

Do not hand-edit generated `runtime-priv/` files or `gumquickscript-java.h`.
If debugging generated runtime issues, edit the deps source, rebuild, then run
`nb doctor`.

## 6. Measured results

- `tools/nb.py doctor` on the consistent state: **PASS**, 12/12 checks, exit 0.
- Tamper lock with wrong `runtime_source.sha256`: **FAIL**, exit 2, fails
  `source_android_js_hash` and `generated_android_js_matches_source`.
- Tamper lock with wrong `frida_c.commit`: **FAIL**, exit 2, fails
  `frida_c_head`.
- Single-source regeneration poison test: generated `android.js` was poisoned to
  `BBBD58B60BAC4B7956DB0112E5C0434AFCCFDC2BD096917EB2D8FD0BC78AF9CE`; a normal
  build restored both source and generated hashes to
  `22ABDE9C3B1F458C0336AA14A02BA233AFEB8A3E0A43D07FBB339850AFC36DCD`.
- Full regression (as of the phone-entry round, 32 stages): P18 4/4 variants;
  P1-core 17/17; E1 16/16; E2 24/24; E3 24/24; E4 18/18; E5 32/32; E6 27/27;
  E7 29/29; E8 19/19; E9 35/35; E10 29/29; E11 39/39; E12 47/47;
  F0 env 10/10, doctor 12/12, surface 40/40, run 23/23; F1 32/32; P17 10 groups
  **533/533**.
  `python tools/regression/run_regression.py --serial <serial>` writes
  `artifacts/regression-summary.json` with `failures=0`.
- Machine preparation is executable, not documented-only: `tools/bootstrap_env.py`
  discovers the SDK, writes `local.properties`, creates the verify venv and pins
  `frida==16.7.19`; `tools/build.py` performs the same SDK discovery on its own.
  Stage `F0-env` runs the read-only variant (`--check`) on every regression pass.
- Summary report: `artifacts/final-dependency-governance-summary.json`.

`work/` helper scripts are local verification aids and are intentionally not
committed when ignored by git.
