package dev.nativeengine.fixture;

import android.os.SystemClock;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;

/** Bounded test barriers. They never touch notebook data and expire within 30 seconds. */
public final class AsyncFixture {
    static { System.loadLibrary("engine_fixture"); }
    private AsyncFixture() {}
    private static final class Gate {
        final CountDownLatch release = new CountDownLatch(1);
        final AtomicInteger entered = new AtomicInteger(), finished = new AtomicInteger(), interrupted = new AtomicInteger();
    }
    private static final Gate[] GATES = new Gate[32];
    static { for (int i = 0; i < GATES.length; i++) GATES[i] = new Gate(); }
    private static Gate gate(int id) {
        if (id < 0 || id >= GATES.length) throw new IllegalArgumentException("invalid gate");
        return GATES[id];
    }
    public static synchronized void reset(int id) {
        Gate old = gate(id);
        if (old.entered.get() != old.finished.get()) throw new IllegalStateException("gate is still active");
        GATES[id] = new Gate();
    }
    public static void release(int id) { gate(id).release.countDown(); }
    public static int state(int id) {
        Gate gate = gate(id);
        return gate.entered.get() | (gate.finished.get() << 8) | (gate.interrupted.get() << 16);
    }
    public static int waitForRelease(int id, boolean interruptible, int maximumMs) throws InterruptedException {
        if (maximumMs < 1 || maximumMs > 30000) throw new IllegalArgumentException("bounded wait required");
        Gate gate = gate(id); gate.entered.incrementAndGet();
        long end = SystemClock.elapsedRealtime() + maximumMs;
        try {
            while (true) {
                long left = end - SystemClock.elapsedRealtime();
                if (left <= 0) return -2000 - id;
                try { if (gate.release.await(left, TimeUnit.MILLISECONDS)) return 2000 + id; }
                catch (InterruptedException error) {
                    gate.interrupted.incrementAndGet();
                    if (interruptible) throw error;
                }
            }
        } finally { gate.finished.incrementAndGet(); }
    }
    public static String holdObject(int id, Object value, int maximumMs) {
        int returned = nativeGate(id, maximumMs);
        if (returned < 0) throw new IllegalStateException("native test gate timed out");
        return value.toString();
    }
    public static int throwAfterRelease(int id, int maximumMs) {
        nativeGate(id, maximumMs);
        throw new IllegalArgumentException("async-fixture-" + id);
    }
    public static native int nativeGate(int id, int maximumMs);
    public static native int nativeState(int id);
    public static native int nativeReset(int id);
    public static native int nativeRelease(int id);
}
