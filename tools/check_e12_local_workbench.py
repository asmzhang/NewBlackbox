"""Local acceptance for the E12 local workbench.

No device connection is required. The check proves that E12 can index the
existing local reports, query/navigate them, export metadata-only reproducible
records, and survive malformed/non-object reports without crashing.
"""
from __future__ import annotations

import argparse
import json
import tempfile
from pathlib import Path
from typing import Any

from e12_local_workbench import (
    EXPORT_VERSION,
    INDEX_SCHEMA_VERSION,
    WORKBENCH_VERSION,
    E12WorkbenchError,
    build_index,
    capabilities,
    export_report,
    navigate,
    query,
)


REQUIRED_ACCEPTANCE = [
    "e1-kernel-acceptance.json",
    "e2-kernel-acceptance.json",
    "e3-kernel-acceptance.json",
    "e4-generalization-acceptance.json",
    "e5-generalized-scope-acceptance.json",
    "e6-programmable-session-acceptance.json",
    "e7-analysis-campaign-acceptance.json",
    "e8-kernel-acceptance.json",
    "e9-generalization-matrix-acceptance.json",
    "e10-controlled-execution-acceptance.json",
    "e11-batch-analysis-acceptance.json",
    "p1-core-acceptance.json",
    "p2-core-a-ledger.json",
    "p2-core-b-ledger.json",
]

REQUIRED_P17 = [
    "e11-reg-check_resident_handover.json",
    "e11-reg-check_engine_session.json",
    "e11-reg-check_java_service.json",
    "e11-reg-check_resident_scripts.json",
    "e11-reg-check_resident_native.json",
    "e11-reg-check_resident_trace.json",
    "e11-reg-check_async_calls.json",
    "e11-reg-check_phone_scripts.json",
    "e11-reg-check_instrumentation_protocol.json",
]


def _check(name: str, checks: dict[str, bool], condition: bool) -> None:
    checks[name] = bool(condition)


def _entry_map(index: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {entry.get("name"): entry for entry in index.get("entries", [])}


def verify(artifacts_dir: Path, workspace_root: Path) -> dict[str, Any]:
    checks: dict[str, bool] = {}
    index = build_index(artifacts_dir)
    by_name = _entry_map(index)

    _check("workbench_version_pinned", checks, index.get("workbench_version") == WORKBENCH_VERSION)
    _check("index_schema_pinned", checks, index.get("index_schema_version") == INDEX_SCHEMA_VERSION)
    _check("index_shape", checks, isinstance(index.get("entries"), list) and index.get("report_count") == len(index.get("entries", [])))
    _check("capabilities_no_new_primitives", checks, capabilities() == {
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
    })

    for name in REQUIRED_ACCEPTANCE:
        _check("index_has_" + name.replace(".json", ""), checks, name in by_name)
    for name in REQUIRED_P17:
        _check("index_has_" + name.replace(".json", ""), checks, name in by_name)

    e11 = by_name.get("e11-batch-analysis-acceptance.json", {})
    _check("e11_classified_acceptance", checks, e11.get("kind") == "acceptance" and e11.get("passed") is True)
    # E11 gained two unconditional checks in a7e3204 (kernel_version_truthful,
    # spec_input_not_mutated), so the old 37 pinned every host red. Pin the
    # current count instead of a historical one.
    _check("e11_checks_count", checks, e11.get("checks_count") == 39)

    query_stage = query(index, stage="E11")
    _check("query_stage_filters", checks, query_stage.get("count", 0) >= 1 and all(entry.get("stage") == "E11" for entry in query_stage.get("results", [])))
    query_kind = query(index, kind="acceptance")
    _check("query_kind_filters", checks, query_kind.get("count", 0) >= len(REQUIRED_ACCEPTANCE) and all(entry.get("kind") == "acceptance" for entry in query_kind.get("results", [])))
    query_passed = query(index, passed=True)
    _check("query_passed_filters", checks, query_passed.get("count", 0) >= 1 and all(entry.get("passed") is True for entry in query_passed.get("results", [])))
    query_failed = query(index, passed=False)
    _check("query_failed_filters", checks, all(entry.get("passed") is False for entry in query_failed.get("results", [])))
    query_name = query(index, name_contains="e11-batch")
    _check("query_name_filters", checks, query_name.get("count") == 1 and query_name["results"][0].get("name") == "e11-batch-analysis-acceptance.json")

    event_sources = [entry for entry in index.get("entries", []) if entry.get("event_types")]
    if event_sources:
        event_type = event_sources[0]["event_types"][0]
        query_event = query(index, event_type=event_type)
        _check("query_event_type_filters", checks, all(event_type in entry.get("event_types", []) for entry in query_event.get("results", [])))
    else:
        _check("query_event_type_filters", checks, False)

    nav = navigate(index, stage="E11", kind="acceptance", limit=5)
    _check("navigate_locates_report", checks, nav.get("count", 0) >= 1 and nav["results"][0].get("name") == "e11-batch-analysis-acceptance.json")
    nav_limit = navigate(index, limit=3)
    _check("navigate_limit", checks, nav_limit.get("count") == 3)

    exported = export_report("e11-batch-analysis-acceptance.json", artifacts_dir=artifacts_dir, workspace_root=workspace_root)
    _check("export_version_pinned", checks, exported.get("export_version") == EXPORT_VERSION)
    _check("export_has_report_hash", checks, isinstance(exported.get("report", {}).get("sha256"), str) and len(exported["report"]["sha256"]) == 64)
    _check("export_has_git_heads", checks, isinstance(exported.get("git_heads"), dict) and "NewBlackbox" in exported["git_heads"])
    _check("export_has_local_hashes", checks, isinstance(exported.get("local_hashes"), dict) and len(exported["local_hashes"]) >= 1)
    _check("export_offset_spec", checks, exported.get("offset_spec") == "api33-arm64:jni16/quick24")
    _check("export_no_sample_bytes", checks, exported.get("no_sample_bytes") is True and exported.get("body_included") is False)
    _check("export_no_raw_body", checks, "checks" not in exported and "evidence" not in exported)

    with tempfile.TemporaryDirectory(prefix="e12-malformed-") as temp_dir:
        temp = Path(temp_dir)
        (temp / "bad.json").write_text("{not json", encoding="utf-8")
        (temp / "list.json").write_text("[]", encoding="utf-8")
        malformed = build_index(temp)
        bad = _entry_map(malformed).get("bad.json", {})
        list_report = _entry_map(malformed).get("list.json", {})
        _check("malformed_report_marked", checks, bad.get("error") == "invalid_json" and bad.get("passed") is False)
        _check("non_object_report_marked", checks, list_report.get("error") == "non_object_report" and list_report.get("passed") is False)
        try:
            export_report("bad.json", artifacts_dir=temp, workspace_root=workspace_root)
            rejected = False
        except E12WorkbenchError:
            rejected = True
        _check("export_rejects_malformed", checks, rejected)

    result = {
        "passed": all(checks.values()),
        "checks": checks,
        "workbench_version": WORKBENCH_VERSION,
        "index_schema_version": INDEX_SCHEMA_VERSION,
        "export_version": EXPORT_VERSION,
        "evidence": {
            "index_report_count": index.get("report_count"),
            "index_passed_count": index.get("passed_count"),
            "index_error_count": index.get("error_count"),
            "query_stage_e11_count": query_stage.get("count"),
            "query_kind_acceptance_count": query_kind.get("count"),
            "navigate_e11_count": nav.get("count"),
            "export": {
                "stage": exported.get("stage"),
                "kind": exported.get("kind"),
                "passed": exported.get("passed"),
                "checks_count": exported.get("checks_count"),
                "report_sha256": exported.get("report", {}).get("sha256"),
                "no_sample_bytes": exported.get("no_sample_bytes"),
            },
        },
        "scope": "E12 only indexes/queries/navigates/metadata-exports existing local reports; no runtime primitives, transport, sample bytes, or UI.",
    }
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify E12 local workbench")
    parser.add_argument("--artifacts", default=str(Path(__file__).resolve().parents[1] / "artifacts"))
    parser.add_argument("--workspace-root", default=str(Path(__file__).resolve().parents[1]))
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    result = verify(Path(args.artifacts), Path(args.workspace_root))
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({
        "passed": result["passed"],
        "checks_total": len(result["checks"]),
        "checks_passed": sum(1 for value in result["checks"].values() if value),
        "output": str(output),
    }, ensure_ascii=False))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
