package com.sepian.wizlights;

import java.io.IOException;
import java.net.DatagramPacket;
import java.net.DatagramSocket;
import java.net.InetAddress;
import java.net.SocketTimeoutException;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Pure-Java WiZ discovery and reply parsing (no Android imports, so the
 * discovery logic can be tested on a desktop JVM).
 *
 * Discovery sends getSystemConfig/getPilot probes and the WiZ registration
 * discovery probe to the broadcast targets, to saved bulb IPs, and to every
 * host in the /24 around every local address. Some routers drop broadcast
 * between Wi-Fi clients, so the unicast subnet sweep gives WiZ bulbs a second
 * way to answer.
 */
final class WizProtocol {
    static final int PORT = 38899;
    /** Bluetooth company ID for WIZCONNECTED COMPANY LIMITED. */
    static final int BLE_COMPANY_ID = 0x0617;
    static final String PROBE_SYSTEM = "{\"method\":\"getSystemConfig\",\"params\":{}}";
    static final String PROBE_PILOT = "{\"method\":\"getPilot\",\"params\":{}}";
    static final String PROBE_REGISTER = "{\"method\":\"registration\",\"params\":{\"phoneMac\":\"AAAAAAAAAAAA\",\"register\":false,\"phoneIp\":\"1.2.3.4\",\"id\":\"1\"}}";
    private static final Pattern STRING_FIELD = Pattern.compile(
            "\"([a-zA-Z0-9_]+)\"\\s*:\\s*\"((?:[^\"\\\\]|\\\\.)*)\"");

    static final class Device {
        String name;
        String ip;
        String mac;
        String module;
        String type;

        Device(String name, String ip, String mac, String module, String type) {
            this.name = name == null ? "" : name;
            this.ip = ip == null ? "" : ip;
            this.mac = mac == null ? "" : mac;
            this.module = module == null ? "" : module;
            this.type = type == null ? "" : type;
        }
    }

    static final class DiscoverResult {
        final List<Device> devices = new ArrayList<>();
        String error = "";
        String localIp = "";
    }

    /** A WiZ device seen in a Bluetooth LE advertisement. */
    static final class BleDevice {
        String name;
        String address;
        int rssi;

        BleDevice(String name, String address, int rssi) {
            this.name = name == null ? "" : name.trim();
            this.address = address == null ? "" : address.trim();
            this.rssi = rssi;
        }
    }

    private WizProtocol() {
    }

    static boolean isLanIp(String value) {
        if (value == null) {
            return false;
        }
        String text = value.trim();
        if (text.isEmpty()) {
            return false;
        }
        try {
            InetAddress addr = InetAddress.getByName(text);
            if (!(addr instanceof java.net.Inet4Address)) {
                return false;
            }
            return addr.isSiteLocalAddress() || addr.isLoopbackAddress()
                    || addr.isLinkLocalAddress();
        } catch (Exception exc) {
            return false;
        }
    }

    static String defaultName(String ip, String mac) {
        String cleanMac = mac == null ? "" : mac.toLowerCase(Locale.US)
                .replaceAll("[^0-9a-f]", "");
        String suffix = cleanMac.length() >= 4
                ? cleanMac.substring(cleanMac.length() - 4) : "";
        if (suffix.isEmpty() && ip != null && ip.contains(".")) {
            suffix = ip.substring(ip.lastIndexOf('.') + 1);
        }
        return "WiZ light " + suffix;
    }

    static String deviceType(String module) {
        String text = module == null ? "" : module.toLowerCase(Locale.US);
        if (text.contains("socket") || text.contains("plug") || text.contains("sw1")
                || text.contains("switch")) {
            return "plug";
        }
        if (text.contains("fan")) {
            return "fan";
        }
        if (text.contains("rgb") || text.contains("tw") || text.contains("dw")
                || text.contains("cw") || text.contains("ww") || text.contains("bulb")) {
            return "light";
        }
        return "device";
    }

    static void sortDevices(List<Device> devices) {
        Collections.sort(devices, new Comparator<Device>() {
            @Override
            public int compare(Device a, Device b) {
                return a.name.toLowerCase(Locale.US)
                        .compareTo(b.name.toLowerCase(Locale.US));
            }
        });
    }

    /** Send probes and collect replies until the timeout ends. */
    static List<Device> runDiscovery(DatagramSocket sock, List<String> broadcastTargets,
                                     List<String> unicastIps, String localIp,
                                     int timeoutMs) {
        List<String> localIps = new ArrayList<>();
        if (localIp != null && !localIp.trim().isEmpty()) {
            localIps.add(localIp.trim());
        }
        return runDiscovery(sock, broadcastTargets, unicastIps, localIps, timeoutMs);
    }

    /**
     * Send probes and collect replies until the timeout ends. The unicast
     * sweep covers the /24 around every local address, so a phone with more
     * than one address still reaches the bulbs.
     */
    static List<Device> runDiscovery(DatagramSocket sock, List<String> broadcastTargets,
                                     List<String> unicastIps, List<String> localIps,
                                     int timeoutMs) {
        Map<String, Device> found = new LinkedHashMap<>();
        if (sock == null) {
            return new ArrayList<>();
        }
        List<String> targets = broadcastTargets == null
                ? new ArrayList<String>() : new ArrayList<>(broadcastTargets);
        List<String> extra = unicastIps == null
                ? new ArrayList<String>() : new ArrayList<>(unicastIps);
        List<String> sweep = allSweepHosts(localIps);
        byte[] sys = PROBE_SYSTEM.getBytes(StandardCharsets.UTF_8);
        byte[] pilot = PROBE_PILOT.getBytes(StandardCharsets.UTF_8);
        byte[] registration = PROBE_REGISTER.getBytes(StandardCharsets.UTF_8);
        long deadline = System.currentTimeMillis() + Math.max(1000, timeoutMs);
        long nextProbe = 0;
        long nextSweep = 0;
        byte[] buf = new byte[4096];
        while (System.currentTimeMillis() < deadline) {
            long now = System.currentTimeMillis();
            if (now >= nextProbe) {
                for (String target : targets) {
                    send(sock, sys, target);
                    send(sock, pilot, target);
                    send(sock, registration, target);
                }
                for (String ip : extra) {
                    send(sock, pilot, ip);
                    send(sock, registration, ip);
                }
                nextProbe = now + 700;
            }
            if (now >= nextSweep) {
                for (String ip : sweep) {
                    send(sock, pilot, ip);
                    send(sock, registration, ip);
                }
                nextSweep = now + 1400;
            }
            try {
                sock.setSoTimeout(150);
            } catch (Exception exc) {
                break;
            }
            DatagramPacket packet = new DatagramPacket(buf, buf.length);
            try {
                sock.receive(packet);
            } catch (SocketTimeoutException exc) {
                continue;
            } catch (IOException exc) {
                break;
            }
            String ip = packet.getAddress().getHostAddress();
            if (!isLanIp(ip)) {
                continue;
            }
            String body = new String(packet.getData(), 0, packet.getLength(),
                    StandardCharsets.UTF_8);
            mergeReply(found, ip, body);
        }
        List<Device> out = new ArrayList<>(found.values());
        sortDevices(out);
        return out;
    }

    /** Unicast sweep targets for every local IPv4 address, with no repeats. */
    static List<String> allSweepHosts(List<String> localIps) {
        java.util.LinkedHashSet<String> out = new java.util.LinkedHashSet<>();
        if (localIps != null) {
            for (String ip : localIps) {
                out.addAll(subnetHosts(ip));
            }
        }
        return new ArrayList<>(out);
    }

    /** Merge devices found by several sockets into one map keyed by IP. */
    static void mergeDevices(Map<String, Device> byIp, List<Device> devices) {
        if (byIp == null || devices == null) {
            return;
        }
        for (Device fresh : devices) {
            if (fresh == null || !isLanIp(fresh.ip)) {
                continue;
            }
            Device current = byIp.get(fresh.ip);
            if (current == null) {
                byIp.put(fresh.ip, new Device(fresh.name, fresh.ip, fresh.mac,
                        fresh.module, fresh.type));
                continue;
            }
            if (!fresh.mac.isEmpty()) {
                current.mac = fresh.mac;
            }
            if (!fresh.module.isEmpty()) {
                current.module = fresh.module;
                if (!"device".equals(fresh.type) || "device".equals(current.type)) {
                    current.type = fresh.type;
                }
            }
            if (!fresh.name.isEmpty()) {
                current.name = fresh.name;
            }
        }
    }

    /** True when a Bluetooth name looks like a WiZ device name. */
    static boolean isWizBleName(String name) {
        if (name == null) {
            return false;
        }
        String text = name.trim().toLowerCase(Locale.US);
        return !text.isEmpty() && text.startsWith("wiz");
    }

    /** True when a BLE advertisement is from a WiZ device. */
    static boolean isWizBleAdvertisement(String name, boolean wizCompany) {
        return wizCompany || isWizBleName(name);
    }

    /** Friendly name for a Bluetooth-discovered WiZ device. */
    static String bleDisplayName(BleDevice device) {
        if (device == null) {
            return "";
        }
        if (!device.name.isEmpty()) {
            return device.name;
        }
        String hex = device.address.toLowerCase(Locale.US).replaceAll("[^0-9a-f]", "");
        String suffix = hex.length() >= 4 ? hex.substring(hex.length() - 4) : "";
        return suffix.isEmpty() ? "WiZ Bluetooth" : "WiZ Bluetooth " + suffix;
    }

    /** Keep one entry per Bluetooth address, with the best signal and name. */
    static void mergeBleDevice(Map<String, BleDevice> byAddress, BleDevice fresh) {
        if (byAddress == null || fresh == null || fresh.address.isEmpty()) {
            return;
        }
        String key = fresh.address.toUpperCase(Locale.US);
        BleDevice current = byAddress.get(key);
        if (current == null) {
            byAddress.put(key, new BleDevice(fresh.name, fresh.address, fresh.rssi));
            return;
        }
        if (!fresh.name.isEmpty()) {
            current.name = fresh.name;
        }
        if (fresh.rssi > current.rssi) {
            current.rssi = fresh.rssi;
        }
    }

    static void sortBleDevices(List<BleDevice> devices) {
        Collections.sort(devices, new Comparator<BleDevice>() {
            @Override
            public int compare(BleDevice a, BleDevice b) {
                int byName = bleDisplayName(a).toLowerCase(Locale.US)
                        .compareTo(bleDisplayName(b).toLowerCase(Locale.US));
                if (byName != 0) {
                    return byName;
                }
                return a.address.toLowerCase(Locale.US)
                        .compareTo(b.address.toLowerCase(Locale.US));
            }
        });
    }

    /**
     * True when a Bluetooth device looks like the same bulb as a Wi-Fi device.
     * WiZ hostnames are wiz_ plus the last six hex digits of the Wi-Fi MAC, so
     * the name suffix and the last three address bytes are both checked.
     */
    static boolean bleMatchesMac(String address, String name, String mac) {
        String macHex = mac == null ? ""
                : mac.toLowerCase(Locale.US).replaceAll("[^0-9a-f]", "");
        if (macHex.length() < 6) {
            return false;
        }
        String suffix = macHex.substring(macHex.length() - 6);
        String addrHex = address == null ? ""
                : address.toLowerCase(Locale.US).replaceAll("[^0-9a-f]", "");
        if (addrHex.length() == 12
                && (addrHex.equals(macHex) || addrHex.endsWith(suffix))) {
            return true;
        }
        if (name != null) {
            String clean = name.trim().toLowerCase(Locale.US)
                    .replaceAll("[^a-z0-9]", "");
            if (clean.contains("wiz") && clean.endsWith(suffix)) {
                return true;
            }
        }
        return false;
    }

    /** Every host address in the /24 around localIp, except localIp itself. */
    static List<String> subnetHosts(String localIp) {
        List<String> out = new ArrayList<>();
        if (localIp == null) {
            return out;
        }
        String text = localIp.trim();
        String[] parts = text.split("\\.");
        if (parts.length != 4) {
            return out;
        }
        try {
            int last = Integer.parseInt(parts[3]);
            if (last <= 0 || last > 254) {
                return out;
            }
            for (int i = 1; i <= 254; i++) {
                if (i == last) {
                    continue;
                }
                out.add(parts[0] + "." + parts[1] + "." + parts[2] + "." + i);
            }
        } catch (NumberFormatException ignored) {
        }
        return out;
    }

    private static void send(DatagramSocket sock, byte[] data, String target) {
        try {
            sock.send(new DatagramPacket(data, data.length,
                    InetAddress.getByName(target), PORT));
        } catch (Exception ignored) {
        }
    }

    /**
     * Merge one WiZ reply into found. Returns true when the reply was a
     * device reply. Probe echoes and result:{} replies are ignored.
     */
    static boolean mergeReply(Map<String, Device> found, String ip, String body) {
        if (found == null || ip == null || body == null || !isLanIp(ip)) {
            return false;
        }
        String result = extractResult(body);
        if (result == null || result.trim().isEmpty()) {
            return false;
        }
        Map<String, String> fields = stringFields(result);
        String mac = fields.containsKey("mac")
                ? fields.get("mac").trim().toLowerCase(Locale.US) : "";
        String module = fields.containsKey("moduleName")
                ? fields.get("moduleName").trim() : "";
        if (module.isEmpty() && fields.containsKey("module")) {
            module = fields.get("module").trim();
        }
        boolean pilot = result.contains("\"state\"") || result.contains("\"dimming\"")
                || result.contains("\"temp\"") || result.contains("\"sceneId\"")
                || result.contains("\"r\"") || result.contains("\"g\"")
                || result.contains("\"b\"");
        if (mac.isEmpty() && module.isEmpty() && !pilot) {
            return false;
        }
        Device device = found.get(ip);
        if (device == null) {
            device = new Device("", ip, "", "", "device");
            found.put(ip, device);
        }
        if (!mac.isEmpty()) {
            device.mac = mac;
        }
        if (!module.isEmpty()) {
            device.module = module;
            if ("device".equals(device.type) || "light".equals(device.type)) {
                device.type = deviceType(module);
            }
        }
        if (device.name.isEmpty() || device.name.startsWith("WiZ light ")) {
            device.name = defaultName(ip, device.mac);
        }
        return true;
    }

    /** Text inside the "result" object, or null when there is none. */
    static String extractResult(String body) {
        int key = body.indexOf("\"result\"");
        if (key < 0) {
            return null;
        }
        int open = body.indexOf('{', key + 8);
        if (open < 0) {
            return null;
        }
        int depth = 0;
        boolean inString = false;
        boolean escape = false;
        for (int i = open; i < body.length(); i++) {
            char c = body.charAt(i);
            if (inString) {
                if (escape) {
                    escape = false;
                } else if (c == '\\') {
                    escape = true;
                } else if (c == '"') {
                    inString = false;
                }
                continue;
            }
            if (c == '"') {
                inString = true;
            } else if (c == '{') {
                depth++;
            } else if (c == '}') {
                depth--;
                if (depth == 0) {
                    return body.substring(open + 1, i);
                }
            }
        }
        return null;
    }

    private static Map<String, String> stringFields(String json) {
        Map<String, String> out = new LinkedHashMap<>();
        Matcher matcher = STRING_FIELD.matcher(json);
        while (matcher.find()) {
            String value = matcher.group(2).replace("\\\"", "\"").replace("\\\\", "\\");
            out.put(matcher.group(1), value);
        }
        return out;
    }
}
