package com.sepian.owner;

import android.content.Context;
import android.content.SharedPreferences;
import android.graphics.Color;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.List;
import java.util.Locale;

/**
 * The one place for the HoMo Phone launcher settings and colors.
 *
 * MainActivity (the owner launcher panel), AdamWallpaperService (Adam as the
 * live wallpaper) and the page bridge all read and save settings here, so the
 * defaults, the checks and the color themes stay the same everywhere.
 */
final class LauncherLook {
    static final String PREFS = "sepian_owner";
    static final String CONFIG_KEY = "launcher_config";

    static final String[] ORIENTATIONS = {"auto", "portrait", "landscape"};
    static final String[] ORIENTATION_LABELS = {"Auto", "Portrait", "Landscape"};
    static final String[] THEMES = {"midnight", "ocean", "aurora", "ember", "mono"};
    static final String[] THEME_LABELS = {"Midnight", "Ocean", "Aurora", "Ember", "Mono"};
    static final String[] DOCK_ITEMS = {"home", "owner", "apps", "browser", "market", "tunes", "vision", "write", "phone", "messages", "messenger", "gmail", "settings"};
    static final String[] DOCK_LABELS = {"Home", "Sepian", "Apps", "Browser", "Market", "Tunes", "Vision", "Write", "Phone", "Messages", "Messenger", "Gmail", "Settings"};
    static final String[] MOTIONS = {"still", "calm", "active"};
    static final String[] MOTION_LABELS = {"Still", "Calm", "Active"};
    static final String[] MOODS = {"calm", "happy", "sleep"};
    static final String[] MOOD_LABELS = {"Calm", "Happy", "Sleep"};

    private static final String[] FLAG_KEYS = {"fullscreen", "keep_awake", "clock", "bg_adam", "wp_clock", "adam_lock", "adam_wake"};
    private static final String[] COLOR_KEYS = {"bg", "dock_color", "accent", "text"};

    /** One color set for the launcher and wallpaper. */
    static class Palette {
        int bg, dockTop, dockBottom, panel, stroke, accent, accent2, text, dim, icon, onAccent;
    }

    private LauncherLook() {
    }

    static boolean validOption(String value, String[] options) {
        if (value == null) return false;
        for (String option : options) {
            if (option.equals(value)) return true;
        }
        return false;
    }

    static boolean validDockItem(String value) {
        return validOption(value, DOCK_ITEMS);
    }

    // ---- Settings ---------------------------------------------------------

    private static JSONArray defaultDock() {
        JSONArray items = new JSONArray();
        for (String item : DOCK_ITEMS) items.put(item);
        return items;
    }

    static JSONObject defaultConfig() {
        JSONObject c = new JSONObject();
        try {
            c.put("orientation", "auto");
            c.put("fullscreen", true);
            c.put("keep_awake", true);
            c.put("clock", true);
            c.put("theme", "midnight");
            c.put("bg", "");
            c.put("dock_color", "");
            c.put("accent", "");
            c.put("text", "");
            c.put("bg_adam", true);
            c.put("adam_lock", true);
            c.put("adam_wake", true);
            c.put("wp_clock", true);
            c.put("wp_motion", "calm");
            c.put("wp_mood", "calm");
            c.put("browser_dock", true);
            c.put("market_dock", true);
            c.put("homo_apps_dock", true);
            c.put("dock_items", defaultDock());
        } catch (Exception ignored) {
            // These keys cannot fail.
        }
        return c;
    }

    /** Saved settings, with every value cleaned and every key present. */
    static JSONObject loadConfig(Context ctx) {
        try {
            SharedPreferences prefs = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
            String stored = prefs.getString(CONFIG_KEY, "");
            JSONObject raw = stored.isEmpty() ? null : new JSONObject(stored);
            JSONObject config = sanitizeConfig(raw, null);
            // Settings saved before the Browser button existed: put it on
            // the dock once. After that the owner can move it like any button.
            if (raw != null && !raw.has("browser_dock")) {
                List<String> items = new ArrayList<>();
                JSONArray dock = config.optJSONArray("dock_items");
                if (dock != null) {
                    for (int i = 0; i < dock.length(); i++) {
                        String item = dock.optString(i, "");
                        if (validDockItem(item) && !items.contains(item)) items.add(item);
                    }
                }
                if (!items.contains("browser")) {
                    items.add("browser");
                    JSONArray ordered = new JSONArray();
                    for (String id : DOCK_ITEMS) {
                        if (items.contains(id)) ordered.put(id);
                    }
                    config.put("dock_items", ordered);
                }
                config.put("browser_dock", true);
                saveConfig(ctx, config);
            }
            // Settings saved before HoMo Market existed: put its button on
            // the dock once. After that the owner can move it like any button.
            if (raw != null && !raw.has("market_dock")) {
                List<String> items = new ArrayList<>();
                JSONArray dock = config.optJSONArray("dock_items");
                if (dock != null) {
                    for (int i = 0; i < dock.length(); i++) {
                        String item = dock.optString(i, "");
                        if (validDockItem(item) && !items.contains(item)) items.add(item);
                    }
                }
                if (!items.contains("market")) {
                    items.add("market");
                    JSONArray ordered = new JSONArray();
                    for (String id : DOCK_ITEMS) {
                        if (items.contains(id)) ordered.put(id);
                    }
                    config.put("dock_items", ordered);
                }
                config.put("market_dock", true);
                saveConfig(ctx, config);
            }
            // Settings saved before HoMo Tunes, Vision and Write existed: put
            // their buttons on the dock once. After that the owner can move
            // them like any other button.
            if (raw != null && !raw.has("homo_apps_dock")) {
                List<String> items = new ArrayList<>();
                JSONArray dock = config.optJSONArray("dock_items");
                if (dock != null) {
                    for (int i = 0; i < dock.length(); i++) {
                        String item = dock.optString(i, "");
                        if (validDockItem(item) && !items.contains(item)) items.add(item);
                    }
                }
                for (String add : new String[]{"tunes", "vision", "write"}) {
                    if (!items.contains(add)) items.add(add);
                }
                JSONArray ordered = new JSONArray();
                for (String id : DOCK_ITEMS) {
                    if (items.contains(id)) ordered.put(id);
                }
                config.put("dock_items", ordered);
                config.put("homo_apps_dock", true);
                saveConfig(ctx, config);
            }
            return config;
        } catch (Exception e) {
            return defaultConfig();
        }
    }

    static void saveConfig(Context ctx, JSONObject config) {
        try {
            ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit()
                    .putString(CONFIG_KEY, config.toString()).commit();
        } catch (Exception ignored) {
            // The launcher still changes on this screen.
        }
    }

    private static boolean coerceBool(Object value, boolean fallback) {
        if (value instanceof Boolean) return ((Boolean) value).booleanValue();
        if (value instanceof Number) return ((Number) value).doubleValue() != 0;
        String raw = value == null ? "" : String.valueOf(value).trim().toLowerCase(Locale.ROOT);
        if (raw.equals("true") || raw.equals("on") || raw.equals("yes") || raw.equals("1")) {
            return true;
        }
        if (raw.equals("false") || raw.equals("off") || raw.equals("no") || raw.equals("0")) {
            return false;
        }
        return fallback;
    }

    /** "" keeps the theme color; null means the value was not a color. */
    private static String cleanColor(Object value) {
        if (value == null || value == JSONObject.NULL) return "";
        String raw = String.valueOf(value).trim();
        if (raw.isEmpty()) return "";
        if (!raw.startsWith("#")) raw = "#" + raw;
        if (raw.matches("#[0-9a-fA-F]{6}")) return raw.toLowerCase(Locale.ROOT);
        return null;
    }

    private static JSONArray cleanDock(Object value, JSONArray fallback) {
        List<String> found = new ArrayList<>();
        if (value instanceof JSONArray) {
            JSONArray arr = (JSONArray) value;
            for (int i = 0; i < arr.length(); i++) {
                String item = arr.optString(i, "").trim().toLowerCase(Locale.ROOT);
                if (validDockItem(item) && !found.contains(item)) found.add(item);
            }
        } else if (value != null && value != JSONObject.NULL) {
            for (String part : String.valueOf(value).split(",")) {
                String item = part.trim().toLowerCase(Locale.ROOT);
                if (validDockItem(item) && !found.contains(item)) found.add(item);
            }
        }
        if (found.isEmpty()) return fallback;
        JSONArray out = new JSONArray();
        for (String item : found) out.put(item);
        return out;
    }

    /** Merge raw values onto base (or the defaults) and clean them. */
    static JSONObject sanitizeConfig(JSONObject raw, JSONObject base) {
        if (base == null) base = defaultConfig();
        JSONObject out = new JSONObject();
        try {
            String orientation = base.optString("orientation", "auto").trim().toLowerCase(Locale.ROOT);
            out.put("orientation", validOption(orientation, ORIENTATIONS) ? orientation : "auto");
            for (String key : FLAG_KEYS) out.put(key, base.optBoolean(key, true));
            out.put("browser_dock", base.optBoolean("browser_dock", true));
            out.put("market_dock", base.optBoolean("market_dock", true));
            out.put("homo_apps_dock", base.optBoolean("homo_apps_dock", true));
            String theme = base.optString("theme", "midnight").trim().toLowerCase(Locale.ROOT);
            out.put("theme", validOption(theme, THEMES) ? theme : "midnight");
            for (String key : COLOR_KEYS) out.put(key, base.optString(key, ""));
            String motion = base.optString("wp_motion", "calm").trim().toLowerCase(Locale.ROOT);
            out.put("wp_motion", validOption(motion, MOTIONS) ? motion : "calm");
            String mood = base.optString("wp_mood", "calm").trim().toLowerCase(Locale.ROOT);
            out.put("wp_mood", validOption(mood, MOODS) ? mood : "calm");
            JSONArray dock = base.optJSONArray("dock_items");
            out.put("dock_items", dock == null ? defaultDock() : dock);

            if (raw == null) return out;
            String v = raw.optString("orientation", "").trim().toLowerCase(Locale.ROOT);
            if (raw.has("orientation") && validOption(v, ORIENTATIONS)) {
                out.put("orientation", v);
            }
            v = raw.optString("theme", "").trim().toLowerCase(Locale.ROOT);
            if (raw.has("theme") && validOption(v, THEMES)) out.put("theme", v);
            for (String key : FLAG_KEYS) {
                if (raw.has(key)) {
                    out.put(key, coerceBool(raw.opt(key), out.optBoolean(key, true)));
                }
            }
            if (raw.has("browser_dock")) {
                out.put("browser_dock", coerceBool(raw.opt("browser_dock"), true));
            }
            if (raw.has("market_dock")) {
                out.put("market_dock", coerceBool(raw.opt("market_dock"), true));
            }
            if (raw.has("homo_apps_dock")) {
                out.put("homo_apps_dock", coerceBool(raw.opt("homo_apps_dock"), true));
            }
            for (String key : COLOR_KEYS) {
                if (raw.has(key)) {
                    String c = cleanColor(raw.opt(key));
                    if (c != null) out.put(key, c);
                }
            }
            v = raw.optString("wp_motion", "").trim().toLowerCase(Locale.ROOT);
            if (raw.has("wp_motion") && validOption(v, MOTIONS)) out.put("wp_motion", v);
            v = raw.optString("wp_mood", "").trim().toLowerCase(Locale.ROOT);
            if (raw.has("wp_mood") && validOption(v, MOODS)) out.put("wp_mood", v);
            if (raw.has("dock_items") || raw.has("dock")) {
                Object dv = raw.has("dock_items") ? raw.opt("dock_items") : raw.opt("dock");
                out.put("dock_items", cleanDock(dv, out.optJSONArray("dock_items")));
            }
        } catch (Exception ignored) {
            // Keep whatever was copied from the base.
        }
        return out;
    }

    // ---- Colors -----------------------------------------------------------

    static Palette palette(JSONObject config) {
        Palette p = paletteForTheme(config.optString("theme", "midnight"));

        String bgHex = config.optString("bg", "");
        if (!bgHex.isEmpty()) {
            try {
                p.bg = Color.parseColor(bgHex);
                p.dockBottom = p.bg;
                p.dockTop = blend(p.bg, 0xFFFFFFFF, 0.05f);
                p.panel = blend(p.bg, 0xFFFFFFFF, 0.06f);
                p.stroke = blend(p.bg, 0xFFFFFFFF, 0.18f);
            } catch (Exception ignored) {
                // Keep the theme color.
            }
        }
        String dockHex = config.optString("dock_color", "");
        if (!dockHex.isEmpty()) {
            try {
                p.dockTop = Color.parseColor(dockHex);
                p.dockBottom = p.dockTop;
            } catch (Exception ignored) {
                // Keep the theme color.
            }
        }
        String accentHex = config.optString("accent", "");
        if (!accentHex.isEmpty()) {
            try {
                p.accent = Color.parseColor(accentHex);
                p.accent2 = blend(p.accent, 0xFFFFFFFF, 0.30f);
            } catch (Exception ignored) {
                // Keep the theme color.
            }
        }
        String textHex = config.optString("text", "");
        if (!textHex.isEmpty()) {
            try {
                p.text = Color.parseColor(textHex);
                p.dim = blend(p.text, p.bg, 0.35f);
            } catch (Exception ignored) {
                // Keep the theme color.
            }
        }
        p.icon = p.text;
        p.onAccent = inkFor(p.accent);
        return p;
    }

    static Palette paletteForTheme(String theme) {
        Palette p = new Palette();
        if ("ocean".equals(theme)) {
            p.bg = 0xFF061A2B; p.dockTop = 0xFF0B2A40; p.dockBottom = 0xFF04121F;
            p.panel = 0xFF0C2438; p.stroke = 0xFF1E4763; p.accent = 0xFF35C5FF;
            p.accent2 = 0xFF5CE1E6; p.text = 0xFFEAF8FF; p.dim = 0xFF9CC3D8;
        } else if ("aurora".equals(theme)) {
            p.bg = 0xFF0B1024; p.dockTop = 0xFF141B3D; p.dockBottom = 0xFF080C1C;
            p.panel = 0xFF121936; p.stroke = 0xFF2A3263; p.accent = 0xFF8B7BFF;
            p.accent2 = 0xFF5EF2C2; p.text = 0xFFF0F1FF; p.dim = 0xFFB0B6DE;
        } else if ("ember".equals(theme)) {
            p.bg = 0xFF1A0F0C; p.dockTop = 0xFF2A1712; p.dockBottom = 0xFF120907;
            p.panel = 0xFF23130F; p.stroke = 0xFF4A2A20; p.accent = 0xFFFF7A45;
            p.accent2 = 0xFFFFC36B; p.text = 0xFFFFF1E8; p.dim = 0xFFD8B3A3;
        } else if ("mono".equals(theme)) {
            p.bg = 0xFF0B0C0E; p.dockTop = 0xFF17191D; p.dockBottom = 0xFF090A0C;
            p.panel = 0xFF141619; p.stroke = 0xFF2B2F36; p.accent = 0xFFE8EAED;
            p.accent2 = 0xFF9AA0A6; p.text = 0xFFF5F6F7; p.dim = 0xFFA0A6AD;
        } else {
            p.bg = 0xFF0D1220; p.dockTop = 0xFF121B30; p.dockBottom = 0xFF090E1A;
            p.panel = 0xFF131D33; p.stroke = 0xFF24314C; p.accent = 0xFF49A8FF;
            p.accent2 = 0xFF7BE0C3; p.text = 0xFFEEF2FF; p.dim = 0xFFA9B7D2;
        }
        p.icon = p.text;
        p.onAccent = inkFor(p.accent);
        return p;
    }

    static int blend(int a, int b, float t) {
        float s = 1f - t;
        int r = Math.round(Color.red(a) * s + Color.red(b) * t);
        int g = Math.round(Color.green(a) * s + Color.green(b) * t);
        int bl = Math.round(Color.blue(a) * s + Color.blue(b) * t);
        return Color.rgb(clamp(r), clamp(g), clamp(bl));
    }

    private static int clamp(int value) {
        return Math.max(0, Math.min(255, value));
    }

    static int inkFor(int color) {
        double lum = (0.299 * Color.red(color) + 0.587 * Color.green(color)
                + 0.114 * Color.blue(color)) / 255.0;
        return lum > 0.55 ? 0xFF081522 : 0xFFFFFFFF;
    }
}
