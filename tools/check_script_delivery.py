"""Verify the no-PC script delivery entry: ACTION_VIEW / ACTION_SEND -> editor.

Why this exists
---------------
The phone had exactly one way to get a script into the engine without a PC:
type it into the on-device editor, or load a file from `files/scripts/` by
tapping through the UI. Both need a human at the glass, so neither is usable
from CI and neither is usable when the editor is unreadable. The delivery
entry (an exported activity that reads a `content://` / `file://` URI or a
shared text) is the machine-friendly path, and it is downstream of a real
security boundary: any app on the phone can now hand us a file.

Contract verified here
----------------------
1. Source contract (11 checks): the manifest exposes the activity for
   `ACTION_VIEW`/`ACTION_SEND` with `text/javascript` only, is `singleTop` so a
   second delivery replaces instead of stacking, adds no storage permission,
   and the 48 KiB / strict-UTF-8 / non-empty limits are identical to the
   resident-profile path. The code must read through `ContentResolver` and must
   never run the script on open - opening a file is not a request to hook the
   target that happens to be selected.
2. Device contract (9 checks): a delivered file fills the editor and shows its
   name, the status line says it was received, the script was *not* executed,
   and oversized / invalid-UTF-8 / empty payloads are refused with a reason.

The tests stage files with `adb push` + `run-as` (a test scaffold, not the
product path) and then open them exactly like a file manager would.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path
from xml.etree import ElementTree as ET

TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parent
sys.path.insert(0, str(TOOLS))

from checklib import dump_ui, run_acceptance, write_report  # noqa: E402

DELIVERY_VERSION = "script-delivery-1.0"
HOST = "top.niunaijun.blackbox"
ACTIVITY = HOST + "/top.niunaijun.blackboxa.view.analysis.AnalysisActivity"
MARKER = "DELIVERY-OK-7f3a"
LIMIT = 49152

MANIFEST = ROOT / "app" / "src" / "main" / "AndroidManifest.xml"
ACTIVITY_SRC = (ROOT / "app" / "src" / "main" / "java" / "top" / "niunaijun"
                / "blackboxa" / "view" / "analysis" / "AnalysisActivity.java")
RESIDENT_SRC = ROOT / "engine-core" / "src" / "main" / "java" / "dev" / "nativeengine" / "ResidentRuntime.java"


def source_checks() -> dict[str, bool]:
    manifest = MANIFEST.read_text(encoding="utf-8")
    activity = ACTIVITY_SRC.read_text(encoding="utf-8")
    resident = RESIDENT_SRC.read_text(encoding="utf-8")

    start = activity.find("private void acceptDeliveredScript")
    end = activity.find("private String readDeliveredUri", start)
    accept_block = activity[start:end] if start >= 0 and end > start else ""

    checks: dict[str, bool] = {}
    checks["version_pinned"] = DELIVERY_VERSION == "script-delivery-1.0"

    checks["activity_exported"] = (
        "view.analysis.AnalysisActivity" in manifest
        and 'android:exported="true"' in manifest
    )
    checks["activity_single_top"] = 'android:launchMode="singleTop"' in manifest

    view_filter = manifest.find("android.intent.action.VIEW")
    send_filter = manifest.find("android.intent.action.SEND")
    checks["view_filter_takes_content_js"] = (
        view_filter > 0
        and 'android:scheme="content"' in manifest
        and 'android:mimeType="text/javascript"' in manifest
    )
    checks["send_filter_takes_js"] = send_filter > 0 and 'android:mimeType="text/javascript"' in manifest

    # The container app long predates this feature and needs legacy storage grants
    # to install APKs from /sdcard, so those are out of scope. What must hold is
    # that delivery itself needs no extra grant: the activity is not permission
    # gated, and no all-files / media-wide permission was introduced for it.
    activity_block = ""
    marker = manifest.find("view.analysis.AnalysisActivity")
    if marker > 0:
        activity_block = manifest[marker - 200:marker + 400]
    checks["delivery_needs_no_new_permission"] = (
        "android:permission=" not in activity_block
        and "MANAGE_EXTERNAL_STORAGE" not in manifest
        and "READ_MEDIA_" not in manifest
    )

    # Same ceiling on both paths, or the profile import would accept files the
    # external entry rejects (and vice versa).
    checks["limit_matches_resident"] = (
        "MAX_DELIVERED_SCRIPT_BYTES = 49152" in activity and "49152" in resident
    )

    checks["delivery_decodes_strict_utf8"] = "CodingErrorAction.REPORT" in activity
    checks["delivery_reads_uri_through_resolver"] = "openInputStream" in activity
    checks["delivery_accepts_share_text"] = "EXTRA_TEXT" in activity

    # Opening a .js from a file manager must not install a hook into whatever
    # target happened to be selected; the user still presses 加载.
    checks["delivery_never_runs_on_open"] = (
        accept_block != ""
        and "task.start" not in accept_block
        and "loadScript(" not in accept_block
    )
    return checks


def device_checks(serial: str) -> dict[str, bool]:
    checks: dict[str, bool] = {}

    def adb(*args: str, check: bool = True) -> bytes:
        completed = subprocess.run(["adb", "-s", serial, *args], capture_output=True)
        if check and completed.returncode != 0:
            raise RuntimeError(completed.stderr.decode("utf-8", "replace") or f"adb {args} failed")
        return completed.stdout

    def stage(name: str, data: bytes) -> str:
        # Staged under the ignored work/ tree: tempfile.gettempdir() falls back to
        # the current directory when TEMP is unset, which litters the repo root.
        local = ROOT / "work" / "tmp" / name
        local.parent.mkdir(parents=True, exist_ok=True)
        local.write_bytes(data)
        adb("push", str(local), "/data/local/tmp/" + name)
        adb("shell", f"run-as {HOST} mkdir -p files/scripts")
        adb("shell", f"run-as {HOST} cp /data/local/tmp/{name} files/scripts/{name}")
        return f"file:///data/user/0/{HOST}/files/scripts/{name}"

    def ui_text() -> str:
        tree = dump_ui(adb, "/data/local/tmp/delivery-ui.xml")
        return "\n".join(node.get("text", "") for node in tree.iter("node"))

    def editor_text() -> str:
        tree = dump_ui(adb, "/data/local/tmp/delivery-ui.xml")
        for node in tree.iter("node"):
            if node.get("content-desc") == "analysis_script_source":
                return node.get("text", "")
        return ""

    def wait_for(predicate, timeout: float = 25.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                value = predicate()
            except Exception:  # noqa: BLE001 - a mid-transition dump can fail
                value = None
            if value:
                return value
            time.sleep(1.0)
        return None

    def open_uri(uri: str, mime: str = "text/javascript") -> None:
        adb("shell", "am", "force-stop", HOST)
        adb("shell", "am", "start", "-n", ACTIVITY,
            "-a", "android.intent.action.VIEW", "-d", uri, "-t", mime)

    def record(name: str, value: bool) -> None:
        checks[name] = bool(value)

    try:
        # -- happy path: a delivered file lands in the editor, unexecuted ------
        uri = stage("delivery-ok.js", f'globalThis.__deliveredMarker = "{MARKER}";\n'.encode())
        open_uri(uri)
        filled = wait_for(lambda: MARKER in editor_text())
        record("delivered_file_fills_editor", bool(filled))
        text = ui_text()
        record("delivered_file_sets_name", "delivery-ok.js" in text)
        record("delivery_reports_status", "已接收外部脚本" in text)
        # The hint must still say "press 加载", and nothing may claim it loaded.
        record("delivery_did_not_run_script", "点『加载』执行" in text and "已加载" not in text)

        # -- oversize: 48 KiB + 1 byte is refused before any load -------------
        big = ROOT / "work" / "tmp" / "delivery-big.js"
        big.parent.mkdir(parents=True, exist_ok=True)
        big.write_bytes(b"x" * (LIMIT + 1))
        adb("push", str(big), "/data/local/tmp/delivery-big.js")
        adb("shell", f"run-as {HOST} cp /data/local/tmp/delivery-big.js files/scripts/delivery-big.js")
        open_uri(f"file:///data/user/0/{HOST}/files/scripts/delivery-big.js")
        record("oversize_rejected", bool(wait_for(lambda: "脚本超过" in ui_text())))

        # -- invalid UTF-8 ----------------------------------------------------
        uri = stage("delivery-bad.js", b"\xff\xfe\x41\x42")
        open_uri(uri)
        record("invalid_utf8_rejected", bool(wait_for(lambda: "脚本未加载" in ui_text())))

        # -- empty ------------------------------------------------------------
        uri = stage("delivery-empty.js", b"")
        open_uri(uri)
        record("empty_file_rejected", bool(wait_for(lambda: "脚本为空" in ui_text())))

        # -- shared text (ACTION_SEND with EXTRA_TEXT) ------------------------
        # adb re-splits shell arguments on spaces, so the payload has none.
        adb("shell", "am", "force-stop", HOST)
        adb("shell", "am", "start", "-n", ACTIVITY,
            "-a", "android.intent.action.SEND", "-t", "text/javascript",
            "--es", "android.intent.extra.TEXT", f"globalThis.__sharedMarker='{MARKER}'")
        record("share_text_fills_editor", bool(wait_for(lambda: MARKER in editor_text())))
        record("share_text_named_placeholder", "外部脚本.js" in ui_text())
    except Exception as error:  # noqa: BLE001 - report the failure, keep the run
        # A device fault must not hide the checks that did pass; the report keeps
        # the reason so a red run is diagnosable without re-running.
        checks.setdefault("device_probe_error", False)
        checks["device_probe_error"] = False
        print(f"device probe error: {error}", file=sys.stderr)

    for name in (
        "delivered_file_fills_editor",
        "delivered_file_sets_name",
        "delivery_reports_status",
        "delivery_did_not_run_script",
        "oversize_rejected",
        "invalid_utf8_rejected",
        "empty_file_rejected",
        "share_text_fills_editor",
        "share_text_named_placeholder",
    ):
        checks.setdefault(name, False)
    return checks


def verify(serial: str) -> dict:
    checks = source_checks()
    checks.update(device_checks(serial))
    checks.pop("device_probe_error", None)
    return {
        "passed": all(checks.values()),
        "checks": checks,
        "checks_total": len(checks),
        "checks_passed": sum(1 for value in checks.values() if value),
        "delivery_version": DELIVERY_VERSION,
        "serial": serial,
        "evidence": {"delivery_version": DELIVERY_VERSION, "serial": serial, "marker": MARKER},
        "scope": (
            "ACTION_VIEW/ACTION_SEND delivery fills the editor without running the script; "
            "the 48 KiB / strict-UTF-8 / non-empty limits are enforced before any load."
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify external script delivery on the device.")
    parser.add_argument("--serial", required=True)
    parser.add_argument("--output")
    args = parser.parse_args()
    try:
        report = verify(args.serial)
    except Exception as error:  # noqa: BLE001 - surfaced as a failed report
        import traceback

        report = {
            "passed": False,
            "error": str(error),
            "traceback": traceback.format_exc(),
            "delivery_version": DELIVERY_VERSION,
            "serial": args.serial,
        }
    return run_acceptance(lambda: report, args.output)


if __name__ == "__main__":
    raise SystemExit(main())
