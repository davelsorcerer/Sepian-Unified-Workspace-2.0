package com.sepian.owner;

import android.app.Activity;
import android.app.DownloadManager;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.os.Handler;
import android.os.Looper;
import android.text.InputType;
import android.util.LruCache;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.KeyEvent;
import android.view.View;
import android.view.WindowManager;
import android.view.inputmethod.EditorInfo;
import android.view.inputmethod.InputMethodManager;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.net.URLEncoder;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * HoMo Market: Sepian's own Android apps only.
 *
 * The list comes from the Sepian server (/api/market/list).  Install
 * downloads the APK from sepian6.com with Android's DownloadManager and
 * then opens Android's own install screen; nothing is installed without
 * the owner's tap.  HoMo Tunes, Vision and Write come inside HoMo Phone,
 * so their rows show Open instead of Install.
 */
public class MarketActivity extends Activity {
    private static final String BASE = "https://ds.sepian6.com";
    private static final int PAGE = 30;
    private static final int ICON_DP = 46;

    private LauncherLook.Palette pal;
    private JSONObject config;
    private EditText search;
    private TextView status;
    private LinearLayout listWrap;
    private ScrollView scroller;

    private final Handler ui = new Handler(Looper.getMainLooper());
    private final ExecutorService pool = Executors.newFixedThreadPool(4);
    private final LruCache<String, Bitmap> icons =
            new LruCache<String, Bitmap>(6 * 1024 * 1024) {
                protected int sizeOf(String key, Bitmap b) {
                    return b == null ? 0 : b.getByteCount();
                }
            };
    private final Set<String> installed = new HashSet<String>();
    private final Map<Long, String> pending = new HashMap<Long, String>();
    private DownloadManager downloads;
    private BroadcastReceiver receiver;

    private String query = "";
    private int shown = 0;
    private int total = 0;
    private boolean loading = false;
    private long seq = 0;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        config = LauncherLook.loadConfig(this);
        pal = LauncherLook.palette(config);
        downloads = (DownloadManager) getSystemService(Context.DOWNLOAD_SERVICE);

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(pal.bg);

        LinearLayout head = new LinearLayout(this);
        head.setOrientation(LinearLayout.HORIZONTAL);
        head.setGravity(Gravity.CENTER_VERTICAL);
        head.setBackgroundColor(pal.panel);
        head.setPadding(dp(8), dp(6), dp(8), dp(2));

        TextView back = button("Back", false, 14);
        back.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) {
                finish();
            }
        });
        head.addView(back);

        TextView title = new TextView(this);
        title.setText("HoMo Market");
        title.setTextColor(pal.text);
        title.setTextSize(TypedValue.COMPLEX_UNIT_SP, 17);
        title.setTypeface(Typeface.DEFAULT_BOLD);
        title.setSingleLine(true);
        LinearLayout.LayoutParams titleParams = new LinearLayout.LayoutParams(
                0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f);
        titleParams.leftMargin = dp(10);
        head.addView(title, titleParams);
        root.addView(head, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT));

        LinearLayout bar = new LinearLayout(this);
        bar.setOrientation(LinearLayout.HORIZONTAL);
        bar.setGravity(Gravity.CENTER_VERTICAL);
        bar.setBackgroundColor(pal.panel);
        bar.setPadding(dp(8), dp(2), dp(8), dp(6));

        search = new EditText(this);
        search.setSingleLine(true);
        search.setInputType(InputType.TYPE_CLASS_TEXT);
        search.setImeOptions(EditorInfo.IME_ACTION_SEARCH);
        search.setTextSize(TypedValue.COMPLEX_UNIT_SP, 14);
        search.setTextColor(pal.text);
        search.setHintTextColor(pal.dim);
        search.setHint("Search apps");
        GradientDrawable box = rounded(LauncherLook.blend(pal.bg, pal.text, 0.06f), 18);
        box.setStroke(dp(1), pal.stroke);
        search.setBackground(box);
        search.setPadding(dp(12), dp(8), dp(12), dp(8));
        search.setOnEditorActionListener(new TextView.OnEditorActionListener() {
            public boolean onEditorAction(TextView v, int actionId, KeyEvent event) {
                if (actionId == EditorInfo.IME_ACTION_SEARCH
                        || (event != null && event.getKeyCode() == KeyEvent.KEYCODE_ENTER
                        && event.getAction() == KeyEvent.ACTION_DOWN)) {
                    newSearch(search.getText().toString());
                    return true;
                }
                return false;
            }
        });
        bar.addView(search, new LinearLayout.LayoutParams(
                0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f));

        TextView findBtn = button("Find", true, 14);
        findBtn.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) {
                newSearch(search.getText().toString());
            }
        });
        LinearLayout.LayoutParams findParams = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT,
                LinearLayout.LayoutParams.WRAP_CONTENT);
        findParams.leftMargin = dp(6);
        bar.addView(findBtn, findParams);
        root.addView(bar, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT));

        status = new TextView(this);
        status.setTextColor(pal.dim);
        status.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
        status.setPadding(dp(12), dp(8), dp(12), dp(4));
        status.setText("Loading apps\u2026");
        root.addView(status);

        scroller = new ScrollView(this);
        scroller.setBackgroundColor(pal.bg);
        listWrap = new LinearLayout(this);
        listWrap.setOrientation(LinearLayout.VERTICAL);
        listWrap.setPadding(dp(8), 0, dp(8), dp(16));
        scroller.addView(listWrap, new FrameLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT));
        root.addView(scroller, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f));

        setContentView(root);
        applyWindowStyle();

        receiver = new BroadcastReceiver() {
            public void onReceive(Context context, Intent intent) {
                if (DownloadManager.ACTION_DOWNLOAD_COMPLETE.equals(intent.getAction())) {
                    long id = intent.getLongExtra(DownloadManager.EXTRA_DOWNLOAD_ID, -1L);
                    onDownloadDone(id);
                }
            }
        };

        refreshInstalled();
        loadPage("", 0, false);
    }

    // ---- List ------------------------------------------------------------

    private void newSearch(String text) {
        query = text == null ? "" : text.trim();
        hideKeyboard();
        loadPage(query, 0, false);
    }

    private void loadPage(String q, int offset, final boolean more) {
        if (loading) return;
        loading = true;
        final long mine = ++seq;
        if (!more) status.setText("Loading apps\u2026");
        final String url = BASE + "/api/market/list?limit=" + PAGE
                + "&offset=" + offset + "&q=" + URLEncoder.encode(q == null ? "" : q);
        pool.execute(new Runnable() {
            public void run() {
                String body = httpGet(url);
                final JSONArray apps = new JSONArray();
                final int[] count = new int[]{0, 0};
                if (body != null) {
                    try {
                        JSONObject json = new JSONObject(body);
                        JSONArray arr = json.optJSONArray("apps");
                        if (arr != null) {
                            for (int i = 0; i < arr.length(); i++) {
                                JSONObject one = arr.optJSONObject(i);
                                if (one != null) apps.put(one);
                            }
                        }
                        count[0] = json.optInt("total", apps.length());
                    } catch (Exception ignored) {
                        // Treat a broken answer as no answer.
                    }
                }
                final boolean ok = body != null;
                ui.post(new Runnable() {
                    public void run() {
                        if (mine != seq) return;
                        loading = false;
                        showPage(apps, count[0], more, ok);
                    }
                });
            }
        });
    }

    private void showPage(JSONArray apps, int count, boolean more, boolean ok) {
        if (!more) {
            listWrap.removeAllViews();
            shown = 0;
        }
        if (!ok) {
            status.setText("No answer from the app list. Check the network and tap Find again.");
            return;
        }
        total = count;
        for (int i = 0; i < apps.length(); i++) {
            JSONObject app = apps.optJSONObject(i);
            if (app != null) {
                listWrap.addView(appRow(app));
                shown++;
            }
        }
        if (total == 0) {
            status.setText(query.isEmpty() ? "The app list is empty."
                    : "No apps match \u201c" + query + "\u201d.");
            return;
        }
        status.setText(query.isEmpty()
                ? "Showing " + shown + " of " + total + " apps"
                : "Showing " + shown + " of " + total + " apps for \u201c" + query + "\u201d");
        if (shown < total) {
            TextView moreBtn = button("Load more", false, 13);
            moreBtn.setOnClickListener(new View.OnClickListener() {
                public void onClick(View v) {
                    loadPage(query, shown, true);
                }
            });
            LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.MATCH_PARENT,
                    LinearLayout.LayoutParams.WRAP_CONTENT);
            lp.topMargin = dp(10);
            listWrap.addView(moreBtn, lp);
        }
    }

    private View appRow(JSONObject app) {
        final String id = app.optString("id", "");
        final String name = app.optString("name", id);
        final String summary = app.optString("summary", "");
        final String version = app.optString("version", "");
        final long size = app.optLong("size", 0L);
        final String apk = app.optString("apk", "");
        final String activity = app.optString("activity", "");
        final String iconUrl = app.optString("icon", "");
        final String iconAlt = app.optString("icon2", "");

        LinearLayout row = new LinearLayout(this);
        row.setOrientation(LinearLayout.HORIZONTAL);
        row.setGravity(Gravity.TOP);
        row.setBackground(rounded(LauncherLook.blend(pal.bg, pal.text, 0.04f), 14));
        row.setPadding(dp(10), dp(10), dp(10), dp(10));
        LinearLayout.LayoutParams rowLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT);
        rowLp.bottomMargin = dp(8);
        row.setLayoutParams(rowLp);

        FrameLayout iconBox = new FrameLayout(this);
        GradientDrawable ibg = rounded(LauncherLook.blend(pal.panel, pal.text, 0.08f), 12);
        iconBox.setBackground(ibg);
        ImageView icon = new ImageView(this);
        icon.setScaleType(ImageView.ScaleType.CENTER_INSIDE);
        iconBox.addView(icon, new FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.MATCH_PARENT));
        TextView letter = new TextView(this);
        letter.setText(name.isEmpty() ? "?" : name.substring(0, 1).toUpperCase(Locale.ROOT));
        letter.setTextColor(pal.dim);
        letter.setTextSize(TypedValue.COMPLEX_UNIT_SP, 18);
        letter.setTypeface(Typeface.DEFAULT_BOLD);
        letter.setGravity(Gravity.CENTER);
        iconBox.addView(letter, new FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.MATCH_PARENT));
        row.addView(iconBox, new LinearLayout.LayoutParams(dp(ICON_DP), dp(ICON_DP)));
        loadIcon(icon, letter, id, iconUrl, iconAlt);

        LinearLayout texts = new LinearLayout(this);
        texts.setOrientation(LinearLayout.VERTICAL);
        LinearLayout.LayoutParams textsLp = new LinearLayout.LayoutParams(
                0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f);
        textsLp.leftMargin = dp(10);
        textsLp.rightMargin = dp(8);
        row.addView(texts, textsLp);

        TextView nameView = new TextView(this);
        nameView.setText(name);
        nameView.setTextColor(pal.text);
        nameView.setTextSize(TypedValue.COMPLEX_UNIT_SP, 15);
        nameView.setTypeface(Typeface.DEFAULT_BOLD);
        nameView.setMaxLines(2);
        texts.addView(nameView);

        TextView summaryView = new TextView(this);
        summaryView.setText(summary);
        summaryView.setTextColor(pal.dim);
        summaryView.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
        summaryView.setMaxLines(3);
        LinearLayout.LayoutParams summaryLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT);
        summaryLp.topMargin = dp(2);
        texts.addView(summaryView, summaryLp);

        String meta = "";
        if (!version.isEmpty()) meta = "v" + version;
        String sz = sizeText(size);
        if (!sz.isEmpty()) meta = meta.isEmpty() ? sz : meta + " \u00b7 " + sz;
        if (!activity.isEmpty()) {
            meta = meta.isEmpty() ? "Included in HoMo Phone"
                    : "Included in HoMo Phone \u00b7 " + meta;
        } else if (installed.contains(id)) {
            meta = meta.isEmpty() ? "Installed" : "Installed \u00b7 " + meta;
        }
        TextView metaView = new TextView(this);
        metaView.setText(meta);
        metaView.setTextColor(pal.dim);
        metaView.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11);
        LinearLayout.LayoutParams metaLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT);
        metaLp.topMargin = dp(3);
        texts.addView(metaView, metaLp);

        final boolean has = installed.contains(id) || !activity.isEmpty();
        TextView act = button(has ? "Open" : "Install", !has, 13);
        act.setContentDescription((has ? "Open " : "Install ") + name);
        act.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) {
                if (has) {
                    openInstalled(id, activity);
                } else {
                    install(id, name, apk);
                }
            }
        });
        row.addView(act);

        return row;
    }

    private static String sizeText(long bytes) {
        if (bytes <= 0) return "";
        if (bytes >= 1024L * 1024L) {
            return String.format(Locale.ROOT, "%.1f MB", bytes / (1024.0 * 1024.0));
        }
        return Math.max(1, bytes / 1024) + " KB";
    }

    // ---- Icons -----------------------------------------------------------

    private void loadIcon(final ImageView icon, final TextView letter,
                          final String key, final String url, final String alt) {
        if (url == null || url.isEmpty()) return;
        Bitmap cached = icons.get(key);
        if (cached != null) {
            icon.setImageBitmap(cached);
            letter.setVisibility(View.GONE);
            return;
        }
        icon.setTag(key);
        pool.execute(new Runnable() {
            public void run() {
                Bitmap b = fetchBitmap(url);
                if (b == null && alt != null && !alt.isEmpty()) b = fetchBitmap(alt);
                if (b == null) return;
                icons.put(key, b);
                final Bitmap got = b;
                ui.post(new Runnable() {
                    public void run() {
                        if (!key.equals(icon.getTag())) return;
                        icon.setImageBitmap(got);
                        letter.setVisibility(View.GONE);
                    }
                });
            }
        });
    }

    private Bitmap fetchBitmap(String url) {
        try {
            HttpURLConnection conn = (HttpURLConnection) new URL(url).openConnection();
            conn.setConnectTimeout(15000);
            conn.setReadTimeout(20000);
            conn.setInstanceFollowRedirects(true);
            byte[] data = readAll(conn.getInputStream());
            conn.disconnect();
            if (data == null || data.length == 0) return null;
            BitmapFactory.Options bounds = new BitmapFactory.Options();
            bounds.inJustDecodeBounds = true;
            BitmapFactory.decodeByteArray(data, 0, data.length, bounds);
            int sample = 1;
            int side = Math.max(bounds.outWidth, bounds.outHeight);
            while (side / sample > 160) sample *= 2;
            BitmapFactory.Options opts = new BitmapFactory.Options();
            opts.inSampleSize = sample;
            return BitmapFactory.decodeByteArray(data, 0, data.length, opts);
        } catch (Exception e) {
            return null;
        }
    }

    // ---- Network ---------------------------------------------------------

    private String httpGet(String address) {
        InputStream in = null;
        try {
            HttpURLConnection conn = (HttpURLConnection) new URL(address).openConnection();
            conn.setConnectTimeout(15000);
            conn.setReadTimeout(45000);
            conn.setRequestProperty("Accept", "application/json");
            if (conn.getResponseCode() != 200) {
                conn.disconnect();
                return null;
            }
            in = conn.getInputStream();
            byte[] data = readAll(in);
            conn.disconnect();
            return data == null ? null : new String(data, "UTF-8");
        } catch (Exception e) {
            return null;
        } finally {
            try {
                if (in != null) in.close();
            } catch (Exception ignored) {
                // Nothing left to close.
            }
        }
    }

    private static byte[] readAll(InputStream in) {
        if (in == null) return null;
        try {
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            byte[] buf = new byte[8192];
            int n;
            while ((n = in.read(buf)) > 0) out.write(buf, 0, n);
            return out.toByteArray();
        } catch (Exception e) {
            return null;
        }
    }

    // ---- Installed apps --------------------------------------------------

    private void refreshInstalled() {
        try {
            installed.clear();
            List<android.content.pm.PackageInfo> list =
                    getPackageManager().getInstalledPackages(0);
            for (android.content.pm.PackageInfo info : list) {
                if (info.packageName != null) installed.add(info.packageName);
            }
        } catch (Exception ignored) {
            // The Install buttons still work; they just say Install.
        }
    }

    private void openInstalled(String id, String activity) {
        if (activity != null && !activity.isEmpty()) {
            try {
                Intent page = new Intent();
                page.setClassName(this, activity);
                startActivity(page);
                return;
            } catch (Exception ignored) {
                // Fall back to the HoMo Phone app below.
            }
        }
        try {
            Intent launch = getPackageManager().getLaunchIntentForPackage(id);
            if (launch != null) {
                launch.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                startActivity(launch);
                return;
            }
            Toast.makeText(this, "This app is installed. Look for it in Apps.",
                    Toast.LENGTH_SHORT).show();
        } catch (Exception e) {
            Toast.makeText(this, "Could not open the app.", Toast.LENGTH_SHORT).show();
        }
    }

    // ---- Install ---------------------------------------------------------

    private boolean canInstall() {
        try {
            if (Build.VERSION.SDK_INT >= 26) {
                return getPackageManager().canRequestPackageInstalls();
            }
        } catch (Exception ignored) {
            // Fall through: try the install.
        }
        return true;
    }

    private void allowInstall() {
        try {
            if (Build.VERSION.SDK_INT >= 26) {
                Intent i = new Intent(
                        android.provider.Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                        Uri.parse("package:" + getPackageName()));
                startActivity(i);
                Toast.makeText(this, "Turn on \"Allow from this source\", then come back and tap Install.",
                        Toast.LENGTH_LONG).show();
                return;
            }
        } catch (Exception ignored) {
            // Use the generic settings screen next.
        }
        Toast.makeText(this, "Allow installs for HoMo Phone in Settings, then tap Install again.",
                Toast.LENGTH_LONG).show();
    }

    private void install(String id, String name, String apkUrl) {
        if (apkUrl == null || apkUrl.isEmpty()) {
            Toast.makeText(this, "This app has no download link.", Toast.LENGTH_SHORT).show();
            return;
        }
        if (downloads == null) {
            Toast.makeText(this, "No download service on this phone.", Toast.LENGTH_SHORT).show();
            return;
        }
        if (!canInstall()) {
            allowInstall();
            return;
        }
        try {
            String file = apkUrl.substring(apkUrl.lastIndexOf('/') + 1);
            if (file.isEmpty() || !file.endsWith(".apk")) file = id + ".apk";
            DownloadManager.Request req = new DownloadManager.Request(Uri.parse(apkUrl));
            req.setTitle(name);
            req.setDescription("HoMo Market download");
            req.setMimeType("application/vnd.android.package-archive");
            req.setNotificationVisibility(
                    DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED);
            req.setDestinationInExternalFilesDir(this, Environment.DIRECTORY_DOWNLOADS, file);
            long dlId = downloads.enqueue(req);
            pending.put(dlId, id);
            Toast.makeText(this, "Downloading " + name + "\u2026", Toast.LENGTH_SHORT).show();
        } catch (Exception e) {
            Toast.makeText(this, "Could not start the download.", Toast.LENGTH_LONG).show();
        }
    }

    private void onDownloadDone(long id) {
        final String pkg = pending.remove(id);
        if (pkg == null || downloads == null) return;
        int state = -1;
        android.database.Cursor c = null;
        try {
            c = downloads.query(new DownloadManager.Query().setFilterById(id));
            if (c != null && c.moveToFirst()) {
                state = c.getInt(c.getColumnIndexOrThrow(DownloadManager.COLUMN_STATUS));
            }
        } catch (Exception ignored) {
            // Treat as a failed download.
        } finally {
            try {
                if (c != null) c.close();
            } catch (Exception ignored) {
                // Nothing left to close.
            }
        }
        if (state != DownloadManager.STATUS_SUCCESSFUL) {
            Toast.makeText(this, "The download did not finish.", Toast.LENGTH_LONG).show();
            return;
        }
        openInstaller(id);
    }

    private void openInstaller(long id) {
        try {
            Uri uri = downloads.getUriForDownloadedFile(id);
            if (uri == null) {
                Toast.makeText(this, "The download is not ready.", Toast.LENGTH_LONG).show();
                return;
            }
            Intent i = new Intent(Intent.ACTION_INSTALL_PACKAGE);
            i.setDataAndType(uri, "application/vnd.android.package-archive");
            i.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION
                    | Intent.FLAG_ACTIVITY_NEW_TASK);
            startActivity(i);
        } catch (Exception e) {
            Toast.makeText(this, "Could not open Android's install screen.",
                    Toast.LENGTH_LONG).show();
        }
    }

    // ---- Life cycle ------------------------------------------------------

    @Override
    protected void onResume() {
        super.onResume();
        try {
            IntentFilter f = new IntentFilter(DownloadManager.ACTION_DOWNLOAD_COMPLETE);
            if (Build.VERSION.SDK_INT >= 33) {
                registerReceiver(receiver, f, Context.RECEIVER_EXPORTED);
            } else {
                registerReceiver(receiver, f);
            }
        } catch (Exception ignored) {
            // Downloads still finish; their notification opens the file.
        }
        if (!installed.isEmpty()) refreshInstalled();
    }

    @Override
    protected void onPause() {
        super.onPause();
        try {
            unregisterReceiver(receiver);
        } catch (Exception ignored) {
            // Was not registered.
        }
    }

    @Override
    protected void onDestroy() {
        try {
            pool.shutdownNow();
        } catch (Exception ignored) {
            // Already stopped.
        }
        super.onDestroy();
    }

    @Override
    public void onWindowFocusChanged(boolean hasFocus) {
        super.onWindowFocusChanged(hasFocus);
        if (hasFocus && config != null && config.optBoolean("fullscreen", true)) {
            hideSystemUi();
        }
    }

    private void applyWindowStyle() {
        try {
            if (config.optBoolean("keep_awake", true)) {
                getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
            } else {
                getWindow().clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
            }
            getWindow().setStatusBarColor(pal.panel);
            getWindow().setNavigationBarColor(pal.bg);
            if (config.optBoolean("fullscreen", true)) hideSystemUi();
        } catch (Exception ignored) {
            // The window is already gone.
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

    private void hideKeyboard() {
        try {
            InputMethodManager imm = (InputMethodManager)
                    getSystemService(Context.INPUT_METHOD_SERVICE);
            if (imm != null) {
                imm.hideSoftInputFromWindow(search.getWindowToken(), 0);
            }
            search.clearFocus();
        } catch (Exception ignored) {
            // The keyboard closes by itself.
        }
    }

    // ---- Look ------------------------------------------------------------

    private int dp(float value) {
        return Math.round(value * getResources().getDisplayMetrics().density);
    }

    private GradientDrawable rounded(int color, int radiusDp) {
        GradientDrawable g = new GradientDrawable();
        g.setShape(GradientDrawable.RECTANGLE);
        g.setColor(color);
        g.setCornerRadius(dp(radiusDp));
        return g;
    }

    private TextView button(String label, boolean primary, int textSizeSp) {
        TextView b = new TextView(this);
        b.setText(label);
        b.setTextSize(TypedValue.COMPLEX_UNIT_SP, textSizeSp);
        b.setTypeface(Typeface.DEFAULT_BOLD);
        b.setGravity(Gravity.CENTER);
        b.setSingleLine(true);
        b.setClickable(true);
        b.setFocusable(true);
        b.setPadding(dp(12), dp(8), dp(12), dp(8));
        if (primary) {
            b.setTextColor(pal.onAccent);
            b.setBackground(rounded(pal.accent, 12));
        } else {
            b.setTextColor(pal.text);
            GradientDrawable bg = rounded(LauncherLook.blend(pal.panel, pal.text, 0.06f), 12);
            bg.setStroke(dp(1), pal.stroke);
            b.setBackground(bg);
        }
        return b;
    }
}
