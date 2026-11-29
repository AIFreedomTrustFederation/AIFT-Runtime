"""Release manifest loading and strict validation.

Schema: aift.aetherion.release-manifest.v1 (see docs/aetherion-bootstrap/
release-manifest.schema.json). Validation is deliberately strict: an artifact
without a SHA-256, exact byte size, HTTPS source and declared license is
rejected rather than "best effort" downloaded.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import urlparse

from . import SCHEMA_RELEASE_MANIFEST
from .hardware import PROFILE_ORDER

SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
TARGET_RE = re.compile(r"^(linux|android|macos|windows)-(x64|arm64)$")
REDISTRIBUTION = {"allowed", "conditional", "forbidden", "unknown"}
QUANT_RE = re.compile(r"^[A-Za-z0-9_.-]{1,32}$")
MAX_ARTIFACT_BYTES = 64 * 1024 ** 3


class ManifestError(ValueError):
    pass


def _url_ok(url: str, allow_file: bool) -> bool:
    parsed = urlparse(url)
    if parsed.scheme == "https" and parsed.netloc:
        return True
    return allow_file and parsed.scheme == "file"


def _artifact(entry: dict, where: str, allow_file: bool) -> None:
    if not isinstance(entry, dict):
        raise ManifestError(f"{where}: must be an object")
    sha = entry.get("sha256")
    if not isinstance(sha, str) or not SHA256_RE.match(sha):
        raise ManifestError(f"{where}.sha256: must be 64 lowercase hex characters")
    size = entry.get("size")
    if not isinstance(size, int) or isinstance(size, bool) or not 0 < size <= MAX_ARTIFACT_BYTES:
        raise ManifestError(f"{where}.size: must be a positive integer byte count")
    urls = entry.get("urls")
    if not isinstance(urls, list) or not urls or not all(isinstance(u, str) for u in urls):
        raise ManifestError(f"{where}.urls: must be a non-empty list of strings")
    for url in urls:
        if not _url_ok(url, allow_file):
            raise ManifestError(f"{where}.urls: only https:// sources are accepted ({url!r})")
    lic = entry.get("license")
    if not isinstance(lic, dict) or not isinstance(lic.get("id"), str) or not lic["id"].strip():
        raise ManifestError(f"{where}.license.id: required")
    if lic.get("redistribution") not in REDISTRIBUTION:
        raise ManifestError(f"{where}.license.redistribution: one of {sorted(REDISTRIBUTION)}")
    prov = entry.get("provenance")
    if prov is not None:
        if not isinstance(prov, dict) or prov.get("type") not in ("github-attestation", "sigstore-bundle", "none"):
            raise ManifestError(f"{where}.provenance.type: github-attestation | sigstore-bundle | none")


def validate(doc: dict, allow_file_urls: bool = False) -> dict:
    if not isinstance(doc, dict):
        raise ManifestError("manifest must be a JSON object")
    if doc.get("schema") != SCHEMA_RELEASE_MANIFEST:
        raise ManifestError(f"schema must be {SCHEMA_RELEASE_MANIFEST!r}")
    if not isinstance(doc.get("version"), str) or not doc["version"]:
        raise ManifestError("version: required string")
    if doc.get("channel") not in ("stable", "preview", "test"):
        raise ManifestError("channel: stable | preview | test")
    runtimes = doc.get("runtimes", [])
    models = doc.get("models", [])
    if not isinstance(runtimes, list) or not isinstance(models, list) or not (runtimes or models):
        raise ManifestError("runtimes/models: at least one artifact list entry required")
    seen = set()
    for i, rt in enumerate(runtimes):
        where = f"runtimes[{i}]"
        _artifact(rt, where, allow_file_urls)
        if not isinstance(rt.get("target"), str) or not TARGET_RE.match(rt["target"]):
            raise ManifestError(f"{where}.target: e.g. linux-x64, android-arm64")
        if not isinstance(rt.get("entrypoint"), str) or rt["entrypoint"].startswith("/") or ".." in rt["entrypoint"].split("/"):
            raise ManifestError(f"{where}.entrypoint: relative path inside the archive")
        if rt.get("format") not in ("tar.gz", "zip", "binary"):
            raise ManifestError(f"{where}.format: tar.gz | zip | binary")
    for i, model in enumerate(models):
        where = f"models[{i}]"
        _artifact(model, where, allow_file_urls)
        mid = model.get("id")
        if not isinstance(mid, str) or not re.match(r"^[a-z0-9][a-z0-9._-]{0,63}$", mid):
            raise ManifestError(f"{where}.id: lowercase identifier")
        if mid in seen:
            raise ManifestError(f"{where}.id: duplicate {mid!r}")
        seen.add(mid)
        if model.get("format") != "gguf":
            raise ManifestError(f"{where}.format: only gguf is supported in v1")
        if not isinstance(model.get("quantization"), str) or not QUANT_RE.match(model["quantization"]):
            raise ManifestError(f"{where}.quantization: required, e.g. Q4_K_M")
        if model.get("profile") not in PROFILE_ORDER:
            raise ManifestError(f"{where}.profile: one of {PROFILE_ORDER}")
        hw = model.get("min_hardware")
        if not isinstance(hw, dict) or not isinstance(hw.get("ram_mib"), int) or not isinstance(hw.get("disk_mib"), int):
            raise ManifestError(f"{where}.min_hardware: ram_mib and disk_mib integers required")
        ct = model.get("chat_template")
        if ct is not None and (not isinstance(ct, str) or not re.match(r"^[a-z0-9][a-z0-9_.-]{0,31}$", ct)):
            raise ManifestError(f"{where}.chat_template: name of a llama.cpp built-in template, e.g. chatml")
        res = model.get("resources")
        if res is not None:
            if not isinstance(res, dict):
                raise ManifestError(f"{where}.resources: object")
            for key in ("kv_bytes_per_token", "context_max", "overhead_mib"):
                val = res.get(key)
                if val is not None and (type(val) is not int or val < 0 or val > 2**40):
                    raise ManifestError(f"{where}.resources.{key}: non-negative integer")
        if not isinstance(model.get("base_model"), str) or not model["base_model"]:
            raise ManifestError(f"{where}.base_model: upstream model identity required")
    _validate_defaults(doc)
    return doc


DEFAULT_EDITIONS = ("community", "research", "genesis")


def _validate_defaults(doc: dict) -> None:
    """Optional ``defaults``: {edition: {device profile: model id}} — the locked per-profile choice."""
    defaults = doc.get("defaults")
    if defaults is None:
        return
    if not isinstance(defaults, dict):
        raise ManifestError("defaults: object {edition: {profile: model id}}")
    by_id = {m["id"]: m for m in doc.get("models", [])}
    for edition, table in defaults.items():
        if edition not in DEFAULT_EDITIONS or not isinstance(table, dict):
            raise ManifestError(f"defaults.{edition}: unknown edition or not an object")
        for profile, mid in table.items():
            where = f"defaults.{edition}.{profile}"
            if profile not in PROFILE_ORDER:
                raise ManifestError(f"{where}: unknown profile")
            model = by_id.get(mid)
            if model is None:
                raise ManifestError(f"{where}: model {mid!r} is not in this manifest")
            if (model.get("record") or {}).get("edition") != edition:
                raise ManifestError(f"{where}: model {mid!r} is not a {edition} edition model")
            if (model.get("record") or {}).get("release_eligible") is not True:
                raise ManifestError(f"{where}: model {mid!r} is not release-eligible and cannot be a default")
            if PROFILE_ORDER.index(model["profile"]) > PROFILE_ORDER.index(profile):
                raise ManifestError(f"{where}: model {mid!r} needs a larger profile ({model['profile']})")


def merge(docs: list[dict]) -> dict:
    """Combine validated manifests (e.g. a runtime release + the model catalog)."""
    if len(docs) == 1:
        return docs[0]
    merged = {"schema": SCHEMA_RELEASE_MANIFEST, "version": "+".join(d["version"] for d in docs),
              "channel": docs[0]["channel"], "runtimes": [], "models": []}
    for d in docs:
        merged["runtimes"] += d.get("runtimes", [])
        merged["models"] += d.get("models", [])
    ids = [m["id"] for m in merged["models"]]
    if len(ids) != len(set(ids)):
        raise ManifestError("duplicate model ids across manifests")
    defaults: dict = {}
    for d in docs:
        for edition, table in (d.get("defaults") or {}).items():
            if edition in defaults:
                raise ManifestError(f"defaults.{edition}: defined by more than one manifest")
            defaults[edition] = table
    if defaults:
        merged["defaults"] = defaults
    return merged


def load(path_or_text: str | Path, allow_file_urls: bool = False) -> dict:
    text = Path(path_or_text).read_text(encoding="utf-8") if not str(path_or_text).lstrip().startswith("{") else str(path_or_text)
    try:
        doc = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ManifestError(f"manifest is not valid JSON: {exc}") from exc
    return validate(doc, allow_file_urls)


def pick_runtime(doc: dict, target: str) -> dict | None:
    for rt in doc.get("runtimes", []):
        if rt["target"] == target:
            return rt
    return None


def edition_models(doc: dict, edition: str, allow_file_urls: bool = False) -> tuple[list[dict], list[dict]]:
    """Split manifest models into (eligible for edition, excluded with reasons)."""
    from .records import eligible
    ok, excluded = [], []
    for m in doc.get("models", []):
        good, reason = eligible(m, edition, allow_file_urls)
        (ok if good else excluded).append(m if good else {"id": m.get("id"), "reason": reason})
    return ok, excluded


def pick_model(doc: dict, hardware: dict, model_id: str | None = None, edition: str | None = None,
               allow_file_urls: bool = False) -> dict | None:
    """Choose the model for this device within an edition, or the named one.

    If the manifest locks ``defaults`` for the edition, the default for the device profile is used,
    stepping down one profile at a time when that default does not fit (RAM, disk, arch) or is not
    eligible. Only editions without a defaults table fall back to the largest model that fits.
    """
    models = doc.get("models", []) if edition is None else edition_models(doc, edition, allow_file_urls)[0]
    total = (hardware.get("memory") or {}).get("total_mib") or 0
    disk = hardware.get("disk_free_mib")
    arch = hardware.get("arch")
    limit = PROFILE_ORDER.index(hardware.get("profile", "lightweight"))

    def fits_device(m):
        hw = m["min_hardware"]
        if hw["ram_mib"] > total:
            return False
        if disk is not None and hw["disk_mib"] > disk:
            return False
        if hw.get("arch") and arch not in hw["arch"]:
            return False
        return PROFILE_ORDER.index(m["profile"]) <= limit

    if model_id:
        return next((m for m in models if m["id"] == model_id and fits_device(m)), None)

    table = (doc.get("defaults") or {}).get(edition) if edition else None
    if table is not None:
        by_id = {m["id"]: m for m in models}
        candidates = []
        for profile in reversed(PROFILE_ORDER[:limit + 1]):
            m = by_id.get(table.get(profile, ""))
            if m is not None and fits_device(m) and m not in candidates:
                candidates.append(m)
        if hardware.get("os") == "android":
            # Provisioning is safe even when inference must wait. Prefer the
            # first launch-admissible default, else stage the smallest default.
            for m in candidates:
                if launch_admission(m, hardware)["allowed"]:
                    return m
            return min(candidates, key=lambda m: m["size"], default=None)
        return candidates[0] if candidates else None
    fits = [m for m in models if fits_device(m)]
    fits.sort(key=lambda m: (PROFILE_ORDER.index(m["profile"]), m["size"]), reverse=True)
    return fits[0] if fits else None


def launch_admission(model: dict, hardware: dict) -> dict:
    """Conservative launch policy, not a measured model RAM requirement.

    The Android 2 GiB floor preserves the physical acceptance gate. Do not
    infer safety from total RAM or count swap as available physical memory.
    """
    mobile = hardware.get("os") == "android"
    size = model.get("size", model.get("model_size"))
    minimum = (model.get("min_hardware") or {}).get("ram_mib", model.get("min_ram_mib", 0))
    available = (hardware.get("memory") or {}).get("available_mib")
    total = (hardware.get("memory") or {}).get("total_mib")
    context = model.get("context_default", model.get("ctx_size", 2048))
    valid = (type(size) is int and size > 0 and type(minimum) is int and minimum >= 0
             and type(context) is int and context > 0)
    # Weight bytes plus provisional runtime/reserve margin; never a measured
    # peak RSS claim. Android context remains bounded until device benchmarks.
    required = max(2048 if mobile else 1024, minimum,
                   (size + 1048575) // 1048576 + 1024) if valid else None
    known = (type(available) is int and type(total) is int
             and 0 <= available <= total and total > 0)
    allowed = bool(valid and known and available >= required)
    return {"allowed": allowed, "reason": ("admitted" if allowed else
            "invalid_model_resource_metadata" if not valid else
            "memory_unknown" if not known else "insufficient_available_memory"),
            "available_mib": available, "required_mib": required,
            "estimate_only": True, "context": min(context, 512) if mobile and valid else context,
            "default_threads": 2 if mobile else None}
