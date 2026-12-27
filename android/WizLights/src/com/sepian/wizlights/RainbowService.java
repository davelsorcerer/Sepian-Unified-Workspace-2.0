package com.sepian.wizlights;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.os.Binder;
import android.os.Build;
import android.os.Handler;
import android.os.HandlerThread;
import android.os.IBinder;
import android.os.Looper;
import android.os.PowerManager;
import android.os.SystemClock;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.Iterator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Random;

/**
 * Runs light effects while the app is in the background or the screen is off.
 * Every light can have its own effect; a light without its own effect follows
 * the main effect. Effects (same rules as the Python WiZ plugins):
 *  - rainbow: chase or all, the seven colours; start sets the lights to red;
 *  - fire: random red, orange and amber embers with guttering brightness;
 *  - fade: blends the selected colour with its opposite colour and back;
 *  - party: random bright colours on each light;
 *  - police: red and blue alternate across the lights;
 *  - strobe: white flashes;
 *  - candle: slow warm amber flicker;
 *  - breathe: the selected colour fades up and down.
 * Each effect keeps its own speed, so different effects can run together.
 * stop leaves each light on the colour it reached.
 */
public class RainbowService extends Service {
    public static final String ACTION_START = "com.sepian.wizlights.action.START";
    public static final String ACTION_STOP = "com.sepian.wizlights.action.STOP";
    public static final String EXTRA_DEVICES = "devices";
    public static final String EXTRA_MODE = "mode";
    public static final String EXTRA_EFFECT = "effect";
    public static final String EXTRA_LIGHT_EFFECTS = "lightEffects";
    public static final String EXTRA_INTERVAL_MS = "intervalMs";
    public static final String EXTRA_BRIGHTNESS = "brightness";
    public static final String EXTRA_COLOUR = "colour";
    public static final String EXTRA_COLOUR_NAME = "colourName";

    private static final String CHANNEL_ID = "rainbow";
    private static final int NOTIF_ID = 41;
    private static final String[] NAMES = WizClient.RAINBOW_NAMES;
    private static final int[][] RGB = WizClient.RAINBOW_RGB;

    public interface Listener {
        void onRainbowState(boolean running, String message);
    }

    public class LocalBinder extends Binder {
        public RainbowService getService() {
            return RainbowService.this;
        }
    }

    private final IBinder binder = new LocalBinder();
    private final List<WizProtocol.Device> targets = new ArrayList<>();
    // IP -> effect name for lights that do not follow the main effect.
    private final Map<String, String> lightEffects = new HashMap<>();
    private final Map<String, Integer> indices = new HashMap<>();
    private final Map<String, Double> heat = new HashMap<>();
    // Per-effect state: when it ran last, chase cursor, all position, frame,
    // fade/breathe phase and direction.
    private final Map<String, Long> lastRun = new HashMap<>();
    private final Map<String, Integer> cursors = new HashMap<>();
    private final Map<String, Integer> allPos = new HashMap<>();
    private final Map<String, Integer> frames = new HashMap<>();
    private final Map<String, Double> phases = new HashMap<>();
    private final Map<String, Integer> dirs = new HashMap<>();
    private final Random random = new Random();
    private HandlerThread loopThread;
    private Handler worker;
    private Handler mainHandler;
    private PowerManager.WakeLock wakeLock;
    private volatile Listener listener;
    private volatile boolean running = false;
    private volatile String statusText = "Not running.";
    private String mode = "chase";
    private String effect = "rainbow";
    private volatile long intervalMs = 3000L;
    private volatile int brightness = 100;
    private int[] baseRgb = {0, 0, 255};
    private String baseName = "blue";
    private String lastColour = "";

    private final Runnable ticker = new Runnable() {
        @Override
        public void run() {
            if (!running) {
                return;
            }
            advance();
            if (running) {
                worker.postDelayed(this, effectTick());
            }
        }
    };

    @Override
    public void onCreate() {
        super.onCreate();
        loopThread = new HandlerThread("wiz-rainbow");
        loopThread.start();
        worker = new Handler(loopThread.getLooper());
        mainHandler = new Handler(Looper.getMainLooper());
        createChannel();
        try {
            PowerManager pm = (PowerManager) getSystemService(POWER_SERVICE);
            if (pm != null) {
                wakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK,
                        "SepianRainbow:rainbow");
                wakeLock.setReferenceCounted(false);
            }
        } catch (Exception ignored) {
            wakeLock = null;
        }
    }

    @Override
    public IBinder onBind(Intent intent) {
        return binder;
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        String action = intent != null ? intent.getAction() : null;
        if (ACTION_STOP.equals(action)) {
            stopEverything();
            return START_NOT_STICKY;
        }
        if (ACTION_START.equals(action) && intent != null) {
            enterForeground("HoMo Rainbow");
            final List<WizProtocol.Device> devices =
                    parseDevices(intent.getStringExtra(EXTRA_DEVICES));
            final String newMode = intent.getStringExtra(EXTRA_MODE) != null
                    ? intent.getStringExtra(EXTRA_MODE) : "chase";
            final String newEffect = intent.getStringExtra(EXTRA_EFFECT) != null
                    ? intent.getStringExtra(EXTRA_EFFECT) : "rainbow";
            final String effectsJson = intent.getStringExtra(EXTRA_LIGHT_EFFECTS);
            final long newInterval = intent.getLongExtra(EXTRA_INTERVAL_MS, 3000L);
            final int newBrightness = intent.getIntExtra(EXTRA_BRIGHTNESS, 100);
            final int[] colour = intent.getIntArrayExtra(EXTRA_COLOUR);
            final String colourName = intent.getStringExtra(EXTRA_COLOUR_NAME);
            worker.post(new Runnable() {
                @Override
                public void run() {
                    startEngine(devices, newMode, newInterval, newBrightness,
                            newEffect, effectsJson, colour, colourName);
                }
            });
        }
        return START_NOT_STICKY;
    }

    @Override
    public void onDestroy() {
        running = false;
        if (worker != null) {
            worker.removeCallbacksAndMessages(null);
        }
        releaseWake();
        if (loopThread != null) {
            loopThread.quitSafely();
        }
        super.onDestroy();
    }

    public void setListener(Listener value) {
        this.listener = value;
        if (value != null) {
            value.onRainbowState(running, statusText);
        }
    }

    public boolean isRunning() {
        return running;
    }

    public String getStatusText() {
        return statusText;
    }

    public void stopRainbow() {
        if (mainHandler != null) {
            mainHandler.post(new Runnable() {
                @Override
                public void run() {
                    stopEverything();
                }
            });
        }
    }

    public void stepNow() {
        if (worker == null) {
            return;
        }
        worker.post(new Runnable() {
            @Override
            public void run() {
                if (targets.isEmpty()) {
                    return;
                }
                List<WizProtocol.Device> group = groupByEffect().get("rainbow");
                if (group != null && !group.isEmpty()) {
                    advanceRainbow(group);
                    lastRun.put("rainbow", SystemClock.uptimeMillis());
                    statusText = describeGroups(groupByEffect());
                    notifyListener();
                    updateNotification();
                    if (running) {
                        worker.removeCallbacks(ticker);
                        worker.postDelayed(ticker, effectTick());
                    }
                } else {
                    advance();
                }
            }
        });
    }

    public void setInterval(final long ms) {
        if (worker == null) {
            return;
        }
        worker.post(new Runnable() {
            @Override
            public void run() {
                intervalMs = Math.max(200L, ms);
                if (running) {
                    worker.removeCallbacks(ticker);
                    worker.postDelayed(ticker, effectTick());
                }
            }
        });
    }

    public void setMode(final String value) {
        if (worker == null) {
            return;
        }
        worker.post(new Runnable() {
            @Override
            public void run() {
                mode = "all".equals(value) ? "all" : "chase";
            }
        });
    }

    public void setEffect(final String value) {
        if (worker == null) {
            return;
        }
        worker.post(new Runnable() {
            @Override
            public void run() {
                String next = normalizeEffect(value);
                if (next.equals(effect)) {
                    return;
                }
                effect = next;
                if (running && !targets.isEmpty()) {
                    restartGroups();
                }
            }
        });
    }

    /** Change the effect of single lights. The JSON maps IP to effect name. */
    public void setLightEffects(final String json) {
        if (worker == null) {
            return;
        }
        worker.post(new Runnable() {
            @Override
            public void run() {
                Map<String, String> next = parseLightEffects(json);
                if (next.equals(lightEffects)) {
                    return;
                }
                lightEffects.clear();
                lightEffects.putAll(next);
                if (running && !targets.isEmpty()) {
                    restartGroups();
                }
            }
        });
    }

    public void setBrightness(final int pct) {
        brightness = Math.max(10, Math.min(100, pct));
    }

    // ---- engine (worker thread only) -------------------------------------

    private void resetEffect() {
        heat.clear();
        indices.clear();
        lastRun.clear();
        cursors.clear();
        allPos.clear();
        frames.clear();
        phases.clear();
        dirs.clear();
    }

    private String effectFor(WizProtocol.Device device) {
        String own = lightEffects.get(device.ip);
        if (own != null && !own.isEmpty()) {
            return normalizeEffect(own);
        }
        return normalizeEffect(effect);
    }

    private Map<String, List<WizProtocol.Device>> groupByEffect() {
        Map<String, List<WizProtocol.Device>> out = new LinkedHashMap<>();
        for (WizProtocol.Device device : targets) {
            String fx = effectFor(device);
            List<WizProtocol.Device> group = out.get(fx);
            if (group == null) {
                group = new ArrayList<>();
                out.put(fx, group);
            }
            group.add(device);
        }
        return out;
    }

    private void startRainbow(List<WizProtocol.Device> group) {
        if (group == null || group.isEmpty()) {
            return;
        }
        for (WizProtocol.Device device : group) {
            indices.put(device.ip, 0);
            sendColour(device.ip, RGB[0]);
        }
        lastColour = NAMES[0];
        allPos.put("rainbow", 1);
        cursors.put("rainbow", 0);
    }

    /** Start every active effect again from its first step. */
    private void restartGroups() {
        Map<String, List<WizProtocol.Device>> groups = groupByEffect();
        resetEffect();
        long now = SystemClock.uptimeMillis();
        for (Map.Entry<String, List<WizProtocol.Device>> entry : groups.entrySet()) {
            String fx = entry.getKey();
            if ("rainbow".equals(fx)) {
                startRainbow(entry.getValue());
                lastRun.put("rainbow", now);
            } else {
                lastRun.put(fx, now - periodOf(fx));
            }
        }
        advance();
        if (running) {
            worker.removeCallbacks(ticker);
            worker.postDelayed(ticker, effectTick());
        }
    }

    private void startEngine(List<WizProtocol.Device> devices, String newMode,
                             long newInterval, int newBrightness, String newEffect,
                             String effectsJson, int[] colour, String colourName) {
        running = false;
        worker.removeCallbacks(ticker);
        targets.clear();
        targets.addAll(devices);
        resetEffect();
        mode = "all".equals(newMode) ? "all" : "chase";
        effect = normalizeEffect(newEffect);
        intervalMs = Math.max(200L, newInterval);
        brightness = Math.max(10, Math.min(100, newBrightness));
        lightEffects.clear();
        lightEffects.putAll(parseLightEffects(effectsJson));
        if (colour != null && colour.length >= 3) {
            baseRgb = new int[]{clamp255(colour[0]), clamp255(colour[1]),
                    clamp255(colour[2])};
            baseName = colourName == null || colourName.isEmpty()
                    ? rgbName(baseRgb) : colourName;
        }
        if (targets.isEmpty()) {
            statusText = "No lights selected.";
            notifyListener();
            return;
        }
        acquireWake();
        running = true;
        long now = SystemClock.uptimeMillis();
        Map<String, List<WizProtocol.Device>> groups = groupByEffect();
        for (Map.Entry<String, List<WizProtocol.Device>> entry : groups.entrySet()) {
            String fx = entry.getKey();
            if ("rainbow".equals(fx)) {
                startRainbow(entry.getValue());
                lastRun.put("rainbow", now);
            } else {
                lastRun.put(fx, now - periodOf(fx));
            }
        }
        advance();
        worker.postDelayed(ticker, effectTick());
    }

    private void stopEngine(String message) {
        running = false;
        if (worker != null) {
            worker.removeCallbacks(ticker);
        }
        releaseWake();
        statusText = message;
        notifyListener();
    }

    private long periodOf(String fx) {
        if ("rainbow".equals(fx)) {
            return intervalMs;
        }
        if ("fire".equals(fx)) {
            return 150L;
        }
        if ("fade".equals(fx)) {
            return 100L;
        }
        if ("party".equals(fx)) {
            return 350L;
        }
        if ("police".equals(fx)) {
            return 450L;
        }
        if ("strobe".equals(fx)) {
            return 90L;
        }
        if ("candle".equals(fx)) {
            return 180L;
        }
        return 100L;
    }

    /** The tick is as fast as the fastest active effect. */
    private long effectTick() {
        long tick = Long.MAX_VALUE;
        for (String fx : groupByEffect().keySet()) {
            tick = Math.min(tick, periodOf(fx));
        }
        if (tick == Long.MAX_VALUE) {
            return intervalMs;
        }
        return Math.max(40L, tick);
    }

    private void advance() {
        if (targets.isEmpty()) {
            return;
        }
        long now = SystemClock.uptimeMillis();
        Map<String, List<WizProtocol.Device>> groups = groupByEffect();
        for (Map.Entry<String, List<WizProtocol.Device>> entry : groups.entrySet()) {
            String fx = entry.getKey();
            long period = periodOf(fx);
            Long last = lastRun.get(fx);
            if (last != null && now - last < period - 5L) {
                continue;
            }
            lastRun.put(fx, now);
            List<WizProtocol.Device> group = entry.getValue();
            if ("rainbow".equals(fx)) {
                advanceRainbow(group);
            } else if ("fire".equals(fx)) {
                advanceFire(group);
            } else if ("fade".equals(fx)) {
                advanceFade(group);
            } else if ("party".equals(fx)) {
                advanceParty(group);
            } else if ("police".equals(fx)) {
                advancePolice(group);
            } else if ("strobe".equals(fx)) {
                advanceStrobe(group);
            } else if ("candle".equals(fx)) {
                advanceCandle(group);
            } else if ("breathe".equals(fx)) {
                advanceBreathe(group);
            }
        }
        statusText = describeGroups(groups);
        notifyListener();
        updateNotification();
    }

    private void advanceRainbow(List<WizProtocol.Device> group) {
        if (group.isEmpty()) {
            return;
        }
        int count = RGB.length;
        if ("all".equals(mode)) {
            Integer prev = allPos.get("rainbow");
            int pos = (prev == null ? 0 : prev) % count;
            for (WizProtocol.Device device : group) {
                indices.put(device.ip, pos);
                sendColour(device.ip, RGB[pos]);
            }
            allPos.put("rainbow", (pos + 1) % count);
            lastColour = NAMES[pos];
        } else {
            Integer prevCursor = cursors.get("rainbow");
            int cursor = (prevCursor == null ? 0 : prevCursor) % group.size();
            WizProtocol.Device device = group.get(cursor);
            Integer prev = indices.get(device.ip);
            int pos = ((prev == null ? 0 : prev) + 1) % count;
            indices.put(device.ip, pos);
            sendColour(device.ip, RGB[pos]);
            lastColour = NAMES[pos];
            cursors.put("rainbow", (cursor + 1) % group.size());
        }
    }

    private void advanceFire(List<WizProtocol.Device> group) {
        int count = WizClient.FIRE_RGB.length;
        for (WizProtocol.Device device : group) {
            Double prev = heat.get(device.ip);
            double h = prev == null ? 0.5 : prev;
            h += (random.nextDouble() - 0.5) * 0.16;
            if (random.nextDouble() < 0.06) {
                h = 0.1;
            }
            h = Math.max(0.0, Math.min(1.0, h));
            heat.put(device.ip, h);
            int idx = (int) Math.min(count - 1,
                    random.nextDouble() * (1.4 + h * 3.2));
            int level = (int) Math.round(brightness * (0.35 + 0.65 * h));
            level = Math.max(WizClient.MIN_DIMMING, Math.min(brightness, level));
            sendColour(device.ip, WizClient.FIRE_RGB[idx], level);
        }
    }

    private void advanceFade(List<WizProtocol.Device> group) {
        int[] partner = complement(baseRgb);
        Double prevPhase = phases.get("fade");
        double phase = prevPhase == null ? 0.0 : prevPhase;
        Integer prevDir = dirs.get("fade");
        int direction = prevDir == null ? 1 : prevDir;
        phase += 0.02 * direction;
        if (phase >= 1.0) {
            phase = 1.0;
            direction = -1;
        } else if (phase <= 0.0) {
            phase = 0.0;
            direction = 1;
        }
        phases.put("fade", phase);
        dirs.put("fade", direction);
        double t = 0.5 - 0.5 * Math.cos(Math.PI * phase);
        int[] rgb = blend(baseRgb, partner, t);
        for (WizProtocol.Device device : group) {
            sendColour(device.ip, rgb);
        }
    }

    private void advanceParty(List<WizProtocol.Device> group) {
        int count = WizClient.PARTY_RGB.length;
        int idx = random.nextInt(count);
        for (WizProtocol.Device device : group) {
            sendColour(device.ip, WizClient.PARTY_RGB[idx]);
            idx = (idx + 1 + random.nextInt(count - 1)) % count;
        }
    }

    private void advancePolice(List<WizProtocol.Device> group) {
        Integer prevFrame = frames.get("police");
        int frame = prevFrame == null ? 0 : prevFrame;
        for (int i = 0; i < group.size(); i++) {
            WizProtocol.Device device = group.get(i);
            boolean red = ((i + frame) % 2) == 0;
            sendColour(device.ip, red ? RGB[0] : RGB[4]);
        }
        frames.put("police", (frame + 1) % 2);
    }

    private void advanceStrobe(List<WizProtocol.Device> group) {
        Integer prevFrame = frames.get("strobe");
        int frame = prevFrame == null ? 0 : prevFrame;
        boolean flash = (frame % 2) == 0;
        int level = flash ? 100 : WizClient.MIN_DIMMING;
        int[] white = {255, 255, 255};
        for (WizProtocol.Device device : group) {
            sendColour(device.ip, white, level);
        }
        frames.put("strobe", (frame + 1) % 2);
    }

    private void advanceCandle(List<WizProtocol.Device> group) {
        int count = WizClient.CANDLE_RGB.length;
        for (WizProtocol.Device device : group) {
            Double prev = heat.get(device.ip);
            double h = prev == null ? 0.5 : prev;
            h = Math.max(0.0, Math.min(1.0, h + (random.nextDouble() - 0.5) * 0.10));
            heat.put(device.ip, h);
            int idx = (int) Math.min(count - 1,
                    random.nextDouble() * 1.2 + h * 2.0);
            int level = (int) Math.round(brightness * (0.45 + 0.55 * h));
            level = Math.max(WizClient.MIN_DIMMING, Math.min(brightness, level));
            sendColour(device.ip, WizClient.CANDLE_RGB[idx], level);
        }
    }

    private void advanceBreathe(List<WizProtocol.Device> group) {
        Double prevPhase = phases.get("breathe");
        double phase = prevPhase == null ? 0.0 : prevPhase;
        Integer prevDir = dirs.get("breathe");
        int direction = prevDir == null ? 1 : prevDir;
        phase += 0.015 * direction;
        if (phase >= 1.0) {
            phase = 1.0;
            direction = -1;
        } else if (phase <= 0.0) {
            phase = 0.0;
            direction = 1;
        }
        phases.put("breathe", phase);
        dirs.put("breathe", direction);
        double t = 0.5 - 0.5 * Math.cos(Math.PI * phase);
        int level = (int) Math.round(WizClient.MIN_DIMMING
                + (brightness - WizClient.MIN_DIMMING) * t);
        for (WizProtocol.Device device : group) {
            sendColour(device.ip, baseRgb, level);
        }
    }

    private String lightName(WizProtocol.Device device) {
        return device.name == null || device.name.isEmpty() ? device.ip : device.name;
    }

    private String nextLight(List<WizProtocol.Device> group) {
        if (group.isEmpty()) {
            return "";
        }
        if ("all".equals(mode)) {
            return "all lights";
        }
        Integer prevCursor = cursors.get("rainbow");
        int cursor = (prevCursor == null ? 0 : prevCursor) % group.size();
        return lightName(group.get(cursor));
    }

    private String describe() {
        return describeGroups(groupByEffect());
    }

    private String describeGroups(Map<String, List<WizProtocol.Device>> groups) {
        if (targets.isEmpty() || groups.isEmpty()) {
            return "Not running.";
        }
        if (groups.size() == 1) {
            String fx = groups.keySet().iterator().next();
            List<WizProtocol.Device> group = groups.get(fx);
            if ("rainbow".equals(fx)) {
                String light = "all".equals(mode) ? "all lights" : lightName(group.get(0));
                return ("all".equals(mode) ? "All together" : "Chase")
                        + ": " + light + " -> " + lastColour
                        + "  |  Next: " + nextLight(group);
            }
            return capitalize(fx) + " on " + lightCount(group) + ".";
        }
        StringBuilder out = new StringBuilder();
        for (Map.Entry<String, List<WizProtocol.Device>> entry : groups.entrySet()) {
            if (out.length() > 0) {
                out.append("  |  ");
            }
            List<WizProtocol.Device> group = entry.getValue();
            out.append(capitalize(entry.getKey())).append(" on ");
            if (group.size() == 1) {
                out.append(lightName(group.get(0)));
            } else {
                out.append(group.size()).append(" lights");
            }
        }
        return out.toString();
    }

    private String stopMessage() {
        if (targets.isEmpty()) {
            return "Rainbow stopped.";
        }
        Map<String, List<WizProtocol.Device>> groups = groupByEffect();
        if (groups.size() <= 1) {
            String fx = groups.isEmpty()
                    ? normalizeEffect(effect) : groups.keySet().iterator().next();
            if ("rainbow".equals(fx)) {
                return "Rainbow stopped.";
            }
            return capitalize(fx) + " stopped.";
        }
        return "Effects stopped.";
    }

    private String lightCount(List<WizProtocol.Device> group) {
        int count = group.size();
        return count + (count == 1 ? " light" : " lights");
    }

    private void sendColour(String ip, int[] rgb) {
        sendColour(ip, rgb, brightness);
    }

    private void sendColour(String ip, int[] rgb, int level) {
        try {
            WizClient.setColour(ip, rgb, level);
        } catch (Exception exc) {
            statusText = "Send error: " + exc.getMessage();
            notifyListener();
        }
    }

    private void notifyListener() {
        final Listener current = listener;
        if (current == null || mainHandler == null) {
            return;
        }
        final boolean state = running;
        final String text = statusText;
        mainHandler.post(new Runnable() {
            @Override
            public void run() {
                Listener target = listener;
                if (target != null) {
                    target.onRainbowState(state, text);
                }
            }
        });
    }

    private void acquireWake() {
        try {
            if (wakeLock != null && !wakeLock.isHeld()) {
                wakeLock.acquire();
            }
        } catch (Exception ignored) {
        }
    }

    private void releaseWake() {
        try {
            if (wakeLock != null && wakeLock.isHeld()) {
                wakeLock.release();
            }
        } catch (Exception ignored) {
        }
    }

    private void stopEverything() {
        final String message = stopMessage();
        worker.post(new Runnable() {
            @Override
            public void run() {
                stopEngine(message);
            }
        });
        stopForeground(true);
        stopSelf();
    }

    private static String normalizeEffect(String value) {
        String text = value == null ? "" : value.trim().toLowerCase(Locale.US);
        for (String name : WizClient.EFFECT_NAMES) {
            if (name.equals(text)) {
                return name;
            }
        }
        return "rainbow";
    }

    private static int clamp255(int value) {
        return Math.max(0, Math.min(255, value));
    }

    private static int[] complement(int[] rgb) {
        int max = Math.max(rgb[0], Math.max(rgb[1], rgb[2]));
        int min = Math.min(rgb[0], Math.min(rgb[1], rgb[2]));
        int sum = max + min;
        return new int[]{clamp255(sum - rgb[0]), clamp255(sum - rgb[1]),
                clamp255(sum - rgb[2])};
    }

    private static int[] blend(int[] a, int[] b, double t) {
        return new int[]{
                clamp255((int) Math.round(a[0] + (b[0] - a[0]) * t)),
                clamp255((int) Math.round(a[1] + (b[1] - a[1]) * t)),
                clamp255((int) Math.round(a[2] + (b[2] - a[2]) * t))
        };
    }

    private static String capitalize(String value) {
        if (value == null || value.isEmpty()) {
            return "";
        }
        return Character.toUpperCase(value.charAt(0)) + value.substring(1);
    }

    private static String rgbName(int[] rgb) {
        return String.format(Locale.US, "#%02x%02x%02x", rgb[0], rgb[1], rgb[2]);
    }

    // ---- notification ----------------------------------------------------

    private void createChannel() {
        if (Build.VERSION.SDK_INT >= 26) {
            NotificationManager nm = (NotificationManager)
                    getSystemService(NOTIFICATION_SERVICE);
            if (nm != null) {
                NotificationChannel channel = new NotificationChannel(CHANNEL_ID,
                        "HoMo Rainbow", NotificationManager.IMPORTANCE_LOW);
                channel.setDescription("Keeps the light effect running");
                nm.createNotificationChannel(channel);
            }
        }
    }

    private Notification buildNotification(String text) {
        Notification.Builder builder;
        if (Build.VERSION.SDK_INT >= 26) {
            builder = new Notification.Builder(this, CHANNEL_ID);
        } else {
            builder = new Notification.Builder(this);
        }
        Intent open = new Intent(this, MainActivity.class);
        open.setFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_CLEAR_TOP);
        PendingIntent pending = PendingIntent.getActivity(this, 0, open,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
        builder.setSmallIcon(R.drawable.ic_rainbow)
                .setContentTitle("HoMo Rainbow")
                .setContentText(text)
                .setContentIntent(pending)
                .setOngoing(true)
                .setOnlyAlertOnce(true);
        return builder.build();
    }

    private void enterForeground(String text) {
        Notification notification = buildNotification(text);
        if (Build.VERSION.SDK_INT >= 29) {
            startForeground(NOTIF_ID, notification,
                    ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC);
        } else {
            startForeground(NOTIF_ID, notification);
        }
    }

    private void updateNotification() {
        try {
            NotificationManager nm = (NotificationManager)
                    getSystemService(NOTIFICATION_SERVICE);
            if (nm != null && running) {
                nm.notify(NOTIF_ID, buildNotification(statusText));
            }
        } catch (Exception ignored) {
        }
    }

    private static Map<String, String> parseLightEffects(String json) {
        Map<String, String> out = new HashMap<>();
        if (json == null || json.isEmpty()) {
            return out;
        }
        try {
            JSONObject obj = new JSONObject(json);
            Iterator<String> keys = obj.keys();
            while (keys.hasNext()) {
                String ip = keys.next();
                if (!WizProtocol.isLanIp(ip)) {
                    continue;
                }
                String wanted = obj.optString(ip, "").trim().toLowerCase(Locale.US);
                for (String name : WizClient.EFFECT_NAMES) {
                    if (name.equals(wanted)) {
                        out.put(ip, name);
                        break;
                    }
                }
            }
        } catch (Exception ignored) {
        }
        return out;
    }

    private static List<WizProtocol.Device> parseDevices(String json) {
        List<WizProtocol.Device> out = new ArrayList<>();
        if (json == null) {
            return out;
        }
        try {
            JSONArray arr = new JSONArray(json);
            for (int i = 0; i < arr.length(); i++) {
                JSONObject item = arr.getJSONObject(i);
                String ip = item.optString("ip", "");
                if (!WizProtocol.isLanIp(ip)) {
                    continue;
                }
                String mac = item.optString("mac", "");
                String name = item.optString("name", "");
                if (name.isEmpty()) {
                    name = WizProtocol.defaultName(ip, mac);
                }
                out.add(new WizProtocol.Device(name, ip, mac,
                        item.optString("module", ""), item.optString("type", "light")));
            }
        } catch (Exception ignored) {
        }
        return out;
    }
}
