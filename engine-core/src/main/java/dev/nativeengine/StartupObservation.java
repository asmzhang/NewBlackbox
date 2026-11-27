package dev.nativeengine;

import android.content.Context;
import android.os.SystemClock;
import java.io.File;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.util.concurrent.FutureTask;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import org.json.JSONArray;
import org.json.JSONObject;

/** Explicit Debug-control startup profile, owned by the process rather than an RPC connection. */
final class StartupObservation {
    private static final Object LOCK = new Object();
    private static boolean checked;
    private static long generation;
    private static InstrumentationSession capture;
    private static int scriptId;
    private static JSONObject state = new JSONObject();
    private StartupObservation() { }

    static void prepare(Context context, String packageName, String phase) {
        if (!"before_create_application".equals(phase)) return;
        synchronized (LOCK) {
            if (checked) return;
            checked = true;
        }
        File file = new File(context.getFilesDir(), "nativeengine-startup.json");
        if (!file.isFile()) return;
        try {
            if (!InstrumentationSession.available()) throw new IllegalStateException("instrumentation not built");
            if (file.length() > 60000) throw new IllegalArgumentException("startup profile exceeds limit");
            JSONObject profile = new JSONObject(new String(Files.readAllBytes(file.toPath()), StandardCharsets.UTF_8));
            if (!packageName.equals(profile.getString("package"))) throw new IllegalArgumentException("startup package mismatch");
            int window = profile.getInt("window_ms");
            if (window < 1000 || window > 60000) throw new IllegalArgumentException("window_ms must be 1000..60000");
            String source = profile.getString("source");
            ClassLoader loader = context.getClassLoader();
            long started = SystemClock.elapsedRealtimeNanos();
            long deadline = started + TimeUnit.SECONDS.toNanos(5);
            final long token;
            synchronized (LOCK) {
                token = ++generation;
                state = new JSONObject().put("status", "loading").put("package", packageName)
                        .put("stage", phase).put("window_ms", window).put("preparation_pending", true)
                        .put("started_elapsed_nanos", started).put("gate_deadline_elapsed_nanos", deadline);
            }
            FutureTask<Void> task = new FutureTask<>(() -> {
                InstrumentationSession session = new InstrumentationSession(loader);
                boolean published = false;
                try {
                    int id = session.load(new JSONObject().put("name", "startup-observation")
                            .put("source", source)).getInt("script_id");
                    synchronized (LOCK) {
                        if (token == generation) {
                            long ready = SystemClock.elapsedRealtimeNanos();
                            if (ready <= deadline) {
                                capture = session;
                                scriptId = id;
                                state.put("status", "active").put("script_id", id)
                                        .put("ready_elapsed_nanos", ready).put("preparation_pending", false);
                                published = true;
                            } else cancelPending("timed_out");
                        }
                    }
                    if (published) {
                        Thread timer = new Thread(() -> {
                            try {
                                Thread.sleep(window);
                                synchronized (LOCK) { if (token == generation) stop(); }
                            } catch (Exception failure) { fail(token, failure); }
                        }, "engine-startup-timeout");
                        timer.setDaemon(true);
                        timer.start();
                    }
                } catch (Throwable failure) { fail(token, failure); }
                finally {
                    if (!published) {
                        try { session.close(); }
                        catch (Throwable failure) {
                            synchronized (LOCK) { put("cleanup_error", failure.toString()); }
                        }
                        synchronized (LOCK) { put("preparation_pending", false); }
                    }
                }
                return null;
            });
            Thread worker = new Thread(task, "engine-startup-prepare");
            worker.setDaemon(true);
            worker.start();
            // Bounds the App main-thread gate, not the native operation. A late result is closed.
            try { task.get(Math.max(1, deadline - SystemClock.elapsedRealtimeNanos()), TimeUnit.NANOSECONDS); }
            catch (TimeoutException failure) {
                synchronized (LOCK) {
                    if (token == generation && capture == null) cancelPending("timed_out");
                    put("gate_timed_out", true);
                }
            } catch (InterruptedException failure) {
                synchronized (LOCK) { if (token == generation) cancelPending("interrupted"); }
                Thread.currentThread().interrupt();
            }
            synchronized (LOCK) { put("gate_returned_elapsed_nanos", SystemClock.elapsedRealtimeNanos()); }
        } catch (Throwable failure) {
            synchronized (LOCK) { put("status", "failed"); put("error", failure.toString()); }
        }
    }

    // LOCK is always held by callers. Invalidates any worker or timer still using the old token.
    private static void cancelPending(String status) {
        generation++;
        put("status", status);
        put("cancelled_elapsed_nanos", SystemClock.elapsedRealtimeNanos());
    }

    private static void put(String key, Object value) {
        try { state.put(key, value); } catch (Exception ignored) { }
    }

    private static void fail(long token, Throwable failure) {
        synchronized (LOCK) {
            if (token != generation) return;
            put("status", "failed"); put("error", failure.toString());
        }
    }

    static JSONObject describe() throws Exception {
        synchronized (LOCK) {
            if (state.length() == 0) return new JSONObject().put("status", "not_configured");
            return new JSONObject(state.toString());
        }
    }

    static JSONObject poll(JSONObject params) throws Exception {
        int maximum = params.optInt("max_events", 8);
        if (maximum < 1 || maximum > 16) throw new IllegalArgumentException("max_events must be 1..16");
        synchronized (LOCK) {
            if (capture == null) return new JSONObject().put("events", new JSONArray())
                    .put("dropped_total", 0).put("remaining", 0).put("owner", "startup");
            return capture.poll(params).put("owner", "startup");
        }
    }

    static JSONObject stop() throws Exception {
        synchronized (LOCK) {
            cancelPending(state.optBoolean("disposed") ? "disposed" : "stopped");
            if (capture != null && scriptId != 0) {
                capture.unload(new JSONObject().put("script_id", scriptId));
                scriptId = 0;
            }
            put("stopped_elapsed_nanos", SystemClock.elapsedRealtimeNanos());
            return describe();
        }
    }

    static JSONObject dispose() throws Exception {
        synchronized (LOCK) {
            stop();
            if (capture != null) { capture.close(); capture = null; }
            put("status", "disposed"); put("disposed", true);
            return describe();
        }
    }
}
