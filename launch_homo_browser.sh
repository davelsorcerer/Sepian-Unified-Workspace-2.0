#!/usr/bin/env bash
# Launch HoMo Browser: this computer's real browser, full screen.
#
# HoMo Browser used to be a page viewer inside Sepian: Sepian fetched a page
# and drew it in a sandboxed frame, so sign-in, video and most web apps did not
# work. It now starts the installed browser engine itself in a full-screen
# window and hands the address straight to it, so every http(s) address behaves
# exactly as it does in a normal browser. With no address it opens the HoMo
# start page (search, quick links, bookmarks, history, downloads), which is
# still Sepian's own page and starts Sepian when it is not running.
#
#   ./launch_homo_browser.sh                       # HoMo start page, full screen
#   ./launch_homo_browser.sh https://example.com   # that address, full screen
#   ./launch_homo_browser.sh --windowed URL        # a normal window instead
#   ./launch_homo_browser.sh --page URL            # Sepian's own page (launcher)
#
# Chromium is preferred when it is installed: a full-screen Chromium window
# keeps its tabs and address bar. Firefox is used otherwise, in kiosk mode,
# where the HoMo start page supplies the address bar and Alt+Left returns to
# it. Each engine gets its own profile in ~/.local/share/homo-browser, so
# HoMo's cookies, history and bookmarks stay out of a normal browser.
set -u

cd "$(dirname "$0")" || exit 1
ROOT="$PWD"
LOG="$ROOT/logs/homo_browser_launcher.log"
PORT="${SEPIAN_WEB_PORT:-8765}"
PROFILE="$HOME/.local/share/homo-browser/profile"
FIREFOX_PROFILE="$HOME/.local/share/homo-browser/firefox-profile"
TOKEN_FILE="$HOME/sepian_server_mount/web_token"
mkdir -p "$ROOT/logs"

log() {
  printf '%s %s\n' "$(date '+%F %T')" "$*" >> "$LOG"
}

show_error() {
  log "ERROR: $1"
  if [ -n "${DISPLAY:-}" ] && command -v zenity >/dev/null 2>&1; then
    zenity --error --title="HoMo Browser" --text="$1" --width=560 \
      >/dev/null 2>&1 || true
  else
    printf '%s\n' "$1" >&2
  fi
}

# The Sepian launcher passes its exact tokenised page here so the window shows
# Sepian itself, not HoMo's start page. Without this option the HoMo start page
# (or a requested address) is used.
OPEN_PAGE=""
TARGET=""
WINDOWED=""
if [ "${HOMO_BROWSER_WINDOWED:-0}" != "0" ]; then
  WINDOWED=1
fi

while [ $# -gt 0 ]; do
  case "$1" in
    --page)
      OPEN_PAGE="${2:-}"
      case "$OPEN_PAGE" in
        http://*|https://*) ;;
        *)
          show_error "The Sepian page address is missing or not an http(s) URL."
          exit 1
          ;;
      esac
      shift 2 || break
      ;;
    --windowed)
      WINDOWED=1
      shift
      ;;
    --fullscreen)
      WINDOWED=""
      shift
      ;;
    -h|--help)
      sed -n '2,22p' "$0" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    -*)
      show_error "Unknown HoMo Browser option: $1"
      exit 1
      ;;
    *)
      TARGET="$1"
      shift
      ;;
  esac
done

if [ -n "$TARGET" ]; then
  case "$TARGET" in
    http://*|https://*) ;;
    *)
      show_error "HoMo Browser opens http and https addresses only:
$TARGET"
      exit 1
      ;;
  esac
fi

# Do not let a double-click start two servers or two app windows at once.
if command -v flock >/dev/null 2>&1; then
  exec 9>"$ROOT/logs/launch_homo_browser.lock"
  if ! flock -n 9; then
    log "another HoMo launch is already in progress; ignored"
    exit 0
  fi
fi

splash=""
cleanup_splash() {
  if [ -n "$splash" ] && kill -0 "$splash" 2>/dev/null; then
    kill "$splash" 2>/dev/null || true
    wait "$splash" 2>/dev/null || true
  fi
  splash=""
}
trap cleanup_splash EXIT

WEB_SCHEME=""
WEB_CODE=""
use_local=""
page=""
source=""

if [ -n "$OPEN_PAGE" ]; then
  page="$OPEN_PAGE"
  source="Sepian launcher"
elif [ -n "$TARGET" ]; then
  page="$TARGET"
  source="requested address"
else
  # No address: the HoMo start page, which Sepian serves.
  web_ready() {
    local scheme code _
    for scheme in https http; do
      for _ in 1 2 3; do
        code="$(curl -k --connect-timeout 2 --max-time 3 -s -o /dev/null \
          -w '%{http_code}' "$scheme://127.0.0.1:$PORT/" 2>/dev/null || true)"
        case "$code" in
          200|401|403)
            WEB_SCHEME="$scheme"
            WEB_CODE="$code"
            return 0
            ;;
        esac
        sleep 0.4
      done
    done
    return 1
  }

  if ! web_ready; then
    if [ -n "${DISPLAY:-}" ] && command -v zenity >/dev/null 2>&1; then
      zenity --progress --pulse --no-cancel --title="HoMo Browser" \
        --text="Starting Sepian…" >/dev/null 2>&1 &
      splash=$!
    fi
    start_out="$(timeout 300 ./run_sepian.sh start 2>&1 9>&-)" || start_rc=$?
    start_rc="${start_rc:-0}"
    printf '%s\n' "$start_out" >> "$LOG"
    cleanup_splash
    if ! web_ready; then
      show_error "Sepian could not start.

See logs/sepian_web.log and logs/cloudflared.log."
      exit 1
    fi
    if [ "$start_rc" -ne 0 ]; then
      log "run_sepian returned $start_rc, but the web server is healthy"
    fi
  fi

  token=""
  if [ -r "$TOKEN_FILE" ]; then
    token="$(tr -d '\r\n' < "$TOKEN_FILE" 2>/dev/null || true)"
  fi
  if [ -z "$token" ] && { [ "$WEB_CODE" = "401" ] || [ "$WEB_CODE" = "403" ]; }; then
    show_error "Sepian's web token is missing.

Expected: $TOKEN_FILE"
    exit 1
  fi

  encoded=""
  if [ -n "$token" ]; then
    encoded="$(./venv/bin/python -c \
      'import sys, urllib.parse; print(urllib.parse.quote(sys.argv[1], safe=""))' \
      "$token" 2>/dev/null || true)"
    if [ -z "$encoded" ]; then
      show_error "Could not prepare Sepian's web token for the browser."
      exit 1
    fi
  fi

  # The quick tunnel has a valid public certificate, so prefer it. If it is
  # not up, use the local TLS server in the isolated profile with certificate
  # bypass; that profile only ever loads Sepian's own start page.
  tunnel=""
  tunnel_url="$(grep -oE 'https://[a-z0-9-]+\.trycloudflare\.com' \
    "$ROOT/logs/cloudflared.log" 2>/dev/null | tail -n 1 || true)"
  if [ -n "$tunnel_url" ]; then
    tunnel_code="$(curl -s --connect-timeout 3 --max-time 6 -o /dev/null \
      -w '%{http_code}' "${tunnel_url%/}/homo" 2>/dev/null || true)"
    case "$tunnel_code" in
      200|401|403) tunnel="$tunnel_url" ;;
    esac
  fi

  if [ -n "$tunnel" ]; then
    page="${tunnel%/}/homo"
    source="tunnel"
  elif [ "$WEB_SCHEME" = "https" ]; then
    page="https://127.0.0.1:$PORT/homo"
    use_local="https"
    source="local https"
  else
    page="http://127.0.0.1:$PORT/homo"
    use_local="http"
    source="local http"
  fi
  if [ -n "$encoded" ]; then
    page="${page}?t=${encoded}"
  fi
fi

# ---------------------------------------------------------------------
# The real browser engine
# ---------------------------------------------------------------------

browser=""
engine=""
for candidate in chromium google-chrome chromium-browser brave-browser \
                 microsoft-edge vivaldi; do
  if command -v "$candidate" >/dev/null 2>&1; then
    browser="$(command -v "$candidate")"
    engine="chromium"
    break
  fi
done
if [ -z "$browser" ]; then
  for candidate in firefox firefox-esr; do
    if command -v "$candidate" >/dev/null 2>&1; then
      browser="$(command -v "$candidate")"
      engine="firefox"
      break
    fi
  done
fi
if [ -z "$browser" ]; then
  show_error "HoMo Browser needs Chromium or Firefox, and neither was found."
  exit 1
fi

prepare_firefox_profile() {
  mkdir -p "$FIREFOX_PROFILE" || return 1
  # The profile is new on the first launch: skip the welcome screens, the
  # default-browser question and telemetry so the requested page is what the
  # full-screen window shows.
  if [ ! -f "$FIREFOX_PROFILE/user.js" ]; then
    cat > "$FIREFOX_PROFILE/user.js" <<'PREFS'
// HoMo Browser — the full-screen browser profile.
user_pref("browser.aboutwelcome.enabled", false);
user_pref("browser.shell.checkDefaultBrowser", false);
user_pref("browser.startup.page", 0);
user_pref("browser.startup.homepage_override.mstone", "ignore");
user_pref("startup.homepage_welcome_url", "");
user_pref("startup.homepage_welcome_url.additional", "");
user_pref("browser.sessionstore.resume_from_crash", false);
user_pref("browser.tabs.warnOnClose", false);
user_pref("datareporting.policy.dataSubmissionEnabled", false);
user_pref("toolkit.telemetry.reportingpolicy.firstRun", false);
PREFS
  fi
  return 0
}

if [ "$engine" = "chromium" ]; then
  mkdir -p "$PROFILE"
  args=(
    "--user-data-dir=$PROFILE"
    "--class=HoMoBrowser"
    "--name=HoMoBrowser"
    "--no-first-run"
    "--no-default-browser-check"
    "--disable-sync"
    "--password-store=basic"
    "--disable-features=TranslateUI"
    "--hide-crash-restore-bubble"
  )
  if [ -z "$WINDOWED" ]; then
    args+=("--start-fullscreen")
  else
    args+=("--window-size=1380,900")
  fi
  if [ "$use_local" = "https" ]; then
    # Only this isolated profile is launched with this flag, and only for the
    # local TLS server; the tunnel path above uses a valid certificate.
    args+=("--ignore-certificate-errors")
  fi
  args+=("$page")
  setsid "$browser" "${args[@]}" >> "$LOG" 2>&1 9>&- &
  if [ -z "$WINDOWED" ]; then
    log "opened $source in full-screen Chromium"
  else
    log "opened $source in a Chromium window"
  fi
  exit 0
fi

if ! prepare_firefox_profile; then
  show_error "Could not prepare HoMo Browser's Firefox profile.

Expected: $FIREFOX_PROFILE"
  exit 1
fi

# An earlier HoMo window may already hold the profile. Ask that instance for a
# window instead of starting a second one against the same profile.
if pgrep -f "$FIREFOX_PROFILE" >/dev/null 2>&1; then
  setsid "$browser" --profile "$FIREFOX_PROFILE" --new-window "$page" \
    >> "$LOG" 2>&1 9>&- &
  log "opened $source in the running full-screen Firefox"
  exit 0
fi

firefox_args=(--new-instance --profile "$FIREFOX_PROFILE")
if [ -z "$WINDOWED" ]; then
  # Kiosk is Firefox's real full screen: no toolbars, the page fills the
  # display. Alt+Left returns to the HoMo start page.
  firefox_args+=(--kiosk)
else
  firefox_args+=(--new-window)
fi
firefox_args+=("$page")
setsid "$browser" "${firefox_args[@]}" >> "$LOG" 2>&1 9>&- &
if [ -z "$WINDOWED" ]; then
  log "opened $source in full-screen Firefox"
else
  log "opened $source in a Firefox window"
fi
exit 0
