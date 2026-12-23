package org.aift.aetherion.core;

/** Presentation only. No phase can change admission, permissions or runtime state. */
public enum SpectralPhase {
    BLACKSHIFT("Blackshift", "Origin", 0xFF000000, 0xFFBFC3D1),
    REDSHIFT("Redshift", "Foundation", 0xFFB00020, 0xFFFF8091),
    SACRAL("Sacral", "Creation", 0xFFD94A00, 0xFFFFA36C),
    SOLAR("Solar", "Sovereignty", 0xFFE5B900, 0xFFFFDC65),
    GREENSHIFT("Greenshift", "Federation", 0xFF00852C, 0xFF62ED96),
    BLUESHIFT("Blueshift", "Expression", 0xFF0047CC, 0xFF83B5FF),
    INDIGO("Indigo", "Intelligence", 0xFF24118F, 0xFFB5A9FF),
    VIOLET("Purpleshift", "Emergence", 0xFF800080, 0xFFE5A3FF),
    WHITESHIFT("Whiteshift", "Unity", 0xFFFFFFFF, 0xFFFFFFFF);

    public final String title, movement;
    public final int pigment, ink;
    SpectralPhase(String title, String movement, int pigment, int ink) {
        this.title = title;
        this.movement = movement;
        this.pigment = pigment;
        this.ink = ink;
    }

    /** Only states actually reported by the service are mapped; no invented completion/recall. */
    public static SpectralPhase forState(RuntimeState state) {
        switch (state) {
            case DISCOVERING: return REDSHIFT;
            case PROVISIONING: return SACRAL;
            case LOADING: return SOLAR;
            case READY: return GREENSHIFT;
            case GENERATING: return BLUESHIFT;
            case RECOVERING: return REDSHIFT;
            case CANCELLING: return SOLAR;
            case ERROR: case DEGRADED: return REDSHIFT;
            case UNINITIALIZED: case OFFLINE: case IDLE: return BLACKSHIFT;
            default: throw new IllegalArgumentException("Unmapped runtime state: " + state);
        }
    }

    public static boolean attention(RuntimeState state) {
        return state == RuntimeState.ERROR || state == RuntimeState.DEGRADED
            || state == RuntimeState.RECOVERING || state == RuntimeState.OFFLINE;
    }

    /** Top-to-bottom, fresh array to avoid mutable global palette. */
    public static int[] crownToRoot() {
        SpectralPhase[] phases = values();
        int[] colors = new int[phases.length];
        for (int i = 0; i < colors.length; i++) colors[i] = phases[colors.length - 1 - i].pigment;
        return colors;
    }
}
