"""Accept E4 generalization: fixture + libc as two distinct observed native targets."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import traceback

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))

from e1_call_kernel import join_strength, primitive  # noqa: E402
from e4_target_adapter import E4TargetAdapter  # noqa: E402
from engine_session import TargetSession  # noqa: E402
from evidence_ledger import EvidenceLedger, OFFSET_SPEC  # noqa: E402
from fixture_control import PACKAGE, start_fixture  # noqa: E402


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify(serial: str, pid: int) -> dict:
    checks, evidence = {}, {}
    ledger = EvidenceLedger("e4-acceptance")

    def check(name, condition):
        checks[name] = bool(condition)
        if not condition:
            raise AssertionError(name)

    with TargetSession(serial, pid, timeout=15) as session:
        check("fixture_package", session.runtime.get("package") == PACKAGE)
        check("runtime_capability", session.runtime_revision >= 3)
        adapter = E4TargetAdapter(session, ledger)
        gate = adapter.capability_gate()
        evidence["capability_gate"] = gate
        check("capability_gate_supported", gate["supported"] is True)

        # Target 1: our fixture SO. Use Java binding as observed address evidence.
        fixture_binding = adapter.java_binding_evidence(
            class_name="dev.nativeengine.fixture.Fixture",
            method="nativeAdd",
            argument_types=["int", "int"],
            return_type="int",
        )
        evidence["fixture_binding"] = {
            "state": fixture_binding["binding"].get("native_address_state"),
            "source": fixture_binding["binding"].get("source"),
            "so_instance": fixture_binding["binding"].get("so_instance"),
        }
        check("fixture_binding_resolved", fixture_binding["binding"].get("native_address_state") == "resolved")
        check("fixture_binding_has_path_offset",
              bool(fixture_binding["binding"].get("so_instance", {}).get("path")) and
              fixture_binding["binding"].get("so_instance", {}).get("offset") is not None)

        # Target 2: Android libc.so, a different module path and a standard library.
        libc = adapter.discover("libc.so", path_fragment="/apex/com.android.runtime/lib64/bionic/libc.so")
        evidence["libc_instance"] = libc[0]
        libc_evidence = adapter.native_evidence(
            module_name="libc.so",
            instance_id=libc[0]["instance_id"],
            symbol="getpid",
            return_type="i32",
            arguments=[],
            expected_value=pid,
            path_fragment="/apex/com.android.runtime/lib64/bionic/libc.so",
            timeout_ms=10000,
        )
        evidence["libc_native_evidence"] = {
            "subject": libc_evidence["subject"],
            "resolved": libc_evidence["resolved"],
            "call_value": libc_evidence["call_result"]["value"],
            "call_state": libc_evidence["call_result"]["state"],
        }
        check("libc_distinct_module_path",
              libc_evidence["subject"]["so_path"] != evidence["fixture_binding"]["so_instance"]["path"])
        check("libc_symbol_resolved_observed",
              int(str(libc_evidence["resolved"]["address"]), 16) >= int(libc[0]["base"], 16))
        check("libc_getpid_observed", libc_evidence["call_result"]["value"] == pid)
        check("libc_call_succeeded", libc_evidence["call_result"]["state"] == "succeeded")

        # abs is another libc export; verify typed call and deterministic native ABI.
        abs_evidence = adapter.native_evidence(
            module_name="libc.so",
            instance_id=libc[0]["instance_id"],
            symbol="abs",
            return_type="i32",
            arguments=[{"type": "i32", "value": -17}],
            expected_value=17,
            path_fragment="/apex/com.android.runtime/lib64/bionic/libc.so",
            timeout_ms=10000,
        )
        evidence["libc_abs"] = {"resolved": abs_evidence["resolved"],
                                "value": abs_evidence["call_result"]["value"]}
        check("libc_abs_typed_call", abs_evidence["call_result"]["value"] == 17)

        # Negative symbol must be explicit, never silently accepted. Use a name
        # that cannot exist in any libc: bionic does export strlen on API 29
        # (as an elf-defined-function), so pinning a real function name would
        # make this negative case pass or fail by device instead of by contract.
        try:
            adapter.native_evidence(
                module_name="libc.so",
                instance_id=libc[0]["instance_id"],
                symbol="strlen_not_a_real_libc_export",
                return_type="i32",
                arguments=[],
                path_fragment="/apex/com.android.runtime/lib64/bionic/libc.so",
            )
        except Exception as error:
            evidence["unknown_symbol_rejection"] = f"{type(error).__name__}: {error}"
            check("unresolved_symbol_rejected", "SYMBOL_NOT_FOUND" in str(error))
        else:
            check("unresolved_symbol_rejected", False)

        records = ledger.records
        counts = {
            name: sum(1 for r in records if r["event_type"] == name)
            for name in ("e4_capability_gate", "target_module_evidence", "target_module_call",
                         "target_java_binding", "active_call_submitted", "active_call_result",
                         "call_invalidation")
        }
        evidence["ledger_summary"] = {"total": len(records), "counts": counts}
        check("module_evidence_written_observed",
              any(r["event_type"] == "target_module_evidence" and r["evidence_level"] == "observed"
                  for r in records))
        check("java_binding_written_observed",
              any(r["event_type"] == "target_java_binding" and r["evidence_level"] == "observed"
                  for r in records))
        check("call_results_written_observed", counts["active_call_result"] >= 2)
        check("tombstones_written", counts["call_invalidation"] >= 2)
        check("no_fabricated_register_natives",
              not any(r["event_type"] == "register_natives" for r in records))

        # E0 join strength must never be upgraded when loader identity is unknown.
        join_records = [r for r in records if r["event_type"] in ("register_natives", "target_java_binding")]
        target_binding = [r for r in records if r["event_type"] == "target_java_binding"][0]
        if len(join_records) >= 2:
            join_evidence = join_strength(join_records[0], target_binding)
        else:
            # No register_natives record exists in the E4 ledger by design. Construct a
            # registration-side subject from the observed binding metadata and verify
            # that unknown loader identity keeps the join partial, never full.
            join_evidence = join_strength(
                {
                    "subject": {
                        "class_name": target_binding["subject"].get("class_name"),
                        "method": target_binding["subject"].get("method"),
                        "jni_signature": target_binding["subject"].get("jni_descriptor"),
                        "so_path": target_binding["subject"].get("so_path"),
                        "so_offset": target_binding["subject"].get("so_offset"),
                        "loader_id": "unknown",
                    }
                },
                target_binding,
            )
        evidence["join_strength"] = join_evidence
        check("join_strength_not_full_without_loader", join_evidence in ("partial", "unknown"))
        check("all_ledger_events_are_observed",
              all(r["evidence_level"] == "observed" for r in records))

        repo = Path(__file__).resolve().parents[1]
        hashes = {}
        for rel in ("tools/e4_target_adapter.py", "tools/check_e4_generalization.py",
                    "tools/e1_call_kernel.py", "tools/evidence_ledger.py",
                    "native-instrumentation/src/bridge.c"):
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
        "offset_spec": OFFSET_SPEC,
        "evidence": evidence,
        "ledger": ledger.to_dict(),
        "scope": "E4 validates two distinct native module paths using observed binding/resolve/call evidence; no causal claim beyond the recorded events.",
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
    print(json.dumps({k: v for k, v in result.items() if k not in ("evidence", "ledger")},
                     ensure_ascii=True, indent=2))
    if not result["passed"]:
        raise SystemExit(1)
