#!/usr/bin/env python3
"""NewBlackbox stable surface.

Current scope: `doctor` validates the dependency/build-derivative contract in
`deps.lock`. It is deliberately local-only: no device access, no sample/SO/APK
uploads, no report bodies and no workspace mutation.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Any


DOCTOR_VERSION = "nb-doctor-1.0"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def read_json(path: Path) -> dict[str, Any]:
    return json.loads(read_text(path))


def git_head(repo: Path) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def git_status_porcelain(repo: Path) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), "status", "--porcelain"],
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def add_check(checks: list[dict[str, Any]], name: str, ok: bool, detail: Any) -> None:
    checks.append({"name": name, "ok": bool(ok), "detail": detail})


def doctor(workspace: Path, lock_path: Path) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []
    lock: dict[str, Any] = {}
    resolved: dict[str, Any] = {}

    try:
        lock = read_json(lock_path)
        add_check(checks, "deps_lock_parsed", True, str(lock_path))
    except Exception as exc:
        add_check(checks, "deps_lock_parsed", False, f"{type(exc).__name__}: {exc}")
        return finalize(checks, resolved)

    required = ["schema_version", "main_project", "policy", "frida_c", "runtime_source", "offset_spec"]
    missing = [key for key in required if key not in lock]
    add_check(checks, "deps_lock_fields", not missing, {"missing": missing})

    try:
        frida_c = (workspace / str(lock["frida_c"]["path"])).resolve()
        source_rel = str(lock["runtime_source"]["android_js_path"])
        source = (frida_c / source_rel).resolve()
        generated = {
            key: (workspace / str(value)).resolve()
            for key, value in lock["generated_derivatives"].items()
        }
        resolved = {
            "workspace": str(workspace),
            "frida_c": str(frida_c),
            "source": str(source),
            "generated": {key: str(value) for key, value in generated.items()},
        }
        add_check(checks, "paths_resolved", True, resolved)
    except Exception as exc:
        add_check(checks, "paths_resolved", False, f"{type(exc).__name__}: {exc}")
        return finalize(checks, resolved)

    expected_head = str(lock["frida_c"].get("commit", ""))
    try:
        actual_head = git_head(frida_c)
        add_check(
            checks,
            "frida_c_head",
            actual_head == expected_head,
            {"expected": expected_head, "actual": actual_head},
        )
    except Exception as exc:
        add_check(checks, "frida_c_head", False, f"{type(exc).__name__}: {exc}")

    expected_source_hash = str(lock["runtime_source"].get("sha256", "")).upper()
    try:
        actual_source_hash = sha256_file(source)
        add_check(
            checks,
            "source_android_js_hash",
            actual_source_hash == expected_source_hash,
            {"expected": expected_source_hash, "actual": actual_source_hash},
        )
    except Exception as exc:
        add_check(checks, "source_android_js_hash", False, f"{type(exc).__name__}: {exc}")

    generated_android = generated.get("android_js")
    try:
        assert generated_android is not None
        actual_generated_hash = sha256_file(generated_android)
        add_check(
            checks,
            "generated_android_js_matches_source",
            actual_generated_hash == expected_source_hash,
            {"expected": expected_source_hash, "actual": actual_generated_hash},
        )
    except Exception as exc:
        add_check(checks, "generated_android_js_matches_source", False, f"{type(exc).__name__}: {exc}")

    try:
        required_generated = ["android_js", "java_js", "gumquickscript_java_h", "instrumentation_so"]
        missing_generated = [name for name in required_generated if not generated.get(name) or not generated[name].exists()]
        add_check(checks, "generated_derivatives_present", not missing_generated, {"missing": missing_generated})

        freshness: dict[str, Any] = {}
        source_mtime = source.stat().st_mtime
        for name in ["android_js", "java_js", "gumquickscript_java_h"]:
            path = generated.get(name)
            if path and path.exists():
                gen_mtime = path.stat().st_mtime
                freshness[name] = {
                    "source_mtime": source_mtime,
                    "generated_mtime": gen_mtime,
                    "fresh": gen_mtime >= source_mtime,
                }
        add_check(
            checks,
            "generated_derivatives_fresh",
            bool(freshness) and all(item["fresh"] for item in freshness.values()),
            freshness,
        )
    except Exception as exc:
        add_check(checks, "generated_derivatives_present", False, f"{type(exc).__name__}: {exc}")
        add_check(checks, "generated_derivatives_fresh", False, f"{type(exc).__name__}: {exc}")

    java_js = generated.get("java_js")
    try:
        assert java_js is not None
        text = read_text(java_js)
        markers = [str(item) for item in lock.get("generated_markers", [])]
        absent = [item for item in markers if item not in text]
        add_check(checks, "generated_java_js_markers", not absent, {"absent": absent, "markers": markers})
    except Exception as exc:
        add_check(checks, "generated_java_js_markers", False, f"{type(exc).__name__}: {exc}")

    so_path = generated.get("instrumentation_so")
    try:
        assert so_path is not None
        blob = so_path.read_bytes()
        symbols = [str(item).encode("ascii") for item in lock.get("exported_symbols", [])]
        absent = [symbol.decode("ascii") for symbol in symbols if symbol not in blob]
        add_check(checks, "instrumentation_so_export_markers", not absent, {"absent": absent})
    except Exception as exc:
        add_check(checks, "instrumentation_so_export_markers", False, f"{type(exc).__name__}: {exc}")

    exports_map = workspace / "native-instrumentation" / "exports.map"
    try:
        text = read_text(exports_map)
        symbols = [str(item) for item in lock.get("exported_symbols", [])]
        absent = [item for item in symbols if item not in text]
        add_check(checks, "exports_map_symbols", not absent, {"absent": absent})
    except Exception as exc:
        add_check(checks, "exports_map_symbols", False, f"{type(exc).__name__}: {exc}")

    try:
        status = git_status_porcelain(frida_c)
        add_check(checks, "frida_c_worktree_clean", status == "", {"status": status or "(clean)"})
    except Exception as exc:
        add_check(checks, "frida_c_worktree_clean", False, f"{type(exc).__name__}: {exc}")

    return finalize(checks, resolved)


def finalize(checks: list[dict[str, Any]], resolved: dict[str, Any]) -> dict[str, Any]:
    passed = all(item["ok"] for item in checks) if checks else False
    return {
        "doctor_version": DOCTOR_VERSION,
        "status": "PASS" if passed else "FAIL",
        "passed": passed,
        "check_count": len(checks),
        "failed_count": sum(1 for item in checks if not item["ok"]),
        "checks": checks,
        "resolved": resolved,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="NewBlackbox stable surface")
    subparsers = parser.add_subparsers(dest="command", required=True)

    doctor_parser = subparsers.add_parser("doctor", help="Validate dependency/build-derivative contract")
    doctor_parser.add_argument("--workspace", default=str(Path(__file__).resolve().parent.parent))
    doctor_parser.add_argument("--deps-lock", default=None)
    doctor_parser.add_argument("--output", default=None, help="Optional path to write the JSON report")

    args = parser.parse_args(argv)
    if args.command == "doctor":
        workspace = Path(args.workspace).resolve()
        lock_path = Path(args.deps_lock).resolve() if args.deps_lock else workspace / "deps.lock"
        try:
            report = doctor(workspace, lock_path)
        except Exception as exc:
            report = {
                "doctor_version": DOCTOR_VERSION,
                "status": "FAIL",
                "passed": False,
                "fatal": f"{type(exc).__name__}: {exc}",
                "checks": [],
            }
        rendered = json.dumps(report, ensure_ascii=False, indent=2)
        print(rendered)
        if args.output:
            output = Path(args.output).resolve()
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(rendered + "\n", encoding="utf-8")
        return 0 if report.get("passed") else 2

    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
