package app.pindown;

import android.content.Context;
import android.net.*;
import android.os.SystemClock;
import java.io.IOException;
import java.net.*;
import java.util.*;
import java.util.concurrent.ConcurrentHashMap;

/**
 * The core rule of PinDown lives here: the phone never uses mobile data, because it costs money.
 *
 * Every connection to the internet is made by {@link #connect} and by nothing else. It only knows networks that are
 * Wi-Fi, are not mobile data, are not a VPN and are not metered (another phone's hotspot is mobile data as well).
 * iPhones do not say that their hotspot is one, but it always has the same addresses.
 * Each connection starts at the phone's own Wi-Fi address, so it cannot move to another network. When that Wi-Fi goes
 * or changes, everything still open is cut at once. There is no setting for any of this.
 */
final class Wifi extends ConnectivityManager.NetworkCallback {
    private final ConnectivityManager net;
    private final Map<Network, NetworkCapabilities> seen = new ConcurrentHashMap<>();
    private final Map<Network, Boolean> hotspots = new ConcurrentHashMap<>();
    private final Set<Web> running = ConcurrentHashMap.newKeySet();
    private volatile Network network;                       // the one Wi-Fi that may be used, or null
    volatile String why = "none";                           // without one: "none" or "metered"

    /** With a VPN on, the phone's own connection must be Wi-Fi as well. This one watches for the change to mobile data. */
    private final ConnectivityManager.NetworkCallback main = new ConnectivityManager.NetworkCallback() {
        @Override public void onCapabilitiesChanged(Network n, NetworkCapabilities c) { if (c.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR)) cut(); }
        @Override public void onLost(Network n) { cut(); }
    };

    Wifi(Context c) {
        net = c.getSystemService(ConnectivityManager.class);
        net.registerNetworkCallback(new NetworkRequest.Builder().addTransportType(NetworkCapabilities.TRANSPORT_WIFI)
                .addCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET).addCapability(NetworkCapabilities.NET_CAPABILITY_NOT_VPN).build(), this);
        net.registerDefaultNetworkCallback(main);
    }

    void close() {
        for (ConnectivityManager.NetworkCallback c : new ConnectivityManager.NetworkCallback[]{this, main})
            try { net.unregisterNetworkCallback(c); } catch (RuntimeException e) { /* was not registered */ }
        network = null;
        cut();
    }

    boolean ready() { return network != null; }

    /** The phone's address on its Wi-Fi, or "". */
    String address() {
        Network n = network;
        LinkProperties l = n == null ? null : net.getLinkProperties(n);
        if (l != null) for (LinkAddress a : l.getLinkAddresses()) if (a.getAddress() instanceof Inet4Address) return a.getAddress().getHostAddress();
        return "";
    }

    /** Are both ends in the same local network, or on the cable? Files never travel over mobile data, a VPN or the internet. */
    boolean near(Socket s) {
        InetAddress here = s.getLocalAddress(), there = s.getInetAddress();
        if (there == null || there.isLoopbackAddress()) return there != null;           // the cable, through adb
        if (!(here instanceof Inet4Address) || !(there instanceof Inet4Address)) return false;
        for (Network n : net.getAllNetworks()) {
            NetworkCapabilities c = net.getNetworkCapabilities(n);
            LinkProperties l = net.getLinkProperties(n);
            if (c == null || l == null || !c.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR) && !c.hasTransport(NetworkCapabilities.TRANSPORT_VPN)) continue;
            for (LinkAddress a : l.getLinkAddresses()) if (a.getAddress().equals(here)) return false;
        }
        byte[] a = here.getAddress(), b = there.getAddress();
        return there.isSiteLocalAddress() || there.isLinkLocalAddress() && here.isLinkLocalAddress() || a[0] == b[0] && a[1] == b[1];
    }

    static boolean allowed(NetworkCapabilities c) {
        return c != null && c.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) && !c.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR)
                && !c.hasTransport(NetworkCapabilities.TRANSPORT_VPN) && c.hasCapability(NetworkCapabilities.NET_CAPABILITY_NOT_METERED);
    }

    @Override public void onCapabilitiesChanged(Network n, NetworkCapabilities c) { seen.put(n, c); choose(); }
    @Override public void onLinkPropertiesChanged(Network n, LinkProperties l) { hotspots.put(n, hotspot(l)); choose(); }
    @Override public void onLost(Network n) { seen.remove(n); hotspots.remove(n); choose(); }

    /** 172.20.10.0/28 is every iPhone's hotspot, 192.168.43.x that of older Android phones. */
    static boolean hotspot(LinkProperties l) {
        for (LinkAddress a : l.getLinkAddresses()) {
            byte[] b = a.getAddress().getAddress();
            if (b.length == 4 && (b[0] == (byte) 172 && b[1] == 20 && b[2] == 10 && a.getPrefixLength() == 28 || b[0] == (byte) 192 && b[1] == (byte) 168 && b[2] == 43)) return true;
        }
        return false;
    }

    private synchronized void choose() {
        Network best = null, old = network;
        for (Map.Entry<Network, NetworkCapabilities> e : seen.entrySet()) if (allowed(e.getValue()) && Boolean.FALSE.equals(hotspots.get(e.getKey())) && (best == null || e.getKey().equals(old))) best = e.getKey();
        why = best != null ? null : seen.isEmpty() || !hotspots.keySet().containsAll(seen.keySet()) ? "none" : "metered";
        network = best;
        if (old != null && !old.equals(best)) cut();
    }

    private void cut() { for (Web w : running) w.close(); }
    void done(Web w) { running.remove(w); }

    /** While a VPN is on, Android may not let an app choose the network. Then the phone's own connection has to be Wi-Fi. */
    private boolean phoneIsOnWifi() {
        NetworkCapabilities c = net.getNetworkCapabilities(net.getActiveNetwork());
        return c != null && c.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) && !c.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR);
    }

    /** `known`: addresses the computer found, for when a VPN app makes looking up names slow or impossible. */
    Socket connect(Web w, String host, int port, List<InetAddress> known) throws IOException {
        running.add(w);
        Network n = network;
        LinkProperties mine = n == null ? null : net.getLinkProperties(n);
        if (mine == null) throw new IOException("no Wi-Fi");
        IOException last = new IOException("no address");
        int tries = 0;
        for (InetAddress there : find(n, host, known)) {
            InetAddress here = null;
            for (LinkAddress a : mine.getLinkAddresses())
                if (a.getAddress().getClass() == there.getClass() && !a.getAddress().isLinkLocalAddress()) here = a.getAddress();
            if (here == null || ++tries > 4) continue;
            Socket s = new Socket();
            try {
                try {
                    n.bindSocket(s);
                } catch (IOException e) {                   // refused because of a VPN. The Wi-Fi address below still ties it to Wi-Fi.
                    if (!phoneIsOnWifi()) throw e;
                    s.close();
                    s = new Socket();
                }
                s.bind(new InetSocketAddress(here, 0));
                s.setTcpNoDelay(true);
                s.connect(new InetSocketAddress(there, port), 6000);
                if (!n.equals(network) || !here.equals(s.getLocalAddress())) throw new IOException("Wi-Fi has changed");
                return s;
            } catch (IOException e) {
                last = e;
                s.close();
            }
        }
        throw last;
    }

    // ---- names

    private static final class Name {
        List<InetAddress> found;
        final long since = SystemClock.elapsedRealtime();
    }
    private final Map<String, Name> names = new HashMap<>();

    private List<InetAddress> find(Network n, String host, List<InetAddress> known) {
        Name name;
        synchronized (names) {
            name = names.get(host);
            if (name == null || SystemClock.elapsedRealtime() - name.since > 300000) {
                Name fresh = name = new Name();
                if (names.size() > 200) names.clear();
                names.put(host, name);
                Thread t = new Thread(() -> {
                    List<InetAddress> a = new ArrayList<>();
                    try { a = Arrays.asList(n.getAllByName(host)); } catch (IOException e) {
                        try { if (phoneIsOnWifi()) a = Arrays.asList(InetAddress.getAllByName(host)); } catch (IOException f) { /* the computer's will do */ }
                    }
                    synchronized (fresh) { fresh.found = a; fresh.notifyAll(); }
                });
                t.setDaemon(true);
                t.start();
            }
        }
        synchronized (name) {
            long left = (known.isEmpty() ? 12000 : 1200) - (SystemClock.elapsedRealtime() - name.since);
            if (name.found == null && left > 0) try { name.wait(left); } catch (InterruptedException e) { Thread.currentThread().interrupt(); }
            return name.found == null || name.found.isEmpty() ? known : name.found;
        }
    }
}
