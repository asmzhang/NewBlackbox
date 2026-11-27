package dev.nativeengine.fixture;

import android.content.Context;
import android.os.Handler;
import android.os.Looper;
import java.io.File;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import org.json.JSONObject;

final class FixtureSampler {
    private final Context context;
    private final Handler handler = new Handler(Looper.getMainLooper());
    private boolean running;
    FixtureSampler(Context c) { context = c; }
    static JSONObject capture(Context c) throws Exception {
        JSONObject result = new JSONObject(); result.put("pid",android.os.Process.myPid()); result.put("java",Fixture.javaValue(41));
        result.put("native",Fixture.nativeAdd(20,22)); result.put("trace_result",Fixture.nativeTrace(10)); result.put("captured_at",System.currentTimeMillis());
        Files.write(new File(c.getFilesDir(),"instrumentation-sample.json").toPath(),result.toString().getBytes(StandardCharsets.UTF_8)); return result;
    }
    private final Runnable sample = new Runnable() {
        public void run() {
            if (!running) return;
            try { capture(context); } catch (Throwable error) { android.util.Log.e("NotebookSample","sample failed",error); }
            handler.postDelayed(this,500);
        }
    };
    void start() { stop(); if (context.getSharedPreferences("notebook-settings",Context.MODE_PRIVATE).getBoolean("sampling",true)) { running=true; handler.post(sample); } }
    void stop() { running=false; handler.removeCallbacks(sample); }
}
