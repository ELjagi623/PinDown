import android.net.LinkProperties;
import android.net.LocalServerSocket;
import android.net.LocalSocket;
import android.net.Network;
import android.os.IBinder;
import java.io.DataInputStream;
import java.io.File;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.lang.reflect.Method;
import java.net.Inet4Address;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.NetworkInterface;
import java.net.Socket;
import java.net.SocketException;
import java.util.Collections;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;

/** Opens connections to the internet for the computer at the cable, see app/roads.py. They leave from the phone's Wi-Fi and
 *  from nowhere else: every one is bound to its address and to its network, and closed when the address is gone.
 *  Started through adb, installed nowhere, and gone when the computer lets go. Arguments: name of the socket, Wi-Fi interface.
 *  The first line that comes in is a secret, which every connection has to know. */
public final class Relay {
    static final int MOST = 256;
    static final Map<Socket, InetAddress> open = new ConcurrentHashMap<>();
    static Object networks;             // the system's list of networks, or null if it cannot be asked
    static Method all, about;

    public static void main(String[] a) throws Exception {
        new File(System.getProperty("java.class.path", "")).delete();       // it is loaded, so nothing has to stay behind
        StringBuilder secret = new StringBuilder();
        for (int c; (c = System.in.read()) > ' '; ) secret.append((char) c);
        if (secret.length() < 16) return;
        ask();
        LocalServerSocket door = new LocalServerSocket(a[0]);
        start(() -> { try { while (System.in.read() >= 0) { } } catch (IOException e) { } System.exit(0); });
        start(() -> watch(a[1]));
        System.out.println("ready");
        while (true) {
            LocalSocket c = door.accept();
            start(() -> serve(c, secret.toString(), a[1]));
        }
    }

    static void start(Runnable r) {
        Thread t = new Thread(r);
        t.setDaemon(true);
        t.start();
    }

    static void ask() {
        try {
            IBinder b = (IBinder) Class.forName("android.os.ServiceManager").getMethod("getService", String.class).invoke(null, "connectivity");
            networks = Class.forName("android.net.IConnectivityManager$Stub").getMethod("asInterface", IBinder.class).invoke(null, b);
            all = networks.getClass().getMethod("getAllNetworks");
            about = networks.getClass().getMethod("getLinkProperties", Network.class);
        } catch (ReflectiveOperationException | RuntimeException e) { networks = null; }
    }

    /** Without this, Android would send even what has a Wi-Fi address over mobile data while Wi-Fi has no internet.
     *  So a phone where it cannot be done does not help. */
    static void keep(Socket s, String wifi) throws IOException {
        if (networks != null) try {
            for (Network n : (Network[]) all.invoke(networks)) {
                LinkProperties p = (LinkProperties) about.invoke(networks, n);
                if (p != null && wifi.equals(p.getInterfaceName())) { n.bindSocket(s); return; }
            }
        } catch (ReflectiveOperationException | RuntimeException e) { /* then not at all */ }
        throw new IOException("no Wi-Fi");
    }

    static InetAddress address(String wifi) throws IOException {
        NetworkInterface n = NetworkInterface.getByName(wifi);
        if (n != null && n.isUp())
            for (InetAddress i : Collections.list(n.getInetAddresses())) if (i instanceof Inet4Address) return i;
        throw new IOException("no Wi-Fi");
    }

    static void watch(String wifi) {
        while (true) {
            InetAddress now = null;
            try { Thread.sleep(1000); now = address(wifi); } catch (IOException | InterruptedException e) { /* gone */ }
            for (Map.Entry<Socket, InetAddress> e : open.entrySet()) if (!e.getValue().equals(now)) shut(e.getKey());
        }
    }

    static void serve(LocalSocket c, String secret, String wifi) {
        try (LocalSocket near = c; Socket far = new Socket()) {
            near.setSoTimeout(5000);
            DataInputStream in = new DataInputStream(near.getInputStream());
            OutputStream out = near.getOutputStream();
            String[] say = in.readUTF().split(" ");
            if (say.length != 3 || !say[0].equals(secret) || open.size() >= MOST) return;
            near.setSoTimeout(0);
            try {
                InetAddress here = address(wifi);
                keep(far, wifi);
                far.bind(new InetSocketAddress(here, 0));
                open.put(far, here);
                far.setTcpNoDelay(true);
                far.connect(new InetSocketAddress(InetAddress.getByName(say[1]), Integer.parseInt(say[2])), 6000);
            } catch (IOException e) { out.write(1); return; }
            out.write(0);
            Thread up = new Thread(() -> {
                try { pump(in, far.getOutputStream()); far.shutdownOutput(); } catch (IOException e) { shut(far); }
            });
            up.setDaemon(true);
            up.start();
            pump(far.getInputStream(), out);
            near.shutdownOutput();
            up.join(5000);
            open.remove(far);
        } catch (IOException | InterruptedException | RuntimeException e) { /* the other side sees the end */ }
        finally { open.keySet().removeIf(Socket::isClosed); }
    }

    static void shut(Socket s) { try { s.close(); } catch (IOException e) { } }

    static void pump(InputStream in, OutputStream out) throws IOException {
        byte[] b = new byte[65536];
        for (int n; (n = in.read(b)) >= 0; ) out.write(b, 0, n);
    }
}
