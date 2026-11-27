"""Exercise wire-level failure semantics against an explicitly selected debug target."""
import argparse
import json
from pathlib import Path
from engine_client import EngineClient, RpcError

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--serial", required=True)
    parser.add_argument("--pid", required=True, type=int)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    checks = {}
    with EngineClient(args.serial, args.pid) as client:
        def wire(raw):
            client.stream.write(raw + b"\n")
            client.stream.flush()
            return json.loads(client.stream.readline())
        checks["parse_error"] = wire(b"{")["error"]["code"] == -32700
        checks["numeric_version_rejected"] = wire(
            b'{"jsonrpc":2.0,"id":9001,"method":"engine.describe"}'
        )["error"]["code"] == -32600
        # A notification must not leave a reply ahead of the next numbered request.
        client.stream.write(b'{"jsonrpc":"2.0","method":"runtime.describe"}\n')
        client.stream.flush()
        checks["notification_has_no_reply"] = client.call("engine.describe")["pid"] == args.pid
        module = client.call("module.load", {"path": client.info["probe_library"]})["module"]
        try:
            client.call("call.native", {
                "module": module, "symbol": "engine_probe_add", "return": "i32",
                "arguments": [{"type": "i32", "value": 1}] * 65
            })
        except RpcError as error:
            checks["argument_limit"] = error.code == -32602
        try:
            client.call("call.native", {
                "module": module, "symbol": "engine_probe_pid", "return": "i32",
                "thread": "main", "arguments": []
            })
        except RpcError as error:
            checks["unsupported_thread_rejected"] = error.kind == "UNSUPPORTED"
        first_session = client.session_id
        client.call("session.reset")
    with EngineClient(args.serial, args.pid) as client:
        checks["new_session_id"] = client.session_id != first_session
        try:
            client.call("session.reset", {"session_id": first_session})
        except RpcError as error:
            checks["old_connection_rejected"] = error.kind == "STALE_SESSION"
    expected = {"parse_error", "numeric_version_rejected", "notification_has_no_reply",
                "argument_limit", "unsupported_thread_rejected", "new_session_id", "old_connection_rejected"}
    passed = checks.keys() == expected and all(checks.values())
    report = {"passed": passed, "device": args.serial, "pid": args.pid, "checks": checks}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))
    if not passed:
        raise SystemExit(1)

if __name__ == "__main__":
    main()

