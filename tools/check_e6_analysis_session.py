"""Accept E6 unified declarative programmable analysis session."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import traceback

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))

from e6_analysis_session import E6AnalysisSession, validate_analysis_spec  # noqa: E402
from e5_generalized_scope import ScopeBudgetError  # noqa: E402
from engine_session import TargetSession  # noqa: E402
from evidence_ledger import EvidenceLedger, OFFSET_SPEC  # noqa: E402
from fixture_control import PACKAGE, start_fixture  # noqa: E402


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify(serial: str, pid: int) -> dict:
    checks, evidence = {}, {}
    ledger = EvidenceLedger("e6-acceptance")

    def check(name, condition):
        checks[name] = bool(condition)
        if not condition:
            raise AssertionError(name)

    with TargetSession(serial, pid, timeout=15) as session:
        check("fixture_package", session.runtime.get("package") == PACKAGE)
        check("runtime_capability", session.runtime_revision >= 3)

        libc_instances = session.modules("libc.so", limit=64).get("instances", [])
        libc = next((item for item in libc_instances
                     if "/apex/com.android.runtime/lib64/bionic/libc.so" in str(item.get("path", ""))), None)
        check("libc_instance_available", libc is not None)
        instance_id = libc["instance_id"]
        evidence["libc_instance"] = libc

        spec = {
            "analysis_id": "e6-mixed-analysis",
            "budget": {"max_targets": 4},
            "targets": [
                {
                    "id": "fixture-java-binding",
                    "kind": "java_binding",
                    "class_name": "dev.nativeengine.fixture.Fixture",
                    "method": "nativeAdd",
                    "argument_types": ["int", "int"],
                    "return_type": "int",
                    "loader_id": "unknown",
                    "call": {
                        "arguments": [{"type": "int", "value": 20}, {"type": "int", "value": 22}],
                        "expected_value": 42,
                        "timeout_ms": 10000,
                    },
                },
                {
                    "id": "libc-native-getpid",
                    "kind": "native",
                    "module_name": "libc.so",
                    "instance_id": instance_id,
                    "symbol": "getpid",
                    "return_type": "i32",
                    "arguments": [],
                    "expected_value": pid,
                    "path_fragment": "/apex/com.android.runtime/lib64/bionic/libc.so",
                    "timeout_ms": 10000,
                    "loader_id": "unknown",
                },
                {
                    "id": "libc-scope-getpid",
                    "kind": "native_scope",
                    "instance_id": instance_id,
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
            ],
        }
        normalized = validate_analysis_spec(spec)
        check("spec_validation", normalized["analysis_id"] == "e6-mixed-analysis")
        check("spec_target_count", len(normalized["targets"]) == 3)

        kernel = E6AnalysisSession(session, ledger)
        report = kernel.run_analysis(spec)
        evidence["analysis"] = {
            "analysis_id": report["analysis_id"],
            "status": report["status"],
            "target_count": len(report["targets"]),
            "unresolved": report["unresolved"],
            "ledger_summary": report["ledger_summary"],
        }
        check("analysis_passed", report["passed"] is True)
        check("analysis_status_completed", report["status"] == "completed")
        check("fixture_binding_resolved",
              report["targets"]["fixture-java-binding"]["binding"].get("native_address_state") == "resolved")
        check("fixture_binding_path_offset", bool(
              report["targets"]["fixture-java-binding"]["binding"].get("so_instance", {}).get("path")))
        check("fixture_java_call_value", report["targets"]["fixture-java-binding"]["call_value"] == 42)
        check("libc_native_distinct_path",
              report["targets"]["libc-native-getpid"]["subject"]["so_path"] !=
              report["targets"]["fixture-java-binding"]["binding"]["so_instance"]["path"])
        check("libc_native_call_value", report["targets"]["libc-native-getpid"]["call_value"] == pid)
        scope_result = report["targets"]["libc-scope-getpid"]
        check("libc_scope_call_value", scope_result["call_value"] == pid)
        check("libc_scope_sources_present", set(scope_result["sources"]) >= {"native", "trace"})
        check("libc_scope_events_observed", scope_result["event_count"] > 0)
        check("libc_scope_partial", scope_result["completeness"] == "partial")
        check("unresolved_declared", any("loader identity unknown" in item for item in report["unresolved"]))

        records = ledger.records
        event_types = [r["event_type"] for r in records]
        check("analysis_started_written", "e6_analysis_started" in event_types)
        check("target_results_written", sum(1 for r in records if r["event_type"] == "e6_target_result") == 3)
        check("analysis_completed_written", "e6_analysis_completed" in event_types)
        check("call_results_written", sum(1 for r in records if r["event_type"] == "active_call_result") >= 3)
        check("tombstones_written", sum(1 for r in records if r["event_type"] == "call_invalidation") >= 3)
        check("no_fabricated_register_natives", "register_natives" not in event_types)
        check("all_ledger_events_observed", all(r["evidence_level"] == "observed" for r in records))
        check("offset_spec_pinned", report["offset_spec"] == OFFSET_SPEC)
        check("source_call_id_rule_declared", all(
            "task-local" in str(r["raw"].get("link_rule", ""))
            for r in records if r["event_type"] == "generalized_scope_link"))

        bad_spec = json.loads(json.dumps(spec))
        bad_spec["targets"] = bad_spec["targets"][:1]
        bad_spec["targets"][0]["kind"] = "native_scope"
        try:
            validate_analysis_spec(bad_spec)
        except (ScopeBudgetError, Exception) as error:
            evidence["invalid_spec_rejection"] = f"{type(error).__name__}: {error}"
            check("invalid_spec_rejected", True)
        else:
            check("invalid_spec_rejected", False)

        evidence["ledger_summary"] = report["ledger_summary"]
        repo = Path(__file__).resolve().parents[1]
        hashes = {}
        for rel in ("tools/e6_analysis_session.py", "tools/check_e6_analysis_session.py",
                    "tools/e1_call_kernel.py", "tools/e4_target_adapter.py",
                    "tools/e5_generalized_scope.py", "tools/evidence_ledger.py",
                    "native-instrumentation/src/bridge.c"):
            path = repo / rel
            if path.exists():
                hashes[rel] = sha256_file(path)
        evidence["local_hashes"] = hashes
        evidence["git_heads"] = {}
        for name, cwd in (("NewBlackbox", repo), ("frida-c", repo.parent / "frida-c")):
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
        "offset_spec": OFFSET_SPEC,
        "evidence": evidence,
        "ledger": ledger.to_dict(),
        "scope": "E6 composes E0-E5 into one declarative analysis session; all facts stay local, loader ambiguity is retained, and no causal claim is fabricated.",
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
