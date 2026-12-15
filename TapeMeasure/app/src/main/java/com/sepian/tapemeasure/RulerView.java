package com.sepian.tapemeasure;

import android.content.Context;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Paint;
import android.graphics.RectF;
import android.graphics.Typeface;
import android.util.AttributeSet;
import android.view.MotionEvent;
import android.view.View;

/**
 * The measuring surface: a ruler along the top edge, and two handles that
 * measure the distance between them.
 *
 * <p>The handles are dragged with one finger. A touch that lands away from
 * both handles moves the nearer one to the finger, so a measurement can be
 * placed with two taps as well as with two drags.</p>
 */
public class RulerView extends View {

    /** Told the new length whenever a handle moves. */
    public interface Listener {
        void onLength(double mm);
    }

    private static final int START = 0;
    private static final int END = 1;

    private final Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint text = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final float[] start = new float[2];
    private final float[] end = new float[2];
    private final RectF box = new RectF();
    private final float density;
    private final float scaled;

    private float pxPerMm = 6f;
    private int dragging = -1;
    private boolean placed;
    private Listener listener;

    public RulerView(Context context) {
        this(context, null);
    }

    public RulerView(Context context, AttributeSet attrs) {
        super(context, attrs);
        density = getResources().getDisplayMetrics().density;
        scaled = getResources().getDisplayMetrics().scaledDensity;
        text.setTypeface(Typeface.DEFAULT_BOLD);
        setKeepScreenOn(true);
    }

    public void setListener(Listener listener) {
        this.listener = listener;
    }

    public void setPxPerMm(float value) {
        if (value > 0.1f) {
            pxPerMm = value;
            invalidate();
            notifyLength();
        }
    }

    /** The distance between the handles, in millimetres. */
    public double lengthMm() {
        return Units.mmFromPixels(Math.hypot(end[0] - start[0],
                end[1] - start[1]), pxPerMm);
    }

    /** Put both handles back where they start, so the next measure is clean. */
    public void reset() {
        placed = false;
        place();
        invalidate();
        notifyLength();
    }

    private void place() {
        int w = getWidth();
        int h = getHeight();
        if (w == 0 || h == 0) {
            return;
        }
        start[0] = w * 0.22f;
        start[1] = h * 0.58f;
        end[0] = w * 0.78f;
        end[1] = h * 0.58f;
        placed = true;
    }

    private void notifyLength() {
        if (listener != null) {
            listener.onLength(lengthMm());
        }
    }

    @Override
    protected void onSizeChanged(int w, int h, int oldW, int oldH) {
        super.onSizeChanged(w, h, oldW, oldH);
        if (!placed) {
            place();
            notifyLength();
        }
    }

    @Override
    protected void onDraw(Canvas canvas) {
        super.onDraw(canvas);
        drawRuler(canvas);
        drawMeasure(canvas);
    }

    private void drawRuler(Canvas canvas) {
        float strip = 54f * density;
        paint.setStyle(Paint.Style.FILL);
        paint.setColor(0xFF1C1C1E);
        canvas.drawRect(0f, 0f, getWidth(), strip, paint);

        text.setTypeface(Typeface.DEFAULT);
        text.setTextSize(11f * scaled);
        text.setColor(0xFFB4B4B8);
        paint.setStrokeWidth(1.2f * density);
        paint.setColor(0xFF8E8E93);

        // At a small scale a tick every millimetre turns into a grey smear.
        int step = pxPerMm < 3.0f ? 5 : 1;
        for (int mm = 0; mm * pxPerMm <= getWidth(); mm += step) {
            float x = mm * pxPerMm;
            float len;
            if (mm % 10 == 0) {
                len = 22f * density;
            } else if (mm % 5 == 0) {
                len = 14f * density;
            } else {
                len = 7f * density;
            }
            canvas.drawLine(x, strip - len, x, strip, paint);
            if (mm % 10 == 0) {
                canvas.drawText(String.valueOf(mm / 10), x + 3f * density,
                        16f * density, text);
            }
        }

        paint.setStrokeWidth(2f * density);
        paint.setColor(0xFF3A3A3C);
        canvas.drawLine(0f, strip, getWidth(), strip, paint);
    }

    private void drawMeasure(Canvas canvas) {
        paint.setStyle(Paint.Style.STROKE);
        paint.setStrokeCap(Paint.Cap.ROUND);
        paint.setStrokeWidth(3f * density);
        paint.setColor(0xFFFFC400);
        canvas.drawLine(start[0], start[1], end[0], end[1], paint);

        // A short cross tick at each end, so the exact point is easy to read.
        double angle = Math.atan2(end[1] - start[1], end[0] - start[0]);
        float nx = (float) -Math.sin(angle) * 12f * density;
        float ny = (float) Math.cos(angle) * 12f * density;
        paint.setStrokeWidth(2f * density);
        canvas.drawLine(start[0] - nx, start[1] - ny, start[0] + nx,
                start[1] + ny, paint);
        canvas.drawLine(end[0] - nx, end[1] - ny, end[0] + nx, end[1] + ny,
                paint);

        drawHandle(canvas, start, 0xFF29B6F6);
        drawHandle(canvas, end, 0xFFFFC400);

        String label = Units.format(lengthMm());
        text.setTypeface(Typeface.DEFAULT_BOLD);
        text.setTextSize(16f * scaled);
        text.setColor(Color.BLACK);
        float width = text.measureText(label);
        float pad = 12f * density;
        float cx = (start[0] + end[0]) / 2f;
        float cy = (start[1] + end[1]) / 2f - 40f * density;
        box.set(cx - width / 2f - pad, cy - 20f * density,
                cx + width / 2f + pad, cy + 9f * density);
        paint.setStyle(Paint.Style.FILL);
        paint.setColor(0xFFFFC400);
        canvas.drawRoundRect(box, 9f * density, 9f * density, paint);
        canvas.drawText(label, cx - width / 2f, cy, text);
    }

    private void drawHandle(Canvas canvas, float[] point, int color) {
        paint.setStyle(Paint.Style.FILL);
        paint.setColor(0x55000000);
        canvas.drawCircle(point[0], point[1] + 2f * density, 15f * density,
                paint);
        paint.setColor(color);
        canvas.drawCircle(point[0], point[1], 14f * density, paint);
        paint.setColor(0xFF101012);
        canvas.drawCircle(point[0], point[1], 6f * density, paint);
        paint.setStyle(Paint.Style.STROKE);
        paint.setStrokeWidth(2f * density);
        paint.setColor(0xFFFFFFFF);
        canvas.drawCircle(point[0], point[1], 14f * density, paint);
    }

    @Override
    public boolean onTouchEvent(MotionEvent event) {
        float x = event.getX();
        float y = event.getY();
        switch (event.getActionMasked()) {
            case MotionEvent.ACTION_DOWN:
                int near = nearest(x, y);
                if (near < 0) {
                    near = distance(start, x, y) <= distance(end, x, y)
                            ? START : END;
                    moveHandle(near, x, y);
                }
                dragging = near;
                if (getParent() != null) {
                    getParent().requestDisallowInterceptTouchEvent(true);
                }
                invalidate();
                notifyLength();
                return true;
            case MotionEvent.ACTION_MOVE:
                if (dragging >= 0) {
                    moveHandle(dragging, x, y);
                    invalidate();
                    notifyLength();
                }
                return true;
            case MotionEvent.ACTION_UP:
            case MotionEvent.ACTION_CANCEL:
                dragging = -1;
                return true;
            default:
                return super.onTouchEvent(event);
        }
    }

    private int nearest(float x, float y) {
        float reach = 44f * density;
        float toStart = distance(start, x, y);
        float toEnd = distance(end, x, y);
        if (toStart <= reach && toStart <= toEnd) {
            return START;
        }
        if (toEnd <= reach) {
            return END;
        }
        return -1;
    }

    private float distance(float[] point, float x, float y) {
        return (float) Math.hypot(point[0] - x, point[1] - y);
    }

    private void moveHandle(int which, float x, float y) {
        float top = 54f * density + 18f * density;
        float cx = Math.max(0f, Math.min(getWidth(), x));
        float cy = Math.max(top, Math.min(getHeight(), y));
        float[] target = which == START ? start : end;
        target[0] = cx;
        target[1] = cy;
    }
}
