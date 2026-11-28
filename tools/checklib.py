"""Shared acceptance-check helpers (audit simplification ③).

Two closure shapes exist across the ~40 check scripts: the dict-of-bool +
assert-raise style (check_e11, check_e9, …) and the append-list style. New
scripts should use one of the factories below instead of hand-rolling another
copy; existing scripts migrate opportunistically (zero behavior change is the
priority — the regression battery is the verification backbone).

`run_acceptance` wraps the common __main__ tail: run scenario, dump JSON
report, exit 0/2. It is exercised by tools/regression/run_regression.py.
"""
from __future__ import annotations

import json
import re
import shlex
import sys
import time
from contextlib import contextmanager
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


def scroll_to(adb: Callable[..., bytes], find: Callable[..., Any], swipes: int = 6,
              **query: Any) -> Any:
    """Return the node for `query`, scrolling the page down until it appears.

    The analysis page now lives in a ScrollView, so a widget below the fold is
    reachable by swiping; the swipe is sized from `wm size` instead of assuming
    the 1440x2880 of the test handset.
    """
    try:
        return find(timeout=1, **query)
    except AssertionError:
        pass

    size = as_text(adb("shell", "wm", "size"))
    match = re.search(r"(\d+)x(\d+)", size.split(":")[-1] if ":" in size else size)
    width, height = (int(match.group(1)), int(match.group(2))) if match else (1080, 1920)
    x = width // 2
    start, end = int(height * 0.68), int(height * 0.34)

    for _ in range(swipes):
        adb("shell", "input", "swipe", str(x), str(start), str(x), str(end), "250")
        time.sleep(0.4)
        try:
            return find(timeout=1, **query)
        except AssertionError:
            continue
    return find(**query)


def set_field(adb: Callable[..., bytes], tap: Callable[..., Any], find: Callable[..., Any],
              text: str, **query: Any) -> str:
    """Write `text` into an editor field and return what the view reports.

    Portable by capability probing instead of API-level branching, so the same
    helper drives a Pixel on API 29, an OEM build on API 33 and an emulator:

    * clearing uses only KEYCODE_MOVE_HOME + KEYCODE_FORWARD_DEL, which every
      API level supports; `input keycombination` (API 30+) is never used.
    * the IME is left alone on the first attempt. Keyboards that compose text
      ("." -> "。", or a search term that comes back as "p6－fixture－direct")
      are *detected* by reading the field back, and only then is the injection
      retried with the active IME disabled - so a device whose IME already
      round-trips ASCII (most English/emulator setups) never pays the cost, and
      no assumption is made about which IME package is installed.
    * the comparison strips trailing whitespace because multi-line editors may
      append their auto-indent.
    """
    wanted = text.rstrip()
    got = ""

    def attempt(guard: bool) -> str:
        clear_field(adb, tap, find, **query)
        if guard:
            with raw_text_input(adb):
                type_text(adb, text)
        else:
            type_text(adb, text)
        return (find(**query).get("text") or "").rstrip()

    got = attempt(False)
    if got != wanted:
        got = attempt(True)
    return got


def hide_keyboard(adb: Callable[..., bytes], wait: float = 0.4) -> None:
    """Dismiss the soft keyboard only when it is actually shown.

    The analysis screen uses SOFT_INPUT_ADJUST_RESIZE without a ScrollView, so
    while the IME is up the page is clipped to the resized window and every
    widget below the focused editor ("加载 JS 脚本", the details pane, ...) is
    absent from the accessibility tree. A blind BACK would navigate away instead,
    hence the mInputShown guard.
    """
    if keyboard_shown(adb):
        adb("shell", "input", "keyevent", "KEYCODE_BACK")
        time.sleep(wait)


def as_text(value: Any) -> str:
    """Normalise an adb result: some check scripts decode, some keep bytes."""
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("utf-8", "replace")
    return str(value)


def dump_ui(adb: Callable[..., bytes], path: str = "/data/local/tmp/blackbox-ui.xml",
            attempts: int = 4) -> Any:
    """Return the parsed accessibility tree, retrying the flaky dump.

    On low-end API 29 handsets `uiautomator dump` is not reliable: the daemon is
    occasionally killed (the adb call exits 137) and right after a window change
    it can write a tree that is still empty, so a single failed dump must not
    abort a check - retry with a growing pause before surfacing the error.
    """
    import xml.etree.ElementTree as ET

    last: Exception | None = None
    for attempt in range(attempts):
        try:
            adb("shell", "uiautomator", "dump", path)
            tree = as_text(adb("exec-out", "cat", path))
            if tree.strip():
                return ET.fromstring(tree)
            last = RuntimeError("empty uiautomator dump")
        except Exception as error:  # noqa: BLE001 - retried, re-raised at the end
            last = error
        time.sleep(0.4 + 0.4 * attempt)
    if last is not None:
        raise last
    raise RuntimeError("empty uiautomator dump")


def keyboard_shown(adb: Callable[..., bytes]) -> bool:
    """True when the soft keyboard currently covers part of the screen."""
    try:
        dump = as_text(adb("shell", "dumpsys", "input_method"))
    except Exception:  # noqa: BLE001 - unknown state is treated as "not shown"
        return False
    return "mInputShown=true" in dump


def active_ime(adb: Callable[..., bytes]) -> str:
    """The IME that will process the next key event (`mCurMethodId`)."""
    try:
        dump = adb("shell", "dumpsys", "input_method").decode()
    except Exception:  # noqa: BLE001
        return ""
    match = re.search(r"mCurMethodId=(\S+)", dump)
    return match.group(1) if match else ""


@contextmanager
def raw_text_input(adb: Callable[..., bytes]):
    """Deliver `adb shell input text` ASCII verbatim on any API level.

    Two device-portability traps surface on API 29 handsets:

    * `input keycombination` (Ctrl+A) only exists from API 30. Older builds print
      "Unknown command" but still exit 0, so a select-all silently does nothing.
    * With a CJK keyboard language active the IME rewrites injected punctuation
      ("." -> "。", "-" -> "－", digits get eaten), so an ASCII script source or
      search term does not round-trip.

    Disabling the *active* IME for the duration of the edit makes the system fall
    back to the next enabled IME (in practice the bundled voice IME, which does
    not compose text), and the characters arrive literally. Two measured
    constraints shape the implementation:

    * Disabling *every* IME kills the input connection and `input text` is then
      silently dropped, so one IME is always left enabled.
    * `ime disable` on the default IME leaves `default_input_method` at null, so
      the next call must not rely on that setting to find the IME to disable -
      it asks `mCurMethodId` instead, and restores the disabled IME with
      `ime set` when no default was recorded.
    """
    try:
        enabled = [line.strip() for line in as_text(adb("shell", "ime", "list", "-s")).splitlines()
                   if line.strip()]
    except Exception:  # noqa: BLE001 - best effort, typing still works without it
        enabled = []
    try:
        default = as_text(adb("shell", "settings", "get", "secure", "default_input_method")).strip()
    except Exception:  # noqa: BLE001
        default = ""
    target = active_ime(adb)
    if target not in enabled:
        target = default if default in enabled else (enabled[0] if enabled else "")
    disabled = []
    if target and len(enabled) > 1:
        adb("shell", "ime", "disable", target)
        disabled.append(target)
    try:
        yield
    finally:
        for ime in disabled:
            adb("shell", "ime", "enable", ime)
        restore = default if default in enabled else target
        if restore:
            adb("shell", "ime", "set", restore)
        time.sleep(0.3)
        if keyboard_shown(adb):
            adb("shell", "input", "keyevent", "KEYCODE_BACK")


def clear_field(adb: Callable[..., bytes], tap: Callable[..., Any], find: Callable[..., Any],
                chunk: int = 200, attempts: int = 14, **query: Any) -> None:
    """Empty an editor field without the API-30-only `input keycombination`.

    Measured API 29 behaviour that shapes the loop:

    * In a multi-line EditText `KEYCODE_MOVE_END` only reaches the end of the
      current line, and a `KEYCODE_DEL` burst deletes nothing when the caret sits
      at offset 0 (backspace at offset 0 is a no-op). Parking at the document
      start (`KEYCODE_MOVE_HOME`) and deleting forwards (`KEYCODE_FORWARD_DEL`)
      removes text from the top and needs no caret placement at all.
    * The input queue drops most key events, and a burst only lands while the
      field still holds focus - hence the re-tap every round and the stall
      counter instead of "stop when one burst changed nothing".
    * An empty field renders its hint, so "cleared" cannot be tested against an
      empty string: the loop stops once the length has not shrunk for three
      consecutive rounds (the hint length is stable).
    """
    stall = 0
    previous = None
    for _ in range(attempts):
        tap(**query)
        node = find(**query)
        # KEYCODE_MOVE_HOME parks on the start of the *current line*, so a caret
        # left on line 2 would preserve line 1 forever. Aim the tap at the
        # widget's top-left corner first: the caret then starts on line 1 and
        # HOME reaches the true document offset 0.
        left, top, _right, _bottom = (int(value) for value in re.findall(r"\d+", node.get("bounds", "")))
        adb("shell", "input", "tap", str(left + 4), str(top + 4))
        current = node.get("text") or ""
        if previous is not None and len(current) >= previous:
            stall += 1
            if stall >= 3:
                break
        else:
            stall = 0
        previous = len(current)
        adb("shell", "input", "keyevent", "KEYCODE_MOVE_HOME")
        adb("shell", "input", "keyevent", *(["KEYCODE_FORWARD_DEL"] * chunk))
        time.sleep(0.5)


def type_text(adb: Callable[..., bytes], text: str) -> None:
    """Insert text at the current caret (call inside `raw_text_input`)."""
    adb("shell", "input", "text", shlex.quote(text))


__all__ = ["dict_check", "list_check", "write_report", "run_acceptance",
           "raw_text_input", "clear_field", "type_text", "set_field", "scroll_to", "keyboard_shown", "dump_ui", "hide_keyboard"]
