package app.pindown;

import android.content.Context;
import android.content.Intent;
import android.net.NetworkInfo;
import android.net.wifi.WpsInfo;
import android.net.wifi.p2p.*;
import android.os.*;
import android.util.Log;
import java.util.Arrays;

/**
 * Joins the private network the computer opens when the router keeps the two apart. The phone stays on its Wi-Fi meanwhile.
 *
 * Newer computers open a network with a name and password that both know from the pairing code: nobody else is ever
 * contacted. Otherwise the phone has to look around and picks exactly the computer whose signal it heard.
 */
final class Direct {
    static final int LOOK = 1, PASSWORD = 2;                // what the computer has open
    private final HelpService service;
    private final WifiP2pManager manager;
    private final Handler main = new Handler(Looper.getMainLooper());
    private WifiP2pManager.Channel channel;
    private boolean joined, joining;
    private long next;                                      // not before this time
    private int failed;
    private String network;                                 // its name
    private Keys caller;
    private byte[] callerName;

    Direct(HelpService s) {
        service = s;
        manager = s.getSystemService(WifiP2pManager.class);
    }

    boolean joined() { return joined; }

    /** `call`: the signal after the id and `how`: 4 bytes for the computer's name, 10 for the secret of its network. */
    void join(Keys k, int how, byte[] call) {
        long now = SystemClock.elapsedRealtime();
        if (manager == null || joined || joining || now < next) return;
        if (channel == null) channel = manager.initialize(service, Looper.getMainLooper(), () -> channel = null);
        if (channel == null) return;
        byte[] secret = k.unveil(Arrays.copyOfRange(call, 4, 14));
        caller = k; callerName = null;
        network = Keys.network(secret);
        joining = true;
        try {
            if ((how & PASSWORD) != 0 && Build.VERSION.SDK_INT >= 29) {
                WifiP2pConfig c = new WifiP2pConfig.Builder().setNetworkName(network).setPassphrase(Keys.password(secret)).build();
                manager.connect(channel, c, or("join"));
                giveUpAfter(15000);
            } else if ((how & LOOK) != 0) {
                callerName = Arrays.copyOf(call, 4);
                manager.discoverPeers(channel, or("look around"));
                giveUpAfter(5000);                          // starting anew finds a network that opened meanwhile
            } else joining = false;
        } catch (RuntimeException e) {                      // a permission is missing
            joining = false;
            next = now + 30000;
            Log.w(HelpService.TAG, "join: " + e);
        }
    }

    private WifiP2pManager.ActionListener or(String what) {
        return new WifiP2pManager.ActionListener() {
            @Override public void onSuccess() { }
            @Override public void onFailure(int why) { Log.w(HelpService.TAG, what + " failed " + why); joining = false; later(); tidy(); }
        };
    }

    /** Our own network may still be there from before the app was restarted. Those of other apps are left alone. */
    private void tidy() {
        if (channel != null) try {
            manager.requestGroupInfo(channel, g -> { if (g != null && !g.isGroupOwner() && g.getNetworkName().startsWith("DIRECT-PD-") && !joined) manager.removeGroup(channel, null); });
        } catch (RuntimeException e) { Log.w(HelpService.TAG, "tidy: " + e); }
    }

    private void giveUpAfter(int ms) { main.removeCallbacks(stuck); main.postDelayed(stuck, ms); }
    private final Runnable stuck = () -> { if (!joined) { leave(); later(); } };

    /** Try again soon, then less and less often. */
    private void later() { next = SystemClock.elapsedRealtime() + Math.min(60000, 500L << Math.min(failed++, 7)); }

    /** Only the very computer that called: its signal names it, protected by the pairing code. */
    void seen() {
        if (joined || !joining || callerName == null) return;
        try {
            manager.requestPeers(channel, all -> {
                byte[] name = callerName;
                if (name == null || !joining) return;
                WifiP2pDevice it = null;
                for (WifiP2pDevice d : all.getDeviceList()) {
                    if (!d.isGroupOwner() || d.status != WifiP2pDevice.AVAILABLE || !Arrays.equals(name, Keys.nameMark(caller, d.deviceName))) continue;
                    if (it != null) return;                 // two computers with the same name: rather none than the wrong one
                    it = d;
                }
                if (it == null) return;
                callerName = null;                          // ask once
                WifiP2pConfig c = new WifiP2pConfig();
                c.deviceAddress = it.deviceAddress;
                c.wps.setup = WpsInfo.PBC;
                c.groupOwnerIntent = 0;
                manager.connect(channel, c, or("join"));
                giveUpAfter(25000);
            });
        } catch (RuntimeException e) {
            Log.w(HelpService.TAG, "join: " + e);
        }
    }

    void changed(Intent i) {
        NetworkInfo n = i.getParcelableExtra(WifiP2pManager.EXTRA_NETWORK_INFO);
        WifiP2pGroup g = i.getParcelableExtra(WifiP2pManager.EXTRA_WIFI_P2P_GROUP);
        boolean now = n != null && n.isConnected() && network != null && g != null && network.equals(g.getNetworkName());
        if (now == joined) return;                          // or it belongs to another app: none of our business
        joined = now;
        joining = false;
        main.removeCallbacks(stuck);
        Log.i(HelpService.TAG, joined ? "joined the computer's network" : "left the computer's network");
        if (!joined) next = SystemClock.elapsedRealtime() + 1000;
    }

    /** The computer has spoken to us, so everything is fine. */
    void works() { failed = 0; }

    void leave() {
        main.removeCallbacks(stuck);
        callerName = null;
        if (channel != null) try {
            if (joining) { manager.stopPeerDiscovery(channel, null); manager.cancelConnect(channel, null); }
            if (joined) manager.removeGroup(channel, null);
        } catch (RuntimeException e) { Log.w(HelpService.TAG, "leave: " + e); }
        joined = joining = false;
    }

    /** Wi-Fi Direct costs power as long as somebody holds on to it. */
    void rest() {
        leave();
        if (channel != null && Build.VERSION.SDK_INT >= 27) channel.close();
        channel = null;
        failed = 0; next = 0;
    }
}
