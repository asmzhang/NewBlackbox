package dev.nativeengine;

import android.net.LocalServerSocket;
import android.net.LocalSocket;
import android.os.Process;
import android.util.Log;
import java.io.BufferedReader;
import java.io.BufferedWriter;
import java.io.IOException;
import java.io.InputStreamReader;
import java.io.OutputStreamWriter;
import java.nio.charset.StandardCharsets;
import java.util.UUID;
import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

/** Explicit debug endpoint: local Unix socket, accepting only adb shell/root peers. */
final class EngineControl {
    private static LocalServerSocket listener;
    private EngineControl() {}

    static synchronized String start() throws IOException {
        String name = "nativeengine." + Process.myPid();
        if (listener != null) return name;
        listener = new LocalServerSocket(name);
        Thread worker = new Thread(EngineControl::serve, "nativeengine-control");
        worker.setDaemon(true);
        worker.start();
        return name;
    }

    private static void serve() {
        for (;;) {
            try (LocalSocket socket = listener.accept()) {
                int uid = socket.getPeerCredentials().getUid();
                if (uid != 0 && uid != 2000) continue;
                socket.setSoTimeout(15000);
                handle(socket);
            } catch (Exception error) {
                Log.w("NativeEngineControl", "Client ended: " + error.getClass().getSimpleName());
            }
        }
    }

    private static String readLine(BufferedReader input) throws IOException {
        StringBuilder line = new StringBuilder();
        for (int ch; (ch = input.read()) != -1;) {
            if (ch == '\n') return line.toString();
            if (line.length() >= 65536) throw new IOException("request exceeds limit");
            if (ch != '\r') line.append((char) ch);
        }
        return line.length() == 0 ? null : line.toString();
    }

    private static JSONObject error(Object id, int code, String kind, String message) throws JSONException {
        return new JSONObject().put("jsonrpc", "2.0").put("id", id == null ? JSONObject.NULL : id)
                .put("error", new JSONObject().put("code", code).put("message", message)
                        .put("data", new JSONObject().put("kind", kind)));
    }

    private static void handle(LocalSocket socket) throws Exception {
        String sessionId = UUID.randomUUID().toString();
        long epoch = TargetRuntime.snapshot().optLong("context_epoch");
        try (NativeSession session = new NativeSession();
             InstrumentationSession instrumentation = new InstrumentationSession();
             BufferedReader input = new BufferedReader(new InputStreamReader(
                     socket.getInputStream(), StandardCharsets.UTF_8));
             BufferedWriter output = new BufferedWriter(new OutputStreamWriter(
                     socket.getOutputStream(), StandardCharsets.UTF_8))) {
            for (String line; (line = readLine(input)) != null;) {
                JSONObject response;
                JSONObject request;
                try { request = new JSONObject(line); }
                catch (JSONException malformed) {
                    response = error(null, -32700, "PARSE_ERROR", "Invalid JSON");
                    output.write(response.toString()); output.newLine(); output.flush();
                    continue;
                }
                Object id = request.opt("id");
                boolean valid = request.opt("jsonrpc") instanceof String
                        && "2.0".equals(request.optString("jsonrpc"))
                        && request.opt("method") instanceof String
                        && (!request.has("params") || request.opt("params") instanceof JSONObject)
                        && (id == null || id == JSONObject.NULL || id instanceof String
                            || id instanceof Integer || id instanceof Long);
                if (!valid) response = error(id, -32600, "INVALID_REQUEST", "Invalid request envelope");
                else {
                    try {
                        JSONObject p = request.optJSONObject("params");
                        if (p == null) p = new JSONObject();
                        Object result = dispatch(request.getString("method"), p, session, instrumentation, sessionId, epoch);
                        response = new JSONObject().put("jsonrpc", "2.0")
                                .put("id", id == null ? JSONObject.NULL : id)
                                .put("result", result == null ? JSONObject.NULL : result);
                    } catch (Exception failure) {
                        int code = failure instanceof Fault ? ((Fault) failure).code : -32000;
                        String kind = failure instanceof Fault ? ((Fault) failure).kind : "TARGET_ERROR";
                        if (failure instanceof JSONException || failure instanceof IllegalArgumentException) {
                            code = -32602; kind = "INVALID_PARAMS";
                        } else if (failure instanceof IllegalStateException && failure.getMessage() != null)
                            kind = failure.getMessage().split(":", 2)[0];
                        response = error(id, code, kind, String.valueOf(failure.getMessage()));
                    }
                    if (!request.has("id")) continue;
                }
                output.write(response.toString()); output.newLine(); output.flush();
            }
        }
    }

    private static Object dispatch(String method, JSONObject p, NativeSession session, InstrumentationSession instrumentation,
                                   String sessionId, long epoch) throws Exception {
        JSONObject state = TargetRuntime.snapshot();
        if ("engine.describe".equals(method)) {
            return state.put("session_id", sessionId).put("protocol", "jsonrpc-2.0").put("runtime_revision", 9)
                    .put("thread_model", "rpc-worker").put("capabilities", new JSONObject()
                            .put("native_call", true).put("class_resolution", true)
                            .put("java_hook", InstrumentationSession.available())
                            .put("native_hook", InstrumentationSession.available())
                            .put("block_trace", InstrumentationSession.available())
                            .put("script_runtime", InstrumentationSession.available() ? "GumJS-16.7.19-QJS" : JSONObject.NULL)
                            .put("event_poll", InstrumentationSession.available())
                            .put("module_instances", InstrumentationSession.available())
                            .put("bound_native_call", InstrumentationSession.available())
                            .put("async_call", InstrumentationSession.available())
                            .put("standard_frida_transport", BuildConfig.STANDARD_GADGET)
                            .put("resident_tasks", BuildConfig.STANDARD_GADGET)
                            .put("resident_native_call", BuildConfig.STANDARD_GADGET)
                            .put("resident_native_observer", BuildConfig.STANDARD_GADGET)
                            .put("resident_native_trace", BuildConfig.STANDARD_GADGET)
                            .put("resident_user_scripts", BuildConfig.STANDARD_GADGET)
                            .put("startup_observation", InstrumentationSession.available())
                            .put("notifications", true).put("batch", false)
                            .put("breakpoints", false).put("instruction_trace", false)
                            .put("arbitrary_memory", false).put("native_call_cancellation", false));
        }
        if ("runtime.describe".equals(method)) return state;
        if ("startup.describe".equals(method)) return StartupObservation.describe();
        if ("runtime.resolve_class".equals(method)) {
            Class<?> type = TargetRuntime.context().getClassLoader().loadClass(p.getString("class"));
            return new JSONObject().put("name", type.getName())
                    .put("class_loader", String.valueOf(type.getClassLoader()));
        }
        if (!("module.load".equals(method) || "module.unload".equals(method)
                || "call.native".equals(method) || "session.reset".equals(method)
                || "script.load".equals(method) || "script.post".equals(method)
                || "script.unload".equals(method) || "events.poll".equals(method)
                || "module.instances".equals(method) || "module.bind".equals(method)
                || "module.release".equals(method) || "symbol.resolve".equals(method)
                || "call.bound".equals(method) || "startup.events.poll".equals(method)
                || "call.submit".equals(method) || "call.status".equals(method) || "call.cancel".equals(method)
                || "call.release".equals(method) || "call.list".equals(method)
                || "startup.stop".equals(method) || "startup.dispose".equals(method)))
            throw new Fault(-32601, "UNSUPPORTED", "Unimplemented method: " + method);
        if (!sessionId.equals(p.optString("session_id")))
            throw new Fault(-32001, "STALE_SESSION", "Session belongs to another connection");
        if (epoch != state.optLong("context_epoch"))
            throw new Fault(-32002, "STALE_CONTEXT", "Target context changed; reconnect");
        if (!"after_application_on_create".equals(state.optString("phase")))
            throw new Fault(-32003, "INVALID_STATE", "Target initialization is not complete");
        switch (method) {
            case "call.submit": return instrumentation.submitNative(p, sessionId);
            case "call.list": return instrumentation.callList(sessionId);
            case "call.status": return instrumentation.callStatus(p.getString("call_id"), sessionId);
            case "call.cancel": return instrumentation.cancelCall(p.getString("call_id"), sessionId);
            case "call.release": return instrumentation.releaseCall(p.getString("call_id"), sessionId);
            case "startup.events.poll": return StartupObservation.poll(p);
            case "startup.stop": return StartupObservation.stop();
            case "startup.dispose": return StartupObservation.dispose();
            case "script.load": return instrumentation.load(p);
            case "script.post": return instrumentation.post(p);
            case "script.unload": return instrumentation.unload(p);
            case "events.poll": return instrumentation.poll(p);
            case "module.instances": return instrumentation.instances(p);
            case "module.bind": return instrumentation.bind(p);
            case "module.release": return instrumentation.release(p);
            case "symbol.resolve": return instrumentation.resolve(p);
            case "module.load":
                return new JSONObject().put("module", session.load(p.getString("path")));
            case "module.unload":
                session.unload(p.getLong("module"));
                return new JSONObject().put("unloaded", true);
            case "session.reset":
                instrumentation.close();
                session.reset();
                return new JSONObject().put("remaining_modules", session.moduleCount());
            case "call.native":
            case "call.bound":
                if (!"rpc".equals(p.optString("thread", "rpc")))
                    throw new Fault(-32004, "UNSUPPORTED", "Only the RPC worker is supported");
                JSONArray input = p.getJSONArray("arguments");
                if (input.length() > 64) throw new IllegalArgumentException("at most 64 arguments");
                String[] types = new String[input.length()];
                Object[] values = new Object[input.length()];
                for (int i = 0; i < input.length(); i++) {
                    JSONObject value = input.getJSONObject(i);
                    types[i] = value.getString("type");
                    values[i] = value.opt("value");
                    if (values[i] == JSONObject.NULL && "ptr".equals(types[i])) values[i] = 0L;
                }
                Object result;
                JSONObject resolved = "call.bound".equals(method) ? instrumentation.resolve(p) : null;
                boolean restore = instrumentation.enterTargetCall();
                try {
                    if (resolved == null) {
                        result = session.call(p.getLong("module"), p.getString("symbol"),
                                p.getString("return"), types, values);
                    } else {
                        long address = Long.parseUnsignedLong(resolved.getString("address").substring(2), 16);
                        result = session.callResolved(address, p.getString("return"), types, values);
                    }
                } finally { instrumentation.leaveTargetCall(restore); }
                JSONObject response = new JSONObject().put("value", result == null ? JSONObject.NULL : result);
                if (resolved != null) response.put("resolved", resolved);
                return response;
            default: throw new AssertionError(method);
        }
    }

    private static final class Fault extends RuntimeException {
        final int code;
        final String kind;
        Fault(int code, String kind, String message) { super(message); this.code = code; this.kind = kind; }
    }
}

