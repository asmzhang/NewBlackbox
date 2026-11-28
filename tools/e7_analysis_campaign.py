"""E7 programmable analysis campaign runner.

E7 is a thin orchestration layer over E6. It turns several named AnalysisSpec
scenarios into one reproducible local campaign:

  CampaignSpec -> validate -> plan_hash -> run each E6 AnalysisSpec
                -> aggregate E0 evidence -> one structured local report.

No hooks, native code, or network transport are added here.
"""
from __future__ import annotations

import hashlib
import json
import time
from typing import Any

from e6_analysis_session import E6AnalysisSession, validate_analysis_spec
from evidence_ledger import EvidenceLedger, OFFSET_SPEC


class E7Error(RuntimeError):
    kind = "E7_ERROR"


class E7SpecError(E7Error):
    kind = "E7_SPEC_ERROR"


class E7BudgetError(E7Error):
    kind = "E7_BUDGET_EXCEEDED"


MAX_SCENARIOS = 8


# audit ③: bounds logic shared with common_validate.bounded_string; the kernel
# spec-error contract (raised exception class) is preserved verbatim.
from common_validate import bounded_string as _shared_bounded_string  # noqa: E402


def _bounded_string(value: Any, name: str, maximum: int = 256) -> str:
    return _shared_bounded_string(value, name, maximum, error=E7SpecError)


def _bounded_int(name: str, value: Any, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise E7BudgetError(f"{name} must be an integer in {low}..{high}")
    return value


def canonical_plan_hash(campaign: dict[str, Any]) -> str:
    """Stable local hash for a normalized CampaignSpec."""
    payload = json.dumps(campaign, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def validate_campaign_spec(spec: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize one declarative E7 CampaignSpec."""
    if not isinstance(spec, dict):
        raise E7SpecError("CampaignSpec must be an object")

    campaign_id = _bounded_string(spec.get("campaign_id", "e7-campaign"), "campaign_id", 128)
    budget = spec.get("budget", {})
    if not isinstance(budget, dict):
        raise E7SpecError("budget must be an object")
    max_scenarios = _bounded_int("budget.max_scenarios", budget.get("max_scenarios", MAX_SCENARIOS), 1, MAX_SCENARIOS)
    stop_on_failure = budget.get("stop_on_failure", True)
    if type(stop_on_failure) is not bool:
        raise E7SpecError("budget.stop_on_failure must be a boolean")

    scenarios = spec.get("scenarios")
    if not isinstance(scenarios, list) or not scenarios or len(scenarios) > max_scenarios:
        raise E7BudgetError(f"scenarios must be a non-empty list with at most {max_scenarios} entries")

    normalized_scenarios = []
    seen_ids: set[str] = set()
    for index, raw in enumerate(scenarios):
        if not isinstance(raw, dict):
            raise E7SpecError(f"scenarios[{index}] must be an object")
        scenario_id = _bounded_string(raw.get("id", f"scenario-{index + 1}"), f"scenarios[{index}].id", 128)
        if scenario_id in seen_ids:
            raise E7SpecError(f"duplicate scenario id: {scenario_id}")
        seen_ids.add(scenario_id)
        raw_analysis = raw.get("analysis", raw)
        analysis = validate_analysis_spec(raw_analysis)
        # Keep the raw spec for execution: E6.run_analysis() normalizes again,
        # and its already-normalized `call` shape is not idempotent.
        normalized_scenarios.append({
            "id": scenario_id,
            "analysis": analysis,
            "analysis_raw": raw_analysis,
        })

    return {
        "campaign_id": campaign_id,
        "budget": {
            "max_scenarios": max_scenarios,
            "stop_on_failure": stop_on_failure,
        },
        "scenarios": normalized_scenarios,
    }


class E7CampaignRunner:
    def __init__(self, session: Any, ledger: EvidenceLedger | None = None):
        self.session = session
        self.ledger = ledger or EvidenceLedger("e7")

    def _append(self, event_type: str, subject: dict[str, Any], raw: dict[str, Any]) -> dict[str, Any]:
        return self.ledger.append(
            phase="attached", source="e7.analysis_campaign", event_type=event_type,
            subject=subject, evidence_level="observed",
            observed_at=int(time.time() * 1_000_000), raw=raw,
        )

    def run_campaign(self, spec: dict[str, Any]) -> dict[str, Any]:
        """Run a declarative multi-scenario analysis campaign locally."""
        normalized = validate_campaign_spec(spec)
        campaign_id = normalized["campaign_id"]
        plan_hash = canonical_plan_hash(normalized)
        process_epoch = f"pid:{getattr(self.session, 'pid', 'unknown')}"
        subject = {
            "process_epoch": process_epoch,
            "campaign_id": campaign_id,
            "plan_hash": plan_hash,
            "offset_spec": OFFSET_SPEC,
        }
        self._append("e7_campaign_started", subject, {
            "campaign_id": campaign_id,
            "plan_hash": plan_hash,
            "scenario_ids": [s["id"] for s in normalized["scenarios"]],
        })

        scenario_summaries: dict[str, Any] = {}
        unresolved: list[str] = []
        failures: list[dict[str, Any]] = []
        stop_on_failure = normalized["budget"]["stop_on_failure"]

        for scenario in normalized["scenarios"]:
            scenario_id = scenario["id"]
            analysis = scenario["analysis"]
            analysis_raw = scenario.get("analysis_raw", analysis)
            scenario_subject = {
                "process_epoch": process_epoch,
                "campaign_id": campaign_id,
                "plan_hash": plan_hash,
                "scenario_id": scenario_id,
                "analysis_id": analysis["analysis_id"],
            }
            kernel = E6AnalysisSession(self.session, self.ledger)
            try:
                report = kernel.run_analysis(analysis_raw)
                summary = {
                    "scenario_id": scenario_id,
                    "analysis_id": report["analysis_id"],
                    "status": report["status"],
                    "passed": bool(report.get("passed")),
                    "target_ids": [t["id"] for t in report["spec"]["targets"]],
                    "target_count": len(report["targets"]),
                    "call_values": {
                        target_id: target.get("call_value")
                        for target_id, target in report["targets"].items()
                    },
                    "unresolved": report["unresolved"],
                    "ledger_total": report["ledger_summary"]["total"],
                }
                scenario_summaries[scenario_id] = summary
                for item in report["unresolved"]:
                    unresolved.append(f"{scenario_id}: {item}")
                self._append("e7_scenario_result", scenario_subject, {
                    "scenario_id": scenario_id,
                    "analysis_id": analysis["analysis_id"],
                    "status": "succeeded",
                    "target_count": summary["target_count"],
                    "unresolved": summary["unresolved"],
                })
            except Exception as error:
                failure = {
                    "scenario_id": scenario_id,
                    "analysis_id": analysis["analysis_id"],
                    "error_type": type(error).__name__,
                    "error": str(error),
                }
                failures.append(failure)
                self._append("e7_scenario_failed", scenario_subject, failure)
                if stop_on_failure:
                    raise

        self._append("e7_campaign_completed", subject, {
            "campaign_id": campaign_id,
            "plan_hash": plan_hash,
            "scenario_count": len(scenario_summaries),
            "failure_count": len(failures),
            "unresolved_count": len(unresolved),
        })

        records = self.ledger.records
        event_counts: dict[str, int] = {}
        evidence_levels: dict[str, int] = {}
        for record in records:
            event_type = record["event_type"]
            event_counts[event_type] = event_counts.get(event_type, 0) + 1
            level = record["evidence_level"]
            evidence_levels[level] = evidence_levels.get(level, 0) + 1

        status = "completed" if not failures else "completed_with_failures"
        return {
            "passed": not failures and status == "completed",
            "status": status,
            "campaign_id": campaign_id,
            "plan_hash": plan_hash,
            "serial": getattr(self.session, "serial", "unknown"),
            "pid": getattr(self.session, "pid", "unknown"),
            "offset_spec": OFFSET_SPEC,
            "spec": normalized,
            "scenarios": scenario_summaries,
            "unresolved": unresolved,
            "failures": failures,
            "ledger_summary": {
                "total": len(records),
                "event_counts": event_counts,
                "evidence_levels": evidence_levels,
            },
            "ledger": self.ledger.to_dict(),
        }
