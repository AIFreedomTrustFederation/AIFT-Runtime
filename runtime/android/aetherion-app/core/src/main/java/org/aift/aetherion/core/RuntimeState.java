package org.aift.aetherion.core;

import java.util.EnumSet;
import java.util.Map;
import java.util.EnumMap;

/** Truthful, distinct runtime states (Universal Desktop lifecycle contract). */
public enum RuntimeState {
    UNINITIALIZED, DISCOVERING, PROVISIONING, IDLE, LOADING, READY, GENERATING, CANCELLING, RECOVERING,
    DEGRADED, OFFLINE, ERROR;

    private static final Map<RuntimeState, EnumSet<RuntimeState>> NEXT = new EnumMap<>(RuntimeState.class);

    static {
        NEXT.put(UNINITIALIZED, EnumSet.of(DISCOVERING, ERROR));
        NEXT.put(DISCOVERING, EnumSet.of(PROVISIONING, IDLE, DEGRADED, ERROR));
        NEXT.put(PROVISIONING, EnumSet.of(IDLE, DEGRADED, ERROR, OFFLINE));
        NEXT.put(IDLE, EnumSet.of(LOADING, PROVISIONING, DISCOVERING, OFFLINE));
        NEXT.put(LOADING, EnumSet.of(READY, DEGRADED, IDLE, ERROR, RECOVERING));
        NEXT.put(READY, EnumSet.of(GENERATING, IDLE, RECOVERING, OFFLINE, DEGRADED));
        NEXT.put(GENERATING, EnumSet.of(READY, CANCELLING, RECOVERING, DEGRADED));
        NEXT.put(CANCELLING, EnumSet.of(READY, RECOVERING));
        NEXT.put(RECOVERING, EnumSet.of(LOADING, IDLE, DEGRADED, ERROR));
        NEXT.put(DEGRADED, EnumSet.of(LOADING, IDLE, DISCOVERING, PROVISIONING, OFFLINE, ERROR));
        NEXT.put(OFFLINE, EnumSet.of(DISCOVERING, IDLE, LOADING));
        NEXT.put(ERROR, EnumSet.of(DISCOVERING, IDLE));
    }

    public boolean canMoveTo(RuntimeState next) {
        return NEXT.get(this).contains(next);
    }

    /** True only when a model is loaded and answering (never for Idle, Loading or Degraded). */
    public boolean servesInference() {
        return this == READY || this == GENERATING;
    }
}
