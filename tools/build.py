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
    if usable(java_home):
        return java_home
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
        run([cmake, "-S", "native-instrumentation", "-B", instrumentation_dir, "-G", "Ninja",
             f"-DCMAKE_TOOLCHAIN_FILE={toolchain}",
             f"-DCMAKE_MAKE_PROGRAM={ninja}",
             "-DANDROID_ABI=arm64-v8a", "-DANDROID_PLATFORM=android-26",
             "-DANDROID_STL=c++_static", "-DCMAKE_BUILD_TYPE=Release",
             f"-DFRIDA_C_ROOT={frida_source}",
             f"-DENGINE_STANDARD_GADGET={'TRUE' if args.standard_gadget else 'FALSE'}"]
            + compat_extra,
            env=env)
        run([cmake, "--build", instrumentation_dir, "--target", "engine_instrumentation",
             "--parallel", "4"], env=env)
        align_generated_line_endings(frida_source)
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
