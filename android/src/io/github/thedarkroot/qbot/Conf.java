package io.github.thedarkroot.qbot;

import android.content.Context;
import android.content.SharedPreferences;

/** What the app remembers. The key lives in the app's private storage and is left out of every backup. */
final class Conf {
    static final int OFF = 0, QUARTER = 1, LIVE = 2;
    private final SharedPreferences p;

    Conf(Context c) { p = c.getApplicationContext().getSharedPreferences("qbot", Context.MODE_PRIVATE); }

    String lan() { return p.getString("lan", ""); }
    String wan() { return p.getString("wan", ""); }
    boolean ready() { return !lan().isEmpty() || !wan().isEmpty(); }

    /** From the settings page: an address that was emptied there on purpose is not filled in again by the server. */
    void addresses(String lan, String wan) {
        boolean moved = !lan.equals(lan()) && !wan.equals(wan());   // both are new: another qBot
        SharedPreferences.Editor e = p.edit().putString("lan", lan).putString("wan", wan).putBoolean("own", true);
        if (moved) e.remove("id").remove("key").remove("last").remove("finger");
        e.apply();
    }

    void learn(String lan, String wan) {
        if (p.getBoolean("learned", false)) return;
        SharedPreferences.Editor e = p.edit();
        String l = Address.clean(lan), w = Address.clean(wan);
        if (lan().isEmpty() && Address.isHomeHost(Address.host(l))) e.putString("lan", l);
        if (wan().isEmpty() && w.startsWith("https://")) e.putString("wan", w);
        e.putBoolean("learned", true).apply();
    }

    String id() { return p.getString("id", ""); }
    String key() { return p.getString("key", ""); }
    boolean paired() { return !id().isEmpty() && key().length() == 64; }

    void pair(String id, String key, long last) {
        SharedPreferences.Editor e = p.edit();
        if (!id.equals(id())) e.putLong("last", last);
        e.putString("id", id).putString("key", key).putBoolean("told", false).apply();
    }

    void unpair() { p.edit().remove("id").remove("key").apply(); }

    /** The key behind the fingerprint reader, encrypted (Finger.java), and whose it is. */
    String finger() { return p.getString("finger", ""); }
    String fingerOf() { return finger().isEmpty() ? "" : p.getString("finger_of", ""); }
    void finger(String who, String shut) { p.edit().putString("finger_of", who).putString("finger", shut).apply(); }

    long last() { return p.getLong("last", 0); }
    void last(long n) { if (n > last()) p.edit().putLong("last", n).apply(); }

    /** A number that only grows, also when the phone's clock is set back. */
    synchronized long number() {
        synchronized (Conf.class) {
            long n = Math.max(p.getLong("number", 0) + 1, System.currentTimeMillis());
            p.edit().putLong("number", n).commit();
            return n;
        }
    }

    int mode() { return p.getInt("mode", QUARTER); }
    void mode(int m) { p.edit().putInt("mode", m).apply(); }

    boolean lock() { return p.getBoolean("lock", false); }
    void lock(boolean on) { p.edit().putBoolean("lock", on).apply(); }

    /** Whether something was done once already; from now on it was. */
    boolean once(String what) {
        boolean done = p.getBoolean("once_" + what, false);
        if (!done) p.edit().putBoolean("once_" + what, true).apply();
        return done;
    }

    boolean told() { return p.getBoolean("told", false); }
    void told(boolean on) { p.edit().putBoolean("told", on).apply(); }

    String color() { return p.getString("color", "#080c1c"); }
    void color(String c, boolean light) { p.edit().putString("color", c).putBoolean("light", light).apply(); }
    boolean light() { return p.getBoolean("light", false); }
}
