package com.sepian.wizlights;

import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Locale;

/**
 * Pure-Java ESP-TOUCH (Espressif SmartConfig) encoder used to put a new WiZ
 * bulb on the home Wi-Fi without the WiZ app or a cloud account.
 *
 * The Wi-Fi name, password, router BSSID and phone IP are encoded into the
 * length of broadcast UDP packets (port 7001). Two encodings are supported:
 * ESP-TOUCH V1 (a fixed four-packet guide code, then data codes) and
 * ESP-TOUCH V2 (sync, sequence and data blocks; the phone listens for the
 * bulb answer on port 18266). A bulb in pairing mode listens in monitor mode
 * and rebuilds the credentials from the frame lengths. The byte layout and
 * CRC-8 table follow Espressif's reference Android implementation.
 */
final class WizProvision {
    static final int ESPTOUCH_PORT = 7001;
    static final int EXTRA_LEN = 40;
    static final int GUIDE_CODE_INTERVAL_MS = 8;
    static final int DATA_CODE_INTERVAL_MS = 8;
    static final int GUIDE_CODE_TIMEOUT_MS = 2000;
    static final int DATA_CODE_TIMEOUT_MS = 4000;
    static final int MAX_SSID_BYTES = 32;
    static final int MAX_PASSWORD_BYTES = 63;
    static final int[] GUIDE_CODE = {515, 514, 513, 512};

    private static final int CRC_POLYNOM = 0x8c;
    private static final short[] CRC_TABLE = new short[256];

    static {
        for (int dividend = 0; dividend < 256; dividend++) {
            int remainder = dividend;
            for (int bit = 0; bit < 8; bit++) {
                if ((remainder & 0x01) != 0) {
                    remainder = (remainder >>> 1) ^ CRC_POLYNOM;
                } else {
                    remainder >>>= 1;
                }
            }
            CRC_TABLE[dividend] = (short) remainder;
        }
    }

    private WizProvision() {
    }

    /** CRC-8 used by ESP-TOUCH (table polynomial 0x8c, start value 0). */
    static int crc8(byte[] data) {
        int value = 0;
        if (data == null) {
            return 0;
        }
        for (byte datum : data) {
            int index = (datum ^ value) & 0xff;
            value = (CRC_TABLE[index] ^ (value << 8)) & 0xff;
        }
        return value;
    }

    /** Twelve lowercase hex digits, or "" when the value is not a BSSID. */
    static String cleanBssid(String bssid) {
        if (bssid == null) {
            return "";
        }
        String hex = bssid.toLowerCase(Locale.US).replaceAll("[^0-9a-f]", "");
        return hex.length() == 12 ? hex : "";
    }

    /** Six BSSID bytes. An unknown BSSID becomes six zero bytes. */
    static byte[] parseBssid(String bssid) {
        String hex = cleanBssid(bssid);
        byte[] out = new byte[6];
        if (hex.isEmpty()) {
            return out;
        }
        for (int i = 0; i < 6; i++) {
            out[i] = (byte) Integer.parseInt(hex.substring(i * 2, i * 2 + 2), 16);
        }
        return out;
    }

    /** Four IPv4 bytes, or null when the text is not an IPv4 address. */
    static byte[] parseIp(String ip) {
        if (ip == null) {
            return null;
        }
        String[] parts = ip.trim().split("\\.");
        if (parts.length != 4) {
            return null;
        }
        byte[] out = new byte[4];
        for (int i = 0; i < 4; i++) {
            try {
                int value = Integer.parseInt(parts[i]);
                if (value < 0 || value > 255) {
                    return null;
                }
                out[i] = (byte) value;
            } catch (NumberFormatException exc) {
                return null;
            }
        }
        return out;
    }

    /** Empty text when the Wi-Fi details can be sent, else a short reason. */
    static String validate(String ssid, String password) {
        if (ssid == null || ssid.trim().isEmpty()) {
            return "Enter the Wi-Fi name.";
        }
        if (ssid.getBytes(StandardCharsets.UTF_8).length > MAX_SSID_BYTES) {
            return "The Wi-Fi name is too long (32 bytes at most).";
        }
        String pwd = password == null ? "" : password;
        if (pwd.getBytes(StandardCharsets.UTF_8).length > MAX_PASSWORD_BYTES) {
            return "The Wi-Fi password is too long (63 bytes at most).";
        }
        return "";
    }

    /**
     * Datum codes as {value, index} pairs, in send order. The first five
     * codes are total length, password length, SSID CRC-8, BSSID CRC-8 and
     * total XOR; then the phone IP, password and SSID bytes, with the six
     * BSSID bytes placed at every fourth position.
     */
    static List<int[]> dataCodes(String ssid, String password, String bssid, String ip) {
        byte[] ssidBytes = ssid.getBytes(StandardCharsets.UTF_8);
        byte[] pwdBytes = (password == null ? "" : password)
                .getBytes(StandardCharsets.UTF_8);
        byte[] bssidBytes = parseBssid(bssid);
        byte[] ipBytes = parseIp(ip);
        if (ipBytes == null) {
            throw new IllegalArgumentException("bad IPv4 address: " + ip);
        }
        int totalLen = 5 + 4 + pwdBytes.length + ssidBytes.length;
        if (totalLen + bssidBytes.length > 127) {
            throw new IllegalArgumentException("Wi-Fi details are too long");
        }
        int totalXor = 0;
        List<int[]> codes = new ArrayList<>();
        codes.add(new int[]{totalLen & 0xff, 0});
        totalXor ^= totalLen & 0xff;
        codes.add(new int[]{pwdBytes.length & 0xff, 1});
        totalXor ^= pwdBytes.length & 0xff;
        int ssidCrc = crc8(ssidBytes);
        int bssidCrc = crc8(bssidBytes);
        codes.add(new int[]{ssidCrc, 2});
        totalXor ^= ssidCrc;
        codes.add(new int[]{bssidCrc, 3});
        totalXor ^= bssidCrc;
        for (int i = 0; i < ipBytes.length; i++) {
            int value = ipBytes[i] & 0xff;
            totalXor ^= value;
            codes.add(new int[]{value, i + 5});
        }
        for (int i = 0; i < pwdBytes.length; i++) {
            int value = pwdBytes[i] & 0xff;
            totalXor ^= value;
            codes.add(new int[]{value, i + 9});
        }
        for (int i = 0; i < ssidBytes.length; i++) {
            int value = ssidBytes[i] & 0xff;
            totalXor ^= value;
            codes.add(new int[]{value, i + 9 + pwdBytes.length});
        }
        codes.add(4, new int[]{totalXor & 0xff, 4});
        int insert = 5;
        for (int i = 0; i < bssidBytes.length; i++) {
            codes.add(Math.min(insert, codes.size()),
                    new int[]{bssidBytes[i] & 0xff, totalLen + i});
            insert += 4;
        }
        return codes;
    }

    /** The three UDP payload lengths for one datum code (high, index, low). */
    static int[] dataCodeLengths(int value, int index) {
        int crc = crc8(new byte[]{(byte) (value & 0xff), (byte) (index & 0xff)});
        int high = (value >> 4) & 0x0f;
        int low = value & 0x0f;
        int crcHigh = (crc >> 4) & 0x0f;
        int crcLow = crc & 0x0f;
        return new int[]{
                EXTRA_LEN + ((crcHigh << 4) | high),
                EXTRA_LEN + 0x100 + index,
                EXTRA_LEN + ((crcLow << 4) | low),
        };
    }

    /** UDP payload lengths: 4 guide packets, then 3 packets per datum code. */
    static int[] packetLengths(String ssid, String password, String bssid, String ip) {
        List<int[]> codes = dataCodes(ssid, password, bssid, ip);
        int[] out = new int[GUIDE_CODE.length + codes.size() * 3];
        int at = 0;
        for (int guide : GUIDE_CODE) {
            out[at++] = guide;
        }
        for (int[] code : codes) {
            int[] three = dataCodeLengths(code[0], code[1]);
            out[at++] = three[0];
            out[at++] = three[1];
            out[at++] = three[2];
        }
        return out;
    }

    /** The UDP payload the reference app sends: '1' bytes up to the length. */
    static byte[] payload(int length) {
        byte[] data = new byte[length];
        for (int i = 0; i < length; i++) {
            data[i] = '1';
        }
        return data;
    }

    // ---- ESP-TOUCH V2 (Espressif esptouch-v2 reference) -------------------

    /** First phone port that listens for the V2 answer (WiZ uses 18266). */
    static final int V2_APP_PORT = 18266;
    /** Phone ports for the V2 answer are 18266, 28266, 38266, 48266. */
    static final int V2_APP_PORT_STEP = 10000;
    static final int V2_APP_PORT_COUNT = 4;
    /** Bulb port that receives the one-byte phone reply to its answer. */
    static final int V2_ACK_PORT = 7002;
    static final int V2_SYNC_LEN = 1048;
    static final int V2_SEQ_BASE = 128;
    static final int V2_SEQ_SIZE_BASE = 1072;
    static final int V2_SEND_INTERVAL_MS = 15;
    static final int V2_SLOW_INTERVAL_MS = 100;
    static final int V2_SLOW_AFTER_MS = 45000;

    private static boolean hasHighBit(byte[] data) {
        for (byte b : data) {
            if (b < 0) {
                return true;
            }
        }
        return false;
    }

    private static void addPadding(List<Byte> out, int length, int factor) {
        int pad = (factor - length % factor) % factor;
        for (int i = 0; i < pad; i++) {
            out.add((byte) 0);
        }
    }

    /**
     * Six-byte V2 header: SSID and password lengths with an encode bit, the
     * BSSID CRC-8, the flag byte (IPv4, no encryption, phone port index,
     * version 0) and the header CRC-8.
     */
    static byte[] v2Head(String ssid, String password, String bssid, int portIndex) {
        byte[] ssidBytes = ssid.getBytes(StandardCharsets.UTF_8);
        byte[] pwdBytes = (password == null ? "" : password)
                .getBytes(StandardCharsets.UTF_8);
        byte[] head = new byte[6];
        head[0] = (byte) (ssidBytes.length | (hasHighBit(ssidBytes) ? 0x80 : 0));
        head[1] = (byte) (pwdBytes.length | (hasHighBit(pwdBytes) ? 0x80 : 0));
        head[2] = 0;
        head[3] = (byte) crc8(parseBssid(bssid));
        head[4] = (byte) (1 | ((portIndex & 0x03) << 3));
        head[5] = (byte) crc8(new byte[]{head[0], head[1], head[2], head[3], head[4]});
        return head;
    }

    /**
     * UDP payload lengths for ESP-TOUCH V2, sent with zero bytes to port 7001.
     * The bulb rebuilds 6-byte chunks from a sync block (1048), sequence
     * blocks (128 + sequence), bit-transposed data blocks and an optional CRC
     * block. The sequence-size block (1072 + count - 1) goes in the two empty
     * places of the sync group.
     */
    static int[] v2Blocks(String ssid, String password, String bssid, int portIndex) {
        String problem = validate(ssid, password);
        if (!problem.isEmpty()) {
            throw new IllegalArgumentException(problem);
        }
        byte[] head = v2Head(ssid, password, bssid, portIndex);
        byte[] pwd = (password == null ? "" : password)
                .getBytes(StandardCharsets.UTF_8);
        byte[] name = ssid.getBytes(StandardCharsets.UTF_8);
        boolean pwdEncoded = hasHighBit(pwd);
        boolean nameEncoded = hasHighBit(name);
        int pwdFactor = pwdEncoded ? 5 : 6;
        int nameFactor = nameEncoded ? 5 : 6;

        List<Byte> buffer = new ArrayList<>();
        for (byte b : head) {
            buffer.add(b);
        }
        for (byte b : pwd) {
            buffer.add(b);
        }
        addPadding(buffer, pwd.length, pwdFactor);
        int pwdEnd = buffer.size();
        for (byte b : name) {
            buffer.add(b);
        }
        addPadding(buffer, name.length, nameFactor);

        List<Integer> blocks = new ArrayList<>();
        int offset = 0;
        int sequence = -1;
        int count = 0;
        while (offset < buffer.size()) {
            int expect;
            boolean tailCrc;
            if (sequence == -1) {
                expect = 6;
                tailCrc = false;
            } else if (offset < pwdEnd) {
                expect = pwdFactor;
                tailCrc = !pwdEncoded;
            } else {
                expect = nameFactor;
                tailCrc = !nameEncoded;
            }
            int read = Math.min(expect, buffer.size() - offset);
            byte[] chunk = new byte[6];
            for (int i = 0; i < read; i++) {
                chunk[i] = buffer.get(offset + i);
            }
            offset += read;
            int seqCrc = crc8(Arrays.copyOf(chunk, read));
            if (expect < 6) {
                chunk[5] = (byte) seqCrc;
            }
            if (sequence == -1) {
                blocks.add(V2_SYNC_LEN);
                blocks.add(0);
                blocks.add(V2_SYNC_LEN);
                blocks.add(0);
            } else {
                int seqBlock = V2_SEQ_BASE + sequence;
                blocks.add(seqBlock);
                blocks.add(seqBlock);
                blocks.add(seqBlock);
            }
            int bits = tailCrc ? 7 : 8;
            for (int bit = 0; bit < bits; bit++) {
                int data = ((chunk[5] >> bit) & 1)
                        | (((chunk[4] >> bit) & 1) << 1)
                        | (((chunk[3] >> bit) & 1) << 2)
                        | (((chunk[2] >> bit) & 1) << 3)
                        | (((chunk[1] >> bit) & 1) << 4)
                        | (((chunk[0] >> bit) & 1) << 5);
                blocks.add((bit << 7) | (1 << 6) | data);
            }
            if (tailCrc) {
                blocks.add((7 << 7) | (1 << 6) | (seqCrc & 0xff));
            }
            sequence++;
            count++;
        }
        int sizeBlock = V2_SEQ_SIZE_BASE + count - 1;
        blocks.set(1, sizeBlock);
        blocks.set(3, sizeBlock);
        int[] out = new int[blocks.size()];
        for (int i = 0; i < out.length; i++) {
            out[i] = blocks.get(i);
        }
        return out;
    }

    /**
     * Reads a bulb ESP-TOUCH answer: {token, MAC[6], IP[4]?}. V2 answers are
     * 7 bytes (no IP), V1 answers are 11 bytes. Returns {mac, ip} with the MAC
     * as 12 lowercase hex digits, or null when the packet is too short.
     */
    static String[] parseAck(byte[] data) {
        if (data == null || data.length < 7) {
            return null;
        }
        StringBuilder mac = new StringBuilder();
        for (int i = 1; i <= 6; i++) {
            String hex = Integer.toHexString(data[i] & 0xff);
            if (hex.length() == 1) {
                mac.append('0');
            }
            mac.append(hex);
        }
        String ip = "";
        if (data.length >= 11) {
            ip = (data[7] & 0xff) + "." + (data[8] & 0xff) + "."
                    + (data[9] & 0xff) + "." + (data[10] & 0xff);
        }
        return new String[]{mac.toString(), ip};
    }
}
