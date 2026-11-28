"""P2-core-a acceptance: E0 append-only evidence ledger, no fake causal joins.

Runs entirely on already-generated local reports; does not touch the APK/SO.
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

from evidence_ledger import OFFSET_SPEC, OFFSET_SPEC_BY_LAYOUT, build_ledger  # noqa: E402
from baseline_reports import bootstrap  # noqa: E402


ROOT = Path(__file__).resolve().parents[1]


def _count_true(checks: dict[str, bool]) -> int:
    return sum(1 for v in checks.values() if v is True)


def _layout_declared(raw: dict) -> bool:
    """True when raw's offset_spec names a supported layout it also observed."""
    match = re.search(r"jni(\d+)/quick(\d+)", str(raw.get("offset_spec") or ""))
    if not match or (int(match.group(1)), int(match.group(2))) not in OFFSET_SPEC_BY_LAYOUT:
        return False
    jni, quick = raw.get("jni_code_offset"), raw.get("quick_code_offset")
    if jni is not None and jni != int(match.group(1)):
        return False
    if quick is not None and quick != int(match.group(2)):
        return False
    return True


def run(startup_report: Path, binding_reports: list[Path], output: Path) -> dict:
    ledger, imports = build_ledger(startup_report, binding_reports)
    records = ledger.records

    symbol_enters = ledger.query(event_type="symbol_enter")
    jni_enters = [r for r in symbol_enters if r["raw"].get("symbol") == "JNI_OnLoad"]
    snapshots = ledger.query(event_type="native_binding_snapshot")
    attributions = ledger.query(event_type="source_attribution")
    register_events = ledger.query(event_type="register_natives")
    hooks = ledger.query(event_type="probe_hook_installed")

    checks: dict[str, bool] = {}

    # Import integrity
    checks["startup_report_passed"] = json.loads(
        startup_report.read_text(encoding="utf-8")).get("passed") is True
    checks["binding_reports_passed"] = all(
        json.loads(p.read_text(encoding="utf-8")).get("passed") is True for p in binding_reports)
    checks["ledger_has_records"] = len(records) > 0
    checks["append_only_flag"] = ledger.to_dict().get("append_only") is True
    checks["offset_spec_recorded"] = ledger.to_dict().get("offset_spec") == OFFSET_SPEC

    # Evidence-level separation (the core of the adversarial review)
    checks["jni_onload_seen_as_symbol_enter"] = len(jni_enters) > 0
    checks["jni_onload_not_labeled_register_natives"] = all(
        r["raw"].get("classification_note") == "symbol_enter only; NOT register_natives"
        for r in jni_enters)
    checks["no_register_natives_events_in_a"] = len(register_events) == 0
    checks["all_symbol_enters_observed"] = all(
        r["evidence_level"] == "observed" for r in symbol_enters)
    checks["all_binding_snapshots_observed"] = all(
        r["evidence_level"] == "observed" for r in snapshots)
    checks["all_source_attributions_inferred"] = bool(attributions) and all(
        r["evidence_level"] == "inferred" for r in attributions)
    checks["probe_hooks_marked_as_probe_not_target"] = bool(hooks) and all(
        "probe-installed hook" in r["raw"].get("note", "") for r in hooks)

    # Identity key completeness (no class+method-only joins)
    required = {"process_epoch", "loader_id", "class_name", "method",
                "argument_types", "return_type", "jni_descriptor"}
    checks["binding_subject_identity_complete"] = bool(snapshots) and all(
        required.issubset(set(r["subject"])) and
        r["subject"].get("so_path") and r["subject"].get("so_offset") is not None
        for r in snapshots)

    # Capability gate / offset evidence
    # The declared layout must be one we support and must agree with the
    # offsets the probe observed; pinning the literal 16 reds every API 29-30
    # device, which reports 24.
    checks["snapshot_offset_spec_pinned"] = all(
        _layout_declared(r["raw"]) for r in snapshots)
    checks["trampoline_state_preserved"] = any(
        r["raw"].get("native_address_state") == "trampoline" for r in snapshots)

    # distance>0 nearest export must not be adopted as a symbol name
    attributions_by_name = {r["raw"].get("binding_name"): r for r in attributions}
    registered = attributions_by_name.get("registered", {})
    checks["distance_gt_zero_not_adopted"] = (
        registered.get("raw", {}).get("symbol_name") is None and
        (registered.get("raw", {}).get("nearest_symbol") or {}).get("distance", 0) > 0)
    jnimedia = attributions_by_name.get("jnimedia_after_call", {})
    checks["distance_zero_adopted"] = bool(
        jnimedia.get("raw", {}).get("symbol_name"))

    # Query interface is non-destructive and filterable
    before = len(ledger.records)
    filtered = ledger.query(event_type="symbol_enter")
    filtered[0]["evidence_level"] = "mutated" if filtered else "none"
    checks["query_returns_copies_append_only"] = (
        len(ledger.records) == before and
        all(r["evidence_level"] != "mutated" for r in ledger.query(event_type="symbol_enter")))

    result = {
        "passed": all(checks.values()),
        "checks": checks,
        "checks_total": len(checks),
        "checks_passed": _count_true(checks),
        "namespace": ledger.namespace,
        "append_only": True,
        "offset_spec": OFFSET_SPEC,
        "ledger_total": len(records),
        "imports": imports,
        "event_type_counts": {
            "symbol_enter": len(symbol_enters),
            "probe_hook_installed": len(hooks),
            "native_binding_snapshot": len(snapshots),
            "source_attribution": len(attributions),
            "register_natives": len(register_events),
        },
        "evidence_level_counts": {
            level: len(ledger.query(evidence_level=level))
            for level in ("observed", "inferred", "unknown")
        },
        "boundary": "P2-core-a imports observed startup events and binding snapshots; no causal join; RegisterNatives capture is P2-core-b.",
        "input_reports": [str(startup_report)] + [str(p) for p in binding_reports],
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in result.items() if k not in ("imports",)}, ensure_ascii=False, indent=2))
    return result


def main() -> None:
    bootstrap(ROOT / "artifacts")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--startup", type=Path, default=ROOT / "artifacts" / "p2-a2-early-start.json")
    parser.add_argument("--binding", type=Path, action="append", default=None)
    parser.add_argument("--output", type=Path,
                        default=ROOT / "artifacts" / "p2-core-a-ledger.json")
    args = parser.parse_args()
    # Only join against binding reports that exist on this host: a fresh clone
    # has neither, and the optional second one is an old-machine leftover.
    candidates = args.binding or [
        ROOT / "artifacts" / "p1-core-acceptance.json",
        ROOT / "artifacts" / "p2-reg-p1-core.json",
    ]
    bindings = [path for path in candidates if path.exists()]
    result = run(args.startup, bindings, args.output)
    raise SystemExit(0 if result["passed"] else 1)


if __name__ == "__main__":
    main()
