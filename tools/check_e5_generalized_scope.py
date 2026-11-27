"""Accept E5 generalized native trace/scope on a non-fixture target (libc)."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import traceback

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))

from e5_generalized_scope import (  # noqa: E402
    E5Error,
    E5GeneralizedScope,
    ScopeBudgetError,
    validate_generalized_scope_spec,
)
from engine_session import TargetSession  # noqa: E402
from evidence_ledger import EvidenceLedger, OFFSET_SPEC  # noqa: E402
from fixture_control import PACKAGE, start_fixture  # noqa: E402


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify(serial: str, pid: int) -> dict:
    checks, evidence = {}, {}
    ledger = EvidenceLedger("e5-acceptance")

    def check(name, condition):
        checks[name] = bool(condition)
        if not condition:
            raise AssertionError(name)

    with TargetSession(serial, pid, timeout=15) as session:
        check("fixture_package", session.runtime.get("package") == PACKAGE)
        check("runtime_capability", session.runtime_revision >= 3)

        instances = session.modules("libc.so", limit=64).get("instances", [])
        libc = next((item for item in instances
                     if "/apex/com.android.runtime/lib64/bionic/libc.so" in str(item.get("path", ""))), None)
        check("libc_instance_available", libc is not None)
        instance_id = libc["instance_id"]
        evidence["libc_instance"] = libc

        fixture_instances = session.modules("libengine_fixture.so").get("instances", [])
        check("fixture_module_available", bool(fixture_instances))
        check("libc_path_distinct_from_fixture",
              str(libc["path"]) != str(fixture_instances[0]["path"]))

        kernel = E5GeneralizedScope(session, ledger)
        gate = kernel.capability_gate()
        evidence["capability_gate"] = gate
        check("capability_gate_supported", gate["supported"] is True)

        getpid_scope = {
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
        }
        result = kernel.run_scope(getpid_scope)
        evidence["getpid_scope"] = {
            "scope_id": result["scope_id"],
            "call_id": result["call_id"],
            "call_state": result["call_result"].get("state"),
            "call_value": result["call_value"],
            "sources": result["sources"],
            "event_count": result["event_count"],
            "observed_event_count": result["observed_event_count"],
            "completeness": result["completeness"],
        }
        check("getpid_scope_call_succeeded", result["call_result"].get("state") == "succeeded")
        check("getpid_scope_value", result["call_value"] == pid)
        check("getpid_scope_terminal", all(
            session.tasks[task_id].state in {"completed", "stopped"}
            for task_id in result["tasks"].values()))
        check("getpid_scope_events_observed", result["event_count"] > 0)
        check("getpid_scope_sources_present", set(result["sources"]) >= {"native", "trace"})
        check("getpid_scope_unknown_loader_partial", result["completeness"] == "partial")

        native_events = [e for e in result["events"] if e["source"] == "native"]
        trace_events = [e for e in result["events"] if e["source"] == "trace"]
        check("native_observer_events", bool(native_events))
        check("trace_observer_events", bool(trace_events))

        # A second sequential libc scope proves the generalized path is reusable.
        # (abs is intentionally not used here: bionic abs may resolve to an
        # IFUNC/tiny body that does not hit the exact resolved address, so it
        # is unsuitable for observer/trace arming; its typed call is covered
        # by E4.)
        second_scope = dict(getpid_scope)
        second_result = kernel.run_scope(second_scope)
        evidence["second_scope"] = {
            "scope_id": second_result["scope_id"],
            "call_id": second_result["call_id"],
            "call_value": second_result["call_value"],
            "sources": second_result["sources"],
            "completeness": second_result["completeness"],
        }
        check("second_scope_typed_call", second_result["call_value"] == pid)
        check("second_scope_sources_present", set(second_result["sources"]) >= {"native", "trace"})

        truncated_scope = dict(getpid_scope, max_events=1)
        truncated = kernel.run_scope(truncated_scope)
        evidence["truncated_scope"] = {
            "truncated": truncated["truncated"],
            "event_count": truncated["event_count"],
        }
        check("event_ceiling_truncated", truncated["truncated"] is True)
        check("event_ceiling_retained", truncated["event_count"] == 1)

        for name, key, bad in [
            ("events", "max_events", 513),
            ("blocks", "max_blocks", 8193),
        ]:
            bad_spec = dict(getpid_scope, **{key: bad})
            try:
                validate_generalized_scope_spec(bad_spec)
            except ScopeBudgetError as error:
                evidence["reject_" + name] = str(error)
                check("reject_" + name + "_budget", True)
            else:
                check("reject_" + name + "_budget", False)

        bad_call = json.loads(json.dumps(getpid_scope))
        bad_call["return_type"] = "i128"
        try:
            kernel.run_scope(bad_call)
        except E5Error as error:
            evidence["invalid_call_rejection"] = str(error)
            check("invalid_call_rejected_before_arm", True)
        else:
            check("invalid_call_rejected_before_arm", False)

        records = ledger.records
        event_types = [r["event_type"] for r in records]
        check("capability_gate_written_observed",
              any(r["event_type"] == "e5_capability_gate" and r["evidence_level"] == "observed"
                  for r in records))
        check("scope_armed_written_observed",
              any(r["event_type"] == "generalized_scope_armed" and r["evidence_level"] == "observed"
                  for r in records))
        check("scope_events_written_observed",
              any(r["event_type"] == "generalized_scope_event" and r["evidence_level"] == "observed"
                  for r in records))
        check("scope_link_written_observed",
              any(r["event_type"] == "generalized_scope_link" and r["evidence_level"] == "observed"
                  for r in records))
        check("scope_truncated_written",
              any(r["event_type"] == "generalized_scope_truncated" and r["evidence_level"] == "observed"
                  for r in records))
        check("call_results_written_observed",
              sum(1 for r in records if r["event_type"] == "active_call_result") >= 3)
        check("tombstones_written",
              sum(1 for r in records if r["event_type"] == "call_invalidation") >= 3)
        check("no_fabricated_register_natives", "register_natives" not in event_types)
        check("all_ledger_events_are_observed",
              all(r["evidence_level"] == "observed" for r in records))

        check("scope_link_call_id_linked", all(
            r["subject"].get("call_id") in {result["call_id"], second_result["call_id"], truncated["call_id"]}
            for r in records if r["event_type"] == "generalized_scope_link"))
        check("source_call_id_is_task_local", all(
            r["raw"].get("link_rule", "").find("task-local") >= 0
            for r in records if r["event_type"] == "generalized_scope_link"))

        evidence["ledger_summary"] = {
            "total": len(records),
            "event_counts": {name: event_types.count(name) for name in sorted(set(event_types))},
        }

        repo = Path(__file__).resolve().parents[1]
        hashes = {}
        for rel in ("tools/e5_generalized_scope.py", "tools/check_e5_generalized_scope.py",
                    "tools/e1_call_kernel.py", "tools/evidence_ledger.py",
                    "tools/e4_target_adapter.py"):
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
        "scope": "E5 generalizes bounded trace/native scope to libc.so using observed native observe/trace/call events; loader identity remains explicit and no causal claim is fabricated.",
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
