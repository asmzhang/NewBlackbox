"""Local acceptance for the NewBlackbox stable engine surface.

This check does not connect to a device and does not add runtime primitives. It
verifies that `tools/nb.py` exposes the agreed stable CLI over already-verified
E0-E12 evidence and that every command stays local/metadata-only.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parent
sys.path.insert(0, str(TOOLS))

import nb  # noqa: E402

PY = sys.executable
NB = TOOLS / "nb.py"


def run_nb(*args: str) -> tuple[int, dict[str, Any]]:
    result = subprocess.run(
        [PY, str(NB), *args],
        capture_output=True,
        text=True,
        check=False,
    )
    try:
        payload = json.loads(result.stdout)
    except Exception:
        payload = {"stdout": result.stdout, "stderr": result.stderr}
    return result.returncode, payload


def make_checks() -> dict[str, bool]:
    checks: dict[str, bool] = {}

    def check(name: str, condition: bool) -> None:
        checks[name] = bool(condition)

    check("surface_version_pinned", nb.SURFACE_VERSION == "nb-stable-surface-1.0")
    caps = nb.surface_capabilities()
    check("capabilities_has_all_commands", all(caps.get(name) is True for name in (
        "doctor", "capabilities", "bind", "call", "scope", "campaign", "query", "export", "run")))
    check("capabilities_declares_live_driver", caps.get("drives_device") is True)
    check("capabilities_no_new_primitives", all(caps.get(name) is False for name in (
        "hooks_added", "native_code_added", "network_transport_added", "ui_added")))
    check("capabilities_no_external_bytes", all(caps.get(name) is True for name in (
        "no_sample_bytes", "no_report_body_export", "no_memory_dump_bytes", "local_only")))

    code, help_payload = run_nb("--help")
    check("cli_help_exit_zero", code == 0)
    help_text = help_payload.get("stdout", "")
    check("cli_help_lists_commands", all(name in help_text for name in (
        "doctor", "capabilities", "bind", "call", "scope", "campaign", "query", "export", "run")))

    run_help_code, run_help_payload = run_nb("run", "--help")
    check("run_help_exit_zero", run_help_code == 0)
    run_help_text = run_help_payload.get("stdout", "")
    check("run_help_documents_spec_and_pid", all(
        token in run_help_text for token in ("--spec", "--serial", "--pid")))

    run_missing_code, _ = run_nb("run", "--serial", "irrelevant")
    check("run_requires_spec", run_missing_code == 2)

    doctor_code, doctor_payload = run_nb("doctor")
    check("doctor_exit_zero", doctor_code == 0)
    check("doctor_passed", doctor_payload.get("passed") is True)
    check("doctor_check_count", doctor_payload.get("check_count") == 12)

    cap_code, cap_payload = run_nb("capabilities")
    check("capabilities_command_exit_zero", cap_code == 0)
    check("capabilities_command_matches_api", cap_payload.get("surface_version") == nb.SURFACE_VERSION)

    bind_code, bind_payload = run_nb("bind")
    check("bind_exit_zero", bind_code == 0)
    check("bind_passed", bind_payload.get("passed") is True)
    check("bind_observed_join", bool(bind_payload.get("observed_joins")))

    call_code, call_payload = run_nb("call")
    check("call_exit_zero", call_code == 0)
    check("call_passed", call_payload.get("passed") is True)
    check("call_offset_spec", call_payload.get("offset_spec") == "api33-arm64:jni16/quick24")
    check("call_java_result", call_payload.get("java_call", {}).get("state") in {"succeeded", "completed"})

    scope_code, scope_payload = run_nb("scope")
    check("scope_exit_zero", scope_code == 0)
    check("scope_passed", scope_payload.get("passed") is True)
    check("scope_sources", set(scope_payload.get("scope", {}).get("sources", [])) >= {"native", "trace"})
    check("scope_partial_not_overstated", scope_payload.get("scope", {}).get("completeness") == "partial")

    campaign_code, campaign_payload = run_nb("campaign")
    check("campaign_exit_zero", campaign_code == 0)
    check("campaign_passed", campaign_payload.get("passed") is True)
    check("campaign_plan_hash", len(str(campaign_payload.get("plan_hash", ""))) == 64)

    query_code, query_payload = run_nb("query", "--stage", "E11")
    check("query_exit_zero", query_code == 0)
    check("query_stage_e11_nonempty", query_payload.get("count", 0) > 0)
    check("query_has_workbench_version", query_payload.get("workbench_version", "").startswith("e12-workbench-"))

    export_code, export_payload = run_nb("export", "--report", "e12-export-e11.json")
    check("export_exit_zero", export_code == 0)
    check("export_metadata_only", all((
        export_payload.get("body_included") is False,
        export_payload.get("no_sample_bytes") is True,
        export_payload.get("report", {}).get("sha256"),
    )))

    bad_code, bad_payload = run_nb("export", "--report", "definitely-missing-report.json")
    check("export_rejects_missing_report", bad_code == 2)
    check("export_failure_is_structured", bad_payload.get("kind") == "SURFACE_FAILED")

    # The read-only guarantee used to be "nb.py never touches a device", which
    # also meant it could not run anything. Now the surface is split: nb.py
    # stays read-only, and the single live driver lives in nb_run.py. Assert the
    # split mechanically so neither side drifts.
    device_tokens = ("TargetSession(", "start_fixture(", "frida.get_device_manager")
    nb_source = (TOOLS / "nb.py").read_text(encoding="utf-8")
    driver_source = (TOOLS / "nb_run.py").read_text(encoding="utf-8")
    check("nb_surface_read_only", not any(token in nb_source for token in device_tokens))
    check("live_driver_isolated", any(token in driver_source for token in device_tokens))
    check("live_driver_delegates_to_e6", "E6AnalysisSession" in driver_source)
    check("live_driver_no_new_transport", "EngineClient" not in driver_source)
    return checks


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    checks = make_checks()
    result = {
        "passed": all(checks.values()),
        "checks": checks,
        "checks_total": len(checks),
        "checks_passed": sum(1 for value in checks.values() if value),
        "surface_version": nb.SURFACE_VERSION,
        "scope": "Read-only stable CLI over already-verified local evidence; no hooks, native code, transport, UI, report bodies, or dump bytes.",
    }
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({
        "passed": result["passed"],
        "checks_total": result["checks_total"],
        "checks_passed": result["checks_passed"],
        "output": str(output),
    }, ensure_ascii=False))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
