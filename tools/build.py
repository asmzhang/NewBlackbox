#!/usr/bin/env python3
r"""Cross-platform build driver - the only build entry point.

One implementation for Windows, Linux and macOS. Nothing platform-specific is
kept next to it: the Gradle wrapper is invoked through
gradle/wrapper/gradle-wrapper.jar by the resolved JDK, so neither gradlew nor
gradlew.bat is needed, and cmake/ninja are taken from the SDK (pinned versions
first, newest installed as a fallback - native-instrumentation's CMakeLists
only requires cmake >= 3.22).

Environment probing that used to be hard-coded:
  - JAVA_HOME, else the mise-installed JDK 21 (LOCALAPPDATA/mise or
    ~/.local/share/mise depending on the host)

POSIX compatibility shims (applied automatically, no files in either repo
are modified, so deps.lock hashes stay intact):
  1. Host quickcompile is linked without -lm (fine on the Windows CRT,
     broken on glibc: undefined symbol round/floor/pow/...). We seed
     frida-c/subprojects/frida-gum/build-cmake-host with the exact same
     configure args GumHostQuickcompile.cmake uses, plus
     -DCMAKE_EXE_LINKER_FLAGS=-lm; GumHostQuickcompile reuses the cached
     directory and keeps the flag (verified by reading the module).
  2. GumSdk.cmake globs NDK clang's libunwind.a under toolchains/llvm/
     prebuilt/*/lib64/... — the Windows NDK layout. Linux NDKs ship it under
     lib/. We symlink lib64 -> lib in each installed NDK's prebuilt dir.
  3. CMake FindPkgConfig turns libunwind.pc's -lunwind into an absolute path
     via find_library; with the NDK toolchain's re-rooted search the SDK's
     own static libunwind.a is missed and a host-arch libunwind.so wins
     (ld.lld: incompatible with aarch64linux). We pin the cache variable to
     the SDK's own nongnu libunwind.a, which GumSdk's V8 EH logic expects to
     shadow the NDK copy.
  4. generate-runtime.py patches the mirrored android.js with Python
     read_text()/write_text(), i.e. host-native line endings (CRLF on the old
     Windows build machine, LF on POSIX). The deps.lock-pinned hash records
     the CRLF form. When the build output is content-identical to the lock's
     source file but differs only in newline style, we re-align the generated
     bytes to the source's native style (what the mirror copy was meant to
     produce). If the content genuinely drifted, the file is left alone and
     doctor keeps flagging the mismatch.

Usage (deps.lock pinned command):
  python3 tools/build.py --target engine --instrumentation --standard-gadget \
      --probe --control
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent

PINNED_CMAKE = "3.31.6"


def exe(name):
    """Host executable name: cmake -> cmake.exe on Windows."""
    return name + ".exe" if os.name == "nt" else name
PINNED_INSTRUMENTATION_NDK = "25.2.9519653"


def parse_args():
    p = argparse.ArgumentParser(description="Cross-platform build driver (JDK 21 + Android SDK).")
    p.add_argument("--target", choices=["baseline", "engine", "fixture", "native"],
                   default="baseline")
    p.add_argument("--java-home", default=os.environ.get("JAVA_HOME") or None)
    p.add_argument("--sdk-root", default=os.environ.get("ANDROID_HOME") or None)
    p.add_argument("--ndk-version", default="28.2.13676358")
    p.add_argument("--offline", action="store_true")
    p.add_argument("--probe", action="store_true")
    p.add_argument("--control", action="store_true")
    p.add_argument("--instrumentation", action="store_true")
    p.add_argument("--standard-gadget", action="store_true")
    p.add_argument("--frida-root",
                   default=str((SCRIPT_DIR / ".." / ".." / "frida-c").resolve()))
    return p.parse_args()


def run(cmd, env=None, cwd=PROJECT_ROOT):
    print("+", " ".join(str(c) for c in cmd), flush=True)
    proc = subprocess.run([str(c) for c in cmd], cwd=str(cwd), env=env)
    if proc.returncode != 0:
        raise SystemExit(f"command failed ({proc.returncode}): {' '.join(str(c) for c in cmd)}")
    return proc


def sdk_root_or_detect(sdk_root):
    if not sdk_root:
        adb = shutil.which("adb")
        if not adb:
            raise SystemExit("No ANDROID_HOME and no adb on PATH.")
        sdk_root = str(Path(adb).resolve().parent.parent)
    if not (Path(sdk_root) / "platform-tools").exists():
        raise SystemExit(f"Provide --sdk-root pointing at an installed Android SDK: {sdk_root}")
    return str(sdk_root)


def write_sdk_dir(path, sdk_root):
    """Keep ``sdk.dir`` in the one form gradle can read.

    ``local.properties`` is parsed as a Java Properties file, where a backslash
    starts an escape: ``sdk.dir=D:\\Android\\Sdk`` reaches AGP as
    ``D:AndroidSdk`` and the build dies with "The filename, directory name, or
    volume label syntax is incorrect". Forward slashes are legal on Windows and
    are what AGP writes itself, so always store that form and keep any other
    keys the file holds.
    """
    wanted = f"sdk.dir={str(sdk_root).replace(chr(92), '/')}"
    kept = []
    if path.exists():
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.strip().startswith("sdk.dir"):
                continue
            if line.strip():
                kept.append(line.rstrip())
    path.write_text("\n".join([wanted] + kept) + "\n", encoding="ascii", errors="replace")


def find_sdk_cmake(sdk_root):
    """Return (cmake, ninja, bin_dir); prefer pinned version, else newest installed."""
    base = Path(sdk_root) / "cmake"
    candidates = []
    pinned = base / PINNED_CMAKE / "bin"
    if (pinned / exe("cmake")).exists() and (pinned / exe("ninja")).exists():
        candidates.append(pinned)
    if base.exists():
        for d in sorted(base.iterdir(), reverse=True):
            b = d / "bin"
            if (b / exe("cmake")).exists() and (b / exe("ninja")).exists() and b != pinned:
                candidates.append(b)
    if not candidates:
        raise SystemExit(f"No cmake+ninja found under {base}; install matching SDK cmake.")
    b = candidates[0]
    return b / exe("cmake"), b / exe("ninja"), b


def resolve_ndk_root(sdk_root, requested_version):
    base = Path(sdk_root) / "ndk"
    for version in (PINNED_INSTRUMENTATION_NDK, requested_version):
        cand = base / version / "build" / "cmake" / "android.toolchain.cmake"
        if cand.exists():
            return str(cand.parent)
    installed = sorted((d.name for d in base.glob("*/build/cmake/android.toolchain.cmake")),
                       reverse=True) if base.exists() else []
    if not installed:
        raise SystemExit(f"No NDK found under {base}.")
    print(f"warning: pinned NDK absent, falling back to newest installed: {installed[0]}")
    return str(base / installed[0] / "build" / "cmake")


def resolve_java_home(java_home):
    """JAVA_HOME first, then whatever mise installed as JDK 21 on this host."""
    def usable(jh):
        return jh and (Path(jh) / "bin" / exe("java")).exists()
    def major_version(jh):
        # The mise shim injects JAVA_HOME from the global java pin (e.g. 25),
        # but this gradle/AGP flow targets JDK 21; skip a wrong major and
        # fall through to the pinned-21 candidates below.
        try:
            probe = subprocess.run([str(Path(jh) / "bin" / exe("java")), "-version"],
                                   capture_output=True, text=True, timeout=30)
            match = re.search(r'version "(?:1\.)?(\d+)', probe.stderr + probe.stdout)
            return int(match.group(1)) if match else None
        except (OSError, ValueError, subprocess.SubprocessError):
            return None

    if usable(java_home):
        major = major_version(java_home)
        if major == 21:
            return java_home
        print(f"warning: ignoring JAVA_HOME {java_home} (JDK {major}, need 21)")
    if os.name == "nt":
        local = os.environ.get("LOCALAPPDATA")
        mise_base = Path(local) / "mise" / "installs" / "java" if local else None
    else:
        mise_base = Path.home() / ".local" / "share" / "mise" / "installs" / "java"
    if mise_base and mise_base.exists():
        candidates = sorted((d for d in mise_base.glob("21*") if (d / "bin" / exe("java")).exists()),
                            key=lambda d: (d.name != "21.0.2+13.0.LTS", d.name))
        if candidates:
            return str(candidates[0])
    raise SystemExit("Provide --java-home pointing at JDK 21.")


def proxy_java_flags(env):
    """Translate http(s)_proxy env vars into -D flags for the Gradle JVM."""
    flags = []
    for kind, var in (("http", "http_proxy"), ("https", "https_proxy")):
        url = env.get(var) or env.get(var.upper())
        if not url:
            continue
        rest = url.split("://")[-1]
        host, _, port = rest.partition(":")
        host = host.removeprefix("//")
        port = port or ("7890" if "7890" in rest else "80")
        flags += [f"-D{kind}.proxyHost={host}", f"-D{kind}.proxyPort={port}"]
    return flags


def posix_compat_shims(args, env, cmake, ninja):
    """Return extra cmake configure args for the instrumentation build and
    apply the side-effect shims (see module docstring). POSIX-only."""
    if os.name == "nt":
        return []
    extra = []
    frida_root = Path(args.frida_root).resolve()
    gum = frida_root / "subprojects" / "frida-gum"

    # Shim 1: seed the host quickcompile sub-build with -lm.
    host_src = gum / "cmake" / "host-quickjs"
    host_dir = gum / "build-cmake-host"
    qc_name = "quickcompile.exe" if os.name == "nt" else "quickcompile"
    if (host_src / "CMakeLists.txt").exists() and not (host_dir / qc_name).exists():
        seed = [cmake, "-S", host_src, "-B", host_dir, "-G", "Ninja",
                "-DCMAKE_BUILD_TYPE=Release",
                "-DGUM_QUICKCOMPILE_C=" + str(gum / "bindings" / "gumjs" / "gumquickcompile.c"),
                "-DCMAKE_MAKE_PROGRAM=" + str(ninja),
                "-DCMAKE_EXE_LINKER_FLAGS=-lm"]
        vendored_qjs = frida_root / "deps" / "src-20250512" / "quickjs"
        if (vendored_qjs / "quickjs.c").exists():
            seed.append("-DQUICKJS_SRC=" + str(vendored_qjs))
        print("compat: seeding host quickcompile with -lm", flush=True)
        run(seed, env=env)

    # Shim 2: NDK clang libunwind glob path (lib64 -> lib symlink).
    ndk_root = Path(env.get("ANDROID_NDK_ROOT", ""))
    prebuilt = ndk_root / "toolchains" / "llvm" / "prebuilt"
    if prebuilt.is_dir():
        for tag_dir in prebuilt.iterdir():
            lib_dir, lib64 = tag_dir / "lib", tag_dir / "lib64"
            if lib_dir.is_dir() and not lib64.exists():
                lib64.symlink("lib")
                print(f"compat: symlinked {lib64} -> lib", flush=True)

    # Shim 3: pin FindPkgConfig's resolution of -lunwind to the SDK's own
    # static libunwind.a instead of letting it fall through to a host-arch .so.
    sdk_unwind = frida_root / "deps" / "sdk-android-arm64-official" / "lib" / "libunwind.a"
    if sdk_unwind.exists():
        extra.append(f"-Dpkgcfg_lib_GUM_PC_unwind={sdk_unwind}")
        print(f"compat: pinning pkgcfg_lib_GUM_PC_unwind -> {sdk_unwind}", flush=True)
    return extra


def align_generated_line_endings(frida_root):
    """Shim 4: deps.lock pins the Windows-native (CRLF) byte form of the
    mirrored android.js, but generate-runtime.py's patch step rewrites it with
    host-native newlines (LF on POSIX). When generated and lock-source files
    are content-identical and differ only in newline style, re-align the
    generated file to the source's native style (exactly what the byte-faithful
    mirror copy was meant to produce). Genuine content drift is left untouched
    so doctor keeps flagging it."""
    lock_path = PROJECT_ROOT / "deps.lock"
    if not lock_path.is_file():
        return
    try:
        lock = json.loads(lock_path.read_text(encoding="utf-8"))
        gen_rel = lock["generated_derivatives"]["android_js"]
        src_rel = lock["runtime_source"]["android_js_path"]
    except (OSError, KeyError, ValueError) as exc:
        print(f"compat: deps.lock unreadable for line-ending alignment ({exc})", flush=True)
        return
    generated = PROJECT_ROOT / gen_rel
    source = Path(frida_root) / src_rel
    if not generated.is_file() or not source.is_file():
        return
    gen_bytes, src_bytes = generated.read_bytes(), source.read_bytes()
    to_lf = lambda data: data.replace(b"\r\n", b"\n")
    if gen_bytes == src_bytes or to_lf(gen_bytes) != to_lf(src_bytes):
        return  # aligned already, or content genuinely drifted (doctor flags it)
    if b"\r\n" in src_bytes and b"\r" not in gen_bytes:
        generated.write_bytes(to_lf(gen_bytes).replace(b"\n", b"\r\n"))
        print(f"compat: re-aligned {generated} to the lock source's CRLF line endings",
              flush=True)


def _parse_unified_diff(patch_text):
    """Minimal unified-diff parser: returns [{old, new, hunks:[...]}]."""
    files, cur = [], None
    for line in patch_text.split("\n"):
        if line.startswith("--- "):
            cur = {"old": line[4:].split("\t")[0], "new": None, "hunks": []}
            files.append(cur)
        elif line.startswith("+++ ") and cur is not None:
            cur["new"] = line[4:].split("\t")[0]
        elif line.startswith("@@ ") and cur is not None:
            m = re.match(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", line)
            if not m:
                raise SystemExit(f"unparsable hunk header in patch: {line!r}")
            cur["hunks"].append({"old_start": int(m.group(1)),
                                 "lines": []})
        elif cur is not None and cur["hunks"] and line[:1] in (" ", "+", "-"):
            cur["hunks"][-1]["lines"].append(line)
    return files


def apply_patch_file(patch, root):
    """Apply a unified diff to ``root`` with positional-exact semantics.

    git apply is deliberately not used: inside this work tree .gitattributes
    (``* text=auto``) plus core.autocrlf rewrites patched files to CRLF, so the
    resulting bytes depend on the host and no longer match the pinned hash.
    This applier edits bytes as written, on every host.
    """
    root = Path(root)
    for entry in _parse_unified_diff(patch.read_text(encoding="utf-8")):
        rel = (entry["new"] or entry["old"])[2:]  # strip "b/"
        target = root / rel
        if not target.is_file():
            raise SystemExit(f"patch target missing: {target}")
        text = target.read_bytes().replace(b"\r\n", b"\n").decode("utf-8")
        lines = text.split("\n")
        out, cursor = [], 0
        for hunk in entry["hunks"]:
            start = hunk["old_start"] - 1
            if start < cursor:
                raise SystemExit(f"overlapping hunk in {rel} at line {start + 1}")
            out.extend(lines[cursor:start])
            cursor = start
            for raw in hunk["lines"]:
                op, content = raw[0], raw[1:]
                if op in (" ", "-"):
                    actual = lines[cursor] if cursor < len(lines) else None
                    if actual != content:
                        raise SystemExit(
                            f"patch context mismatch in {rel} at line {cursor + 1}: "
                            f"expected {content!r}, found {actual!r}")
                    cursor += 1
                    if op == " ":
                        out.append(content)
                else:
                    out.append(content)
        out.extend(lines[cursor:])
        target.write_bytes("\n".join(out).encode("utf-8"))


def check_frida_pin(frida_root):
    """Warn when the checked-out frida-c is not the commit deps.lock pins."""
    lock = load_deps_lock()
    pinned = lock.get("frida_c", {}).get("commit")
    if not pinned:
        return
    try:
        head = subprocess.run(["git", "-C", str(frida_root), "rev-parse", "HEAD"],
                              capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return
    if head != pinned:
        print(f"runtime-deps: WARNING frida-c HEAD is {head[:12]}, deps.lock pins "
              f"{pinned[:12]} - build the pinned commit or update deps.lock", flush=True)


def sha256_file(path):
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_deps_lock():
    lock_path = PROJECT_ROOT / "deps.lock"
    if not lock_path.is_file():
        raise SystemExit("deps.lock is missing: it pins the runtime baseline and patch series.")
    return json.loads(lock_path.read_text(encoding="utf-8"))


def stage_runtime_deps(frida_root, env):
    """Copy the vendored npm runtime to a scratch tree and apply the engine
    patch series there.

    The deps copy stays byte-identical to the npm package (deps.lock pins its
    hash); patches live under ``frida-c/patches`` and are applied to the
    build-local copy only, so a build can never silently inherit an older
    hand-edited file and a patch can never be lost by re-syncing deps.
    """
    frida_root = Path(frida_root)
    lock = load_deps_lock()
    runtime = lock.get("runtime_source", {})
    src = frida_root / "deps" / "npm-gumjs-runtime" / "node_modules"
    pkg = src / "frida-java-bridge"
    if not pkg.is_dir():
        raise SystemExit(f"vendored runtime missing: {pkg}")

    baseline = runtime.get("sha256") or runtime.get("baseline_sha256")
    got = sha256_file(pkg / "lib" / "android.js")
    if baseline and got.lower() != baseline.lower():
        raise SystemExit(
            "frida-java-bridge baseline drifted: deps android.js sha256 is "
            f"{got}, deps.lock pins {baseline}. Restore the pristine npm "
            "package - engine changes belong in patches/, never in deps.")

    staging = PROJECT_ROOT / "artifacts" / "runtime-deps"
    patch_dir = frida_root / "patches"
    patches = sorted(patch_dir.rglob("*.patch")) if patch_dir.is_dir() else []

    if not patches:
        print("runtime-deps: no patch series; building against the pristine package",
              flush=True)
        if baseline is None:
            raise SystemExit("deps.lock must pin runtime_source.sha256.")
        print(f"runtime-deps: android.js sha256 {got[:16]} (pristine)", flush=True)
        return src

    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    shutil.copytree(src, staging / "node_modules")

    for patch in patches:
        print(f"runtime-deps: applying {patch.relative_to(frida_root)}", flush=True)
        apply_patch_file(patch, staging / "node_modules" / "frida-java-bridge")

    patched = runtime.get("patched_sha256")
    got = sha256_file(staging / "node_modules" / "frida-java-bridge" / "lib" / "android.js")
    if patched and got.lower() != patched.lower():
        raise SystemExit(
            f"patched android.js sha256 is {got}, deps.lock pins {patched}. "
            "A patch series change must be recorded in deps.lock in the same commit.")
    print(f"runtime-deps: staged {len(patches)} patch(es); android.js sha256 {got[:16]}",
          flush=True)
    return staging / "node_modules"


def purge_runtime_derivatives():
    """Delete generated runtime caches before configuring.

    A stale runtime-priv makes CMake reuse an old bundle, which is exactly how
    a build ends up shipping a java.qjs that no longer matches the deps.
    """
    removed = []
    for pattern in ("artifacts/**/runtime-priv", "artifacts/**/out-qjs",
                    "artifacts/**/gumquickscript-java.h"):
        for p in PROJECT_ROOT.glob(pattern):
            if p.is_dir():
                shutil.rmtree(p)
            elif p.exists():
                p.unlink()
            removed.append(p)
    if removed:
        print(f"runtime-deps: purged {len(removed)} generated path(s)", flush=True)


def verify_java_qjs():
    """Gate: the generated bundle must match the hash pinned in deps.lock."""
    lock = load_deps_lock()
    derived = lock.get("generated_derivatives", {})
    rel = derived.get("java_qjs")
    expected = derived.get("java_qjs_sha256")
    if not rel or not expected:
        return
    path = PROJECT_ROOT / rel
    if not path.is_file():
        raise SystemExit(f"java.qjs was not generated: {path}")
    got = sha256_file(path)
    if got.lower() != expected.lower():
        raise SystemExit(
            f"java.qjs mismatch: {got} ({path.stat().st_size} bytes) != pinned "
            f"{expected}. If the runtime inputs changed on purpose, update "
            "deps.lock.generated_derivatives.java_qjs_sha256 in the same commit.")
    print(f"runtime-deps: java.qjs {path.stat().st_size} bytes sha256 {got[:16]} (pinned)",
          flush=True)


def gradle_command(java_home, gradle_args):
    """Gradle entry point: the wrapper jar driven by the resolved JDK.

    Running the wrapper main class directly is what gradlew does; doing it in
    Python means the tree keeps no platform-specific launcher (gradlew /
    gradlew.bat) at all.
    """
    wrapper = PROJECT_ROOT / "gradle" / "wrapper" / "gradle-wrapper.jar"
    java = str(Path(java_home) / "bin" / exe("java"))
    if wrapper.exists():
        return [java, "-classpath", str(wrapper),
                "org.gradle.wrapper.GradleWrapperMain"] + gradle_args
    legacy = PROJECT_ROOT / ("gradlew.bat" if os.name == "nt" else "gradlew")
    if legacy.exists():
        return [str(legacy)] + gradle_args
    raise SystemExit("No Gradle wrapper found: gradle/wrapper/gradle-wrapper.jar is missing.")


def main():
    args = parse_args()
    if (args.probe or args.control) and args.target != "engine":
        raise SystemExit("--probe and --control apply to --target engine.")
    if args.instrumentation and args.target not in ("engine", "fixture"):
        raise SystemExit("--instrumentation applies to --target engine or fixture.")
    if args.standard_gadget and (not args.instrumentation or args.target != "engine"):
        raise SystemExit("--standard-gadget requires --target engine --instrumentation.")

    sdk_root = sdk_root_or_detect(args.sdk_root)
    env = dict(os.environ)
    env["ANDROID_SDK_ROOT"] = sdk_root

    local_props = PROJECT_ROOT / "local.properties"
    write_sdk_dir(local_props, sdk_root)

    if args.target != "baseline":
        run([sys.executable, "tools/bootstrap.py"], env=env)

    if args.instrumentation:
        cmake, ninja, cmake_bin = find_sdk_cmake(sdk_root)
        toolchain = Path(resolve_ndk_root(sdk_root, args.ndk_version)) / "android.toolchain.cmake"
        env["ANDROID_NDK_ROOT"] = str(toolchain.parents[2])  # .../ndk/<version>
        env["PATH"] = str(cmake_bin) + os.pathsep + env.get("PATH", "")
        frida_source = str(Path(args.frida_root).resolve())
        if not (Path(frida_source) / "subprojects" / "frida-gum" / "CMakeLists.txt").exists():
            raise SystemExit(f"Set --frida-root to the checked out frida-c repository: {frida_source}")
        instrumentation_dir = ("artifacts/instrumentation-standard-arm64"
                               if args.standard_gadget else "artifacts/instrumentation-arm64")
        compat_extra = posix_compat_shims(args, env, cmake, ninja)
        check_frida_pin(frida_source)
        runtime_deps = stage_runtime_deps(frida_source, env)
        purge_runtime_derivatives()
        run([cmake, "-S", "native-instrumentation", "-B", instrumentation_dir, "-G", "Ninja",
             f"-DCMAKE_TOOLCHAIN_FILE={toolchain}",
             f"-DCMAKE_MAKE_PROGRAM={ninja}",
             "-DANDROID_ABI=arm64-v8a", "-DANDROID_PLATFORM=android-26",
             "-DANDROID_STL=c++_static", "-DCMAKE_BUILD_TYPE=Release",
             f"-DFRIDA_C_ROOT={frida_source}",
             f"-DGUM_NPM_MODULES={runtime_deps}",
             f"-DENGINE_STANDARD_GADGET={'TRUE' if args.standard_gadget else 'FALSE'}"]
            + compat_extra,
            env=env)
        run([cmake, "--build", instrumentation_dir, "--target", "engine_instrumentation",
             "--parallel", "4"], env=env)
        align_generated_line_endings(frida_source)
        verify_java_qjs()
        jni_dir = PROJECT_ROOT / "artifacts/instrumentation-jni/arm64-v8a"
        jni_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(PROJECT_ROOT / instrumentation_dir / "libengine_instrumentation.so",
                        jni_dir / "libengine_instrumentation.so")

    if args.target == "native":
        cmake, ninja, _ = find_sdk_cmake(sdk_root)
        toolchain = Path(resolve_ndk_root(sdk_root, args.ndk_version)) / "android.toolchain.cmake"
        run([cmake, "-S", "native-engine", "-B", "artifacts/native-arm64", "-G", "Ninja",
             f"-DCMAKE_TOOLCHAIN_FILE={toolchain}",
             f"-DCMAKE_MAKE_PROGRAM={ninja}",
             "-DANDROID_ABI=arm64-v8a", "-DANDROID_PLATFORM=android-26",
             "-DANDROID_STL=c++_static", "-DENGINE_BUILD_JNI=OFF",
             "-DENGINE_BUILD_SMOKE=ON", "-DCMAKE_BUILD_TYPE=Debug"], env=env)
        run([cmake, "--build", "artifacts/native-arm64", "--parallel", "2"], env=env)
    else:
        java_home = resolve_java_home(args.java_home)
        env["JAVA_HOME"] = java_home
        gradle_args = ["--no-daemon", "--max-workers=2", "--console=plain",
                       f"-Dorg.gradle.jvmargs=-Xmx3g -Dfile.encoding=UTF-8 "
                       + " ".join(proxy_java_flags(env)),
                       f"-PengineNdkVersion={args.ndk_version}"]
        gradle_args.append(f"-PengineInstrumentation={'true' if args.instrumentation else 'false'}")
        gradle_args.append(f"-PengineStandardGadget={'true' if args.standard_gadget else 'false'}")
        if args.offline:
            gradle_args.append("--offline")
        if args.target == "baseline":
            gradle_args += [":app:assembleDebug", "-PengineModules=false"]
        elif args.target == "engine":
            gradle_args += [":app:assembleDebug", "-PengineModules=true",
                            f"-PengineProbe={'true' if args.probe else 'false'}",
                            f"-PengineControl={'true' if args.control else 'false'}"]
        elif args.target == "fixture":
            gradle_args += [":engine-fixture:assembleDebug", "-PengineModules=true"]
        run(gradle_command(java_home, gradle_args), env=env)


if __name__ == "__main__":
    main()
