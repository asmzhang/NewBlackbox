"""Live acceptance for `nb.py run` (the only device-touching surface command).

`check_nb_stable_surface.py` proves the surface is read-only and that the live
driver is isolated in `nb_run.py`. This check proves the driver actually works:
it shells out to the real CLI, runs a two-target spec (one Java binding, one
native call) against a live target, and verifies the evidence that comes back.

Boundaries held here: no hooks, no native code, no new transport (the driver
delegates to E6), no sample/SO/APK bytes in the report, and the spec file on
disk is never rewritten by the run.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path
from typing import Any

TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parent
sys.path.insert(0, str(TOOLS))

import nb_run  # noqa: E402
from fixture_control import start_fixture  # noqa: E402

PY = sys.executable
NB = TOOLS / "nb.py"

GOOD_SPEC = {
    "analysis_id": "nb-run-acceptance",
    "budget": {"max_targets": 3},
    "targets": [
        {
            "id": "fixture-java-add",
            "kind": "java_binding",
            "class_name": "dev.nativeengine.fixture.Fixture",
            "method": "nativeAdd",
            "argument_types": ["int", "int"],
            "return_type": "int",
            "loader_id": "unknown",
            "call": {
                "arguments": [{"type": "int", "value": 20}, {"type": "int", "value": 22}],
                "expected_value": 42,
                "timeout_ms": 10000,
            },
        },
        {
            "id": "libc-abs",
            "kind": "native",
            "module_name": "libc.so",
            "instance_id": "auto",
            "symbol": "abs",
            "return_type": "i32",
            "arguments": [{"type": "i32", "value": -5}],
            "expected_value": 5,
            "path_fragment": "/apex/com.android.runtime/lib64/bionic/libc.so",
            "timeout_ms": 10000,
            "loader_id": "unknown",
        },
    ],
}

BAD_SPEC = {"analysis_id": "nb-run-bad", "targets": []}

# Tokens that would mean the driver leaked target bytes into the report.
FORBIDDEN_REPORT_TOKENS = ("sample_bytes", "apk_path", "dex_bytes", "so_bytes", "dump_bytes")


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run_cli(*args: str) -> tuple[int, dict[str, Any], str]:
    result = subprocess.run([PY, str(NB), *args], capture_output=True, text=True, check=False)
    try:
        payload = json.loads(result.stdout)
    except Exception:
        payload = {}
    return result.returncode, payload, result.stdout + result.stderr


def write_spec(directory: Path, name: str, spec: dict[str, Any]) -> Path:
    path = directory / name
    path.write_text(json.dumps(spec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def verify(serial: str, pid: int) -> dict[str, Any]:
    checks: dict[str, bool] = {}
    evidence: dict[str, Any] = {}

    def check(name: str, condition: Any) -> None:
        checks[name] = bool(condition)

    check("run_version_pinned", nb_run.RUN_VERSION == "nb-run-1.0")

    work_dir = ROOT / "work" / "tmp"
    work_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="nb-run-check-", dir=str(work_dir)) as tmp:
        tmp_dir = Path(tmp)

        # --- failure paths must not need a device -------------------------
        bad_path = write_spec(tmp_dir, "bad-spec.json", BAD_SPEC)
        bad_code, bad_payload, _ = run_cli(
            "run", "--spec", str(bad_path), "--serial", "definitely-not-a-device")
        check("bad_spec_exit_two", bad_code == 2)
        check("bad_spec_is_structured", bad_payload.get("kind") == "SURFACE_FAILED")
        check("bad_spec_names_field", "targets" in str(bad_payload.get("error", "")))
        check("bad_spec_fails_before_device",
              "definitely-not-a-device" not in str(bad_payload.get("error", "")))

        missing_code, missing_payload, _ = run_cli(
            "run", "--spec", str(tmp_dir / "nope.json"), "--serial", serial)
        check("missing_spec_exit_two", missing_code == 2)
        check("missing_spec_is_structured", missing_payload.get("kind") == "SURFACE_FAILED")

        # --- the real run -------------------------------------------------
        good_path = write_spec(tmp_dir, "good-spec.json", GOOD_SPEC)
        before_hash = sha256(good_path)
        out_path = tmp_dir / "run-report.json"
        code, payload, raw = run_cli(
            "run", "--spec", str(good_path), "--serial", serial,
            "--pid", str(pid), "--output", str(out_path))
        check("run_exit_zero", code == 0)
        check("run_passed", payload.get("passed") is True)
        check("run_writes_output", out_path.is_file())
        check("spec_file_not_mutated", sha256(good_path) == before_hash)

        report = json.loads(out_path.read_text(encoding="utf-8")) if out_path.is_file() else {}
        driver = report.get("driver") or {}
        check("driver_block_present", all((
            driver.get("run_version") == nb_run.RUN_VERSION,
            driver.get("live") is True,
            driver.get("serial") == serial,
            driver.get("pid") == pid,
            driver.get("target_runtime") == "existing",
        )))
        check("driver_binds_auto_instance", bool(driver.get("auto_instances")))
        check("auto_instance_rewritten",
              report.get("targets", {}).get("libc-abs", {})
              .get("instance", {}).get("instance_id", "auto") != "auto")

        targets = report.get("targets", {})
        check("java_call_value", targets.get("fixture-java-add", {}).get("call_value") == 42)
        check("native_call_value", targets.get("libc-abs", {}).get("call_value") == 5)

        ledger = report.get("ledger") or {}
        records = ledger.get("records") or []
        levels = {record.get("evidence_level") for record in records}
        event_types = {record.get("event_type") for record in records}
        check("ledger_has_records", len(records) >= 8)
        check("ledger_all_observed", levels == {"observed"})
        check("ledger_has_analysis_brackets",
              {"e6_analysis_started", "e6_analysis_completed"} <= event_types)
        check("ledger_has_call_results", "active_call_result" in event_types)
        check("unresolved_declares_loader_unknown",
              any("loader identity unknown" in note for note in report.get("unresolved", [])))
        check("offset_spec_declared", str(report.get("offset_spec", "")).startswith("api33-arm64:"))

        text = json.dumps(report, ensure_ascii=False)
        check("no_sample_bytes_in_report",
              not any(token in text for token in FORBIDDEN_REPORT_TOKENS))
        evidence["report_size_bytes"] = len(text)
        evidence["event_types"] = sorted(event_types)

        evidence["spec_files"] = [bad_path.name, good_path.name]
        evidence["bad_spec_error"] = bad_payload.get("error")
        evidence["driver"] = driver
        evidence["unresolved"] = report.get("unresolved")
        evidence["ledger_summary"] = report.get("ledger_summary")

    return {
        "passed": all(checks.values()),
        "checks": checks,
        "checks_total": len(checks),
        "checks_passed": sum(1 for value in checks.values() if value),
        "serial": serial,
        "pid": pid,
        "run_version": nb_run.RUN_VERSION,
        "evidence": evidence,
        "scope": "nb.py run drives one AnalysisSpec through E6; the report is observed-only, "
                 "loader ambiguity is retained, and no sample bytes leave the device.",
    }


def main() -> int:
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
    print(json.dumps({k: v for k, v in result.items() if k != "evidence"}, ensure_ascii=True, indent=2))
    return 0 if result.get("passed") else 1


if __name__ == "__main__":
    raise SystemExit(main())
