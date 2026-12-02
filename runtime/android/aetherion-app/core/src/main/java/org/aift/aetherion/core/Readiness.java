package org.aift.aetherion.core;

/**
 * Deferred startup schedule, identical to the bootstrap engine's resources.readiness_delays():
 * re-check admission after 5, 8, 13, 21, 34, 55 and then every 60 seconds, until a deadline.
 * Only memory (and, on phones, thermal) refusals are retried; nothing else is ever stopped to make room.
 */
public final class Readiness {
    static final int[] BACKOFF = {5, 8, 13, 21, 34, 55, 60};
    private final long deadlineMs;
    private int attempt;

    public Readiness(long startMs, long maxWaitMs) {
        this.deadlineMs = startMs + maxWaitMs;
    }

    /** Seconds until the next check, bounded by the deadline; -1 when the wait is over. */
    public long nextDelaySeconds(long nowMs) {
        long remaining = (deadlineMs - nowMs) / 1000;
        if (remaining <= 0) return -1;
        int d = BACKOFF[Math.min(attempt, BACKOFF.length - 1)];
        attempt++;
        return Math.min(d, remaining);
    }

    public int attempts() {
        return attempt;
    }

    /** Mirrors resources.is_resource_refusal for the app's reasons. */
    public static boolean isResourceRefusal(String reason) {
        return reason != null && (reason.startsWith("insufficient memory headroom") || reason.startsWith("available RAM unknown")
            || reason.startsWith("device is too hot"));
    }
}
