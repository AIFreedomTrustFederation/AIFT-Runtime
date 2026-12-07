package org.aift.aetherion.core;

import java.util.regex.Pattern;

/** Port of gateway.parse_origin: strict canonical allowlist entries, no wildcards. */
public final class Origins {
    private static final Pattern HOST = Pattern.compile(
        "(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\\.)*[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?");

    private Origins() {}

    /** Returns the canonical origin or throws IllegalArgumentException. */
    public static String parse(String origin) {
        if (origin == null || origin.isEmpty() || !origin.equals(origin.trim()) || origin.contains("*")) throw bad(origin);
        for (char c : origin.toCharArray()) if (c > 0x7e || c < 0x21) throw bad(origin);
        String scheme;
        String rest;
        if (origin.startsWith("https://")) { scheme = "https"; rest = origin.substring(8); }
        else if (origin.startsWith("http://")) { scheme = "http"; rest = origin.substring(7); }
        else throw bad(origin);
        if (rest.isEmpty() || rest.contains("/") || rest.contains("?") || rest.contains("#") || rest.contains("@")) throw bad(origin);
        String host = rest;
        String port = null;
        int colon = rest.lastIndexOf(':');
        if (colon >= 0) {
            host = rest.substring(0, colon);
            port = rest.substring(colon + 1);
            if (!port.matches("[1-9][0-9]{0,4}") || Integer.parseInt(port) > 65535) throw bad(origin);
        }
        if (!HOST.matcher(host).matches()) throw bad(origin);
        if (scheme.equals("http") && !(host.equals("127.0.0.1") || host.equals("localhost"))) throw bad(origin);
        String canonical = scheme + "://" + host + (port == null ? "" : ":" + port);
        if (!canonical.equals(origin)) throw bad(origin);
        return canonical;
    }

    private static IllegalArgumentException bad(String o) {
        return new IllegalArgumentException("origin not allowed in allowlist: " + o);
    }
}
