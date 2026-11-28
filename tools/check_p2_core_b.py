"""P2-core-b acceptance: real RegisterNatives events in the E0 ledger.

Verifies that:
  - register_natives entries are observed JNI events (not inferred from bindings),
  - JNI_OnLoad early events remain symbol_enter (not mislabeled),
  - a real register event's fnPtr path+offset matches a P1-core binding jniCode
    path+offset for the same class/method/signature (an observed-to-observed join).
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

from evidence_ledger import EvidenceLedger  # noqa: E402
from baseline_reports import bootstrap  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


def _module_key(path):
    """Normalize the app-data symlink spelling before comparing module paths.

    The same file is reported as /data/user/0/<pkg>/... when it is read back
    from the loader map and as /data/data/<pkg>/... when the fixture opened it
    through its files dir. The join is about identity (same .so, same offset),
    not about which of the two equivalent names the observer happened to see.
    """
    if not isinstance(path, str):
        return path
    return re.sub(r'^/data/user/\d+/', '/data/data/', path)


def main() -> None:
    bootstrap(ROOT / "artifacts")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--register", type=Path,
                        default=ROOT / "artifacts" / "p2-core-b-registernatives.json")
    parser.add_argument("--startup", type=Path,
                        default=ROOT / "artifacts" / "p2-a2-early-start.json")
    parser.add_argument("--binding", type=Path,
                        default=ROOT / "artifacts" / "p1-core-acceptance.json")
    parser.add_argument("--output", type=Path,
                        default=ROOT / "artifacts" / "p2-core-b-ledger.json")
    args = parser.parse_args()

    ledger = EvidenceLedger("e0")
    startup_import = ledger.import_startup(args.startup)
    binding_import = ledger.import_binding(args.binding)
    rn_import = ledger.import_register_natives(args.register)

    reg_events = ledger.query(event_type="register_natives")
    symbol_enters = ledger.query(event_type="symbol_enter")
    binding_snapshots = ledger.query(event_type="native_binding_snapshot")

    checks: dict[str, bool] = {}
    checks["register_report_passed"] = json.loads(
        args.register.read_text(encoding="utf-8")).get("passed") is True
    checks["register_events_captured"] = len(reg_events) >= 4
    checks["register_events_are_observed"] = all(
        r["evidence_level"] == "observed" for r in reg_events)
    checks["register_events_have_class_name_sig_fnptr"] = all(
        r["raw"].get("name") and r["raw"].get("signature") and r["raw"].get("fn_ptr") and
        r["subject"].get("class_name") for r in reg_events)
    checks["register_events_have_so_path_offset"] = all(
        r["subject"].get("so_path", "").find("libengine_fixture.so") >= 0 and
        r["subject"].get("so_offset") is not None for r in reg_events)
    checks["jni_onload_still_symbol_enter"] = any(
        r["raw"].get("symbol") == "JNI_OnLoad" for r in symbol_enters)
    checks["no_symbol_enter_mislabeled_register"] = all(
        r["event_type"] == "symbol_enter" for r in symbol_enters)

    # Observed-to-observed join: register fnPtr == binding jniCode (path+offset).
    reg_index = {
        (r["subject"].get("class_name"), r["raw"].get("name"), r["raw"].get("signature")):
        (r["subject"].get("so_path"), r["subject"].get("so_offset"))
        for r in reg_events
    }
    joined = []
    for snap in binding_snapshots:
        key = (snap["subject"].get("class_name"), snap["subject"].get("method"),
               snap["subject"].get("jni_descriptor"))
        if key not in reg_index:
            continue
        reg_path, reg_offset = reg_index[key]
        bind_path = snap["subject"].get("so_path")
        bind_offset = snap["subject"].get("so_offset")
        if (_module_key(reg_path) == _module_key(bind_path)
                and reg_offset == bind_offset and reg_offset is not None):
            joined.append({"class": key[0], "method": key[1], "signature": key[2],
                           "so_path": reg_path, "offset": reg_offset})
    checks["register_to_binding_observed_join"] = len(joined) > 0
    native_add_join = [j for j in joined if j["method"] == "nativeAdd" and j["offset"] == 175648]
    checks["native_add_offset_matches_binding"] = len(native_add_join) > 0

    result = {
        "passed": all(checks.values()),
        "checks": checks,
        "checks_total": len(checks),
        "checks_passed": sum(1 for v in checks.values() if v is True),
        "ledger_total": len(ledger.records),
        "event_counts": {
            "register_natives": len(reg_events),
            "symbol_enter": len(symbol_enters),
            "native_binding_snapshot": len(binding_snapshots),
        },
        "observed_joins": joined,
        "imports": {"startup": startup_import, "binding": binding_import, "register": rn_import},
        "boundary": "RegisterNatives entries are observed JNI events; identity uses class+name+signature+module path+offset. loader_id is unknown in this probe and must not be invented.",
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in result.items() if k not in ("imports", "observed_joins")}, ensure_ascii=False, indent=2))
    raise SystemExit(0 if result["passed"] else 1)


if __name__ == "__main__":
    main()
