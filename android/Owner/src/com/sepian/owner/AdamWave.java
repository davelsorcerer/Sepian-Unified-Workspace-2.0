package com.sepian.owner;

/**
 * Shared state for the wave the live Sepian page sends to the native Adam.
 *
 * The Sepian page draws Adam's expressions and motions. The owner app also
 * draws the same Adam natively on the lock screen, as the live wallpaper and
 * on the home screen when the page is offline. The page reports the current
 * animation through {@code SepianOwner.head(json)}, the bridge in MainActivity
 * stores it here, and every native view asks this class what to draw. That
 * way Adam waves on the regular screen too, not only inside the web UI.
 */
final class AdamWave {
    private static volatile String anim = "";
    private static volatile long startedAt = 0L;
    private static volatile long durationMs = 0L;
    /** The website steps the wave frames every 560 ms. */
    static final long STEP_MS = 560L;
    static final int FRAME_COUNT = 5;

    private AdamWave() {
    }

    /** Start (or clear, with an empty name) the animation the page reports. */
    static void set(String name, long ms) {
        String key = name == null ? "" : name.trim().toLowerCase();
        if (key.isEmpty()) {
            anim = "";
            durationMs = 0L;
            return;
        }
        long now = System.currentTimeMillis();
        anim = key;
        startedAt = now;
        durationMs = ms > 0L ? ms : 3000L;
    }

    /** Elapsed ms into the active wave, or -1 when no wave is active. */
    static long waveElapsed(long now) {
        if (!"wave".equals(anim)) return -1L;
        long elapsed = now - startedAt;
        if (elapsed < 0L || elapsed >= durationMs) {
            if (elapsed >= durationMs) anim = "";
            return -1L;
        }
        return elapsed;
    }

    static boolean waving(long now) {
        return waveElapsed(now) >= 0;
    }
}
