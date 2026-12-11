"""E11 batch analysis primitives.

This is an orchestration/semantics layer over E1/E4/E5. It does not add hooks,
trace sinks, native code, or new transport. It provides:

  * batch typed native/Java calls;
  * batch generalized native trace/scope;
  * semantic annotations that bind results to declaration / SO path+offset /
    source without overstating unknown loader identity;
  * read-only memory dump capability detection (never exports bytes).

Every control/result record is written observed to the append-only E0 ledger.
All state stays local. No sample bytes, SO bytes, APKs, reports, or memory dump
content leave the machine.
"""
from __future__ import annotations

import time
import uuid
from typing import Any

from e1_call_kernel import (
    JAVA_TYPES,
    NATIVE_TYPES,
    E1Error,
    UnsupportedError as E1UnsupportedError,
    primitive,
    validate_call_spec,
)
from e4_target_adapter import E4TargetAdapter
from e5_generalized_scope import E5GeneralizedScope, validate_generalized_scope_spec
from evidence_ledger import EvidenceLedger, OFFSET_SPEC

BATCH_VERSION = "e11-batch-1.0"
MAX_ITEMS = 16
MAX_TIMEOUT_MS = 30000
MAX_EVENTS = 512

ITEM_KINDS = {"java_call", "native_call", "trace_scope", "memory_dump_probe"}


class E11Error(RuntimeError):
    kind = "E11_ERROR"


class E11SpecError(E11Error):
    kind = "SPEC_ERROR"


class E11BudgetError(E11Error):
    kind = "BUDGET_EXCEEDED"


class E11UnsupportedError(E11Error):
    kind = "UNSUPPORTED"


# audit ③: bounds logic shared with common_validate.bounded_string; the kernel
# spec-error contract (raised exception class) is preserved verbatim.
from common_validate import (  # noqa: E402  audit ③ shared skeletons
    bounded_string as _shared_bounded_string, capability_decision,
)


def _bounded_string(value: Any, name: str, maximum: int = 256) -> str:
    return _shared_bounded_string(value, name, maximum, error=E11SpecError)


def _bounded_int(name: str, value: Any, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise E11BudgetError(f"{name} must be an integer in {low}..{high}")
    return value


def validate_batch_spec(spec: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize one BatchAnalysisSpec. Returns a bounded copy."""
    if not isinstance(spec, dict):
        raise E11SpecError("BatchAnalysisSpec must be an object")
    batch_id = _bounded_string(spec.get("batch_id"), "batch_id", 128)

    budget = spec.get("budget", {})
    if not isinstance(budget, dict):
        raise E11SpecError("budget must be an object")
    timeout_ms = _bounded_int("budget.timeout_ms", budget.get("timeout_ms", 10000), 1, MAX_TIMEOUT_MS)
    max_items = _bounded_int("budget.max_items", budget.get("max_items", MAX_ITEMS), 1, MAX_ITEMS)
    max_events = _bounded_int("budget.max_events", budget.get("max_events", MAX_EVENTS), 1, MAX_EVENTS)
    release_after = budget.get("release_after", True)
    if not isinstance(release_after, bool):
        raise E11SpecError("release_after must be boolean")

    items = spec.get("items")
    if not isinstance(items, list) or not items or len(items) > max_items:
        raise E11BudgetError("items must be a non-empty list within max_items")
    normalized_items, seen = [], set()
    for original_item in items:
        if not isinstance(original_item, dict):
            raise E11SpecError("each item must be an object")
        # Work on a copy: normalization must never mutate the caller's spec
        # (audit finding e11:105 — in-place writes leak into caller dicts).
        item = dict(original_item)
        item_id = _bounded_string(item.get("id"), "item.id", 128)
        if item_id in seen:
            raise E11SpecError("duplicate item id")
        seen.add(item_id)
        kind = item.get("kind")
        if kind not in ITEM_KINDS:
            raise E11SpecError(f"unsupported batch item kind: {kind}")
        normalized = {"id": item_id, "kind": kind}

        if kind == "java_call":
            # Java service routes must use "target"; loader identity in the
            # evidence model remains independent and may still be unknown.
            item["loader_id"] = "target"

        try:
            if kind == "native_call":
                arguments = item.get("arguments", [])
                if not isinstance(arguments, list):
                    raise E11SpecError("arguments must be a list")
                call_spec = {
                    "kind": "native",
                    "target": {
                        "instance_id": _bounded_string(item.get("instance_id"), "item.instance_id", 128),
                        "symbol": _bounded_string(item.get("symbol"), "item.symbol", 256),
                        "return_type": item.get("return_type", "i32"),
                    },
                    "arguments": arguments,
                    "budget": {"timeout_ms": timeout_ms, "release_after": release_after},
                }
                normalized["call"] = validate_call_spec(call_spec)
                normalized["module_name"] = _bounded_string(item.get("module_name"), "item.module_name", 128)
                normalized["path_fragment"] = item.get("path_fragment")
                if normalized["path_fragment"] is not None:
                    normalized["path_fragment"] = _bounded_string(normalized["path_fragment"], "item.path_fragment", 512)
                normalized["expected_value"] = item.get("expected_value")
            elif kind == "java_call":
                arguments = item.get("arguments", [])
                if not isinstance(arguments, list):
                    raise E11SpecError("arguments must be a list")
                call_spec = {
                    "kind": "java",
                    "target": {
                        "class_name": _bounded_string(item.get("class_name"), "item.class_name", 512),
                        "method": _bounded_string(item.get("method"), "item.method", 256),
                        "argument_types": item.get("argument_types", []),
                        "return_type": item.get("return_type", "int"),
                        "loader_id": item.get("loader_id", "target"),
                    },
                    "arguments": arguments,
                    "budget": {"timeout_ms": timeout_ms, "release_after": release_after},
                }
                normalized["call"] = validate_call_spec(call_spec)
                normalized["expected_value"] = item.get("expected_value")
            elif kind == "trace_scope":
                normalized["scope"] = validate_generalized_scope_spec(item.get("scope", {}))
            elif kind == "memory_dump_probe":
                normalized["classification"] = "dump_capability_probe"
                if item.get("module_name") is not None:
                    normalized["module_name"] = _bounded_string(item.get("module_name"), "item.module_name", 128)
        except E1UnsupportedError as error:
            raise E11UnsupportedError(str(error)) from error
        except E1Error as error:
            raise E11SpecError(str(error)) from error

        normalized_items.append(normalized)

    return {
        "batch_id": batch_id,
        "budget": {
            "timeout_ms": timeout_ms,
            "max_items": max_items,
            "max_events": max_events,
            "release_after": release_after,
        },
        "items": normalized_items,
    }


def probe_memory_dump_capability(session: Any) -> dict[str, Any]:
    """Detect a read-only memory primitive without reading or exporting bytes.

    F2 migration: when a read-only memory primitive is exposed (e.g. an
    F2MemoryIntrospection wrapper), the classification is `dump_read_only` —
    every memory primitive in this project is read-only by construction, and
    the F2 acceptance check greps the introspection script for mutation tokens.
    Without a primitive the classification stays `dump_unsupported`. The probe
    itself never attempts to read bytes (`no_bytes_attempted` is always true).
    """
    candidates = ("memory_read", "read_memory", "memory_dump", "dump_memory")
    methods = [name for name in candidates if callable(getattr(session, name, None))]
    detail = {
        "supported": bool(methods),
        "methods": methods,
        "no_bytes_attempted": True,
        "classification": "dump_read_only" if methods else "dump_unsupported",
        "reason": None if methods else "no read-only memory primitive is exposed by the local SDK",
    }
    return detail


class E11BatchAnalysis:
    """Run a bounded BatchAnalysisSpec and write observed evidence to E0."""

    def __init__(self, session: Any, ledger: EvidenceLedger | None = None):
        self.session = session
        self.ledger = ledger or EvidenceLedger("e11")
        self.targets = E4TargetAdapter(session, self.ledger)
        self.scopes = E5GeneralizedScope(session, self.ledger)
        self.calls = self.targets.call_kernel
        self._capability_checked = False

    def _append(self, event_type: str, subject: dict[str, Any], raw: dict[str, Any]) -> None:
        self.ledger.append(
            phase="attached", source="e11.batch_analysis", event_type=event_type,
            subject=subject, evidence_level="observed",
            observed_at=int(time.time() * 1_000_000), raw=raw,
        )

    def _subject(self, batch_id: str, item_id: str | None = None) -> dict[str, Any]:
        subject = {
            "process_epoch": f"pid:{self.session.pid}",
            "batch_id": batch_id,
            "offset_spec": OFFSET_SPEC,
        }
        if item_id:
            subject["item_id"] = item_id
        return subject

    def capability_gate(self) -> dict[str, Any]:
        if self._capability_checked:
            return {"supported": True, "runtime_revision": self.session.runtime_revision,
                    "offset_spec": OFFSET_SPEC, "batch_version": BATCH_VERSION}
        runtime_revision = int(self.session.runtime_revision or 0)
        detail = {
            "supported": capability_decision(self.session)["supported"],  # audit ③ shared decision
            "runtime_revision": runtime_revision,
            "offset_spec": OFFSET_SPEC,
            "batch_version": BATCH_VERSION,
        }
        self._append("e11_capability_gate", self._subject("capability"), detail)
        if not detail["supported"]:
            raise E11UnsupportedError("E11 capability gate failed: " + str(detail))
        self._capability_checked = True
        return detail

    @staticmethod
    def _annotation_from_subject(subject: dict[str, Any], source: str) -> dict[str, Any]:
        return {
            "declaration": {
                "class_name": subject.get("class_name"),
                "method": subject.get("method"),
                "argument_types": subject.get("argument_types"),
                "return_type": subject.get("return_type"),
                "jni_descriptor": subject.get("jni_descriptor"),
            },
            "so_instance": {
                "path": subject.get("so_path"),
                "offset": subject.get("so_offset"),
            },
            "source": source,
            "loader_id": subject.get("loader_id", "unknown"),
        }

    def _run_native_call(self, batch_id: str, item: dict[str, Any]) -> dict[str, Any]:
        target = item["call"]["target"]
        evidence = self.targets.native_evidence(
            module_name=item["module_name"],
            instance_id=target["instance_id"],
            symbol=target["symbol"],
            return_type=target["return_type"],
            arguments=item["call"]["arguments"],
            expected_value=item.get("expected_value"),
            path_fragment=item.get("path_fragment"),
            timeout_ms=item["budget"]["timeout_ms"] if "budget" in item else item["call"]["budget"]["timeout_ms"],
        )
        annotation = {
            "declaration": {"symbol": target["symbol"], "module": item["module_name"],
                            "return_type": target["return_type"]},
            "so_instance": {"path": evidence["subject"].get("so_path"),
                            "offset": evidence["subject"].get("so_offset")},
            "source": "native_export",
            "loader_id": "unknown",
        }
        call_result = evidence.get("call_result") or {}
        result = {
            "classification": "native_call_completed",
            "call_id": call_result.get("call_id"),
            "state": call_result.get("state"),
            "value": call_result.get("value"),
            "annotation": annotation,
        }
        self._append("e11_batch_result", self._subject(batch_id, item["id"]), result)
        return {"id": item["id"], **result}

    def _run_java_call(self, batch_id: str, item: dict[str, Any]) -> dict[str, Any]:
        call = item["call"]
        target = call["target"]
        binding_evidence = self.targets.java_binding_evidence(
            class_name=target["class_name"],
            method=target["method"],
            argument_types=target["argument_types"],
            return_type=target["return_type"],
            loader_id=target.get("loader_id", "target"),
        )
        call_result = self.calls.invoke(call)
        # Java calls surface the payload in `result`; native calls in `value`.
        # `value` may be present-but-null for Java, so prefer a non-null result.
        value = call_result.get("result")
        if value is None:
            value = call_result.get("value")
        value = primitive(value)
        source = binding_evidence["binding"].get("source")
        annotation = self._annotation_from_subject(binding_evidence["subject"], source or "java_binding")
        result = {
            "classification": "java_call_completed",
            "call_id": call_result.get("call_id"),
            "state": call_result.get("state"),
            "value": value,
            "annotation": annotation,
        }
        self._append("e11_batch_result", self._subject(batch_id, item["id"]), result)
        return {"id": item["id"], **result}

    def _run_trace_scope(self, batch_id: str, item: dict[str, Any]) -> dict[str, Any]:
        scope_result = self.scopes.run_scope(item["scope"])
        subject = {
            "module": item["scope"].get("module"),
            "path_fragment": item["scope"].get("path_fragment"),
            "instance_id": item["scope"].get("instance_id"),
            "symbol": item["scope"].get("symbol"),
        }
        annotation = {
            "declaration": {"symbol": subject["symbol"], "module": subject["module"]},
            "so_instance": {"path": subject["path_fragment"], "offset": None},
            "source": "trace_scope",
            "loader_id": item["scope"].get("loader_id", "unknown"),
        }
        result = {
            "classification": "trace_scope_completed",
            "call_id": scope_result.get("call_id"),
            "scope_id": scope_result.get("scope_id"),
            "value": scope_result.get("call_value"),
            "sources": scope_result.get("sources"),
            "completeness": scope_result.get("completeness"),
            "annotation": annotation,
        }
        self._append("e11_batch_result", self._subject(batch_id, item["id"]), result)
        return {"id": item["id"], **result}

    def _run_dump_probe(self, batch_id: str, item: dict[str, Any]) -> dict[str, Any]:
        capability = probe_memory_dump_capability(self.session)
        result = {"classification": capability["classification"], "capability": capability}
        self._append("e11_dump_capability", self._subject(batch_id, item["id"]), result)
        self._append("e11_batch_result", self._subject(batch_id, item["id"]), result)
        return {"id": item["id"], **result}

    def run_batch(self, spec: dict[str, Any]) -> dict[str, Any]:
        normalized = validate_batch_spec(spec)
        capability = self.capability_gate()
        batch_id = normalized["batch_id"]
        self._append("e11_batch_started", self._subject(batch_id),
                     {"normalized": normalized, "capability": capability})

        results, failures = [], []
        for item in normalized["items"]:
            try:
                if item["kind"] == "native_call":
                    results.append(self._run_native_call(batch_id, item))
                elif item["kind"] == "java_call":
                    results.append(self._run_java_call(batch_id, item))
                elif item["kind"] == "trace_scope":
                    results.append(self._run_trace_scope(batch_id, item))
                elif item["kind"] == "memory_dump_probe":
                    results.append(self._run_dump_probe(batch_id, item))
                else:
                    raise E11SpecError("unhandled batch item kind: " + str(item["kind"]))
            except E11Error as error:
                failures.append({"id": item["id"], "kind": error.kind, "error": str(error)})
                self._append("e11_batch_failed", self._subject(batch_id, item["id"]),
                             {"kind": error.kind, "error": str(error)})
            except Exception as error:
                failures.append({"id": item["id"], "kind": "RUNTIME_ERROR", "error": str(error)})
                self._append("e11_batch_failed", self._subject(batch_id, item["id"]),
                             {"kind": "RUNTIME_ERROR", "error": str(error)})

        self._append("e11_batch_completed", self._subject(batch_id),
                     {"status": "completed" if not failures else "completed_with_failures",
                      "results": len(results), "failures": failures})

        records = self.ledger.records
        event_types = [r["event_type"] for r in records]
        return {
            "passed": not failures,
            "status": "completed" if not failures else "completed_with_failures",
            "batch_id": batch_id,
            "batch_version": BATCH_VERSION,
            "schema_version": "e11-batch-schema-1.0",
            # Truthful producer identity (was "e8-kernel-1.0" — e9 template residue).
            "kernel_version": BATCH_VERSION,
            "offset_spec": OFFSET_SPEC,
            "serial": getattr(self.session, "serial", None),
            "pid": self.session.pid,
            "capability": capability,
            "spec": normalized,
            "items": results,
            "failures": failures,
            "unresolved": [
                "loader identity remains unknown in current targets",
                "memory dump is capability-probed only; no bytes are exported",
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
    "BATCH_VERSION", "E11Error", "E11SpecError", "E11BudgetError", "E11UnsupportedError",
    "validate_batch_spec", "probe_memory_dump_capability", "E11BatchAnalysis",
]
