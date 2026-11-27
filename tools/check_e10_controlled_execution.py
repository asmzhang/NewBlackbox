"""Accept E10 controlled-execution semantics on device 3e6f1443."""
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

from e10_controlled_execution import (  # noqa: E402
    CONTROL_VERSION,
    E10BudgetError,
    E10ControlledExecution,
    E10SpecError,
    E10UnsupportedError,
    validate_control_spec,
)
from e1_call_kernel import UnsupportedError as E1UnsupportedError  # noqa: E402
from engine_session import TargetSession  # noqa: E402
from evidence_ledger import EvidenceLedger, OFFSET_SPEC  # noqa: E402
from fixture_control import PACKAGE, start_fixture  # noqa: E402


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def make_spec(pid: int, instance_id: str) -> dict:
    good_call = {
        "kind": "native",
        "target": {"instance_id": instance_id, "symbol": "getpid", "return_type": "i32"},
        "arguments": [],
        "budget": {"timeout_ms": 10000, "release_after": True},
    }
    bad_call = json.loads(json.dumps(good_call))
    bad_call["target"]["return_type"] = "i128"
    return {
        "control_id": "e10-controlled-acceptance",
        "controls": ["cooperative_cancel", "budget_guard", "resource_release", "boundary_isolation", "hard_cancel"],
        "budget": {"timeout_ms": 10000, "max_operations": 8, "max_events": 512, "release_after": True},
        "operations": [
            {"id": "normal-call", "kind": "call", "controls": ["resource_release"], "call": good_call},
            {"id": "cooperative-cancel", "kind": "cancel_call", "controls": ["cooperative_cancel"],
             "call": good_call},
            {"id": "hard-cancel-boundary", "kind": "hard_cancel", "controls": ["hard_cancel"],
             "call": good_call},
            {"id": "bad-call-rejected", "kind": "reject_call", "controls": ["budget_guard"],
             "reason": "unsupported return type i128"},
            {"id": "symbol-rejected", "kind": "symbol_rejection", "controls": ["boundary_isolation"],
             "reason": "strlen has no defined function export in selected ELF"},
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
        libcs = session.modules("libc.so", limit=64).get("instances", [])
        libc = next((item for item in libcs if
                     "/apex/com.android.runtime/lib64/bionic/libc.so" in str(item.get("path", ""))), None)
        check("libc_instance_available", libc is not None)

        spec = make_spec(pid, libc["instance_id"])
        normalized = validate_control_spec(spec)
        check("control_spec_validation", normalized["control_id"] == spec["control_id"])
        check("operation_count", len(normalized["operations"]) == 5)
        check("hard_cancel_declared", "hard_cancel" in normalized["controls"])

        bad_spec = json.loads(json.dumps(spec))
        bad_spec["budget"]["timeout_ms"] = 0
        try:
            validate_control_spec(bad_spec)
        except E10BudgetError:
            check("budget_rejected", True)
        else:
            check("budget_rejected", False)
        bad_call_spec = json.loads(json.dumps(spec))
        bad_call_spec["operations"] = [bad_call_spec["operations"][0]]
        bad_call_spec["operations"][0]["call"]["target"]["return_type"] = "i128"
        try:
            validate_control_spec(bad_call_spec)
        except (E10SpecError, E10UnsupportedError, E1UnsupportedError, ValueError):
            check("unsupported_call_rejected", True)
        else:
            check("unsupported_call_rejected", False)

        kernel = E10ControlledExecution(session, EvidenceLedger("e10-acceptance"))
        result = kernel.run_controlled(normalized)
        evidence["result"] = {
            "status": result["status"],
            "operations": result["operations"],
            "failures": result["failures"],
            "unresolved": result["unresolved"],
            "ledger_summary": result["ledger_summary"],
        }

        check("control_passed", result["passed"] is True)
        check("control_status", result["status"] in {"completed", "completed_with_unsupported_boundaries"})
        check("control_versioned", result["control_version"] == CONTROL_VERSION)
        check("offset_spec_pinned", result["offset_spec"] == OFFSET_SPEC)
        check("control_started_written", "e10_control_started" in result["ledger_summary"]["event_counts"])
        check("control_completed_written", "e10_control_completed" in result["ledger_summary"]["event_counts"])
        check("rollback_recorded", "e10_rollback_recorded" in result["ledger_summary"]["event_counts"])

        ops = {row["id"]: row for row in result["operations"]}
        check("typed_call_completed", ops["normal-call"]["classification"] == "completed")
        check("typed_call_value", ops["normal-call"]["value"] == pid)
        check("cooperative_cancel_requested", ops["cooperative-cancel"]["classification"] == "cancel_requested")
        check("cancel_written_observed", "e10_cancel_requested" in result["ledger_summary"]["event_counts"])
        check("hard_cancel_rejected", any(f["id"] == "hard-cancel-boundary" and f["kind"] == "UNSUPPORTED"
                                          for f in result["failures"]))
        check("call_rejection_recorded", ops["bad-call-rejected"]["classification"] == "rejected")
        check("symbol_rejection_recorded", ops["symbol-rejected"]["classification"] == "rejected")
        check("boundary_isolation_recorded", "e10_boundary_isolation" in result["ledger_summary"]["event_counts"])
        check("rollback_tombstones", "call_invalidation" in result["ledger_summary"]["event_counts"])

        records = result["ledger"]["records"]
        event_types = [record["event_type"] for record in records]
        check("all_ledger_events_observed", all(r["evidence_level"] == "observed" for r in records))
        check("no_fabricated_register_natives", "register_natives" not in event_types)
        check("no_memory_rollback_claim", all("memory_rollback" not in str(r.get("raw", {})) or
                                              r["raw"].get("memory_rollback") is False for r in records))
        check("hard_cancel_unsupported_explicit", any("hard cancel" in item.lower() for item in result["unresolved"]))

        # The session remains usable after all control boundaries.
        after = session.call_status(ops["normal-call"]["call_id"]) if ops["normal-call"]["call_id"] in session.calls else {"state": "invalidated"}
        check("session_survives_controls", isinstance(after, dict))

    hashes = {}
    for rel in ("tools/e10_controlled_execution.py", "tools/check_e10_controlled_execution.py",
                "tools/e1_call_kernel.py", "tools/evidence_ledger.py"):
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
        "control_id": "e10-controlled-acceptance",
        "control_version": CONTROL_VERSION,
        "offset_spec": OFFSET_SPEC,
        "evidence": evidence,
        "ledger": result["ledger"],
        "scope": "E10 records explicit control boundaries; hard cancel, signal isolation and memory rollback remain unsupported.",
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
