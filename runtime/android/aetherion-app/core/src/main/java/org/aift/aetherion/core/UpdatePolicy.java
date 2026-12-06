package org.aift.aetherion.core;

import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.security.KeyFactory;
import java.security.MessageDigest;
import java.security.PublicKey;
import java.security.Signature;
import java.security.spec.X509EncodedKeySpec;
import java.util.Base64;

/** Strict, signed stable-channel metadata. No URL supplied by the remote metadata is trusted. */
public final class UpdatePolicy {
    public static final int MAX_METADATA = 8192;
    public static final long MAX_APK = 512L * 1024 * 1024;
    public static final long MAX_LIFETIME = 7 * 24 * 60 * 60L;
    public final String packageName, sha256, signer, source;
    public final long version, size, expires;

    private UpdatePolicy(String pkg, long version, long size, String hash, String signer,
                         String source, long expires) {
        this.packageName = pkg;
        this.version = version;
        this.size = size;
        this.sha256 = hash;
        this.signer = signer;
        this.source = source;
        this.expires = expires;
    }

    // Envelope: nine canonical LF-terminated ASCII lines, followed by one base64 RSA signature line.
    // The signature covers all nine lines, including their final LF.
    public static UpdatePolicy parse(byte[] raw, String key, String pkg, String installedSigner,
                                     long now) throws Exception {
        if (raw.length == 0 || raw.length > MAX_METADATA || key.isEmpty())
            throw new IOException("Update trust not configured or metadata too large");
        for (byte b : raw) if (b != 10 && (b < 32 || b > 126))
            throw new IOException("Invalid metadata character");
        String[] l = new String(raw, StandardCharsets.US_ASCII).split("\n", -1);
        if (l.length != 11 || !l[10].isEmpty() || !l[0].equals("aift.android.update.v1")
                || !l[1].equals("stable") || !l[2].equals(pkg))
            throw new IOException("Wrong metadata schema, channel or package");
        PublicKey pub = KeyFactory.getInstance("RSA").generatePublic(
                new X509EncodedKeySpec(Base64.getDecoder().decode(key)));
        if (!(pub instanceof java.security.interfaces.RSAPublicKey)
                || ((java.security.interfaces.RSAPublicKey) pub).getModulus().bitLength() < 2048)
            throw new IOException("Weak update public key");
        Signature signature = Signature.getInstance("SHA256withRSA");
        signature.initVerify(pub);
        String signed = String.join("\n", java.util.Arrays.copyOf(l, 9)) + "\n";
        signature.update(signed.getBytes(StandardCharsets.US_ASCII));
        if (!signature.verify(Base64.getDecoder().decode(l[9])))
            throw new IOException("Untrusted update signature");
        long version = number(l[3], 2100000000L), size = number(l[4], MAX_APK);
        if (!l[5].matches("[0-9a-f]{64}") || !l[6].matches("[0-9a-f]{64}")
                || !l[6].equals(installedSigner) || !l[7].matches("[0-9a-f]{40}"))
            throw new IOException("Invalid digest, source or signing identity");
        // Expiry is signed; reject stale releases and excessively long validity windows.
        long expires = number(l[8], Long.MAX_VALUE);
        if (now <= 0 || expires <= now || expires - now > MAX_LIFETIME)
            throw new IOException("Expired or excessive update validity");
        return new UpdatePolicy(pkg, version, size, l[5], l[6], l[7], expires);
    }

    private static long number(String s, long max) throws IOException {
        if (!s.matches("[1-9][0-9]{0,18}")) throw new IOException("Noncanonical number");
        try {
            long n = Long.parseLong(s);
            if (n > max) throw new IOException("Number outside bounds");
            return n;
        } catch (NumberFormatException e) { throw new IOException("Number outside bounds", e); }
    }

    public boolean newer(long installed, long observed, String observedHash) throws IOException {
        if (version < observed || (version == observed && !sha256.equals(observedHash)))
            throw new IOException("Replay or conflicting release version");
        return version > installed;
    }

    /** Accept an exact suffix or a complete restart; never append an ambiguous response. */
    public static long responseOffset(long requested, long total, int status,
                                      String range, long length) throws IOException {
        if (total <= 0 || total > MAX_APK || requested < 0 || requested >= total || length < -1)
            throw new IOException("Invalid download bounds");
        if (status == 200 && range == null && (length == -1 || length == total)) return 0;
        if (status == 206 && requested > 0
                && ("bytes " + requested + "-" + (total - 1) + "/" + total).equals(range)
                && (length == -1 || length == total - requested)) return requested;
        throw new IOException("Invalid APK range response");
    }

    public void verify(InputStream in) throws Exception {
        MessageDigest digest = MessageDigest.getInstance("SHA-256");
        byte[] buf = new byte[65536];
        long count = 0;
        for (int n; (n = in.read(buf)) != -1;) {
            count += n;
            if (count > size) throw new IOException("APK exceeds signed size");
            digest.update(buf, 0, n);
        }
        if (count != size || !sha256.equals(hex(digest.digest())))
            throw new IOException("APK size or digest mismatch");
    }

    public static String hex(byte[] bytes) {
        StringBuilder out = new StringBuilder(bytes.length * 2);
        for (byte b : bytes) {
            out.append(Character.forDigit((b >>> 4) & 15, 16));
            out.append(Character.forDigit(b & 15, 16));
        }
        return out.toString();
    }
}
