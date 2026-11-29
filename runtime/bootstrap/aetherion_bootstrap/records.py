"""Model provenance / licensing records and edition policy.

Every model entry in a release manifest must carry a ``record``
(``aift.aetherion.model-record.v1``). The installer refuses a model whose record
is missing, malformed, inconsistent with the artifact, or not release-eligible
for the edition being installed.

Editions
  community  default. Permissive (OSI) licenses that allow commercial use and
             redistribution. Installed without extra flags.
  research   opt-in. Non-commercial research/evaluation licenses (e.g. Qwen
             Research License). Requires --edition research AND
             --acknowledge-research-use; LICENSE and NOTICE are installed next
             to the model.
  genesis    reserved for future Federation-trained models; nothing installs yet.
"""

from __future__ import annotations

import re

SCHEMA_MODEL_RECORD = "aift.aetherion.model-record.v1"
EDITIONS = ("community", "research", "genesis")
INSTALLABLE_EDITIONS = ("community", "research")
PURPOSES = {"commercial", "research", "evaluation", "education", "personal"}
COMMUNITY_LICENSES = {"Apache-2.0", "MIT", "BSD-3-Clause"}
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
REVISION_RE = re.compile(r"^[0-9a-f]{40}$")
RESEARCH_ACK = ("I will use the Aetherion Research Edition only for non-commercial research or evaluation, "
                "as its model license requires.")


class RecordError(ValueError):
    pass


def _req(cond: bool, msg: str) -> None:
    if not cond:
        raise RecordError(msg)


def _https(url, allow_file: bool) -> bool:
    return isinstance(url, str) and (url.startswith("https://") or (allow_file and url.startswith("file://")))


def validate_record(model: dict, allow_file_urls: bool = False) -> dict:
    """Structural + consistency validation. Raises RecordError."""
    where = f"models[{model.get('id', '?')}].record"
    rec = model.get("record")
    _req(isinstance(rec, dict), f"{where}: provenance/licensing record is required")
    _req(rec.get("schema") == SCHEMA_MODEL_RECORD, f"{where}.schema: must be {SCHEMA_MODEL_RECORD}")
    _req(rec.get("edition") in EDITIONS, f"{where}.edition: one of {EDITIONS}")

    origin = rec.get("origin")
    _req(isinstance(origin, dict), f"{where}.origin: required")
    _req(isinstance(origin.get("repo"), str) and "/" in origin["repo"], f"{where}.origin.repo: 'owner/name' required")
    _req(isinstance(origin.get("revision"), str) and REVISION_RE.match(origin["revision"]) is not None,
         f"{where}.origin.revision: pinned 40-hex commit required")
    _req(isinstance(origin.get("file"), str) and origin["file"], f"{where}.origin.file: required")

    _req(rec.get("sha256") == model.get("sha256"), f"{where}.sha256: must equal the artifact sha256")
    _req(rec.get("size") == model.get("size"), f"{where}.size: must equal the artifact size")

    lic = rec.get("license")
    _req(isinstance(lic, dict), f"{where}.license: required")
    _req(isinstance(lic.get("id"), str) and lic["id"], f"{where}.license.id: required")
    _req(lic["id"] == (model.get("license") or {}).get("id"), f"{where}.license.id: must equal the artifact license id")
    _req(isinstance(lic.get("url"), str) and lic["url"].startswith("https://"), f"{where}.license.url: https URL required")
    _req(_https(lic.get("text_url"), allow_file_urls),
         f"{where}.license.text_url: https URL of the license text required")
    _req(isinstance(lic.get("text_sha256"), str) and SHA256_RE.match(lic["text_sha256"]) is not None,
         f"{where}.license.text_sha256: 64-hex required")
    _req(isinstance(lic.get("text_size"), int) and 0 < lic["text_size"] <= 1024 * 1024,
         f"{where}.license.text_size: byte size of the license text required")

    purposes = rec.get("permitted_purposes")
    _req(isinstance(purposes, list) and purposes and set(purposes) <= PURPOSES,
         f"{where}.permitted_purposes: non-empty subset of {sorted(PURPOSES)}")
    _req(isinstance(rec.get("redistribution_allowed"), bool), f"{where}.redistribution_allowed: boolean required")

    attr = rec.get("attribution")
    _req(isinstance(attr, dict), f"{where}.attribution: required")
    _req(isinstance(attr.get("notice_required"), bool), f"{where}.attribution.notice_required: boolean")
    if attr["notice_required"]:
        _req(isinstance(attr.get("notice_text"), str) and attr["notice_text"].strip(),
             f"{where}.attribution.notice_text: required when notice_required")

    tp = rec.get("training_provenance")
    _req(isinstance(tp, dict) and isinstance(tp.get("base_model"), str) and tp["base_model"]
         and isinstance(tp.get("developer"), str) and tp["developer"],
         f"{where}.training_provenance: base_model and developer required")

    mods = rec.get("modifications")
    _req(isinstance(mods, list) and all(isinstance(m, dict) and m.get("by") and m.get("change") for m in mods),
         f"{where}.modifications: list of {{by, change}} (empty list = unmodified upstream file)")

    _req(isinstance(rec.get("release_eligible"), bool), f"{where}.release_eligible: boolean required")

    # Edition policy consistency: a record cannot claim an edition its license does not support.
    if rec["edition"] == "community":
        _req(lic["id"] in COMMUNITY_LICENSES, f"{where}: community edition requires one of {sorted(COMMUNITY_LICENSES)}")
        _req("commercial" in purposes, f"{where}: community edition models must permit commercial use")
        _req(rec["redistribution_allowed"], f"{where}: community edition models must allow redistribution")
    if rec["edition"] == "research":
        _req("commercial" not in purposes, f"{where}: research edition is non-commercial")
        _req(attr["notice_required"], f"{where}: research edition requires a NOTICE")
    return rec


def eligible(model: dict, edition: str, allow_file_urls: bool = False) -> tuple[bool, str]:
    """Is this model installable in ``edition``? Returns (ok, reason)."""
    try:
        rec = validate_record(model, allow_file_urls)
    except RecordError as exc:
        return False, str(exc)
    if rec["edition"] != edition:
        return False, f"model {model['id']} belongs to the {rec['edition']} edition, not {edition}"
    if not rec["release_eligible"]:
        return False, f"model {model['id']} is not release-eligible (owner approval pending)"
    if edition not in INSTALLABLE_EDITIONS:
        return False, f"the {edition} edition is not available yet"
    return True, "ok"


def notice_file_text(model: dict) -> str:
    rec = model["record"]
    lines = [
        f"Aetherion model: {model.get('name', model['id'])} ({model['id']})",
        f"Edition: {rec['edition']}",
        f"Origin: https://huggingface.co/{rec['origin']['repo']} @ {rec['origin']['revision']} / {rec['origin']['file']}",
        f"SHA-256: {rec['sha256']}  Size: {rec['size']} bytes",
        f"License: {rec['license']['id']} ({rec['license']['url']})",
        f"Permitted purposes: {', '.join(rec['permitted_purposes'])}",
        f"Developer / base model: {rec['training_provenance']['developer']} / {rec['training_provenance']['base_model']}",
        "Modifications: " + ("none (unmodified upstream file)" if not rec["modifications"] else
                             "; ".join(f"{m['by']}: {m['change']}" for m in rec["modifications"])),
        "",
    ]
    if rec["attribution"].get("notice_text"):
        lines += [rec["attribution"]["notice_text"], ""]
    if rec["attribution"].get("display"):
        lines += [f"Required attribution: {rec['attribution']['display']}", ""]
    return "\n".join(lines)
