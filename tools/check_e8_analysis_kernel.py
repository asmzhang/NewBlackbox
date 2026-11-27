"""Accept E8 stabilized analysis kernel facade."""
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

from e8_analysis_kernel import (  # noqa: E402
    E8AnalysisKernel,
    E8KernelError,
    FAILURE_KINDS,
    KERNEL_VERSION,
    SCHEMA_VERSION,
    capabilities,
    normalize_error,
    report_index,
)
from engine_session import TargetSession  # noqa: E402
from evidence_ledger import OFFSET_SPEC  # noqa: E402
from fixture_control import PACKAGE, start_fixture  # noqa: E402


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def make_analysis(pid: int, instance_id: str) -> dict:
    return {
        "analysis_id": "e8-kernel-smoke",
        "budget": {"max_targets": 2},
        "targets": [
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
        ],
    }


def verify(serial: str, pid: int) -> dict:
    checks, evidence = {}, {}
    root = REPO

    def check(name, condition):
        checks[name] = bool(condition)
        if not condition:
            raise AssertionError(name)

    caps = capabilities()
    check("kernel_version_pinned", KERNEL_VERSION == "e8-kernel-1.0")
    check("schema_version_pinned", SCHEMA_VERSION == "e8-report-schema-1.0")
    check("capabilities_shape", caps["analyses"] == ["java_binding", "native", "native_scope"])
    check("capabilities_no_new_primitives", caps["hooks_added"] is False and caps["ui"] is False)
    check("failure_kinds_complete", {
        "SPEC_ERROR", "BUDGET_EXCEEDED", "UNSUPPORTED", "CAPABILITY_FAILED",
        "RUNTIME_ERROR", "CALL_FAILED", "SCOPE_FAILED", "KERNEL_ERROR",
    } <= set(FAILURE_KINDS))

    norm = normalize_error(ValueError("bad spec"))
    check("normalize_spec_error", isinstance(norm, E8KernelError) and norm.kind == "SPEC_ERROR")
    class _BudgetLike(RuntimeError):
        kind = "E6_BUDGET_EXCEEDED"

    norm_budget = normalize_error(_BudgetLike("targets exceed budget"))
    check("normalize_budget_error", norm_budget.kind == "BUDGET_EXCEEDED")

    index = report_index(root / "artifacts")
    check("report_index_shape", set(index) >= {"kernel_version", "schema_version", "artifacts_dir", "report_count", "reports"})
    check("report_index_has_e7", any(r["report_type"] == "E7" for r in index["reports"]))
    evidence["report_index_count"] = index["report_count"]

    with TargetSession(serial, pid, timeout=15) as session:
        check("fixture_package", session.runtime.get("package") == PACKAGE)
        check("runtime_capability", session.runtime_revision >= 3)
        caps_live = capabilities(session)
        check("live_capability_gate", caps_live["runtime_capable"] is True)

        libc_instances = session.modules("libc.so", limit=64).get("instances", [])
        libc = next((item for item in libc_instances
                     if "/apex/com.android.runtime/lib64/bionic/libc.so" in str(item.get("path", ""))), None)
        check("libc_instance_available", libc is not None)
        instance_id = libc["instance_id"]

        kernel = E8AnalysisKernel(session)
        spec = make_analysis(pid, instance_id)
        wrapped = kernel.run_analysis(spec)
        check("facade_analysis_passed", wrapped["passed"] is True)
        check("facade_versioned", wrapped["kernel_version"] == KERNEL_VERSION and wrapped["schema_version"] == SCHEMA_VERSION)
        check("facade_offset_spec", wrapped["offset_spec"] == OFFSET_SPEC)
        check("facade_operation", wrapped["operation"] == "analysis")
        check("facade_call_value", wrapped["result"]["targets"]["libc-native-getpid"]["call_value"] == pid)
        evidence["analysis"] = {
            "analysis_id": wrapped["result"]["analysis_id"],
            "status": wrapped["result"]["status"],
            "ledger_summary": wrapped["result"]["ledger_summary"],
        }

        bad = json.loads(json.dumps(spec))
        bad["targets"][0]["return_type"] = "i128"
        try:
            kernel.run_analysis(bad)
        except E8KernelError as error:
            check("facade_unified_rejection", error.kind in {"SPEC_ERROR", "UNSUPPORTED"})
            evidence["unified_rejection"] = {"kind": error.kind, "message": str(error)}
        else:
            check("facade_unified_rejection", False)

    repo_hashes = {}
    for rel in ("tools/e8_analysis_kernel.py", "tools/check_e8_analysis_kernel.py",
                "tools/e6_analysis_session.py", "tools/e7_analysis_campaign.py",
                "tools/evidence_ledger.py", "native-instrumentation/src/bridge.c"):
        path = root / rel
        if path.exists():
            repo_hashes[rel] = sha256_file(path)
    evidence["local_hashes"] = repo_hashes
    evidence["git_heads"] = {}
    for name, cwd in (("NewBlackbox", root), ("frida-c", root.parent / "frida-c")):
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
        "kernel_version": KERNEL_VERSION,
        "schema_version": SCHEMA_VERSION,
        "offset_spec": OFFSET_SPEC,
        "evidence": evidence,
        "scope": "E8 stabilizes E0-E7 under one local facade with versioned schema, capability reporting, unified failure kinds, and a read-only report index.",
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
    print(json.dumps({k: v for k, v in result.items() if k != "evidence"}, ensure_ascii=True, indent=2))
    if not result["passed"]:
        raise SystemExit(1)
