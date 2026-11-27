# F0 Stable Engine Surface

## 1. Purpose

`tools/nb.py` is the local stable surface of NewBlackbox. It exposes already-verified E0-E12 evidence through one deterministic CLI. It does **not** add hooks, native code, device transport, formal UI, or external export of sample/SO/APK/report bodies or memory dump bytes.

The surface exists to make the project usable like a programmable dynamic-analysis engine rather than a pile of stage reports:

- `doctor`: dependency/build-derivative contract
- `capabilities`: local capability and boundary declaration
- `bind`: P2-core-b observed JNI RegisterNatives → binding joins
- `call`: E1 typed-call acceptance summary
- `scope`: E5 generalized native trace/scope acceptance summary
- `campaign`: E7 reproducible campaign summary with plan hash
- `query`: E12 local artifact index query
- `export`: E12 metadata-only reproducible export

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
```

## 3. Input/output boundary

The stable surface reads only existing local artifacts under `artifacts/` (or an explicitly supplied report path). It summarizes verified fields such as `passed`, `checks`, `offset_spec`, `plan_hash`, ledger summaries, observed joins, and metadata hashes.

It never emits:

- sample, SO, APK, dex, unpacked bytes, or decompiled bodies
- raw evidence payloads or memory dump bytes
- report bodies in export mode (`body_included = false`)
- device control commands or new hook/trace tasks

`bind`, `call`, `scope`, and `campaign` read acceptance reports produced by earlier stages; they do not rerun device work. This keeps the surface deterministic and safe.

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
& 'D:\work\test\frida-c\build-verify-client\Scripts\python.exe' tools\check_nb_stable_surface.py --output artifacts\nb-stable-surface-acceptance.json
```

Acceptance must report `passed = true`, at least 24 checks, and no new primitive flags. Full regression remains P18 four variants, P1-core 17, E1-E12, and P17 512/512.
