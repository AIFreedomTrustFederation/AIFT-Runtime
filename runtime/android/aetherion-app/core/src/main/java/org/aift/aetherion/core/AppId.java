package org.aift.aetherion.core;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashSet;
import java.util.List;
import java.util.Set;

/** Android application ID rules (syntactic part of the compatibility check). */
public final class AppId {
    public static final String PROPOSED = "org.aift.aetherion";
    private static final Set<String> KEYWORDS = new HashSet<>(Arrays.asList(
        "abstract", "assert", "boolean", "break", "byte", "case", "catch", "char", "class", "const", "continue",
        "default", "do", "double", "else", "enum", "extends", "final", "finally", "float", "for", "goto", "if",
        "implements", "import", "instanceof", "int", "interface", "long", "native", "new", "package", "private",
        "protected", "public", "return", "short", "static", "strictfp", "super", "switch", "synchronized", "this",
        "throw", "throws", "transient", "try", "void", "volatile", "while", "true", "false", "null", "_"));

    private AppId() {}

    /** Empty list = valid. Each entry is a rule the ID breaks. */
    public static List<String> problems(String id) {
        List<String> out = new ArrayList<>();
        if (id == null || id.isEmpty()) {
            out.add("empty");
            return out;
        }
        String[] parts = id.split("\\.", -1);
        if (parts.length < 2) out.add("needs at least two segments");
        for (String p : parts) {
            if (p.isEmpty()) out.add("empty segment");
            else if (!Character.isLetter(p.charAt(0)) || p.charAt(0) > 'z') out.add("segment '" + p + "' must start with an ASCII letter");
            else if (!p.matches("[A-Za-z][A-Za-z0-9_]*")) out.add("segment '" + p + "' has characters other than [A-Za-z0-9_]");
            if (KEYWORDS.contains(p)) out.add("segment '" + p + "' is a Java keyword");
        }
        if (id.length() > 255) out.add("longer than 255 characters");
        return out;
    }
}
