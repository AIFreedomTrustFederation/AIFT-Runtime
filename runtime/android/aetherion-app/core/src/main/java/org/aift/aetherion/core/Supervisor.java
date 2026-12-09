package org.aift.aetherion.core;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.security.SecureRandom;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Deque;
import java.util.List;
import java.util.Map;
import java.util.concurrent.TimeUnit;

/**
 * Starts, health-checks, self-tests, unloads and recovers the ONE llama-server this app launched.
 *
 * <p>Ownership is structural: the supervisor only ever signals the {@link Process} object it created.
 * It never looks up, kills or restarts any other process. If its port is taken it refuses to start.
 * Crash recovery is bounded: at most {@link #MAX_RESTARTS} automatic restarts per
 * {@link #RESTART_WINDOW_MS}; after that the state stays DEGRADED until the user acts.
 */
public final class Supervisor {
    public static final int MAX_RESTARTS = 3;
    public static final long RESTART_WINDOW_MS = 10 * 60 * 1000L;

    public static final class Config {
        public final List<String> launcher; // e.g. [binary] or, in tests, [python3, fake.py]
        public final File model, keyFile, logFile;
        public final int port, ctx, threads;

        public Config(List<String> launcher, File model, int port, File keyFile, int ctx, int threads, File logFile) {
            this.launcher = launcher;
            this.model = model;
            this.port = port;
            this.keyFile = keyFile;
            this.ctx = ctx;
            this.threads = threads;
            this.logFile = logFile;
        }
    }

    public static final class SelfTest {
        public final boolean passed;
        public final String text, error;
        public final Double tokensPerSecond, promptTokensPerSecond;

        SelfTest(boolean passed, String text, Double tps, Double ptps, String error) {
            this.passed = passed;
            this.text = text;
            this.tokensPerSecond = tps;
            this.promptTokensPerSecond = ptps;
            this.error = error;
        }
    }

    private final Config cfg;
    private final Deque<Long> restarts = new ArrayDeque<>();
    private Process process;
    private RuntimeState state = RuntimeState.IDLE;
    private String reason = "not started";
    private int crashes;

    public Supervisor(Config cfg) {
        this.cfg = cfg;
    }

    public synchronized RuntimeState state() {
        return state;
    }

    public synchronized String reason() {
        return reason;
    }

    public synchronized int crashes() {
        return crashes;
    }

    public int port() {
        return cfg.port;
    }

    /** The upstream API key (local only; never sent to a browser). */
    public synchronized String apiKey() {
        return keyQuiet();
    }

    /** A quick live probe of our own runtime (false when not serving). */
    public boolean healthyNow() {
        String key;
        synchronized (this) {
            if (process == null || !process.isAlive()) return false;
            key = keyQuiet();
        }
        return key != null && healthy(key);
    }

    /** llama-server argv, mirroring the bootstrap engine's service.build_command. */
    public List<String> command() {
        List<String> c = new ArrayList<>(cfg.launcher);
        String[] rest = {"-m", cfg.model.getAbsolutePath(), "--host", "127.0.0.1", "--port", String.valueOf(cfg.port),
            "--api-key-file", cfg.keyFile.getAbsolutePath(), "--cors-origins", "localhost",
            "--ctx-size", String.valueOf(cfg.ctx), "--alias", "aetherion", "--no-webui"};
        for (String s : rest) c.add(s);
        if (cfg.threads > 0) {
            c.add("--threads");
            c.add(String.valueOf(cfg.threads));
        }
        return c;
    }

    public synchronized boolean start(long readyTimeoutMs) {
        if (process != null && process.isAlive()) return state.servesInference();
        if (!Loopback.portFree(cfg.port)) {
            return fail(RuntimeState.DEGRADED, "127.0.0.1:" + cfg.port + " is used by another process; it was not touched");
        }
        try {
            String key = key();
            state = RuntimeState.LOADING;
            reason = "starting the local runtime";
            ProcessBuilder pb = new ProcessBuilder(command()).redirectErrorStream(true);
            cfg.logFile.getParentFile().mkdirs();
            pb.redirectOutput(ProcessBuilder.Redirect.appendTo(cfg.logFile));
            Map<String, String> env = pb.environment();
            env.remove("LD_PRELOAD");
            process = pb.start();
            long deadline = System.currentTimeMillis() + readyTimeoutMs;
            while (System.currentTimeMillis() < deadline) {
                if (!process.isAlive()) return fail(RuntimeState.ERROR, "runtime exited with code " + process.exitValue());
                if (healthy(key)) {
                    state = RuntimeState.READY;
                    reason = "model loaded and answering";
                    return true;
                }
                Thread.sleep(300);
            }
            stopLocked();
            return fail(RuntimeState.ERROR, "runtime not ready within " + readyTimeoutMs / 1000 + " s");
        } catch (IOException e) {
            return fail(RuntimeState.ERROR, "could not start the runtime: " + e.getMessage());
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            stopLocked();
            return fail(RuntimeState.ERROR, "start interrupted");
        }
    }

    private boolean healthy(String key) {
        try {
            Loopback.Reply h = Loopback.call(cfg.port, "GET", "/health", null, null, 3000);
            if (h.status != 200 || !h.body.contains("\"ok\"")) return false;
            Loopback.Reply m = Loopback.call(cfg.port, "GET", "/v1/models", key, null, 3000);
            return m.status == 200 && m.body.contains("\"id\"");
        } catch (IOException e) {
            return false;
        }
    }

    /** One short real generation, like service.self_test. */
    public SelfTest selfTest(long timeoutMs) {
        String body = "{\"model\":\"aetherion\",\"messages\":[{\"role\":\"user\",\"content\":"
            + Loopback.quote("Count from 1 to 20, separated by spaces.") + "}],\"max_tokens\":48,\"temperature\":0,\"stream\":false}";
        return complete(body, timeoutMs);
    }

    /** Real on-device, non-streaming single-turn request; caller must hold an acquired runtime. */
    public SelfTest chat(String prompt) {
        try {
            return complete(NativeChat.request(prompt, cfg.ctx), 120_000);
        } catch (IllegalArgumentException e) {
            return new SelfTest(false, null, null, null, e.getMessage());
        }
    }

    /** Plan against the actual active context, never a UI-supplied context size. */
    public NativeChat.Plan planChat(NativeChat.Session session, String prompt, boolean includeHistory) {
        return session.plan(prompt, cfg.ctx, includeHistory);
    }

    public SelfTest chat(NativeChat.Plan plan) {
        return complete(plan.body, 120_000);
    }

    /** Stream a planned native chat turn from our own runtime; cancellable through {@code req}. */
    public NativeStream.Result chatStream(NativeChat.Plan plan, NativeStream.Request req, NativeStream.Sink sink,
                                          NativeStream.Limits limits) {
        String key;
        synchronized (this) {
            if (!state.servesInference() || process == null || !process.isAlive())
                return NativeStream.failed(req, "runtime is " + state);
            key = keyQuiet();
        }
        if (key == null || key.isEmpty()) return NativeStream.failed(req, "local runtime key unavailable");
        return NativeStream.run(cfg.port, key, plan.streamingBody(), req, sink, limits);
    }

    public void validatePrompt(String prompt) {
        NativeChat.request(prompt, cfg.ctx);
    }

    public int promptBudget() {
        return NativeChat.promptBudget(cfg.ctx);
    }

    private SelfTest complete(String body, long timeoutMs) {
        String key;
        synchronized (this) {
            if (!state.servesInference() || process == null || !process.isAlive())
                return new SelfTest(false, null, null, null, "runtime is " + state);
            key = keyQuiet();
        }
        if (key == null || key.isEmpty()) return new SelfTest(false, null, null, null, "local runtime key unavailable");
        try {
            Loopback.Reply r = Loopback.call(cfg.port, "POST", "/v1/chat/completions", key, body, (int) timeoutMs);
            if (r.status != 200) return new SelfTest(false, null, null, null, "HTTP " + r.status);
            Map<String, Object> doc = Json.object(Json.parse(r.body));
            Map<String, Object> msg = Json.obj(Json.object(Json.array(doc.get("choices")).get(0)), "message");
            String text = msg == null ? null : Json.str(msg, "content");
            Map<String, Object> t = Json.obj(doc, "timings");
            Double tps = t != null && t.get("predicted_per_second") instanceof Number ? ((Number) t.get("predicted_per_second")).doubleValue() : null;
            Double ptps = t != null && t.get("prompt_per_second") instanceof Number ? ((Number) t.get("prompt_per_second")).doubleValue() : null;
            boolean ok = text != null && !text.trim().isEmpty();
            return new SelfTest(ok, text, tps, ptps, ok ? null : "empty reply");
        } catch (IOException | RuntimeException e) {
            return new SelfTest(false, null, null, null, e.getMessage());
        }
    }

    /** Idle unload or user stop: ends only our own process. */
    public synchronized boolean unload(String why) {
        boolean stopped = stopLocked();
        state = stopped ? RuntimeState.IDLE : RuntimeState.CANCELLING;
        reason = stopped ? why : "waiting for the owned runtime process to stop";
        return stopped;
    }

    /**
     * Call periodically. If our process died while it should be serving, record the crash and restart
     * within the restart budget. Returns true if a crash was detected.
     */
    public synchronized boolean checkCrash(long readyTimeoutMs) {
        if (process == null || process.isAlive() || !(state.servesInference() || state == RuntimeState.LOADING)) return false;
        crashes++;
        int code = process.exitValue();
        process = null;
        long now = System.currentTimeMillis();
        while (!restarts.isEmpty() && now - restarts.peekFirst() > RESTART_WINDOW_MS) restarts.removeFirst();
        if (restarts.size() >= MAX_RESTARTS) {
            fail(RuntimeState.DEGRADED, "runtime crashed " + MAX_RESTARTS + " times within 10 minutes (last exit " + code
                + "); automatic restart paused — start it again when ready");
            return true;
        }
        restarts.addLast(now);
        state = RuntimeState.RECOVERING;
        reason = "runtime exited unexpectedly (code " + code + "); restarting";
        start(readyTimeoutMs);
        return true;
    }

    private boolean stopLocked() {
        Process p = process;
        if (p == null) return true;
        if (p.isAlive()) {
            p.destroy();
            try {
                if (!p.waitFor(10, TimeUnit.SECONDS)) {
                    p.destroyForcibly();
                    p.waitFor(5, TimeUnit.SECONDS);
                }
            } catch (InterruptedException e) {
                p.destroyForcibly();
                Thread.currentThread().interrupt();
            }
        }
        if (p.isAlive()) return false;
        process = null;
        return true;
    }

    /** Called after admission is fenced. Wait for this process, never another port's owner. */
    public void awaitOwnedExit() throws InterruptedException {
        Process p;
        synchronized (this) { p = process; }
        if (p == null) return;
        p.waitFor();
        synchronized (this) {
            if (process == p) process = null;
        }
    }

    /** Test/diagnostic hook: the PID of the process this supervisor owns, or -1. */
    public synchronized long ownedPid() {
        if (process == null) return -1;
        try {
            return (long) Process.class.getMethod("pid").invoke(process);
        } catch (ReflectiveOperationException e) {
            return -1; // Process.pid() is Java 9+ / Android 14+; not needed for ownership
        }
    }

    private String key() throws IOException {
        if (cfg.keyFile.isFile()) return new String(Files.readAllBytes(cfg.keyFile.toPath()), StandardCharsets.UTF_8).trim();
        cfg.keyFile.getParentFile().mkdirs();
        byte[] raw = new byte[32];
        new SecureRandom().nextBytes(raw);
        StringBuilder b = new StringBuilder();
        for (byte x : raw) b.append(String.format("%02x", x));
        File tmp = new File(cfg.keyFile.getPath() + ".tmp");
        try (FileOutputStream o = new FileOutputStream(tmp)) {
            o.write(b.toString().getBytes(StandardCharsets.UTF_8));
        }
        tmp.setReadable(false, false);
        tmp.setReadable(true, true);
        tmp.setWritable(false, false);
        tmp.setWritable(true, true);
        if (!tmp.renameTo(cfg.keyFile)) throw new IOException("cannot write the runtime key file");
        return b.toString();
    }

    private String keyQuiet() {
        try {
            return key();
        } catch (IOException e) {
            return null;
        }
    }

    private boolean fail(RuntimeState s, String why) {
        state = s;
        reason = why;
        return false;
    }
}
