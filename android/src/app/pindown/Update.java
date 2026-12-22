package app.pindown;

import android.app.*;
import android.content.*;
import android.content.pm.PackageInstaller;
import android.graphics.Color;
import android.net.Uri;
import android.os.*;
import android.provider.Settings;
import android.util.Log;
import java.io.*;
import java.net.URL;
import java.security.MessageDigest;
import java.util.*;
import java.util.concurrent.atomic.AtomicBoolean;
import org.json.JSONObject;

/**
 * Newer versions of this app. Every release on GitHub has a small file that names the newest one; it is read twice a day,
 * over Wi-Fi only, see {@link Wifi}. Android itself makes sure that an update was signed with the same key as this app.
 */
public class Update extends BroadcastReceiver {
    private static final String PAGE = "https://github.com/ELjagi623/PinDown/releases", FEED = PAGE + "/latest/download/update.json";
    private static final long EVERY = 12 * 3600000L;
    private static final int LIMIT = 50_000_000;
    private static final AtomicBoolean busy = new AtomicBoolean();
    static volatile String state = "";                      // "", "loading" or "failed"

    static long code(Context c) {
        try { return c.getPackageManager().getPackageInfo(c.getPackageName(), 0).versionCode; } catch (Exception e) { return 0; }
    }

    static String version(Context c) {
        try { return c.getPackageManager().getPackageInfo(c.getPackageName(), 0).versionName; } catch (Exception e) { return ""; }
    }

    /** What is known about a newer version, or null. */
    static JSONObject news(Context c) {
        try {
            JSONObject o = new JSONObject(Store.all(c).getString("update", "{}"));
            return o.getLong("code") > code(c) ? o : null;
        } catch (Exception e) { return null; }
    }

    /** Ask GitHub, unless that was done not long ago. */
    static void look(Context context, long every) {
        Context c = context.getApplicationContext();
        SharedPreferences all = Store.all(c);
        long now = System.currentTimeMillis(), last = all.getLong("update_looked", 0);
        if (now - last < (every > 0 ? every : EVERY) && now >= last || !busy.compareAndSet(false, true)) return;
        PowerManager.WakeLock awake = c.getSystemService(PowerManager.class).newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "PinDown:news");
        awake.acquire(60000);                               // the phone may be about to sleep again
        new Thread(() -> {
            Wifi wifi = new Wifi(c);
            try {
                ready(wifi);
                JSONObject feed;
                try (Web w = get(wifi, FEED)) { feed = new JSONObject(new String(all(w.body, 100_000), "UTF-8")); }
                JSONObject a = feed.getJSONObject("android");
                String version = feed.getString("version"), name = a.getString("name");
                if (!version.matches("\\d+\\.\\d+\\.\\d+") || !name.matches("[\\w.-]+\\.apk") || !a.getString("sha256").matches("[0-9a-f]{64}")) throw new IOException("feed");
                all.edit().putLong("update_looked", System.currentTimeMillis()).putString("update", new JSONObject().put("version", version).put("code", feed.getLong("code"))
                        .put("name", name).put("size", a.getLong("size")).put("sha256", a.getString("sha256")).toString()).apply();
                if (news(c) != null && !version.equals(all.getString("update_told", ""))) {
                    all.edit().putString("update_told", version).apply();
                    tell(c, c.getString(R.string.update_new, version), c.getString(R.string.update_tap), true);
                }
            } catch (Exception e) {
                Log.i(HelpService.TAG, "no news: " + e);
            } finally {
                wifi.close();
                busy.set(false);
                if (awake.isHeld()) awake.release();
            }
        }).start();
    }

    /** Download the new version and hand it to Android. The user tapped "Update" on `a`. */
    static void install(Activity a) {
        JSONObject n = news(a);
        if (n == null) return;
        if (!a.getPackageManager().canRequestPackageInstalls()) {       // Android wants to be asked once
            Store.all(a).edit().putBoolean("update_wanted", true).apply();
            a.startActivity(new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:" + a.getPackageName())));
            return;
        }
        Store.all(a).edit().remove("update_wanted").apply();
        if (!busy.compareAndSet(false, true)) return;
        state = "loading";
        Context c = a.getApplicationContext();
        new Thread(() -> {
            Wifi wifi = new Wifi(c);
            PackageInstaller p = c.getPackageManager().getPackageInstaller();
            int id = -1;
            try {
                ready(wifi);
                byte[] apk;
                try (Web w = get(wifi, PAGE + "/download/v" + n.getString("version") + "/" + n.getString("name"))) { apk = all(w.body, LIMIT); }
                if (apk.length != n.getLong("size") || !Keys.hex(MessageDigest.getInstance("SHA-256").digest(apk)).equals(n.getString("sha256"))) throw new IOException("damaged");
                PackageInstaller.SessionParams q = new PackageInstaller.SessionParams(PackageInstaller.SessionParams.MODE_FULL_INSTALL);
                q.setAppPackageName(c.getPackageName());
                q.setSize(apk.length);
                if (Build.VERSION.SDK_INT >= 31) q.setRequireUserAction(PackageInstaller.SessionParams.USER_ACTION_NOT_REQUIRED);
                id = p.createSession(q);
                try (PackageInstaller.Session s = p.openSession(id)) {
                    try (OutputStream out = s.openWrite("app", 0, apk.length)) { out.write(apk); s.fsync(out); }
                    s.commit(PendingIntent.getBroadcast(c, 3, new Intent(c, Update.class),
                            PendingIntent.FLAG_UPDATE_CURRENT | (Build.VERSION.SDK_INT >= 31 ? PendingIntent.FLAG_MUTABLE : 0)).getIntentSender());
                }
            } catch (Exception e) {
                Log.w(HelpService.TAG, "update: " + e);
                state = "failed";
                Store.all(c).edit().remove("update_looked").apply();        // what was known may be out of date: ask again
                try { if (id >= 0) p.abandonSession(id); } catch (RuntimeException f) { /* gone already */ }
            } finally {
                wifi.close();
                busy.set(false);
            }
        }).start();
    }

    /** Android tells how the installation goes. When it worked, this app is gone already and `Boot` runs in the new one. */
    @Override public void onReceive(Context c, Intent i) {
        int s = i.getIntExtra(PackageInstaller.EXTRA_STATUS, PackageInstaller.STATUS_FAILURE);
        if (s == PackageInstaller.STATUS_PENDING_USER_ACTION) {
            state = "";
            Intent ask = i.getParcelableExtra(Intent.EXTRA_INTENT);
            if (ask != null) try { c.startActivity(ask.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)); } catch (RuntimeException e) { state = "failed"; }
        } else if (s != PackageInstaller.STATUS_SUCCESS) {
            Log.w(HelpService.TAG, "update refused: " + i.getStringExtra(PackageInstaller.EXTRA_STATUS_MESSAGE));
            state = s == PackageInstaller.STATUS_FAILURE_ABORTED ? "" : "failed";       // aborted: the user said no
        }
    }

    /** In the new version. */
    static void done(Context c) {
        c.getSystemService(NotificationManager.class).cancel(3);
        tell(c, c.getString(R.string.update_done, version(c)), "", false);
    }

    private static void tell(Context c, String title, String text, boolean offer) {
        NotificationManager m = c.getSystemService(NotificationManager.class);
        NotificationChannel ch = new NotificationChannel("news", c.getString(R.string.channel_update), NotificationManager.IMPORTANCE_HIGH);
        ch.setSound(null, null);
        ch.enableVibration(false);
        m.createNotificationChannel(ch);
        PendingIntent go = PendingIntent.getActivity(c, offer ? 4 : 0, new Intent(c, MainActivity.class).setAction(offer ? "update" : null).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK), PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        Notification.Builder b = new Notification.Builder(c, "news").setSmallIcon(R.drawable.note).setColor(Color.rgb(0, 113, 227))
                .setContentTitle(title).setAutoCancel(true).setContentIntent(go);
        if (!text.isEmpty()) b.setContentText(text);
        if (offer) b.addAction(new Notification.Action.Builder(null, c.getString(R.string.update), go).build());
        else b.setTimeoutAfter(600000);
        m.notify(3, b.build());
    }

    // ---- over Wi-Fi only

    private static void ready(Wifi wifi) throws IOException {
        for (int i = 0; !wifi.ready(); i++) { if (i > 30) throw new IOException("no Wi-Fi"); SystemClock.sleep(200); }
    }

    private static Web get(Wifi wifi, String address) throws IOException {
        URL url = new URL(address);
        for (int i = 0; i < 6; i++) {
            Web w = new Web(wifi, url, Collections.singletonMap("User-Agent", "PinDown"), Collections.emptyList());
            if (w.code == 200) return w;
            String to = w.headers.get("location");
            w.close();
            if (w.code < 300 || w.code > 399 || to == null) throw new IOException("status " + w.code);
            url = new URL(url, to);
            if (!url.getProtocol().equals("https")) throw new IOException("not https");
        }
        throw new IOException("too many redirects");
    }

    private static byte[] all(InputStream in, int limit) throws IOException {
        ByteArrayOutputStream b = new ByteArrayOutputStream();
        byte[] part = new byte[65536];
        for (int n; (n = in.read(part)) > 0; ) { b.write(part, 0, n); if (b.size() > limit) throw new IOException("too much"); }
        return b.toByteArray();
    }
}
