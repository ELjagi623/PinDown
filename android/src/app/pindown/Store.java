package app.pindown;

import android.content.Context;
import android.content.SharedPreferences;
import android.provider.Settings;
import android.os.Build;
import java.util.*;
import org.json.*;

/** What the app remembers: its computers, links on their way to a computer, and a few numbers. */
final class Store {
    static final class Link { int n; String url, id; }      // id: the computer it is for
    private static List<Keys> keys;
    private static List<Link> links;
    private static long counted, base = -1;

    static SharedPreferences all(Context c) { return c.getSharedPreferences("pindown", Context.MODE_PRIVATE); }

    static boolean on(Context c) { return all(c).getBoolean("on", true); }

    // ---- computers

    static synchronized List<Keys> keys(Context c) {
        if (keys == null) {
            List<Keys> k = new ArrayList<>();
            try {
                JSONArray a = new JSONArray(all(c).getString("computers", "[]"));
                for (int i = 0; i < a.length(); i++) {
                    Keys x = new Keys(a.getJSONObject(i).getString("code"));
                    x.name = a.getJSONObject(i).optString("name");
                    x.radio = a.getJSONObject(i).optBoolean("radio", true);
                    k.add(x);
                }
            } catch (JSONException e) { /* start fresh */ }
            keys = Collections.unmodifiableList(k);
        }
        return keys;
    }

    static boolean knows(Context c, Keys k) {
        for (Keys x : keys(c)) if (x.code.equals(k.code)) return true;
        return false;
    }

    private static void save(Context c, List<Keys> k) {
        JSONArray a = new JSONArray();
        try { for (Keys x : k) a.put(new JSONObject().put("code", x.code).put("name", x.name).put("radio", x.radio)); } catch (JSONException e) { throw new IllegalStateException(e); }
        all(c).edit().putString("computers", a.toString()).apply();
        keys = Collections.unmodifiableList(k);
    }

    /** The newest computer comes first. */
    static synchronized void pair(Context c, String code, boolean radio) {
        List<Keys> k = new ArrayList<>(keys(c));
        k.removeIf(x -> x.code.equals(code));
        Keys fresh = new Keys(code);
        fresh.radio = radio;
        k.add(0, fresh);
        all(c).edit().putLong("asked", System.currentTimeMillis()).apply();
        save(c, k.size() > 8 ? k.subList(0, 8) : k);
    }

    static synchronized void unpair(Context c, Keys gone) {
        List<Keys> k = new ArrayList<>(keys(c));
        k.removeIf(x -> x.code.equals(gone.code));
        save(c, k);
        List<Link> l = new ArrayList<>(links(c));
        if (l.removeIf(x -> x.id.equals(Keys.hex(gone.id)))) saveLinks(c, l);
        Files.forget(c, gone);
        all(c).edit().remove("asker " + Keys.hex(gone.id)).apply();
        Board.all.remove(Keys.hex(gone.id));
        Shade.drop(c, Keys.hex(gone.id));
    }

    /** A computer that was paired anew has a new code; the old entry of the same name is of no use any more. */
    static synchronized void name(Context c, Keys k, String name) {
        name = name.length() > 40 ? name.substring(0, 40) : name;
        if (name.isEmpty() || name.equals(k.name)) return;
        List<Keys> all = new ArrayList<>(keys(c));
        String now = name;
        all.removeIf(x -> x != k && x.name.equals(now) && !x.code.equals(k.code));
        for (Keys x : all) if (x.code.equals(k.code)) x.name = name;
        k.name = name;
        save(c, all);
    }

    static synchronized void radio(Context c, Keys k, boolean on) {
        for (Keys x : keys(c)) if (x.code.equals(k.code) && x.radio != on) {
            x.radio = k.radio = on;
            save(c, new ArrayList<>(keys(c)));
            return;
        }
    }

    /** Bluetooth is only needed for a computer that may call this way, and to reach one that has not answered yet. */
    static boolean radio(Context c) {
        for (Keys k : keys(c)) if (k.radio) return true;
        return false;
    }

    /** Milliseconds since a code was given that no computer has answered to, or -1. */
    static long unanswered(Context c) {
        for (Keys k : keys(c)) if (k.name.isEmpty()) return Math.max(0, System.currentTimeMillis() - all(c).getLong("asked", 0));
        return -1;
    }

    // ---- links for a computer

    static synchronized List<Link> links(Context c) {
        if (links == null) {
            List<Link> l = new ArrayList<>();
            try {
                JSONArray a = new JSONArray(all(c).getString("links", "[]"));
                for (int i = 0; i < a.length(); i++) {
                    Link x = new Link();
                    x.n = a.getJSONObject(i).getInt("n"); x.url = a.getJSONObject(i).getString("url"); x.id = a.getJSONObject(i).getString("id");
                    l.add(x);
                }
            } catch (JSONException e) { /* start fresh */ }
            links = Collections.unmodifiableList(l);
        }
        return links;
    }

    static synchronized List<Link> links(Context c, Keys k) {
        List<Link> l = new ArrayList<>();
        for (Link x : links(c)) if (x.id.equals(Keys.hex(k.id))) l.add(x);
        return l;
    }

    private static void saveLinks(Context c, List<Link> l) {
        JSONArray a = new JSONArray();
        try { for (Link x : l) a.put(new JSONObject().put("n", x.n).put("url", x.url).put("id", x.id)); } catch (JSONException e) { throw new IllegalStateException(e); }
        all(c).edit().putString("links", a.toString()).apply();
        links = Collections.unmodifiableList(l);
    }

    static synchronized int add(Context c, Keys k, String url) {
        List<Link> l = new ArrayList<>(links(c));
        for (Link x : l) if (x.url.equals(url) && x.id.equals(Keys.hex(k.id))) return x.n;
        Link x = new Link();
        x.n = all(c).getInt("next", 1); x.url = url; x.id = Keys.hex(k.id);
        all(c).edit().putInt("next", x.n + 1).apply();
        l.add(x);
        saveLinks(c, l.size() > 50 ? l.subList(l.size() - 50, l.size()) : l);
        return x.n;
    }

    static synchronized void took(Context c, Keys k, Set<Integer> done) {
        List<Link> l = new ArrayList<>(links(c));
        if (l.removeIf(x -> done.contains(x.n) && x.id.equals(Keys.hex(k.id)))) saveLinks(c, l);
    }

    static synchronized boolean waiting(Context c, int n) {
        for (Link x : links(c)) if (x.n == n) return true;
        return false;
    }

    // ---- the phone itself

    static synchronized String id(Context c) {
        String id = all(c).getString("id", null);
        if (id == null) all(c).edit().putString("id", id = UUID.randomUUID().toString().substring(0, 8)).apply();
        return id;
    }

    /** What its owner calls this phone. */
    static String name(Context c) {
        String n = Settings.Global.getString(c.getContentResolver(), "device_name");
        return n == null || n.trim().isEmpty() ? Build.MODEL : n.trim();
    }

    /** Bytes the phone has contributed in total. */
    static synchronized long total(Context c) {
        if (base < 0) base = all(c).getLong("total", 0);
        if (HelpService.passed < counted) { base += counted; counted = 0; }
        counted = HelpService.passed;
        return base + counted;
    }

    static void count(Context c) { all(c).edit().putLong("total", total(c)).apply(); }
}
