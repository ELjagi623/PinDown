package app.pindown;

import android.animation.ValueAnimator;
import android.content.Context;
import android.graphics.*;
import android.view.HapticFeedbackConstants;
import android.view.View;
import android.view.accessibility.AccessibilityNodeInfo;
import android.view.animation.PathInterpolator;
import java.util.function.Consumer;

/** A switch: green when on, the same on every phone. */
final class Toggle extends View {
    private final Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final float dp = getResources().getDisplayMetrics().density;
    private boolean on;
    private float at;

    Toggle(Context c, boolean on, String label, Consumer<Boolean> changed) {
        super(c);
        this.on = on;
        at = on ? 1 : 0;
        setContentDescription(label);
        setOnClickListener(v -> {
            this.on = !this.on;
            performHapticFeedback(HapticFeedbackConstants.VIRTUAL_KEY);
            ValueAnimator a = ValueAnimator.ofFloat(at, this.on ? 1 : 0).setDuration(260);
            a.setInterpolator(new PathInterpolator(.32f, .72f, 0, 1));
            a.addUpdateListener(x -> { at = (float) x.getAnimatedValue(); invalidate(); });
            a.start();
            changed.accept(this.on);
        });
    }

    @Override public void onInitializeAccessibilityNodeInfo(AccessibilityNodeInfo i) {
        super.onInitializeAccessibilityNodeInfo(i);
        i.setClassName("android.widget.Switch");
        i.setCheckable(true);
        i.setChecked(on);
    }

    @Override protected void onMeasure(int w, int h) { setMeasuredDimension(Math.round(56 * dp), Math.round(40 * dp)); }     // a little more than what is drawn, for fingers

    @Override protected void onDraw(Canvas c) {
        float w = 51 * dp, h = 31 * dp, x = getWidth() - w, y = (getHeight() - h) / 2, r = h / 2;
        paint.setColor((int) new android.animation.ArgbEvaluator().evaluate(at, 0xFFE5E5EA, Look.GREEN));
        c.drawRoundRect(x, y, x + w, y + h, r, r, paint);
        paint.setColor(0xFFFFFFFF);
        paint.setShadowLayer(3 * dp, 0, 1.5f * dp, 0x30000000);
        c.drawCircle(x + r + (w - h) * at, y + r, r - 2 * dp, paint);
        paint.clearShadowLayer();
    }
}
