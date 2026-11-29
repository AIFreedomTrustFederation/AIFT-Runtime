package org.aift.aetherion;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.ServiceInfo;
import android.os.Build;
import android.os.IBinder;
import java.io.File;
import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.util.Collections;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;
import org.aift.aetherion.core.Admission;
import org.aift.aetherion.core.Catalog;
import org.aift.aetherion.core.Loopback;
import org.aift.aetherion.core.Model;
import org.aift.aetherion.core.Provisioner;
import org.aift.aetherion.core.RuntimeState;
import org.aift.aetherion.core.Supervisor;

/**
 * Owns the on-device runtime: first-run setup (device check, model choice, verified download),
 * resource-admitted start, idle unload, automatic reload on request, bounded crash recovery and
 * user-controlled deletion. Every state shown to the user comes from {@link Status}.
 */
public final class AetherionService extends Service {
    static final String ACTION_SETUP = "org.aift.aetherion.SETUP";
    static final String ACTION_START = "org.aift.aetherion.START";
    static final String ACTION_TEST = "org.aift.aetherion.TEST";
    static final String ACTION_STOP = "org.aift.aetherion.STOP";
    static final String ACTION_DELETE = "org.aift.aetherion.DELETE";
    static final int RUNTIME_PORT = 18080; // same reserved upstream port as the bootstrap engine
    static final long IDLE_UNLOAD_MS = 10 * 60 * 1000L;
    static final long READY_TIMEOUT_MS = 180_000L;
    private static final String CHANNEL = "aetherion-runtime";

    /** Snapshot read by the activity (no IPC: same process). */
    static final class Status {
        volatile RuntimeState state = RuntimeState.UNINITIALIZED;
        volatile String reason = "not set up yet";
        volatile String modelId, lastReply;
        volatile Double tokensPerSecond, promptTokensPerSecond;
        volatile long downloadDone, downloadTotal;
        volatile int crashes;
        volatile String admission = "";
    }

    static final Status STATUS = new Status();
    private final ScheduledExecutorService worker = Executors.newSingleThreadScheduledExecutor();
    private volatile Supervisor supervisor;
    private volatile long lastActivity;
    private volatile boolean cancelDownload;

    @Override
    public void onCreate() {
        super.onCreate();
        NotificationManager nm = getSystemService(NotificationManager.class);
        nm.createNotificationChannel(new NotificationChannel(CHANNEL, "Aetherion runtime", NotificationManager.IMPORTANCE_LOW));
        worker.scheduleWithFixedDelay(this::tick, 30, 30, TimeUnit.SECONDS);
        if (installed() != null && STATUS.state == RuntimeState.UNINITIALIZED) set(RuntimeState.IDLE, "ready to start");
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        foreground();
        String action = intent == null ? null : intent.getAction();
        if (ACTION_SETUP.equals(action)) worker.execute(this::setup);
        else if (ACTION_START.equals(action)) worker.execute(this::startRuntime);
        else if (ACTION_TEST.equals(action)) worker.execute(this::test);
        else if (ACTION_STOP.equals(action)) worker.execute(() -> { unload("stopped by you"); stopSelf(); });
        else if (ACTION_DELETE.equals(action)) { cancelDownload = true; worker.execute(this::deleteAll); }
        return START_NOT_STICKY;
    }

    @Override
    public void onDestroy() {
        worker.shutdownNow();
        Supervisor s = supervisor;
        if (s != null) s.unload("service stopped");
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    // --- first run --------------------------------------------------------------------------
    private void setup() {
        set(RuntimeState.DISCOVERING, "checking this device");
        Catalog catalog;
        try {
            catalog = Catalog.parse(asset("aetherion-models.v1.json"));
        } catch (IOException | RuntimeException e) {
            set(RuntimeState.ERROR, "bundled model catalog unreadable: " + e.getMessage());
            return;
        }
        Admission.Device d = AndroidDevice.measure(this, modelsDir());
        if (!"arm64".equals(d.arch)) {
            set(RuntimeState.ERROR, "this build supports ARM64 (arm64-v8a) devices only");
            return;
        }
        Admission.Choice ch = Admission.choose(catalog, d);
        STATUS.admission = "profile " + ch.profile + "; total " + d.totalMib + " MiB, available " + d.availableMib
            + " MiB, free storage " + d.freeDiskMib + " MiB" + (ch.rejected.isEmpty() ? "" : "; not chosen: " + ch.rejected);
        if (ch.model == null) {
            set(RuntimeState.DEGRADED, "no Community model is compatible with this device");
            return;
        }
        Model m = ch.model;
        if (m.licenseId == null) {
            set(RuntimeState.ERROR, m.id + " has no licence record; refusing to download it");
            return;
        }
        String accepted = prefs().getString("license_accepted:" + m.id, null);
        if (!m.licenseId.equals(accepted)) {
            set(RuntimeState.DEGRADED, "accept the " + m.licenseId + " licence of " + m.name + " to download it");
            STATUS.modelId = m.id;
            return;
        }
        set(RuntimeState.PROVISIONING, "downloading and verifying " + m.name);
        STATUS.modelId = m.id;
        cancelDownload = false;
        Provisioner.Result r = new Provisioner().provision(m, m.urls.get(0), modelsDir(),
            (done, total) -> { STATUS.downloadDone = done; STATUS.downloadTotal = total; }, () -> cancelDownload);
        if (!r.ok) {
            set(RuntimeState.DEGRADED, r.reason);
            return;
        }
        prefs().edit().putString("installed_model", m.id).putString("installed_sha256", m.sha256).apply();
        set(RuntimeState.IDLE, (r.reused ? "model already present and verified" : "model downloaded and verified")
            + (ch.launchAdmissibleNow ? "" : "; not enough free memory to start it right now"));
    }

    // --- runtime ----------------------------------------------------------------------------
    private Model installed() {
        String id = prefs().getString("installed_model", null);
        if (id == null) return null;
        try {
            Model m = Catalog.parse(asset("aetherion-models.v1.json")).byId(id);
            return m != null && m.sha256.equals(prefs().getString("installed_sha256", "")) ? m : null;
        } catch (IOException | RuntimeException e) {
            return null;
        }
    }

    private boolean startRuntime() {
        Supervisor s = supervisor;
        if (s != null && s.state().servesInference()) return true;
        Model m = installed();
        if (m == null) {
            set(RuntimeState.UNINITIALIZED, "set up Aetherion first");
            return false;
        }
        File model = new File(modelsDir(), m.sha256 + ".gguf");
        set(RuntimeState.LOADING, "verifying the model before loading");
        try {
            if (!model.isFile() || model.length() != m.size || !m.sha256.equals(Provisioner.sha256(model))) {
                set(RuntimeState.DEGRADED, "installed model failed SHA-256 verification; run setup again");
                return false;
            }
        } catch (IOException e) {
            set(RuntimeState.DEGRADED, "cannot read the installed model: " + e.getMessage());
            return false;
        }
        if (AndroidDevice.tooHot(this)) {
            set(RuntimeState.DEGRADED, "device is too hot to load the model; try again when it cools down");
            return false;
        }
        // Re-admit against memory available NOW (launch floor + full estimate). Nothing else is stopped.
        Admission.Device d = AndroidDevice.measure(this, modelsDir());
        Admission.Launch l = Admission.launch(m, d);
        String why = l.allowed ? Admission.admit(m, l.context, d, null) : null;
        if (!l.allowed || why != null) {
            set(RuntimeState.DEGRADED, (why != null ? why : "need " + l.requiredMib + " MiB available, have " + d.availableMib
                + " MiB") + "; Aetherion does not close other apps to make room");
            return false;
        }
        File binary = new File(getApplicationInfo().nativeLibraryDir, "libllama_server.so");
        s = new Supervisor(new Supervisor.Config(Collections.singletonList(binary.getAbsolutePath()), model, RUNTIME_PORT,
            new File(getFilesDir(), "run/llama-api-key"), l.context, l.threads, new File(getFilesDir(), "logs/llama.log")));
        supervisor = s;
        boolean ok = s.start(READY_TIMEOUT_MS);
        sync();
        if (!ok) return false;
        Supervisor.SelfTest t = s.selfTest(120_000);
        if (!t.passed) {
            s.unload("self-test failed: " + t.error);
            set(RuntimeState.DEGRADED, "the runtime started but its self-test failed: " + t.error);
            return false;
        }
        STATUS.tokensPerSecond = t.tokensPerSecond;
        STATUS.promptTokensPerSecond = t.promptTokensPerSecond;
        lastActivity = System.currentTimeMillis();
        set(RuntimeState.READY, "model loaded, verified and answering on this device (context " + l.context + ")");
        return true;
    }

    /** A request loads the model automatically if it is idle. */
    private void test() {
        if (!startRuntime()) return;
        Supervisor s = supervisor;
        set(RuntimeState.GENERATING, "generating locally");
        Supervisor.SelfTest t = s.selfTest(120_000);
        lastActivity = System.currentTimeMillis();
        STATUS.lastReply = t.passed ? t.text : "failed: " + t.error;
        STATUS.tokensPerSecond = t.tokensPerSecond;
        STATUS.promptTokensPerSecond = t.promptTokensPerSecond;
        if (s.state().servesInference()) set(RuntimeState.READY, "model loaded and answering");
        else sync();
    }

    private void tick() {
        Supervisor s = supervisor;
        if (s == null) return;
        if (s.checkCrash(READY_TIMEOUT_MS)) {
            sync();
            return;
        }
        if (s.state() == RuntimeState.READY && System.currentTimeMillis() - lastActivity > IDLE_UNLOAD_MS) {
            unload("unloaded after 10 idle minutes to save memory and battery; your next request reloads it");
        }
    }

    private void unload(String why) {
        Supervisor s = supervisor;
        if (s != null) s.unload(why);
        set(installed() != null ? RuntimeState.IDLE : RuntimeState.UNINITIALIZED, why);
    }

    private void deleteAll() {
        unload("deleting data");
        deleteTree(modelsDir());
        deleteTree(new File(getFilesDir(), "run"));
        deleteTree(new File(getFilesDir(), "logs"));
        prefs().edit().clear().apply();
        STATUS.modelId = null;
        STATUS.lastReply = null;
        set(RuntimeState.UNINITIALIZED, "all Aetherion data on this device was deleted");
        stopSelf();
    }

    // --- helpers ----------------------------------------------------------------------------
    private void sync() {
        Supervisor s = supervisor;
        if (s != null) {
            STATUS.crashes = s.crashes();
            set(s.state(), s.reason());
        }
    }

    private void set(RuntimeState st, String why) {
        STATUS.state = st;
        STATUS.reason = why;
        NotificationManager nm = getSystemService(NotificationManager.class);
        nm.notify(1, notification());
    }

    private void foreground() {
        if (Build.VERSION.SDK_INT >= 34) startForeground(1, notification(), ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE);
        else startForeground(1, notification());
    }

    private Notification notification() {
        PendingIntent open = PendingIntent.getActivity(this, 0, new Intent(this, MainActivity.class), PendingIntent.FLAG_IMMUTABLE);
        return new Notification.Builder(this, CHANNEL).setSmallIcon(android.R.drawable.stat_notify_sync)
            .setContentTitle("Aetherion · " + STATUS.state.name().toLowerCase()).setContentText(STATUS.reason)
            .setContentIntent(open).setOngoing(true).build();
    }

    private SharedPreferences prefs() {
        return getSharedPreferences("aetherion", Context.MODE_PRIVATE);
    }

    private File modelsDir() {
        return new File(getFilesDir(), "models");
    }

    private String asset(String name) throws IOException {
        try (InputStream in = getAssets().open(name)) {
            java.io.ByteArrayOutputStream b = new java.io.ByteArrayOutputStream();
            byte[] buf = new byte[8192];
            int n;
            while ((n = in.read(buf)) > 0) b.write(buf, 0, n);
            return b.toString(StandardCharsets.UTF_8.name());
        }
    }

    private static void deleteTree(File f) {
        File[] kids = f.listFiles();
        if (kids != null) for (File k : kids) deleteTree(k);
        f.delete();
    }

    static String diagnostics(Context c) {
        Status s = STATUS;
        return "{\"app\":\"org.aift.aetherion\",\"version\":\"" + BuildConfigInfo.version(c) + "\",\"device\":"
            + Loopback.quote(AndroidDevice.describe()) + ",\"sensors\":" + Loopback.quote(AndroidDevice.sensors(c))
            + ",\"state\":\"" + s.state + "\",\"reason\":" + Loopback.quote(String.valueOf(s.reason))
            + ",\"model\":" + Loopback.quote(String.valueOf(s.modelId)) + ",\"admission\":" + Loopback.quote(s.admission)
            + ",\"generation_tokens_per_second\":" + s.tokensPerSecond + ",\"prompt_tokens_per_second\":"
            + s.promptTokensPerSecond + ",\"crashes\":" + s.crashes + ",\"physical_acceptance\":false,"
            + "\"note\":\"app diagnostics, not an acceptance record\"}";
    }
}
