package app.pindown;

import java.io.*;
import java.math.BigInteger;
import java.net.InetAddress;
import java.net.Inet4Address;
import java.net.Socket;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.util.Arrays;
import java.util.Collections;
import java.util.Locale;
import org.json.JSONObject;

/**
 * Pairing without typing anything: the computer finds this phone on the network, both show the same six digits, and the
 * user confirms them on both. The computer promises its key before it sees ours, so nobody in between can choose the
 * digits. Afterwards both share a pairing code like any other. `_agree` in app/wireless.py is the other half.
 *
 * Only possible while the screen for it is open.
 */
final class Meeting {
    static final int BUSY = 0, CODE = 1, WAIT = 2, DONE = 3, FAILED = 4;
    static volatile boolean open;                           // the screen waits for a computer
    static volatile Meeting now;

    volatile int state = BUSY;
    volatile String name = "", digits = "";                 // of the computer; what both show
    private final HelpService service;
    private Link link;
    private boolean ours, theirs;

    private Meeting(HelpService s) { service = s; }

    static boolean busy() { Meeting m = now; return m != null && (m.state == CODE || m.state == WAIT); }

    /** A computer wants to be paired. `in` stands after "PNDP". */
    static void hold(HelpService s, Socket sock, InputStream in, OutputStream out) throws Exception {
        byte[] promise = new byte[32], theirs = new byte[48], mine = new byte[32], nonce = new byte[16];
        DataInputStream d = new DataInputStream(in);
        d.readFully(promise);
        Meeting m = new Meeting(s);
        synchronized (Meeting.class) {
            if (!open || now != null && now.state < DONE) { out.write(new byte[48]); return; }
            now = m;
        }
        try {
            new SecureRandom().nextBytes(mine);
            new SecureRandom().nextBytes(nonce);
            byte[] opened = join(x25519(mine, BASE), nonce);
            out.write(opened);
            d.readFully(theirs);
            if (!MessageDigest.isEqual(promise, sha("PinDown commit", theirs))) throw new IOException("changed its mind");
            byte[] shared = x25519(mine, Arrays.copyOf(theirs, 32));
            if (Arrays.equals(shared, new byte[32])) throw new IOException("bad key");
            byte[] base = Keys.mac(sha("PinDown pair 2", shared), theirs, opened);
            Keys k = new Keys(code(base));
            m.link = new Link(in, out, Collections.singletonList(k));
            JSONObject q = m.link.request();
            m.name = q.optString("name").replaceAll("[\\p{Cc}\\p{Cf}]", "").trim();
            m.link.reply(new JSONObject().put("id", Store.id(s)).put("name", Store.name(s)));
            m.digits = digits(base);
            m.state = CODE;
            sock.setSoTimeout(100000);
            while (m.state != DONE) {
                if (!m.link.request().optString("do").equals("yes")) throw new IOException("the computer said no");
                synchronized (m) { m.theirs = true; m.finish(k); }
            }
        } finally {
            if (m.state != DONE) m.state = FAILED;
        }
    }

    /** The user has compared the digits. */
    void answer(boolean yes) {
        if (state != CODE) return;
        state = yes ? WAIT : FAILED;
        service.work(() -> {
            try {
                synchronized (this) {
                    link.reply(new JSONObject().put("yes", yes));
                    ours = yes;
                    finish(link.keys);
                }
            } catch (Exception e) { if (state != DONE) state = FAILED; }
        });
    }

    /** Both have said yes. */
    private void finish(Keys k) throws Exception {
        if (!ours || !theirs || state == DONE) return;
        Store.pair(service, k.code, false);
        Store.name(service, Store.keys(service).get(0), name.isEmpty() ? service.getString(R.string.computer) : name);
        link.reply(new JSONObject().put("done", true));
        state = DONE;
    }

    // ---- numbers

    static String code(byte[] base) {
        byte[] m = Keys.mac(base, Keys.text("code"));
        StringBuilder b = new StringBuilder();
        for (int i = 0; i < 16; i++) b.append(Keys.LETTERS.charAt(m[i] & 31));
        return b.toString();
    }

    static String digits(byte[] base) {
        return String.format(Locale.ROOT, "%06d", new BigInteger(1, Arrays.copyOf(Keys.mac(base, Keys.text("digits")), 8)).mod(BigInteger.valueOf(1000000)).intValue());
    }

    static byte[] sha(String word, byte[] data) throws Exception { return MessageDigest.getInstance("SHA-256").digest(join(Keys.text(word), data)); }

    static byte[] join(byte[] a, byte[] b) {
        byte[] c = Arrays.copyOf(a, a.length + b.length);
        System.arraycopy(b, 0, c, a.length, b.length);
        return c;
    }

    static final byte[] BASE = Arrays.copyOf(new byte[]{9}, 32);
    private static final BigInteger P = BigInteger.ONE.shiftLeft(255).subtract(BigInteger.valueOf(19)), A24 = BigInteger.valueOf(121665);

    private static BigInteger number(byte[] little) {
        byte[] b = new byte[32];
        for (int i = 0; i < 32; i++) b[i] = little[31 - i];
        return new BigInteger(1, b);
    }

    /** RFC 7748. Android only has it since version 12. Used once per pairing, so it may be slow. */
    static byte[] x25519(byte[] secret, byte[] point) {
        BigInteger k = number(secret).clearBit(0).clearBit(1).clearBit(2).clearBit(255).setBit(254), u = number(point).clearBit(255);
        BigInteger x2 = BigInteger.ONE, z2 = BigInteger.ZERO, x3 = u, z3 = BigInteger.ONE;
        boolean swap = false;
        for (int t = 254; t >= 0; t--) {
            boolean bit = k.testBit(t);
            if (swap != bit) { BigInteger h = x2; x2 = x3; x3 = h; h = z2; z2 = z3; z3 = h; }
            swap = bit;
            BigInteger a = x2.add(z2), b = x2.subtract(z2), c = x3.add(z3), d = x3.subtract(z3);
            BigInteger aa = a.multiply(a).mod(P), bb = b.multiply(b).mod(P), da = d.multiply(a).mod(P), cb = c.multiply(b).mod(P), e = aa.subtract(bb);
            x3 = da.add(cb).pow(2).mod(P);
            z3 = u.multiply(da.subtract(cb).pow(2)).mod(P);
            x2 = aa.multiply(bb).mod(P);
            z2 = e.multiply(aa.add(A24.multiply(e))).mod(P);
        }
        if (swap) { x2 = x3; z2 = z3; }
        byte[] big = x2.multiply(z2.modPow(P.subtract(BigInteger.valueOf(2)), P)).mod(P).toByteArray(), out = new byte[32];
        for (int i = 0; i < big.length && i < 32; i++) out[i] = big[big.length - 1 - i];
        return out;
    }
}
