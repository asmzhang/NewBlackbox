"""E3 multi-source call-scope kernel.

E3 wraps one E1 typed call with three already-approved observation primitives:
  - java.observe for the Java native declaration path
  - native.observe for the resolved native symbol
  - native.trace for the bounded Stalker trace of that symbol

All events are written to E0 as observed evidence with a scope_id and the E1
call_id. When loader identity is unknown the link remains partial; E3 never
turns orchestration metadata into a full causal claim.
"""
from __future__ import annotations

import time
import uuid
from typing import Any

from e1_call_kernel import E1CallKernel, validate_call_spec
from evidence_ledger import EvidenceLedger, OFFSET_SPEC


JAVA_EVENTS = {"java-enter", "java-leave", "java-throw"}
NATIVE_EVENTS = {"native-enter", "native-leave", "observer-ready", "observer-status"}
TRACE_EVENTS = {
    "scoped-trace-armed", "scoped-trace-enter", "scoped-trace-stopped",
    "scoped-trace-return", "scoped-trace-cleaned", "scoped-trace-attributed",
}
TERMINAL = {"completed", "stopped", "failed", "invalidated", "detached"}
MAX_EVENTS = 512
MAX_WAIT_MS = 30000


class E3Error(RuntimeError):
    kind = "E3_ERROR"


class ScopeBudgetError(E3Error):
    kind = "SCOPE_BUDGET_EXCEEDED"


class ScopeUnsupportedError(E3Error):
    kind = "SCOPE_UNSUPPORTED"


def _bounded_string(value: Any, name: str, maximum: int = 256) -> str:
    if not isinstance(value, str) or not value or len(value) > maximum:
        raise ValueError(f"{name} must be a bounded non-empty string")
    return value


def _bounded_int(name: str, value: Any, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise ScopeBudgetError(f"{name} must be an integer in {low}..{high}")
    return value


def validate_scope_spec(spec: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize a full E3 ScopeSpec before any task is armed."""
    if not isinstance(spec, dict):
        raise ValueError("ScopeSpec must be an object")

    instance_id = _bounded_string(spec.get("instance_id"), "instance_id", 128)
    class_name = _bounded_string(spec.get("class_name"), "class_name", 512)
    method = _bounded_string(spec.get("method"), "method", 256)
    symbol = _bounded_string(spec.get("symbol"), "symbol", 256)
    module = _bounded_string(spec.get("module"), "module", 256)
    path_fragment = _bounded_string(spec.get("path_fragment"), "path_fragment", 512)
    argument_types = spec.get("argument_types")
    if not isinstance(argument_types, list) or not all(isinstance(x, str) for x in argument_types):
        raise ValueError("argument_types must be a list of Java type names")
    loader_id = spec.get("loader_id", "unknown") or "unknown"
    _bounded_string(str(loader_id), "loader_id", 128)

    budget = spec.get("budget", {})
    if not isinstance(budget, dict):
        raise ValueError("budget must be an object")
    timeout_ms = _bounded_int("budget.timeout_ms", budget.get("timeout_ms", 10000), 1, 30000)
    max_events = _bounded_int("max_events", spec.get("max_events", 256), 1, MAX_EVENTS)
    wait_margin_ms = _bounded_int("wait_margin_ms", spec.get("wait_margin_ms", 5000), 100, 30000)
    duration_ms = _bounded_int("duration_ms", spec.get("duration_ms", 10000), 100, 60000)
    max_samples = _bounded_int("max_samples", spec.get("max_samples", 32), 1, 128)
    max_blocks = _bounded_int("max_blocks", spec.get("max_blocks", 2048), 1, 8192)
    max_ms = _bounded_int("max_ms", spec.get("max_ms", 200), 1, 500)
    max_calls = _bounded_int("max_calls", spec.get("max_calls", 32), 1, 32)

    arguments = spec.get("arguments", [])
    if not isinstance(arguments, list):
        raise ValueError("arguments must be a list")
    call_spec = {
        "kind": "java",
        "target": {
            "class_name": class_name,
            "method": method,
            "argument_types": argument_types,
            "return_type": spec.get("return_type", "int"),
            "static": spec.get("static", True),
            # E1 Java calls must route through the Java service's own target
            # loader. The scope-level loader_id is identity metadata for the
            # evidence ledger, not a call-routing handle.
            "loader_id": spec.get("call_loader_id", "target"),
            "result_mode": spec.get("result_mode", "value"),
        },
        "arguments": arguments,
        "budget": {"timeout_ms": timeout_ms, "max_calls_per_batch": 1, "release_after": True},
    }
    validate_call_spec(call_spec)

    return {
        "instance_id": instance_id,
        "class_name": class_name,
        "method": method,
        "argument_types": argument_types,
        "symbol": symbol,
        "module": module,
        "path_fragment": path_fragment,
        "loader_id": loader_id,
        "duration_ms": duration_ms,
        "max_samples": max_samples,
        "max_blocks": max_blocks,
        "max_ms": max_ms,
        "max_calls": max_calls,
        "max_events": max_events,
        "wait_margin_ms": wait_margin_ms,
        "call_spec": call_spec,
    }


def _payload(event: dict[str, Any]) -> dict[str, Any]:
    message = event.get("message") if isinstance(event, dict) else None
    payload = message.get("payload") if isinstance(message, dict) else None
    return payload if isinstance(payload, dict) else {}


def _event_name(event: dict[str, Any]) -> str | None:
    name = _payload(event).get("event")
    return name if isinstance(name, str) else None


class E3CallScope:
    def __init__(self, session: Any, ledger: EvidenceLedger | None = None,
                 call_kernel: E1CallKernel | None = None):
        self.session = session
        self.ledger = ledger or EvidenceLedger("e3")
        self.calls = call_kernel or E1CallKernel(session, self.ledger)
        self._capability_checked = False

    def capability_gate(self) -> dict[str, Any]:
        call_gate = self.calls.capability_gate()
        if self._capability_checked:
            return {"supported": True, "call_gate": call_gate, "offset_spec": OFFSET_SPEC}
        runtime_revision = int(getattr(self.session, "runtime_revision", 0) or 0)
        supported = call_gate.get("supported") is True and runtime_revision >= 3
        detail = {"supported": supported, "runtime_revision": runtime_revision,
                  "offset_spec": OFFSET_SPEC, "kind": "e3_capability_gate"}
        self.ledger.append(
            phase="attached", source="e3.call_scope", event_type="e3_capability_gate",
            subject={"process_epoch": f"pid:{getattr(self.session, 'pid', 'unknown')}",
                     "offset_spec": OFFSET_SPEC},
            evidence_level="observed", observed_at=int(time.time() * 1_000_000), raw=detail,
        )
        if not supported:
            raise ScopeUnsupportedError("E3 capability gate failed: " + str(detail))
        self._capability_checked = True
        return {"supported": True, "call_gate": call_gate, "offset_spec": OFFSET_SPEC}

    def _append(self, event_type: str, subject: dict[str, Any], raw: dict[str, Any]) -> dict[str, Any]:
        return self.ledger.append(
            phase="attached", source="e3.call_scope", event_type=event_type,
            subject=subject, evidence_level="observed",
            observed_at=int(time.time() * 1_000_000), raw=raw,
        )

    def run_scope(self, spec: dict[str, Any]) -> dict[str, Any]:
        self.capability_gate()
        scope = validate_scope_spec(spec)
        scope_id = "scope:" + uuid.uuid4().hex
        tasks: dict[str, str] = {}
        call_id = None

        def stop_all():
            for task_id in list(tasks.values()):
                try:
                    if task_id in self.session.tasks and self.session.tasks[task_id].state not in TERMINAL:
                        self.session.stop_task(task_id)
                except Exception:
                    pass

        try:
            java = self.session.start_task({
                "kind": "java.observe",
                "class_name": scope["class_name"],
                "method": scope["method"],
                "argument_types": scope["argument_types"],
                "duration_ms": scope["duration_ms"],
            })
            tasks["java"] = java["task_id"]
            native = self.session.start_task({
                "kind": "native.observe",
                "instance_id": scope["instance_id"],
                "symbols": [scope["symbol"]],
                "duration_ms": scope["duration_ms"],
                "max_samples": scope["max_samples"],
                "max_calls": scope["max_calls"],
            })
            tasks["native"] = native["task_id"]
            trace = self.session.start_task({
                "kind": "native.trace",
                "instance_id": scope["instance_id"],
                "symbol": scope["symbol"],
                "duration_ms": scope["duration_ms"],
                "max_blocks": scope["max_blocks"],
                "max_samples": scope["max_samples"],
                "max_ms": scope["max_ms"],
            })
            tasks["trace"] = trace["task_id"]
            self.session.wait_for(tasks["trace"], "scoped-trace-armed", timeout=5)

            submitted = self.calls.submit(scope["call_spec"])
            call_id = submitted["call_id"]
            subject_base = {
                "process_epoch": f"pid:{self.session.pid}",
                "scope_id": scope_id,
                "call_id": call_id,
                "loader_id": scope["loader_id"],
            }
            self._append("call_scope_armed", subject_base, {
                "scope_id": scope_id,
                "call_id": call_id,
                "tasks": dict(tasks),
                "link_rule": "one E1 call submitted while java/native/trace observers were armed",
            })

            call_result = self.calls.finish(submitted)
            wait_timeout = (scope["max_ms"] + scope["wait_margin_ms"]) / 1000.0
            self.session.wait_for(tasks["java"], "java-leave", timeout=wait_timeout)
            self.session.wait_for(tasks["native"], "native-leave", timeout=wait_timeout)
            self.session.wait_for(tasks["trace"], terminal=True, timeout=wait_timeout)

            collected = []
            for source, name, wanted in (
                ("java", tasks["java"], JAVA_EVENTS),
                ("native", tasks["native"], NATIVE_EVENTS),
                ("trace", tasks["trace"], TRACE_EVENTS),
            ):
                for event in self.session.events(name):
                    event_name = _event_name(event)
                    if event_name not in wanted:
                        continue
                    payload = _payload(event)
                    collected.append({
                        "source": source,
                        "task_id": name,
                        "event_id": event.get("event_id"),
                        "event": event_name,
                        "payload": payload,
                    })

            truncated = len(collected) > scope["max_events"]
            selected = collected[:scope["max_events"]]
            for item in selected:
                self._append("call_scope_event", {
                    **subject_base,
                    "source": item["source"],
                    "task_id": item["task_id"],
                    "source_call_id": item["payload"].get("call_id"),
                }, {"scope_id": scope_id, "call_id": call_id, **item})
            if truncated:
                self._append("scope_event_truncated", subject_base, {
                    "scope_id": scope_id,
                    "call_id": call_id,
                    "retained": len(selected),
                    "observed": len(collected),
                    "max_events": scope["max_events"],
                })

            completeness = "partial"
            if scope["loader_id"] not in (None, "unknown"):
                completeness = "observed_scope_link"

            link = {
                "scope_id": scope_id,
                "call_id": call_id,
                "call_state": call_result.get("state"),
                "call_result": call_result.get("result"),
                "call_value": call_result.get("value"),
                "tasks": dict(tasks),
                "source_event_count": len(selected),
                "observed_event_count": len(collected),
                "truncated": truncated,
                "completeness": completeness,
                "sources": sorted({item["source"] for item in selected}),
                "link_rule": "orchestration association only; source call_id values are task-local and not identical to E1 call_id",
            }
            self._append("call_scope_link", subject_base, link)
            return {
                "scope_id": scope_id,
                "call_id": call_id,
                "call_result": call_result,
                "tasks": dict(tasks),
                "events": selected,
                "event_count": len(selected),
                "observed_event_count": len(collected),
                "truncated": truncated,
                "completeness": completeness,
                "sources": link["sources"],
                "scope_spec": scope,
            }
        except Exception as error:
            if call_id is not None:
                self._append("call_scope_failed", {
                    "process_epoch": f"pid:{getattr(self.session, 'pid', 'unknown')}",
                    "scope_id": scope_id, "call_id": call_id,
                }, {"error": str(error), "error_type": type(error).__name__})
            stop_all()
            raise
        finally:
            stop_all()
