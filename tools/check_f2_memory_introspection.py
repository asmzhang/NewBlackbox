"""Accept F2 read-only memory introspection on device 3e6f1443.

Active reads run only against the project's own engine fixture (and libc as
the second known module, matching E4/E5 practice); the user APK target gets no
new reads here — it stays covered by the existing transparent-compatibility
regression stages. Every read is bounded, read-only, and reduced to
sha256+length in the report: this JSON never carries read bytes.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import traceback

TOOLS = Path(__file__).resolve().parent
REPO = TOOLS.parent
sys.path.insert(0, str(TOOLS))

from checklib import write_report  # noqa: E402
from e11_batch_analysis import probe_memory_dump_capability  # noqa: E402
from evidence_ledger import EvidenceLedger, OFFSET_SPEC  # noqa: E402
from f2_memory_introspection import (  # noqa: E402
    FORBIDDEN_WRITE_TOKENS,
    MAX_READ_BYTES,
    MEMORY_VERSION,
    F2MemoryAccessError,
    F2MemoryIntrospection,
    F2SpecError,
    read_script_source,
)
from engine_session import TargetSession  # noqa: E402
from fixture_control import PACKAGE, start_fixture  # noqa: E402

ELF_MAGIC = b"\x7fELF"
EM_AARCH64 = 183  # ELF e_machine for arm64; u16 LE at ELF64 header offset 0x12
E_MACHINE_OFFSET = 0x12


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify(serial: str, pid: int | None = None) -> dict:
    checks: dict[str, bool] = {}

    def check(name: str, condition) -> None:
        checks[name] = bool(condition)

    owns_fixture = pid is None
    if owns_fixture:
        pid = start_fixture(serial)[0]

    with TargetSession(serial, pid, timeout=15) as session:
        check("fixture_package", session.runtime.get("package") == PACKAGE)
        check("runtime_capability", session.runtime_revision >= 3)
        fixtures = session.modules("libengine_fixture.so", limit=64).get("instances", [])
        check("fixture_instance_available", bool(fixtures))

        # -- local, zero-device checks ------------------------------------
        source = read_script_source()
        check("memory_version_pinned", MEMORY_VERSION == "f2-memory-1.0")
        check("js_source_zero_write",
              not any(token in source for token in FORBIDDEN_WRITE_TOKENS))
        check("js_source_read_only_apis",
              "Memory.readByteArray" in source and "Process.enumerateModules" in source)

        kernel = F2MemoryIntrospection(session, EvidenceLedger("f2-acceptance"))
        kernel.start()
        check("introspection_started", kernel.task_id is not None)

        declaration = kernel.capability_declaration()
        check("capability_dump_read_only", declaration["dump_capability"] == "dump_read_only")
        check("capability_memory_writes_false", declaration["memory_writes"] is False)
        check("capability_no_bytes_exported", declaration["no_bytes_exported"] is True)
        check("capability_max_read_bytes", declaration["max_read_bytes"] == MAX_READ_BYTES)
        probe = probe_memory_dump_capability(kernel)
        check("e11_probe_migration", probe["classification"] == "dump_read_only")
        check("e11_probe_no_bytes_attempted", probe["no_bytes_attempted"] is True)

        # nb.py capabilities must declare the migrated dump capability.
        surface = subprocess.run(
            [sys.executable, str(TOOLS / "nb.py"), "capabilities"],
            capture_output=True, text=True, check=False)
        try:
            caps = json.loads(surface.stdout)
        except ValueError:
            caps = {}
        check("nb_capabilities_dump_read_only", caps.get("dump_capability") == "dump_read_only")
        check("nb_capabilities_memory_writes_false", caps.get("memory_writes") is False)
        check("nb_capabilities_read_memory_primitive",
              "read_memory" in (caps.get("memory_read_primitives") or []))
        check("nb_capabilities_no_dump_bytes_export", caps.get("no_memory_dump_bytes") is True)

        # -- module introspection (known regions) --------------------------
        snapshot = kernel.list_modules()
        names = [item.get("name") for item in snapshot["modules"]]
        check("modules_count_positive", snapshot["count"] > 0)
        check("modules_include_fixture", "libengine_fixture.so" in names)
        check("modules_include_libc", "libc.so" in names)
        bases = {item.get("name"): item for item in snapshot["modules"]}
        fixture_base = int(bases["libengine_fixture.so"]["base"], 16)
        check("module_base_parseable", fixture_base > 0)
        check("module_entry_fields",
              all(item.get("base") and item.get("size") and item.get("name")
                  for item in snapshot["modules"]))

        ranges = kernel.module_ranges("libc.so")
        check("libc_ranges_present", ranges["count"] >= 1)
        check("libc_range_base_matches",
              any(int(item["base"], 16) == int(bases["libc.so"]["base"], 16)
                  for item in ranges["ranges"]))

        # -- bounded reads of known regions/symbols ------------------------
        magic = kernel.read_memory(fixture_base, 4)
        check("fixture_elf_magic_observed", magic["bytes"] == ELF_MAGIC)
        check("read_sha256_matches_content",
              magic["sha256"] == hashlib.sha256(ELF_MAGIC).hexdigest())
        check("read_length_reported", magic["length"] == 4)

        machine = kernel.read_memory(fixture_base + E_MACHINE_OFFSET, 2)
        check("fixture_e_machine_arm64",
              int.from_bytes(machine["bytes"], "little") == EM_AARCH64)

        full_page = kernel.read_memory(fixture_base, MAX_READ_BYTES)
        check("max_page_read_succeeded", full_page["length"] == MAX_READ_BYTES)

        symbol_read = kernel.read_symbol("libengine_fixture.so", "fixture_add", 16)
        check("fixture_symbol_read", symbol_read["length"] == 16 and bool(symbol_read["bytes"]))
        check("fixture_symbol_address_reported", bool(symbol_read["symbol_address"]))
        reread = kernel.read_symbol("libengine_fixture.so", "fixture_add", 16)
        check("symbol_reread_deterministic", reread["sha256"] == symbol_read["sha256"])

        libc_read = kernel.read_symbol("libc.so", "getpid", 8)
        check("libc_symbol_read", libc_read["length"] == 8)

        # -- failure semantics: structured errors, no crash ----------------
        try:
            kernel.read_memory(0x1000, 4)
            check("invalid_address_rejected", False)
        except F2MemoryAccessError:
            check("invalid_address_rejected", True)
        check("session_alive_after_invalid_read",
              bool(kernel.list_modules()["count"] > 0))
        try:
            kernel.read_symbol("libengine_fixture.so", "f2_symbol_that_does_not_exist", 4)
            check("unknown_symbol_rejected", False)
        except F2MemoryAccessError as error:
            check("unknown_symbol_rejected", "SYMBOL_NOT_FOUND" in str(error))

        try:
            kernel.read_memory(fixture_base, 0)
            check("zero_length_rejected", False)
        except F2SpecError:
            check("zero_length_rejected", True)
        try:
            kernel.read_memory(fixture_base, MAX_READ_BYTES + 1)
            check("oversize_length_rejected", False)
        except F2SpecError:
            check("oversize_length_rejected", True)
        try:
            kernel.read_memory("not-an-address", 4)
            check("bad_address_rejected", False)
        except F2SpecError:
            check("bad_address_rejected", True)

        kernel.completed({"modules": snapshot["count"], "status": "completed"})

        # -- evidence boundary ---------------------------------------------
        records = kernel.ledger.records
        event_types = [record["event_type"] for record in records]
        check("ledger_started_written", "f2_introspection_started" in event_types)
        check("ledger_capability_written", "f2_dump_capability" in event_types)
        check("ledger_snapshot_written", "f2_module_snapshot" in event_types)
        check("ledger_ranges_written", "f2_module_ranges" in event_types)
        check("ledger_reads_written",
              event_types.count("f2_memory_read") >= 3 and "f2_symbol_read" in event_types)
        check("ledger_errors_observed", "f2_memory_error" in event_types)
        check("ledger_completed_written", "f2_introspection_completed" in event_types)
        check("ledger_all_observed",
              all(record["evidence_level"] == "observed" for record in records))
        serialized_ledger = json.dumps(kernel.ledger.to_dict(), ensure_ascii=False)
        check("ledger_carries_no_bytes",
              "bytes_hex" not in serialized_ledger and '"bytes"' not in serialized_ledger)

    result = {
        "passed": all(checks.values()),
        "checks": checks,
        "checks_total": len(checks),
        "checks_passed": sum(1 for value in checks.values() if value),
        "serial": serial,
        "pid": pid,
        "memory_version": MEMORY_VERSION,
        "offset_spec": OFFSET_SPEC,
        "evidence": {
            "dump_capability": "dump_read_only",
            "active_read_targets": ["engine-fixture (libengine_fixture.so)", "libc.so"],
            "user_apk_target": "no new reads; existing transparent-compatibility regression only",
            "local_hashes": {
                rel: sha256_file(REPO / rel)
                for rel in ("tools/f2_memory_introspection.py",
                            "tools/check_f2_memory_introspection.py",
                            "tools/scripts/memory-introspection.js",
                            "tools/e11_batch_analysis.py")
                if (REPO / rel).exists()
            },
        },
        "ledger": kernel.ledger.to_dict(),
        "scope": ("F2 read-only memory introspection: bounded module/symbol-anchored reads, "
                  "zero writes, sha256+length metadata only; bytes never leave the local machine."),
    }
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serial", required=True)
    parser.add_argument("--pid", type=int)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    try:
        result = verify(args.serial, args.pid)
    except Exception as error:  # noqa: BLE001 - acceptance must always emit a report
        result = {
            "passed": False,
            "error": f"{type(error).__name__}: {error}",
            "traceback": traceback.format_exc(),
            "checks_total": 0,
            "checks_passed": 0,
        }
    text = json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True)
    # Boundary guard: the report itself must never carry read bytes.
    assert '"bytes_hex"' not in text and '"bytes"' not in text, "report would carry read bytes"
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(text + "\n", encoding="utf-8")
    return write_report(result, None)


if __name__ == "__main__":
    raise SystemExit(main())