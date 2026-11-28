"""Accept E9 generalization matrix on fixture + libc targets."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import traceback

TOOLS = Path(__file__).resolve().parent
REPO = TOOLS.parent
sys.path.insert(0, str(TOOLS))

from e9_generalization_matrix import (  # noqa: E402
    E9BudgetError,
    E9GeneralizationMatrix,
    E9SpecError,
    canonical_plan_hash,
    validate_matrix_spec,
)
from engine_session import TargetSession  # noqa: E402
from evidence_ledger import EvidenceLedger, OFFSET_SPEC  # noqa: E402
from fixture_control import PACKAGE, start_fixture  # noqa: E402


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def make_matrix(pid: int, fixture_instance_id: str, libc_instance_id: str) -> dict:
    return {
        "matrix_id": "e9-target-matrix",
        "budget": {"max_targets": 8, "timeout_ms": 10000},
        "targets": [
            {
                "id": "fixture-java-binding",
                "kind": "java_binding",
                "class_name": "dev.nativeengine.fixture.Fixture",
                "method": "nativeAdd",
                "argument_types": ["int", "int"],
                "return_type": "int",
                "loader_id": "unknown",
            },
            {
                "id": "fixture-native-add",
                "kind": "native_call",
                "module_name": "libengine_fixture.so",
                "instance_id": fixture_instance_id,
                "symbol": "fixture_add",
                "return_type": "i32",
                "arguments": [{"type": "i32", "value": 20}, {"type": "i32", "value": 22}],
                "expected_value": 42,
                "path_fragment": None,
                "timeout_ms": 10000,
                "loader_id": "unknown",
            },
            {
                "id": "libc-getpid-call",
                "kind": "native_call",
                "module_name": "libc.so",
                "instance_id": libc_instance_id,
                "symbol": "getpid",
                "return_type": "i32",
                "arguments": [],
                "expected_value": pid,
                "path_fragment": "/apex/com.android.runtime/lib64/bionic/libc.so",
                "timeout_ms": 10000,
                "loader_id": "unknown",
            },
            {
                "id": "libc-getpid-scope",
                "kind": "trace_scope",
                "loader_id": "unknown",
                "scope": {
                    "instance_id": libc_instance_id,
                    "symbol": "getpid",
                    "module": "libc.so",
                    "path_fragment": "/apex/com.android.runtime/lib64/bionic/libc.so",
                    "return_type": "i32",
                    "arguments": [],
                    "expected_value": pid,
                    "loader_id": "unknown",
                    "duration_ms": 10000,
                    "max_blocks": 2048,
                    "max_samples": 32,
                    "max_ms": 500,
                    "max_events": 256,
                    "budget": {"timeout_ms": 10000},
                },
            },
            {
                "id": "libc-unknown-symbol-rejection",
                "kind": "symbol_rejection",
                "module_name": "libc.so",
                "instance_id": libc_instance_id,
                # A name that cannot exist anywhere: bionic does export strlen on
                # API 29, so a real function name would make this row depend on
                # the device's symbol table instead of on the rejection contract.
                "symbol": "strlen_not_a_real_libc_export",
                "return_type": "i32",
                "arguments": [],
                "path_fragment": "/apex/com.android.runtime/lib64/bionic/libc.so",
                "timeout_ms": 10000,
                "expected_unsupported": True,
                "loader_id": "unknown",
            },
        ],
    }


def verify(serial: str, pid: int) -> dict:
    checks, evidence = {}, {}

    def check(name, condition):
        checks[name] = bool(condition)
        if not condition:
            raise AssertionError(name)

    with TargetSession(serial, pid, timeout=15) as session:
        check("fixture_package", session.runtime.get("package") == PACKAGE)
        check("runtime_capability", session.runtime_revision >= 3)

        fixture_instances = session.modules("libengine_fixture.so", limit=64).get("instances", [])
        check("fixture_instance_available", bool(fixture_instances))
        fixture = fixture_instances[0]
        libc_instances = session.modules("libc.so", limit=64).get("instances", [])
        libc = next((item for item in libc_instances
                     if "/apex/com.android.runtime/lib64/bionic/libc.so" in str(item.get("path", ""))), None)
        check("libc_instance_available", libc is not None)

        matrix = make_matrix(pid, fixture["instance_id"], libc["instance_id"])
        normalized = validate_matrix_spec(matrix)
        check("matrix_spec_validation", normalized["matrix_id"] == matrix["matrix_id"])
        check("matrix_target_count", len(normalized["targets"]) == 5)

        plan_hash = canonical_plan_hash(normalized)
        check("plan_hash_reproducible", plan_hash == canonical_plan_hash(normalized))
        check("plan_hash_pinned", len(plan_hash) == 64 and all(c in "0123456789abcdef" for c in plan_hash))

        bad = json.loads(json.dumps(matrix))
        bad["budget"]["max_targets"] = 0
        try:
            validate_matrix_spec(bad)
        except E9BudgetError:
            check("invalid_matrix_rejected", True)
        else:
            check("invalid_matrix_rejected", False)
        dup = json.loads(json.dumps(matrix))
        dup["targets"][1]["id"] = dup["targets"][0]["id"]
        try:
            validate_matrix_spec(dup)
        except E9SpecError:
            check("duplicate_target_rejected", True)
        else:
            check("duplicate_target_rejected", False)

        kernel = E9GeneralizationMatrix(session, EvidenceLedger("e9-acceptance"))
        result = kernel.run_matrix(matrix)
        evidence["matrix"] = {
            "matrix_id": result["matrix_id"],
            "plan_hash": result["plan_hash"],
            "status": result["status"],
            "classifications": sorted({row["classification"] for row in result["targets"]}),
            "unresolved": result["unresolved"],
            "ledger_summary": result["ledger_summary"],
        }
        check("matrix_passed", result["passed"] is True)
        check("matrix_status_completed", result["status"] == "completed")
        check("matrix_id_matches", result["matrix_id"] == matrix["matrix_id"])
        check("matrix_plan_hash_matches", result["plan_hash"] == plan_hash)
        check("offset_spec_pinned", result["offset_spec"] == OFFSET_SPEC)
        check("matrix_versioned", result["matrix_version"] == "e9-matrix-1.0")

        rows = {row["id"]: row for row in result["targets"]}
        classifications = {row["classification"] for row in result["targets"]}
        check("classifications_three_plus", len(classifications) >= 3)
        check("java_binding_resolved", rows["fixture-java-binding"]["classification"] == "java_binding_resolved")
        check("fixture_native_callable", rows["fixture-native-add"]["classification"] == "native_callable")
        check("fixture_native_value", rows["fixture-native-add"]["evidence"]["call_value"] == 42)
        check("libc_native_callable", rows["libc-getpid-call"]["classification"] == "native_callable")
        check("libc_native_value", rows["libc-getpid-call"]["evidence"]["call_value"] == pid)
        check("distinct_module_paths",
              rows["fixture-native-add"]["evidence"]["module_path"] != rows["libc-getpid-call"]["evidence"]["module_path"])
        check("trace_supported", rows["libc-getpid-scope"]["classification"] == "trace_supported")
        check("trace_partial_unknown_loader",
              rows["libc-getpid-scope"]["evidence"]["completeness"] == "partial")
        check("trace_sources_present", set(rows["libc-getpid-scope"]["evidence"]["sources"]) >= {"native", "trace"})
        check("symbol_rejection_recorded", rows["libc-unknown-symbol-rejection"]["classification"] == "rejected")

        records = kernel.ledger.records
        event_types = [record["event_type"] for record in records]
        check("matrix_started_written", "e9_matrix_started" in event_types)
        check("target_results_written", event_types.count("e9_target_result") >= 5)
        check("matrix_completed_written", "e9_matrix_completed" in event_types)
        check("call_results_written_observed",
              sum(1 for r in records if r["event_type"] == "active_call_result") >= 3)
        check("tombstones_written",
              sum(1 for r in records if r["event_type"] == "call_invalidation") >= 3)
        check("no_fabricated_register_natives", "register_natives" not in event_types)
        check("all_ledger_events_observed", all(r["evidence_level"] == "observed" for r in records))
        check("unresolved_declares_loader_unknown",
              any("loader identity unknown" in item for item in result["unresolved"]))

        evidence["ledger_summary"] = {
            "total": len(records),
            "event_counts": {name: event_types.count(name) for name in sorted(set(event_types))},
        }

    hashes = {}
    for rel in ("tools/e9_generalization_matrix.py", "tools/check_e9_generalization_matrix.py",
                "tools/e4_target_adapter.py", "tools/e5_generalized_scope.py",
                "tools/e8_analysis_kernel.py", "tools/evidence_ledger.py"):
        path = REPO / rel
        if path.exists():
            hashes[rel] = sha256_file(path)
    evidence["local_hashes"] = hashes
    evidence["git_heads"] = {}
    for name, cwd in (("NewBlackbox", REPO), ("frida-c", REPO.parent / "frida-c")):
        try:
            evidence["git_heads"][name] = subprocess.run(
                ["git", "rev-parse", "HEAD"], cwd=str(cwd), capture_output=True,
                text=True, check=True).stdout.strip()
        except Exception:
            evidence["git_heads"][name] = "unknown"

    return {
        "passed": all(checks.values()),
        "checks": checks,
        "serial": serial,
        "pid": pid,
        "matrix_id": "e9-target-matrix",
        "plan_hash": plan_hash,
        "offset_spec": OFFSET_SPEC,
        "evidence": evidence,
        "ledger": kernel.ledger.to_dict(),
        "scope": "E9 classifies observable target capabilities using verified E4/E1/E5 primitives; unknown loader and multi-instance boundaries remain explicit.",
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serial", required=True)
    parser.add_argument("--pid", type=int)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        result = verify(args.serial, args.pid or start_fixture(args.serial)[0])
    except Exception as error:
        result = {"passed": False, "error": str(error), "traceback": traceback.format_exc()}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in result.items() if k not in ("evidence", "ledger")}, ensure_ascii=True, indent=2))
    if not result["passed"]:
        raise SystemExit(1)
