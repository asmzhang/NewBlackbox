"""E1 programmable active-call kernel.

This module is an orchestration layer over the already-approved TargetSession
call primitives. It adds typed CallSpec validation, bounded batches, capability
gates, and append-only E0 ledger writeback. It does not create new hooks or
change the native engine.

All state stays local. No sample bytes, SO bytes, or results leave the machine.
"""
from __future__ import annotations

import time
from typing import Any

from evidence_ledger import EvidenceLedger, OFFSET_SPEC


JAVA_TYPES = {
    "int", "long", "boolean", "short", "byte", "char", "float", "double",
    "java.lang.String", "java.lang.Object", "void",
}
NATIVE_TYPES = {"i32", "i64", "u32", "u64", "f32", "f64", "pointer", "void"}
MAX_ARGUMENTS = 32
MAX_BATCH = 32
MAX_TIMEOUT_MS = 30000


class E1Error(RuntimeError):
    kind = "E1_ERROR"


class UnsupportedError(E1Error):
    kind = "UNSUPPORTED"


class BudgetError(E1Error):
    kind = "BUDGET_EXCEEDED"


def _bounded_string(value: Any, name: str, maximum: int = 256) -> str:
    if not isinstance(value, str) or not value or len(value) > maximum:
        raise ValueError(f"{name} must be a bounded non-empty string")
    return value


def validate_call_spec(spec: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize one CallSpec. Returns a bounded copy."""
    if not isinstance(spec, dict):
        raise ValueError("CallSpec must be an object")
    kind = spec.get("kind")
    if kind not in {"java", "native"}:
        raise UnsupportedError("CallSpec.kind must be 'java' or 'native'")

    target = spec.get("target")
    if not isinstance(target, dict):
        raise ValueError("CallSpec.target must be an object")
    arguments = spec.get("arguments", [])
    if not isinstance(arguments, list) or len(arguments) > MAX_ARGUMENTS:
        raise BudgetError(f"arguments must be a list of at most {MAX_ARGUMENTS} entries")
    normalized_args = []
    for item in arguments:
        if not isinstance(item, dict) or "type" not in item or "value" not in item:
            raise ValueError("each argument must contain type and value")
        normalized_args.append({"type": _bounded_string(item["type"], "argument.type", 64),
                                "value": item["value"]})

    budget = spec.get("budget", {})
    if not isinstance(budget, dict):
        raise ValueError("CallSpec.budget must be an object")
    timeout_ms = budget.get("timeout_ms", 10000)
    if type(timeout_ms) is not int or not 1 <= timeout_ms <= MAX_TIMEOUT_MS:
        raise BudgetError(f"timeout_ms must be an integer in 1..{MAX_TIMEOUT_MS}")
    max_calls = budget.get("max_calls_per_batch", 1)
    if type(max_calls) is not int or not 1 <= max_calls <= MAX_BATCH:
        raise BudgetError(f"max_calls_per_batch must be an integer in 1..{MAX_BATCH}")
    release_after = budget.get("release_after", True)
    if not isinstance(release_after, bool):
        raise ValueError("release_after must be boolean")

    normalized = {
        "kind": kind,
        "target": dict(target),
        "arguments": normalized_args,
        "budget": {"timeout_ms": timeout_ms, "max_calls_per_batch": max_calls,
                   "release_after": release_after},
    }

    if kind == "java":
        argument_types = target.get("argument_types")
        return_type = target.get("return_type")
        if not isinstance(argument_types, list) or len(argument_types) > MAX_ARGUMENTS:
            raise BudgetError("argument_types exceeds bound")
        for item in argument_types:
            if item not in JAVA_TYPES:
                raise UnsupportedError(f"unsupported Java type: {item}")
        if return_type not in JAVA_TYPES:
            raise UnsupportedError(f"unsupported Java return type: {return_type}")
        if [a["type"] for a in normalized_args] != argument_types:
            raise ValueError("argument types must exactly match argument_types")
        for field in ("class_name", "method"):
            _bounded_string(target.get(field), f"target.{field}", 512)
    else:
        return_type = target.get("return_type")
        if return_type not in NATIVE_TYPES:
            raise UnsupportedError(f"unsupported native type: {return_type}")
        for arg in normalized_args:
            if arg["type"] not in NATIVE_TYPES:
                raise UnsupportedError(f"unsupported native argument type: {arg['type']}")
        _bounded_string(target.get("instance_id"), "target.instance_id", 128)
        _bounded_string(target.get("symbol"), "target.symbol", 256)

    return normalized


def primitive(value: Any) -> Any:
    """Extract a primitive from nested Java service result envelopes."""
    seen = 0
    while isinstance(value, dict) and "value" in value and seen < 8:
        value = value["value"]
        seen += 1
    return value


class E1CallKernel:
    def __init__(self, session: Any, ledger: EvidenceLedger | None = None):
        self.session = session
        self.ledger = ledger or EvidenceLedger("e1")
        self._capability_checked = False

    def capability_gate(self) -> dict[str, Any]:
        if self._capability_checked:
            return {"supported": True, "runtime_revision": self.session.runtime_revision,
                    "offset_spec": OFFSET_SPEC}
        runtime_revision = int(self.session.runtime_revision or 0)
        supported = runtime_revision >= 3 and OFFSET_SPEC == "api33-arm64:jni16/quick24"
        detail = {"supported": supported, "runtime_revision": runtime_revision,
                  "offset_spec": OFFSET_SPEC, "kind": "capability_gate"}
        self.ledger.append(
            phase="attached", source="e1.call_kernel", event_type="capability_gate",
            subject={"process_epoch": f"pid:{self.session.pid}", "offset_spec": OFFSET_SPEC},
            evidence_level="observed", observed_at=int(time.time() * 1_000_000), raw=detail,
        )
        if not supported:
            raise UnsupportedError("runtime/offset capability gate failed: " + str(detail))
        self._capability_checked = True
        return detail

    def _subject(self, spec: dict[str, Any]) -> dict[str, Any]:
        target = spec["target"]
        if spec["kind"] == "java":
            return {
                "process_epoch": f"pid:{self.session.pid}",
                "loader_id": target.get("loader_id", "unknown"),
                "class_name": target.get("class_name"),
                "method": target.get("method"),
                "argument_types": target.get("argument_types"),
                "return_type": target.get("return_type"),
            }
        return {
            "process_epoch": f"pid:{self.session.pid}",
            "loader_id": "unknown",
            "instance_id": target.get("instance_id"),
            "symbol": target.get("symbol"),
            "return_type": target.get("return_type"),
        }

    def submit(self, spec: dict[str, Any]) -> dict[str, Any]:
        self.capability_gate()
        normalized = validate_call_spec(spec)
        subject = self._subject(normalized)
        self.ledger.append(
            phase="attached", source="e1.call_kernel", event_type="active_call_submitted",
            subject=subject, evidence_level="observed", observed_at=int(time.time() * 1_000_000),
            raw=normalized,
        )
        config = normalized["target"]
        if normalized["kind"] == "java":
            params = {
                "operation": config.get("operation", "invoke"),
                "params": {
                    "class_name": config["class_name"],
                    "method": config["method"],
                    "argument_types": config["argument_types"],
                    "return_type": config["return_type"],
                    "arguments": normalized["arguments"],
                    "static": config.get("static", True),
                    "loader_id": config.get("loader_id", "target"),
                    "result_mode": config.get("result_mode", "value"),
                },
            }
            if config.get("receiver") is not None:
                params["params"]["receiver"] = config["receiver"]
            call = self.session.submit_call({"kind": "java", **params})
        else:
            call = self.session.submit_call({
                "kind": "native",
                "instance_id": config["instance_id"],
                "symbol": config["symbol"],
                "return": config["return_type"],
                "arguments": normalized["arguments"],
            })
        return {"call_id": call["call_id"], "spec": normalized}

    def finish(self, submitted: dict[str, Any], *, release: bool | None = None) -> dict[str, Any]:
        spec = submitted["spec"]
        call_id = submitted["call_id"]
        timeout = spec["budget"]["timeout_ms"] / 1000.0
        started = time.monotonic()
        result = self.session.wait_call(call_id, timeout=timeout)
        elapsed_ms = int((time.monotonic() - started) * 1000)
        should_release = spec["budget"]["release_after"] if release is None else release
        if should_release:
            self.session.release_call(call_id)
            self.ledger.append(
                phase="attached", source="e1.call_kernel", event_type="call_invalidation",
                subject=self._subject(spec), evidence_level="observed",
                observed_at=int(time.time() * 1_000_000),
                raw={"call_id": call_id, "reason": "released_after_result", "tombstone": True},
            )
        # Java calls surface their payload in `result`; native calls surface a
        # top-level `value`. Keep both so callers can use primitive() uniformly.
        raw_result = {"call_id": call_id, "state": result.get("state"),
                      "result": result.get("result"), "value": result.get("value"),
                      "error": result.get("error"),
                      "resources_released": result.get("resources_released"),
                      "elapsed_ms": elapsed_ms}
        self.ledger.append(
            phase="attached", source="e1.call_kernel", event_type="active_call_result",
            subject=self._subject(spec), evidence_level="observed",
            observed_at=int(time.time() * 1_000_000), raw=raw_result,
        )
        return raw_result

    def invoke(self, spec: dict[str, Any]) -> dict[str, Any]:
        return self.finish(self.submit(spec))

    def batch(self, specs: list[dict[str, Any]], *, max_calls: int = MAX_BATCH) -> dict[str, Any]:
        if not isinstance(specs, list) or not specs:
            raise ValueError("batch requires a non-empty list")
        if len(specs) > max_calls or max_calls > MAX_BATCH:
            raise BudgetError(f"batch exceeds bound {max_calls}")
        results = []
        for spec in specs:
            results.append(self.invoke(spec))
        return {"count": len(results), "results": results}


def join_strength(register_record: dict[str, Any], binding_record: dict[str, Any]) -> str:
    """Classify a register_natives -> binding join without overstating identity."""
    a = register_record.get("subject", {})
    b = binding_record.get("subject", {})
    if not a or not b:
        return "unknown"
    same_method = (a.get("class_name") == b.get("class_name") and
                   a.get("method") == b.get("method") and
                   a.get("jni_signature") == b.get("jni_descriptor"))
    same_module = a.get("so_path") == b.get("so_path") and a.get("so_offset") == b.get("so_offset")
    loader_a = a.get("loader_id")
    loader_b = b.get("loader_id")
    loader_known = loader_a not in (None, "unknown") and loader_b not in (None, "unknown")
    if same_method and same_module:
        return "observed_to_observed" if loader_known and loader_a == loader_b else "partial"
    if same_method or same_module:
        return "partial"
    return "unknown"
