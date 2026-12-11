#!/usr/bin/env python3
"""tools/regression/run_regression.py - single cross-platform regression runner.

Runs the whole acceptance ladder against one attached device, in a fixed order,
one stage at a time (UIAutomation dumps and the injected fixture do not tolerate
contention). One runner for Windows, Linux and macOS: a stage added here is
added everywhere.

Usage:
  python tools/regression/run_regression.py [--serial <id>] [--python <interp>]
                                            [--summary <path>] [--only STAGE]... [--list]

Stage table (counts are the per-stage check totals):
  F0-doctor(12) -> P18 x4 -> P1-core(17) E1(16) E2(24) E3(24) E4(18) E5(32)
  E6(27) E7(29) E8(19) E9(35) E10(29) E11(39) F0-surface(33) F1-integrity(32)
  F2-introspection(48) -> E12(47) -> P17 nine groups (22/26/101/61/45/158/69/19/11 = 512)

Notes:
  * Defaults to the only attached device instead of a hard-coded serial.
  * Every stage has a wall-clock cap (STAGE_TIMEOUT, default 3600 s) so a wedged
    fixture fails one stage instead of hanging the run.
  * Reports are written under the canonical names the downstream stages read
    (E12 exports E11, F1 folds E7, nb.py call reads E1, ...); a fresh checkout
    has no historical artifacts/ to borrow from.
  * P17 reports keep the e11-reg-check_<name>.json spelling that the E12 index
    classifies as P17.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ART = ROOT / "artifacts"
WORK_TMP = ROOT / "work" / "tmp"

STAGES = [
    "F0-env",
    "F0-doctor",
    "P18-plain_unload", "P18-native_unload", "P18-reload_after", "P18-same_method",
    "P1-core",
    "E1", "E2", "E3", "E4", "E5", "E6", "E7", "E8", "E9", "E10", "E11",
    "F0-surface", "F0-run", "F1-integrity", "F2-introspection", "E12",
    "P17-resident_handover", "P17-engine_session", "P17-java_service",
    "P17-resident_scripts", "P17-resident_native", "P17-resident_trace",
    "P17-async_calls", "P17-phone_scripts", "P17-script_delivery",
    "P17-instrumentation_protocol",
]

P18_VARIANTS = ["plain_unload", "native_unload", "reload_after", "same_method"]

# Features driven by a single tools/check_*.py script, in run order.
FEATURES = [
    ("P1-core", "check_p1_core.py", False),
    ("E1", "check_e1_call_kernel.py", False),
    ("E2", "check_e2_call_trace_kernel.py", False),
    ("E3", "check_e3_call_scope.py", False),
    ("E4", "check_e4_generalization.py", False),
    ("E5", "check_e5_generalized_scope.py", False),
    ("E6", "check_e6_analysis_session.py", False),
    ("E7", "check_e7_analysis_campaign.py", False),
    ("E8", "check_e8_analysis_kernel.py", False),
    ("E9", "check_e9_generalization_matrix.py", False),
    ("E10", "check_e10_controlled_execution.py", False),
    ("E11", "check_e11_batch_analysis.py", False),
    ("F0-surface", "check_nb_stable_surface.py", True),
    ("F0-run", "check_nb_run.py", False),
    ("F1-integrity", "check_evidence_integrity.py", True),
    ("F2-introspection", "check_f2_memory_introspection.py", False),
]

# E12 indexes everything in artifacts/, so it runs after the P17 groups below.
E12_STAGE = ("E12", "check_e12_local_workbench.py")

P17_GROUPS = [
    ("P17-resident_handover", "check_resident_handover.py"),
    ("P17-engine_session", "check_engine_session.py"),
    ("P17-java_service", "check_java_service.py"),
    ("P17-resident_scripts", "check_resident_scripts.py"),
    ("P17-resident_native", "check_resident_native.py"),
    ("P17-resident_trace", "check_resident_trace.py"),
    ("P17-async_calls", "check_async_calls.py"),
    ("P17-phone_scripts", "check_phone_scripts.py"),
    ("P17-script_delivery", "check_script_delivery.py"),
]

CANONICAL = {
    "P1-core": "p1-core-acceptance.json",
    "E1": "e1-kernel-acceptance.json",
    "E2": "e2-kernel-acceptance.json",
    "E3": "e3-kernel-acceptance.json",
    "E4": "e4-generalization-acceptance.json",
    "E5": "e5-generalized-scope-acceptance.json",
    "E6": "e6-programmable-session-acceptance.json",
    "E7": "e7-analysis-campaign-acceptance.json",
    "E8": "e8-kernel-acceptance.json",
    "E9": "e9-generalization-matrix-acceptance.json",
    "E10": "e10-controlled-execution-acceptance.json",
    "E11": "e11-batch-analysis-acceptance.json",
    "F2-introspection": "f2-memory-introspection-acceptance.json",
}


def stage_timeout() -> int:
    try:
        return max(1, int(os.environ.get("STAGE_TIMEOUT", "3600")))
    except ValueError:
        return 3600


def adb_serial() -> str:
    """First device in `adb devices` with state `device`."""
    adb = shutil.which("adb") or "adb"
    try:
        listing = subprocess.run([adb, "devices"], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return ""
    for line in listing.stdout.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "device":
            return parts[0]
    return ""


def fetch_python(explicit: str) -> str:
    """The interpreter that owns frida; the venv lives beside frida-c."""
    if explicit:
        return explicit
    for candidate in (
        ROOT.parent / "frida-c" / "build-verify-client" / "bin" / "python",
        ROOT.parent / "frida-c" / "build-verify-client" / "Scripts" / "python.exe",
    ):
        if candidate.exists():
            return str(candidate)
    return sys.executable


def read_report(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def read_passed(path: Path) -> bool:
    return read_report(path).get("passed") is True


def run(cmd: list[str], timeout: int) -> int:
    """Run one stage; a timeout is reported like a stage failure, not an abort."""
    try:
        return subprocess.run(cmd, cwd=str(ROOT), timeout=timeout,
                              stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL).returncode
    except subprocess.TimeoutExpired:
        return 124
    except OSError:
        return 127


class Run:
    def __init__(self, serial: str, python: str, only: list[str]):
        self.serial = serial
        self.python = python
        self.only = only
        self.timeout = stage_timeout()
        self.stages: list[dict] = []
        self.failures: list[str] = []

    def wanted(self, label: str) -> bool:
        return not self.only or label in self.only

    def record(self, label: str, code: int, report: Path) -> None:
        data = read_report(report)
        ok = code == 0 and data.get("passed") is True
        # xfail: the driver states the failure is a known upstream limitation
        # (frida cannot replace one method from several scripts); keep the
        # evidence but do not fail the suite on it.
        expected = (not ok) and data.get("xfail") is True
        status = "pass" if ok else ("xfail" if expected else "fail")
        print(f"  exit={code} passed={1 if ok else 0}" +
              (" xfail=1" if expected else ""), flush=True)
        if status == "fail":
            self.failures.append(label)
        self.stages.append({
            "stage": label,
            "exit": code,
            "passed": ok,
            "status": status,
            "note": data.get("upstream_limitation", "") if expected else "",
            "report": str(report.relative_to(ROOT)) if report else "",
        })

    # -- stage kinds -------------------------------------------------------
    def feature(self, label: str, script: str, noserial: bool) -> None:
        if not self.wanted(label):
            return
        print(f"=== {label} ===", flush=True)
        report = ART / CANONICAL.get(label, f"reg-{label.lower()}.json")
        cmd = [self.python, str(ROOT / "tools" / script), "--output", str(report)]
        if not noserial:
            cmd[2:2] = ["--serial", self.serial]
        self.record(label, run(cmd, self.timeout), report)

    def p18(self, variant: str) -> None:
        label = f"P18-{variant}"
        if not self.wanted(label):
            return
        print(f"=== {label} ===", flush=True)
        report = ART / f"p18-ctl-{variant}.json"
        cmd = [self.python, str(ROOT / "tools" / "regression" / "p18_control.py"),
               variant, "--serial", self.serial]
        self.record(label, run(cmd, self.timeout), report)

    def p17(self, label: str, script: str) -> None:
        if not self.wanted(label):
            return
        print(f"=== {label} ===", flush=True)
        name = Path(script).stem.removeprefix("check_")
        report = ART / f"e11-reg-check_{name}.json"
        cmd = [self.python, str(ROOT / "tools" / script),
               "--serial", self.serial, "--output", str(report)]
        self.record(label, run(cmd, self.timeout), report)

    def env(self) -> None:
        """Toolchain pre-flight: SDK/NDK/cmake + the frida-pinned venv.

        Deliberately uses sys.executable, not self.python: when the venv is the
        thing that is missing, the venv interpreter cannot run the check.
        """
        label = "F0-env"
        if not self.wanted(label):
            return
        print(f"=== {label} ===", flush=True)
        report = ART / "nb-env-reg.json"
        cmd = [sys.executable, str(ROOT / "tools" / "bootstrap_env.py"),
               "--check", "--output", str(report)]
        self.record(label, run(cmd, self.timeout), report)

    def doctor(self) -> None:
        label = "F0-doctor"
        if not self.wanted(label):
            return
        print(f"=== {label} ===", flush=True)
        report = ART / "nb-doctor-reg.json"
        cmd = [self.python, str(ROOT / "tools" / "nb.py"), "doctor", "--output", str(report)]
        self.record(label, run(cmd, self.timeout), report)

    def export_for_surface(self) -> None:
        """F0-surface re-exports E11 metadata; a fresh clone has no leftover."""
        if not self.wanted("F0-surface"):
            return
        run([self.python, str(ROOT / "tools" / "nb.py"), "export",
             "--report", "e11-batch-analysis-acceptance.json",
             "--output", str(ART / "e12-export-e11.json")], self.timeout)

    def protocol(self) -> None:
        label = "P17-instrumentation_protocol"
        if not self.wanted(label):
            return
        print(f"=== {label} ===", flush=True)
        report = ART / "e11-reg-check_instrumentation_protocol.json"
        probe = (
            "import sys; sys.path.insert(0, sys.argv[1]);"
            "from fixture_control import start_fixture;"
            "pid, _runtime = start_fixture(sys.argv[2]); print(pid)"
        )
        try:
            started = subprocess.run(
                [self.python, "-c", probe, str(ROOT / "tools"), self.serial],
                cwd=str(ROOT), timeout=self.timeout, capture_output=True, text=True)
            pid = (started.stdout or "").strip().splitlines()[-1] if started.stdout.strip() else ""
        except (subprocess.SubprocessError, IndexError):
            pid = ""
        if not pid:
            print("  fixturePid unavailable", flush=True)
            self.record(label, -1, report)
            return
        print(f"  fixturePid={pid}", flush=True)
        cmd = [self.python, str(ROOT / "tools" / "check_instrumentation_protocol.py"),
               "--serial", self.serial, "--pid", pid, "--output", str(report)]
        self.record(label, run(cmd, self.timeout), report)

    # -- ladder ------------------------------------------------------------
    def execute(self) -> int:
        self.env()
        self.doctor()
        for variant in P18_VARIANTS:
            self.p18(variant)
        for label, script, noserial in FEATURES:
            if label == "F0-surface":
                self.export_for_surface()
            self.feature(label, script, noserial)
        for label, script in P17_GROUPS:
            self.p17(label, script)
        self.protocol()
        # Last: E12 indexes every report in artifacts/, including the
        # e11-reg-check_*.json files the P17 groups just wrote.
        self.feature(*E12_STAGE, True)
        return self.summarise()

    def summarise(self) -> int:
        summary = Path(os.environ.get("REGRESSION_SUMMARY") or ART / "regression-summary.json")
        payload = {
            "runner": "tools/regression/run_regression.py",
            "serial": self.serial,
            "python": self.python,
            "stages": self.stages,
            "failures": self.failures,
            "allpass": not self.failures,
        }
        summary.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
                           encoding="utf-8")
        print("")
        print(f"SUMMARY failures={len(self.failures)}")
        print(f"summary written: {summary}")
        if self.failures:
            print("failed stages: " + " ".join(self.failures))
            return 1
        return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run the NewBlackbox acceptance ladder on one attached device.",
        epilog="Stages: " + " ".join(STAGES))
    parser.add_argument("-s", "--serial", default="", help="device serial (default: the only one attached)")
    parser.add_argument("-p", "--python", default="", help="interpreter with frida (default: frida-c venv)")
    parser.add_argument("--summary", default="", help="summary path (default: artifacts/regression-summary.json)")
    parser.add_argument("--only", action="append", default=[], metavar="STAGE",
                        help="run one stage (repeatable)")
    parser.add_argument("--list", action="store_true", help="print the stage names and exit")
    args = parser.parse_args(argv)

    if args.list:
        print("\n".join(STAGES))
        return 0

    serial = args.serial or adb_serial()
    if not serial:
        print("no device: pass --serial or attach one", file=sys.stderr)
        return 2

    unknown = [name for name in args.only if name not in STAGES]
    if unknown:
        print("unknown stage: " + ", ".join(unknown), file=sys.stderr)
        return 2

    ART.mkdir(parents=True, exist_ok=True)
    WORK_TMP.mkdir(parents=True, exist_ok=True)
    for var in ("TEMP", "TMP", "TMPDIR"):
        os.environ[var] = str(WORK_TMP)
    if args.summary:
        os.environ["REGRESSION_SUMMARY"] = args.summary

    return Run(serial, fetch_python(args.python), args.only).execute()


if __name__ == "__main__":
    raise SystemExit(main())
