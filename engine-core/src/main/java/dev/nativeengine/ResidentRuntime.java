package dev.nativeengine;

import android.content.Context;
import android.os.Binder;
import android.os.IBinder;
import android.os.Parcel;
import android.os.Process;
import android.os.SystemClock;
import java.io.File;
import java.io.InputStream;
import java.io.ByteArrayOutputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.StandardCopyOption;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.UUID;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;
import org.json.JSONArray;
import org.json.JSONObject;

/** Target-owned analysis state. Phone Binder and remote Frida adapters share this object. */
public final class ResidentRuntime {
    public static final String DESCRIPTOR = "dev.nativeengine.ResidentRuntime";
    public static final int TRANSACTION = IBinder.FIRST_CALL_TRANSACTION;
    private static final Object LOCK = new Object();
    /**
     * Upper bound on how many entries we will even look at in the profile's
     * `scripts` list. This is a list-length guard, not a load promise: the
     * engine keeps exactly one live user script (Java hook ownership), so the
     * first entry that loads wins and the rest are recorded as "skipped".
     */
    private static final int MAX_DELIVERED_SCRIPT_ENTRIES = 8;
    private static final long MAX_DELIVERED_SCRIPT_BYTES = 49152;
    private static final String ID = UUID.randomUUID().toString();
    private static final LinkedHashMap<String, JSONObject> REQUESTS = new LinkedHashMap<>();
    private static final LinkedHashMap<String, JSONObject> TASKS = new LinkedHashMap<>();
    private static final ScheduledExecutorService WORK = Executors.newSingleThreadScheduledExecutor(r -> {
        Thread t = new Thread(r, "engine-resident"); t.setDaemon(true); return t;
    });
    private static volatile Context context;
    private static InstrumentationSession instrumentation;
    private static String status = "not_configured", lastError;
    private static String controller = "phone";
    private static long generation, renewed;
    private static int sequence, javaScript;
    private static JSONObject endpoint;
    private static long lastSave, droppedEvents;
    private static final JSONArray HISTORY = new JSONArray();
    /**
     * Outcome of the profile-driven script delivery (files/scripts/*.js).
     * The engine allows exactly one live user script, so the profile's list is
     * attempted in order and the losers are recorded as "skipped", not silently
     * dropped. Kept bounded; this is status metadata, never script content.
     */
    private static final JSONArray DELIVERY = new JSONArray();
    private static int hostUid = -1;
    private static java.util.function.IntSupplier callerUid = Binder::getCallingUid;

    private ResidentRuntime() {}
    public static void setHostIdentity(int uid, java.util.function.IntSupplier kernelCallerUid) { hostUid = uid; callerUid = kernelCallerUid; }

    static void prepare(Context target, String phase) {
        if (!BuildConfig.STANDARD_GADGET || !"after_application_on_create".equals(phase)) return;
        String targetProcess = TargetRuntime.processName();
        synchronized (LOCK) {
            if (!"not_configured".equals(status)) return;
            File profile = new File(target.getFilesDir(), "nativeengine-resident.json");
            if (!profile.isFile()) return;
            try {
                if (profile.length() > 32768) throw new IllegalArgumentException("resident profile exceeds limit");
                JSONObject config = new JSONObject(new String(Files.readAllBytes(profile.toPath()), StandardCharsets.UTF_8));
                if (!config.optBoolean("enabled") || !target.getPackageName().equals(config.getString("package"))) return;
                // This initial phone page selects the main process only. Do not let
                // secondary processes overwrite its endpoint/state file.
                if (!config.optString("process", target.getPackageName()).equals(targetProcess)) return;
                context = target; status = "starting";
                WORK.execute(() -> {
                    try {
                        instrumentation = new InstrumentationSession(target.getClassLoader());
                        endpoint = instrumentation.standardEndpoint();
                        synchronized (LOCK) { status = "active"; }
                        WORK.scheduleWithFixedDelay(ResidentRuntime::poll, 20, 50, TimeUnit.MILLISECONDS);
                        if (config.has("autostart")) {
                            JSONObject autostart = config.optJSONObject("autostart");
                            if (autostart == null) recordDelivery("*", "failed", "autostart must be an object");
                            else operation("phone", "task.start", autostart, null);
                        }
                        // A malformed `scripts` value must not take the whole
                        // runtime down: the engine still has to start so the
                        // operator can see the error and fix the profile.
                        if (config.has("scripts")) {
                            JSONArray scripts = config.optJSONArray("scripts");
                            if (scripts == null) recordDelivery("*", "failed", "scripts must be an array of file names");
                            else deliverScripts(scripts);
                        }
                        save();
                    } catch (Throwable error) { synchronized (LOCK) { status = "failed"; lastError = error.toString(); } save(); }
                });
            } catch (Throwable error) { status = "failed"; lastError = error.toString(); }
        }
    }

    /**
     * Delivers the profile's `scripts` list from files/scripts/ into the engine.
     *
     * This is the PC-free entry point: drop a .js into the app's private
     * files/scripts/ directory, list it in nativeengine-resident.json, and the
     * engine loads it at startup with no UI and no keyboard. The engine keeps
     * exactly one live user script (Java hook ownership), so entries after the
     * first successful load are reported as "skipped" with the engine's own
     * reason instead of being dropped silently.
     */
    private static void deliverScripts(JSONArray requested) {
        int limit = Math.min(requested.length(), MAX_DELIVERED_SCRIPT_ENTRIES);
        boolean loaded = false;
        for (int i = 0; i < limit; i++) {
            String name = "";
            try {
                Object raw = requested.opt(i);
                if (!(raw instanceof String)) throw new IllegalArgumentException("script entry must be a string");
                name = (String) raw;
                if (loaded) {
                    // Do not even try: the engine would reject it with
                    // SCRIPT_LIMIT, and a self-inflicted error is not evidence.
                    recordDelivery(name, "skipped", "SCRIPT_LIMIT: engine keeps one live user script");
                    continue;
                }
                File file = resolveDeliveredScript(name);
                String source = decodeDeliveredScript(file, name);
                JSONObject task = startScript("resident", new JSONObject().put("name", name).put("source", source));
                recordDelivery(name, "loaded", task.optString("task_id"));
                loaded = true;
            } catch (Throwable error) {
                recordDelivery(name, deliveryState(error), describeDeliveryError(error));
            }
        }
        if (requested.length() > limit)
            recordDelivery("*", "rejected", "at most " + MAX_DELIVERED_SCRIPT_ENTRIES + " script entries per resident profile");
    }

    /** Bare file name only: the delivery entry must not escape files/scripts/. */
    private static File resolveDeliveredScript(String name) {
        if (name.isEmpty() || name.length() > 128 || name.indexOf(0) >= 0
            || name.indexOf('/') >= 0 || name.indexOf('\\') >= 0 || name.equals(".") || name.equals(".."))
            throw new IllegalArgumentException("script name must be a bare file name in files/scripts");
        File file = new File(new File(context.getFilesDir(), "scripts"), name);
        if (!file.isFile()) throw new IllegalArgumentException("script not found: " + name);
        if (file.length() > MAX_DELIVERED_SCRIPT_BYTES)
            throw new IllegalArgumentException("script exceeds " + (MAX_DELIVERED_SCRIPT_BYTES / 1024) + " KiB: " + name);
        return file;
    }

    /** Strict UTF-8: a mojibake script would hook the wrong strings, so refuse it. */
    private static String decodeDeliveredScript(File file, String name) throws Exception {
        byte[] bytes = Files.readAllBytes(file.toPath());
        java.nio.charset.CharsetDecoder decoder = StandardCharsets.UTF_8.newDecoder()
            .onMalformedInput(java.nio.charset.CodingErrorAction.REPORT)
            .onUnmappableCharacter(java.nio.charset.CodingErrorAction.REPORT);
        String source = decoder.decode(java.nio.ByteBuffer.wrap(bytes)).toString();
        if (source.isEmpty()) throw new IllegalArgumentException("script is empty: " + name);
        if (source.indexOf(0) >= 0) throw new IllegalArgumentException("script contains NUL: " + name);
        return source;
    }

    /**
     * Engine rejections we expect when the profile asks for more than the engine
     * allows. The engine signals these as {@code CODE: message} in an
     * IllegalStateException, so classify on the leading code — matching the
     * substring anywhere in the text would flip a real failure to "skipped"
     * the moment a message happened to mention one of these words.
     */
    private static final java.util.Set<String> DELIVERY_SKIP_CODES =
        java.util.Set.of("SCRIPT_LIMIT", "JAVA_HOOK_CONFLICT", "TASK_LIMIT");

    private static String deliveryState(Throwable error) {
        String message = error.getMessage() == null ? "" : error.getMessage();
        int colon = message.indexOf(':');
        String code = (colon > 0 ? message.substring(0, colon) : message).trim();
        return DELIVERY_SKIP_CODES.contains(code) ? "skipped" : "failed";
    }

    /** Keep the class name for "failed" so a bug is distinguishable from a bad profile. */
    private static String describeDeliveryError(Throwable error) {
        String message = error.getMessage() == null ? "" : error.getMessage();
        return error.getClass().getSimpleName() + ": " + message;
    }

    private static void recordDelivery(String name, String state, String detail) {
        try {
            JSONObject item = new JSONObject().put("name", name).put("state", state);
            if (detail != null) item.put("detail", detail.length() > 200 ? detail.substring(0, 200) : detail);
            synchronized (LOCK) { DELIVERY.put(item); while (DELIVERY.length() > MAX_DELIVERED_SCRIPT_ENTRIES + 4) DELIVERY.remove(0); }
        } catch (Exception ignored) { }
    }

    private static String asset(String name) throws Exception {
        // The target's assets belong to its APK; use the host loader's Android context.
        try (InputStream input = context.createPackageContext("top.niunaijun.blackbox", Context.CONTEXT_IGNORE_SECURITY).getAssets().open(name)) {
            ByteArrayOutputStream output = new ByteArrayOutputStream(); byte[] buffer = new byte[8192];
            for (int n; (n = input.read(buffer)) != -1;) output.write(buffer, 0, n);
            return new String(output.toByteArray(), StandardCharsets.UTF_8);
        }
    }
    private static void expire() {
        if (!"phone".equals(controller) && SystemClock.elapsedRealtime() - renewed > 6000) {
            controller = "phone"; generation++;
        }
    }
    public static String snapshot() {
        JSONObject target = context == null ? null : TargetRuntime.snapshot();
        synchronized (LOCK) {
            expire();
            try {
                JSONArray tasks = new JSONArray(); int bindings = 0;
                for (JSONObject item : TASKS.values()) {
                    tasks.put(publicTask(item));
                    if (item.has("native_binding")) bindings++;
                }
                return new JSONObject().put("runtime_id", ID).put("pid", Process.myPid()).put("status", status)
                    .put("controller", controller).put("control_generation", generation)
                    .put("context", target == null ? JSONObject.NULL : target)
                    .put("tasks", tasks).put("error", lastError == null ? JSONObject.NULL : lastError)
                    .put("java_script_id", javaScript).put("requests_retained", REQUESTS.size())
                    .put("script_delivery", new JSONArray(DELIVERY.toString()))
                    .put("native_observer_bindings", bindings).put("events_dropped", droppedEvents)
                    .put("history", HISTORY).toString();
            } catch (Exception error) { throw new IllegalStateException(error); }
        }
    }
    public static String takeover(String actor, long expected) {
        synchronized (LOCK) {
            expire();
            if (!"active".equals(status)) throw new IllegalStateException("RESIDENT_NOT_READY");
            if (actor == null || !(actor.equals("phone") || actor.matches("pc-[a-zA-Z0-9-]{1,80}")))
                throw new IllegalArgumentException("invalid actor");
            if (expected != generation) throw new IllegalStateException("STALE_CONTROL: refresh before takeover");
            controller = actor; generation++; renewed = SystemClock.elapsedRealtime();
        }
        return snapshot();
    }
    public static boolean heartbeat(String actor, long expected) {
        synchronized (LOCK) {
            expire();
            if (!controller.equals(actor) || expected != generation) return false;
            renewed = SystemClock.elapsedRealtime(); return true;
        }
    }
    public static String relinquish(String actor, long expected) {
        synchronized (LOCK) {
            expire();
            if (controller.equals(actor) && expected == generation) { controller = "phone"; generation++; }
        }
        return snapshot();
    }
    public static String submit(String actor, long expected, String method, String json) {
        synchronized (LOCK) {
            expire();
            if (!"active".equals(status)) throw new IllegalStateException("RESIDENT_NOT_READY");
            boolean owns = controller.equals(actor) && expected == generation;
            if (!owns && !"task.logs".equals(method)) throw new IllegalStateException("CONTROL_REQUIRED: take over first");
            int maximum = "task.start".equals(method) ? 327680 : 24576;
            if (json == null || json.getBytes(StandardCharsets.UTF_8).length > maximum) throw new IllegalArgumentException("request exceeds limit");
            while (REQUESTS.size() >= 64) {
                String old = null;
                for (String key : REQUESTS.keySet()) if (!"pending".equals(REQUESTS.get(key).optString("state"))) { old = key; break; }
                if (old == null) throw new IllegalStateException("REQUEST_LIMIT");
                REQUESTS.remove(old);
            }
            String id = ID + ":r" + (++sequence);
            try { REQUESTS.put(id, new JSONObject().put("request_id", id).put("state", "pending")); }
            catch (Exception error) { throw new IllegalStateException(error); }
            if (owns) renewed = SystemClock.elapsedRealtime();
            WORK.execute(() -> {
                try { operation(actor, method, new JSONObject(json), id); }
                catch (Throwable error) { complete(id, null, error.toString()); }
            });
            return id;
        }
    }
    public static String response(String id) {
        synchronized (LOCK) {
            JSONObject result = REQUESTS.get(id);
            if (result == null) throw new IllegalStateException("STALE_REQUEST");
            return result.toString();
        }
    }
    public static void forget(String id) {
        synchronized (LOCK) {
            JSONObject result = REQUESTS.get(id);
            if (result == null) return;
            if ("pending".equals(result.optString("state"))) throw new IllegalStateException("REQUEST_PENDING");
            REQUESTS.remove(id);
        }
    }
    private static void complete(String id, Object value, String error) {
        if (id == null) return;
        synchronized (LOCK) {
            JSONObject item = REQUESTS.get(id); if (item == null) return;
            try {
                item.put("state", error == null ? "completed" : "failed");
                if (error == null) item.put("result", value == null ? JSONObject.NULL : value);
                else item.put("error", error);
            } catch (Exception failure) { lastError = failure.toString(); }
        }
    }
    /**
     * Binder RPC dispatcher (audit ★5: ResidentRuntime is a deliberate static
     * God singleton — one per process, so its ~20 static fields at :28-45 are
     * the engine's process state. Section map for cold readers:
     *   :28-45   static state          (identity, REQUESTS/TASKS registries, endpoint)
     *   :70      poll beat             (50ms WORK scheduler drains events)
     *   :188-253 operation()           (this method: ~10-op Binder dispatch)
     *   :254-322 managed-script assembly  (source strings mirror the PC twin
     *            tools/engine_session.py — the __engine*Spec protocol is
     *            documented in tools/protocol.py; keep both sides in sync)
     *   :480-530 poll event routing     (task terminal states -> REQUESTS)
     *   :531-541 save()/restore        (nativeengine-resident-state.json)
     *   :543-565 Binder.onTransact     (single transaction entry)
     * Do NOT split this class: the statics form one lifecycle and the audit
     * decision was section documentation, not a refactor.)
     */
    private static void operation(String actor, String method, JSONObject p, String request) throws Exception {
        if ("java".equals(method)) {
            if (javaScript == 0) {
                JSONObject spec = new JSONObject().put("task_id", "resident-java").put("namespace", ID);
                javaScript = instrumentation.load(new JSONObject().put("name", "resident-java")
                    .put("source", "const __engineJavaServiceSpec=" + spec + ";\n" + asset("java-service.js"))).getInt("script_id");
            }
            instrumentation.post(new JSONObject().put("script_id", javaScript).put("message", new JSONObject()
                .put("type", "engine-java-request").put("request_id", request).put("operation", p.getString("operation"))
                .put("params", p.optJSONObject("params") == null ? new JSONObject() : p.getJSONObject("params"))));
            return;
        }
        if ("modules".equals(method)) { complete(request, instrumentation.instances(p), null); return; }
        if ("call.submit".equals(method)) { complete(request, instrumentation.submitNativeInstance(p, ID), null); return; }
        if ("call.status".equals(method)) { complete(request, instrumentation.callStatus(p.getString("call_id"), ID), null); return; }
        if ("call.cancel".equals(method)) { complete(request, instrumentation.cancelCall(p.getString("call_id"), ID), null); return; }
        if ("call.release".equals(method)) { complete(request, instrumentation.releaseCall(p.getString("call_id"), ID), null); return; }
        if ("call.list".equals(method)) { complete(request, instrumentation.callList(ID), null); return; }
        if ("task.logs".equals(method)) { complete(request, scriptLogs(p), null); return; }
        if ("task.post".equals(method)) {
            JSONObject task;
            synchronized (LOCK) { task = TASKS.get(p.getString("task_id")); }
            if (task == null || !"script".equals(task.optString("kind")) || task.optInt("script_id") == 0)
                throw new IllegalStateException("STALE_SCRIPT");
            JSONObject message = new JSONObject(p.toString()).put("script_id", task.getInt("script_id"));
            complete(request, instrumentation.post(message), null); return;
        }
        if ("task.trace".equals(method)) {
            synchronized (LOCK) {
                JSONObject task = TASKS.get(p.getString("task_id"));
                if (task == null || !"native.trace".equals(task.optString("kind"))) throw new IllegalStateException("STALE_TRACE");
                JSONObject trace = new JSONObject(task.getJSONObject("trace").toString());
                JSONObject stopped = trace.getJSONObject("events").optJSONObject("scoped-trace-stopped");
                JSONArray samples = stopped == null ? new JSONArray() : stopped.getJSONArray("samples");
                int offset = bounded(p, "offset", 0, 0, samples.length());
                int limit = bounded(p, "limit", 32, 1, 32);
                int end = Math.min(samples.length(), offset + limit); JSONArray page = new JSONArray();
                for (int i = offset; i < end; i++) page.put(samples.get(i));
                if (stopped != null) stopped.put("samples", page);
                complete(request, trace.put("task_id", task.getString("task_id")).put("total_samples", samples.length())
                    .put("offset", offset).put("next_offset", end < samples.length() ? end : JSONObject.NULL), null);
            }
            return;
        }
        if ("task.start".equals(method)) {
            complete(request, startTask(actor, p), null); save(); return;
        }
        if ("task.stop".equals(method)) {
            JSONObject task;
            synchronized (LOCK) { task = TASKS.get(p.getString("task_id")); }
            if (task == null) throw new IllegalStateException("STALE_TASK");
            if ("script".equals(task.optString("kind"))) {
                synchronized (LOCK) { if (task.optInt("script_id") > 0) task.put("state", "stopping"); }
                cleanupTask(task);
                synchronized (LOCK) { if (!"failed".equals(task.optString("state"))) task.put("state", "stopped").put("reason", "unloaded"); }
                complete(request, publicTask(task), null); return;
            }
            if (task.optInt("script_id") > 0 && !task.optString("state").matches("stopped|completed|failed")) {
                synchronized (LOCK) { task.put("state", "stopping"); }
                instrumentation.post(new JSONObject().put("script_id", task.getInt("script_id"))
                    .put("message", new JSONObject().put("type", "engine-task-control").put("command", "stop")));
            }
            complete(request, publicTask(task), null); return;
        }
        throw new IllegalArgumentException("unknown resident operation: " + method);
    }

    private static int bounded(JSONObject p, String name, int fallback, int minimum, int maximum) throws Exception {
        if (!p.has(name)) return fallback;
        Object value = p.get(name);
        if (!(value instanceof Integer) || (Integer) value < minimum || (Integer) value > maximum)
            throw new IllegalArgumentException(name + " must be an integer in " + minimum + ".." + maximum);
        return (Integer) value;
    }
    private static JSONObject startTask(String actor, JSONObject p) throws Exception {
        String kind = p.getString("kind");
        if (kind.equals("script")) return startScript(actor, p);
        boolean tracing = kind.equals("native.trace");
        if (!kind.equals("java.observe") && !kind.equals("native.observe") && !tracing)
            throw new IllegalArgumentException("resident preset supports java.observe, native.observe or native.trace");
        int duration = bounded(p, "duration_ms", 60000, 100, 300000);
        int samples = bounded(p, "max_samples", tracing ? 32 : 256, 1, tracing ? 128 : 256);
        int blocks = tracing ? bounded(p, "max_blocks", 2048, 1, 8192) : 0;
        int millis = tracing ? bounded(p, "max_ms", 100, 1, 500) : 0;
        int calls = bounded(p, "max_calls", 100000, 1, 100000);
        JSONArray names = null;
        JSONObject spec;
        if (kind.equals("java.observe")) {
            spec = new JSONObject().put("class_name", p.getString("class_name")).put("method", p.getString("method"))
                .put("argument_types", p.getJSONArray("argument_types")).put("max_samples", samples).put("max_calls", calls);
        } else {
            names = tracing ? new JSONArray().put(p.get("symbol")) : p.getJSONArray("symbols");
            if (names.length() < 1 || names.length() > 32) throw new IllegalArgumentException("symbols must contain 1..32 explicit names");
            java.util.HashSet<String> unique = new java.util.HashSet<>();
            for (int i = 0; i < names.length(); i++) {
                Object value = names.get(i);
                if (!(value instanceof String) || ((String) value).isEmpty() || ((String) value).indexOf(0) >= 0
                    || ((String) value).getBytes(StandardCharsets.UTF_8).length > 2048 || !unique.add((String) value))
                    throw new IllegalArgumentException("symbols must be distinct bounded strings without NUL");
            }
            spec = new JSONObject().put("instance_id", p.getString("instance_id"));
        }
        reserveTaskSlot(kind);
        String id = ID + ":t" + UUID.randomUUID();
        JSONObject task = new JSONObject().put("task_id", id).put("script_id", 0).put("state", "starting")
            .put("started_by", actor).put("kind", kind).put("config", spec).put("received", 0)
            .put("observed_calls", 0).put("duration_ms", duration);
        if (tracing) task.put("trace", new JSONObject().put("events", new JSONObject()).put("claimed", false)
            .put("active", false).put("returned", false).put("cleanup_requested", false).put("script_unloaded", false));
        synchronized (LOCK) { TASKS.put(id, task); }
        try {
            String source = "const __engineManagedSpec=" + new JSONObject().put("task_id", id).put("duration_ms", duration) + ";\n" + asset("managed-task.js");
            if (kind.equals("java.observe")) {
                source += "\nconst __engineJavaSpec=" + spec + ";\n" + asset("managed-java-observer.js");
            } else {
                JSONObject bound = instrumentation.bind(new JSONObject().put("instance_id", spec.getString("instance_id")));
                int binding = bound.getInt("binding");
                synchronized (LOCK) { task.put("native_binding", binding); }
                JSONArray resolved = new JSONArray(); java.util.HashSet<String> addresses = new java.util.HashSet<>();
                for (int i = 0; i < names.length(); i++) {
                    JSONObject symbol = instrumentation.resolve(new JSONObject().put("binding", binding).put("symbol", names.getString(i)));
                    symbol.remove("binding");
                    if (!addresses.add(symbol.getString("address"))) throw new IllegalArgumentException("symbols alias the same function address");
                    resolved.put(symbol);
                }
                synchronized (LOCK) { spec.put("symbols", resolved).put("maxSamples", samples).put("maxCalls", calls); }
                if (tracing) {
                    JSONObject trace = new JSONObject().put("module", bound.getString("name")).put("symbol", names.getString(0))
                        .put("path_fragment", bound.getString("path")).put("max_blocks", blocks).put("max_samples", samples).put("max_ms", millis);
                    synchronized (LOCK) { spec.put("trace", trace); }
                    source = "const __engineTraceSinkSource=" + JSONObject.quote(asset("scoped-trace-sink.c")) + ";\n"
                        + asset("scoped-native-trace.js") + "\n" + source
                        + "\nconst __engineObserverTrace=new EngineScopedNativeTrace(" + trace + ");\n";
                }
                source += "\nconst __engineObserverSpec=" + spec + ";\n" + asset("native-observer.js") + "\n" + asset("managed-native-observer.js");
            }
            int script = instrumentation.load(new JSONObject().put("name", "resident-" + kind).put("source", source)).getInt("script_id");
            synchronized (LOCK) { task.put("script_id", script); return publicTask(task); }
        } catch (Exception error) {
            synchronized (LOCK) { task.put("state", "failed").put("error", error.toString()); }
            try { cleanupTask(task); } catch (Exception cleanup) { error.addSuppressed(cleanup); }
            throw error;
        }
    }
    private static void reserveTaskSlot(String kind) throws Exception {
        synchronized (LOCK) {
            int scripts = 0;
            // Frida 16.7.19 Java Bridge instances patch ART entrypoints directly.
            // Independent Java-hooking runtimes cannot safely restore those
            // shared patches out of order. Keep one user script, and exclude
            // the older Java observer while it is live (and vice versa).
            for (JSONObject existing : TASKS.values()) if (existing.optInt("script_id") > 0 || existing.optString("state").matches("starting|stopping")) {
                String live = existing.optString("kind");
                if ((kind.equals("script") && live.equals("java.observe")) || (kind.equals("java.observe") && live.equals("script")))
                    throw new IllegalStateException("JAVA_HOOK_CONFLICT: unload the existing script/Java observer before starting another Java-capable runtime");
            }
            for (JSONObject existing : TASKS.values()) if (kind.equals(existing.optString("kind")) &&
                (existing.optInt("script_id") > 0 || existing.has("native_binding") || existing.optString("state").matches("starting|running|stopping"))) {
                if (!kind.equals("script")) throw new IllegalStateException("TASK_BUSY: one resident observer per kind; stop and await cleanup first");
                scripts++;
            }
            if (scripts >= 1) throw new IllegalStateException("SCRIPT_LIMIT: unload the current user script first");
            if (TASKS.size() >= 16) {
                String old = null;
                for (String key : TASKS.keySet()) {
                    JSONObject item = TASKS.get(key);
                    if (item.optInt("script_id") == 0 && !item.has("native_binding") && item.optString("state").matches("stopped|completed|failed")) { old = key; break; }
                }
                if (old == null) throw new IllegalStateException("TASK_LIMIT");
                TASKS.remove(old);
            }
        }
    }
    private static JSONObject startScript(String actor, JSONObject p) throws Exception {
        Object input = p.get("source");
        if (!(input instanceof String)) throw new IllegalArgumentException("source must be a string");
        String source = (String) input, name = p.optString("name", "script.js");
        byte[] bytes = source.getBytes(StandardCharsets.UTF_8);
        if (source.isEmpty() || name.isEmpty()) throw new IllegalArgumentException("script/name empty");
        StringBuilder digest = new StringBuilder();
        for (byte value : java.security.MessageDigest.getInstance("SHA-256").digest(bytes)) digest.append(String.format(java.util.Locale.ROOT, "%02x", value & 255));
        reserveTaskSlot("script"); String id = ID + ":t" + UUID.randomUUID();
        JSONObject task = new JSONObject().put("task_id", id).put("script_id", 0).put("state", "starting").put("kind", "script")
            .put("started_by", actor).put("received", 0).put("observed_calls", 0)
            .put("config", new JSONObject().put("name", name).put("source_bytes", bytes.length).put("source_sha256", digest.toString()))
            .put("logs", new JSONArray()).put("log_bytes", 0).put("logs_dropped", 0);
        synchronized (LOCK) { TASKS.put(id, task); }
        try {
            int script = instrumentation.load(new JSONObject().put("name", name).put("source", source)).getInt("script_id");
            synchronized (LOCK) { task.put("script_id", script).put("last_script_id", script).put("state", "running"); return publicTask(task); }
        } catch (Exception error) {
            synchronized (LOCK) { task.put("state", "failed").put("error", error.toString()); }
            throw error;
        }
    }
    private static void cleanupTask(JSONObject task) throws Exception {
        int script = task.optInt("script_id");
        if (script > 0) {
            instrumentation.unload(new JSONObject().put("script_id", script));
            synchronized (LOCK) {
                task.put("script_id", 0);
                if (task.has("trace")) task.getJSONObject("trace").put("script_unloaded", true);
            }
        }
        int binding = task.optInt("native_binding");
        if (binding != 0) {
            instrumentation.releasePrivateBinding(binding);
            synchronized (LOCK) { task.remove("native_binding"); }
        }
    }
    private static void compactTracePayload(JSONObject payload) throws Exception {
        if (payload == null) return;
        if (payload.optJSONArray("samples") != null) {
            payload.put("sample_count", payload.getJSONArray("samples").length()); payload.remove("samples");
        }
        JSONObject outside = payload.optJSONObject("outside_diagnostics");
        if (outside != null && outside.optJSONArray("samples") != null) {
            outside.put("sample_count", outside.getJSONArray("samples").length()); outside.remove("samples");
        }
    }
    private static JSONObject publicTask(JSONObject task) throws Exception {
        // Select public fields before copying; logs can contain 128 KiB.
        ArrayList<String> keys = new ArrayList<>();
        java.util.Iterator<String> names = task.keys();
        while (names.hasNext()) {
            String name = names.next();
            switch (name) {
                case "logs": case "log_bytes": case "native_binding": case "last_script_id": case "last_evicted_sequence": break;
                default: keys.add(name);
            }
        }
        JSONObject copy = new JSONObject(task, keys.toArray(new String[0])).put("binding_held", task.has("native_binding"));
        JSONObject trace = copy.optJSONObject("trace");
        if (trace != null) {
            trace = new JSONObject(trace.toString()); copy.put("trace", trace);
            JSONObject events = trace.getJSONObject("events");
            java.util.Iterator<String> eventNames = events.keys();
            while (eventNames.hasNext()) compactTracePayload(events.getJSONObject(eventNames.next()));
        }
        return copy;
    }
    private static JSONObject publicEvent(JSONObject event) throws Exception {
        JSONObject copy = new JSONObject(event.toString());
        compactTracePayload(copy.getJSONObject("message").optJSONObject("payload"));
        if (copy.toString().getBytes(StandardCharsets.UTF_8).length > 4096) {
            JSONObject message = copy.getJSONObject("message");String raw = message.toString();
            copy.remove("data_base64");copy.put("message",new JSONObject().put("type",message.optString("type"))
                .put("preview",raw.substring(0,Math.min(raw.length(),512)))).put("truncated",true);
        }
        return copy;
    }
    private static JSONObject scriptLogs(JSONObject p) throws Exception {
        synchronized (LOCK) {
            JSONObject task = TASKS.get(p.getString("task_id"));
            if (task == null || !"script".equals(task.optString("kind"))) throw new IllegalStateException("STALE_SCRIPT");
            long after = p.optLong("after", 0);
            if (after < 0) throw new IllegalArgumentException("after must be nonnegative");
            int limit = bounded(p, "limit", 8, 1, 16), bytes = 0; JSONArray page = new JSONArray(), logs = task.getJSONArray("logs");
            long next = after; boolean more = false;
            for (int i = 0; i < logs.length(); i++) {
                JSONObject event = logs.getJSONObject(i); long sequence = event.getLong("sequence");
                if (sequence <= after) continue;
                int size = event.toString().getBytes(StandardCharsets.UTF_8).length;
                if (page.length() >= limit || bytes + size > 24576) { more = true; break; }
                page.put(new JSONObject(event.toString())); bytes += size; next = sequence;
            }
            long first = logs.length() == 0 ? 0 : logs.getJSONObject(0).getLong("sequence");
            return new JSONObject().put("task_id", task.getString("task_id")).put("events", page).put("next_after", next)
                .put("has_more", more).put("first_sequence", first).put("logs_dropped", task.getInt("logs_dropped"))
                .put("last_sequence", logs.length() == 0 ? 0 : logs.getJSONObject(logs.length() - 1).getLong("sequence"))
                .put("gap", after > 0 && after < task.optLong("last_evicted_sequence")).put("state", task.getString("state"));
        }
    }
    private static void appendScriptLog(JSONObject task, JSONObject event) throws Exception {
        JSONObject copy = new JSONObject(event.toString());
        int original = copy.toString().getBytes(StandardCharsets.UTF_8).length;
        if (original > 16384) {
            JSONObject message = copy.getJSONObject("message"); String raw = message.toString();
            copy.remove("data_base64");
            copy.put("message", new JSONObject().put("type", message.optString("type"))
                .put("preview", raw.substring(0, Math.min(raw.length(), 2048))))
                .put("truncated", true).put("original_bytes", original);
        }
        JSONArray logs = task.getJSONArray("logs"); int size = copy.toString().getBytes(StandardCharsets.UTF_8).length;
        int bytes = task.getInt("log_bytes");
        while (logs.length() >= 128 || bytes + size > 131072) {
            bytes -= logs.getJSONObject(0).toString().getBytes(StandardCharsets.UTF_8).length;
            task.put("last_evicted_sequence",logs.getJSONObject(0).getLong("sequence"));logs.remove(0);
            task.put("logs_dropped", task.getInt("logs_dropped") + 1);
        }
        logs.put(copy);task.put("log_bytes", bytes + size);
    }
    private static void poll() {
        try {
            JSONObject batch = instrumentation.poll(new JSONObject().put("max_events", 16));
            synchronized (LOCK) {
                expire();
                droppedEvents = batch.optLong("dropped_total");
                JSONArray events = batch.getJSONArray("events");
                for (int i = 0; i < events.length(); i++) {
                    JSONObject event = events.getJSONObject(i), message = event.getJSONObject("message");
                    boolean scriptEvent = false;
                    JSONObject p = message.optJSONObject("payload");
                    if (event.getInt("script_id") == javaScript && p != null && "engine-java-response".equals(p.optString("event"))) {
                        complete(p.getString("request_id"), p.opt("result"), p.has("error") ? p.get("error").toString() : null);
                    }
                    for (JSONObject task : TASKS.values()) if ((task.optInt("script_id") > 0 ? task.optInt("script_id") : task.optInt("last_script_id")) == event.getInt("script_id")) {
                        task.put("received", task.getInt("received") + 1);
                        if ("script".equals(task.optString("kind"))) {
                            scriptEvent = true;
                            appendScriptLog(task, event);
                            continue; // Raw send()/error messages are data, never lifecycle commands.
                        }
                        if (p != null && ("native-enter".equals(p.optString("event")) || "java-enter".equals(p.optString("event"))))
                            task.put("observed_calls", task.getInt("observed_calls") + 1);
                        if ("error".equals(message.optString("type"))) task.put("state", "failed").put("error", message);
                        if (task.has("trace") && p != null && p.optString("event").startsWith("scoped-trace-")) {
                            JSONObject trace = task.getJSONObject("trace"); String name = p.getString("event");
                            trace.getJSONObject("events").put(name, new JSONObject(p.toString()));
                            if (name.equals("scoped-trace-enter")) trace.put("claimed", true).put("active", true);
                            if (name.equals("scoped-trace-stopped")) trace.put("active", false);
                            if (name.equals("scoped-trace-return")) trace.put("returned", true);
                            if (name.equals("scoped-trace-cleaned")) trace.put("cleanup_requested", true);
                        }
                        if (p != null && "engine-task-state".equals(p.optString("event")) && task.getString("task_id").equals(p.optString("engine_task"))) {
                            JSONObject details = p.optJSONObject("details");
                            if (task.has("trace") && details != null) details.remove("trace");
                            task.put("state", p.getString("state")).put("details", details);
                            if (!"status".equals(p.optString("reason"))) task.put("reason", p.optString("reason"));
                        }
                    }
                    if (!scriptEvent) HISTORY.put(publicEvent(event));
                    if (HISTORY.length() > 16) HISTORY.remove(0);
                }
            }
            for (JSONObject task : new ArrayList<>(TASKS.values())) {
                if ((task.optInt("script_id") > 0 || task.has("native_binding")) && task.optString("state").matches("stopped|completed|failed")) {
                    cleanupTask(task);
                }
            }
            if (SystemClock.elapsedRealtime() - lastSave >= 500) save();
        } catch (Throwable error) { synchronized (LOCK) { lastError = error.toString(); } }
    }
    private static void save() {
        if (context == null) return;
        try {
            lastSave = SystemClock.elapsedRealtime();
            JSONObject report = new JSONObject(snapshot());
            report.put("endpoint", endpoint == null ? JSONObject.NULL : endpoint);
            File temporary = new File(context.getFilesDir(), "nativeengine-resident-state.json.tmp");
            Files.write(temporary.toPath(), report.toString().getBytes(StandardCharsets.UTF_8));
            Files.move(temporary.toPath(), new File(context.getFilesDir(), "nativeengine-resident-state.json").toPath(), StandardCopyOption.REPLACE_EXISTING);
        } catch (Throwable error) { synchronized (LOCK) { lastError = error.toString(); } }
    }
    public static IBinder binder() { return BINDER; }
    private static final Binder BINDER = new Binder() {
        @Override protected boolean onTransact(int code, Parcel data, Parcel reply, int flags) {
            if (code != TRANSACTION) return false;
            data.enforceInterface(DESCRIPTOR);
            // Same host UID only; virtual java_uid is not the kernel Binder UID.
            if (hostUid < 0 || callerUid.getAsInt() != hostUid) throw new SecurityException("host UID required");
            try {
                String method = data.readString(), payload = data.readString(); JSONObject p = new JSONObject(payload);
                String result;
                switch (method) {
                    case "snapshot": result = snapshot(); break;
                    case "initialize": prepare(TargetRuntime.context(), "after_application_on_create"); result = snapshot(); break;
                    case "takeover": result = takeover("phone", p.getLong("generation")); break;
                    case "submit": result = new JSONObject().put("request_id", submit("phone", p.getLong("generation"), p.getString("method"), p.getJSONObject("params").toString())).toString(); break;
                    case "response": result = response(p.getString("request_id")); break;
                    case "forget": forget(p.getString("request_id")); result = "{}"; break;
                    default: throw new IllegalArgumentException("unknown phone operation");
                }
                reply.writeNoException(); reply.writeString(result);
            } catch (Exception error) { reply.writeException(error); }
            return true;
        }
    };
}
