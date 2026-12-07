package org.aift.aetherion;

import android.app.Activity;
import android.app.AlertDialog;
import android.app.Application;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageInfo;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.os.Bundle;
import android.os.SystemClock;
import android.provider.Settings;
import android.widget.Toast;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.lang.ref.WeakReference;
import java.net.URL;
import java.security.MessageDigest;
import java.util.concurrent.Executors;
import java.util.concurrent.ExecutorService;
import javax.net.ssl.HttpsURLConnection;
import org.aift.aetherion.core.MaintenanceGate;
import org.aift.aetherion.core.UpdatePolicy;

/** Automatically checks on foreground entry, off the UI thread. Never launches inference. */
public final class UpdateApplication extends Application implements Application.ActivityLifecycleCallbacks {
    static final MaintenanceGate MAINTENANCE = new MaintenanceGate();
    private static final String ROOT = "https://aifreedomtrust.com/updates/aetherion/stable/";
    private static final long RESERVE = 768L * 1024 * 1024;
    private static final long DEADLINE_MS = 5 * 60 * 1000L;
    private final ExecutorService worker = Executors.newSingleThreadExecutor();
    private WeakReference<Activity> foreground = new WeakReference<>(null);
    private boolean checking, prompted;
    private int started;
    private long lastCheck = -60000;
    private volatile UpdatePolicy staged;

    @Override public void onCreate() {
        super.onCreate();
        registerActivityLifecycleCallbacks(this);
    }
    @Override public void onActivityStarted(Activity a) {
        if (started++ == 0) prompted = false;
    }
    @Override public void onActivityStopped(Activity a) {
        if (started > 0) started--;
    }
    @Override public void onActivityResumed(Activity a) {
        if (!(a instanceof MainActivity)) return;
        foreground = new WeakReference<>(a);
        // Every cold launch and foreground entry checks automatically, coalescing rapid resumes.
        // No update network traffic until the release owner pins the public metadata key.
        if (BuildConfig.DEBUG || BuildConfig.UPDATE_PUBLIC_KEY.isEmpty()) return;
        long now = SystemClock.elapsedRealtime();
        if (checking) return;
        if (now - lastCheck < 30000) { offer(); return; }
        checking = true;
        lastCheck = now;
        worker.execute(() -> {
            try {
                UpdatePolicy result = checkAndStage();
                a.runOnUiThread(() -> { checking = false; staged = result; offer(); });
            } catch (Exception e) {
                a.runOnUiThread(() -> {
                    checking = false;
                    staged = null;
                    Activity current = foreground.get();
                    if (current != null && !current.isFinishing() && !current.isDestroyed())
                        Toast.makeText(current, "Update unavailable; current installation kept.", Toast.LENGTH_SHORT).show();
                });
            }
        });
    }
    @Override public void onActivityPaused(Activity a) {
        if (foreground.get() == a) foreground.clear();
    }
    @Override public void onActivityCreated(Activity a, Bundle b) { }
    @Override public void onActivitySaveInstanceState(Activity a, Bundle b) { }
    @Override public void onActivityDestroyed(Activity a) { }

    private static HttpsURLConnection open(String leaf, long offset) throws IOException {
        HttpsURLConnection c = (HttpsURLConnection) new URL(ROOT + leaf).openConnection();
        c.setConnectTimeout(10000);
        c.setReadTimeout(10000);
        c.setInstanceFollowRedirects(false);
        c.setUseCaches(false);
        c.setRequestProperty("Accept-Encoding", "identity");
        try {
            if (offset > 0) c.setRequestProperty("Range", "bytes=" + offset + "-");
            int status = c.getResponseCode();
            if (status != 200 && !(offset > 0 && status == 206))
                throw new IOException("Update endpoint unavailable");
            String encoding = c.getContentEncoding();
            if (encoding != null && !"identity".equalsIgnoreCase(encoding))
                throw new IOException("Unexpected update content encoding");
            return c;
        } catch (IOException | RuntimeException e) {
            c.disconnect();
            throw e;
        }
    }
    private byte[] metadata() throws IOException {
        HttpsURLConnection c = open("manifest.v1", 0);
        long deadline = SystemClock.elapsedRealtime() + 30000;
        try (InputStream in = c.getInputStream(); ByteArrayOutputStream out = new ByteArrayOutputStream()) {
            byte[] buf = new byte[1024];
            for (int n; (n = in.read(buf)) != -1;) {
                if (SystemClock.elapsedRealtime() > deadline || out.size() + n > UpdatePolicy.MAX_METADATA)
                    throw new IOException("Update metadata bounds exceeded");
                out.write(buf, 0, n);
            }
            return out.toByteArray();
        } finally { c.disconnect(); }
    }
    private static String signer(PackageInfo info) throws Exception {
        if (info == null || info.signingInfo == null || info.signingInfo.hasMultipleSigners())
            throw new IOException("Expected one APK signer");
        android.content.pm.Signature[] certs = info.signingInfo.getApkContentsSigners();
        if (certs == null || certs.length != 1) throw new IOException("Expected one APK signer");
        return UpdatePolicy.hex(MessageDigest.getInstance("SHA-256").digest(certs[0].toByteArray()));
    }
    private File directory() throws IOException {
        File d = new File(getCacheDir(), "verified-updates");
        if (!d.isDirectory() && !d.mkdirs()) throw new IOException("Cannot stage update");
        return d;
    }
    private File file(UpdatePolicy p) throws IOException {
        return new File(directory(), p.sha256 + ".apk");
    }
    private void verifyArchive(File f, UpdatePolicy p) throws Exception {
        try (InputStream in = new FileInputStream(f)) { p.verify(in); }
        PackageInfo archive = getPackageManager().getPackageArchiveInfo(f.getAbsolutePath(),
                PackageManager.GET_SIGNING_CERTIFICATES);
        if (archive == null || !p.packageName.equals(archive.packageName)
                || p.version != archive.getLongVersionCode() || !p.signer.equals(signer(archive)))
            throw new IOException("APK package, version or signer mismatch");
    }
    private UpdatePolicy checkAndStage() throws Exception {
        PackageInfo installed = getPackageManager().getPackageInfo(getPackageName(),
                PackageManager.GET_SIGNING_CERTIFICATES);
        UpdatePolicy p = UpdatePolicy.parse(metadata(), BuildConfig.UPDATE_PUBLIC_KEY, getPackageName(),
                signer(installed), System.currentTimeMillis() / 1000L);
        SharedPreferences prefs = getSharedPreferences("aetherion-update", MODE_PRIVATE);
        if (!p.newer(installed.getLongVersionCode(), prefs.getLong("version", 0),
                prefs.getString("hash", ""))) return null;
        if (!prefs.edit().putLong("version", p.version).putString("hash", p.sha256).commit())
            throw new IOException("Cannot persist update replay protection");
        File dest = file(p);
        if (dest.isFile()) {
            try {
                verifyArchive(dest, p);
                return p;
            } catch (Exception corrupt) {
                if (!dest.delete()) throw new IOException("Cannot discard invalid staged APK", corrupt);
            }
        }
        // Private content-addressed partials survive process death and are excluded from backup.
        File partials = new File(getNoBackupFilesDir(), "update-partials");
        if (!partials.isDirectory() && !partials.mkdirs())
            throw new IOException("Cannot create persistent download staging");
        File temp = new File(partials, p.sha256 + ".part.apk");
        File[] entries = partials.listFiles();
        if (entries == null) throw new IOException("Cannot enumerate staging");
        for (File f : entries)
            if (!f.equals(temp) && f.getName().matches("[0-9a-f]{64}\\.part\\.apk") && !f.delete())
                throw new IOException("Cannot clear superseded partial");
        if (temp.exists() && (!temp.isFile() || temp.length() > p.size) && !temp.delete())
            throw new IOException("Cannot discard invalid partial");
        long offset = temp.isFile() ? temp.length() : 0;
        if (partials.getUsableSpace() < 2 * p.size + RESERVE - offset
                || directory().getUsableSpace() < p.size + RESERVE)
            throw new IOException("Insufficient update storage");
        if (offset < p.size) {
            HttpsURLConnection c = open(p.sha256 + ".apk", offset);
            long deadline = SystemClock.elapsedRealtime() + DEADLINE_MS;
            try {
                long appendAt = UpdatePolicy.responseOffset(offset, p.size, c.getResponseCode(),
                        c.getHeaderField("Content-Range"), c.getContentLengthLong());
                try (InputStream in = c.getInputStream();
                     FileOutputStream out = new FileOutputStream(temp, appendAt > 0)) {
                    byte[] buf = new byte[65536];
                    long size = appendAt;
                    try {
                        for (int n; (n = in.read(buf)) != -1;) {
                            if (n > p.size - size) {
                                out.getChannel().truncate(0);
                                throw new IOException("APK exceeds signed size");
                            }
                            if (SystemClock.elapsedRealtime() > deadline)
                                throw new IOException("Update download deadline exceeded");
                            out.write(buf, 0, n);
                            size += n;
                        }
                        if (size != p.size) throw new IOException("Incomplete APK; partial retained");
                    } finally { out.getFD().sync(); }
                }
            } finally { c.disconnect(); }
        }
        try {
            verifyArchive(temp, p);
        } catch (Exception corrupt) {
            if (!temp.delete()) throw new IOException("Cannot discard corrupt completed APK", corrupt);
            throw corrupt;
        }
        if (!temp.renameTo(dest)) throw new IOException("Cannot activate staged APK");
        entries = directory().listFiles();
        if (entries != null) for (File f : entries)
            if (!f.equals(dest) && f.getName().matches("[0-9a-f]{64}\\.apk")) f.delete();
        return p;
    }

    void offer() {
        Activity a = foreground.get();
        UpdatePolicy p = staged;
        if (a == null || a.isFinishing() || a.isDestroyed() || prompted || checking || p == null
                || p.expires <= System.currentTimeMillis() / 1000L || !MAINTENANCE.canPrepareInstall()) return;
        prompted = true;
        new AlertDialog.Builder(a).setTitle("Verified Aetherion update")
                .setMessage("Version " + p.version + " is downloaded and verified. Android will confirm the in-place update; no model or data deletion is requested.")
                .setNegativeButton("Later", null)
                .setPositiveButton("Continue", (dialog, which) -> install(a, p)).show();
    }
    private boolean validOffer(Activity a, UpdatePolicy p) {
        return foreground.get() == a && !a.isFinishing() && !a.isDestroyed() && staged == p
                && p.expires > System.currentTimeMillis() / 1000L;
    }

    private void install(Activity a, UpdatePolicy p) {
        if (!validOffer(a, p)) return;
        try {
            if (!getPackageManager().canRequestPackageInstalls()) {
                a.startActivity(new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                        Uri.parse("package:" + getPackageName())));
                prompted = false;
                return;
            }
        } catch (RuntimeException e) {
            Toast.makeText(a, "Android installation permission unavailable.", Toast.LENGTH_SHORT).show();
            return;
        }
        MaintenanceGate.Lease lease = MAINTENANCE.tryPrepareInstall();
        if (lease == null) {
            prompted = false;
            Toast.makeText(a, "Stop the runtime before preparing the update.", Toast.LENGTH_SHORT).show();
            return;
        }
        try {
            worker.execute(() -> {
                try {
                    verifyArchive(file(p), p);
                    a.runOnUiThread(() -> {
                        try {
                            if (!validOffer(a, p) || !getPackageManager().canRequestPackageInstalls()) {
                                prompted = false;
                                return;
                            }
                            Uri uri = Uri.parse("content://" + getPackageName() + ".updates/" + p.sha256 + ".apk");
                            a.startActivity(new Intent(Intent.ACTION_VIEW).setDataAndType(uri,
                                    "application/vnd.android.package-archive")
                                    .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION));
                        } catch (RuntimeException e) {
                            prompted = false;
                            Toast.makeText(a, "Android installer unavailable.", Toast.LENGTH_SHORT).show();
                        } finally { lease.close(); }
                    });
                } catch (Exception e) {
                    lease.close();
                    a.runOnUiThread(() -> {
                        prompted = false;
                        Toast.makeText(a, "Update verification failed.", Toast.LENGTH_SHORT).show();
                    });
                }
            });
        } catch (RuntimeException e) {
            lease.close();
            prompted = false;
            Toast.makeText(a, "Update preparation unavailable.", Toast.LENGTH_SHORT).show();
        }
    }
}
