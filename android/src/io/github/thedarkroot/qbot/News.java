package io.github.thedarkroot.qbot;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.job.JobInfo;
import android.app.job.JobScheduler;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import java.io.IOException;
import org.json.JSONArray;
import org.json.JSONObject;

/** Alerts on the phone: the channels, how often qBot is asked, and showing what is new. */
final class News {
    static final int LIVE_ID = 1, SIGN_IN_ID = 2, TEST_ID = 3;
    private static final int JOB = 7;
    private static final long QUARTER_MS = 15 * 60 * 1000L;
    private static final Object ONE = new Object();

    private News() { }

    static NotificationManager manager(Context c) { return (NotificationManager) c.getSystemService(Context.NOTIFICATION_SERVICE); }

    static void channels(Context c) {
        NotificationManager m = manager(c);
        Object[][] all = {
                {"crit", R.string.ch_crit, NotificationManager.IMPORTANCE_HIGH}, {"tor", R.string.ch_tor, NotificationManager.IMPORTANCE_DEFAULT},
                {"sys", R.string.ch_sys, NotificationManager.IMPORTANCE_DEFAULT}, {"quiet", R.string.ch_quiet, NotificationManager.IMPORTANCE_LOW},
                {"live", R.string.ch_live, NotificationManager.IMPORTANCE_MIN}};
        for (Object[] x : all) {
            NotificationChannel ch = new NotificationChannel((String) x[0], c.getString((Integer) x[1]), (Integer) x[2]);
            if (x[0].equals("live")) ch.setShowBadge(false);
            m.createNotificationChannel(ch);
        }
    }

    /** Makes what runs in the background fit the setting. Safe to call at any time. */
    static void apply(Context c) {
        Conf conf = new Conf(c);
        channels(c);
        JobScheduler jobs = (JobScheduler) c.getSystemService(Context.JOB_SCHEDULER_SERVICE);
        boolean on = conf.mode() != Conf.OFF && conf.paired();
        if (!on) {
            jobs.cancel(JOB);
        } else if (jobs.getPendingJob(JOB) == null) {   // also in the live mode: it looks after the connection
            jobs.schedule(new JobInfo.Builder(JOB, new ComponentName(c, PollJob.class)).setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY)
                    .setPeriodic(QUARTER_MS).setPersisted(true).build());
        }
        Intent live = new Intent(c, LiveService.class);
        if (on && conf.mode() == Conf.LIVE) {
            try {
                c.startForegroundService(live);
            } catch (RuntimeException e) {   // not allowed from the background right now: the job tries again
                android.util.Log.w("qbot", "live connection could not be started", e);
            }
        } else {
            c.stopService(live);
        }
    }

    /** Asks once and shows what is new; false when no address answered. */
    static boolean fetch(Context c, int wait) throws Server.Gone {
        Conf conf = new Conf(c);
        if (!conf.paired()) throw new Server.Gone();
        String id = conf.id();
        try {
            JSONObject out = Server.news(c, conf, wait);
            JSONArray rows = out.optJSONArray("list");
            synchronized (ONE) {   // the job and the live connection may hear of the same alert
                for (int i = 0; rows != null && i < rows.length() && id.equals(conf.id()); i++) {
                    JSONObject row = rows.getJSONObject(i);
                    long number = row.getLong("id");
                    if (number <= conf.last()) continue;
                    conf.last(number);
                    if (!MainActivity.visible) show(c, row);   // the page has its own box for it
                }
            }
            if (conf.told()) {
                conf.told(false);
                manager(c).cancel(SIGN_IN_ID);
            }
            return true;
        } catch (Server.Gone e) {
            signIn(c, conf);
            throw e;
        } catch (IOException | org.json.JSONException e) {
            return false;
        }
    }

    private static void show(Context c, JSONObject row) {
        String text = row.optString("x"), page = row.optString("p");
        int cut = text.indexOf('\n');
        String title = cut < 0 ? text : text.substring(0, cut), body = cut < 0 ? "" : text.substring(cut + 1).trim();
        boolean crit = row.optBoolean("c");
        String channel = crit ? "crit" : row.optBoolean("q") ? "quiet" : page.matches("(tor-|list|asks|rss|cats|watch).*") ? "tor" : "sys";
        Notification.Builder b = new Notification.Builder(c, channel).setSmallIcon(R.drawable.badge).setColor(0xff6366f1).setContentTitle(title).setAutoCancel(true)
                .setContentIntent(open(c, page.isEmpty() ? "ntl" : page, 100 + (int) (row.optLong("id") % 100000))).setShowWhen(true).setWhen(row.optLong("t") * 1000);
        if (!body.isEmpty()) b.setContentText(body).setStyle(new Notification.BigTextStyle().bigText(body));
        manager(c).notify("n", (int) (row.optLong("id") % 1000000), b.build());
    }

    private static void signIn(Context c, Conf conf) {
        if (conf.told()) return;
        conf.told(true);
        manager(c).notify(SIGN_IN_ID, new Notification.Builder(c, "crit").setSmallIcon(R.drawable.badge).setColor(0xff6366f1).setContentTitle(c.getString(R.string.again))
                .setContentText(c.getString(R.string.again_text)).setStyle(new Notification.BigTextStyle().bigText(c.getString(R.string.again_text)))
                .setAutoCancel(true).setContentIntent(open(c, "", 1)).build());
    }

    static void test(Context c) {
        channels(c);
        manager(c).notify(TEST_ID, new Notification.Builder(c, "tor").setSmallIcon(R.drawable.badge).setColor(0xff6366f1).setContentTitle(c.getString(R.string.n_test))
                .setContentText(c.getString(R.string.n_test_text)).setAutoCancel(true).setContentIntent(open(c, "ntl", 3)).build());
    }

    static PendingIntent open(Context c, String page, int code) {
        Intent i = new Intent(c, MainActivity.class).setAction("qbot.open." + code).putExtra("go", page).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
        return PendingIntent.getActivity(c, code, i, PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
    }
}
