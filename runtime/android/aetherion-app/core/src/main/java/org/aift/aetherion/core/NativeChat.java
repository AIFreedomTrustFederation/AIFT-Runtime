package org.aift.aetherion.core;

import java.nio.charset.StandardCharsets;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Deque;
import java.util.List;

/** Bounded native chat. Optional session-only context; no persistent memory or network. */
public final class NativeChat {
    public static final int MAX_PROMPT_BYTES = 1024;
    private static final int MAX_PAIRS = 8, MAX_PAIR_BYTES = 2048, MESSAGE_RESERVE = 32;
    private NativeChat() {}

    public static int promptBudget(int context) {
        // Conservative byte ceiling, leaving room for template and output. Not a tokenizer.
        return Math.max(0, Math.min(MAX_PROMPT_BYTES, context / 2));
    }

    private static int bytes(String text) {
        return text.getBytes(StandardCharsets.UTF_8).length;
    }

    private static void validate(String prompt, int context) {
        if (prompt == null || prompt.trim().isEmpty()) throw new IllegalArgumentException("Enter a message.");
        int budget = promptBudget(context);
        if (budget < 32 || bytes(prompt) > budget)
            throw new IllegalArgumentException("Message exceeds the local context budget (" + budget + " UTF-8 bytes). Shorten it.");
    }

    private static String message(String role, String content) {
        return "{\"role\":\"" + role + "\",\"content\":" + Loopback.quote(content) + "}";
    }

    public static final class Plan {
        final String body;
        public final int includedPairs;
        final long generation;
        /** The same bounded request, streamed (server-sent events) instead of returned whole. */
        String streamingBody() {
            String off = "\"stream\":false}";
            if (!body.endsWith(off)) throw new IllegalStateException("unexpected chat body");
            return body.substring(0, body.length() - off.length()) + "\"stream\":true}";
        }

        private Plan(String body, int includedPairs, long generation) {
            this.body = body;
            this.includedPairs = includedPairs;
            this.generation = generation;
        }
    }

    private static final class Pair {
        final String user, assistant;
        final int cost;
        Pair(String user, String assistant) {
            this.user = user;
            this.assistant = assistant;
            this.cost = bytes(user) + bytes(assistant) + 2 * MESSAGE_RESERVE;
        }
    }

    /** Complete successful exchanges only, bounded FIFO, never written to storage. */
    public static final class Session {
        private final Deque<Pair> pairs = new ArrayDeque<>();
        // Advances on every clear: a reply planned before a clear never re-enters the session.
        private long generation;

        public synchronized void clear() { pairs.clear(); generation++; }
        public synchronized int size() { return pairs.size(); }

        /** Record a completed reply only if the session was not cleared after it was planned. */
        public synchronized boolean record(Plan plan, String user, String assistant) {
            if (plan == null || plan.generation != generation) return false;
            return add(user, assistant);
        }

        public synchronized void record(String user, String assistant) { add(user, assistant); }

        private boolean add(String user, String assistant) {
            if (user == null || assistant == null || user.trim().isEmpty() || assistant.trim().isEmpty()) return false;
            Pair pair = new Pair(user, assistant);
            if (pair.cost > MAX_PAIR_BYTES) {
                // Don't stitch a discontinuous older conversation across an omitted exchange.
                clear();
                return false;
            }
            pairs.addLast(pair);
            while (pairs.size() > MAX_PAIRS) pairs.removeFirst();
            return true;
        }

        public synchronized Plan plan(String prompt, int context, boolean includeHistory) {
            validate(prompt, context);
            List<Pair> selected = new ArrayList<>();
            int remaining = promptBudget(context) - bytes(prompt);
            if (includeHistory) {
                java.util.Iterator<Pair> iterator = pairs.descendingIterator();
                while (iterator.hasNext()) {
                    Pair pair = iterator.next();
                    if (pair.cost > remaining) break;
                    selected.add(pair);
                    remaining -= pair.cost;
                }
            }
            StringBuilder messages = new StringBuilder();
            for (int i = selected.size() - 1; i >= 0; i--) {
                Pair pair = selected.get(i);
                messages.append(message("user", pair.user)).append(',')
                    .append(message("assistant", pair.assistant)).append(',');
            }
            messages.append(message("user", prompt));
            int output = Math.min(128, context / 4);
            return new Plan("{\"model\":\"aetherion\",\"messages\":[" + messages
                + "],\"max_tokens\":" + output + ",\"temperature\":0.7,\"stream\":false}", selected.size(), generation);
        }
    }

    public static String request(String prompt, int context) {
        return new Session().plan(prompt, context, false).body;
    }
}
