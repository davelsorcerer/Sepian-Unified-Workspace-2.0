package com.sepian.owner;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

import org.json.JSONObject;

/** Put the wake mode and Adam lock screen service back after boot or update. */
public class BootReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context context, Intent intent) {
        if (context == null || intent == null || intent.getAction() == null) return;
        String action = intent.getAction();
        if (!Intent.ACTION_BOOT_COMPLETED.equals(action)
                && !Intent.ACTION_MY_PACKAGE_REPLACED.equals(action)) {
            return;
        }
        JSONObject config = LauncherLook.loadConfig(context);
        if (config.optBoolean("adam_lock", true)
                || config.optBoolean("adam_wake", true)) {
            LockScreenService.start(context);
        }
    }
}
