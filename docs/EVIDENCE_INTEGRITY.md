# F1 Evidence Integrity & Deterministic Replay

## 1. Purpose

`tools/evidence_integrity.py` makes saved E0 ledger evidence verifiable and campaigns reproducible. It is local, metadata-only, and never touches a device, sample, SO, APK, report body, or memory dump.

Three guarantees:

1. **Ledger digest**: every E0 ledger report gets a canonical SHA-256 digest over its ordered events.
2. **Tamper detection**: any change to an event (including its `raw` field) changes the digest; a `.digest` sidecar makes this verifiable.
3. **Replay determinism**: two saved campaign reports with the same `plan_hash`, same ledger size, and same stable result values are considered a deterministic replay.

## 2. Command contract

All commands print one JSON object and exit 0 on success, 2 on structured failure.

```powershell
# digest one report
python tools\evidence_integrity.py digest --report artifacts\e7-analysis-campaign-acceptance.json

# digest + write .digest sidecar
python tools\evidence_integrity.py digest --report artifacts\e7-analysis-campaign-acceptance.json --write-sidecar

# verify against sidecar
python tools\evidence_integrity.py verify --report artifacts\e7-analysis-campaign-acceptance.json

# index every ledger-bearing report under artifacts/
python tools\evidence_integrity.py index --artifacts artifacts

# replay determinism between two campaign reports
python tools\evidence_integrity.py replay --report-a artifacts\e7-analysis-campaign-acceptance.json --report-b artifacts\e7-analysis-campaign-replay.json

# convenience: index + replay against conventional replay filename
python tools\evidence_integrity.py all
```

## 3. Digest semantics

- `canonical_event_digest(event)` hashes the ordered tuple `(event_id, observed_at, phase, source, event_type, subject, evidence_level, raw)` with `sort_keys` compact JSON, then SHA-256.
- `ledger_digest(records)` hashes the concatenation of per-event digests in file order.
- `raw` is hashed but never echoed back by any command; responses contain only counts, type/level tallies, and 64-hex digests.

## 4. Tamper detection

- `verify` compares the current digest to a recorded `.digest` sidecar written by `digest --write-sidecar`.
- Returns `verified: true` / `false`; `verified: null` with `reason: no_digest_sidecar` when no sidecar exists yet.
- Any mutation of `event_id`, `raw`, `subject`, timestamps, or order changes the digest and flips `verified` to `false`.

## 5. Replay semantics

`replay --report-a A --report-b B` considers two reports a deterministic replay when all of:

- `plan_hash` is identical
- ledger event count is identical
- stable result values (extracted from `evidence` leaves named `result` / `value` / `return_value`) are identical

Volatile fields (`pid`, `observed_at` timestamps, serial) are deliberately excluded — they differ per run by design and are not evidence of non-determinism in the analysis logic.

`mismatches` lists which of the three dimensions differ; exit 2 with a structured payload when any mismatch exists.

## 6. IO boundary

Reads only local `.json` reports under `artifacts/` (or explicit paths). Emits:

- event counts, type counts, level counts, `observed_ratio`
- 64-hex digests
- replay comparison fields

Never emits: sample bytes, SO/APK/dex/unpacked/decompiled bodies, raw evidence payloads, memory dump bytes, report bodies, device commands, or any new hook/trace/native-code task.

## 7. Acceptance

```powershell
& 'D:\work\test\frida-c\build-verify-client\Scripts\python.exe' tools\check_evidence_integrity.py --output artifacts\evidence-integrity-acceptance.json
```

Acceptance covers 32 checks: digest determinism, tamper detection, sidecar roundtrip, index coverage, malformed/non-object handling, replay self-consistency, replay mismatch, CLI exit codes, and the no-sample-bytes boundary. Full regression remains P18 four variants, P1-core 17, E1-E12, P17 512/512.
