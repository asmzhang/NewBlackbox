"""E6 unified programmable analysis session.

E6 is a thin orchestration layer over the already-verified E1/E4/E5 kernels.
It turns repeated CLI/imperative sequences into one declarative AnalysisSpec:

  attach exists -> bind -> optional typed call -> optional native scope/trace
                 -> append-only E0 evidence -> one structured local report.

The module does not add hooks, native code, or network transport. It only
composes existing primitives and keeps all evidence local.
"""
from __future__ import annotations

import time
from typing import Any

from e1_call_kernel import (
    JAVA_TYPES,
    NATIVE_TYPES,
    E1CallKernel,
    primitive,
    validate_call_spec,
)
from e4_target_adapter import E4TargetAdapter
from e5_generalized_scope import E5GeneralizedScope, validate_generalized_scope_spec
from evidence_ledger import EvidenceLedger, OFFSET_SPEC


class E6Error(RuntimeError):
    kind = "E6_ERROR"


class E6SpecError(E6Error):
    kind = "E6_SPEC_ERROR"


class E6BudgetError(E6Error):
    kind = "E6_BUDGET_EXCEEDED"


MAX_TARGETS = 8


# audit ③: bounds logic shared with common_validate.bounded_string; the kernel
# spec-error contract (raised exception class) is preserved verbatim.
from common_validate import bounded_string as _shared_bounded_string  # noqa: E402


def _bounded_string(value: Any, name: str, maximum: int = 256) -> str:
    return _shared_bounded_string(value, name, maximum, error=E6SpecError)


def _bounded_int(name: str, value: Any, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise E6BudgetError(f"{name} must be an integer in {low}..{high}")
    return value


def _string_list(value: Any, name: str, maximum: int = 32) -> list[str]:
    if not isinstance(value, list) or len(value) > maximum:
        raise E6SpecError(f"{name} must be a list with at most {maximum} entries")
    result = []
    for item in value:
        result.append(_bounded_string(item, f"{name}[]", 128))
    return result


def validate_analysis_spec(spec: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize one declarative E6 AnalysisSpec."""
    if not isinstance(spec, dict):
        raise E6SpecError("AnalysisSpec must be an object")

    analysis_id = _bounded_string(spec.get("analysis_id", "e6-analysis"), "analysis_id", 128)
    budget = spec.get("budget", {})
    if not isinstance(budget, dict):
        raise E6SpecError("budget must be an object")
    max_targets = _bounded_int("budget.max_targets", budget.get("max_targets", MAX_TARGETS), 1, MAX_TARGETS)

    targets = spec.get("targets")
    if not isinstance(targets, list) or not targets or len(targets) > max_targets:
        raise E6BudgetError(f"targets must be a non-empty list with at most {max_targets} entries")

    normalized_targets = []
    seen_ids: set[str] = set()
    for index, raw in enumerate(targets):
        if not isinstance(raw, dict):
            raise E6SpecError(f"targets[{index}] must be an object")
        target_id = _bounded_string(raw.get("id", f"target-{index + 1}"), f"targets[{index}].id", 128)
        if target_id in seen_ids:
            raise E6SpecError(f"duplicate target id: {target_id}")
        seen_ids.add(target_id)
        kind = raw.get("kind")
        if kind not in {"java_binding", "native", "native_scope"}:
            raise E6SpecError(f"unsupported target kind: {kind}")

        target: dict[str, Any] = {
            "id": target_id,
            "kind": kind,
            "loader_id": raw.get("loader_id", "unknown") or "unknown",
        }
        _bounded_string(str(target["loader_id"]), f"targets[{index}].loader_id", 128)

        if kind == "java_binding":
            class_name = _bounded_string(raw.get("class_name"), "class_name", 512)
            method = _bounded_string(raw.get("method"), "method", 256)
            argument_types = _string_list(raw.get("argument_types"), "argument_types")
            return_type = raw.get("return_type")
            if return_type not in JAVA_TYPES:
                raise E6SpecError(f"unsupported Java return type: {return_type}")
            target.update({
                "class_name": class_name,
                "method": method,
                "argument_types": argument_types,
                "return_type": return_type,
            })
            call = raw.get("call")
            if call is not None:
                if not isinstance(call, dict):
                    raise E6SpecError("java_binding.call must be an object")
                call_spec = {
                    "kind": "java",
                    "target": {
                        "class_name": class_name,
                        "method": method,
                        "argument_types": argument_types,
                        "return_type": return_type,
                        "static": call.get("static", True),
                        "loader_id": "target",
                    },
                    "arguments": call.get("arguments", []),
                    "budget": {
                        "timeout_ms": call.get("timeout_ms", 10000),
                        "release_after": call.get("release_after", True),
                    },
                }
                validate_call_spec(call_spec)
                target["call"] = {
                    "call_spec": call_spec,
                    "expected_value": call.get("expected_value"),
                }

        elif kind == "native":
            module_name = _bounded_string(raw.get("module_name"), "module_name", 128)
            instance_id = _bounded_string(raw.get("instance_id"), "instance_id", 128)
            symbol = _bounded_string(raw.get("symbol"), "symbol", 256)
            return_type = raw.get("return_type", "i32")
            if return_type not in NATIVE_TYPES:
                raise E6SpecError(f"unsupported native return type: {return_type}")
            arguments = raw.get("arguments", [])
            if not isinstance(arguments, list):
                raise E6SpecError("arguments must be a list")
            path_fragment = raw.get("path_fragment")
            if path_fragment is not None:
                path_fragment = _bounded_string(path_fragment, "path_fragment", 512)
            target.update({
                "module_name": module_name,
                "instance_id": instance_id,
                "symbol": symbol,
                "return_type": return_type,
                "arguments": arguments,
                "expected_value": raw.get("expected_value"),
                "path_fragment": path_fragment,
                "timeout_ms": _bounded_int("timeout_ms", raw.get("timeout_ms", 10000), 1, 30000),
            })

        else:  # native_scope
            scope = validate_generalized_scope_spec(raw)
            target["scope"] = scope

        normalized_targets.append(target)

    return {
        "analysis_id": analysis_id,
        "budget": {"max_targets": max_targets},
        "targets": normalized_targets,
    }


class E6AnalysisSession:
    def __init__(self, session: Any, ledger: EvidenceLedger | None = None):
        self.session = session
        self.ledger = ledger or EvidenceLedger("e6")
        self.adapter = E4TargetAdapter(session, self.ledger)
        self.scopes = E5GeneralizedScope(session, self.ledger)
        self.calls = E1CallKernel(session, self.ledger)

    def _append(self, event_type: str, subject: dict[str, Any], raw: dict[str, Any]) -> dict[str, Any]:
        return self.ledger.append(
            phase="attached", source="e6.analysis_session", event_type=event_type,
            subject=subject, evidence_level="observed",
            observed_at=int(time.time() * 1_000_000), raw=raw,
        )

    def _run_java_binding(self, target: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
        unresolved: list[str] = []
        binding_record = self.adapter.java_binding_evidence(
            class_name=target["class_name"],
            method=target["method"],
            argument_types=target["argument_types"],
            return_type=target["return_type"],
        )
        binding = binding_record["binding"]
        so = binding.get("so_instance") or {}
        if binding.get("native_address_state") != "resolved":
            unresolved.append(f"{target['id']}: native address not resolved")
        if not so.get("path") or so.get("offset") is None:
            unresolved.append(f"{target['id']}: SO path/offset unavailable")

        call_result = None
        call_value = None
        call = target.get("call")
        if call is not None:
            submitted = self.calls.submit(call["call_spec"])
            call_result = self.calls.finish(submitted)
            call_value = primitive(call_result.get("result"))
            expected = call.get("expected_value")
            if expected is not None and call_value != expected:
                raise E6Error(f"{target['id']} returned {call_value!r}, expected {expected!r}")

        result = {
            "kind": "java_binding",
            "binding": binding,
            "binding_subject": binding_record["subject"],
            "call_result": call_result,
            "call_value": call_value,
        }
        return result, unresolved

    def _run_native(self, target: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
        unresolved: list[str] = []
        evidence = self.adapter.native_evidence(
            module_name=target["module_name"],
            instance_id=target["instance_id"],
            symbol=target["symbol"],
            return_type=target["return_type"],
            arguments=target["arguments"],
            expected_value=target["expected_value"],
            path_fragment=target["path_fragment"],
            timeout_ms=target["timeout_ms"],
        )
        if evidence["subject"].get("loader_id") in (None, "unknown"):
            unresolved.append(f"{target['id']}: loader identity unknown")
        result = {
            "kind": "native",
            "instance": evidence["instance"],
            "resolved": evidence["resolved"],
            "subject": evidence["subject"],
            "call_result": evidence["call_result"],
            "call_value": (evidence["call_result"] or {}).get("value"),
        }
        return result, unresolved

    def _run_native_scope(self, target: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
        unresolved: list[str] = []
        scope_result = self.scopes.run_scope(target["scope"])
        if scope_result["completeness"] == "partial":
            unresolved.append(f"{target['id']}: scope join is partial")
        result = {
            "kind": "native_scope",
            "scope_id": scope_result["scope_id"],
            "call_id": scope_result["call_id"],
            "call_result": scope_result["call_result"],
            "call_value": scope_result["call_value"],
            "sources": scope_result["sources"],
            "event_count": scope_result["event_count"],
            "observed_event_count": scope_result["observed_event_count"],
            "truncated": scope_result["truncated"],
            "completeness": scope_result["completeness"],
            "events": scope_result["events"],
            "scope_spec": scope_result["scope_spec"],
        }
        return result, unresolved

    def run_analysis(self, spec: dict[str, Any]) -> dict[str, Any]:
        """Run one declarative analysis spec against the already-attached session."""
        normalized = validate_analysis_spec(spec)
        analysis_id = normalized["analysis_id"]
        process_epoch = f"pid:{getattr(self.session, 'pid', 'unknown')}"
        subject = {"process_epoch": process_epoch, "analysis_id": analysis_id,
                   "offset_spec": OFFSET_SPEC}
        self._append("e6_analysis_started", subject, {
            "analysis_id": analysis_id,
            "target_ids": [t["id"] for t in normalized["targets"]],
            "target_kinds": [t["kind"] for t in normalized["targets"]],
        })

        results: dict[str, Any] = {}
        unresolved: list[str] = []
        for target in normalized["targets"]:
            target_subject = {"process_epoch": process_epoch, "analysis_id": analysis_id,
                              "target_id": target["id"], "kind": target["kind"]}
            try:
                if target["kind"] == "java_binding":
                    result, target_unresolved = self._run_java_binding(target)
                elif target["kind"] == "native":
                    result, target_unresolved = self._run_native(target)
                else:
                    result, target_unresolved = self._run_native_scope(target)
                results[target["id"]] = result
                unresolved.extend(target_unresolved)
                self._append("e6_target_result", target_subject, {
                    "target_id": target["id"],
                    "kind": target["kind"],
                    "status": "succeeded",
                    "call_value": result.get("call_value"),
                    "unresolved": target_unresolved,
                })
            except Exception as error:
                self._append("e6_target_failed", target_subject, {
                    "target_id": target["id"],
                    "kind": target["kind"],
                    "status": "failed",
                    "error_type": type(error).__name__,
                    "error": str(error),
                })
                raise

        self._append("e6_analysis_completed", subject, {
            "analysis_id": analysis_id,
            "target_count": len(results),
            "unresolved_count": len(unresolved),
        })
        records = self.ledger.records
        event_counts: dict[str, int] = {}
        evidence_levels: dict[str, int] = {}
        for record in records:
            event_counts[record["event_type"]] = event_counts.get(record["event_type"], 0) + 1
            level = record["evidence_level"]
            evidence_levels[level] = evidence_levels.get(level, 0) + 1

        return {
            "passed": True,
            "status": "completed",
            "analysis_id": analysis_id,
            "serial": getattr(self.session, "serial", "unknown"),
            "pid": getattr(self.session, "pid", "unknown"),
            "offset_spec": OFFSET_SPEC,
            "spec": normalized,
            "targets": results,
            "unresolved": unresolved,
            "ledger_summary": {
                "total": len(records),
                "event_counts": event_counts,
                "evidence_levels": evidence_levels,
            },
            "ledger": self.ledger.to_dict(),
        }
