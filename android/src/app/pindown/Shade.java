package app.pindown;

import android.app.*;
import android.content.*;
import android.graphics.Color;
import android.graphics.drawable.Icon;
import android.net.Uri;
import android.os.*;
import android.service.notification.StatusBarNotification;
import java.util.*;

/**
 * The computer's downloads as notifications: a silent one with a bar for each that runs, and one when it has ended. Whoever wipes one
 * away does not get it again. This class also receives the presses on their buttons.
 */
public class Shade extends BroadcastReceiver {
    private static final int BAR = 3, END = 4, MOST = 5;    // the numbers of the notifications; bars at the same time
    private static final long PAUSE = 1800;                 // milliseconds between two updates; Android drops more than five a second
    private static final Map<String, Shown> shown = new HashMap<>();        // tag -> what is there

    private static final class Shown { String words = "", state = ""; long at; boolean hidden; }

    static boolean progress(Context c) { return Store.all(c).getBoolean("tell_progress", true); }
    static boolean ends(Context c) { return Store.all(c).getBoolean("tell_ends", true); }

    @Override public void onReceive(Context c, Intent i) {
        Uri u = i.getData();
        if (u == null || u.getPathSegments().size() != 1) return;
        String computer = u.getHost(), id = u.getPathSegments().get(0), what = String.valueOf(i.getAction());
        if (what.equals("hide")) {
            synchronized (Shade.class) { Shown s = shown.get(computer + "/" + id); if (s != null) s.hidden = true; }
        } else if (what.equals("pause") || what.equals("go")) {
            HelpService.start(c);                           // it runs, normally
            Board.of(computer).order(what, id);
        }
    }

    private static NotificationManager manager(Context c) { return c.getSystemService(NotificationManager.class); }

    /** Nothing of an earlier run stays behind. */
    static synchronized void clean(Context c) {
        shown.clear();
        NotificationManager m = manager(c);
        for (StatusBarNotification n : m.getActiveNotifications()) if (n.getId() == BAR) m.cancel(n.getTag(), BAR);
    }

    /** The bars of a computer that has gone, or that nobody wants to see. */
    static synchronized void drop(Context c, String computer) {
        for (Iterator<String> i = shown.keySet().iterator(); i.hasNext(); ) {
            String tag = i.next();
            if (!tag.startsWith(computer + "/")) continue;
            manager(c).cancel(tag, BAR);
            i.remove();
        }
    }

    static synchronized void show(Context c, Board b, String name, List<Board.End> ends) {
        NotificationManager m = manager(c);
        if (!progress(c)) drop(c, b.computer);
        else {
            Set<String> gone = new HashSet<>();
            int bars = 0;
            for (Map.Entry<String, Shown> e : shown.entrySet()) {
                if (e.getKey().startsWith(b.computer + "/")) gone.add(e.getKey());
                if (!e.getValue().hidden) bars++;
            }
            for (Board.Job j : b.jobs) {
                String tag = b.computer + "/" + j.id;
                Shown s = shown.get(tag);
                if (!j.moves() && !(s != null && (j.state.equals("pause") || j.state.equals("wait")))) continue;
                gone.remove(tag);
                if (s == null) {
                    if (bars >= MOST) continue;
                    bars++;
                    shown.put(tag, s = new Shown());
                }
                boolean other = !s.state.equals(j.state);
                if (other && s.state.equals("pause")) s.hidden = false;         // it goes on after a pause: that is new
                String words = words(c, j);
                long now = SystemClock.elapsedRealtime();
                if (s.hidden || !other && (s.words.equals(words) || now - s.at < PAUSE)) { s.state = j.state; continue; }
                s.state = j.state; s.words = words; s.at = now;
                m.notify(tag, BAR, bar(c, b, j, name, words));
            }
            for (String tag : gone) { m.cancel(tag, BAR); shown.remove(tag); }
        }
        if (!ends(c) || Board.look == Board.LIST) return;                       // the user sees it in the list
        for (Board.End e : ends) m.notify(b.computer + "/" + e.id, END, end(c, e, name));
    }

    private static Notification.Builder plain(Context c, String channel, String name) {
        Notification.Builder n = new Notification.Builder(c, channel).setSmallIcon(R.drawable.note).setColor(Color.rgb(0, 113, 227)).setLocalOnly(true)
                .setContentIntent(PendingIntent.getActivity(c, 0, new Intent(c, MainActivity.class), PendingIntent.FLAG_IMMUTABLE));
        if (!name.isEmpty()) n.setSubText(name);
        return n;
    }

    private static PendingIntent press(Context c, String what, Board b, String id) {
        Uri u = new Uri.Builder().scheme("pindown").authority(b.computer).appendPath(id).build();      // makes each of them different to Android
        return PendingIntent.getBroadcast(c, 3, new Intent(c, Shade.class).setAction(what).setData(u), PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
    }

    private static Notification bar(Context c, Board b, Board.Job j, String name, String words) {
        NotificationChannel h = new NotificationChannel("progress", c.getString(R.string.tell_progress), NotificationManager.IMPORTANCE_LOW);
        h.setShowBadge(false);
        manager(c).createNotificationChannel(h);
        boolean paused = j.state.equals("pause");
        Notification.Builder n = plain(c, "progress", name).setContentTitle(j.title).setContentText(words).setOnlyAlertOnce(true).setShowWhen(false)
                .setOngoing(!paused).setCategory(Notification.CATEGORY_PROGRESS).setDeleteIntent(press(c, "hide", b, j.id));
        if (j.size > 0) n.setProgress(1000, part(j), false);
        else if (!paused) n.setProgress(0, 0, true);
        if (paused) n.setTimeoutAfter(1800000);
        String can = j.can();
        if (can != null) n.addAction(new Notification.Action.Builder(Icon.createWithResource(c, R.drawable.note),
                c.getString(can.equals("go") ? R.string.go_on : R.string.pause), press(c, can, b, j.id)).build());
        return n.build();
    }

    private static Notification end(Context c, Board.End e, String name) {
        NotificationChannel h = new NotificationChannel("ends", c.getString(R.string.tell_ends), NotificationManager.IMPORTANCE_DEFAULT);
        h.setSound(null, null);
        h.enableVibration(false);
        h.setShowBadge(false);
        manager(c).createNotificationChannel(h);
        String what = e.count > 1 ? c.getString(R.string.files, e.count) : e.title;
        if (!e.good && !e.error.isEmpty()) what += "\n" + e.error;
        return plain(c, "ends", name).setContentTitle(c.getString(e.good ? R.string.end_good : R.string.end_bad)).setContentText(what)
                .setStyle(new Notification.BigTextStyle().bigText(what)).setAutoCancel(true).setCategory(e.good ? Notification.CATEGORY_STATUS : Notification.CATEGORY_ERROR).build();
    }

    // ---- words, also for the list in the app

    static int part(Board.Job j) { return j.size <= 0 ? 0 : (int) Math.max(0, Math.min(1000, j.done * 1000.0 / j.size)); }

    static String words(Context c, Board.Job j) {
        String much = j.size <= 0 ? j.done > 0 ? size(j.done) : "" : j.state.equals("done") ? size(j.size) : part(j) / 10 + "%", gap = "  ·  ";
        switch (j.state) {
            case "run":
                return (much.isEmpty() ? "" : much + gap) + String.format(Locale.ROOT, "%.1f MB/s", j.speed / 1e6) + (j.left >= 0 ? gap + c.getString(R.string.left, time(c, j.left)) : "");
            case "error": return j.error.isEmpty() ? c.getString(R.string.end_bad) : j.error;
            default:
                String s = c.getString(j.state.equals("read") ? R.string.job_read : j.state.equals("check") ? R.string.job_check : j.state.equals("stop") ? R.string.job_stop
                        : j.state.equals("pause") ? R.string.job_pause : j.state.equals("done") ? R.string.job_done : R.string.job_wait);
                return much.isEmpty() || j.done == 0 ? s : s + gap + much;
        }
    }

    static String size(long n) {
        return n >= 999500000L ? String.format(Locale.ROOT, "%.2f GB", n / 1e9) : n >= 1000000 ? Math.round(n / 1e6) + " MB" : Math.max(1, Math.round(n / 1e3)) + " KB";
    }

    private static String time(Context c, int s) {
        int m = Math.round(s / 60f);
        return s < 60 ? c.getString(R.string.seconds, Math.max(1, s)) : m < 60 ? c.getString(R.string.minutes, m) : c.getString(R.string.hours, m / 60, m % 60);
    }
}
