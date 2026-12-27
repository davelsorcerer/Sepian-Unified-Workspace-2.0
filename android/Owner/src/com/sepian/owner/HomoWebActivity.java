package com.sepian.owner;

import android.app.Activity;
import android.content.ContentValues;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.res.ColorStateList;
import android.graphics.Bitmap;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.provider.MediaStore;
import android.util.Base64;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.View;
import android.view.WindowManager;
import android.webkit.CookieManager;
import android.webkit.JavascriptInterface;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.io.OutputStream;
import java.util.Locale;

/**
 * Shared screen for HoMo Tunes, HoMo Vision and HoMo Write on the phone.
 *
 * Each one shows its Sepian web page (ds.sepian6.com) behind the owner
 * login the launcher already has, so the owner does not sign in again.
 * HoMo Write uses the SepianSave bridge to put saved files in the phone's
 * Downloads folder, because a WebView cannot download blob links itself.
 */
public abstract class HomoWebActivity extends Activity {
    protected static final String OWNER_BASE = "https://ds.sepian6.com/";
    private static final String OWNER_COOKIE_PREFS_KEY = "owner_login_cookie";
    private static final String OWNER_COOKIE_MAX_AGE = "31536000";
    private static final String[] OWNER_COOKIE_NAMES = {
            "sepian_unlock", "sepian_token"};

    private LauncherLook.Palette pal;
    private JSONObject config;
    private WebView web;
    private ProgressBar progress;
    private TextView errorView;

    /** The page this screen opens, e.g. "https://ds.sepian6.com/tunes". */
    protected abstract String pageUrl();

    /** The name shown in the top bar, e.g. R.string.tunes_name. */
    protected abstract int pageLabel();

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

        TextView back = button("Back", false, 14);
        back.setContentDescription("Back");
        back.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) {
                finish();
            }
        });
        bar.addView(back);

        TextView title = new TextView(this);
        title.setText(getString(pageLabel()));
        title.setTextColor(pal.text);
        title.setTextSize(TypedValue.COMPLEX_UNIT_SP, 17);
        title.setTypeface(Typeface.DEFAULT_BOLD);
        title.setSingleLine(true);
        LinearLayout.LayoutParams titleParams = new LinearLayout.LayoutParams(
                0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f);
        titleParams.leftMargin = dp(10);
        titleParams.rightMargin = dp(6);
        bar.addView(title, titleParams);

        TextView reload = button("Reload", false, 14);
        reload.setContentDescription("Reload");
        reload.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) {
                reloadPage();
            }
        });
        bar.addView(reload);
        root.addView(bar, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT));

        progress = new ProgressBar(this, null,
                android.R.attr.progressBarStyleHorizontal);
        progress.setMax(100);
        progress.setProgressTintList(ColorStateList.valueOf(pal.accent));
        progress.setVisibility(View.GONE);
        root.addView(progress, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, dp(3)));

        FrameLayout content = new FrameLayout(this);
        web = new WebView(this);
        web.setBackgroundColor(pal.bg);
        web.setOverScrollMode(View.OVER_SCROLL_NEVER);
        content.addView(web, new FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.MATCH_PARENT));

        errorView = new TextView(this);
        errorView.setTextColor(pal.dim);
        errorView.setTextSize(TypedValue.COMPLEX_UNIT_SP, 15);
        errorView.setGravity(Gravity.CENTER);
        errorView.setPadding(dp(24), dp(24), dp(24), dp(24));
        errorView.setVisibility(View.GONE);
        errorView.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) {
                reloadPage();
            }
        });
        content.addView(errorView, new FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.MATCH_PARENT));
        root.addView(content, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f));

        setContentView(root);
        applyWindowStyle();
        restoreOwnerCookie();
        configureWeb();

        if (savedInstanceState != null && web.restoreState(savedInstanceState) != null) {
            return;
        }
        web.loadUrl(pageUrl());
    }

    private void configureWeb() {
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

        web.addJavascriptInterface(new SaveBridge(), "SepianSave");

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
                    Toast.makeText(HomoWebActivity.this,
                            "No app can open this link.", Toast.LENGTH_SHORT).show();
                }
                return true;
            }

            @Override
            public void onPageStarted(WebView view, String url, Bitmap favicon) {
                progress.setVisibility(View.VISIBLE);
                errorView.setVisibility(View.GONE);
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                progress.setVisibility(View.GONE);
                rememberOwnerCookie();
                CookieManager.getInstance().flush();
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest request,
                                        WebResourceError error) {
                if (!request.isForMainFrame()) return;
                progress.setVisibility(View.GONE);
                errorView.setText("Could not open " + getString(pageLabel())
                        + ". Check the internet, then tap Reload.");
                errorView.setVisibility(View.VISIBLE);
            }
        });

        web.setWebChromeClient(new WebChromeClient() {
            @Override
            public void onProgressChanged(WebView view, int newProgress) {
                progress.setProgress(newProgress);
                progress.setVisibility(newProgress >= 100 ? View.GONE : View.VISIBLE);
            }
        });
    }

    private void reloadPage() {
        errorView.setVisibility(View.GONE);
        if (web != null) web.loadUrl(pageUrl());
    }

    // ---- Owner login cookies (same as the launcher) ----------------------

    private static boolean isOwnerCookieName(String name) {
        for (String allowed : OWNER_COOKIE_NAMES) {
            if (allowed.equals(name)) return true;
        }
        return false;
    }

    private static boolean safeCookieValue(String value) {
        if (value.isEmpty() || value.length() > 512) return false;
        for (int i = 0; i < value.length(); i++) {
            char c = value.charAt(i);
            boolean ok = (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z')
                    || (c >= '0' && c <= '9') || c == '-' || c == '_'
                    || c == '.' || c == '~' || c == '+' || c == '/'
                    || c == '=';
            if (!ok) return false;
        }
        return true;
    }

    /** Keep a copy of the owner session cookies the WebView holds. */
    private void rememberOwnerCookie() {
        try {
            String all = CookieManager.getInstance().getCookie(OWNER_BASE);
            if (all == null || all.isEmpty()) return;
            StringBuilder keep = new StringBuilder();
            for (String part : all.split(";")) {
                String item = part.trim();
                int eq = item.indexOf('=');
                if (eq <= 0) continue;
                String name = item.substring(0, eq).trim();
                String value = item.substring(eq + 1).trim();
                if (!isOwnerCookieName(name) || !safeCookieValue(value)) continue;
                if (keep.length() > 0) keep.append("; ");
                keep.append(name).append('=').append(value);
            }
            if (keep.length() == 0) return;
            SharedPreferences prefs =
                    getSharedPreferences(LauncherLook.PREFS, MODE_PRIVATE);
            prefs.edit()
                    .putString(OWNER_COOKIE_PREFS_KEY, keep.toString())
                    .apply();
        } catch (Exception ignored) {
            // The page still works for this visit.
        }
    }

    /** Put the saved owner login back before the page loads. */
    private void restoreOwnerCookie() {
        try {
            SharedPreferences prefs =
                    getSharedPreferences(LauncherLook.PREFS, MODE_PRIVATE);
            String saved = prefs.getString(OWNER_COOKIE_PREFS_KEY, "");
            if (saved == null || saved.isEmpty()) return;
            CookieManager manager = CookieManager.getInstance();
            for (String part : saved.split(";")) {
                String item = part.trim();
                int eq = item.indexOf('=');
                if (eq <= 0) continue;
                String name = item.substring(0, eq).trim();
                String value = item.substring(eq + 1).trim();
                if (!isOwnerCookieName(name) || !safeCookieValue(value)) continue;
                manager.setCookie(OWNER_BASE, name + "=" + value
                        + "; Max-Age=" + OWNER_COOKIE_MAX_AGE
                        + "; Path=/; SameSite=Lax; Secure");
            }
            manager.flush();
        } catch (Exception ignored) {
            // The page asks for the password once.
        }
    }

    // ---- Saving a file to Downloads (HoMo Write) -------------------------

    /** Lets HoMo Write save a file into the phone's Downloads folder. */
    private class SaveBridge {
        @JavascriptInterface
        public void save(String name, String mime, String base64) {
            final String safe = cleanFileName(name);
            String message;
            try {
                byte[] data = Base64.decode(base64 == null ? "" : base64, Base64.DEFAULT);
                String type = (mime == null || mime.isEmpty())
                        ? "application/octet-stream" : mime;
                if (Build.VERSION.SDK_INT >= 29) {
                    ContentValues values = new ContentValues();
                    values.put(MediaStore.Downloads.DISPLAY_NAME, safe);
                    values.put(MediaStore.Downloads.MIME_TYPE, type);
                    values.put(MediaStore.Downloads.RELATIVE_PATH,
                            Environment.DIRECTORY_DOWNLOADS);
                    Uri uri = getContentResolver().insert(
                            MediaStore.Downloads.EXTERNAL_CONTENT_URI, values);
                    if (uri == null) throw new IllegalStateException("No downloads entry");
                    OutputStream out = getContentResolver().openOutputStream(uri);
                    if (out == null) throw new IllegalStateException("No output stream");
                    try {
                        out.write(data);
                    } finally {
                        out.close();
                    }
                } else {
                    File dir = Environment.getExternalStoragePublicDirectory(
                            Environment.DIRECTORY_DOWNLOADS);
                    if (!dir.exists()) dir.mkdirs();
                    File file = new File(dir, safe);
                    FileOutputStream out = new FileOutputStream(file);
                    try {
                        out.write(data);
                    } finally {
                        out.close();
                    }
                }
                message = "Saved to Downloads: " + safe;
            } catch (Exception e) {
                message = "Could not save the file.";
            }
            final String toast = message;
            runOnUiThread(new Runnable() {
                public void run() {
                    Toast.makeText(HomoWebActivity.this, toast,
                            Toast.LENGTH_LONG).show();
                }
            });
        }
    }

    private static String cleanFileName(String name) {
        String raw = name == null ? "" : name.trim();
        if (raw.isEmpty()) raw = "document";
        raw = raw.replaceAll("[\\\\/:*?\"<>|]+", "-");
        if (raw.length() > 120) raw = raw.substring(0, 120);
        return raw;
    }

    // ---- Window and life cycle ------------------------------------------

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
        rememberOwnerCookie();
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
