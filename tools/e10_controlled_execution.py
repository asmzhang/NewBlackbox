"""E10 controlled execution policy kernel.

This is an orchestration/semantics layer over the already-approved E1 call
kernel and TargetSession primitives. It does NOT add hooks, trace sinks, native
code, or a new transport. It makes the execution boundary explicit:

  * hard cancel is rejected as unsupported, never faked;
  * cooperative cancel is submitted through the existing call.cancel primitive
    and every transition is written observed to E0;
  * native crash isolation is limited to session-boundary detection and
    pre-execution rejection; it does not claim to contain real SIGSEGV/SIGBUS;
  * side-effect rollback is an invalidation/tombstone record, not memory undo;
  * budgets are rejected before execution.

All state stays local. No sample bytes, SO bytes, APKs, or reports leave the
machine.
"""
from __future__ import annotations

import time
import uuid
from typing import Any

from e1_call_kernel import E1CallKernel, validate_call_spec
from evidence_ledger import EvidenceLedger, OFFSET_SPEC

CONTROL_VERSION = "e10-control-1.0"
MAX_OPERATIONS = 8
MAX_TIMEOUT_MS = 30000
MAX_EVENTS = 512

SUPPORTED_CONTROLS = {
    "cooperative_cancel", "budget_guard", "resource_release", "boundary_isolation",
}
UNSUPPORTED_CONTROLS = {"hard_cancel", "memory_rollback", "signal_isolation"}

CONTROL_KINDS = {
    "call", "cancel_call", "hard_cancel", "reject_call", "symbol_rejection",
}


class E10Error(RuntimeError):
    kind = "E10_ERROR"


class E10SpecError(E10Error):
    kind = "SPEC_ERROR"


class E10BudgetError(E10Error):
    kind = "BUDGET_EXCEEDED"


class E10UnsupportedError(E10Error):
    kind = "UNSUPPORTED"


# audit ③: bounds logic shared with common_validate.bounded_string; the kernel
# spec-error contract (raised exception class) is preserved verbatim.
from common_validate import (  # noqa: E402  audit ③ shared skeletons
    bounded_string as _shared_bounded_string, capability_decision,
)


def _bounded_string(value: Any, name: str, maximum: int = 256) -> str:
    return _shared_bounded_string(value, name, maximum, error=E10SpecError)


def validate_control_spec(spec: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize one ExecutionControlSpec. Returns a bounded copy."""
    if not isinstance(spec, dict):
        raise E10SpecError("ExecutionControlSpec must be an object")
    control_id = _bounded_string(spec.get("control_id"), "control_id", 128)

    budget = spec.get("budget", {})
    if not isinstance(budget, dict):
        raise E10SpecError("budget must be an object")
    timeout_ms = budget.get("timeout_ms", 10000)
    if type(timeout_ms) is not int or not 1 <= timeout_ms <= MAX_TIMEOUT_MS:
        raise E10BudgetError(f"timeout_ms must be an integer in 1..{MAX_TIMEOUT_MS}")
    max_operations = budget.get("max_operations", MAX_OPERATIONS)
    if type(max_operations) is not int or not 1 <= max_operations <= MAX_OPERATIONS:
        raise E10BudgetError(f"max_operations must be an integer in 1..{MAX_OPERATIONS}")
    max_events = budget.get("max_events", MAX_EVENTS)
    if type(max_events) is not int or not 1 <= max_events <= MAX_EVENTS:
        raise E10BudgetError(f"max_events must be an integer in 1..{MAX_EVENTS}")
    release_after = budget.get("release_after", True)
    if not isinstance(release_after, bool):
        raise E10SpecError("release_after must be boolean")

    operations = spec.get("operations")
    if not isinstance(operations, list) or not operations or len(operations) > max_operations:
        raise E10BudgetError("operations must be a non-empty list within max_operations")
    normalized_ops = []
    seen = set()
    for item in operations:
        if not isinstance(item, dict):
            raise E10SpecError("each operation must be an object")
        op_id = _bounded_string(item.get("id"), "operation.id", 128)
        if op_id in seen:
            raise E10SpecError("duplicate operation id")
        seen.add(op_id)
        kind = item.get("kind")
        if kind not in CONTROL_KINDS:
            raise E10SpecError(f"unsupported control operation kind: {kind}")
        op = {"id": op_id, "kind": kind, "controls": list(item.get("controls") or [])}
        for control in op["controls"]:
            _bounded_string(control, "operation.controls[]", 64)
        if kind in {"call", "cancel_call", "hard_cancel"}:
            call = item.get("call")
            if not isinstance(call, dict):
                raise E10SpecError(f"{kind} requires a call object")
            op["call"] = validate_call_spec(call)
        if kind in {"reject_call", "symbol_rejection"}:
            op["reason"] = _bounded_string(item.get("reason", "budget_guard"), "operation.reason", 128)
        normalized_ops.append(op)

    controls = spec.get("controls", [])
    if not isinstance(controls, list):
        raise E10SpecError("controls must be a list")
    for control in controls:
        _bounded_string(control, "controls[]", 64)
    unknown = [c for c in controls if c not in SUPPORTED_CONTROLS | UNSUPPORTED_CONTROLS]
    if unknown:
        raise E10SpecError("unknown control semantics: " + ",".join(unknown))

    return {
        "control_id": control_id,
        "controls": list(controls),
        "budget": {
            "timeout_ms": timeout_ms,
            "max_operations": max_operations,
            "max_events": max_events,
            "release_after": release_after,
        },
        "operations": normalized_ops,
    }


class E10ControlledExecution:
    """Run a bounded ExecutionControlSpec and write observed evidence to E0."""

    def __init__(self, session: Any, ledger: EvidenceLedger | None = None):
        self.session = session
        self.ledger = ledger or EvidenceLedger("e10")
        self.calls = E1CallKernel(session, self.ledger)
        self._capability_checked = False

    def _append(self, event_type: str, subject: dict[str, Any], raw: dict[str, Any]) -> None:
        self.ledger.append(
            phase="attached", source="e10.controlled_execution", event_type=event_type,
            subject=subject, evidence_level="observed",
            observed_at=int(time.time() * 1_000_000), raw=raw,
        )

    def _subject(self, control_id: str, op: dict[str, Any] | None = None) -> dict[str, Any]:
        subject = {
            "process_epoch": f"pid:{self.session.pid}",
            "control_id": control_id,
            "offset_spec": OFFSET_SPEC,
        }
        if op is not None:
            subject["operation_id"] = op.get("id")
        return subject

    def capability_gate(self) -> dict[str, Any]:
        if self._capability_checked:
            return {"supported": True, "runtime_revision": self.session.runtime_revision,
                    "offset_spec": OFFSET_SPEC, "control_version": CONTROL_VERSION}
        runtime_revision = int(self.session.runtime_revision or 0)
        detail = {
            "supported": capability_decision(self.session)["supported"],  # audit ③ shared decision
            "runtime_revision": runtime_revision,
            "offset_spec": OFFSET_SPEC,
            "control_version": CONTROL_VERSION,
            "hard_cancel": "unsupported",
            "native_crash_isolation": "session_boundary_only",
            "side_effect_rollback": "invalidation_tombstone_only",
        }
        self._append("e10_capability_gate", self._subject("capability"), detail)
        if not detail["supported"]:
            raise E10UnsupportedError("E10 capability gate failed: " + str(detail))
        self._capability_checked = True
        return detail

    def _extract_value(self, result: dict[str, Any]) -> Any:
        value = result.get("result") if isinstance(result.get("result"), dict) else None
        if isinstance(value, dict) and "value" in value:
            return value["value"]
        return result.get("value")

    def _run_call(self, control_id: str, op: dict[str, Any], *, cancel: bool) -> dict[str, Any]:
        submitted = self.calls.submit(op["call"])
        call_id = submitted["call_id"]
        cancel_result = None
        if cancel:
            cancel_result = self.session.cancel_call(call_id)
            self._append(
                "e10_cancel_requested", self._subject(control_id, op),
                {"call_id": call_id, "state": cancel_result.get("state"),
                 "cancel_requested": bool(cancel_result.get("cancel_requested")),
                 "semantics": "cooperative_cancel"},
            )
        try:
            result = self.calls.finish(submitted)
        except Exception as error:
            self._append(
                "e10_boundary_isolation", self._subject(control_id, op),
                {"call_id": call_id, "error": str(error), "kind": getattr(error, "kind", "RUNTIME_ERROR"),
                 "isolation": "session_boundary_only", "fatal": False},
            )
            raise
        value = self._extract_value(result)
        record = {
            "call_id": call_id,
            "state": result.get("state"),
            "value": value,
            "error": result.get("error"),
            "cancel_requested": bool(cancel_result and cancel_result.get("cancel_requested")),
            "cooperative_cancel": cancel,
            "resources_released": bool(result.get("resources_released")),
        }
        self._append("e10_control_result", self._subject(control_id, op), record)
        return record

    def _run_operation(self, control_id: str, op: dict[str, Any]) -> dict[str, Any]:
        try:
            if op["kind"] == "call":
                return {"id": op["id"], "classification": "completed", **self._run_call(control_id, op, cancel=False)}
            if op["kind"] == "cancel_call":
                return {"id": op["id"], "classification": "cancel_requested",
                        **self._run_call(control_id, op, cancel=True)}
            if op["kind"] == "hard_cancel":
                detail = {"requested": True, "supported": False,
                          "reason": "hard cancel is not available in the current runtime"}
                self._append("e10_control_rejected", self._subject(control_id, op), detail)
                raise E10UnsupportedError("hard_cancel is unsupported; use cooperative_cancel")
            if op["kind"] == "reject_call":
                detail = {"reason": op.get("reason"), "supported": False,
                          "semantics": "budget_guard"}
                self._append("e10_control_rejected", self._subject(control_id, op), detail)
                return {"id": op["id"], "classification": "rejected", **detail}
            if op["kind"] == "symbol_rejection":
                detail = {"reason": op.get("reason"), "classification": "rejected",
                          "isolation": "pre_execution_rejection"}
                self._append("e10_boundary_isolation", self._subject(control_id, op), detail)
                return {"id": op["id"], **detail}
        except E10Error as error:
            self._append("e10_control_failed", self._subject(control_id, op),
                         {"kind": error.kind, "error": str(error)})
            raise
        raise E10SpecError("unhandled operation kind: " + str(op["kind"]))

    def run_controlled(self, spec: dict[str, Any]) -> dict[str, Any]:
        normalized = validate_control_spec(spec)
        capability = self.capability_gate()
        control_id = normalized["control_id"]
        self._append("e10_control_started", self._subject(control_id),
                     {"normalized": normalized, "capability": capability})

        results, failures = [], []
        for op in normalized["operations"]:
            try:
                results.append(self._run_operation(control_id, op))
            except E10Error as error:
                # hard_cancel is an explicit unsupported boundary; record and continue.
                failures.append({"id": op["id"], "kind": error.kind, "error": str(error)})
                if error.kind != "UNSUPPORTED":
                    raise

        self._append("e10_rollback_recorded", self._subject(control_id),
                     {"scope": "resource_release_and_call_invalidation",
                      "memory_rollback": False, "tombstones": True})

        status = "completed" if not failures else "completed_with_unsupported_boundaries"
        self._append("e10_control_completed", self._subject(control_id),
                     {"status": status, "operations": len(results), "failures": failures})

        records = self.ledger.records
        event_types = [record["event_type"] for record in records]
        return {
            "passed": not any(f["kind"] != "UNSUPPORTED" for f in failures),
            "status": status,
            "control_id": control_id,
            "control_version": CONTROL_VERSION,
            "schema_version": "e10-control-schema-1.0",
            "offset_spec": OFFSET_SPEC,
            "serial": getattr(self.session, "serial", None),
            "pid": self.session.pid,
            "capability": capability,
            "spec": normalized,
            "operations": results,
            "failures": failures,
            "unresolved": [
                "hard cancel remains unsupported by the current runtime",
                "native crash isolation is session-boundary only",
                "side-effect rollback is invalidation/tombstone only, not memory undo",
            ],
            "ledger_summary": {
                "total": len(records),
                "event_counts": {name: event_types.count(name) for name in sorted(set(event_types))},
                "evidence_levels": {
                    level: sum(1 for r in records if r["evidence_level"] == level)
                    for level in sorted({r["evidence_level"] for r in records})
                },
            },
            "ledger": self.ledger.to_dict(),
        }


__all__ = [
    "CONTROL_VERSION", "E10Error", "E10SpecError", "E10BudgetError", "E10UnsupportedError",
    "validate_control_spec", "E10ControlledExecution",
]
