package dev.nativeengine.fixture;

import android.app.Application;
import android.os.Process;
import android.util.Log;
import java.io.File;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import org.json.JSONObject;

public final class FixtureApplication extends Application {
    static volatile String report = "not started";
    @Override public void onCreate() {
        super.onCreate();
        JSONObject result = new JSONObject();
        try {
            int sum = Fixture.nativeAdd(40, 2);
            String text = Fixture.nativeRoundTrip("world");
            result.put("passed", sum == 42 && "hello, world".equals(text));
            result.put("sum", sum);
            result.put("round_trip", text);
            int trace = Fixture.nativeTrace(10);
            result.put("trace_result", trace);
            result.put("passed", result.getBoolean("passed") && trace == 45);
            result.put("package", getPackageName());
            result.put("pid", Process.myPid());
            result.put("uid", Process.myUid());
            result.put("class_loader", getClassLoader().toString());
            result.put("native_library_dir", getApplicationInfo().nativeLibraryDir);
            report = result.toString();
            Files.write(new File(getFilesDir(), "fixture-report.json").toPath(),
                    report.getBytes(StandardCharsets.UTF_8));
            Log.i("NativeEngineFixture", "FIXTURE_RESULT " + report);
        } catch (Throwable error) {
            report = "FIXTURE_FAILED " + error;
            Log.e("NativeEngineFixture", report, error);
        }
    }
}
