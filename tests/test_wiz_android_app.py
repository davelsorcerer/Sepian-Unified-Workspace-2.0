#!/usr/bin/env python3
"""Checks for the WiZ Lights Android app in android/WizLights.

No phone, SDK or network is needed. The checks read the app sources,
manifest and build script, and compare the rainbow palette and effect rules
with plugins/wiz_rainbow_plugin.py (the effect the app copies).
"""

import ast
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "android" / "WizLights"
PKG = APP / "src" / "com" / "sepian" / "wizlights"


def check(condition, message):
    print(("PASS: " if condition else "FAIL: ") + message)
    if not condition:
        raise AssertionError(message)


def read(path):
    return Path(path).read_text(encoding="utf-8")


def python_rainbow():
    tree = ast.parse(read(ROOT / "plugins" / "wiz_rainbow_plugin.py"))
    for node in tree.body:
        target = None
        value = None
        if isinstance(node, ast.AnnAssign):
            target = getattr(node.target, "id", "")
            value = node.value
        elif isinstance(node, ast.Assign):
            names = [getattr(item, "id", "") for item in node.targets]
            target = "RAINBOW" if "RAINBOW" in names else ""
            value = node.value
        if target == "RAINBOW" and value is not None:
            return ast.literal_eval(value)
    raise AssertionError("RAINBOW palette not found in wiz_rainbow_plugin.py")


# ---- rainbow palette matches the Python plugin ---------------------------
palette = python_rainbow()
client = read(PKG / "WizClient.java")
protocol = read(PKG / "WizProtocol.java")
service = read(PKG / "RainbowService.java")
activity = read(PKG / "MainActivity.java")
bluetooth = read(PKG / "WizBluetooth.java")
manifest = read(APP / "AndroidManifest.xml")
build_sh = read(APP / "build.sh")
dna = read(ROOT / "sepianDNA.md")

names_match = re.search(r"RAINBOW_NAMES\s*=\s*\{(.*?)\};", client, re.S)
check(names_match is not None, "WizClient has a RAINBOW_NAMES palette")
java_names = re.findall(r'"([a-z]+)"', names_match.group(1))
check(java_names == [name for name, _rgb in palette],
      "rainbow colour names match WizRainbowPlugin")

rgb_match = re.search(r"RAINBOW_RGB\s*=\s*\{(.*?)\n    \};", client, re.S)
check(rgb_match is not None, "WizClient has a RAINBOW_RGB palette")
java_rgb = [[int(a), int(b), int(c)] for a, b, c in
            re.findall(r"\{\s*(\d+),\s*(\d+),\s*(\d+)\s*\}", rgb_match.group(1))]
check(java_rgb == [list(rgb) for _name, rgb in palette],
      "rainbow RGB values match WizRainbowPlugin (7 colours)")
check(len(java_rgb) == 7, "rainbow has seven colours")

# ---- WiZ UDP protocol ----------------------------------------------------
check("PORT = 38899" in protocol and "PORT = WizProtocol.PORT" in client,
      "the app uses the WiZ UDP port 38899")
for method in ("getSystemConfig", "getPilot", "setPilot"):
    check(method in client or method in protocol,
          f"the app speaks the WiZ {method} method")
check("MIN_DIMMING = 10" in client, "brightness is clamped at 10 percent")
check("params.put(\"dimming\"" in client and "params.put(\"state\"" in client,
      "setColour sends state and dimming")
check("isLanIp" in protocol and "setBroadcast(true)" in client
      and "MulticastLock" in client,
      "discovery broadcasts on the LAN and validates LAN IPv4 addresses")

# ---- discovery finds bulbs reliably --------------------------------------
check("TRANSPORT_WIFI" in client and "findWifiNetwork" in client
      and "bindSocket(sock)" in client,
      "discovery binds its UDP socket to the Wi-Fi network (not mobile data)")
check("getLinkProperties" in client and "broadcastFor" in client,
      "discovery computes broadcast targets from the Wi-Fi subnet")
check("subnetHosts" in protocol and "for (int i = 1; i <= 254; i++)" in protocol,
      "discovery sweeps every host in the phone's /24 subnet by unicast")
check("PROBE_REGISTER" in protocol and "registration" in protocol
      and "phoneMac" in protocol and "register" in protocol,
      "discovery sends the WiZ registration discovery probe")
check("allSweepHosts" in protocol and "subnetHosts(ip)" in protocol
      and "wifiIps" in client and "sweepIps" in client,
      "discovery sweeps the /24 of every local Wi-Fi IP")
check("DiscoveryWorker" in client and "new DatagramSocket()" in client
      and "network.bindSocket(sock)" in client and "setReuseAddress(true)" in client
      and "new InetSocketAddress(port)" in client
      and 'DiscoveryWorker("wifi-bound", wifiNetwork, 0' in client
      and 'DiscoveryWorker("wifi-port", wifiNetwork, PORT' in client
      and 'DiscoveryWorker("any", null, 0' in client,
      "discovery runs Wi-Fi-bound, wildcard and port-38899 sockets together")
check("mergeDevices" in protocol and "mergeDevices(merged" in client,
      "replies from all discovery sockets are merged")
check("nextProbe = now + 700" in protocol,
      "discovery repeats probes while it listens")
check("savedIps" in activity and "WizClient.scan(appContext, 4000, known)" in activity,
      "Scan re-probes saved bulbs, scans Bluetooth and waits 4 seconds")
check("No Wi-Fi connection" in client and "Phone Wi-Fi IP" in activity,
      "Scan explains when Wi-Fi is off or no bulb answers")
check("isLanIp(ip)" in protocol and "PROBE_SYSTEM" in protocol
      and "PROBE_PILOT" in protocol,
      "WizProtocol probes with getSystemConfig and getPilot")

# ---- Bluetooth LE discovery ----------------------------------------------
check("BLE_COMPANY_ID = 0x0617" in protocol,
      "the app knows the WiZ Connected Bluetooth company ID 0x0617")
check("isWizBleAdvertisement" in protocol and "isWizBleName" in protocol
      and 'text.startsWith("wiz")' in protocol,
      "Bluetooth matching accepts the WiZ company ID and wiz names")
check("mergeBleDevice" in protocol and "sortBleDevices" in protocol
      and "bleDisplayName" in protocol and "bleMatchesMac" in protocol,
      "WizProtocol merges, names and matches Bluetooth devices")
check("BluetoothLeScanner" in bluetooth and "startScan(null, settings, callback)" in bluetooth
      and "stopScan(callback)" in bluetooth,
      "WizBluetooth runs a Bluetooth LE scan and stops it after the timeout")
check("getManufacturerSpecificData(" in bluetooth
      and "WizProtocol.BLE_COMPANY_ID" in bluetooth
      and "record.getDeviceName()" in bluetooth,
      "WizBluetooth reads the WiZ company ID and device name from the advertisement")
check("SCAN_MODE_LOW_LATENCY" in bluetooth and "onScanFailed" in bluetooth,
      "WizBluetooth uses a full-power scan and reports scan failures")
for hint in ("Bluetooth is off.", "This phone has no Bluetooth.",
             "Allow Nearby devices to scan Bluetooth.",
             "Turn on Location to scan Bluetooth."):
    check(hint in bluetooth, f"WizBluetooth explains: {hint}")
check("BLUETOOTH_SCAN" in bluetooth and "ACCESS_FINE_LOCATION" in bluetooth
      and "locationOn" in bluetooth,
      "WizBluetooth checks the scan permission and Location on Android 7-11")
check("WizBluetooth.scan(appContext, wait)" in client and "bluetoothThread.join" in client
      and "result.wifi = discover(context, timeoutMs, savedIps)" in client,
      "WizClient.scan runs the Bluetooth scan beside the Wi-Fi scan")
check("WizClient.scan(appContext, 4000, known)" in activity
      and "Nearby on Bluetooth" in activity and "renderBluetooth" in activity,
      "the Scan button shows WiZ devices found on Bluetooth")
check("bleMatchesMac" in activity and "bleDevices" in activity
      and "bluetoothNote" in activity,
      "Bluetooth devices that match a Wi-Fi bulb are not listed twice")
for permission in ("android.permission.BLUETOOTH_SCAN",
                   "android.permission.BLUETOOTH_CONNECT",
                   "android.permission.BLUETOOTH\"",
                   "android.permission.BLUETOOTH_ADMIN",
                   "android.permission.ACCESS_FINE_LOCATION",
                   "android.permission.NEARBY_WIFI_DEVICES"):
    check(permission in manifest, f"manifest requests {permission}")
check('android:usesPermissionFlags="neverForLocation"' in manifest
      and 'android:name="android.hardware.bluetooth_le"' in manifest,
      "manifest marks Bluetooth scan as not for location and BLE as optional")
check("BLUETOOTH_SCAN" in activity and "BLUETOOTH_CONNECT" in activity
      and "ACCESS_FINE_LOCATION" in activity,
      "Scan asks for Bluetooth (or Location on old Android) permissions")
check("--version-code 9 --version-name 1.8" in build_sh,
      "the app version is 1.8 (versionCode 9)")

# ---- bulb setup (ESP-TOUCH) ----------------------------------------------
provision = read(PKG / "WizProvision.java")
setup = read(PKG / "WizSetup.java")
check("ESPTOUCH_PORT = 7001" in provision,
      "bulb setup sends ESP-TOUCH packets to UDP port 7001")
check("GUIDE_CODE = {515, 514, 513, 512}" in provision,
      "the ESP-TOUCH guide code is 515, 514, 513, 512")
check("EXTRA_LEN = 40" in provision and "CRC_POLYNOM = 0x8c" in provision,
      "WizProvision uses the ESP-TOUCH length offset and CRC-8 table")
check("V2_APP_PORT = 18266" in provision and "V2_SYNC_LEN = 1048" in provision
      and "V2_SEQ_BASE = 128" in provision and "V2_SEQ_SIZE_BASE = 1072" in provision
      and "v2Blocks(" in provision and "v2Head(" in provision
      and "parseAck(" in provision,
      "WizProvision encodes ESP-TOUCH V2 blocks and reads the bulb answer")
check("WizProvision.v2Blocks(" in setup and "WizProvision.V2_APP_PORT" in setup
      and "V2_PHASE_MS" in setup and "WizProvision.GUIDE_CODE" in setup,
      "WizSetup sends both the ESP-TOUCH V2 and V1 encodings")
check("MulticastLock" in setup and "parseAck(" in setup
      and "V2_ACK_PORT" in setup and "onAnswered" in setup,
      "WizSetup listens on port 18266 for the bulb answer")
check("frequency >= 4900" in activity and "5 GHz" in activity,
      "setup stops when the phone is on the 5 GHz Wi-Fi band")
check("packetLengths(" in provision and "dataCodes(" in provision
      and "dataCodeLengths(" in provision and "validate(" in provision
      and "payload(" in provision and "parseBssid(" in provision,
      "WizProvision encodes, validates and builds the broadcast payloads")
check("WizClient.discover(" in setup and "TIMEOUT_MS = 60000" in setup
      and "POLL_INTERVAL_MS = 5000" in setup,
      "WizSetup polls Wi-Fi discovery while it sends the credentials")
check("WizProvision.packetLengths(" in setup and "WizProvision.payload(" in setup
      and "WizProvision.ESPTOUCH_PORT" in setup,
      "WizSetup sends the WizProvision packet lengths on port 7001")
check("setBroadcast(true)" in setup and "wifi.bindSocket(socket)" in setup
      and "255.255.255.255" in setup,
      "setup broadcasts on the Wi-Fi network")
check("WifiManager" in setup and "getConnectionInfo()" in setup
      and "getBSSID()" in setup and "localWifiIp" in setup,
      "WizSetup reads the phone Wi-Fi name, BSSID and IP")
check("hasLocationPermission" in setup and "ACCESS_FINE_LOCATION" in setup,
      "WizSetup checks the Location permission for the SSID and BSSID")
check("No new bulb joined Wi-Fi in 60 seconds" in setup
      and "Bulb joined Wi-Fi" in setup,
      "setup reports a joined bulb or explains the timeout")
check("Set up a bulb" in activity and "Set up bulb" in activity
      and "Stop setup" in activity,
      "the screen has the bulb setup card and buttons")
check("setupBulb()" in activity and "stopSetup()" in activity
      and "finishSetup(" in activity and "setupTask.stop()" in activity,
      "setup starts, stops and saves the joined bulb")
check("new WizSetup(" in activity and "mergeDevice(fresh)" in activity,
      "a newly joined bulb is merged into the saved lights")
check("setupSsidInput" in activity and "setupPwdInput" in activity
      and "TYPE_TEXT_VARIATION_PASSWORD" in activity,
      "the setup fields take the Wi-Fi name and hidden password")
check("PERMISSION_LOCATION" in activity and "ACCESS_FINE_LOCATION" in activity,
      "setup asks for Location when it cannot read the Wi-Fi details")
check("pulses blue" in activity and "1 to 2 seconds apart" in activity
      and "2.4 GHz" in activity,
      "the setup card explains pairing mode and the 2.4 GHz Wi-Fi")
check("bleSelected" in activity and "pruneBleSelection" in activity
      and "bleSelectionChanged" in activity and "selected" in activity,
      "Bluetooth lights are selectable in the scan list")
check("Tap a Bluetooth light to select it for setup" in activity
      and "Selected for setup:" in activity and "CheckBox" in activity,
      "selecting a Bluetooth light marks it for setup")
check("List<WizProtocol.BleDevice> targets" in activity
      and "knownMacs, targets, new WizSetup.Listener()" in activity
      and "targetNote" in activity,
      "selected Bluetooth lights are passed to setup")
check("List<WizProtocol.BleDevice> bleTargets" in setup and "bleMatchesMac" in setup
      and "Selected Bluetooth light joined Wi-Fi" in setup
      and "New light joined Wi-Fi" in setup,
      "setup matches the joined light to the selected Bluetooth light")

# ---- rainbow effect rules (same as WizRainbowPlugin) ---------------------
check("EXTRA_INTERVAL_MS" in service and "3000L" in service,
      "rainbow interval defaults to 3 seconds")
check("\"all\".equals(newMode) ? \"all\" : \"chase\"" in service,
      "rainbow has chase and all modes")
check("sendColour(device.ip, RGB[0])" in service and "allPos.put(\"rainbow\", 1)" in service,
      "start sets every light to red before the walk")
check("advance()" in service and "worker.postDelayed(ticker, effectTick())" in service,
      "the service advances on each interval")
check("indices.put(device.ip, pos)" in service and "cursors.put(\"rainbow\", (cursor + 1) % group.size())" in service,
      "chase moves one light per step and keeps the others")
check("allPos.put(\"rainbow\", (pos + 1) % count)" in service and "for (WizProtocol.Device device : group)" in service,
      "all mode moves every light together")
check("ACTION_STOP" in service and "\"Rainbow stopped.\"" in service,
      "stop leaves the lights on their current colour")
check("FOREGROUND_SERVICE_TYPE_DATA_SYNC" in service and "PARTIAL_WAKE_LOCK" in service,
      "service is a foreground service with a wake lock")
check("stepNow()" in service and "setInterval(" in service and "setBrightness(" in service,
      "service supports step, live interval and brightness changes")

# ---- effects and colour selection ---------------------------------------
for name in ("rainbow", "fire", "fade", "party", "police", "strobe",
             "candle", "breathe"):
    check(f'"{name}"' in client and f'"{name}"' in service,
          f"the app has the {name} effect")
check("EXTRA_EFFECT" in service and "EXTRA_COLOUR" in service
      and "advanceFire(" in service and "advanceFade(" in service
      and "advanceParty(" in service and "advancePolice(" in service
      and "advanceStrobe(" in service and "advanceCandle(" in service
      and "advanceBreathe(" in service,
      "the service runs all the effects")
check("EXTRA_LIGHT_EFFECTS" in service and "setLightEffects(" in service
      and "groupByEffect()" in service and "lightEffects.putAll(" in service
      and "periodOf(" in service,
      "the service runs a separate effect for each light")
check("Effect for each light" in activity and "chooseLightEffect(" in activity
      and "lightEffects" in activity and "lightEffectsJson()" in activity
      and "EXTRA_LIGHT_EFFECTS, lightEffectsJson()" in activity
      and "setLightEffects(" in activity,
      "the screen can pick a separate effect for each selected light")
check("PALETTE_NAMES" in client and "PALETTE_RGB" in client
      and "chooseColour(" in activity and "refreshColourButtons()" in activity,
      "the screen has a colour palette that sets the selected lights")
check("Tap a colour to set every selected light" in activity
      and "selectedColourRgb()" in activity
      and "EXTRA_COLOUR, selectedColourRgb()" in activity,
      "tapping a colour sets the lights and saves the colour")
for label in ("Fire: red and orange flicker", "Fade: blend the selected colour",
              "Party: random bright colours", "Police: red and blue alternate",
              "Strobe: white flashes", "Candle: slow warm flicker",
              "Breathe: the selected colour"):
    check(label in client and "EFFECT_LABELS" in activity
          and "effectGroup.addView(rb)" in activity,
          f"screen has effect choice {label!r}")

# ---- app screen and manifest ---------------------------------------------
for label in ("Scan for lights", "Start rainbow", "Stop rainbow", "Next colour",
              "All on", "All off", "Chase: one light at a time",
              "All together: every light the same colour"):
    check(label in activity, f"screen has {label!r}")
check("bindService" in activity and "startForegroundService(start)" in activity,
      "activity binds to the rainbow service")
check("devicesJson(targets)" in activity and "sharedSelection" not in activity,
      "selected lights are sent to the service")
for permission in ("android.permission.INTERNET", "android.permission.ACCESS_WIFI_STATE",
                   "android.permission.NEARBY_WIFI_DEVICES",
                   "android.permission.CHANGE_WIFI_MULTICAST_STATE",
                   "android.permission.WAKE_LOCK",
                   "android.permission.FOREGROUND_SERVICE",
                   "android.permission.FOREGROUND_SERVICE_DATA_SYNC",
                   "android.permission.POST_NOTIFICATIONS"):
    check(permission in manifest, f"manifest requests {permission}")
check('android:name=".RainbowService"' in manifest
      and 'android:foregroundServiceType="dataSync"' in manifest,
      "manifest declares the rainbow foreground service")
check('android:name=".MainActivity"' in manifest
      and "android.intent.category.LAUNCHER" in manifest,
      "manifest declares the launcher activity")
check("NEARBY_WIFI_DEVICES" in activity and "onRequestPermissionsResult" in activity
      and "startScan()" in activity and "PERMISSION_NEARBY" in activity,
      "Scan asks for the Nearby devices permission on Android 13+")
check("Allow local" in activity and "add a light by IP above" in activity,
      "the no-lights hint names the WiZ local control setting")

# ---- build script and APK ------------------------------------------------
check("dist/HoMoRainbow.apk" in build_sh and "--release 11" in build_sh,
      "build.sh builds dist/HoMoRainbow.apk with the local toolchain")
check('--java "$ROOT/build/gen"' in build_sh,
      "build.sh generates R.java before javac (R.drawable.ic_rainbow)")
apk = APP / "dist" / "HoMoRainbow.apk"
if apk.exists():
    check(apk.stat().st_size > 10000, "HoMoRainbow.apk is not empty")
    with zipfile.ZipFile(apk) as bundle:
        names = set(bundle.namelist())
    check("AndroidManifest.xml" in names and "classes.dex" in names,
          "HoMoRainbow.apk has a manifest and classes.dex")
    check(any(name.startswith("res/") and name.endswith(".png") for name in names),
          "HoMoRainbow.apk has the launcher icon")
    check(apk.with_suffix(".apk.idsig").exists() or "META-INF" in names
          or any(name.startswith("META-INF") for name in names),
          "HoMoRainbow.apk has signature files")
else:
    print("SKIP: HoMoRainbow.apk not built yet")

strings_xml = read(APP / "res" / "values" / "strings.xml")
check('<string name="app_name">HoMo Rainbow</string>' in strings_xml,
      "the app name is HoMo Rainbow")
check('label("HoMo Rainbow"' in activity,
      "the screen title is HoMo Rainbow")
check('.setContentTitle("HoMo Rainbow")' in service,
      "the rainbow notification says HoMo Rainbow")
check("HoMo Rainbow Android app" in dna and "android/WizLights" in dna
      and "tests/test_wiz_android_app.py" in dna,
      "sepianDNA.md docs map names the HoMo Rainbow app")

# ---- public download page ------------------------------------------------
page = read(ROOT / "web" / "downloads.html")
web_apk = ROOT / "web" / "homo-rainbow.apk"
server = read(ROOT / "sepian_web.py")
check('href="/static/homo-rainbow.apk?v=1.8"' in page
      and 'download="HoMoRainbow.apk"' in page,
      "download page links /static/homo-rainbow.apk with a cache-busting version")
check("Download HoMo Rainbow" in page and "HoMo Rainbow" in page
      and "WiZ Lights" not in page
      and "Little Tom's Big Tape" in page and "Tape Measure" not in page
      and 'href="/static/tape-measure.apk"' in page,
      "download page lists HoMo Rainbow and Little Tom's Big Tape")
strings_xml = read(ROOT / "TapeMeasure" / "app" / "src" / "main" / "res" / "values" / "strings.xml")
check('name="app_name">Little Tom\\\'s Big Tape</string>' in strings_xml,
      "the tape measure app name is Little Tom's Big Tape")
check("Scan for lights" in page and "rainbow" in page.lower(),
      "download page explains Scan and the rainbow effect")
check("Nearby devices" in page and "Allow local" in page,
      "download page explains the Wi-Fi and permission hints for Scan")
check("Nearby on Bluetooth" in page and "Bluetooth scan" in page
      and "version 1.8" in page
      and "static/homo-rainbow.apk?v=1.8" in page,
      "download page explains Bluetooth discovery and shows version 1.8")
check("both ESP-TOUCH encodings" in page and "5 GHz band" in page,
      "download page explains the V1 and V2 encodings and the 2.4 GHz rule")
check("Set up a bulb" in page and "pulses blue" in page and "2.4 GHz" in page
      and "85 KB" in page,
      "download page explains the bulb setup flow")
check("Bluetooth light to select it for setup" in page
      and "selected light\n      joins Wi-Fi" in page,
      "download page explains selecting a Bluetooth light for setup")
check("Pick a colour" in page and "Effects" in page and "Strobe" in page
      and "Candle" in page and "Breathe" in page,
      "download page explains the colour buttons and the effects")
check("WizBluetooth" in dna and "0x0617" in dna and "Nearby on Bluetooth" in dna,
      "sepianDNA.md docs map names WiZ Bluetooth discovery")
check("web/homo-rainbow.apk" in build_sh,
      "build.sh copies the signed APK to web/homo-rainbow.apk")
check(web_apk.exists() and apk.exists()
      and web_apk.read_bytes() == apk.read_bytes(),
      "web/homo-rainbow.apk is the current signed APK")
check('add_get("/downloads", downloads_page)' in server
      and 'add_get("/tape-measure", old_downloads_page)' in server
      and server.count('"/downloads"') >= 4,
      "the one downloads page is /downloads and stays open, and the old "
      "/tape-measure link redirects to it")

# ---- live discovery logic on a desktop JVM -------------------------------
jdk = ROOT.parent / "android-toolchain" / "jdk" / "bin"
javac = jdk / "javac" if (jdk / "javac").exists() else shutil.which("javac")
java = jdk / "java" if (jdk / "java").exists() else shutil.which("java")
if javac and java:
    with tempfile.TemporaryDirectory(prefix="wizlights_test_") as tmp:
        subprocess.run([str(javac), "-d", tmp, str(PKG / "WizProtocol.java"),
                        str(PKG / "WizProvision.java"),
                        str(APP / "test" / "WizProtocolTest.java"),
                        str(APP / "test" / "WizProvisionTest.java")],
                       check=True, capture_output=True, text=True)
        run = subprocess.run([str(java), "-cp", tmp,
                              "com.sepian.wizlights.WizProtocolTest"],
                             check=True, capture_output=True, text=True)
        run2 = subprocess.run([str(java), "-cp", tmp,
                               "com.sepian.wizlights.WizProvisionTest"],
                              check=True, capture_output=True, text=True)
    check("All WizProtocol checks passed" in run.stdout,
          "WizProtocolTest finds a fake bulb over UDP (broadcast, sweep, unicast)")
    check("All WizProvision checks passed" in run2.stdout,
          "WizProvisionTest encodes and decodes ESP-TOUCH credentials")
else:
    print("SKIP: no JDK found; WizProtocolTest was not run")

print("All WiZ Lights Android checks passed.")
