"""E4 target adapter: generalize evidence/call primitives beyond one fixture SO.

E4 is deliberately thin. It does not add native hooks or new engine features.
It adapts existing TargetSession primitives into a repeatable target model:

  * discover a loaded SO instance by module name/path fragment;
  * resolve one exported symbol to an observed module path+offset;
  * perform a typed native call through E1 and record the observed result;
  * read a Java native binding (P1-core) as observed address evidence.

All records stay in the local append-only E0 ledger. No bytes leave the machine.
"""
from __future__ import annotations

import time
from typing import Any

from e1_call_kernel import E1CallKernel, NATIVE_TYPES, primitive
from evidence_ledger import EvidenceLedger, OFFSET_SPEC


class E4TargetError(RuntimeError):
    kind = "E4_TARGET_ERROR"


class TargetNotFoundError(E4TargetError):
    kind = "TARGET_NOT_FOUND"


class SymbolResolutionError(E4TargetError):
    kind = "SYMBOL_RESOLUTION_ERROR"


# audit ③: bounds logic shared with common_validate.bounded_string; the kernel
# spec-error contract (raised exception class) is preserved verbatim.
from common_validate import (  # noqa: E402  audit ③ shared skeletons
    bounded_string as _shared_bounded_string, capability_decision,
)


def _bounded_string(value: Any, name: str, maximum: int = 256) -> str:
    return _shared_bounded_string(value, name, maximum, error=E4TargetError)


class E4TargetAdapter:
    def __init__(self, session: Any, ledger: EvidenceLedger | None = None):
        self.session = session
        self.ledger = ledger or EvidenceLedger("e4")
        self.call_kernel = E1CallKernel(session, self.ledger)
        self._capability_checked = False

    def capability_gate(self) -> dict[str, Any]:
        if self._capability_checked:
            return {"supported": True, "runtime_revision": self.session.runtime_revision,
                    "offset_spec": OFFSET_SPEC}
        runtime_revision = int(self.session.runtime_revision or 0)
        supported = capability_decision(self.session)["supported"]  # audit ③ shared decision
        detail = {"supported": supported, "runtime_revision": runtime_revision,
                  "offset_spec": OFFSET_SPEC, "kind": "e4_capability_gate"}
        self.ledger.append(
            phase="attached", source="e4.target_adapter", event_type="e4_capability_gate",
            subject={"process_epoch": f"pid:{self.session.pid}", "offset_spec": OFFSET_SPEC},
            evidence_level="observed", observed_at=int(time.time() * 1_000_000), raw=detail,
        )
        if not supported:
            raise E4TargetError("E4 capability gate failed: " + str(detail))
        self._capability_checked = True
        return detail

    def discover(self, module_name: str, *, path_fragment: str | None = None) -> list[dict[str, Any]]:
        self.capability_gate()
        module_name = _bounded_string(module_name, "module_name", 128)
        if path_fragment is not None:
            path_fragment = _bounded_string(path_fragment, "path_fragment", 512)
        response = self.session.modules(name=module_name, limit=64)
        instances = response.get("instances", []) if isinstance(response, dict) else []
        if path_fragment:
            instances = [item for item in instances if path_fragment in str(item.get("path", ""))]
        if not instances:
            raise TargetNotFoundError(f"no loaded module instance for {module_name}")
        return instances

    def native_evidence(self, *, module_name: str, instance_id: str, symbol: str,
                        return_type: str = "i32", arguments: list[dict[str, Any]] | None = None,
                        expected_value: Any = None, path_fragment: str | None = None,
                        timeout_ms: int = 10000) -> dict[str, Any]:
        """Resolve + optionally call one exported symbol, recording observed evidence."""
        self.capability_gate()
        module_name = _bounded_string(module_name, "module_name", 128)
        instance_id = _bounded_string(instance_id, "instance_id", 128)
        symbol = _bounded_string(symbol, "symbol", 256)
        if return_type not in NATIVE_TYPES:
            raise E4TargetError(f"unsupported native return type: {return_type}")
        args = arguments or []
        if not isinstance(args, list):
            raise E4TargetError("arguments must be a list")

        instances = self.discover(module_name, path_fragment=path_fragment)
        instance = next((item for item in instances if item.get("instance_id") == instance_id), None)
        if instance is None:
            raise TargetNotFoundError(f"instance_id does not belong to {module_name}: {instance_id}")
        resolved = self.session.resolve(instance_id, symbol)
        if not isinstance(resolved, dict) or "address" not in resolved:
            raise SymbolResolutionError(f"symbol.resolve returned no address for {symbol}")

        so_path = str(instance.get("path", ""))
        so_offset = resolved.get("offset")
        subject = {
            "process_epoch": f"pid:{self.session.pid}",
            "module_name": module_name,
            "instance_id": instance_id,
            "so_path": so_path,
            "so_offset": so_offset,
            "symbol": symbol,
            "return_type": return_type,
        }
        self.ledger.append(
            phase="attached", source="engine.module.instances+symbol.resolve",
            event_type="target_module_evidence", subject=subject, evidence_level="observed",
            observed_at=int(time.time() * 1_000_000),
            raw={"instance": instance, "resolved": resolved, "offset_spec": OFFSET_SPEC},
        )

        result = None
        if expected_value is not None or arguments:
            call_spec = {
                "kind": "native",
                "target": {"instance_id": instance_id, "symbol": symbol, "return_type": return_type},
                "arguments": args,
                "budget": {"timeout_ms": timeout_ms, "release_after": True},
            }
            submitted = self.call_kernel.submit(call_spec)
            result = self.call_kernel.finish(submitted)
            value = primitive(result.get("value", result.get("result")))
            if expected_value is not None and value != expected_value:
                raise E4TargetError(f"{symbol} returned {value!r}, expected {expected_value!r}")
            self.ledger.append(
                phase="attached", source="e4.target_adapter", event_type="target_module_call",
                subject=subject, evidence_level="observed", observed_at=int(time.time() * 1_000_000),
                raw={"call_id": result.get("call_id"), "value": value,
                     "expected_value": expected_value, "state": result.get("state")},
            )
            result["value"] = value

        return {"instance": instance, "resolved": resolved, "subject": subject, "call_result": result}


    def java_binding_evidence(self, *, class_name: str, method: str,
                              argument_types: list[str], return_type: str,
                              **options: Any) -> dict[str, Any]:
        """Read one P1-core Java native binding as observed address evidence."""
        self.capability_gate()
        class_name = _bounded_string(class_name, "class_name", 512)
        method = _bounded_string(method, "method", 256)
        binding = self.session.java_native_binding(
            class_name, method, argument_types, return_type, **options)
        if not isinstance(binding, dict) or "declaration" not in binding:
            raise E4TargetError("java native_bindings returned no declaration")
        decl = binding["declaration"]
        so = binding.get("so_instance") or {}
        subject = {
            "process_epoch": f"pid:{self.session.pid}",
            "loader_id": decl.get("loader_id"),
            "loader_identity_hash": decl.get("identity_hash"),
            "class_name": decl.get("declaring_class"),
            "method": decl.get("name"),
            "argument_types": decl.get("argument_types"),
            "return_type": decl.get("return_type"),
            "jni_descriptor": decl.get("jni_descriptor"),
            "so_path": so.get("path"),
            "so_offset": so.get("offset"),
        }
        self.ledger.append(
            phase="attached", source="java-service.native_bindings",
            event_type="target_java_binding", subject=subject, evidence_level="observed",
            observed_at=int(time.time() * 1_000_000),
            raw={"binding": binding, "offset_spec": OFFSET_SPEC},
        )
        return {"binding": binding, "subject": subject}
