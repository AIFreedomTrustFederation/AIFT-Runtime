package org.aift.aetherion.core;

import java.io.BufferedInputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.Proxy;
import java.net.Socket;
import java.net.SocketTimeoutException;
import java.util.Locale;
import java.nio.charset.StandardCharsets;
import java.security.SecureRandom;
import java.util.List;
import java.util.Map;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.ScheduledFuture;
import java.util.concurrent.TimeUnit;

/**
 * Streaming native chat over loopback to the llama-server this app owns.
 *
 * Every request is bounded (reply bytes, SSE line bytes, stall time, total duration), carries an
 * unguessable identifier, and can be cancelled from any thread. Cancelling closes only that
 * request's own socket: no other inference, browser session or service is touched.
 *
 * A plain socket is used deliberately: closing it from another thread unblocks a pending read at
 * once, whereas HttpURLConnection.disconnect() does not interrupt a read already in progress on
 * every platform (on the JVM it waits for the read timeout), which would make Stop wait for a
 * stalled model.
 */
public final class NativeStream {
    public enum Outcome { COMPLETED, CANCELLED, TIMED_OUT, TRUNCATED, FAILED }

    /** Receives the reply text accumulated so far, after each streamed piece. */
    public interface Sink {
        void update(String textSoFar);
    }

    public static final class Limits {
        public final int maxReplyBytes, maxLineBytes;
        public final long stallMs, deadlineMs;

        public Limits(int maxReplyBytes, int maxLineBytes, long stallMs, long deadlineMs) {
            if (maxReplyBytes <= 0 || maxLineBytes <= 0 || stallMs <= 0 || deadlineMs <= 0)
                throw new IllegalArgumentException("limits must be positive");
            this.maxReplyBytes = maxReplyBytes;
            this.maxLineBytes = maxLineBytes;
            this.stallMs = stallMs;
            this.deadlineMs = deadlineMs;
        }

        /** Native chat defaults: 16 KiB reply, 64 KiB SSE line, 30 s without output, 120 s total. */
        public static final Limits CHAT = new Limits(16 * 1024, 64 * 1024, 30_000, 120_000);
    }

    private static final SecureRandom RANDOM = new SecureRandom();
    private static final ScheduledExecutorService WATCHDOG = Executors.newSingleThreadScheduledExecutor(r -> {
        Thread t = new Thread(r, "aetherion-stream-deadline");
        t.setDaemon(true);
        return t;
    });

    /** One cancellable request. cancel() and the deadline are idempotent and thread-safe. */
    public static final class Request {
        public final String id;
        private volatile boolean cancelled, expired;
        private Socket socket;

        public Request() {
            byte[] b = new byte[12];
            RANDOM.nextBytes(b);
            StringBuilder s = new StringBuilder("chat-");
            for (byte x : b) s.append(String.format("%02x", x & 0xff));
            id = s.toString();
        }

        /** Stop this request. Returns false if it had already been cancelled. */
        public boolean cancel() {
            synchronized (this) {
                if (cancelled) return false;
                cancelled = true;
            }
            disconnect();
            return true;
        }

        public boolean cancelled() { return cancelled; }

        void expire() {
            expired = true;
            disconnect();
        }

        /** Returns false if the request was cancelled before the socket could be attached. */
        synchronized boolean attach(Socket s) {
            if (cancelled || expired) return false;
            socket = s;
            return true;
        }

        private void disconnect() {
            Socket s;
            synchronized (this) {
                s = socket;
                socket = null;
            }
            if (s != null) {
                try {
                    s.close();
                } catch (IOException ignored) {
                    // already closed
                }
            }
        }
    }

    public static final class Result {
        public final String requestId;
        public final Outcome outcome;
        public final String text, error;
        public final Double tokensPerSecond, promptTokensPerSecond;

        Result(String requestId, Outcome outcome, String text, String error, Double tps, Double ptps) {
            this.requestId = requestId;
            this.outcome = outcome;
            this.text = text;
            this.error = error;
            this.tokensPerSecond = tps;
            this.promptTokensPerSecond = ptps;
        }

        public boolean completed() { return outcome == Outcome.COMPLETED; }
    }

    private NativeStream() {}

    /** A request that could not be sent (for example, the runtime is not serving). */
    public static Result failed(Request req, String why) {
        return new Result(req.id, req.cancelled() ? Outcome.CANCELLED : Outcome.FAILED, "",
            req.cancelled() ? "stopped by you" : why, null, null);
    }

    public static Result run(int port, String bearer, String json, Request req, Sink sink, Limits limits) {
        StringBuilder text = new StringBuilder();
        int[] replyBytes = {0};
        Double[] timings = {null, null};
        if (req.cancelled()) return result(req, Outcome.CANCELLED, text, "stopped before it started", timings);
        ScheduledFuture<?> deadline = WATCHDOG.schedule(req::expire, limits.deadlineMs, TimeUnit.MILLISECONDS);
        Socket sock = new Socket(Proxy.NO_PROXY);
        try {
            if (!req.attach(sock)) return interrupted(req, text, timings);
            sock.connect(new InetSocketAddress(InetAddress.getByName("127.0.0.1"), port), (int) Math.min(limits.stallMs, 5000));
            sock.setSoTimeout((int) Math.min(limits.stallMs, Integer.MAX_VALUE));
            byte[] payload = json.getBytes(StandardCharsets.UTF_8);
            StringBuilder head = new StringBuilder()
                .append("POST /v1/chat/completions HTTP/1.1\r\n")
                .append("Host: 127.0.0.1:").append(port).append("\r\n")
                .append("Content-Type: application/json\r\n")
                .append("Accept: text/event-stream\r\n")
                .append("Content-Length: ").append(payload.length).append("\r\n")
                .append("Connection: close\r\n");
            if (bearer != null) head.append("Authorization: Bearer ").append(bearer).append("\r\n");
            OutputStream o = sock.getOutputStream();
            o.write(head.append("\r\n").toString().getBytes(StandardCharsets.US_ASCII));
            o.write(payload);
            o.flush();
            InputStream raw = new BufferedInputStream(sock.getInputStream());
            Response resp = Response.read(raw);
            if (resp.status != 200) return result(req, Outcome.FAILED, text, "HTTP " + resp.status, timings);
            try (InputStream in = resp.chunked ? new Chunked(raw) : raw) {
                ByteArrayOutputStream line = new ByteArrayOutputStream();
                byte[] buf = new byte[4096];
                int n;
                while ((n = in.read(buf)) > 0) {
                    for (int i = 0; i < n; i++) {
                        byte b = buf[i];
                        if (b != '\n') {
                            if (line.size() >= limits.maxLineBytes)
                                return result(req, Outcome.FAILED, text, "stream line over " + limits.maxLineBytes + " bytes", timings);
                            line.write(b);
                            continue;
                        }
                        String l = line.toString("UTF-8");
                        line.reset();
                        if (l.endsWith("\r")) l = l.substring(0, l.length() - 1);
                        if (!l.startsWith("data:")) continue; // blank separators, comments, event names
                        String data = l.substring(5).trim();
                        if (data.equals("[DONE]")) return finish(req, text, timings);
                        String piece = piece(data, timings);
                        if (piece == null || piece.isEmpty()) continue;
                        int size = piece.getBytes(StandardCharsets.UTF_8).length;
                        if (replyBytes[0] + size > limits.maxReplyBytes) {
                            req.expire(); // stop generation upstream; keep what fit
                            return result(req, Outcome.TRUNCATED, text, "reply reached the " + limits.maxReplyBytes + "-byte limit", timings);
                        }
                        replyBytes[0] += size;
                        text.append(piece);
                        sink.update(text.toString());
                    }
                }
            }
            if (req.cancelled() || req.expired) return interrupted(req, text, timings);
            // A stream that ends without [DONE] is incomplete, not a success.
            return result(req, Outcome.FAILED, text, "stream ended before completion", timings);
        } catch (SocketTimeoutException e) {
            if (req.cancelled() || req.expired) return interrupted(req, text, timings);
            return result(req, Outcome.TIMED_OUT, text, "no output for " + limits.stallMs / 1000.0 + " s", timings);
        } catch (IOException | RuntimeException e) {
            if (req.cancelled() || req.expired) return interrupted(req, text, timings);
            return result(req, Outcome.FAILED, text, e.getMessage() == null ? e.getClass().getSimpleName() : e.getMessage(), timings);
        } finally {
            deadline.cancel(false);
            req.disconnect();
            try {
                sock.close();
            } catch (IOException ignored) {
                // already closed
            }
        }
    }

    private static Result finish(Request req, StringBuilder text, Double[] timings) {
        // A [DONE] already buffered when Stop or the deadline fired is not a completed reply.
        if (req.cancelled() || req.expired) return interrupted(req, text, timings);
        if (text.toString().trim().isEmpty()) return result(req, Outcome.FAILED, text, "empty reply", timings);
        return result(req, Outcome.COMPLETED, text, null, timings);
    }

    private static Result interrupted(Request req, StringBuilder text, Double[] timings) {
        return req.cancelled() ? result(req, Outcome.CANCELLED, text, "stopped by you", timings)
            : result(req, Outcome.TIMED_OUT, text, "request exceeded its time limit", timings);
    }

    private static Result result(Request req, Outcome o, StringBuilder text, String error, Double[] timings) {
        return new Result(req.id, o, text.toString(), error, timings[0], timings[1]);
    }

    /** Status line and headers of the upstream reply, bounded. */
    static final class Response {
        static final int MAX_HEAD = 16 * 1024;
        final int status;
        final boolean chunked;

        private Response(int status, boolean chunked) {
            this.status = status;
            this.chunked = chunked;
        }

        static Response read(InputStream in) throws IOException {
            String status = line(in, MAX_HEAD);
            String[] parts = status.split(" ", 3);
            if (parts.length < 2 || !parts[0].startsWith("HTTP/1.")) throw new IOException("not an HTTP reply");
            int code;
            try {
                code = Integer.parseInt(parts[1]);
            } catch (NumberFormatException e) {
                throw new IOException("bad HTTP status");
            }
            boolean chunked = false;
            int total = status.length();
            for (String h; !(h = line(in, MAX_HEAD)).isEmpty(); ) {
                total += h.length();
                if (total > MAX_HEAD) throw new IOException("reply headers too large");
                int colon = h.indexOf(':');
                if (colon <= 0) continue;
                String name = h.substring(0, colon).trim().toLowerCase(Locale.ROOT);
                String value = h.substring(colon + 1).trim().toLowerCase(Locale.ROOT);
                if (name.equals("transfer-encoding") && value.contains("chunked")) chunked = true;
            }
            return new Response(code, chunked);
        }
    }

    /** One CRLF- or LF-terminated ASCII line, at most {@code max} bytes. */
    static String line(InputStream in, int max) throws IOException {
        ByteArrayOutputStream b = new ByteArrayOutputStream();
        for (int c; (c = in.read()) != '\n'; ) {
            if (c < 0) throw new IOException("connection closed");
            if (b.size() >= max) throw new IOException("line too long");
            b.write(c);
        }
        String s = b.toString("ISO-8859-1");
        return s.endsWith("\r") ? s.substring(0, s.length() - 1) : s;
    }

    /** Decodes an HTTP/1.1 chunked body; EOF after the terminating zero-size chunk. */
    static final class Chunked extends InputStream {
        private final InputStream in;
        private long left;
        private boolean done;

        Chunked(InputStream in) { this.in = in; }

        private boolean next() throws IOException {
            if (done) return false;
            if (left == 0) {
                String size = line(in, 1024);
                int semi = size.indexOf(';');
                String hex = (semi >= 0 ? size.substring(0, semi) : size).trim();
                if (hex.isEmpty() || hex.length() > 8) throw new IOException("bad chunk size");
                try {
                    left = Long.parseLong(hex, 16);
                } catch (NumberFormatException e) {
                    throw new IOException("bad chunk size");
                }
                if (left == 0) {
                    done = true;
                    return false;
                }
            }
            return true;
        }

        private void endOfChunk() throws IOException {
            if (left == 0 && !line(in, 2).isEmpty()) throw new IOException("bad chunk terminator");
        }

        @Override
        public int read() throws IOException {
            if (!next()) return -1;
            int c = in.read();
            if (c < 0) throw new IOException("connection closed inside a chunk");
            left--;
            endOfChunk();
            return c;
        }

        @Override
        public int read(byte[] buf, int off, int len) throws IOException {
            if (len == 0) return 0;
            if (!next()) return -1;
            int n = in.read(buf, off, (int) Math.min(len, left));
            if (n < 0) throw new IOException("connection closed inside a chunk");
            left -= n;
            endOfChunk();
            return n;
        }

        @Override
        public void close() throws IOException { in.close(); }
    }

    /** Content delta of one OpenAI-style chunk; records llama.cpp timings when present. */
    private static String piece(String data, Double[] timings) {
        Map<String, Object> doc = Json.object(Json.parse(data));
        Map<String, Object> t = Json.obj(doc, "timings");
        if (t != null) {
            if (t.get("predicted_per_second") instanceof Number) timings[0] = ((Number) t.get("predicted_per_second")).doubleValue();
            if (t.get("prompt_per_second") instanceof Number) timings[1] = ((Number) t.get("prompt_per_second")).doubleValue();
        }
        Object choices = doc.get("choices");
        if (!(choices instanceof List) || ((List<?>) choices).isEmpty()) return null;
        Map<String, Object> delta = Json.obj(Json.object(((List<?>) choices).get(0)), "delta");
        return delta == null ? null : Json.str(delta, "content");
    }
}
