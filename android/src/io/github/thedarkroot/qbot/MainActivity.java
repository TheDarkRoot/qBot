package io.github.thedarkroot.qbot;

import android.Manifest;
import android.app.Activity;
import android.app.DownloadManager;
import android.app.KeyguardManager;
import android.content.ActivityNotFoundException;
import android.content.ClipData;
import android.content.ContentResolver;
import android.content.ContentValues;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.database.Cursor;
import android.graphics.Bitmap;
import android.graphics.Color;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.Uri;
import android.net.http.SslError;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.os.Handler;
import android.os.Looper;
import android.provider.MediaStore;
import android.provider.OpenableColumns;
import android.util.Base64;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowInsetsController;
import android.view.WindowManager;
import android.webkit.CookieManager;
import android.webkit.DownloadListener;
import android.webkit.JavascriptInterface;
import android.webkit.RenderProcessGoneDetail;
import android.webkit.SslErrorHandler;
import android.webkit.URLUtil;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.TextView;
import android.widget.Toast;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.util.ArrayList;
import java.util.List;
import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

/** The WebUI in a window of its own, and everything a browser page cannot do on a phone. */
public final class MainActivity extends Activity {
    static volatile boolean visible;
    private static final int FILES = 1, UNLOCK = 2, ASK_NOTES = 3, ASK_STORE = 4;
    private static final int MAX_TORRENT = 10 * 1024 * 1024;
    private static final long LOCK_AFTER_MS = 60_000, LOOK_AGAIN_MS = 20_000;

    private final Handler ui = new Handler(Looper.getMainLooper());
    private Conf conf;
    private FrameLayout root;
    private WebView web;
    private View cover, full;
    private WebChromeClient.CustomViewCallback fullDone;
    private ValueCallback<Uri[]> chooser;
    private ConnectivityManager.NetworkCallback nets;
    private String[] waitingDownload;
    /** The address the page was loaded from; read by the page's calls, which come on another thread. */
    private volatile String base = "";
    private volatile long enterAt;
    private JSONObject job = new JSONObject();
    private boolean locked, asking, failed, loading;
    private long leftAt;

    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        Crash.watch(this);
        conf = new Conf(this);
        root = new FrameLayout(this);
        setContentView(root);
        Edge.fit(getWindow(), root);
        Edge.back(this);
        paintBars(conf.color(), conf.light());
        locked = conf.lock();
        makeWeb();
        if (saved == null) take(getIntent());
        if (!conf.ready()) startActivity(new Intent(this, SettingsActivity.class));
        News.apply(this);
    }

    // ---- the page ----

    private void makeWeb() {
        web = new WebView(this);
        web.setBackgroundColor(Color.parseColor(conf.color()));
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setAllowFileAccess(false);
        s.setAllowContentAccess(false);
        s.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        s.setTextZoom(100);
        s.setUserAgentString(s.getUserAgentString() + " qBotApp/" + Crash.version(this));
        CookieManager.getInstance().setAcceptCookie(true);
        CookieManager.getInstance().setAcceptThirdPartyCookies(web, false);
        web.addJavascriptInterface(new Bridge(), "qBotApp");
        web.setWebViewClient(new Page());
        web.setWebChromeClient(new Chrome());
        web.setDownloadListener(new DownloadListener() {
            @Override
            public void onDownloadStart(String url, String agent, String header, String type, long size) { download(url, header, type); }
        });
        root.addView(web, 0, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
    }

    /** Finds the address that answers best and shows the page from there, on the same place as before. */
    private void open(final boolean onlyIfBetter) {
        if (loading || !conf.ready()) return;
        loading = true;
        if (!onlyIfBetter) cover(getString(R.string.app_name), null, false);
        new Thread("qbot-open") {
            @Override
            public void run() {
                final String found = Server.best(MainActivity.this, conf);
                if (found != null && !(onlyIfBetter && found.equals(base)) && !Session.has(found) && conf.paired()) enter(found);
                ui.post(new Runnable() {
                    @Override
                    public void run() {
                        loading = false;
                        if (isDestroyed()) return;
                        if (found == null) {
                            if (!onlyIfBetter || failed) unreachable(null);
                        } else if (!onlyIfBetter || failed || !found.equals(base)) {
                            load(found);
                        } else {
                            hand();
                        }
                    }
                });
            }
        }.start();
    }

    private void load(String to) {
        String now = web.getUrl(), place = now != null && now.indexOf('#') >= 0 ? now.substring(now.indexOf('#')) : "";
        failed = false;
        cover(getString(R.string.app_name), null, false);
        boolean same = to.equals(base) && now != null && Address.origin(now).equals(to);
        base = to;
        if (same) web.reload();
        else web.loadUrl(to + "/" + place);
    }

    /** Signs in at this address with the app's key; needs no password because the other address is signed in already. */
    private boolean enter(String at) {
        try {
            Session.put(at, Server.ask(conf, at, 0, true, 9000).optString("token"));
            return true;
        } catch (Server.Gone e) {
            if (at.startsWith("https://") || conf.wan().isEmpty()) conf.unpair();
        } catch (IOException ignored) { }
        return false;
    }

    private final class Page extends WebViewClient {
        @Override
        public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest r) { return r.isForMainFrame() && leave(r.getUrl()); }

        @Override
        public void onPageStarted(WebView v, String url, Bitmap icon) {
            if (url.startsWith("http") && !Address.origin(url).equals(base)) v.stopLoading();   // nothing else is ever shown in here
        }

        @Override
        public void onPageFinished(WebView v, String url) {
            if (!failed && !locked) uncover();
            CookieManager.getInstance().flush();
        }

        @Override
        public void onReceivedError(WebView v, WebResourceRequest r, WebResourceError e) {
            if (r.isForMainFrame()) lost(null);
        }

        @Override
        public void onReceivedHttpError(WebView v, WebResourceRequest r, WebResourceResponse e) {
            if (r.isForMainFrame() && e.getStatusCode() >= 500) lost(null);
        }

        @Override
        public void onReceivedSslError(WebView v, SslErrorHandler h, SslError e) {
            h.cancel();
            lost(getString(R.string.cert, Address.host(e.getUrl())));
        }

        @Override
        public boolean onRenderProcessGone(WebView v, RenderProcessGoneDetail d) {   // the phone needed the memory: start the page again
            root.removeView(web);
            web.destroy();
            base = "";
            makeWeb();
            if (visible) open(false);
            else failed = true;
            return true;
        }
    }

    private void lost(String why) {
        failed = true;
        unreachable(why);
    }

    /** Addresses that are not a page of qBot: other apps, VLC, magnet links, files. True when it was dealt with. */
    private boolean leave(Uri uri) {
        String url = uri.toString(), scheme = String.valueOf(uri.getScheme()), from = Address.origin(url), path = String.valueOf(uri.getPath());
        boolean ours = !from.isEmpty() && (from.equals(base) || from.equals(conf.lan()) || from.equals(conf.wan()));
        if (ours && path.startsWith("/d/")) {
            if (uri.getQuery() == null) download(url, null, null);
            else outside(new Intent(Intent.ACTION_VIEW, uri));
            return true;
        }
        if (ours && from.equals(base)) return false;
        if (scheme.equals("intent")) {
            try {
                Intent i = Intent.parseUri(url, Intent.URI_INTENT_SCHEME);
                i.addCategory(Intent.CATEGORY_BROWSABLE);
                i.setComponent(null);
                i.setSelector(null);
                outside(i);
            } catch (java.net.URISyntaxException e) {
                toast(getString(R.string.no_app));
            }
            return true;
        }
        if (scheme.equals("magnet")) {
            put("add", url);
            hand();
            return true;
        }
        if (scheme.matches("https?|mailto|tg|market|vlc.*")) outside(new Intent(Intent.ACTION_VIEW, uri));
        return true;
    }

    private void outside(Intent i) {
        i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
        try {
            startActivity(i);
        } catch (ActivityNotFoundException | SecurityException e) {
            toast(getString(R.string.no_app));
        }
    }

    private final class Chrome extends WebChromeClient {
        @Override
        public boolean onShowFileChooser(WebView v, ValueCallback<Uri[]> to, FileChooserParams how) {
            if (chooser != null) chooser.onReceiveValue(null);
            chooser = to;
            Intent i = new Intent(Intent.ACTION_GET_CONTENT).addCategory(Intent.CATEGORY_OPENABLE).setType("*/*")
                    .putExtra(Intent.EXTRA_ALLOW_MULTIPLE, how.getMode() == FileChooserParams.MODE_OPEN_MULTIPLE);
            try {
                startActivityForResult(i, FILES);
                asking = true;
                return true;
            } catch (ActivityNotFoundException e) {
                chooser = null;
                toast(getString(R.string.no_app));
                return false;
            }
        }

        @Override
        public void onShowCustomView(View v, CustomViewCallback done) {
            if (full != null) {
                done.onCustomViewHidden();
                return;
            }
            full = v;
            fullDone = done;
            v.setBackgroundColor(Color.BLACK);
            root.addView(v, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
            bars(false);
        }

        @Override
        public void onHideCustomView() {
            if (full == null) return;
            root.removeView(full);
            full = null;
            fullDone.onCustomViewHidden();
            bars(true);
        }
    }

    @SuppressWarnings("deprecation")
    private void bars(boolean show) {
        if (show) getWindow().clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        else getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        if (!Edge.film(getWindow(), root, !show)) getWindow().getDecorView().setSystemUiVisibility(show ? 0 : View.SYSTEM_UI_FLAG_FULLSCREEN | View.SYSTEM_UI_FLAG_HIDE_NAVIGATION
                | View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY | View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN | View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION);
        if (show) paintBars(conf.color(), conf.light());
    }

    @SuppressWarnings("deprecation")
    private void paintBars(String color, boolean light) {
        int c = Color.parseColor(color);
        root.setBackgroundColor(c);
        getWindow().setStatusBarColor(c);
        getWindow().setNavigationBarColor(c);
        if (Build.VERSION.SDK_INT >= 30) {
            WindowInsetsController w = getWindow().getInsetsController();
            int both = WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS | WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS;
            if (w != null) w.setSystemBarsAppearance(light ? both : 0, both);
        } else {
            getWindow().getDecorView().setSystemUiVisibility(light ? View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR | View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR : 0);
        }
    }

    // ---- what lies over the page: while it loads, when qBot cannot be reached, while the app is locked ----

    private void unreachable(String why) { cover(getString(R.string.off_title), why == null ? getString(R.string.off_text) : why, true); }

    private void cover(String title, String text, boolean stuck) {
        if (locked) return;   // the lock has a cover of its own
        show(title, text, stuck ? getString(R.string.retry) : null, new View.OnClickListener() {
            @Override
            public void onClick(View v) { open(false); }
        }, stuck);
    }

    private void show(String title, String text, String button, View.OnClickListener press, boolean settings) {
        uncover();
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setGravity(Gravity.CENTER);
        box.setPadding(Look.dp(this, 32), 0, Look.dp(this, 32), 0);
        box.setBackgroundColor(Color.parseColor(conf.color()));
        box.setClickable(true);
        box.addView(Look.logo(this, 84));
        TextView t = Look.text(this, title, 21, true);
        t.setTextColor(conf.light() ? 0xff131a38 : 0xffeef1fb);
        t.setGravity(Gravity.CENTER);
        box.addView(t, Look.row(this, 18));
        if (text != null) {
            TextView d = Look.text(this, text, 15, false);
            d.setTextColor(conf.light() ? 0xff525e87 : 0xff9aa6cf);
            d.setGravity(Gravity.CENTER);
            box.addView(d, Look.row(this, 8));
        }
        if (button == null) {
            box.addView(new ProgressBar(this), Look.wrap(this, 26));
        } else {
            box.addView(Look.button(this, button, true, press), Look.row(this, 26));
            if (settings) box.addView(Look.button(this, getString(R.string.settings), false, new View.OnClickListener() {
                @Override
                public void onClick(View v) { startActivity(new Intent(MainActivity.this, SettingsActivity.class)); }
            }), Look.row(this, 10));
        }
        cover = box;
        root.addView(box, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        web.setVisibility(View.INVISIBLE);
    }

    private void uncover() {
        if (cover != null) root.removeView(cover);
        cover = null;
        web.setVisibility(View.VISIBLE);
    }

    private void lockScreen() {
        show(getString(R.string.lock_title), null, getString(R.string.unlock), new View.OnClickListener() {
            @Override
            public void onClick(View v) { unlock(); }
        }, false);
    }

    @SuppressWarnings("deprecation")
    private void unlock() {
        KeyguardManager k = (KeyguardManager) getSystemService(Context.KEYGUARD_SERVICE);
        Intent i = k.isDeviceSecure() ? k.createConfirmDeviceCredentialIntent("qBot", "") : null;
        if (i == null) {   // the phone has no screen lock any more: there is nothing to ask for
            unlocked();
            return;
        }
        asking = true;
        startActivityForResult(i, UNLOCK);
    }

    private void unlocked() {
        locked = false;
        uncover();
        begin();
    }

    // ---- coming and going ----

    @Override
    protected void onStart() {
        super.onStart();
        visible = true;
        paintLock();
        boolean back = asking;   // from the file chooser or the phone's own unlock screen
        asking = false;
        if (!back && conf.lock() && leftAt > 0 && System.currentTimeMillis() - leftAt > LOCK_AFTER_MS) locked = true;
        if (locked) {
            lockScreen();
            if (!back) unlock();
            return;
        }
        begin();
    }

    private void begin() {
        if (!conf.ready()) return;
        if (base.isEmpty() || failed || !(base.equals(conf.lan()) || base.equals(conf.wan()))) open(false);
        else if (leftAt > 0 && System.currentTimeMillis() - leftAt > LOOK_AGAIN_MS) open(true);   // home or away may have changed meanwhile
        else hand();
    }

    private void paintLock() {
        if (conf.lock()) getWindow().addFlags(WindowManager.LayoutParams.FLAG_SECURE);
        else getWindow().clearFlags(WindowManager.LayoutParams.FLAG_SECURE);
    }

    @Override
    protected void onResume() {
        super.onResume();
        web.onResume();
        final ConnectivityManager cm = (ConnectivityManager) getSystemService(Context.CONNECTIVITY_SERVICE);
        nets = new ConnectivityManager.NetworkCallback() {
            @Override
            public void onAvailable(Network n) {
                ui.postDelayed(new Runnable() {
                    @Override
                    public void run() {
                        if (visible && failed && !locked) open(false);
                    }
                }, 1200);
            }
        };
        cm.registerDefaultNetworkCallback(nets);
    }

    @Override
    protected void onPause() {
        ((ConnectivityManager) getSystemService(Context.CONNECTIVITY_SERVICE)).unregisterNetworkCallback(nets);
        web.onPause();
        super.onPause();
    }

    @Override
    protected void onStop() {
        visible = false;
        leftAt = System.currentTimeMillis();
        CookieManager.getInstance().flush();
        super.onStop();
    }

    @Override
    protected void onDestroy() {
        root.removeView(web);
        web.destroy();
        super.onDestroy();
    }

    @Override
    protected void onNewIntent(Intent i) {
        super.onNewIntent(i);
        setIntent(i);
        take(i);
        if (!locked && !base.isEmpty() && !failed) hand();
    }

    @Override
    @SuppressWarnings("deprecation")
    public void onBackPressed() {
        if (full != null) {
            web.getWebChromeClient().onHideCustomView();
            return;
        }
        if (cover != null || web.getUrl() == null) {
            moveTaskToBack(true);
            return;
        }
        web.evaluateJavascript("window.qbBack?qbBack():0", new ValueCallback<String>() {
            @Override
            public void onReceiveValue(String did) {
                if (!"1".equals(did)) moveTaskToBack(true);
            }
        });
    }

    @Override
    protected void onActivityResult(int what, int result, Intent data) {
        super.onActivityResult(what, result, data);
        asking = false;
        if (what == UNLOCK) {
            if (result == RESULT_OK) unlocked();
        } else if (what == FILES && chooser != null) {
            List<Uri> found = new ArrayList<>();
            if (result == RESULT_OK && data != null) {
                ClipData many = data.getClipData();
                for (int i = 0; many != null && i < many.getItemCount(); i++) found.add(many.getItemAt(i).getUri());
                if (found.isEmpty() && data.getData() != null) found.add(data.getData());
            }
            chooser.onReceiveValue(found.isEmpty() ? null : found.toArray(new Uri[0]));
            chooser = null;
        }
    }

    // ---- what other apps hand over: a link, a .torrent file, a tapped notification ----

    private void put(String key, Object value) {
        synchronized (this) {
            try {
                job.put(key, value);
            } catch (JSONException ignored) { }
        }
    }

    private void take(Intent i) {
        if (i == null || (i.getFlags() & Intent.FLAG_ACTIVITY_LAUNCHED_FROM_HISTORY) != 0) return;
        String what = String.valueOf(i.getAction()), go = i.getStringExtra("go");
        if (go != null && !go.isEmpty()) {
            if (go.equals("add")) put("add", "");
            else if (go.matches("[\\w-]{1,80}")) put("go", go);
            return;
        }
        List<Uri> files = new ArrayList<>();
        if (what.equals(Intent.ACTION_VIEW) && i.getData() != null) {
            if ("magnet".equals(i.getData().getScheme())) put("add", i.getData().toString());
            else files.add(i.getData());
        } else if (what.equals(Intent.ACTION_SEND)) {
            String text = i.getStringExtra(Intent.EXTRA_TEXT);
            java.util.regex.Matcher m = java.util.regex.Pattern.compile("magnet:\\?\\S+|https?://\\S+", java.util.regex.Pattern.CASE_INSENSITIVE).matcher(text == null ? "" : text);
            if (m.find()) put("add", m.group());
            else if (stream(i) != null) files.add(stream(i));
        } else if (what.equals(Intent.ACTION_SEND_MULTIPLE)) {
            files.addAll(streams(i));
        }
        if (!files.isEmpty()) read(files);
    }

    @SuppressWarnings("deprecation")
    private static Uri stream(Intent i) { return i.getParcelableExtra(Intent.EXTRA_STREAM); }

    @SuppressWarnings("deprecation")
    private static List<Uri> streams(Intent i) {
        List<Uri> all = i.getParcelableArrayListExtra(Intent.EXTRA_STREAM);
        return all == null ? new ArrayList<Uri>() : all;
    }

    private void read(final List<Uri> files) {
        new Thread("qbot-read") {
            @Override
            public void run() {
                final JSONArray out = new JSONArray();
                for (Uri u : files.subList(0, Math.min(files.size(), 20))) {
                    if (!ContentResolver.SCHEME_CONTENT.equals(u.getScheme())) continue;
                    try (InputStream in = getContentResolver().openInputStream(u)) {
                        ByteArrayOutputStream all = new ByteArrayOutputStream();
                        byte[] buf = new byte[16384];
                        for (int n; in != null && (n = in.read(buf)) > 0; ) {
                            all.write(buf, 0, n);
                            if (all.size() > MAX_TORRENT) throw new IOException("too big");
                        }
                        String name = nameOf(u);
                        out.put(new JSONObject().put("n", name.toLowerCase(java.util.Locale.ROOT).endsWith(".torrent") ? name : name + ".torrent")
                                .put("b", Base64.encodeToString(all.toByteArray(), Base64.NO_WRAP)));
                    } catch (IOException | SecurityException | JSONException e) {
                        ui.post(new Runnable() {
                            @Override
                            public void run() { toast(getString(R.string.no_read)); }
                        });
                    }
                }
                if (out.length() == 0) return;
                put("files", out);
                ui.post(new Runnable() {
                    @Override
                    public void run() {
                        if (!locked && !failed) hand();
                    }
                });
            }
        }.start();
    }

    private String nameOf(Uri u) {
        try (Cursor c = getContentResolver().query(u, new String[] {OpenableColumns.DISPLAY_NAME}, null, null, null)) {
            if (c != null && c.moveToFirst() && c.getString(0) != null) return Address.tidy(c.getString(0));
        } catch (RuntimeException ignored) { }
        return "dosya.torrent";
    }

    /** Tells the page that there is something for it. When nobody is signed in yet it waits until the page asks by itself. */
    private void hand() {
        synchronized (this) {
            if (job.length() == 0) return;
        }
        web.evaluateJavascript("window.qbNative&&qbNative()", null);
    }

    // ---- files that come out of the page ----

    private void download(String url, String header, String type) {
        if (!url.startsWith("http")) return;
        if (Build.VERSION.SDK_INT < 29 && checkSelfPermission(Manifest.permission.WRITE_EXTERNAL_STORAGE) != PackageManager.PERMISSION_GRANTED) {
            waitingDownload = new String[] {url, header, type};
            requestPermissions(new String[] {Manifest.permission.WRITE_EXTERNAL_STORAGE}, ASK_STORE);
            return;
        }
        if (header == null && type == null) {   // a link of ours: its answer says the name
            name(url);
            return;
        }
        String name = Address.fileName(header);
        if (name.isEmpty()) name = Address.tidy(URLUtil.guessFileName(url, header, type));
        DownloadManager.Request r = new DownloadManager.Request(Uri.parse(url)).setTitle(name).addRequestHeader("User-Agent", web.getSettings().getUserAgentString())
                .setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED)
                .setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, name);
        if (type != null && type.indexOf('/') > 0 && !type.contains("octet-stream")) r.setMimeType(type.split(";")[0].trim());
        String cookie = CookieManager.getInstance().getCookie(url);
        if (cookie != null && Address.origin(url).equals(base) && !String.valueOf(Uri.parse(url).getPath()).startsWith("/d/")) r.addRequestHeader("Cookie", cookie);
        try {
            ((DownloadManager) getSystemService(Context.DOWNLOAD_SERVICE)).enqueue(r);
            toast(getString(R.string.downloading, name));
        } catch (RuntimeException e) {   // switched off on this phone, or the folder cannot be written
            outside(new Intent(Intent.ACTION_VIEW, Uri.parse(url)));
        }
    }

    private void name(final String url) {
        new Thread("qbot-name") {
            @Override
            public void run() {
                String header = "", type = "application/octet-stream";
                try {
                    java.net.HttpURLConnection c = (java.net.HttpURLConnection) new java.net.URL(url).openConnection();
                    c.setRequestMethod("HEAD");
                    c.setConnectTimeout(8000);
                    c.setReadTimeout(8000);
                    c.setRequestProperty("User-Agent", Server.AGENT);
                    if (c.getResponseCode() == 200) {
                        header = String.valueOf(c.getHeaderField("Content-Disposition"));
                        type = String.valueOf(c.getContentType());
                    }
                    c.disconnect();
                } catch (IOException ignored) { }
                final String h = header, t = type;
                ui.post(new Runnable() {
                    @Override
                    public void run() { download(url, h, t); }
                });
            }
        }.start();
    }

    @Override
    public void onRequestPermissionsResult(int what, String[] names, int[] got) {
        super.onRequestPermissionsResult(what, names, got);
        if (what == ASK_STORE && waitingDownload != null) {
            String[] d = waitingDownload;
            waitingDownload = null;
            if (got.length > 0 && got[0] == PackageManager.PERMISSION_GRANTED) download(d[0], d[1], d[2]);
        }
    }

    private void toast(String text) { Toast.makeText(this, text, Toast.LENGTH_LONG).show(); }

    // ---- what the page may ask the app for (webui/js/native.js) ----

    private final class Bridge {
        @JavascriptInterface
        public String id() { return conf.id(); }

        @JavascriptInterface
        public void pair(String text) {
            try {
                JSONObject r = new JSONObject(text);
                String id = r.getString("id"), key = r.getString("key");
                if (!id.matches("[0-9a-f]{16}") || !key.matches("[0-9a-f]{64}")) return;
                boolean fresh = !id.equals(conf.id());
                conf.pair(id, key, r.optLong("last"));
                conf.learn(r.optString("lan"), r.optString("wan"));
                if (!fresh) return;
                ui.post(new Runnable() {
                    @Override
                    public void run() {
                        News.apply(MainActivity.this);
                        if (Build.VERSION.SDK_INT >= 33 && !conf.once("notes")) requestPermissions(new String[] {Manifest.permission.POST_NOTIFICATIONS}, ASK_NOTES);
                    }
                });
            } catch (JSONException ignored) { }
        }

        @JavascriptInterface
        public String pending() {
            synchronized (MainActivity.this) {
                String out = job.toString();
                job = new JSONObject();
                return out;
            }
        }

        /** The page found its session ended: true when the app is signing in again by itself. */
        @JavascriptInterface
        public boolean enter() {
            final String at = base;
            if (!conf.paired() || at.isEmpty() || System.currentTimeMillis() - enterAt < 60_000) return false;
            enterAt = System.currentTimeMillis();
            new Thread("qbot-enter") {
                @Override
                public void run() {
                    MainActivity.this.enter(at);
                    ui.post(new Runnable() {
                        @Override
                        public void run() {
                            if (!isDestroyed()) web.reload();
                        }
                    });
                }
            }.start();
            return true;
        }

        /** The fingerprint reader: a=state answers at once, keep and ask call the page's qbFinger with what came out. */
        @JavascriptInterface
        public String finger(String text) {
            final JSONObject q;
            try {
                q = new JSONObject(text);
            } catch (JSONException e) {
                return "";
            }
            final String what = q.optString("a"), who = q.optString("who");
            if (what.equals("state")) return !Finger.ready(MainActivity.this) ? "none" : !who.isEmpty() && who.equals(conf.fingerOf()) ? "on" : "off";
            if (what.equals("drop")) conf.finger("", "");
            if (!what.equals("keep") && !what.equals("ask")) return "";
            final Finger.Done done = new Finger.Done() {
                @Override
                public void take(String result) { web.evaluateJavascript("window.qbFinger&&qbFinger(" + JSONObject.quote(result) + ")", null); }
            };
            ui.post(new Runnable() {
                @Override
                public void run() {
                    String title = q.optString("title", "qBot"), no = q.optString("no", "OK");
                    if (!visible || locked || !Finger.ready(MainActivity.this)) done.take("");
                    else if (what.equals("keep")) Finger.keep(MainActivity.this, conf, who, q.optString("key"), title, no, done);
                    else Finger.ask(MainActivity.this, conf, title, no, done);
                }
            });
            return "";
        }

        @JavascriptInterface
        public void settings() {
            ui.post(new Runnable() {
                @Override
                public void run() { startActivity(new Intent(MainActivity.this, SettingsActivity.class)); }
            });
        }

        @JavascriptInterface
        public void theme(final String color, final boolean light) {
            if (!color.matches("#[0-9a-fA-F]{6}")) return;
            conf.color(color, light);
            ui.post(new Runnable() {
                @Override
                public void run() {
                    if (full == null) paintBars(color, light);
                }
            });
        }

        @JavascriptInterface
        public void save(String name, String type, String data) {
            String out;
            try {
                byte[] raw = Base64.decode(data, Base64.DEFAULT);
                if (Build.VERSION.SDK_INT >= 29) {
                    ContentValues v = new ContentValues();
                    v.put(MediaStore.MediaColumns.DISPLAY_NAME, Address.tidy(name));
                    v.put(MediaStore.MediaColumns.MIME_TYPE, type);
                    Uri to = getContentResolver().insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, v);
                    if (to == null) throw new IOException("no place");
                    try (OutputStream o = getContentResolver().openOutputStream(to)) {
                        if (o == null) throw new IOException("no place");
                        o.write(raw);
                    }
                } else {
                    try (FileOutputStream o = new FileOutputStream(new File(getExternalFilesDir(Environment.DIRECTORY_DOWNLOADS), Address.tidy(name)))) {
                        o.write(raw);
                    }
                }
                out = getString(R.string.saved);
            } catch (IOException | RuntimeException e) {
                out = String.valueOf(e.getMessage());
            }
            final String say = out;
            ui.post(new Runnable() {
                @Override
                public void run() { toast(say); }
            });
        }
    }
}
