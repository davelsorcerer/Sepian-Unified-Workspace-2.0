package com.sepian.owner;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.graphics.Canvas;
import android.os.BatteryManager;
import android.os.Build;
import android.os.Handler;
import android.os.Looper;
import android.view.MotionEvent;
import android.view.View;

import org.json.JSONObject;

/**
 * The home screen background: Adam runs behind the dock, the clock and the
 * app drawer. He follows the website's animation, his eyes follow a finger
 * on the screen, a tap makes him smile, and he smiles when the charger
 * plugs in.
 */
public class AdamView extends View {
    private final AdamAvatar avatar = new AdamAvatar();
    private final Handler handler = new Handler(Looper.getMainLooper());
    private boolean running = false;
    private boolean withAdam = true;
    private boolean receiverOn = false;
    private int lastPlugged = -1;
    private float downX, downY;
    private long downTime = 0L;
    private boolean moved = false;

    private final Runnable frame = new Runnable() {
        public void run() {
            invalidate();
            if (running) handler.postDelayed(this, withAdam ? avatar.frameDelay() : 1000L);
        }
    };

    private final BroadcastReceiver battery = new BroadcastReceiver() {
        public void onReceive(Context context, Intent intent) {
            if (intent == null) return;
            int plugged = intent.getIntExtra(BatteryManager.EXTRA_PLUGGED, 0);
            if (plugged != 0 && lastPlugged == 0) {
                avatar.cheer(System.currentTimeMillis());
                invalidate();
            }
            lastPlugged = plugged;
        }
    };

    public AdamView(Context context) {
        super(context);
        avatar.load(context);
    }

    /** Apply the owner settings (colors, clock, look, motion, Adam on/off). */
    void setConfig(JSONObject config) {
        avatar.setConfig(config);
        withAdam = config.optBoolean("bg_adam", true);
        invalidate();
        updateRunning();
    }

    /** A smile hello, for example when you come back to the home screen. */
    void greet() {
        avatar.tap(System.currentTimeMillis());
        invalidate();
    }

    /** Draw now and restart the frame clock (for a wave from the page). */
    void nudge() {
        if (!running) {
            invalidate();
            return;
        }
        handler.removeCallbacks(frame);
        handler.post(frame);
    }

    @Override
    protected void onDraw(Canvas canvas) {
        super.onDraw(canvas);
        avatar.draw(canvas, System.currentTimeMillis(), 0.5f, withAdam);
    }

    @Override
    protected void onVisibilityChanged(View changedView, int visibility) {
        super.onVisibilityChanged(changedView, visibility);
        updateRunning();
    }

    @Override
    protected void onWindowVisibilityChanged(int visibility) {
        super.onWindowVisibilityChanged(visibility);
        updateRunning();
    }

    @Override
    protected void onAttachedToWindow() {
        super.onAttachedToWindow();
        avatar.load(getContext());
        if (!receiverOn) {
            try {
                IntentFilter filter = new IntentFilter(Intent.ACTION_BATTERY_CHANGED);
                if (Build.VERSION.SDK_INT >= 33) {
                    getContext().registerReceiver(battery, filter, Context.RECEIVER_NOT_EXPORTED);
                } else {
                    getContext().registerReceiver(battery, filter);
                }
                receiverOn = true;
            } catch (Exception ignored) {
                // The charger smile is a bonus; the rest still runs.
            }
        }
        updateRunning();
    }

    @Override
    protected void onDetachedFromWindow() {
        running = false;
        handler.removeCallbacks(frame);
        if (receiverOn) {
            try {
                getContext().unregisterReceiver(battery);
            } catch (Exception ignored) {
                // Already gone.
            }
            receiverOn = false;
        }
        super.onDetachedFromWindow();
    }

    private void updateRunning() {
        boolean should = isShown();
        if (should && !running) {
            running = true;
            handler.removeCallbacks(frame);
            handler.post(frame);
        } else if (!should && running) {
            running = false;
            handler.removeCallbacks(frame);
        }
    }

    @Override
    public boolean onTouchEvent(MotionEvent event) {
        if (getWidth() <= 0) return super.onTouchEvent(event);
        long now = System.currentTimeMillis();
        switch (event.getActionMasked()) {
            case MotionEvent.ACTION_DOWN:
                downX = event.getX();
                downY = event.getY();
                downTime = now;
                moved = false;
                avatar.lookAt(downX / getWidth(), now);
                invalidate();
                return true;
            case MotionEvent.ACTION_MOVE:
                if (Math.abs(event.getX() - downX) > 24f || Math.abs(event.getY() - downY) > 24f) {
                    moved = true;
                }
                avatar.lookAt(event.getX() / getWidth(), now);
                invalidate();
                return true;
            case MotionEvent.ACTION_UP:
                if (!moved && now - downTime < 450L) {
                    avatar.tap(now);
                }
                invalidate();
                return true;
            case MotionEvent.ACTION_CANCEL:
                return true;
            default:
                return super.onTouchEvent(event);
        }
    }
}
