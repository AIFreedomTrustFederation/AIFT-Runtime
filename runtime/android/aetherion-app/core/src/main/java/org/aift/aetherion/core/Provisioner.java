package org.aift.aetherion.core;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;

/**
 * Verified model acquisition: resumable HTTPS download into {@code <sha256>.gguf.part}, size bound,
 * full SHA-256 verification, then an atomic rename. A file is never used unless its digest matches
 * the catalog. An existing verified file is reused without downloading.
 */
public final class Provisioner {
    public interface Progress {
        void update(long done, long total);
    }

    public interface Cancel {
        boolean cancelled();
    }

    public static final class Result {
        public final boolean ok, reused;
        public final String reason;
        public final File file;
        public final long downloadedBytes;

        Result(boolean ok, boolean reused, String reason, File file, long downloaded) {
            this.ok = ok;
            this.reused = reused;
            this.reason = reason;
            this.file = file;
            this.downloadedBytes = downloaded;
        }
    }

    static final long STORAGE_MARGIN = 64L * 1024 * 1024;
    private final boolean allowLoopbackHttpForTests;

    public Provisioner() {
        this(false);
    }

    /** Tests only: also accept plain http://127.0.0.1 URLs. */
    public Provisioner(boolean allowLoopbackHttpForTests) {
        this.allowLoopbackHttpForTests = allowLoopbackHttpForTests;
    }

    public Result provision(Model m, String url, File dir, Progress progress, Cancel cancel) {
        File target = new File(dir, m.sha256 + ".gguf");
        File part = new File(dir, m.sha256 + ".gguf.part");
        try {
            if (!dir.isDirectory() && !dir.mkdirs()) return fail("cannot create " + dir);
            if (target.isFile() && target.length() == m.size && m.sha256.equals(sha256(target))) {
                return new Result(true, true, "already present and verified", target, 0);
            }
            if (target.exists() && !target.delete()) return fail("cannot replace unverified " + target);
            if (!acceptable(url)) return fail("refusing non-HTTPS model URL");
            long have = part.isFile() ? part.length() : 0;
            if (have > m.size) {
                part.delete();
                have = 0;
            }
            if (dir.getUsableSpace() < (m.size - have) + STORAGE_MARGIN) {
                return fail("not enough free storage: need " + ((m.size - have + STORAGE_MARGIN) >> 20) + " MiB");
            }
            long downloaded = download(url, part, have, m.size, progress, cancel);
            if (cancel != null && cancel.cancelled()) return fail("cancelled; partial download kept for resume");
            if (part.length() != m.size) return fail("size mismatch: got " + part.length() + " of " + m.size + " bytes");
            String digest = sha256(part);
            if (!m.sha256.equals(digest)) {
                part.delete();
                return fail("SHA-256 mismatch (" + digest + "); download discarded");
            }
            if (!part.renameTo(target)) return fail("cannot move verified file into place");
            return new Result(true, false, "downloaded and verified", target, downloaded);
        } catch (IOException e) {
            return fail("download failed: " + e.getMessage() + " (partial data kept for resume)");
        }
    }

    private boolean acceptable(String url) {
        return url.startsWith("https://") || (allowLoopbackHttpForTests && url.startsWith("http://127.0.0.1:"));
    }

    private long download(String url, File part, long have, long size, Progress p, Cancel cancel) throws IOException {
        HttpURLConnection c = (HttpURLConnection) new URL(url).openConnection();
        c.setConnectTimeout(30_000);
        c.setReadTimeout(60_000);
        c.setInstanceFollowRedirects(true); // HttpURLConnection never follows https -> http
        c.setRequestProperty("User-Agent", "Aetherion-Android");
        if (have > 0) c.setRequestProperty("Range", "bytes=" + have + "-");
        int code = c.getResponseCode();
        boolean append = have > 0 && code == 206;
        if (code != 200 && code != 206) throw new IOException("HTTP " + code);
        if (!append) have = 0; // server ignored the range: start over
        if (!acceptable(c.getURL().toString())) throw new IOException("redirected to a non-HTTPS URL");
        long done = have, written = 0;
        try (InputStream in = c.getInputStream(); OutputStream out = new FileOutputStream(part, append)) {
            byte[] buf = new byte[1 << 16];
            int n;
            while ((n = in.read(buf)) > 0) {
                if (cancel != null && cancel.cancelled()) break;
                if (done + n > size) throw new IOException("server sent more than the expected " + size + " bytes");
                out.write(buf, 0, n);
                done += n;
                written += n;
                if (p != null) p.update(done, size);
            }
        } finally {
            c.disconnect();
        }
        return written;
    }

    public static String sha256(File f) throws IOException {
        MessageDigest md;
        try {
            md = MessageDigest.getInstance("SHA-256");
        } catch (NoSuchAlgorithmException e) {
            throw new IOException(e);
        }
        try (InputStream in = new FileInputStream(f)) {
            byte[] buf = new byte[1 << 16];
            int n;
            while ((n = in.read(buf)) > 0) md.update(buf, 0, n);
        }
        StringBuilder b = new StringBuilder();
        for (byte x : md.digest()) b.append(String.format("%02x", x));
        return b.toString();
    }

    private static Result fail(String why) {
        return new Result(false, false, why, null, 0);
    }
}
