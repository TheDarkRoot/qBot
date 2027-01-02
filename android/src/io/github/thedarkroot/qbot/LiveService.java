package io.github.thedarkroot.qbot;

import android.app.Notification;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.net.ConnectivityManager;
import android.net.Network;
import android.os.Build;
import android.os.IBinder;
import android.os.PowerManager;

/** Holds a question open at qBot, which answers the moment something happens. */
public final class LiveService extends Service {
    static volatile boolean running;
    private static final int WAIT = 45;
    private final Object wake = new Object();
    private volatile boolean stop;
    private Thread loop;
    private ConnectivityManager.NetworkCallback nets;

    @Override
    public IBinder onBind(Intent i) { return null; }

    @Override
    public int onStartCommand(Intent i, int flags, int id) {
        News.channels(this);
        Notification n = new Notification.Builder(this, "live").setSmallIcon(R.drawable.badge).setColor(0xff6366f1).setContentTitle(getString(R.string.live_text))
                .setOngoing(true).setShowWhen(false).setContentIntent(News.open(this, "", 4)).build();
        // "special use": since Android 15 a "data sync" may run for six hours a day only and may not begin when the phone starts
        if (Build.VERSION.SDK_INT >= 34) startForeground(News.LIVE_ID, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE);
        else startForeground(News.LIVE_ID, n);
        Conf conf = new Conf(this);
        if (conf.mode() != Conf.LIVE || !conf.paired()) {
            stopSelf();
            return START_NOT_STICKY;
        }
        if (loop == null) begin();
        return START_STICKY;
    }

    private void begin() {
        running = true;
        nets = new ConnectivityManager.NetworkCallback() {
            @Override
            public void onAvailable(Network n) {
                synchronized (wake) { wake.notifyAll(); }
            }
        };
        ((ConnectivityManager) getSystemService(Context.CONNECTIVITY_SERVICE)).registerDefaultNetworkCallback(nets);
        loop = new Thread("qbot-live") {
            @Override
            public void run() { listen(); }
        };
        loop.start();
    }

    private void listen() {
        PowerManager.WakeLock lock = ((PowerManager) getSystemService(POWER_SERVICE)).newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "qbot:news");
        lock.setReferenceCounted(false);
        long pause = 15000;
        while (!stop) {
            long start = System.currentTimeMillis();
            boolean ok;
            try {
                ok = News.fetch(this, WAIT);
            } catch (Server.Gone e) {
                break;
            } catch (RuntimeException e) {
                android.util.Log.w("qbot", "alerts could not be fetched", e);
                ok = false;
            }
            lock.acquire(4000);   // enough for the alert to be shown before the phone sleeps again
            if (ok) {
                pause = 15000;
                if (System.currentTimeMillis() - start < 3000) rest(5000);   // qBot has too many of these questions open
            } else {
                rest(pause);
                pause = Math.min(pause * 2, 5 * 60 * 1000);
            }
        }
        if (!stop) stopSelf();
    }

    private void rest(long ms) {
        synchronized (wake) {
            try {
                if (!stop) wake.wait(ms);
            } catch (InterruptedException e) {
                stop = true;
            }
        }
    }

    @Override
    public void onDestroy() {
        stop = true;
        running = false;
        synchronized (wake) { wake.notifyAll(); }
        if (nets != null) ((ConnectivityManager) getSystemService(Context.CONNECTIVITY_SERVICE)).unregisterNetworkCallback(nets);
        loop = null;
        super.onDestroy();
    }
}
