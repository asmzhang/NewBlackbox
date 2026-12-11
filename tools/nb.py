#!/usr/bin/env python3
"""NewBlackbox stable engine surface.

`doctor` validates the dependency/build-derivative contract in `deps.lock`.
The remaining commands expose already-verified E0-E12 evidence as read-only
local summaries. This surface adds no hooks, native code, device transport,
formal UI, or external export of sample/SO/APK/report bodies/memory dumps.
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
SURFACE_VERSION = "nb-stable-surface-1.0"


def workspace_root() -> Path:
    return Path(__file__).resolve().parent.parent


def artifacts_dir() -> Path:
    return workspace_root() / "artifacts"


def read_report(name_or_path: str | Path) -> dict[str, Any]:
    path = Path(name_or_path)
    if not path.is_absolute() and not path.exists():
        path = artifacts_dir() / path
    data = read_json(path)
    if not isinstance(data, dict):
        raise ValueError("report must be a JSON object")
    return data


def surface_capabilities() -> dict[str, Any]:
    return {
        "surface_version": SURFACE_VERSION,
        "doctor": True,
        "capabilities": True,
        "bind": True,
        "call": True,
        "scope": True,
        "campaign": True,
        "query": True,
        "export": True,
        "run": True,
        "drives_device": True,
        "hooks_added": False,
        "native_code_added": False,
        "network_transport_added": False,
        "ui_added": False,
        "no_sample_bytes": True,
        "no_report_body_export": True,
        "no_memory_dump_bytes": True,
        "local_only": True,
        # F2: read-only memory introspection. The dump capability migrated from
        # dump_unsupported (E11 probe over a session without a memory primitive)
        # to dump_read_only: tools/f2_memory_introspection.py exposes bounded,
        # module/symbol-anchored read_memory primitives with zero writes, and
        # read bytes are reduced to sha256+length before any report or export.
        "dump_capability": "dump_read_only",
        "memory_read_primitives": ["list_modules", "module_ranges", "read_memory", "read_symbol"],
        "memory_writes": False,
        "memory_bytes_local_only": True,
    }


def require_section(report: dict[str, Any], name: str) -> dict[str, Any]:
    """Audit guard: a renamed/missing producer scenario must fail loudly.

    Summaries used to fall back to {} and render every field as null —
    a silent degradation when a check report's scenario key changed.
    """
    section = report.get(name)
    if not isinstance(section, dict) or not section:
        raise ValueError(
            f"report is missing required '{name}' section "
            "(producer scenario renamed or report is not a check report?)"
        )
    return section


def summarize_bind(report: dict[str, Any]) -> dict[str, Any]:
    joins = report.get("observed_joins", [])
    if not isinstance(joins, list):
        joins = []
    return {
        "surface_version": SURFACE_VERSION,
        "command": "bind",
        "passed": bool(report.get("passed")),
        "checks_total": report.get("checks_total"),
        "checks_passed": report.get("checks_passed"),
        "event_counts": report.get("event_counts", {}),
        "observed_joins": joins,
        "boundary": report.get("boundary"),
    }


def summarize_call(report: dict[str, Any]) -> dict[str, Any]:
    evidence = require_section(report, "evidence")
    java_call = evidence.get("java_call", {})
    native_call = evidence.get("native_call", {})
    batch = evidence.get("batch", {})
    ledger_summary = evidence.get("ledger_summary", {})
    return {
        "surface_version": SURFACE_VERSION,
        "command": "call",
        "passed": bool(report.get("passed")),
        "serial": report.get("serial"),
        "pid": report.get("pid"),
        "checks": report.get("checks", {}),
        "java_call": {
            "call_id": java_call.get("call_id"),
            "state": java_call.get("state"),
            "result": java_call.get("result"),
        },
        "native_call": {
            "call_id": native_call.get("call_id"),
            "state": native_call.get("state"),
            "result": native_call.get("result"),
            "value": native_call.get("value"),
        },
        "batch_count": batch.get("count") if isinstance(batch, dict) else None,
        "ledger_summary": ledger_summary,
        "offset_spec": evidence.get("capability_gate", {}).get("offset_spec"),
        "boundary": report.get("scope"),
    }


def summarize_scope(report: dict[str, Any]) -> dict[str, Any]:
    evidence = require_section(report, "evidence")
    primary = require_section(evidence, "getpid_scope")
    return {
        "surface_version": SURFACE_VERSION,
        "command": "scope",
        "passed": bool(report.get("passed")),
        "serial": report.get("serial"),
        "pid": report.get("pid"),
        "offset_spec": report.get("offset_spec"),
        "checks": report.get("checks", {}),
        "scope": {
            "scope_id": primary.get("scope_id"),
            "call_id": primary.get("call_id"),
            "call_value": primary.get("call_value"),
            "sources": primary.get("sources"),
            "completeness": primary.get("completeness"),
        },
        "ledger_summary": evidence.get("ledger_summary", {}),
        "boundary": report.get("scope"),
    }


def summarize_campaign(report: dict[str, Any]) -> dict[str, Any]:
    evidence = require_section(report, "evidence")
    campaign = require_section(evidence, "campaign")
    return {
        "surface_version": SURFACE_VERSION,
        "command": "campaign",
        "passed": bool(report.get("passed")),
        "serial": report.get("serial"),
        "pid": report.get("pid"),
        "offset_spec": report.get("offset_spec"),
        "plan_hash": report.get("plan_hash"),
        "campaign": campaign,
        "checks": report.get("checks", {}),
        "boundary": report.get("scope"),
    }


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def sha256_bytes(blob: bytes) -> str:
    return hashlib.sha256(blob).hexdigest().upper()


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
        # The generation chain rewrites line endings (CRLF on Windows, LF in the npm
        # tarball) and overlays the ARM32 tolerance patch from generate-runtime.py, so
        # the generated copy is pinned by its own EOL-normalized hash instead of being
        # compared byte-for-byte with the npm source.
        actual_generated_hash = sha256_bytes(generated_android.read_bytes().replace(b"\r\n", b"\n"))
        expected_generated_hash = str(lock.get("generated_hashes", {}).get("android_js_normalized", "")).upper()
        add_check(
            checks,
            "generated_android_js_hash",
            bool(expected_generated_hash) and actual_generated_hash == expected_generated_hash,
            {
                "expected": expected_generated_hash,
                "actual": actual_generated_hash,
                "comparison": "eol_normalized",
                "source_sha256": expected_source_hash,
            },
        )
    except Exception as exc:
        add_check(checks, "generated_android_js_hash", False, f"{type(exc).__name__}: {exc}")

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
    parser = argparse.ArgumentParser(description="NewBlackbox stable engine surface")
    subparsers = parser.add_subparsers(dest="command", required=True)

    doctor_parser = subparsers.add_parser("doctor", help="Validate dependency/build-derivative contract")
    doctor_parser.add_argument("--workspace", default=str(workspace_root()))
    doctor_parser.add_argument("--deps-lock", default=None)
    doctor_parser.add_argument("--output", default=None, help="Optional path to write the JSON report")

    subparsers.add_parser("capabilities", help="List local analysis capabilities and boundaries")

    bind_parser = subparsers.add_parser("bind", help="Summarize P2-core-b binding evidence")
    bind_parser.add_argument("--report", default="p2-core-b-ledger.json")

    call_parser = subparsers.add_parser("call", help="Summarize E1 typed-call acceptance")
    call_parser.add_argument("--report", default="e1-kernel-acceptance.json")

    scope_parser = subparsers.add_parser("scope", help="Summarize E5 generalized scope acceptance")
    scope_parser.add_argument("--report", default="e5-generalized-scope-acceptance.json")

    campaign_parser = subparsers.add_parser("campaign", help="Summarize E7 campaign acceptance")
    campaign_parser.add_argument("--report", default="e7-analysis-campaign-acceptance.json")

    query_parser = subparsers.add_parser("query", help="Query the E12 local workbench index")
    query_parser.add_argument("--stage")
    query_parser.add_argument("--kind")
    query_parser.add_argument("--passed")
    query_parser.add_argument("--event-type")
    query_parser.add_argument("--name-contains")

    export_parser = subparsers.add_parser("export", help="Export report metadata only")
    export_parser.add_argument("--report", required=True)

    run_parser = subparsers.add_parser(
        "run",
        help="Run one AnalysisSpec against a live target (only device-touching command)",
    )
    run_parser.add_argument("--spec", required=True, help="Path to an E6 AnalysisSpec JSON file")
    run_parser.add_argument("--serial", required=True)
    run_parser.add_argument(
        "--pid",
        type=int,
        default=None,
        help="Attach to this pid instead of starting the fixture (starting it force-stops the host)",
    )
    run_parser.add_argument("--namespace", default="nb-run")

    for name in ("bind", "call", "scope", "campaign", "capabilities", "query", "export", "run"):
        subparsers.choices[name].add_argument("--output", default=None, help="Optional JSON output path")
    query_parser.add_argument("--artifacts", default=str(artifacts_dir()))
    export_parser.add_argument("--artifacts", default=str(artifacts_dir()))
    export_parser.add_argument("--workspace-root", default=str(workspace_root()))

    args = parser.parse_args(argv)

    def emit(payload: dict[str, Any], output: str | None, code: int = 0) -> int:
        rendered = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        print(rendered, end="")
        if output:
            path = Path(output).resolve()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(rendered, encoding="utf-8")
        return code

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
        return emit(report, args.output, 0 if report.get("passed") else 2)

    if args.command == "capabilities":
        return emit(surface_capabilities(), args.output)

    try:
        if args.command == "bind":
            payload = summarize_bind(read_report(args.report))
        elif args.command == "call":
            payload = summarize_call(read_report(args.report))
        elif args.command == "scope":
            payload = summarize_scope(read_report(args.report))
        elif args.command == "campaign":
            payload = summarize_campaign(read_report(args.report))
        elif args.command == "query":
            from e12_local_workbench import build_index, query as wb_query
            passed = None
            if args.passed is not None:
                low = args.passed.lower()
                if low not in {"1", "true", "yes", "0", "false", "no"}:
                    raise ValueError("invalid --passed value")
                passed = low in {"1", "true", "yes"}
            payload = wb_query(
                build_index(args.artifacts),
                stage=args.stage,
                kind=args.kind,
                passed=passed,
                event_type=args.event_type,
                name_contains=args.name_contains,
            )
        elif args.command == "export":
            from e12_local_workbench import export_report
            payload = export_report(
                args.report,
                artifacts_dir=args.artifacts,
                workspace_root=args.workspace_root,
            )
        elif args.command == "run":
            # Device transport lives in nb_run.py on purpose: this file stays
            # free of TargetSession/start_fixture so the read-only guarantee is
            # mechanical rather than a promise, and the acceptance check can
            # assert the split instead of trusting a comment.
            from nb_run import run_spec
            payload = run_spec(args.spec, args.serial, args.pid, args.namespace)
        else:
            parser.print_help()
            return 1
    except Exception as exc:
        return emit({
            "surface_version": SURFACE_VERSION,
            "command": args.command,
            "passed": False,
            "error": f"{type(exc).__name__}: {exc}",
            "kind": "SURFACE_FAILED",
        }, args.output, 2)

    return emit(payload, args.output)


if __name__ == "__main__":
    raise SystemExit(main())
