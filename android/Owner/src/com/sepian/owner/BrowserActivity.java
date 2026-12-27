package com.sepian.owner;

import android.app.Activity;
import android.app.AlertDialog;
import android.app.DownloadManager;
import android.content.Context;
import android.content.DialogInterface;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.res.ColorStateList;
import android.graphics.Bitmap;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.net.Uri;
import android.os.Bundle;
import android.os.Environment;
import android.text.InputType;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.KeyEvent;
import android.view.View;
import android.view.WindowManager;
import android.view.inputmethod.EditorInfo;
import android.view.inputmethod.InputMethodManager;
import android.webkit.CookieManager;
import android.webkit.DownloadListener;
import android.webkit.URLUtil;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.ArrayAdapter;
import android.widget.CheckBox;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.Locale;

/**
 * HoMo Phone Browser: a web browser with an address bar in the launcher
 * colors. The Owner dock opens it with the Browser button. It is also a
 * normal app, so Android lists it as HoMo Phone Browser.
 */
public class BrowserActivity extends Activity {
    private static final String HOME_URL = "https://sepian6.com/downloads";
    private static final String SEARCH_URL = "https://www.google.com/search?q=";
    private static final String PREFS = "homobrowser";
    private static final String KEY_HOME = "home";
    private static final String KEY_HISTORY = "save_history";
    private static final String KEY_DESKTOP = "desktop";
    private static final String KEY_PAGES = "history";
    private static final int HISTORY_MAX = 200;
    private static final String DESKTOP_UA = "Mozilla/5.0 (X11; Linux x86_64) "
            + "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36";

    private LauncherLook.Palette pal;
    private JSONObject config;
    private WebView web;
    private EditText address;
    private ProgressBar progress;
    private TextView backBtn;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        config = LauncherLook.loadConfig(this);
        pal = LauncherLook.palette(config);

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(pal.bg);

        LinearLayout bar = new LinearLayout(this);
        bar.setOrientation(LinearLayout.HORIZONTAL);
        bar.setGravity(Gravity.CENTER_VERTICAL);
        bar.setBackgroundColor(pal.panel);
        bar.setPadding(dp(8), dp(6), dp(8), dp(6));

        backBtn = button("Back", false, 14);
        backBtn.setContentDescription("Back");
        backBtn.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) {
                if (web != null && web.canGoBack()) web.goBack();
            }
        });
        LinearLayout.LayoutParams backParams = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT,
                LinearLayout.LayoutParams.WRAP_CONTENT);
        backParams.rightMargin = dp(6);
        bar.addView(backBtn, backParams);

        address = new EditText(this);
        address.setSingleLine(true);
        address.setInputType(InputType.TYPE_CLASS_TEXT
                | InputType.TYPE_TEXT_VARIATION_URI);
        address.setImeOptions(EditorInfo.IME_ACTION_GO);
        address.setTextSize(TypedValue.COMPLEX_UNIT_SP, 14);
        address.setTextColor(pal.text);
        address.setHintTextColor(pal.dim);
        address.setHint("Search or type a web address");
        GradientDrawable box = rounded(LauncherLook.blend(pal.bg, pal.text, 0.06f), 18);
        box.setStroke(dp(1), pal.stroke);
        address.setBackground(box);
        address.setPadding(dp(12), dp(8), dp(12), dp(8));
        address.setOnEditorActionListener(new TextView.OnEditorActionListener() {
            public boolean onEditorAction(TextView v, int actionId, KeyEvent event) {
                if (actionId == EditorInfo.IME_ACTION_GO
                        || (event != null && event.getKeyCode() == KeyEvent.KEYCODE_ENTER
                        && event.getAction() == KeyEvent.ACTION_DOWN)) {
                    go(address.getText().toString());
                    return true;
                }
                return false;
            }
        });
        bar.addView(address, new LinearLayout.LayoutParams(
                0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f));

        TextView goBtn = button("Go", true, 14);
        goBtn.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) {
                go(address.getText().toString());
            }
        });
        LinearLayout.LayoutParams goParams = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT,
                LinearLayout.LayoutParams.WRAP_CONTENT);
        goParams.leftMargin = dp(6);
        bar.addView(goBtn, goParams);

        TextView menuBtn = button("Menu", false, 14);
        menuBtn.setContentDescription("Menu");
        menuBtn.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) {
                openMenu();
            }
        });
        LinearLayout.LayoutParams menuParams = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT,
                LinearLayout.LayoutParams.WRAP_CONTENT);
        menuParams.leftMargin = dp(6);
        bar.addView(menuBtn, menuParams);
        root.addView(bar, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT));

        progress = new ProgressBar(this, null,
                android.R.attr.progressBarStyleHorizontal);
        progress.setMax(100);
        progress.setIndeterminate(false);
        progress.setProgressTintList(ColorStateList.valueOf(pal.accent));
        progress.setVisibility(View.GONE);
        root.addView(progress, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, dp(3)));

        web = new WebView(this);
        web.setBackgroundColor(pal.bg);
        web.setOverScrollMode(View.OVER_SCROLL_NEVER);

        CookieManager cookies = CookieManager.getInstance();
        cookies.setAcceptCookie(true);
        cookies.setAcceptThirdPartyCookies(web, true);

        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setDatabaseEnabled(true);
        s.setMediaPlaybackRequiresUserGesture(false);
        s.setSupportZoom(true);
        s.setBuiltInZoomControls(true);
        s.setDisplayZoomControls(false);
        s.setUseWideViewPort(true);
        s.setLoadWithOverviewMode(true);
        s.setTextZoom(100);
        s.setAllowFileAccess(false);
        s.setAllowContentAccess(false);
        s.setJavaScriptCanOpenWindowsAutomatically(false);
        s.setSupportMultipleWindows(false);
        s.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);

        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri uri = request.getUrl();
                String scheme = uri.getScheme() == null ? ""
                        : uri.getScheme().toLowerCase(Locale.ROOT);
                if ("http".equals(scheme) || "https".equals(scheme)) return false;
                try {
                    startActivity(new Intent(Intent.ACTION_VIEW, uri));
                } catch (Exception ignored) {
                    Toast.makeText(BrowserActivity.this,
                            "No app can open this link.", Toast.LENGTH_SHORT).show();
                }
                return true;
            }

            @Override
            public void onPageStarted(WebView view, String url, Bitmap favicon) {
                progress.setVisibility(View.VISIBLE);
                showUrl(url);
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                progress.setVisibility(View.GONE);
                showUrl(url);
                addHistory(url, view.getTitle());
                CookieManager.getInstance().flush();
                refreshNav();
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest request,
                                        WebResourceError error) {
                if (!request.isForMainFrame()) return;
                progress.setVisibility(View.GONE);
            }
        });

        web.setWebChromeClient(new WebChromeClient() {
            @Override
            public void onProgressChanged(WebView view, int newProgress) {
                progress.setProgress(newProgress);
                progress.setVisibility(newProgress >= 100 ? View.GONE : View.VISIBLE);
            }
        });

        web.setDownloadListener(new DownloadListener() {
            public void onDownloadStart(String url, String userAgent,
                                        String contentDisposition, String mimeType,
                                        long contentLength) {
                startDownload(url, userAgent, contentDisposition, mimeType);
            }
        });

        root.addView(web, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f));

        setContentView(root);
        applyWindowStyle();
        applyDesktop();

        if (savedInstanceState != null && web.restoreState(savedInstanceState) != null) {
            refreshNav();
        } else {
            web.loadUrl(homeUrl());
        }
    }

    // ---- Browser settings and history ------------------------------------

    private SharedPreferences prefs() {
        return getSharedPreferences(PREFS, MODE_PRIVATE);
    }

    /** The page the Browser opens first. The owner can change it in Settings. */
    private String homeUrl() {
        String h = prefs().getString(KEY_HOME, HOME_URL);
        if (h == null || h.trim().isEmpty()) return HOME_URL;
        return h.trim();
    }

    private static String cleanHome(String text) {
        String h = text == null ? "" : text.trim();
        if (h.isEmpty()) return HOME_URL;
        String lower = h.toLowerCase(Locale.ROOT);
        if (!lower.startsWith("http://") && !lower.startsWith("https://")) {
            h = "https://" + h;
        }
        return h;
    }

    /** Desktop site: give pages a computer browser name when the owner asks. */
    private void applyDesktop() {
        if (web == null) return;
        WebSettings s = web.getSettings();
        if (prefs().getBoolean(KEY_DESKTOP, false)) {
            s.setUserAgentString(DESKTOP_UA);
            s.setUseWideViewPort(true);
            s.setLoadWithOverviewMode(true);
        } else {
            s.setUserAgentString(null);
        }
    }

    private JSONArray loadHistory() {
        try {
            return new JSONArray(prefs().getString(KEY_PAGES, "[]"));
        } catch (Exception e) {
            return new JSONArray();
        }
    }

    /** Remember the page just opened, newest first. */
    private void addHistory(String url, String title) {
        if (url == null || !prefs().getBoolean(KEY_HISTORY, true)) return;
        if (!url.startsWith("http://") && !url.startsWith("https://")) return;
        JSONArray old = loadHistory();
        JSONArray out = new JSONArray();
        try {
            out.put(new JSONObject()
                    .put("url", url)
                    .put("title", title == null ? "" : title)
                    .put("time", System.currentTimeMillis()));
            for (int i = 0; i < old.length() && out.length() < HISTORY_MAX; i++) {
                JSONObject o = old.optJSONObject(i);
                if (o == null || url.equals(o.optString("url"))) continue;
                out.put(o);
            }
        } catch (Exception ignored) {
            return;
        }
        prefs().edit().putString(KEY_PAGES, out.toString()).apply();
    }

    private void clearHistory() {
        prefs().edit().putString(KEY_PAGES, "[]").apply();
        if (web != null) web.clearHistory();
        Toast.makeText(this, "History cleared.", Toast.LENGTH_SHORT).show();
    }

    private void openMenu() {
        hideKeyboard();
        final String[] items = {"Home", "History", "Settings"};
        new AlertDialog.Builder(this)
                .setTitle("HoMo Browser")
                .setItems(items, new DialogInterface.OnClickListener() {
                    public void onClick(DialogInterface d, int which) {
                        if (which == 0) {
                            if (web != null) web.loadUrl(homeUrl());
                        } else if (which == 1) {
                            showHistory();
                        } else {
                            showSettings();
                        }
                    }
                })
                .setNegativeButton("Close", null)
                .show();
    }

    private void showHistory() {
        final JSONArray pages = loadHistory();
        if (pages.length() == 0) {
            new AlertDialog.Builder(this)
                    .setTitle("History")
                    .setMessage("No pages yet.")
                    .setPositiveButton("Close", null)
                    .show();
            return;
        }
        final String[] urls = new String[pages.length()];
        String[] labels = new String[pages.length()];
        for (int i = 0; i < pages.length(); i++) {
            JSONObject o = pages.optJSONObject(i);
            String u = o == null ? "" : o.optString("url");
            String t = o == null ? "" : o.optString("title");
            urls[i] = u;
            labels[i] = (t == null || t.isEmpty()) ? u : t;
        }
        new AlertDialog.Builder(this)
                .setTitle("History")
                .setAdapter(new ArrayAdapter<String>(this,
                                android.R.layout.simple_list_item_1, labels),
                        new DialogInterface.OnClickListener() {
                            public void onClick(DialogInterface d, int which) {
                                if (web != null) web.loadUrl(urls[which]);
                            }
                        })
                .setNeutralButton("Clear history", new DialogInterface.OnClickListener() {
                    public void onClick(DialogInterface d, int which) {
                        clearHistory();
                    }
                })
                .setPositiveButton("Close", null)
                .show();
    }

    private void showSettings() {
        final EditText home = new EditText(this);
        home.setSingleLine(true);
        home.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
        home.setText(homeUrl());
        home.setTextSize(TypedValue.COMPLEX_UNIT_SP, 14);
        home.setTextColor(pal.text);
        home.setHintTextColor(pal.dim);
        home.setHint("Home page address");

        final CheckBox saveHistory = new CheckBox(this);
        saveHistory.setText("Remember history");
        saveHistory.setTextColor(pal.text);
        saveHistory.setTextSize(TypedValue.COMPLEX_UNIT_SP, 14);
        saveHistory.setChecked(prefs().getBoolean(KEY_HISTORY, true));

        final CheckBox desktop = new CheckBox(this);
        desktop.setText("Desktop site");
        desktop.setTextColor(pal.text);
        desktop.setTextSize(TypedValue.COMPLEX_UNIT_SP, 14);
        desktop.setChecked(prefs().getBoolean(KEY_DESKTOP, false));

        TextView homeLabel = new TextView(this);
        homeLabel.setText("Home page");
        homeLabel.setTextColor(pal.dim);
        homeLabel.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);

        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setPadding(dp(20), dp(8), dp(20), dp(4));
        box.addView(homeLabel);
        box.addView(home, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT));
        box.addView(saveHistory);
        box.addView(desktop);

        new AlertDialog.Builder(this)
                .setTitle("Settings")
                .setView(box)
                .setPositiveButton("Save", new DialogInterface.OnClickListener() {
                    public void onClick(DialogInterface d, int which) {
                        boolean wasDesktop = prefs().getBoolean(KEY_DESKTOP, false);
                        prefs().edit()
                                .putString(KEY_HOME, cleanHome(home.getText().toString()))
                                .putBoolean(KEY_HISTORY, saveHistory.isChecked())
                                .putBoolean(KEY_DESKTOP, desktop.isChecked())
                                .apply();
                        applyDesktop();
                        if (desktop.isChecked() != wasDesktop && web != null) web.reload();
                    }
                })
                .setNeutralButton("Clear data", new DialogInterface.OnClickListener() {
                    public void onClick(DialogInterface d, int which) {
                        clearSiteData();
                    }
                })
                .setNegativeButton("Cancel", null)
                .show();
    }

    private void clearSiteData() {
        try {
            CookieManager.getInstance().removeAllCookies(null);
            CookieManager.getInstance().flush();
            if (web != null) {
                web.clearCache(true);
                web.clearHistory();
            }
            Toast.makeText(this, "Cookies and page data cleared.", Toast.LENGTH_SHORT).show();
        } catch (Exception ignored) {
            // Nothing to clear.
        }
    }

    /** Put the address in the bar, so the owner sees which page is open. */
    private void showUrl(String url) {
        if (address == null || url == null) return;
        if (url.startsWith("about:")) return;
        address.setText(url);
    }

    private void refreshNav() {
        if (backBtn == null) return;
        boolean can = web != null && web.canGoBack();
        backBtn.setAlpha(can ? 1f : 0.45f);
    }

    /** Open a typed address, or search the web for the words. */
    private void go(String text) {
        String q = text == null ? "" : text.trim();
        if (q.isEmpty() || web == null) return;
        hideKeyboard();
        web.loadUrl(toUrl(q));
    }

    private static String toUrl(String q) {
        String lower = q.toLowerCase(Locale.ROOT);
        if (lower.startsWith("http://") || lower.startsWith("https://")
                || lower.startsWith("about:")) {
            return q;
        }
        if (lower.indexOf(' ') < 0 && lower.indexOf('.') >= 0) {
            return "https://" + q;
        }
        return SEARCH_URL + Uri.encode(q);
    }

    private void hideKeyboard() {
        try {
            InputMethodManager imm = (InputMethodManager)
                    getSystemService(Context.INPUT_METHOD_SERVICE);
            if (imm != null) {
                imm.hideSoftInputFromWindow(address.getWindowToken(), 0);
            }
            address.clearFocus();
        } catch (Exception ignored) {
            // The keyboard closes by itself.
        }
    }

    private void startDownload(String url, String userAgent,
                               String contentDisposition, String mimeType) {
        try {
            DownloadManager manager =
                    (DownloadManager) getSystemService(Context.DOWNLOAD_SERVICE);
            if (manager == null) throw new IllegalStateException("No download service");
            String fileName = MainActivity.downloadFileName(url, contentDisposition, mimeType);
            DownloadManager.Request request = new DownloadManager.Request(Uri.parse(url));
            request.setTitle(fileName);
            request.setDescription("HoMo Phone Browser download");
            String cookie = CookieManager.getInstance().getCookie(url);
            if (cookie != null && !cookie.isEmpty()) {
                request.addRequestHeader("Cookie", cookie);
            }
            if (userAgent != null && !userAgent.isEmpty()) {
                request.addRequestHeader("User-Agent", userAgent);
            }
            if (mimeType != null && !mimeType.isEmpty()) request.setMimeType(mimeType);
            request.setNotificationVisibility(
                    DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED);
            request.setDestinationInExternalPublicDir(
                    Environment.DIRECTORY_DOWNLOADS, fileName);
            manager.enqueue(request);
            Toast.makeText(this, "Download started: " + fileName,
                    Toast.LENGTH_SHORT).show();
        } catch (Exception e) {
            Toast.makeText(this, "Could not start the download.",
                    Toast.LENGTH_LONG).show();
        }
    }

    private void applyWindowStyle() {
        try {
            if (config.optBoolean("keep_awake", true)) {
                getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
            } else {
                getWindow().clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
            }
            getWindow().setStatusBarColor(pal.bg);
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

    @Override
    public void onWindowFocusChanged(boolean hasFocus) {
        super.onWindowFocusChanged(hasFocus);
        if (hasFocus && config != null && config.optBoolean("fullscreen", true)) {
            hideSystemUi();
        }
    }

    @Override
    protected void onSaveInstanceState(Bundle outState) {
        super.onSaveInstanceState(outState);
        if (web != null) web.saveState(outState);
    }

    @Override
    public void onBackPressed() {
        if (web != null && web.canGoBack()) {
            web.goBack();
            return;
        }
        super.onBackPressed();
    }

    @Override
    protected void onPause() {
        super.onPause();
        if (web != null) web.onPause();
        CookieManager.getInstance().flush();
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (web != null) web.onResume();
    }

    @Override
    protected void onDestroy() {
        if (web != null) {
            CookieManager.getInstance().flush();
            web.loadUrl("about:blank");
            web.stopLoading();
            web.setWebChromeClient(null);
            web.setWebViewClient(null);
            web.destroy();
            web = null;
        }
        super.onDestroy();
    }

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
        b.setPadding(dp(12), dp(9), dp(12), dp(9));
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
