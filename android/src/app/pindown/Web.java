package app.pindown;

import java.io.*;
import java.net.InetAddress;
import java.net.Socket;
import java.net.URL;
import java.util.*;
import javax.net.ssl.HttpsURLConnection;
import javax.net.ssl.SSLException;
import javax.net.ssl.SSLSocket;
import javax.net.ssl.SSLSocketFactory;

/** One GET request. Done by hand so that its connection comes from {@link Wifi}. Redirects are left to the computer. */
final class Web implements Closeable {
    final Map<String, String> headers = new LinkedHashMap<>();      // names in lower case
    int code;
    InputStream body;
    private final Wifi wifi;
    private volatile Socket socket;
    private volatile Socket line;                          // the same without encryption
    private volatile boolean closed;

    Web(Wifi wifi, URL url, Map<String, String> ask, List<InetAddress> known) throws IOException {
        this.wifi = wifi;
        boolean safe = url.getProtocol().equals("https");
        int port = url.getPort() > 0 ? url.getPort() : safe ? 443 : 80;
        String host = url.getHost();
        try {
            socket = line = wifi.connect(this, host.replace("[", "").replace("]", ""), port, known);
            if (closed) throw new IOException("closed");
            socket.setSoTimeout(15000);
            if (safe) {
                SSLSocket s = (SSLSocket) ((SSLSocketFactory) SSLSocketFactory.getDefault()).createSocket(socket, host, port, true);
                socket = s;
                s.startHandshake();
                if (!HttpsURLConnection.getDefaultHostnameVerifier().verify(host, s.getSession())) throw new SSLException("wrong certificate");
            }
            StringBuilder q = new StringBuilder("GET " + (url.getFile().isEmpty() ? "/" : url.getFile().startsWith("?") ? "/" + url.getFile() : url.getFile()) + " HTTP/1.1\r\n");
            q.append("Host: ").append(host).append(url.getPort() > 0 ? ":" + port : "").append("\r\n");
            for (Map.Entry<String, String> h : ask.entrySet()) q.append(clean(h.getKey())).append(": ").append(clean(h.getValue())).append("\r\n");
            q.append("Accept-Encoding: identity\r\nConnection: close\r\n\r\n");
            socket.getOutputStream().write(q.toString().getBytes("UTF-8"));
            InputStream in = new BufferedInputStream(socket.getInputStream(), 65536);
            do {
                headers.clear();
                String[] first = line(in).split(" ", 3);
                if (first.length < 2 || !first[0].startsWith("HTTP/")) throw new IOException("not HTTP");
                code = Integer.parseInt(first[1]);
                for (String l; !(l = line(in)).isEmpty(); ) {
                    int i = l.indexOf(':');
                    if (i > 0 && headers.size() < 100) headers.put(l.substring(0, i).trim().toLowerCase(Locale.ROOT), l.substring(i + 1).trim());
                }
            } while (code < 200);
            String size = headers.get("content-length");
            body = "chunked".equalsIgnoreCase(headers.get("transfer-encoding")) ? new Chunks(in) : new Part(in, size == null ? Long.MAX_VALUE : Long.parseLong(size));
        } catch (IOException | RuntimeException e) {
            close();
            throw e instanceof IOException ? (IOException) e : new IOException(e);
        }
    }

    private static String clean(String s) { return s.replaceAll("[\\r\\n]", ""); }

    private static String line(InputStream in) throws IOException {
        ByteArrayOutputStream b = new ByteArrayOutputStream();
        for (int c; (c = in.read()) != '\n'; ) {
            if (c < 0 || b.size() > 65536) throw new EOFException();
            if (c != '\r') b.write(c);
        }
        return b.toString("ISO-8859-1");
    }

    @Override public void close() {
        closed = true;
        wifi.done(this);
        // The line first: the encrypted socket wants to say goodbye, which Android forbids on the main thread, and nothing
        // more may be sent when Wi-Fi has gone.
        for (Socket s : new Socket[]{line, socket})
            try { if (s != null) s.close(); } catch (IOException | RuntimeException e) { /* gone already */ }
    }

    private static class Part extends InputStream {
        final InputStream in;
        long left;
        Part(InputStream in, long left) { this.in = in; this.left = left; }
        @Override public int read() throws IOException { byte[] b = new byte[1]; return read(b, 0, 1) < 0 ? -1 : b[0] & 255; }
        @Override public int read(byte[] b, int at, int n) throws IOException {
            if (left <= 0) return -1;
            int got = in.read(b, at, (int) Math.min(n, left));
            if (got > 0) left -= got;
            return got;
        }
    }

    private static final class Chunks extends Part {
        private boolean first = true, over;
        Chunks(InputStream in) { super(in, 0); }
        @Override public int read(byte[] b, int at, int n) throws IOException {
            if (over) return -1;
            if (left == 0) {
                if (!first) line(in);
                first = false;
                left = Long.parseLong(line(in).split(";")[0].trim(), 16);
                if (left == 0) { over = true; return -1; }
            }
            return super.read(b, at, n);
        }
    }
}
