"""Shared acceptance-check helpers (audit simplification ③).

Two closure shapes exist across the ~40 check scripts: the dict-of-bool +
assert-raise style (check_e11, check_e9, …) and the append-list style. New
scripts should use one of the factories below instead of hand-rolling another
copy; existing scripts migrate opportunistically (zero behavior change is the
priority — the regression battery is the verification backbone).

`run_acceptance` wraps the common __main__ tail: run scenario, dump JSON
report, exit 0/2. It is exercised by tools/regression/run_regression.ps1.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Callable


def dict_check(store: dict[str, bool]) -> Callable[[str, Any], bool]:
    """Assert-raise style checker writing into a dict (check_e11/e9 family)."""
    def check(name: str, condition: Any) -> bool:
        store[name] = bool(condition)
        if not condition:
            raise AssertionError(name)
        return bool(condition)
    return check


def list_check(store: list[dict[str, Any]]) -> Callable[[str, Any, Any], bool]:
    """Append-list style checker (detail-tolerant family)."""
    def check(name: str, condition: Any, detail: Any = "") -> bool:
        store.append({"name": name, "passed": bool(condition), "detail": detail})
        return bool(condition)
    return check


def write_report(report: dict[str, Any], output: str | Path | None) -> int:
    """Dump a report as UTF-8 JSON; returns the process exit code (0/2)."""
    passed = bool(report.get("passed"))
    if output:
        Path(output).write_text(
            json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False),
            encoding="utf-8",
        )
    print(json.dumps(
        {"passed": passed,
         "checks_total": report.get("checks_total"),
         "checks_passed": report.get("checks_passed"),
         "output": output},
        sort_keys=True,
    ))
    return 0 if passed else 2


def run_acceptance(scenario: Callable[[], dict[str, Any]], output: str | Path | None) -> int:
    """Run a verify() scenario and emit its JSON report; never raises."""
    try:
        report = scenario()
    except Exception as exc:  # noqa: BLE001 - acceptance must always emit a report
        report = {
            "passed": False,
            "error": f"{type(exc).__name__}: {exc}",
            "checks_total": 0,
            "checks_passed": 0,
        }
    return write_report(report, output)


__all__ = ["dict_check", "list_check", "write_report", "run_acceptance"]
