package io.github.thedarkroot.qbot;

import android.annotation.TargetApi;
import android.app.Activity;
import android.graphics.Insets;
import android.os.Build;
import android.view.View;
import android.view.Window;
import android.view.WindowInsets;
import android.view.WindowInsetsController;
import android.window.OnBackInvokedCallback;
import android.window.OnBackInvokedDispatcher;

/** What newer Androids leave to the app: the room for the bars and the keyboard (15), and the back gesture (13). */
final class Edge {
    private Edge() { }

    /** Since Android 15 a window lies under the bars, the camera and the keyboard: keep what is in `v` clear of them. */
    static void fit(Window w, View v) {
        if (Build.VERSION.SDK_INT >= 35) Bars.fit(w, v);
    }

    /** Hides the bars for a film and brings them back; false where the older way has to be taken. */
    static boolean film(Window w, View v, boolean on) {
        if (Build.VERSION.SDK_INT < 35) return false;
        Bars.film(w, v, on);
        return true;
    }

    /** Newer Androids do not call onBackPressed any more. */
    static void back(Activity a) {
        if (Build.VERSION.SDK_INT >= 33) Back.hear(a);
    }

    @TargetApi(35)
    private static final class Bars {
        static void fit(Window w, final View v) {
            w.setNavigationBarContrastEnforced(false);   // the page's own colour goes on behind the buttons
            v.setOnApplyWindowInsetsListener(new View.OnApplyWindowInsetsListener() {
                @Override
                public WindowInsets onApplyWindowInsets(View x, WindowInsets in) {
                    Insets i = in.getInsets(WindowInsets.Type.ime() | (Boolean.TRUE.equals(x.getTag()) ? 0 : WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout()));
                    x.setPadding(i.left, i.top, i.right, i.bottom);
                    return WindowInsets.CONSUMED;
                }
            });
        }

        static void film(Window w, View v, boolean on) {
            WindowInsetsController c = w.getInsetsController();
            if (c != null && on) {
                c.setSystemBarsBehavior(WindowInsetsController.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE);
                c.hide(WindowInsets.Type.systemBars());
            } else if (c != null) {
                c.show(WindowInsets.Type.systemBars());
            }
            v.setTag(on);
            v.requestApplyInsets();
        }
    }

    @TargetApi(33)
    private static final class Back {
        static void hear(final Activity a) {
            a.getOnBackInvokedDispatcher().registerOnBackInvokedCallback(OnBackInvokedDispatcher.PRIORITY_DEFAULT, new OnBackInvokedCallback() {
                @Override
                @SuppressWarnings("deprecation")
                public void onBackInvoked() { a.onBackPressed(); }
            });
        }
    }
}
