package org.aift.aetherion.core;

import java.io.File;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;

/**
 * Runs the Android app's gateway stack (Gateway + SupervisedRuntime + Supervisor) on a plain JVM
 * over the fake llama-server, so the Universal Desktop's own browser acceptance suite can be
 * pointed at it (run-desktop-interop.sh). Test harness only.
 *
 * Usage: GatewayInterop <fake_llama_server.py> <gateway-port> <code-file> <idle-ms> <origin>...
 */
public final class GatewayInterop {
    public static void main(String[] a) throws Exception {
        File fake = new File(a[0]);
        int port = Integer.parseInt(a[1]);
        File codeFile = new File(a[2]);
        long idleMs = Long.parseLong(a[3]);
        List<String> origins = new ArrayList<>(Arrays.asList(a).subList(4, a.length));
        File dir = Files.createTempDirectory("aetherion-interop").toFile();
        File model = new File(dir, "m.gguf");
        Files.write(model.toPath(), new byte[] {1});
        int upstream;
        try (java.net.ServerSocket s = new java.net.ServerSocket(0)) {
            upstream = s.getLocalPort();
        }
        Supervisor sup = new Supervisor(new Supervisor.Config(Arrays.asList("python3", fake.getAbsolutePath()), model,
            upstream, new File(dir, "run/key"), 512, 2, new File(dir, "logs/llama.log")));
        SupervisedRuntime rt = new SupervisedRuntime(sup, null, "community", 20_000);
        String owner = "interop-owner-token-0123456789abcdefghijkl";
        Gateway gw = new Gateway(port, origins, owner, rt, (origin, code, ttl) -> {
            try {
                Files.write(codeFile.toPath(), code.getBytes(StandardCharsets.US_ASCII));
            } catch (java.io.IOException e) {
                throw new RuntimeException(e);
            }
        }, 1024);
        String why = rt.ensureLoaded(); // the app's Start: the desktop then finds it Ready
        if (why != null) throw new IllegalStateException(why);
        gw.start();
        System.out.println("{\"event\":\"serving\",\"gateway\":\"http://127.0.0.1:" + gw.port() + "\",\"implementation\":\"android-java\"}");
        Runtime.getRuntime().addShutdownHook(new Thread(() -> { gw.stop(); sup.unload("interop end"); }));
        while (true) {
            Thread.sleep(500);
            rt.detectCrash();
            // Like the website's emulator: the idle countdown starts once the desktop has used the model.
            if (idleMs > 0 && rt.served() > 0) rt.maybeUnload(idleMs, System.currentTimeMillis());
        }
    }
}
