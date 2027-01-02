package io.github.thedarkroot.qbot;

import android.webkit.CookieManager;

/** The page's sign-in cookie, one for each address. */
final class Session {
    private static final String NAME = "qbot_ui";

    private Session() { }

    static boolean has(String base) {
        String all = CookieManager.getInstance().getCookie(base);
        return all != null && (all.startsWith(NAME + "=") || all.contains("; " + NAME + "="));
    }

    static void put(String base, String token) {
        if (!token.matches("[\\w-]{20,100}")) return;
        CookieManager.getInstance().setCookie(base, NAME + "=" + token + "; Path=/; HttpOnly; SameSite=Strict; Max-Age=2592000" + (base.startsWith("https://") ? "; Secure" : ""));
        CookieManager.getInstance().flush();
    }

    static void forget(String base) {
        CookieManager.getInstance().setCookie(base, NAME + "=; Path=/; Max-Age=0");
        CookieManager.getInstance().flush();
    }
}
