# F-Series Roadmap: Progressive Capability Deepening

After E0-E12 and F0 (stable engine surface), the remaining gaps toward the full-stack programmable dynamic-analysis workbench are:

| Stage | Priority | Goal | Scope |
|-------|----------|------|-------|
| F1 | P0 | Evidence integrity & deterministic replay | Ledger digest/tamper detection, plan_hash determinism, replay verification. No device work needed for acceptance. |
| F2 | P1 | Read-only memory introspection | Expose `readMemory`-style read-only introspection of known regions/symbols; dump capability moves from `dump_unsupported` to `dump_read_only`. No writes. |
| F3 | P2 | Startup-phase coverage extension | Extend observation into static-init/native-lib-load phases; pure-native observer before Java is usable. |
| F4 | P3 | Cross-process / IPC observation | Binder/IPC evidence collection across processes. |
| E13 UI | postponed | Formal UI | Only if explicitly requested. |

## Principles that remain in force

- Observed evidence only; no inferred upgrades.
- Sample/SO/APK/report-body/dump bytes never leave the local machine.
- No workspace move/delete.
- Source commits are authorized after local acceptance + full regression.
- No formal UI in any stage unless explicitly requested.

## F1 acceptance (this stage)

- `tools/evidence_integrity.py` with `digest/verify/index/replay` subcommands.
- `tools/check_evidence_integrity.py` ≥20 checks, writes `artifacts/evidence-integrity-acceptance.json`.
- `docs/EVIDENCE_INTEGRITY.md`.
- Full regression P18 four variants, P1-core 17, E1-E12, P17 512/512 all green.
- Source committed.
