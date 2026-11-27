"""E2 programmable call-correlated bounded trace kernel.

E2 is an orchestration layer over existing primitives:
  - TargetSession managed native.trace / task events
  - E1CallKernel typed active calls and budget validation
  - E0 EvidenceLedger append-only observed writeback

It does not add hooks, change the native engine, or claim a complete causal
chain when loader/module identity is unknown.
"""
from __future__ import annotations

import time
from typing import Any

from e1_call_kernel import E1CallKernel, validate_call_spec
from evidence_ledger import EvidenceLedger, OFFSET_SPEC


TRACE_EVENTS = {
    "scoped-trace-armed",
    "scoped-trace-enter",
    "scoped-trace-stopped",
    "scoped-trace-return",
    "scoped-trace-cleaned",
    "scoped-trace-attributed",
}
TERMINAL = {"completed", "stopped", "failed", "invalidated", "detached"}
MAX_BLOCKS = 8192
MAX_SAMPLES = 128
MAX_MS = 500
MAX_EVENTS = 512
MAX_DURATION_MS = 60000
MAX_TRACES = 8


class E2Error(RuntimeError):
    kind = "E2_ERROR"


class TraceBudgetError(E2Error):
    kind = "TRACE_BUDGET_EXCEEDED"


class TraceUnsupportedError(E2Error):
    kind = "TRACE_UNSUPPORTED"


def _bounded_string(value: Any, name: str, maximum: int = 256) -> str:
    if not isinstance(value, str) or not value or len(value) > maximum:
        raise ValueError(f"{name} must be a bounded non-empty string")
    return value


def validate_trace_spec(spec: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize one TraceSpec without touching the target."""
    if not isinstance(spec, dict):
        raise ValueError("TraceSpec must be an object")
    instance_id = _bounded_string(spec.get("instance_id"), "instance_id", 128)
    symbol = _bounded_string(spec.get("symbol"), "symbol", 256)
    module = _bounded_string(spec.get("module"), "module", 256)
    path_fragment = _bounded_string(spec.get("path_fragment"), "path_fragment", 512)

    def bounded_int(name: str, default: int, low: int, high: int) -> int:
        value = spec.get(name, default)
        if type(value) is not int or not low <= value <= high:
            raise TraceBudgetError(f"{name} must be an integer in {low}..{high}")
        return value

    max_blocks = bounded_int("max_blocks", 2048, 1, MAX_BLOCKS)
    max_samples = bounded_int("max_samples", 32, 1, MAX_SAMPLES)
    max_ms = bounded_int("max_ms", 200, 1, MAX_MS)
    duration_ms = bounded_int("duration_ms", 10000, 100, MAX_DURATION_MS)
    max_events = bounded_int("max_events", 128, 1, MAX_EVENTS)
    wait_margin_ms = bounded_int("wait_margin_ms", 5000, 100, 30000)
    loader_id = spec.get("loader_id", "unknown")
    if loader_id is None:
        loader_id = "unknown"
    _bounded_string(str(loader_id), "loader_id", 128)

    return {
        "instance_id": instance_id,
        "symbol": symbol,
        "module": module,
        "path_fragment": path_fragment,
        "max_blocks": max_blocks,
        "max_samples": max_samples,
        "max_ms": max_ms,
        "duration_ms": duration_ms,
        "max_events": max_events,
        "wait_margin_ms": wait_margin_ms,
        "loader_id": loader_id,
    }


def _payload(event: dict[str, Any]) -> dict[str, Any]:
    message = event.get("message") if isinstance(event, dict) else None
    payload = message.get("payload") if isinstance(message, dict) else None
    return payload if isinstance(payload, dict) else {}


def _event_name(event: dict[str, Any]) -> str | None:
    name = _payload(event).get("event")
    return name if isinstance(name, str) else None


class E2CallTraceKernel:
    def __init__(self, session: Any, ledger: EvidenceLedger | None = None,
                 call_kernel: E1CallKernel | None = None):
        self.session = session
        self.ledger = ledger or EvidenceLedger("e2")
        self.calls = call_kernel or E1CallKernel(session, self.ledger)
        self._capability_checked = False

    def capability_gate(self) -> dict[str, Any]:
        call_gate = self.calls.capability_gate()
        if self._capability_checked:
            return {"supported": True, "call_gate": call_gate, "offset_spec": OFFSET_SPEC}
        runtime_revision = int(getattr(self.session, "runtime_revision", 0) or 0)
        supported = call_gate.get("supported") is True and runtime_revision >= 3
        detail = {"supported": supported, "runtime_revision": runtime_revision,
                  "offset_spec": OFFSET_SPEC, "kind": "e2_capability_gate"}
        self.ledger.append(
            phase="attached", source="e2.call_trace_kernel", event_type="e2_capability_gate",
            subject={"process_epoch": f"pid:{getattr(self.session, 'pid', 'unknown')}",
                     "offset_spec": OFFSET_SPEC},
            evidence_level="observed", observed_at=int(time.time() * 1_000_000), raw=detail,
        )
        if not supported:
            raise TraceUnsupportedError("E2 capability gate failed: " + str(detail))
        self._capability_checked = True
        return {"supported": True, "call_gate": call_gate, "offset_spec": OFFSET_SPEC}

    def _append(self, event_type: str, subject: dict[str, Any], raw: dict[str, Any]) -> dict[str, Any]:
        return self.ledger.append(
            phase="attached", source="e2.call_trace_kernel", event_type=event_type,
            subject=subject, evidence_level="observed",
            observed_at=int(time.time() * 1_000_000), raw=raw,
        )

    def trace_call(self, trace_spec: dict[str, Any], call_spec: dict[str, Any]) -> dict[str, Any]:
        """Arm one bounded native trace, make one E1 call, and write observed evidence."""
        self.capability_gate()
        trace = validate_trace_spec(trace_spec)
        validate_call_spec(call_spec)  # reject invalid calls before arming the trace

        task = self.session.start_task({
            "kind": "native.trace",
            "instance_id": trace["instance_id"],
            "symbol": trace["symbol"],
            "duration_ms": trace["duration_ms"],
            "max_blocks": trace["max_blocks"],
            "max_samples": trace["max_samples"],
            "max_ms": trace["max_ms"],
        })
        task_id = task["task_id"]
        call_id = None
        try:
            self.session.wait_for(task_id, "scoped-trace-armed", timeout=5)
            submitted = self.calls.submit(call_spec)
            call_id = submitted["call_id"]
            self._append(
                "call_trace_armed",
                {"process_epoch": f"pid:{self.session.pid}", "call_id": call_id,
                 "task_id": task_id, "loader_id": trace["loader_id"],
                 "module": trace["module"], "symbol": trace["symbol"]},
                {"trace_spec": trace, "call_id": call_id, "task_id": task_id,
                 "link_rule": "one E1 call submitted while this trace was armed"},
            )
            call_result = self.calls.finish(submitted)

            timeout = (trace["max_ms"] + trace["wait_margin_ms"]) / 1000.0
            self.session.wait_for(task_id, terminal=True, timeout=timeout)
            all_events = self.session.events(task_id)
            truncated = len(all_events) > trace["max_events"]
            selected = all_events[:trace["max_events"]]

            subject_base = {"process_epoch": f"pid:{self.session.pid}", "call_id": call_id,
                            "task_id": task_id, "loader_id": trace["loader_id"],
                            "module": trace["module"], "symbol": trace["symbol"]}
            for event in selected:
                name = _event_name(event)
                if name not in TRACE_EVENTS:
                    continue
                self._append(
                    "call_trace_event", subject_base,
                    {"call_id": call_id, "task_id": task_id,
                     "event_id": event.get("event_id"),
                     "trace_event": name, "payload": _payload(event)},
                )
            if truncated:
                self._append(
                    "trace_event_truncated", subject_base,
                    {"call_id": call_id, "task_id": task_id,
                     "retained": len(selected), "observed": len(all_events),
                     "max_events": trace["max_events"]},
                )

            stopped = next((_payload(event) for event in selected
                            if _event_name(event) == "scoped-trace-stopped"), {})
            entered = [event for event in selected if _event_name(event) == "scoped-trace-enter"]
            completeness = "partial"
            if len(entered) == 1:
                module = _payload(entered[0]).get("module") or {}
                module_path = module.get("path")
                module_offset = module.get("offset")
                if trace["loader_id"] not in (None, "unknown") and module_path and module_offset is not None:
                    completeness = "observed_trace_link"

            task_state = self.session.tasks[task_id].state
            link = {
                "call_id": call_id, "task_id": task_id,
                "call_state": call_result.get("state"),
                "trace_state": task_state,
                "trace_event": "scoped-trace-stopped" if stopped else None,
                "stop_reason": stopped.get("reason"),
                "target_blocks": stopped.get("target_blocks"),
                "observed_events": len(selected),
                "truncated": truncated,
                "completeness": completeness,
                "link_rule": "one E1 call submitted while this trace was armed; call_id is orchestration metadata, not present in the raw Stalker event",
            }
            self._append("call_trace_link", subject_base, link)
            return {
                "call_id": call_id,
                "task_id": task_id,
                "call_result": call_result,
                "trace_task_state": task_state,
                "trace_summary": stopped,
                "events": selected,
                "event_count": len(selected),
                "truncated": truncated,
                "completeness": completeness,
                "trace_spec": trace,
            }
        except Exception as error:
            if call_id is not None:
                self._append(
                    "call_trace_failed",
                    {"process_epoch": f"pid:{getattr(self.session, 'pid', 'unknown')}",
                     "call_id": call_id, "task_id": task_id},
                    {"error": str(error), "error_type": type(error).__name__},
                )
            try:
                if task_id in self.session.tasks and self.session.tasks[task_id].state not in TERMINAL:
                    self.session.stop_task(task_id)
            except Exception:
                pass
            raise

    def trace_batch(self, traces: list[tuple[dict[str, Any], dict[str, Any]]],
                    *, max_traces: int = MAX_TRACES) -> dict[str, Any]:
        """Run call/trace pairs sequentially; no concurrent trace is allowed."""
        if not isinstance(traces, list) or not traces:
            raise ValueError("trace_batch requires a non-empty list")
        if len(traces) > max_traces or max_traces > MAX_TRACES:
            raise TraceBudgetError(f"trace batch exceeds bound {max_traces}")
        results = []
        for trace_spec, call_spec in traces:
            results.append(self.trace_call(trace_spec, call_spec))
        return {"count": len(results), "results": results}
