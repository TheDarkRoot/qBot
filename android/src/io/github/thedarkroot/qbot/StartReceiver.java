package io.github.thedarkroot.qbot;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

/** After the phone or the app was started anew. */
public final class StartReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context c, Intent i) {
        String what = i.getAction();
        if (Intent.ACTION_BOOT_COMPLETED.equals(what) || Intent.ACTION_MY_PACKAGE_REPLACED.equals(what)) News.apply(c);
    }
}
