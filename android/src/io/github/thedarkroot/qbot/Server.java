package io.github.thedarkroot.qbot;

import android.content.Context;
import android.net.ConnectivityManager;
import android.net.LinkProperties;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.net.RouteInfo;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.InetAddress;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;
import org.json.JSONException;
import org.json.JSONObject;

/** Every question the app itself (not the page in it) asks qBot. Never call it on the main thread. */
final class Server {
    static final String AGENT = "Mozilla/5.0 (Linux; Android " + android.os.Build.VERSION.RELEASE + ") qBotApp";

    /** The server does not know this app any more: the session was closed. */
    static final class Gone extends IOException {
        Gone() { super("gone"); }
    }

    private Server() { }

    private static String get(String url, int connectMs, int readMs) throws IOException {
        HttpURLConnection c = (HttpURLConnection) new URL(url).openConnection();
        try {
            c.setConnectTimeout(connectMs);
            c.setReadTimeout(readMs);
            c.setInstanceFollowRedirects(false);
            c.setUseCaches(false);
            c.setRequestProperty("User-Agent", AGENT);
            c.setRequestProperty("Accept-Encoding", "identity");
            int code = c.getResponseCode();
            InputStream in = code < 400 ? c.getInputStream() : c.getErrorStream();
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            if (in != null) {
                byte[] buf = new byte[8192];
                for (int n; (n = in.read(buf)) > 0 && out.size() < 1 << 20; ) out.write(buf, 0, n);
                in.close();
            }
            String text = new String(out.toByteArray(), StandardCharsets.UTF_8);
            if (code == 404 && text.contains("\"gone\"")) throw new Gone();
            if (code != 200) throw new IOException("HTTP " + code);
            return text;
        } finally {
            c.disconnect();
        }
    }

    /** Whether some qBot answers here; for an address that was just typed or found. */
    static boolean isQbot(String base, int ms) throws IOException {
        try {
            return "qBot".equals(new JSONObject(get(base + "/manifest.webmanifest", ms, ms)).optString("name"));
        } catch (JSONException e) {
            return false;
        }
    }

    static JSONObject ask(Conf conf, String base, int wait, boolean enter, int connectMs) throws IOException {
        long number = conf.number();
        String key = conf.key();
        try {
            JSONObject out = new JSONObject(get(base + Proof.question(conf.id(), key, number, conf.last(), wait, enter), connectMs, (wait + 15) * 1000));
            // https proves the address by itself, and a proxy in between may have changed the host's name
            if (base.startsWith("http://") && !Proof.answered(key, number, base, out.optString("p"))) throw new IOException("another device");
            return out;
        } catch (JSONException e) {
            throw new IOException("no qBot");
        }
    }

    /** The addresses in the order in which they should be tried now. */
    static List<String> order(Context c, Conf conf) {
        List<String> out = new ArrayList<>();
        ConnectivityManager cm = (ConnectivityManager) c.getSystemService(Context.CONNECTIVITY_SERVICE);
        NetworkCapabilities caps = cm.getNetworkCapabilities(cm.getActiveNetwork());
        boolean mobileOnly = caps != null && caps.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR) && !caps.hasTransport(NetworkCapabilities.TRANSPORT_VPN);
        if (!conf.lan().isEmpty() && (!mobileOnly || conf.wan().isEmpty())) out.add(conf.lan());
        if (!conf.wan().isEmpty()) out.add(conf.wan());
        return out;
    }

    /** The first address that answers, or null. The one at home has to prove that it is this qBot. */
    static String best(Context c, Conf conf) {
        boolean closed = false;
        for (String base : order(c, conf)) {
            boolean home = base.equals(conf.lan());
            try {
                if (conf.paired()) ask(conf, base, 0, false, home ? 1800 : 9000);
                else if (!isQbot(base, home ? 2500 : 12000)) continue;
                return base;
            } catch (Gone e) {   // it wants a new sign-in; at home nothing vouches for that, so the outside address is asked first
                if (!home) return base;
                closed = true;
            } catch (IOException ignored) { }
        }
        if (closed && conf.wan().isEmpty()) {
            Session.forget(conf.lan());
            return conf.lan();
        }
        return null;
    }

    /** New alerts from whichever address answers. */
    static JSONObject news(Context c, Conf conf, int wait) throws IOException {
        IOException last = new IOException("no address");
        for (String base : order(c, conf)) {
            try {
                return ask(conf, base, wait, false, base.equals(conf.lan()) ? 2500 : 12000);
            } catch (Gone e) {
                if (!base.startsWith("http://") || conf.wan().isEmpty()) throw e;   // a stranger at home could say so too
                last = e;
            } catch (IOException e) {
                last = e;
            }
        }
        throw last;
    }

    /** Looks for qBot on the router of this network. */
    static String find(Context c) {
        List<String> hosts = new ArrayList<>();
        ConnectivityManager cm = (ConnectivityManager) c.getSystemService(Context.CONNECTIVITY_SERVICE);
        for (Network n : cm.getAllNetworks()) {
            LinkProperties lp = cm.getLinkProperties(n);
            if (lp == null) continue;
            for (RouteInfo r : lp.getRoutes()) {
                InetAddress gate = r.getGateway();
                String host = gate == null ? "" : gate.getHostAddress();
                if (r.isDefaultRoute() && host != null && host.indexOf(':') < 0 && Address.isHomeHost(host) && !hosts.contains(host)) hosts.add(host);
            }
        }
        for (String host : new String[] {"192.168.1.1", "192.168.0.1"}) if (!hosts.contains(host)) hosts.add(host);
        for (String host : hosts) {
            try {
                if (isQbot("http://" + host + ":7268", 1500)) return "http://" + host + ":7268";
            } catch (IOException ignored) { }
        }
        return "";
    }
}
