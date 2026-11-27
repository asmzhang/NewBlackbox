"""E8 stabilized analysis kernel facade.

E8 does NOT add hooks, trace sinks, native code, network transport, or UI. It
turns the already-verified E0-E7 orchestration modules into one stable local
entry point with explicit kernel/schema versions, capability reporting,
unified failure kinds, and a read-only local report index.

All facts stay local. E8 never turns inferred evidence into observed facts.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

from e6_analysis_session import E6AnalysisSession, validate_analysis_spec
from e7_analysis_campaign import E7CampaignRunner, validate_campaign_spec
from evidence_ledger import EvidenceLedger, OFFSET_SPEC


KERNEL_VERSION = "e8-kernel-1.0"
SCHEMA_VERSION = "e8-report-schema-1.0"

FAILURE_KINDS = {
    "SPEC_ERROR",
    "BUDGET_EXCEEDED",
    "UNSUPPORTED",
    "CAPABILITY_FAILED",
    "RUNTIME_ERROR",
    "CALL_FAILED",
    "SCOPE_FAILED",
    "KERNEL_ERROR",
}


class E8KernelError(RuntimeError):
    """Unified E8 failure with a stable machine-readable kind."""

    kind = "KERNEL_ERROR"

    def __init__(self, message: str, *, kind: str | None = None, source: str = "unknown"):
        effective_kind = kind or self.kind
        if effective_kind not in FAILURE_KINDS:
            effective_kind = "KERNEL_ERROR"
        super().__init__(message)
        self.kind = effective_kind
        self.source = source
        self.kernel_version = KERNEL_VERSION
        self.schema_version = SCHEMA_VERSION


def _kind_from_exception(error: BaseException) -> str:
    raw = str(getattr(error, "kind", "") or "").upper()
    if raw in FAILURE_KINDS:
        return raw
    name = type(error).__name__
    if "BUDGET" in raw or "BUDGET" in name.upper():
        return "BUDGET_EXCEEDED"
    if "UNSUPPORTED" in raw or "UNSUPPORTED" in name.upper():
        return "UNSUPPORTED"
    if "SPEC" in raw or "SPEC" in name.upper():
        return "SPEC_ERROR"
    if "CAPABILITY" in raw or "CAPABILITY" in name.upper():
        return "CAPABILITY_FAILED"
    if "SCOPE" in raw or "SCOPE" in name.upper():
        return "SCOPE_FAILED"
    if "CALL" in raw or "CALL" in name.upper():
        return "CALL_FAILED"
    if isinstance(error, (ValueError, TypeError, KeyError, json.JSONDecodeError)):
        return "SPEC_ERROR"
    return "RUNTIME_ERROR"


def normalize_error(error: BaseException) -> E8KernelError:
    """Map any underlying E1-E7/session error into one E8 failure kind."""
    if isinstance(error, E8KernelError):
        return error
    kind = _kind_from_exception(error)
    return E8KernelError(f"{type(error).__name__}: {error}", kind=kind, source=type(error).__module__)


def capabilities(session: Any | None = None) -> dict[str, Any]:
    """Describe the stable local capability surface."""
    runtime_revision = getattr(session, "runtime_revision", None) if session is not None else None
    return {
        "kernel_version": KERNEL_VERSION,
        "schema_version": SCHEMA_VERSION,
        "offset_spec": OFFSET_SPEC,
        "runtime_revision": runtime_revision,
        "runtime_capable": runtime_revision is None or runtime_revision >= 3,
        "analyses": ["java_binding", "native", "native_scope"],
        "campaign": True,
        "evidence_ledger": True,
        "capability_gate": True,
        "hooks_added": False,
        "native_code_added": False,
        "network_transport": False,
        "ui": False,
        "unsupported": [
            "hard_cancel",
            "native_crash_isolation",
            "side_effect_rollback",
            "full_debugger",
            "register_natives_synthesis",
            "complete_causal_chain_when_loader_unknown",
        ],
    }


def _report_type(path: Path, data: dict[str, Any]) -> str:
    name = path.name
    if "p18-ctl-" in name:
        return "P18"
    if "p17-" in name or name.startswith("e7-reg-check_") or name.startswith("e6-reg-check_") or name.startswith("e5-reg-check_"):
        return "P17"
    if "e8-" in name:
        return "E8"
    if "e7-" in name:
        return "E7"
    if "e6-" in name:
        return "E6"
    if "e5-" in name:
        return "E5"
    if "e4-" in name:
        return "E4"
    if "e3-" in name:
        return "E3"
    if "e2-" in name:
        return "E2"
    if "e1-" in name:
        return "E1"
    if "p1-core" in name or "p1core" in name:
        return "P1-core"
    if isinstance(data.get("campaign_id"), str):
        return "E7"
    if isinstance(data.get("analysis_id"), str):
        return "E6"
    return "other"


def report_index(artifacts_dir: str | Path) -> dict[str, Any]:
    """Read-only index of local JSON acceptance/regression reports."""
    root = Path(artifacts_dir)
    reports: list[dict[str, Any]] = []
    if root.exists():
        for path in sorted(root.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except Exception as error:
                reports.append({
                    "path": str(path),
                    "report_type": _report_type(path, {}),
                    "passed": False,
                    "checks_count": 0,
                    "error": normalize_error(error).kind,
                })
                continue
            if not isinstance(data, dict):
                reports.append({
                    "path": str(path),
                    "report_type": _report_type(path, {}),
                    "passed": False,
                    "checks_count": 0,
                    "error": "non_object_report",
                })
                continue
            checks = data.get("checks")
            if isinstance(checks, dict):
                checks_count = len(checks)
            elif isinstance(checks, list):
                checks_count = len(checks)
            else:
                checks_count = 0
            item = {
                "path": str(path),
                "report_type": _report_type(path, data),
                "passed": bool(data.get("passed", False)),
                "checks_count": checks_count,
                "pid": data.get("pid"),
                "plan_hash": data.get("plan_hash"),
                "offset_spec": data.get("offset_spec"),
            }
            reports.append(item)
    return {
        "kernel_version": KERNEL_VERSION,
        "schema_version": SCHEMA_VERSION,
        "artifacts_dir": str(root),
        "report_count": len(reports),
        "reports": reports,
    }


class E8AnalysisKernel:
    """Stable facade over E6 AnalysisSpec and E7 CampaignSpec."""

    def __init__(self, session: Any, ledger: EvidenceLedger | None = None):
        self.session = session
        self.ledger = ledger or EvidenceLedger("e8")

    def _wrap(self, result: dict[str, Any], operation: str, spec: dict[str, Any]) -> dict[str, Any]:
        return {
            "kernel_version": KERNEL_VERSION,
            "schema_version": SCHEMA_VERSION,
            "operation": operation,
            "offset_spec": OFFSET_SPEC,
            "passed": bool(result.get("passed")),
            "status": result.get("status"),
            "result": result,
            "spec": spec,
            "observed_at": int(time.time() * 1_000_000),
        }

    def run_analysis(self, spec: dict[str, Any]) -> dict[str, Any]:
        try:
            validate_analysis_spec(spec)
            kernel = E6AnalysisSession(self.session, self.ledger)
            report = kernel.run_analysis(spec)
            return self._wrap(report, "analysis", spec)
        except BaseException as error:
            raise normalize_error(error) from error

    def run_campaign(self, spec: dict[str, Any]) -> dict[str, Any]:
        try:
            validate_campaign_spec(spec)
            runner = E7CampaignRunner(self.session, self.ledger)
            report = runner.run_campaign(spec)
            return self._wrap(report, "campaign", spec)
        except BaseException as error:
            raise normalize_error(error) from error
