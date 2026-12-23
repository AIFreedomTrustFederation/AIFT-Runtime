package org.aift.aetherion.core;

/**
 * One native chat turn: admission, streamed generation, exactly-once release.
 *
 * Admission is shared with browser inference, so a refused acquire is reported and never released;
 * an admitted turn is released exactly once whatever happens during generation. Only a COMPLETED
 * reply, planned against the current (not since-cleared) session, enters session context.
 */
public final class ChatTurn {
    /** How the turn's reply is produced (the owned Supervisor in the app, a fixture in tests). */
    public interface Generator {
        NativeStream.Result generate(NativeChat.Plan plan, NativeStream.Request req, NativeStream.Sink sink);
    }

    public static final class Outcome {
        /** Non-null if admission refused the turn (nothing was generated or released). */
        public final String refused;
        public final NativeStream.Result result;
        public final boolean recorded;

        Outcome(String refused, NativeStream.Result result, boolean recorded) {
            this.refused = refused;
            this.result = result;
            this.recorded = recorded;
        }
    }

    private ChatTurn() {}

    public static Outcome run(Gateway.Runtime admission, Generator generator, NativeChat.Session session,
                              NativeChat.Plan plan, String prompt, boolean recordInSession,
                              NativeStream.Request req, NativeStream.Sink sink) {
        if (req.cancelled()) return new Outcome(null, NativeStream.failed(req, "stopped before it started"), false);
        String why = admission.acquire();
        if (why != null) return new Outcome(why, null, false);
        try {
            NativeStream.Result r;
            if (req.cancelled()) {
                // Stopped while admission was loading or waiting: never start generation.
                r = NativeStream.failed(req, "stopped before it started");
            } else {
                try {
                    r = generator.generate(plan, req, sink);
                } catch (RuntimeException e) {
                    r = NativeStream.failed(req, e.getMessage() == null ? "local generation failed" : e.getMessage());
                }
            }
            boolean recorded = recordInSession && r.completed() && session.record(plan, prompt, r.text);
            return new Outcome(null, r, recorded);
        } finally {
            admission.release(); // the only release path for an admitted turn
        }
    }
}
