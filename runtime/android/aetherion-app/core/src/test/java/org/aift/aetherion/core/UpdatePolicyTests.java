package org.aift.aetherion.core;

import java.io.ByteArrayInputStream;
import java.nio.charset.StandardCharsets;
import java.security.KeyPair;
import java.security.KeyPairGenerator;
import java.security.MessageDigest;
import java.security.Signature;
import java.util.Base64;

public final class UpdatePolicyTests {
    private static final String PKG = "org.aift.aetherion";
    private static final String CERT = "a".repeat(64);
    private static final long NOW = 1800000000L;
    private static final byte[] APK = {1, 2, 3, 4};
    private static KeyPair keys;
    private static String pub;

    private static byte[] signed(String pkg, long version, long size, String hash,
                                 String cert, long expires) throws Exception {
        String data = String.join("\n", "aift.android.update.v1", "stable", pkg,
                Long.toString(version), Long.toString(size), hash, cert,
                "b".repeat(40), Long.toString(expires)) + "\n";
        Signature sig = Signature.getInstance("SHA256withRSA");
        sig.initSign(keys.getPrivate());
        sig.update(data.getBytes(StandardCharsets.US_ASCII));
        return (data + Base64.getEncoder().encodeToString(sig.sign()) + "\n")
                .getBytes(StandardCharsets.US_ASCII);
    }
    private interface Check { void run() throws Exception; }
    private static void reject(Check check) throws Exception {
        try { check.run(); } catch (Exception expected) { return; }
        throw new AssertionError("Invalid update accepted");
    }
    private static UpdatePolicy parse(byte[] bytes) throws Exception {
        return UpdatePolicy.parse(bytes, pub, PKG, CERT, NOW);
    }
    public static void main(String[] args) throws Exception {
        KeyPairGenerator gen = KeyPairGenerator.getInstance("RSA");
        gen.initialize(2048);
        keys = gen.generateKeyPair();
        pub = Base64.getEncoder().encodeToString(keys.getPublic().getEncoded());
        String hash = UpdatePolicy.hex(MessageDigest.getInstance("SHA-256").digest(APK));
        byte[] data = signed(PKG, 2, APK.length, hash, CERT, NOW + 3600);
        UpdatePolicy valid = parse(data);
        if (!valid.newer(1, 0, "") || valid.newer(2, 2, hash))
            throw new AssertionError("Wrong installed-version decision");
        valid.verify(new ByteArrayInputStream(APK));
        if (UpdatePolicy.responseOffset(2, 4, 206, "bytes 2-3/4", 2) != 2
                || UpdatePolicy.responseOffset(2, 4, 200, null, 4) != 0
                || UpdatePolicy.responseOffset(0, 4, 200, null, -1) != 0
                || UpdatePolicy.responseOffset(2, 4, 206, "bytes 2-3/4", -1) != 2)
            throw new AssertionError("Wrong range or restart decision");
        reject(() -> UpdatePolicy.responseOffset(2, 4, 206, "bytes 1-3/4", 3));
        reject(() -> UpdatePolicy.responseOffset(2, 4, 206, "bytes 2-3/5", 2));
        reject(() -> UpdatePolicy.responseOffset(2, 4, 206, "bytes 2-3/4", 3));
        reject(() -> UpdatePolicy.responseOffset(2, 4, 206, null, 2));
        reject(() -> UpdatePolicy.responseOffset(0, 4, 206, "bytes 0-3/4", 4));
        reject(() -> UpdatePolicy.responseOffset(2, 4, 200, "bytes 2-3/4", 4));
        reject(() -> UpdatePolicy.responseOffset(2, 4, 200, null, 2));
        reject(() -> UpdatePolicy.responseOffset(2, 4, 302, null, 4));
        reject(() -> UpdatePolicy.responseOffset(4, 4, 200, null, 4));
        reject(() -> valid.newer(1, 3, hash));
        reject(() -> valid.newer(1, 2, "0".repeat(64)));
        reject(() -> valid.verify(new ByteArrayInputStream(new byte[]{1,2,3})));
        reject(() -> valid.verify(new ByteArrayInputStream(new byte[]{1,2,3,4,5})));
        reject(() -> valid.verify(new ByteArrayInputStream(new byte[]{1,2,3,5})));
        reject(() -> parse(signed("other.app", 2, 4, hash, CERT, NOW + 1)));
        reject(() -> parse(signed(PKG, 2, 4, hash, "c".repeat(64), NOW + 1)));
        reject(() -> parse(signed(PKG, 2, 4, hash, CERT, NOW)));
        reject(() -> parse(signed(PKG, 2, 4, hash, CERT, NOW + UpdatePolicy.MAX_LIFETIME + 1)));
        reject(() -> parse(signed(PKG, 2, UpdatePolicy.MAX_APK + 1, hash, CERT, NOW + 1)));
        byte[] tampered = data.clone();
        tampered[0] = 'x';
        reject(() -> parse(tampered));
        byte[] badSig = data.clone();
        badSig[badSig.length - 10] ^= 1;
        reject(() -> parse(badSig));
        reject(() -> UpdatePolicy.parse(data, "", PKG, CERT, NOW));
        reject(() -> parse(new byte[UpdatePolicy.MAX_METADATA + 1]));
        System.out.println("PASS signed Android update policy: valid, downgrade, replay, signer, package, expiry, size, corruption, signature");
    }
}
