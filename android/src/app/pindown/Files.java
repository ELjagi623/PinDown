package app.pindown;

import android.app.*;
import android.content.*;
import android.database.Cursor;
import android.graphics.Color;
import android.media.MediaScannerConnection;
import android.net.Uri;
import android.os.*;
import android.provider.MediaStore;
import android.provider.OpenableColumns;
import android.webkit.MimeTypeMap;
import java.io.*;
import java.nio.ByteBuffer;
import java.nio.channels.FileChannel;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.util.*;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.atomic.AtomicInteger;
import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

/**
 * Files between this phone and its computers, encrypted and only over the cable or the same local network (Wifi.near).
 * app/moves.py is the other half and describes how one file travels.
 *
 * What arrives goes to the Downloads folder. Until it is complete and checked, Android hides it as "pending", so there is never
 * half a file with a real name, and an existing file is never replaced. Nothing is opened by itself.
 */
final class Files {
    static final AtomicInteger moving = new AtomicInteger();                // files on their way right now
    private static final long ROOM = 500_000_000;                           // bytes that must stay free on the phone
    private static final int MOST = 20000;
    private static final List<Batch> out = new ArrayList<>();             // what was shared with PinDown; only as long as the app runs
    private static final Map<String, Boolean> stopped = new ConcurrentHashMap<>();
    private static final Map<String, Object> locks = new ConcurrentHashMap<>();

    private Files() { }

    /** Files that were shared together. */
    static final class Batch {
        final String id = hex16(), computer, title;
        final List<Item> items = new ArrayList<>();
        volatile String error;                                              // why the computer did not take it, or null
        volatile long done, size;
        Batch(Keys k, String title) { computer = Keys.hex(k.id); this.title = title; }
        boolean over() { for (Item i : items) if (!i.sent) return false; return true; }
    }

    static final class Item {
        String name;
        long size;
        ParcelFileDescriptor file;                                          // stays readable when the other app has long gone
        volatile boolean sent;
    }

    private static String hex16() {
        byte[] b = new byte[8];
        new SecureRandom().nextBytes(b);
        return Keys.hex(b);
    }

    // ---- to a computer

    /** Open what another app shares. Slow for files that only come as a stream. Throws if one of them cannot be read. */
    static Batch open(Context c, Keys k, List<Uri> all) throws IOException {
        Batch b = null;
        for (Uri u : all) {
            // Only what another app hands over. A path could lead to the files of this app itself.
            if (!"content".equals(u.getScheme()) || c.getPackageName().equals(u.getAuthority())) throw new IOException("not a shared file");
            Item i = new Item();
            try (Cursor q = c.getContentResolver().query(u, new String[]{OpenableColumns.DISPLAY_NAME}, null, null, null)) {
                if (q != null && q.moveToFirst()) i.name = q.getString(0);
            } catch (RuntimeException e) { /* it has no name */ }
            if (i.name == null || i.name.trim().isEmpty()) i.name = u.getLastPathSegment();
            i.name = clean(i.name).replace('/', '_');
            if (i.name.indexOf('.') < 0) {
                String ext = MimeTypeMap.getSingleton().getExtensionFromMimeType(c.getContentResolver().getType(u));
                if (ext != null) i.name += "." + ext;
            }
            try {
                i.file = c.getContentResolver().openFileDescriptor(u, "r");
                if (i.file == null) throw new IOException("nothing there");
                i.size = i.file.getStatSize();
                boolean steady = i.size >= 0;
                try { android.system.Os.lseek(i.file.getFileDescriptor(), 0, android.system.OsConstants.SEEK_CUR); } catch (android.system.ErrnoException e) { steady = false; }
                if (!steady) copy(c, i);
            } catch (RuntimeException e) { throw new IOException(e); }      // the other app does not allow it, or fails
            if (b == null) b = new Batch(k, i.name);
            b.items.add(i);
            b.size += i.size;
        }
        if (b == null) throw new IOException("nothing there");
        return b;
    }

    /** From a pipe one can read only once, so keep a copy. It has no name on the disk and is gone when it is closed. */
    private static void copy(Context c, Item i) throws IOException {
        File f = File.createTempFile("share", null, c.getCacheDir());
        try (InputStream in = new ParcelFileDescriptor.AutoCloseInputStream(i.file); OutputStream to = new FileOutputStream(f)) {
            byte[] data = new byte[1 << 16];
            for (int n; (n = in.read(data)) > 0; ) {
                if (f.getUsableSpace() < ROOM) throw new IOException("full");
                to.write(data, 0, n);
            }
            i.file = ParcelFileDescriptor.open(f, ParcelFileDescriptor.MODE_READ_ONLY);
            i.size = i.file.getStatSize();
        } finally {
            f.delete();
        }
    }

    static void add(Context c, Batch b) {
        synchronized (out) { out.add(b); }
        note(c);
    }

    /** A line for the case that Android ends the app: what was not sent is lost then, and the user must know. */
    private static void note(Context c) {
        int n = 0;
        synchronized (out) { for (Batch b : out) if (b.error == null) n++; }
        Store.all(c).edit().putInt("files_waiting", n).apply();
    }

    /** At the start of the service. */
    static void lost(Context c) {
        synchronized (out) { if (!out.isEmpty()) return; }
        if (Store.all(c).getInt("files_waiting", 0) == 0) return;
        Store.all(c).edit().putInt("files_waiting", 0).apply();
        tell(c, c.getString(R.string.files_lost), c.getString(R.string.files_lost_note), false);
    }

    static List<Batch> waiting(Keys k) {
        List<Batch> l = new ArrayList<>();
        synchronized (out) { for (Batch b : out) if (b.error == null && (k == null || b.computer.equals(Keys.hex(k.id)))) l.add(b); }
        return l;
    }

    static void drop(Context c, Batch b) {
        stopped.put(b.id, true);
        synchronized (out) { out.remove(b); }
        for (Item i : b.items) if (moving.get() == 0) try { i.file.close(); } catch (IOException e) { /* closed anyway */ }
        note(c);
    }

    static JSONObject list(Keys k) throws JSONException {
        JSONArray a = new JSONArray();
        for (Batch b : waiting(k)) {
            JSONArray n = new JSONArray();
            for (int i = 0; i < b.items.size() && i < 1000; i++) if (!b.items.get(i).sent) n.put(i);
            a.put(new JSONObject().put("id", b.id).put("n", n));
        }
        return new JSONObject().put("files", a);
    }

    /** The computer asks for one of these files. */
    static void give(HelpService s, Link link, JSONObject q) throws Exception {
        Batch b = null;
        for (Batch x : waiting(link.keys)) if (x.id.equals(q.optString("id"))) b = x;
        int n = q.optInt("n", -1);
        if (b == null || n < 0 || n >= b.items.size() || b.items.get(n).sent) { link.reply(new JSONObject().put("no", "gone")); return; }
        Item i = b.items.get(n);
        Batch mine = b;
        long before = 0;
        for (Item x : b.items) if (x.sent) before += x.size;
        long base = before;
        begin(s);
        try {
            link.reply(new JSONObject().put("do", "put").put("id", b.id).put("n", n).put("of", b.items.size()).put("all", b.size).put("title", b.title).put("name", i.name).put("size", i.size));
            JSONObject a = answer(link);
            if (!a.has("done") && !a.has("no")) {
                long at = a.getLong("at");
                if (at < 0 || at > i.size) throw new IOException("bad answer");
                FileChannel f = new FileInputStream(i.file.getFileDescriptor()).getChannel();       // not closed: that would close the file
                MessageDigest h = MessageDigest.getInstance("SHA-256");
                try (Busy busy = new Busy(s, link)) { digest(f, at, h); }
                if (!Keys.hex(((MessageDigest) h.clone()).digest()).equals(a.optString("sum"))) { at = 0; h.reset(); }
                link.reply(new JSONObject().put("from", at));
                b.done = base + at;
                JSONObject[] end = new JSONObject[1];
                Thread ear = new Thread(() -> {
                    try {
                        JSONObject r;
                        while (!(r = answer(link)).has("done") && !r.has("no")) mine.done = base + r.optLong("got");
                        end[0] = r;
                    } catch (Exception e) { end[0] = new JSONObject(); }
                });
                ear.start();
                byte[] data = new byte[Link.PIECE];
                Shown shown = new Shown(s, b.id, false, link.keys.name, b.items.size() > 1 ? s.getString(R.string.files, b.items.size()) : i.name);
                boolean stop = false, short_ = false;
                while (at < i.size && end[0] == null && !(stop = stopped.containsKey(b.id))) {
                    int got = f.read(ByteBuffer.wrap(data, 0, (int) Math.min(data.length, i.size - at)), at);
                    if (got <= 0) { short_ = true; break; }
                    h.update(data, 0, got);
                    link.pour(data, got);
                    at += got;
                    shown.at(b.done, b.size);
                }
                if (stop || short_) {
                    link.reply(new JSONObject().put("stop", true));
                    if (short_) b.error = "changed";
                    throw new IOException("stopped");
                }
                if (end[0] == null) link.reply(new JSONObject().put("sum", Keys.hex(h.digest())));
                ear.join(120000);
                a = end[0] == null ? new JSONObject() : end[0];
            }
            if (a.has("done")) {
                i.sent = true;
                try { i.file.close(); } catch (IOException e) { /* closed anyway */ }
                b.done = base + i.size;
                if (b.over()) { synchronized (out) { out.remove(b); } }
            } else if (a.has("no")) {
                String why = a.getString("no");
                if (!why.equals("damaged") && !why.equals("busy")) {        // the computer asks for a damaged one again
                    b.error = why;
                    tell(s, s.getString(R.string.files_failed), s.getString(why(why)), false);
                }
            } else throw new IOException("cut off");
        } finally {
            note(s);
            end(s);
        }
    }

    static int why(String no) {
        return no.equals("full") ? R.string.files_full : no.equals("off") ? R.string.files_off : no.equals("stopped") ? R.string.files_stopped
                : no.equals("far") ? R.string.files_far : R.string.files_failed_note;
    }

    // ---- from a computer

    /** Takes one file. What was half done stays for the next time, unless somebody has cancelled it. */
    static void take(HelpService s, Link link, JSONObject q, boolean near) throws Exception {
        String id = q.optString("id"), name = q.optString("name");
        long size = number(q, "size"), all = number(q, "all"), of = number(q, "of"), n = number(q, "n");
        if (!id.matches("[0-9a-f]{16}") || size < 0 || size > 1L << 50 || all < size || of < 1 || of > MOST || n < 0 || n >= of) throw new IOException("bad offer");
        if (!near) { link.reply(new JSONObject().put("no", "far")); return; }
        if (Build.VERSION.SDK_INT < 29 && s.checkSelfPermission(android.Manifest.permission.WRITE_EXTERNAL_STORAGE) != android.content.pm.PackageManager.PERMISSION_GRANTED) {
            link.reply(new JSONObject().put("no", "rights"));
            return;
        }
        String set = Keys.hex(link.keys.id) + id, key = set + "-" + n;
        if (stopped.containsKey(id)) { link.reply(new JSONObject().put("no", "stopped")); return; }
        Object lock = locks.computeIfAbsent(key, x -> new Object());
        begin(s);
        try {
            synchronized (lock) { receive(s, link, set, key, id, (int) n, (int) of, clean(name), clean(q.optString("title")), size, all); }
        } finally {
            end(s);
        }
    }

    private static long number(JSONObject q, String k) {
        Object v = q.opt(k);
        return v instanceof Integer || v instanceof Long ? ((Number) v).longValue() : -1;
    }

    private static final class Full extends IOException { Full() { super("full"); } }

    private static void receive(HelpService s, Link link, String set, String key, String id, int n, int of, String name, String title, long size, long all) throws Exception {
        JSONObject had = state(s).optJSONObject(set);
        JSONObject files = had == null ? new JSONObject() : had.getJSONObject("files");
        String there = files.optString("" + n, "");
        if (!there.isEmpty()) { link.reply(new JSONObject().put("done", true).put("name", there)); return; }        // only the last word was lost
        Target t = Target.find(s, key);
        long have = t == null ? 0 : t.length();
        if (have > size) have = 0;
        if (new StatFs(Environment.getExternalStorageDirectory().getPath()).getAvailableBytes() < size - have + ROOM) { link.reply(new JSONObject().put("no", "full")); return; }
        if (t == null) try { t = Target.make(s, key, name); } catch (IOException | RuntimeException e) {
            android.util.Log.w(HelpService.TAG, "no file: " + e);
            link.reply(new JSONObject().put("no", "write"));
            return;
        }
        String from = link.keys.name;
        Shown shown = new Shown(s, id, true, from, of > 1 && name.indexOf('/') < 0 ? s.getString(R.string.files, of) : title.isEmpty() ? name : title);
        long others = had == null ? 0 : had.optLong("done");
        MessageDigest h = MessageDigest.getInstance("SHA-256");
        boolean whole = false, stop = false;
        String no = null, real;
        try (ParcelFileDescriptor p = t.open()) {
            FileChannel f = new FileOutputStream(p.getFileDescriptor()).getChannel();
            try (Busy busy = new Busy(s, link)) { digest(new FileInputStream(p.getFileDescriptor()).getChannel(), have, h); }
            link.reply(new JSONObject().put("at", have).put("sum", Keys.hex(((MessageDigest) h.clone()).digest())));
            JSONObject a = answer(link);
            long at = a.optLong("from", -1), said = 0;
            if (a.has("stop")) { t.delete(); return; }
            if (at != 0 && at != have) throw new IOException("bad answer");
            if (at != have) h.reset();
            try { f.truncate(at); f.position(at); } catch (IOException e) { no = "write"; }
            while (no == null) {
                link.next();
                if (link.kind == 'J' && link.said.has("busy")) continue;
                if (link.kind != 'F') { stop = link.kind != 'J' || link.said.has("stop"); break; }
                at += link.n;
                if (at > size) break;                                       // more than it said
                h.update(link.data, 0, link.n);
                try {
                    for (ByteBuffer b = ByteBuffer.wrap(link.data, 0, link.n); b.hasRemaining(); ) f.write(b);
                } catch (IOException e) { no = String.valueOf(e.getMessage()).contains("ENOSPC") ? "full" : "write"; break; }
                long now = SystemClock.elapsedRealtime();
                if (now - said > 500) {
                    said = now;
                    link.reply(new JSONObject().put("got", at));
                    shown.at(others + at, all);
                    if (stopped.containsKey(id) || !Store.knows(s, link.keys)) { no = "stopped"; break; }
                }
            }
            whole = no == null && !stop && link.kind == 'J' && at == size && link.said.optString("sum").equals(Keys.hex(h.digest()));
            if (whole && stopped.containsKey(id)) { whole = false; no = "stopped"; }
            if (whole) try (Busy busy = new Busy(s, link)) { p.getFileDescriptor().sync(); } catch (SyncFailedException e) { no = "full"; whole = false; }
        }
        if (stop || "stopped".equals(no) || no == null && !whole) t.delete();       // what a full disk has cut off can go on later
        if (stop) return;
        if (!whole) {
            link.reply(new JSONObject().put("no", no == null ? "damaged" : no));
            if (no != null) { link.drain(); throw new IOException(no); }    // more is on its way
            return;
        }
        try (Busy busy = new Busy(s, link)) { real = t.finish(set, name); } catch (IOException | RuntimeException e) {
            android.util.Log.w(HelpService.TAG, "not kept: " + e);
            link.reply(new JSONObject().put("no", "write"));
            return;
        }
        boolean last;
        synchronized (Files.class) {
            JSONObject known = state(s), r = known.optJSONObject(set);
            if (r == null) r = new JSONObject().put("files", new JSONObject()).put("when", System.currentTimeMillis());
            r.getJSONObject("files").put("" + n, real);
            r.put("done", r.optLong("done") + size);
            last = r.getJSONObject("files").length() == of;
            known.put(set, r);
            keep(s, known);
            if (last) recent(s, of > 1 ? name.indexOf('/') < 0 ? s.getString(R.string.files, of) : title : real, from);
        }
        link.reply(new JSONObject().put("done", true).put("name", real));
        if (last) tell(s, s.getString(R.string.files_received, from.isEmpty() ? s.getString(R.string.computer) : from),
                of > 1 ? name.indexOf('/') < 0 ? s.getString(R.string.files, of) : title : real, true);
    }

    /** What arrived in the last days, for the main screen: [{"name", "from", "when"}] */
    static JSONArray recent(Context c) {
        JSONArray a = new JSONArray();
        try {
            JSONArray all = new JSONArray(Store.all(c).getString("received", "[]"));
            for (int i = 0; i < all.length(); i++) if (all.getJSONObject(i).optLong("when") > System.currentTimeMillis() - 7 * 86400000L) a.put(all.get(i));
        } catch (JSONException e) { /* start fresh */ }
        return a;
    }

    /** A computer is not paired any more, so nothing of it is on the screen either. The files stay. */
    static synchronized void forget(Context c, Keys k) {
        JSONArray old = recent(c), a = new JSONArray();
        for (int i = 0; i < old.length(); i++) if (!old.optJSONObject(i).optString("from").equals(k.name)) a.put(old.opt(i));
        Store.all(c).edit().putString("received", a.toString()).apply();
        for (Batch b : waiting(k)) drop(c, b);
    }

    private static void recent(Context c, String name, String from) throws JSONException {
        JSONArray old = recent(c), a = new JSONArray().put(new JSONObject().put("name", name).put("from", from).put("when", System.currentTimeMillis()));
        for (int i = 0; i < old.length() && i < 2; i++) a.put(old.get(i));
        Store.all(c).edit().putString("received", a.toString()).apply();
    }

    /** Sets that came in: set -> {"files": {n: name}, "done", "when"}. Known for a while, in case the computer asks again. */
    private static synchronized JSONObject state(Context c) {
        try { return new JSONObject(Store.all(c).getString("sets", "{}")); } catch (JSONException e) { return new JSONObject(); }
    }

    private static void keep(Context c, JSONObject all) throws JSONException {
        for (Iterator<String> i = all.keys(); i.hasNext(); ) if (all.getJSONObject(i.next()).optLong("when") < System.currentTimeMillis() - 4 * 86400000L) i.remove();
        Store.all(c).edit().putString("sets", all.toString()).apply();
    }

    /** A path without anything that could lead elsewhere, and without the letters that turn "exe.txt" around. */
    static String clean(String name) {
        StringBuilder b = new StringBuilder();
        name = name.length() > 2000 ? name.substring(0, 2000) : name;
        int parts = 0;
        for (String p : name.replace('\\', '/').split("/")) {
            p = p.replaceAll("[\\p{Cc}\\p{Cf}\u2028\u2029]", "").replaceAll("[<>:\"|?*]", "_").trim().replaceAll("[. ]+$", "").replaceAll("^\\.+", "_");
            while (p.getBytes(java.nio.charset.StandardCharsets.UTF_8).length > 200) {      // the end says what it is, so the beginning gets shorter
                int dot = p.lastIndexOf('.'), cut = dot > 0 && p.length() - dot < 12 ? dot : p.length();
                p = p.substring(0, p.offsetByCodePoints(cut, -1)) + p.substring(cut);
            }
            if (p.isEmpty() || p.equals("_") && name.contains("..") || ++parts > 10) continue;
            if (b.length() > 0) b.append('/');
            b.append(p);
        }
        return b.length() == 0 ? "file" : b.toString();
    }

    private static void digest(FileChannel f, long end, MessageDigest h) throws IOException {
        ByteBuffer b = ByteBuffer.allocate(1 << 18);
        for (long at = 0; at < end; ) {
            b.clear();
            b.limit((int) Math.min(b.capacity(), end - at));
            int got = f.read(b, at);
            if (got <= 0) throw new IOException("shorter than it was");
            h.update(b.array(), 0, got);
            at += got;
        }
    }

    private static JSONObject answer(Link link) throws Exception {
        do { link.next(); if (link.kind != 'J') throw new IOException("bad message"); } while (link.said.has("busy"));
        return link.said;
    }

    /** Says "busy" again and again until it is closed. */
    private static final class Busy implements AutoCloseable {
        private final Thread t;
        private volatile boolean over;

        Busy(HelpService s, Link link) {
            t = new Thread(() -> {
                while (!over) {
                    try { Thread.sleep(4000); } catch (InterruptedException e) { return; }
                    try { if (!over) link.reply(new JSONObject().put("busy", true)); } catch (Exception e) { return; }
                }
            });
            t.start();
        }

        @Override public void close() {
            over = true;
            t.interrupt();
            try { t.join(); } catch (InterruptedException e) { Thread.currentThread().interrupt(); }
        }
    }

    // ---- the place where a file is written

    /** An unfinished file. From Android 10 on a "pending" entry of Downloads, before that a hidden file there. */
    private static final class Target {
        final HelpService s;
        final String key;
        final Uri uri;
        final File file;

        private Target(HelpService s, String key, Uri uri, File file) { this.s = s; this.key = key; this.uri = uri; this.file = file; }

        private static SharedPreferences parts(Context c) { return c.getSharedPreferences("parts", Context.MODE_PRIVATE); }

        static Target find(HelpService s, String key) {
            String at = parts(s).getString(key, null);
            if (at == null) return null;
            Target t = at.startsWith("content:") ? new Target(s, key, Uri.parse(at), null) : new Target(s, key, null, new File(at));
            try (ParcelFileDescriptor p = t.open()) { return t; } catch (Exception e) {        // the user has emptied the folder, or Android has
                parts(s).edit().remove(key).apply();
                return null;
            }
        }

        static Target make(HelpService s, String key, String name) throws IOException {
            Target t;
            if (Build.VERSION.SDK_INT >= 29) {
                ContentValues v = new ContentValues();
                String last = name.substring(name.lastIndexOf('/') + 1);
                v.put(MediaStore.MediaColumns.DISPLAY_NAME, last + "." + key.substring(key.length() - 8).replace('-', '_') + ".part");
                v.put(MediaStore.MediaColumns.MIME_TYPE, "application/octet-stream");
                v.put(MediaStore.MediaColumns.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS);
                v.put(MediaStore.MediaColumns.IS_PENDING, 1);
                v.put(MediaStore.DownloadColumns.DOWNLOAD_URI, (String) null);
                Uri u = s.getContentResolver().insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, v);
                if (u == null) throw new IOException("no place");
                t = new Target(s, key, u, null);
            } else {
                File d = Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS);
                d.mkdirs();
                t = new Target(s, key, null, new File(d, ".pindown-" + key.substring(8) + ".part"));
            }
            parts(s).edit().putString(key, t.uri != null ? t.uri.toString() : t.file.getPath()).apply();
            return t;
        }

        ParcelFileDescriptor open() throws IOException {
            ParcelFileDescriptor p = uri != null ? s.getContentResolver().openFileDescriptor(uri, "rw")
                    : ParcelFileDescriptor.open(file, ParcelFileDescriptor.MODE_READ_WRITE | ParcelFileDescriptor.MODE_CREATE);
            if (p == null) throw new IOException("no file");
            return p;
        }

        long length() throws IOException { try (ParcelFileDescriptor p = open()) { return Math.max(0, p.getStatSize()); } }

        void delete() {
            try { if (uri != null) s.getContentResolver().delete(uri, null, null); else file.delete(); } catch (RuntimeException e) { /* gone already */ }
            parts(s).edit().remove(key).apply();
        }

        /** Give it its real name, a free one. Returns that. */
        String finish(String set, String name) throws IOException {
            String last = name.substring(name.lastIndexOf('/') + 1), in = name.substring(0, name.length() - last.length());
            int dot = last.lastIndexOf('.');
            String stem = dot > 0 ? last.substring(0, dot) : last, ext = dot > 0 ? last.substring(dot) : "";
            File downloads = Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS);
            if (!in.isEmpty()) in = top(set, in, downloads);
            for (int k = 1; k < 1000; k++) {
                String now = k == 1 ? last : stem + " (" + k + ")" + ext;
                if (new File(new File(downloads, in), now).exists()) continue;
                if (uri == null) {
                    File to = new File(new File(downloads, in), now);
                    to.getParentFile().mkdirs();
                    if (!file.renameTo(to)) throw new IOException("not renamed");
                    MediaScannerConnection.scanFile(s, new String[]{to.getPath()}, null, null);
                } else {
                    String mime = MimeTypeMap.getSingleton().getMimeTypeFromExtension(ext.isEmpty() ? "" : ext.substring(1).toLowerCase(Locale.ROOT));
                    ContentValues v = new ContentValues();
                    v.put(MediaStore.MediaColumns.DISPLAY_NAME, now);
                    v.put(MediaStore.MediaColumns.MIME_TYPE, mime == null ? "application/octet-stream" : mime);
                    if (!in.isEmpty()) v.put(MediaStore.MediaColumns.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS + "/" + in);
                    v.put(MediaStore.MediaColumns.IS_PENDING, 0);
                    try {
                        if (s.getContentResolver().update(uri, v, null, null) < 1) throw new IOException("not renamed");
                    } catch (IllegalStateException | IllegalArgumentException | android.database.SQLException e) {      // the name is taken after all
                        if (k > 20) throw new IOException(e);
                        continue;
                    }
                    try (Cursor c = s.getContentResolver().query(uri, new String[]{MediaStore.MediaColumns.DISPLAY_NAME}, null, null, null)) {
                        if (c != null && c.moveToFirst() && c.getString(0) != null) now = c.getString(0);           // Android may have chosen another
                    }
                }
                parts(s).edit().remove(key).apply();
                return in + now;
            }
            throw new IOException("no free name");
        }

        /** A folder of its own for each set, never one that exists. */
        private String top(String set, String in, File downloads) throws IOException {
            int slash = in.indexOf('/');
            String first = in.substring(0, slash), known = parts(s).getString(set + "/" + first, null);
            for (int k = 1; known == null; k++) {
                String now = k == 1 ? first : first + " (" + k + ")";
                if (!new File(downloads, now).exists()) known = now;
            }
            parts(s).edit().putString(set + "/" + first, known).apply();
            return known + in.substring(slash);
        }
    }

    /** At the start: what was left unfinished for days is deleted. */
    static void tidy(HelpService s) {
        SharedPreferences all = Target.parts(s);
        long now = System.currentTimeMillis(), seen = all.getLong("tidied", 0);
        if (now - seen < 3 * 86400000L) return;
        Set<String> old = all.getStringSet("old", new HashSet<>()), left = new HashSet<>();
        for (String k : all.getAll().keySet()) {
            if (k.equals("tidied") || k.equals("old")) continue;
            if (!old.contains(k)) { left.add(k); continue; }            // seen for the first time: next time
            Target t = k.indexOf('/') < 0 ? Target.find(s, k) : null;
            if (t != null) t.delete(); else all.edit().remove(k).apply();
        }
        all.edit().putStringSet("old", left).putLong("tidied", now).apply();
    }

    // ---- what the user sees

    private static void begin(HelpService s) { moving.incrementAndGet(); s.stir(); }

    private static void end(HelpService s) {
        if (moving.decrementAndGet() == 0) s.getSystemService(NotificationManager.class).cancel(7);
    }

    /** The user has pressed "Cancel" in the message. */
    static void stop(Context c, String id) {
        stopped.put(id, true);
        Batch mine = null;
        synchronized (out) { for (Batch b : out) if (b.id.equals(id)) mine = b; if (mine != null) out.remove(mine); }
        note(c);
        c.getSystemService(NotificationManager.class).cancel(7);
    }

    private static NotificationManager channel(Context c) {
        NotificationManager m = c.getSystemService(NotificationManager.class);
        NotificationChannel h = new NotificationChannel("files", c.getString(R.string.channel_files), NotificationManager.IMPORTANCE_DEFAULT);
        h.setSound(null, null);
        h.setShowBadge(false);
        m.createNotificationChannel(h);
        return m;
    }

    /** How far it is. Only for files that take a moment. */
    private static final class Shown {
        private final Context c;
        private final String id, name;
        private final int words;
        private final String who;
        private final long since = SystemClock.elapsedRealtime();
        private long last;

        Shown(Context c, String id, boolean in, String who, String name) {
            this.c = c; this.id = id; this.name = name; this.who = who.isEmpty() ? c.getString(R.string.computer) : who;
            words = in ? R.string.files_coming : R.string.share_sending_to;
        }

        void at(long done, long size) {
            long now = SystemClock.elapsedRealtime();
            if (now - since < 1500 || now - last < 1000) return;
            last = now;
            PendingIntent stop = PendingIntent.getService(c, id.hashCode(), new Intent(c, HelpService.class).setAction("stop").setData(Uri.parse("stop:" + id)), PendingIntent.FLAG_IMMUTABLE);
            channel(c).notify(7, new Notification.Builder(c, "files").setSmallIcon(R.drawable.note).setColor(Color.rgb(0, 113, 227)).setContentTitle(c.getString(words, who)).setContentText(name)
                    .setProgress(1000, size > 0 ? (int) (done * 1000 / size) : 0, false).setOnlyAlertOnce(true).setOngoing(true).setShowWhen(false)
                    .addAction(new Notification.Action.Builder(null, c.getString(R.string.cancel), stop).build()).build());
        }
    }

    /** `arrived`: a tap shows the Downloads folder. The file itself is never opened from here. */
    private static void tell(Context c, String title, String words, boolean arrived) {
        Intent i = arrived ? new Intent(DownloadManager.ACTION_VIEW_DOWNLOADS).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK) : new Intent(c, MainActivity.class);
        channel(c).notify(8, new Notification.Builder(c, "files").setSmallIcon(R.drawable.note).setColor(Color.rgb(0, 113, 227)).setContentTitle(title).setContentText(words)
                .setAutoCancel(true).setContentIntent(PendingIntent.getActivity(c, arrived ? 5 : 6, i, PendingIntent.FLAG_IMMUTABLE)).build());
    }
}
