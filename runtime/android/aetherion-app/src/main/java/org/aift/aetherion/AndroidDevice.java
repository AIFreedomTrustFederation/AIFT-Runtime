package org.aift.aetherion;

import android.app.ActivityManager;
import android.content.Context;
import android.os.BatteryManager;
import android.os.Build;
import android.os.PowerManager;
import java.io.BufferedReader;
import java.io.File;
import java.io.FileReader;
import java.io.IOException;
import java.util.Arrays;
import org.aift.aetherion.core.Admission;

/** Device measurement for admission, using the same sources as the bootstrap engine. */
final class AndroidDevice {
    private AndroidDevice() {}

    /** MemTotal / MemAvailable from /proc/meminfo (as hardware.memory() reads), else ActivityManager. */
    static Admission.Device measure(Context c, File storage) {
        long total = -1, avail = -1;
        try (BufferedReader r = new BufferedReader(new FileReader("/proc/meminfo"))) {
            String line;
            while ((line = r.readLine()) != null) {
                if (line.startsWith("MemTotal:")) total = kib(line) / 1024;
                else if (line.startsWith("MemAvailable:")) avail = kib(line) / 1024;
            }
        } catch (IOException | NumberFormatException e) {
            total = avail = -1;
        }
        if (total <= 0 || avail < 0) {
            ActivityManager am = (ActivityManager) c.getSystemService(Context.ACTIVITY_SERVICE);
            ActivityManager.MemoryInfo mi = new ActivityManager.MemoryInfo();
            am.getMemoryInfo(mi);
            total = mi.totalMem >> 20;
            avail = mi.availMem >> 20;
        }
        String arch = Arrays.asList(Build.SUPPORTED_64_BIT_ABIS).contains("arm64-v8a") ? "arm64" : "unsupported";
        return new Admission.Device(true, arch, total, avail, storage.getUsableSpace() >> 20);
    }

    private static long kib(String line) {
        return Long.parseLong(line.replaceAll("[^0-9]", ""));
    }

    static String sensors(Context c) {
        StringBuilder b = new StringBuilder();
        if (Build.VERSION.SDK_INT >= 29) {
            PowerManager pm = (PowerManager) c.getSystemService(Context.POWER_SERVICE);
            b.append("thermal status ").append(pm.getCurrentThermalStatus()).append(" (0 none … 6 shutdown)");
        }
        BatteryManager bm = (BatteryManager) c.getSystemService(Context.BATTERY_SERVICE);
        if (bm != null) {
            b.append(b.length() > 0 ? "; " : "").append("battery ")
                .append(bm.getIntProperty(BatteryManager.BATTERY_PROPERTY_CAPACITY)).append("%")
                .append(bm.isCharging() ? " charging" : "");
        }
        return b.toString();
    }

    /** Refuse to load the model while the device is thermally severe (PowerManager status >= 3). */
    static boolean tooHot(Context c) {
        if (Build.VERSION.SDK_INT < 29) return false;
        PowerManager pm = (PowerManager) c.getSystemService(Context.POWER_SERVICE);
        return pm.getCurrentThermalStatus() >= PowerManager.THERMAL_STATUS_SEVERE;
    }

    static String describe() {
        return Build.MANUFACTURER + " " + Build.MODEL + " · Android " + Build.VERSION.RELEASE + " (SDK "
            + Build.VERSION.SDK_INT + ") · " + String.join(",", Build.SUPPORTED_ABIS);
    }
}
