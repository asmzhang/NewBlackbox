"""Accept the E2 call-correlated bounded trace kernel on the local fixture."""
import argparse
import json
from pathlib import Path
import traceback

from e1_call_kernel import UnsupportedError
from engine_session import TargetSession
from e2_call_trace_kernel import E2CallTraceKernel, TraceBudgetError, validate_trace_spec
from evidence_ledger import EvidenceLedger
from fixture_control import start_fixture, PACKAGE


def verify(serial, pid):
    checks, evidence = {}, {}
    ledger = EvidenceLedger("e2-acceptance")

    def check(name, condition):
        checks[name] = bool(condition)
        if not condition:
            raise AssertionError(name)

    with TargetSession(serial, pid, timeout=15) as session:
        if session.runtime["package"] != PACKAGE:
            raise AssertionError("Only run E2 acceptance on our fixture")
        instances = session.modules("libengine_fixture.so")["instances"]
        check("fixture_instance_available", bool(instances))
        instance = instances[0]
        module = instance["path"]
        kernel = E2CallTraceKernel(session, ledger)

        gate = kernel.capability_gate()
        evidence["capability_gate"] = gate
        check("capability_gate_supported", gate["supported"] is True)

        trace_spec = {
            "instance_id": instance["instance_id"],
            "symbol": "fixture_trace",
            "module": "libengine_fixture.so",
            "path_fragment": "/dev.nativeengine.fixture/lib/",
            "max_blocks": 2048,
            "max_samples": 32,
            "max_ms": 500,
            "duration_ms": 10000,
            "max_events": 128,
            "loader_id": "unknown",
        }
        call_spec = {
            "kind": "native",
            "target": {"instance_id": instance["instance_id"],
                       "symbol": "fixture_trace", "return_type": "i32"},
            "arguments": [{"type": "i32", "value": 10}],
            "budget": {"timeout_ms": 10000, "max_calls_per_batch": 1, "release_after": True},
        }
        result = kernel.trace_call(trace_spec, call_spec)
        evidence["trace_call"] = {
            "call_id": result["call_id"], "task_id": result["task_id"],
            "call_state": result["call_result"]["state"],
            "call_value": result["call_result"].get("value"),
            "trace_state": result["trace_task_state"],
            "target_blocks": result["trace_summary"].get("target_blocks"),
            "event_count": result["event_count"],
            "completeness": result["completeness"],
        }
        check("traced_call_succeeded", result["call_result"]["state"] == "succeeded")
        check("traced_call_value", result["call_result"].get("value") == 45)
        check("trace_task_terminal", result["trace_task_state"] in {"completed", "stopped"})
        check("trace_events_observed", result["event_count"] > 0)
        check("trace_stopped_summary", bool(result["trace_summary"]))
        check("trace_target_blocks_observed", (result["trace_summary"].get("target_blocks") or 0) > 0)
        check("unknown_loader_is_partial", result["completeness"] == "partial")

        records = ledger.records
        check("call_trace_armed_written",
              any(r["event_type"] == "call_trace_armed" and r["evidence_level"] == "observed" for r in records))
        check("call_trace_events_written",
              any(r["event_type"] == "call_trace_event" and r["evidence_level"] == "observed" for r in records))
        check("call_trace_link_written",
              any(r["event_type"] == "call_trace_link" and r["evidence_level"] == "observed" for r in records))
        link_records = ledger.query(event_type="call_trace_link")
        check("call_id_linked",
              bool(link_records) and all(r["subject"].get("call_id") == result["call_id"] for r in link_records))
        check("no_fabricated_register_natives",
              not any(r["event_type"] == "register_natives" for r in records))

        # Event ceiling must be explicit, not silently swallowed.
        truncated_spec = dict(trace_spec, max_events=1)
        truncated_result = kernel.trace_call(truncated_spec, call_spec)
        evidence["truncated_case"] = {
            "truncated": truncated_result["truncated"],
            "event_count": truncated_result["event_count"],
            "completeness": truncated_result["completeness"],
        }
        check("event_ceiling_truncated", truncated_result["truncated"] is True)
        check("event_ceiling_retained", truncated_result["event_count"] == 1)
        check("trace_event_truncated_written",
              any(r["event_type"] == "trace_event_truncated" and r["evidence_level"] == "observed"
                  for r in ledger.records))

        for name, key, bad in [
            ("blocks", "max_blocks", 8193),
            ("samples", "max_samples", 129),
            ("time", "max_ms", 501),
            ("events", "max_events", 513),
        ]:
            bad_spec = dict(trace_spec, **{key: bad})
            try:
                validate_trace_spec(bad_spec)
            except TraceBudgetError as error:
                evidence["reject_" + name] = str(error)
                check("reject_" + name + "_budget", True)
            else:
                check("reject_" + name + "_budget", False)

        try:
            kernel.trace_batch([(trace_spec, call_spec)] * 9, max_traces=8)
        except TraceBudgetError as error:
            evidence["trace_batch_rejection"] = str(error)
            check("trace_batch_budget_enforced", True)
        else:
            check("trace_batch_budget_enforced", False)

        bad_call = json.loads(json.dumps(call_spec))
        bad_call["target"]["return_type"] = "i128"
        try:
            kernel.trace_call(trace_spec, bad_call)
        except UnsupportedError as error:
            evidence["invalid_call_rejection"] = str(error)
            check("invalid_call_rejected_before_arm", True)
        else:
            check("invalid_call_rejected_before_arm", False)

        ledger_summary = {
            "total": len(ledger.records),
            "event_counts": {
                name: sum(1 for r in ledger.records if r["event_type"] == name)
                for name in ["capability_gate", "call_trace_armed", "call_trace_event",
                             "call_trace_link", "trace_event_truncated", "call_trace_failed"]
            },
        }
        evidence["ledger_summary"] = ledger_summary
        check("all_ledger_events_are_observed",
              all(r["evidence_level"] == "observed" for r in ledger.records))

    return {
        "passed": all(checks.values()),
        "checks": checks,
        "serial": serial,
        "pid": pid,
        "evidence": evidence,
        "ledger": ledger.to_dict(),
        "scope": "E2 orchestrates one existing bounded native trace per typed call and writes observed call/trace evidence to E0; no new hooks, no full causal claim when loader is unknown.",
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
