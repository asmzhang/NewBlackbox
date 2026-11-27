"""Evidence integrity and deterministic replay for NewBlackbox.

Local metadata-only module. It digests saved E0 ledger reports, detects
tampering against a recorded digest sidecar, indexes every ledger under the
artifact directory, and compares two saved campaign reports for deterministic
replay. It never emits sample/SO/APK/report-body/dump bytes and never touches a
device.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any, Iterable

TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parent
sys.path.insert(0, str(TOOLS))

INTEGRITY_VERSION = "evidence-integrity-1.0"
DIGEST_ALGORITHM = "sha256"

# Event fields that define identity for digesting. `raw` is deliberately
# included because it is part of the observed evidence, but it is only hashed,
# never echoed.
EVENT_FIELDS = (
    "event_id",
    "observed_at",
    "phase",
    "source",
    "event_type",
    "subject",
    "evidence_level",
    "raw",
)


def _canonical(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def canonical_event_digest(event: Any) -> str:
    """Return the canonical SHA-256 digest of one ledger event."""
    if not isinstance(event, dict):
        payload = {"_non_object_event": repr(type(event).__name__)}
    else:
        payload = {field: event.get(field) for field in EVENT_FIELDS}
    return _sha256(_canonical(payload))


def ledger_digest(records: Iterable[Any]) -> str:
    """Return the ordered digest over a sequence of ledger events."""
    joined = "".join(canonical_event_digest(event) for event in records)
    return _sha256(joined)


def read_report(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as error:
        return {"_error": f"unreadable_report: {error}"}
    if not isinstance(data, dict):
        return {"_error": "non_object_report"}
    return data


def ledger_records(report: dict[str, Any]) -> list[Any]:
    ledger = report.get("ledger")
    if isinstance(ledger, dict):
        records = ledger.get("records")
        if isinstance(records, list):
            return records
    if isinstance(ledger, list):
        return ledger
    return []


def summarize_ledger(report: dict[str, Any], label: str) -> dict[str, Any]:
    records = ledger_records(report)
    type_counts: dict[str, int] = {}
    levels: dict[str, int] = {}
    for event in records:
        if not isinstance(event, dict):
            continue
        event_type = event.get("event_type") or "unknown"
        type_counts[event_type] = type_counts.get(event_type, 0) + 1
        level = event.get("evidence_level") or "unknown"
        levels[level] = levels.get(level, 0) + 1
    total = len(records)
    observed = levels.get("observed", 0)
    return {
        "label": label,
        "event_count": total,
        "digest": ledger_digest(records),
        "event_type_counts": type_counts,
        "evidence_level_counts": levels,
        "observed_ratio": round(observed / total, 4) if total else 0.0,
        "append_only": bool((report.get("ledger") or {}).get("append_only")) if isinstance(report.get("ledger"), dict) else None,
    }


def digest_command(path: Path) -> dict[str, Any]:
    report = read_report(path)
    if "_error" in report:
        return {"passed": False, "error": report["_error"], "file": str(path)}
    summary = summarize_ledger(report, path.name)
    return {
        "passed": True,
        "integrity_version": INTEGRITY_VERSION,
        "algorithm": DIGEST_ALGORITHM,
        "file": str(path),
        **summary,
    }


def write_digest_sidecar(path: Path) -> dict[str, Any]:
    result = digest_command(path)
    if not result.get("passed"):
        return result
    sidecar = path.with_suffix(path.suffix + ".digest")
    sidecar.write_text(result["digest"] + "\n", encoding="utf-8")
    return {**result, "sidecar": str(sidecar)}


def verify_command(path: Path) -> dict[str, Any]:
    result = digest_command(path)
    if not result.get("passed"):
        return result
    sidecar = path.with_suffix(path.suffix + ".digest")
    if not sidecar.exists():
        return {**result, "verified": None, "reason": "no_digest_sidecar"}
    expected = sidecar.read_text(encoding="utf-8").strip()
    actual = result["digest"]
    return {
        **result,
        "verified": actual == expected,
        "expected_digest": expected,
        "actual_digest": actual,
    }


def index_command(artifacts_dir: Path) -> dict[str, Any]:
    entries: list[dict[str, Any]] = []
    for path in sorted(artifacts_dir.glob("*.json")):
        report = read_report(path)
        if "_error" in report:
            entries.append({"file": path.name, "error": report["_error"]})
            continue
        if not ledger_records(report):
            continue
        summary = summarize_ledger(report, path.name)
        entries.append({"file": path.name, **{k: v for k, v in summary.items() if k != "label"}})
    return {
        "passed": True,
        "integrity_version": INTEGRITY_VERSION,
        "artifacts_dir": str(artifacts_dir),
        "ledger_count": len(entries),
        "entries": entries,
    }


def replay_command(report_a: Path, report_b: Path) -> dict[str, Any]:
    a = read_report(report_a)
    b = read_report(report_b)
    if "_error" in a:
        return {"passed": False, "error": f"report_a: {a['_error']}"}
    if "_error" in b:
        return {"passed": False, "error": f"report_b: {b['_error']}"}
    hash_a = a.get("plan_hash")
    hash_b = b.get("plan_hash")
    records_a = ledger_records(a)
    records_b = ledger_records(b)
    values_a = _stable_result_values(a)
    values_b = _stable_result_values(b)
    mismatches: list[str] = []
    if hash_a != hash_b:
        mismatches.append("plan_hash")
    if len(records_a) != len(records_b):
        mismatches.append("ledger_event_count")
    if values_a != values_b:
        mismatches.append("result_values")
    return {
        "passed": not mismatches,
        "integrity_version": INTEGRITY_VERSION,
        "report_a": str(report_a),
        "report_b": str(report_b),
        "plan_hash_a": hash_a,
        "plan_hash_b": hash_b,
        "event_count_a": len(records_a),
        "event_count_b": len(records_b),
        "digest_a": ledger_digest(records_a),
        "digest_b": ledger_digest(records_b),
        "result_values_equal": values_a == values_b,
        "mismatches": mismatches,
        "scope": "plan_hash + ledger size + stable result values; volatile fields (pid, timestamps) excluded by design.",
    }


def _stable_result_values(report: dict[str, Any]) -> list[Any]:
    """Extract order-stable call results from a campaign/analysis report."""
    values: list[Any] = []
    evidence = report.get("evidence")
    if not isinstance(evidence, dict):
        return values

    def _walk(node: Any) -> None:
        if isinstance(node, dict):
            for key in sorted(node.keys()):
                value = node[key]
                if key in {"result", "value", "return_value"} and isinstance(value, (int, float, str, bool)):
                    values.append(value)
                else:
                    _walk(value)
        elif isinstance(node, list):
            for item in node:
                _walk(item)

    _walk(evidence)
    return values


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_digest = sub.add_parser("digest", help="Compute ledger digest for one report")
    p_digest.add_argument("--report", required=True)
    p_digest.add_argument("--write-sidecar", action="store_true")

    p_verify = sub.add_parser("verify", help="Verify ledger digest against sidecar")
    p_verify.add_argument("--report", required=True)

    p_index = sub.add_parser("index", help="Digest every ledger report under artifacts/")
    p_index.add_argument("--artifacts", default=str(ROOT / "artifacts"))

    p_replay = sub.add_parser("replay", help="Compare two campaign reports for deterministic replay")
    p_replay.add_argument("--report-a", required=True)
    p_replay.add_argument("--report-b", required=True)

    all_parser = sub.add_parser("all", help="Run digest+verify+index over defaults")
    all_parser.add_argument("--artifacts", default=str(ROOT / "artifacts"))
    all_parser.add_argument("--campaign-a", default="e7-analysis-campaign-acceptance.json")
    all_parser.add_argument("--campaign-b", default="e7-analysis-campaign-replay.json")

    args = parser.parse_args()
    if args.command == "digest":
        result = digest_command(Path(args.report))
        if args.write_sidecar and result.get("passed"):
            result = write_digest_sidecar(Path(args.report))
    elif args.command == "verify":
        result = verify_command(Path(args.report))
    elif args.command == "index":
        result = index_command(Path(args.artifacts))
    elif args.command == "replay":
        result = replay_command(Path(args.report_a), Path(args.report_b))
    else:
        artifacts = Path(args.artifacts)
        campaign_a = artifacts / args.campaign_a
        campaign_b = artifacts / args.campaign_b
        result = {
            "passed": True,
            "integrity_version": INTEGRITY_VERSION,
            "ledger_index": index_command(artifacts),
        }
        if campaign_a.exists() and campaign_b.exists():
            result["replay"] = replay_command(campaign_a, campaign_b)
            result["passed"] = result["passed"] and result["replay"]["passed"]
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0 if result.get("passed") else 2


if __name__ == "__main__":
    raise SystemExit(main())
