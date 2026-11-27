package dev.nativeengine;

import android.os.Process;
import android.os.SystemClock;
import java.lang.reflect.Constructor;
import java.lang.reflect.Executable;
import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Method;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.UUID;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import org.json.JSONArray;
import org.json.JSONObject;

/** Pure Java work bodies: never run target methods while holding the GumJS lock. */
public final class CallExecutor implements AutoCloseable {
    private static final AtomicInteger GLOBAL_JOBS = new AtomicInteger();
    private static final AtomicInteger THREADS = new AtomicInteger();
    private static final int PROCESS_LIMIT = 16;
    private final String namespace = UUID.randomUUID().toString();
    private final LinkedHashMap<String, Job> jobs = new LinkedHashMap<>();
    private final ThreadPoolExecutor pool;
    private boolean closed;
    private int sequence;

    public CallExecutor(ClassLoader loader) {
        pool = new ThreadPoolExecutor(2, 2, 5, TimeUnit.SECONDS, new ArrayBlockingQueue<>(8), runnable -> {
            Thread thread = new Thread(runnable, "engine-call-" + THREADS.incrementAndGet());
            thread.setDaemon(true);
            thread.setContextClassLoader(loader);
            return thread;
        }, new ThreadPoolExecutor.AbortPolicy());
        pool.allowCoreThreadTimeOut(true);
    }

    private interface Work { Object run() throws Throwable; default void release() {} }

    public synchronized String submitJava(String owner, Executable member, Object receiver, Object[] arguments) {
        if (member == null || arguments == null) throw new IllegalArgumentException("member/arguments required");
        Object[] copied = arguments.clone();
        return submit(owner, "java", new Work() {
            public Object run() throws Throwable {
                try {
                    return member instanceof Constructor ? ((Constructor<?>) member).newInstance(copied)
                            : ((Method) member).invoke(receiver, copied);
                } catch (InvocationTargetException error) { throw error.getCause(); }
            }
        });
    }

    synchronized String submitNative(String owner, long lease, long address, String result,
                                      String[] types, Object[] arguments) {
        return submit(owner, "native", new Work() {
            public Object run() {
                boolean restore = InstrumentationSession.beginWorkerCall();
                try (NativeSession nativeSession = new NativeSession()) {
                    return nativeSession.callResolved(address, result, types, arguments);
                } finally { InstrumentationSession.endWorkerCall(restore); }
            }
            public void release() { InstrumentationSession.releaseWorkerLease(lease); }
        });
    }

    private String submit(String owner, String kind, Work work) {
        if (owner == null || owner.isEmpty() || owner.length() > 160)
            throw new IllegalArgumentException("bounded call owner required");
        if (closed) throw new IllegalStateException("CALL_EXECUTOR_CLOSED: reconnect or recreate service");
        if (jobs.size() >= 32) throw new IllegalStateException("CALL_LIMIT: release completed calls (32 retained maximum)");
        if (GLOBAL_JOBS.incrementAndGet() > PROCESS_LIMIT) {
            GLOBAL_JOBS.decrementAndGet();
            throw new IllegalStateException("PROCESS_CALL_LIMIT: running and queued calls still own process slots");
        }
        Job job = new Job(namespace + ":" + (++sequence), owner, kind, work);
        jobs.put(job.id, job);
        try { pool.execute(job); }
        catch (RuntimeException error) {
            jobs.remove(job.id);
            GLOBAL_JOBS.decrementAndGet();
            throw new IllegalStateException("CALL_QUEUE_FULL: at most 2 running and 8 queued", error);
        }
        return job.id;
    }

    private Job job(String id, String owner) {
        Job job = jobs.get(id);
        if (job == null || !job.owner.equals(owner)) throw new IllegalStateException("STALE_CALL: call belongs to another owner or was released");
        return job;
    }

    public synchronized String state(String id, String owner) { return job(id, owner).state; }
    public synchronized Object result(String id, String owner) {
        Job job = job(id, owner);
        if (!job.terminal()) throw new IllegalStateException("CALL_PENDING: call has not returned");
        return job.result;
    }
    public synchronized Throwable failure(String id, String owner) { return job(id, owner).error; }
    public synchronized String describe(String id, String owner) { return job(id, owner).snapshot().toString(); }
    public synchronized String list(String owner) {
        JSONArray rows = new JSONArray();
        for (Job job : jobs.values()) if (owner == null || owner.equals(job.owner)) rows.put(job.snapshot());
        return rows.toString();
    }
    public synchronized String cancel(String id, String owner) {
        Job job = job(id, owner);
        if (job.terminal()) return job.snapshot().toString();
        job.cancelRequested = true;
        if (job.state.equals("queued") && pool.remove(job)) {
            job.state = "cancelled";
            job.finished = SystemClock.elapsedRealtime();
            job.releaseWork();
        } else if (job.thread != null) job.thread.interrupt();
        return job.snapshot().toString();
    }
    public synchronized void forget(String id, String owner) {
        Job job = job(id, owner);
        if (!job.terminal()) throw new IllegalStateException("CALL_BUSY: running call retains its arguments and result slot");
        jobs.remove(id);
    }
    public synchronized void detachOwner(String owner) {
        for (Job job : new ArrayList<>(jobs.values())) if (job.owner.equals(owner)) {
            cancel(job.id, owner);
            job.detached = true;
            if (job.terminal()) jobs.remove(job.id);
        }
    }
    public synchronized String summary() {
        try { return new JSONObject().put("retained", jobs.size()).put("closed", closed)
                .put("process_outstanding", GLOBAL_JOBS.get()).put("process_limit", PROCESS_LIMIT)
                .put("workers", 2).put("queue_limit", 8).put("result_limit", 32)
                .put("hard_cancel", false).put("crash_isolation", false).toString(); }
        catch (Exception error) { throw new IllegalStateException(error); }
    }
    @Override public synchronized void close() {
        if (closed) return;
        closed = true;
        for (Job job : new ArrayList<>(jobs.values())) {
            cancel(job.id, job.owner);
            job.detached = true;
            if (job.terminal()) jobs.remove(job.id);
        }
        pool.shutdown(); // Running bodies retain resources until actual return; no Thread.stop().
    }

    private final class Job implements Runnable {
        final String id, owner, kind;
        final long submitted = SystemClock.elapsedRealtime();
        Work work;
        String state = "queued";
        Thread thread;
        int tid;
        String threadName;
        long started, finished;
        boolean cancelRequested, detached, released;
        Object result;
        Throwable error;
        Job(String id, String owner, String kind, Work work) {
            this.id = id; this.owner = owner; this.kind = kind; this.work = work;
        }
        boolean terminal() { return state.equals("succeeded") || state.equals("failed") || state.equals("cancelled"); }
        void releaseWork() {
            if (released) return;
            released = true;
            try { work.release(); }
            finally { work = null; GLOBAL_JOBS.decrementAndGet(); }
        }
        JSONObject snapshot() {
            try {
                long now = SystemClock.elapsedRealtime();
                return new JSONObject().put("call_id", id).put("owner", owner).put("kind", kind).put("state", state)
                    .put("cancel_requested", cancelRequested).put("detached", detached)
                    .put("submitted_ms", submitted).put("started_ms", started).put("finished_ms", finished)
                    .put("elapsed_ms", (finished == 0 ? now : finished) - submitted).put("tid", tid)
                    .put("thread", threadName == null ? JSONObject.NULL : threadName)
                    .put("thread_state", thread == null ? JSONObject.NULL : thread.getState().name())
                    .put("resources_released", released);
            } catch (Exception failure) { throw new IllegalStateException(failure); }
        }
        public void run() {
            synchronized (CallExecutor.this) {
                if (cancelRequested) {
                    state = "cancelled"; finished = SystemClock.elapsedRealtime(); releaseWork();
                    if (closed || detached) jobs.remove(id);
                    return;
                }
                state = "running"; started = SystemClock.elapsedRealtime();
                thread = Thread.currentThread(); tid = Process.myTid(); threadName = thread.getName();
            }
            Object returned = null; Throwable failure = null;
            try { returned = work.run(); }
            catch (Throwable caught) { failure = caught; }
            synchronized (CallExecutor.this) {
                result = returned; error = failure;
                state = failure == null ? "succeeded" : (cancelRequested && failure instanceof InterruptedException ? "cancelled" : "failed");
                finished = SystemClock.elapsedRealtime(); thread = null;
                releaseWork();
                if (closed || detached) { result = null; error = null; jobs.remove(id); }
            }
        }
    }
}
