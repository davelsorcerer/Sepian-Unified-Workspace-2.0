package com.sepian.wizlights;

import android.content.Context;
import android.net.ConnectivityManager;
import android.net.LinkAddress;
import android.net.LinkProperties;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.net.wifi.WifiManager;

import org.json.JSONObject;

import java.io.IOException;
import java.net.DatagramPacket;
import java.net.DatagramSocket;
import java.net.Inet4Address;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.InterfaceAddress;
import java.net.NetworkInterface;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * Direct WiZ control over the local network using UDP port 38899.
 * No cloud account or extra library is needed.
 */
final class WizClient {
    static final int PORT = WizProtocol.PORT;
    static final int MIN_DIMMING = 10;

    /** The seven colours of the rainbow, in the same order as WizRainbowPlugin. */
    static final String[] RAINBOW_NAMES = {
            "red", "orange", "yellow", "green", "blue", "indigo", "violet"
    };
    static final int[][] RAINBOW_RGB = {
            {255, 0, 0},
            {255, 127, 0},
            {255, 255, 0},
            {0, 255, 0},
            {0, 0, 255},
            {75, 0, 130},
            {148, 0, 211},
    };

    /** Colours the user can pick, from WizPlugin.NAMED_COLORS. */
    static final String[] PALETTE_NAMES = {
            "red", "orange", "amber", "yellow", "green", "cyan", "blue",
            "purple", "violet", "magenta", "pink", "warm white", "white",
            "cool white"
    };
    static final int[][] PALETTE_RGB = {
            {255, 0, 0},
            {255, 128, 0},
            {255, 191, 0},
            {255, 255, 0},
            {0, 255, 0},
            {0, 255, 255},
            {0, 0, 255},
            {128, 0, 255},
            {148, 0, 211},
            {255, 0, 255},
            {255, 105, 180},
            {255, 180, 120},
            {255, 255, 255},
            {180, 210, 255}
    };

    /** Effect names and the labels on the screen. */
    static final String[] EFFECT_NAMES = {
            "rainbow", "fire", "fade", "party", "police", "strobe",
            "candle", "breathe"
    };
    static final String[] EFFECT_LABELS = {
            "Rainbow: walk the seven colours",
            "Fire: red and orange flicker",
            "Fade: blend the selected colour with its opposite colour",
            "Party: random bright colours",
            "Police: red and blue alternate",
            "Strobe: white flashes",
            "Candle: slow warm flicker",
            "Breathe: the selected colour fades up and down"
    };

    /** Fire embers, in the same order as WizFirePlugin.FIRE. */
    static final String[] FIRE_NAMES = {
            "deep red", "red", "red orange", "orange", "amber"
    };
    static final int[][] FIRE_RGB = {
            {179, 0, 0},
            {224, 27, 0},
            {255, 60, 0},
            {255, 106, 0},
            {255, 149, 0}
    };

    /** Candle shades, deep amber through warm white. */
    static final String[] CANDLE_NAMES = {
            "deep amber", "amber", "gold", "warm white"
    };
    static final int[][] CANDLE_RGB = {
            {255, 120, 20},
            {255, 149, 0},
            {255, 180, 60},
            {255, 200, 140}
    };

    /** Party colours: the rainbow plus cyan and magenta. */
    static final int[][] PARTY_RGB = {
            {255, 0, 0},
            {255, 127, 0},
            {255, 255, 0},
            {0, 255, 0},
            {0, 255, 255},
            {0, 0, 255},
            {148, 0, 211},
            {255, 0, 255}
    };

    private WizClient() {
    }

    /** Results of one Scan: Wi-Fi UDP discovery plus Bluetooth LE discovery. */
    static final class ScanResult {
        WizProtocol.DiscoverResult wifi = new WizProtocol.DiscoverResult();
        WizBluetooth.Result bluetooth = new WizBluetooth.Result();
    }

    /**
     * Run Wi-Fi discovery and Bluetooth LE discovery at the same time, so a
     * Scan takes one window, not two.
     */
    static ScanResult scan(Context context, int timeoutMs, List<String> savedIps) {
        final ScanResult result = new ScanResult();
        final Context appContext = context.getApplicationContext();
        final int wait = Math.max(1000, timeoutMs);
        Thread bluetoothThread = new Thread(new Runnable() {
            @Override
            public void run() {
                result.bluetooth = WizBluetooth.scan(appContext, wait);
            }
        }, "wiz-bluetooth-scan");
        bluetoothThread.setDaemon(true);
        bluetoothThread.start();
        result.wifi = discover(context, timeoutMs, savedIps);
        try {
            bluetoothThread.join(wait + 1500);
        } catch (InterruptedException exc) {
            Thread.currentThread().interrupt();
        }
        if (result.bluetooth == null) {
            result.bluetooth = new WizBluetooth.Result();
            result.bluetooth.error = "Bluetooth scan timed out.";
        }
        return result;
    }

    /**
     * Find WiZ bulbs on the Wi-Fi network.
     *
     * Scan runs three socket setups at the same time and merges the answers:
     *  - a socket bound to the Wi-Fi network (not mobile data);
     *  - a plain wildcard socket (works on phones that block broadcast on a
     *    network-bound socket);
     *  - a socket on UDP port 38899, for firmware that sends discovery replies
     *    to the WiZ port.
     * Each socket sends getSystemConfig/getPilot probes and the WiZ
     * registration discovery probe to every broadcast target (repeated during
     * the scan), sweeps every host in the /24 of every local Wi-Fi address by
     * unicast (for routers that drop broadcast between Wi-Fi clients), and
     * re-probes saved bulb IPs.
     */
    static WizProtocol.DiscoverResult discover(Context context, int timeoutMs,
                                               List<String> savedIps) {
        WizProtocol.DiscoverResult result = new WizProtocol.DiscoverResult();
        Context appContext = context.getApplicationContext();
        ConnectivityManager cm = null;
        Network wifiNetwork = null;
        try {
            cm = (ConnectivityManager) appContext
                    .getSystemService(Context.CONNECTIVITY_SERVICE);
            wifiNetwork = findWifiNetwork(cm);
        } catch (Exception ignored) {
            wifiNetwork = null;
        }

        List<String> targets = new ArrayList<>();
        List<String> wifiIps = new ArrayList<>();
        List<String> otherIps = new ArrayList<>();
        addTarget(targets, "255.255.255.255");

        // Addresses and subnet broadcast from the Wi-Fi network itself.
        if (wifiNetwork != null && cm != null) {
            try {
                LinkProperties lp = cm.getLinkProperties(wifiNetwork);
                if (lp != null) {
                    for (LinkAddress la : lp.getLinkAddresses()) {
                        InetAddress addr = la.getAddress();
                        if (addr instanceof Inet4Address && !addr.isLoopbackAddress()) {
                            addUnique(wifiIps, addr.getHostAddress());
                            String bcast = broadcastFor(addr, la.getPrefixLength());
                            if (bcast != null) {
                                addTarget(targets, bcast);
                            }
                        }
                    }
                }
            } catch (Exception ignored) {
            }
        }

        // Addresses and broadcast from every active network interface.
        try {
            for (NetworkInterface ni : Collections.list(NetworkInterface.getNetworkInterfaces())) {
                if (!ni.isUp() || ni.isLoopback()) {
                    continue;
                }
                for (InterfaceAddress ia : ni.getInterfaceAddresses()) {
                    InetAddress addr = ia.getAddress();
                    if (!(addr instanceof Inet4Address)) {
                        continue;
                    }
                    if (addr.isSiteLocalAddress()) {
                        String ip = addr.getHostAddress();
                        if (wifiIps.contains(ip)) {
                            continue;
                        }
                        addUnique(otherIps, ip);
                        InetAddress broadcast = ia.getBroadcast();
                        if (broadcast != null) {
                            addTarget(targets, broadcast.getHostAddress());
                        }
                    }
                }
            }
        } catch (Exception ignored) {
        }

        List<String> allIps = new ArrayList<>(wifiIps);
        for (String ip : otherIps) {
            addUnique(allIps, ip);
        }

        // /24 broadcast of every local address, for networks that hide the mask.
        for (String ip : allIps) {
            String[] parts = ip.split("\\.");
            if (parts.length == 4) {
                addTarget(targets, parts[0] + "." + parts[1] + "." + parts[2] + ".255");
            }
        }

        // Prefer the Wi-Fi addresses for the sweep; fall back to interface ones
        // when the system does not report the Wi-Fi link properties.
        List<String> sweepIps = new ArrayList<>();
        for (String ip : (wifiIps.isEmpty() ? allIps : wifiIps)) {
            addUnique(sweepIps, ip);
        }

        result.localIp = sweepIps.isEmpty() ? "" : sweepIps.get(0);
        if (result.localIp.isEmpty()) {
            result.error = "No Wi-Fi connection. Connect to the same Wi-Fi as the bulbs.";
            return result;
        }

        List<String> unicast = new ArrayList<>();
        if (savedIps != null) {
            for (String ip : savedIps) {
                if (WizProtocol.isLanIp(ip) && !unicast.contains(ip)) {
                    unicast.add(ip);
                }
            }
        }

        WifiManager.MulticastLock lock = null;
        try {
            WifiManager wifi = (WifiManager) appContext
                    .getSystemService(Context.WIFI_SERVICE);
            if (wifi != null) {
                lock = wifi.createMulticastLock("wiz-discover");
                lock.setReferenceCounted(false);
                lock.acquire();
            }
        } catch (Exception ignored) {
            lock = null;
        }

        List<DiscoveryWorker> workers = new ArrayList<>();
        workers.add(new DiscoveryWorker("wifi-bound", wifiNetwork, 0,
                targets, unicast, sweepIps, timeoutMs));
        if (wifiNetwork != null) {
            workers.add(new DiscoveryWorker("wifi-port", wifiNetwork, PORT,
                    targets, unicast, sweepIps, timeoutMs));
        } else {
            workers.add(new DiscoveryWorker("any-port", null, PORT,
                    targets, unicast, sweepIps, timeoutMs));
        }
        if (wifiNetwork != null) {
            workers.add(new DiscoveryWorker("any", null, 0,
                    targets, unicast, sweepIps, timeoutMs));
        }

        for (DiscoveryWorker worker : workers) {
            worker.start();
        }
        long joinUntil = System.currentTimeMillis() + Math.max(1000, timeoutMs) + 1500;
        for (DiscoveryWorker worker : workers) {
            long left = joinUntil - System.currentTimeMillis();
            try {
                worker.join(Math.max(50, left));
            } catch (InterruptedException exc) {
                Thread.currentThread().interrupt();
                break;
            }
        }
        if (lock != null) {
            try {
                lock.release();
            } catch (Exception ignored) {
            }
        }

        Map<String, WizProtocol.Device> merged = new LinkedHashMap<>();
        String lastError = "";
        int opened = 0;
        for (DiscoveryWorker worker : workers) {
            if (worker.opened) {
                opened++;
            }
            if (worker.error != null && !worker.error.isEmpty()) {
                lastError = worker.error;
            }
            WizProtocol.mergeDevices(merged, worker.found);
        }
        if (opened == 0) {
            result.error = "Could not open the Wi-Fi discovery socket: "
                    + lastError;
            return result;
        }
        result.devices.addAll(merged.values());
        WizProtocol.sortDevices(result.devices);
        return result;
    }

    /** One socket setup for discovery, run on its own thread. */
    private static final class DiscoveryWorker extends Thread {
        private final Network network;
        private final int port;
        private final List<String> targets;
        private final List<String> unicast;
        private final List<String> sweepIps;
        private final int timeoutMs;
        final List<WizProtocol.Device> found = new ArrayList<>();
        volatile boolean opened = false;
        volatile String error = "";

        DiscoveryWorker(String name, Network network, int port,
                        List<String> targets, List<String> unicast,
                        List<String> sweepIps, int timeoutMs) {
            super("wiz-discover-" + name);
            this.network = network;
            this.port = port;
            this.targets = targets;
            this.unicast = unicast;
            this.sweepIps = sweepIps;
            this.timeoutMs = timeoutMs;
            setDaemon(true);
        }

        @Override
        public void run() {
            DatagramSocket sock = null;
            try {
                if (network != null) {
                    try {
                        sock = new DatagramSocket(null);
                        network.bindSocket(sock);
                        if (port > 0) {
                            sock.setReuseAddress(true);
                        }
                        sock.bind(new InetSocketAddress(port));
                    } catch (Exception exc) {
                        closeQuietly(sock);
                        sock = null;
                    }
                }
                if (sock == null) {
                    if (port > 0) {
                        sock = new DatagramSocket(null);
                        sock.setReuseAddress(true);
                        sock.bind(new InetSocketAddress(port));
                    } else {
                        sock = new DatagramSocket();
                    }
                }
                opened = true;
                sock.setBroadcast(true);
                found.addAll(WizProtocol.runDiscovery(
                        sock, targets, unicast, sweepIps, timeoutMs));
            } catch (Exception exc) {
                error = exc.getMessage() == null ? exc.toString() : exc.getMessage();
            } finally {
                closeQuietly(sock);
            }
        }
    }

    private static void closeQuietly(DatagramSocket sock) {
        if (sock != null) {
            try {
                sock.close();
            } catch (Exception ignored) {
            }
        }
    }

    private static Network findWifiNetwork(ConnectivityManager cm) {
        if (cm == null) {
            return null;
        }
        Network active = cm.getActiveNetwork();
        if (active != null && isWifi(cm.getNetworkCapabilities(active))) {
            return active;
        }
        for (Network network : cm.getAllNetworks()) {
            if (isWifi(cm.getNetworkCapabilities(network))) {
                return network;
            }
        }
        return null;
    }

    private static boolean isWifi(NetworkCapabilities caps) {
        return caps != null
                && caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI);
    }

    private static String broadcastFor(InetAddress addr, int prefix) {
        if (!(addr instanceof Inet4Address) || prefix < 1 || prefix > 30) {
            return null;
        }
        byte[] raw = addr.getAddress();
        int ip = 0;
        for (byte b : raw) {
            ip = (ip << 8) | (b & 0xff);
        }
        int mask = 0xffffffff << (32 - prefix);
        int bcast = ip | ~mask;
        return ((bcast >>> 24) & 0xff) + "." + ((bcast >>> 16) & 0xff) + "."
                + ((bcast >>> 8) & 0xff) + "." + (bcast & 0xff);
    }

    private static void addUnique(List<String> out, String value) {
        if (value != null && !value.isEmpty() && !out.contains(value)) {
            out.add(value);
        }
    }

    private static void addTarget(List<String> out, String value) {
        if (value == null || value.isEmpty() || out.contains(value)) {
            return;
        }
        out.add(value);
    }

    static void setPilot(String ip, JSONObject params) throws IOException {
        if (!WizProtocol.isLanIp(ip)) {
            throw new IOException("Not a LAN IP address: " + ip);
        }
        JSONObject payload = new JSONObject();
        try {
            payload.put("method", "setPilot");
            payload.put("params", params);
        } catch (Exception exc) {
            throw new IOException("Could not build the WiZ packet");
        }
        byte[] data = payload.toString().getBytes(StandardCharsets.UTF_8);
        DatagramSocket sock = new DatagramSocket();
        try {
            sock.send(new DatagramPacket(data, data.length,
                    InetAddress.getByName(ip), PORT));
        } finally {
            sock.close();
        }
    }

    static void setPower(String ip, boolean on) throws IOException {
        JSONObject params = new JSONObject();
        try {
            params.put("state", on);
        } catch (Exception ignored) {
        }
        setPilot(ip, params);
    }

    static void setColour(String ip, int[] rgb, int brightness) throws IOException {
        JSONObject params = new JSONObject();
        try {
            params.put("state", true);
            params.put("r", Math.max(0, Math.min(255, rgb[0])));
            params.put("g", Math.max(0, Math.min(255, rgb[1])));
            params.put("b", Math.max(0, Math.min(255, rgb[2])));
            params.put("dimming", Math.max(MIN_DIMMING, Math.min(100, brightness)));
        } catch (Exception ignored) {
        }
        setPilot(ip, params);
    }

    static void setBrightness(String ip, int brightness) throws IOException {
        JSONObject params = new JSONObject();
        try {
            params.put("state", true);
            params.put("dimming", Math.max(MIN_DIMMING, Math.min(100, brightness)));
        } catch (Exception ignored) {
        }
        setPilot(ip, params);
    }
}
