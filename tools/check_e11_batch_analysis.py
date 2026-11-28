"""Accept E11 batch analysis primitives on device 3e6f1443."""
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

from e11_batch_analysis import (  # noqa: E402
    BATCH_VERSION,
    E11BudgetError,
    E11BatchAnalysis,
    E11SpecError,
    E11UnsupportedError,
    probe_memory_dump_capability,
    validate_batch_spec,
)
from checklib import dict_check  # noqa: E402
from engine_session import TargetSession  # noqa: E402
from evidence_ledger import EvidenceLedger, OFFSET_SPEC  # noqa: E402
from fixture_control import PACKAGE, start_fixture  # noqa: E402


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def make_batch(pid: int, fixture_instance_id: str, libc_instance_id: str) -> dict:
    return {
        "batch_id": "e11-batch-acceptance",
        "budget": {
            "timeout_ms": 10000,
            "max_items": 8,
            "max_events": 256,
            "release_after": True,
        },
        "items": [
            {
                "id": "fixture-java-add",
                "kind": "java_call",
                "class_name": "dev.nativeengine.fixture.Fixture",
                "method": "nativeAdd",
                "argument_types": ["int", "int"],
                "return_type": "int",
                "arguments": [{"type": "int", "value": 20}, {"type": "int", "value": 22}],
                "expected_value": 42,
                "loader_id": "target",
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
                "loader_id": "unknown",
            },
            {
                "id": "libc-getpid",
                "kind": "native_call",
                "module_name": "libc.so",
                "instance_id": libc_instance_id,
                "symbol": "getpid",
                "return_type": "i32",
                "arguments": [],
                "expected_value": pid,
                "path_fragment": "/apex/com.android.runtime/lib64/bionic/libc.so",
                "loader_id": "unknown",
            },
            {
                "id": "libc-getpid-scope",
                "kind": "trace_scope",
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
                    "max_events": 128,
                    "budget": {"timeout_ms": 10000},
                },
            },
            {
                "id": "dump-capability",
                "kind": "memory_dump_probe",
                "module_name": "libc.so",
            },
        ],
    }


def verify(serial: str, pid: int) -> dict:
    checks, evidence = {}, {}

    check = dict_check(checks)  # audit ③: shared checker (checklib.py)

    with TargetSession(serial, pid, timeout=15) as session:
        check("fixture_package", session.runtime.get("package") == PACKAGE)
        check("runtime_capability", session.runtime_revision >= 3)
        fixtures = session.modules("libengine_fixture.so", limit=64).get("instances", [])
        check("fixture_instance_available", bool(fixtures))
        fixture = fixtures[0]
        libcs = session.modules("libc.so", limit=64).get("instances", [])
        libc = next((item for item in libcs
                     if "/apex/com.android.runtime/lib64/bionic/libc.so" in str(item.get("path", ""))), None)
        check("libc_instance_available", libc is not None)

        batch = make_batch(pid, fixture["instance_id"], libc["instance_id"])
        pre_validation = json.loads(json.dumps(batch))
        normalized = validate_batch_spec(batch)
        check("batch_spec_validation", normalized["batch_id"] == batch["batch_id"])
        # Audit regression guard: normalization must never mutate caller's spec.
        check("spec_input_not_mutated", batch == pre_validation)
        check("batch_item_count", len(normalized["items"]) == 5)
        check("item_kinds_present",
              {item["kind"] for item in normalized["items"]} ==
              {"java_call", "native_call", "trace_scope", "memory_dump_probe"})

        bad = json.loads(json.dumps(batch))
        bad["budget"]["timeout_ms"] = 0
        try:
            validate_batch_spec(bad)
        except E11BudgetError:
            check("bad_budget_rejected", True)
        else:
            check("bad_budget_rejected", False)
        dup = json.loads(json.dumps(batch))
        dup["items"][1]["id"] = dup["items"][0]["id"]
        try:
            validate_batch_spec(dup)
        except E11SpecError:
            check("duplicate_item_rejected", True)
        else:
            check("duplicate_item_rejected", False)
        bad_type = json.loads(json.dumps(batch))
        bad_type["items"][0]["arguments"][0]["type"] = "i128"
        try:
            validate_batch_spec(bad_type)
        except (E11UnsupportedError, E11SpecError, ValueError):
            check("unsupported_type_rejected", True)
        else:
            check("unsupported_type_rejected", False)

        dump_cap = probe_memory_dump_capability(session)
        check("memory_dump_capability_probe", isinstance(dump_cap.get("supported"), bool))
        check("memory_dump_no_bytes_attempted", dump_cap.get("no_bytes_attempted") is True)

        kernel = E11BatchAnalysis(session, EvidenceLedger("e11-acceptance"))
        result = kernel.run_batch(batch)
        evidence["result"] = {
            "status": result["status"],
            "items": result["items"],
            "failures": result["failures"],
            "unresolved": result["unresolved"],
            "ledger_summary": result["ledger_summary"],
        }
        check("batch_passed", result["passed"] is True)
        check("batch_status_completed", result["status"] == "completed")
        check("batch_id_matches", result["batch_id"] == batch["batch_id"])
        check("batch_versioned", result["batch_version"] == BATCH_VERSION)
        # Audit regression guard: report must name its true producer (was e8 residue).
        check("kernel_version_truthful", result["kernel_version"] == BATCH_VERSION)
        check("offset_spec_pinned", result["offset_spec"] == OFFSET_SPEC)
        check("no_failures", not result["failures"])

        rows = {row["id"]: row for row in result["items"]}
        check("fixture_java_call_value", rows["fixture-java-add"]["value"] == 42)
        check("fixture_native_call_value", rows["fixture-native-add"]["value"] == 42)
        check("libc_native_call_value", rows["libc-getpid"]["value"] == pid)
        check("distinct_module_annotations",
              rows["fixture-native-add"]["annotation"]["so_instance"]["path"] !=
              rows["libc-getpid"]["annotation"]["so_instance"]["path"])
        check("trace_scope_sources", set(rows["libc-getpid-scope"]["sources"]) >= {"native", "trace"})
        check("trace_scope_partial", rows["libc-getpid-scope"]["completeness"] == "partial")
        check("annotation_source_present",
              bool(rows["fixture-java-add"]["annotation"].get("source")))
        check("annotation_loader_explicit",
              bool(rows["fixture-java-add"]["annotation"].get("loader_id")))
        check("dump_probe_classification",
              rows["dump-capability"]["classification"] in {"dump_capability_supported", "dump_unsupported"})

        records = result["ledger"]["records"]
        event_types = [record["event_type"] for record in records]
        check("capability_gate_written", "e11_capability_gate" in event_types)
        check("batch_started_written", "e11_batch_started" in event_types)
        check("batch_results_written", event_types.count("e11_batch_result") >= 5)
        check("dump_capability_written", "e11_dump_capability" in event_types)
        check("batch_completed_written", "e11_batch_completed" in event_types)
        check("call_results_observed", "active_call_result" in event_types)
        check("tombstones_written", "call_invalidation" in event_types)
        check("all_ledger_events_observed", all(r["evidence_level"] == "observed" for r in records))
        check("no_fabricated_register_natives", "register_natives" not in event_types)
        dump_records = [r for r in records if r["event_type"] == "e11_dump_capability"]
        check("no_memory_dump_bytes",
              bool(dump_records) and all(
                  (r["raw"].get("no_bytes_attempted") is True) or
                  (r["raw"].get("capability", {}).get("no_bytes_attempted") is True)
                  for r in dump_records))

    hashes = {}
    for rel in ("tools/e11_batch_analysis.py", "tools/check_e11_batch_analysis.py",
                "tools/e1_call_kernel.py", "tools/e4_target_adapter.py",
                "tools/e5_generalized_scope.py", "tools/evidence_ledger.py"):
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
        "batch_id": "e11-batch-acceptance",
        "batch_version": BATCH_VERSION,
        "offset_spec": OFFSET_SPEC,
        "evidence": evidence,
        "ledger": result["ledger"],
        "scope": "E11 batches typed calls, bounded scope, and dump capability probes; unknown loader stays partial and no bytes are exported.",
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
    summary = {k: v for k, v in result.items() if k not in ("evidence", "ledger")}
    print(json.dumps(summary, ensure_ascii=True, indent=2))
    if not result["passed"]:
        raise SystemExit(1)
