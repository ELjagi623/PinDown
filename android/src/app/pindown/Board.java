package app.pindown;

import java.io.Closeable;
import java.io.IOException;
import java.util.*;
import java.util.concurrent.ConcurrentHashMap;
import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

/**
 * The downloads of one computer, as it reports them, and what the user wants done with them. app/board.py is the other half and
 * describes the messages. The computer makes the connection, as always; when the app wants something and there is none, it knocks.
 * Nothing here belongs to Android, so tests run it on a computer (tests/test_board.py).
 */
final class Board {
    static final int UNKNOWN = 0, OLD = 1, OFF = 2, ON = 3;     // has it answered? An old program knows nothing of this; or its user does not want it
    static final int CLOSED = -1, CHANGES = 0, NOTE = 1, LIST = 2;      // how much the phone wants to know, see board.py
    private static final long ORDER = 30000;                    // milliseconds an order waits for a connection

    static final class Job {
        String id, title, state, error;                         // state: run, read, check, stop, wait, pause, error, done
        long done, size, speed;
        int left;                                               // seconds, or -1
        boolean live, later;                                    // a broadcast, which cannot go on after a pause; waits for its time

        boolean moves() { return state.equals("run") || state.equals("read") || state.equals("check") || state.equals("stop"); }
        /** "pause", "go", or null when neither makes sense. */
        String can() {
            if (state.equals("pause") || state.equals("error") || state.equals("wait") && later) return "go";
            return live || state.equals("done") || state.equals("stop") ? null : "pause";
        }
    }

    /** A download has ended, or several small ones. */
    static final class End { int count; String id, title, error; boolean good; long size; }

    /** The Android part. */
    interface Ear {
        void changed(Board b, List<End> ends);
        void knock(Board b);
        void work(Runnable r);
    }

    static final Map<String, Board> all = new ConcurrentHashMap<>();    // by Keys.hex(id)
    static volatile Ear ear;
    static volatile int look = CLOSED;
    static volatile String lang = "en";

    final String computer;
    volatile int state = UNKNOWN;
    volatile List<Job> jobs = Collections.emptyList();
    volatile int pausable, resumable, more;                     // with one press; not in the list because it is too long
    private volatile Link link;
    private Closeable line;
    private String run = "";                                    // which start of the program; its news are numbered
    private int heard;
    private final List<Object[]> orders = new ArrayList<>();    // {JSONObject, when}
    private final Map<String, Object[]> asked = new ConcurrentHashMap<>();      // job -> {its state then, when}

    private Board(String computer) { this.computer = computer; }

    static Board of(String computer) { return all.computeIfAbsent(computer, Board::new); }

    boolean connected() { return link != null; }
    /** Does a computer report its downloads at this moment? */
    static boolean told() { for (Board b : all.values()) if (b.connected()) return true; return false; }

    private static long now() { return System.nanoTime() / 1000000; }

    /** What the computer says of itself in its "hello". */
    void told(JSONObject hello) {
        if (link != null) return;
        int is = !hello.has("board") ? OLD : hello.optBoolean("board") ? ON : OFF;
        if (is == state) return;
        state = is;
        if (is != ON) { jobs = Collections.emptyList(); pausable = resumable = more = 0; }
        if (ear != null) ear.changed(this, Collections.emptyList());
    }

    /** What to answer to "hello": how much this phone wants to know. */
    int wish() { return waiting() ? LIST : look; }

    /** Is there a reason to ask for a connection? */
    boolean longing() { return link == null && (look == LIST || waiting()); }

    private boolean waiting() {
        synchronized (orders) {
            orders.removeIf(o -> now() - (long) o[1] > ORDER);
            return !orders.isEmpty();
        }
    }

    /** Listen to the computer until it hangs up. `q`: its first report. */
    void hold(Link with, Closeable end, JSONObject q) throws Exception {
        Closeable old;
        synchronized (this) { old = line; link = with; line = end; }
        if (old != null) try { old.close(); } catch (IOException e) { /* gone already */ }
        try {
            while (true) {
                List<End> ends = take(q);
                if (ear != null) ear.changed(this, ends);
                answer(with, true);
                flush();
                if (state == OFF) return;
                q = with.request();
                if (!q.optString("do").equals("board")) throw new IOException("bad message");
            }
        } finally {
            boolean mine;
            synchronized (this) { mine = link == with; if (mine) { link = null; line = null; } }
            if (mine && ear != null) ear.changed(this, Collections.emptyList());
        }
    }

    private List<End> take(JSONObject q) {
        List<End> ends = new ArrayList<>();
        if (q.optBoolean("off")) {
            state = OFF;
            jobs = Collections.emptyList();
            pausable = resumable = more = 0;
            return ends;
        }
        state = ON;
        List<Job> now = new ArrayList<>();
        JSONArray a = q.optJSONArray("jobs");
        for (int i = 0; a != null && i < a.length(); i++) {
            JSONObject o = a.optJSONObject(i);
            if (o == null || o.optString("id").isEmpty()) continue;
            Job j = new Job();
            j.id = o.optString("id"); j.title = o.optString("t"); j.state = o.optString("s"); j.error = o.optString("e");
            j.done = o.optLong("n"); j.size = o.optLong("of"); j.speed = o.optLong("v"); j.left = o.optInt("left", -1);
            j.live = o.optBoolean("live"); j.later = o.optBoolean("later");
            Object[] was = asked.get(j.id);
            if (was != null && !was[0].equals(j.state)) asked.remove(j.id);
            now.add(j);
        }
        jobs = Collections.unmodifiableList(now);
        JSONObject sum = q.optJSONObject("all");
        pausable = sum == null ? 0 : sum.optInt("pause");
        resumable = sum == null ? 0 : sum.optInt("go");
        more = sum == null ? 0 : sum.optInt("more");
        if (!run.equals(q.optString("run"))) { run = q.optString("run"); heard = 0; }
        JSONArray say = q.optJSONArray("say");
        for (int i = 0; say != null && i < say.length(); i++) {
            JSONObject o = say.optJSONObject(i);
            if (o == null || o.optInt("k") <= heard) continue;          // told already, but the computer did not hear the answer
            heard = o.optInt("k");
            End e = new End();
            e.id = o.optString("id"); e.title = o.optString("t"); e.count = o.optInt("n", 1); e.good = o.optBoolean("ok"); e.size = o.optLong("of"); e.error = o.optString("e");
            ends.add(e);
        }
        return ends;
    }

    private void answer(Link with, boolean report) throws IOException {
        try { with.reply(new JSONObject().put("look", look).put("lang", lang).put("run", run).put("heard", heard).put("re", report)); }
        catch (JSONException e) { throw new IOException(e); }
    }

    /** Pause or continue one download, or all with `id` null. Safe to call from the screen's thread. */
    void order(String what, String id) {
        if (state == OFF) return;
        try {
            JSONObject o = new JSONObject().put(what, id == null ? Boolean.TRUE : new JSONArray().put(id));
            synchronized (orders) { orders.add(new Object[]{o, now()}); }
        } catch (JSONException e) { return; }
        for (Job j : jobs) if (j.id.equals(id)) asked.put(id, new Object[]{j.state, now()});
        Ear e = ear;
        if (e == null) return;
        if (link == null) e.knock(this);
        else e.work(() -> { try { flush(); } catch (IOException x) { /* it is sent over the next connection */ } });
    }

    /** Was something just asked for this download that has not happened yet? */
    boolean asked(Job j) {
        Object[] a = asked.get(j.id);
        return a != null && a[0].equals(j.state) && now() - (long) a[1] < 5000;
    }

    private void flush() throws IOException {
        while (waiting()) {
            Link to = link;
            Object[] o;
            synchronized (orders) { if (to == null || orders.isEmpty()) return; o = orders.remove(0); }
            try { to.reply((JSONObject) o[0]); }                // not while holding the lock: the screen must never wait for the network
            catch (IOException e) { synchronized (orders) { orders.add(0, o); } throw e; }
        }
    }

    /** The app was opened or closed, the screen went on or off, or a switch was turned. */
    static void look(int n) {
        if (n == look) return;
        look = n;
        for (Board b : all.values()) {
            Link to = b.link;
            Ear e = ear;
            if (e == null) return;
            if (to == null) { if (n == LIST) e.knock(b); }
            else e.work(() -> { try { b.answer(to, false); } catch (IOException x) { /* it has just gone */ } });
        }
    }

    /** The service ends. */
    static void hangUp() {
        for (Board b : all.values()) {
            Closeable c;
            synchronized (b) { c = b.line; }
            if (c != null) try { c.close(); } catch (IOException e) { /* gone already */ }
        }
    }
}
