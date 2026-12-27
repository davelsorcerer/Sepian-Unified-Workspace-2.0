package com.sepian.wizlights;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.ComponentName;
import android.content.DialogInterface;
import android.content.Intent;
import android.content.ServiceConnection;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.text.InputType;
import android.util.TypedValue;
import android.view.View;
import android.view.ViewGroup;
import android.widget.Button;
import android.widget.CheckBox;
import android.widget.EditText;
import android.widget.GridLayout;
import android.widget.LinearLayout;
import android.widget.RadioButton;
import android.widget.RadioGroup;
import android.widget.ScrollView;
import android.widget.SeekBar;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.HashMap;
import java.util.HashSet;
import java.util.Iterator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

    /**
 * HoMo Rainbow: find and set up WiZ bulbs on this Wi-Fi, switch them, set
 * brightness, pick a colour, and run light effects (rainbow, fire, fade,
 * party, police, strobe, candle, breathe). Rainbow has two modes:
 *  - chase: one light changes colour per interval, the rest hold;
 *  - all: every light changes colour together.
 */
public class MainActivity extends Activity {
    private static final int BG = Color.parseColor("#0d1220");
    private static final int CARD = Color.parseColor("#182238");
    private static final int TEXT = Color.parseColor("#f2f5ff");
    private static final int MUTED = Color.parseColor("#9aa7c2");
    private static final int ACCENT = Color.parseColor("#ffb703");
    private static final int PERMISSION_NOTIFICATIONS = 101;
    private static final int PERMISSION_NEARBY = 102;
    private static final int PERMISSION_LOCATION = 103;
    private static final long MIN_INTERVAL_MS = 500L;
    private static final long INTERVAL_STEP_MS = 250L;
    private static final int INTERVAL_MAX_PROGRESS = 39;
    private static final int EFFECT_ID_BASE = 2000;
    private static final String DEFAULT_TIPS =
            "Keep the phone on the same Wi-Fi as the bulbs. Scan uses Wi-Fi "
                    + "broadcast, the WiZ registration message, a sweep of every "
                    + "address on the Wi-Fi, and Bluetooth for nearby WiZ devices.";

    private SharedPreferences prefs;
    private final List<WizProtocol.Device> devices = new ArrayList<>();
    private final List<WizProtocol.BleDevice> bleDevices = new ArrayList<>();
    private final Set<String> selected = new HashSet<>();
    private final Map<String, String> lightEffects = new LinkedHashMap<>();
    private final Set<String> bleSelected = new HashSet<>();
    private final ExecutorService io = Executors.newSingleThreadExecutor();
    private final Handler ui = new Handler(Looper.getMainLooper());

    private LinearLayout lightsBox;
    private LinearLayout bleBox;
    private TextView bleHeading;
    private TextView lightsHint;
    private TextView tipsView;
    private TextView scanStatus;
    private TextView brightnessLabel;
    private TextView intervalLabel;
    private TextView rainbowStatus;
    private SeekBar brightnessBar;
    private SeekBar intervalBar;
    private RadioButton rbChase;
    private RadioButton rbAll;
    private RadioGroup modeGroup;
    private RadioGroup effectGroup;
    private LinearLayout lightEffectBox;
    private final List<Button> paletteButtons = new ArrayList<>();
    private int colourIndex = 6;
    private Button scanBtn;
    private Button rainbowBtn;
    private Button setupBtn;
    private EditText ipInput;
    private EditText setupSsidInput;
    private EditText setupPwdInput;
    private TextView setupStatus;

    private RainbowService service;
    private boolean bound = false;
    private boolean rainbowRunning = false;
    private WizSetup setupTask;
    private boolean settingUp = false;

    private int localCursor = 0;
    private final Map<String, Integer> localIndices = new HashMap<>();

    private final RainbowService.Listener rainbowListener = new RainbowService.Listener() {
        @Override
        public void onRainbowState(boolean running, String message) {
            updateRainbowUi(running, message);
        }
    };

    private final ServiceConnection connection = new ServiceConnection() {
        @Override
        public void onServiceConnected(ComponentName name, IBinder ib) {
            service = ((RainbowService.LocalBinder) ib).getService();
            bound = true;
            service.setListener(rainbowListener);
        }

        @Override
        public void onServiceDisconnected(ComponentName name) {
            bound = false;
            service = null;
        }
    };

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        prefs = getSharedPreferences("wizlights", MODE_PRIVATE);
        loadState();
        getWindow().setStatusBarColor(BG);
        getWindow().setNavigationBarColor(BG);
        setContentView(buildUi());
        renderLights();
    }

    @Override
    protected void onStart() {
        super.onStart();
        bindService(new Intent(this, RainbowService.class), connection, BIND_AUTO_CREATE);
    }

    @Override
    protected void onStop() {
        if (bound) {
            if (service != null) {
                service.setListener(null);
            }
            unbindService(connection);
            bound = false;
            service = null;
        }
        super.onStop();
    }

    @Override
    protected void onDestroy() {
        io.shutdownNow();
        super.onDestroy();
    }

    // ---- state -----------------------------------------------------------

    private void loadState() {
        devices.clear();
        selected.clear();
        String raw = prefs.getString("devices", "[]");
        try {
            JSONArray arr = new JSONArray(raw);
            for (int i = 0; i < arr.length(); i++) {
                JSONObject o = arr.getJSONObject(i);
                String ip = o.optString("ip", "");
                if (!WizProtocol.isLanIp(ip)) {
                    continue;
                }
                devices.add(new WizProtocol.Device(
                        o.optString("name", ""), ip, o.optString("mac", ""),
                        o.optString("module", ""), o.optString("type", "light")));
            }
        } catch (Exception ignored) {
        }
        Set<String> saved = prefs.getStringSet("selected", null);
        if (saved != null) {
            selected.addAll(saved);
        }
        lightEffects.clear();
        try {
            JSONObject savedFx = new JSONObject(prefs.getString("lightEffects", "{}"));
            Iterator<String> keys = savedFx.keys();
            while (keys.hasNext()) {
                String ip = keys.next();
                String fx = savedFx.optString(ip, "");
                if (WizProtocol.isLanIp(ip) && knownEffect(fx)) {
                    lightEffects.put(ip, fx);
                }
            }
        } catch (Exception ignored) {
        }
        sortDevices();
    }

    private static boolean knownEffect(String fx) {
        for (String name : WizClient.EFFECT_NAMES) {
            if (name.equals(fx)) {
                return true;
            }
        }
        return false;
    }

    private String lightEffectsJson() {
        JSONObject out = new JSONObject();
        for (Map.Entry<String, String> entry : lightEffects.entrySet()) {
            try {
                out.put(entry.getKey(), entry.getValue());
            } catch (Exception ignored) {
            }
        }
        return out.toString();
    }

    private void saveLightEffects() {
        prefs.edit().putString("lightEffects", lightEffectsJson()).apply();
    }

    private void sortDevices() {
        Collections.sort(devices, new Comparator<WizProtocol.Device>() {
            @Override
            public int compare(WizProtocol.Device a, WizProtocol.Device b) {
                return a.name.toLowerCase(Locale.US)
                        .compareTo(b.name.toLowerCase(Locale.US));
            }
        });
    }

    private void saveDevices() {
        prefs.edit().putString("devices", devicesJson(devices)).apply();
    }

    private void saveSelection() {
        prefs.edit().putStringSet("selected", new HashSet<>(selected)).apply();
    }

    private void savePrefs() {
        prefs.edit()
                .putInt("brightness", brightnessPct())
                .putInt("intervalMs", (int) intervalMs())
                .putString("mode", mode())
                .apply();
    }

    private String devicesJson(List<WizProtocol.Device> list) {
        JSONArray arr = new JSONArray();
        for (WizProtocol.Device d : list) {
            JSONObject o = new JSONObject();
            try {
                o.put("name", d.name);
                o.put("ip", d.ip);
                o.put("mac", d.mac);
                o.put("module", d.module);
                o.put("type", d.type);
            } catch (Exception ignored) {
            }
            arr.put(o);
        }
        return arr.toString();
    }

    private int brightnessPct() {
        return brightnessBar == null ? prefs.getInt("brightness", 100)
                : brightnessBar.getProgress() + WizClient.MIN_DIMMING;
    }

    private long intervalMs() {
        return MIN_INTERVAL_MS + (long) intervalBar.getProgress() * INTERVAL_STEP_MS;
    }

    private String mode() {
        return rbAll != null && rbAll.isChecked() ? "all" : "chase";
    }

    private List<WizProtocol.Device> selectedDevices() {
        List<WizProtocol.Device> out = new ArrayList<>();
        for (WizProtocol.Device d : devices) {
            if (selected.contains(d.ip)) {
                out.add(d);
            }
        }
        return out;
    }

    private void resetLocalStep() {
        localCursor = 0;
        localIndices.clear();
    }

    private WizProtocol.Device mergeDevice(WizProtocol.Device fresh) {
        for (WizProtocol.Device d : devices) {
            boolean sameIp = d.ip.equals(fresh.ip);
            boolean sameMac = !d.mac.isEmpty() && d.mac.equals(fresh.mac);
            if (!sameIp && !sameMac) {
                continue;
            }
            String oldIp = d.ip;
            d.ip = fresh.ip;
            if (!fresh.mac.isEmpty()) {
                d.mac = fresh.mac;
            }
            if (!fresh.module.isEmpty()) {
                d.module = fresh.module;
                d.type = fresh.type;
            }
            if (d.name.isEmpty()
                    || (d.name.startsWith("WiZ light ") && !fresh.name.isEmpty())) {
                d.name = fresh.name;
            }
            if (!oldIp.equals(d.ip)) {
                if (selected.remove(oldIp)) {
                    selected.add(d.ip);
                    saveSelection();
                }
                String fx = lightEffects.remove(oldIp);
                if (fx != null) {
                    lightEffects.put(d.ip, fx);
                    saveLightEffects();
                }
                localIndices.clear();
            }
            sortDevices();
            return d;
        }
        devices.add(fresh);
        sortDevices();
        return fresh;
    }

    // ---- UI --------------------------------------------------------------

    private int dp(int value) {
        return Math.round(TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_DIP,
                value, getResources().getDisplayMetrics()));
    }

    private TextView label(String text, float sp, int color, boolean bold) {
        TextView view = new TextView(this);
        view.setText(text);
        view.setTextSize(TypedValue.COMPLEX_UNIT_SP, sp);
        view.setTextColor(color);
        if (bold) {
            view.setTypeface(Typeface.DEFAULT_BOLD);
        }
        return view;
    }

    private TextView heading(String text) {
        return label(text, 18, TEXT, true);
    }

    private LinearLayout card() {
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        GradientDrawable bg = new GradientDrawable();
        bg.setColor(CARD);
        bg.setCornerRadius(dp(16));
        box.setBackground(bg);
        int p = dp(16);
        box.setPadding(p, p, p, p);
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        params.topMargin = dp(14);
        box.setLayoutParams(params);
        return box;
    }

    private LinearLayout row() {
        LinearLayout line = new LinearLayout(this);
        line.setOrientation(LinearLayout.HORIZONTAL);
        return line;
    }

    private Button button(String text) {
        Button b = new Button(this);
        b.setText(text);
        b.setAllCaps(false);
        b.setTextColor(TEXT);
        b.setTextSize(TypedValue.COMPLEX_UNIT_SP, 15);
        return b;
    }

    private LinearLayout.LayoutParams weightParams(float weight) {
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(
                0, ViewGroup.LayoutParams.WRAP_CONTENT, weight);
        params.rightMargin = dp(6);
        return params;
    }

    private View buildUi() {
        ScrollView scroll = new ScrollView(this);
        scroll.setBackgroundColor(BG);
        scroll.setFillViewport(true);
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        int pad = dp(20);
        root.setPadding(pad, pad, pad, dp(32));
        scroll.addView(root, new ScrollView.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        TextView title = label("HoMo Rainbow", 30, TEXT, true);
        root.addView(title);
        TextView subtitle = label(
                "Control the WiZ lights on this Wi-Fi and run the rainbow effect.",
                14, MUTED, false);
        LinearLayout.LayoutParams subParams = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        subParams.topMargin = dp(4);
        root.addView(subtitle, subParams);

        // ---- Bulb setup card ----
        LinearLayout setupCard = card();
        setupCard.addView(heading("Set up a bulb"));
        TextView setupHint = label(
                "Use this for a new bulb or a reset bulb.\n"
                        + "1. Turn the bulb off and on 3 times, 1 to 2 seconds apart, "
                        + "until it pulses blue.\n"
                        + "2. Keep the phone on your 2.4 GHz home Wi-Fi.\n"
                        + "3. Tap Scan for lights. Tap the Bluetooth light under "
                        + "Nearby on Bluetooth to select it.\n"
                        + "4. Type the Wi-Fi name and password.\n"
                        + "5. Tap Set up bulb. The app sends the details over Wi-Fi; "
                        + "the bulb joins the network in 10 to 60 seconds.",
                13, MUTED, false);
        LinearLayout.LayoutParams setupHintParams = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        setupHintParams.topMargin = dp(4);
        setupCard.addView(setupHint, setupHintParams);

        setupSsidInput = new EditText(this);
        setupSsidInput.setHint("Wi-Fi name (2.4 GHz)");
        setupSsidInput.setHintTextColor(MUTED);
        setupSsidInput.setTextColor(TEXT);
        setupSsidInput.setTextSize(TypedValue.COMPLEX_UNIT_SP, 15);
        setupSsidInput.setSingleLine(true);
        setupSsidInput.setInputType(InputType.TYPE_CLASS_TEXT);
        setupSsidInput.setText(prefs.getString("setupSsid", ""));
        LinearLayout.LayoutParams ssidParams = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        ssidParams.topMargin = dp(8);
        setupCard.addView(setupSsidInput, ssidParams);

        setupPwdInput = new EditText(this);
        setupPwdInput.setHint("Wi-Fi password");
        setupPwdInput.setHintTextColor(MUTED);
        setupPwdInput.setTextColor(TEXT);
        setupPwdInput.setTextSize(TypedValue.COMPLEX_UNIT_SP, 15);
        setupPwdInput.setSingleLine(true);
        setupPwdInput.setInputType(InputType.TYPE_CLASS_TEXT
                | InputType.TYPE_TEXT_VARIATION_PASSWORD);
        setupCard.addView(setupPwdInput, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        setupBtn = button("Set up bulb");
        setupBtn.setTextColor(BG);
        setupBtn.setTypeface(Typeface.DEFAULT_BOLD);
        setupBtn.setTextSize(TypedValue.COMPLEX_UNIT_SP, 16);
        GradientDrawable setupBg = new GradientDrawable();
        setupBg.setColor(ACCENT);
        setupBg.setCornerRadius(dp(24));
        setupBtn.setBackground(setupBg);
        setupBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                if (settingUp) {
                    stopSetup();
                } else {
                    setupBulb();
                }
            }
        });
        LinearLayout.LayoutParams setupBtnParams = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, dp(48));
        setupBtnParams.topMargin = dp(10);
        setupCard.addView(setupBtn, setupBtnParams);

        setupStatus = label("Not set up yet.", 13, MUTED, false);
        LinearLayout.LayoutParams setupStatusParams = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        setupStatusParams.topMargin = dp(8);
        setupCard.addView(setupStatus, setupStatusParams);
        root.addView(setupCard);

        // ---- Lights card ----
        LinearLayout lightsCard = card();
        lightsCard.addView(heading("Lights"));
        lightsHint = label("No lights yet. Tap Scan for lights.", 13, MUTED, false);
        LinearLayout.LayoutParams hintParams = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        hintParams.topMargin = dp(4);
        lightsCard.addView(lightsHint, hintParams);

        lightsBox = new LinearLayout(this);
        lightsBox.setOrientation(LinearLayout.VERTICAL);
        LinearLayout.LayoutParams boxParams = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        boxParams.topMargin = dp(4);
        lightsCard.addView(lightsBox, boxParams);

        bleHeading = label("Nearby on Bluetooth", 15, TEXT, true);
        bleHeading.setVisibility(View.GONE);
        LinearLayout.LayoutParams bleHeadingParams = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        bleHeadingParams.topMargin = dp(10);
        lightsCard.addView(bleHeading, bleHeadingParams);

        bleBox = new LinearLayout(this);
        bleBox.setOrientation(LinearLayout.VERTICAL);
        bleBox.setVisibility(View.GONE);
        LinearLayout.LayoutParams bleBoxParams = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        bleBoxParams.topMargin = dp(2);
        lightsCard.addView(bleBox, bleBoxParams);

        LinearLayout scanRow = row();
        scanRow.setGravity(android.view.Gravity.CENTER_VERTICAL);
        scanBtn = button("Scan for lights");
        scanBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                scan();
            }
        });
        scanRow.addView(scanBtn, weightParams(1f));
        scanStatus = label("Not scanned yet.", 12, MUTED, false);
        scanRow.addView(scanStatus, new LinearLayout.LayoutParams(
                0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        LinearLayout.LayoutParams scanParams = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        scanParams.topMargin = dp(10);
        lightsCard.addView(scanRow, scanParams);

        LinearLayout ipRow = row();
        ipRow.setGravity(android.view.Gravity.CENTER_VERTICAL);
        ipInput = new EditText(this);
        ipInput.setHint("Add light by IP");
        ipInput.setHintTextColor(MUTED);
        ipInput.setTextColor(TEXT);
        ipInput.setTextSize(TypedValue.COMPLEX_UNIT_SP, 15);
        ipInput.setSingleLine(true);
        ipInput.setInputType(InputType.TYPE_CLASS_TEXT
                | InputType.TYPE_TEXT_VARIATION_URI);
        ipRow.addView(ipInput, new LinearLayout.LayoutParams(
                0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        Button addBtn = button("Add");
        addBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                addManual();
            }
        });
        ipRow.addView(addBtn, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        LinearLayout.LayoutParams ipParams = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        ipParams.topMargin = dp(4);
        lightsCard.addView(ipRow, ipParams);

        tipsView = label(DEFAULT_TIPS, 12, MUTED, false);
        LinearLayout.LayoutParams tipParams = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        tipParams.topMargin = dp(6);
        lightsCard.addView(tipsView, tipParams);
        root.addView(lightsCard);

        // ---- Power and brightness card ----
        LinearLayout controlCard = card();
        controlCard.addView(heading("Selected lights"));
        LinearLayout powerRow = row();
        Button onBtn = button("All on");
        onBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                power(true);
            }
        });
        Button offBtn = button("All off");
        offBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                power(false);
            }
        });
        powerRow.addView(onBtn, weightParams(1f));
        powerRow.addView(offBtn, weightParams(1f));
        LinearLayout.LayoutParams powerParams = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        powerParams.topMargin = dp(8);
        controlCard.addView(powerRow, powerParams);

        int savedBrightness = Math.max(10, Math.min(100, prefs.getInt("brightness", 100)));
        brightnessLabel = label("Brightness: " + savedBrightness + "%", 14, TEXT, false);
        LinearLayout.LayoutParams brightLabelParams = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        brightLabelParams.topMargin = dp(10);
        controlCard.addView(brightnessLabel, brightLabelParams);
        brightnessBar = new SeekBar(this);
        brightnessBar.setMax(100 - WizClient.MIN_DIMMING);
        brightnessBar.setProgress(savedBrightness - WizClient.MIN_DIMMING);
        brightnessBar.setOnSeekBarChangeListener(new SeekBar.OnSeekBarChangeListener() {
            @Override
            public void onProgressChanged(SeekBar seekBar, int progress, boolean fromUser) {
                int pct = progress + WizClient.MIN_DIMMING;
                brightnessLabel.setText("Brightness: " + pct + "%");
                if (fromUser) {
                    prefs.edit().putInt("brightness", pct).apply();
                    if (bound && service != null && service.isRunning()) {
                        service.setBrightness(pct);
                    }
                }
            }

            @Override
            public void onStartTrackingTouch(SeekBar seekBar) {
            }

            @Override
            public void onStopTrackingTouch(SeekBar seekBar) {
                applyBrightness(brightnessPct());
            }
        });
        controlCard.addView(brightnessBar);
        root.addView(controlCard);

        // ---- Colour card ----
        LinearLayout colourCard = card();
        colourCard.addView(heading("Colour"));
        TextView colourHint = label(
                "Tap a colour to set every selected light to it. The Fade and "
                        + "Breathe effects use the colour you pick here.",
                13, MUTED, false);
        LinearLayout.LayoutParams colourHintParams = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        colourHintParams.topMargin = dp(4);
        colourCard.addView(colourHint, colourHintParams);

        colourIndex = Math.max(0, Math.min(WizClient.PALETTE_RGB.length - 1,
                prefs.getInt("colourIndex", 6)));
        paletteButtons.clear();
        GridLayout colourGrid = new GridLayout(this);
        colourGrid.setColumnCount(4);
        for (int i = 0; i < WizClient.PALETTE_NAMES.length; i++) {
            final int index = i;
            Button swatch = new Button(this);
            swatch.setText(WizClient.PALETTE_NAMES[i]);
            swatch.setAllCaps(false);
            swatch.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
            swatch.setPadding(0, 0, 0, 0);
            swatch.setMinHeight(0);
            swatch.setMinimumHeight(0);
            swatch.setMinWidth(0);
            swatch.setMinimumWidth(0);
            swatch.setOnClickListener(new View.OnClickListener() {
                @Override
                public void onClick(View v) {
                    chooseColour(index);
                }
            });
            GridLayout.LayoutParams cell = new GridLayout.LayoutParams();
            cell.width = 0;
            cell.height = dp(46);
            cell.columnSpec = GridLayout.spec(GridLayout.UNDEFINED, 1f);
            cell.setMargins(dp(3), dp(3), dp(3), dp(3));
            colourGrid.addView(swatch, cell);
            paletteButtons.add(swatch);
        }
        LinearLayout.LayoutParams colourGridParams = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        colourGridParams.topMargin = dp(6);
        colourCard.addView(colourGrid, colourGridParams);
        refreshColourButtons();
        root.addView(colourCard);

        // ---- Effects card ----
        LinearLayout rainbowCard = card();
        rainbowCard.addView(heading("Effects"));
        TextView rainbowHint = label(
                "Pick an effect, then tap Start. Rainbow sets every selected "
                        + "light to red, then moves to the next colour (red, "
                        + "orange, yellow, green, blue, indigo, violet) on "
                        + "every step. Stop leaves each light on the colour it "
                        + "reached.",
                13, MUTED, false);
        LinearLayout.LayoutParams rainbowHintParams = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        rainbowHintParams.topMargin = dp(4);
        rainbowCard.addView(rainbowHint, rainbowHintParams);

        effectGroup = new RadioGroup(this);
        effectGroup.setOrientation(RadioGroup.VERTICAL);
        String savedEffect = prefs.getString("effect", "rainbow");
        int savedEffectIndex = 0;
        for (int i = 0; i < WizClient.EFFECT_NAMES.length; i++) {
            RadioButton rb = new RadioButton(this);
            rb.setId(EFFECT_ID_BASE + i);
            rb.setText(WizClient.EFFECT_LABELS[i]);
            rb.setTextColor(TEXT);
            rb.setTextSize(TypedValue.COMPLEX_UNIT_SP, 15);
            effectGroup.addView(rb);
            if (WizClient.EFFECT_NAMES[i].equals(savedEffect)) {
                savedEffectIndex = i;
            }
        }
        ((RadioButton) effectGroup.getChildAt(savedEffectIndex)).setChecked(true);
        effectGroup.setOnCheckedChangeListener(new RadioGroup.OnCheckedChangeListener() {
            @Override
            public void onCheckedChanged(RadioGroup group, int checkedId) {
                prefs.edit().putString("effect", effect()).apply();
                if (bound && service != null && service.isRunning()) {
                    service.setEffect(effect());
                }
                applyEffectUi();
            }
        });
        LinearLayout.LayoutParams effectParams = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        effectParams.topMargin = dp(6);
        rainbowCard.addView(effectGroup, effectParams);

        lightEffectBox = new LinearLayout(this);
        lightEffectBox.setOrientation(LinearLayout.VERTICAL);
        LinearLayout.LayoutParams lightEffectParams = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        lightEffectParams.topMargin = dp(10);
        rainbowCard.addView(lightEffectBox, lightEffectParams);

        modeGroup = new RadioGroup(this);
        modeGroup.setOrientation(RadioGroup.VERTICAL);
        rbChase = new RadioButton(this);
        rbChase.setText("Chase: one light at a time");
        rbChase.setTextColor(TEXT);
        rbChase.setTextSize(TypedValue.COMPLEX_UNIT_SP, 15);
        rbAll = new RadioButton(this);
        rbAll.setText("All together: every light the same colour");
        rbAll.setTextColor(TEXT);
        rbAll.setTextSize(TypedValue.COMPLEX_UNIT_SP, 15);
        modeGroup.addView(rbChase);
        modeGroup.addView(rbAll);
        String savedMode = prefs.getString("mode", "chase");
        if ("all".equals(savedMode)) {
            rbAll.setChecked(true);
        } else {
            rbChase.setChecked(true);
        }
        modeGroup.setOnCheckedChangeListener(new RadioGroup.OnCheckedChangeListener() {
            @Override
            public void onCheckedChanged(RadioGroup group, int checkedId) {
                prefs.edit().putString("mode", mode()).apply();
                if (bound && service != null && service.isRunning()) {
                    service.setMode(mode());
                }
            }
        });
        LinearLayout.LayoutParams modeParams = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        modeParams.topMargin = dp(6);
        rainbowCard.addView(modeGroup, modeParams);

        int savedInterval = prefs.getInt("intervalMs", 3000);
        int intervalProgress = (int) Math.round(
                (savedInterval - MIN_INTERVAL_MS) / (double) INTERVAL_STEP_MS);
        intervalProgress = Math.max(0, Math.min(INTERVAL_MAX_PROGRESS, intervalProgress));
        intervalLabel = label(intervalText(savedInterval), 14, TEXT, false);
        LinearLayout.LayoutParams intervalLabelParams = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        intervalLabelParams.topMargin = dp(8);
        rainbowCard.addView(intervalLabel, intervalLabelParams);
        intervalBar = new SeekBar(this);
        intervalBar.setMax(INTERVAL_MAX_PROGRESS);
        intervalBar.setProgress(intervalProgress);
        intervalLabel.setText(intervalText(intervalMs()));
        intervalBar.setOnSeekBarChangeListener(new SeekBar.OnSeekBarChangeListener() {
            @Override
            public void onProgressChanged(SeekBar seekBar, int progress, boolean fromUser) {
                long ms = intervalMs();
                intervalLabel.setText(intervalText(ms));
                if (fromUser) {
                    prefs.edit().putInt("intervalMs", (int) ms).apply();
                    if (bound && service != null) {
                        service.setInterval(ms);
                    }
                }
            }

            @Override
            public void onStartTrackingTouch(SeekBar seekBar) {
            }

            @Override
            public void onStopTrackingTouch(SeekBar seekBar) {
            }
        });
        rainbowCard.addView(intervalBar);

        LinearLayout rainbowRow = row();
        rainbowBtn = new Button(this);
        rainbowBtn.setText("Start rainbow");
        rainbowBtn.setAllCaps(false);
        rainbowBtn.setTextColor(BG);
        rainbowBtn.setTextSize(TypedValue.COMPLEX_UNIT_SP, 16);
        rainbowBtn.setTypeface(Typeface.DEFAULT_BOLD);
        GradientDrawable primaryBg = new GradientDrawable();
        primaryBg.setColor(ACCENT);
        primaryBg.setCornerRadius(dp(24));
        rainbowBtn.setBackground(primaryBg);
        rainbowBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                toggleRainbow();
            }
        });
        rainbowRow.addView(rainbowBtn, new LinearLayout.LayoutParams(
                0, dp(48), 1f));
        Button nextBtn = button("Next colour");
        nextBtn.setMinHeight(dp(48));
        nextBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                nextColour();
            }
        });
        LinearLayout.LayoutParams nextParams = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, dp(48));
        nextParams.leftMargin = dp(8);
        rainbowRow.addView(nextBtn, nextParams);
        LinearLayout.LayoutParams rainbowRowParams = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        rainbowRowParams.topMargin = dp(10);
        rainbowCard.addView(rainbowRow, rainbowRowParams);

        rainbowStatus = label("Not running.", 13, MUTED, false);
        LinearLayout.LayoutParams statusParams = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        statusParams.topMargin = dp(10);
        rainbowCard.addView(rainbowStatus, statusParams);
        root.addView(rainbowCard);
        applyEffectUi();

        return scroll;
    }

    private String intervalText(long ms) {
        return String.format(Locale.US, "Speed: %.2f s between colour changes", ms / 1000.0);
    }

    private String effect() {
        if (effectGroup == null) {
            return "rainbow";
        }
        int index = effectGroup.getCheckedRadioButtonId() - EFFECT_ID_BASE;
        if (index < 0 || index >= WizClient.EFFECT_NAMES.length) {
            return "rainbow";
        }
        return WizClient.EFFECT_NAMES[index];
    }

    private String startLabel(String name) {
        if ("rainbow".equals(name)) {
            return "Start rainbow";
        }
        return "Start " + name;
    }

    private String stopLabel(String name) {
        if ("rainbow".equals(name)) {
            return "Stop rainbow";
        }
        return "Stop " + name;
    }

    private void applyEffectUi() {
        String selected = effect();
        boolean rainbow = "rainbow".equals(selected);
        if (modeGroup != null) {
            modeGroup.setVisibility(rainbow ? View.VISIBLE : View.GONE);
        }
        if (intervalBar != null) {
            intervalBar.setEnabled(rainbow);
        }
        if (intervalLabel != null) {
            intervalLabel.setAlpha(rainbow ? 1f : 0.45f);
        }
        if (rainbowBtn != null) {
            rainbowBtn.setText(rainbowRunning ? stopLabel(selected)
                    : startLabel(selected));
        }
        renderLightEffects();
    }

    private static String effectTitle(String name) {
        if (name == null || name.isEmpty()) {
            return "";
        }
        return Character.toUpperCase(name.charAt(0)) + name.substring(1);
    }

    private String lightEffectLabel(String ip) {
        String own = lightEffects.get(ip);
        if (own == null || own.isEmpty()) {
            return "Main effect (" + effectTitle(effect()) + ")";
        }
        return effectTitle(own);
    }

    private String[] effectChoiceLabels() {
        String[] items = new String[WizClient.EFFECT_NAMES.length + 1];
        items[0] = "Main effect (" + effectTitle(effect()) + ")";
        for (int i = 0; i < WizClient.EFFECT_NAMES.length; i++) {
            items[i + 1] = effectTitle(WizClient.EFFECT_NAMES[i]);
        }
        return items;
    }

    private String effectSummary() {
        Map<String, List<String>> byEffect = new LinkedHashMap<>();
        for (WizProtocol.Device d : selectedDevices()) {
            String fx = lightEffects.containsKey(d.ip) ? lightEffects.get(d.ip) : effect();
            List<String> names = byEffect.get(fx);
            if (names == null) {
                names = new ArrayList<>();
                byEffect.put(fx, names);
            }
            names.add(d.name.isEmpty() ? d.ip : d.name);
        }
        StringBuilder out = new StringBuilder();
        for (Map.Entry<String, List<String>> entry : byEffect.entrySet()) {
            if (out.length() > 0) {
                out.append("  |  ");
            }
            out.append(effectTitle(entry.getKey())).append(": ");
            for (int i = 0; i < entry.getValue().size(); i++) {
                if (i > 0) {
                    out.append(", ");
                }
                out.append(entry.getValue().get(i));
            }
        }
        return out.length() == 0 ? "No lights selected." : out.toString();
    }

    /** One row per selected light: the light's name and its effect button. */
    private void renderLightEffects() {
        if (lightEffectBox == null) {
            return;
        }
        lightEffectBox.removeAllViews();
        lightEffectBox.addView(label("Effect for each light", 15, TEXT, true));
        TextView hint = label(
                "Leave a light on Main effect to follow the effect above. Pick "
                        + "another effect to run a different effect on that light "
                        + "at the same time.",
                13, MUTED, false);
        LinearLayout.LayoutParams hintParams = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        hintParams.topMargin = dp(2);
        lightEffectBox.addView(hint, hintParams);
        List<WizProtocol.Device> targets = selectedDevices();
        if (targets.isEmpty()) {
            lightEffectBox.addView(label(
                    "Select lights above to set an effect for each one.",
                    13, MUTED, false));
            return;
        }
        for (final WizProtocol.Device d : targets) {
            LinearLayout line = row();
            line.setGravity(android.view.Gravity.CENTER_VERTICAL);
            LinearLayout.LayoutParams lineParams = new LinearLayout.LayoutParams(
                    ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
            lineParams.topMargin = dp(4);
            TextView name = label(d.name.isEmpty() ? d.ip : d.name, 14, TEXT, false);
            line.addView(name, new LinearLayout.LayoutParams(
                    0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
            Button pick = button(lightEffectLabel(d.ip));
            pick.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13);
            pick.setOnClickListener(new View.OnClickListener() {
                @Override
                public void onClick(View v) {
                    chooseLightEffect(d);
                }
            });
            line.addView(pick, new LinearLayout.LayoutParams(
                    ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT));
            lightEffectBox.addView(line, lineParams);
        }
    }

    private void chooseLightEffect(final WizProtocol.Device d) {
        final String[] items = effectChoiceLabels();
        String assigned = lightEffects.get(d.ip);
        int checked = 0;
        for (int i = 0; i < WizClient.EFFECT_NAMES.length; i++) {
            if (WizClient.EFFECT_NAMES[i].equals(assigned)) {
                checked = i + 1;
            }
        }
        new AlertDialog.Builder(this)
                .setTitle("Effect for " + (d.name.isEmpty() ? d.ip : d.name))
                .setSingleChoiceItems(items, checked, new DialogInterface.OnClickListener() {
                    @Override
                    public void onClick(DialogInterface dialog, int which) {
                        if (which == 0) {
                            lightEffects.remove(d.ip);
                        } else {
                            lightEffects.put(d.ip, WizClient.EFFECT_NAMES[which - 1]);
                        }
                        saveLightEffects();
                        renderLightEffects();
                        pushLightEffects();
                        rainbowStatus.setText("Each light: " + effectSummary());
                        dialog.dismiss();
                    }
                })
                .setNegativeButton("Cancel", null)
                .show();
    }

    private void pushLightEffects() {
        if (bound && service != null && service.isRunning()) {
            service.setLightEffects(lightEffectsJson());
        }
    }

    private int[] selectedColourRgb() {
        int index = Math.max(0, Math.min(WizClient.PALETTE_RGB.length - 1, colourIndex));
        return WizClient.PALETTE_RGB[index];
    }

    private String selectedColourName() {
        int index = Math.max(0, Math.min(WizClient.PALETTE_NAMES.length - 1, colourIndex));
        return WizClient.PALETTE_NAMES[index];
    }

    private void refreshColourButtons() {
        for (int i = 0; i < paletteButtons.size(); i++) {
            Button swatch = paletteButtons.get(i);
            int[] rgb = WizClient.PALETTE_RGB[i];
            GradientDrawable bg = new GradientDrawable();
            bg.setColor(Color.rgb(rgb[0], rgb[1], rgb[2]));
            bg.setCornerRadius(dp(10));
            if (i == colourIndex) {
                bg.setStroke(dp(3), ACCENT);
            }
            swatch.setBackground(bg);
            double lum = 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2];
            swatch.setTextColor(lum > 150 ? BG : TEXT);
        }
    }

    private void chooseColour(final int index) {
        colourIndex = Math.max(0, Math.min(WizClient.PALETTE_RGB.length - 1, index));
        prefs.edit().putInt("colourIndex", colourIndex).apply();
        refreshColourButtons();
        if (rainbowRunning && bound && service != null) {
            service.stopRainbow();
        }
        final List<WizProtocol.Device> targets = selectedDevices();
        if (targets.isEmpty()) {
            rainbowStatus.setText("Select at least one light first.");
            return;
        }
        final int[] rgb = WizClient.PALETTE_RGB[colourIndex];
        final int pct = brightnessPct();
        io.execute(new Runnable() {
            @Override
            public void run() {
                for (WizProtocol.Device d : targets) {
                    try {
                        WizClient.setColour(d.ip, rgb, pct);
                    } catch (Exception ignored) {
                    }
                }
            }
        });
        rainbowStatus.setText("Colour: " + WizClient.PALETTE_NAMES[colourIndex]
                + " on " + targets.size() + " light(s).");
    }

    private void renderLights() {
        lightsBox.removeAllViews();
        if (devices.isEmpty()) {
            lightsHint.setVisibility(View.VISIBLE);
            lightsHint.setText("No lights yet. Tap Scan for lights.");
        } else {
            lightsHint.setVisibility(View.VISIBLE);
            lightsHint.setText("Tap a light to include or exclude it.");
            for (final WizProtocol.Device d : devices) {
                CheckBox box = new CheckBox(this);
                box.setText(d.name + "  (" + d.ip + ")");
                box.setTextColor(TEXT);
                box.setTextSize(TypedValue.COMPLEX_UNIT_SP, 15);
                box.setChecked(selected.contains(d.ip));
                box.setPadding(0, dp(6), 0, dp(6));
                box.setOnCheckedChangeListener(new android.widget.CompoundButton.OnCheckedChangeListener() {
                    @Override
                    public void onCheckedChanged(android.widget.CompoundButton buttonView,
                                                 boolean isChecked) {
                        if (isChecked) {
                            selected.add(d.ip);
                        } else {
                            selected.remove(d.ip);
                        }
                        saveSelection();
                        resetLocalStep();
                        renderLightEffects();
                    }
                });
                lightsBox.addView(box);
            }
        }
        renderBluetooth();
        renderLightEffects();
    }

    private void renderBluetooth() {
        if (bleBox == null || bleHeading == null) {
            return;
        }
        bleBox.removeAllViews();
        List<WizProtocol.BleDevice> extra = new ArrayList<>();
        for (WizProtocol.BleDevice ble : bleDevices) {
            boolean known = false;
            for (WizProtocol.Device d : devices) {
                if (WizProtocol.bleMatchesMac(ble.address, ble.name, d.mac)) {
                    known = true;
                    break;
                }
            }
            if (!known) {
                extra.add(ble);
            }
        }
        if (extra.isEmpty()) {
            bleHeading.setVisibility(View.GONE);
            bleBox.setVisibility(View.GONE);
            return;
        }
        bleHeading.setVisibility(View.VISIBLE);
        int picked = 0;
        for (WizProtocol.BleDevice ble : extra) {
            if (bleSelected.contains(ble.address)) {
                picked++;
            }
        }
        bleHeading.setText("Nearby on Bluetooth (" + extra.size()
                + (picked > 0 ? ", " + picked + " selected" : "") + ")");
        bleBox.setVisibility(View.VISIBLE);
        for (final WizProtocol.BleDevice ble : extra) {
            CheckBox box = new CheckBox(this);
            box.setText(WizProtocol.bleDisplayName(ble) + "  (" + ble.address
                    + ", " + ble.rssi + " dBm)");
            box.setTextColor(TEXT);
            box.setTextSize(TypedValue.COMPLEX_UNIT_SP, 14);
            box.setChecked(bleSelected.contains(ble.address));
            box.setPadding(0, dp(4), 0, dp(4));
            box.setOnCheckedChangeListener(new android.widget.CompoundButton.OnCheckedChangeListener() {
                @Override
                public void onCheckedChanged(android.widget.CompoundButton buttonView,
                                             boolean isChecked) {
                    if (isChecked) {
                        bleSelected.add(ble.address);
                    } else {
                        bleSelected.remove(ble.address);
                    }
                    bleSelectionChanged();
                }
            });
            bleBox.addView(box);
        }
        TextView note = label("Tap a Bluetooth light to select it for setup, then tap "
                + "Set up bulb above. The app sends your Wi-Fi name and password, "
                + "and the light joins the Wi-Fi and appears in Lights.", 12, MUTED, false);
        LinearLayout.LayoutParams noteParams = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        noteParams.topMargin = dp(4);
        bleBox.addView(note, noteParams);
    }

    private void pruneBleSelection() {
        Set<String> present = new HashSet<>();
        for (WizProtocol.BleDevice ble : bleDevices) {
            present.add(ble.address);
        }
        bleSelected.retainAll(present);
    }

    private String targetNames(List<WizProtocol.BleDevice> targets) {
        StringBuilder text = new StringBuilder();
        for (WizProtocol.BleDevice ble : targets) {
            if (text.length() > 0) {
                text.append(", ");
            }
            text.append(WizProtocol.bleDisplayName(ble));
        }
        return text.toString();
    }

    private void bleSelectionChanged() {
        List<WizProtocol.BleDevice> picked = new ArrayList<>();
        for (WizProtocol.BleDevice ble : bleDevices) {
            if (bleSelected.contains(ble.address)) {
                picked.add(ble);
            }
        }
        renderBluetooth();
        if (!settingUp) {
            if (picked.isEmpty()) {
                setupStatus.setText("No Bluetooth light selected. Tap a Bluetooth "
                        + "light in the list below to select it.");
            } else {
                setupStatus.setText("Selected for setup: " + targetNames(picked)
                        + ". Enter the Wi-Fi details above, then tap Set up bulb.");
            }
        }
    }

    // ---- actions ---------------------------------------------------------

    private List<String> savedIps() {
        List<String> out = new ArrayList<>();
        for (WizProtocol.Device d : devices) {
            out.add(d.ip);
        }
        return out;
    }

    private void scan() {
        List<String> needed = new ArrayList<>();
        if (Build.VERSION.SDK_INT >= 33
                && checkSelfPermission(Manifest.permission.NEARBY_WIFI_DEVICES)
                != PackageManager.PERMISSION_GRANTED) {
            needed.add(Manifest.permission.NEARBY_WIFI_DEVICES);
        }
        if (Build.VERSION.SDK_INT >= 31) {
            if (checkSelfPermission(Manifest.permission.BLUETOOTH_SCAN)
                    != PackageManager.PERMISSION_GRANTED) {
                needed.add(Manifest.permission.BLUETOOTH_SCAN);
            }
            if (checkSelfPermission(Manifest.permission.BLUETOOTH_CONNECT)
                    != PackageManager.PERMISSION_GRANTED) {
                needed.add(Manifest.permission.BLUETOOTH_CONNECT);
            }
        } else if (checkSelfPermission(Manifest.permission.ACCESS_FINE_LOCATION)
                != PackageManager.PERMISSION_GRANTED) {
            needed.add(Manifest.permission.ACCESS_FINE_LOCATION);
        }
        if (!needed.isEmpty()) {
            requestPermissions(needed.toArray(new String[0]), PERMISSION_NEARBY);
            return;
        }
        startScan();
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions,
                                           int[] grantResults) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
        if (requestCode == PERMISSION_NEARBY) {
            startScan();
        } else if (requestCode == PERMISSION_LOCATION) {
            setupBulb();
        }
    }

    private String bluetoothNote(String btError) {
        StringBuilder note = new StringBuilder();
        if (!bleDevices.isEmpty()) {
            note.append(" Found ").append(bleDevices.size())
                    .append(" WiZ device(s) on Bluetooth. Bluetooth shows WiZ ")
                    .append("devices in pairing mode or just powered on. Wait for ")
                    .append("the light to join Wi-Fi, or add it by IP, to control it.");
        }
        if (btError != null && !btError.isEmpty()) {
            note.append(" Bluetooth: ").append(btError);
        }
        return note.toString();
    }

    private void startScan() {
        scanBtn.setEnabled(false);
        scanStatus.setText("Scanning Wi-Fi and Bluetooth...");
        tipsView.setText("Scanning Wi-Fi and Bluetooth for WiZ devices...");
        final android.content.Context appContext = getApplicationContext();
        final List<String> known = savedIps();
        io.execute(new Runnable() {
            @Override
            public void run() {
                final WizClient.ScanResult result =
                        WizClient.scan(appContext, 4000, known);
                ui.post(new Runnable() {
                    @Override
                    public void run() {
                        scanBtn.setEnabled(true);
                        WizProtocol.DiscoverResult wifi = result.wifi;
                        WizBluetooth.Result bt = result.bluetooth == null
                                ? new WizBluetooth.Result() : result.bluetooth;
                        bleDevices.clear();
                        bleDevices.addAll(bt.devices);
                        pruneBleSelection();
                        String btError = bt.error;
                        if (!wifi.error.isEmpty()) {
                            scanStatus.setText("Wi-Fi scan failed.");
                            tipsView.setText(wifi.error + bluetoothNote(btError));
                            renderBluetooth();
                            return;
                        }
                        int lights = 0;
                        for (WizProtocol.Device d : wifi.devices) {
                            if ("plug".equals(d.type) || "fan".equals(d.type)) {
                                continue;
                            }
                            mergeDevice(d);
                            lights++;
                        }
                        saveDevices();
                        renderLights();
                        if (lights == 0) {
                            if (bleDevices.isEmpty()) {
                                scanStatus.setText("No lights answered (" + wifi.localIp + ").");
                            } else {
                                scanStatus.setText("No lights on Wi-Fi (" + wifi.localIp
                                        + "). " + bleDevices.size() + " on Bluetooth.");
                            }
                            tipsView.setText("Phone Wi-Fi IP: " + wifi.localIp
                                    + ". Check that the phone and bulbs are on the same "
                                    + "Wi-Fi and that the bulbs have power. In the WiZ app, "
                                    + "turn on Settings > Security > Allow local. A router "
                                    + "that isolates Wi-Fi devices blocks discovery. You can "
                                    + "also add a light by IP above. For a new or reset "
                                    + "bulb, use Set up a bulb above."
                                    + bluetoothNote(btError));
                        } else {
                            scanStatus.setText("Found " + lights + " light(s).");
                            tipsView.setText(DEFAULT_TIPS + bluetoothNote(btError));
                        }
                    }
                });
            }
        });
    }

    private void addManual() {
        String ip = ipInput.getText().toString().trim();
        if (!WizProtocol.isLanIp(ip)) {
            Toast.makeText(this, "Enter a LAN IP like 192.168.1.50", Toast.LENGTH_SHORT).show();
            return;
        }
        WizProtocol.Device existing = null;
        for (WizProtocol.Device d : devices) {
            if (d.ip.equals(ip)) {
                existing = d;
                break;
            }
        }
        if (existing == null) {
            existing = new WizProtocol.Device(WizProtocol.defaultName(ip, ""), ip, "", "", "light");
            devices.add(existing);
            sortDevices();
        }
        selected.add(existing.ip);
        saveDevices();
        saveSelection();
        resetLocalStep();
        renderLights();
        ipInput.setText("");
    }

    private void power(final boolean on) {
        final List<WizProtocol.Device> targets = selectedDevices();
        if (targets.isEmpty()) {
            Toast.makeText(this, "Select a light first.", Toast.LENGTH_SHORT).show();
            return;
        }
        io.execute(new Runnable() {
            @Override
            public void run() {
                for (WizProtocol.Device d : targets) {
                    try {
                        WizClient.setPower(d.ip, on);
                    } catch (Exception ignored) {
                    }
                }
            }
        });
        Toast.makeText(this, on ? "Turned on." : "Turned off.", Toast.LENGTH_SHORT).show();
    }

    private void applyBrightness(final int pct) {
        final List<WizProtocol.Device> targets = selectedDevices();
        if (targets.isEmpty()) {
            return;
        }
        io.execute(new Runnable() {
            @Override
            public void run() {
                for (WizProtocol.Device d : targets) {
                    try {
                        WizClient.setBrightness(d.ip, pct);
                    } catch (Exception ignored) {
                    }
                }
            }
        });
    }

    private void toggleRainbow() {
        if (rainbowRunning) {
            if (bound && service != null) {
                service.stopRainbow();
            } else {
                Intent stop = new Intent(this, RainbowService.class);
                stop.setAction(RainbowService.ACTION_STOP);
                startService(stop);
                updateRainbowUi(false, "Rainbow stopped.");
            }
            return;
        }
        final List<WizProtocol.Device> targets = selectedDevices();
        if (targets.isEmpty()) {
            rainbowStatus.setText("Select at least one light first.");
            return;
        }
        if (Build.VERSION.SDK_INT >= 33
                && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS)
                != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS},
                    PERMISSION_NOTIFICATIONS);
        }
        savePrefs();
        resetLocalStep();
        rainbowStatus.setText("Starting...");
        rainbowBtn.setEnabled(false);
        Intent start = new Intent(this, RainbowService.class);
        start.setAction(RainbowService.ACTION_START);
        start.putExtra(RainbowService.EXTRA_DEVICES, devicesJson(targets));
        start.putExtra(RainbowService.EXTRA_MODE, mode());
        start.putExtra(RainbowService.EXTRA_EFFECT, effect());
        start.putExtra(RainbowService.EXTRA_LIGHT_EFFECTS, lightEffectsJson());
        start.putExtra(RainbowService.EXTRA_INTERVAL_MS, intervalMs());
        start.putExtra(RainbowService.EXTRA_BRIGHTNESS, brightnessPct());
        start.putExtra(RainbowService.EXTRA_COLOUR, selectedColourRgb());
        start.putExtra(RainbowService.EXTRA_COLOUR_NAME, selectedColourName());
        if (Build.VERSION.SDK_INT >= 26) {
            startForegroundService(start);
        } else {
            startService(start);
        }
    }

    private void nextColour() {
        if (bound && service != null && service.isRunning()) {
            service.stepNow();
            return;
        }
        if (!"rainbow".equals(effect())) {
            rainbowStatus.setText("Start the effect first, then tap Next colour.");
            return;
        }
        List<WizProtocol.Device> targets = selectedDevices();
        if (targets.isEmpty()) {
            rainbowStatus.setText("Select at least one light first.");
            return;
        }
        final WizProtocol.Device d = targets.get(localCursor % targets.size());
        Integer prev = localIndices.get(d.ip);
        final int pos = ((prev == null ? 0 : prev) + 1) % WizClient.RAINBOW_RGB.length;
        localIndices.put(d.ip, pos);
        localCursor = (localCursor + 1) % targets.size();
        final int pct = brightnessPct();
        io.execute(new Runnable() {
            @Override
            public void run() {
                try {
                    WizClient.setColour(d.ip, WizClient.RAINBOW_RGB[pos], pct);
                } catch (Exception ignored) {
                }
            }
        });
        String next = targets.get(localCursor % targets.size()).name;
        rainbowStatus.setText("Next colour: " + d.name + " -> "
                + WizClient.RAINBOW_NAMES[pos] + "  |  Next: " + next);
    }

    // ---- bulb setup (ESP-TOUCH) ------------------------------------------

    private void setupBulb() {
        if (settingUp) {
            return;
        }
        String ssid = setupSsidInput.getText().toString().trim();
        String password = setupPwdInput.getText().toString();
        WizSetup.WifiDetails details = WizSetup.wifiDetails(this);
        if (ssid.isEmpty() && !details.ssid.isEmpty()) {
            ssid = details.ssid;
            setupSsidInput.setText(ssid);
        }
        if (details.bssid.isEmpty() && !WizSetup.hasLocationPermission(this)) {
            setupStatus.setText("Allow Location so the app can read the Wi-Fi name "
                    + "and router address, then tap Set up bulb again.");
            requestPermissions(new String[]{Manifest.permission.ACCESS_FINE_LOCATION},
                    PERMISSION_LOCATION);
            return;
        }
        String problem = WizProvision.validate(ssid, password);
        if (!problem.isEmpty()) {
            setupStatus.setText(problem);
            return;
        }
        if (details.ip.isEmpty()) {
            setupStatus.setText("Connect the phone to the 2.4 GHz Wi-Fi first, "
                    + "then tap Set up bulb.");
            return;
        }
        if (details.frequency >= 4900) {
            setupStatus.setText("The Wi-Fi is on the 5 GHz band. WiZ bulbs use only "
                    + "2.4 GHz. Connect the phone to the 2.4 GHz Wi-Fi, then tap "
                    + "Set up bulb.");
            return;
        }
        prefs.edit().putString("setupSsid", ssid).apply();
        List<String> knownIps = new ArrayList<>();
        List<String> knownMacs = new ArrayList<>();
        for (WizProtocol.Device d : devices) {
            knownIps.add(d.ip);
            if (!d.mac.isEmpty()) {
                knownMacs.add(d.mac.toLowerCase(Locale.US));
            }
        }
        List<WizProtocol.BleDevice> targets = new ArrayList<>();
        for (WizProtocol.BleDevice ble : bleDevices) {
            if (bleSelected.contains(ble.address)) {
                targets.add(ble);
            }
        }
        final WizSetup task = new WizSetup(this, ssid, password, details,
                knownIps, knownMacs, targets, new WizSetup.Listener() {

            @Override
            public void onProgress(final int elapsedSeconds) {
                ui.post(new Runnable() {
                    @Override
                    public void run() {
                        if (settingUp) {
                            String lead = targets.isEmpty() ? "Sending Wi-Fi details... "
                                    : "Setting up " + targetNames(targets) + ", sending... ";
                            setupStatus.setText(lead + elapsedSeconds
                                    + " s. Keep the phone near the bulb.");
                        }
                    }
                });
            }

            @Override
            public void onAnswered(final String mac) {
                ui.post(new Runnable() {
                    @Override
                    public void run() {
                        if (!settingUp) {
                            return;
                        }
                        String label = "The light (" + mac + ")";
                        for (WizProtocol.BleDevice ble : bleDevices) {
                            if (WizProtocol.bleMatchesMac(ble.address, ble.name, mac)) {
                                label = WizProtocol.bleDisplayName(ble);
                            }
                        }
                        setupStatus.setText(label + " got the Wi-Fi details. "
                                + "Waiting for it to join the network...");
                    }
                });
            }

            @Override
            public void onFinished(final boolean joined, final String message,
                                   final List<WizProtocol.Device> newDevices) {
                ui.post(new Runnable() {
                    @Override
                    public void run() {
                        finishSetup(joined, message, newDevices);
                    }
                });
            }
        });
        setupTask = task;
        settingUp = true;
        setupBtn.setText("Stop setup");
        String targetNote = targets.isEmpty() ? ""
                : " Target: " + targetNames(targets) + ".";
        setupStatus.setText((details.bssid.isEmpty()
                ? "Location is off, so the router address is unknown. Trying anyway..."
                : "Sending Wi-Fi details... 0 s. Keep the phone near the bulb.")
                + targetNote);
        Thread thread = new Thread(new Runnable() {
            @Override
            public void run() {
                task.run();
            }
        }, "wiz-setup");
        thread.setDaemon(true);
        thread.start();
    }

    private void stopSetup() {
        if (setupTask != null) {
            setupTask.stop();
            setupStatus.setText("Stopping setup...");
        }
    }

    private void finishSetup(boolean joined, String message,
                             List<WizProtocol.Device> newDevices) {
        if (!settingUp) {
            return;
        }
        settingUp = false;
        setupTask = null;
        setupBtn.setText("Set up bulb");
        if (!joined || newDevices.isEmpty()) {
            setupStatus.setText(message);
            return;
        }
        StringBuilder names = new StringBuilder();
        for (WizProtocol.Device fresh : newDevices) {
            WizProtocol.Device saved = mergeDevice(fresh);
            selected.add(saved.ip);
            if (names.length() > 0) {
                names.append(", ");
            }
            names.append(saved.name).append(" (").append(saved.ip).append(")");
        }
        saveDevices();
        saveSelection();
        resetLocalStep();
        for (WizProtocol.Device d : devices) {
            for (WizProtocol.BleDevice ble : bleDevices) {
                if (WizProtocol.bleMatchesMac(ble.address, ble.name, d.mac)) {
                    bleSelected.remove(ble.address);
                }
            }
        }
        renderLights();
        setupStatus.setText(message);
    }

    private void updateRainbowUi(boolean running, String message) {
        boolean wasRunning = rainbowRunning;
        rainbowRunning = running;
        rainbowBtn.setEnabled(true);
        rainbowBtn.setText(running ? stopLabel(effect()) : startLabel(effect()));
        if (message != null && !message.isEmpty()) {
            rainbowStatus.setText(message);
        } else if (!running) {
            rainbowStatus.setText("Not running.");
        }
        if (wasRunning && !running) {
            resetLocalStep();
        }
    }
}
