package com.sepian.wizlights;

import java.nio.charset.StandardCharsets;
import java.util.List;

/**
 * Desktop JVM checks for the pure-Java ESP-TOUCH encoder (WizProvision).
 * No phone, bulb or network is needed.
 */
public class WizProvisionTest {
    static int checks = 0;

    static void check(boolean ok, String message) {
        checks++;
        if (!ok) {
            throw new AssertionError("FAIL: " + message);
        }
        System.out.println("PASS: " + message);
    }

    static int[] codeAt(List<int[]> codes, int index) {
        for (int[] code : codes) {
            if (code[1] == index) {
                return code;
            }
        }
        return null;
    }

    public static void main(String[] args) {
        check(WizProvision.ESPTOUCH_PORT == 7001, "ESP-TOUCH sends to UDP port 7001");
        int[] guide = WizProvision.GUIDE_CODE;
        check(guide.length == 4 && guide[0] == 515 && guide[1] == 514
                        && guide[2] == 513 && guide[3] == 512,
                "the guide code is 515, 514, 513, 512");

        // ---- CRC-8 and field parsing --------------------------------------
        check(WizProvision.crc8(new byte[0]) == 0, "CRC-8 of no bytes is 0");
        check(WizProvision.crc8("test".getBytes(StandardCharsets.UTF_8)) == 0x4c,
                "CRC-8 of 'test' is 0x4c");
        check("aabbccddeeff".equals(WizProvision.cleanBssid("AA:BB:CC:DD:EE:FF")),
                "a BSSID is cleaned to 12 lowercase hex digits");
        check("".equals(WizProvision.cleanBssid("not a bssid")),
                "a bad BSSID is empty");
        byte[] bssidBytes = WizProvision.parseBssid("AA:BB:CC:DD:EE:FF");
        check(bssidBytes.length == 6 && (bssidBytes[0] & 0xff) == 0xaa
                        && (bssidBytes[5] & 0xff) == 0xff,
                "a BSSID parses to six bytes");
        byte[] zeroBssid = WizProvision.parseBssid("");
        boolean zeros = zeroBssid.length == 6;
        for (byte b : zeroBssid) {
            if (b != 0) {
                zeros = false;
            }
        }
        check(zeros, "an unknown BSSID becomes six zero bytes");
        byte[] ipBytes = WizProvision.parseIp("192.168.1.42");
        check(ipBytes != null && (ipBytes[0] & 0xff) == 192 && (ipBytes[3] & 0xff) == 42,
                "the phone IP parses to four bytes");
        check(WizProvision.parseIp("999.1.1.1") == null, "a bad phone IP is null");

        // ---- validation ---------------------------------------------------
        check(!WizProvision.validate("", "secret").isEmpty(),
                "an empty Wi-Fi name is rejected");
        check(!WizProvision.validate("        ", "secret").isEmpty(),
                "a blank Wi-Fi name is rejected");
        check(WizProvision.validate("HomeNet", "p@ssw0rd!").isEmpty(),
                "a normal Wi-Fi name and password pass");
        check(WizProvision.validate("HomeNet", "").isEmpty(),
                "an open network with no password passes");
        check(!WizProvision.validate("123456789012345678901234567890123", "secret")
                        .isEmpty(),
                "a Wi-Fi name longer than 32 bytes is rejected");
        check(!WizProvision.validate("HomeNet",
                        "1234567890123456789012345678901234567890123456789012345678901234")
                        .isEmpty(),
                "a password longer than 63 bytes is rejected");

        // ---- datum layout -------------------------------------------------
        String ssid = "HomeNet";
        String password = "p@ssw0rd!";
        String bssid = "AA:BB:CC:DD:EE:FF";
        String ip = "192.168.1.42";
        byte[] ssidBytes = ssid.getBytes(StandardCharsets.UTF_8);
        byte[] pwdBytes = password.getBytes(StandardCharsets.UTF_8);
        List<int[]> codes = WizProvision.dataCodes(ssid, password, bssid, ip);
        int totalLen = 5 + 4 + pwdBytes.length + ssidBytes.length;
        check(codes.get(0)[1] == 0 && codes.get(0)[0] == totalLen,
                "datum code 0 is the total length");
        check(codes.get(1)[1] == 1 && codes.get(1)[0] == pwdBytes.length,
                "datum code 1 is the password length");
        check(codes.get(2)[1] == 2 && codes.get(2)[0] == WizProvision.crc8(ssidBytes),
                "datum code 2 is the SSID CRC-8");
        check(codes.get(3)[1] == 3 && codes.get(3)[0] == WizProvision.crc8(bssidBytes),
                "datum code 3 is the BSSID CRC-8");
        check(codes.get(4)[1] == 4, "datum code 4 is the total XOR");
        boolean ipOk = true;
        for (int i = 0; i < 4; i++) {
            int[] code = codeAt(codes, 5 + i);
            if (code == null || code[0] != (ipBytes[i] & 0xff)) {
                ipOk = false;
            }
        }
        check(ipOk, "the four phone IP bytes sit at indexes 5 to 8");
        boolean pwdOk = true;
        for (int i = 0; i < pwdBytes.length; i++) {
            int[] code = codeAt(codes, 9 + i);
            if (code == null || code[0] != (pwdBytes[i] & 0xff)) {
                pwdOk = false;
            }
        }
        check(pwdOk, "the password bytes follow the phone IP");
        boolean ssidOk = true;
        for (int i = 0; i < ssidBytes.length; i++) {
            int[] code = codeAt(codes, 9 + pwdBytes.length + i);
            if (code == null || code[0] != (ssidBytes[i] & 0xff)) {
                ssidOk = false;
            }
        }
        check(ssidOk, "the SSID bytes follow the password");
        boolean bssidOk = true;
        int[] insertAt = {5, 9, 13, 17, 21, 25};
        for (int i = 0; i < 6; i++) {
            int[] code = codeAt(codes, totalLen + i);
            if (code == null || code[0] != (bssidBytes[i] & 0xff)
                    || codes.get(insertAt[i]) != code) {
                bssidOk = false;
            }
        }
        check(bssidOk, "the six BSSID bytes sit at positions 5, 9, 13, 17, 21, 25");
        int totalXor = codes.get(4)[0] & 0xff;
        int wantXor = 0;
        for (int[] code : codes) {
            if (code[1] == 4 || code[1] >= totalLen) {
                continue;
            }
            wantXor ^= code[0] & 0xff;
        }
        check(totalXor == wantXor, "the total XOR covers every datum byte except the BSSID");
        int maxIndex = 0;
        for (int[] code : codes) {
            maxIndex = Math.max(maxIndex, code[1]);
        }
        check(maxIndex <= 127, "every datum index fits the one-byte index field");

        boolean threw = false;
        try {
            WizProvision.packetLengths(ssid, password, bssid, "not-an-ip");
        } catch (IllegalArgumentException exc) {
            threw = true;
        }
        check(threw, "a bad phone IP is rejected when encoding packets");

        // ---- packet lengths and round trip --------------------------------
        int[] lengths = WizProvision.packetLengths(ssid, password, bssid, ip);
        check(lengths.length == 4 + codes.size() * 3,
                "packet lengths are the guide code plus three packets per datum code");
        boolean guideOk = true;
        for (int i = 0; i < 4; i++) {
            if (lengths[i] != guide[i]) {
                guideOk = false;
            }
        }
        check(guideOk, "the packet list starts with the guide code");
        int max = 0;
        boolean sizesOk = true;
        for (int len : lengths) {
            if (len <= 40 || len >= 1400) {
                sizesOk = false;
            }
            max = Math.max(max, len);
        }
        check(sizesOk && max < 1400, "every packet length is valid and below the MTU");

        int codeCount = (lengths.length - 4) / 3;
        boolean decodedOk = codeCount == codes.size();
        if (decodedOk) {
            for (int i = 0; i < codeCount; i++) {
                int first = lengths[4 + i * 3] - WizProvision.EXTRA_LEN;
                int index = lengths[4 + i * 3 + 1] - WizProvision.EXTRA_LEN - 0x100;
                int last = lengths[4 + i * 3 + 2] - WizProvision.EXTRA_LEN;
                int value = ((first & 0x0f) << 4) | (last & 0x0f);
                int crc = WizProvision.crc8(new byte[]{(byte) value, (byte) index});
                boolean crcOk = ((first >> 4) & 0x0f) == ((crc >> 4) & 0x0f)
                        && ((last >> 4) & 0x0f) == (crc & 0x0f);
                if (!crcOk || value != codes.get(i)[0] || index != codes.get(i)[1]) {
                    decodedOk = false;
                    break;
                }
            }
        }
        check(decodedOk, "the packet lengths decode back to the datum with a valid CRC-8");

        // ---- UDP payload --------------------------------------------------
        byte[] payload = WizProvision.payload(64);
        boolean ones = payload.length == 64;
        for (byte b : payload) {
            if (b != '1') {
                ones = false;
            }
        }
        check(ones, "UDP payloads are '1' bytes up to the encoded length");

        int[] open = WizProvision.packetLengths("Cafe", "", "", "10.0.0.12");
        check(open.length > 4 && (open.length - 4) % 3 == 0,
                "an open network with no BSSID still encodes");

        // ---- ESP-TOUCH V2 -------------------------------------------------
        check(WizProvision.V2_APP_PORT == 18266
                        && WizProvision.V2_APP_PORT_STEP == 10000
                        && WizProvision.V2_APP_PORT_COUNT == 4
                        && WizProvision.V2_ACK_PORT == 7002,
                "ESP-TOUCH V2 listens on 18266, 28266, 38266, 48266 and replies on 7002");
        check(WizProvision.V2_SYNC_LEN == 1048 && WizProvision.V2_SEQ_BASE == 128
                        && WizProvision.V2_SEQ_SIZE_BASE == 1072,
                "V2 sync block is 1048, sequence 128 + n, sequence size 1072 + n");
        byte[] v2Head = WizProvision.v2Head(ssid, password, bssid, 0);
        check(v2Head.length == 6 && (v2Head[0] & 0xff) == ssidBytes.length
                        && (v2Head[1] & 0xff) == pwdBytes.length
                        && v2Head[2] == 0,
                "V2 head holds the SSID length, password length and no reserved data");
        check((v2Head[3] & 0xff) == WizProvision.crc8(bssidBytes),
                "V2 head holds the BSSID CRC-8");
        check((v2Head[4] & 0xff) == 1,
                "V2 flag says IPv4, no encryption, phone port 0, version 0");
        check((v2Head[5] & 0xff) == WizProvision.crc8(new byte[]{v2Head[0], v2Head[1],
                        v2Head[2], v2Head[3], v2Head[4]}),
                "V2 head last byte is the CRC-8 of the first five bytes");
        check((WizProvision.v2Head(ssid, password, bssid, 2)[4] & 0xff) == 17,
                "V2 flag holds the phone port index in bits 3 and 4");

        int[] v2 = WizProvision.v2Blocks(ssid, password, bssid, 0);
        check(v2.length == 56, "V2 blocks for a 7-byte name and 9-byte password are 56 long");
        check(v2[0] == 1048 && v2[2] == 1048 && v2[1] == 1076 && v2[3] == 1076,
                "V2 starts with sync, sequence size (5 chunks), sync, sequence size");
        int v2Bit0 = ((v2Head[5] & 1))
                | (((v2Head[4] & 1)) << 1)
                | (((v2Head[3] & 1)) << 2)
                | (((v2Head[2] & 1)) << 3)
                | (((v2Head[1] & 1)) << 4)
                | (((v2Head[0] & 1)) << 5);
        check(v2[4] == ((0 << 7) | (1 << 6) | v2Bit0),
                "V2 first data block carries bit 0 of the six head bytes");
        int v2Bit7 = ((v2Head[5] >> 7) & 1)
                | (((v2Head[4] >> 7) & 1) << 1)
                | (((v2Head[3] >> 7) & 1) << 2)
                | (((v2Head[2] >> 7) & 1) << 3)
                | (((v2Head[1] >> 7) & 1) << 4)
                | (((v2Head[0] >> 7) & 1) << 5);
        check(v2[11] == ((7 << 7) | (1 << 6) | v2Bit7),
                "V2 head uses eight data blocks, one per bit position");
        check(v2[12] == 128 && v2[13] == 128 && v2[14] == 128,
                "V2 second chunk starts with three sequence blocks (128)");
        boolean v2Sizes = true;
        for (int block : v2) {
            if (block <= 0 || block >= 1400) {
                v2Sizes = false;
            }
        }
        check(v2Sizes, "every V2 block length is valid and below the MTU");
        check(v2[15] == ((0 << 7) | (1 << 6) | 0) || (v2[15] & 0xc0) == 0x40,
                "V2 password data blocks use the 0x40 bit marker");
        boolean v2Threw = false;
        try {
            WizProvision.v2Blocks("123456789012345678901234567890123", "secret", bssid, 0);
        } catch (IllegalArgumentException exc) {
            v2Threw = true;
        }
        check(v2Threw, "V2 rejects a Wi-Fi name longer than 32 bytes");

        String[] ack7 = WizProvision.parseAck(new byte[]{1, (byte) 0x98, 0x77,
                (byte) 0xd5, (byte) 0xaa, (byte) 0xbb, (byte) 0xcc});
        check(ack7 != null && "9877d5aabbcc".equals(ack7[0]) && ack7[1].isEmpty(),
                "a 7-byte V2 answer gives the MAC and no IP");
        String[] ack11 = WizProvision.parseAck(new byte[]{1, (byte) 0x98, 0x77,
                (byte) 0xd5, (byte) 0xaa, (byte) 0xbb, (byte) 0xcc,
                (byte) 192, (byte) 168, 1, 50});
        check(ack11 != null && "9877d5aabbcc".equals(ack11[0])
                        && "192.168.1.50".equals(ack11[1]),
                "an 11-byte V1 answer gives the MAC and IP");
        check(WizProvision.parseAck(new byte[]{1, 2, 3}) == null,
                "a short answer packet is ignored");

        System.out.println("All WizProvision checks passed (" + checks + " checks).");
    }
}
