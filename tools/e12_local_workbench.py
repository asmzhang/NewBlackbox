"""E12 local workbench: index, query, navigate, and export report metadata.

E12 is deliberately local and read-only. It adds no hooks, no trace sinks, no
native code, no transport, and no UI. It only turns existing E0-E11 artifacts
into a queryable local workbench and produces metadata-only reproducible
exports. No sample, SO, APK, report body, or memory dump bytes are exported.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
from pathlib import Path
from typing import Any, Iterable

WORKBENCH_VERSION = "e12-workbench-1.0"
INDEX_SCHEMA_VERSION = "e12-index-schema-1.0"
EXPORT_VERSION = "e12-export-1.0"


class E12WorkbenchError(RuntimeError):
    pass


def _default_artifacts_dir() -> Path:
    return Path(__file__).resolve().parents[1] / "artifacts"


def _checks_count(data: dict[str, Any]) -> int:
    checks = data.get("checks")
    if isinstance(checks, (dict, list)):
        return len(checks)
    return 0


def _collect_event_types(data: Any, depth: int = 0) -> list[str]:
    found: set[str] = set()
    if depth > 6:
        return []
    if isinstance(data, dict):
        for key, value in data.items():
            if key == "event_counts" and isinstance(value, dict):
                found.update(str(k) for k in value.keys())
            elif isinstance(value, (dict, list)):
                found.update(_collect_event_types(value, depth + 1))
    elif isinstance(data, list):
        for value in data[:64]:
            found.update(_collect_event_types(value, depth + 1))
    return sorted(found)


def classify_stage(name: str) -> str:
    if "p18-ctl-" in name or name.startswith("p18-"):
        return "P18"
    if name.startswith("e0-query") or "ledger" in name:
        return "E0"
    if name.startswith("p1core") or name.startswith("p1-core") or name.startswith("p1-probe"):
        return "P1-core"
    if name.startswith("p2-"):
        return "P2"
    if re.match(r"^e\d+-reg-check_", name):
        return "P17"
    if re.match(r"^e\d+-reg-summary", name) or name.startswith("p17-"):
        return "P17"
    match = re.match(r"^e(\d+)-", name)
    if match:
        return "E" + match.group(1)
    # Regression runners write reg-<stage>.json, which carries no stage prefix
    # of its own; recognise them so a runner-produced directory still indexes.
    match = re.match(r"^reg-e(\d+)\.json$", name)
    if match:
        return "E" + match.group(1)
    if name.startswith("reg-p1core"):
        return "P1-core"
    if name.startswith("reg-check_") or name.startswith("reg-p17"):
        return "P17"
    return "other"


def classify_kind(name: str) -> str:
    if "acceptance" in name or name.startswith("p18-ctl-"):
        return "acceptance"
    if "ledger" in name or name.startswith("e0-query"):
        return "ledger"
    if "summary" in name:
        return "summary"
    if "probe" in name:
        return "probe"
    if "-reg-" in name or "regression" in name:
        return "regression"
    return "report"


def _entry_for_path(path: Path) -> dict[str, Any]:
    stat = path.stat()
    base = {
        "name": path.name,
        "path": str(path),
        "stage": classify_stage(path.name),
        "kind": classify_kind(path.name),
        "size": stat.st_size,
        "mtime": stat.st_mtime,
        "error": None,
        "passed": False,
        "checks_count": 0,
        "event_types": [],
        "pid": None,
        "serial": None,
        "plan_hash": None,
        "offset_spec": None,
    }
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as error:
        base["error"] = "invalid_json"
        return base
    if not isinstance(data, dict):
        base["error"] = "non_object_report"
        return base
    base.update({
        "passed": bool(data.get("passed", False)),
        "checks_count": _checks_count(data),
        "event_types": _collect_event_types(data),
        "pid": data.get("pid"),
        "serial": data.get("serial"),
        "plan_hash": data.get("plan_hash"),
        "offset_spec": data.get("offset_spec"),
    })
    return base


def build_index(artifacts_dir: str | Path | None = None) -> dict[str, Any]:
    root = Path(artifacts_dir) if artifacts_dir is not None else _default_artifacts_dir()
    entries: list[dict[str, Any]] = []
    if root.exists():
        for path in sorted(root.glob("*.json")):
            if path.is_file():
                entries.append(_entry_for_path(path))
    passed_count = sum(1 for entry in entries if entry.get("passed"))
    error_count = sum(1 for entry in entries if entry.get("error"))
    return {
        "workbench_version": WORKBENCH_VERSION,
        "index_schema_version": INDEX_SCHEMA_VERSION,
        "artifacts_dir": str(root),
        "report_count": len(entries),
        "passed_count": passed_count,
        "error_count": error_count,
        "entries": entries,
    }


def _entries(index: dict[str, Any]) -> list[dict[str, Any]]:
    entries = index.get("entries")
    if not isinstance(entries, list):
        raise E12WorkbenchError("invalid_index")
    return entries


def query(
    index: dict[str, Any],
    *,
    stage: str | None = None,
    kind: str | None = None,
    passed: bool | None = None,
    event_type: str | None = None,
    name_contains: str | None = None,
) -> dict[str, Any]:
    matches: list[dict[str, Any]] = []
    for entry in _entries(index):
        if stage is not None and entry.get("stage") != stage:
            continue
        if kind is not None and entry.get("kind") != kind:
            continue
        if passed is not None and bool(entry.get("passed")) != passed:
            continue
        if event_type is not None and event_type not in entry.get("event_types", []):
            continue
        if name_contains is not None and name_contains.lower() not in str(entry.get("name", "")).lower():
            continue
        matches.append(entry)
    return {
        "workbench_version": WORKBENCH_VERSION,
        "filters": {
            "stage": stage,
            "kind": kind,
            "passed": passed,
            "event_type": event_type,
            "name_contains": name_contains,
        },
        "count": len(matches),
        "results": matches,
    }


def navigate(
    index: dict[str, Any],
    *,
    stage: str | None = None,
    kind: str | None = None,
    since: float | None = None,
    name_contains: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    matches = query(index, stage=stage, kind=kind, name_contains=name_contains)["results"]
    if since is not None:
        matches = [entry for entry in matches if float(entry.get("mtime", 0)) >= float(since)]
    matches = sorted(matches, key=lambda entry: float(entry.get("mtime", 0)), reverse=True)[:limit]
    return {
        "workbench_version": WORKBENCH_VERSION,
        "navigation": {
            "stage": stage,
            "kind": kind,
            "since": since,
            "name_contains": name_contains,
            "limit": limit,
        },
        "count": len(matches),
        "results": [
            {
                key: entry.get(key)
                for key in ("name", "path", "stage", "kind", "passed", "checks_count", "mtime", "error")
            }
            for entry in matches
        ],
    }


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _git_head(path: Path) -> str:
    try:
        result = subprocess.run(
            ["git", "-C", str(path), "rev-parse", "HEAD"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=10,
            check=False,
        )
    except Exception:
        return "unavailable"
    if result.returncode != 0:
        return "unavailable"
    return result.stdout.strip()


def capabilities() -> dict[str, Any]:
    return {
        "workbench_version": WORKBENCH_VERSION,
        "index_schema_version": INDEX_SCHEMA_VERSION,
        "export_version": EXPORT_VERSION,
        "index": True,
        "query": True,
        "navigate": True,
        "export_metadata": True,
        "hooks_added": False,
        "native_code_added": False,
        "network_transport": False,
        "ui": False,
        "no_sample_bytes": True,
    }


def export_report(
    report: str | Path,
    *,
    artifacts_dir: str | Path | None = None,
    workspace_root: str | Path | None = None,
) -> dict[str, Any]:
    artifacts = Path(artifacts_dir) if artifacts_dir is not None else _default_artifacts_dir()
    candidate = Path(report)
    if not candidate.is_absolute() and not candidate.exists():
        candidate = artifacts / report
    if not candidate.exists() or not candidate.is_file():
        raise E12WorkbenchError("report_not_found")
    try:
        data = json.loads(candidate.read_text(encoding="utf-8"))
    except Exception as error:
        raise E12WorkbenchError("invalid_json") from error
    if not isinstance(data, dict):
        raise E12WorkbenchError("non_object_report")

    root = Path(workspace_root) if workspace_root is not None else artifacts.parent
    frida_root = root.parent / "frida-c"
    relative_report = candidate.name
    metadata: dict[str, Any] = {
        "export_version": EXPORT_VERSION,
        "workbench_version": WORKBENCH_VERSION,
        "index_schema_version": INDEX_SCHEMA_VERSION,
        "stage": classify_stage(candidate.name),
        "kind": classify_kind(candidate.name),
        "passed": bool(data.get("passed", False)),
        "checks_count": _checks_count(data),
        "report": {
            "name": relative_report,
            "sha256": _sha256_file(candidate),
            "size": candidate.stat().st_size,
        },
        "git_heads": {
            "NewBlackbox": _git_head(root),
            "frida-c": _git_head(frida_root) if frida_root.exists() else "unavailable",
        },
        "local_hashes": {},
        "offset_spec": data.get("offset_spec"),
        "no_sample_bytes": True,
        "body_included": False,
        "boundary": (
            "Metadata-only export. No sample, SO, APK, report body, memory dump "
            "bytes, or raw evidence payload is included."
        ),
    }
    for key in (
        "pid",
        "serial",
        "plan_hash",
        "campaign_id",
        "analysis_id",
        "batch_id",
        "batch_version",
        "control_version",
        "matrix_version",
        "kernel_version",
        "schema_version",
        "checks_total",
        "checks_passed",
        "total",
        "event_name",
    ):
        value = data.get(key)
        if isinstance(value, (str, int, float, bool)):
            metadata[key] = value

    hash_targets = [
        root / "tools/e12_local_workbench.py",
        root / "tools/e8_analysis_kernel.py",
        root / "tools/e11_batch_analysis.py",
        root / "tools/evidence_ledger.py",
        root / "native-instrumentation/src/bridge.c",
        frida_root / "deps/npm-gumjs-runtime/node_modules/frida-java-bridge/lib/android.js",
    ]
    for target in hash_targets:
        if target.exists() and target.is_file():
            try:
                metadata["local_hashes"][str(target)] = _sha256_file(target)
            except OSError:
                metadata["local_hashes"][str(target)] = "unreadable"
    return metadata


def _write_json(path: str | Path | None, payload: dict[str, Any]) -> None:
    text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if path is None:
        print(text, end="")
        return
    output = Path(path)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(text, encoding="utf-8")


def _parse_bool(value: str | None) -> bool | None:
    if value is None:
        return None
    if value.lower() in {"1", "true", "yes"}:
        return True
    if value.lower() in {"0", "false", "no"}:
        return False
    raise E12WorkbenchError("invalid_boolean_filter")


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="E12 local workbench")
    parser.add_argument("--artifacts", default=str(_default_artifacts_dir()))
    sub = parser.add_subparsers(dest="command", required=True)

    index_parser = sub.add_parser("index")
    index_parser.add_argument("--output")

    query_parser = sub.add_parser("query")
    query_parser.add_argument("--stage")
    query_parser.add_argument("--kind")
    query_parser.add_argument("--passed")
    query_parser.add_argument("--event-type")
    query_parser.add_argument("--name-contains")
    query_parser.add_argument("--output")

    nav_parser = sub.add_parser("navigate")
    nav_parser.add_argument("--stage")
    nav_parser.add_argument("--kind")
    nav_parser.add_argument("--since", type=float)
    nav_parser.add_argument("--name-contains")
    nav_parser.add_argument("--limit", type=int, default=50)
    nav_parser.add_argument("--output")

    export_parser = sub.add_parser("export")
    export_parser.add_argument("--report", required=True)
    export_parser.add_argument("--workspace-root")
    export_parser.add_argument("--output")

    args = parser.parse_args(list(argv) if argv is not None else None)
    artifacts = Path(args.artifacts)

    if args.command == "index":
        _write_json(args.output, build_index(artifacts))
    elif args.command == "query":
        _write_json(args.output, query(
            build_index(artifacts),
            stage=args.stage,
            kind=args.kind,
            passed=_parse_bool(args.passed),
            event_type=args.event_type,
            name_contains=args.name_contains,
        ))
    elif args.command == "navigate":
        _write_json(args.output, navigate(
            build_index(artifacts),
            stage=args.stage,
            kind=args.kind,
            since=args.since,
            name_contains=args.name_contains,
            limit=args.limit,
        ))
    elif args.command == "export":
        _write_json(args.output, export_report(
            args.report,
            artifacts_dir=artifacts,
            workspace_root=args.workspace_root,
        ))
    else:
        raise E12WorkbenchError("unknown_command")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
