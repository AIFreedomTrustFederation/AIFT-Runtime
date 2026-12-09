package org.aift.aetherion.core;

import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;
import java.io.IOException;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicReference;

/**
 * Deterministic streaming, cancellation and admission tests. Upstream behaviour is scripted with
 * latches (no timing guesses) except where a time limit is itself the thing under test.
 */
final class StreamTests {
    private StreamTests() {}

    interface Script {
        void serve(String requestBody, OutputStream out) throws Exception;
    }

    /** A scripted loopback "llama-server" whose handlers may block until released. */
    static final class Upstream implements AutoCloseable {
        final HttpServer server;
        final ExecutorService pool = Executors.newCachedThreadPool();
        final AtomicInteger requests = new AtomicInteger();

        Upstream(int status, Script script) throws IOException {
            server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
            server.setExecutor(pool);
            server.createContext("/v1/chat/completions", (HttpExchange ex) -> {
                requests.incrementAndGet();
                try {
                    String body = new String(ex.getRequestBody().readAllBytes(), StandardCharsets.UTF_8);
                    ex.getResponseHeaders().set("Content-Type", "text/event-stream");
                    ex.sendResponseHeaders(status, 0);
                    OutputStream out = ex.getResponseBody();
                    if (status == 200) script.serve(body, out);
                } catch (Exception ignored) {
                    // The client disconnected (cancellation, limits); nothing to report upstream.
                } finally {
                    ex.close();
                }
            });
            server.start();
        }

        int port() { return server.getAddress().getPort(); }

        @Override
        public void close() {
            server.stop(0);
            pool.shutdownNow();
        }
    }

    static void chunk(OutputStream out, String content) throws IOException {
        out.write(("data: {\"choices\":[{\"delta\":{\"content\":" + Loopback.quote(content) + "}}]}\n\n")
            .getBytes(StandardCharsets.UTF_8));
        out.flush();
    }

    static void done(OutputStream out) throws IOException {
        out.write("data: {\"choices\":[{\"delta\":{}}],\"timings\":{\"predicted_per_second\":25.0,\"prompt_per_second\":120.0}}\n\ndata: [DONE]\n\n"
            .getBytes(StandardCharsets.UTF_8));
        out.flush();
    }

    static final NativeStream.Limits FAST = new NativeStream.Limits(16 * 1024, 64 * 1024, 10_000, 20_000);
    static final String BODY = "{\"model\":\"aetherion\",\"messages\":[],\"stream\":true}";

    static final class Run {
        final NativeStream.Request req = new NativeStream.Request();
        final List<String> updates = Collections.synchronizedList(new ArrayList<>());
        final CountDownLatch first = new CountDownLatch(1);
        final AtomicReference<NativeStream.Result> result = new AtomicReference<>();
        final Thread thread;

        Run(int port, String body, NativeStream.Limits limits) {
            thread = new Thread(() -> result.set(NativeStream.run(port, "fixture", body, req,
                t -> { updates.add(t); first.countDown(); }, limits)));
            thread.setDaemon(true);
            thread.start();
        }

        NativeStream.Result join(long ms) throws InterruptedException {
            thread.join(ms);
            CoreTests.check(!thread.isAlive(), "request " + req.id + " returned within " + ms + " ms");
            return result.get();
        }
    }

    // --- streaming -----------------------------------------------------------------------------

    static void streaming() throws Exception {
        try (Upstream up = new Upstream(200, (body, out) -> {
            chunk(out, "Hello");
            chunk(out, ", é");
            out.write(": keep-alive comment\n\n".getBytes(StandardCharsets.UTF_8));
            chunk(out, " world");
            done(out);
        })) {
            Run r = new Run(up.port(), BODY, FAST);
            NativeStream.Result res = r.join(10_000);
            CoreTests.eq(NativeStream.Outcome.COMPLETED, res.outcome, "completed: " + res.error);
            CoreTests.eq("Hello, é world", res.text, "accumulated UTF-8 text");
            CoreTests.eq(List.of("Hello", "Hello, é", "Hello, é world"), new ArrayList<>(r.updates), "incremental updates");
            CoreTests.eq(25.0, res.tokensPerSecond, "generation timings parsed");
            CoreTests.eq(120.0, res.promptTokensPerSecond, "prompt timings parsed");
            CoreTests.eq(r.req.id, res.requestId, "result carries the request id");
        }
        NativeStream.Request a = new NativeStream.Request(), b = new NativeStream.Request();
        CoreTests.check(a.id.matches("chat-[0-9a-f]{24}"), "request id format: " + a.id);
        CoreTests.check(!a.id.equals(b.id), "request ids are unique");
    }

    // --- cancellation ---------------------------------------------------------------------------

    static void cancellation() throws Exception {
        // Upstream emits one piece and then produces nothing more: Stop must still return promptly.
        try (Upstream up = new Upstream(200, (body, out) -> { chunk(out, "partial"); up0(out); })) {
            Run r = new Run(up.port(), BODY, FAST);
            CoreTests.check(r.first.await(10, TimeUnit.SECONDS), "first piece arrived");
            long t0 = System.nanoTime();
            CoreTests.check(r.req.cancel(), "first cancel takes effect");
            CoreTests.check(!r.req.cancel(), "cancel is idempotent");
            NativeStream.Result res = r.join(5_000);
            long ms = (System.nanoTime() - t0) / 1_000_000;
            CoreTests.eq(NativeStream.Outcome.CANCELLED, res.outcome, "cancelled while upstream stalled");
            CoreTests.eq("partial", res.text, "partial text is kept, labelled cancelled");
            CoreTests.check(ms < 2_000, "cancellation returned in " + ms + " ms (stall limit is 10 s)");
        }
        // Cancelling one request leaves another request on the same runtime untouched.
        CountDownLatch release = new CountDownLatch(1);
        try (Upstream up = new Upstream(200, (body, out) -> {
            if (body.contains("stall")) { chunk(out, "a"); up0(out); return; }
            chunk(out, "b1");
            if (!release.await(10, TimeUnit.SECONDS)) return;
            chunk(out, "b2");
            done(out);
        })) {
            Run stalled = new Run(up.port(), BODY.replace("[]", "[\"stall\"]"), FAST);
            Run other = new Run(up.port(), BODY, FAST);
            CoreTests.check(stalled.first.await(10, TimeUnit.SECONDS) && other.first.await(10, TimeUnit.SECONDS), "both streaming");
            stalled.req.cancel();
            CoreTests.eq(NativeStream.Outcome.CANCELLED, stalled.join(5_000).outcome, "stalled request cancelled");
            release.countDown();
            NativeStream.Result res = other.join(10_000);
            CoreTests.eq(NativeStream.Outcome.COMPLETED, res.outcome, "other request unaffected: " + res.error);
            CoreTests.eq("b1b2", res.text, "other request complete");
        }
        // Cancelled before it starts: nothing is sent upstream.
        try (Upstream up = new Upstream(200, (body, out) -> done(out))) {
            NativeStream.Request req = new NativeStream.Request();
            req.cancel();
            NativeStream.Result res = NativeStream.run(up.port(), "fixture", BODY, req, t -> {}, FAST);
            CoreTests.eq(NativeStream.Outcome.CANCELLED, res.outcome, "pre-cancelled");
            CoreTests.eq(0, up.requests.get(), "no upstream request for a pre-cancelled turn");
        }
    }

    /** Hold the handler open without writing, like a model that stopped producing tokens. */
    private static void up0(OutputStream out) throws Exception {
        out.flush();
        Thread.sleep(30_000); // interrupted by Upstream.close()
    }

    // --- bounds ---------------------------------------------------------------------------------

    static void bounds() throws Exception {
        // No output for longer than the stall limit.
        try (Upstream up = new Upstream(200, (body, out) -> { chunk(out, "x"); up0(out); })) {
            NativeStream.Result res = new Run(up.port(), BODY, new NativeStream.Limits(1024, 4096, 300, 20_000)).join(5_000);
            CoreTests.eq(NativeStream.Outcome.TIMED_OUT, res.outcome, "stall limit");
            CoreTests.check(res.error.startsWith("no output for"), "stall reason: " + res.error);
        }
        // Output keeps trickling, but the total duration limit still ends the request.
        try (Upstream up = new Upstream(200, (body, out) -> {
            for (int i = 0; i < 600; i++) { chunk(out, "."); Thread.sleep(50); }
        })) {
            long t0 = System.nanoTime();
            NativeStream.Result res = new Run(up.port(), BODY, new NativeStream.Limits(1 << 20, 4096, 5_000, 400)).join(5_000);
            long ms = (System.nanoTime() - t0) / 1_000_000;
            CoreTests.eq(NativeStream.Outcome.TIMED_OUT, res.outcome, "duration limit");
            CoreTests.check(ms < 3_000, "duration limit enforced in " + ms + " ms");
        }
        // Reply byte limit: keep what fits, report truncation, stop reading.
        try (Upstream up = new Upstream(200, (body, out) -> { chunk(out, "12345678"); chunk(out, "abcdefgh"); done(out); })) {
            NativeStream.Result res = new Run(up.port(), BODY, new NativeStream.Limits(10, 4096, 5_000, 20_000)).join(5_000);
            CoreTests.eq(NativeStream.Outcome.TRUNCATED, res.outcome, "reply limit");
            CoreTests.eq("12345678", res.text, "only whole pieces within the limit");
        }
        // A single oversized SSE line is refused rather than buffered.
        try (Upstream up = new Upstream(200, (body, out) -> { chunk(out, "y".repeat(10_000)); done(out); })) {
            NativeStream.Result res = new Run(up.port(), BODY, new NativeStream.Limits(1 << 20, 1024, 5_000, 20_000)).join(5_000);
            CoreTests.eq(NativeStream.Outcome.FAILED, res.outcome, "line limit");
        }
        // A stream that closes without [DONE] is not a success.
        try (Upstream up = new Upstream(200, (body, out) -> chunk(out, "cut off"))) {
            NativeStream.Result res = new Run(up.port(), BODY, FAST).join(5_000);
            CoreTests.eq(NativeStream.Outcome.FAILED, res.outcome, "incomplete stream");
            CoreTests.eq("cut off", res.text, "partial text kept for display");
        }
        try (Upstream up = new Upstream(503, (body, out) -> {})) {
            NativeStream.Result res = new Run(up.port(), BODY, FAST).join(5_000);
            CoreTests.eq(NativeStream.Outcome.FAILED, res.outcome, "HTTP error");
            CoreTests.eq("HTTP 503", res.error, "HTTP status reported");
        }
        try (Upstream up = new Upstream(200, (body, out) -> done(out))) {
            CoreTests.eq(NativeStream.Outcome.FAILED, new Run(up.port(), BODY, FAST).join(5_000).outcome, "empty reply is not a success");
        }
    }

    /** The deadline fires while [DONE] is already buffered: the reply is not COMPLETED or journaled. */
    static void expiryBeforeDone() throws Exception {
        try (Upstream up = new Upstream(200, (body, out) -> {
            // One write, so "[DONE]" is already in the client's buffer when the first piece arrives.
            String piece = "data: {\"choices\":[{\"delta\":{\"content\":\"late\"}}]}\n\n";
            out.write((piece + "data: [DONE]\n\n").getBytes(StandardCharsets.UTF_8));
            out.flush();
        })) {
            NativeStream.Request req = new NativeStream.Request();
            NativeStream.Result res = NativeStream.run(up.port(), "fixture", BODY, req, t -> req.expire(), FAST);
            CoreTests.eq(NativeStream.Outcome.TIMED_OUT, res.outcome, "expired before [DONE] was processed");
            CoreTests.check(!res.completed(), "an expired reply is never completed");
        }
        // Same for Stop: a buffered [DONE] after cancel() is CANCELLED, not COMPLETED.
        try (Upstream up = new Upstream(200, (body, out) -> {
            out.write(("data: {\"choices\":[{\"delta\":{\"content\":\"x\"}}]}\n\ndata: [DONE]\n\n")
                .getBytes(StandardCharsets.UTF_8));
            out.flush();
        })) {
            NativeStream.Request req = new NativeStream.Request();
            NativeStream.Result res = NativeStream.run(up.port(), "fixture", BODY, req, t -> req.cancel(), FAST);
            CoreTests.eq(NativeStream.Outcome.CANCELLED, res.outcome, "cancelled before [DONE] was processed");
        }
        // And through a chat turn: the expired reply never enters session context.
        NativeChat.Session session = new NativeChat.Session();
        Counting rt = new Counting(null);
        try (Upstream up = new Upstream(200, (body, out) -> {
            out.write(("data: {\"choices\":[{\"delta\":{\"content\":\"late\"}}]}\n\ndata: [DONE]\n\n")
                .getBytes(StandardCharsets.UTF_8));
            out.flush();
        })) {
            NativeStream.Request req = new NativeStream.Request();
            ChatTurn.Outcome o = ChatTurn.run(rt, (p, r, sink) -> NativeStream.run(up.port(), "fixture", BODY, r, sink, FAST),
                session, session.plan("q", 512, true), "q", true, req, t -> req.expire());
            CoreTests.check(!o.recorded && session.size() == 0, "expired reply not recorded");
            CoreTests.eq(1, rt.released.get(), "expired turn released once");
        }
    }

    /** Stop pressed while admission is still loading the model: no generation, released once. */
    static void cancelDuringAdmission() throws Exception {
        CountDownLatch inAcquire = new CountDownLatch(1), proceed = new CountDownLatch(1);
        AtomicInteger generated = new AtomicInteger();
        // Counting's own acquired/released counters record admission; acquire() blocks like a model load.
        Counting slow = new Counting(null) {
            @Override public String acquire() {
                inAcquire.countDown();
                try {
                    proceed.await(10, TimeUnit.SECONDS);
                } catch (InterruptedException e) {
                    Thread.currentThread().interrupt();
                }
                return super.acquire();
            }
        };
        NativeChat.Session session = new NativeChat.Session();
        NativeStream.Request req = new NativeStream.Request();
        AtomicReference<ChatTurn.Outcome> out = new AtomicReference<>();
        Thread t = new Thread(() -> out.set(ChatTurn.run(slow, (p, r, s) -> {
            generated.incrementAndGet();
            return NativeStream.failed(r, "should not run");
        }, session, session.plan("q", 512, true), "q", true, req, x -> {})));
        t.start();
        CoreTests.check(inAcquire.await(10, TimeUnit.SECONDS), "turn reached admission");
        CoreTests.check(req.cancel(), "Stop accepted during admission");
        proceed.countDown();
        t.join(10_000);
        CoreTests.check(!t.isAlive(), "turn returned");
        CoreTests.eq(NativeStream.Outcome.CANCELLED, out.get().result.outcome, "cancelled outcome");
        CoreTests.eq(0, generated.get(), "generation never started");
        CoreTests.eq(1, slow.acquired.get(), "admitted once");
        CoreTests.eq(1, slow.released.get(), "admitted turn released exactly once");
        CoreTests.check(!out.get().recorded && session.size() == 0, "nothing recorded");
    }

    // --- admission and session ------------------------------------------------------------------

    static class Counting implements Gateway.Runtime {
        final AtomicInteger acquired = new AtomicInteger(), released = new AtomicInteger();
        final String refuse;
        Counting(String refuse) { this.refuse = refuse; }
        public void detectCrash() {}
        public boolean idle() { return false; }
        public String acquire() { if (refuse != null) return refuse; acquired.incrementAndGet(); return null; }
        public void release() { released.incrementAndGet(); }
        public boolean healthy() { return true; }
        public boolean accepted() { return true; }
        public String edition() { return "test"; }
        public int crashes() { return 0; }
        public int upstreamPort() { return 0; }
        public String upstreamKey() { return null; }
        public Double tokensPerSecond() { return null; }
    }

    static NativeStream.Result outcome(NativeStream.Request req, NativeStream.Outcome o, String text) {
        // Build results through the public API surface used by the app.
        return o == NativeStream.Outcome.COMPLETED ? completedResult(req, text) : NativeStream.failed(req, o.name());
    }

    private static NativeStream.Result completedResult(NativeStream.Request req, String text) {
        try (Upstream up = new Upstream(200, (body, out) -> { chunk(out, text); done(out); })) {
            return NativeStream.run(up.port(), "fixture", BODY, req, t -> {}, FAST);
        } catch (IOException e) {
            throw new IllegalStateException(e);
        }
    }

    static void turns() throws Exception {
        NativeChat.Session session = new NativeChat.Session();
        // Completed: released once, recorded.
        Counting rt = new Counting(null);
        NativeStream.Request req = new NativeStream.Request();
        NativeChat.Plan plan = session.plan("hello", 512, true);
        ChatTurn.Outcome o = ChatTurn.run(rt, (p, r, s) -> outcome(r, NativeStream.Outcome.COMPLETED, "hi there"),
            session, plan, "hello", true, req, t -> {});
        CoreTests.eq(1, rt.released.get(), "completed turn released once");
        CoreTests.check(o.recorded && session.size() == 1, "completed turn recorded");
        // Cancelled mid-generation: released once, not recorded.
        rt = new Counting(null);
        NativeStream.Request cancelled = new NativeStream.Request();
        o = ChatTurn.run(rt, (p, r, s) -> { r.cancel(); return NativeStream.failed(r, "x"); },
            session, session.plan("next", 512, true), "next", true, cancelled, t -> {});
        CoreTests.eq(NativeStream.Outcome.CANCELLED, o.result.outcome, "cancelled outcome");
        CoreTests.eq(1, rt.released.get(), "cancelled turn released once");
        CoreTests.check(!o.recorded && session.size() == 1, "cancelled reply not recorded");
        // Generator throws: still released exactly once, reported as failure.
        rt = new Counting(null);
        o = ChatTurn.run(rt, (p, r, s) -> { throw new IllegalStateException("boom"); },
            session, session.plan("again", 512, true), "again", true, new NativeStream.Request(), t -> {});
        CoreTests.eq(NativeStream.Outcome.FAILED, o.result.outcome, "exception becomes failure");
        CoreTests.eq(1, rt.released.get(), "failed turn released once");
        // Admission refused: no generation, no release.
        Counting refused = new Counting("not enough memory");
        AtomicInteger generated = new AtomicInteger();
        o = ChatTurn.run(refused, (p, r, s) -> { generated.incrementAndGet(); return null; },
            session, session.plan("x", 512, true), "x", true, new NativeStream.Request(), t -> {});
        CoreTests.eq("not enough memory", o.refused, "refusal reported");
        CoreTests.eq(0, generated.get(), "nothing generated when refused");
        CoreTests.eq(0, refused.released.get(), "refused turn never released");
        // Session context off: completed reply is not recorded.
        rt = new Counting(null);
        o = ChatTurn.run(rt, (p, r, s) -> outcome(r, NativeStream.Outcome.COMPLETED, "ok"),
            session, session.plan("private", 512, false), "private", false, new NativeStream.Request(), t -> {});
        CoreTests.check(o.result.completed() && !o.recorded && session.size() == 1, "context off: not recorded");
        // Clear while generating: the late reply does not re-enter the session.
        rt = new Counting(null);
        NativeChat.Plan before = session.plan("before", 512, true);
        o = ChatTurn.run(rt, (p, r, s) -> { session.clear(); return outcome(r, NativeStream.Outcome.COMPLETED, "late"); },
            session, before, "before", true, new NativeStream.Request(), t -> {});
        CoreTests.check(o.result.completed() && !o.recorded && session.size() == 0, "clear during generation respected");
        CoreTests.eq(1, rt.released.get(), "released once after clear");
        // Streaming body of a plan is the same bounded request with stream:true.
        java.util.Map<String, Object> streamed = Json.object(Json.parse(session.plan("s", 512, false).streamingBody()));
        CoreTests.eq(true, streamed.get("stream"), "streaming body requests SSE");
        CoreTests.eq(128L, streamed.get("max_tokens"), "streaming keeps the output bound");
    }
}
