"""Accept E7 programmable analysis campaign runner."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import traceback

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))

from e7_analysis_campaign import (  # noqa: E402
    E7CampaignRunner,
    canonical_plan_hash,
    validate_campaign_spec,
)
from engine_session import TargetSession  # noqa: E402
from evidence_ledger import EvidenceLedger, OFFSET_SPEC  # noqa: E402
from fixture_control import PACKAGE, start_fixture  # noqa: E402


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def make_campaign(pid: int, instance_id: str) -> dict:
    return {
        "campaign_id": "e7-mixed-campaign",
        "budget": {"max_scenarios": 4, "stop_on_failure": True},
        "scenarios": [
            {
                "id": "fixture-analysis",
                "analysis": {
                    "analysis_id": "e7-fixture-analysis",
                    "budget": {"max_targets": 2},
                    "targets": [
                        {
                            "id": "fixture-java-binding",
                            "kind": "java_binding",
                            "class_name": "dev.nativeengine.fixture.Fixture",
                            "method": "nativeAdd",
                            "argument_types": ["int", "int"],
                            "return_type": "int",
                            "loader_id": "unknown",
                            "call": {
                                "arguments": [
                                    {"type": "int", "value": 20},
                                    {"type": "int", "value": 22},
                                ],
                                "argument_types": ["int", "int"],
                                "expected_value": 42,
                                "timeout_ms": 10000,
                            },
                        }
                    ],
                },
            },
            {
                "id": "libc-call-analysis",
                "analysis": {
                    "analysis_id": "e7-libc-call-analysis",
                    "budget": {"max_targets": 2},
                    "targets": [
                        {
                            "id": "libc-native-getpid",
                            "kind": "native",
                            "module_name": "libc.so",
                            "instance_id": instance_id,
                            "symbol": "getpid",
                            "return_type": "i32",
                            "arguments": [],
                            "expected_value": pid,
                            "path_fragment": "/apex/com.android.runtime/lib64/bionic/libc.so",
                            "timeout_ms": 10000,
                            "loader_id": "unknown",
                        }
                    ],
                },
            },
            {
                "id": "libc-scope-analysis",
                "analysis": {
                    "analysis_id": "e7-libc-scope-analysis",
                    "budget": {"max_targets": 2},
                    "targets": [
                        {
                            "id": "libc-scope-getpid",
                            "kind": "native_scope",
                            "instance_id": instance_id,
                            "symbol": "getpid",
                            "module": "libc.so",
                            "path_fragment": "/apex/com.android.runtime/lib64/bionic/libc.so",
                            "return_type": "i32",
                            "arguments": [],
                            "expected_value": pid,
                            "loader_id": "unknown",
                            "duration_ms": 10000,
                            "max_blocks": 2048,
                            "max_samples": 32,
                            "max_ms": 500,
                            "max_events": 256,
                            "budget": {"timeout_ms": 10000},
                        }
                    ],
                },
            },
        ],
    }


def verify(serial: str, pid: int) -> dict:
    checks, evidence = {}, {}
    ledger = EvidenceLedger("e7-acceptance")

    def check(name, condition):
        checks[name] = bool(condition)
        if not condition:
            raise AssertionError(name)

    with TargetSession(serial, pid, timeout=15) as session:
        check("fixture_package", session.runtime.get("package") == PACKAGE)
        check("runtime_capability", session.runtime_revision >= 3)

        libc_instances = session.modules("libc.so", limit=64).get("instances", [])
        libc = next((item for item in libc_instances
                     if "/apex/com.android.runtime/lib64/bionic/libc.so" in str(item.get("path", ""))), None)
        check("libc_instance_available", libc is not None)
        instance_id = libc["instance_id"]
        evidence["libc_instance"] = libc

        campaign = make_campaign(pid, instance_id)
        normalized = validate_campaign_spec(campaign)
        check("campaign_spec_validation", normalized["campaign_id"] == "e7-mixed-campaign")
        check("campaign_scenario_count", len(normalized["scenarios"]) == 3)
        plan_hash = canonical_plan_hash(normalized)
        check("plan_hash_reproducible", plan_hash == canonical_plan_hash(validate_campaign_spec(campaign)))
        check("plan_hash_pinned", len(plan_hash) == 64 and all(c in "0123456789abcdef" for c in plan_hash))

        runner = E7CampaignRunner(session, ledger)
        report = runner.run_campaign(campaign)
        evidence["campaign"] = {
            "campaign_id": report["campaign_id"],
            "plan_hash": report["plan_hash"],
            "status": report["status"],
            "scenario_count": len(report["scenarios"]),
            "unresolved": report["unresolved"],
            "failures": report["failures"],
            "ledger_summary": report["ledger_summary"],
        }
        check("campaign_passed", report["passed"] is True)
        check("campaign_status_completed", report["status"] == "completed")
        check("campaign_id_matches", report["campaign_id"] == "e7-mixed-campaign")
        check("campaign_plan_hash_matches", report["plan_hash"] == plan_hash)
        check("three_scenarios_reported", set(report["scenarios"]) == {
            "fixture-analysis", "libc-call-analysis", "libc-scope-analysis"})
        check("fixture_java_call_value",
              report["scenarios"]["fixture-analysis"]["call_values"]["fixture-java-binding"] == 42)
        check("libc_native_call_value",
              report["scenarios"]["libc-call-analysis"]["call_values"]["libc-native-getpid"] == pid)
        check("libc_scope_call_value",
              report["scenarios"]["libc-scope-analysis"]["call_values"]["libc-scope-getpid"] == pid)
        check("unresolved_declared", any("loader identity unknown" in item for item in report["unresolved"]))
        check("scope_partial_declared", any("scope join is partial" in item for item in report["unresolved"]))
        check("no_failures", report["failures"] == [])

        records = ledger.records
        event_types = [r["event_type"] for r in records]
        check("campaign_started_written", "e7_campaign_started" in event_types)
        check("scenario_results_written", sum(1 for r in records if r["event_type"] == "e7_scenario_result") == 3)
        check("campaign_completed_written", "e7_campaign_completed" in event_types)
        check("e6_target_results_written", sum(1 for r in records if r["event_type"] == "e6_target_result") == 3)
        check("call_results_written", sum(1 for r in records if r["event_type"] == "active_call_result") >= 3)
        check("tombstones_written", sum(1 for r in records if r["event_type"] == "call_invalidation") >= 3)
        check("no_fabricated_register_natives", "register_natives" not in event_types)
        check("all_ledger_events_observed", all(r["evidence_level"] == "observed" for r in records))
        check("offset_spec_pinned", report["offset_spec"] == OFFSET_SPEC)

        bad = json.loads(json.dumps(campaign))
        bad["budget"]["max_scenarios"] = 2
        try:
            validate_campaign_spec(bad)
        except Exception as error:
            evidence["invalid_campaign_rejection"] = f"{type(error).__name__}: {error}"
            check("invalid_campaign_rejected", True)
        else:
            check("invalid_campaign_rejected", False)

        bad_scenario = json.loads(json.dumps(campaign))
        bad_scenario["scenarios"][0]["analysis"]["targets"][0]["kind"] = "native_scope"
        try:
            validate_campaign_spec(bad_scenario)
        except Exception as error:
            evidence["invalid_scenario_rejection"] = f"{type(error).__name__}: {error}"
            check("invalid_scenario_rejected", True)
        else:
            check("invalid_scenario_rejected", False)

        evidence["ledger_summary"] = report["ledger_summary"]
        repo = Path(__file__).resolve().parents[1]
        hashes = {}
        for rel in ("tools/e7_analysis_campaign.py", "tools/check_e7_analysis_campaign.py",
                    "tools/e6_analysis_session.py", "tools/e1_call_kernel.py",
                    "tools/e4_target_adapter.py", "tools/e5_generalized_scope.py",
                    "tools/evidence_ledger.py", "native-instrumentation/src/bridge.c"):
            path = repo / rel
            if path.exists():
                hashes[rel] = sha256_file(path)
        evidence["local_hashes"] = hashes
        evidence["git_heads"] = {}
        for name, cwd in (("NewBlackbox", repo), ("frida-c", repo.parent / "frida-c")):
            try:
                evidence["git_heads"][name] = subprocess.run(
                    ["git", "rev-parse", "HEAD"], cwd=str(cwd), capture_output=True,
                    text=True, check=True).stdout.strip()
            except Exception:
                evidence["git_heads"][name] = "unknown"

    return {
        "passed": all(checks.values()),
        "checks": checks,
        "serial": serial,
        "pid": pid,
        "plan_hash": plan_hash,
        "offset_spec": OFFSET_SPEC,
        "evidence": evidence,
        "ledger": ledger.to_dict(),
        "scope": "E7 composes multiple E6 analysis scenarios into one reproducible local campaign; all facts stay local, loader ambiguity is retained, and no causal claim is fabricated.",
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serial", required=True)
    parser.add_argument("--pid", type=int)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        result = verify(args.serial, args.pid or start_fixture(args.serial)[0])
    except Exception as error:
        result = {"passed": False, "error": str(error), "traceback": traceback.format_exc()}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in result.items() if k not in ("evidence", "ledger")}, ensure_ascii=True, indent=2))
    if not result["passed"]:
        raise SystemExit(1)
