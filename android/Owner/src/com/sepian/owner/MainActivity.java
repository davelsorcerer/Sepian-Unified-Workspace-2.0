package com.sepian.owner;

import android.Manifest;
import android.app.Activity;
import android.app.DownloadManager;
import android.app.NotificationManager;
import android.app.WallpaperManager;
import android.app.admin.DevicePolicyManager;
import android.app.role.RoleManager;
import android.content.ComponentName;
import android.content.ContentValues;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.ActivityInfo;
import android.content.pm.PackageManager;
import android.content.pm.ResolveInfo;
import android.graphics.Bitmap;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.Drawable;
import android.graphics.drawable.GradientDrawable;
import android.location.Location;
import android.location.LocationListener;
import android.location.LocationManager;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.os.Handler;
import android.os.Looper;
import android.os.PowerManager;
import android.provider.MediaStore;
import android.provider.Settings;
import android.speech.tts.TextToSpeech;
import android.text.Editable;
import android.text.InputType;
import android.text.TextUtils;
import android.text.TextWatcher;
import android.telephony.SmsManager;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.MotionEvent;
import android.view.View;
import android.view.WindowManager;
import android.webkit.CookieManager;
import android.webkit.DownloadListener;
import android.webkit.JavascriptInterface;
import android.webkit.PermissionRequest;
import android.webkit.URLUtil;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.CompoundButton;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.ScrollView;
import android.widget.Switch;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.io.OutputStream;
import java.net.URLDecoder;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Date;
import java.util.List;
import java.util.Locale;

/**
 * HoMo Phone: the owner's Android home launcher.
 *
 * The home screen shows the live Sepian Adam (the one the owner speaks to)
 * behind a modern dock, with the "Heard" box above his head, an app drawer,
 * a search box and a panel of owner controls. The Sepian button on the
 * dock opens the full Sepian page (ds.sepian6.com). A tap on the home
 * screen does not open it. The Apps drawer has a Lock screen button: it
 * locks the phone and shows the custom Adam lock screen over the real
 * Android lock screen. The Adam lock screen wakes with Adam when he answers
 * from the wake word while the screen is off; it does not open by itself
 * when the screen turns off. It has the clock and date. A tap does nothing,
 * and holding the screen unlocks it. LockScreenService keeps wake mode
 * ready and starts again at boot.
 *
 * The owner picks the screen setup (rotation, full screen, keep the screen on,
 * page clock strip), what is on screen (the dock buttons), the colors, and
 * Adam's background (on/off). LauncherLook holds those settings and the color
 * themes for this activity and the live wallpaper. When the Sepian page is
 * not ready (offline), a local Adam with the same website art runs instead.
 *
 * Adam can control the same launcher: the page calls
 * {@code window.SepianOwner.apply(json)}, and the page also reads the owner's
 * shared settings from {@code /api/launcher}, so a change Adam makes on his
 * side reaches the phone by itself.
 */
public class MainActivity extends Activity {
    private static final String OWNER_URL = "https://ds.sepian6.com/";

    // The owner login is a cookie set by ds.sepian6.com/unlock (good for a
    // year). Some WebViews do not keep cookies on disk between app starts,
    // so the app keeps a copy in its own preferences and puts it back before
    // the page loads. Only the session cookie is kept, never the password.
    private static final String OWNER_COOKIE_PREFS_KEY = "owner_login_cookie";
    private static final String OWNER_COOKIE_MAX_AGE = "31536000";
    private static final String[] OWNER_COOKIE_NAMES = {
            "sepian_unlock", "sepian_token"};

    // Injected into the owner site (the Sepian page): arm HoMo Phone wake
    // mode (listen for "Adam" only, never Conversation mode) and report
    // every spoken reply to the native WakeBridge, so the screen turns on to
    // the Adam lock screen and Adam speaks there.
    private static final String WAKE_MODE_JS =
            "(function(){try{"
            + "if(window.__sepianOwnerWake)return;"
            + "window.__sepianOwnerWake=true;"
            + "var ping=function(){try{window.SepianWake&&window.SepianWake.onSpeak();}catch(e){}};"
            + "try{var play=HTMLMediaElement.prototype.play;"
            + "HTMLMediaElement.prototype.play=function(){ping();return play.apply(this,arguments);};"
            + "}catch(e){}"
            + "try{if(window.speechSynthesis&&speechSynthesis.speak){"
            + "var say=speechSynthesis.speak.bind(speechSynthesis);"
            + "speechSynthesis.speak=function(u){ping();return say(u);};"
            + "}}catch(e){}"
            + "var tries=0;"
            + "var timer=setInterval(function(){"
            + "try{var wm=window.SepianWakeMode;"
            + "if(wm&&wm.active&&wm.active()){clearInterval(timer);return;}"
            + "if(wm&&wm.start)wm.start();"
            + "}catch(e){}"
            + "if(++tries>20)clearInterval(timer);"
            + "},700);"
            + "}catch(e){}})();";

    // Injected into the Sepian page: a home background style that shows only
    // the live Adam stage (the Adam the owner speaks to) and the "Heard" box
    // above his head, full screen, in the launcher colors. The rest of the
    // page stays hidden until the Sepian dock button opens it.
    // window.SepianOwnerHome.set(on, colors) turns the style on or off.
    private static final String HOME_BG_JS =
            "(function(){try{"
            + "if(window.SepianOwnerHome)return;"
            + "var css=["
            + "'html.sepian-owner-bg,html.sepian-owner-bg body{height:100% !important;overflow:hidden !important;}',"
            + "'html.sepian-owner-bg body{margin:0 !important;background:linear-gradient(180deg,var(--sepian-bg,#0d1220),var(--sepian-bg2,#131d33)) !important;color:var(--sepian-text,#eef2ff) !important;}',"
            + "'html.sepian-owner-bg body>*:not(main.layout){display:none !important;}',"
            + "'html.sepian-owner-bg main.layout{display:block !important;position:fixed !important;inset:0 !important;margin:0 !important;padding:0 !important;max-width:none !important;overflow:hidden !important;background:transparent !important;}',"
            + "'html.sepian-owner-bg main.layout>*:not(.stage){display:none !important;}',"
            + "'html.sepian-owner-bg .stage{display:flex !important;flex-direction:column !important;align-items:center !important;position:fixed !important;inset:0 !important;margin:0 !important;padding:0 !important;border:0 !important;border-radius:0 !important;background:transparent !important;}',"
            + "'html.sepian-owner-bg .stage>*:not(.face-wrap){display:none !important;}',"
            + "'html.sepian-owner-bg .face-wrap{display:flex !important;flex-direction:column !important;align-items:center !important;justify-content:flex-start !important;gap:10px !important;width:100% !important;height:100% !important;padding:0 !important;box-sizing:border-box !important;}',"
            + "'html.sepian-owner-bg .face-wrap>*:not(#heard):not(.face-stage){display:none !important;}',"
            + "'html.sepian-owner-bg #heard{display:block !important;flex:0 0 auto !important;width:94% !important;max-width:640px !important;border-color:var(--sepian-line,#24314c) !important;border-left-color:var(--sepian-accent2,#7be0c3) !important;background:var(--sepian-bg2,#131d33) !important;color:var(--sepian-text,#eef2ff) !important;}',"
            + "'html.sepian-owner-bg #heard[hidden]{display:none !important;}',"
            + "'html.sepian-owner-bg #heard::after{background:var(--sepian-bg2,#131d33) !important;border-color:var(--sepian-line,#24314c) !important;}',"
            + "'html.sepian-owner-bg #heard .heard-who{color:var(--sepian-accent2,#7be0c3) !important;}',"
            + "'html.sepian-owner-bg .face-stage{position:relative !important;flex:1 1 auto !important;width:100% !important;min-height:0 !important;}',"
            + "'html.sepian-owner-bg .face-stack{position:absolute !important;inset:0 !important;width:100% !important;height:100% !important;max-width:none !important;aspect-ratio:auto !important;border-radius:0 !important;background:transparent !important;overflow:hidden !important;}',"
            + "'html.sepian-owner-bg .face-room,html.sepian-owner-bg .face-shade,html.sepian-owner-bg .face-scene,html.sepian-owner-bg .face-board,html.sepian-owner-bg .face-cast,html.sepian-owner-bg .face-teleport{display:none !important;}',"
            + "'html.sepian-owner-bg .face-layer,html.sepian-owner-bg .face-teleport{object-fit:cover !important;object-position:center bottom !important;}',"
            + "'html.sepian-owner-bg .face-layer{top:-6% !important;height:106% !important;}',"
            + "'@media (orientation:landscape){html.sepian-owner-bg .face-layer{object-fit:contain !important;object-position:center bottom !important;top:0 !important;height:100% !important;}}',"
            + "'html:not(.sepian-owner-bg) .layout{padding-left:6px !important;padding-right:6px !important;}',"
            + "'html:not(.sepian-owner-bg) .stage{padding:6px !important;}',"
            + "'html:not(.sepian-owner-bg) .face-stack{width:100% !important;}',"
            + "].join('');"
            + "var st=document.createElement('style');"
            + "st.id='sepian-owner-home-style';"
            + "st.textContent=css;"
            + "(document.head||document.documentElement).appendChild(st);"
            + "window.SepianOwnerHome={set:function(on,bg,bg2,line,accent,accent2,text){"
            + "var r=document.documentElement;"
            + "r.style.setProperty('--sepian-bg',bg||'#0d1220');"
            + "r.style.setProperty('--sepian-bg2',bg2||'#131d33');"
            + "r.style.setProperty('--sepian-line',line||'#24314c');"
            + "r.style.setProperty('--sepian-accent',accent||'#49a8ff');"
            + "r.style.setProperty('--sepian-accent2',accent2||'#7be0c3');"
            + "r.style.setProperty('--sepian-text',text||'#eef2ff');"
            + "if(on)r.classList.add('sepian-owner-bg');else r.classList.remove('sepian-owner-bg');"
            + "}};"
            + "}catch(e){}})();";
    private static final String OWNER_HOST = "ds.sepian6.com";
    private static final int FILE_CHOOSER_REQUEST = 2001;
    private static final int PERMISSION_REQUEST = 2002;
    private static final int HOME_ROLE_REQUEST = 2003;
    private static final int ADMIN_REQUEST = 2004;
    private static final int WAKE_PERM_REQUEST = 2005;
    private static final int LOCATION_PERM_REQUEST = 2006;
    private static final int SMS_PERM_REQUEST = 2007;
    private static final int DOCK_ROW_DP = 58;
    private boolean listeningPaused = false;
    private boolean wakePermissionAsked = false;
    private boolean locationPermissionAsked = false;
    private boolean locationUpdatesOn = false;
    private boolean smsPermissionAsked = false;
    // 1 s while Adam guides, 5 s the rest of the time.
    private long locationIntervalMs = 5000L;
    private volatile Location lastLocation;
    private static final int DOCK_WIDTH_DP = 74;

    private final LocationListener locationListener = new LocationListener() {
        @Override
        public void onLocationChanged(Location loc) {
            if (loc != null) lastLocation = loc;
        }

        @Override
        public void onStatusChanged(String provider, int status, Bundle extras) { }

        @Override
        public void onProviderEnabled(String provider) { }

        @Override
        public void onProviderDisabled(String provider) { }
    };

    // Read from /api/launcher while the owner site is open, so Adam's changes
    // reach the phone by itself. Local changes are sent back to the server.
    private static final String SYNC_JS =
            "(function(){try{"
            + "if(window.__sepianLauncherSync)return;"
            + "window.__sepianLauncherSync=true;"
            + "var last='';"
            + "function apply(cfg){var s=JSON.stringify(cfg);"
            + "if(s===last)return;last=s;"
            + "try{window.SepianOwner&&SepianOwner.apply(s);}catch(e){}}"
            + "function tick(){fetch('/api/launcher',{credentials:'same-origin',cache:'no-store'})"
            + ".then(function(r){return r.ok?r.json():null;})"
            + ".then(function(d){if(d&&d.ok&&d.config)apply(d.config);})"
            + ".catch(function(){});}"
            + "window.sepianOwnerLocalChange=function(cfg){"
            + "try{last=JSON.stringify(cfg);"
            + "fetch('/api/launcher',{method:'POST',"
            + "headers:{'Content-Type':'application/json'},credentials:'same-origin',"
            + "body:JSON.stringify({config:cfg})});}catch(e){}};"
            + "tick();setInterval(tick,3000);"
            + "}catch(e){}})();";

    // Send the phone's GPS fix to the owner site and collect directions
    // requests from Adam, so the maps app opens them by itself.
    private static final String NAV_JS =
            "(function(){try{"
            + "if(window.__sepianNavSync)return;"
            + "window.__sepianNavSync=true;"
            + "var lastLoc='',navBusy=false;"
            + "function sendLoc(){"
            + "try{"
            + "if(!window.SepianOwner||!SepianOwner.location)return;"
            + "var raw=SepianOwner.location();"
            + "var loc=null;"
            + "try{loc=JSON.parse(raw||'{}');}catch(e){loc=null;}"
            + "if(!loc||!loc.ok)return;"
            + "var key=loc.lat+','+loc.lon+','+Math.round(loc.time||0);"
            + "if(key===lastLoc)return;"
            + "lastLoc=key;"
            + "fetch('/api/location',{method:'POST',"
            + "headers:{'Content-Type':'application/json'},"
            + "credentials:'same-origin',body:JSON.stringify(loc)})"
            + ".catch(function(){});"
            + "}catch(e){}}"
            + "function checkNav(){"
            + "if(navBusy)return;"
            + "fetch('/api/navigation',{credentials:'same-origin',cache:'no-store'})"
            + ".then(function(r){return r.ok?r.json():null;})"
            + ".then(function(d){"
            + "if(!d||!d.ok||!d.navigation)return;"
            + "var req=d.navigation;"
            + "navBusy=true;"
            + "var ok=false;"
            + "try{"
            + "if(window.SepianOwner&&SepianOwner.navigate){"
            + "var res=JSON.parse(SepianOwner.navigate(JSON.stringify(req))||'{}');"
            + "ok=!!res.ok;}"
            + "}catch(e){ok=false;}"
            + "fetch('/api/navigation/ack',{method:'POST',"
            + "headers:{'Content-Type':'application/json'},"
            + "credentials:'same-origin',body:JSON.stringify({id:req.id,ok:ok})})"
            + ".then(function(){navBusy=false;},function(){navBusy=false;});"
            + "}).catch(function(){});"
            + "}"
            + "function tick(){sendLoc();checkNav();}"
            + "tick();setInterval(tick,3000);"
            + "}catch(e){}})();";

    // Send a text message through the phone's own SIM. The server queues a
    // text (Adam's PhonePlugin.text); this poller sends it with Android's
    // SMS service and reports the result back.
    private static final String SMS_JS =
            "(function(){try{"
            + "if(window.__sepianSmsSync)return;"
            + "window.__sepianSmsSync=true;"
            + "var busy=false;"
            + "function checkSms(){"
            + "if(busy)return;"
            + "fetch('/api/phone/sms',{credentials:'same-origin',cache:'no-store'})"
            + ".then(function(r){return r.ok?r.json():null;})"
            + ".then(function(d){"
            + "if(!d||!d.ok||!d.sms)return;"
            + "var req=d.sms;"
            + "busy=true;"
            + "var ok=false,err='';"
            + "try{"
            + "if(window.SepianOwner&&SepianOwner.sendSms){"
            + "var res=JSON.parse(SepianOwner.sendSms(String(req.to||''),String(req.body||''))||'{}');"
            + "ok=!!res.ok;err=String(res.error||'');"
            + "}else{err='sms bridge is missing';}"
            + "}catch(e){ok=false;err=String(e&&e.message||e);}"
            + "fetch('/api/phone/sms/ack',{method:'POST',"
            + "headers:{'Content-Type':'application/json'},"
            + "credentials:'same-origin',body:JSON.stringify({id:req.id,ok:ok,error:err})})"
            + ".then(function(){busy=false;},function(){busy=false;});"
            + "}).catch(function(){});"
            + "}"
            + "checkSms();setInterval(checkSms,2000);"
            + "}catch(e){}})();";

    private final Object configLock = new Object();
    private final List<ResolveInfo> drawerApps = new ArrayList<>();

    private JSONObject config;
    private LauncherLook.Palette pal;

    private FrameLayout root;
    private LinearLayout shell;
    private LinearLayout column;
    private LinearLayout statusStrip;
    private TextView stripClock;
    private TextView stripBattery;
    private WebView web;
    // Adam says the directions out loud on the phone when his own screen
    // cannot play his voice, and opens the maps app when there is no route.
    private TextToSpeech tts;
    private boolean ttsReady = false;
    // Adam's own navigation screen: a full-screen page on the route.
    private static final String GUIDE_URL = "https://ds.sepian6.com/nav";
    private FrameLayout guideWrap;
    private WebView guideWeb;
    private boolean guideOpen = false;
    private final OwnerBridge ownerBridge = new OwnerBridge();
    private AdamView adamView;
    private ProgressBar progress;
    private LinearLayout dockWrap;
    private LinearLayout appDrawer;
    private LinearLayout drawerGrid;
    private EditText drawerSearch;
    private TextView drawerStatus;
    private TextView drawerHomeBtn;
    private TextView drawerHomeNote;
    private boolean showingOffline = false;
    private boolean pageVisible = false;
    private boolean pageReady = false;
    private boolean drawerBuilt = false;
    private boolean drawerOpen = false;
    private String drawerQuery = "";

    private ValueCallback<Uri[]> fileCallback;
    private PermissionRequest pendingPermission;
    private final List<String> pendingPermissionNames = new ArrayList<>();
    private final List<String> pendingResources = new ArrayList<>();

    private final Handler handler = new Handler(Looper.getMainLooper());
    private final Runnable ticker = new Runnable() {
        public void run() {
            refreshStrip();
            refreshDrawerStatus();
            handler.postDelayed(this, 20000L);
        }
    };

    // ---- Owner login cookie ---------------------------------------------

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
            String all = CookieManager.getInstance().getCookie(OWNER_URL);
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
            getSharedPreferences(LauncherLook.PREFS, MODE_PRIVATE)
                    .edit()
                    .putString(OWNER_COOKIE_PREFS_KEY, keep.toString())
                    .apply();
        } catch (Exception ignored) { }
    }

    /** Put the saved owner login back before the page loads, so a fresh app
     *  start opens the page without asking for the password. */
    private void restoreOwnerCookie() {
        try {
            String saved = getSharedPreferences(LauncherLook.PREFS, MODE_PRIVATE)
                    .getString(OWNER_COOKIE_PREFS_KEY, "");
            if (saved == null || saved.isEmpty()) return;
            CookieManager manager = CookieManager.getInstance();
            for (String part : saved.split(";")) {
                String item = part.trim();
                int eq = item.indexOf('=');
                if (eq <= 0) continue;
                String name = item.substring(0, eq).trim();
                String value = item.substring(eq + 1).trim();
                if (!isOwnerCookieName(name) || !safeCookieValue(value)) continue;
                // SameSite=Lax: the page and its live connection (/ws) are on
                // the same site, and some WebViews do not send Strict cookies
                // on a WebSocket handshake.
                manager.setCookie(OWNER_URL, name + "=" + value
                        + "; Max-Age=" + OWNER_COOKIE_MAX_AGE
                        + "; Path=/; SameSite=Lax; Secure");
            }
            manager.flush();
        } catch (Exception ignored) { }
    }

    // ---- Setup ------------------------------------------------------------

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        config = LauncherLook.loadConfig(this);
        pal = LauncherLook.palette(config);
        startAdamVoice();

        root = new FrameLayout(this);
        root.setBackgroundColor(pal.bg);

        column = new LinearLayout(this);
        column.setOrientation(LinearLayout.VERTICAL);
        column.setBackgroundColor(Color.TRANSPARENT);

        statusStrip = buildStatusStrip();

        web = new WebView(this);
        web.setBackgroundColor(pal.bg);
        web.setOverScrollMode(View.OVER_SCROLL_NEVER);
        web.setVerticalScrollBarEnabled(false);
        web.setHorizontalScrollBarEnabled(false);
        web.setFocusable(true);
        web.setFocusableInTouchMode(true);

        CookieManager cookies = CookieManager.getInstance();
        cookies.setAcceptCookie(true);
        cookies.setAcceptThirdPartyCookies(web, false);
        restoreOwnerCookie();

        WebSettings settings = web.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setDatabaseEnabled(true);
        settings.setMediaPlaybackRequiresUserGesture(false);
        settings.setSupportZoom(false);
        settings.setBuiltInZoomControls(false);
        settings.setDisplayZoomControls(false);
        settings.setUseWideViewPort(true);
        settings.setLoadWithOverviewMode(true);
        settings.setTextZoom(100);
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(false);
        settings.setJavaScriptCanOpenWindowsAutomatically(false);
        settings.setSupportMultipleWindows(false);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);

        web.addJavascriptInterface(ownerBridge, "SepianOwner");
        web.addJavascriptInterface(new WakeBridge(), "SepianWake");

        progress = new ProgressBar(this);

        column.addView(statusStrip, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT));
        column.addView(web, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f));
        adamView = new AdamView(this);
        root.addView(adamView, new FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.MATCH_PARENT));
        // The dock runs down the left side; the page takes the rest.
        shell = new LinearLayout(this);
        shell.setOrientation(LinearLayout.HORIZONTAL);
        shell.setBackgroundColor(Color.TRANSPARENT);
        shell.addView(column, new LinearLayout.LayoutParams(
                0, LinearLayout.LayoutParams.MATCH_PARENT, 1f));
        root.addView(shell, new FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.MATCH_PARENT));
        root.addView(progress, new FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.WRAP_CONTENT,
                FrameLayout.LayoutParams.WRAP_CONTENT, Gravity.CENTER));

        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri uri = request.getUrl();
                String scheme = uri.getScheme();
                String host = uri.getHost();
                boolean webLink = "https".equalsIgnoreCase(scheme)
                        || "http".equalsIgnoreCase(scheme);
                if (webLink && host != null
                        && (host.equals(OWNER_HOST) || host.endsWith(".sepian6.com"))) {
                    return false;
                }
                try {
                    startActivity(new Intent(Intent.ACTION_VIEW, uri));
                } catch (Exception ignored) {
                    // Nothing on the device can open this link.
                }
                return true;
            }

            @Override
            public void onPageStarted(WebView view, String url, Bitmap favicon) {
                if (url != null && url.startsWith("https://")) showingOffline = false;
                if (isOwnerPage(url)) pageReady = false;
                progress.setVisibility(View.VISIBLE);
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                progress.setVisibility(View.GONE);
                rememberOwnerCookie();
                CookieManager.getInstance().flush();
                if (isOwnerPage(url)) {
                    pageReady = true;
                    installHomeBg();
                    armLauncherSync();
                    armNavigationSync();
                    armSmsSync();
                    armWakeMode();
                }
                updateHomeLayers();
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest request,
                                        WebResourceError error) {
                if (!request.isForMainFrame()) return;
                progress.setVisibility(View.GONE);
                String url = request.getUrl() == null ? "" : request.getUrl().toString();
                if (url.startsWith("https://") && !showingOffline) showOffline();
            }
        });

        // Downloads such as files, contact cards and exports. Server files
        // need the owner cookie, so the download is started by the app.
        web.setDownloadListener(new DownloadListener() {
            @Override
            public void onDownloadStart(String url, String userAgent,
                                        String contentDisposition, String mimeType,
                                        long contentLength) {
                if (url == null || url.isEmpty()) return;
                if (url.startsWith("blob:") || url.startsWith("data:")) {
                    savePageExport(url, mimeType, contentDisposition);
                } else {
                    startDownload(url, userAgent, contentDisposition, mimeType);
                }
            }
        });

        web.setWebChromeClient(new WebChromeClient() {
            @Override
            public void onProgressChanged(WebView view, int newProgress) {
                progress.setVisibility(newProgress >= 100 ? View.GONE : View.VISIBLE);
            }

            @Override
            public void onPermissionRequest(final PermissionRequest request) {
                handlePermissionRequest(request);
            }

            @Override
            public void onPermissionRequestCanceled(PermissionRequest request) {
                if (pendingPermission == request) {
                    pendingPermission = null;
                    pendingPermissionNames.clear();
                    pendingResources.clear();
                }
            }

            @Override
            public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> callback,
                                             FileChooserParams params) {
                if (fileCallback != null) fileCallback.onReceiveValue(null);
                fileCallback = callback;
                try {
                    startActivityForResult(params.createIntent(), FILE_CHOOSER_REQUEST);
                } catch (Exception e) {
                    fileCallback = null;
                    callback.onReceiveValue(null);
                    return false;
                }
                return true;
            }
        });

        setContentView(root);
        applyAll(false);
        if (hasInternet()) {
            showingOffline = false;
            web.loadUrl(OWNER_URL);
        } else {
            showOffline();
        }
        showHome();
        maybeRequestHomeRole();
    }

    private static boolean isOwnerPage(String url) {
        if (url == null) return false;
        String host = Uri.parse(url).getHost();
        return host != null && (host.equals("ds.sepian6.com") || host.endsWith(".sepian6.com"));
    }

    private boolean wakeModeOn() {
        return config == null || config.optBoolean("adam_wake", true);
    }

    /** Arm wake mode and the reply hook on the Sepian page. */
    private void armWakeMode() {
        if (web == null || !wakeModeOn()) return;
        web.postDelayed(new Runnable() {
            public void run() {
                if (web == null || !wakeModeOn()) return;
                try {
                    web.evaluateJavascript(WAKE_MODE_JS, null);
                } catch (Exception ignored) {
                    // The page is gone already.
                }
            }
        }, 400L);
    }

    /** Start wake mode on the page now (after a pause or a permission grant). */
    private void startPageWake() {
        if (web == null || !wakeModeOn()) return;
        web.postDelayed(new Runnable() {
            public void run() {
                if (web == null || !wakeModeOn()) return;
                try {
                    web.evaluateJavascript(
                            "(function(){try{var wm=window.SepianWakeMode;"
                            + "if(wm&&wm.active&&wm.active())return;"
                            + "if(wm&&wm.start)wm.start();}catch(e){}})();",
                            null);
                } catch (Exception ignored) {
                    // The page is gone already.
                }
            }
        }, 200L);
    }

    /** Stop wake mode on the page (the owner left the home screen). */
    private void stopPageWake() {
        if (web == null) return;
        try {
            web.evaluateJavascript(
                    "(function(){try{window.SepianWakeMode&&SepianWakeMode.stop();}"
                    + "catch(e){}})();", null);
        } catch (Exception ignored) {
            // The page is gone already.
        }
    }

    /** Turn the screen on to the Adam lock screen when Adam answers. */
    private void wakeScreen() {
        if (config != null && !config.optBoolean("adam_lock", true)) return;
        if (!wakeModeOn()) return;
        LockScreenService.postWake(this);
    }

    /** Add the settings poller to the owner site. */
    private void armLauncherSync() {
        if (web == null) return;
        web.postDelayed(new Runnable() {
            public void run() {
                if (web == null) return;
                try {
                    web.evaluateJavascript(SYNC_JS, null);
                } catch (Exception ignored) {
                    // The page is gone already.
                }
            }
        }, 300L);
    }

    /** Add the location and directions poller to the owner site. */
    private void armNavigationSync() {
        if (web == null) return;
        web.postDelayed(new Runnable() {
            public void run() {
                if (web == null) return;
                try {
                    web.evaluateJavascript(NAV_JS, null);
                } catch (Exception ignored) {
                    // The page is gone already.
                }
            }
        }, 350L);
    }

    /** Add the text-message poller to the owner site. */
    private void armSmsSync() {
        if (web == null) return;
        web.postDelayed(new Runnable() {
            public void run() {
                if (web == null) return;
                try {
                    web.evaluateJavascript(SMS_JS, null);
                } catch (Exception ignored) {
                    // The page is gone already.
                }
            }
        }, 375L);
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        closeAppDrawer();
        refreshStrip();
    }

    // ---- Settings ---------------------------------------------------------

    private void saveConfig() {
        synchronized (configLock) {
            LauncherLook.saveConfig(this, config);
        }
    }

    private GradientDrawable rounded(int color, int radiusDp) {
        GradientDrawable g = new GradientDrawable();
        g.setShape(GradientDrawable.RECTANGLE);
        g.setColor(color);
        g.setCornerRadius(dp(radiusDp));
        return g;
    }

    private int dp(float value) {
        return Math.round(value * getResources().getDisplayMetrics().density);
    }

    private int selectableBackground() {
        TypedValue out = new TypedValue();
        getTheme().resolveAttribute(android.R.attr.selectableItemBackground, out, true);
        return out.resourceId;
    }

    // ---- Apply the settings -----------------------------------------------

    private void applyAll(boolean save) {
        if (save) saveConfig();
        pal = LauncherLook.palette(config);
        applyOrientation();
        applyWindowStyle();
        if (root != null) root.setBackgroundColor(pal.bg);
        if (web != null) web.setBackgroundColor(pal.bg);
        styleStatusStrip();
        rebuildDock();
        rebuildDrawerIfBuilt();
        updateHomeLayers();
        if (shell != null) shell.setVisibility(View.VISIBLE);
        updateLockService();
        if (wakeModeOn()) {
            armWakeMode();
            startPageWake();
        } else {
            stopPageWake();
        }
        refreshStrip();
        refreshDrawerStatus();
        if (save) pushConfigToServer();
    }

    /** Send a local change to the server, so Adam sees the same settings. */
    private void pushConfigToServer() {
        if (web == null || config == null) return;
        try {
            final String json = config.toString();
            web.post(new Runnable() {
                public void run() {
                    if (web == null) return;
                    try {
                        web.evaluateJavascript(
                                "(function(){try{if(window.sepianOwnerLocalChange)"
                                + "window.sepianOwnerLocalChange(" + json + ");}"
                                + "catch(e){}})();", null);
                    } catch (Exception ignored) {
                        // The page is not ready; the next save tries again.
                    }
                }
            });
        } catch (Exception ignored) {
            // A failed push must not stop the local change.
        }
    }

    private void applyOrientation() {
        try {
            String o = config.optString("orientation", "auto");
            if ("portrait".equals(o)) {
                setRequestedOrientation(ActivityInfo.SCREEN_ORIENTATION_PORTRAIT);
            } else if ("landscape".equals(o)) {
                setRequestedOrientation(ActivityInfo.SCREEN_ORIENTATION_LANDSCAPE);
            } else {
                setRequestedOrientation(ActivityInfo.SCREEN_ORIENTATION_UNSPECIFIED);
            }
        } catch (Exception ignored) {
            // Keep the current rotation.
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
            if (config.optBoolean("fullscreen", true)) {
                hideSystemUi();
            } else {
                showSystemUi();
            }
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

    // ---- Status strip -----------------------------------------------------

    private LinearLayout buildStatusStrip() {
        statusStrip = new LinearLayout(this);
        statusStrip.setOrientation(LinearLayout.HORIZONTAL);
        statusStrip.setGravity(Gravity.CENTER_VERTICAL);
        statusStrip.setPadding(dp(18), dp(4), dp(18), dp(4));

        stripClock = new TextView(this);
        stripClock.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
        stripClock.setTypeface(Typeface.DEFAULT_BOLD);
        stripClock.setSingleLine(true);
        statusStrip.addView(stripClock, new LinearLayout.LayoutParams(
                0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f));

        stripBattery = new TextView(this);
        stripBattery.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
        stripBattery.setSingleLine(true);
        statusStrip.addView(stripBattery, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT,
                LinearLayout.LayoutParams.WRAP_CONTENT));
        styleStatusStrip();
        return statusStrip;
    }

    private void styleStatusStrip() {
        if (statusStrip == null) return;
        statusStrip.setBackgroundColor(pal.bg);
        if (stripClock != null) stripClock.setTextColor(pal.dim);
        if (stripBattery != null) stripBattery.setTextColor(pal.dim);
    }

    private void refreshStrip() {
        if (statusStrip == null) return;
        boolean show = pageVisible
                && (config == null || config.optBoolean("clock", true));
        statusStrip.setVisibility(show ? View.VISIBLE : View.GONE);
        if (!show) return;
        if (stripClock != null) {
            stripClock.setText(new SimpleDateFormat("h:mm a", Locale.getDefault())
                    .format(new Date()));
        }
        if (stripBattery != null) {
            int level = batteryPercent();
            stripBattery.setText(level >= 0 ? level + "%" : "");
        }
    }

    private int batteryPercent() {
        try {
            Intent battery = registerReceiver(null,
                    new android.content.IntentFilter(Intent.ACTION_BATTERY_CHANGED));
            if (battery == null) return -1;
            int level = battery.getIntExtra(android.os.BatteryManager.EXTRA_LEVEL, -1);
            int scale = battery.getIntExtra(android.os.BatteryManager.EXTRA_SCALE, -1);
            if (level < 0 || scale <= 0) return -1;
            return Math.round(level * 100f / scale);
        } catch (Exception e) {
            return -1;
        }
    }

    // ---- Dock -------------------------------------------------------------

    private int dockIcon(String id) {
        if ("home".equals(id)) return R.drawable.ic_dock_home;
        if ("owner".equals(id)) return R.drawable.ic_dock_owner;
        if ("apps".equals(id)) return R.drawable.ic_dock_apps;
        if ("browser".equals(id)) return R.drawable.ic_dock_browser;
        if ("market".equals(id)) return R.drawable.ic_dock_market;
        if ("tunes".equals(id)) return R.drawable.ic_dock_tunes;
        if ("vision".equals(id)) return R.drawable.ic_dock_vision;
        if ("write".equals(id)) return R.drawable.ic_dock_write;
        if ("phone".equals(id)) return R.drawable.ic_dock_phone;
        if ("messages".equals(id)) return R.drawable.ic_dock_messages;
        if ("messenger".equals(id)) return R.drawable.ic_dock_messenger;
        if ("gmail".equals(id)) return R.drawable.ic_dock_gmail;
        return R.drawable.ic_dock_settings;
    }

    private String dockLabel(String id) {
        for (int i = 0; i < LauncherLook.DOCK_ITEMS.length; i++) {
            if (LauncherLook.DOCK_ITEMS[i].equals(id)) return LauncherLook.DOCK_LABELS[i];
        }
        return id;
    }

    private void rebuildDock() {
        if (shell == null) return;
        if (dockWrap != null) {
            shell.removeView(dockWrap);
            dockWrap = null;
        }
        LinearLayout dock = buildDock();
        if (dock == null) return;
        dockWrap = dock;
        shell.addView(dockWrap, 0, new LinearLayout.LayoutParams(
                dp(DOCK_WIDTH_DP), LinearLayout.LayoutParams.MATCH_PARENT));
    }

    private LinearLayout buildDock() {
        JSONArray items = config == null ? null : config.optJSONArray("dock_items");
        if (items == null || items.length() == 0) return null;

        LinearLayout wrap = new LinearLayout(this);
        wrap.setOrientation(LinearLayout.VERTICAL);
        GradientDrawable bg = new GradientDrawable(GradientDrawable.Orientation.LEFT_RIGHT,
                new int[]{pal.dockTop, pal.dockBottom});
        bg.setCornerRadii(new float[]{0, 0, dp(22), dp(22), dp(22), dp(22), 0, 0});
        bg.setStroke(dp(1), pal.stroke);
        wrap.setBackground(bg);
        wrap.setElevation(dp(10));
        wrap.setPadding(dp(3), dp(6), dp(3), dp(6));

        LinearLayout row = new LinearLayout(this);
        row.setOrientation(LinearLayout.VERTICAL);
        row.setGravity(Gravity.CENTER_VERTICAL);

        for (int i = 0; i < items.length(); i++) {
            final String id = items.optString(i, "");
            if (!LauncherLook.validDockItem(id)) continue;
            row.addView(dockButton(id), new LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f));
        }
        wrap.addView(row, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.MATCH_PARENT));
        return wrap;
    }

    private LinearLayout dockButton(final String id) {
        LinearLayout item = new LinearLayout(this);
        item.setOrientation(LinearLayout.VERTICAL);
        item.setGravity(Gravity.CENTER);
        item.setClickable(true);
        item.setFocusable(true);
        item.setContentDescription(dockLabel(id));
        item.setBackgroundResource(selectableBackground());

        ImageView icon = new ImageView(this);
        icon.setImageResource(dockIcon(id));
        icon.setColorFilter(pal.icon);
        icon.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
        item.addView(icon, new LinearLayout.LayoutParams(dp(24), dp(24)));

        TextView text = new TextView(this);
        text.setText(dockLabel(id));
        text.setTextSize(TypedValue.COMPLEX_UNIT_SP, 10);
        text.setTextColor(pal.dim);
        text.setGravity(Gravity.CENTER);
        text.setSingleLine(true);
        text.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
        LinearLayout.LayoutParams textParams = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT,
                LinearLayout.LayoutParams.WRAP_CONTENT);
        textParams.topMargin = dp(3);
        item.addView(text, textParams);

        item.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) { handleDockItem(id); }
        });
        return item;
    }

    private void handleDockItem(String id) {
        if ("home".equals(id)) {
            showHome();
        } else if ("owner".equals(id)) {
            openOwnerPage();
        } else if ("apps".equals(id)) {
            toggleAppDrawer();
        } else if ("browser".equals(id)) {
            openBrowser();
        } else if ("market".equals(id)) {
            openMarket();
        } else if ("tunes".equals(id)) {
            openHomoPage(TunesActivity.class, "HoMo Tunes");
        } else if ("vision".equals(id)) {
            openHomoPage(VisionActivity.class, "HoMo Vision");
        } else if ("write".equals(id)) {
            openHomoPage(WriteActivity.class, "HoMo Write");
        } else {
            closeAppDrawer();
            openDockApp(id);
        }
    }

    /** Show the home screen with Adam behind the dock, or the owner page. */
    private void updateHomeLayers() {
        if (shell != null) shell.setVisibility(View.VISIBLE);
        boolean bgMode = liveBgOn() && !pageVisible;
        if (web != null) {
            web.setVisibility(pageVisible || bgMode ? View.VISIBLE : View.GONE);
            web.setOnTouchListener(bgMode ? bgTouch : null);
        }
        if (adamView != null) {
            adamView.setConfig(config);
            adamView.setVisibility(pageVisible || bgMode ? View.GONE : View.VISIBLE);
        }
        applyHomeBgMode(bgMode);
    }

    /** True when the live Sepian page can be the home screen background. */
    private boolean liveBgOn() {
        return config != null
                && config.optBoolean("bg_adam", true)
                && pageReady
                && !showingOffline
                && web != null
                && isOwnerPage(web.getUrl());
    }

    /** A touch on the live Adam background does nothing; the dock button opens Sepian. */
    private final View.OnTouchListener bgTouch = new View.OnTouchListener() {
        public boolean onTouch(View v, MotionEvent event) {
            return true;
        }
    };

    /** Add the home background style to the Sepian page. */
    private void installHomeBg() {
        if (web == null) return;
        try {
            web.evaluateJavascript(HOME_BG_JS, null);
        } catch (Exception ignored) {
            // The page is gone already.
        }
    }

    /** Show only the live Adam and the Heard box on the home screen. */
    private void applyHomeBgMode(boolean on) {
        if (web == null || !pageReady) return;
        try {
            String js = "window.SepianOwnerHome&&window.SepianOwnerHome.set("
                    + (on ? "true" : "false")
                    + "," + JSONObject.quote(hex(pal.bg))
                    + "," + JSONObject.quote(hex(pal.panel))
                    + "," + JSONObject.quote(hex(pal.stroke))
                    + "," + JSONObject.quote(hex(pal.accent))
                    + "," + JSONObject.quote(hex(pal.accent2))
                    + "," + JSONObject.quote(hex(pal.text)) + ");";
            web.evaluateJavascript(js, null);
        } catch (Exception ignored) {
            // The page is gone already.
        }
    }

    /** The home screen: the live Adam and the Heard box behind the dock. */
    private void showHome() {
        pageVisible = false;
        closeAppDrawer();
        updateHomeLayers();
        refreshStrip();
        if (adamView != null && adamView.getVisibility() == View.VISIBLE) adamView.greet();
    }

    /** Open the owner page over the Adam background. */
    private void openOwnerPage() {
        closeAppDrawer();
        pageVisible = true;
        updateHomeLayers();
        refreshStrip();
        if (web == null) return;
        if (!hasInternet()) {
            showOffline();
            return;
        }
        showingOffline = false;
        String url = web.getUrl();
        if (url == null || !isOwnerPage(url)) {
            web.loadUrl(OWNER_URL);
        }
    }

    /** Open the Android Phone, Messages or Settings app. */
    private void openDockApp(String which) {
        try {
            if ("phone".equals(which)) {
                startActivity(new Intent(Intent.ACTION_DIAL));
            } else if ("messages".equals(which)) {
                Intent messages = new Intent(Intent.ACTION_MAIN);
                messages.addCategory(Intent.CATEGORY_APP_MESSAGING);
                if (messages.resolveActivity(getPackageManager()) == null) {
                    messages = new Intent(Intent.ACTION_SENDTO, Uri.parse("smsto:"));
                }
                startActivity(messages);
            } else if ("messenger".equals(which)) {
                openKnownApp("com.facebook.orca", "https://www.messenger.com/");
            } else if ("gmail".equals(which)) {
                openKnownApp("com.google.android.gm", "mailto:");
            } else if ("settings".equals(which)) {
                startActivity(new Intent(Settings.ACTION_SETTINGS));
            }
        } catch (Exception e) {
            String name = "phone".equals(which) ? "Phone"
                    : "messages".equals(which) ? "Messages"
                    : "messenger".equals(which) ? "Messenger"
                    : "gmail".equals(which) ? "Gmail" : "Settings";
            Toast.makeText(this, "No " + name + " app found.", Toast.LENGTH_SHORT).show();
        }
    }

    /** Open HoMo Phone Browser, the Browser button on the dock. */
    private void openBrowser() {
        closeAppDrawer();
        try {
            startActivity(new Intent(this, BrowserActivity.class));
        } catch (Exception e) {
            Toast.makeText(this, "Could not open HoMo Phone Browser.",
                    Toast.LENGTH_SHORT).show();
        }
    }

    /** Open HoMo Market, the Market button on the dock. */
    private void openMarket() {
        closeAppDrawer();
        try {
            startActivity(new Intent(this, MarketActivity.class));
        } catch (Exception e) {
            Toast.makeText(this, "Could not open HoMo Market.",
                    Toast.LENGTH_SHORT).show();
        }
    }

    /** Open HoMo Tunes, HoMo Vision or HoMo Write. */
    private void openHomoPage(Class<?> page, String name) {
        closeAppDrawer();
        try {
            startActivity(new Intent(this, page));
        } catch (Exception e) {
            Toast.makeText(this, "Could not open " + name + ".",
                    Toast.LENGTH_SHORT).show();
        }
    }

    /** Open an app by package name, or its web page if it is not installed. */
    private void openKnownApp(String packageName, String fallbackUri) {
        Intent launch = getPackageManager().getLaunchIntentForPackage(packageName);
        if (launch != null) {
            launch.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            startActivity(launch);
            return;
        }
        startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(fallbackUri)));
    }

    // ---- Lock screen ------------------------------------------------------

    /**
     * Lock the phone with the real Android lock screen. If HoMo Phone is not
     * a device admin yet, Android asks the owner once to allow it. Then the
     * custom Adam lock screen (LockActivity) shows over the lock screen.
     */
    private void lockPhone() {
        closeAppDrawer();
        try {
            DevicePolicyManager dpm = (DevicePolicyManager) getSystemService(
                    Context.DEVICE_POLICY_SERVICE);
            ComponentName admin = new ComponentName(this, OwnerAdminReceiver.class);
            if (dpm == null) {
                Toast.makeText(this, "Could not lock the phone.",
                        Toast.LENGTH_SHORT).show();
                return;
            }
            if (dpm.isAdminActive(admin)) {
                updateLockService();
                dpm.lockNow();
                LockScreenService.requestLockScreen(this);
                return;
            }
            Intent add = new Intent(DevicePolicyManager.ACTION_ADD_DEVICE_ADMIN);
            add.putExtra(DevicePolicyManager.EXTRA_DEVICE_ADMIN, admin);
            add.putExtra(DevicePolicyManager.EXTRA_ADD_EXPLANATION,
                    "HoMo Phone needs this to turn the screen off and lock "
                    + "the phone. It cannot erase anything.");
            startActivityForResult(add, ADMIN_REQUEST);
        } catch (Exception e) {
            Toast.makeText(this, "Could not lock the phone.",
                    Toast.LENGTH_SHORT).show();
        }
    }

    /** Start or stop the service that shows the Adam lock screen and listens. */
    private void updateLockService() {
        boolean lockOn = config == null || config.optBoolean("adam_lock", true);
        boolean wakeOn = config == null || config.optBoolean("adam_wake", true);
        boolean on = lockOn || wakeOn;
        try {
            if (on) {
                LockScreenService.start(this);
            } else {
                LockScreenService.cancelWake(this);
                stopService(new Intent(this, LockScreenService.class));
            }
        } catch (Exception ignored) {
            // The setting is saved; the next app start tries again.
        }
    }

    private boolean canUseFullScreenIntent() {
        try {
            if (Build.VERSION.SDK_INT >= 34) {
                NotificationManager manager = (NotificationManager) getSystemService(
                        Context.NOTIFICATION_SERVICE);
                return manager == null || manager.canUseFullScreenIntent();
            }
        } catch (Exception ignored) {
            // Treat as allowed; this test only drives the settings button.
        }
        return true;
    }

    private void openFullScreenIntentSettings() {
        try {
            Intent intent = new Intent(
                    "android.settings.MANAGE_APP_USE_FULL_SCREEN_INTENT",
                    Uri.parse("package:" + getPackageName()));
            startActivity(intent);
        } catch (Exception e) {
            Toast.makeText(this, "Open Settings, then Apps, then HoMo Phone, "
                    + "then Full-screen notifications.", Toast.LENGTH_LONG).show();
        }
    }

    /** Ask once per app start for the permissions wake mode needs. */
    private void askWakePermissions() {
        try {
            if (!wakeModeOn() || wakePermissionAsked) return;
            wakePermissionAsked = true;
            if (Build.VERSION.SDK_INT >= 33
                    && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS)
                    != PackageManager.PERMISSION_GRANTED) {
                requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS},
                        WAKE_PERM_REQUEST);
            }
            if (Build.VERSION.SDK_INT >= 34 && !canUseFullScreenIntent()) {
                Toast.makeText(this, "Allow full-screen notifications so Adam "
                        + "can wake the screen.", Toast.LENGTH_LONG).show();
                openFullScreenIntentSettings();
            }
        } catch (Exception ignored) {
            // Wake mode still works when the screen is already on.
        }
    }

    private boolean canDrawOverlays() {
        try {
            return Settings.canDrawOverlays(this);
        } catch (Exception e) {
            return false;
        }
    }

    /** Open Android's "Display over other apps" page for HoMo Phone. */
    private void openOverlaySettings() {
        try {
            Intent intent = new Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION,
                    Uri.parse("package:" + getPackageName()));
            startActivity(intent);
            return;
        } catch (Exception ignored) {
            // Fall back to the full list.
        }
        try {
            startActivity(new Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION));
        } catch (Exception e) {
            Toast.makeText(this,
                    "Open Settings, then Apps, then HoMo Phone, then "
                    + "Display over other apps.",
                    Toast.LENGTH_LONG).show();
        }
    }

    // ---- App drawer and owner panel ---------------------------------------

    private void installDrawer(LinearLayout d) {
        FrameLayout.LayoutParams lp = new FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.MATCH_PARENT);
        boolean docked = dockWrap != null;
        lp.leftMargin = dp(docked ? DOCK_WIDTH_DP + 14 : 8);
        lp.bottomMargin = dp(8);
        root.addView(d, lp);
    }

    private void toggleAppDrawer() {
        if (drawerOpen) {
            closeAppDrawer();
            return;
        }
        if (!drawerBuilt || appDrawer == null) {
            drawerBuilt = true;
            drawerQuery = "";
            if (appDrawer != null) root.removeView(appDrawer);
            appDrawer = buildDrawer();
            installDrawer(appDrawer);
        }
        if (drawerGrid != null) {
            populateAppDrawer();
            renderAppDrawer();
        }
        refreshDrawerStatus();
        drawerOpen = true;
        appDrawer.setAlpha(0f);
        appDrawer.setTranslationY(dp(18));
        appDrawer.setVisibility(View.VISIBLE);
        appDrawer.animate().alpha(1f).translationY(0f).setDuration(180).start();
    }

    private void closeAppDrawer() {
        drawerOpen = false;
        if (appDrawer != null) {
            appDrawer.animate().cancel();
            appDrawer.setVisibility(View.GONE);
            appDrawer.setAlpha(1f);
            appDrawer.setTranslationY(0f);
        }
    }

    /** Build the drawer again after a color or dock change while it is open. */
    private void rebuildDrawerIfBuilt() {
        if (!drawerBuilt || appDrawer == null) return;
        String keep = drawerSearch == null ? "" : drawerSearch.getText().toString();
        boolean open = drawerOpen;
        root.removeView(appDrawer);
        appDrawer = buildDrawer();
        installDrawer(appDrawer);
        if (drawerSearch != null && !keep.isEmpty()) drawerSearch.setText(keep);
        if (open) {
            appDrawer.setVisibility(View.VISIBLE);
            appDrawer.setAlpha(1f);
            populateAppDrawer();
            renderAppDrawer();
        } else {
            appDrawer.setVisibility(View.GONE);
        }
    }

    private LinearLayout buildDrawer() {
        final LinearLayout drawer = new LinearLayout(this);
        drawer.setOrientation(LinearLayout.VERTICAL);
        GradientDrawable bg = new GradientDrawable(GradientDrawable.Orientation.TOP_BOTTOM,
                new int[]{pal.panel, pal.bg});
        drawer.setBackground(bg);
        drawer.setClickable(true);
        drawer.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) { closeAppDrawer(); }
        });

        LinearLayout header = new LinearLayout(this);
        header.setOrientation(LinearLayout.HORIZONTAL);
        header.setGravity(Gravity.CENTER_VERTICAL);
        header.setPadding(dp(18), dp(12), dp(8), dp(6));
        header.setClickable(true);

        ImageView brandLogo = new ImageView(this);
        brandLogo.setImageResource(R.mipmap.ic_launcher);
        brandLogo.setScaleType(ImageView.ScaleType.FIT_CENTER);
        LinearLayout.LayoutParams logoParams = new LinearLayout.LayoutParams(dp(26), dp(26));
        logoParams.rightMargin = dp(8);
        header.addView(brandLogo, logoParams);

        TextView title = new TextView(this);
        title.setText("HoMo Phone");
        title.setTextSize(TypedValue.COMPLEX_UNIT_SP, 20);
        title.setTextColor(0xFF5EDAFC);
        title.setTypeface(Typeface.DEFAULT_BOLD);
        header.addView(title);

        header.addView(new View(this), new LinearLayout.LayoutParams(0, 1, 1f));

        drawerStatus = new TextView(this);
        drawerStatus.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
        drawerStatus.setTextColor(pal.dim);
        drawerStatus.setSingleLine(true);
        header.addView(drawerStatus);

        TextView close = new TextView(this);
        close.setText("Close");
        close.setTextSize(TypedValue.COMPLEX_UNIT_SP, 14);
        close.setTextColor(pal.text);
        close.setPadding(dp(12), dp(8), dp(12), dp(8));
        close.setClickable(true);
        close.setFocusable(true);
        close.setBackgroundResource(selectableBackground());
        close.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) { closeAppDrawer(); }
        });
        header.addView(close);
        drawer.addView(header, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT));

        drawerSearch = new EditText(this);
        drawerSearch.setHint("Search apps");
        drawerSearch.setSingleLine(true);
        drawerSearch.setInputType(InputType.TYPE_CLASS_TEXT);
        drawerSearch.setTextSize(TypedValue.COMPLEX_UNIT_SP, 15);
        drawerSearch.setTextColor(pal.text);
        drawerSearch.setHintTextColor(pal.dim);
        GradientDrawable searchBox = rounded(LauncherLook.blend(pal.panel, pal.text, 0.05f), 14);
        searchBox.setStroke(dp(1), pal.stroke);
        drawerSearch.setBackground(searchBox);
        drawerSearch.setPadding(dp(14), dp(10), dp(14), dp(10));
        if (!drawerQuery.isEmpty()) drawerSearch.setText(drawerQuery);
        drawerSearch.addTextChangedListener(new TextWatcher() {
            public void beforeTextChanged(CharSequence s, int start, int count, int after) {}
            public void onTextChanged(CharSequence s, int start, int before, int count) {
                drawerQuery = s == null ? "" : s.toString().trim().toLowerCase(Locale.ROOT);
                renderAppDrawer();
            }
            public void afterTextChanged(Editable s) {}
        });
        LinearLayout searchWrap = new LinearLayout(this);
        searchWrap.setOrientation(LinearLayout.VERTICAL);
        searchWrap.setPadding(dp(14), dp(2), dp(14), dp(10));
        searchWrap.setClickable(true);
        searchWrap.addView(drawerSearch, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT));
        drawer.addView(searchWrap, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT));

        TextView lockBtn = outlineButton("Lock screen", new View.OnClickListener() {
            public void onClick(View v) { lockPhone(); }
        });
        LinearLayout lockWrap = new LinearLayout(this);
        lockWrap.setOrientation(LinearLayout.VERTICAL);
        lockWrap.setPadding(dp(14), dp(0), dp(14), dp(10));
        lockWrap.addView(lockBtn, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT));
        drawer.addView(lockWrap, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT));

        ScrollView scroll = new ScrollView(this);
        scroll.setFillViewport(true);
        LinearLayout content = new LinearLayout(this);
        content.setOrientation(LinearLayout.VERTICAL);

        TextView appsLabel = new TextView(this);
        appsLabel.setText("All apps");
        appsLabel.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13);
        appsLabel.setTextColor(pal.dim);
        appsLabel.setPadding(dp(20), dp(6), dp(20), dp(2));
        content.addView(appsLabel, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT));

        drawerGrid = new LinearLayout(this);
        drawerGrid.setOrientation(LinearLayout.VERTICAL);
        drawerGrid.setPadding(dp(8), dp(2), dp(8), dp(12));
        drawerGrid.setClickable(true);
        drawerGrid.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) { closeAppDrawer(); }
        });
        content.addView(drawerGrid, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT));

        // The settings panel sits after the app list, not before it.
        LinearLayout.LayoutParams panelParams = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT);
        panelParams.leftMargin = dp(14);
        panelParams.rightMargin = dp(14);
        panelParams.topMargin = dp(4);
        panelParams.bottomMargin = dp(24);
        content.addView(buildOwnerPanel(), panelParams);

        scroll.addView(content, new ScrollView.LayoutParams(
                ScrollView.LayoutParams.MATCH_PARENT,
                ScrollView.LayoutParams.WRAP_CONTENT));
        drawer.addView(scroll, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f));
        return drawer;
    }

    /** The owner controls: screen setup, what is on screen, and colors. */
    private LinearLayout buildOwnerPanel() {
        LinearLayout panel = new LinearLayout(this);
        panel.setOrientation(LinearLayout.VERTICAL);
        GradientDrawable panelBg = rounded(pal.panel, 16);
        panelBg.setStroke(dp(1), pal.stroke);
        panel.setBackground(panelBg);
        panel.setPadding(dp(14), dp(10), dp(14), dp(12));
        panel.setClickable(true);

        // -- Screen setup --
        addSectionLabel(panel, "Screen setup");
        addSmallLabel(panel, "Rotation");
        LinearLayout rotRow = new LinearLayout(this);
        rotRow.setOrientation(LinearLayout.HORIZONTAL);
        final String currentOrientation = config.optString("orientation", "auto");
        for (int i = 0; i < LauncherLook.ORIENTATIONS.length; i++) {
            final String value = LauncherLook.ORIENTATIONS[i];
            TextView pill = choicePill(LauncherLook.ORIENTATION_LABELS[i],
                    value.equals(currentOrientation), 12);
            pill.setOnClickListener(new View.OnClickListener() {
                public void onClick(View v) {
                    setConfig("orientation", value);
                }
            });
            LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                    0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f);
            if (i > 0) lp.leftMargin = dp(6);
            rotRow.addView(pill, lp);
        }
        panel.addView(rotRow, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT));

        panel.addView(ownerSwitch("Full screen", "fullscreen",
                config.optBoolean("fullscreen", true)));
        panel.addView(ownerSwitch("Keep the screen on", "keep_awake",
                config.optBoolean("keep_awake", true)));
        panel.addView(ownerSwitch("Clock and battery", "clock",
                config.optBoolean("clock", true)));

        boolean home = isDefaultHome();
        drawerHomeBtn = outlineButton("Make HoMo Phone the home screen",
                new View.OnClickListener() {
            public void onClick(View v) { requestHomeRole(); }
        });
        LinearLayout.LayoutParams homeParams = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT);
        homeParams.topMargin = dp(8);
        drawerHomeBtn.setVisibility(home ? View.GONE : View.VISIBLE);
        panel.addView(drawerHomeBtn, homeParams);

        drawerHomeNote = new TextView(this);
        drawerHomeNote.setText("HoMo Phone is your home screen.");
        drawerHomeNote.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13);
        drawerHomeNote.setTextColor(pal.accent2);
        drawerHomeNote.setVisibility(home ? View.VISIBLE : View.GONE);
        LinearLayout.LayoutParams noteParams = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT);
        noteParams.topMargin = dp(8);
        panel.addView(drawerHomeNote, noteParams);

        // -- What is on screen --
        LinearLayout.LayoutParams sectionGap = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT);
        sectionGap.topMargin = dp(10);
        LinearLayout screenBox = new LinearLayout(this);
        screenBox.setOrientation(LinearLayout.VERTICAL);
        addSectionLabel(screenBox, "What is on screen");
        addChips(screenBox, LauncherLook.DOCK_LABELS, dockSelectedFlags(), 13,
                new ChipClick() {
                    public void onChip(int index) {
                        toggleDockItem(LauncherLook.DOCK_ITEMS[index]);
                    }
                });
        panel.addView(screenBox, sectionGap);

        // -- Colors --
        LinearLayout colorsBox = new LinearLayout(this);
        colorsBox.setOrientation(LinearLayout.VERTICAL);
        addSectionLabel(colorsBox, "Colors");
        final String currentTheme = config.optString("theme", "midnight");
        LinearLayout themeRow1 = new LinearLayout(this);
        themeRow1.setOrientation(LinearLayout.HORIZONTAL);
        LinearLayout themeRow2 = new LinearLayout(this);
        themeRow2.setOrientation(LinearLayout.HORIZONTAL);
        for (int i = 0; i < LauncherLook.THEMES.length; i++) {
            final String value = LauncherLook.THEMES[i];
            LauncherLook.Palette tp = LauncherLook.paletteForTheme(value);
            boolean selected = value.equals(currentTheme);
            TextView pill = themePill(LauncherLook.THEME_LABELS[i], tp, selected);
            pill.setOnClickListener(new View.OnClickListener() {
                public void onClick(View v) {
                    chooseTheme(value);
                }
            });
            LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                    0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f);
            if (i % 3 != 0) lp.leftMargin = dp(6);
            if (i < 3) {
                lp.topMargin = dp(6);
                themeRow1.addView(pill, lp);
            } else {
                themeRow2.addView(pill, lp);
            }
        }
        themeRow2.addView(new View(this), new LinearLayout.LayoutParams(0, 1, 1f));
        LinearLayout.LayoutParams row2Params = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT);
        row2Params.topMargin = dp(6);
        colorsBox.addView(themeRow1, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT));
        colorsBox.addView(themeRow2, row2Params);
        panel.addView(colorsBox, sectionGap);

        // -- Adam background: the live Sepian Adam --
        LinearLayout bgBox = new LinearLayout(this);
        bgBox.setOrientation(LinearLayout.VERTICAL);
        addSectionLabel(bgBox, "Adam background");
        bgBox.addView(ownerSwitch("Show Adam behind the home screen", "bg_adam",
                config.optBoolean("bg_adam", true)));
        addSmallLabel(bgBox, "This is the live Sepian Adam you speak to. Your last message shows above his head. Use the Sepian dock button to open Sepian.");
        panel.addView(bgBox, sectionGap);

        // -- Adam lock screen --
        LinearLayout lockBox = new LinearLayout(this);
        lockBox.setOrientation(LinearLayout.VERTICAL);
        addSectionLabel(lockBox, "Lock screen");
        lockBox.addView(ownerSwitch("Use the Adam lock screen", "adam_lock",
                config.optBoolean("adam_lock", true)));
        addSmallLabel(lockBox, "When you say Adam with the screen off, the "
                + "screen turns on to the Adam lock screen with the clock and "
                + "date. The lock screen does not open by itself when the "
                + "screen turns off. Hold the screen to unlock. Use Lock "
                + "screen in the Apps drawer to lock the phone with this "
                + "screen.");
        boolean overlayOk = canDrawOverlays();
        TextView overlayBtn = outlineButton(
                overlayOk ? "Adam can show over the lock screen"
                        : "Allow Adam to show over the lock screen",
                new View.OnClickListener() {
                    public void onClick(View v) { openOverlaySettings(); }
                });
        LinearLayout.LayoutParams overlayParams = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT);
        overlayParams.topMargin = dp(8);
        lockBox.addView(overlayBtn, overlayParams);
        lockBox.addView(ownerSwitch("Wake mode (listen for Adam with the screen off)",
                "adam_wake", config.optBoolean("adam_wake", true)));
        addSmallLabel(lockBox, "HoMo Phone starts in wake mode, not Conversation mode. "
                + "It listens for \"Adam\" while the screen is off. When Adam answers, "
                + "the screen turns on to this lock screen and he speaks here. "
                + "Say \"Adam\" and your question, for example: "
                + "\"Adam, what time is it?\"");
        if (Build.VERSION.SDK_INT >= 34 && !canUseFullScreenIntent()) {
            TextView fsBtn = outlineButton("Allow Adam to wake the screen",
                    new View.OnClickListener() {
                        public void onClick(View v) { openFullScreenIntentSettings(); }
                    });
            lockBox.addView(fsBtn, overlayParams);
        }
        panel.addView(lockBox, sectionGap);

        // -- Lock screen wallpaper --
        LinearLayout wallBox = new LinearLayout(this);
        wallBox.setOrientation(LinearLayout.VERTICAL);
        addSectionLabel(wallBox, "Lock screen wallpaper");
        addSmallLabel(wallBox, "Adam's look");
        addChips(wallBox, LauncherLook.MOOD_LABELS,
                selectedFlags(LauncherLook.MOODS, config.optString("wp_mood", "calm")), 13,
                new ChipClick() {
                    public void onChip(int index) {
                        setConfig("wp_mood", LauncherLook.MOODS[index]);
                    }
                });
        addSmallLabel(wallBox, "Motion");
        addChips(wallBox, LauncherLook.MOTION_LABELS,
                selectedFlags(LauncherLook.MOTIONS, config.optString("wp_motion", "calm")), 13,
                new ChipClick() {
                    public void onChip(int index) {
                        setConfig("wp_motion", LauncherLook.MOTIONS[index]);
                    }
                });
        TextView wallBtn = outlineButton("Set Adam as the lock screen wallpaper",
                new View.OnClickListener() {
            public void onClick(View v) { setLiveWallpaper(); }
        });
        LinearLayout.LayoutParams wallBtnParams = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT);
        wallBtnParams.topMargin = dp(8);
        wallBox.addView(wallBtn, wallBtnParams);
        panel.addView(wallBox, sectionGap);
        return panel;
    }

    /** Open Android's live wallpaper preview for Adam's wallpaper. */
    private void setLiveWallpaper() {
        try {
            Intent intent = new Intent(WallpaperManager.ACTION_CHANGE_LIVE_WALLPAPER);
            intent.putExtra(WallpaperManager.EXTRA_LIVE_WALLPAPER_COMPONENT,
                    new android.content.ComponentName(this, AdamWallpaperService.class));
            startActivity(intent);
            return;
        } catch (Exception ignored) {
            // Fall back to the full live wallpaper list.
        }
        try {
            startActivity(new Intent(WallpaperManager.ACTION_LIVE_WALLPAPER_CHOOSER));
        } catch (Exception e) {
            Toast.makeText(this,
                    "Open Settings, then Wallpaper, then Live wallpaper.",
                    Toast.LENGTH_LONG).show();
        }
    }

    private interface ChipClick {
        void onChip(int index);
    }

    private static boolean[] selectedFlags(String[] values, String current) {
        boolean[] flags = new boolean[values.length];
        for (int i = 0; i < values.length; i++) flags[i] = values[i].equals(current);
        return flags;
    }

    private boolean[] dockSelectedFlags() {
        boolean[] flags = new boolean[LauncherLook.DOCK_ITEMS.length];
        JSONArray items = config.optJSONArray("dock_items");
        if (items == null) return flags;
        for (int i = 0; i < items.length(); i++) {
            String item = items.optString(i, "");
            for (int j = 0; j < LauncherLook.DOCK_ITEMS.length; j++) {
                if (LauncherLook.DOCK_ITEMS[j].equals(item)) flags[j] = true;
            }
        }
        return flags;
    }

    /** Lay chips in rows of three, under a section title. */
    private void addChips(LinearLayout parent, String[] labels, boolean[] selected,
                          int textSizeSp, final ChipClick click) {
        LinearLayout row = null;
        for (int i = 0; i < labels.length; i++) {
            if (i % 3 == 0) {
                row = new LinearLayout(this);
                row.setOrientation(LinearLayout.HORIZONTAL);
                LinearLayout.LayoutParams rowParams = new LinearLayout.LayoutParams(
                        LinearLayout.LayoutParams.MATCH_PARENT,
                        LinearLayout.LayoutParams.WRAP_CONTENT);
                rowParams.topMargin = dp(4);
                parent.addView(row, rowParams);
            }
            final int index = i;
            TextView pill = choicePill(labels[i], selected != null && selected[i], textSizeSp);
            pill.setOnClickListener(new View.OnClickListener() {
                public void onClick(View v) { click.onChip(index); }
            });
            LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                    0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f);
            if (i % 3 != 0) lp.leftMargin = dp(6);
            row.addView(pill, lp);
        }
        // Keep the last row's chips the same width as a full row.
        if (row != null) {
            int filler = 3 - (labels.length % 3);
            if (filler < 3) {
                for (int i = 0; i < filler; i++) {
                    row.addView(new View(this), new LinearLayout.LayoutParams(
                            0, 1, 1f));
                }
            }
        }
    }

    private void addSectionLabel(LinearLayout parent, String text) {
        TextView label = new TextView(this);
        label.setText(text.toUpperCase(Locale.getDefault()));
        label.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11);
        label.setTypeface(Typeface.DEFAULT_BOLD);
        label.setTextColor(pal.accent2);
        label.setLetterSpacing(0.08f);
        label.setPadding(0, dp(2), 0, dp(4));
        parent.addView(label, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT));
    }

    private void addSmallLabel(LinearLayout parent, String text) {
        TextView label = new TextView(this);
        label.setText(text);
        label.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13);
        label.setTextColor(pal.text);
        label.setPadding(0, dp(2), 0, dp(4));
        parent.addView(label, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT));
    }

    private TextView choicePill(String label, boolean selected, int textSizeSp) {
        TextView b = new TextView(this);
        b.setText(label);
        b.setTextSize(TypedValue.COMPLEX_UNIT_SP, textSizeSp);
        b.setTypeface(Typeface.DEFAULT_BOLD);
        b.setGravity(Gravity.CENTER);
        b.setSingleLine(true);
        b.setClickable(true);
        b.setFocusable(true);
        b.setPadding(dp(8), dp(8), dp(8), dp(8));
        if (selected) {
            b.setTextColor(pal.onAccent);
            GradientDrawable bg = new GradientDrawable(
                    GradientDrawable.Orientation.TL_BR,
                    new int[]{pal.accent, pal.accent2});
            bg.setCornerRadius(dp(12));
            b.setBackground(bg);
        } else {
            b.setTextColor(pal.text);
            GradientDrawable bg = rounded(LauncherLook.blend(pal.panel, pal.text, 0.06f), 12);
            bg.setStroke(dp(1), pal.stroke);
            b.setBackground(bg);
        }
        return b;
    }

    private TextView themePill(String label, LauncherLook.Palette themePal, boolean selected) {
        TextView b = new TextView(this);
        b.setText(label);
        b.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
        b.setTypeface(Typeface.DEFAULT_BOLD);
        b.setGravity(Gravity.CENTER);
        b.setSingleLine(true);
        b.setClickable(true);
        b.setFocusable(true);
        b.setPadding(dp(8), dp(8), dp(8), dp(8));
        b.setTextColor(themePal.text);
        GradientDrawable bg = new GradientDrawable(
                GradientDrawable.Orientation.TL_BR,
                new int[]{LauncherLook.blend(themePal.bg, themePal.accent, selected ? 0.55f : 0.22f),
                        LauncherLook.blend(themePal.bg, themePal.accent2, selected ? 0.55f : 0.22f)});
        bg.setCornerRadius(dp(12));
        bg.setStroke(dp(selected ? 2 : 1),
                selected ? themePal.accent : pal.stroke);
        b.setBackground(bg);
        return b;
    }

    private TextView outlineButton(String label, View.OnClickListener click) {
        TextView b = new TextView(this);
        b.setText(label);
        b.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13);
        b.setTypeface(Typeface.DEFAULT_BOLD);
        b.setGravity(Gravity.CENTER);
        b.setSingleLine(true);
        b.setClickable(true);
        b.setFocusable(true);
        b.setPadding(dp(14), dp(10), dp(14), dp(10));
        b.setTextColor(pal.text);
        GradientDrawable bg = rounded(LauncherLook.blend(pal.panel, pal.text, 0.06f), 12);
        bg.setStroke(dp(1), pal.stroke);
        b.setBackground(bg);
        b.setOnClickListener(click);
        return b;
    }

    private Switch ownerSwitch(String label, final String key, boolean checked) {
        Switch s = new Switch(this);
        s.setText(label);
        s.setTextSize(TypedValue.COMPLEX_UNIT_SP, 14);
        s.setTextColor(pal.text);
        s.setChecked(checked);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT);
        lp.topMargin = dp(4);
        s.setLayoutParams(lp);
        s.setOnCheckedChangeListener(new CompoundButton.OnCheckedChangeListener() {
            public void onCheckedChanged(CompoundButton button, boolean on) {
                setConfig(key, on);
            }
        });
        return s;
    }

    /** Change one setting from the panel and apply it at once. */
    private void setConfig(String key, Object value) {
        try {
            config.put(key, value);
        } catch (Exception ignored) {
            return;
        }
        applyAll(true);
    }

    private void chooseTheme(String theme) {
        try {
            config.put("theme", theme);
            config.put("bg", "");
            config.put("dock_color", "");
            config.put("accent", "");
            config.put("text", "");
        } catch (Exception ignored) {
            return;
        }
        applyAll(true);
    }

    private void toggleDockItem(String item) {
        JSONArray current = config.optJSONArray("dock_items");
        List<String> items = new ArrayList<>();
        if (current != null) {
            for (int i = 0; i < current.length(); i++) {
                String value = current.optString(i, "");
                if (LauncherLook.validDockItem(value) && !items.contains(value)) items.add(value);
            }
        }
        if (items.contains(item)) {
            if (items.size() == 1) {
                Toast.makeText(this, "Keep at least one dock button.",
                        Toast.LENGTH_SHORT).show();
                return;
            }
            items.remove(item);
        } else {
            items.add(item);
            // Keep the standard order on the dock.
            List<String> ordered = new ArrayList<>();
            for (String id : LauncherLook.DOCK_ITEMS) {
                if (items.contains(id)) ordered.add(id);
            }
            items = ordered;
        }
        JSONArray next = new JSONArray();
        for (String id : items) next.put(id);
        setConfig("dock_items", next);
    }

    private void refreshDrawerStatus() {
        if (drawerStatus != null) {
            String time = new SimpleDateFormat("h:mm a", Locale.getDefault())
                    .format(new Date());
            int level = batteryPercent();
            StringBuilder sb = new StringBuilder(time);
            if (level >= 0) sb.append(" · ").append(level).append("%");
            sb.append(" · ").append(hasInternet() ? "Online" : "Offline");
            drawerStatus.setText(sb.toString());
        }
        boolean home = isDefaultHome();
        if (drawerHomeNote != null) {
            drawerHomeNote.setVisibility(home ? View.VISIBLE : View.GONE);
        }
        if (drawerHomeBtn != null) {
            drawerHomeBtn.setVisibility(home ? View.GONE : View.VISIBLE);
        }
    }

    private void populateAppDrawer() {
        if (!drawerApps.isEmpty() || drawerGrid == null) return;
        final PackageManager pm = getPackageManager();
        try {
            Intent main = new Intent(Intent.ACTION_MAIN);
            main.addCategory(Intent.CATEGORY_LAUNCHER);
            List<ResolveInfo> all = pm.queryIntentActivities(main, 0);
            if (all != null) {
                for (ResolveInfo info : all) {
                    if (info.activityInfo == null) continue;
                    if (getPackageName().equals(info.activityInfo.packageName)) continue;
                    drawerApps.add(info);
                }
            }
        } catch (Exception ignored) {
            // An empty drawer is better than a crash.
        }
        final java.text.Collator collator = java.text.Collator.getInstance();
        java.util.Collections.sort(drawerApps, new java.util.Comparator<ResolveInfo>() {
            public int compare(ResolveInfo a, ResolveInfo b) {
                String la = String.valueOf(a.loadLabel(pm));
                String lb = String.valueOf(b.loadLabel(pm));
                return collator.compare(la, lb);
            }
        });
    }

    /** Draw the app grid for the current search text. */
    private void renderAppDrawer() {
        if (drawerGrid == null) return;
        drawerGrid.removeAllViews();
        final PackageManager pm = getPackageManager();
        String query = drawerQuery == null ? "" : drawerQuery;
        if (drawerApps.isEmpty()) {
            TextView empty = new TextView(this);
            empty.setText("No apps found.");
            empty.setTextSize(TypedValue.COMPLEX_UNIT_SP, 14);
            empty.setTextColor(pal.dim);
            empty.setPadding(dp(12), dp(16), dp(12), dp(16));
            drawerGrid.addView(empty);
            return;
        }
        List<ResolveInfo> shown = new ArrayList<>();
        for (ResolveInfo info : drawerApps) {
            if (query.isEmpty()
                    || String.valueOf(info.loadLabel(pm)).toLowerCase(Locale.ROOT)
                    .contains(query)) {
                shown.add(info);
            }
        }
        if (shown.isEmpty()) {
            TextView none = new TextView(this);
            none.setText("No app matches \"" + drawerQuery + "\".");
            none.setTextSize(TypedValue.COMPLEX_UNIT_SP, 14);
            none.setTextColor(pal.dim);
            none.setPadding(dp(12), dp(16), dp(12), dp(16));
            drawerGrid.addView(none);
            return;
        }
        final int columns = 4;
        LinearLayout row = null;
        for (int i = 0; i < shown.size(); i++) {
            if (i % columns == 0) {
                row = new LinearLayout(this);
                row.setOrientation(LinearLayout.HORIZONTAL);
                drawerGrid.addView(row, new LinearLayout.LayoutParams(
                        LinearLayout.LayoutParams.MATCH_PARENT,
                        LinearLayout.LayoutParams.WRAP_CONTENT));
            }
            row.addView(appTile(shown.get(i), pm), new LinearLayout.LayoutParams(
                    0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f));
        }
        if (row != null) {
            int filler = columns - (shown.size() % columns);
            if (filler < columns) {
                for (int i = 0; i < filler; i++) {
                    row.addView(new View(this), new LinearLayout.LayoutParams(0, 1, 1f));
                }
            }
        }
    }

    private LinearLayout appTile(final ResolveInfo info, PackageManager pm) {
        LinearLayout tile = new LinearLayout(this);
        tile.setOrientation(LinearLayout.VERTICAL);
        tile.setGravity(Gravity.CENTER_HORIZONTAL);
        tile.setPadding(dp(4), dp(8), dp(4), dp(8));
        tile.setClickable(true);
        tile.setFocusable(true);
        tile.setBackground(rounded(0x00000000, 14));

        String label = String.valueOf(info.loadLabel(pm));
        tile.setContentDescription(label);

        ImageView icon = new ImageView(this);
        try {
            Drawable drawable = info.loadIcon(pm);
            if (drawable != null) icon.setImageDrawable(drawable);
        } catch (Exception ignored) {
            // Keep the empty icon box.
        }
        icon.setScaleType(ImageView.ScaleType.FIT_CENTER);
        icon.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
        tile.addView(icon, new LinearLayout.LayoutParams(dp(48), dp(48)));

        TextView name = new TextView(this);
        name.setText(label);
        name.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
        name.setTextColor(pal.text);
        name.setGravity(Gravity.CENTER);
        name.setMaxLines(2);
        name.setEllipsize(TextUtils.TruncateAt.END);
        name.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
        LinearLayout.LayoutParams nameParams = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT);
        nameParams.topMargin = dp(6);
        tile.addView(name, nameParams);

        tile.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) { launchApp(info); }
        });
        return tile;
    }

    private void launchApp(ResolveInfo info) {
        try {
            Intent launch = new Intent(Intent.ACTION_MAIN);
            launch.addCategory(Intent.CATEGORY_LAUNCHER);
            launch.setComponent(new android.content.ComponentName(
                    info.activityInfo.packageName, info.activityInfo.name));
            launch.setFlags(Intent.FLAG_ACTIVITY_NEW_TASK
                    | Intent.FLAG_ACTIVITY_RESET_TASK_IF_NEEDED);
            startActivity(launch);
            closeAppDrawer();
        } catch (Exception e) {
            Toast.makeText(this, "Could not open that app.", Toast.LENGTH_SHORT).show();
        }
    }

    // ---- Home screen ------------------------------------------------------

    /** True when HoMo Phone is the phone's chosen home screen. */
    private boolean isDefaultHome() {
        try {
            if (Build.VERSION.SDK_INT >= 29) {
                RoleManager roles = (RoleManager) getSystemService(Context.ROLE_SERVICE);
                return roles != null && roles.isRoleHeld(RoleManager.ROLE_HOME);
            }
            Intent home = new Intent(Intent.ACTION_MAIN);
            home.addCategory(Intent.CATEGORY_HOME);
            ResolveInfo found = getPackageManager().resolveActivity(
                    home, PackageManager.MATCH_DEFAULT_ONLY);
            return found != null && found.activityInfo != null
                    && getPackageName().equals(found.activityInfo.packageName);
        } catch (Exception e) {
            return false;
        }
    }

    /** Ask Android to make HoMo Phone the home screen. */
    private void requestHomeRole() {
        try {
            if (Build.VERSION.SDK_INT >= 29) {
                RoleManager roles = (RoleManager) getSystemService(Context.ROLE_SERVICE);
                if (roles != null && roles.isRoleAvailable(RoleManager.ROLE_HOME)) {
                    if (!roles.isRoleHeld(RoleManager.ROLE_HOME)) {
                        startActivityForResult(
                                roles.createRequestRoleIntent(RoleManager.ROLE_HOME),
                                HOME_ROLE_REQUEST);
                    }
                    return;
                }
            }
        } catch (Exception ignored) {
            // Fall through to the settings screen.
        }
        try {
            Intent intent = new Intent(Settings.ACTION_HOME_SETTINGS);
            intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            startActivity(intent);
        } catch (Exception e) {
            Toast.makeText(this, "Open Settings, then Default apps, then Home app.",
                    Toast.LENGTH_LONG).show();
        }
    }

    /** Ask Android to make HoMo Phone the home screen, once. */
    private void maybeRequestHomeRole() {
        try {
            if (isDefaultHome()) return;
            SharedPreferences prefs = getSharedPreferences(LauncherLook.PREFS, MODE_PRIVATE);
            if (prefs.getBoolean("home_asked", false)) return;
            prefs.edit().putBoolean("home_asked", true).apply();
            requestHomeRole();
        } catch (Exception ignored) {
            // The home app can still be changed by hand in Settings.
        }
    }

    // ---- Permissions (microphone and camera for the page) -----------------

    private void handlePermissionRequest(final PermissionRequest request) {
        List<String> names = new ArrayList<>();
        List<String> resources = new ArrayList<>();
        boolean wantsAudio = false;
        boolean wantsVideo = false;
        for (String resource : request.getResources()) {
            if (PermissionRequest.RESOURCE_AUDIO_CAPTURE.equals(resource)) {
                wantsAudio = true;
            } else if (PermissionRequest.RESOURCE_VIDEO_CAPTURE.equals(resource)) {
                wantsVideo = true;
            }
        }
        if (!wantsAudio && !wantsVideo) {
            request.deny();
            return;
        }
        if (wantsAudio) {
            if (checkSelfPermission(Manifest.permission.RECORD_AUDIO)
                    == PackageManager.PERMISSION_GRANTED) {
                resources.add(PermissionRequest.RESOURCE_AUDIO_CAPTURE);
            } else {
                names.add(Manifest.permission.RECORD_AUDIO);
                resources.add(PermissionRequest.RESOURCE_AUDIO_CAPTURE);
            }
        }
        if (wantsVideo) {
            if (checkSelfPermission(Manifest.permission.CAMERA)
                    == PackageManager.PERMISSION_GRANTED) {
                resources.add(PermissionRequest.RESOURCE_VIDEO_CAPTURE);
            } else {
                names.add(Manifest.permission.CAMERA);
                resources.add(PermissionRequest.RESOURCE_VIDEO_CAPTURE);
            }
        }
        if (names.isEmpty()) {
            request.grant(resources.toArray(new String[0]));
            return;
        }
        if (pendingPermission != null) pendingPermission.deny();
        pendingPermission = request;
        pendingPermissionNames.clear();
        pendingPermissionNames.addAll(names);
        pendingResources.clear();
        pendingResources.addAll(resources);
        requestPermissions(names.toArray(new String[0]), PERMISSION_REQUEST);
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions,
                                           int[] grantResults) {
        if (requestCode == PERMISSION_REQUEST) {
            PermissionRequest request = pendingPermission;
            List<String> names = new ArrayList<>(pendingPermissionNames);
            List<String> resources = new ArrayList<>(pendingResources);
            pendingPermission = null;
            pendingPermissionNames.clear();
            pendingResources.clear();
            if (request == null) return;
            List<String> granted = new ArrayList<>();
            for (int i = 0; i < names.size() && i < grantResults.length; i++) {
                if (grantResults[i] == PackageManager.PERMISSION_GRANTED
                        && i < resources.size()) {
                    granted.add(resources.get(i));
                }
            }
            if (granted.isEmpty()) {
                request.deny();
            } else {
                request.grant(granted.toArray(new String[0]));
                updateLockService();
                startPageWake();
            }
            return;
        }
        if (requestCode == LOCATION_PERM_REQUEST) {
            startLocationUpdates();
            return;
        }
        if (requestCode == SMS_PERM_REQUEST) {
            return;
        }
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
    }

    // ---- Downloads --------------------------------------------------------

    /**
     * The file name for a download. Android's own guess can end in ".bin"
     * for an APK; this keeps the name the server sent, or the URL name.
     */
    static String downloadFileName(String url, String contentDisposition, String mimeType) {
        String name = "";
        if (contentDisposition != null) {
            int at = contentDisposition.toLowerCase(Locale.ROOT).indexOf("filename=");
            if (at >= 0) {
                String value = contentDisposition.substring(at + 9).trim();
                if (value.startsWith("\"")) {
                    int end = value.indexOf('"', 1);
                    value = end > 0 ? value.substring(1, end) : value.substring(1);
                } else {
                    int end = value.indexOf(';');
                    if (end >= 0) value = value.substring(0, end).trim();
                }
                name = value;
            }
        }
        if (name.isEmpty()) name = URLUtil.guessFileName(url, contentDisposition, mimeType);
        String pathName = "";
        try {
            String path = Uri.parse(url).getPath();
            if (path != null) {
                int slash = path.lastIndexOf('/');
                pathName = slash >= 0 ? path.substring(slash + 1) : path;
            }
        } catch (Exception ignored) {
            // The name falls back to the guessed one.
        }
        String lowerUrl = pathName.toLowerCase(Locale.ROOT);
        boolean apk = "application/vnd.android.package-archive".equalsIgnoreCase(mimeType)
                || lowerUrl.endsWith(".apk");
        if (apk) {
            String lower = name.toLowerCase(Locale.ROOT);
            if (name.isEmpty() || lower.endsWith(".bin") || lower.endsWith(".download")) {
                if (lower.endsWith(".bin") || lower.endsWith(".download")) {
                    name = name.substring(0, name.lastIndexOf('.'));
                } else if (name.isEmpty()) {
                    name = pathName;
                    if (name.toLowerCase(Locale.ROOT).endsWith(".apk")) {
                        name = name.substring(0, name.length() - 4);
                    }
                }
                if (name.isEmpty()) name = "download";
                name = name + ".apk";
            }
        }
        return name.isEmpty() ? "download.bin" : name;
    }

    private void startDownload(String url, String userAgent,
                               String contentDisposition, String mimeType) {
        try {
            DownloadManager manager =
                    (DownloadManager) getSystemService(Context.DOWNLOAD_SERVICE);
            if (manager == null) throw new IllegalStateException("No download service");
            String fileName = downloadFileName(url, contentDisposition, mimeType);
            DownloadManager.Request request = new DownloadManager.Request(Uri.parse(url));
            request.setTitle(fileName);
            request.setDescription("Sepian download");
            String cookie = CookieManager.getInstance().getCookie(url);
            if (cookie != null && !cookie.isEmpty()) {
                request.addRequestHeader("Cookie", cookie);
            }
            if (userAgent != null && !userAgent.isEmpty()) {
                request.addRequestHeader("User-Agent", userAgent);
            }
            if (mimeType != null && !mimeType.isEmpty()) {
                request.setMimeType(mimeType);
            }
            request.setNotificationVisibility(
                    DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED);
            request.setDestinationInExternalPublicDir(
                    Environment.DIRECTORY_DOWNLOADS, fileName);
            manager.enqueue(request);
            Toast.makeText(this, "Download started: " + fileName,
                    Toast.LENGTH_SHORT).show();
        } catch (Exception e) {
            try {
                startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(url)));
            } catch (Exception ignored) {
                Toast.makeText(this, "Could not start the download.",
                        Toast.LENGTH_LONG).show();
            }
        }
    }

    /** Exports from the page (blob: and data: links) are read in the page. */
    private void savePageExport(String url, String mimeType, String contentDisposition) {
        String fileName = downloadFileName(url, contentDisposition, mimeType);
        String js = "(function(){var u=" + jsString(url) + ";"
                + "var n=" + jsString(fileName) + ";"
                + "var m=" + jsString(mimeType == null ? "" : mimeType) + ";"
                + "function send(d){try{SepianOwner.saveDataUrl(n,m,d);}catch(e){}}"
                + "if(u.indexOf('data:')===0){send(u);return;}"
                + "fetch(u).then(function(r){return r.blob();}).then(function(b){"
                + "var fr=new FileReader();fr.onload=function(){send(fr.result);};"
                + "fr.readAsDataURL(b);}).catch(function(){});})();";
        web.evaluateJavascript(js, null);
    }

    /** Called from the page on a background thread. */
    private void saveDataUrl(String name, String mimeType, String dataUrl) {
        try {
            int comma = dataUrl.indexOf(',');
            if (comma < 0) return;
            String header = dataUrl.substring(0, comma);
            String body = dataUrl.substring(comma + 1);
            byte[] bytes;
            if (header.contains(";base64")) {
                bytes = android.util.Base64.decode(body, android.util.Base64.DEFAULT);
            } else {
                bytes = URLDecoder.decode(body, "UTF-8").getBytes("UTF-8");
            }
            if (mimeType == null || mimeType.isEmpty()) {
                int colon = header.indexOf(':');
                int semi = header.indexOf(';');
                if (colon >= 0) {
                    mimeType = header.substring(colon + 1, semi > colon ? semi : header.length());
                }
            }
            String safe = sanitizeName(name);
            if (Build.VERSION.SDK_INT >= 29) {
                ContentValues values = new ContentValues();
                values.put(MediaStore.Downloads.DISPLAY_NAME, safe);
                values.put(MediaStore.Downloads.MIME_TYPE,
                        mimeType == null || mimeType.isEmpty()
                                ? "application/octet-stream" : mimeType);
                values.put(MediaStore.Downloads.RELATIVE_PATH,
                        Environment.DIRECTORY_DOWNLOADS + "/");
                values.put(MediaStore.Downloads.IS_PENDING, 1);
                Uri item = getContentResolver().insert(
                        MediaStore.Downloads.EXTERNAL_CONTENT_URI, values);
                if (item == null) throw new IllegalStateException("No download item");
                OutputStream out = getContentResolver().openOutputStream(item);
                if (out == null) throw new IllegalStateException("No output stream");
                try {
                    out.write(bytes);
                } finally {
                    out.close();
                }
                values.clear();
                values.put(MediaStore.Downloads.IS_PENDING, 0);
                getContentResolver().update(item, values, null, null);
            } else {
                File folder = Environment.getExternalStoragePublicDirectory(
                        Environment.DIRECTORY_DOWNLOADS);
                if (!folder.exists()) folder.mkdirs();
                File file = new File(folder, safe);
                FileOutputStream out = new FileOutputStream(file);
                try {
                    out.write(bytes);
                } finally {
                    out.close();
                }
            }
            runOnUiThread(new Runnable() {
                public void run() {
                    Toast.makeText(MainActivity.this,
                            "Saved to Downloads.", Toast.LENGTH_SHORT).show();
                }
            });
        } catch (Exception e) {
            runOnUiThread(new Runnable() {
                public void run() {
                    Toast.makeText(MainActivity.this, "Could not save the download.",
                            Toast.LENGTH_LONG).show();
                }
            });
        }
    }

    private static String sanitizeName(String name) {
        String value = name == null ? "download" : name;
        value = value.replace('\\', '/');
        int slash = value.lastIndexOf('/');
        if (slash >= 0) value = value.substring(slash + 1);
        value = value.replaceAll("[\\p{Cntrl}]", "").trim();
        if (value.isEmpty()) value = "download";
        if (value.length() > 120) value = value.substring(value.length() - 120);
        return value;
    }

    // ---- Offline page -----------------------------------------------------

    private boolean hasInternet() {
        try {
            ConnectivityManager cm =
                    (ConnectivityManager) getSystemService(Context.CONNECTIVITY_SERVICE);
            if (cm == null) return false;
            Network network = cm.getActiveNetwork();
            if (network == null) return false;
            NetworkCapabilities caps = cm.getNetworkCapabilities(network);
            return caps != null
                    && caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET);
        } catch (Exception e) {
            return false;
        }
    }

    private void showOffline() {
        showingOffline = true;
        pageReady = false;
        progress.setVisibility(View.GONE);
        String html = "<!doctype html><html><head><meta charset=utf-8>"
                + "<meta name=viewport content=\"width=device-width,initial-scale=1\">"
                + "<style>body{margin:0;min-height:100vh;display:grid;place-items:center;"
                + "background:" + hex(pal.bg) + ";color:" + hex(pal.text)
                + ";font:16px/1.5 system-ui,sans-serif}"
                + "main{width:min(26rem,88vw);text-align:center}"
                + "h1{font-size:1.25rem;color:#5edafc}p{color:" + hex(pal.dim) + "}"
                + "button{margin-top:1rem;padding:.75rem 1.4rem;font:inherit;"
                + "font-weight:600;border:0;border-radius:.6rem;background:"
                + hex(pal.accent) + ";color:" + hex(pal.onAccent) + "}</style></head>"
                + "<body><main>"
                + "<h1>HoMo Phone</h1>"
                + "<p>Could not reach the owner site. Check the phone's internet "
                + "connection, then try again.</p>"
                + "<button onclick=\"SepianOwner.retry()\">Try again</button>"
                + "</main></body></html>";
        web.loadDataWithBaseURL(null, html, "text/html", "utf-8", null);
        updateHomeLayers();
    }

    private static String hex(int color) {
        return String.format("#%02x%02x%02x",
                Color.red(color), Color.green(color), Color.blue(color));
    }

    // ---- Phone location and directions ------------------------------------

    private boolean hasLocationPermission() {
        return checkSelfPermission(Manifest.permission.ACCESS_FINE_LOCATION)
                == PackageManager.PERMISSION_GRANTED
                || checkSelfPermission(Manifest.permission.ACCESS_COARSE_LOCATION)
                == PackageManager.PERMISSION_GRANTED;
    }

    /** Ask once per app start so the phone can share its GPS position. */
    private void askLocationPermission() {
        try {
            if (locationPermissionAsked || hasLocationPermission()) return;
            locationPermissionAsked = true;
            requestPermissions(new String[]{
                    Manifest.permission.ACCESS_FINE_LOCATION,
                    Manifest.permission.ACCESS_COARSE_LOCATION},
                    LOCATION_PERM_REQUEST);
        } catch (Exception ignored) {
            // The maps app still works; only sharing with Adam is skipped.
        }
    }

    private boolean hasSmsPermission() {
        return checkSelfPermission(Manifest.permission.SEND_SMS)
                == PackageManager.PERMISSION_GRANTED;
    }

    /** Ask once per app start so Adam can send texts through this phone. */
    private void askSmsPermission() {
        try {
            if (smsPermissionAsked || hasSmsPermission()) return;
            smsPermissionAsked = true;
            requestPermissions(new String[]{Manifest.permission.SEND_SMS},
                    SMS_PERM_REQUEST);
        } catch (Exception ignored) {
            // Sending a text stays off; the rest of the launcher works.
        }
    }

    private void startLocationUpdates() {
        if (!hasLocationPermission()) return;
        try {
            LocationManager lm = (LocationManager) getSystemService(
                    Context.LOCATION_SERVICE);
            if (lm == null) return;
            boolean requested = locationUpdatesOn;
            for (String provider : new String[]{
                    LocationManager.GPS_PROVIDER,
                    LocationManager.NETWORK_PROVIDER}) {
                try {
                    if (!lm.isProviderEnabled(provider)) continue;
                    Location known = lm.getLastKnownLocation(provider);
                    if (known != null && (lastLocation == null
                            || known.getTime() > lastLocation.getTime())) {
                        lastLocation = known;
                    }
                    if (!locationUpdatesOn) {
                        lm.requestLocationUpdates(provider, locationIntervalMs, 0f,
                                locationListener, Looper.getMainLooper());
                        requested = true;
                    }
                } catch (Exception ignored) {
                    // This provider is off or refused.
                }
            }
            locationUpdatesOn = requested;
        } catch (Exception ignored) {
            // Location is off; Adam can still open directions.
        }
    }

    /** Change how often the phone reads its GPS. */
    private void setLocationInterval(long ms) {
        if (ms == locationIntervalMs) return;
        locationIntervalMs = ms;
        if (locationUpdatesOn) {
            stopLocationUpdates();
            startLocationUpdates();
        }
    }

    private void stopLocationUpdates() {
        if (!locationUpdatesOn) return;
        try {
            LocationManager lm = (LocationManager) getSystemService(
                    Context.LOCATION_SERVICE);
            if (lm != null) lm.removeUpdates(locationListener);
        } catch (Exception ignored) {
            // Nothing left to stop.
        }
        locationUpdatesOn = false;
    }

    private static String navModeCode(String raw) {
        String m = raw == null ? "" : raw.trim().toLowerCase(Locale.ROOT);
        if (m.startsWith("walk") || m.equals("w") || m.equals("foot")) {
            return "w";
        }
        if (m.startsWith("bic") || m.startsWith("cycl")
                || m.equals("b") || m.equals("bike")) {
            return "b";
        }
        if (m.startsWith("transit") || m.startsWith("bus")
                || m.startsWith("train") || m.equals("r")) {
            return "r";
        }
        return "d";
    }

    /** Google Maps navigation, then geo, then the web map. */
    private Intent[] buildNavigationIntents(String dest, String mode) {
        String googleMode = "d";
        String webMode = "driving";
        if ("w".equals(mode)) {
            googleMode = "w";
            webMode = "walking";
        } else if ("b".equals(mode)) {
            googleMode = "b";
            webMode = "bicycling";
        } else if ("r".equals(mode)) {
            googleMode = "r";
            webMode = "transit";
        }
        String query = Uri.encode(dest, ",-");
        Intent maps = new Intent(Intent.ACTION_VIEW,
                Uri.parse("google.navigation:q=" + query
                        + "&mode=" + googleMode));
        maps.setPackage("com.google.android.apps.maps");
        Intent geo = new Intent(Intent.ACTION_VIEW,
                Uri.parse("geo:0,0?q=" + query));
        Intent web = new Intent(Intent.ACTION_VIEW,
                Uri.parse("https://www.google.com/maps/dir/?api=1&destination="
                        + Uri.encode(dest) + "&travelmode=" + webMode));
        return new Intent[]{maps, geo, web};
    }

    private void launchNavigation(Intent[] intents) {
        for (Intent intent : intents) {
            try {
                startActivity(intent);
                return;
            } catch (Exception ignored) {
                // Try the next map option.
            }
        }
        speakAdam("I could not open the map on this phone.");
        Toast.makeText(this,
                "Could not open the directions on this phone.",
                Toast.LENGTH_LONG).show();
    }

    // ---- Adam's voice -----------------------------------------------------

    /** Load the phone's speech engine so Adam can say the directions. */
    private void startAdamVoice() {
        try {
            tts = new TextToSpeech(this, new TextToSpeech.OnInitListener() {
                public void onInit(int status) {
                    try {
                        if (status != TextToSpeech.SUCCESS || tts == null) {
                            ttsReady = false;
                            return;
                        }
                        int lang = tts.setLanguage(Locale.US);
                        ttsReady = lang != TextToSpeech.LANG_MISSING_DATA
                                && lang != TextToSpeech.LANG_NOT_SUPPORTED;
                    } catch (Exception ignored) {
                        ttsReady = false;
                    }
                }
            }, "adam-voice");
        } catch (Exception ignored) {
            tts = null;
            ttsReady = false;
        }
    }

    /**
     * Adam says a short line out loud on the phone. The page speaks Adam's
     * replies, but the page stops when the map opens, so directions use the
     * phone's own voice engine.
     */
    private void speakAdam(final String text) {
        final String line = text == null ? "" : text.trim();
        if (line.isEmpty()) return;
        runOnUiThread(new Runnable() {
            public void run() {
                try {
                    if (tts == null || !ttsReady) return;
                    tts.speak(line, TextToSpeech.QUEUE_FLUSH, null, "adam");
                } catch (Exception ignored) {
                    // No voice must never stop the directions.
                }
            }
        });
    }

    /** What Adam says for a directions request. */
    private static String directionsLine(String label, String modeCode) {
        String place = label == null ? "" : label.trim();
        // A bare "lat,lon" point is not a place name to read out.
        if (place.matches("-?\\d{1,3}(\\.\\d+)?,\\s*-?\\d{1,3}(\\.\\d+)?")) {
            place = "the place on the map";
        }
        String word;
        if ("w".equals(modeCode)) word = "Walking";
        else if ("b".equals(modeCode)) word = "Cycling";
        else if ("r".equals(modeCode)) word = "Transit";
        else word = "Driving";
        if (place.isEmpty()) {
            return "Okay. " + word + ". Opening the directions on your map.";
        }
        return "Okay. Directions to " + place + ". " + word
                + ". Opening the map.";
    }

    // ---- Adam's own navigation screen -------------------------------------

    // While Adam's map is open, its voice speaks the turns. The launcher
    // page underneath would talk over him with its chat reply, so keep
    // that page quiet until the map closes.
    private static final String HUSH_JS =
            "(function(){try{"
            + "if(!window.__sepianHushOrig){"
            + "window.__sepianHushOrig={speak:window.speak,playHostAudio:window.playHostAudio,"
            + "speakCastLine:window.speakCastLine,stopHostAudio:window.stopHostAudio};"
            + "window.speak=function(){if(window.__sepianHushed)return;"
            + "var f=window.__sepianHushOrig.speak;return f?f.apply(null,arguments):undefined;};"
            + "window.playHostAudio=function(){if(window.__sepianHushed)return;"
            + "var f=window.__sepianHushOrig.playHostAudio;return f?f.apply(null,arguments):undefined;};"
            + "window.speakCastLine=function(){if(window.__sepianHushed)return;"
            + "var f=window.__sepianHushOrig.speakCastLine;return f?f.apply(null,arguments):undefined;};"
            + "}"
            + "window.__sepianHushed=true;"
            + "try{if(window.speechSynthesis)window.speechSynthesis.cancel();}catch(e){}"
            + "try{if(window.__sepianHushOrig.stopHostAudio)window.__sepianHushOrig.stopHostAudio();}catch(e){}"
            + "try{var a=document.querySelectorAll('audio');for(var i=0;i<a.length;i++){a[i].pause();}}catch(e){}"
            + "}catch(e){}})();";

    private static final String HUSH_OFF_JS =
            "(function(){try{window.__sepianHushed=false;}catch(e){}})();";

    private void hushPage(final boolean on) {
        if (web == null) return;
        try {
            web.evaluateJavascript(on ? HUSH_JS : HUSH_OFF_JS, null);
        } catch (Exception ignored) {
            // The page is gone already.
        }
    }

    /** Build the full-screen page that shows the route and plays Adam's voice. */
    private void buildGuideView() {
        guideWrap = new FrameLayout(this);
        guideWrap.setBackgroundColor(Color.BLACK);
        guideWeb = new WebView(this);
        guideWeb.setBackgroundColor(Color.BLACK);
        guideWeb.setOverScrollMode(View.OVER_SCROLL_NEVER);
        WebSettings s = guideWeb.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setMediaPlaybackRequiresUserGesture(false);
        s.setUseWideViewPort(true);
        s.setLoadWithOverviewMode(true);
        s.setAllowFileAccess(false);
        s.setAllowContentAccess(false);
        s.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        guideWeb.addJavascriptInterface(new NavBridge(), "SepianNav");
        guideWeb.setWebViewClient(new WebViewClient());
        guideWrap.addView(guideWeb, new FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.MATCH_PARENT));
        root.addView(guideWrap, new FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.MATCH_PARENT));
        guideWrap.setVisibility(View.GONE);
    }

    /** Show Adam's navigation screen for the route the server made. */
    private void openGuide(final String id) {
        runOnUiThread(new Runnable() {
            public void run() {
                try {
                    if (guideWrap == null) buildGuideView();
                    guideOpen = true;
                    guideWrap.setVisibility(View.VISIBLE);
                    guideWrap.bringToFront();
                    hushPage(true);
                    setLocationInterval(1000L);
                    startLocationUpdates();
                    String url = GUIDE_URL
                            + (id == null || id.isEmpty() ? "" : "?id=" + Uri.encode(id));
                    guideWeb.loadUrl(url);
                } catch (Exception e) {
                    guideOpen = false;
                    if (guideWrap != null) guideWrap.setVisibility(View.GONE);
                    hushPage(false);
                    speakAdam("I could not open my map on this phone.");
                }
            }
        });
    }

    /** Put the launcher back and stop the fast GPS reads. */
    private void closeGuide() {
        runOnUiThread(new Runnable() {
            public void run() {
                guideOpen = false;
                try {
                    if (guideWeb != null) guideWeb.loadUrl("about:blank");
                } catch (Exception ignored) {
                    // The page is already gone.
                }
                if (guideWrap != null) guideWrap.setVisibility(View.GONE);
                hushPage(false);
                setLocationInterval(5000L);
            }
        });
    }

    /** Native end of Adam's navigation page: GPS, the phone voice, close. */
    private class NavBridge {
        @JavascriptInterface
        public String location() {
            return ownerBridge.locationJson();
        }

        @JavascriptInterface
        public void say(String text) {
            speakAdam(text);
        }

        @JavascriptInterface
        public void close() {
            closeGuide();
        }
    }

    // ---- Adam's control bridge --------------------------------------------

    /** Native end of wake mode: the page calls these when Adam wakes or speaks. */
    private class WakeBridge {
        @JavascriptInterface
        public void onSpeak() {
            runOnUiThread(new Runnable() {
                public void run() {
                    wakeScreen();
                }
            });
        }

        @JavascriptInterface
        public void onWake() {
            runOnUiThread(new Runnable() {
                public void run() {
                    wakeScreen();
                }
            });
        }
    }

    private class OwnerBridge {
        @JavascriptInterface
        public void retry() {
            runOnUiThread(new Runnable() {
                public void run() {
                    if (web == null) return;
                    showingOffline = false;
                    if (hasInternet()) {
                        web.loadUrl(OWNER_URL);
                    } else {
                        showOffline();
                    }
                }
            });
        }

        @JavascriptInterface
        public void saveDataUrl(String name, String mimeType, String dataUrl) {
            MainActivity.this.saveDataUrl(name, mimeType, dataUrl);
        }

        /**
         * The live page reports Adam's current animation and mood, so the
         * native Adam (lock screen, live wallpaper, offline home) can show
         * the same wave he shows in the page.
         */
        @JavascriptInterface
        public void head(String json) {
            try {
                JSONObject h = new JSONObject(json == null ? "{}" : json);
                String anim = h.optString("anim", "");
                long ms = h.optLong("anim_ms", 3000L);
                AdamWave.set(anim, ms);
                if ("wave".equalsIgnoreCase(anim.trim())) {
                    runOnUiThread(new Runnable() {
                        public void run() {
                            if (adamView != null && adamView.getVisibility() == View.VISIBLE) {
                                adamView.nudge();
                            }
                        }
                    });
                }
            } catch (Exception ignored) {
                // A bad message must never break the page.
            }
        }

            /**
     * The phone's newest GPS fix as JSON: {ok, lat, lon, accuracy,
     * heading, speed, altitude, time, provider}.  The page posts this
     * to /api/location so Adam can read where the phone is.
     */
        @JavascriptInterface
        public String location() {
            return locationJson();
        }

        /** The same JSON, for the navigation page too. */
        String locationJson() {
            try {
                if (!hasLocationPermission()) {
                    return "{\"ok\":false,\"error\":\"permission\"}";
                }
                runOnUiThread(new Runnable() {
                    public void run() {
                        startLocationUpdates();
                    }
                });
                Location loc = lastLocation;
                if (loc == null) {
                    try {
                        LocationManager lm = (LocationManager) getSystemService(
                                Context.LOCATION_SERVICE);
                        if (lm != null) {
                            for (String provider : new String[]{
                                    LocationManager.GPS_PROVIDER,
                                    LocationManager.NETWORK_PROVIDER}) {
                                Location known = lm.getLastKnownLocation(provider);
                                if (known != null && (loc == null
                                        || known.getTime() > loc.getTime())) {
                                    loc = known;
                                }
                            }
                        }
                    } catch (Exception ignored) {
                        // No last known fix is ready yet.
                    }
                }
                if (loc == null) {
                    return "{\"ok\":false,\"error\":\"no fix yet\"}";
                }
                JSONObject out = new JSONObject();
                out.put("ok", true);
                out.put("lat", loc.getLatitude());
                out.put("lon", loc.getLongitude());
                if (loc.hasAccuracy()) out.put("accuracy", loc.getAccuracy());
                if (loc.hasBearing()) out.put("heading", loc.getBearing());
                if (loc.hasSpeed()) out.put("speed", loc.getSpeed());
                if (loc.hasAltitude()) out.put("altitude", loc.getAltitude());
                out.put("time", loc.getTime());
                out.put("provider", loc.getProvider() == null
                        ? "" : loc.getProvider());
                return out.toString();
            } catch (Exception e) {
                return "{\"ok\":false,\"error\":"
                        + jsString(String.valueOf(e.getMessage())) + "}";
            }
        }

        /**
         * Send a text message from this phone's own number. Returns
         * {ok} or {ok: false, error}; the page reports it to the server.
         */
        @JavascriptInterface
        public String sendSms(String to, String body) {
            try {
                if (!hasSmsPermission()) {
                    runOnUiThread(new Runnable() {
                        public void run() {
                            smsPermissionAsked = false;
                            askSmsPermission();
                        }
                    });
                    return "{\"ok\":false,\"error\":\"SMS permission is not allowed for HoMo Phone\"}";
                }
                String number = to == null ? "" : to.trim();
                String text = body == null ? "" : body;
                if (number.isEmpty() || text.isEmpty()) {
                    return "{\"ok\":false,\"error\":\"a number and a message are needed\"}";
                }
                if (number.length() > 40) {
                    return "{\"ok\":false,\"error\":\"that number is too long\"}";
                }
                SmsManager sms = SmsManager.getDefault();
                if (sms == null) {
                    return "{\"ok\":false,\"error\":\"this phone has no SMS service\"}";
                }
                ArrayList<String> parts = sms.divideMessage(text);
                if (parts != null && parts.size() > 1) {
                    sms.sendMultipartTextMessage(number, null, parts, null, null);
                } else {
                    sms.sendTextMessage(number, null, text, null, null);
                }
                return "{\"ok\":true}";
            } catch (Exception e) {
                String msg = String.valueOf(e.getMessage() == null
                        ? e.toString() : e.getMessage());
                return "{\"ok\":false,\"error\":" + jsString(msg) + "}";
            }
        }

        /**
         * Open turn-by-turn directions in the phone's maps app. Accepts
         * {to, lat, lon, mode}; Google Maps handles the GPS navigation.
         */
        @JavascriptInterface
        public String navigate(String json) {
            try {
                JSONObject req = json == null || json.trim().isEmpty()
                        ? new JSONObject() : new JSONObject(json);
                // With a route from Mapbox, Adam guides the owner on his own
                // screen and says each turn in his own voice.
                JSONObject guideRoute = req.optJSONObject("route");
                if (guideRoute != null && guideRoute.optJSONArray("steps") != null
                        && guideRoute.optJSONArray("geometry") != null) {
                    openGuide(req.optString("id", ""));
                    return "{\"ok\":true,\"guide\":true}";
                }
                String to = req.optString("to", "").trim();
                double lat = req.optDouble("lat", Double.NaN);
                double lon = req.optDouble("lon", Double.NaN);
                String dest;
                if (!Double.isNaN(lat) && !Double.isNaN(lon)
                        && Math.abs(lat) <= 90.0 && Math.abs(lon) <= 180.0) {
                    dest = String.format(Locale.US, "%.6f,%.6f", lat, lon);
                } else if (!to.isEmpty()) {
                    dest = to;
                } else {
                    return "{\"ok\":false,\"error\":\"a destination is needed\"}";
                }
                final String modeCode = navModeCode(req.optString("mode", "drive"));
                final Intent[] intents = buildNavigationIntents(dest, modeCode);
                speakAdam(directionsLine(
                        to.isEmpty() ? "" : to, modeCode));
                runOnUiThread(new Runnable() {
                    public void run() {
                        launchNavigation(intents);
                    }
                });
                return "{\"ok\":true}";
            } catch (Exception e) {
                return "{\"ok\":false,\"error\":"
                        + jsString(String.valueOf(e.getMessage())) + "}";
            }
        }

        /**
         * Change the launcher from the page (Adam). Accepts any setting:
         * orientation, fullscreen, keep_awake, clock, theme, bg, dock_color,
         * accent, text, dock_items, wp_clock, wp_motion, wp_mood, adam_lock.
         */
        @JavascriptInterface
        public String apply(String json) {
            try {
                JSONObject raw = json == null || json.trim().isEmpty()
                        ? new JSONObject() : new JSONObject(json);
                synchronized (configLock) {
                    JSONObject current = LauncherLook.loadConfig(MainActivity.this);
                    JSONObject next = LauncherLook.sanitizeConfig(raw, current);
                    if (next.toString().equals(current.toString())) {
                        return "{\"ok\":true,\"unchanged\":true}";
                    }
                    LauncherLook.saveConfig(MainActivity.this, next);
                }
                runOnUiThread(new Runnable() {
                    public void run() {
                        config = LauncherLook.loadConfig(MainActivity.this);
                        applyAll(false);
                    }
                });
                return "{\"ok\":true}";
            } catch (Exception e) {
                return "{\"ok\":false,\"error\":" + jsString(String.valueOf(e.getMessage())) + "}";
            }
        }
    }

    private static String jsString(String s) {
        if (s == null) return "\"\"";
        StringBuilder sb = new StringBuilder("\"");
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            if (c == '"' || c == '\\') {
                sb.append('\\').append(c);
            } else if (c == '\n') {
                sb.append("\\n");
            } else if (c == '\r') {
                sb.append("\\r");
            } else if (c < 0x20 || c > 0x7e) {
                sb.append(String.format("\\u%04x", (int) c));
            } else {
                sb.append(c);
            }
        }
        return sb.append('"').toString();
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        if (requestCode == FILE_CHOOSER_REQUEST) {
            if (fileCallback != null) {
                fileCallback.onReceiveValue(
                        WebChromeClient.FileChooserParams.parseResult(resultCode, data));
                fileCallback = null;
            }
            return;
        }
        if (requestCode == HOME_ROLE_REQUEST) {
            refreshDrawerStatus();
            return;
        }
        if (requestCode == ADMIN_REQUEST) {
            if (resultCode == RESULT_OK) {
                try {
                    DevicePolicyManager dpm = (DevicePolicyManager) getSystemService(
                            Context.DEVICE_POLICY_SERVICE);
                    if (dpm != null) {
                        updateLockService();
                        dpm.lockNow();
                        LockScreenService.requestLockScreen(MainActivity.this);
                    }
                } catch (Exception e) {
                    Toast.makeText(this, "Could not lock the phone.",
                            Toast.LENGTH_SHORT).show();
                }
            }
            return;
        }
        super.onActivityResult(requestCode, resultCode, data);
    }

    @Override
    public void onBackPressed() {
        if (guideOpen) {
            closeGuide();
            return;
        }
        if (drawerOpen) {
            closeAppDrawer();
            return;
        }
        if (pageVisible) {
            if (web != null && web.canGoBack()) {
                web.goBack();
            } else {
                showHome();
            }
            return;
        }
        if (!isDefaultHome()) {
            // A home screen does not close on Back; it stays on Adam.
            super.onBackPressed();
        }
    }

    @Override
    protected void onPause() {
        super.onPause();
        closeAppDrawer();
        if (guideWeb != null) guideWeb.onPause();
        handler.removeCallbacks(ticker);
        // Wake mode must keep listening and playing replies with the screen
        // off, so the page stays live. Conversation mode still pauses.
        if (web != null && !wakeModeOn()) web.onPause();
        rememberOwnerCookie();
        CookieManager.getInstance().flush();
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (web != null) web.onResume();
        if (guideWeb != null) guideWeb.onResume();
        applyWindowStyle();
        updateLockService();
        askLocationPermission();
        startLocationUpdates();
        askSmsPermission();
        if (wakeModeOn()) {
            LockScreenService.cancelWake(this);
            if (listeningPaused) {
                listeningPaused = false;
                startPageWake();
            }
            askWakePermissions();
        }
        refreshStrip();
        refreshDrawerStatus();
        handler.removeCallbacks(ticker);
        handler.postDelayed(ticker, 20000L);
    }

    private boolean isScreenInteractive() {
        try {
            PowerManager pm = (PowerManager) getSystemService(Context.POWER_SERVICE);
            return pm != null && pm.isInteractive();
        } catch (Exception e) {
            return true;
        }
    }

    @Override
    protected void onStop() {
        super.onStop();
        try {
            // Free the microphone when the owner opens another app while the
            // screen is on. With the screen off, wake mode keeps listening.
            if (wakeModeOn() && !isFinishing() && !LockActivity.isShowing()
                    && isScreenInteractive()) {
                listeningPaused = true;
                stopPageWake();
            }
        } catch (Exception ignored) {
            // Keeping the microphone open is safe.
        }
    }

    @Override
    protected void onDestroy() {
        handler.removeCallbacks(ticker);
        stopLocationUpdates();
        if (tts != null) {
            try {
                tts.stop();
                tts.shutdown();
            } catch (Exception ignored) {
                // The voice engine is already gone.
            }
            tts = null;
            ttsReady = false;
        }
        if (fileCallback != null) {
            fileCallback.onReceiveValue(null);
            fileCallback = null;
        }
        if (pendingPermission != null) {
            pendingPermission.deny();
            pendingPermission = null;
        }
        if (guideWeb != null) {
            try {
                guideWeb.loadUrl("about:blank");
                guideWeb.stopLoading();
                guideWeb.setWebViewClient(null);
                guideWeb.destroy();
            } catch (Exception ignored) {
                // The page is already gone.
            }
            guideWeb = null;
        }
        if (web != null) {
            rememberOwnerCookie();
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
}
