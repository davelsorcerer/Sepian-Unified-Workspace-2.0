package com.sepian.tapemeasure;

import android.content.Context;
import android.graphics.Canvas;
import android.graphics.Paint;
import android.graphics.Typeface;
import android.util.AttributeSet;
import android.view.View;

/**
 * A bar exactly the length of the object the user is calibrating against, at
 * the current scale. A bank card (53.98 mm on its short edge) is the default,
 * but any object of known length works.
 *
 * <p>The user lays the real object on the glass and moves the slider until
 * the object's edge covers the bar. When they match, the app knows the true
 * number of pixels in a millimetre.</p>
 *
 * <p>The bar stands up the screen, not across it: a phone is wider than
 * 53.98 mm only on paper, and on a small screen a bar across the glass cannot
 * be made long enough to reach the true scale.</p>
 */
public class CardOutlineView extends View {

    private final Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint text = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final float density;
    private final float scaled;
    private float pxPerMm = 6f;
    private float knownMm = (float) Units.CARD_SHORT_MM;

    public CardOutlineView(Context context) {
        this(context, null);
    }

    public CardOutlineView(Context context, AttributeSet attrs) {
        super(context, attrs);
        density = getResources().getDisplayMetrics().density;
        scaled = getResources().getDisplayMetrics().scaledDensity;
        text.setTypeface(Typeface.DEFAULT_BOLD);
    }

    public void setPxPerMm(float value) {
        if (value > 0.1f) {
            pxPerMm = value;
            invalidate();
        }
    }

    public float getPxPerMm() {
        return pxPerMm;
    }

    /** The real length of the object the bar stands for, in millimetres. */
    public void setKnownMm(float value) {
        if (value > 0.5f && value < 1000f) {
            knownMm = value;
            invalidate();
        }
    }

    public float getKnownMm() {
        return knownMm;
    }

    @Override
    protected void onDraw(Canvas canvas) {
        super.onDraw(canvas);

        float bar = knownMm * pxPerMm;
        float cx = getWidth() / 2f;
        float cy = (getHeight() + 20f * density) / 2f;
        float top = cy - bar / 2f;
        float bottom = cy + bar / 2f;

        // The instruction, drawn here so the screen keeps every pixel of
        // height for the bar itself.
        text.setTypeface(Typeface.DEFAULT);
        text.setTextSize(13f * scaled);
        text.setColor(0xFFB4B4B8);
        String hint = getContext().getString(R.string.calibrate_hint);
        float hintWidth = text.measureText(hint);
        float hintX = Math.max(8f * density,
                (getWidth() - hintWidth) / 2f);
        canvas.drawText(hint, hintX, 24f * density, text);
        text.setTypeface(Typeface.DEFAULT_BOLD);

        // The bar.
        paint.setStyle(Paint.Style.STROKE);
        paint.setStrokeCap(Paint.Cap.ROUND);
        paint.setStrokeWidth(3f * density);
        paint.setColor(0xFFFFC400);
        canvas.drawLine(cx, top, cx, bottom, paint);

        // A tick across each end, so the object's edge is easy to line up.
        paint.setStrokeWidth(2f * density);
        canvas.drawLine(cx - 30f * density, top, cx + 30f * density, top, paint);
        canvas.drawLine(cx - 30f * density, bottom, cx + 30f * density, bottom,
                paint);

        text.setTextSize(13f * scaled);
        text.setColor(0xFFFFC400);
        String label = String.format(java.util.Locale.getDefault(), "%.2f mm",
                knownMm);
        canvas.drawText(label, cx + 34f * density, cy + 5f * density, text);
    }
}
