package org.aift.aetherion.core;

import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.Map;

/** One catalog model (runtime/bootstrap/manifests/aetherion-models.v1.json). Immutable. */
public final class Model {
    public final String id, name, sha256, profile, licenseId, licenseUrl, edition, chatTemplate;
    public final long size, kvBytesPerToken;
    public final int contextDefault, contextMax;
    public final long minRamMib, diskMib;
    public final Double overheadMib;
    public final boolean releaseEligible;
    public final List<String> urls, arch;

    Model(Map<String, Object> m) {
        id = req(Json.str(m, "id"), "id");
        name = Json.str(m, "name") != null ? Json.str(m, "name") : id;
        sha256 = req(Json.str(m, "sha256"), "sha256");
        if (!sha256.matches("[0-9a-f]{64}")) throw new IllegalArgumentException(id + ": sha256 must be 64 lowercase hex");
        size = reqL(Json.lng(m, "size"), "size");
        profile = req(Json.str(m, "profile"), "profile");
        contextDefault = (int) reqL(Json.lng(m, "context_default"), "context_default");
        chatTemplate = Json.str(m, "chat_template");
        Map<String, Object> hw = Json.obj(m, "min_hardware");
        if (hw == null) throw new IllegalArgumentException(id + ": min_hardware missing");
        minRamMib = reqL(Json.lng(hw, "ram_mib"), "ram_mib");
        diskMib = reqL(Json.lng(hw, "disk_mib"), "disk_mib");
        List<String> a = new ArrayList<>();
        if (hw.get("arch") != null) for (Object o : Json.array(hw.get("arch"))) a.add(String.valueOf(o));
        arch = Collections.unmodifiableList(a);
        Map<String, Object> res = Json.obj(m, "resources");
        Long kv = res == null ? null : Json.lng(res, "kv_bytes_per_token");
        kvBytesPerToken = kv == null ? 0 : kv;
        Long cmax = res == null ? null : Json.lng(res, "context_max");
        contextMax = cmax == null ? 0 : cmax.intValue();
        Object over = res == null ? null : res.get("overhead_mib");
        overheadMib = over instanceof Number ? ((Number) over).doubleValue() : null;
        Map<String, Object> lic = Json.obj(m, "license");
        licenseId = lic == null ? null : Json.str(lic, "id");
        licenseUrl = lic == null ? null : Json.str(lic, "url");
        Map<String, Object> rec = Json.obj(m, "record");
        edition = rec == null ? null : Json.str(rec, "edition");
        releaseEligible = rec != null && Boolean.TRUE.equals(rec.get("release_eligible"));
        List<String> u = new ArrayList<>();
        for (Object o : Json.array(m.get("urls"))) {
            String url = String.valueOf(o);
            if (!url.startsWith("https://")) throw new IllegalArgumentException(id + ": only https model URLs are accepted");
            u.add(url);
        }
        if (u.isEmpty()) throw new IllegalArgumentException(id + ": no urls");
        urls = Collections.unmodifiableList(u);
    }

    /** Port of records.eligible for the Community edition. */
    public boolean communityEligible() {
        return "community".equals(edition) && releaseEligible;
    }

    private String req(String v, String k) {
        if (v == null || v.isEmpty()) throw new IllegalArgumentException("model field missing: " + k);
        return v;
    }

    private long reqL(Long v, String k) {
        if (v == null || v < 0) throw new IllegalArgumentException("model field missing or negative: " + k);
        return v;
    }

    @Override
    public String toString() {
        return id;
    }
}
