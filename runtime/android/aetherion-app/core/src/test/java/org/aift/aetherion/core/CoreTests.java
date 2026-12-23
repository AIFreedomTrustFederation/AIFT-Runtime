package org.aift.aetherion.core;

import com.sun.net.httpserver.HttpServer;
import java.io.File;
import java.io.IOException;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Map;
import java.util.Random;

/**
 * Dependency-free tests for the Android app's platform-independent core (plain JVM, no JUnit).
 * Usage: java CoreTests <catalog.json> <parity-vectors.json> <fake_llama_server.py>
 */
public final class CoreTests {
    private static int passed, failed;

    public static void main(String[] args) throws Exception {
        String catalogJson = read(new File(args[0]));
        String vectorsJson = read(new File(args[1]));
        File fakeServer = new File(args[2]);
        File contract = new File(args[3]);
        run("json strictness", CoreTests::json);
        run("catalog parses the real bundled manifest", () -> catalog(catalogJson));
        run("admission + choice parity with the Python engine", () -> parity(catalogJson, vectorsJson));
        run("application id rules", CoreTests::appId);
        run("runtime state transitions", CoreTests::states);
        run("spectral palette, lifecycle truth and readable ink", CoreTests::spectral);
        run("native chat request bounds and JSON fidelity", CoreTests::nativeChat);
        run("opt-in session context, order, bounds and clearing", CoreTests::sessionContext);
        run("native streaming: incremental UTF-8 pieces, timings, request ids", StreamTests::streaming);
        run("native cancellation: stalled upstream, other request unaffected, pre-cancel", StreamTests::cancellation);
        run("native stream bounds: stall, duration, reply bytes, line bytes, incomplete, HTTP", StreamTests::bounds);
        run("chat turn: exactly-once release, refusal, consent and clear respected", StreamTests::turns);
        run("expiry or Stop before a buffered [DONE] is never COMPLETED or recorded", StreamTests::expiryBeforeDone);
        run("Stop during slow admission: no generation, released exactly once", StreamTests::cancelDuringAdmission);
        run("prompt limit is known from the installed model before the runtime exists", () -> configuredPromptBudget(catalogJson));
        run("provisioning: verify, resume, reject, reuse", CoreTests::provisioning);
        run("supervisor: start, self-test, crash recovery, budget, busy port, unload", () -> supervisor(fakeServer));
        run("deferred startup schedule matches resources.readiness_delays", CoreTests::readiness);
        run("origin allowlist parsing (port of gateway.parse_origin)", CoreTests::origins);
        run("gateway meets the aetherion-gateway/1 contract (tests/gateway_contract.py)", () -> gatewayContract(fakeServer, contract));
        run("gateway lifecycle: idle reload on request, memory refusal, crash recovery", () -> gatewayLifecycle(fakeServer));
        run("gateway concurrency: cancel one request while another remains active (16 rounds)", CoreTests::gatewayConcurrentCancellation);
        System.out.println(passed + " passed, " + failed + " failed");
        System.exit(failed == 0 ? 0 : 1);
    }

    interface Body {
        void run() throws Exception;
    }

    static void run(String name, Body b) {
        try {
            b.run();
            passed++;
            System.out.println("PASS " + name);
        } catch (Throwable t) {
            failed++;
            System.out.println("FAIL " + name + ": " + t);
            t.printStackTrace(System.out);
        }
    }

    static void check(boolean ok, String what) {
        if (!ok) throw new AssertionError(what);
    }

    static void eq(Object want, Object got, String what) {
        if (want == null ? got != null : !want.equals(got)) throw new AssertionError(what + ": want " + want + ", got " + got);
    }

    static void rejects(Body b, String what) {
        try {
            b.run();
        } catch (Exception expected) {
            return;
        }
        throw new AssertionError("expected rejection: " + what);
    }

    static void nativeChat() {
        eq(256, NativeChat.promptBudget(512), "512 context budget");
        eq(1024, NativeChat.promptBudget(4096), "absolute prompt cap");
        String prompt = "hello \"world\"\n\\ é";
        Map<String, Object> req = Json.object(Json.parse(NativeChat.request(prompt, 512)));
        eq("aetherion", req.get("model"), "local alias");
        eq(false, req.get("stream"), "bounded non-stream response");
        eq(128L, req.get("max_tokens"), "output budget");
        List<Object> messages = Json.array(req.get("messages"));
        eq(1, messages.size(), "only current user turn");
        eq("user", Json.object(messages.get(0)).get("role"), "role");
        eq(prompt, Json.object(messages.get(0)).get("content"), "escaped content");
        rejects(() -> NativeChat.request(" ", 512), "empty");
        rejects(() -> NativeChat.request("é".repeat(129), 512), "UTF-8 bound");
        rejects(() -> NativeChat.request("hello", 16), "context too small");
    }

    static void sessionContext() {
        NativeChat.Session session = new NativeChat.Session();
        session.record("first", "answer one");
        session.record("second", "answer two");
        NativeChat.Plan off = session.plan("now", 512, false);
        eq(0, off.includedPairs, "no history without opt-in");
        eq(1, Json.array(Json.object(Json.parse(off.body)).get("messages")).size(), "single user message");
        NativeChat.Plan on = session.plan("now", 512, true);
        eq(2, on.includedPairs, "complete pairs selected");
        List<Object> msgs = Json.array(Json.object(Json.parse(on.body)).get("messages"));
        eq(5, msgs.size(), "two exchanges plus current message");
        eq("first", Json.object(msgs.get(0)).get("content"), "chronological first");
        eq("assistant", Json.object(msgs.get(1)).get("role"), "assistant role");
        eq("second", Json.object(msgs.get(2)).get("content"), "chronological second");
        eq("now", Json.object(msgs.get(4)).get("content"), "current user preserved");
        eq(0, session.plan("x".repeat(230), 512, true).includedPairs, "current prompt wins");
        session.record("incomplete", null);
        eq(2, session.size(), "failed result not saved");
        for (int i = 0; i < 20; i++) session.record("question " + i, "answer");
        eq(8, session.size(), "retention bound");
        session.record("oversized", "x".repeat(3000));
        eq(0, session.size(), "omit oversized pair without splicing old history");
        session.record("private", "reply");
        session.clear();
        eq(0, session.plan("now", 512, true).includedPairs, "clear removes context");
        // A reply generated while the owner pressed Clear must not re-enter the cleared session.
        NativeChat.Plan inFlight = session.plan("before clear", 512, true);
        session.clear();
        check(!session.record(inFlight, "before clear", "late reply"), "stale plan refused after clear");
        eq(0, session.size(), "clear during generation leaves the session empty");
        NativeChat.Plan fresh = session.plan("after clear", 512, true);
        check(session.record(fresh, "after clear", "reply"), "plan made after clear records");
        eq(1, session.size(), "fresh exchange kept");
        check(!session.record(null, "x", "y"), "no plan, no record");
    }

    static void spectral() {
        eq(9, SpectralPhase.values().length, "seven movements and two endpoints");
        int[] colors = SpectralPhase.crownToRoot();
        eq(0xFFFFFFFF, colors[0], "white crown");
        eq(0xFF000000, colors[8], "black origin");
        eq(0xFFB00020, colors[7], "deep red root");
        eq(0xFF00852C, colors[4], "green heart");
        eq(0xFF0047CC, colors[3], "blue expression");
        colors[0] = 0;
        eq(0xFFFFFFFF, SpectralPhase.crownToRoot()[0], "palette is not mutable global state");
        for (RuntimeState state : RuntimeState.values()) {
            SpectralPhase phase = SpectralPhase.forState(state);
            check(phase != null, "complete mapping: " + state);
            check(phase != SpectralPhase.WHITESHIFT && phase != SpectralPhase.INDIGO
                && phase != SpectralPhase.VIOLET, "no invented completion, recall or integration: " + state);
            eq(state == RuntimeState.ERROR || state == RuntimeState.DEGRADED
                || state == RuntimeState.RECOVERING || state == RuntimeState.OFFLINE,
                SpectralPhase.attention(state), "explicit attention: " + state);
        }
        eq(SpectralPhase.GREENSHIFT, SpectralPhase.forState(RuntimeState.READY), "ready");
        eq(SpectralPhase.BLUESHIFT, SpectralPhase.forState(RuntimeState.GENERATING), "generating");
        eq(SpectralPhase.BLACKSHIFT, SpectralPhase.forState(RuntimeState.IDLE), "resting");
        for (SpectralPhase phase : SpectralPhase.values()) {
            double ratio = (luminance(phase.ink) + .05) / (luminance(0xFF10131D) + .05);
            check(ratio >= 4.5, "normal text contrast for " + phase + ": " + ratio);
        }
    }

    static double luminance(int color) {
        double sum = 0;
        double[] weights = {.2126, .7152, .0722};
        for (int i = 0; i < 3; i++) {
            double v = ((color >> (16 - i * 8)) & 255) / 255.0;
            sum += weights[i] * (v <= .04045 ? v / 12.92 : Math.pow((v + .055) / 1.055, 2.4));
        }
        return sum;
    }

    static void json() {
        Map<String, Object> m = Json.object(Json.parse("{\"a\":[1,2.5,\"x\\u00e9\\n\"],\"b\":{\"c\":null,\"d\":true}}"));
        eq(1L, Json.array(m.get("a")).get(0), "long");
        eq(2.5, Json.array(m.get("a")).get(1), "double");
        eq("xé\n", Json.array(m.get("a")).get(2), "escapes");
        rejects(() -> Json.parse("{\"a\":1,\"a\":2}"), "duplicate key");
        rejects(() -> Json.parse("{} x"), "trailing data");
        rejects(() -> Json.parse("[01]"), "leading zero");
        rejects(() -> Json.parse("{\"a\":\"\u0001\"}"), "control char");
    }

    static void configuredPromptBudget(String text) {
        Catalog c = Catalog.parse(text);
        for (Model m : c.models) {
            for (long available : new long[]{0, 1024, 2048, 8192, 65536}) {
                Admission.Launch l = Admission.launch(m, new Admission.Device(true, "arm64", 8192, available, 20000));
                eq(l.context, Admission.androidContext(m), m.id + " context does not depend on memory (" + available + ")");
            }
            check(NativeChat.promptBudget(Admission.androidContext(m)) > 0, m.id + " has a usable prompt limit");
        }
    }

    static void catalog(String text) {
        Catalog c = Catalog.parse(text);
        Model q = c.byId("qwen2.5-0.5b-instruct-q4km");
        check(q != null, "0.5B model present");
        eq("74a4da8c9fdbcd15bd1f6d01d621410d31c6fc00986f5eb687824e7b93d7a9db", q.sha256, "pinned digest");
        eq(491400032L, q.size, "size");
        check(q.communityEligible() && q.urls.get(0).startsWith("https://"), "eligible, https");
        check(!c.byId("qwen2.5-3b-instruct-q4km-research").communityEligible(), "research model not Community");
        eq("qwen2.5-0.5b-instruct-q4km", c.communityDefaults.get("lightweight"), "lightweight default");
        rejects(() -> Catalog.parse(text.replace("\"https://huggingface.co/Qwen/Qwen2.5-0.5B", "\"http://huggingface.co/Qwen/Qwen2.5-0.5B")), "http URL");
        rejects(() -> Catalog.parse(text.replace("aift.aetherion.release-manifest.v1", "other")), "schema");
    }

    static void parity(String catalogText, String vectorsText) {
        Catalog c = Catalog.parse(catalogText);
        List<Object> vectors = Json.array(Json.object(Json.parse(vectorsText)).get("vectors"));
        check(vectors.size() > 100, "enough vectors");
        int compared = 0;
        for (Object o : vectors) {
            Map<String, Object> v = Json.object(o);
            boolean android = Boolean.TRUE.equals(v.get("android"));
            Admission.Device d = new Admission.Device(android, "arm64", Json.lng(v, "total_mib"), Json.lng(v, "available_mib"), Json.lng(v, "disk_mib"));
            String tag = (android ? "android" : "linux") + " total=" + d.totalMib + " avail=" + d.availableMib + " disk=" + d.freeDiskMib;
            eq(Json.str(v, "profile"), Admission.profile(d.totalMib), tag + " profile");
            Map<String, Object> models = Json.obj(v, "models");
            for (Model m : c.models) {
                Map<String, Object> want = Json.obj(models, m.id);
                Admission.Launch l = Admission.launch(m, d);
                eq(want.get("launch_allowed"), l.allowed, tag + " " + m.id + " launch_allowed");
                eq(Json.str(want, "launch_reason"), l.reason, tag + " " + m.id + " launch_reason");
                eq(Json.lng(want, "required_mib"), l.requiredMib, tag + " " + m.id + " required_mib");
                eq(Json.lng(want, "context").intValue(), l.context, tag + " " + m.id + " context");
                eq(Json.lng(want, "estimate_mib"), Admission.requiredMib(m, l.context, null), tag + " " + m.id + " estimate");
                eq(want.get("admit"), Admission.admit(m, l.context, d, null) == null, tag + " " + m.id + " admit");
                compared++;
            }
            Admission.Choice ch = Admission.choose(c, d);
            eq(Json.str(v, "chosen"), ch.model == null ? null : ch.model.id, tag + " chosen");
            eq(v.get("launch_admissible_now"), ch.launchAdmissibleNow, tag + " launch_admissible_now");
        }
        check(compared > 500, "model decisions compared: " + compared);
        // The floor itself, stated directly: 2047 MiB available never launches on Android.
        Model q = c.byId("qwen2.5-0.5b-instruct-q4km");
        check(!Admission.launch(q, new Admission.Device(true, "arm64", 5628, 2047, 20000)).allowed, "2048 MiB floor");
        check(Admission.launch(q, new Admission.Device(true, "arm64", 5628, 2048, 20000)).allowed, "floor is inclusive");
    }

    static void appId() {
        check(AppId.problems(AppId.PROPOSED).isEmpty(), "proposed id valid: " + AppId.problems(AppId.PROPOSED));
        check(AppId.problems("com.aifreedomtrust.aetherion").isEmpty(), "recommended migration id is valid");
        check(AppId.problems("com.aifreedomtrust.aetherion.test").isEmpty(), "its test id is valid");
        for (String bad : new String[] {"aetherion", "org.1aift.x", "org.aift.class", "org..x", "org.ai-ft.x", "org.aïft.x"}) {
            check(!AppId.problems(bad).isEmpty(), "should be invalid: " + bad);
        }
    }

    static void states() {
        check(!RuntimeState.IDLE.canMoveTo(RuntimeState.READY), "idle must load before ready");
        check(RuntimeState.IDLE.canMoveTo(RuntimeState.LOADING), "idle -> loading");
        check(RuntimeState.READY.canMoveTo(RuntimeState.RECOVERING), "ready -> recovering");
        check(!RuntimeState.IDLE.servesInference() && !RuntimeState.DEGRADED.servesInference(), "idle/degraded do not serve");
        check(RuntimeState.READY.servesInference(), "ready serves");
        eq(12, RuntimeState.values().length, "twelve distinct states");
    }

    // --- provisioning -------------------------------------------------------------------------
    static String hex(byte[] b) throws Exception {
        StringBuilder s = new StringBuilder();
        for (byte x : MessageDigest.getInstance("SHA-256").digest(b)) s.append(String.format("%02x", x));
        return s.toString();
    }

    static Model fixtureModel(byte[] data, String sha) {
        String json = "{\"id\":\"fixture\",\"sha256\":\"" + sha + "\",\"size\":" + data.length + ",\"profile\":\"lightweight\","
            + "\"context_default\":2048,\"min_hardware\":{\"ram_mib\":0,\"disk_mib\":1,\"arch\":[\"arm64\"]},"
            + "\"urls\":[\"https://example.invalid/m.gguf\"],\"record\":{\"edition\":\"community\",\"release_eligible\":true}}";
        return new Model(Json.object(Json.parse(json)));
    }

    static void provisioning() throws Exception {
        byte[] data = new byte[300_000];
        new Random(7).nextBytes(data);
        String sha = hex(data);
        final int[] mode = {0}; // 0 normal (supports Range), 1 corrupt, 2 oversize, 3 drop after 100 KB
        HttpServer srv = HttpServer.create(new InetSocketAddress(InetAddress.getByName("127.0.0.1"), 0), 0);
        srv.createContext("/m.gguf", ex -> {
            byte[] body = data;
            if (mode[0] == 1) { body = data.clone(); body[1000] ^= 1; }
            if (mode[0] == 2) body = Arrays.copyOf(data, data.length + 10);
            int from = 0;
            String range = ex.getRequestHeaders().getFirst("Range");
            if (range != null && mode[0] == 0) from = Integer.parseInt(range.replaceAll("bytes=(\\d+)-", "$1"));
            int len = mode[0] == 3 ? 100_000 : body.length - from;
            ex.sendResponseHeaders(from > 0 ? 206 : 200, len);
            try (OutputStream o = ex.getResponseBody()) {
                o.write(body, from, len);
            }
        });
        srv.start();
        String url = "http://127.0.0.1:" + srv.getAddress().getPort() + "/m.gguf";
        File dir = Files.createTempDirectory("prov").toFile();
        try {
            Model m = fixtureModel(data, sha);
            Provisioner p = new Provisioner(true);
            check(!new Provisioner().provision(m, url, dir, null, null).ok, "plain http refused outside tests");

            mode[0] = 3; // interrupted transfer leaves a resumable partial file
            Provisioner.Result r = p.provision(m, url, dir, null, null);
            check(!r.ok && new File(dir, sha + ".gguf.part").length() == 100_000, "partial kept: " + r.reason);
            mode[0] = 0;
            r = p.provision(m, url, dir, null, null);
            check(r.ok && !r.reused && r.downloadedBytes == data.length - 100_000, "resumed: " + r.reason + " " + r.downloadedBytes);
            eq(sha, Provisioner.sha256(r.file), "verified bytes");
            r = p.provision(m, url, dir, null, null);
            check(r.ok && r.reused && r.downloadedBytes == 0, "reused without download");

            File dir2 = Files.createTempDirectory("prov2").toFile();
            mode[0] = 1;
            r = p.provision(m, url, dir2, null, null);
            check(!r.ok && r.reason.contains("SHA-256 mismatch") && dir2.listFiles().length == 0, "corrupt discarded: " + r.reason);
            mode[0] = 2;
            r = p.provision(m, url, dir2, null, null);
            check(!r.ok && r.reason.contains("more than"), "oversize refused: " + r.reason);
            check(!new File(dir2, sha + ".gguf").exists(), "nothing unverified in place");
        } finally {
            srv.stop(0);
        }
    }

    // --- supervisor ---------------------------------------------------------------------------
    static int freePort() throws IOException {
        try (ServerSocket s = new ServerSocket(0, 1, InetAddress.getByName("127.0.0.1"))) {
            return s.getLocalPort();
        }
    }

    static void supervisor(File fake) throws Exception {
        File dir = Files.createTempDirectory("sup").toFile();
        File model = new File(dir, "m.gguf");
        Files.write(model.toPath(), new byte[] {1, 2, 3});
        int port = freePort();
        List<String> launcher = new ArrayList<>(Arrays.asList("python3", fake.getAbsolutePath()));
        Supervisor s = new Supervisor(new Supervisor.Config(launcher, model, port, new File(dir, "run/key"), 512, 2,
            new File(dir, "logs/llama.log")));
        check(s.command().containsAll(Arrays.asList("--host", "127.0.0.1", "--ctx-size", "512", "--threads", "2", "--api-key-file")), "argv");
        try {
            check(s.start(20_000), "started: " + s.reason());
            eq(RuntimeState.READY, s.state(), "ready");
            Supervisor.SelfTest t = s.selfTest(10_000);
            check(t.passed && t.tokensPerSecond != null && t.tokensPerSecond == 25.0, "self-test " + t.error);
            SupervisedRuntime chat = new SupervisedRuntime(s, () -> null, "community", 20_000);
            eq(null, chat.acquire(), "native chat acquires admitted runtime");
            try {
                Supervisor.SelfTest answer = s.chat("Hello from the native chat");
                check(answer.passed && answer.text.contains("Fake reply"), "fixture response: " + answer.error);
                NativeChat.Session session = new NativeChat.Session();
                session.record("hello", answer.text);
                NativeChat.Plan plan = s.planChat(session, "continue", true);
                eq(1, plan.includedPairs, "fixture turn carries previous complete exchange");
                Supervisor.SelfTest followUp = s.chat(plan);
                check(followUp.passed, "multi-turn fixture response: " + followUp.error);
                NativeStream.Result streamed = s.chatStream(plan, new NativeStream.Request(), x -> {}, NativeStream.Limits.CHAT);
                check(streamed.completed() && streamed.text.contains("Fake reply"), "streamed fixture response: " + streamed.error);
                check(!s.chat("é".repeat(129)).passed, "oversized request refused");
                check(!chat.maybeUnload(0, System.currentTimeMillis()), "active chat blocks idle unload");
            } finally {
                chat.release();
            }
            eq(0, chat.inflight(), "native request released");
            String key = new String(Files.readAllBytes(new File(dir, "run/key").toPath()), StandardCharsets.UTF_8);
            check(key.matches("[0-9a-f]{64}"), "random key");
            check(Loopback.call(port, "GET", "/v1/models", null, null, 3000).status == 401, "runtime requires the key");

            for (int crash = 1; crash <= Supervisor.MAX_RESTARTS; crash++) {
                kill(s.ownedPid());
                check(waitCrash(s), "crash " + crash + " detected");
                eq(RuntimeState.READY, s.state(), "recovered after crash " + crash + ": " + s.reason());
            }
            kill(s.ownedPid());
            check(waitCrash(s), "fourth crash detected");
            eq(RuntimeState.DEGRADED, s.state(), "restart budget exhausted");
            check(s.reason().contains("paused"), s.reason());
            eq(Supervisor.MAX_RESTARTS + 1, s.crashes(), "crash count");
        } finally {
            s.unload("test end");
        }
        eq(RuntimeState.IDLE, s.state(), "unloaded");
        check(Loopback.portFree(port), "port released");

        try (ServerSocket squatter = new ServerSocket(port, 1, InetAddress.getByName("127.0.0.1"))) {
            Supervisor s2 = new Supervisor(new Supervisor.Config(launcher, model, port, new File(dir, "run/key"), 512, 2,
                new File(dir, "logs/llama.log")));
            check(!s2.start(5_000), "busy port refused");
            eq(RuntimeState.DEGRADED, s2.state(), "degraded on busy port");
            check(!squatter.isClosed(), "the other listener was not touched");
        }
    }

    /** The JVM notices a killed child asynchronously; poll as the service's periodic tick does. */
    static boolean waitCrash(Supervisor s) throws InterruptedException {
        for (int i = 0; i < 100; i++) {
            if (s.checkCrash(20_000)) return true;
            Thread.sleep(50);
        }
        return false;
    }

    static void kill(long pid) throws Exception {
        check(pid > 0, "owned pid known");
        ProcessHandle.of(pid).ifPresent(ProcessHandle::destroyForcibly);
        for (int i = 0; i < 50 && ProcessHandle.of(pid).map(ProcessHandle::isAlive).orElse(false); i++) Thread.sleep(100);
    }

    static void readiness() {
        Readiness r = new Readiness(0, 60_000);
        List<Long> got = new ArrayList<>();
        long t = 0;
        long d;
        while ((d = r.nextDelaySeconds(t)) >= 0) {
            got.add(d);
            t += d * 1000;
        }
        eq(Arrays.asList(5L, 8L, 13L, 21L, 13L), got, "same bounded schedule as the Python harness test");
        Readiness long_ = new Readiness(0, 3_600_000);
        List<Long> first = new ArrayList<>();
        for (int i = 0; i < 9; i++) first.add(long_.nextDelaySeconds(0));
        eq(Arrays.asList(5L, 8L, 13L, 21L, 34L, 55L, 60L, 60L, 60L), first, "Fibonacci then 60 s");
        check(Readiness.isResourceRefusal("insufficient memory headroom: need 2048"), "memory retried");
        check(Readiness.isResourceRefusal("device is too hot to load the model"), "thermal retried");
        check(!Readiness.isResourceRefusal("installed model failed SHA-256 verification"), "integrity not retried");
    }

    static void origins() {
        eq("https://aifreedomtrust.com", Origins.parse("https://aifreedomtrust.com"), "plain https");
        eq("http://127.0.0.1:4179", Origins.parse("http://127.0.0.1:4179"), "loopback dev");
        for (String bad : new String[] {"*", "https://*.example.com", "https://Example.com", "https://a.com/", "http://a.com",
            "https://a.com:0", "https://u@a.com", " https://a.com", "https://a.com?x", "https://bücher.de", "https://a.com:99999"}) {
            rejects(() -> Origins.parse(bad), bad);
        }
    }

    static final class Rig implements AutoCloseable {
        final File dir, codeFile;
        final Supervisor sup;
        final SupervisedRuntime rt;
        final Gateway gw;
        final String owner = "owner-token-for-tests-0123456789abcdef";
        volatile String admitReason;

        Rig(File fake) throws Exception {
            dir = Files.createTempDirectory("gw").toFile();
            codeFile = new File(dir, "code");
            File model = new File(dir, "m.gguf");
            Files.write(model.toPath(), new byte[] {1});
            sup = new Supervisor(new Supervisor.Config(new ArrayList<>(Arrays.asList("python3", fake.getAbsolutePath())), model,
                freePort(), new File(dir, "run/key"), 512, 2, new File(dir, "logs/llama.log")));
            rt = new SupervisedRuntime(sup, () -> admitReason, "community", 20_000);
            gw = new Gateway(0, Arrays.asList("https://aifreedomtrust.com", "https://www.aifreedomtrust.com"), owner, rt,
                (origin, code, ttl) -> {
                    try {
                        Files.write(codeFile.toPath(), code.getBytes(StandardCharsets.US_ASCII));
                    } catch (IOException e) {
                        throw new RuntimeException(e);
                    }
                }, 1024);
            gw.start();
        }

        String req(String method, String path, String origin, String token, String body) throws IOException {
            try (java.net.Socket s = new java.net.Socket(InetAddress.getByName("127.0.0.1"), gw.port())) {
                s.setSoTimeout(60_000);
                byte[] data = body == null ? new byte[0] : body.getBytes(StandardCharsets.UTF_8);
                StringBuilder h = new StringBuilder(method + " " + path + " HTTP/1.1\r\nHost: 127.0.0.1:" + gw.port() + "\r\n");
                if (origin != null) h.append("Origin: ").append(origin).append("\r\n");
                if (token != null) h.append("Authorization: Bearer ").append(token).append("\r\n");
                if (body != null || method.equals("POST")) h.append("Content-Type: application/json\r\nContent-Length: ").append(data.length).append("\r\n");
                h.append("\r\n");
                OutputStream o = s.getOutputStream();
                o.write(h.toString().getBytes(StandardCharsets.ISO_8859_1));
                o.write(data);
                o.flush();
                return new String(s.getInputStream().readAllBytes(), StandardCharsets.UTF_8);
            }
        }

        @Override
        public void close() {
            gw.stop();
            sup.unload("test end");
        }
    }

    static void gatewayContract(File fake, File contract) throws Exception {
        try (Rig r = new Rig(fake)) {
            check(r.rt.ensureLoaded() == null, "runtime loaded: " + r.sup.reason());
            Process p = new ProcessBuilder("python3", contract.getAbsolutePath(), "--port", String.valueOf(r.gw.port()),
                "--code-file", r.codeFile.getAbsolutePath(), "--owner-token", r.owner).inheritIO().start();
            check(p.waitFor(300, java.util.concurrent.TimeUnit.SECONDS), "contract finished");
            eq(0, p.exitValue(), "contract exit code");
            check(r.rt.awaitNoInflight(5000), "cancelled stream did not release within 5 s");
            eq(0, r.rt.inflight(), "no request left in flight");
        }
    }

    static void gatewayLifecycle(File fake) throws Exception {
        try (Rig r = new Rig(fake)) {
            String chat = "{\"messages\":[{\"role\":\"user\",\"content\":\"Say hi\"}],\"max_tokens\":8}";
            check(r.req("GET", "/aetherion/v1/status", null, null, null).contains("\"state\":\"idle\""), "idle before first load");
            String rep = r.req("POST", "/v1/chat/completions", null, r.owner, chat);
            check(rep.startsWith("HTTP/1.1 200") && rep.contains("choices"), "first request loads the model: " + rep);
            check(r.req("GET", "/aetherion/v1/status", null, null, null).contains("\"state\":\"ready\""), "ready after load");

            check(r.rt.maybeUnload(0, System.currentTimeMillis() + 1), "idle unload");
            check(r.req("GET", "/aetherion/v1/status", null, null, null).contains("\"state\":\"idle\""), "idle after unload");
            check(Loopback.portFree(r.sup.port()), "model process ended on unload");
            r.admitReason = "insufficient memory headroom: need ~1200 MiB, available 900 MiB minus reserve 281";
            rep = r.req("POST", "/v1/chat/completions", null, r.owner, chat);
            check(rep.startsWith("HTTP/1.1 503") && rep.contains("insufficient_resources"), "memory refusal: " + rep);
            check(r.req("GET", "/aetherion/v1/status", null, null, null).contains("\"state\":\"idle\""), "still idle, nothing started");
            r.admitReason = null;
            rep = r.req("POST", "/v1/chat/completions", null, r.owner, chat);
            check(rep.startsWith("HTTP/1.1 200"), "reload once memory is available: " + rep);

            kill(r.sup.ownedPid());
            for (int i = 0; i < 100 && r.sup.healthyNow(); i++) Thread.sleep(50); // JVM reaps the child asynchronously
            String st = r.req("GET", "/aetherion/v1/status", null, null, null);
            check(st.contains("\"recovered_crashes\":1") && st.contains("\"state\":\"ready\""), "crash recovered and reported: " + st);
            rep = r.req("POST", "/v1/chat/completions", null, r.owner, chat);
            check(rep.startsWith("HTTP/1.1 200"), "serving after crash recovery");
            check(r.req("GET", "/v1/models", "https://aifreedomtrust.com", null, null).startsWith("HTTP/1.1 401"), "browser without token: 401");
            check(r.rt.retire("service stopped"), "retirement confirms the child stopped");
            check(Loopback.portFree(r.sup.port()), "retirement released the owned runtime's port");
            eq("runtime is stopping", r.rt.acquire(), "late gateway request cannot restart a retired runtime");
            r.rt.detectCrash();
            check(Loopback.portFree(r.sup.port()), "retired runtime is not restarted by health checks");
        }
    }


    // A controlled upstream makes cancellation overlap another request without using sleeps.
    static void gatewayConcurrentCancellation() throws Exception {
        for (int round = 0; round < 16; round++) {
            java.util.concurrent.CountDownLatch continueStream = new java.util.concurrent.CountDownLatch(1);
            java.util.concurrent.CountDownLatch modelsEntered = new java.util.concurrent.CountDownLatch(1);
            java.util.concurrent.CountDownLatch continueModels = new java.util.concurrent.CountDownLatch(1);
            java.util.concurrent.atomic.AtomicInteger active = new java.util.concurrent.atomic.AtomicInteger();
            java.util.concurrent.Semaphore released = new java.util.concurrent.Semaphore(0);
            java.util.concurrent.ExecutorService workers = java.util.concurrent.Executors.newFixedThreadPool(2);
            HttpServer upstream = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
            upstream.setExecutor(workers);
            upstream.createContext("/v1/chat/completions", exchange -> {
                try {
                    exchange.getRequestBody().readAllBytes();
                    exchange.getResponseHeaders().set("Content-Type", "text/event-stream");
                    exchange.sendResponseHeaders(200, 0);
                    OutputStream out = exchange.getResponseBody();
                    out.write("data: first\n\n".getBytes(StandardCharsets.US_ASCII));
                    out.flush();
                    if (!awaitLatch(continueStream)) return;
                    // The reset client cannot consume these writes. The gateway must unwind.
                    byte[] payload = new byte[65536];
                    for (int i = 0; i < 32; i++) { out.write(payload); out.flush(); }
                } finally {
                    exchange.close();
                }
            });
            upstream.createContext("/v1/models", exchange -> {
                try {
                    modelsEntered.countDown();
                    if (!awaitLatch(continueModels)) return;
                    byte[] body = "{\"data\":[]}".getBytes(StandardCharsets.US_ASCII);
                    exchange.sendResponseHeaders(200, body.length);
                    exchange.getResponseBody().write(body);
                } finally {
                    exchange.close();
                }
            });
            upstream.start();
            Gateway.Runtime runtime = new Gateway.Runtime() {
                public void detectCrash() {}
                public boolean idle() { return false; }
                public String acquire() { active.incrementAndGet(); return null; }
                public void release() { active.decrementAndGet(); released.release(); }
                public boolean healthy() { return true; }
                public boolean accepted() { return true; }
                public String edition() { return "test"; }
                public int crashes() { return 0; }
                public int upstreamPort() { return upstream.getAddress().getPort(); }
                public String upstreamKey() { return "fixture"; }
                public Double tokensPerSecond() { return 25.0; }
            };
            String owner = "concurrency-test-owner-token-0123456789";
            Gateway gw = new Gateway(0, java.util.Collections.emptyList(), owner, runtime, null, 1024);
            try {
                gw.start();
                try (java.net.Socket stream = gatewaySocket(gw.port(), owner, "POST", "/v1/chat/completions", "{\"stream\":true}");
                     java.net.Socket models = gatewaySocket(gw.port(), owner, "GET", "/v1/models", null)) {
                    java.io.BufferedReader lines = new java.io.BufferedReader(new java.io.InputStreamReader(stream.getInputStream(), StandardCharsets.US_ASCII));
                    String line;
                    do { line = lines.readLine(); } while (line != null && !line.equals("data: first"));
                    eq("data: first", line, "first stream event");
                    check(awaitLatch(modelsEntered), "other request entered upstream");
                    eq(2, active.get(), "two acquired requests");
                    stream.setSoLinger(true, 0); // deterministic TCP reset, not a timing assumption
                    resetSocket(stream);
                    continueStream.countDown();
                    check(released.tryAcquire(10, java.util.concurrent.TimeUnit.SECONDS), "cancelled request released");
                    eq(1, active.get(), "other request still acquired");
                    continueModels.countDown();
                    String response = new String(models.getInputStream().readAllBytes(), StandardCharsets.US_ASCII);
                    check(response.startsWith("HTTP/1.1 200") && response.contains("{\"data\":[]}"), "other request completed");
                    check(released.tryAcquire(10, java.util.concurrent.TimeUnit.SECONDS), "second request released");
                    eq(0, active.get(), "no leaked or double-released requests");
                    eq(0, released.availablePermits(), "exactly two release calls");
                }
            } finally {
                continueStream.countDown();
                continueModels.countDown();
                gw.stop();
                upstream.stop(0);
                workers.shutdownNow();
            }
        }
    }

    static void resetSocket(java.net.Socket socket) throws IOException { socket.close(); }

    static boolean awaitLatch(java.util.concurrent.CountDownLatch latch) {
        try {
            return latch.await(10, java.util.concurrent.TimeUnit.SECONDS);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            return false;
        }
    }

    static java.net.Socket gatewaySocket(int port, String owner, String method, String path, String body) throws IOException {
        java.net.Socket socket = new java.net.Socket("127.0.0.1", port);
        try {
            socket.setSoTimeout(10_000);
            byte[] payload = body == null ? new byte[0] : body.getBytes(StandardCharsets.US_ASCII);
            String head = method + " " + path + " HTTP/1.1\r\nHost: 127.0.0.1:" + port
                + "\r\nAuthorization: Bearer " + owner + "\r\n"
                + (body == null ? "" : "Content-Type: application/json\r\nContent-Length: " + payload.length + "\r\n")
                + "\r\n";
            socket.getOutputStream().write(head.getBytes(StandardCharsets.US_ASCII));
            socket.getOutputStream().write(payload);
            socket.getOutputStream().flush();
            return socket;
        } catch (IOException e) {
            socket.close();
            throw e;
        }
    }

    static String read(File f) throws IOException {
        return new String(Files.readAllBytes(f.toPath()), StandardCharsets.UTF_8);
    }
}
