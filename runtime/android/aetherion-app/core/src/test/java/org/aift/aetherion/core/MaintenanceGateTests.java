package org.aift.aetherion.core;

import java.util.concurrent.CountDownLatch;
import java.util.concurrent.atomic.AtomicReference;

public final class MaintenanceGateTests {
    private static void check(boolean value, String reason) {
        if (!value) throw new AssertionError(reason);
    }

    public static void main(String[] args) throws Exception {
        MaintenanceGate gate = new MaintenanceGate();
        MaintenanceGate.Lease runtime = gate.tryRuntime();
        MaintenanceGate.Lease mutation = gate.tryWork();
        check(runtime != null && mutation != null, "compatible work should be admitted");
        check(gate.tryPrepareInstall() == null, "must not interrupt active work");
        check(gate.tryRuntime() == null, "second runtime cannot overlap teardown");
        runtime.close();
        runtime.close();
        check(gate.tryPrepareInstall() == null, "closing stale token must not release remaining work");
        mutation.close();

        MaintenanceGate.Lease install = gate.tryPrepareInstall();
        check(install != null, "install after all work ends");
        check(!gate.canPrepareInstall(), "cannot offer another installation");
        check(gate.tryPrepareInstall() == null && gate.tryWork() == null && gate.tryRuntime() == null, "install owns the transition");
        install.close();

        MaintenanceGate.Lease abandoned = gate.tryPrepareInstall();
        check(abandoned != null, "canceled preparation must allow a retry");
        abandoned.close();
        MaintenanceGate.Lease newer = gate.tryPrepareInstall();
        check(newer != null, "install retry");
        abandoned.close();
        check(gate.tryWork() == null, "old token cannot unlock a newer transaction");
        newer.close();

        for (int i = 0; i < 100; i++) {
            CountDownLatch start = new CountDownLatch(1);
            AtomicReference<MaintenanceGate.Lease> w = new AtomicReference<>();
            AtomicReference<MaintenanceGate.Lease> a = new AtomicReference<>();
            Thread worker = new Thread(() -> race(start, w, gate::tryWork));
            Thread updater = new Thread(() -> race(start, a, gate::tryPrepareInstall));
            worker.start();
            updater.start();
            start.countDown();
            worker.join(5000);
            updater.join(5000);
            check(!worker.isAlive() && !updater.isAlive(), "concurrent admission must terminate");
            check((w.get() == null) != (a.get() == null), "work and installation never acquire together");
            if (w.get() != null) w.get().close();
            if (a.get() != null) a.get().close();
        }
        check(gate.canPrepareInstall(), "no leaked tokens after contention");
        System.out.println("MaintenanceGate: success, reentry, cancellation and 100 contention trials passed");
    }

    private static void race(CountDownLatch start, AtomicReference<MaintenanceGate.Lease> result,
                             java.util.function.Supplier<MaintenanceGate.Lease> attempt) {
        try {
            start.await();
            result.set(attempt.get());
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        }
    }
}
