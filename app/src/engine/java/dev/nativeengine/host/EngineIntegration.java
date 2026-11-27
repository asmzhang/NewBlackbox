package dev.nativeengine.host;

import android.app.Application;
import android.content.Context;
import android.util.Log;
import dev.nativeengine.TargetRuntime;
import dev.nativeengine.ResidentRuntime;
import top.niunaijun.blackbox.BlackBoxCore;
import top.niunaijun.blackbox.app.configuration.AppLifecycleCallback;
import top.niunaijun.blackboxa.BuildConfig;

/** Optional host adapter; the native engine itself does not depend on Bcore. */
public final class EngineIntegration {
    private static boolean installed;
    private EngineIntegration() {}
    public static synchronized void install() {
        if (installed) return;
        ResidentRuntime.setHostIdentity(BlackBoxCore.getHostUid(), top.niunaijun.blackbox.core.NativeCore::getRealCallingUid);
        BlackBoxCore.get().addAppLifecycleCallback(new AppLifecycleCallback() {
            @Override public android.os.IBinder getEngineController() {
                return BuildConfig.DEBUG && BuildConfig.NATIVE_ENGINE_CONTROL ? ResidentRuntime.binder() : null;
            }
            @Override public void beforeCreateApplication(String pkg, String process,
                                                          Context context, int userId) {
                attach(context, pkg, process, userId, "before_create_application");
            }
            @Override public void beforeApplicationOnCreate(String pkg, String process,
                                                            Application app, int userId) {
                attach(app, pkg, process, userId, "before_application_on_create");
            }
            @Override public void afterApplicationOnCreate(String pkg, String process,
                                                           Application app, int userId) {
                attach(app, pkg, process, userId, "after_application_on_create");
            }
        });
        installed = true;
        Log.i("NativeEngineStage", "Engine lifecycle integration installed");
    }
    private static void attach(Context context, String pkg, String process, int userId, String phase) {
        if (context == null) {
            Log.e("NativeEngineStage", "Missing Context at " + phase);
            return;
        }
        TargetRuntime.attach(context, pkg, process, userId, phase, BuildConfig.NATIVE_ENGINE_PROBE,
                BuildConfig.DEBUG && BuildConfig.NATIVE_ENGINE_CONTROL);
    }
}

