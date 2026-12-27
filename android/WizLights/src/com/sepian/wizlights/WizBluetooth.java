package com.sepian.wizlights;

import android.Manifest;
import android.bluetooth.BluetoothAdapter;
import android.bluetooth.BluetoothDevice;
import android.bluetooth.BluetoothManager;
import android.bluetooth.le.BluetoothLeScanner;
import android.bluetooth.le.ScanCallback;
import android.bluetooth.le.ScanRecord;
import android.bluetooth.le.ScanResult;
import android.bluetooth.le.ScanSettings;
import android.content.Context;
import android.content.pm.PackageManager;
import android.location.LocationManager;
import android.os.Build;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * Bluetooth LE discovery for nearby WiZ devices.
 *
 * WiZ bulbs and remotes advertise with the WiZ Connected Bluetooth company ID
 * (0x0617), and some use a name starting with "wiz". Bluetooth is visible only
 * while a WiZ device is in pairing mode or for a few minutes after it is
 * powered on; control stays on Wi-Fi over UDP.
 */
final class WizBluetooth {
    static final String NO_ADAPTER = "This phone has no Bluetooth.";
    static final String OFF = "Bluetooth is off.";
    static final String NEED_NEARBY = "Allow Nearby devices to scan Bluetooth.";
    static final String NEED_LOCATION = "Allow Location to scan Bluetooth.";
    static final String LOCATION_OFF = "Turn on Location to scan Bluetooth.";
    static final String UNAVAILABLE = "Bluetooth scan is not available.";

    static final class Result {
        final List<WizProtocol.BleDevice> devices = new ArrayList<>();
        String error = "";
    }

    private WizBluetooth() {
    }

    static Result scan(Context context, int timeoutMs) {
        Result result = new Result();
        if (context == null) {
            result.error = UNAVAILABLE;
            return result;
        }
        Context appContext = context.getApplicationContext();
        BluetoothAdapter adapter = null;
        try {
            BluetoothManager manager = (BluetoothManager) appContext
                    .getSystemService(Context.BLUETOOTH_SERVICE);
            adapter = manager == null ? null : manager.getAdapter();
        } catch (Exception ignored) {
            adapter = null;
        }
        if (adapter == null) {
            result.error = NO_ADAPTER;
            return result;
        }
        if (!adapter.isEnabled()) {
            result.error = OFF;
            return result;
        }
        if (!hasPermission(appContext)) {
            result.error = Build.VERSION.SDK_INT >= 31 ? NEED_NEARBY : NEED_LOCATION;
            return result;
        }
        if (Build.VERSION.SDK_INT < 31 && !locationOn(appContext)) {
            result.error = LOCATION_OFF;
            return result;
        }
        BluetoothLeScanner scanner;
        try {
            scanner = adapter.getBluetoothLeScanner();
        } catch (Exception exc) {
            result.error = UNAVAILABLE;
            return result;
        }
        if (scanner == null) {
            result.error = UNAVAILABLE;
            return result;
        }

        final Map<String, WizProtocol.BleDevice> found = new LinkedHashMap<>();
        final String[] scanError = new String[]{""};
        final ScanCallback callback = new ScanCallback() {
            @Override
            public void onScanResult(int callbackType, ScanResult scanResult) {
                if (scanResult == null) {
                    return;
                }
                BluetoothDevice device = scanResult.getDevice();
                if (device == null) {
                    return;
                }
                ScanRecord record = scanResult.getScanRecord();
                String name = record == null ? null : record.getDeviceName();
                if (name == null || name.trim().isEmpty()) {
                    try {
                        name = device.getName();
                    } catch (SecurityException ignored) {
                        name = null;
                    } catch (Exception ignored) {
                        name = null;
                    }
                }
                boolean wizCompany = false;
                if (record != null) {
                    try {
                        wizCompany = record.getManufacturerSpecificData(
                                WizProtocol.BLE_COMPANY_ID) != null;
                    } catch (Exception ignored) {
                        wizCompany = false;
                    }
                }
                if (!WizProtocol.isWizBleAdvertisement(name, wizCompany)) {
                    return;
                }
                WizProtocol.BleDevice fresh = new WizProtocol.BleDevice(
                        name, device.getAddress(), scanResult.getRssi());
                synchronized (found) {
                    WizProtocol.mergeBleDevice(found, fresh);
                }
            }

            @Override
            public void onScanFailed(int errorCode) {
                synchronized (scanError) {
                    if (scanError[0].isEmpty()) {
                        scanError[0] = "Bluetooth scan failed (" + errorCode + ").";
                    }
                }
            }
        };

        try {
            ScanSettings settings = new ScanSettings.Builder()
                    .setScanMode(ScanSettings.SCAN_MODE_LOW_LATENCY)
                    .build();
            scanner.startScan(null, settings, callback);
        } catch (SecurityException exc) {
            result.error = Build.VERSION.SDK_INT >= 31 ? NEED_NEARBY : NEED_LOCATION;
            return result;
        } catch (Exception exc) {
            result.error = UNAVAILABLE;
            return result;
        }
        try {
            Thread.sleep(Math.max(500, timeoutMs));
        } catch (InterruptedException exc) {
            Thread.currentThread().interrupt();
        } finally {
            try {
                scanner.stopScan(callback);
            } catch (Exception ignored) {
            }
        }
        try {
            Thread.sleep(80);
        } catch (InterruptedException exc) {
            Thread.currentThread().interrupt();
        }
        synchronized (found) {
            result.devices.addAll(found.values());
        }
        WizProtocol.sortBleDevices(result.devices);
        synchronized (scanError) {
            if (result.error.isEmpty() && !scanError[0].isEmpty()) {
                result.error = scanError[0];
            }
        }
        return result;
    }

    private static boolean hasPermission(Context context) {
        if (Build.VERSION.SDK_INT >= 31) {
            return context.checkSelfPermission(Manifest.permission.BLUETOOTH_SCAN)
                    == PackageManager.PERMISSION_GRANTED;
        }
        return context.checkSelfPermission(Manifest.permission.ACCESS_FINE_LOCATION)
                == PackageManager.PERMISSION_GRANTED;
    }

    private static boolean locationOn(Context context) {
        try {
            LocationManager manager = (LocationManager) context
                    .getSystemService(Context.LOCATION_SERVICE);
            if (manager == null) {
                return true;
            }
            if (Build.VERSION.SDK_INT >= 28) {
                return manager.isLocationEnabled();
            }
            return manager.isProviderEnabled(LocationManager.GPS_PROVIDER)
                    || manager.isProviderEnabled(LocationManager.NETWORK_PROVIDER);
        } catch (Exception ignored) {
            return true;
        }
    }
}
