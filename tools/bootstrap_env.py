#!/usr/bin/env python3
"""Pre-flight for a fresh clone: prove (or create) everything the build and the
regression suite need, so nothing is left as a manual step.

What it covers:

  * SDK discovery without editing files -- --sdk-root, ANDROID_HOME,
    ANDROID_SDK_ROOT, `adb` on PATH, local.properties, then common defaults.
  * local.properties is written from the discovered path (tools/build.py does
    the same thing, this makes gradle-only flows work too).
  * The verify-client venv beside frida-c, with frida pinned to 16.7.19. A
    matching venv is left untouched; a missing or mismatching one is created
    and pip-installed. `--check` never installs anything.
  * NDK and SDK cmake/ninja, frida-c vendored runtime, deps.lock presence.

`--check` is what the regression suite runs (stage F0-env): it only inspects.
Without `--check` the script repairs what it can (§ local.properties, venv,
frida pin) and reports what it changed.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ENV_VERSION = "bootstrap-env-1.0"
FRIDA_PIN = "16.7.19"
NDK_PIN = "25.2.9519653"
PYTHON_MIN = (3, 10)

ROOT = Path(__file__).resolve().parent.parent
VENV_DIR = ROOT.parent / "frida-c" / "build-verify-client"
FRIDA_C = ROOT.parent / "frida-c"

SDK_DEFAULTS = (
    Path(r"D:\platform\Android\Sdk"),
    Path(r"C:\platform\Android\Sdk"),
    Path(os.environ.get("LOCALAPPDATA", "")) / "Android" / "Sdk",
    Path.home() / "Android" / "Sdk",
    Path("/opt/android-sdk"),
    Path("/usr/lib/android-sdk"),
    Path.home() / "Library" / "Android" / "sdk",
)


# -- discovery ---------------------------------------------------------------

def adb_on_path() -> str:
    return shutil.which("adb") or ""


def sdk_from_local_properties() -> str:
    props = ROOT / "local.properties"
    if not props.exists():
        return ""
    for line in props.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.strip().startswith("sdk.dir="):
            return line.split("=", 1)[1].strip().replace("\\", "/")
    return ""


def raw_sdk_dir_line() -> str:
    """The literal ``sdk.dir=`` line, unnormalised.

    Reading it back through a slash-normalising helper hides the one defect that
    breaks gradle: a backslash is an escape to Java's Properties parser.
    """
    props = ROOT / "local.properties"
    if not props.exists():
        return ""
    for line in props.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.strip().startswith("sdk.dir="):
            return line.strip()
    return ""


def detect_sdk(explicit: str) -> tuple[str, str]:
    """Return (path, where_it_came_from); ("", "") when nothing is installed."""
    candidates: list[tuple[str, str]] = []
    if explicit:
        candidates.append((explicit, "--sdk-root"))
    for name in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        value = os.environ.get(name)
        if value:
            candidates.append((value, name))
    adb = adb_on_path()
    if adb:
        candidates.append((str(Path(adb).resolve().parent.parent), "adb on PATH"))
    local = sdk_from_local_properties()
    if local:
        candidates.append((local, "local.properties"))
    for path in SDK_DEFAULTS:
        if str(path):
            candidates.append((str(path), "default location"))
    for path, origin in candidates:
        if path and (Path(path) / "platform-tools").is_dir():
            return str(Path(path)), origin
    return "", ""


def venv_python(venv: Path) -> Path:
    if os.name == "nt":
        return venv / "Scripts" / "python.exe"
    return venv / "bin" / "python"


def frida_version(python: Path) -> str:
    if not python.exists():
        return ""
    try:
        done = subprocess.run([str(python), "-c", "import frida;print(frida.__version__)"],
                              capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def adb_devices(adb: str) -> list[str]:
    if not adb:
        return []
    try:
        done = subprocess.run([adb, "devices"], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return []
    out = []
    for line in done.stdout.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "device":
            out.append(parts[0])
    return out


# -- repairs -----------------------------------------------------------------

def write_local_properties(sdk: str) -> str:
    """Write ``sdk.dir`` with forward slashes, keeping other keys.

    A backslash in this file is an escape to Java's Properties parser, so
    ``sdk.dir=D:\\Android\\Sdk`` reaches AGP as ``D:AndroidSdk`` and gradle dies
    with "The filename, directory name, or volume label syntax is incorrect".
    Comparing the raw text (not a slash-normalised copy) is what makes this
    repair fire on a file that a naive writer left in the broken form.
    """
    props = ROOT / "local.properties"
    wanted = f"sdk.dir={sdk.replace(chr(92), '/')}"
    kept: list[str] = []
    if props.exists():
        for line in props.read_text(encoding="utf-8", errors="replace").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("sdk.dir"):
                continue
            kept.append(line.rstrip())
    text = "\n".join([wanted] + kept) + "\n"
    if props.exists() and props.read_text(encoding="utf-8", errors="replace") == text:
        return ""
    props.write_text(text, encoding="ascii", errors="replace")
    return f"local.properties -> {wanted}"


def ensure_venv(python: str, venv: Path, index_url: str, find_links: str = "") -> list[str]:
    """Create the venv and pin frida; a matching venv is left alone.

    ``find_links`` installs from local wheels with ``--no-index``: the route that
    works on machines whose security software blocks network egress from a
    brand-new virtualenv interpreter (seen on Windows with a third-party AV).
    """
    changes: list[str] = []
    target = venv_python(venv)
    if not target.exists():
        venv.parent.mkdir(parents=True, exist_ok=True)
        done = subprocess.run([python, "-m", "venv", str(venv)],
                              capture_output=True, text=True, timeout=900)
        if done.returncode != 0:
            raise RuntimeError(f"python -m venv failed: {done.stderr.strip()[:400]}")
        changes.append(f"created venv {venv}")
    have = frida_version(target)
    if have == FRIDA_PIN:
        return changes
    pip = [str(target), "-m", "pip", "install", "--disable-pip-version-check",
           f"frida=={FRIDA_PIN}"]
    if find_links:
        pip[4:4] = ["--no-index", "--find-links", find_links]
    elif index_url:
        pip[4:4] = ["--index-url", index_url]
    done = subprocess.run(pip, capture_output=True, text=True, timeout=3600)
    if done.returncode != 0:
        raise RuntimeError(f"pip install frida=={FRIDA_PIN} failed: "
                           f"{(done.stderr or done.stdout).strip()[-400:]}")
    changes.append(f"pip install frida=={FRIDA_PIN} ({have or 'absent'} -> {FRIDA_PIN})")
    return changes


# -- checks ------------------------------------------------------------------

def collect(sdk_arg: str, venv: Path, modifying: bool, index_url: str,
            find_links: str = "") -> dict:
    checks: list[dict] = []
    changes: list[str] = []

    def add(name: str, ok: bool, detail: str, required: bool = True) -> None:
        checks.append({"name": name, "ok": bool(ok), "required": required, "detail": detail})

    version = ".".join(str(part) for part in sys.version_info[:3])
    add("python_version", sys.version_info[:2] >= PYTHON_MIN,
        f"host python {version} (needs >= {PYTHON_MIN[0]}.{PYTHON_MIN[1]})")

    sdk, origin = detect_sdk(sdk_arg)
    add("sdk_detected", bool(sdk), f"{sdk or 'not found'} (via {origin or 'nothing'})")
    if sdk and modifying:
        change = write_local_properties(sdk)
        if change:
            changes.append(change)
    expected = f"sdk.dir={sdk.replace(chr(92), '/')}" if sdk else ""
    actual = raw_sdk_dir_line()
    local_ok = bool(sdk) and actual == expected
    local_detail = actual or "absent"
    if sdk and not local_ok:
        local_detail += f" (expected {expected}; a backslash is a Properties escape)"
    add("local_properties", local_ok, local_detail)

    adb = adb_on_path() or (str(Path(sdk) / "platform-tools" / "adb") if sdk else "")
    add("adb_available", bool(adb) and Path(adb).exists(), adb or "adb not found")

    ndk = Path(sdk) / "ndk" / NDK_PIN if sdk else Path()
    add("ndk_pinned", bool(sdk) and ndk.is_dir(), f"{ndk if sdk else 'no sdk'} (pinned {NDK_PIN})")

    cmake_ok, cmake_detail = False, "no sdk"
    if sdk:
        found = []
        for base in sorted((Path(sdk) / "cmake").glob("*")):
            if (base / "bin" / "ninja").exists() or (base / "bin" / "ninja.exe").exists():
                found.append(base.name)
        cmake_ok = bool(found)
        cmake_detail = f"{', '.join(found) or 'none'} under {Path(sdk) / 'cmake'}"
    add("sdk_cmake", cmake_ok, cmake_detail)

    add("frida_c_present", (FRIDA_C / "deps" / "npm-gumjs-runtime").is_dir(),
        str(FRIDA_C / "deps" / "npm-gumjs-runtime"))
    add("deps_lock_present", (ROOT / "deps.lock").is_file(), str(ROOT / "deps.lock"))

    target = venv_python(venv)
    if modifying:
        # ensure_venv creates the venv when missing and pins frida when the
        # version differs; a matching venv is left untouched. Calling it only
        # when the venv is absent would leave a half-prepared venv broken.
        try:
            changes.extend(ensure_venv(sys.executable, venv, index_url, find_links))
        except (RuntimeError, OSError, subprocess.SubprocessError) as error:
            add("verify_env_frida", False, f"bootstrap failed: {error}")
    if not any(check["name"] == "verify_env_frida" for check in checks):
        have = frida_version(target)
        ok = have == FRIDA_PIN
        detail = f"{target} -> frida {have or 'absent'} (pinned {FRIDA_PIN})"
        if not ok and not target.exists():
            detail += "; run without --check to create it"
        elif not ok and modifying:
            detail += "; pip install did not stick"
        add("verify_env_frida", ok, detail)

    devices = adb_devices(adb if adb and Path(adb).exists() else "")
    add("device_connected", bool(devices),
        f"{len(devices)} device(s): {', '.join(devices) or 'none'}", required=False)

    required_ok = all(check["ok"] for check in checks if check["required"])
    return {"env_version": ENV_VERSION, "passed": required_ok, "changes": changes,
            "checks": checks, "checks_total": len(checks),
            "checks_passed": sum(1 for check in checks if check["ok"])}


def main() -> int:
    parser = argparse.ArgumentParser(description="Prepare or verify the local toolchain for a fresh clone.")
    parser.add_argument("--check", action="store_true",
                       help="inspect only; never create a venv or install anything")
    parser.add_argument("--sdk-root", default="")
    parser.add_argument("--venv", default=str(VENV_DIR))
    parser.add_argument("--index-url", default="", help="pip index mirror URL")
    parser.add_argument("--find-links", default="",
                        help="install frida from local wheels with --no-index "
                             "(offline machines, or when security software blocks "
                             "network egress from a new venv interpreter)")
    parser.add_argument("--output", default="")
    args = parser.parse_args()

    report = collect(args.sdk_root, Path(args.venv), not args.check, args.index_url,
                     args.find_links)
    text = json.dumps(report, indent=2, ensure_ascii=False)
    if args.output:
        Path(args.output).parent.mkdir(parents=True, exist_ok=True)
        Path(args.output).write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0 if report["passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
