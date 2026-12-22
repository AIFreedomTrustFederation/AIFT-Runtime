package org.aift.aetherion.core;

import java.util.ArrayList;
import java.util.List;
import java.util.Map;

/**
 * Resource admission and Community model choice for the Android app.
 *
 * <p>A line-for-line port of the bootstrap engine's policy so the APK and Termux installs decide
 * identically (parity is tested against vectors generated from the Python code):
 * {@code manifest.launch_admission} (the conservative Android 2048 MiB available-memory floor, context
 * at most 512, two threads), {@code resources.estimate}/{@code admit} (weights + KV cache + overhead
 * must fit available memory minus a reserve for the OS and existing services) and the catalog-default
 * walk of {@code resources.choose}. The floor is an engineering policy, not a measured model minimum,
 * and must not be lowered here without physical acceptance evidence.
 */
public final class Admission {
    public static final long MIB = 1024L * 1024L;
    public static final int ANDROID_FLOOR_MIB = 2048;
    public static final int DESKTOP_FLOOR_MIB = 1024;
    public static final int ANDROID_MAX_CONTEXT = 512;
    public static final int ANDROID_THREADS = 2;
    public static final long FALLBACK_KV_BYTES_PER_TOKEN = 128L * 1024L;
    public static final double CATALOG_OVERHEAD_MARGIN = 1.25;
    public static final double DEVICE_OVERHEAD_MARGIN = 1.10;
    public static final int MIN_CTX = 1024;
    static final String[][] PROFILES = {
        {"lightweight", "0"}, {"mobile", "4096"}, {"standard", "8192"},
        {"advanced", "16384"}, {"professional", "32768"}, {"workstation", "65536"}};

    private Admission() {}

    /** Device facts measured at decision time. Unknown memory is {@code -1}. */
    public static final class Device {
        public final boolean android;
        public final String arch;
        public final long totalMib, availableMib, freeDiskMib;

        public Device(boolean android, String arch, long totalMib, long availableMib, long freeDiskMib) {
            this.android = android;
            this.arch = arch;
            this.totalMib = totalMib;
            this.availableMib = availableMib;
            this.freeDiskMib = freeDiskMib;
        }

        boolean memoryKnown() {
            return totalMib > 0 && availableMib >= 0 && availableMib <= totalMib;
        }
    }

    public static final class Launch {
        public final boolean allowed;
        public final String reason;
        public final Long requiredMib;
        public final int context, threads;

        Launch(boolean allowed, String reason, Long requiredMib, int context, int threads) {
            this.allowed = allowed;
            this.reason = reason;
            this.requiredMib = requiredMib;
            this.context = context;
            this.threads = threads;
        }
    }

    /** Port of manifest.launch_admission. */
    public static Launch launch(Model m, Device d) {
        return launch(m, m.contextDefault, d);
    }

    /**
     * The context an Android launch of {@code m} will use. It depends only on catalog metadata, never on
     * measured memory, so the app can show the exact prompt limit before the runtime exists.
     */
    public static int androidContext(Model m) {
        boolean valid = m.size > 0 && m.minRamMib >= 0 && m.contextDefault > 0;
        return valid ? Math.min(m.contextDefault, ANDROID_MAX_CONTEXT) : m.contextDefault;
    }

    /** Port of manifest.launch_admission with an explicit context_default (as choose() passes). */
    public static Launch launch(Model m, int contextDefault, Device d) {
        boolean valid = m.size > 0 && m.minRamMib >= 0 && contextDefault > 0;
        Long required = null;
        if (valid) {
            long weights = (m.size + MIB - 1) / MIB + 1024;
            required = Math.max(Math.max(d.android ? ANDROID_FLOOR_MIB : DESKTOP_FLOOR_MIB, m.minRamMib), weights);
        }
        boolean known = d.memoryKnown();
        boolean allowed = valid && known && d.availableMib >= required;
        String reason = allowed ? "admitted" : !valid ? "invalid_model_resource_metadata"
            : !known ? "memory_unknown" : "insufficient_available_memory";
        int ctx = valid && d.android ? Math.min(contextDefault, ANDROID_MAX_CONTEXT) : contextDefault;
        return new Launch(allowed, reason, required, ctx, d.android ? ANDROID_THREADS : 0);
    }

    public static long reserveMib(long totalMib) {
        return Math.max(256, (long) (Math.max(totalMib, 0) * 0.05));
    }

    /** Port of resources.estimate: returns required MiB (weights + KV + overhead). */
    public static long requiredMib(Model m, int ctx, Double measuredOverheadMib) {
        double weights = (double) m.size / MIB;
        double overhead;
        if (measuredOverheadMib != null) overhead = measuredOverheadMib * DEVICE_OVERHEAD_MARGIN;
        else if (m.overheadMib != null) overhead = m.overheadMib * CATALOG_OVERHEAD_MARGIN;
        else overhead = 0.8 * weights + 128;
        long perToken = m.kvBytesPerToken > 0 ? m.kvBytesPerToken : FALLBACK_KV_BYTES_PER_TOKEN;
        double kv = (double) perToken * ctx / MIB;
        return (long) (weights + kv + overhead + 0.5);
    }

    /** Port of resources.admit at the given context. Returns null when admitted, else the reason. */
    public static String admit(Model m, int ctx, Device d, Double measuredOverheadMib) {
        if (!d.memoryKnown()) return "available RAM unknown or invalid: failing closed";
        long need = requiredMib(m, ctx, measuredOverheadMib);
        long budget = d.availableMib - reserveMib(d.totalMib);
        if (need > budget) {
            return "insufficient memory headroom: need ~" + need + " MiB, available " + d.availableMib
                + " MiB minus reserve " + reserveMib(d.totalMib);
        }
        return null;
    }

    public static String profile(long totalMib) {
        String chosen = PROFILES[0][0];
        if (totalMib <= 0) return chosen;
        for (String[] p : PROFILES) if (totalMib >= Long.parseLong(p[1])) chosen = p[0];
        return chosen;
    }

    /** Result of choosing a Community model for this device. */
    public static final class Choice {
        public final Model model;
        public final boolean launchAdmissibleNow;
        public final Launch launch;
        public final String profile;
        public final List<String> rejected;

        Choice(Model model, boolean now, Launch launch, String profile, List<String> rejected) {
            this.model = model;
            this.launchAdmissibleNow = now;
            this.launch = launch;
            this.profile = profile;
            this.rejected = rejected;
        }
    }

    /** Port of resources._ctx_options without a requested context. */
    public static List<Integer> ctxOptions(Model m) {
        int max = m.contextMax > 0 ? m.contextMax : m.contextDefault;
        List<Integer> out = new ArrayList<>();
        out.add(Math.min(m.contextDefault, max));
        while (out.get(out.size() - 1) / 2 >= MIN_CTX) out.add(out.get(out.size() - 1) / 2);
        return out;
    }

    /** Port of resources.check: the first context option that fits, or null. */
    static Integer fittingContext(Model m, Device d) {
        if (!d.memoryKnown()) return null;
        long budget = d.availableMib - reserveMib(d.totalMib);
        for (int ctx : ctxOptions(m)) if (requiredMib(m, ctx, null) <= budget) return ctx;
        return null;
    }

    /**
     * Port of resources.choose for the Community edition with catalog defaults: the device profile's
     * default, then each smaller profile's default; the first model passing eligibility, static,
     * dynamic and (on Android) launch admission is chosen. If none can launch now on Android, the
     * smallest eligible, statically compatible candidate is chosen for staging only (provisioning is
     * separate from launch; start re-admits against the memory available then).
     */
    public static Choice choose(Catalog catalog, Device d) {
        String profile = profile(d.totalMib);
        Map<String, String> table = catalog.communityDefaults;
        List<Model> candidates = new ArrayList<>();
        for (int p = indexOf(profile); p >= 0; p--) {
            String id = table.get(PROFILES[p][0]);
            Model m = id == null ? null : catalog.byId(id);
            if (m != null && !candidates.contains(m)) candidates.add(m);
        }
        List<String> rejected = new ArrayList<>();
        for (Model m : candidates) {
            if (!m.communityEligible()) { rejected.add(m.id + ": not Community release-eligible"); continue; }
            String why = staticCheck(m, d, profile);
            if (why != null) { rejected.add(m.id + ": " + why); continue; }
            Integer ctx = fittingContext(m, d);
            if (ctx == null) { rejected.add(m.id + ": does not fit available memory"); continue; }
            Launch l = launch(m, ctx, d);
            if (d.android && !l.allowed) { rejected.add(m.id + ": " + l.reason); continue; }
            return new Choice(m, true, l, profile, rejected);
        }
        if (!d.android) return new Choice(null, false, null, profile, rejected);
        Model smallest = null;
        for (Model m : candidates) {
            if (m.communityEligible() && staticCheck(m, d, profile) == null
                && (smallest == null || m.size < smallest.size)) smallest = m;
        }
        return new Choice(smallest, false, smallest == null ? null : launch(smallest, d), profile, rejected);
    }

    /** Port of resources.static_check: profile, total RAM, free storage and architecture. */
    public static String staticCheck(Model m, Device d, String profile) {
        if (indexOf(m.profile) > indexOf(profile)) return "model profile " + m.profile + " exceeds device profile " + profile;
        if (d.totalMib <= 0 || m.minRamMib > d.totalMib) return "needs " + m.minRamMib + " MiB total RAM, device has " + d.totalMib;
        if (d.freeDiskMib >= 0 && m.diskMib > d.freeDiskMib) return "needs " + m.diskMib + " MiB free storage, device has " + d.freeDiskMib;
        if (!m.arch.isEmpty() && !m.arch.contains(d.arch)) return "arch " + d.arch + " not in " + m.arch;
        return null;
    }

    private static int indexOf(String profile) {
        for (int i = 0; i < PROFILES.length; i++) if (PROFILES[i][0].equals(profile)) return i;
        return 0;
    }
}
