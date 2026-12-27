package com.sepian.wizlights;

import android.Manifest;
import android.content.Context;
import android.content.pm.PackageManager;
import android.net.ConnectivityManager;
import android.net.LinkAddress;
import android.net.LinkProperties;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.net.wifi.WifiManager;

import java.net.DatagramPacket;
import java.net.DatagramSocket;
import java.net.Inet4Address;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.InterfaceAddress;
import java.net.NetworkInterface;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;

/**
 * Puts a new (or reset) WiZ bulb on the home Wi-Fi without the WiZ app or a
 * cloud account.
 *
 * The bulb must be in pairing mode. The phone stays on the 2.4 GHz Wi-Fi and
 * sends the Wi-Fi name, password and router BSSID over UDP port 7001 with both
 * ESP-TOUCH encodings in {@link WizProvision}: V1 (guide code and data codes)
 * and V2 (sync, sequence and data blocks). The V2 encoding listens on port
 * 18266, the commissioning port named in the WiZ network requirements: the
 * bulb answers there with its MAC when it gets the credentials, and the task
 * repeats the answer to the bulb on port 7002. Every few seconds the task also
 * runs Wi-Fi discovery; when a new bulb answers on the LAN the setup stops and
 * reports it.
 */
final class WizSetup {
    static final int TIMEOUT_MS = 60000;
    static final int POLL_INTERVAL_MS = 5000;
    static final int POLL_AFTER_ACK_MS = 1000;
    static final int DISCOVER_MS = 1500;
    static final int V2_PHASE_MS = 6000;
    static final int V1_GUIDE_MS = 2000;
    static final int V1_DATA_MS = 4000;

    interface Listener {
        void onProgress(int elapsedSeconds);

        void onAnswered(String mac);

        void onFinished(boolean joined, String message, List<WizProtocol.Device> newDevices);
    }

    static final class WifiDetails {
        String ssid = "";
        String bssid = "";
        String ip = "";
        int frequency = 0;
    }

    private final Context appContext;
    private final String ssid;
    private final String password;
    private final String bssid;
    private final String phoneIp;
    private final Set<String> knownIps = new HashSet<>();
    private final Set<String> knownMacs = new HashSet<>();
    private final List<WizProtocol.BleDevice> bleTargets = new ArrayList<>();
    private final Listener listener;
    private volatile boolean stopped;
    private final Object ackLock = new Object();
    private String answeredMac = "";
    private String answeredIp = "";

    WizSetup(Context context, String ssid, String password, WifiDetails details,
             List<String> savedIps, List<String> savedMacs,
             List<WizProtocol.BleDevice> selectedBle, Listener listener) {
        this.appContext = context.getApplicationContext();
        this.ssid = ssid;
        this.password = password == null ? "" : password;
        this.bssid = details.bssid == null ? "" : details.bssid;
        this.phoneIp = details.ip == null ? "" : details.ip;
        if (savedIps != null) {
            for (String ip : savedIps) {
                if (ip != null && !ip.isEmpty()) {
                    knownIps.add(ip);
                }
            }
        }
        if (savedMacs != null) {
            for (String mac : savedMacs) {
                if (mac != null && !mac.isEmpty()) {
                    knownMacs.add(mac.toLowerCase(Locale.US));
                }
            }
        }
        if (selectedBle != null) {
            for (WizProtocol.BleDevice ble : selectedBle) {
                if (ble != null) {
                    bleTargets.add(ble);
                }
            }
        }
        this.listener = listener;
    }

    void stop() {
        stopped = true;
    }

    static boolean hasLocationPermission(Context context) {
        return context.checkSelfPermission(Manifest.permission.ACCESS_FINE_LOCATION)
                == PackageManager.PERMISSION_GRANTED;
    }

    /** Wi-Fi name, BSSID, band and phone IPv4 address, as far as Android allows. */
    static WifiDetails wifiDetails(Context context) {
        WifiDetails out = new WifiDetails();
        Context app = context.getApplicationContext();
        try {
            WifiManager manager = (WifiManager) app.getSystemService(Context.WIFI_SERVICE);
            if (manager != null) {
                android.net.wifi.WifiInfo info = manager.getConnectionInfo();
                if (info != null) {
                    String raw = info.getSSID();
                    if (raw != null) {
                        raw = raw.trim();
                        if (raw.length() >= 2 && raw.startsWith("\"")
                                && raw.endsWith("\"")) {
                            raw = raw.substring(1, raw.length() - 1);
                        }
                        if (!raw.isEmpty() && !"<unknown ssid>".equals(raw)
                                && !"0x".equals(raw)) {
                            out.ssid = raw;
                        }
                    }
                    String clean = WizProvision.cleanBssid(info.getBSSID());
                    if (!"000000000000".equals(clean)
                            && !"020000000000".equals(clean)) {
                        out.bssid = clean;
                    }
                    try {
                        out.frequency = info.getFrequency();
                    } catch (Exception ignored) {
                        out.frequency = 0;
                    }
                }
            }
        } catch (Exception ignored) {
        }
        out.ip = localWifiIp(app);
        return out;
    }

    static String localWifiIp(Context context) {
        Context app = context.getApplicationContext();
        try {
            ConnectivityManager cm = (ConnectivityManager) app
                    .getSystemService(Context.CONNECTIVITY_SERVICE);
            Network wifi = wifiNetwork(app);
            if (cm != null && wifi != null) {
                LinkProperties lp = cm.getLinkProperties(wifi);
                if (lp != null) {
                    for (LinkAddress la : lp.getLinkAddresses()) {
                        InetAddress addr = la.getAddress();
                        if (addr instanceof Inet4Address && !addr.isLoopbackAddress()
                                && addr.isSiteLocalAddress()) {
                            return addr.getHostAddress();
                        }
                    }
                }
            }
        } catch (Exception ignored) {
        }
        try {
            for (NetworkInterface ni : Collections.list(NetworkInterface.getNetworkInterfaces())) {
                if (!ni.isUp() || ni.isLoopback()) {
                    continue;
                }
                for (InterfaceAddress ia : ni.getInterfaceAddresses()) {
                    InetAddress addr = ia.getAddress();
                    if (addr instanceof Inet4Address && addr.isSiteLocalAddress()) {
                        return addr.getHostAddress();
                    }
                }
            }
        } catch (Exception ignored) {
        }
        return "";
    }

    private static Network wifiNetwork(Context context) {
        try {
            ConnectivityManager cm = (ConnectivityManager) context.getApplicationContext()
                    .getSystemService(Context.CONNECTIVITY_SERVICE);
            if (cm == null) {
                return null;
            }
            for (Network network : cm.getAllNetworks()) {
                NetworkCapabilities caps = cm.getNetworkCapabilities(network);
                if (caps != null && caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI)) {
                    return network;
                }
            }
        } catch (Exception ignored) {
        }
        return null;
    }

    /** Broadcast the credentials and wait for the new bulb to join the LAN. */
    void run() {
        long start = System.currentTimeMillis();
        int[] lengths;
        try {
            lengths = WizProvision.packetLengths(ssid, password, bssid, phoneIp);
        } catch (Exception exc) {
            listener.onFinished(false, "Wi-Fi details are not valid: " + exc.getMessage(),
                    new ArrayList<WizProtocol.Device>());
            return;
        }
        List<InetAddress> targets = new ArrayList<>();
        try {
            addTarget(targets, "255.255.255.255");
            String[] parts = phoneIp.split("\\.");
            if (parts.length == 4) {
                addTarget(targets, parts[0] + "." + parts[1] + "." + parts[2] + ".255");
            }
        } catch (Exception ignored) {
        }
        Network wifi = wifiNetwork(appContext);

        WifiManager.MulticastLock multicastLock = null;
        try {
            WifiManager wm = (WifiManager) appContext.getSystemService(Context.WIFI_SERVICE);
            if (wm != null) {
                multicastLock = wm.createMulticastLock("WizSetup");
                multicastLock.setReferenceCounted(false);
                multicastLock.acquire();
            }
        } catch (Exception ignored) {
            multicastLock = null;
        }

        DatagramSocket socket = null;
        try {
            socket = new DatagramSocket();
            if (wifi != null) {
                try {
                    wifi.bindSocket(socket);
                } catch (Exception ignored) {
                }
            }
            socket.setBroadcast(true);
        } catch (Exception exc) {
            if (socket != null) {
                socket.close();
            }
            if (multicastLock != null) {
                try {
                    multicastLock.release();
                } catch (Exception ignored) {
                }
            }
            listener.onFinished(false, "Could not open the Wi-Fi broadcast socket: "
                    + exc.getMessage(), new ArrayList<WizProtocol.Device>());
            return;
        }

        DatagramSocket ackSocket = null;
        int portIndex = 0;
        for (int i = 0; i < WizProvision.V2_APP_PORT_COUNT && ackSocket == null; i++) {
            int port = WizProvision.V2_APP_PORT + i * WizProvision.V2_APP_PORT_STEP;
            DatagramSocket candidate = null;
            try {
                candidate = new DatagramSocket(null);
                candidate.setReuseAddress(true);
                candidate.bind(new InetSocketAddress(port));
                candidate.setBroadcast(true);
                if (wifi != null) {
                    try {
                        wifi.bindSocket(candidate);
                    } catch (Exception ignored) {
                    }
                }
                ackSocket = candidate;
                portIndex = i;
            } catch (Exception ignored) {
                if (candidate != null) {
                    candidate.close();
                }
            }
        }
        int[] v2Blocks;
        try {
            v2Blocks = WizProvision.v2Blocks(ssid, password, bssid, portIndex);
        } catch (Exception exc) {
            v2Blocks = null;
        }

        final DatagramSocket receiver = ackSocket;
        final boolean[] ackRunning = new boolean[]{ackSocket != null};
        Thread ackThread = null;
        if (receiver != null) {
            ackThread = new Thread(new Runnable() {
                @Override
                public void run() {
                    byte[] buf = new byte[64];
                    while (ackRunning[0] && !stopped) {
                        try {
                            DatagramPacket packet = new DatagramPacket(buf, buf.length);
                            receiver.receive(packet);
                            byte[] data = new byte[packet.getLength()];
                            System.arraycopy(packet.getData(), 0, data, 0, data.length);
                            String[] ack = WizProvision.parseAck(data);
                            if (ack == null) {
                                continue;
                            }
                            try {
                                DatagramSocket reply = new DatagramSocket();
                                byte[] yes = new byte[]{1};
                                for (int i = 0; i < 2; i++) {
                                    reply.send(new DatagramPacket(yes, yes.length,
                                            packet.getAddress(), WizProvision.V2_ACK_PORT));
                                }
                                reply.close();
                            } catch (Exception ignored) {
                            }
                            boolean fresh;
                            synchronized (ackLock) {
                                fresh = !ack[0].equals(answeredMac);
                                if (fresh) {
                                    answeredMac = ack[0];
                                    answeredIp = ack[1];
                                }
                            }
                            if (fresh) {
                                listener.onAnswered(ack[0]);
                            }
                        } catch (Exception ignored) {
                            if (stopped || !ackRunning[0]) {
                                break;
                            }
                        }
                    }
                }
            }, "wiz-setup-ack");
            ackThread.setDaemon(true);
            ackThread.start();
        }

        Map<Integer, byte[]> v1Payloads = new HashMap<>();
        Map<Integer, byte[]> v2Payloads = new HashMap<>();
        long nextPoll = 0;
        int lastSecond = -1;
        boolean v2Phase = true;
        try {
            while (!stopped) {
                long now = System.currentTimeMillis();
                if (now - start >= TIMEOUT_MS) {
                    break;
                }
                if (v2Phase && v2Blocks != null) {
                    long phaseEnd = Math.min(now + V2_PHASE_MS, start + TIMEOUT_MS);
                    long v2Start = now;
                    int index = 0;
                    while (!stopped && System.currentTimeMillis() < phaseEnd) {
                        int len = v2Blocks[index++];
                        if (index >= v2Blocks.length) {
                            index = 0;
                        }
                        byte[] payload = v2Payloads.get(len);
                        if (payload == null) {
                            payload = new byte[len];
                            v2Payloads.put(len, payload);
                        }
                        sendPayload(socket, payload, targets);
                        long cost = System.currentTimeMillis() - v2Start;
                        sleep(cost > WizProvision.V2_SLOW_AFTER_MS
                                ? WizProvision.V2_SLOW_INTERVAL_MS
                                : WizProvision.V2_SEND_INTERVAL_MS);
                        long check = System.currentTimeMillis();
                        if (check >= nextPoll) {
                            nextPoll = check + pollDelay();
                            List<WizProtocol.Device> joined = pollJoined();
                            if (!joined.isEmpty()) {
                                reportJoined(joined);
                                return;
                            }
                        }
                        int second = (int) ((System.currentTimeMillis() - start) / 1000L);
                        if (second != lastSecond) {
                            lastSecond = second;
                            listener.onProgress(second);
                        }
                    }
                    v2Phase = false;
                } else {
                    long phaseEnd = Math.min(System.currentTimeMillis() + V1_GUIDE_MS,
                            start + TIMEOUT_MS);
                    while (!stopped && System.currentTimeMillis() < phaseEnd) {
                        for (int length : WizProvision.GUIDE_CODE) {
                            if (stopped) {
                                break;
                            }
                            sendV1(socket, v1Payloads, length, targets);
                            sleep(WizProvision.GUIDE_CODE_INTERVAL_MS);
                        }
                    }
                    phaseEnd = Math.min(System.currentTimeMillis() + V1_DATA_MS,
                            start + TIMEOUT_MS);
                    int index = WizProvision.GUIDE_CODE.length;
                    while (!stopped && System.currentTimeMillis() < phaseEnd) {
                        sendV1(socket, v1Payloads, lengths[index], targets);
                        index++;
                        if (index >= lengths.length) {
                            index = WizProvision.GUIDE_CODE.length;
                        }
                        sleep(WizProvision.DATA_CODE_INTERVAL_MS);
                        long check = System.currentTimeMillis();
                        if (check >= nextPoll) {
                            nextPoll = check + pollDelay();
                            List<WizProtocol.Device> joined = pollJoined();
                            if (!joined.isEmpty()) {
                                reportJoined(joined);
                                return;
                            }
                        }
                        int second = (int) ((System.currentTimeMillis() - start) / 1000L);
                        if (second != lastSecond) {
                            lastSecond = second;
                            listener.onProgress(second);
                        }
                    }
                    v2Phase = true;
                }
                List<WizProtocol.Device> joined = pollJoined();
                if (!joined.isEmpty()) {
                    reportJoined(joined);
                    return;
                }
            }
        } finally {
            ackRunning[0] = false;
            if (receiver != null) {
                receiver.close();
            }
            socket.close();
            if (multicastLock != null) {
                try {
                    multicastLock.release();
                } catch (Exception ignored) {
                }
            }
        }
        if (stopped) {
            listener.onFinished(false, "Setup stopped.",
                    new ArrayList<WizProtocol.Device>());
        } else {
            String answered;
            synchronized (ackLock) {
                answered = answeredMac;
            }
            if (!answered.isEmpty()) {
                listener.onFinished(false, "A light got the Wi-Fi details and answered ("
                        + answered + "), but it did not show up in the light scan. "
                        + "Check the Wi-Fi password, then tap Scan for lights.",
                        new ArrayList<WizProtocol.Device>());
            } else {
                listener.onFinished(false, "No new bulb joined Wi-Fi in 60 seconds. "
                        + "Keep the phone on the 2.4 GHz Wi-Fi, put the bulb in pairing "
                        + "mode (it pulses blue), and check the Wi-Fi name and password.",
                        new ArrayList<WizProtocol.Device>());
            }
        }
    }

    private long pollDelay() {
        synchronized (ackLock) {
            return answeredMac.isEmpty() ? POLL_INTERVAL_MS : POLL_AFTER_ACK_MS;
        }
    }

    private void reportJoined(List<WizProtocol.Device> joined) {
        boolean matched = false;
        StringBuilder names = new StringBuilder();
        for (WizProtocol.Device device : joined) {
            if (names.length() > 0) {
                names.append(", ");
            }
            names.append(device.name).append(" (").append(device.ip).append(")");
            for (WizProtocol.BleDevice ble : bleTargets) {
                if (WizProtocol.bleMatchesMac(ble.address, ble.name, device.mac)) {
                    matched = true;
                }
            }
        }
        String lead;
        if (!bleTargets.isEmpty() && matched) {
            lead = "Selected Bluetooth light joined Wi-Fi: ";
        } else if (bleTargets.isEmpty()) {
            lead = "Bulb joined Wi-Fi: ";
        } else {
            lead = "New light joined Wi-Fi: ";
        }
        listener.onFinished(true, lead + names
                + ". It is selected. Tap All on to test.", joined);
    }

    private List<WizProtocol.Device> pollJoined() {
        List<WizProtocol.Device> joined = new ArrayList<>();
        try {
            WizProtocol.DiscoverResult found = WizClient.discover(
                    appContext, DISCOVER_MS, new ArrayList<>(knownIps));
            for (WizProtocol.Device device : found.devices) {
                if ("plug".equals(device.type) || "fan".equals(device.type)) {
                    continue;
                }
                if (knownIps.contains(device.ip)) {
                    continue;
                }
                if (!device.mac.isEmpty()
                        && knownMacs.contains(device.mac.toLowerCase(Locale.US))) {
                    continue;
                }
                joined.add(device);
            }
        } catch (Exception ignored) {
        }
        return joined;
    }

    private void addTarget(List<InetAddress> targets, String host) throws Exception {
        InetAddress address = InetAddress.getByName(host);
        for (InetAddress existing : targets) {
            if (existing.equals(address)) {
                return;
            }
        }
        targets.add(address);
    }

    private void sendV1(DatagramSocket socket, Map<Integer, byte[]> payloads,
                       int length, List<InetAddress> targets) {
        byte[] payload = payloads.get(length);
        if (payload == null) {
            payload = WizProvision.payload(length);
            payloads.put(length, payload);
        }
        sendPayload(socket, payload, targets);
    }

    private void sendPayload(DatagramSocket socket, byte[] payload,
                             List<InetAddress> targets) {
        for (InetAddress target : targets) {
            try {
                socket.send(new DatagramPacket(payload, payload.length, target,
                        WizProvision.ESPTOUCH_PORT));
            } catch (Exception ignored) {
            }
        }
    }

    private void sleep(long millis) {
        try {
            Thread.sleep(millis);
        } catch (InterruptedException exc) {
            Thread.currentThread().interrupt();
            stopped = true;
        }
    }
}
