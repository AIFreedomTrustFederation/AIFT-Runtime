package org.aift.aetherion.core;

import java.nio.charset.StandardCharsets;

/** Bounded, single-turn native chat request. No memory, tools or external network. */
public final class NativeChat {
    public static final int MAX_PROMPT_BYTES = 1024;
    private NativeChat() {}

    public static int promptBudget(int context) {
        // Conservative byte ceiling, leaving room for template and output. Not a tokenizer.
        return Math.max(0, Math.min(MAX_PROMPT_BYTES, context / 2));
    }

    public static String request(String prompt, int context) {
        if (prompt == null || prompt.trim().isEmpty()) throw new IllegalArgumentException("Enter a message.");
        int budget = promptBudget(context);
        if (budget < 32 || prompt.getBytes(StandardCharsets.UTF_8).length > budget)
            throw new IllegalArgumentException("Message exceeds the local context budget (" + budget + " UTF-8 bytes). Shorten it.");
        int output = Math.min(128, context / 4);
        return "{\"model\":\"aetherion\",\"messages\":[{\"role\":\"user\",\"content\":"
            + Loopback.quote(prompt) + "}],\"max_tokens\":" + output
            + ",\"temperature\":0.7,\"stream\":false}";
    }
}
