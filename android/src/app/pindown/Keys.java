package app.pindown;

import java.nio.ByteBuffer;
import java.security.GeneralSecurityException;
import java.security.MessageDigest;
import java.util.Arrays;
import java.util.Locale;
import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;

/** Everything two paired devices share comes from the pairing code. app/wireless.py does the same on the computer. */
final class Keys {
    static final String LETTERS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789";   // nothing that looks like something else
    final String code;
    final byte[] key, id;
    volatile String name = "";                             // of the computer; empty until it has answered for the first time
    volatile boolean radio = true;                         // may it call over Bluetooth? It says so itself, see HelpService.talk

    Keys(String code) {
        this.code = code;
        try {
            key = MessageDigest.getInstance("SHA-256").digest(("PinDown pair " + code).getBytes("US-ASCII"));
        } catch (Exception e) {
            throw new IllegalStateException(e);
        }
        id = Arrays.copyOf(mac(key, text("id")), 4);
    }

    /** The 16 letters of a code however it was typed, or null. */
    static String clean(String typed) {
        StringBuilder b = new StringBuilder();
        for (char c : typed.toUpperCase(Locale.ROOT).toCharArray()) {
            if (LETTERS.indexOf(c) >= 0) b.append(c);
            else if (c != '-' && c != ' ') return null;
        }
        return b.length() == 16 ? b.toString() : null;
    }

    /** The computer sends the secret of its private network along with its call, readable only with this key. */
    byte[] unveil(byte[] hidden) {
        byte[] m = mac(key, text("network")), s = hidden.clone();
        for (int i = 0; i < s.length; i++) s[i] ^= m[i];
        return s;
    }

    static String network(byte[] secret) { return "DIRECT-PD-" + hex(Arrays.copyOf(mac(secret, text("id")), 4)); }

    static String password(byte[] secret) {
        byte[] m = mac(secret, text("wifi"));
        StringBuilder b = new StringBuilder();
        for (int i = 0; i < 24; i++) b.append(LETTERS.charAt(m[i] & 31));
        return b.toString();
    }

    /** How a computer's name appears in its signal: the first 24 bytes, whole characters only, because long names get cut on the way. */
    static byte[] nameMark(Keys k, String name) {
        try {
            int end = 0;
            for (int next; end < name.length(); end = next) {
                next = name.offsetByCodePoints(end, 1);
                if (name.substring(0, next).getBytes("UTF-8").length > 24) break;
            }
            return Arrays.copyOf(mac(k.key, text("name"), name.substring(0, end).getBytes("UTF-8")), 4);
        } catch (java.io.UnsupportedEncodingException e) {
            throw new IllegalStateException(e);
        }
    }

    static byte[] text(String s) {
        byte[] b = new byte[s.length()];
        for (int i = 0; i < b.length; i++) b[i] = (byte) s.charAt(i);
        return b;
    }

    static String hex(byte[] b) {
        StringBuilder s = new StringBuilder();
        for (byte x : b) s.append(String.format("%02x", x));
        return s.toString();
    }

    static byte[] mac(byte[] key, byte[]... parts) {
        Mac m = macFor(key);
        for (byte[] p : parts) m.update(p);
        return m.doFinal();
    }

    static Mac macFor(byte[] key) {
        try {
            Mac m = Mac.getInstance("HmacSHA256");
            m.init(new SecretKeySpec(key, "HmacSHA256"));
            return m;
        } catch (GeneralSecurityException e) {
            throw new IllegalStateException(e);
        }
    }

    static byte[] number(long n) { return ByteBuffer.allocate(8).putLong(n).array(); }
}
