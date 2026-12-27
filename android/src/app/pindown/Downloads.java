package app.pindown;

import android.app.Activity;
import android.content.Context;
import android.graphics.*;
import android.os.SystemClock;
import android.text.TextUtils;
import android.view.*;
import android.widget.*;
import java.util.*;

/** The part of the screen that shows the downloads of the computers, with a button for each and one for all. */
final class Downloads {
    private static final long PATIENCE = 9000;              // milliseconds until a computer counts as not connected
    final LinearLayout view;
    private final Activity on;
    private final Look look;
    private final Map<String, Row> rows = new HashMap<>();
    private String built = "";
    private long since;                                     // when the screen was opened

    private static final class Row { TextView name, words, button; Bar bar; }

    Downloads(Activity a, Look l) { on = a; look = l; view = l.column(); }

    void opened() { since = SystemClock.elapsedRealtime(); built = ""; }

    void draw(List<Keys> known) {
        StringBuilder is = new StringBuilder();
        for (Keys k : known) {
            Board b = Board.of(Keys.hex(k.id));
            is.append(b.computer).append(k.name).append(note(b)).append(b.more);
            if (b.connected()) for (Board.Job j : b.jobs) is.append(j.id).append(' ');
            is.append('|');
        }
        if (!built.contentEquals(is)) {                     // otherwise only the words change, and nothing under a finger moves
            built = is.toString();
            view.removeAllViews();
            rows.clear();
            for (Keys k : known) if (!k.name.isEmpty()) build(k, Board.of(Keys.hex(k.id)), known.size() > 1);
        }
        for (Keys k : known) fill(Board.of(Keys.hex(k.id)));
    }

    /** What to say instead of a list, or 0. */
    private int note(Board b) {
        if (b.state == Board.OLD) return R.string.board_old;
        if (b.state == Board.OFF) return R.string.board_off;
        if (!b.connected()) return SystemClock.elapsedRealtime() - since < PATIENCE ? R.string.connecting : R.string.board_away;
        return b.jobs.isEmpty() ? R.string.board_empty : 0;
    }

    private void build(Keys k, Board b, boolean several) {
        TextView all = button("");
        LinearLayout head = look.row(several ? k.name : on.getString(R.string.downloads), all);
        TextView title = (TextView) head.getChildAt(0);
        title.setTypeface(look.bold);
        title.setTextSize(17);
        view.addView(head, view.getChildCount() == 0 ? look.wide() : look.gap(look.wide(), 12));
        Row h = new Row();
        h.button = all;
        rows.put(b.computer, h);
        int note = note(b);
        if (note != 0) {
            view.addView(look.words(on.getString(note), 15, Look.SOFT, look.text), look.wide());
            return;
        }
        LinearLayout box = look.box();
        for (Board.Job j : b.jobs) {
            Row r = new Row();
            LinearLayout line = new LinearLayout(on), words = look.column();
            line.setGravity(Gravity.CENTER_VERTICAL);
            line.setPadding(0, look.dp(11), 0, look.dp(11));
            r.name = look.words("", 16, Look.INK, look.face);
            r.name.setSingleLine();
            r.name.setEllipsize(TextUtils.TruncateAt.MIDDLE);
            words.addView(r.name, look.wide());
            r.bar = new Bar(on);
            words.addView(r.bar, look.gap(new LinearLayout.LayoutParams(-1, look.dp(4)), 7));
            r.words = look.words("", 13, Look.SOFT, look.text);
            r.words.setFontFeatureSettings("tnum");
            r.words.setMaxLines(3);
            words.addView(r.words, look.gap(look.wide(), 5));
            line.addView(words, new LinearLayout.LayoutParams(0, -2, 1));
            r.button = button("");
            LinearLayout.LayoutParams at = new LinearLayout.LayoutParams(-2, look.dp(40));
            at.leftMargin = look.dp(12);
            line.addView(r.button, at);
            rows.put(b.computer + "/" + j.id, r);
            box.addView(line, look.wide());
        }
        view.addView(box, look.wide());
        if (b.more > 0) view.addView(look.words(on.getString(R.string.board_more, b.more), 13, Look.SOFT, look.text), look.gap(look.wide(), 6));
    }

    private void fill(Board b) {
        Row h = rows.get(b.computer);
        if (h == null) return;
        boolean here = note(b) == 0;
        String whole = !here ? null : b.pausable > 0 ? "pause" : b.resumable > 0 ? "go" : null;
        set(h.button, whole == null ? null : on.getString(whole.equals("pause") ? R.string.pause_all : R.string.go_all), View.GONE);
        h.button.setOnClickListener(v -> b.order(whole, null));
        if (!here) return;
        for (Board.Job j : b.jobs) {
            Row r = rows.get(b.computer + "/" + j.id);
            if (r == null) continue;
            put(r.name, j.title);
            put(r.words, Shade.words(on, j));
            r.bar.setVisibility(j.state.equals("done") || j.size <= 0 ? View.GONE : View.VISIBLE);
            r.bar.show(Shade.part(j) / 1000f, j.moves());
            String can = j.can();
            set(r.button, can == null ? null : on.getString(can.equals("go") ? R.string.go_on : R.string.pause), View.GONE);
            r.button.setEnabled(!b.asked(j));
            r.button.setAlpha(b.asked(j) ? .4f : 1);
            r.button.setOnClickListener(v -> { b.order(can, j.id); fill(b); });
        }
    }

    private TextView button(String s) { TextView t = look.button(s, false); t.setMinHeight(look.dp(36)); return t; }
    private static void put(TextView t, String s) { if (!s.contentEquals(t.getText())) t.setText(s); }
    private static void set(TextView t, String s, int none) { t.setVisibility(s == null ? none : View.VISIBLE); if (s != null) put(t, s); }

    private static final class Bar extends View {
        private final Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG);
        private float part = -1;
        private boolean moves;
        Bar(Context c) { super(c); }

        void show(float part, boolean moves) {
            if (this.part == part && this.moves == moves) return;
            this.part = part; this.moves = moves;
            invalidate();
        }

        @Override protected void onDraw(Canvas c) {
            float w = getWidth(), h = getHeight();
            paint.setColor(Look.LINE);
            c.drawRoundRect(0, 0, w, h, h / 2, h / 2, paint);
            if (part <= 0) return;
            paint.setColor(moves ? Look.BLUE : Look.SOFT);
            c.drawRoundRect(0, 0, Math.max(h, w * part), h, h / 2, h / 2, paint);
        }
    }
}
