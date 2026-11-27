package dev.nativeengine;

import android.util.Base64;
import java.nio.charset.StandardCharsets;
import org.json.JSONObject;

/** Connection-owned scripts and bounded event queue; all native operations use the Gum loop. */
final class InstrumentationSession implements AutoCloseable {
    private long handle;
    private final ClassLoader fixedLoader;
    private CallExecutor calls;
    InstrumentationSession() { this.fixedLoader = null; }
    InstrumentationSession(ClassLoader loader) { this.fixedLoader = loader; }

    private static final class Library {
        static { System.loadLibrary("engine_instrumentation"); }
        static void load() { }
    }

    static boolean available() { return BuildConfig.INSTRUMENTATION_ENABLED; }

    private long runtime() {
        if (!available()) throw new IllegalStateException("UNSUPPORTED: instrumentation was not built");
        if (handle == 0) {
            try { Library.load(); }
            catch (LinkageError failure) {
                throw new IllegalStateException("LOAD_FAILED: instrumentation library: " + failure, failure);
            }
            ClassLoader loader = fixedLoader != null ? fixedLoader : TargetRuntime.context().getClassLoader();
            calls = new CallExecutor(loader);
            handle = nativeCreate(loader, calls);
            if (handle == 0) throw new IllegalStateException("INVALID_STATE: cannot create instrumentation session");
        }
        return handle;
    }

    synchronized JSONObject load(JSONObject params) throws Exception {
        String text = params.getString("source");
        byte[] source = text.getBytes(StandardCharsets.UTF_8);
        String name = params.optString("name", "engine-script");
        if (source.length > 49152 || name.length() > 128 || name.indexOf(0) >= 0)
            throw new IllegalArgumentException("script source/name exceeds limit");
        if (text.indexOf(0) >= 0)
            throw new IllegalArgumentException("script source contains NUL");
        int id = nativeLoad(runtime(), name.getBytes(StandardCharsets.UTF_8), source);
        return new JSONObject().put("script_id", id).put("runtime", "QJS").put("version", "16.7.19");
    }

    synchronized JSONObject post(JSONObject params) throws Exception {
        JSONObject message = params.getJSONObject("message");
        byte[] encoded = message.toString().getBytes(StandardCharsets.UTF_8);
        byte[] binary = null;
        if (params.has("data_base64")) {
            String text = params.getString("data_base64");
            if (text.length() > 21848) throw new IllegalArgumentException("binary message exceeds limit");
            binary = Base64.decode(text, Base64.NO_WRAP);
            if (binary.length > 16384) throw new IllegalArgumentException("binary message exceeds limit");
        }
        if (encoded.length > 32768) throw new IllegalArgumentException("message exceeds limit");
        checkOpen();
        nativePost(handle, id(params), encoded, binary);
        return new JSONObject().put("posted", true);
    }

    synchronized JSONObject unload(JSONObject params) throws Exception {
        checkOpen();
        nativeUnload(handle, id(params));
        return new JSONObject().put("unloaded", true);
    }

    synchronized JSONObject poll(JSONObject params) throws Exception {
        int maximum = params.optInt("max_events", 8);
        if (maximum < 1 || maximum > 16) throw new IllegalArgumentException("max_events must be 1..16");
        return new JSONObject(new String(nativePoll(runtime(), maximum), StandardCharsets.UTF_8));
    }

    private static byte[] field(JSONObject params, String key, int maximum) throws Exception {
        Object raw = params.get(key);
        if (!(raw instanceof String)) throw new IllegalArgumentException(key + " must be a string");
        String text = (String) raw;
        byte[] bytes = text.getBytes(StandardCharsets.UTF_8);
        if (text.indexOf(0) >= 0 || bytes.length > maximum || bytes.length == 0)
            throw new IllegalArgumentException(key + " is empty, contains NUL or exceeds limit");
        return bytes;
    }

    private static int integer(JSONObject params, String key, int fallback, int minimum, int maximum) throws Exception {
        if (!params.has(key)) return fallback;
        Object raw = params.get(key);
        if (!(raw instanceof Integer) || (Integer) raw < minimum || (Integer) raw > maximum)
            throw new IllegalArgumentException(key + " must be an integer in range");
        return (Integer) raw;
    }

    private static JSONObject decode(byte[] bytes) throws Exception {
        return new JSONObject(new String(bytes, StandardCharsets.UTF_8));
    }

    synchronized JSONObject instances(JSONObject params) throws Exception {
        byte[] name = params.has("name") ? field(params, "name", 512) : new byte[0];
        int offset = integer(params, "offset", 0, 0, Integer.MAX_VALUE);
        int limit = integer(params, "limit", 64, 1, 128);
        return decode(nativeInstances(runtime(), name, offset, limit));
    }

    synchronized JSONObject bind(JSONObject params) throws Exception {
        byte[] instance = field(params, "instance_id", 128);
        return decode(nativeBind(runtime(), instance));
    }

    synchronized JSONObject resolve(JSONObject params) throws Exception {
        checkBindingState();
        int binding = integer(params, "binding", 0, 1, Integer.MAX_VALUE);
        if (binding == 0) throw new IllegalArgumentException("binding is required");
        return decode(nativeResolve(handle, binding, field(params, "symbol", 2048)));
    }

    synchronized JSONObject release(JSONObject params) throws Exception {
        checkBindingState();
        int binding = integer(params, "binding", 0, 1, Integer.MAX_VALUE);
        if (binding == 0) throw new IllegalArgumentException("binding is required");
        nativeRelease(handle, binding);
        return new JSONObject().put("released", true);
    }

    private void checkBindingState() {
        if (handle == 0) throw new IllegalStateException("STALE_BINDING: no instance binding in this session");
    }

    private static int id(JSONObject params) throws Exception {
        Object value = params.get("script_id");
        if (!(value instanceof Integer) || ((Integer) value) <= 0)
            throw new IllegalArgumentException("script_id must be a positive integer");
        return (Integer) value;
    }

    private void checkOpen() {
        if (handle == 0) throw new IllegalStateException("STALE_SCRIPT: no script in this session");
    }

    synchronized boolean enterTargetCall() {
        return handle != 0 && nativeEnterTargetCall();
    }

    synchronized void leaveTargetCall(boolean restore) {
        if (handle != 0) nativeLeaveTargetCall(restore);
    }

    synchronized CallExecutor calls() { runtime(); return calls; }
    synchronized JSONObject callList(String owner) throws Exception {
        return new JSONObject().put("calls", new org.json.JSONArray(calls().list(owner)))
            .put("executor", new JSONObject(calls.summary()).put("native_call_leases", nativeLeaseCount()));
    }
    synchronized JSONObject callStatus(String id, String owner) throws Exception {
        CallExecutor executor = calls();
        JSONObject result = new JSONObject(executor.describe(id, owner));
        String state = result.getString("state");
        if ("succeeded".equals(state)) {
            Object value = executor.result(id, owner);
            if (value instanceof Double && !Double.isFinite((Double) value)) result.put("value", String.valueOf(value)).put("nonfinite", true);
            else result.put("value", value == null ? JSONObject.NULL : value);
        } else if ("failed".equals(state)) {
            Throwable error = executor.failure(id, owner);
            result.put("error", new JSONObject().put("kind", "NATIVE_CALL_ERROR")
                .put("class_name", error.getClass().getName()).put("message", String.valueOf(error.getMessage())));
        }
        return result;
    }
    synchronized JSONObject cancelCall(String id, String owner) throws Exception { return new JSONObject(calls().cancel(id, owner)); }
    synchronized JSONObject releaseCall(String id, String owner) throws Exception {
        calls().forget(id, owner); return new JSONObject().put("released", true);
    }
    synchronized JSONObject standardEndpoint() throws Exception {
        if (!BuildConfig.STANDARD_GADGET) throw new IllegalStateException("UNSUPPORTED: standard transport not built");
        runtime();
        return new JSONObject(nativeStandardEndpoint());
    }
    static boolean beginWorkerCall() { return nativeEnterTargetCall(); }
    static void endWorkerCall(boolean restore) { nativeLeaveTargetCall(restore); }
    static void releaseWorkerLease(long lease) { nativeReleaseLease(lease); }

    synchronized JSONObject submitNative(JSONObject p, String owner) throws Exception {
        checkBindingState();
        JSONObject resolved = resolve(p);
        int binding = integer(p, "binding", 0, 1, Integer.MAX_VALUE);
        org.json.JSONArray input = p.getJSONArray("arguments");
        if (input.length() > 64) throw new IllegalArgumentException("at most 64 arguments");
        String result = p.getString("return");
        if (!java.util.Arrays.asList("void", "i32", "i64", "f32", "f64", "ptr").contains(result))
            throw new IllegalArgumentException("unsupported return ABI");
        String[] types = new String[input.length()]; Object[] values = new Object[input.length()];
        for (int i = 0; i < input.length(); i++) {
            JSONObject item = input.getJSONObject(i); types[i] = item.getString("type"); values[i] = item.get("value");
            if (!java.util.Arrays.asList("i32", "i64", "f32", "f64", "ptr", "cstr").contains(types[i]))
                throw new IllegalArgumentException("unsupported argument ABI");
            if ("ptr".equals(types[i]) && values[i] == JSONObject.NULL) values[i] = 0L;
            if ("cstr".equals(types[i])) {
                if (!(values[i] instanceof String) || ((String) values[i]).length() > 4096 || ((String) values[i]).indexOf(0) >= 0)
                    throw new IllegalArgumentException("bounded cstr without NUL required");
            } else if ("f32".equals(types[i]) || "f64".equals(types[i])) {
                if (!(values[i] instanceof Number) || !Double.isFinite(((Number) values[i]).doubleValue()))
                    throw new IllegalArgumentException("finite numeric argument required");
            } else {
                if (!(values[i] instanceof Integer || values[i] instanceof Long)) throw new IllegalArgumentException("integer argument required");
                if ("i32".equals(types[i]) && (((Number) values[i]).longValue() < Integer.MIN_VALUE || ((Number) values[i]).longValue() > Integer.MAX_VALUE))
                    throw new IllegalArgumentException("i32 out of range");
            }
        }
        long lease = nativeHoldLease(handle, binding);
        try {
            String id = calls.submitNative(owner, lease, Long.parseUnsignedLong(resolved.getString("address").substring(2), 16), result, types, values);
            return new JSONObject(calls.describe(id, owner)).put("resolved", resolved);
        } catch (Exception failure) { nativeReleaseLease(lease); throw failure; }
    }

    synchronized JSONObject submitNativeInstance(JSONObject p, String owner) throws Exception {
        // This binding is private to this submission. Only its independently held
        // call lease escapes; no script or client is ever given the transient ID.
        JSONObject binding = bind(new JSONObject().put("instance_id", p.getString("instance_id")));
        int id = binding.getInt("binding");
        try {
            JSONObject request = new JSONObject(p.toString()).put("binding", id);
            JSONObject result = submitNative(request, owner);
            result.getJSONObject("resolved").remove("binding");
            return result;
        } finally { releasePrivateBinding(id); }
    }

    // Only unpublished bindings owned by one resident task/submission. The
    // caller unloads that task's script (or acquires its call lease) first.
    synchronized void releasePrivateBinding(int binding) {
        checkBindingState();
        nativeReleasePrivate(handle, binding);
    }

    @Override public synchronized void close() {
        if (handle != 0) {
            calls.close();
            nativeClose(handle);
            handle = 0;
            calls = null;
        }
    }

    private static native long nativeCreate(ClassLoader loader, CallExecutor calls);
    private static native String nativeStandardEndpoint();
    private static native long nativeHoldLease(long handle, int binding);
    private static native void nativeReleaseLease(long lease);
    private static native int nativeLeaseCount();
    private static native void nativeReleasePrivate(long handle, int binding);
    private static native int nativeLoad(long handle, byte[] name, byte[] source);
    private static native void nativePost(long handle, int id, byte[] message, byte[] data);
    private static native void nativeUnload(long handle, int id);
    private static native byte[] nativePoll(long handle, int maximum);
    private static native void nativeClose(long handle);
    private static native boolean nativeEnterTargetCall();
    private static native void nativeLeaveTargetCall(boolean restore);
    private static native byte[] nativeInstances(long handle, byte[] name, int offset, int limit);
    private static native byte[] nativeBind(long handle, byte[] instance);
    private static native byte[] nativeResolve(long handle, int binding, byte[] symbol);
    private static native void nativeRelease(long handle, int binding);
}
