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
import java.security.SecureRandom;
import java.util.Arrays;
import org.aift.aetherion.core.Catalog;
import org.aift.aetherion.core.Gateway;
import org.aift.aetherion.core.Loopback;
import org.aift.aetherion.core.Model;
import org.aift.aetherion.core.ChatTurn;
import org.aift.aetherion.core.NativeChat;
import org.aift.aetherion.core.MaintenanceGate;
import org.aift.aetherion.core.NativeStream;
import org.aift.aetherion.core.Provisioner;
import org.aift.aetherion.core.Readiness;
import org.aift.aetherion.core.RuntimeState;
import org.aift.aetherion.core.SupervisedRuntime;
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
    static final String ACTION_CHAT = "org.aift.aetherion.CHAT";
    static final String EXTRA_PROMPT = "local_prompt";
    static final String ACTION_STOP = "org.aift.aetherion.STOP";
    static final String ACTION_DELETE = "org.aift.aetherion.DELETE";
    static final int RUNTIME_PORT = 18080; // same reserved upstream port as the bootstrap engine
    static final int GATEWAY_PORT = 8796;  // the only browser-facing endpoint (aetherion-gateway/1)
    static final java.util.List<String> ORIGINS = Arrays.asList("https://aifreedomtrust.com", "https://www.aifreedomtrust.com");
    static final long IDLE_UNLOAD_MS = 10 * 60 * 1000L;
    static final long READY_TIMEOUT_MS = 180_000L;
    static final long MAX_DEFERRED_START_MS = 30 * 60 * 1000L;
    private static final String CHANNEL = "aetherion-runtime";
    private static final String PAIRING_CHANNEL = "aetherion-pairing";

    /** Snapshot read by the activity (no IPC: same process). */
    static final class Status {
        volatile RuntimeState state = RuntimeState.UNINITIALIZED;
        volatile String reason = "not set up yet";
        volatile String modelId, lastReply;
        volatile Double tokensPerSecond, promptTokensPerSecond;
        volatile long downloadDone, downloadTotal;
        volatile int crashes;
        volatile String admission = "";
        volatile String gateway = "off";
        volatile String pairingCode, pairingOrigin;
        volatile String chatPrompt, chatReply, chatError;
        /** The current native request's id and truthful phase: queued, generating, stopping, then its outcome. */
        volatile String chatRequestId, chatPhase;
        /** Unsent composer text, kept in memory only so it survives activity recreation; never stored. */
        volatile String chatDraft;
        volatile boolean chatBusy, chatUseContext;
        /** Send was dispatched and the service has not yet accepted or refused it. */
        volatile boolean chatDispatching;
        volatile long chatDispatchedAt;
        volatile int chatBudget, chatIncludedPairs;
        volatile long pairingExpires;
    }

    static final Status STATUS = new Status();
    private static final NativeChat.Session CHAT_SESSION = new NativeChat.Session();
    private static volatile NativeStream.Request activeChat;

    /**
     * Stop one native request immediately, from any thread. Only the request with this id is
     * affected: browser-gateway inference and every other service keep running.
     */
    static boolean cancelChat(String requestId) {
        NativeStream.Request r = activeChat;
        if (r == null || requestId == null || !r.id.equals(requestId) || !r.cancel()) return false;
        STATUS.chatPhase = "stopping";
        return true;
    }

    static void setChatContextEnabled(boolean enabled) {
        synchronized (CHAT_SESSION) {
            if (STATUS.chatBusy) return;
            STATUS.chatUseContext = enabled;
            if (!enabled) CHAT_SESSION.clear();
        }
    }

    static void clearChatContext() {
        synchronized (CHAT_SESSION) {
            CHAT_SESSION.clear();
            STATUS.chatIncludedPairs = 0;
        }
    }

    private static void resetChatContext() {
        synchronized (CHAT_SESSION) {
            STATUS.chatUseContext = false;
            clearChatContext();
        }
    }

    /** The verified installed model, or null. Usable from the activity without starting the service. */
    static Model installedModel(Context c) {
        SharedPreferences p = c.getSharedPreferences("aetherion", Context.MODE_PRIVATE);
        String id = p.getString("installed_model", null);
        if (id == null) return null;
        try (InputStream in = c.getAssets().open("aetherion-models.v1.json")) {
            java.io.ByteArrayOutputStream b = new java.io.ByteArrayOutputStream();
            byte[] buf = new byte[8192];
            int n;
            while ((n = in.read(buf)) > 0) b.write(buf, 0, n);
            Model m = Catalog.parse(b.toString(StandardCharsets.UTF_8.name())).byId(id);
            return m != null && m.sha256.equals(p.getString("installed_sha256", "")) ? m : null;
        } catch (IOException | RuntimeException e) {
            return null;
        }
    }

    /** The exact prompt limit the installed model will run with, known without building or loading it. */
    static void primeChatBudget(Context c) {
        Model m = installedModel(c);
        STATUS.chatBudget = m == null ? 0 : NativeChat.promptBudget(Admission.androidContext(m));
    }
    private final ScheduledExecutorService worker = Executors.newSingleThreadScheduledExecutor();
    private volatile SupervisedRuntime runtime;
    private volatile Gateway gateway;
    private volatile Readiness waiting;
    private volatile java.util.concurrent.ScheduledFuture<?> retry;
    private volatile boolean cancelDownload;
    private MaintenanceGate.Lease serviceWork;

    @Override
    public void onCreate() {
        super.onCreate();
        NotificationManager nm = getSystemService(NotificationManager.class);
        nm.createNotificationChannel(new NotificationChannel(CHANNEL, "Aetherion runtime", NotificationManager.IMPORTANCE_LOW));
        nm.createNotificationChannel(new NotificationChannel(PAIRING_CHANNEL, "Aetherion pairing codes", NotificationManager.IMPORTANCE_HIGH));
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        foreground();
        if (serviceWork == null) {
            serviceWork = UpdateApplication.MAINTENANCE.tryRuntime();
            if (serviceWork == null) {
                if (intent != null && ACTION_CHAT.equals(intent.getAction())) {
                    // Refused: the unsent draft stays in the composer for a retry.
                    STATUS.chatDispatching = false;
                    if (!STATUS.chatBusy) {
                        STATUS.chatPrompt = intent.getStringExtra(EXTRA_PROMPT);
                        STATUS.chatIncludedPairs = 0;
                        STATUS.chatReply = null;
                        STATUS.chatRequestId = null;
                        STATUS.chatPhase = "not admitted";
                        STATUS.chatError = "Aetherion is preparing an update. Try again shortly.";
                    }
                }
                stopSelf(startId);
                return START_NOT_STICKY;
            }
            worker.scheduleWithFixedDelay(this::tick, 30, 30, TimeUnit.SECONDS);
            if (installed() != null && STATUS.state == RuntimeState.UNINITIALIZED)
                set(RuntimeState.IDLE, "ready to start");
            primeChatBudget(this);
        }
        String action = intent == null ? null : intent.getAction();
        if (ACTION_SETUP.equals(action)) worker.execute(this::setup);
        else if (ACTION_START.equals(action)) worker.execute(this::startRuntime);
        else if (ACTION_TEST.equals(action)) worker.execute(this::test);
        else if (ACTION_CHAT.equals(action) && !STATUS.chatBusy) {
            String prompt = intent.getStringExtra(EXTRA_PROMPT);
            STATUS.chatBusy = true;
            STATUS.chatDispatching = false;
            // Accepted: the draft that was sent is consumed (a newer edit is left alone).
            if (prompt != null && prompt.equals(STATUS.chatDraft)) STATUS.chatDraft = null;
            STATUS.chatPrompt = prompt;
            STATUS.chatReply = null;
            STATUS.chatError = null;
            STATUS.chatIncludedPairs = 0;
            boolean include = STATUS.chatUseContext;
            NativeStream.Request req = new NativeStream.Request();
            activeChat = req;
            STATUS.chatRequestId = req.id;
            STATUS.chatPhase = "queued";
            worker.execute(() -> chat(prompt, include, req));
        }
        else if (ACTION_CHAT.equals(action)) STATUS.chatDispatching = false; // busy: not accepted, draft kept
        else if (ACTION_STOP.equals(action)) {
            // Stop our own native request now rather than queueing the unload behind it.
            NativeStream.Request r = activeChat;
            if (r != null) cancelChat(r.id);
            worker.execute(() -> { unload("stopped by you"); stopSelf(); });
        }
        else if (ACTION_DELETE.equals(action)) {
            // Deletion must not wait behind a streaming reply: stop it, then delete on the worker.
            NativeStream.Request r = activeChat;
            if (r != null) cancelChat(r.id);
            cancelDownload = true;
            worker.execute(this::deleteAll);
        }
        return START_NOT_STICKY;
    }

    @Override
    public void onDestroy() {
        NativeStream.Request pending = activeChat;
        if (pending != null) pending.cancel();
        resetChatContext();
        cancelDownload = true;
        worker.shutdownNow();
        MaintenanceGate.Lease lease = serviceWork;
        if (lease != null) {
            // Do not admit installation while a running worker is still unwinding or
            // while it could still create a gateway or launch the native runtime.
            new Thread(() -> {
                try {
                    while (!worker.awaitTermination(1, TimeUnit.MINUTES)) {
                        // Keep the lease until real quiescence, not a guessed timeout.
                    }
                    Gateway g = gateway;
                    if (g != null) g.stop();
                    SupervisedRuntime r = runtime;
                    if (r != null && !r.retire("service stopped")) {
                        // A bounded stop was requested. Keep the interlock until the actual
                        // child exits rather than looping kill attempts or guessing.
                        r.supervisor().awaitOwnedExit();
                    }
                    STATUS.gateway = "off";
                    if (STATUS.chatBusy) {
                        // A queued request dropped by shutdownNow() never reaches chat()'s finally.
                        if (activeChat == pending) activeChat = null;
                        STATUS.chatPhase = "ended because the runtime service stopped";
                        STATUS.chatError = "Local request ended because the runtime service stopped.";
                        STATUS.chatBusy = false;
                    }
                    lease.close();
                } catch (InterruptedException e) {
                    Thread.currentThread().interrupt();
                }
            }, "aetherion-runtime-teardown").start();
        }
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    // --- first run --------------------------------------------------------------------------
    private void setup() {
        resetChatContext();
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
        if (!prefs().edit().putString("installed_model", m.id).putString("installed_sha256", m.sha256).commit()) {
            set(RuntimeState.ERROR, "verified model saved, but its selection could not be recorded");
            return;
        }
        primeChatBudget(this);
        set(RuntimeState.IDLE, (r.reused ? "model already present and verified" : "model downloaded and verified")
            + (ch.launchAdmissibleNow ? "" : "; not enough free memory to start it right now"));
    }

    // --- runtime ----------------------------------------------------------------------------
    private Model installed() {
        return installedModel(this);
    }

    /** Build the runtime for the installed model (once) with full re-admission before every load. */
    private SupervisedRuntime runtimeFor(Model m) {
        SupervisedRuntime r = runtime;
        if (r != null) return r;
        File model = new File(modelsDir(), m.sha256 + ".gguf");
        Admission.Launch l0 = Admission.launch(m, AndroidDevice.measure(this, modelsDir()));
        File binary = new File(getApplicationInfo().nativeLibraryDir, "libllama_server.so");
        Supervisor sup = new Supervisor(new Supervisor.Config(Collections.singletonList(binary.getAbsolutePath()), model,
            RUNTIME_PORT, new File(getFilesDir(), "run/llama-api-key"), l0.context, l0.threads,
            new File(getFilesDir(), "logs/llama.log")));
        r = new SupervisedRuntime(sup, () -> readmit(m, model), m.edition, READY_TIMEOUT_MS);
        runtime = r;
        STATUS.chatBudget = sup.promptBudget();
        return r;
    }

    /** Port of the bootstrap start gates: verified bytes, thermal, the 2048 MiB floor and the full estimate. */
    private String readmit(Model m, File model) {
        set(RuntimeState.LOADING, "verifying the model and checking free memory");
        try {
            if (!model.isFile() || model.length() != m.size || !m.sha256.equals(Provisioner.sha256(model))) {
                return "installed model failed SHA-256 verification; run setup again";
            }
        } catch (IOException e) {
            return "cannot read the installed model: " + e.getMessage();
        }
        if (AndroidDevice.tooHot(this)) return "device is too hot to load the model; try again when it cools down";
        Admission.Device d = AndroidDevice.measure(this, modelsDir());
        Admission.Launch l = Admission.launch(m, d);
        if (!l.allowed) {
            return "insufficient memory headroom: need " + l.requiredMib + " MiB available, have " + d.availableMib
                + " MiB; Aetherion does not close other apps to make room";
        }
        return Admission.admit(m, l.context, d, null);
    }

    /** Start the browser gateway on 127.0.0.1:8796 (only if that port is free; nothing is ever stopped). */
    private void ensureGateway(SupervisedRuntime r) {
        if (gateway != null) return;
        if (!Loopback.portFree(GATEWAY_PORT)) {
            STATUS.gateway = "off: 127.0.0.1:" + GATEWAY_PORT + " is used by another process (for example the Termux runtime); it was not touched";
            return;
        }
        try {
            Gateway g = new Gateway(GATEWAY_PORT, ORIGINS, ownerToken(), r, this::announcePairing, 1024, UpdateApplication.MAINTENANCE);
            g.start();
            gateway = g;
            STATUS.gateway = "on: http://127.0.0.1:" + GATEWAY_PORT + " (paired browsers only)";
        } catch (IOException | RuntimeException e) {
            STATUS.gateway = "off: " + e.getMessage();
        }
    }

    private void announcePairing(String origin, String code, int ttl) {
        STATUS.pairingCode = code;
        STATUS.pairingOrigin = origin;
        STATUS.pairingExpires = System.currentTimeMillis() + ttl * 1000L;
        PendingIntent open = PendingIntent.getActivity(this, 0, new Intent(this, MainActivity.class), PendingIntent.FLAG_IMMUTABLE);
        Notification n = new Notification.Builder(this, PAIRING_CHANNEL).setSmallIcon(android.R.drawable.ic_lock_lock)
            .setContentTitle("Aetherion pairing code " + code)
            .setContentText(origin + " asks to use Aetherion. Enter the code there only if you started this. Valid " + ttl + " s.")
            .setContentIntent(open).setAutoCancel(true).setTimeoutAfter(ttl * 1000L).build();
        getSystemService(NotificationManager.class).notify(2, n);
    }

    private String ownerToken() throws IOException {
        File f = new File(getFilesDir(), "run/gateway-token");
        if (f.isFile()) return new String(java.nio.file.Files.readAllBytes(f.toPath()), StandardCharsets.UTF_8).trim();
        f.getParentFile().mkdirs();
        byte[] raw = new byte[32];
        new SecureRandom().nextBytes(raw);
        String t = java.util.Base64.getUrlEncoder().withoutPadding().encodeToString(raw);
        java.nio.file.Files.write(f.toPath(), t.getBytes(StandardCharsets.UTF_8));
        return t;
    }

    private boolean startRuntime() {
        Model m = installed();
        if (m == null) {
            set(RuntimeState.UNINITIALIZED, "set up Aetherion first");
            return false;
        }
        SupervisedRuntime r = runtimeFor(m);
        ensureGateway(r);
        String why = r.ensureLoaded();
        sync();
        if (why != null) {
            if (Readiness.isResourceRefusal(why)) {
                deferStart(why);
            } else if (r.supervisor().state() == RuntimeState.IDLE || r.supervisor().state() == RuntimeState.LOADING) {
                set(RuntimeState.DEGRADED, why);
            }
            return false;
        }
        waiting = null;
        STATUS.tokensPerSecond = r.tokensPerSecond();
        set(RuntimeState.READY, "model loaded, verified and answering on this device");
        return true;
    }

    /** Deferred startup: re-check at 5, 8, 13, 21, 34, 55, then 60 s for up to 30 minutes. */
    private void deferStart(String why) {
        long now = System.currentTimeMillis();
        if (waiting == null) waiting = new Readiness(now, MAX_DEFERRED_START_MS);
        long d = waiting.nextDelaySeconds(now);
        if (d < 0) {
            waiting = null;
            set(RuntimeState.DEGRADED, "stopped waiting after 30 minutes: " + why + ". Start again when the phone has more free memory.");
            return;
        }
        set(RuntimeState.DEGRADED, "waiting for resources (check " + waiting.attempts() + ", next in " + d + " s): " + why);
        retry = worker.schedule(this::startRuntime, d, TimeUnit.SECONDS);
    }

    private void cancelDeferred() {
        java.util.concurrent.ScheduledFuture<?> f = retry;
        if (f != null) f.cancel(false);
        retry = null;
        waiting = null;
    }

    /** A request loads the model automatically if it is idle (same path the gateway uses). */
    private void test() {
        Model m = installed();
        if (m == null) {
            set(RuntimeState.UNINITIALIZED, "set up Aetherion first");
            return;
        }
        SupervisedRuntime r = runtimeFor(m);
        ensureGateway(r);
        String why = r.acquire();
        if (why != null) {
            set(RuntimeState.DEGRADED, why);
            return;
        }
        try {
            set(RuntimeState.GENERATING, "generating locally");
            Supervisor.SelfTest t = r.supervisor().selfTest(120_000);
            STATUS.lastReply = t.passed ? t.text : "failed: " + t.error;
            STATUS.tokensPerSecond = t.tokensPerSecond;
            STATUS.promptTokensPerSecond = t.promptTokensPerSecond;
        } finally {
            r.release();
        }
        sync();
    }

    /**
     * Native chat shares admission and in-flight accounting with browser inference. The reply
     * streams into STATUS as it is generated; the turn is released exactly once (ChatTurn), and
     * only a complete reply planned against the current session enters session context.
     */
    private void chat(String prompt, boolean includeHistory, NativeStream.Request req) {
        try {
            if (req.cancelled()) {
                STATUS.chatPhase = "stopped before it started";
                return;
            }
            Model m = installed();
            if (m == null) {
                STATUS.chatError = "Set up Aetherion first.";
                STATUS.chatPhase = "not started";
                return;
            }
            SupervisedRuntime r = runtimeFor(m);
            boolean record = includeHistory && STATUS.chatUseContext;
            // Refuse before loading if the message does not fit.
            NativeChat.Plan plan = r.supervisor().planChat(CHAT_SESSION, prompt, record);
            ensureGateway(r);
            STATUS.chatIncludedPairs = plan.includedPairs;
            ChatTurn.Outcome o = ChatTurn.run(r,
                (p, q, sink) -> {
                    STATUS.chatPhase = "generating";
                    set(RuntimeState.GENERATING, "generating your message locally");
                    return r.supervisor().chatStream(p, q, sink, NativeStream.Limits.CHAT);
                },
                CHAT_SESSION, plan, prompt, record, req,
                text -> { if (activeChat == req) STATUS.chatReply = text; });
            if (o.refused != null) {
                STATUS.chatError = o.refused;
                STATUS.chatPhase = "not admitted";
                set(RuntimeState.DEGRADED, o.refused);
                return;
            }
            NativeStream.Result res = o.result;
            STATUS.chatReply = res.text == null || res.text.isEmpty() ? null : res.text;
            switch (res.outcome) {
                case COMPLETED:
                    STATUS.chatPhase = "complete";
                    STATUS.tokensPerSecond = res.tokensPerSecond;
                    STATUS.promptTokensPerSecond = res.promptTokensPerSecond;
                    break;
                case CANCELLED:
                    STATUS.chatPhase = "stopped by you";
                    break;
                case TIMED_OUT:
                    STATUS.chatPhase = "timed out";
                    STATUS.chatError = res.error;
                    break;
                case TRUNCATED:
                    STATUS.chatPhase = "cut off at the reply limit";
                    STATUS.chatError = res.error;
                    break;
                default:
                    STATUS.chatPhase = "failed";
                    STATUS.chatError = res.error == null ? "Local generation failed." : res.error;
            }
        } catch (RuntimeException e) {
            STATUS.chatError = e instanceof IllegalArgumentException ? e.getMessage() : "Local request failed.";
            STATUS.chatPhase = "failed";
        } finally {
            if (activeChat == req) activeChat = null;
            STATUS.chatBusy = false;
            sync();
        }
    }

    private void tick() {
        SupervisedRuntime r = runtime;
        if (r == null) return;
        r.detectCrash(); // bounded restart (3 per 10 minutes), then Degraded until you act
        if (r.maybeUnload(IDLE_UNLOAD_MS, System.currentTimeMillis())) {
            set(RuntimeState.IDLE, "unloaded after 10 idle minutes to save memory and battery; your next request reloads it");
            return;
        }
        sync();
    }

    private boolean unload(String why) {
        resetChatContext();
        cancelDeferred();
        Gateway g = gateway;
        gateway = null;
        if (g != null) g.stop();
        STATUS.gateway = "off";
        SupervisedRuntime r = runtime;
        if (r != null && !r.retire(why)) {
            set(RuntimeState.CANCELLING, "waiting for the owned runtime process to stop");
            return false;
        }
        runtime = null;
        set(installed() != null ? RuntimeState.IDLE : RuntimeState.UNINITIALIZED, why);
        return true;
    }

    private void deleteAll() {
        if (!unload("deleting data")) {
            stopSelf();
            return;
        }
        runtime = null;
        deleteTree(modelsDir());
        deleteTree(new File(getFilesDir(), "run"));
        deleteTree(new File(getFilesDir(), "logs"));
        if (!prefs().edit().clear().commit()) {
            set(RuntimeState.ERROR, "could not clear the saved model selection");
            stopSelf();
            return;
        }
        STATUS.modelId = null;
        STATUS.lastReply = null;
        STATUS.chatPrompt = null;
        STATUS.chatReply = null;
        STATUS.chatError = null;
        STATUS.chatBudget = 0;
        STATUS.chatDraft = null;
        set(RuntimeState.UNINITIALIZED, "all Aetherion data on this device was deleted");
        stopSelf();
    }

    // --- helpers ----------------------------------------------------------------------------
    private void sync() {
        SupervisedRuntime r = runtime;
        if (r != null) {
            STATUS.crashes = r.crashes();
            set(r.supervisor().state(), r.supervisor().reason());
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
        return "{\"app\":" + Loopback.quote(c.getPackageName()) + ",\"version\":\"" + BuildConfigInfo.version(c) + "\",\"device\":"
            + Loopback.quote(AndroidDevice.describe()) + ",\"sensors\":" + Loopback.quote(AndroidDevice.sensors(c))
            + ",\"state\":\"" + s.state + "\",\"reason\":" + Loopback.quote(String.valueOf(s.reason))
            + ",\"model\":" + Loopback.quote(String.valueOf(s.modelId)) + ",\"admission\":" + Loopback.quote(s.admission)
            + ",\"generation_tokens_per_second\":" + s.tokensPerSecond + ",\"prompt_tokens_per_second\":"
            + s.promptTokensPerSecond + ",\"crashes\":" + s.crashes + ",\"gateway\":" + Loopback.quote(s.gateway) + ",\"physical_acceptance\":false,"
            + "\"note\":\"app diagnostics, not an acceptance record\"}";
    }
}
