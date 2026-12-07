package org.aift.aetherion.core;

/**
 * Connects the gateway to the supervisor with the bootstrap engine's lifecycle semantics: a request
 * loads an idle model (after re-admission and with a fresh self-test), in-flight requests block idle
 * unload, and a crashed runtime is restarted within the supervisor's restart budget.
 */
public final class SupervisedRuntime implements Gateway.Runtime {
    /** Re-admission before every (re)load: null when loading now is allowed, else the reason. */
    public interface Admit {
        String check();
    }

    private final Supervisor sup;
    private final Admit admit;
    private final String edition;
    private final long readyTimeoutMs;
    private int inflight;
    private boolean retiring;
    private long served;
    private long lastActivity = System.currentTimeMillis();
    private volatile boolean accepted;
    private volatile Double tps;

    public SupervisedRuntime(Supervisor sup, Admit admit, String edition, long readyTimeoutMs) {
        this.sup = sup;
        this.admit = admit;
        this.edition = edition;
        this.readyTimeoutMs = readyTimeoutMs;
    }

    public Supervisor supervisor() {
        return sup;
    }

    @Override
    public synchronized void detectCrash() {
        if (!retiring) sup.checkCrash(readyTimeoutMs);
    }

    /** Fence all subsequent gateway admission before trying to stop the owned child. */
    public synchronized boolean retire(String why) {
        retiring = true;
        return sup.unload(why);
    }

    @Override
    public boolean idle() {
        return sup.state() == RuntimeState.IDLE;
    }

    /** Load (if needed) and verify; also used by the app's own screen. */
    public synchronized String ensureLoaded() {
        if (retiring) return "runtime is stopping";
        if (sup.state().servesInference() && sup.healthyNow()) return null;
        String why = admit == null ? null : admit.check();
        if (why != null) return why;
        if (!sup.start(readyTimeoutMs)) return sup.reason();
        Supervisor.SelfTest t = sup.selfTest(120_000);
        if (!t.passed) {
            sup.unload("self-test failed after load: " + t.error);
            accepted = false;
            return "self-test failed after load: " + t.error;
        }
        accepted = true;
        tps = t.tokensPerSecond;
        lastActivity = System.currentTimeMillis();
        return null;
    }

    @Override
    public synchronized String acquire() {
        String why = ensureLoaded();
        if (why != null) return why;
        inflight++;
        served++;
        lastActivity = System.currentTimeMillis();
        return null;
    }

    @Override
    public synchronized void release() {
        inflight = Math.max(0, inflight - 1);
        lastActivity = System.currentTimeMillis();
        if (inflight == 0) notifyAll();
    }

    /** Wait for already-admitted work to drain; a timeout does not reset the count. */
    synchronized boolean awaitNoInflight(long timeoutMs) throws InterruptedException {
        long deadline = System.nanoTime() + java.util.concurrent.TimeUnit.MILLISECONDS.toNanos(timeoutMs);
        while (inflight != 0) {
            long remaining = deadline - System.nanoTime();
            if (remaining <= 0) return false;
            java.util.concurrent.TimeUnit.NANOSECONDS.timedWait(this, remaining);
        }
        return true;
    }

    /** Unload after {@code idleMs} without requests; never while a request is in flight. */
    public synchronized boolean maybeUnload(long idleMs, long now) {
        if (inflight > 0 || sup.state() != RuntimeState.READY || now - lastActivity < idleMs) return false;
        return sup.unload("unloaded after " + idleMs / 60000 + " idle minutes; the next request reloads it");
    }

    public synchronized int inflight() {
        return inflight;
    }

    /** Model requests admitted since start (diagnostics). */
    public synchronized long served() {
        return served;
    }

    @Override
    public boolean healthy() {
        return sup.healthyNow();
    }

    @Override
    public boolean accepted() {
        return accepted && sup.state().servesInference();
    }

    @Override
    public String edition() {
        return edition;
    }

    @Override
    public int crashes() {
        return sup.crashes();
    }

    @Override
    public int upstreamPort() {
        return sup.port();
    }

    @Override
    public String upstreamKey() {
        return sup.apiKey();
    }

    @Override
    public Double tokensPerSecond() {
        return tps;
    }
}
