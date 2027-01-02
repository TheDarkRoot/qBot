package io.github.thedarkroot.qbot;

import java.net.URI;
import java.util.Locale;
import java.util.regex.Pattern;

/** What somebody types as an address, and whether it lies in the home network. Plain Java, tested without a phone. */
final class Address {
    private static final Pattern HOME = Pattern.compile(
            "10\\..*|127\\..*|192\\.168\\..*|172\\.(1[6-9]|2\\d|3[01])\\..*|169\\.254\\..*|100\\.(6[4-9]|[7-9]\\d|1[01]\\d|12[0-7])\\..*");
    private static final Pattern NUMBERS = Pattern.compile("\\d{1,3}(\\.\\d{1,3}){3}");

    private Address() { }

    /** "192.168.1.1:7268/" becomes "http://192.168.1.1:7268"; "" for something that is no address. */
    static String clean(String typed) {
        String text = typed == null ? "" : typed.trim();
        if (text.isEmpty()) return "";
        if (!text.contains("://")) text = (isHomeHost(host("http://" + text)) ? "http://" : "https://") + text;
        try {
            URI uri = new URI(text);
            String scheme = uri.getScheme() == null ? "" : uri.getScheme().toLowerCase(Locale.ROOT), host = uri.getHost();
            if (host == null || uri.getUserInfo() != null || !(scheme.equals("http") || scheme.equals("https"))) return "";
            int port = uri.getPort();
            boolean usual = port < 0 || port == (scheme.equals("http") ? 80 : 443);
            return scheme + "://" + host.toLowerCase(Locale.ROOT) + (usual ? "" : ":" + port);
        } catch (Exception e) {
            return "";
        }
    }

    static String host(String url) {
        try {
            String host = new URI(url).getHost();
            return host == null ? "" : host.toLowerCase(Locale.ROOT);
        } catch (Exception e) {
            return "";
        }
    }

    /** An address of a private network, or a name only such a network knows. */
    static boolean isHomeHost(String host) {
        if (host.isEmpty()) return false;
        if (NUMBERS.matcher(host).matches()) return HOME.matcher(host).matches();
        if (host.startsWith("[")) return host.startsWith("[fe8") || host.startsWith("[fd") || host.startsWith("[fc") || host.equals("[::1]");
        return host.indexOf('.') < 0 || host.endsWith(".local") || host.endsWith(".lan") || host.endsWith(".home") || host.endsWith(".internal") || host.equals("my.keenetic.net");
    }

    /** Scheme, host and port: two addresses with the same one belong to the same page. */
    static String origin(String url) {
        if (url == null) return "";
        int at = url.indexOf("://");
        if (at < 0) return "";
        int end = at + 3;
        while (end < url.length() && "/?#".indexOf(url.charAt(end)) < 0) end++;
        return clean(url.substring(0, end));
    }

    /** The name of a download out of its Content-Disposition; "" when it says none. */
    static String fileName(String header) {
        if (header == null) return "";
        for (String part : header.split(";")) {
            String bit = part.trim();
            String low = bit.toLowerCase(Locale.ROOT);
            try {
                if (low.startsWith("filename*=")) {
                    String value = bit.substring(10);
                    return tidy(java.net.URLDecoder.decode(value.substring(value.lastIndexOf('\'') + 1).replace("+", "%2B"), "UTF-8"));
                }
            } catch (Exception ignored) {
                return "";
            }
        }
        for (String part : header.split(";")) {
            String bit = part.trim();
            if (bit.toLowerCase(Locale.ROOT).startsWith("filename=")) return tidy(bit.substring(9).replace("\"", ""));
        }
        return "";
    }

    static String tidy(String name) {
        String out = name.replaceAll("[\\\\/:*?\"<>|\\x00-\\x1f]+", "_").trim();
        while (out.startsWith(".")) out = out.substring(1);
        return out.length() > 150 ? out.substring(out.length() - 150) : out;
    }
}
