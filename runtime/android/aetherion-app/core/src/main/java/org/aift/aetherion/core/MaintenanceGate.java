package org.aift.aetherion.core;

/** Process-local admission for installation preparation and conflicting application work. */
public final class MaintenanceGate {
    private int active;
    private boolean installing;
    private boolean runtime;

    public synchronized Lease tryWork() {
        if (installing) return null;
        active++;
        return new Lease(false, false);
    }

    public synchronized Lease tryRuntime() {
        if (installing || runtime) return null;
        active++;
        runtime = true;
        return new Lease(false, true);
    }

    public synchronized Lease tryPrepareInstall() {
        if (installing || active != 0) return null;
        installing = true;
        return new Lease(true, false);
    }

    public synchronized boolean canPrepareInstall() { return !installing && active == 0; }

    /** Idempotent and transferable: Android callbacks need not run on the acquiring thread. */
    public final class Lease implements AutoCloseable {
        private final boolean installation;
        private final boolean runtimeOwner;
        private boolean closed;

        private Lease(boolean installation, boolean runtimeOwner) {
            this.installation = installation;
            this.runtimeOwner = runtimeOwner;
        }

        @Override public void close() {
            synchronized (MaintenanceGate.this) {
                if (closed) return;
                closed = true;
                if (installation) installing = false;
                else {
                    active--;
                    if (runtimeOwner) runtime = false;
                }
            }
        }
    }
}
