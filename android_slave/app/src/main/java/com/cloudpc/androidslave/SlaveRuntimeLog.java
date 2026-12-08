package com.cloudpc.androidslave;

import android.content.Context;
import org.json.JSONObject;
import java.io.*;
import java.nio.charset.StandardCharsets;

/** Metadata-only persistent diagnostics available even if CLDC never starts. */
final class SlaveRuntimeLog {
    private static File file;
    private static RuntimeLogFile storage;
    private static Context app;
    private static volatile boolean foreground;
    static synchronized void init(Context context) {
        File base = context.getExternalFilesDir(null);
        if (base == null) base = context.getFilesDir();
        File root = new File(base, "shared");
        root.mkdirs();
        app = context.getApplicationContext();
        File next = new File(root, "slave_runtime.log");
        if (!next.equals(file)) { file = next; storage = new RuntimeLogFile(file); }
    }
    static String redact(String text) {
        return text.replaceAll("[A-Za-z0-9+/]{43}=", "[REDACTED_KEY]")
            .replaceAll("(?im)(PrivateKey|PresharedKey)\\s*=.*", "$1=[REDACTED]");
    }
    static synchronized void record(String event, String detail, Throwable failure) {
        if (file == null) return;
        try {
            storage.prepare(System.currentTimeMillis());
            JSONObject item = new JSONObject().put("time_ms", System.currentTimeMillis())
                .put("elapsed_ms", android.os.SystemClock.elapsedRealtime())
                .put("version", BuildConfig.VERSION_NAME).put("pid", android.os.Process.myPid())
                .put("thread", Thread.currentThread().getName()).put("event", event)
                .put("detail", redact(detail));
            if (failure != null) {
                StringWriter stack = new StringWriter(); failure.printStackTrace(new PrintWriter(stack));
                item.put("exception", redact(stack.toString()));
            }
            try (FileOutputStream out = new FileOutputStream(file, true)) {
                out.write((item.toString() + "\n").getBytes(StandardCharsets.UTF_8));
            }
        } catch (Exception ex) { android.util.Log.e("CloudSlaveLog", "Cannot persist runtime log", ex); }
    }
    static synchronized String tail() throws IOException {
        if (file == null) return "暂无运行日志";
        storage.prepare(System.currentTimeMillis());
        String text = storage.tail(100);
        return text.isEmpty() ? "暂无运行日志" : text;
    }
    static void visibility(boolean visible) {
        foreground = visible;
        record("app_visibility", "foreground=" + visible, null);
        runtimeState("activity");
    }
    static void runtimeState(String reason) {
        Context context = app;
        if (context == null) return;
        try {
            android.os.PowerManager power = context.getSystemService(android.os.PowerManager.class);
            android.app.KeyguardManager keys = context.getSystemService(android.app.KeyguardManager.class);
            android.app.ActivityManager activity = context.getSystemService(android.app.ActivityManager.class);
            android.app.ActivityManager.RunningAppProcessInfo info = new android.app.ActivityManager.RunningAppProcessInfo();
            android.app.ActivityManager.getMyMemoryState(info);
            record("runtime_state", "reason=" + reason + " foreground=" + foreground
                + " interactive=" + power.isInteractive() + " locked=" + keys.isKeyguardLocked()
                + " power_save=" + power.isPowerSaveMode() + " device_idle=" + power.isDeviceIdleMode()
                + " battery_optimization_exempt=" + power.isIgnoringBatteryOptimizations(context.getPackageName())
                + " background_restricted=" + activity.isBackgroundRestricted()
                + " process_importance=" + info.importance, null);
        } catch (RuntimeException error) { record("runtime_state_failed", reason, error); }
    }
    static synchronized String path() { return file == null ? "" : file.getAbsolutePath(); }
}
