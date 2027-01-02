package io.github.thedarkroot.qbot;

import android.Manifest;
import android.app.Activity;
import android.app.KeyguardManager;
import android.content.ActivityNotFoundException;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.PowerManager;
import android.provider.Settings;
import android.text.InputType;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.webkit.WebStorage;
import android.webkit.WebView;
import android.widget.Button;
import android.widget.CompoundButton;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.RadioButton;
import android.widget.RadioGroup;
import android.widget.ScrollView;
import android.widget.Switch;
import android.widget.TextView;
import android.widget.Toast;
import java.io.IOException;

/** The app's own settings, and the first page somebody sees: where is your qBot? */
public final class SettingsActivity extends Activity {
    private Conf conf;
    private LinearLayout page;
    private EditText lan, wan;
    private TextView said;
    private Button save, find;
    private boolean first;

    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        Crash.watch(this);
        conf = new Conf(this);
        first = !conf.ready();
        Edge.back(this);
        draw();
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (!first) draw();   // a permission may have been given meanwhile
    }

    private void draw() {
        String l = lan == null ? conf.lan() : lan.getText().toString(), w = wan == null ? conf.wan() : wan.getText().toString();
        page = new LinearLayout(this);
        page.setOrientation(LinearLayout.VERTICAL);
        int side = Look.dp(this, 18);
        page.setPadding(side, Look.dp(this, first ? 34 : 18), side, Look.dp(this, 34));
        if (first) {
            page.addView(Look.logo(this, 84));
            TextView t = Look.text(this, getString(R.string.setup_title), 24, true);
            t.setGravity(Gravity.CENTER);
            page.addView(t, Look.row(this, 16));
            TextView d = Look.text(this, getString(R.string.setup_text), 15, false);
            d.setGravity(Gravity.CENTER);
            page.addView(d, Look.row(this, 8));
        } else {
            page.addView(Look.text(this, getString(R.string.settings), 25, true));
        }
        addresses(l, w);
        if (!first) {
            notifications();
            others();
        }
        FrameLayout middle = new FrameLayout(this);   // on a tablet the page does not become wider than it can be read
        int wide = getResources().getDisplayMetrics().widthPixels, most = Look.dp(this, 620);
        FrameLayout.LayoutParams p = new FrameLayout.LayoutParams(Math.min(wide, most), ViewGroup.LayoutParams.WRAP_CONTENT, Gravity.CENTER_HORIZONTAL);
        middle.addView(page, p);
        ScrollView scroll = new ScrollView(this);
        scroll.setBackgroundColor(getColor(R.color.back));
        scroll.setFillViewport(true);
        scroll.addView(middle);
        setContentView(scroll);
        Edge.fit(getWindow(), scroll);
    }

    private LinearLayout card(String title) {
        if (title != null) page.addView(Look.text(this, title, 17, true), Look.row(this, 26));
        LinearLayout c = new LinearLayout(this);
        c.setOrientation(LinearLayout.VERTICAL);
        int in = Look.dp(this, 16);
        c.setPadding(in, in, in, in);
        c.setBackground(Look.box(this, getColor(R.color.card), getColor(R.color.line), 22));
        page.addView(c, Look.row(this, 10));
        return c;
    }

    // ---- addresses ----

    private EditText field(LinearLayout c, int label, int hint, int note, String value, int top) {
        TextView name = Look.text(this, getString(label), 15, true);
        c.addView(name, Look.row(this, top));
        EditText e = new EditText(this);
        e.setId(View.generateViewId());
        name.setLabelFor(e.getId());
        e.setSingleLine();
        e.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
        e.setHint(hint);
        e.setText(value);
        e.setTextSize(16);
        e.setTextColor(getColor(R.color.text));
        e.setHintTextColor(getColor(R.color.hint));
        e.setTextDirection(View.TEXT_DIRECTION_LTR);
        e.setMinHeight(Look.dp(this, 50));
        e.setPadding(Look.dp(this, 14), 0, Look.dp(this, 14), 0);
        e.setBackground(Look.box(this, getColor(R.color.card2), getColor(R.color.line), 14));
        c.addView(e, Look.row(this, 7));
        c.addView(Look.text(this, getString(note), 13, false), Look.row(this, 6));
        return e;
    }

    private void addresses(String l, String w) {
        LinearLayout c = card(first ? null : getString(R.string.addresses));
        lan = field(c, R.string.lan, R.string.lan_hint, R.string.lan_note, l, 0);
        find = Look.button(this, getString(R.string.find), false, new View.OnClickListener() {
            @Override
            public void onClick(View v) { search(); }
        });
        c.addView(find, Look.row(this, 10));
        wan = field(c, R.string.wan, R.string.wan_hint, R.string.wan_note, w, 20);
        said = Look.text(this, "", 14, false);
        said.setVisibility(View.GONE);
        said.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        c.addView(said, Look.row(this, 12));
        save = Look.button(this, getString(R.string.save), true, new View.OnClickListener() {
            @Override
            public void onClick(View v) { check(); }
        });
        c.addView(save, Look.row(this, 16));
    }

    private void say(String text, boolean bad) {
        said.setText(text);
        said.setTextColor(getColor(bad ? R.color.bad : R.color.muted));
        said.setVisibility(View.VISIBLE);
    }

    private void busy(boolean on) {
        for (Button b : new Button[] {save, find}) {
            b.setEnabled(!on);
            b.setAlpha(on ? .55f : 1f);
        }
    }

    private void search() {
        busy(true);
        say(getString(R.string.finding), false);
        new Thread("qbot-find") {
            @Override
            public void run() {
                final String got = Server.find(SettingsActivity.this);
                runOnUiThread(new Runnable() {
                    @Override
                    public void run() {
                        busy(false);
                        if (got.isEmpty()) {
                            say(getString(R.string.not_found), true);
                        } else {
                            lan.setText(got);
                            say(getString(R.string.found, got), false);
                        }
                    }
                });
            }
        }.start();
    }

    /** Both addresses are tried; only one that answers now is needed, because nobody is at home and away at once. */
    private void check() {
        final String l = Address.clean(lan.getText().toString()), w = Address.clean(wan.getText().toString());
        if (l.isEmpty() != lan.getText().toString().trim().isEmpty() || !l.isEmpty() && !Address.isHomeHost(Address.host(l))) {
            say(getString(R.string.need_home), true);
            return;
        }
        if (w.isEmpty() != wan.getText().toString().trim().isEmpty() || !w.isEmpty() && !w.startsWith("https://")) {
            say(getString(R.string.need_https), true);
            return;
        }
        if (l.isEmpty() && w.isEmpty()) {
            say(getString(R.string.need_one), true);
            return;
        }
        busy(true);
        say(getString(R.string.testing), false);
        new Thread("qbot-check") {
            @Override
            public void run() {
                String good = "", why = "";
                for (String a : new String[] {l, w}) {
                    if (a.isEmpty()) continue;
                    try {
                        if (Server.isQbot(a, 9000)) good = a;
                        else why = getString(R.string.not_qbot, a);
                    } catch (IOException e) {
                        why = getString(R.string.no_answer, a);
                    }
                }
                final boolean ok = !good.isEmpty();
                final String text = why;
                runOnUiThread(new Runnable() {
                    @Override
                    public void run() {
                        busy(false);
                        if (!ok) {
                            say(text, true);
                            return;
                        }
                        conf.addresses(l, w);
                        News.apply(SettingsActivity.this);
                        if (!text.isEmpty()) Toast.makeText(SettingsActivity.this, text, Toast.LENGTH_LONG).show();
                        finish();
                    }
                });
            }
        }.start();
    }

    @Override
    @SuppressWarnings("deprecation")
    public void onBackPressed() {
        if (first) finishAffinity();   // without an address there is nothing to go back to
        else super.onBackPressed();
    }

    // ---- notifications ----

    private void notifications() {
        LinearLayout c = card(getString(R.string.notifications));
        if (!News.manager(this).areNotificationsEnabled()) {
            c.addView(Look.text(this, getString(R.string.n_denied), 14, false));
            c.addView(Look.button(this, getString(R.string.n_allow), true, new View.OnClickListener() {
                @Override
                public void onClick(View v) {
                    if (Build.VERSION.SDK_INT >= 33 && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED && !conf.once("notes2")) requestPermissions(new String[] {Manifest.permission.POST_NOTIFICATIONS}, 1);
                    else system();
                }
            }), Look.row(this, 12));
            return;
        }
        final RadioGroup g = new RadioGroup(this);
        int[][] all = {{Conf.LIVE, R.string.n_live, R.string.n_live_note}, {Conf.QUARTER, R.string.n_15, R.string.n_15_note}, {Conf.OFF, R.string.n_off, 0}};
        for (int[] x : all) {
            RadioButton b = new RadioButton(this);
            b.setId(100 + x[0]);
            b.setText(x[1]);
            b.setTextSize(16);
            b.setTextColor(getColor(R.color.text));
            b.setMinHeight(Look.dp(this, 46));
            g.addView(b, new RadioGroup.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
            if (x[2] != 0) {
                TextView n = Look.text(this, getString(x[2]), 13, false);
                n.setPaddingRelative(Look.dp(this, 33), 0, 0, Look.dp(this, 8));
                g.addView(n);
            }
        }
        g.check(100 + conf.mode());
        g.setOnCheckedChangeListener(new RadioGroup.OnCheckedChangeListener() {
            @Override
            public void onCheckedChanged(RadioGroup group, int id) {
                if (id < 100 || id - 100 == conf.mode()) return;
                conf.mode(id - 100);
                News.apply(SettingsActivity.this);
                draw();
            }
        });
        c.addView(g);
        final PowerManager power = (PowerManager) getSystemService(POWER_SERVICE);
        if (conf.mode() == Conf.LIVE && !power.isIgnoringBatteryOptimizations(getPackageName())) {
            c.addView(Look.text(this, getString(R.string.battery_note), 13, false), Look.row(this, 8));
            c.addView(Look.button(this, getString(R.string.battery), true, new View.OnClickListener() {
                @Override
                public void onClick(View v) { start(new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:" + getPackageName()))); }
            }), Look.row(this, 8));
        }
        if (conf.mode() != Conf.OFF) {
            c.addView(Look.button(this, getString(R.string.n_test), false, new View.OnClickListener() {
                @Override
                public void onClick(View v) { News.test(SettingsActivity.this); }
            }), Look.row(this, 12));
            c.addView(Look.button(this, getString(R.string.n_system), false, new View.OnClickListener() {
                @Override
                public void onClick(View v) { system(); }
            }), Look.row(this, 10));
        }
    }

    private void system() { start(new Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS).putExtra(Settings.EXTRA_APP_PACKAGE, getPackageName())); }

    private void start(Intent i) {
        try {
            startActivity(i);
        } catch (ActivityNotFoundException e) {
            Toast.makeText(this, R.string.no_app, Toast.LENGTH_LONG).show();
        }
    }

    @Override
    public void onRequestPermissionsResult(int what, String[] names, int[] got) {
        super.onRequestPermissionsResult(what, names, got);
        draw();
    }

    // ---- lock, cache, about ----

    private void others() {
        LinearLayout c = card(getString(R.string.lock));
        Switch s = new Switch(this);
        s.setText(R.string.lock_note);
        s.setTextSize(15);
        s.setTextColor(getColor(R.color.text));
        s.setSwitchPadding(Look.dp(this, 14));
        s.setMinHeight(Look.dp(this, 48));
        s.setChecked(conf.lock());
        s.setOnCheckedChangeListener(new CompoundButton.OnCheckedChangeListener() {
            @Override
            public void onCheckedChanged(CompoundButton b, boolean on) {
                if (on && !((KeyguardManager) getSystemService(Context.KEYGUARD_SERVICE)).isDeviceSecure()) {
                    b.setChecked(false);
                    Toast.makeText(SettingsActivity.this, R.string.lock_none, Toast.LENGTH_LONG).show();
                } else {
                    conf.lock(on);
                }
            }
        });
        c.addView(s);
        page.addView(Look.button(this, getString(R.string.clear), false, new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                WebView w = new WebView(SettingsActivity.this);
                w.clearCache(true);
                w.destroy();
                WebStorage.getInstance().deleteAllData();
                Toast.makeText(SettingsActivity.this, R.string.cleared, Toast.LENGTH_SHORT).show();
            }
        }), Look.row(this, 22));
        final String crash = Crash.read(this);
        if (!crash.isEmpty()) {
            page.addView(Look.button(this, getString(R.string.crash), false, new View.OnClickListener() {
                @Override
                public void onClick(View v) {
                    start(Intent.createChooser(new Intent(Intent.ACTION_SEND).setType("text/plain").putExtra(Intent.EXTRA_TEXT, crash), null));
                    Crash.forget(SettingsActivity.this);
                }
            }), Look.row(this, 10));
        }
        TextView v = Look.text(this, getString(R.string.version, Crash.version(this)), 13, false);
        v.setGravity(Gravity.CENTER);
        page.addView(v, Look.row(this, 20));
    }
}
