package app.pindown;

import android.bluetooth.*;
import android.bluetooth.le.*;
import android.content.Context;
import android.os.*;
import android.util.Log;
import java.io.*;
import java.util.*;
import java.util.concurrent.*;

/**
 * Tells a paired computer nearby that something is here for it: a small Bluetooth signal the computer listens for.
 * It then connects over Bluetooth and fetches the links, encrypted with the pairing code like everything else (see Link).
 * This needs no Wi-Fi at all. If the computer is off, the signal goes on, very slowly, until it is back.
 */
final class Post {
    static final UUID SERVICE = UUID.fromString("9d1f0b60-5044-4e6c-8b1e-50444c494e4b"), TO_PHONE = UUID.fromString("9d1f0b61-5044-4e6c-8b1e-50444c494e4b"),
            TO_COMPUTER = UUID.fromString("9d1f0b62-5044-4e6c-8b1e-50444c494e4b");
    static final int LINKS = 1, PAIRED = 2, LOW = 3, NO_WIFI = 4, METERED = 5;
    private static final byte[] END = new byte[0];

    private final HelpService service;
    private final Handler main = new Handler(Looper.getMainLooper());
    private final Map<String, AdvertiseCallback> signals = new HashMap<>();
    private final Map<String, Talk> talks = new ConcurrentHashMap<>();
    private final Map<String, Integer> notes = new HashMap<>();     // short news for a computer: id -> what
    private BluetoothLeAdvertiser radio;
    private BluetoothGattServer server;
    private boolean loud;

    Post(HelpService s) { service = s; }

    private final class Talk {
        final BlockingQueue<byte[]> in = new LinkedBlockingQueue<>(), out = new LinkedBlockingQueue<>();
        byte[] now = END;
        void over() { in.add(END); }
    }

    /** Something changed: signal what there is to signal, or be quiet. `eager`: the user is waiting for it. */
    void update(boolean eager) {
        if (eager) {
            loud = true;
            main.removeCallbacks(calm);
            main.postDelayed(calm, 30000);
        }
        silence();
        BluetoothManager m = service.getSystemService(BluetoothManager.class);
        BluetoothAdapter a = m == null ? null : m.getAdapter();
        try {
            radio = a != null && a.isEnabled() ? a.getBluetoothLeAdvertiser() : null;
            boolean any = false;
            for (Keys k : Store.keys(service)) {
                Integer note = notes.get(Keys.hex(k.id));
                int what = !Store.links(service, k).isEmpty() ? LINKS : note == null ? 0 : note;
                if (what == 0 || radio == null || !k.radio) continue;
                any = true;
                if (server == null) open(m);
                AdvertiseCallback c = new AdvertiseCallback() {
                    @Override public void onStartFailure(int why) { Log.w(HelpService.TAG, "signal failed " + why); }
                };
                byte[] d = {'P', 'U', k.id[0], k.id[1], k.id[2], k.id[3], (byte) what};
                radio.startAdvertising(new AdvertiseSettings.Builder().setConnectable(true)
                        .setAdvertiseMode(loud ? AdvertiseSettings.ADVERTISE_MODE_LOW_LATENCY : AdvertiseSettings.ADVERTISE_MODE_LOW_POWER)
                        .setTxPowerLevel(loud ? AdvertiseSettings.ADVERTISE_TX_POWER_HIGH : AdvertiseSettings.ADVERTISE_TX_POWER_MEDIUM).build(),
                        new AdvertiseData.Builder().addManufacturerData(0xFFFF, d).build(), c);
                signals.put(Keys.hex(k.id), c);
            }
            if (!any && server != null) { server.close(); server = null; }
        } catch (RuntimeException e) {                      // Bluetooth is off, or not allowed
            Log.w(HelpService.TAG, "signal: " + e);
        }
    }

    private final Runnable calm = () -> { loud = false; notes.clear(); update(false); };

    /** Short news for one computer, for half a minute. */
    void tell(Keys k, int what) {
        Integer old = notes.put(Keys.hex(k.id), what);
        if (old == null || old != what) update(true);
    }

    private void silence() {
        for (AdvertiseCallback c : signals.values()) try { radio.stopAdvertising(c); } catch (RuntimeException e) { /* Bluetooth is off */ }
        signals.clear();
    }

    void close() {
        main.removeCallbacks(calm);
        silence();
        for (Talk t : talks.values()) t.over();
        try { if (server != null) server.close(); } catch (RuntimeException e) { /* Bluetooth is off */ }
        server = null;
    }

    private void open(BluetoothManager m) {
        BluetoothGattServer s = m.openGattServer(service, answers);
        if (s == null) return;
        BluetoothGattService g = new BluetoothGattService(SERVICE, BluetoothGattService.SERVICE_TYPE_PRIMARY);
        g.addCharacteristic(new BluetoothGattCharacteristic(TO_PHONE, BluetoothGattCharacteristic.PROPERTY_WRITE, BluetoothGattCharacteristic.PERMISSION_WRITE));
        g.addCharacteristic(new BluetoothGattCharacteristic(TO_COMPUTER, BluetoothGattCharacteristic.PROPERTY_READ, BluetoothGattCharacteristic.PERMISSION_READ));
        s.addService(g);
        server = s;
    }

    private final BluetoothGattServerCallback answers = new BluetoothGattServerCallback() {
        @Override public void onConnectionStateChange(BluetoothDevice d, int status, int state) {
            if (state == BluetoothProfile.STATE_DISCONNECTED) { Talk t = talks.remove(d.getAddress()); if (t != null) t.over(); }
        }

        @Override public void onCharacteristicWriteRequest(BluetoothDevice d, int id, BluetoothGattCharacteristic c, boolean part, boolean reply, int at, byte[] data) {
            Talk t = talks.get(d.getAddress());
            if (t == null && talks.size() < 4 && data.length > 0) {
                Talk fresh = t = new Talk();
                talks.put(d.getAddress(), t);
                service.work(() -> service.talk(new From(fresh), new To(fresh), HelpService.Reach.BLUETOOTH, null, () -> fresh.out.add(END)));
            }
            boolean ok = t != null && !part && at == 0 && t.in.size() < 64;
            if (ok) t.in.add(data.clone());
            if (reply) answer(d, id, ok ? BluetoothGatt.GATT_SUCCESS : BluetoothGatt.GATT_FAILURE, at, null);
        }

        @Override public void onCharacteristicReadRequest(BluetoothDevice d, int id, int at, BluetoothGattCharacteristic c) {
            Talk t = talks.get(d.getAddress());
            if (t == null) { answer(d, id, BluetoothGatt.GATT_FAILURE, at, null); return; }
            if (at > 0) { answer(d, id, BluetoothGatt.GATT_SUCCESS, at, Arrays.copyOfRange(t.now, Math.min(at, t.now.length), t.now.length)); return; }
            service.work(() -> {
                byte[] b = null;
                try { b = t.out.poll(8, TimeUnit.SECONDS); } catch (InterruptedException e) { Thread.currentThread().interrupt(); }
                t.now = b == null ? END : b;
                answer(d, id, BluetoothGatt.GATT_SUCCESS, 0, t.now);
            });
        }
    };

    private void answer(BluetoothDevice d, int id, int status, int at, byte[] data) {
        BluetoothGattServer s = server;
        try { if (s != null) s.sendResponse(d, id, status, at, data); } catch (RuntimeException e) { /* gone */ }
    }

    private static final class From extends InputStream {
        private final Talk t;
        private byte[] now = END;
        private int at;
        From(Talk t) { this.t = t; }
        @Override public int read() throws IOException { byte[] b = new byte[1]; return read(b, 0, 1) < 0 ? -1 : b[0] & 255; }
        @Override public int read(byte[] b, int to, int n) throws IOException {
            if (at == now.length) {
                try { now = t.in.poll(15, TimeUnit.SECONDS); } catch (InterruptedException e) { now = null; }
                at = 0;
                if (now == null) { now = END; throw new IOException("nothing comes"); }
                if (now.length == 0) return -1;
            }
            int got = Math.min(n, now.length - at);
            System.arraycopy(now, at, b, to, got);
            at += got;
            return got;
        }
    }

    private static final class To extends OutputStream {
        private final Talk t;
        To(Talk t) { this.t = t; }
        @Override public void write(int b) { write(new byte[]{(byte) b}, 0, 1); }
        @Override public void write(byte[] b, int from, int n) { for (int i = 0; i < n; i += 480) t.out.add(Arrays.copyOfRange(b, from + i, from + Math.min(n, i + 480))); }
    }
}
