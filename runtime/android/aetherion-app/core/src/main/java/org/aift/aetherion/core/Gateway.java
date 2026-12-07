package org.aift.aetherion.core;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.net.SocketException;
import java.net.SocketTimeoutException;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.security.SecureRandom;
import java.util.ArrayList;
import java.util.Base64;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.SynchronousQueue;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.TimeUnit;

/**
 * The browser-facing Aetherion gateway ({@code aetherion-gateway/1}) for the Android app: a port of
 * runtime/bootstrap/aetherion_bootstrap/gateway.py held to the same black-box contract
 * (tests/gateway_contract.py runs against both).
 *
 * <ul>
 *   <li>Binds 127.0.0.1 only. Host must be 127.0.0.1:port or localhost:port (DNS-rebinding defence).</li>
 *   <li>Exact Origin allowlist; unknown origins get 403 without CORS headers; never "*".</li>
 *   <li>Model access needs a bearer token: the owner token (native callers) or a per-origin session
 *       token obtained with a 6-digit code shown only on the device. Tokens are stored as SHA-256.</li>
 *   <li>Only GET /v1/models and POST /v1/chat/completions are proxied to the private loopback
 *       runtime, with a body cap, a max_tokens cap and adaptive timeouts; streams pass through, and a
 *       client that disconnects cancels the upstream request.</li>
 *   <li>An idle (unloaded) or crashed runtime is reloaded on the next authorized model request.</li>
 * </ul>
 */
public final class Gateway {
    public static final String PROTOCOL = "aetherion-gateway/1";
    public static final String VERSION = "0.1.0-android";
    public static final int MAX_BODY = 1024 * 1024;
    public static final int PAIR_CODE_TTL = 120, PAIR_MAX_ATTEMPTS = 5, PAIR_REQUEST_INTERVAL = 2;
    public static final int SESSION_TTL = 30 * 24 * 3600, MAX_PENDING_PAIRS = 64, MAX_ACTIVE_SESSIONS = 128;
    public static final int MAX_HEADER_BYTES = 16 * 1024, MAX_CONNECTIONS = 32;

    /** What the gateway needs from the runtime owner (the app service, or a test). */
    public interface Runtime {
        /** Detect a crashed runtime so status reports it truthfully (may unload bookkeeping). */
        void detectCrash();

        /** True when the model is deliberately unloaded (or crashed) and reloads on the next request. */
        boolean idle();

        /** Load if needed and count an in-flight request. Null when ready, else the reason. */
        String acquire();

        void release();

        boolean healthy();

        boolean accepted();

        String edition();

        int crashes();

        int upstreamPort();

        String upstreamKey();

        Double tokensPerSecond();
    }

    /** Shows a pairing code to the person holding the device (notification / screen). */
    public interface Announcer {
        void pairingCode(String origin, String code, int ttlSeconds);
    }

    private final int requestedPort;
    private final Map<String, String> allowed = new LinkedHashMap<>();
    private final byte[] ownerHash;
    private final Runtime rt;
    private final Announcer announcer;
    private final int maxTokensCap;
    private final MaintenanceGate maintenance;
    private final SecureRandom random = new SecureRandom();
    private final Map<String, Object[]> sessions = new HashMap<>(); // sha256(token) -> {origin, expiresMs}
    private final Map<String, Object[]> pending = new HashMap<>(); // pairingId -> {code, origin, expiresMs, attempts}
    private final Map<String, Long> lastPairRequest = new HashMap<>();
    private ServerSocket server;
    private ExecutorService pool;
    private Thread acceptor;

    public Gateway(int port, List<String> allowedOrigins, String ownerToken, Runtime rt, Announcer announcer, int maxTokensCap) {
        this(port, allowedOrigins, ownerToken, rt, announcer, maxTokensCap, null);
    }

    public Gateway(int port, List<String> allowedOrigins, String ownerToken, Runtime rt, Announcer announcer,
                   int maxTokensCap, MaintenanceGate maintenance) {
        this.maintenance = maintenance;
        for (String o : allowedOrigins) {
            String c = Origins.parse(o);
            allowed.put(c, c);
        }
        if (ownerToken == null || ownerToken.length() < 32) throw new IllegalArgumentException("owner token too short");
        this.requestedPort = port;
        this.ownerHash = sha(ownerToken);
        this.rt = rt;
        this.announcer = announcer;
        this.maxTokensCap = maxTokensCap;
    }

    public synchronized void start() throws IOException {
        server = new ServerSocket(requestedPort, 50, InetAddress.getByName("127.0.0.1"));
        pool = new ThreadPoolExecutor(0, MAX_CONNECTIONS, 30, TimeUnit.SECONDS, new SynchronousQueue<>(),
            r -> { Thread t = new Thread(r, "aetherion-gateway"); t.setDaemon(true); return t; },
            (r, ex) -> { if (r instanceof Conn) ((Conn) r).reject(); });
        acceptor = new Thread(this::acceptLoop, "aetherion-gateway-accept");
        acceptor.setDaemon(true);
        acceptor.start();
    }

    public int port() {
        return server.getLocalPort();
    }

    public synchronized void stop() {
        try {
            if (server != null) server.close();
        } catch (IOException ignored) {
            // closing anyway
        }
        if (pool != null) pool.shutdownNow();
    }

    private void acceptLoop() {
        while (!server.isClosed()) {
            try {
                Socket s = server.accept();
                pool.execute(new Conn(s));
            } catch (IOException e) {
                if (server.isClosed()) return;
            }
        }
    }

    // --- tokens -------------------------------------------------------------------------------
    static byte[] sha(String s) {
        try {
            return MessageDigest.getInstance("SHA-256").digest(s.getBytes(StandardCharsets.UTF_8));
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }

    static String hex(byte[] b) {
        StringBuilder s = new StringBuilder();
        for (byte x : b) s.append(String.format("%02x", x));
        return s.toString();
    }

    private String tokenUrlsafe(int bytes) {
        byte[] raw = new byte[bytes];
        random.nextBytes(raw);
        return Base64.getUrlEncoder().withoutPadding().encodeToString(raw);
    }

    synchronized boolean authorized(String token, String origin) {
        if (token == null || token.isEmpty()) return false;
        byte[] digest = sha(token);
        if (MessageDigest.isEqual(digest, ownerHash)) return true;
        Object[] s = sessions.get(hex(digest));
        if (s == null || (Long) s[1] < System.currentTimeMillis()) return false;
        return s[0].equals(origin);
    }

    synchronized boolean revoke(String token, String origin) {
        if (token == null || origin == null) return false;
        String k = hex(sha(token));
        Object[] s = sessions.get(k);
        if (s == null || !s[0].equals(origin) || (Long) s[1] <= System.currentTimeMillis()) return false;
        sessions.remove(k);
        return true;
    }

    Map<String, Object> startPairing(String origin) {
        String code = String.format(Locale.ROOT, "%06d", random.nextInt(1_000_000));
        String id = tokenUrlsafe(12);
        synchronized (this) {
            long now = System.currentTimeMillis();
            pending.values().removeIf(p -> (Long) p[2] <= now);
            lastPairRequest.values().removeIf(t -> now - t >= PAIR_REQUEST_INTERVAL * 1000L);
            if (lastPairRequest.containsKey(origin) || pending.size() >= MAX_PENDING_PAIRS) return null;
            lastPairRequest.put(origin, now);
            pending.put(id, new Object[] {code, origin, now + PAIR_CODE_TTL * 1000L, 0});
        }
        if (announcer != null) announcer.pairingCode(origin, code, PAIR_CODE_TTL);
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("pairing_id", id);
        out.put("expires_in", (long) PAIR_CODE_TTL);
        return out;
    }

    synchronized String completePairing(String origin, String id, String code) {
        Object[] p = pending.get(id);
        long now = System.currentTimeMillis();
        if (p == null || !p[1].equals(origin) || (Long) p[2] < now) {
            pending.remove(id);
            return null;
        }
        p[3] = (Integer) p[3] + 1;
        if ((Integer) p[3] > PAIR_MAX_ATTEMPTS) {
            pending.remove(id);
            return null;
        }
        if (code.length() != 6 || !code.matches("[0-9]{6}")
            || !MessageDigest.isEqual(((String) p[0]).getBytes(StandardCharsets.US_ASCII), code.getBytes(StandardCharsets.US_ASCII))) {
            return null;
        }
        pending.remove(id);
        sessions.values().removeIf(s -> (Long) s[1] <= now);
        if (sessions.size() >= MAX_ACTIVE_SESSIONS) return null;
        String token = tokenUrlsafe(32);
        sessions.put(hex(sha(token)), new Object[] {origin, now + SESSION_TTL * 1000L});
        return token;
    }

    /** Port of service.generation_timeouts (seconds). */
    static double[] timeouts(Double tps, int maxTokens) {
        double t = tps != null && tps > 0 ? tps : 2.0;
        return new double[] {Math.min(Math.max(20.0, 200.0 / t), 300.0), Math.min(Math.max(15.0, 20.0 / t), 120.0),
            Math.min(Math.max(60.0, 1.5 * maxTokens / t + 30.0), 1800.0)};
    }

    // --- one connection, one request ----------------------------------------------------------
    private final class Conn implements Runnable {
        private final Socket s;
        private OutputStream out;
        private String origin; // canonical, or null

        Conn(Socket s) {
            this.s = s;
        }

        void reject() {
            try {
                s.close();
            } catch (IOException ignored) {
                // over capacity: drop
            }
        }

        @Override
        public void run() {
            MaintenanceGate.Lease lease = maintenance == null ? null : maintenance.tryWork();
            if (maintenance != null && lease == null) {
                reject();
                return;
            }
            try {
                s.setSoTimeout(30_000);
                out = s.getOutputStream();
                handle(s.getInputStream());
            } catch (IOException ignored) {
                // client went away
            } finally {
                reject();
                if (lease != null) lease.close();
            }
        }

        private void handle(InputStream in) throws IOException {
            ByteArrayOutputStream head = new ByteArrayOutputStream();
            int matched = 0;
            while (matched < 4) {
                int c = in.read();
                if (c < 0) return;
                head.write(c);
                if (head.size() > MAX_HEADER_BYTES) { send(431, err("headers too large", "invalid_request"), null); return; }
                matched = (c == "\r\n\r\n".charAt(matched)) ? matched + 1 : (c == '\r' ? 1 : 0);
            }
            String[] lines = head.toString("ISO-8859-1").split("\r\n");
            String[] reqLine = lines[0].split(" ");
            if (reqLine.length != 3 || !reqLine[2].startsWith("HTTP/1.")) { send(400, err("bad request", "invalid_request"), null); return; }
            String method = reqLine[0];
            String path = reqLine[1];
            Map<String, List<String>> h = new HashMap<>();
            for (int i = 1; i < lines.length; i++) {
                int colon = lines[i].indexOf(':');
                if (colon <= 0) continue;
                h.computeIfAbsent(lines[i].substring(0, colon).trim().toLowerCase(Locale.ROOT), k -> new ArrayList<>())
                    .add(lines[i].substring(colon + 1).trim());
            }
            String host = first(h, "host");
            int port = port();
            if (!("127.0.0.1:" + port).equals(host) && !("localhost:" + port).equals(host)) {
                send(421, err("host not allowed", "host_not_allowed"), null);
                return;
            }
            String rawOrigin = first(h, "origin");
            if (rawOrigin != null) {
                origin = allowed.get(rawOrigin);
                if (origin == null) { send(403, err("origin not allowed", "origin_not_allowed"), null); return; }
            }
            String auth = first(h, "authorization");
            String token = auth != null && auth.startsWith("Bearer ") ? auth.substring(7).trim() : null;
            switch (method) {
                case "OPTIONS": preflight(h); return;
                case "GET": get(path, token); return;
                case "DELETE": delete(path, token); return;
                case "POST": post(path, token, h, in); return;
                default: send(405, err("method not allowed", "not_found"), null);
            }
        }

        private void preflight(Map<String, List<String>> h) throws IOException {
            Map<String, String> extra = new LinkedHashMap<>();
            if (origin != null) {
                extra.put("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS");
                extra.put("Access-Control-Allow-Headers", "Authorization, Content-Type");
                extra.put("Access-Control-Max-Age", "600");
                if ("true".equalsIgnoreCase(first(h, "access-control-request-private-network"))) {
                    extra.put("Access-Control-Allow-Private-Network", "true");
                }
            }
            head(204, 0, extra);
        }

        private void get(String path, String token) throws IOException {
            if (path.equals("/aetherion/v1/status")) {
                rt.detectCrash();
                boolean live = rt.healthy();
                boolean accepted = rt.accepted();
                String st = rt.idle() ? "idle" : live && accepted ? "ready" : live ? "live" : "offline";
                Map<String, Object> d = new LinkedHashMap<>();
                d.put("service", "aetherion-gateway");
                d.put("protocol", PROTOCOL);
                d.put("version", VERSION);
                d.put("state", st);
                d.put("health", live);
                d.put("accepted", accepted);
                d.put("edition", rt.edition());
                d.put("authorized", authorized(token, origin));
                d.put("pairing", "code-confirmation");
                d.put("recovered_crashes", (long) rt.crashes());
                send(200, d, null);
                return;
            }
            proxy("GET", path, token, null);
        }

        private void delete(String path, String token) throws IOException {
            if (!path.equals("/aetherion/v1/pair")) { send(404, err("not found", "not_found"), null); return; }
            if (!revoke(token, origin)) { send(401, err("unauthorized", "unauthorized"), null); return; }
            head(204, 0, null);
        }

        private void post(String path, String token, Map<String, List<String>> h, InputStream in) throws IOException {
            Map<String, Object> body;
            try {
                body = readBody(h, in);
            } catch (IllegalArgumentException | IOException e) {
                send(400, err("invalid request body", "invalid_request"), null);
                return;
            }
            if (path.equals("/aetherion/v1/pair/start")) {
                if (origin == null) { send(400, err("pairing is for browser origins", "origin_required"), null); return; }
                Map<String, Object> p = startPairing(origin);
                if (p == null) {
                    Map<String, String> retry = new LinkedHashMap<>();
                    retry.put("Retry-After", String.valueOf(PAIR_REQUEST_INTERVAL));
                    send(429, err("pairing temporarily limited", "pairing_rate_limited"), retry);
                    return;
                }
                send(200, p, null);
                return;
            }
            if (path.equals("/aetherion/v1/pair/complete")) {
                String tok = completePairing(origin == null ? "" : origin, String.valueOf(body.getOrDefault("pairing_id", "")),
                    String.valueOf(body.getOrDefault("code", "")));
                if (tok == null) { send(403, err("pairing failed", "pairing_failed"), null); return; }
                Map<String, Object> d = new LinkedHashMap<>();
                d.put("token", tok);
                d.put("expires_in", (long) SESSION_TTL);
                send(200, d, null);
                return;
            }
            proxy("POST", path, token, body);
        }

        private Map<String, Object> readBody(Map<String, List<String>> h, InputStream in) throws IOException {
            List<String> lengths = h.get("content-length");
            if (h.containsKey("transfer-encoding") || lengths == null || lengths.size() != 1) {
                throw new IllegalArgumentException("exactly one Content-Length is required");
            }
            String v = lengths.get(0);
            if (!v.matches("[0-9]{1,10}")) throw new IllegalArgumentException("invalid Content-Length");
            long n = Long.parseLong(v);
            if (n > MAX_BODY) throw new IllegalArgumentException("body too large");
            byte[] raw = new byte[(int) n];
            int got = 0;
            while (got < n) {
                int k = in.read(raw, got, (int) n - got);
                if (k < 0) throw new IllegalArgumentException("incomplete body");
                got += k;
            }
            Object doc = Json.parse(n == 0 ? "{}" : new String(raw, StandardCharsets.UTF_8));
            if (!(doc instanceof Map)) throw new IllegalArgumentException("JSON object required");
            return Json.object(doc);
        }

        private void proxy(String method, String path, String token, Map<String, Object> body) throws IOException {
            boolean proxied = ("GET".equals(method) && path.equals("/v1/models"))
                || ("POST".equals(method) && path.equals("/v1/chat/completions"));
            if (!proxied) { send(404, err("not found", "not_found"), null); return; }
            if (!authorized(token, origin)) {
                Map<String, String> www = new LinkedHashMap<>();
                www.put("WWW-Authenticate", "Bearer");
                send(401, err("unauthorized", "unauthorized"), www);
                return;
            }
            int maxTokens = maxTokensCap;
            boolean stream = false;
            byte[] payload = null;
            if (body != null) {
                Object req = body.containsKey("max_tokens") ? body.get("max_tokens")
                    : body.containsKey("max_completion_tokens") ? body.get("max_completion_tokens") : (long) maxTokensCap;
                Object st = body.containsKey("stream") ? body.get("stream") : Boolean.FALSE;
                if (!(req instanceof Long) || (Long) req <= 0 || !(st instanceof Boolean)) {
                    send(400, err("invalid generation options", "invalid_generation_options"), null);
                    return;
                }
                maxTokens = (int) Math.min((Long) req, maxTokensCap);
                body.put("max_tokens", (long) maxTokens);
                body.remove("max_completion_tokens");
                stream = (Boolean) st;
                payload = Json.write(body).getBytes(StandardCharsets.UTF_8);
            }
            String why = rt.acquire();
            if (why != null) {
                String code = why.contains("headroom") || why.contains("RAM") || why.contains("memory") ? "insufficient_resources" : "runtime_offline";
                send(503, err("aetherion runtime could not be loaded: " + why, code), null);
                return;
            }
            try {
                relay(method, path, payload, stream, maxTokens);
            } finally {
                rt.release();
            }
        }

        private void relay(String method, String path, byte[] payload, boolean stream, int maxTokens) throws IOException {
            double[] t = timeouts(rt.tokensPerSecond(), maxTokens);
            HttpURLConnection up = null;
            try {
                int status;
                try {
                    up = (HttpURLConnection) new URL("http://127.0.0.1:" + rt.upstreamPort() + path).openConnection();
                    up.setRequestMethod(method);
                    up.setInstanceFollowRedirects(false);
                    up.setConnectTimeout(5000);
                    up.setReadTimeout((int) (t[0] * 1000));
                    up.setRequestProperty("Authorization", "Bearer " + rt.upstreamKey());
                    if (payload != null) {
                        up.setDoOutput(true);
                        up.setRequestProperty("Content-Type", "application/json");
                        up.setFixedLengthStreamingMode(payload.length);
                        try (OutputStream o = up.getOutputStream()) {
                            o.write(payload);
                        }
                    }
                    status = up.getResponseCode();
                } catch (IOException e) {
                    send(504, err("aetherion runtime did not respond in time", "runtime_timeout"), null);
                    return;
                }
                try (InputStream body = status >= 400 ? up.getErrorStream() : up.getInputStream()) {
                    if (!stream || status != 200) {
                        byte[] data = readAll(body, 16 << 20);
                        Map<String, String> ct = new LinkedHashMap<>();
                        ct.put("Content-Type", "application/json");
                        head(status, data.length, ct);
                        out.write(data);
                        out.flush();
                        return;
                    }
                    Map<String, String> ev = new LinkedHashMap<>();
                    ev.put("Content-Type", "text/event-stream");
                    head(200, -1, ev);
                    long deadline = System.nanoTime() + (long) (t[2] * 1e9);
                    boolean first = true;
                    byte[] buf = new byte[8192];
                    int n;
                    while (System.nanoTime() < deadline && (n = body.read(buf)) > 0) {
                        if (first) {
                            up.setReadTimeout((int) (t[1] * 1000)); // applies to later reads on Android/JDK sockets
                            first = false;
                        }
                        try {
                            out.write(buf, 0, n);
                            out.flush();
                        } catch (SocketException e) {
                            return; // browser cancelled: disconnecting upstream stops generation
                        }
                    }
                } catch (SocketTimeoutException e) {
                    // truncated: the client sees no [DONE] and reports an interrupted reply (SPEC §8.7)
                }
            } finally {
                if (up != null) up.disconnect();
            }
        }

        // --- responses ------------------------------------------------------------------------
        private void head(int status, long length, Map<String, String> extra) throws IOException {
            StringBuilder b = new StringBuilder("HTTP/1.1 ").append(status).append(' ').append(reason(status)).append("\r\n");
            b.append("Server: aetherion-gateway/").append(VERSION).append("\r\n");
            if (origin != null) b.append("Access-Control-Allow-Origin: ").append(origin).append("\r\nVary: Origin\r\n");
            if (extra != null) for (Map.Entry<String, String> e : extra.entrySet()) b.append(e.getKey()).append(": ").append(e.getValue()).append("\r\n");
            if (length >= 0) b.append("Content-Length: ").append(length).append("\r\n");
            b.append("Cache-Control: no-store\r\nX-Content-Type-Options: nosniff\r\nConnection: close\r\n\r\n");
            out.write(b.toString().getBytes(StandardCharsets.ISO_8859_1));
        }

        private void send(int status, Map<String, Object> payload, Map<String, String> extra) throws IOException {
            byte[] data = Json.write(payload).getBytes(StandardCharsets.UTF_8);
            Map<String, String> all = new LinkedHashMap<>();
            all.put("Content-Type", "application/json");
            if (extra != null) all.putAll(extra);
            head(status, data.length, all);
            out.write(data);
            out.flush();
        }
    }

    private static Map<String, Object> err(String msg, String code) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("error", msg);
        m.put("code", code);
        return m;
    }

    private static String first(Map<String, List<String>> h, String k) {
        List<String> v = h.get(k);
        return v == null || v.isEmpty() ? null : v.get(0);
    }

    private static byte[] readAll(InputStream in, int cap) throws IOException {
        ByteArrayOutputStream b = new ByteArrayOutputStream();
        if (in == null) return b.toByteArray();
        byte[] buf = new byte[8192];
        int n;
        while ((n = in.read(buf)) > 0) {
            if (b.size() + n > cap) throw new IOException("upstream response too large");
            b.write(buf, 0, n);
        }
        return b.toByteArray();
    }

    private static String reason(int s) {
        switch (s) {
            case 200: return "OK";
            case 204: return "No Content";
            case 400: return "Bad Request";
            case 401: return "Unauthorized";
            case 403: return "Forbidden";
            case 404: return "Not Found";
            case 405: return "Method Not Allowed";
            case 421: return "Misdirected Request";
            case 429: return "Too Many Requests";
            case 431: return "Request Header Fields Too Large";
            case 503: return "Service Unavailable";
            case 504: return "Gateway Timeout";
            default: return "Status";
        }
    }
}
