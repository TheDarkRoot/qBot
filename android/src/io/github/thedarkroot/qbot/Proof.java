package io.github.thedarkroot.qbot;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;

/** How the app and the server show each other who they are (core/applink.py): HMAC-SHA256 with the app's own key. */
final class Proof {
    private Proof() { }

    static String of(String keyHex, String text) {
        try {
            byte[] key = new byte[keyHex.length() / 2];
            for (int i = 0; i < key.length; i++) key[i] = (byte) Integer.parseInt(keyHex.substring(2 * i, 2 * i + 2), 16);
            Mac mac = Mac.getInstance("HmacSHA256");
            mac.init(new SecretKeySpec(key, "HmacSHA256"));
            StringBuilder out = new StringBuilder();
            for (byte b : mac.doFinal(text.getBytes(StandardCharsets.UTF_8))) out.append(Character.forDigit(b >> 4 & 15, 16)).append(Character.forDigit(b & 15, 16));
            return out.toString();
        } catch (Exception e) {
            throw new IllegalStateException(e);
        }
    }

    static boolean same(String a, String b) {
        return MessageDigest.isEqual(a.getBytes(StandardCharsets.UTF_8), b.getBytes(StandardCharsets.UTF_8));
    }

    static String question(String id, String key, long number, long after, int wait, boolean enter) {
        String e = enter ? "1" : "0";
        return "/ui/app?i=" + id + "&n=" + number + "&a=" + after + "&w=" + wait + "&e=" + e + "&s=" + of(key, "app|" + id + "|" + number + "|" + after + "|" + wait + "|" + e);
    }

    static boolean answered(String key, long number, String base, String proof) {
        int at = base.indexOf("://");
        return same(of(key, "qbot|" + number + "|" + base.substring(at + 3)), proof);
    }
}
