package com.sepian.owner;

import android.app.Activity;
import android.app.KeyguardManager;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.pm.ActivityInfo;
import android.graphics.Typeface;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.MotionEvent;
import android.view.View;
import android.view.WindowManager;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.TextView;

import org.json.JSONObject;

import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.Locale;

/**
 * The custom Adam lock screen.
 *
 * It shows over the phone's real lock screen (the system keyguard) when Adam
 * wakes the screen with the wake word while the screen is off, and when the
 * owner taps Lock screen in the Apps drawer. Adam is behind a large clock and
 * the date. A tap does nothing, and holding the screen unlocks the phone.
 */
public class LockActivity extends Activity {
    /** How long a press on the lock screen is held before it unlocks. */
    private static final long LOCK_HOLD_MS = 1800L;
    private static final long WAKE_KEEP_ON_MS = 90000L;
    private static volatile boolean showing = false;

    private JSONObject config;
    private LauncherLook.Palette pal;
    private TextView clockView;
    private TextView dateView;
    private TextView lockHint;
    private SimpleDateFormat clockFormat;
    private SimpleDateFormat dateFormat;
    private boolean holding = false;
    private boolean unlocking = false;
    private boolean finished = false;
    private boolean receiverOn = false;

    private final Handler handler = new Handler(Looper.getMainLooper());

    private final Runnable unlockHold = new Runnable() {
        public void run() {
            if (holding) unlock();
        }
    };

    private final Runnable tick = new Runnable() {
        public void run() {
            refreshClock();
            if (!finished) handler.postDelayed(this, 1000L);
        }
    };

    private final Runnable clearKeepOn = new Runnable() {
        public void run() {
            try {
                getWindow().clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
            } catch (Exception ignored) {
                // The window is already gone.
            }
        }
    };

    private final BroadcastReceiver present = new BroadcastReceiver() {
        public void onReceive(Context context, Intent intent) {
            if (intent != null && Intent.ACTION_USER_PRESENT.equals(intent.getAction())) {
                // The phone was unlocked with a fingerprint, face or PIN.
                finishLock();
            }
        }
    };

    static boolean isShowing() {
        return showing;
    }

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        showing = true;
        if (Build.VERSION.SDK_INT >= 27) {
            setShowWhenLocked(true);
        } else {
            getWindow().addFlags(WindowManager.LayoutParams.FLAG_SHOW_WHEN_LOCKED);
        }
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN);
        config = LauncherLook.loadConfig(this);
        applyWake(getIntent());
        pal = LauncherLook.palette(config);
        clockFormat = new SimpleDateFormat("HH:mm", Locale.getDefault());
        dateFormat = new SimpleDateFormat("EEEE, d MMMM", Locale.getDefault());
        buildScreen();
        applyWindowStyle();
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        applyWake(intent);
        resetHint();
    }

    /** Wake from the wake word: turn the screen on and show this lock screen. */
    private void applyWake(Intent intent) {
        if (intent == null
                || !LockScreenService.ACTION_WAKE.equals(intent.getAction())) return;
        LockScreenService.cancelWake(this);
        try {
            if (Build.VERSION.SDK_INT >= 27) {
                setShowWhenLocked(true);
                setTurnScreenOn(true);
            } else {
                getWindow().addFlags(WindowManager.LayoutParams.FLAG_SHOW_WHEN_LOCKED
                        | WindowManager.LayoutParams.FLAG_TURN_SCREEN_ON);
            }
            getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
            handler.removeCallbacks(clearKeepOn);
            handler.postDelayed(clearKeepOn, WAKE_KEEP_ON_MS);
        } catch (Exception ignored) {
            // The screen may still turn on by the full-screen notification.
        }
    }

    private int dp(float value) {
        return Math.round(value * getResources().getDisplayMetrics().density);
    }

    private void buildScreen() {
        FrameLayout root = new FrameLayout(this);
        root.setBackgroundColor(pal.bg);

        AdamView adam = new AdamView(this);
        adam.setConfig(config);
        root.addView(adam, new FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.MATCH_PARENT));

        LinearLayout top = new LinearLayout(this);
        top.setOrientation(LinearLayout.VERTICAL);
        top.setGravity(Gravity.CENTER_HORIZONTAL);
        top.setPadding(dp(16), dp(72), dp(16), 0);

        clockView = new TextView(this);
        clockView.setTextColor(pal.text);
        clockView.setTextSize(TypedValue.COMPLEX_UNIT_SP, 68);
        clockView.setTypeface(Typeface.DEFAULT_BOLD);
        clockView.setGravity(Gravity.CENTER);
        clockView.setSingleLine(true);
        clockView.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
        top.addView(clockView, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT,
                LinearLayout.LayoutParams.WRAP_CONTENT));

        dateView = new TextView(this);
        dateView.setTextColor(pal.dim);
        dateView.setTextSize(TypedValue.COMPLEX_UNIT_SP, 17);
        dateView.setGravity(Gravity.CENTER);
        dateView.setSingleLine(true);
        dateView.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
        top.addView(dateView, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT,
                LinearLayout.LayoutParams.WRAP_CONTENT));

        root.addView(top, new FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.WRAP_CONTENT,
                Gravity.TOP | Gravity.CENTER_HORIZONTAL));

        lockHint = new TextView(this);
        lockHint.setText("Hold the screen to unlock");
        lockHint.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13);
        lockHint.setTextColor(pal.dim);
        lockHint.setGravity(Gravity.CENTER);
        lockHint.setPadding(dp(14), dp(8), dp(14), dp(8));
        lockHint.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
        FrameLayout.LayoutParams hintParams = new FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.WRAP_CONTENT,
                FrameLayout.LayoutParams.WRAP_CONTENT,
                Gravity.BOTTOM | Gravity.CENTER_HORIZONTAL);
        hintParams.bottomMargin = dp(26);
        root.addView(lockHint, hintParams);

        // A full screen touch layer: a tap does nothing, holding unlocks.
        View touch = new View(this);
        touch.setClickable(true);
        touch.setFocusable(true);
        touch.setOnTouchListener(new View.OnTouchListener() {
            public boolean onTouch(View v, MotionEvent event) {
                switch (event.getActionMasked()) {
                    case MotionEvent.ACTION_DOWN:
                        holding = true;
                        if (lockHint != null) lockHint.setText("Keep holding to unlock...");
                        handler.removeCallbacks(unlockHold);
                        handler.postDelayed(unlockHold, LOCK_HOLD_MS);
                        return true;
                    case MotionEvent.ACTION_UP:
                    case MotionEvent.ACTION_CANCEL:
                        holding = false;
                        handler.removeCallbacks(unlockHold);
                        resetHint();
                        return true;
                    default:
                        return true;
                }
            }
        });
        root.addView(touch, new FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.MATCH_PARENT));

        setContentView(root);
        refreshClock();
    }

    private void refreshClock() {
        if (clockView == null || dateView == null) return;
        Date now = new Date();
        clockView.setText(clockFormat.format(now));
        dateView.setText(dateFormat.format(now));
    }

    private void resetHint() {
        if (lockHint != null) lockHint.setText("Hold the screen to unlock");
    }

    private void applyWindowStyle() {
        try {
            getWindow().setStatusBarColor(pal.bg);
            getWindow().setNavigationBarColor(pal.bg);
            String orientation = config.optString("orientation", "auto");
            if ("portrait".equals(orientation)) {
                setRequestedOrientation(ActivityInfo.SCREEN_ORIENTATION_PORTRAIT);
            } else if ("landscape".equals(orientation)) {
                setRequestedOrientation(ActivityInfo.SCREEN_ORIENTATION_LANDSCAPE);
            }
            if (config.optBoolean("fullscreen", true)) {
                hideSystemUi();
            } else {
                showSystemUi();
            }
        } catch (Exception ignored) {
            // Keep the current window style.
        }
    }

    private void hideSystemUi() {
        getWindow().getDecorView().setSystemUiVisibility(
                View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY
                        | View.SYSTEM_UI_FLAG_FULLSCREEN
                        | View.SYSTEM_UI_FLAG_HIDE_NAVIGATION
                        | View.SYSTEM_UI_FLAG_LAYOUT_STABLE
                        | View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN
                        | View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION);
    }

    private void showSystemUi() {
        getWindow().getDecorView().setSystemUiVisibility(View.SYSTEM_UI_FLAG_VISIBLE);
    }

    @Override
    public void onWindowFocusChanged(boolean hasFocus) {
        super.onWindowFocusChanged(hasFocus);
        if (hasFocus && config != null && config.optBoolean("fullscreen", true)) {
            hideSystemUi();
        }
    }

    /** Hold the screen for LOCK_HOLD_MS to unlock the phone. */
    private void unlock() {
        if (unlocking || finished) return;
        unlocking = true;
        holding = false;
        if (lockHint != null) lockHint.setText("Unlocking...");
        KeyguardManager km = (KeyguardManager) getSystemService(Context.KEYGUARD_SERVICE);
        if (Build.VERSION.SDK_INT >= 26 && km != null) {
            km.requestDismissKeyguard(this, new KeyguardManager.KeyguardDismissCallback() {
                @Override
                public void onDismissSucceeded() {
                    finishLock();
                }

                @Override
                public void onDismissCancelled() {
                    unlocking = false;
                    resetHint();
                }

                @Override
                public void onDismissError() {
                    finishLock();
                }
            });
            return;
        }
        if (km != null) {
            try {
                KeyguardManager.KeyguardLock lock = km.newKeyguardLock("HoMoPhone");
                lock.disableKeyguard();
            } catch (Exception ignored) {
                // The lock screen still closes; the keyguard stays as it was.
            }
        }
        finishLock();
    }

    private void finishLock() {
        if (finished) return;
        finished = true;
        holding = false;
        handler.removeCallbacks(unlockHold);
        handler.removeCallbacks(tick);
        handler.removeCallbacks(clearKeepOn);
        if (Build.VERSION.SDK_INT >= 21) {
            finishAndRemoveTask();
        } else {
            finish();
        }
        overridePendingTransition(0, 0);
    }

    @Override
    protected void onResume() {
        super.onResume();
        refreshClock();
        handler.removeCallbacks(tick);
        handler.postDelayed(tick, 1000L);
        if (!receiverOn) {
            try {
                IntentFilter filter = new IntentFilter(Intent.ACTION_USER_PRESENT);
                if (Build.VERSION.SDK_INT >= 33) {
                    registerReceiver(present, filter, Context.RECEIVER_NOT_EXPORTED);
                } else {
                    registerReceiver(present, filter);
                }
                receiverOn = true;
            } catch (Exception ignored) {
                // The hold-to-unlock path still works.
            }
        }
    }

    @Override
    protected void onPause() {
        super.onPause();
        handler.removeCallbacks(tick);
        handler.removeCallbacks(clearKeepOn);
        try {
            getWindow().clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        } catch (Exception ignored) {
            // The window is already gone.
        }
        holding = false;
        handler.removeCallbacks(unlockHold);
        resetHint();
        if (receiverOn) {
            try {
                unregisterReceiver(present);
            } catch (Exception ignored) {
                // Already gone.
            }
            receiverOn = false;
        }
    }

    @Override
    protected void onDestroy() {
        showing = false;
        handler.removeCallbacks(tick);
        handler.removeCallbacks(unlockHold);
        handler.removeCallbacks(clearKeepOn);
        if (receiverOn) {
            try {
                unregisterReceiver(present);
            } catch (Exception ignored) {
                // Already gone.
            }
            receiverOn = false;
        }
        super.onDestroy();
    }

    @Override
    public void onBackPressed() {
        // Back does not leave the lock screen. Hold the screen to unlock.
    }
}
