package com.sepian.tapemeasure;

import android.content.Context;
import android.graphics.Bitmap;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Matrix;
import android.graphics.Paint;
import android.graphics.RectF;
import android.graphics.Typeface;
import android.util.AttributeSet;
import android.view.MotionEvent;
import android.view.View;

/**
 * A photo with two measuring lines on it.
 *
 * <p>The scale comes either from a reference line the user draws on something
 * of known length (the first line), or from the camera's lens data and the
 * distance to the object (no reference line). The second line is the object to
 * measure. Both lines are kept in the photo's own pixels, so the numbers stay
 * right whatever size the photo is drawn at.</p>
 */
public class PhotoMeasureView extends View {

    public static final int MODE_SCALE = 0;
    public static final int MODE_MEASURE = 1;

    /** Told when a pair of points is complete. */
    public interface Listener {
        void onScalePoints(float[] first, float[] second);

        void onMeasurePoints(float[] first, float[] second);
    }

    private final Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint text = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Matrix matrix = new Matrix();
    private final Matrix inverse = new Matrix();
    private final float[] scaleA = new float[2];
    private final float[] scaleB = new float[2];
    private final float[] measureA = new float[2];
    private final float[] measureB = new float[2];
    private final float[] point = new float[2];
    private final RectF box = new RectF();
    private final float density;
    private final float scaled;

    private Bitmap bitmap;
    private boolean hasScaleA;
    private boolean hasScaleB;
    private boolean hasMeasureA;
    private boolean hasMeasureB;
    private int mode = MODE_SCALE;
    private double scaleMm;
    private double mmPerPx;
    private Listener listener;

    public PhotoMeasureView(Context context) {
        this(context, null);
    }

    public PhotoMeasureView(Context context, AttributeSet attrs) {
        super(context, attrs);
        density = getResources().getDisplayMetrics().density;
        scaled = getResources().getDisplayMetrics().scaledDensity;
        text.setTypeface(Typeface.DEFAULT_BOLD);
    }

    public void setListener(Listener listener) {
        this.listener = listener;
    }

    public void setBitmap(Bitmap value) {
        bitmap = value;
        hasScaleA = false;
        hasScaleB = false;
        hasMeasureA = false;
        hasMeasureB = false;
        scaleMm = 0.0;
        mmPerPx = 0.0;
        mode = MODE_SCALE;
        layoutBitmap();
        invalidate();
    }

    public void setMode(int value) {
        mode = value;
        if (value == MODE_SCALE) {
            hasScaleA = false;
            hasScaleB = false;
            scaleMm = 0.0;
        } else {
            hasMeasureA = false;
            hasMeasureB = false;
        }
        invalidate();
    }

    /** The reference line, in photo pixels. Zero until it is drawn. */
    public double referencePx() {
        if (!hasScaleA || !hasScaleB) {
            return 0.0;
        }
        return Math.hypot(scaleB[0] - scaleA[0], scaleB[1] - scaleA[1]);
    }

    /** The photo's longer side, in its own pixels: the size to judge by. */
    public double bitmapSpan() {
        if (bitmap == null) {
            return 0.0;
        }
        return Math.max(bitmap.getWidth(), bitmap.getHeight());
    }

    /** The photo's diagonal, in its own pixels: what the lens angle spans. */
    public double bitmapDiagonalPx() {
        if (bitmap == null) {
            return 0.0;
        }
        return Math.hypot(bitmap.getWidth(), bitmap.getHeight());
    }

    /** The real length of the reference line, in millimetres. */
    public void setScaleMm(double value) {
        scaleMm = value;
        double reference = referencePx();
        mmPerPx = reference > 0.0 ? value / reference : 0.0;
        invalidate();
    }

    /** The scale in millimetres per photo pixel, from the distance to the object. */
    public void setMmPerPx(double value) {
        if (value > 0.0) {
            mmPerPx = value;
            scaleMm = 0.0;
            invalidate();
        }
    }

    public boolean hasScale() {
        return mmPerPx > 0.0;
    }

    /** The length of the second line, in millimetres, or 0 before it is drawn. */
    public double measuredMm() {
        if (!hasScale() || !hasMeasureA || !hasMeasureB) {
            return 0.0;
        }
        double measured = Math.hypot(measureB[0] - measureA[0],
                measureB[1] - measureA[1]);
        return measured * mmPerPx;
    }

    private void layoutBitmap() {
        if (bitmap == null || getWidth() == 0 || getHeight() == 0) {
            return;
        }
        float sx = getWidth() / (float) bitmap.getWidth();
        float sy = getHeight() / (float) bitmap.getHeight();
        float scale = Math.min(sx, sy);
        matrix.reset();
        matrix.postScale(scale, scale);
        matrix.postTranslate((getWidth() - bitmap.getWidth() * scale) / 2f,
                (getHeight() - bitmap.getHeight() * scale) / 2f);
        matrix.invert(inverse);
    }

    @Override
    protected void onSizeChanged(int w, int h, int oldW, int oldH) {
        super.onSizeChanged(w, h, oldW, oldH);
        layoutBitmap();
    }

    @Override
    protected void onDraw(Canvas canvas) {
        super.onDraw(canvas);
        if (bitmap == null) {
            return;
        }
        canvas.drawBitmap(bitmap, matrix, paint);

        if (hasScaleA && hasScaleB) {
            drawLine(canvas, scaleA, scaleB, 0xFF29B6F6,
                    scaleMm > 0.0 ? Units.shortFormat(scaleMm) : "reference");
        }
        if (hasMeasureA && hasMeasureB) {
            drawLine(canvas, measureA, measureB, 0xFFFFC400,
                    Units.shortFormat(measuredMm()));
        }
        if (hasScaleA && !hasScaleB) {
            drawDot(canvas, scaleA, 0xFF29B6F6);
        }
        if (hasMeasureA && !hasMeasureB) {
            drawDot(canvas, measureA, 0xFFFFC400);
        }
    }

    private void drawLine(Canvas canvas, float[] first, float[] second,
                          int color, String label) {
        float[] a = toView(first);
        float[] b = toView(second);

        paint.setStyle(Paint.Style.STROKE);
        paint.setStrokeCap(Paint.Cap.ROUND);
        paint.setStrokeWidth(3f * density);
        paint.setColor(color);
        canvas.drawLine(a[0], a[1], b[0], b[1], paint);

        drawDot(canvas, first, color);
        drawDot(canvas, second, color);

        float cx = (a[0] + b[0]) / 2f;
        float cy = (a[1] + b[1]) / 2f - 34f * density;
        text.setTextSize(15f * scaled);
        text.setColor(Color.BLACK);
        float width = text.measureText(label);
        float pad = 10f * density;
        box.set(cx - width / 2f - pad, cy - 19f * density,
                cx + width / 2f + pad, cy + 8f * density);
        paint.setStyle(Paint.Style.FILL);
        paint.setColor(color);
        canvas.drawRoundRect(box, 8f * density, 8f * density, paint);
        canvas.drawText(label, cx - width / 2f, cy, text);
    }

    private void drawDot(Canvas canvas, float[] bitmapPoint, int color) {
        float[] view = toView(bitmapPoint);
        paint.setStyle(Paint.Style.FILL);
        paint.setColor(0x66000000);
        canvas.drawCircle(view[0], view[1] + 2f * density, 11f * density, paint);
        paint.setColor(color);
        canvas.drawCircle(view[0], view[1], 10f * density, paint);
        paint.setColor(0xFF101012);
        canvas.drawCircle(view[0], view[1], 4f * density, paint);
    }

    private float[] toView(float[] bitmapPoint) {
        float[] out = new float[]{bitmapPoint[0], bitmapPoint[1]};
        matrix.mapPoints(out);
        return out;
    }

    @Override
    public boolean onTouchEvent(MotionEvent event) {
        if (event.getActionMasked() == MotionEvent.ACTION_DOWN) {
            return true;
        }
        if (event.getActionMasked() != MotionEvent.ACTION_UP || bitmap == null) {
            return true;
        }
        point[0] = event.getX();
        point[1] = event.getY();
        inverse.mapPoints(point);
        if (point[0] < 0f || point[1] < 0f
                || point[0] > bitmap.getWidth() || point[1] > bitmap.getHeight()) {
            return true;
        }

        if (mode == MODE_SCALE) {
            if (!hasScaleA || hasScaleB) {
                scaleA[0] = point[0];
                scaleA[1] = point[1];
                hasScaleA = true;
                hasScaleB = false;
            } else {
                scaleB[0] = point[0];
                scaleB[1] = point[1];
                hasScaleB = true;
                if (listener != null) {
                    listener.onScalePoints(scaleA, scaleB);
                }
            }
        } else {
            if (!hasMeasureA || hasMeasureB) {
                measureA[0] = point[0];
                measureA[1] = point[1];
                hasMeasureA = true;
                hasMeasureB = false;
            } else {
                measureB[0] = point[0];
                measureB[1] = point[1];
                hasMeasureB = true;
                if (listener != null) {
                    listener.onMeasurePoints(measureA, measureB);
                }
            }
        }
        invalidate();
        return true;
    }
}
