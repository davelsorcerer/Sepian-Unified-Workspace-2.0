package com.sepian.owner;

import android.content.Context;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.LinearGradient;
import android.graphics.Paint;
import android.graphics.RadialGradient;
import android.graphics.Shader;
import android.graphics.Typeface;

import org.json.JSONObject;

import java.io.InputStream;
import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.Locale;
import java.util.Random;

/**
 * Draws Adam over a soft glow in the owner launcher colors. Used twice: as
 * the home screen background (AdamView) and as the phone live wallpaper
 * (AdamWallpaperService). One drawing keeps both the same.
 *
 * The frames are the website's Adam art (AdamBody/base.png and its idle
 * twin, happy mouth, closed eyes and left/right eyes). The motion follows
 * the website: a 5.2 s breath (the idle twin fades over the rest body while
 * the body rises a hair), a 150 ms blink every 2.6 to 5.2 s, and eyes that
 * can look left or right. A tap makes him smile, and the eyes follow a
 * finger on the glass.
 */
class AdamAvatar {
    // The site draws the 1536x2304 AdamBody board; the assets are scaled copies.
    private static final int BOARD_W = 1024;
    private static final int BOARD_H = 1536;
    private static final long BREATH_MS = 5200L;
    private static final long BLINK_MS = 150L;

    // web/app.css @keyframes adam-idle: {time, translateY, scaleX, scaleY}.
    private static final float[][] IDLE_KEYS = {
            {0f, 0f, 1f, 1f},
            {0.20f, -0.003f, 1.002f, 1.005f},
            {0.40f, -0.005f, 1.003f, 1.008f},
            {0.60f, -0.002f, 1.001f, 1.004f},
            {0.80f, 0.0015f, 1f, 0.998f},
            {1f, 0f, 1f, 1f},
    };

    private final Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG | Paint.FILTER_BITMAP_FLAG);
    private final Paint bgPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint glowPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Random random = new Random();

    // The background and the glow change slowly, so they are drawn once into
    // one bitmap and reused until the size or the colors change. Only Adam is
    // drawn on every frame.
    private Bitmap layer;
    private int layerW = 0, layerH = 0;
    private int layerBgColor = 0, layerAccentColor = 0;
    private final float[] idleOut = new float[3];

    private Bitmap base, baseIdle, happy, eyesClosed, eyesLeft, eyesRight;
    // Adam's wave arm frames (the rest of the body is the base picture), in
    // the same order and at the same 560 ms pace as the website's wave combo.
    private Bitmap[] waveFrames;
    private static final float WAVE_X = 226f;
    private static final float WAVE_Y = 130f;
    private boolean loaded = false;

    private LauncherLook.Palette pal = LauncherLook.palette(LauncherLook.defaultConfig());
    private String motion = "calm";
    private String mood = "calm";

    private long startedAt = 0L;
    private long nextBlinkAt = 0L;
    private long blinkUntil = 0L;
    private long nextGlanceAt = 0L;
    private long glanceUntil = 0L;
    private int glanceDir = 0;
    private long greetUntil = 0L;
    private float lookX = 0.5f;
    private long lookUntil = 0L;

    void load(Context ctx) {
        if (loaded) return;
        loaded = true;
        base = loadBitmap(ctx, "adam/adam_base.png");
        baseIdle = loadBitmap(ctx, "adam/adam_base_idle.png");
        happy = loadBitmap(ctx, "adam/adam_happy.png");
        eyesClosed = loadBitmap(ctx, "adam/adam_eyes_closed.png");
        eyesLeft = loadBitmap(ctx, "adam/adam_eyes_left.png");
        eyesRight = loadBitmap(ctx, "adam/adam_eyes_right.png");
        waveFrames = new Bitmap[]{
                loadBitmap(ctx, "adam/adam_wave_a.png"),
                loadBitmap(ctx, "adam/adam_wave_mid.png"),
                loadBitmap(ctx, "adam/adam_wave_b.png"),
                loadBitmap(ctx, "adam/adam_wave_mid2.png"),
        };
    }

    private Bitmap loadBitmap(Context ctx, String path) {
        try (InputStream in = ctx.getAssets().open(path)) {
            return BitmapFactory.decodeStream(in);
        } catch (Exception e) {
            return null;
        }
    }

    void recycle() {
        if (!loaded) return;
        loaded = false;
        for (Bitmap b : new Bitmap[]{base, baseIdle, happy, eyesClosed, eyesLeft, eyesRight}) {
            try {
                if (b != null && !b.isRecycled()) b.recycle();
            } catch (Exception ignored) {
                // Nothing to do.
            }
        }
        if (waveFrames != null) {
            for (Bitmap b : waveFrames) {
                try {
                    if (b != null && !b.isRecycled()) b.recycle();
                } catch (Exception ignored) {
                    // Nothing to do.
                }
            }
        }
        waveFrames = null;
        base = baseIdle = happy = eyesClosed = eyesLeft = eyesRight = null;
        if (layer != null && !layer.isRecycled()) layer.recycle();
        layer = null;
        layerW = layerH = 0;
    }

    void setConfig(JSONObject config) {
        pal = LauncherLook.palette(config);
        motion = config.optString("wp_motion", "calm");
        mood = config.optString("wp_mood", "calm");
    }

    boolean still() {
        return "still".equals(motion) || "sleep".equals(mood);
    }

    long frameDelay() {
        if (AdamWave.waving(System.currentTimeMillis())) return 40L;
        return still() ? 1000L : 40L;
    }

    /** A tap makes Adam smile for a moment. */
    void tap(long now) {
        greetUntil = now + 1600L;
        blinkUntil = Math.max(blinkUntil, now + BLINK_MS);
    }

    /** A longer smile, for example when the charger plugs in. */
    void cheer(long now) {
        greetUntil = now + 2200L;
    }

    /** The eyes follow a finger: xNorm runs from 0 (left edge) to 1 (right edge). */
    void lookAt(float xNorm, long now) {
        lookX = Math.max(0f, Math.min(1f, xNorm));
        lookUntil = now + 1400L;
    }

    /**
     * Draw the background and Adam. When withAdam is false only the
     * background is drawn.
     */
    void draw(Canvas canvas, long now, float xOffset, boolean withAdam) {
        int w = canvas.getWidth();
        int h = canvas.getHeight();
        if (w <= 0 || h <= 0) return;
        if (startedAt == 0L) {
            startedAt = now;
            nextBlinkAt = now + 1800L;
            nextGlanceAt = now + 4200L;
        }
        boolean still = still();
        boolean sleep = "sleep".equals(mood);
        long waveElapsed = AdamWave.waveElapsed(now);
        boolean waving = waveElapsed >= 0;
        float parallax = (xOffset - 0.5f) * w * -0.05f;

        // Background and glow: one cached bitmap, redrawn only when the size
        // or the colors change.
        if (layer == null || layerW != w || layerH != h
                || layerBgColor != pal.bg || layerAccentColor != pal.accent) {
            renderLayer(w, h);
        }
        canvas.drawBitmap(layer, 0f, 0f, null);

        if (!withAdam || base == null) return;

        // Blink and look timers (the site blinks every 2.6 to 5.2 s for 150 ms).
        boolean happyNow = "happy".equals(mood) || now < greetUntil;
        if (!still && !sleep) {
            if (now >= nextBlinkAt) {
                blinkUntil = now + BLINK_MS;
                nextBlinkAt = now + 2600L + (long) (random.nextFloat() * 2600f);
            }
            if ("active".equals(motion) && now >= nextGlanceAt) {
                glanceDir = random.nextBoolean() ? 1 : -1;
                glanceUntil = now + 750L;
                nextGlanceAt = now + 4800L + (long) (random.nextFloat() * 4200f);
            }
        }

        // The 5.2 s breath: the idle twin fades over the rest body, and the
        // body follows the website's adam-idle transform.
        float frameT = 0f;
        float twinAlpha = 0f;
        if (!still) {
            float p = ((now - startedAt) % BREATH_MS) / (float) BREATH_MS;
            frameT = p;
            twinAlpha = p < 0.5f ? easeInOut(p / 0.5f) : easeInOut((1f - p) / 0.5f);
        }

        // A little taller than the screen, so he fills it edge to edge.
        float scale = Math.min((w * 1.60f) / BOARD_W, (h * 1.05f) / BOARD_H);
        if (scale <= 0f) return;
        float cx = w * 0.5f + parallax;
        float bottom = h * 0.995f;

        canvas.save();
        canvas.translate(cx, bottom);
        canvas.scale(scale, scale);
        canvas.translate(-BOARD_W * 0.5f, -BOARD_H);
        if (!still) {
            float[] idle = idleAt(frameT);
            float pivotY = BOARD_H * 0.92f;
            canvas.translate(0f, idle[0] * BOARD_H);
            canvas.translate(BOARD_W * 0.5f, pivotY);
            canvas.scale(idle[1], idle[2]);
            canvas.translate(-BOARD_W * 0.5f, -pivotY);
        }
        paint.setAlpha(255);
        if (waving) {
            // The page's wave: body plus the raised-arm frames, stepped like
            // the website (frame 0 is the body alone).
            canvas.drawBitmap(base, 0, 0, paint);
            int step = (int) ((waveElapsed / AdamWave.STEP_MS)
                    % AdamWave.FRAME_COUNT);
            if (step > 0 && waveFrames != null
                    && step - 1 < waveFrames.length && waveFrames[step - 1] != null) {
                canvas.drawBitmap(waveFrames[step - 1], WAVE_X, WAVE_Y, paint);
            }
        } else if (happyNow && happy != null) {
            // A happy mouth replaces the rest body; the twin waits underneath.
            canvas.drawBitmap(happy, 0, 0, paint);
        } else {
            canvas.drawBitmap(base, 0, 0, paint);
            if (!sleep && twinAlpha > 0.001f && baseIdle != null) {
                paint.setAlpha(Math.round(twinAlpha * 255f));
                canvas.drawBitmap(baseIdle, 0, 0, paint);
                paint.setAlpha(255);
            }
            Bitmap eyes = null;
            if (sleep || now < blinkUntil) {
                eyes = eyesClosed;
            } else if (now < lookUntil || now < glanceUntil) {
                float look = now < lookUntil ? lookX : (glanceDir < 0 ? 0f : 1f);
                if (look < 0.40f) eyes = eyesLeft;
                else if (look > 0.60f) eyes = eyesRight;
            }
            if (eyes != null) canvas.drawBitmap(eyes, 0, 0, paint);
        }
        canvas.restore();
    }

    /** Draw the background and the glow into the cached layer. */
    private void renderLayer(int w, int h) {
        if (layer != null && (layerW != w || layerH != h)) {
            layer.recycle();
            layer = null;
        }
        if (layer == null) layer = Bitmap.createBitmap(w, h, Bitmap.Config.ARGB_8888);
        layerW = w;
        layerH = h;
        Canvas c = new Canvas(layer);
        bgPaint.setShader(new LinearGradient(0, 0, 0, h,
                new int[]{pal.bg, LauncherLook.blend(pal.bg, pal.accent, 0.14f)},
                null, Shader.TileMode.CLAMP));
        c.drawRect(0, 0, w, h, bgPaint);
        int glowColor = Color.argb(96, Color.red(pal.accent),
                Color.green(pal.accent), Color.blue(pal.accent));
        glowPaint.setShader(new RadialGradient(w * 0.5f, h * 0.34f, Math.max(w, h) * 0.60f,
                new int[]{glowColor, Color.TRANSPARENT}, new float[]{0f, 1f},
                Shader.TileMode.CLAMP));
        c.drawRect(0, 0, w, h, glowPaint);
        layerBgColor = pal.bg;
        layerAccentColor = pal.accent;
    }

    /** The adam-idle keyframe at time p (0 to 1): {translateY, scaleX, scaleY}. */
    private float[] idleAt(float p) {
        for (int i = 1; i < IDLE_KEYS.length; i++) {
            if (p <= IDLE_KEYS[i][0]) {
                float from = IDLE_KEYS[i - 1][0];
                float to = IDLE_KEYS[i][0];
                float t = (p - from) / (to - from);
                float e = easeInOut(t);
                idleOut[0] = IDLE_KEYS[i - 1][1] + (IDLE_KEYS[i][1] - IDLE_KEYS[i - 1][1]) * e;
                idleOut[1] = IDLE_KEYS[i - 1][2] + (IDLE_KEYS[i][2] - IDLE_KEYS[i - 1][2]) * e;
                idleOut[2] = IDLE_KEYS[i - 1][3] + (IDLE_KEYS[i][3] - IDLE_KEYS[i - 1][3]) * e;
                return idleOut;
            }
        }
        idleOut[0] = 0f;
        idleOut[1] = 1f;
        idleOut[2] = 1f;
        return idleOut;
    }

    /** CSS ease-in-out, close enough for the 5.2 s breath. */
    private static float easeInOut(float t) {
        if (t < 0.5f) return 2f * t * t;
        return 1f - (float) Math.pow(-2f * t + 2f, 2) / 2f;
    }
}
