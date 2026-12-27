package com.sepian.wizlights;

import java.net.DatagramPacket;
import java.net.DatagramSocket;
import java.net.InetAddress;
import java.net.SocketTimeoutException;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * Desktop JVM checks for the pure-Java WiZ discovery logic.
 * A small fake bulb answers UDP probes on 127.0.0.1:38899.
 */
public class WizProtocolTest {
    static int checks = 0;

    static void check(boolean ok, String message) {
        checks++;
        if (!ok) {
            throw new AssertionError("FAIL: " + message);
        }
        System.out.println("PASS: " + message);
    }

    static final String REPLY = "{\"method\":\"getSystemConfig\",\"result\":"
            + "{\"mac\":\"6C299054041A\",\"moduleName\":\"ESP22_SHRGBC_01\","
            + "\"state\":true,\"dimming\":80}}";

    public static void main(String[] args) throws Exception {
        check(WizProtocol.subnetHosts("10.0.0.12").size() == 253,
                "subnetHosts returns the other 253 hosts in a /24");
        check(!WizProtocol.subnetHosts("10.0.0.12").contains("10.0.0.12"),
                "subnetHosts leaves out the phone's own IP");
        check(WizProtocol.subnetHosts("").isEmpty(),
                "subnetHosts is empty without a local IP");
        check(WizProtocol.allSweepHosts(Arrays.asList("10.0.0.12", "10.0.1.20")).size() == 506,
                "allSweepHosts covers the /24 of every local address");
        check(WizProtocol.allSweepHosts(Arrays.asList("10.0.0.12", "10.0.0.20")).size() == 254,
                "allSweepHosts removes repeated hosts");
        check(WizProtocol.PROBE_REGISTER.contains("\"registration\"")
                && WizProtocol.PROBE_REGISTER.contains("\"phoneMac\"")
                && WizProtocol.PROBE_REGISTER.contains("\"register\":false"),
                "the registration probe has the WiZ discovery fields");

        check(WizProtocol.isLanIp("192.168.1.50"), "192.168.1.50 is a LAN IP");
        check(WizProtocol.isLanIp("172.16.0.129"), "172.16.0.129 is a LAN IP");
        check(!WizProtocol.isLanIp("8.8.8.8"), "8.8.8.8 is not a LAN IP");
        check(!WizProtocol.isLanIp(""), "an empty IP is not a LAN IP");

        check("plug".equals(WizProtocol.deviceType("ESP25_SOCKET01")),
                "a socket module is a plug");
        check("light".equals(WizProtocol.deviceType("ESP22_SHRGBC_01")),
                "an RGB module is a light");
        check("light".equals(WizProtocol.deviceType("ESP01_SHTW1C_31")),
                "a tunable-white module is a light");
        check("WiZ light 041a".equals(
                WizProtocol.defaultName("10.0.0.50", "6c299054041a")),
                "the default name uses the last four MAC digits");

        // ---- reply parsing -----------------------------------------------
        Map<String, WizProtocol.Device> found = new HashMap<>();
        check(!WizProtocol.mergeReply(found, "10.0.0.4",
                "{\"method\":\"getSystemConfig\",\"params\":{}}"),
                "a probe echo is not a bulb reply");
        check(!WizProtocol.mergeReply(found, "10.0.0.4",
                "{\"method\":\"getPilot\",\"result\":{}}"),
                "an empty result is not a bulb reply");
        check(!WizProtocol.mergeReply(found, "8.8.8.8", REPLY),
                "a reply from a public IP is ignored");
        check(WizProtocol.mergeReply(found, "10.0.0.50", REPLY),
                "a getSystemConfig reply is accepted");
        WizProtocol.Device dev = found.get("10.0.0.50");
        check(dev != null && "10.0.0.50".equals(dev.ip), "the bulb keeps its source IP");
        check("6c299054041a".equals(dev.mac), "the reply MAC is parsed and lowercased");
        check("ESP22_SHRGBC_01".equals(dev.module), "the reply module is parsed");
        check("light".equals(dev.type), "the bulb is typed as a light");
        check("WiZ light 041a".equals(dev.name), "the bulb gets its WiZ light name");
        check(WizProtocol.mergeReply(found, "10.0.0.51",
                "{\"method\":\"getPilot\",\"result\":{\"state\":true,\"dimming\":50}}"),
                "a getPilot reply with state is accepted");
        check(found.size() == 2, "two bulbs give two devices");
        check(WizProtocol.mergeReply(found, "10.0.0.52",
                "{\"method\":\"registration\",\"result\":{\"mac\":\"6c299022e08d\"}}"),
                "a registration reply with only a MAC is accepted");
        WizProtocol.Device regDev = found.get("10.0.0.52");
        check(regDev != null && "WiZ light e08d".equals(regDev.name),
                "a registration reply names the bulb from its MAC");
        java.util.Map<String, WizProtocol.Device> mergedFound = new HashMap<>();
        WizProtocol.mergeDevices(mergedFound, new ArrayList<>(found.values()));
        WizProtocol.mergeDevices(mergedFound, new ArrayList<>(found.values()));
        check(mergedFound.size() == found.size(),
                "mergeDevices joins replies from several sockets without duplicates");

        // ---- Bluetooth LE device classification ---------------------------
        check(WizProtocol.BLE_COMPANY_ID == 0x0617,
                "the WiZ Bluetooth company ID is 0x0617");
        check(WizProtocol.isWizBleName("wiz_aabbcc"),
                "a wiz_ name is a WiZ Bluetooth name");
        check(WizProtocol.isWizBleName("WiZConfig_bbcc"),
                "a WiZConfig_ name is a WiZ Bluetooth name");
        check(WizProtocol.isWizBleName("WIZ-1234"),
                "WiZ name matching ignores case");
        check(!WizProtocol.isWizBleName("ESP_1234") && !WizProtocol.isWizBleName(null)
                && !WizProtocol.isWizBleName("   "),
                "other or empty names are not WiZ Bluetooth names");
        check(WizProtocol.isWizBleAdvertisement("", true),
                "the WiZ company ID alone identifies a WiZ advertisement");
        check(WizProtocol.isWizBleAdvertisement("wiz_aabbcc", false),
                "a wiz name identifies a WiZ advertisement");
        check(!WizProtocol.isWizBleAdvertisement("ESP_1234", false),
                "an unrelated advertisement is ignored");

        Map<String, WizProtocol.BleDevice> ble = new HashMap<>();
        WizProtocol.mergeBleDevice(ble, new WizProtocol.BleDevice("", "AA:BB:CC:DD:EE:01", -80));
        WizProtocol.mergeBleDevice(ble, new WizProtocol.BleDevice("wiz_aabbcc", "aa:bb:cc:dd:ee:01", -62));
        WizProtocol.mergeBleDevice(ble, new WizProtocol.BleDevice("", "aa:bb:cc:dd:ee:01", -70));
        check(ble.size() == 1, "mergeBleDevice keeps one entry per Bluetooth address");
        WizProtocol.BleDevice bleDev = ble.values().iterator().next();
        check("wiz_aabbcc".equals(bleDev.name), "mergeBleDevice keeps a seen name");
        check(bleDev.rssi == -62, "mergeBleDevice keeps the strongest signal");
        check("WiZ Bluetooth 0002".equals(WizProtocol.bleDisplayName(
                new WizProtocol.BleDevice("", "AA:BB:CC:DD:00:02", -70))),
                "an unnamed Bluetooth device gets a name from its address");
        check("wiz_aabbcc".equals(WizProtocol.bleDisplayName(bleDev)),
                "a named Bluetooth device keeps its name");
        List<WizProtocol.BleDevice> bleList = new ArrayList<>(ble.values());
        bleList.add(new WizProtocol.BleDevice("wiz_ffffff", "AA:BB:CC:DD:EE:FF", -55));
        WizProtocol.sortBleDevices(bleList);
        check("wiz_aabbcc".equals(bleList.get(0).name)
                && "wiz_ffffff".equals(bleList.get(1).name),
                "Bluetooth devices sort by display name");
        check(WizProtocol.bleMatchesMac("AA:BB:CC:DD:EE:01", "",
                "a8bb50ddee01"), "a Bluetooth address matches the Wi-Fi MAC suffix");
        check(WizProtocol.bleMatchesMac("AA:BB:CC:00:00:00", "wiz_777e5e",
                "a8bb50777e5e"), "a wiz_ name matches the Wi-Fi MAC suffix");
        check(!WizProtocol.bleMatchesMac("AA:BB:CC:00:00:00", "wiz_777e5e",
                "a8bb50112233"), "a different MAC suffix does not match");
        check(!WizProtocol.bleMatchesMac("AA:BB:CC:00:00:00", "", ""),
                "an empty Wi-Fi MAC never matches");

        // ---- live discovery against a fake bulb --------------------------
        final DatagramSocket fake = new DatagramSocket(null);
        fake.setReuseAddress(true);
        fake.bind(new java.net.InetSocketAddress(
                InetAddress.getByName("127.0.0.1"), 38899));
        fake.setSoTimeout(200);
        final AtomicBoolean running = new AtomicBoolean(true);
        final List<String> seen = new ArrayList<>();
        Thread responder = new Thread(new Runnable() {
            @Override
            public void run() {
                byte[] buf = new byte[4096];
                while (running.get()) {
                    DatagramPacket packet = new DatagramPacket(buf, buf.length);
                    try {
                        fake.receive(packet);
                    } catch (SocketTimeoutException exc) {
                        continue;
                    } catch (Exception exc) {
                        break;
                    }
                    String text = new String(packet.getData(), 0,
                            packet.getLength(), StandardCharsets.UTF_8);
                    synchronized (seen) {
                        if (!seen.contains(text)) {
                            seen.add(text);
                        }
                    }
                    if (text.contains("getSystemConfig")) {
                        try {
                            byte[] out = ("{\"method\":\"getSystemConfig\",\"result\":"
                                    + "{\"mac\":\"6c2990567cca\","
                                    + "\"moduleName\":\"ESP01_SHRGB1C_31\"}}")
                                    .getBytes(StandardCharsets.UTF_8);
                            fake.send(new DatagramPacket(out, out.length,
                                    packet.getAddress(), packet.getPort()));
                        } catch (Exception ignored) {
                        }
                    } else if (text.contains("registration")) {
                        try {
                            byte[] out = ("{\"method\":\"registration\",\"result\":"
                                    + "{\"mac\":\"6c2990567cca\"}}")
                                    .getBytes(StandardCharsets.UTF_8);
                            fake.send(new DatagramPacket(out, out.length,
                                    packet.getAddress(), packet.getPort()));
                        } catch (Exception ignored) {
                        }
                    } else if (text.contains("getPilot")) {
                        try {
                            byte[] out = ("{\"method\":\"getPilot\",\"result\":"
                                    + "{\"state\":true,\"dimming\":100,"
                                    + "\"r\":255,\"g\":0,\"b\":0}}")
                                    .getBytes(StandardCharsets.UTF_8);
                            fake.send(new DatagramPacket(out, out.length,
                                    packet.getAddress(), packet.getPort()));
                        } catch (Exception ignored) {
                        }
                    }
                }
            }
        }, "fake-wiz-bulb");
        responder.setDaemon(true);
        responder.start();
        try {
            // 1) Broadcast + subnet sweep path (local IP 127.0.0.1).
            DatagramSocket client = new DatagramSocket(0,
                    InetAddress.getByName("127.0.0.1"));
            client.setBroadcast(true);
            List<WizProtocol.Device> devices = WizProtocol.runDiscovery(
                    client, Arrays.asList("127.0.0.1"), new ArrayList<String>(),
                    "127.0.0.1", 1500);
            client.close();
            check(devices.size() == 1, "discovery finds the fake bulb");
            check("6c2990567cca".equals(devices.get(0).mac),
                    "discovery parses the getSystemConfig reply");
            check("WiZ light 7cca".equals(devices.get(0).name),
                    "discovery names the bulb from its MAC");
            check("127.0.0.1".equals(devices.get(0).ip),
                    "discovery records the responder IP");
            synchronized (seen) {
                check(seen.contains(WizProtocol.PROBE_SYSTEM),
                        "discovery sends getSystemConfig probes");
                check(seen.contains(WizProtocol.PROBE_PILOT),
                        "discovery sends getPilot probes");
                check(seen.contains(WizProtocol.PROBE_REGISTER),
                        "discovery sends the registration probe");
            }

            // 2) Saved-bulb unicast path, no broadcast targets, no sweep.
            DatagramSocket client2 = new DatagramSocket(0,
                    InetAddress.getByName("127.0.0.1"));
            List<WizProtocol.Device> saved = WizProtocol.runDiscovery(
                    client2, new ArrayList<String>(),
                    Arrays.asList("127.0.0.1"), "", 1200);
            client2.close();
            check(saved.size() == 1 && "127.0.0.1".equals(saved.get(0).ip),
                    "a saved bulb answers a direct unicast probe");
            check("device".equals(saved.get(0).type),
                    "a getPilot-only reply is still included (typed as device)");
            check("WiZ light 7cca".equals(saved.get(0).name),
                    "a unicast registration reply names the bulb from its MAC");

            // 3) Sweep-only path: no broadcast targets and no saved IPs. The
            // local IP is in the fake bulb's /24 but is not the bulb's address.
            DatagramSocket client3 = new DatagramSocket(0,
                    InetAddress.getByName("127.0.0.1"));
            List<WizProtocol.Device> swept = WizProtocol.runDiscovery(
                    client3, new ArrayList<String>(), new ArrayList<String>(),
                    "127.0.0.2", 1500);
            client3.close();
            check(swept.size() == 1 && "127.0.0.1".equals(swept.get(0).ip),
                    "the unicast subnet sweep finds a bulb with no broadcast");

            // 4) A list of local IPs sweeps every /24 in the list.
            DatagramSocket client4 = new DatagramSocket();
            List<WizProtocol.Device> multi = WizProtocol.runDiscovery(
                    client4, new ArrayList<String>(), new ArrayList<String>(),
                    Arrays.asList("10.99.0.5", "127.0.0.2"), 1200);
            client4.close();
            check(multi.size() == 1 && "127.0.0.1".equals(multi.get(0).ip),
                    "discovery sweeps every local IP subnet");
        } finally {
            running.set(false);
            fake.close();
            responder.join(1000);
        }
        System.out.println("All WizProtocol checks passed (" + checks + ").");
    }
}
