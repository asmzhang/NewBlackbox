# Native Engine — asmzhang branch

This branch embeds reusable engine libraries in the existing NewBlackbox host APK. Java Hook, Native Hook and scoped basic-block Trace share Gum/GumJS/QuickJS. Product packaging and the missing unified PC workbench are explained in [PRODUCT_SHAPE.md](PRODUCT_SHAPE.md).

## Modules

| Location | Responsibility |
|---|---|
| Bcore | Existing application, process, component, class-loader and environment management |
| native-engine | System loader adapter, dyncall invocation, typed values and owned-buffer/session lifecycle |
| native-instrumentation | Embedded Gum/GumJS/QuickJS adapter for Java/Native Hook and scoped Stalker tracing |
| engine-core | JNI adapter, target-context attachment, explicit debug control socket |
| app/src/engine | Optional Bcore lifecycle adapter; no dependency from engine-core back to Bcore |
| engine-fixture | Development-only test APK/SO; the host does not depend on this application |
| tools | Pinned dependency bootstrap, build wrapper and PC client |

The shared instrumentation runtime and protocol already exist. A unified PC target/task workbench remains unfinished. Existing Bcore compatibility hooks remain Bcore responsibilities. Full instruction logs, a universal debugger, kernel control and invisibility guarantees are not implemented.

## Build

Use Python 3.12+, JDK 21, Gradle 8.14, SDK 35, CMake 3.22.1 and NDK 28.2.13676358. The wrapper and SDK/NDK handle compilation; dyncall 1.4 handles ABI invocation.

Run from the repository root in PowerShell:

~~~powershell
# Prepare the checksum-pinned dyncall source cache.
python tools/bootstrap.py

# Baseline application, without the new integration.
python tools/build.py --target baseline

# Engine integration; diagnostic probes and local control are explicit.
python tools/build.py --target engine --probe --control

# Real ART / native call fixture.
python tools/build.py --target fixture

# Standalone ARM64 native acceptance executable.
python tools/build.py --target native
~~~

The build driver accepts --java-home, --sdk-root, --ndk-version and --offline. local.properties and .deps are local caches and are not committed. Bootstrap can use --archive PATH for an existing archive; SHA-256 validation still applies. It does not disable TLS verification.

Direct Gradle equivalents (only if you are debugging the build itself; the driver above is the supported entry point):

~~~text
java -classpath gradle/wrapper/gradle-wrapper.jar org.gradle.wrapper.GradleWrapperMain :app:assembleDebug
java -classpath gradle/wrapper/gradle-wrapper.jar org.gradle.wrapper.GradleWrapperMain :app:assembleDebug -PengineModules=true -PengineProbe=true -PengineControl=true
java -classpath gradle/wrapper/gradle-wrapper.jar org.gradle.wrapper.GradleWrapperMain :engine-core:assembleDebug :engine-fixture:assembleDebug -PengineModules=true
~~~

Engine-enabled hosts require Android API 26+ and currently provide an ARM64 engine. The baseline preserves the upstream minimum SDK. Do not infer working engine support for the ARMv7 demo split.

All optional flags default to false. The control socket additionally requires BuildConfig.DEBUG. Remote crash-log upload has no default destination; no upload is performed by the test procedure.

## P0: host-independent invocation

NativeSession supports i32, i64, f32, f64, cstr, ptr and void returns. CString input is UTF-8. Pointer arguments are restricted to null or live native-session buffers; the PC API does not yet expose buffer allocation. Struct, vector, variadic, arbitrary-object and C++ ABI calls are not implemented.

Use try-with-resources to close NativeSession. Module handles are local to the session. reset releases held library references and owned buffers; it does not roll back a target's heap, locks, files or external effects. Loading libraries that create persistent threads/callbacks requires an explicit lifecycle strategy before unloading.

A native crash still crashes the target process. A transport timeout does not interrupt or undo a native call.

## P1: target-process attachment

The adapter registers three Bcore callbacks:

1. before_create_application
2. before_application_on_create
3. after_application_on_create

Each records target package/process, PID, Java-reported UID, target ClassLoader, phase and a context epoch. The Java UID may be virtualized; it is not labelled as the kernel UID.

With -Probe, a separate libengine_probe.so is loaded and called in the target process. The result checks constructor execution, integer/mixed-FP calls, native PID equality and module-reference cleanup. Diagnostic results appear under the target files directory as nativeengine-runtime-probe.json and in NativeEngineStage logcat entries.

These callbacks precede Application creation/onCreate boundaries. They do not prove that no target SO, provider or class initializer ran earlier.

## P2: explicit local control

With -Control on a debug build, each attached ARM64 target exposes:

~~~text
localabstract:nativeengine.<PID>
~~~

Only root/adb-shell peers are accepted using Unix socket peer credentials. The phone does not open a TCP listener. The SDK creates a temporary adb-forwarded loopback port and removes its own forward on close.

The server is a single-connection, serial JSON-RPC 2.0 object-request subset; batch requests are unsupported. Requests are bounded to 64 KiB characters, and native calls to 64 arguments. The server uses a 15-second idle read timeout. Calls run on the RPC worker, not on the App main thread. Long native calls cannot be cancelled by disconnecting.

| Method | Result |
|---|---|
| engine.describe | Protocol, session id, target context, capabilities and probe-library location |
| runtime.describe | Current target phase and context |
| runtime.resolve_class | Resolve using the actual target ClassLoader |
| module.load | Load an absolute library path into this process/session |
| module.unload | Release this session's library reference |
| call.native | Invoke a symbol using explicit types and arguments |
| session.reset | Release session resources |

Stateful calls require the connection's session_id and an unchanged target context epoch. They are allowed only after Application.onCreate has completed. Process rebind/class-loader changes invalidate the old context. This is not remote control before target initialization.

~~~powershell
# Read the current target PID; do not reuse a PID after process restart.
adb -s YOUR_SERIAL shell pidof com.twuppt.oeghtzfdih

python tools/engine_client.py --serial YOUR_SERIAL --pid TARGET_PID

# End-to-end PC -> target-process native call and error-semantics acceptance.
python tools/engine_client.py --serial YOUR_SERIAL --pid TARGET_PID --verify --output artifacts/p2-result.json
~~~

The current verifier expects the supplied notebook APK's com.x.AgentActivity by default. For another target use --class-name. It invokes only our own pure probe exports; it does not guess or invoke undocumented target business functions.

Unsupported debugger commands return UNSUPPORTED. Script-based Hook/Trace is separately opt-in;
see [INSTRUMENTATION.md](INSTRUMENTATION.md). An old session id returns STALE_SESSION,
an invalidated module STALE_HANDLE, and a missing export SYMBOL_NOT_FOUND.

## Verified reference configuration

On 2026-11-24, Xiaomi 23049RAD8C / Android 13 API 33 / ARM64 / 4 KiB pages:

- Baseline NewBlackbox APK compiled, installed and reached MainActivity.
- The user-supplied com.twuppt.oeghtzfdih 1.2.0 APK was installed only inside BlackBox and reached its main screen.
- P0 passed real JNI RegisterNatives / Java-native-Java round trip, dyncall integer/FP calls, UTF-8 input and resource reset.
- P1 passed all three lifecycle stages in that target process with matching Java/native PIDs.
- P2 passed PC-originated native calls, target class resolution, session reset and rejection of stale sessions/handles, unknown symbols and unimplemented debugger commands.

Evidence resides in artifacts/ and is intentionally ignored by Git. One sample and one device do not establish compatibility with all apps or Android versions. The newer container fixture acceptance for Hook/Trace is documented in [INSTRUMENTATION.md](INSTRUMENTATION.md). Actual target-SO business entry calls, general JNI object handles, main-thread RPC dispatch and privileged backends remain separate work.

