"""E0 ledger query CLI.

Read-only query over the locally rebuilt E0 ledger. Does not touch the target
process, APK, SO, or any remote service. This is the local query surface for
the E0 evidence ledger; it is intentionally separate from the Java service.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from evidence_ledger import build_ledger  # noqa: E402
from baseline_reports import bootstrap  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    bootstrap(ROOT / "artifacts")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--startup", type=Path,
                        default=ROOT / "artifacts" / "p2-a2-early-start.json")
    parser.add_argument("--binding", type=Path, action="append", default=None)
    parser.add_argument("--event-type")
    parser.add_argument("--evidence-level", choices=["observed", "inferred", "unknown"])
    parser.add_argument("--output", type=Path,
                        default=ROOT / "artifacts" / "e0-ledger-query.json")
    args = parser.parse_args()

    bindings = args.binding or [
        ROOT / "artifacts" / "p1-core-acceptance.json",
        ROOT / "artifacts" / "p2-reg-p1-core.json",
    ]
    ledger, imports = build_ledger(args.startup, bindings)
    filters = {}
    if args.event_type:
        filters["event_type"] = args.event_type
    if args.evidence_level:
        filters["evidence_level"] = args.evidence_level
    records = ledger.query(**filters)
    result = {
        "namespace": ledger.namespace,
        "append_only": True,
        "filters": filters,
        "total": len(records),
        "records": records,
        "source_reports": [str(args.startup)] + [str(p) for p in bindings],
        "imports": imports,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"filters": filters, "total": len(records), "output": str(args.output)},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
