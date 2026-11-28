"""E9 generalization matrix: classify target capabilities without new primitives.

E9 turns the already-verified E0-E8 toolkit into an explicit local capability
matrix. It does not add hooks, trace sinks, native code, transport, or UI. It
uses E4 target discovery/evidence, E1 typed calls, and E5 generalized native
scope to classify targets as resolved/callable/trace-supported/rejected, with
every outcome written to the append-only E0 ledger as observed evidence.

Unknown loader identity and multi-instance boundaries remain explicit. E9 never
upgrades a partial join into a complete causal chain.
"""
from __future__ import annotations

import hashlib
import json
import time
from typing import Any

from e4_target_adapter import E4TargetAdapter
from e5_generalized_scope import E5GeneralizedScope
from e8_analysis_kernel import KERNEL_VERSION, SCHEMA_VERSION
from evidence_ledger import EvidenceLedger, OFFSET_SPEC


MATRIX_VERSION = "e9-matrix-1.0"
MAX_TARGETS = 12


class E9MatrixError(RuntimeError):
    kind = "E9_MATRIX_ERROR"


class E9SpecError(E9MatrixError):
    kind = "E9_SPEC_ERROR"


class E9BudgetError(E9MatrixError):
    kind = "E9_BUDGET_EXCEEDED"


def canonical_plan_hash(matrix: dict[str, Any]) -> str:
    payload = json.dumps(matrix, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


# audit ③: bounds logic shared with common_validate.bounded_string; the kernel
# spec-error contract (raised exception class) is preserved verbatim.
from common_validate import bounded_string as _shared_bounded_string  # noqa: E402


def _bounded_string(value: Any, name: str, maximum: int = 256) -> str:
    return _shared_bounded_string(value, name, maximum, error=E9SpecError)


def _bounded_int(name: str, value: Any, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise E9BudgetError(f"{name} must be an integer in {low}..{high}")
    return value


def validate_matrix_spec(spec: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize one E9 matrix spec."""
    if not isinstance(spec, dict):
        raise E9SpecError("MatrixSpec must be an object")

    matrix_id = _bounded_string(spec.get("matrix_id"), "matrix_id", 128)
    budget = spec.get("budget", {})
    if not isinstance(budget, dict):
        raise E9SpecError("budget must be an object")
    max_targets = _bounded_int("budget.max_targets", budget.get("max_targets", 8), 1, MAX_TARGETS)
    timeout_ms = _bounded_int("budget.timeout_ms", budget.get("timeout_ms", 10000), 1, 30000)
    targets = spec.get("targets")
    if not isinstance(targets, list) or not targets or len(targets) > max_targets:
        raise E9BudgetError(f"targets must be a non-empty list of at most {max_targets} entries")

    seen, normalized = set(), []
    allowed = {"java_binding", "native_call", "trace_scope", "symbol_rejection"}
    for item in targets:
        if not isinstance(item, dict):
            raise E9SpecError("each target must be an object")
        target_id = _bounded_string(item.get("id"), "target.id", 128)
        if target_id in seen:
            raise E9SpecError(f"duplicate target id: {target_id}")
        seen.add(target_id)
        kind = item.get("kind")
        if kind not in allowed:
            raise E9SpecError(f"unsupported target kind: {kind}")
        target = dict(item)
        target.setdefault("expected_unsupported", False)
        target.setdefault("loader_id", "unknown")
        if kind in {"native_call", "symbol_rejection"}:
            target.setdefault("module_name", _bounded_string(item.get("module_name"), "module_name", 128))
            target.setdefault("instance_id", _bounded_string(item.get("instance_id"), "instance_id", 128))
            target.setdefault("symbol", _bounded_string(item.get("symbol"), "symbol", 256))
            target.setdefault("return_type", "i32")
            target.setdefault("arguments", [])
            target.setdefault("timeout_ms", timeout_ms)
        if kind == "trace_scope":
            scope = item.get("scope")
            if not isinstance(scope, dict):
                raise E9SpecError("trace_scope target requires a scope object")
            target["scope"] = dict(scope)
        normalized.append(target)

    return {
        "matrix_id": matrix_id,
        "budget": {"max_targets": max_targets, "timeout_ms": timeout_ms},
        "targets": normalized,
    }


class E9GeneralizationMatrix:
    """Run a capability matrix using verified E4/E1/E5 primitives only."""

    def __init__(self, session: Any, ledger: EvidenceLedger | None = None):
        self.session = session
        self.ledger = ledger or EvidenceLedger("e9")
        self.adapter = E4TargetAdapter(session, self.ledger)
        self.scopes = E5GeneralizedScope(session, self.ledger)
        self.calls = self.scopes.calls
        self._capability_checked = False

    def capability_gate(self) -> dict[str, Any]:
        gate = self.adapter.capability_gate()
        if self._capability_checked:
            return {"supported": True, "adapter_gate": gate, "offset_spec": OFFSET_SPEC}
        runtime_revision = int(getattr(self.session, "runtime_revision", 0) or 0)
        supported = gate.get("supported") is True and runtime_revision >= 3
        detail = {"supported": supported, "runtime_revision": runtime_revision,
                  "offset_spec": OFFSET_SPEC, "kind": "e9_capability_gate"}
        self._append("e9_capability_gate", {"process_epoch": self._epoch(), "offset_spec": OFFSET_SPEC}, detail)
        if not supported:
            raise E9MatrixError("E9 capability gate failed: " + str(detail))
        self._capability_checked = True
        return {"supported": True, "adapter_gate": gate, "offset_spec": OFFSET_SPEC}

    def _epoch(self) -> str:
        return f"pid:{getattr(self.session, 'pid', 'unknown')}"

    def _append(self, event_type: str, subject: dict[str, Any], raw: dict[str, Any]) -> dict[str, Any]:
        return self.ledger.append(
            phase="attached", source="e9.generalization_matrix", event_type=event_type,
            subject=subject, evidence_level="observed", observed_at=int(time.time() * 1_000_000),
            raw=raw,
        )

    def _run_target(self, target: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        kind = target["kind"]
        if kind == "java_binding":
            result = self.adapter.java_binding_evidence(
                class_name=target["class_name"], method=target["method"],
                argument_types=target["argument_types"], return_type=target["return_type"])
            subject = result["subject"]
            return "java_binding_resolved", {
                "subject": subject,
                "so_path": (result["binding"].get("so_instance") or {}).get("path"),
                "so_offset": (result["binding"].get("so_instance") or {}).get("offset"),
                "state": result["binding"].get("native_address_state"),
            }

        if kind == "native_call":
            result = self.adapter.native_evidence(
                module_name=target["module_name"], instance_id=target["instance_id"],
                symbol=target["symbol"], return_type=target["return_type"],
                arguments=target.get("arguments", []), expected_value=target.get("expected_value"),
                path_fragment=target.get("path_fragment"), timeout_ms=target.get("timeout_ms", 10000))
            subject = result["subject"]
            call = result.get("call_result") or {}
            return "native_callable", {
                "subject": subject,
                "module_path": str(result["instance"].get("path", "")),
                "address": result["resolved"].get("address"),
                "offset": result["resolved"].get("offset"),
                "call_value": call.get("value", call.get("result")),
                "call_state": call.get("state"),
            }

        if kind == "trace_scope":
            result = self.scopes.run_scope(target["scope"])
            subject = {
                "process_epoch": self._epoch(),
                "scope_id": result["scope_id"],
                "call_id": result["call_id"],
                "loader_id": result["scope_spec"].get("loader_id", "unknown"),
                "module": result["scope_spec"].get("module"),
                "symbol": result["scope_spec"].get("symbol"),
            }
            if target.get("expected_unsupported"):
                raise E9MatrixError("expected trace arming to be unsupported but it succeeded")
            return "trace_supported", {
                "subject": subject,
                "call_value": result["call_value"],
                "sources": result["sources"],
                "completeness": result["completeness"],
                "event_count": result["event_count"],
            }

        if kind == "symbol_rejection":
            try:
                self.adapter.native_evidence(
                    module_name=target["module_name"], instance_id=target["instance_id"],
                    symbol=target["symbol"], return_type=target["return_type"],
                    arguments=target.get("arguments", []), expected_value=None,
                    path_fragment=target.get("path_fragment"), timeout_ms=target.get("timeout_ms", 10000))
            except Exception as error:
                if not target.get("expected_unsupported"):
                    raise
                return "rejected", {
                    "subject": {"process_epoch": self._epoch(), "module_name": target["module_name"],
                                "instance_id": target["instance_id"], "symbol": target["symbol"]},
                    "error_type": type(error).__name__,
                    "error_kind": str(getattr(error, "kind", "") or ""),
                    "error": str(error),
                }
            raise E9MatrixError(f"expected rejection for {target['symbol']} but resolution succeeded")

        raise E9SpecError(f"unhandled target kind: {kind}")

    def run_matrix(self, spec: dict[str, Any]) -> dict[str, Any]:
        self.capability_gate()
        matrix = validate_matrix_spec(spec)
        plan_hash = canonical_plan_hash(matrix)
        matrix_id = matrix["matrix_id"]
        subject = {"process_epoch": self._epoch(), "matrix_id": matrix_id, "plan_hash": plan_hash}

        self._append("e9_matrix_started", subject, {
            "matrix_id": matrix_id,
            "plan_hash": plan_hash,
            "target_count": len(matrix["targets"]),
            "offset_spec": OFFSET_SPEC,
            "matrix_version": MATRIX_VERSION,
        })

        rows, failures, unresolved = [], [], []
        for target in matrix["targets"]:
            target_id = target["id"]
            try:
                classification, evidence = self._run_target(target)
                ok = True
                self._append("e9_target_result", {**subject, "target_id": target_id}, {
                    "matrix_id": matrix_id,
                    "target_id": target_id,
                    "kind": target["kind"],
                    "classification": classification,
                    "expected_unsupported": bool(target.get("expected_unsupported")),
                    "evidence": evidence,
                })
            except Exception as error:
                expected = bool(target.get("expected_unsupported")) and target["kind"] == "trace_scope"
                classification, ok = ("trace_unsupported", True) if expected else ("failed", False)
                evidence = {"error_type": type(error).__name__,
                            "error_kind": str(getattr(error, "kind", "") or ""),
                            "error": str(error)}
                event_type = "e9_target_result" if expected else "e9_target_failed"
                self._append(event_type, {**subject, "target_id": target_id}, {
                    "matrix_id": matrix_id,
                    "target_id": target_id,
                    "kind": target["kind"],
                    "classification": classification,
                    "expected_unsupported": bool(target.get("expected_unsupported")),
                    "evidence": evidence,
                })
                if not expected:
                    failures.append({"target_id": target_id, "error": str(error),
                                     "error_type": type(error).__name__})

            row = {"id": target_id, "kind": target["kind"], "classification": classification,
                   "ok": ok, "evidence": evidence}
            rows.append(row)
            if str(target.get("loader_id", "unknown")) in (None, "unknown") and target["kind"] == "trace_scope":
                unresolved.append(f"{target_id}: loader identity unknown; scope join is partial")

        if unresolved:
            unresolved.append("multi-instance boundary: instance_id is required; no cross-instance claim is made")

        passed = not failures
        status = "completed" if passed else "completed_with_failures"
        event_types = [record["event_type"] for record in self.ledger.records]
        self._append("e9_matrix_completed", subject, {
            "matrix_id": matrix_id,
            "plan_hash": plan_hash,
            "status": status,
            "passed": passed,
            "classifications": sorted({row["classification"] for row in rows}),
            "failure_count": len(failures),
        })
        return {
            "passed": passed,
            "status": status,
            "matrix_id": matrix_id,
            "matrix_version": MATRIX_VERSION,
            "kernel_version": KERNEL_VERSION,
            "schema_version": SCHEMA_VERSION,
            "plan_hash": plan_hash,
            "offset_spec": OFFSET_SPEC,
            "serial": getattr(self.session, "serial", None),
            "pid": getattr(self.session, "pid", None),
            "spec": matrix,
            "targets": rows,
            "failures": failures,
            "unresolved": unresolved,
            "ledger_summary": {
                "total": len(self.ledger.records),
                "event_counts": {name: event_types.count(name) for name in sorted(set(event_types))},
            },
            "ledger": self.ledger.to_dict(),
        }
