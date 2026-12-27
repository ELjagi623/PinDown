package app.pindown;

import android.Manifest;
import android.app.*;
import android.bluetooth.BluetoothAdapter;
import android.bluetooth.BluetoothManager;
import android.bluetooth.le.*;
import android.content.*;
import android.content.pm.PackageManager;
import android.content.pm.ServiceInfo;
import android.graphics.Color;
import android.net.wifi.WifiManager;
import android.net.wifi.p2p.WifiP2pManager;
import android.os.*;
import android.util.Log;
import java.io.*;
import java.net.*;
import java.util.*;
import java.util.concurrent.*;
import java.util.concurrent.atomic.AtomicInteger;
import org.json.JSONArray;
import org.json.JSONObject;

/**
 * Waits in the background until a paired computer asks for help, then downloads parts of files over the
 * phone's Wi-Fi and passes them on. Nothing is stored here, and mobile data is never used: see Wifi.
 */
public class HelpService extends Service {
    static final int PORT = 47330;
    static final String TAG = "PinDown";
    private static final int LOW = 15;                      // per cent of battery
    private static final int GONE = 40000;                  // milliseconds without a computer until its bars go away
    static volatile boolean front;                          // the app is on the screen
    static volatile HelpService self;
    static volatile long passed;                            // bytes handed to the computer since the service started
    static volatile String problem;                         // null or "bluetooth"
    static final AtomicInteger open = new AtomicInteger();  // parts being downloaded right now

    Wifi wifi;
    Post post;
    private Direct direct;
    private Handler main;
    private ServerSocket server;
    private DatagramSocket ear;
    private final ExecutorService crew = Executors.newCachedThreadPool();
    private final Semaphore room = new Semaphore(64);       // strangers cannot fill the phone with connections
    private BluetoothLeScanner scanner;
    private volatile long rung, used;                       // when a computer last called, last sent work
    private long since, deaf;                               // calling since; not listening until
    static final Map<String, Long> met = new ConcurrentHashMap<>();         // computer -> when it last spoke to us
    private static final Map<String, SocketAddress> askers = new ConcurrentHashMap<>();     // computer -> where it asks from
    private PowerManager.WakeLock awake;
    private WifiManager.WifiLock fast;
    private WifiManager.MulticastLock hears;
    private long shown, shownAt;
    private String last;

    /** Is there a computer to help, something to send, or a list of downloads to show? */
    static boolean needed(Context c) {
        return Meeting.open || !Store.keys(c).isEmpty() && (front || Store.on(c) || !Store.links(c).isEmpty() || !Files.waiting(null).isEmpty() || Files.moving.get() > 0);
    }

    static void start(Context c) {
        if (!needed(c)) return;
        try {
            c.startForegroundService(new Intent(c, HelpService.class));
        } catch (RuntimeException e) {                      // Android may forbid it from the background
            Log.w(TAG, "not started: " + e);
        }
    }

    static void restart(Context c) {
        c.stopService(new Intent(c, HelpService.class));
        start(c);
    }

    @Override public IBinder onBind(Intent i) { return null; }

    @Override public int onStartCommand(Intent i, int flags, int id) {
        if (i != null && "rescan".equals(i.getAction())) { listen(); Update.look(this, 0); }
        if (i != null && "stop".equals(i.getAction()) && i.getData() != null) Files.stop(this, i.getData().getSchemeSpecificPart());
        return START_STICKY;
    }

    @Override public void onCreate() {
        super.onCreate();
        main = new Handler(Looper.getMainLooper());
        NotificationChannel quiet = new NotificationChannel("help", getString(R.string.channel), NotificationManager.IMPORTANCE_LOW);
        quiet.setShowBadge(false);
        getSystemService(NotificationManager.class).createNotificationChannel(quiet);
        try {
            // Up to Android 12, Wi-Fi Direct is only open to apps that could also ask for the location.
            if (Build.VERSION.SDK_INT >= 29) startForeground(1, note(calm()), ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE
                    | (Build.VERSION.SDK_INT < 33 && checkSelfPermission(Manifest.permission.ACCESS_FINE_LOCATION) == PackageManager.PERMISSION_GRANTED ? ServiceInfo.FOREGROUND_SERVICE_TYPE_LOCATION : 0));
            else startForeground(1, note(calm()));
        } catch (RuntimeException e) {                      // a permission is missing: the app asks for it
            Log.w(TAG, "no foreground: " + e);
            stopSelf();
            return;
        }
        self = this;
        passed = 0;
        awake = getSystemService(PowerManager.class).newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "PinDown:help");
        awake.setReferenceCounted(false);
        WifiManager w = (WifiManager) getApplicationContext().getSystemService(WIFI_SERVICE);
        fast = w.createWifiLock(WifiManager.WIFI_MODE_FULL_HIGH_PERF, "PinDown:help");
        fast.setReferenceCounted(false);
        hears = w.createMulticastLock("PinDown:help");      // questions to everybody on the network arrive only with this
        hears.setReferenceCounted(false);
        wifi = new Wifi(this);
        direct = new Direct(this);
        post = new Post(this);
        Shade.clean(this);
        Board.ear = ear();
        Board.look = Board.CLOSED;                          // so that `eye` tells the computers
        eye();
        IntentFilter f = new IntentFilter(BluetoothAdapter.ACTION_STATE_CHANGED);
        f.addAction(WifiP2pManager.WIFI_P2P_CONNECTION_CHANGED_ACTION);
        f.addAction(WifiP2pManager.WIFI_P2P_PEERS_CHANGED_ACTION);
        f.addAction(Intent.ACTION_SCREEN_ON);
        f.addAction(Intent.ACTION_SCREEN_OFF);
        f.addAction(Intent.ACTION_POWER_CONNECTED);
        f.addAction(Intent.ACTION_POWER_DISCONNECTED);
        if (Build.VERSION.SDK_INT >= 33) registerReceiver(events, f, RECEIVER_EXPORTED); else registerReceiver(events, f);
        crew.execute(this::serve);
        crew.execute(this::answerCalls);
        listen();
        post.update(!Store.links(this).isEmpty());
        hear();
        Update.look(this, 0);
        work(() -> { Files.lost(this); Files.tidy(this); });
    }

    @Override public void onDestroy() {
        if (self == this) {
            self = null;
            main.removeCallbacksAndMessages(null);
            Board.ear = null;
            Board.hangUp();
            Shade.clean(this);
            try { unregisterReceiver(events); } catch (RuntimeException e) { /* was not registered */ }
            quiet();
            post.close();
            direct.rest();
            wifi.close();
            alarm(false);
            crew.shutdownNow();
            rest();
            if (hears.isHeld()) hears.release();
            try { if (server != null) server.close(); } catch (IOException e) { /* closing anyway */ }
            if (ear != null) ear.close();
        }
        super.onDestroy();
    }

    void work(Runnable r) { try { crew.execute(r); } catch (RejectedExecutionException e) { /* shutting down */ } }

    // ---- being called: Bluetooth when the devices cannot reach each other, else a question on the network

    /** (Re)start listening. The radio itself looks for our signal, so the phone can sleep. */
    private void listen() {
        quiet();
        problem = null;
        alarm(false);
        if (!Store.radio(this)) return;                     // an ordinary network needs no Bluetooth
        BluetoothManager m = getSystemService(BluetoothManager.class);
        BluetoothAdapter a = m == null ? null : m.getAdapter();
        boolean allowed = Build.VERSION.SDK_INT < 31 || checkSelfPermission(Manifest.permission.BLUETOOTH_SCAN) == PackageManager.PERMISSION_GRANTED;
        scanner = a != null && a.isEnabled() && allowed ? a.getBluetoothLeScanner() : null;
        problem = scanner == null ? "bluetooth" : null;
        if (scanner == null || !Store.on(this)) return;
        try { scanner.stopScan(bell()); } catch (RuntimeException e) { /* none left from an earlier run */ }
        List<ScanFilter> f = new ArrayList<>();
        for (Keys k : Store.keys(this)) {
            byte[] want = {'P', 'D', k.id[0], k.id[1], k.id[2], k.id[3]}, mask = new byte[6];
            Arrays.fill(mask, (byte) 0xFF);
            f.add(new ScanFilter.Builder().setManufacturerData(0xFFFF, want, mask).build());
        }
        if (f.isEmpty()) return;
        try {
            // The system delivers what it hears as a broadcast. That also wakes an app that was frozen to save power.
            int r = scanner.startScan(f, new ScanSettings.Builder().setScanMode(ScanSettings.SCAN_MODE_LOW_POWER).build(), bell());
            if (r != 0) Log.w(TAG, "scan failed " + r);
        } catch (RuntimeException e) {
            Log.w(TAG, "scan: " + e);
            problem = "bluetooth";
        }
        alarm(true);                                        // Android slows a scan down after half an hour
    }

    private void quiet() {
        try { if (scanner != null) scanner.stopScan(bell()); } catch (RuntimeException e) { /* Bluetooth is off */ }
        scanner = null;
    }

    private PendingIntent bell() {
        return PendingIntent.getBroadcast(this, 2, new Intent(this, Bell.class),
                PendingIntent.FLAG_UPDATE_CURRENT | (Build.VERSION.SDK_INT >= 31 ? PendingIntent.FLAG_MUTABLE : 0));
    }

    private void alarm(boolean on) {
        AlarmManager am = getSystemService(AlarmManager.class);
        PendingIntent p = PendingIntent.getService(this, 1, new Intent(this, HelpService.class).setAction("rescan"),
                PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        am.cancel(p);
        if (on) am.setAndAllowWhileIdle(AlarmManager.ELAPSED_REALTIME_WAKEUP, SystemClock.elapsedRealtime() + 25 * 60000, p);
    }

    /** A computer wants help. `how`: what it has open for us, see Direct. */
    void called(Keys k, int how, byte[] call) {
        if (self != this || !Store.on(this)) return;
        String no = refusal();
        if (no != null) {                                   // tell it why instead of joining for nothing
            post.tell(k, no.equals("low") ? Post.LOW : no.equals("metered") ? Post.METERED : Post.NO_WIFI);
            return;
        }
        // Calls that never lead to a proven computer (a recording, or one that cannot be reached) must not cost the battery.
        long now = SystemClock.elapsedRealtime();
        if (now < deaf) return;
        if (now - rung > 30000) since = now;
        if (now - since > 90000 && used < since) { deaf = now + 180000; return; }
        rung = now;
        wakeUp();
        if (how != 0 && call != null) direct.join(k, how, call);
    }

    /** Why this phone does not help right now, or null. */
    String refusal() { return low() ? "low" : wifi.ready() ? null : wifi.why; }

    private void answerCalls() {
        byte[] data = new byte[64];
        try {
            ear = new DatagramSocket(null);
            ear.setReuseAddress(true);
            ear.bind(new InetSocketAddress(PORT));
            while (self == this) {
                DatagramPacket p = new DatagramPacket(data, data.length);
                ear.receive(p);
                byte[] d = Arrays.copyOf(data, p.getLength());
                if (d.length == 41 && d[0] == 'P' && d[1] == 'D' && d[2] == '?' && d[3] == '3') { sayHow(d, p); continue; }
                if (d.length == 12 && d[0] == 'P' && d[1] == 'D' && d[2] == '?' && d[3] == '4') { sayWho(d, p); continue; }
                if (d.length != 40 || d[0] != 'P' || d[1] != 'D' || d[2] != '?') continue;
                for (Keys k : Store.keys(this)) {
                    byte[] question = Arrays.copyOf(d, 24);
                    if (!Arrays.equals(k.id, Arrays.copyOfRange(d, 4, 8))
                            || !Arrays.equals(Arrays.copyOf(Keys.mac(k.key, question), 16), Arrays.copyOfRange(d, 24, 40))) continue;
                    byte[] a = Arrays.copyOf(Keys.mac(k.key, Keys.text("here"), question), 16);
                    ear.send(new DatagramPacket(a, a.length, p.getSocketAddress()));
                    main.post(() -> called(k, 0, null));
                }
            }
        } catch (IOException e) {
            if (self == this) Log.w(TAG, "calls: " + e);
        }
    }

    /** A light question: is this phone here, how is it, and has it something for the computer? Nothing wakes up for that. */
    private void sayHow(byte[] d, DatagramPacket from) throws IOException {
        for (Keys k : Store.keys(this)) {
            byte[] question = Arrays.copyOf(d, 24);
            if (!Arrays.equals(k.id, Arrays.copyOfRange(d, 4, 8))
                    || !Arrays.equals(Arrays.copyOf(Keys.mac(k.key, question), 16), Arrays.copyOfRange(d, 24, 40))) continue;
            String no = Store.on(this) ? refusal() : "off";
            byte[] how = {(byte) Math.max(0, Arrays.asList("", "low", "none", "metered", "off").indexOf(no == null ? "" : no)),
                    (byte) Math.min(100, Store.links(this, k).size() + Files.waiting(k).size() + (Board.of(Keys.hex(k.id)).longing() ? 1 : 0))};
            byte[] a = Meeting.join(Keys.text("PD:3"), Meeting.join(Arrays.copyOf(Keys.mac(k.key, Keys.text("there"), question, how), 16), how));
            ear.send(new DatagramPacket(a, a.length, from.getSocketAddress()));
            asker(Keys.hex(k.id), from);
            met.put(Keys.hex(k.id), SystemClock.elapsedRealtime());
        }
    }

    /** A computer looks for phones to pair with. Only while the screen for that is open. */
    private void sayWho(byte[] d, DatagramPacket from) throws IOException {
        if (!Meeting.open) return;
        try {
            byte[] a = Meeting.join(new byte[]{'P', 'D', '=', '4'}, Meeting.join(Arrays.copyOfRange(d, 4, 12),
                    new JSONObject().put("id", Store.id(this)).put("name", Store.name(this)).toString().getBytes("UTF-8")));
            ear.send(new DatagramPacket(a, a.length, from.getSocketAddress()));
        } catch (org.json.JSONException e) { throw new IOException(e); }
    }

    /** There is a link or a file for a computer: tell it, over the network it last asked from and by Bluetooth. */
    void news() {
        post.update(true);
        work(() -> {
            for (Keys k : Store.keys(this)) {
                SocketAddress there = askers.get(Keys.hex(k.id));
                if (there == null || nothing(k) || ear == null) continue;
                byte[] a = knock(k);
                try { for (int i = 0; i < 3 && !nothing(k) && Files.moving.get() == 0; i++) { ear.send(new DatagramPacket(a, a.length, there)); SystemClock.sleep(700); } }
                catch (IOException e) { /* it asks again anyway */ }
            }
        });
    }

    private static byte[] knock(Keys k) {
        byte[] random = new byte[16];
        new java.security.SecureRandom().nextBytes(random);
        return Meeting.join(Keys.text("PD!3"), Meeting.join(random, Arrays.copyOf(Keys.mac(k.key, Keys.text("knock"), random), 16)));
    }

    /** Remembered, so that the app can call the computer as soon as it is opened. */
    private void asker(String computer, DatagramPacket from) {
        if (from.getSocketAddress().equals(askers.put(computer, from.getSocketAddress()))) return;
        Store.all(this).edit().putString("asker " + computer, from.getAddress().getHostAddress() + " " + from.getPort()).apply();
    }

    private SocketAddress asker(String computer) {
        SocketAddress a = askers.get(computer);
        String[] s = Store.all(this).getString("asker " + computer, "").split(" ");
        try { return a != null || s.length != 2 ? a : new InetSocketAddress(InetAddress.getByName(s[0]), Integer.parseInt(s[1])); }
        catch (IOException | RuntimeException e) { return null; }
    }

    // ---- the downloads of the computers, see Board

    /** How much does this phone want to know? With the screen off, only what has changed: every message wakes the phone. */
    void eye() {
        Board.lang = getString(R.string.lang);
        for (Keys k : Store.keys(this)) Board.of(Keys.hex(k.id));
        boolean bars = Shade.progress(this);
        Board.look(front ? Board.LIST : bars && getSystemService(PowerManager.class).isInteractive() ? Board.NOTE : bars || Shade.ends(this) ? Board.CHANGES : Board.CLOSED);
    }

    private Board.Ear ear() {
        return new Board.Ear() {
            @Override public void changed(Board b, List<Board.End> ends) {
                if (self != HelpService.this) return;
                String name = "";
                List<Keys> known = Store.keys(HelpService.this);
                for (Keys k : known) if (known.size() > 1 && Keys.hex(k.id).equals(b.computer)) name = k.name;
                Shade.show(HelpService.this, b, name, ends);
                if (!b.connected()) main.postDelayed(() -> {
                    if (b.connected()) return;
                    for (Board.Job j : b.jobs) if (j.moves()) { Shade.drop(HelpService.this, b.computer); return; }
                }, GONE);
            }

            /** Over the network it last asked from. At the cable, the computer looks in every two seconds by itself. */
            @Override public void knock(Board b) {
                work(() -> {
                    for (Keys k : Store.keys(HelpService.this)) {
                        SocketAddress there = asker(Keys.hex(k.id));
                        if (!Keys.hex(k.id).equals(b.computer) || there == null) continue;
                        byte[] a = HelpService.knock(k);
                        try { for (int i = 0; i < 4 && b.longing(); i++) { if (HelpService.this.ear != null) HelpService.this.ear.send(new DatagramPacket(a, a.length, there)); SystemClock.sleep(1200); } }
                        catch (IOException e) { /* it asks again anyway */ }
                    }
                });
            }

            @Override public void work(Runnable r) { HelpService.this.work(r); }
        };
    }

    private boolean nothing(Keys k) { return Store.links(this, k).isEmpty() && Files.waiting(k).isEmpty(); }

    /** Questions to everybody on the network arrive only with this lock, and it costs power while the phone sleeps. */
    void hear() {
        if (self != this) return;
        Intent b = registerReceiver(null, new IntentFilter(Intent.ACTION_BATTERY_CHANGED));
        boolean want = Meeting.open || awake.isHeld() || getSystemService(PowerManager.class).isInteractive()
                || b != null && b.getIntExtra(BatteryManager.EXTRA_PLUGGED, 0) != 0;
        if (want && !hears.isHeld()) hears.acquire();
        else if (!want && hears.isHeld()) hears.release();
    }

    private final BroadcastReceiver events = new BroadcastReceiver() {
        @Override public void onReceive(Context c, Intent i) {
            String a = String.valueOf(i.getAction());
            if (a.equals(BluetoothAdapter.ACTION_STATE_CHANGED)) {
                int now = i.getIntExtra(BluetoothAdapter.EXTRA_STATE, 0);
                if (now == BluetoothAdapter.STATE_ON || now == BluetoothAdapter.STATE_OFF) { listen(); post.close(); post.update(false); }
            } else if (a.equals(Intent.ACTION_SCREEN_ON)) { if (scanner == null) listen(); hear(); eye(); }
            else if (a.equals(Intent.ACTION_SCREEN_OFF)) { hear(); eye(); }
            else if ( a.equals(Intent.ACTION_POWER_CONNECTED) || a.equals(Intent.ACTION_POWER_DISCONNECTED)) hear();
            else if (a.equals(WifiP2pManager.WIFI_P2P_PEERS_CHANGED_ACTION)) direct.seen();
            else if (a.equals(WifiP2pManager.WIFI_P2P_CONNECTION_CHANGED_ACTION)) direct.changed(i);
        }
    };

    // ---- work

    private void serve() {
        try {
            for (int i = 0; server == null; i++) {              // after a restart the port may still be taken for a moment
                ServerSocket s = new ServerSocket();
                s.setReuseAddress(true);
                try { s.bind(new InetSocketAddress(PORT), 64); server = s; }
                catch (IOException e) { s.close(); if (i > 40 || self != this) throw e; SystemClock.sleep(250); }
            }
            while (self == this) {
                Socket s = server.accept();
                if (!room.tryAcquire()) { s.close(); continue; }
                work(() -> {
                    try {
                        s.setSoTimeout(20000);
                        s.setTcpNoDelay(true);
                        PushbackInputStream in = new PushbackInputStream(s.getInputStream(), 4);
                        byte[] first = new byte[4];
                        new DataInputStream(in).readFully(first);
                        if (Arrays.equals(first, Keys.text("PNDP"))) {
                            Meeting.hold(this, s, in, s.getOutputStream());
                            main.post(() -> { listen(); hear(); });
                            return;
                        }
                        in.unread(first);
                        talk(in, s.getOutputStream(), s.getInetAddress().isLoopbackAddress() ? Reach.CABLE : wifi.near(s) ? Reach.NETWORK : Reach.FAR, s, () -> { });
                    } catch (Exception e) { /* the computer simply asks again */
                    } finally {
                        room.release();
                        try { s.close(); } catch (IOException e) { /* gone already */ }
                    }
                });
            }
        } catch (IOException e) {
            if (self == this) Log.w(TAG, "serve: " + e);
        }
    }

    enum Reach { NETWORK, FAR, CABLE, BLUETOOTH }           // FAR: not in the same local network, as far as this phone can tell

    /** Answers one computer until it hangs up. Parts of files are too much for Bluetooth. */
    void talk(InputStream in, OutputStream out, Reach way, Socket line, Runnable after) {
        try {
            Link link = new Link(in, out, Store.keys(this));
            while (true) {
                JSONObject q = link.request();              // throws when the computer hangs up or cannot prove who it is
                String what = q.optString("do");
                if (what.equals("board") && (way == Reach.NETWORK || way == Reach.CABLE)) {     // stays for as long as something is downloaded, without keeping the phone awake
                    met.put(Keys.hex(link.keys.id), SystemClock.elapsedRealtime());
                    line.setSoTimeout(150000);
                    Board.of(Keys.hex(link.keys.id)).hold(link, line, q);
                    return;
                }
                if (way != Reach.CABLE || what.equals("fetch")) {      // on the cable the computer looks in every few seconds; that must not keep the phone awake
                    used = SystemClock.elapsedRealtime();
                    main.post(() -> { wakeUp(); direct.works(); });
                }
                if (what.equals("hello") || what.equals("begin")) Store.name(this, link.keys, q.optString("name"));     // elsewhere it is that of a file
                met.put(Keys.hex(link.keys.id), SystemClock.elapsedRealtime());
                if (what.equals("hello")) Board.of(Keys.hex(link.keys.id)).told(q);
                if (q.has("radio") && q.getBoolean("radio") != link.keys.radio) {      // the switch on the computer
                    Store.radio(this, link.keys, q.getBoolean("radio"));
                    main.post(this::listen);
                }
                if (what.equals("fetch") && way != Reach.BLUETOOTH) { fetch(link, q); return; }
                else if (what.equals("put") && way != Reach.BLUETOOTH) Files.take(this, link, q, way != Reach.FAR);
                else if (what.equals("files")) link.reply(way == Reach.NETWORK || way == Reach.CABLE ? Files.list(link.keys) : new JSONObject());
                else if (what.equals("give") && (way == Reach.NETWORK || way == Reach.CABLE)) Files.give(this, link, q);
                else if (what.equals("links")) link.reply(links(link.keys));
                else if (what.equals("took")) {
                    Set<Integer> done = new HashSet<>();
                    JSONArray a = q.getJSONArray("n");
                    for (int i = 0; i < a.length(); i++) done.add(a.getInt(i));
                    Store.took(this, link.keys, done);
                    main.post(() -> post.update(false));
                    link.reply(new JSONObject());
                } else if (what.equals("bye")) {            // the computer has forgotten this phone
                    link.reply(new JSONObject());
                    Store.unpair(this, link.keys);
                    main.postDelayed(() -> restart(this), 300);
                    return;
                } else if (what.equals("begin")) {
                    link.reply(new JSONObject());
                    started(this, q.optString("title"), q.optString("name"));
                } else link.reply(about(link.keys));
            }
        } catch (Exception e) {
            if (!(e instanceof IOException)) Log.w(TAG, "talk: " + e);
        } finally {
            after.run();
        }
    }

    private boolean low() {
        Intent b = registerReceiver(null, new IntentFilter(Intent.ACTION_BATTERY_CHANGED));
        return b != null && b.getIntExtra(BatteryManager.EXTRA_LEVEL, 100) * 100 / Math.max(1, b.getIntExtra(BatteryManager.EXTRA_SCALE, 100)) < LOW
                && b.getIntExtra(BatteryManager.EXTRA_PLUGGED, 0) == 0;
    }

    private JSONObject about(Keys k) throws Exception {
        String no = Store.on(this) ? refusal() : "off";
        return new JSONObject().put("id", Store.id(this)).put("name", Store.name(this)).put("version", 1).put("app", Update.code(this)).put("sdk", Build.VERSION.SDK_INT)
                .put("no", no == null ? "" : no).put("links", Store.links(this, k).size())
                .put("files", true).put("board", Board.of(Keys.hex(k.id)).wish()).put("giving", Files.waiting(k).size());
    }

    private JSONObject links(Keys k) throws Exception {
        JSONArray a = new JSONArray();
        for (Store.Link l : Store.links(this, k)) if (a.toString().length() < 8000) a.put(new JSONObject().put("n", l.n).put("url", l.url));
        return new JSONObject().put("links", a).put("id", Store.id(this)).put("name", Store.name(this));
    }

    private void fetch(Link link, JSONObject q) throws Exception {
        URL url = new URL(q.getString("url"));
        if (!Store.on(this) || refusal() != null || !url.getProtocol().matches("https?")) { link.reply(new JSONObject().put("code", 0)); return; }
        Map<String, String> ask = new LinkedHashMap<>();
        JSONObject h = q.optJSONObject("headers");
        if (h != null) for (Iterator<String> i = h.keys(); i.hasNext(); ) { String k = i.next(); ask.put(k, h.getString(k)); }
        ask.put("Range", "bytes=" + q.getLong("lo") + "-" + q.getLong("hi"));
        List<InetAddress> known = new ArrayList<>();
        JSONArray at = q.optJSONArray("at");
        for (int i = 0; at != null && i < at.length(); i++) if (at.getString(i).matches("[0-9.]+|[0-9a-fA-F:.]*:[0-9a-fA-F:.]*")) known.add(InetAddress.getByName(at.getString(i)));
        open.incrementAndGet();
        boolean told = false;
        try (Web w = new Web(wifi, url, ask, known)) {
            w.headers.remove("set-cookie");
            link.reply(new JSONObject().put("code", w.code).put("headers", new JSONObject(w.headers)));
            told = true;
            if (w.code == 206) {
                byte[] data = new byte[65536];
                for (int got; self == this && (got = w.body.read(data, 0, data.length)) > 0; ) {
                    link.send('D', data, got);
                    synchronized (HelpService.class) { passed += got; }
                    used = SystemClock.elapsedRealtime();
                }
            }
            link.send('E', new byte[0], 0);
        } catch (IOException e) {
            if (!told) link.reply(new JSONObject().put("code", 0));
            throw e;
        } finally {
            open.decrementAndGet();
        }
    }

    // ---- staying awake only while there is something to do

    private void wakeUp() {
        if (self != this) return;
        if (!awake.isHeld()) {
            if (!fast.isHeld()) fast.acquire();
            shownAt = 0;
            main.removeCallbacks(tick);
            main.post(tick);
        }
        awake.acquire(90000);
        hear();
    }

    /** Files are on their way: stay awake until they are there. */
    void stir() { used = SystemClock.elapsedRealtime(); main.post(this::wakeUp); }

    private void rest() {
        if (awake.isHeld()) awake.release();
        if (fast.isHeld()) fast.release();
        hear();
    }

    private final Runnable tick = new Runnable() {
        @Override public void run() {
            long now = SystemClock.elapsedRealtime(), quietFor = now - Math.max(rung, used);
            if (open.get() + Files.moving.get() > 0) awake.acquire(90000);
            long speed = shownAt == 0 ? 0 : (passed - shown) * 1000 / Math.max(now - shownAt, 1);
            boolean over = open.get() + Files.moving.get() == 0 && quietFor > 25000;
            if (over) { direct.rest(); rest(); speed = 0; getSystemService(NotificationManager.class).cancel(2); }
            shown = passed; shownAt = now;
            if (speed > 0) Store.count(HelpService.this);
            String s = speed > 20000 ? String.format(Locale.ROOT, "%s  %.1f MB/s", getString(R.string.helping), speed / 1e6) : calm();
            if (!s.equals(last)) { last = s; getSystemService(NotificationManager.class).notify(1, note(s)); }
            if (!over) main.postDelayed(this, 1500);
        }
    };

    private String calm() { return getString(Store.on(this) ? R.string.waiting : R.string.off); }

    private static long popped = -60000;

    /** Tell the user that this phone begins to download. Files that follow quickly replace the message silently. */
    static synchronized void started(Context c, String title, String computer) {
        NotificationManager m = c.getSystemService(NotificationManager.class);
        NotificationChannel loud = new NotificationChannel("start", c.getString(R.string.channel_start), NotificationManager.IMPORTANCE_HIGH);
        loud.setSound(null, null);
        loud.enableVibration(false);
        loud.setShowBadge(false);
        m.createNotificationChannel(loud);
        long now = SystemClock.elapsedRealtime();
        boolean calm = now - popped < 20000;
        if (!calm) { popped = now; m.cancel(2); }
        Notification.Builder b = new Notification.Builder(c, "start").setSmallIcon(R.drawable.note).setColor(Color.rgb(0, 113, 227))
                .setContentTitle(c.getString(R.string.started)).setContentText(title).setOnlyAlertOnce(calm).setAutoCancel(true)
                .setTimeoutAfter(Shade.progress(c) && Board.told() ? 8000 : 600000)        // then the one with the bar takes its place
                .setCategory(Notification.CATEGORY_STATUS).setVisibility(Notification.VISIBILITY_PUBLIC)
                .setContentIntent(PendingIntent.getActivity(c, 0, new Intent(c, MainActivity.class), PendingIntent.FLAG_IMMUTABLE));
        if (!computer.isEmpty()) b.setSubText(computer);
        m.notify(2, b.build());
    }

    private Notification note(String s) {
        PendingIntent p = PendingIntent.getActivity(this, 0, new Intent(this, MainActivity.class), PendingIntent.FLAG_IMMUTABLE);
        return new Notification.Builder(this, "help").setSmallIcon(R.drawable.note).setColor(Color.rgb(0, 113, 227))
                .setContentTitle(s).setContentIntent(p).setOngoing(true).setShowWhen(false).setOnlyAlertOnce(true).build();
    }
}
