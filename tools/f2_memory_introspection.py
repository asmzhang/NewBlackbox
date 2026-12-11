"""F2 read-only memory introspection (docs/F2_MEMORY_INTROSPECTION.md).

Exposes `readMemory`-style read-only introspection of known regions and
symbols (module list, module ranges, module/symbol-anchored reads) through the
existing managed script channel. This is an orchestration/semantics layer over
the existing TargetSession + GumJS runtime: it adds no hooks, no trace sinks,
no native code, and no new transport, and it never writes to the target.

Capability migration: E11's dump capability probe classified sessions without a
memory primitive as `dump_unsupported`. This kernel exposes the read-only
`read_memory` primitive, so the same probe now classifies it as
`dump_read_only`. Every read is bounded (<= MAX_READ_BYTES), read-only, and
reduced to sha256 + length before anything is recorded: the E0 ledger, the
acceptance report, and every export carry metadata only — read bytes stay in
this process and never reach a report body.

Evidence semantics are unchanged: every control/result record is written
`observed` to the append-only E0 ledger; a read failure is an observed error
event, not an upgrade; nothing inferred is recorded as observed.
"""
from __future__ import annotations

import hashlib
import time
import uuid
from pathlib import Path
from typing import Any

from e11_batch_analysis import probe_memory_dump_capability
from evidence_ledger import EvidenceLedger, OFFSET_SPEC

MEMORY_VERSION = "f2-memory-1.0"
SCRIPT_VERSION = "f2-memory-script-1.0"
MAX_READ_BYTES = 4096
MAX_MODULES = 512
MODULE_PAGE = 128
MAX_ADDRESS = 2 ** 48
RESPONSE_EVENT = "f2-memory-response"
COMMAND_TYPE = "f2-memory-command"

READ_MEMORY_PRIMITIVES = ("list_modules", "module_ranges", "read_memory", "read_symbol")

# Zero-write enforcement: the assembled script source must contain none of
# these tokens. check_f2_memory_introspection.py asserts the same list against
# the file on disk, and start() re-checks the exact source it is about to load,
# so the declaration is mechanical rather than a comment.
FORBIDDEN_WRITE_TOKENS = (
    "writeByteArray", "writeU8", "writeU16", "writeU32", "writeU64",
    "writeFloat", "writeDouble", "writePointer",
    "Memory.protect", ".protect(", "Memory.alloc", "Memory.allocClassic",
    "Interceptor", "Stalker", "Java.perform", "Java.use",
    "malloc", "mmap", "dlopen",
)


class F2MemoryError(RuntimeError):
    kind = "F2_ERROR"


class F2SpecError(F2MemoryError):
    kind = "SPEC_ERROR"


class F2MemoryAccessError(F2MemoryError):
    kind = "MEMORY_ACCESS_ERROR"


def read_script_source() -> str:
    return (Path(__file__).resolve().parent / "scripts" / "memory-introspection.js").read_text(
        encoding="utf-8")


def assert_zero_write(source: str) -> None:
    """Raise F2MemoryError when the script source carries any mutation token."""
    found = [token for token in FORBIDDEN_WRITE_TOKENS if token in source]
    if found:
        raise F2MemoryError("introspection script is not read-only: " + ", ".join(found))


def normalize_address(value: Any) -> int:
    if type(value) is int:
        number = value
    elif isinstance(value, str):
        text = value.strip()
        if not text or any(char not in "0123456789abcdefABCDEFxX" for char in text):
            raise F2SpecError(f"address must be an integer or hex string, got: {value!r}")
        try:
            number = int(text, 16) if text.lower().startswith("0x") else int(text, 16)
        except ValueError as error:
            raise F2SpecError(f"invalid address: {value!r}") from error
    else:
        raise F2SpecError(f"address must be an integer or hex string, got: {type(value).__name__}")
    if not 0 <= number < MAX_ADDRESS:
        raise F2SpecError(f"address out of bounds (0..{MAX_ADDRESS}): {value!r}")
    return number


def normalize_length(value: Any) -> int:
    if type(value) is not int or not 1 <= value <= MAX_READ_BYTES:
        raise F2SpecError(f"length must be an integer in 1..{MAX_READ_BYTES}, got: {value!r}")
    return value


class F2MemoryIntrospection:
    """Read-only memory introspection over one TargetSession.

    The introspection script is loaded as a managed script task through the
    existing script.load/script.post/events.poll channel; no new transport is
    introduced. Commands are request/response pairs keyed by request_id.
    """

    def __init__(self, session: Any, ledger: EvidenceLedger | None = None,
                 timeout: float = 30.0):
        self.session = session
        self.ledger = ledger or EvidenceLedger("f2-memory")
        self.timeout = timeout
        self.task_id: str | None = None

    # -- lifecycle ---------------------------------------------------------
    def start(self) -> dict[str, Any]:
        source = read_script_source()
        assert_zero_write(source)
        task = self.session.start_task({"kind": "script", "source": source})
        self.task_id = task["task_id"]
        self._append("f2_introspection_started", self._subject(), {
            "task_id": self.task_id,
            "memory_version": MEMORY_VERSION,
            "script_version": SCRIPT_VERSION,
            "max_read_bytes": MAX_READ_BYTES,
        })
        return {"task_id": self.task_id, "memory_version": MEMORY_VERSION}

    def close(self) -> None:
        if self.task_id is not None and self.session.connected:
            try:
                self.session.stop_task(self.task_id)
            except Exception:
                pass  # close is best-effort; the session itself owns teardown
        self.task_id = None

    def _require_started(self) -> str:
        if self.task_id is None:
            raise F2MemoryError("introspection not started: call start() first")
        return self.task_id

    # -- evidence ----------------------------------------------------------
    def _subject(self, **extra: Any) -> dict[str, Any]:
        subject = {
            "process_epoch": f"pid:{self.session.pid}",
            "offset_spec": OFFSET_SPEC,
        }
        subject.update(extra)
        return subject

    def _append(self, event_type: str, subject: dict[str, Any], raw: dict[str, Any]) -> None:
        self.ledger.append(
            phase="attached", source="f2.memory_introspection", event_type=event_type,
            subject=subject, evidence_level="observed",
            observed_at=int(time.time() * 1_000_000), raw=raw,
        )

    # -- channel -----------------------------------------------------------
    def _request(self, command: dict[str, Any], timeout: float | None = None) -> dict[str, Any]:
        task_id = self._require_started()
        request_id = uuid.uuid4().hex
        message = {"type": COMMAND_TYPE, "request_id": request_id, **command}
        self.session.post_task(task_id, message)
        deadline = time.monotonic() + (timeout or self.timeout)
        while time.monotonic() < deadline:
            self.session.poll()
            for event in self.session.events(task_id):
                payload = event.get("message", {}).get("payload", {})
                if (payload.get("event") == RESPONSE_EVENT
                        and payload.get("request_id") == request_id):
                    return payload
            time.sleep(0.02)
        raise TimeoutError(f"f2 memory command timed out: {command.get('command')}")

    # -- capability --------------------------------------------------------
    def capability_declaration(self) -> dict[str, Any]:
        """Declare the dump capability through E11's own probe (the migration)."""
        probe = probe_memory_dump_capability(self)
        declaration = {
            "memory_version": MEMORY_VERSION,
            "dump_capability": probe["classification"],
            "probe_methods": probe["methods"],
            "probe_no_bytes_attempted": probe["no_bytes_attempted"],
            "primitives": list(READ_MEMORY_PRIMITIVES),
            "memory_writes": False,
            "no_bytes_exported": True,
            "max_read_bytes": MAX_READ_BYTES,
            "max_modules": MAX_MODULES,
            "offset_spec": OFFSET_SPEC,
            "boundary": ("known regions/symbols only (module-anchored reads); "
                         "no address-space scan, no bulk dump, no writes; "
                         "read bytes never leave the local process"),
        }
        if declaration["dump_capability"] != "dump_read_only":
            raise F2MemoryError(
                "expected dump_read_only capability, got: " + declaration["dump_capability"])
        self._append("f2_dump_capability", self._subject(), declaration)
        return declaration

    def completed(self, summary: dict[str, Any]) -> None:
        self._append("f2_introspection_completed", self._subject(), summary)

    # -- primitives --------------------------------------------------------
    def list_modules(self) -> dict[str, Any]:
        """Enumerate loaded modules, walking bounded pages.

        One script response event must stay under the bridge's 32 KiB message
        cap, so the device side returns pages of MODULE_PAGE entries and this
        method walks pages until the list is complete or MAX_MODULES is reached.
        """
        modules: list[dict[str, Any]] = []
        total: int | None = None
        offset = 0
        while True:
            payload = self._request({"command": "modules", "offset": offset,
                                     "limit": MODULE_PAGE})
            if not payload.get("ok"):
                self._append("f2_memory_error", self._subject(), {
                    "command": "modules", "error": payload.get("error")})
                raise F2MemoryAccessError(str(payload.get("error")))
            total = int(payload.get("count") or 0)
            batch = payload.get("modules", [])
            modules.extend(batch)
            offset += len(batch)
            if not payload.get("truncated") or not batch or len(modules) >= MAX_MODULES:
                break
        self._append("f2_module_snapshot", self._subject(), {
            "total": total, "returned": len(modules),
            "truncated": bool(total and len(modules) < total)})
        return {
            "count": total,
            "returned": len(modules),
            "truncated": bool(total is not None and len(modules) < total),
            "modules": modules,
        }

    def module_ranges(self, module_name: str) -> dict[str, Any]:
        if not isinstance(module_name, str) or not module_name or len(module_name) > 512:
            raise F2SpecError(f"module_name must be a non-empty string <= 512 chars")
        payload = self._request({"command": "module_ranges", "module": module_name})
        if not payload.get("ok"):
            self._append("f2_memory_error", self._subject(module=module_name), {
                "command": "module_ranges", "error": payload.get("error")})
            raise F2MemoryAccessError(str(payload.get("error")))
        ranges = payload.get("ranges", [])
        self._append("f2_module_ranges", self._subject(module=module_name), {
            "count": len(ranges)})
        return {"module": module_name, "count": len(ranges), "ranges": ranges}

    def read_memory(self, address: Any, length: Any) -> dict[str, Any]:
        """Read <= MAX_READ_BYTES bytes at a known address. Read-only, bounded.

        Returns sha256 + length as durable metadata; the byte content is only
        ever present in the returned in-process dict (key `bytes`) and is never
        written to the ledger, a report, or an export.
        """
        normalized = normalize_address(address)
        size = normalize_length(length)
        payload = self._request({"command": "read", "address": hex(normalized), "length": size})
        anchor = {"command": "read", "address": hex(normalized)}
        if not payload.get("ok"):
            self._append("f2_memory_error", self._subject(**anchor), {
                **anchor, "error": payload.get("error"), "length": size})
            raise F2MemoryAccessError(str(payload.get("error")))
        data = bytes.fromhex(payload["bytes_hex"])
        if len(data) != size:
            raise F2MemoryError(f"read returned {len(data)} bytes for length {size}")
        digest = hashlib.sha256(data).hexdigest()
        self._append("f2_memory_read", self._subject(**anchor), {
            **anchor, "length": size, "sha256": digest,
            "classification": "read_only", "bytes_exported": False})
        return {"address": hex(normalized), "length": size, "sha256": digest, "bytes": data}

    def read_symbol(self, module_name: str, symbol: str, length: Any) -> dict[str, Any]:
        """Read <= MAX_READ_BYTES bytes at an exported symbol of a known module."""
        if not isinstance(module_name, str) or not module_name or len(module_name) > 512:
            raise F2SpecError("module_name must be a non-empty string <= 512 chars")
        if not isinstance(symbol, str) or not symbol or len(symbol) > 256:
            raise F2SpecError("symbol must be a non-empty string <= 256 chars")
        size = normalize_length(length)
        payload = self._request({"command": "symbol", "module": module_name,
                                 "symbol": symbol, "length": size})
        anchor = {"command": "symbol", "module": module_name, "symbol": symbol}
        if not payload.get("ok"):
            self._append("f2_memory_error", self._subject(**anchor), {
                **anchor, "error": payload.get("error"), "length": size})
            raise F2MemoryAccessError(str(payload.get("error")))
        data = bytes.fromhex(payload["bytes_hex"])
        if len(data) != size:
            raise F2MemoryError(f"read returned {len(data)} bytes for length {size}")
        digest = hashlib.sha256(data).hexdigest()
        self._append("f2_symbol_read", self._subject(**anchor), {
            **anchor, "length": size, "sha256": digest,
            "symbol_address": payload.get("address"),
            "module_base": payload.get("module_base"),
            "classification": "read_only", "bytes_exported": False})
        return {
            "module": module_name,
            "symbol": symbol,
            "symbol_address": payload.get("address"),
            "module_base": payload.get("module_base"),
            "length": size,
            "sha256": digest,
            "bytes": data,
        }


__all__ = [
    "MEMORY_VERSION", "SCRIPT_VERSION", "MAX_READ_BYTES", "MAX_MODULES", "MODULE_PAGE",
    "READ_MEMORY_PRIMITIVES", "FORBIDDEN_WRITE_TOKENS",
    "F2MemoryError", "F2SpecError", "F2MemoryAccessError",
    "read_script_source", "assert_zero_write", "normalize_address",
    "normalize_length", "F2MemoryIntrospection",
]