"""E0 append-only evidence ledger.

The ledger imports observations from already-passing local reports and keeps each
fact immutable. It does NOT join startup events to native bindings: that would
turn an inferred relationship into a fake evidence chain. `binding` is a query
view over this ledger, not the source of truth.

Import sources:
  - artifacts/p2-a2-early-start.json  (before_create_application observer)
  - artifacts/p1-core-acceptance.json / artifacts/p2-reg-p1-core.json (post-attach binding snapshot)

No samples, so files, or addresses leave the machine. No native/JNI changes.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any


# Semantic of the pinned offset pair (audit ☆12 — previously spelled out only in
# tools/scripts/java-service.js): on this pinned device/runtime (API 33, arm64)
# a Java ArtMethod's native entry points live at fixed offsets inside the
# ArtMethod struct — jniCode at +16 and quickCode at +24. Every kernel gate and
# annotation compares against this constant, so it must never be edited without
# re-proving the offsets on the target device (see docs/P1_CORE_BINDINGS.md).
OFFSET_SPEC = "api33-arm64:jni16/quick24"
# ART moves ArtMethod::data_ and the quick entry between releases. The probe
# resolves the pair at runtime (tools/scripts/java-service.js), so a snapshot
# must declare the layout it actually observed instead of the one we expected.
OFFSET_SPEC_BY_LAYOUT = {
    (16, 24): "api33-arm64:jni16/quick24",
    (24, 32): "api29-arm64:jni24/quick32",
}


def offset_spec_for(jni_code_offset, quick_code_offset):
    """Name the observed ArtMethod layout; fall back to the documented default."""
    return OFFSET_SPEC_BY_LAYOUT.get((jni_code_offset, quick_code_offset), OFFSET_SPEC)
ALLOWED_LEVELS = {"observed", "inferred", "unknown"}


def _load(path: str | Path) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


class EvidenceLedger:
    def __init__(self, namespace: str = "e0"):
        if not namespace or len(namespace) > 64:
            raise ValueError("namespace must be a bounded non-empty string")
        self.namespace = namespace
        self._seq = 0
        self._records: list[dict[str, Any]] = []

    # ---- core append-only primitives -------------------------------------
    def append(self, *, phase: str, source: str, event_type: str, subject: dict[str, Any],
               evidence_level: str, raw: dict[str, Any], observed_at: Any = None) -> dict[str, Any]:
        if evidence_level not in ALLOWED_LEVELS:
            raise ValueError("evidence_level must be observed/inferred/unknown")
        if not event_type or not source:
            raise ValueError("event_type and source are required")
        self._seq += 1
        record = {
            "event_id": f"{self.namespace}:{self._seq:06d}",
            "observed_at": observed_at,
            "phase": phase,
            "source": source,
            "event_type": event_type,
            "subject": subject,
            "evidence_level": evidence_level,
            "raw": raw,
        }
        self._records.append(record)
        return record

    @property
    def records(self) -> list[dict[str, Any]]:
        # Return copies so callers cannot mutate the append-only ledger.
        return [dict(r) for r in self._records]

    def query(self, **filters: Any) -> list[dict[str, Any]]:
        """Filter by any record field; non-destructive. subject/raw compare by equality."""
        result = []
        for rec in self._records:
            ok = True
            for key, value in filters.items():
                if key not in rec or rec[key] != value:
                    ok = False
                    break
            if ok:
                result.append(dict(rec))
        return result

    def to_dict(self) -> dict[str, Any]:
        return {
            "namespace": self.namespace,
            "append_only": True,
            "offset_spec": OFFSET_SPEC,
            "total": len(self._records),
            "records": self.records,
        }

    # ---- import: startup (P2-core-a) ------------------------------------
    def import_startup(self, report_path: str | Path) -> dict[str, Any]:
        report = _load(report_path)
        if report.get("passed") is not True:
            raise ValueError("startup report is not passing; refusing to import")
        pid = report.get("pid")
        profile = report.get("profile_sha256", "")
        epoch = f"pid:{pid}|profile:{profile[:16]}"
        phases = {x.get("phase"): x.get("elapsed_nanos") for x in report.get("stage_summary", [])}
        ready = report.get("startup_initial", {}).get("ready_elapsed_nanos")

        added = {"hook_installed": 0, "symbol_enter": 0, "observer_state": 0}
        for hook in report.get("hook_events", []):
            self.append(
                phase="before_create_application",
                source="startup-observer",
                event_type="probe_hook_installed",
                subject={"process_epoch": epoch, "module_name": hook.get("symbol"),
                         "module_offset": hook.get("offset"), "class_method": "unknown"},
                evidence_level="observed",
                observed_at=ready,
                raw={"symbol": hook.get("symbol"), "address": hook.get("address"),
                     "offset": hook.get("offset"), "note": "probe-installed hook, not a target event"},
            )
            added["hook_installed"] += 1

        for enter in report.get("symbol_enters", []):
            symbol = enter.get("symbol")
            raw = {
                "symbol": symbol,
                "module": enter.get("module"),
                "address": enter.get("address"),
                "offset": enter.get("offset"),
                "tid": enter.get("tid"),
            }
            if symbol == "JNI_OnLoad":
                # Explicit guard: a symbol entry is NOT a RegisterNatives event.
                raw["classification_note"] = "symbol_enter only; NOT register_natives"
            self.append(
                phase="before_create_application",
                source="startup-observer",
                event_type="symbol_enter",
                subject={"process_epoch": epoch, "module_name": enter.get("module"),
                         "module_offset": enter.get("offset"), "class_method": "unknown"},
                evidence_level="observed",
                observed_at=ready,
                raw=raw,
            )
            added["symbol_enter"] += 1

        for event_type, phase, detail in (
            ("observer_ready", "before_create_application",
             {"ready_elapsed_nanos": ready, "script_id": report.get("startup_initial", {}).get("script_id")}),
            ("observer_stopped", "before_create_application", report.get("stopped_summary", {})),
        ):
            self.append(
                phase=phase, source="startup-observer", event_type=event_type,
                subject={"process_epoch": epoch, "class_method": "unknown"},
                evidence_level="observed", observed_at=ready, raw=detail,
            )
            added["observer_state"] += 1

        return {"report": str(report_path), "process_epoch": epoch, "phase_elapsed": phases, "added": added}

    # ---- import: binding snapshot (P1-core) ------------------------------
    def import_binding(self, report_path: str | Path, *, phase: str = "after_application_on_create") -> dict[str, Any]:
        report = _load(report_path)
        if report.get("passed") is not True:
            raise ValueError("binding report is not passing; refusing to import")
        evidence = report.get("evidence", {})
        pid = report.get("pid")
        added = {"snapshot_observed": 0, "source_inferred": 0}

        for name, binding in evidence.items():
            if not isinstance(binding, dict) or "declaration" not in binding:
                continue  # e.g. signature_rejection
            decl = binding["declaration"]
            so = binding.get("so_instance") or {}
            loader = {
                "loader_id": decl.get("loader_id"),
                "identity_hash": decl.get("identity_hash"),
                "loader": decl.get("loader"),
            }
            subject = {
                "process_epoch": f"pid:{pid}",
                "loader_id": loader["loader_id"],
                "loader_identity_hash": loader["identity_hash"],
                "class_name": decl.get("declaring_class"),
                "method": decl.get("name"),
                "argument_types": decl.get("argument_types"),
                "return_type": decl.get("return_type"),
                "jni_descriptor": decl.get("jni_descriptor"),
                "so_path": so.get("path"),
                "so_offset": so.get("offset"),
            }
            # Observed: what was actually read at that instant.
            self.append(
                phase=phase, source="java-service.native_bindings",
                event_type="native_binding_snapshot", subject=subject,
                evidence_level="observed", observed_at=phase,
                raw={
                    "binding_name": name,
                    "jni_code": binding.get("jni_code"),
                    "jni_code_offset": binding.get("jni_code_offset"),
                    "native_address_state": binding.get("native_address_state"),
                    "so_instance": so,
                    "quick_code": binding.get("quick_code"),
                    "offset_spec": offset_spec_for(
                        binding.get("jni_code_offset"), binding.get("quick_code_offset")),
                    "initialization_requested": binding.get("initialization_requested"),
                },
            )
            added["snapshot_observed"] += 1

            # Inferred: attribution, never equal to an observed event.
            self.append(
                phase=phase, source="java-service.native_bindings",
                event_type="source_attribution", subject=subject,
                evidence_level="inferred", observed_at=phase,
                raw={
                    "binding_name": name,
                    "source": binding.get("source"),
                    "source_confidence": binding.get("source_confidence"),
                    "symbol_name": binding.get("symbol_name"),
                    "nearest_symbol": binding.get("nearest_symbol"),
                    "symbol_acceptance_rule": "distance==0 only",
                },
            )
            added["source_inferred"] += 1

        return {"report": str(report_path), "added": added}


    # ---- import: real RegisterNatives (P2-core-b) ------------------------
    def import_register_natives(self, report_path: str | Path) -> dict[str, Any]:
        """Import OBSERVED JNI RegisterNatives entries (P2-core-b only).

        These are true JNI events captured at before_create_application, not
        inferred from P1-core bindings. Kept in a separate method so P2-core-a
        ledgers remain free of register_natives events.
        """
        report = _load(report_path)
        if report.get("passed") is not True:
            raise ValueError("register-natives report is not passing; refusing to import")
        pid = report.get("pid")
        epoch = f"pid:{pid}|profile:{report.get('profile_sha256', '')[:16]}"
        added = 0
        for raw in report.get("register_natives_events", []):
            if raw.get("event") != "p2-register-native":
                continue
            mod = raw.get("module") or {}
            # JNI signature is the stable identity; the class_name is observed
            # via Class.getName() inside the same JNI call.
            subject = {
                "process_epoch": epoch,
                "loader_id": "unknown",  # JNI_OnLoad hook does not resolve loader identity
                "class_name": raw.get("class_name"),
                "method": raw.get("name"),
                "jni_signature": raw.get("signature"),
                "so_path": mod.get("path"),
                "so_offset": mod.get("offset"),
            }
            self.append(
                phase="before_create_application",
                source="startup-observer.register_natives",
                event_type="register_natives",
                subject=subject,
                evidence_level="observed",
                observed_at="before_create_application",
                raw={
                    "name": raw.get("name"),
                    "signature": raw.get("signature"),
                    "fn_ptr": raw.get("fn_ptr"),
                    "module": mod,
                    "n_methods": raw.get("n_methods"),
                    "tid": raw.get("tid"),
                    "classification": raw.get("classification"),
                },
            )
            added += 1
        return {"report": str(report_path), "added": added}


def build_ledger(startup_report: str | Path, binding_reports: list[str | Path],
                 namespace: str = "e0") -> tuple[EvidenceLedger, dict[str, Any]]:
    ledger = EvidenceLedger(namespace)
    imports = {"startup": ledger.import_startup(startup_report), "bindings": []}
    for path in binding_reports:
        imports["bindings"].append(ledger.import_binding(path))
    return ledger, imports
