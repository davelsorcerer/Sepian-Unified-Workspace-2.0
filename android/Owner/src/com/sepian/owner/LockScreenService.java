package com.sepian.owner;

import android.Manifest;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.content.pm.ServiceInfo;
import android.os.Build;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.os.PowerManager;

import org.json.JSONObject;

/**
 * Keeps the phone listening for the wake word in wake mode, and wakes the
 * screen to the custom Adam lock screen when Adam answers.
 *
 * The service does not open the lock screen when the screen turns off or
 * when the phone locks by itself. In wake mode it holds a partial wake lock
 * so the microphone keeps listening with the screen off. When Adam wakes
 * from the wake word while the screen is off, postWake() turns the screen on
 * and opens the Adam lock screen over the real Android lock screen. When the
 * screen is on, Adam's reply does not open the lock screen. The Lock screen button in
 * the Apps drawer asks for the same screen without waking the screen. The
 * owner can turn the lock screen (setting "adam_lock") and wake mode
 * (setting "adam_wake") off in the launcher panel.
 */
public class LockScreenService extends Service {
    static final String CHANNEL_ID = "adam_lock";
    static final String WAKE_CHANNEL_ID = "adam_wake";
    static final String ACTION_WAKE = "com.sepian.owner.action.WAKE";
    static final String ACTION_LOCK = "com.sepian.owner.action.LOCK";
    private static final int NOTIFY_ID = 4310;
    private static final int WAKE_NOTIFY_ID = 4311;

    private final Handler handler = new Handler(Looper.getMainLooper());
    private PowerManager.WakeLock wakeLock;

    private final Runnable showLockNow = new Runnable() {
        public void run() {
            showLockExplicit();
        }
    };

    /** Start the Adam lock screen and wake service. Safe to call more than once. */
    static void start(Context context) {
        try {
            Intent intent = new Intent(context, LockScreenService.class);
            if (Build.VERSION.SDK_INT >= 26) {
                context.startForegroundService(intent);
            } else {
                context.startService(intent);
            }
        } catch (Exception ignored) {
            // The lock screen still works when the app opens for the next lock.
        }
    }

    /** Show the Adam lock screen now after the owner tapped Lock screen. */
    static void requestLockScreen(Context context) {
        if (context == null) return;
        try {
            Intent intent = new Intent(context, LockScreenService.class);
            intent.setAction(ACTION_LOCK);
            if (Build.VERSION.SDK_INT >= 26) {
                context.startForegroundService(intent);
            } else {
                context.startService(intent);
            }
        } catch (Exception ignored) {
            // The real lock screen still locks the phone.
        }
    }

    /** Turn the screen on to the Adam lock screen and say that Adam is speaking. */
    static void postWake(Context context) {
        if (context == null) return;
        try {
            PowerManager pm = (PowerManager) context.getSystemService(
                    Context.POWER_SERVICE);
            // Only a screen that is off wakes to the Adam lock screen. While
            // the owner is using the phone, Adam's reply plays where it is.
            if (pm != null && pm.isInteractive() && !LockActivity.isShowing()) {
                cancelWake(context);
                return;
            }
            createChannels(context);
            try {
                if (pm != null && !pm.isInteractive()) {
                    @SuppressWarnings("deprecation")
                    PowerManager.WakeLock screen = pm.newWakeLock(
                            PowerManager.SCREEN_BRIGHT_WAKE_LOCK
                                    | PowerManager.ACQUIRE_CAUSES_WAKEUP,
                            "homo:wake");
                    screen.setReferenceCounted(false);
                    screen.acquire(10000L);
                }
            } catch (Exception ignored) {
                // setTurnScreenOn in LockActivity still wakes the screen.
            }
            Intent wake = new Intent(context, LockActivity.class);
            wake.setAction(ACTION_WAKE);
            wake.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK
                    | Intent.FLAG_ACTIVITY_SINGLE_TOP
                    | Intent.FLAG_ACTIVITY_NO_ANIMATION
                    | Intent.FLAG_ACTIVITY_EXCLUDE_FROM_RECENTS);
            int flags = PendingIntent.FLAG_UPDATE_CURRENT;
            if (Build.VERSION.SDK_INT >= 23) flags |= PendingIntent.FLAG_IMMUTABLE;
            PendingIntent pi = PendingIntent.getActivity(context, 1, wake, flags);
            NotificationManager manager = (NotificationManager) context.getSystemService(
                    Context.NOTIFICATION_SERVICE);
            if (manager != null) {
                Notification.Builder builder;
                if (Build.VERSION.SDK_INT >= 26) {
                    builder = new Notification.Builder(context, WAKE_CHANNEL_ID);
                } else {
                    builder = new Notification.Builder(context);
                    builder.setPriority(Notification.PRIORITY_HIGH);
                    builder.setSound(null);
                    builder.setVibrate(null);
                }
                builder.setSmallIcon(android.R.drawable.ic_lock_idle_lock)
                        .setContentTitle(context.getString(R.string.wake_notify_title))
                        .setContentText(context.getString(R.string.wake_notify_text))
                        .setContentIntent(pi)
                        .setFullScreenIntent(pi, true)
                        .setAutoCancel(true)
                        .setShowWhen(false)
                        .setOnlyAlertOnce(true)
                        .setCategory(Notification.CATEGORY_CALL);
                if (Build.VERSION.SDK_INT >= 21) {
                    builder.setVisibility(Notification.VISIBILITY_PUBLIC);
                }
                manager.notify(WAKE_NOTIFY_ID, builder.build());
            }
            // Direct start is the fallback when the full-screen intent is not
            // allowed. It works when "show over other apps" is granted.
            try {
                context.startActivity(wake);
            } catch (Exception ignored) {
                // The notification stays as the way to open the lock screen.
            }
        } catch (Exception ignored) {
            // The next wake word tries again.
        }
    }

    static void cancelWake(Context context) {
        try {
            NotificationManager manager = (NotificationManager) context.getSystemService(
                    Context.NOTIFICATION_SERVICE);
            if (manager != null) manager.cancel(WAKE_NOTIFY_ID);
        } catch (Exception ignored) {
            // Nothing to cancel.
        }
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    @Override
    public void onCreate() {
        super.onCreate();
        createChannels(this);
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        JSONObject config = LauncherLook.loadConfig(this);
        boolean lockOn = config.optBoolean("adam_lock", true);
        boolean wakeOn = config.optBoolean("adam_wake", true);
        if (!lockOn && !wakeOn) {
            releaseWakeLock();
            stopSelf();
            return START_NOT_STICKY;
        }
        updateWakeLock(wakeOn);
        try {
            startInForeground(wakeOn);
        } catch (Exception e) {
            // The system did not allow a foreground service start now.
            releaseWakeLock();
            stopSelf();
            return START_NOT_STICKY;
        }
        handler.removeCallbacks(showLockNow);
        if (lockOn && intent != null && ACTION_LOCK.equals(intent.getAction())) {
            handler.postDelayed(showLockNow, 300L);
        }
        return START_STICKY;
    }

    private boolean hasRecordAudio() {
        try {
            return checkSelfPermission(Manifest.permission.RECORD_AUDIO)
                    == PackageManager.PERMISSION_GRANTED;
        } catch (Exception e) {
            return false;
        }
    }

    private void updateWakeLock(boolean on) {
        try {
            if (on) {
                if (wakeLock == null) {
                    PowerManager pm = (PowerManager) getSystemService(Context.POWER_SERVICE);
                    if (pm == null) return;
                    wakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK,
                            "homo:listen");
                    wakeLock.setReferenceCounted(false);
                }
                if (!wakeLock.isHeld()) wakeLock.acquire();
            } else {
                releaseWakeLock();
            }
        } catch (Exception ignored) {
            // Listening still runs while the screen is on.
        }
    }

    private void releaseWakeLock() {
        try {
            if (wakeLock != null && wakeLock.isHeld()) wakeLock.release();
        } catch (Exception ignored) {
            // Already released.
        }
        wakeLock = null;
    }

    private void startInForeground(boolean wakeOn) {
        Notification.Builder builder;
        if (Build.VERSION.SDK_INT >= 26) {
            builder = new Notification.Builder(this, CHANNEL_ID);
        } else {
            builder = new Notification.Builder(this);
        }
        builder.setSmallIcon(android.R.drawable.ic_lock_idle_lock)
                .setContentTitle(getString(R.string.lock_notify_title))
                .setContentText(getString(wakeOn ? R.string.wake_ongoing_text
                        : R.string.lock_notify_text))
                .setOngoing(true)
                .setContentIntent(openAppIntent());
        Notification notification = builder.build();
        if (Build.VERSION.SDK_INT >= 34) {
            int type = ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE;
            if (wakeOn && hasRecordAudio()) {
                type |= ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE;
            }
            try {
                startForeground(NOTIFY_ID, notification, type);
            } catch (Exception e) {
                startForeground(NOTIFY_ID, notification,
                        ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE);
            }
        } else if (Build.VERSION.SDK_INT >= 29) {
            if (wakeOn && hasRecordAudio()) {
                try {
                    startForeground(NOTIFY_ID, notification,
                            ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE);
                    return;
                } catch (Exception ignored) {
                    // Fall back to a plain foreground service.
                }
            }
            startForeground(NOTIFY_ID, notification);
        } else {
            startForeground(NOTIFY_ID, notification);
        }
    }

    private PendingIntent openAppIntent() {
        Intent open = new Intent(this, MainActivity.class);
        open.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_SINGLE_TOP);
        int flags = PendingIntent.FLAG_UPDATE_CURRENT;
        if (Build.VERSION.SDK_INT >= 23) flags |= PendingIntent.FLAG_IMMUTABLE;
        return PendingIntent.getActivity(this, 0, open, flags);
    }

    private static void createChannels(Context context) {
        if (Build.VERSION.SDK_INT < 26) return;
        try {
            NotificationManager manager =
                    (NotificationManager) context.getSystemService(Context.NOTIFICATION_SERVICE);
            if (manager == null) return;
            NotificationChannel channel = new NotificationChannel(
                    CHANNEL_ID, "Adam lock screen",
                    NotificationManager.IMPORTANCE_LOW);
            channel.setShowBadge(false);
            channel.setSound(null, null);
            manager.createNotificationChannel(channel);
            NotificationChannel wakeChannel = new NotificationChannel(
                    WAKE_CHANNEL_ID, "Adam wakes the screen",
                    NotificationManager.IMPORTANCE_HIGH);
            wakeChannel.setShowBadge(false);
            wakeChannel.setSound(null, null);
            wakeChannel.enableVibration(false);
            wakeChannel.setLockscreenVisibility(Notification.VISIBILITY_PUBLIC);
            manager.createNotificationChannel(wakeChannel);
        } catch (Exception ignored) {
            // The service still runs without the channels.
        }
    }

    /** Open the Adam lock screen over the keyguard for the Lock screen button. */
    private void showLockExplicit() {
        try {
            Intent lock = new Intent(this, LockActivity.class);
            lock.setAction(ACTION_LOCK);
            lock.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK
                    | Intent.FLAG_ACTIVITY_NO_ANIMATION
                    | Intent.FLAG_ACTIVITY_EXCLUDE_FROM_RECENTS
                    | Intent.FLAG_ACTIVITY_SINGLE_TOP);
            startActivity(lock);
        } catch (Exception ignored) {
            // The real lock screen still locks the phone.
        }
    }

    @Override
    public void onDestroy() {
        handler.removeCallbacks(showLockNow);
        releaseWakeLock();
        super.onDestroy();
    }
}
