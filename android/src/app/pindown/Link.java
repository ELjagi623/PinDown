package app.pindown;

import java.io.BufferedInputStream;
import java.io.DataInputStream;
import java.io.DataOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.nio.ByteBuffer;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.util.Arrays;
import java.util.List;
import javax.crypto.Cipher;
import javax.crypto.Mac;
import javax.crypto.spec.IvParameterSpec;
import javax.crypto.spec.SecretKeySpec;
import org.json.JSONObject;

/**
 * One connection from the computer. Both sides prove that they know the pairing code; every message carries
 * a check value, so nobody on the way can change what is downloaded, and requests (which contain links) are encrypted.
 * Both sides add something random and count their messages, so nothing recorded can be used again.
 *
 * Message: type, length (4 bytes), data, check (16 bytes). J = JSON, D = data, E = end, F = a piece of a file that one
 * device sends to the other (Files.java), encrypted with AES.
 */
final class Link {
    private final DataInputStream in;
    private final DataOutputStream out;
    private final byte[] readKey;
    private final Mac readMac, writeMac;
    private final byte[] writeKey;
    private long read, written;
    static final int PIECE = 1 << 18;
    private final SecretKeySpec readFile, writeFile;
    char kind;                                              // the last message of `next`: 'J' is in `said`, 'F' in `data`
    int n;
    byte[] data = new byte[0];
    JSONObject said;
    final Keys keys;                                        // of the computer at the other end

    Link(InputStream from, OutputStream to, List<Keys> known) throws IOException {
        in = new DataInputStream(new BufferedInputStream(from, 1 << 16));
        out = new DataOutputStream(to);
        byte[] hello = new byte[24], mine = new byte[16];
        in.readFully(hello);
        Keys k = null;
        for (Keys x : known) if (Arrays.equals(x.id, Arrays.copyOfRange(hello, 4, 8))) k = x;
        if (k == null || hello[0] != 'P' || hello[1] != 'N' || hello[2] != 'D' || hello[3] != '1') throw new IOException("unknown computer");
        keys = k;
        new SecureRandom().nextBytes(mine);
        out.write(mine);
        byte[] now = Keys.mac(k.key, hello, mine);
        readKey = Keys.mac(now, Keys.text("request"));
        writeKey = Keys.mac(now, Keys.text("reply"));
        readMac = Keys.macFor(Keys.mac(now, Keys.text("request check")));
        writeMac = Keys.macFor(Keys.mac(now, Keys.text("reply check")));
        readFile = new SecretKeySpec(Keys.mac(now, Keys.text("request file")), "AES");
        writeFile = new SecretKeySpec(Keys.mac(now, Keys.text("reply file")), "AES");
    }

    private static byte[] check(Mac m, long number, byte[] head, byte[] data, int n) {
        m.update(Keys.number(number));
        m.update(head);
        m.update(data, 0, n);
        return Arrays.copyOf(m.doFinal(), 16);
    }

    private static void cipher(byte[] key, long number, byte[] data) {
        for (int i = 0; i < data.length; i += 32) {
            byte[] pad = Keys.mac(key, Keys.number(number), Keys.number(i / 32));
            for (int j = 0; j < 32 && i + j < data.length; j++) data[i + j] ^= pad[j];
        }
    }

    JSONObject request() throws Exception {
        byte[] head = new byte[5], check = new byte[16];
        in.readFully(head);
        int n = ByteBuffer.wrap(head, 1, 4).getInt();
        if (head[0] != 'J' || n < 0 || n > 65536) throw new IOException("bad message");
        byte[] data = new byte[n];
        in.readFully(data);
        in.readFully(check);
        if (!MessageDigest.isEqual(check, check(readMac, read, head, data, n))) throw new IOException("bad check");
        cipher(readKey, read++, data);
        return new JSONObject(new String(data, "UTF-8"));
    }

    /** Each message has a number of its own, so no counter is ever used twice with a key. seal.py does the same. */
    private static void files(SecretKeySpec key, long number, byte[] data, int n, byte[] to, int at) throws IOException {
        try {
            Cipher c = Cipher.getInstance("AES/CTR/NoPadding");
            c.init(Cipher.ENCRYPT_MODE, key, new IvParameterSpec(ByteBuffer.allocate(16).putInt(0).putLong(number).putInt(2).array()));
            if (c.doFinal(data, 0, n, to, at) != n) throw new IOException("cipher");
        } catch (java.security.GeneralSecurityException e) { throw new IOException(e); }
    }

    /** The next message while a file is on its way. */
    void next() throws Exception {
        byte[] head = new byte[5], check = new byte[16];
        in.readFully(head);
        n = ByteBuffer.wrap(head, 1, 4).getInt();
        kind = (char) head[0];
        if (kind != 'J' && kind != 'F' || n < 0 || n > (kind == 'J' ? 65536 : PIECE)) throw new IOException("bad message");
        if (data.length < n) data = new byte[n];
        in.readFully(data, 0, n);
        in.readFully(check);
        if (!MessageDigest.isEqual(check, check(readMac, read, head, data, n))) throw new IOException("bad check");
        if (kind == 'F') files(readFile, read++, data, n, data, 0);
        else {
            byte[] words = Arrays.copyOf(data, n);
            cipher(readKey, read++, words);
            said = new JSONObject(new String(words, "UTF-8"));
        }
    }

    /** Hanging up while more is coming could wipe out the last word. So hear the other one out for a moment. */
    void drain() {
        long end = System.nanoTime() + 3_000_000_000L;
        byte[] b = new byte[65536];
        try { while (System.nanoTime() < end && in.read(b) >= 0) { /* not wanted any more */ } } catch (IOException e) { /* gone */ }
    }

    synchronized void pour(byte[] piece, int n) throws IOException {
        byte[] head = ByteBuffer.allocate(5).put((byte) 'F').putInt(n).array(), whole = new byte[5 + n + 16];
        System.arraycopy(head, 0, whole, 0, 5);
        files(writeFile, written, piece, n, whole, 5);
        writeMac.update(Keys.number(written++));
        writeMac.update(whole, 0, 5 + n);
        System.arraycopy(writeMac.doFinal(), 0, whole, 5 + n, 16);
        out.write(whole);
    }

    synchronized void reply(JSONObject o) throws IOException {
        byte[] data = o.toString().getBytes("UTF-8");
        cipher(writeKey, written, data);
        send('J', data, data.length);
    }

    synchronized void send(char type, byte[] data, int n) throws IOException {
        byte[] head = ByteBuffer.allocate(5).put((byte) type).putInt(n).array();
        byte[] whole = new byte[5 + n + 16];
        System.arraycopy(head, 0, whole, 0, 5);
        System.arraycopy(data, 0, whole, 5, n);
        System.arraycopy(check(writeMac, written++, head, data, n), 0, whole, 5 + n, 16);
        out.write(whole);
    }
}
