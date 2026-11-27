"""Minimal PC client for the opt-in Native Engine debug socket."""
from __future__ import annotations

import argparse
import json
import socket
import subprocess
from pathlib import Path


class RpcError(RuntimeError):
    def __init__(self, error: dict):
        super().__init__(error.get("message", "RPC failed"))
        self.code = error.get("code")
        self.kind = error.get("data", {}).get("kind", "UNKNOWN")
        self.error = error


class TargetUnavailable(RuntimeError):
    def __init__(self, kind: str, pid: int):
        self.kind = kind
        self.pid = pid
        super().__init__(f"{kind}: PID {pid} is frozen by the system; bring the target to the foreground before connecting")


class EngineClient:
    def __init__(self, serial: str, pid: int, timeout: float = 10):
        if pid <= 0:
            raise ValueError("pid must be positive")
        self.serial = serial
        self.pid = pid
        self.port = None
        self.socket = None
        self.stream = None
        self.sequence = 0
        self.session_id = None
        try:
            if self._is_frozen():
                raise TargetUnavailable("TARGET_FROZEN", pid)
            result = self._adb("forward", "tcp:0", "localabstract:nativeengine." + str(pid))
            self.port = int(result.strip())
            self.socket = socket.create_connection(("127.0.0.1", self.port), timeout)
            self.stream = self.socket.makefile("rwb")
            self.info = self.call("engine.describe")
            self.session_id = self.info["session_id"]
        except BaseException:
            self.close()
            raise

    def _is_frozen(self) -> bool:
        try:
            result = subprocess.run(
                ["adb", "-s", self.serial, "exec-out", "run-as", "top.niunaijun.blackbox",
                 "cat", f"/proc/{self.pid}/task/{self.pid}/wchan"],
                capture_output=True, timeout=2)
            return result.stdout.strip() == b"do_freezer_trap"
        except (OSError, subprocess.TimeoutExpired):
            return False

    def _adb(self, *args: str) -> str:
        result = subprocess.run(["adb", "-s", self.serial, *args], capture_output=True, check=True)
        return result.stdout.decode("utf-8", "replace")

    def call(self, method: str, params: dict | None = None):
        payload = dict(params or {})
        if self.session_id:
            payload.setdefault("session_id", self.session_id)
        self.sequence += 1
        request = {"jsonrpc": "2.0", "id": self.sequence, "method": method, "params": payload}
        self.stream.write(json.dumps(request, ensure_ascii=False, allow_nan=False).encode("utf-8") + b"\n")
        self.stream.flush()
        line = self.stream.readline(1024 * 1024 + 1)
        if not line:
            raise ConnectionError("Target disconnected")
        if len(line) > 1024 * 1024 or not line.endswith(b"\n"):
            raise ConnectionError("Invalid or excessive response")
        response = json.loads(line)
        if response.get("jsonrpc") != "2.0" or response.get("id") != self.sequence:
            raise ConnectionError("Response envelope mismatch")
        if "error" in response:
            raise RpcError(response["error"])
        return response["result"]

    def close(self):
        if self.stream is not None:
            self.stream.close()
            self.stream = None
        if self.socket is not None:
            self.socket.close()
            self.socket = None
        if self.port is not None:
            try:
                self._adb("forward", "--remove", "tcp:" + str(self.port))
            finally:
                self.port = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def verify(serial: str, pid: int, target_class: str) -> dict:
    with EngineClient(serial, pid) as client:
        info = client.info
        if info["pid"] != pid or info.get("status") != "attached":
            raise AssertionError("Target attachment mismatch")
        resolved = client.call("runtime.resolve_class", {"class": target_class})
        module = client.call("module.load", {"path": info["probe_library"]})["module"]
        def native(symbol, result, arguments):
            return client.call("call.native", {
                "module": module, "symbol": symbol, "return": result, "arguments": arguments
            })["value"]
        native_pid = native("engine_probe_pid", "i32", [])
        total = native("engine_probe_add", "i32", [{"type": "i32", "value": 40}, {"type": "i32", "value": 2}])
        mixed = native("engine_probe_mix", "f64", [
            {"type": "i32", "value": 2}, {"type": "f64", "value": 2.5},
            {"type": "f32", "value": 3.0}, {"type": "i64", "value": 7}
        ])
        if native_pid != pid or total != 42 or mixed != 16.5:
            raise AssertionError("Native call result mismatch")
        stale_session = False
        try:
            client.call("session.reset", {"session_id": "not-this-connection"})
        except RpcError as error:
            stale_session = error.kind == "STALE_SESSION"
        unsupported = False
        try:
            client.call("execution.pause")
        except RpcError as error:
            unsupported = error.kind == "UNSUPPORTED"
        missing_symbol = False
        try:
            native("nativeengine_symbol_that_does_not_exist", "i32", [])
        except RpcError as error:
            missing_symbol = error.kind == "SYMBOL_NOT_FOUND"
        reset = client.call("session.reset")
        stale_handle = False
        try:
            native("engine_probe_pid", "i32", [])
        except RpcError as error:
            stale_handle = error.kind == "STALE_HANDLE"
        passed = all((stale_session, unsupported, missing_symbol, stale_handle, reset["remaining_modules"] == 0))
        if not passed:
            raise AssertionError("Failure semantics mismatch")
        return {
            "passed": True, "device": serial, "pid": pid, "package": info["package"],
            "resolved_class": resolved, "native_pid": native_pid, "sum": total, "mixed": mixed,
            "stale_session_rejected": stale_session, "unsupported_rejected": unsupported,
            "missing_symbol_rejected": missing_symbol, "stale_handle_rejected": stale_handle,
            "remaining_modules": reset["remaining_modules"], "capabilities": info["capabilities"],
            "scope": "This verifier exercises native calls on the RPC worker; Hook/Trace acceptance uses check_instrumentation.py."
        }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--serial", required=True)
    parser.add_argument("--pid", required=True, type=int)
    parser.add_argument("--verify", action="store_true")
    parser.add_argument("--class-name", default="com.x.AgentActivity")
    parser.add_argument("--method", default="engine.describe")
    parser.add_argument("--params", default="{}")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.verify:
        result = verify(args.serial, args.pid, args.class_name)
    else:
        with EngineClient(args.serial, args.pid) as client:
            result = client.call(args.method, json.loads(args.params))
    output = json.dumps(result, ensure_ascii=False, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(output, encoding="utf-8")
    print(json.dumps(result, ensure_ascii=True, indent=2))


if __name__ == "__main__":
    main()

