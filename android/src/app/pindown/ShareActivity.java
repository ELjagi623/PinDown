package app.pindown;

import android.animation.ValueAnimator;
import android.app.Activity;
import android.content.Intent;
import android.graphics.*;
import android.os.*;
import android.view.*;
import android.view.animation.PathInterpolator;
import android.widget.*;
import java.util.List;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/** "Download on computer" in the share menu: a small card says that the link is on its way, and goes again by itself. */
public class ShareActivity extends Activity {
    private static final Pattern LINK = Pattern.compile("(?i)(?:https?|ftp)://[^\\s<>\"'\u3000-\u303f\uff00-\uffef\u4e00-\u9fff]+|magnet:\\?[^\\s<>\"']+");
    private final Handler main = new Handler(Looper.getMainLooper());
    private Look look;
    private LinearLayout card, choices;
    private Mark mark;
    private TextView title, sub;
    private int sent;
    private long since;
    private boolean leaving;

    @Override protected void onCreate(Bundle b) {
        super.onCreate(b);
        look = new Look(this);
        Window w = getWindow();
        w.setStatusBarColor(0); w.setNavigationBarColor(0);
        if (Build.VERSION.SDK_INT >= 30) w.setDecorFitsSystemWindows(false);
        FrameLayout all = new FrameLayout(this);
        all.setOnClickListener(v -> leave());
        card = look.column();
        card.setBackground(look.round(Look.BG, 28));
        card.setElevation(look.dp(16));
        card.setPadding(look.dp(20), look.dp(20), look.dp(20), look.dp(20));
        card.setOnClickListener(v -> { });
        LinearLayout top = new LinearLayout(this);
        top.setGravity(Gravity.CENTER_VERTICAL);
        mark = new Mark();
        top.addView(mark, new LinearLayout.LayoutParams(look.dp(44), look.dp(44)));
        LinearLayout text = look.column();
        title = look.words("", 17, Look.INK, look.bold);
        sub = look.words("", 14, Look.SOFT, look.text);
        sub.setSingleLine();
        sub.setEllipsize(android.text.TextUtils.TruncateAt.MIDDLE);
        text.addView(title); text.addView(sub, look.gap(look.wide(), 2));
        LinearLayout.LayoutParams p = new LinearLayout.LayoutParams(0, -2, 1);
        p.leftMargin = look.dp(16);
        top.addView(text, p);
        card.addView(top);
        choices = look.column();
        card.addView(choices, look.gap(look.wide(), 8));
        choices.setVisibility(View.GONE);
        FrameLayout.LayoutParams f = new FrameLayout.LayoutParams(Math.min(getResources().getDisplayMetrics().widthPixels - look.dp(24), look.dp(480)), -2, Gravity.BOTTOM | Gravity.CENTER_HORIZONTAL);
        f.bottomMargin = look.dp(12);
        all.addView(card, f);
        all.setOnApplyWindowInsetsListener((v, i) -> { all.setPadding(0, 0, 0, i.getSystemWindowInsetBottom()); return i; });
        setContentView(all);
        card.setTranslationY(look.dp(220));
        card.animate().translationY(0).setDuration(380).setInterpolator(new PathInterpolator(.2f, .8f, .2f, 1)).start();
        begin(getIntent());
    }

    @Override protected void onNewIntent(Intent i) { super.onNewIntent(i); begin(i); }

    private void begin(Intent i) {
        main.removeCallbacksAndMessages(null);
        leaving = false;
        choices.setVisibility(View.GONE);
        String link = null;
        for (CharSequence s : new CharSequence[]{i.getCharSequenceExtra(Intent.EXTRA_TEXT), i.getCharSequenceExtra(Intent.EXTRA_PROCESS_TEXT), i.getCharSequenceExtra(Intent.EXTRA_SUBJECT)}) {
            Matcher m = LINK.matcher(s == null ? "" : s);
            if (link == null && m.find()) link = m.group().replaceAll("[.,;:!?)\\]}]+$", "");
        }
        List<Keys> known = Store.keys(this);
        if (link == null || link.length() > 7000) end(R.string.share_nothing, null, false, 2600);
        else if (known.isEmpty()) {
            end(R.string.not_paired, getString(R.string.not_paired_note), false, 4000);
            sub.setSingleLine(false);
            card.setOnClickListener(v -> { startActivity(new Intent(this, MainActivity.class)); finish(); });
        } else if (known.size() == 1) send(link, known.get(0));
        else {
            String it = link;
            mark.state(0);
            title.setText(R.string.share_where);
            sub.setText(short_(link));
            choices.removeAllViews();
            for (Keys k : known) {
                LinearLayout r = look.row(k.name.isEmpty() ? getString(R.string.computer) : k.name, null);
                r.setBackground(look.press(null));
                r.setOnClickListener(v -> { choices.setVisibility(View.GONE); send(it, k); });
                choices.addView(r);
            }
            choices.setVisibility(View.VISIBLE);
        }
    }

    private static String short_(String link) { return link.replaceFirst("(?i)^https?://(www\\.)?", ""); }

    private void send(String link, Keys k) {
        sent = Store.add(this, k, link);
        since = SystemClock.elapsedRealtime();
        HelpService s = HelpService.self;
        if (s != null) s.post.update(true); else HelpService.start(this);
        mark.state(1);
        title.setText(k.name.isEmpty() ? getString(R.string.share_sending) : getString(R.string.share_sending_to, k.name));
        sub.setText(short_(link));
        main.postDelayed(new Runnable() {
            @Override public void run() {
                if (!Store.waiting(ShareActivity.this, sent)) end(R.string.share_done, k.name.isEmpty() ? null : k.name, true, 1700);
                else if (SystemClock.elapsedRealtime() - since > 14000) end(R.string.share_later, getString(R.string.share_later_note), false, 3200);
                else main.postDelayed(this, 150);
            }
        }, 600);
    }

    private void end(int words, String note, boolean good, int stay) {
        title.setText(words);
        if (note != null) sub.setText(note);
        sub.setVisibility(note == null && sub.getText().length() == 0 ? View.GONE : View.VISIBLE);
        mark.state(good ? 2 : 3);
        if (good && Build.VERSION.SDK_INT >= 30) card.performHapticFeedback(HapticFeedbackConstants.CONFIRM);
        main.postDelayed(this::leave, stay);
    }

    /** The link stays in line if the computer has not taken it yet. */
    private void leave() {
        if (leaving) return;
        leaving = true;
        main.removeCallbacksAndMessages(null);
        card.animate().translationY(card.getHeight() + look.dp(80)).setDuration(260).setInterpolator(new PathInterpolator(.6f, 0, 1, 1))
                .withEndAction(() -> { finish(); overridePendingTransition(0, 0); }).start();
    }

    @Override public void onBackPressed() { leave(); }
    @Override protected void onDestroy() { main.removeCallbacksAndMessages(null); super.onDestroy(); }

    /** 0 quiet ring, 1 on its way, 2 arrived, 3 kept for later. */
    private final class Mark extends View {
        private final Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG);
        private final Path tick = new Path(), part = new Path();
        private final PathMeasure measure = new PathMeasure();
        private int state;
        private float done;

        Mark() {
            super(ShareActivity.this);
            paint.setStyle(Paint.Style.STROKE);
            paint.setStrokeCap(Paint.Cap.ROUND);
            paint.setStrokeJoin(Paint.Join.ROUND);
        }

        void state(int s) {
            state = s;
            done = 0;
            if (s > 1) {
                ValueAnimator a = ValueAnimator.ofFloat(0, 1).setDuration(520);
                a.setInterpolator(new PathInterpolator(.2f, .8f, .2f, 1));
                a.addUpdateListener(v -> { done = (float) v.getAnimatedValue(); invalidate(); });
                a.start();
            }
            invalidate();
        }

        @Override protected void onDraw(Canvas c) {
            float w = getWidth(), line = w * .085f, r = w / 2 - line, m = w / 2;
            paint.setStrokeWidth(line);
            paint.setColor(Look.FILL);
            c.drawCircle(m, m, r, paint);
            paint.setColor(state == 2 ? 0xFF34C759 : 0xFF0A84FF);
            if (state == 1) {
                float t = (SystemClock.uptimeMillis() % 1100) / 1100f;
                c.drawArc(m - r, m - r, m + r, m + r, t * 360 - 90, 100, false, paint);
                postInvalidateOnAnimation();
            } else if (state == 2) c.drawArc(m - r, m - r, m + r, m + r, -90, 360 * Math.min(1, done * 1.4f), false, paint);
            else if (state == 3) paint.setColor(Look.SOFT);
            if (state < 2) return;
            tick.rewind();
            if (state == 2) { tick.moveTo(w * .31f, w * .52f); tick.lineTo(w * .45f, w * .65f); tick.lineTo(w * .70f, w * .37f); }
            else { tick.moveTo(m, w * .30f); tick.lineTo(m, m); tick.lineTo(w * .63f, w * .58f); }     // a clock
            measure.setPath(tick, false);
            part.rewind();
            measure.getSegment(0, measure.getLength() * done, part, true);
            c.drawPath(part, paint);
        }
    }
}
