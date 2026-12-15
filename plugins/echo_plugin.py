#!/usr/bin/env python3
"""
plugins/echo_plugin.py - Amazon Echo (Alexa) control

Controls Echo devices through the unofficial Alexa API, using the same
library Home Assistant's alexa_media integration uses (alexapy). The
approach is the same one HA takes:

  1. AlexaLogin signs in to Amazon with the account email/password (plus an
     optional TOTP seed so 2FA is answered automatically) and persists the
     session cookies.
  2. The cookie file is reused on every later start, so Adam does not sign
     in again and Amazon is not asked for a new OTP each time.
  3. Commands go out as Alexa "sequences" (the behaviours API), which is how
     announcements, TTS, volume and transport controls reach the speaker.

Alexa has no official API. Like HA's integration, this can stop working
whenever Amazon changes something.

Configuration (plugins/plugin_config.json or config/config.json):
  "EchoPlugin": {
    "enabled": true,
    "config": {
      "email": "${ECHO_EMAIL}",
      "password": "${ECHO_PASSWORD}",
      "otp_secret": "${ECHO_OTP_SECRET}",   # 2SV authenticator seed, spaces ok
      "amazon_domain": "amazon.com",
      "data_dir": "~/sepian_server_mount/echo",
      "default_device": "Kitchen",
      "devices": [],                        # optional [{name, serial}]
      "timeout": 45
    }
  }

To get otp_secret: Amazon -> Login & Security -> Two-Step Verification ->
add a new authenticator app -> "can't scan the barcode" -> use the long
key it shows. Without it, sign-in needs a 2FA code typed in by hand and
will report that it needs one.

Commands:
  list_devices  announce      speak       command     routine
  volume        play          pause       next        previous
  stop          dnd           status      login
"""

import asyncio
import json
import os
import re
import threading
import time

from sepian_plugin import SepianPlugin

try:
    from alexapy import AlexaAPI, AlexaLogin
    _ALEXAPY_ERROR = None
except Exception as _e:  # missing dependency (or a broken install of it)
    AlexaAPI = None
    AlexaLogin = None
    _ALEXAPY_ERROR = _e


def _expand_env(value):
    """Expand ${VAR} references from the process environment.

    Same contract as the Home Assistant plugin: only strings are expanded,
    '$$' is a literal '$', and an unresolved ${VAR} becomes empty rather
    than a bogus literal credential.
    """
    if isinstance(value, str):
        expanded = value.replace("$$", "__SEPIAN_DOLLAR__")
        expanded = os.path.expandvars(expanded)
        expanded = expanded.replace("__SEPIAN_DOLLAR__", "$")
        expanded = re.sub(r"\$\{[A-Za-z_][A-Za-z0-9_]*\}", "", expanded)
        return expanded
    if isinstance(value, dict):
        return {k: _expand_env(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_expand_env(v) for v in value]
    return value


class _EchoDevice:
    """The handful of attributes AlexaAPI reads off a device object.

    HA has a full AlexaClient media_player entity here. The API only ever
    touches these five attributes, so a plugin can stay a plain plugin.
    """

    def __init__(self, device):
        self.device_serial_number = (device.get("serial") or "").strip()
        self._device_type = (device.get("type") or "ECHO").strip() or "ECHO"
        self._device_family = (device.get("family") or "ECHO").strip() or "ECHO"
        self._locale = (device.get("locale") or "en-US").strip() or "en-US"
        self._cluster_members = device.get("cluster_members") or []


class _LoopThread:
    """A private asyncio loop, because the plugin host calls us synchronously."""

    def __init__(self):
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self._run, daemon=True,
                                       name="echo-plugin-loop")
        self.thread.start()

    def _run(self):
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    def submit(self, coro, timeout):
        future = asyncio.run_coroutine_threadsafe(coro, self.loop)
        return future.result(timeout)

    def stop(self):
        try:
            self.loop.call_soon_threadsafe(self.loop.stop)
        except Exception:
            pass


class EchoPlugin(SepianPlugin):

    def get_description(self) -> str:
        return ("Amazon Echo control via the unofficial Alexa API "
                "(alexapy, the library Home Assistant's alexa_media uses): "
                "announcements, TTS, volume, transport, routines, DND.")

    def get_commands(self) -> list:
        return [
            "list_devices",
            "announce",
            "speak",
            "command",
            "routine",
            "volume",
            "play",
            "pause",
            "next",
            "previous",
            "stop",
            "dnd",
            "status",
            "login",
        ]

    def get_default_config(self) -> dict:
        return {
            "email": "",
            "password": "",
            "otp_secret": "",
            "amazon_domain": "amazon.com",
            "data_dir": "~/sepian_server_mount/echo",
            "credentials_file": "~/sepian_server_mount/echo_credentials.json",
            "default_device": "",
            "devices": [],
            "timeout": 45,
            "credentials_file": "~/sepian_server_mount/echo_credentials.json",
        }

    def __init__(self):
        super().__init__()
        self._loop_thread = None
        self._login = None
        self._devices = []
        self._devices_at = 0.0
        self._lock = threading.Lock()
        # Fill in the defaults so a command run before the config file is
        # applied reports "not configured" instead of an AttributeError.
        self.on_config_update()

    def on_config_update(self):
        cfg = _expand_env(self.config or {})

        self.email = (cfg.get("email") or "").strip()
        self.password = (cfg.get("password") or "").strip()
        # Amazon shows the seed in groups of four with spaces; alexapy strips
        # them itself but only from the string it is given.
        self.otp_secret = re.sub(r"\s+", "", str(cfg.get("otp_secret") or ""))
        self.domain = (cfg.get("amazon_domain") or "amazon.com").strip() or "amazon.com"
        self.data_dir = os.path.expanduser(
            (cfg.get("data_dir") or "~/sepian_server_mount/echo").strip())
        self.default_device = (cfg.get("default_device") or "").strip()
        self.configured_devices = cfg.get("devices") or []
        self.credentials_file = os.path.expanduser(
            (cfg.get("credentials_file")
             or "~/sepian_server_mount/echo_credentials.json").strip())
        self._credentials_error = ""
        if not (self.email and self.password and self.otp_secret):
            self._load_credentials_file()
        try:
            self.timeout = float(cfg.get("timeout", 45))
        except (TypeError, ValueError):
            self.timeout = 45.0

        # A config change means new credentials: drop the old session so the
        # next command signs in again rather than reusing a stale cookie.
        with self._lock:
            login, self._login = self._login, None
            self._devices = []
            self._devices_at = 0.0
        if login is not None:
            self._forget_login(login)

    def _load_credentials_file(self):
        """Fill missing credentials from the secret JSON file.

        Kept in a file with 0600 permissions rather than in
        plugin_config.json, so the Amazon password never sits in the
        repository config. Same convention as the Gmail app password.
        Values already supplied through the environment (${ECHO_EMAIL})
        win; only blanks are filled here.
        """
        path = self.credentials_file
        if not path:
            return
        if not os.path.exists(path):
            return
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError) as e:
            self._credentials_error = f"{path}: {e}"
            return
        if not isinstance(data, dict):
            self._credentials_error = f"{path} must contain a JSON object"
            return
        if not self.email:
            self.email = str(data.get("email") or "").strip()
        if not self.password:
            self.password = str(data.get("password") or "").strip()
        if not self.otp_secret:
            self.otp_secret = re.sub(r"\s+", "",
                                     str(data.get("otp_secret") or ""))

    # ------------------------------------------------------------------
    # Session handling (the part copied from alexa_media, minus HA's config
    # entries): sign in once, persist cookies, reuse them afterwards.
    # ------------------------------------------------------------------

    def _outputpath(self, path):
        return os.path.join(self.data_dir, path)

    def _ensure_data_dir(self):
        os.makedirs(self.data_dir, exist_ok=True)
        # alexapy writes its cookie file as ".storage/alexa_media.<email>.cookies".
        os.makedirs(os.path.join(self.data_dir, ".storage"), exist_ok=True)

    def _cookie_file(self):
        return os.path.join(self.data_dir, ".storage",
                            f"alexa_media.{self.email}.cookies")

    def _forget_login(self, login):
        async def _close():
            try:
                await login.close()
            except Exception:
                pass
        try:
            self._submit(_close())
        except Exception:
            pass

    def _loop(self):
        if self._loop_thread is None:
            self._loop_thread = _LoopThread()
        return self._loop_thread

    def _submit(self, coro, timeout=None):
        return self._loop().submit(coro, timeout or self.timeout)

    async def _ensure_login(self):
        # The credentials file may have been filled in after the config was
        # loaded (the app only reads it on config updates), so read it again
        # before reporting missing credentials.
        if not (self.email and self.password):
            self._load_credentials_file()
        if AlexaLogin is None:
            raise RuntimeError(
                f"alexapy is not installed ({_ALEXAPY_ERROR}). Run: "
                f"pip install alexapy  (Home Assistant's Alexa integration "
                f"uses the same library).")

        login = self._login
        if login is not None:
            status = login.status or {}
            session = getattr(login, "session", None)
            if status.get("login_successful") and session is not None \
                    and not session.closed:
                return login

        if not self.email:
            detail = f" ({self._credentials_error})" if self._credentials_error else ""
            raise RuntimeError(
                f"EchoPlugin has no Amazon email. Put email, password and "
                f"otp_secret in {self.credentials_file}{detail}, or set "
                f"ECHO_EMAIL / ECHO_PASSWORD / ECHO_OTP_SECRET.")
        if not self.password and not os.path.exists(self._cookie_file()):
            detail = f" ({self._credentials_error})" if self._credentials_error else ""
            raise RuntimeError(
                f"EchoPlugin has no Amazon password and no saved session. "
                f"Put it in {self.credentials_file}{detail}, or set "
                f"ECHO_PASSWORD.")

        self._ensure_data_dir()
        login = AlexaLogin(
            url=self.domain,
            email=self.email,
            password=self.password,
            outputpath=self._outputpath,
            otp_secret=self.otp_secret,
            oauth_login=False,
        )
        cookies = await login.load_cookie()
        await login.login(cookies=cookies)

        status = login.status or {}
        if not status.get("login_successful"):
            raise RuntimeError(self._login_error(status))

        await login.save_cookiefile()
        self._login = login
        return login

    @staticmethod
    def _login_error(status):
        """Explain an unsuccessful Amazon login the way alexa_media does."""
        message = (status.get("message") or "").strip()
        if status.get("captcha_required"):
            return ("Amazon asked for a captcha. Open the Alexa app or "
                    "amazon.com once, solve it there, then run login again.")
        if status.get("securitycode_required") or status.get("verificationcode_required"):
            return ("Amazon asked for a two-step verification code. Add the "
                    "2SV authenticator seed as otp_secret (ECHO_OTP_SECRET) so "
                    "Adam can answer it automatically.")
        if status.get("authselect_required") or status.get("claimspicker_required"):
            return (f"Amazon requires choosing a verification method"
                    f"{': ' + message if message else ''}. Sign in once in a "
                    f"browser on this machine / use the Alexa app, then try "
                    f"again.")
        if status.get("ap_error") or status.get("action_required"):
            return f"Amazon rejected the login: {message or 'action required'}"
        return f"Amazon login did not succeed ({status or 'no status'})"

    async def _load_devices(self, login, refresh=False):
        if not refresh and self._devices and time.time() - self._devices_at < 300:
            return self._devices
        raw = await AlexaAPI.get_devices(login)
        devices = []
        for item in raw or []:
            serial = (item.get("serialNumber") or "").strip()
            if not serial:
                continue
            devices.append({
                "name": (item.get("accountName") or serial).strip(),
                "serial": serial,
                "type": item.get("deviceType"),
                "family": item.get("deviceFamily"),
                "locale": item.get("locale"),
                "online": item.get("online"),
                "cluster_members": item.get("clusterMembers") or [],
            })
        for extra in self.configured_devices or []:
            if isinstance(extra, dict) and extra.get("serial"):
                name = (extra.get("name") or extra["serial"]).strip()
                match = next((d for d in devices
                              if d["serial"] == extra["serial"]), None)
                if match:
                    match["name"] = name
                else:
                    devices.append({"name": name, "serial": extra["serial"],
                                    "type": extra.get("type") or "ECHO",
                                    "family": extra.get("family") or "ECHO"})
        self._devices = devices
        self._devices_at = time.time()
        return devices

    def _pick_device(self, devices, wanted):
        """Resolve a name, serial or accountName to one device."""
        wanted = (wanted or self.default_device or "").strip()
        if not devices:
            raise RuntimeError(
                "Amazon returned no Echo devices for this account.")
        if not wanted:
            return devices[0]

        needle = wanted.lower()
        for device in devices:
            if device["serial"].lower() == needle:
                return device
        for device in devices:
            if (device.get("name") or "").lower() == needle:
                return device
        for device in devices:
            name = (device.get("name") or "").lower()
            if needle in name or name in needle:
                return device

        names = ", ".join(sorted(d.get("name") or d["serial"] for d in devices))
        raise RuntimeError(f"No Echo matching {wanted!r}. Known devices: {names}")

    async def _api(self, device_name):
        login = await self._ensure_login()
        devices = await self._load_devices(login)
        device = self._pick_device(devices, device_name)
        return AlexaAPI(_EchoDevice(device), login), device

    # ------------------------------------------------------------------
    # Command plumbing
    # ------------------------------------------------------------------

    def _ok(self, **extra):
        out = {"ok": True}
        out.update(extra)
        return out

    def _fail(self, error, **extra):
        out = {"ok": False, "error": error}
        out.update(extra)
        return out

    def execute(self, command, args):
        handler = getattr(self, f"_cmd_{command}", None)
        if handler is None:
            return self._fail(f"Unknown command: {command}")
        if AlexaAPI is None and command != "list_devices":
            return self._fail(
                f"alexapy is not installed ({_ALEXAPY_ERROR}). "
                f"Run: pip install alexapy")
        try:
            return handler(args or {}) or self._fail("No result")
        except Exception as e:
            return self._fail(f"{type(e).__name__}: {e}")

    # ------------------------------------------------------------------
    # Commands
    # ------------------------------------------------------------------

    def _cmd_list_devices(self, args):
        if AlexaAPI is None:
            return self._fail(
                f"alexapy is not installed ({_ALEXAPY_ERROR}). "
                f"Run: pip install alexapy")

        async def run():
            login = await self._ensure_login()
            devices = await self._load_devices(login, refresh=bool(args.get("refresh")))
            return devices

        devices = self._submit(run())
        listing = [{"name": d.get("name"), "serial": d["serial"],
                    "type": d.get("type"), "family": d.get("family"),
                    "online": d.get("online")} for d in devices]
        self.notify_status(f"Echo: {len(listing)} devices")
        return self._ok(count=len(listing), devices=listing)

    def _cmd_announce(self, args):
        message = (args.get("message") or args.get("text") or "").strip()
        if not message:
            return self._fail("message is required for announce")
        method = (args.get("method") or "all").strip().lower()
        if method not in ("all", "speak", "show"):
            method = "all"
        title = (args.get("title") or "Announcement").strip()

        async def run():
            api, device = await self._api(args.get("device"))
            await api.send_announcement(message, method=method, title=title)
            return device

        device = self._submit(run())
        self.notify_status(f"Echo: announced on {device['name']}")
        return self._ok(device=device["name"], message=message, method=method)

    def _cmd_speak(self, args):
        message = (args.get("message") or args.get("text") or "").strip()
        if not message:
            return self._fail("message is required for speak")
        if not message.startswith("alexa.cannedtts.speak") and len(message) > 1000:
            return self._fail("message is too long for Alexa TTS (max ~1000 chars)")

        async def run():
            api, device = await self._api(args.get("device"))
            await api.send_tts(message)
            return device

        device = self._submit(run())
        self.notify_status(f"Echo: speaking on {device['name']}")
        return self._ok(device=device["name"], message=message)

    def _cmd_command(self, args):
        text = (args.get("text") or args.get("command") or "").strip()
        if not text:
            return self._fail("text is required for command, e.g. 'play jazz'")

        async def run():
            api, device = await self._api(args.get("device"))
            await api.run_custom(text)
            return device

        device = self._submit(run())
        self.notify_status(f"Echo: '{text}' on {device['name']}")
        return self._ok(device=device["name"], text=text)

    def _cmd_routine(self, args):
        name = (args.get("name") or args.get("utterance") or "").strip()
        if not name:
            return self._fail("name is required for routine (the routine's utterance)")

        async def run():
            api, device = await self._api(args.get("device"))
            await api.run_routine(name)
            return device

        device = self._submit(run())
        self.notify_status(f"Echo: routine '{name}'")
        return self._ok(device=device["name"], routine=name)

    def _cmd_volume(self, args):
        level = args.get("level", args.get("volume"))
        delta = args.get("delta")

        async def run():
            api, device = await self._api(args.get("device"))
            value = None
            if level is None and delta is not None:
                # Ask the player what it is at, then move by delta.
                state = await api.get_state() or {}
                info = (state.get("playerInfo") or {})
                current = info.get("volume")
                if current is None:
                    raise RuntimeError(
                        "could not read the current volume, pass an absolute level")
                value = max(0.0, min(1.0, float(current) + float(delta) / 100.0))
            else:
                raw = level if level is not None else 50
                try:
                    pct = float(raw)
                except (TypeError, ValueError):
                    raise RuntimeError("level must be a number 0..100")
                if pct > 1.0:            # accept both 0..1 and 0..100
                    pct = pct / 100.0
                value = max(0.0, min(1.0, pct))
            await api.set_volume(value)
            return device, value

        device, value = self._submit(run())
        self.notify_status(f"Echo: {device['name']} volume {int(round(value * 100))}%")
        return self._ok(device=device["name"], volume=int(round(value * 100)))

    def _transport(self, args, method):
        async def run():
            api, device = await self._api(args.get("device"))
            await getattr(api, method)()
            return device

        device = self._submit(run())
        self.notify_status(f"Echo: {method} on {device['name']}")
        return self._ok(device=device["name"], action=method)

    def _cmd_play(self, args):
        return self._transport(args, "play")

    def _cmd_pause(self, args):
        return self._transport(args, "pause")

    def _cmd_next(self, args):
        return self._transport(args, "next")

    def _cmd_previous(self, args):
        return self._transport(args, "previous")

    def _cmd_stop(self, args):
        return self._transport(args, "stop")

    def _cmd_dnd(self, args):
        state = args.get("state", args.get("enabled", True))
        if isinstance(state, str):
            state = state.strip().lower() in ("1", "true", "on", "yes", "enable")

        async def run():
            api, device = await self._api(args.get("device"))
            await api.set_dnd_state(bool(state))
            return device

        device = self._submit(run())
        self.notify_status(
            f"Echo: DND {'on' if state else 'off'} on {device['name']}")
        return self._ok(device=device["name"], dnd=bool(state))

    def _cmd_status(self, args):
        async def run():
            api, device = await self._api(args.get("device"))
            state = await api.get_state() or {}
            return device, state

        device, state = self._submit(run())
        info = state.get("playerInfo") or {}
        return self._ok(
            device=device["name"],
            serial=device["serial"],
            volume=int(round(float(info.get("volume", 0)) * 100)),
            muted=bool(info.get("muted")),
            state=info.get("state"),
            title=((info.get("mainArt") or {}).get("title")),
            artist=((info.get("mainArt") or {}).get("artistName")),
        )

    def _cmd_login(self, args):
        """Force a fresh sign-in (e.g. after changing credentials or 2FA)."""
        with self._lock:
            login, self._login = self._login, None
        if login is not None:
            self._forget_login(login)

        async def run():
            login_obj = await self._ensure_login()
            devices = await self._load_devices(login_obj, refresh=True)
            return login_obj, devices

        login_obj, devices = self._submit(run())
        status = login_obj.status or {}
        self.notify_status(f"Echo: signed in, {len(devices)} devices")
        return self._ok(
            email=self.email,
            cookie_file=self._cookie_file(),
            status={k: v for k, v in status.items() if isinstance(v, (str, bool))},
            devices=[d.get("name") for d in devices],
        )

    # ------------------------------------------------------------------
    # Voice hook: only phrases that are unmistakably about the Echo.
    # ------------------------------------------------------------------

    def handle_voice_command(self, text):
        t = (text or "").strip()
        low = t.lower()
        if not any(word in low for word in ("echo", "alexa", "announce")):
            return None

        m = re.search(r"(?:announce|say)\s+(?:on\s+the\s+\w+\s+)?(?:that\s+)?(.+)$",
                      t, re.IGNORECASE)
        if m and ("echo" in low or "alexa" in low or "announce" in low):
            message = m.group(1).strip().strip('"').strip("'")
            if message:
                result = self.execute("announce", {"message": message})
                if result.get("ok"):
                    return f"Announced on the {result.get('device')}"
                return f"Error: {result.get('error')}"

        if re.search(r"\b(volume|louder|quieter)\b", low):
            up = "louder" in low or "up" in low
            result = self.execute("volume", {"delta": 10 if up else -10})
            if result.get("ok"):
                return f"Echo volume now {result.get('volume')}%"
            return f"Error: {result.get('error')}"

        return None
