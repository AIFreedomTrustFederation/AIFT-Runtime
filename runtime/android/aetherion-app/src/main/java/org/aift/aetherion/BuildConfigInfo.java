package org.aift.aetherion;

import android.content.Context;
import android.content.pm.PackageManager;

final class BuildConfigInfo {
    private BuildConfigInfo() {}

    static String version(Context c) {
        try {
            return c.getPackageManager().getPackageInfo(c.getPackageName(), 0).versionName + " (" + c.getPackageName() + ")";
        } catch (PackageManager.NameNotFoundException e) {
            return "unknown";
        }
    }
}
