# F0 Stable Engine Surface

## 1. Purpose

`tools/nb.py` is the local stable surface of NewBlackbox. It exposes already-verified E0-E12 evidence through one deterministic CLI. It does **not** add hooks, native code, device transport of its own, formal UI, or external export of sample/SO/APK/report bodies or memory dump bytes.

The surface is split in two on purpose:

- eight **read-only** commands summarize evidence that already exists on disk;
- one **live** command (`run`) drives a real analysis. Its transport lives in `tools/nb_run.py`, so `nb.py` itself never contains `TargetSession`, `start_fixture`, or `frida.get_device_manager` — `check_nb_stable_surface.py` asserts that separation mechanically.

The surface exists to make the project usable like a programmable dynamic-analysis engine rather than a pile of stage reports:

- `doctor`: dependency/build-derivative contract
- `capabilities`: local capability and boundary declaration
- `bind`: P2-core-b observed JNI RegisterNatives → binding joins
- `call`: E1 typed-call acceptance summary
- `scope`: E5 generalized native trace/scope acceptance summary
- `campaign`: E7 reproducible campaign summary with plan hash
- `query`: E12 local artifact index query
- `export`: E12 metadata-only reproducible export
- `run`: execute one `AnalysisSpec` against a live target through the E6 kernel

## 2. Command contract

All commands print one JSON object to stdout and exit with:

- `0`: success
- `2`: structured failure (`kind = SURFACE_FAILED`) for stable-surface commands
- `2`: doctor FAIL for `nb doctor`

Optional `--output` writes the same JSON to a local file. Paths in reports remain local paths; no report body is emitted.

Examples:

```powershell
& python tools\nb.py doctor --output artifacts\nb-doctor.json
& python tools\nb.py capabilities
& python tools\nb.py bind --report p2-core-b-ledger.json
& python tools\nb.py call --report e1-kernel-acceptance.json
& python tools\nb.py scope --report e5-generalized-scope-acceptance.json
& python tools\nb.py campaign --report e7-analysis-campaign-acceptance.json
& python tools\nb.py query --stage E11
& python tools\nb.py export --report e12-export-e11.json
& python tools\nb.py run --spec work\p1-run-spec.json --serial <serial> --output artifacts\p1-cli-run.json
```

`run` is the only command that needs a device. It accepts `--pid` to attach to an already-running target; without it, the driver starts the fixture, which force-stops the host app — so a script that only wants to attach should always pass `--pid`.

## 3. Input/output boundary

The stable surface reads only existing local artifacts under `artifacts/` (or an explicitly supplied report path). It summarizes verified fields such as `passed`, `checks`, `offset_spec`, `plan_hash`, ledger summaries, observed joins, and metadata hashes.

It never emits:

- sample, SO, APK, dex, unpacked bytes, or decompiled bodies
- raw evidence payloads or memory dump bytes
- report bodies in export mode (`body_included = false`)
- device control commands or new hook/trace tasks

`bind`, `call`, `scope`, and `campaign` read acceptance reports produced by earlier stages; they do not rerun device work. This keeps the surface deterministic and safe.

`run` is the one exception and is documented as such: it attaches to a live target and executes a spec through `E6AnalysisSession`. It still adds no capability — no new hooks, no native code, no new transport — and its report keeps the same boundary as every other stage: `observed` only, loader ambiguity retained, no sample/SO/APK/report-body/dump bytes. `instance_id: "auto"` in a spec is bound from the live module list and recorded under `driver.auto_instances`, so a run always shows which library instance it used. The spec file on disk is never rewritten (the driver works on a deep copy).

## 4. Failure semantics

- Missing or malformed report → structured failure with `kind = SURFACE_FAILED`, exit `2`.
- `doctor` inconsistency → `status = FAIL` with per-check details, exit `2`.
- Unknown/partial identity remains explicit: `bind` preserves the P2-core-b boundary that `loader_id` is unknown; `scope` preserves `completeness = partial` when loader identity is unknown.
- No failed or partial evidence is upgraded to a complete chain.

## 5. Evidence model

The stable surface follows the E0 evidence model:

- `observed`: directly produced by a local report that was already accepted
- `inferred`: not introduced by this surface
- `unknown`: preserved if the source stage declared it unknown

The stable CLI is a presentation/contract layer only. It does not create new evidence.

## 6. Acceptance

```powershell
# 40 checks, local only, no device
& python tools\check_nb_stable_surface.py --output artifacts\nb-stable-surface-acceptance.json

# 23 checks, live target: proves `run` really executes a spec end to end
& python tools\check_nb_run.py --serial <serial> --output artifacts\nb-run-acceptance.json
```

`check_nb_stable_surface.py` must report `passed = true` with no new primitive flags, and must confirm the split (`nb_surface_read_only`, `live_driver_isolated`). `check_nb_run.py` must report `passed = true` with the Java and native call values observed, an all-`observed` ledger, and no sample bytes in the report. Full regression is 32 stages: P18 four variants, P1-core 17, E1-E12, F0 env 10 / doctor 12 / surface 40 / run 23, F1 32, and P17 ten groups 533/533. Stage `F0-env` is `tools/bootstrap_env.py --check` (SDK discovery, `local.properties`, NDK/cmake, the frida-pinned venv) and never modifies anything.
