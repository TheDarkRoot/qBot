package io.github.thedarkroot.qbot;

import android.content.Context;
import android.os.Build;
import java.io.File;
import java.io.FileOutputStream;
import java.io.PrintWriter;
import java.io.StringWriter;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;

/** Keeps the last crash, so that somebody can send it from the settings page. It stays on the phone until then. */
final class Crash {
    private Crash() { }

    private static File file(Context c) { return new File(c.getFilesDir(), "crash.txt"); }

    static void watch(Context context) {
        final Context c = context.getApplicationContext();
        final Thread.UncaughtExceptionHandler before = Thread.getDefaultUncaughtExceptionHandler();
        if (before instanceof Keeper) return;
        Thread.setDefaultUncaughtExceptionHandler(new Keeper() {
            @Override
            public void uncaughtException(Thread t, Throwable e) {
                try (FileOutputStream out = new FileOutputStream(file(c))) {
                    StringWriter text = new StringWriter();
                    text.write("qBot app " + version(c) + ", Android " + Build.VERSION.RELEASE + " (" + Build.VERSION.SDK_INT + "), " + Build.MANUFACTURER + " " + Build.MODEL + ", " + t.getName() + "\n");
                    e.printStackTrace(new PrintWriter(text, true));
                    out.write(text.toString().replaceAll("https?://[^\\s\"')]+", "[address]").getBytes(StandardCharsets.UTF_8));
                } catch (Exception ignored) { }
                if (before != null) before.uncaughtException(t, e);
            }
        });
    }

    private interface Keeper extends Thread.UncaughtExceptionHandler { }

    static String read(Context c) {
        try {
            return file(c).exists() ? new String(Files.readAllBytes(file(c).toPath()), StandardCharsets.UTF_8) : "";
        } catch (Exception e) {
            return "";
        }
    }

    static void forget(Context c) {
        if (!file(c).delete()) android.util.Log.d("qbot", "nothing to delete");
    }

    static String version(Context c) {
        try {
            return c.getPackageManager().getPackageInfo(c.getPackageName(), 0).versionName;
        } catch (Exception e) {
            return "?";
        }
    }
}
