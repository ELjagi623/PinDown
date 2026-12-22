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
import javax.crypto.Mac;
import org.json.JSONObject;

/**
 * One connection from the computer. Both sides prove that they know the pairing code; every message carries
 * a check value, so nobody on the way can change what is downloaded, and requests (which contain links) are encrypted.
 * Both sides add something random and count their messages, so nothing recorded can be used again.
 *
 * Message: type, length (4 bytes), data, check (16 bytes). J = JSON, D = data, E = end.
 */
final class Link {
    private final DataInputStream in;
    private final DataOutputStream out;
    private final byte[] readKey;
    private final Mac readMac, writeMac;
    private final byte[] writeKey;
    private long read, written;
    final Keys keys;                                        // of the computer at the other end

    Link(InputStream from, OutputStream to, List<Keys> known) throws IOException {
        in = new DataInputStream(new BufferedInputStream(from));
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

    void reply(JSONObject o) throws IOException {
        byte[] data = o.toString().getBytes("UTF-8");
        cipher(writeKey, written, data);
        send('J', data, data.length);
    }

    void send(char type, byte[] data, int n) throws IOException {
        byte[] head = ByteBuffer.allocate(5).put((byte) type).putInt(n).array();
        byte[] whole = new byte[5 + n + 16];
        System.arraycopy(head, 0, whole, 0, 5);
        System.arraycopy(data, 0, whole, 5, n);
        System.arraycopy(check(writeMac, written++, head, data, n), 0, whole, 5 + n, 16);
        out.write(whole);
    }
}
