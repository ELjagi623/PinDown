package app.pindown;

import android.content.Context;
import android.graphics.*;
import android.view.View;
import java.util.Locale;

/** A ball of water: calm while waiting, green and lively while the phone is helping. */
final class WaterView extends View {
    private final Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG), words = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Path wave = new Path(), ball = new Path();
    private float level = .3f, green, energy;           // what is drawn now; moves towards the goals
    private double speed, shown;
    private boolean on = true;
    private long before;
    private float phase;

    WaterView(Context c, Typeface face) {
        super(c);
        words.setTypeface(face);
        words.setTextAlign(Paint.Align.CENTER);
        words.setLetterSpacing(-.03f);
        words.setFontFeatureSettings("tnum");
    }

    void show(double bytesPerSecond, boolean on) { speed = bytesPerSecond; this.on = on; invalidate(); }

    private static int mix(int a, int b, float f) {
        return Color.argb(Math.round(Color.alpha(a) + (Color.alpha(b) - Color.alpha(a)) * f), Math.round(Color.red(a) + (Color.red(b) - Color.red(a)) * f),
                Math.round(Color.green(a) + (Color.green(b) - Color.green(a)) * f), Math.round(Color.blue(a) + (Color.blue(b) - Color.blue(a)) * f));
    }

    private void water(Canvas c, float cx, float cy, float r, float top, float height, float turn, int a, int b) {
        wave.rewind();
        wave.moveTo(cx - r, cy + r);
        for (int i = 0; i <= 48; i++) {
            float x = i / 48f, y = (float) (Math.sin(x * 5.2 + turn) * height + Math.sin(x * 9.1 - turn * .7) * height * .35);
            wave.lineTo(cx - r + 2 * r * x, top + y);
        }
        wave.lineTo(cx + r, cy + r);
        wave.close();
        paint.setShader(new LinearGradient(0, top - height, 0, cy + r, a, b, Shader.TileMode.CLAMP));
        c.drawPath(wave, paint);
        paint.setShader(null);
    }

    @Override protected void onDraw(Canvas c) {
        long now = System.nanoTime();
        float dt = before == 0 ? .016f : Math.min((now - before) / 1e9f, .05f), k = 1 - (float) Math.exp(-dt * 3);
        before = now;
        boolean busy = speed > 20000;
        level += ((!on ? .06f : busy ? .74f : .3f) - level) * k;
        green += ((busy ? 1 : 0) - green) * k;
        energy += ((busy ? 1 : on ? .25f : .05f) - energy) * k;
        shown += (speed - shown) * k;
        phase += dt * (1 + 2.2f * energy);

        float w = getWidth(), h = getHeight(), r = Math.min(w, h) / 2 * .78f, cx = w / 2, cy = h / 2;
        int a = mix(0xFFA9D3FF, 0xFF6FE58C, green), b = mix(0xFF3D96F5, 0xFF1DB954, green);
        // Clear glass: only its shadow and a fine edge can be seen.
        paint.setColor(Look.GLASS);
        paint.setShadowLayer(r * .15f, 0, r * .07f, mix(0x22204060, 0x3034C759, green));
        c.drawCircle(cx, cy, r, paint);
        paint.clearShadowLayer();
        paint.setStyle(Paint.Style.STROKE);
        paint.setStrokeWidth(r * .012f);
        paint.setColor(Look.LINE);
        c.drawCircle(cx, cy, r, paint);
        paint.setStyle(Paint.Style.FILL);
        c.save();
        ball.rewind();
        ball.addCircle(cx, cy, r * .93f, Path.Direction.CW);
        c.clipPath(ball);
        float top = cy + r * .93f - 2 * r * .93f * level, height = r * (.03f + .05f * energy);
        water(c, cx, cy, r, top - r * .03f, height, phase * 1.3f + 2, mix(a, Look.GLASS, .55f), mix(b, Look.GLASS, .45f));
        water(c, cx, cy, r, top, height, -phase * 1.7f, a, b);
        for (int i = 0; i < 7 && energy > .3f; i++) {               // bubbles
            float f = (phase * (.12f + .03f * i) + i * .37f) % 1, x = cx + r * (float) Math.sin(i * 2.4 + phase * .3) * .6f;
            float y = cy + r - f * 2 * r * level;
            paint.setColor(Color.argb(Math.round(110 * energy * (1 - f)), 255, 255, 255));
            c.drawCircle(x, y, r * (.018f + .008f * (i % 3)), paint);
        }
        c.restore();
        paint.setShader(new LinearGradient(0, cy - r, 0, cy, Look.dark ? 0x22FFFFFF : 0x55FFFFFF, 0x00FFFFFF, Shader.TileMode.CLAMP));
        c.drawOval(cx - r * .6f, cy - r * .9f, cx + r * .6f, cy - r * .3f, paint);
        paint.setShader(null);
        float seen = Math.min(1, (level - .6f) / .1f);          // only once the water is above them: digits have one colour
        if (seen > 0) {
            words.setColor(0xFFFFFFFF);
            words.setAlpha(Math.round(255 * seen));
            words.setShadowLayer(r * .05f, 0, r * .01f, 0x50006622);
            words.setTextSize(r * .56f);
            c.drawText(String.format(Locale.ROOT, "%.1f", shown / 1e6), cx, cy + r * .2f, words);
            words.setTextSize(r * .16f);
            c.drawText("MB/s", cx, cy + r * .44f, words);
        }
        postInvalidateOnAnimation();
    }
}
