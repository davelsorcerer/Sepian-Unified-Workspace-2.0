package com.sepian.owner;

import android.content.Context;
import android.content.SharedPreferences;
import android.graphics.Canvas;
import android.os.Handler;
import android.os.Looper;
import android.service.wallpaper.WallpaperService;
import android.view.MotionEvent;
import android.view.SurfaceHolder;

import org.json.JSONObject;

/**
 * Adam as the phone live wallpaper (home screen outside HoMo Phone and
 * the lock screen). It draws with AdamAvatar, the same drawing the Owner home
 * screen uses, and follows the same owner settings in LauncherLook.
 */
public class AdamWallpaperService extends WallpaperService {

    @Override
    public Engine onCreateEngine() {
        return new AdamEngine();
    }

    private class AdamEngine extends Engine
            implements SharedPreferences.OnSharedPreferenceChangeListener {
        private final Handler handler = new Handler(Looper.getMainLooper());
        private final AdamAvatar avatar = new AdamAvatar();

        private SharedPreferences prefs;
        private boolean visible = false;
        private float xOffset = 0.5f;
        private int surfaceWidth = 1;

        private final Runnable frame = new Runnable() {
            public void run() {
                drawFrame();
                if (visible) handler.postDelayed(this, avatar.frameDelay());
            }
        };

        @Override
        public void onCreate(SurfaceHolder holder) {
            super.onCreate(holder);
            avatar.load(AdamWallpaperService.this);
            avatar.setConfig(LauncherLook.loadConfig(AdamWallpaperService.this));
            try {
                prefs = getSharedPreferences(LauncherLook.PREFS, Context.MODE_PRIVATE);
                prefs.registerOnSharedPreferenceChangeListener(this);
            } catch (Exception ignored) {
                // Settings still load on the next surface change.
            }
        }

        @Override
        public void onDestroy() {
            visible = false;
            handler.removeCallbacks(frame);
            if (prefs != null) {
                try {
                    prefs.unregisterOnSharedPreferenceChangeListener(this);
                } catch (Exception ignored) {
                    // Already gone.
                }
                prefs = null;
            }
            avatar.recycle();
            super.onDestroy();
        }

        @Override
        public void onSharedPreferenceChanged(SharedPreferences sharedPreferences, String key) {
            avatar.setConfig(LauncherLook.loadConfig(AdamWallpaperService.this));
            if (visible) {
                drawFrame();
                handler.removeCallbacks(frame);
                handler.postDelayed(frame, avatar.frameDelay());
            }
        }

        @Override
        public void onSurfaceChanged(SurfaceHolder holder, int format, int width, int height) {
            super.onSurfaceChanged(holder, format, width, height);
            surfaceWidth = Math.max(1, width);
            drawFrame();
        }

        @Override
        public void onSurfaceDestroyed(SurfaceHolder holder) {
            visible = false;
            handler.removeCallbacks(frame);
            super.onSurfaceDestroyed(holder);
        }

        @Override
        public void onVisibilityChanged(boolean visible) {
            this.visible = visible;
            handler.removeCallbacks(frame);
            if (!visible) return;
            drawFrame();
            handler.postDelayed(frame, avatar.frameDelay());
        }

        @Override
        public void onOffsetsChanged(float xOffset, float yOffset, float xOffsetStep,
                                     float yOffsetStep, int xPixelOffset, int yPixelOffset) {
            this.xOffset = xOffset;
            if (visible) drawFrame();
        }

        @Override
        public void onTouchEvent(MotionEvent event) {
            super.onTouchEvent(event);
            long now = System.currentTimeMillis();
            switch (event.getActionMasked()) {
                case MotionEvent.ACTION_DOWN:
                case MotionEvent.ACTION_MOVE:
                    avatar.lookAt(event.getX() / surfaceWidth, now);
                    if (visible) drawFrame();
                    break;
                case MotionEvent.ACTION_UP:
                    avatar.tap(now);
                    if (visible) drawFrame();
                    break;
                default:
                    break;
            }
        }

        private void drawFrame() {
            SurfaceHolder holder = getSurfaceHolder();
            if (holder == null) return;
            Canvas canvas = null;
            try {
                canvas = holder.lockCanvas();
                if (canvas == null) return;
                avatar.draw(canvas, System.currentTimeMillis(), xOffset, true);
            } catch (Exception ignored) {
                // The surface went away; the next frame tries again.
            } finally {
                if (canvas != null) {
                    try {
                        holder.unlockCanvasAndPost(canvas);
                    } catch (Exception ignored) {
                        // Nothing to do.
                    }
                }
            }
        }
    }
}
