package app.pindown;

import android.content.Context;
import android.content.res.ColorStateList;
import android.content.res.Configuration;
import android.graphics.*;
import android.graphics.drawable.*;
import android.view.Gravity;
import android.widget.*;

/** Colours, fonts and the few building blocks both screens share. Dark when the phone is. */
final class Look {
    final Context c;
    static final int GREEN = 0xFF34C759;
    static boolean dark;
    static int BG, INK, SOFT, FILL, LINE, BLUE, GLASS;      // set anew with every screen; Android builds it again when the phone turns dark
    final Typeface text, face, bold;

    Look(Context c) {
        this.c = c;
        dark = (c.getResources().getConfiguration().uiMode & Configuration.UI_MODE_NIGHT_MASK) == Configuration.UI_MODE_NIGHT_YES;
        BG = dark ? 0xFF1C1C1E : 0xFFFFFFFF; INK = dark ? 0xFFF5F5F7 : 0xFF1D1D1F; SOFT = dark ? 0xFFA1A1A6 : 0xFF6E6E73; FILL = dark ? 0xFF2C2C2E : 0xFFF2F2F7;
        LINE = dark ? 0xFF3A3A3C : 0xFFE5E5EA; BLUE = dark ? 0xFF0A84FF : 0xFF0071E3; GLASS = dark ? 0xFF2C2C2E : 0xFFFFFFFF;
        text = font(400); face = font(500); bold = font(700);
    }

    private Typeface font(int weight) {
        try {
            return new Typeface.Builder(c.getAssets(), "Inter.ttf").setFontVariationSettings("'wght' " + weight).setWeight(weight).setItalic(false).build();
        } catch (RuntimeException e) {
            return weight > 600 ? Typeface.DEFAULT_BOLD : Typeface.DEFAULT;
        }
    }

    int dp(float n) { return Math.round(n * c.getResources().getDisplayMetrics().density); }
    LinearLayout.LayoutParams wide() { return new LinearLayout.LayoutParams(-1, -2); }
    LinearLayout.LayoutParams gap(LinearLayout.LayoutParams p, int top) { p.topMargin = dp(top); return p; }
    LinearLayout column() { LinearLayout l = new LinearLayout(c); l.setOrientation(LinearLayout.VERTICAL); return l; }
    GradientDrawable round(int color, int r) { GradientDrawable d = new GradientDrawable(); d.setColor(color); d.setCornerRadius(dp(r)); return d; }
    Drawable press(Drawable d) { return new RippleDrawable(ColorStateList.valueOf(0x30888888), d, null); }
    /** Rows with a hairline between them. */
    LinearLayout box() {
        LinearLayout l = column();
        GradientDrawable line = new GradientDrawable();
        line.setColor(LINE);
        line.setSize(0, Math.max(1, dp(.7f)));
        l.setDividerDrawable(line);
        l.setShowDividers(LinearLayout.SHOW_DIVIDER_MIDDLE);
        return l;
    }

    TextView words(String s, int size, int color, Typeface f) {
        TextView t = new TextView(c);
        t.setText(s); t.setTextSize(size); t.setTextColor(color); t.setTypeface(f);
        t.setLetterSpacing(size >= 24 ? -.022f : size >= 17 ? -.017f : -.006f);
        return t;
    }

    TextView button(String s, boolean main) {
        TextView t = words(s, main ? 16 : 14, main ? Color.WHITE : BLUE, bold);
        t.setGravity(Gravity.CENTER);
        t.setPadding(dp(16), 0, dp(16), 0);
        t.setBackground(press(round(main ? BLUE : FILL, main ? 14 : 11)));
        return t;
    }

    LinearLayout row(String label, android.view.View end) {
        LinearLayout l = new LinearLayout(c);
        l.setGravity(Gravity.CENTER_VERTICAL);
        l.setMinimumHeight(dp(54));
        TextView t = words(label, 16, INK, face);
        t.setMaxLines(2);
        l.addView(t, new LinearLayout.LayoutParams(0, -2, 1));
        if (end != null) l.addView(end);
        return l;
    }
}
