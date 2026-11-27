package dev.nativeengine;

import java.nio.charset.StandardCharsets;

/** A process-local native call session. Every returned handle belongs to this instance. */
public final class NativeSession implements AutoCloseable {
    static { System.loadLibrary("engine_jni"); }
    private long handle = nativeCreate();
    public static String libraryPath() { return nativeLibraryPath(); }

    private void checkOpen() {
        if (handle == 0) throw new IllegalStateException("INVALID_STATE: session is closed");
    }
    public synchronized long load(String absolutePath) {
        checkOpen();
        return nativeLoad(handle, absolutePath.getBytes(StandardCharsets.UTF_8));
    }
    public synchronized void unload(long module) { checkOpen(); nativeUnload(handle, module); }
    public synchronized Object call(long module, String symbol, String result,
                                    String[] types, Object... values) {
        return invoke(module, symbol.getBytes(StandardCharsets.UTF_8), 0, result, types, values);
    }
    /** Only the checked instance resolver calls this; no raw-address RPC is exposed. */
    synchronized Object callResolved(long address, String result, String[] types, Object... values) {
        if (address <= 0) throw new IllegalArgumentException("invalid resolved address");
        return invoke(0, null, address, result, types, values);
    }
    private Object invoke(long module, byte[] symbol, long address, String result,
                          String[] types, Object[] values) {
        checkOpen();
        if (types.length != values.length) throw new IllegalArgumentException("argument count mismatch");
        Object[] converted = values.clone();
        for (int i = 0; i < types.length; i++) {
            if ("cstr".equals(types[i])) {
                if (!(values[i] instanceof String)) throw new IllegalArgumentException("cstr requires String");
                converted[i] = ((String) values[i]).getBytes(StandardCharsets.UTF_8);
            } else if ("i32".equals(types[i]) || "i64".equals(types[i]) || "ptr".equals(types[i])) {
                if (!(values[i] instanceof Byte || values[i] instanceof Short ||
                      values[i] instanceof Integer || values[i] instanceof Long))
                    throw new IllegalArgumentException("integer type requires an integer Number");
            } else if (!(values[i] instanceof Number)) {
                throw new IllegalArgumentException("numeric argument required");
            }
        }
        return nativeCall(handle, module, symbol, address, result, types, converted);
    }
    public synchronized int moduleCount() { checkOpen(); return nativeModuleCount(handle); }
    public synchronized void reset() { checkOpen(); nativeReset(handle); }
    @Override public synchronized void close() {
        if (handle != 0) { nativeClose(handle); handle = 0; }
    }
    private static native long nativeCreate();
    private static native String nativeLibraryPath();
    private static native void nativeClose(long handle);
    private static native long nativeLoad(long handle, byte[] path);
    private static native void nativeUnload(long handle, long module);
    private static native Object nativeCall(long handle, long module, byte[] symbol, long address, String result,
                                            String[] types, Object[] values);
    private static native int nativeModuleCount(long handle);
    private static native void nativeReset(long handle);
}

