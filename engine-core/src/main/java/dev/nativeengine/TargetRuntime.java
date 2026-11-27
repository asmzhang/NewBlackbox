package dev.nativeengine;

import android.content.Context;
import android.os.Process;
import android.os.SystemClock;
import android.util.Log;
import java.io.File;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.StandardCopyOption;
import org.json.JSONArray;
import org.json.JSONObject;
import org.json.JSONException;

/** Process-local attachment; probe execution and file output are explicit diagnostics. */
public final class TargetRuntime {
    private static final String TAG = "NativeEngineStage";
    private static final JSONArray EVENTS = new JSONArray();
    private static long sequence;
    private static long contextEpoch;
    private static Context currentContext;
    private static ClassLoader currentLoader;
    private static String currentPackage;
    private static String currentProcess;
    private TargetRuntime() {}

    public static synchronized void attach(Context context, String packageName, String processName,
                                           int userId, String phase, boolean probe, boolean control) {
        JSONObject event = new JSONObject();
        try {
            ClassLoader loader = context.getClassLoader();
            if (loader != currentLoader || !packageName.equals(currentPackage)
                    || !processName.equals(currentProcess)) contextEpoch++;
            currentContext = context;
            currentLoader = loader;
            currentPackage = packageName;
            currentProcess = processName;
            event.put("schema", 1);
            event.put("context_epoch", contextEpoch);
            event.put("sequence", ++sequence);
            event.put("phase", phase);
            event.put("package", packageName);
            event.put("process", processName);
            event.put("user_id", userId);
            event.put("pid", Process.myPid());
            event.put("java_uid", Process.myUid());
            event.put("elapsed_nanos", SystemClock.elapsedRealtimeNanos());
            event.put("class_loader", context.getClassLoader().toString());
            event.put("is_64_bit", Process.is64Bit());
            event.put("probe_requested", probe);
            if (!Process.is64Bit()) {
                event.put("status", "unsupported_abi");
            } else {
                event.put("library_path", NativeSession.libraryPath());
                event.put("status", "attached");
                if (probe) {
                    String library = NativeSession.libraryPath();
                    String probePath = library.substring(0, library.lastIndexOf('/') + 1)
                            + "libengine_probe.so";
                    long started = SystemClock.elapsedRealtimeNanos();
                    try (NativeSession session = new NativeSession()) {
                        long module = session.load(probePath);
                        int initialized = ((Number) session.call(module, "engine_probe_initialized",
                                "i32", new String[0])).intValue();
                        int sum = ((Number) session.call(module, "engine_probe_add", "i32",
                                new String[]{"i32", "i32"}, 40, 2)).intValue();
                        double mixed = ((Number) session.call(module, "engine_probe_mix", "f64",
                                new String[]{"i32", "f64", "f32", "i64"}, 2, 2.5, 3.0f, 7L)).doubleValue();
                        int nativePid = ((Number) session.call(module, "engine_probe_pid",
                                "i32", new String[0])).intValue();
                        session.reset();
                        event.put("probe_path", probePath);
                        event.put("constructor_initialized", initialized);
                        event.put("sum", sum);
                        event.put("mixed", mixed);
                        event.put("native_pid", nativePid);
                        event.put("remaining_modules", session.moduleCount());
                        event.put("probe_passed", initialized == 1 && sum == 42 && mixed == 16.5
                                && nativePid == Process.myPid() && session.moduleCount() == 0);
                        event.put("probe_elapsed_nanos", SystemClock.elapsedRealtimeNanos() - started);
                    }
                }
            }
            if (control && Process.is64Bit()) {
                event.put("control_socket", EngineControl.start());
                StartupObservation.prepare(context, packageName, phase);
                ResidentRuntime.prepare(context, phase);
            }
        } catch (Throwable error) {
            try {
                event.put("status", "failed");
                event.put("error", error.toString());
                event.put("probe_passed", false);
            } catch (Exception ignored) { }
            Log.e(TAG, "Attachment failed", error);
        }
        EVENTS.put(event);
        Log.i(TAG, "ENGINE_STAGE " + event);
        if (probe) {
            try {
                JSONObject report = new JSONObject();
                report.put("schema", 1);
                report.put("events", EVENTS);
                File directory = context.getFilesDir();
                File temporary = new File(directory, "nativeengine-runtime-probe.json.tmp");
                File destination = new File(directory, "nativeengine-runtime-probe.json");
                Files.write(temporary.toPath(), report.toString().getBytes(StandardCharsets.UTF_8));
                Files.move(temporary.toPath(), destination.toPath(), StandardCopyOption.REPLACE_EXISTING);
            } catch (Throwable error) {
                Log.e(TAG, "Diagnostic report write failed", error);
            }
        }
    }

    static synchronized Context context() {
        if (currentContext == null) throw new IllegalStateException("INVALID_STATE: no target context");
        return currentContext;
    }
    static synchronized String processName() { return currentProcess; }

    static synchronized JSONObject snapshot() {
        try {
            if (EVENTS.length() == 0) return new JSONObject().put("status", "initializing");
            ClassLoader loader = context().getClassLoader();
            if (loader != currentLoader) { currentLoader = loader; contextEpoch++; }
            JSONObject result = new JSONObject(EVENTS.getJSONObject(EVENTS.length() - 1).toString());
            result.put("context_epoch", contextEpoch);
            result.put("class_loader", String.valueOf(currentLoader));
            String library = NativeSession.libraryPath();
            result.put("probe_library", library.substring(0, library.lastIndexOf('/') + 1)
                    + "libengine_probe.so");
            return result;
        } catch (JSONException error) { throw new IllegalStateException(error); }
    }
}

