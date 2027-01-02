package io.github.thedarkroot.qbot;

import android.annotation.TargetApi;
import android.app.Activity;
import android.app.KeyguardManager;
import android.content.Context;
import android.content.DialogInterface;
import android.content.pm.PackageManager;
import android.hardware.biometrics.BiometricManager;
import android.hardware.biometrics.BiometricPrompt;
import android.os.Build;
import android.os.CancellationSignal;
import android.security.keystore.KeyGenParameterSpec;
import android.security.keystore.KeyProperties;
import android.util.Base64;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.security.GeneralSecurityException;
import java.security.Key;
import java.security.KeyStore;
import javax.crypto.Cipher;
import javax.crypto.KeyGenerator;
import javax.crypto.spec.GCMParameterSpec;

/**
 * Keeps the key that stands for the PIN or the password. It is stored encrypted, and the phone's security chip
 * decrypts it only for a finger that is on the reader at that moment. A finger added later makes it unreadable.
 */
@TargetApi(28)
final class Finger {
    /** What came out: the key, "ok" after storing one, or nothing when it was refused or given up. */
    interface Done { void take(String result); }

    private static final String NAME = "qbot-finger", STORE = "AndroidKeyStore", WAY = "AES/GCM/NoPadding";

    private Finger() { }

    /** Whether this phone has a reader that is good enough and a finger enrolled. */
    static boolean ready(Context c) {
        if (Build.VERSION.SDK_INT < 28) return false;
        if (Build.VERSION.SDK_INT >= 29) {
            BiometricManager m = (BiometricManager) c.getSystemService(Context.BIOMETRIC_SERVICE);
            if (m == null) return false;
            return (Build.VERSION.SDK_INT >= 30 ? m.canAuthenticate(BiometricManager.Authenticators.BIOMETRIC_STRONG) : m.canAuthenticate()) == BiometricManager.BIOMETRIC_SUCCESS;
        }
        return c.getPackageManager().hasSystemFeature(PackageManager.FEATURE_FINGERPRINT) && ((KeyguardManager) c.getSystemService(Context.KEYGUARD_SERVICE)).isDeviceSecure();
    }

    static void keep(Activity a, final Conf conf, final String who, final String key, String title, String no, final Done done) {
        try {
            KeyGenerator g = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, STORE);
            g.init(new KeyGenParameterSpec.Builder(NAME, KeyProperties.PURPOSE_ENCRYPT | KeyProperties.PURPOSE_DECRYPT)
                    .setBlockModes(KeyProperties.BLOCK_MODE_GCM).setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE).setKeySize(256)
                    .setUserAuthenticationRequired(true).setInvalidatedByBiometricEnrollment(true).build());
            Cipher c = Cipher.getInstance(WAY);
            c.init(Cipher.ENCRYPT_MODE, g.generateKey());
            show(a, c, title, no, new Use() {
                @Override
                public String with(Cipher open) throws GeneralSecurityException {
                    byte[] shut = open.doFinal(key.getBytes(StandardCharsets.UTF_8));
                    conf.finger(who, text(open.getIV()) + ":" + text(shut));
                    return "ok";
                }
            }, done);
        } catch (GeneralSecurityException | RuntimeException e) {
            done.take("");
        }
    }

    static void ask(Activity a, final Conf conf, String title, String no, final Done done) {
        try {
            final String[] kept = conf.finger().split(":");
            KeyStore s = KeyStore.getInstance(STORE);
            s.load(null);
            Key key = s.getKey(NAME, null);
            if (kept.length != 2 || key == null) throw new GeneralSecurityException("nothing kept");
            Cipher c = Cipher.getInstance(WAY);
            c.init(Cipher.DECRYPT_MODE, key, new GCMParameterSpec(128, Base64.decode(kept[0], Base64.NO_WRAP)));
            show(a, c, title, no, new Use() {
                @Override
                public String with(Cipher open) throws GeneralSecurityException {
                    return new String(open.doFinal(Base64.decode(kept[1], Base64.NO_WRAP)), StandardCharsets.UTF_8);
                }
            }, done);
        } catch (GeneralSecurityException | IOException | RuntimeException e) {   // among them: a finger was added or removed
            conf.finger("", "");
            done.take("");
        }
    }

    private interface Use { String with(Cipher open) throws GeneralSecurityException; }

    private static String text(byte[] b) { return Base64.encodeToString(b, Base64.NO_WRAP); }

    private static void show(Activity a, Cipher c, String title, String no, final Use use, final Done done) {
        new BiometricPrompt.Builder(a).setTitle(title).setNegativeButton(no, a.getMainExecutor(), new DialogInterface.OnClickListener() {
            @Override
            public void onClick(DialogInterface d, int which) { done.take(""); }
        }).build().authenticate(new BiometricPrompt.CryptoObject(c), new CancellationSignal(), a.getMainExecutor(), new BiometricPrompt.AuthenticationCallback() {
            @Override
            public void onAuthenticationSucceeded(BiometricPrompt.AuthenticationResult r) {
                String out = "";
                try {
                    out = use.with(r.getCryptoObject().getCipher());
                } catch (GeneralSecurityException | RuntimeException ignored) { }
                done.take(out);
            }

            @Override
            public void onAuthenticationError(int code, CharSequence why) { done.take(""); }
        });
    }
}
