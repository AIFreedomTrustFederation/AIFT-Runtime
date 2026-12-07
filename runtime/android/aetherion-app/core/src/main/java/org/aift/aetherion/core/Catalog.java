package org.aift.aetherion.core;

import java.util.ArrayList;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/** The bundled model catalog. Parsed strictly; anything malformed fails closed. */
public final class Catalog {
    public static final String SCHEMA = "aift.aetherion.release-manifest.v1";
    public final String version;
    public final List<Model> models;
    public final Map<String, String> communityDefaults;

    private Catalog(String version, List<Model> models, Map<String, String> defaults) {
        this.version = version;
        this.models = Collections.unmodifiableList(models);
        this.communityDefaults = Collections.unmodifiableMap(defaults);
    }

    public static Catalog parse(String json) {
        Map<String, Object> doc = Json.object(Json.parse(json));
        if (!SCHEMA.equals(Json.str(doc, "schema"))) throw new IllegalArgumentException("unsupported catalog schema");
        List<Model> models = new ArrayList<>();
        for (Object o : Json.array(doc.get("models"))) models.add(new Model(Json.object(o)));
        Map<String, String> defaults = new LinkedHashMap<>();
        Map<String, Object> all = Json.obj(doc, "defaults");
        Map<String, Object> community = all == null ? null : Json.obj(all, "community");
        if (community != null) for (Map.Entry<String, Object> e : community.entrySet()) defaults.put(e.getKey(), String.valueOf(e.getValue()));
        return new Catalog(Json.str(doc, "version"), models, defaults);
    }

    public Model byId(String id) {
        for (Model m : models) if (m.id.equals(id)) return m;
        return null;
    }
}
