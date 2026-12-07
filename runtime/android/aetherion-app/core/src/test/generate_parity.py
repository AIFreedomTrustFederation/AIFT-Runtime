#!/usr/bin/env python3
"""Generate admission/choice parity vectors from the Python bootstrap engine (the reference).

The Android app's Java port (core/src/main/java/org/aift/aetherion/core/Admission.java) must reproduce
these decisions exactly. Regenerate after any policy change:

    python3 runtime/android/aetherion-app/core/src/test/generate_parity.py
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[6]
sys.path.insert(0, str(ROOT / "runtime" / "bootstrap"))
from aetherion_bootstrap import hardware, manifest, resources  # noqa: E402

CATALOG = ROOT / "runtime" / "bootstrap" / "manifests" / "aetherion-models.v1.json"
OUT = Path(__file__).resolve().parent / "resources" / "parity-vectors.json"


def main() -> int:
    doc = json.loads(CATALOG.read_text())
    vectors = []
    for android in (True, False):
        for total in (3000, 5628, 7800, 12000, 16384):
            for avail in (900, 1358, 1667, 2047, 2048, 2100, 2600, 3200, 4500, 7000, 11000, 15000):
                if avail > total:
                    continue
                for disk in (500, 20000):
                    hw = {"os": "android" if android else "linux", "arch": "arm64", "cpu_count": 8,
                          "memory": {"total_mib": total, "available_mib": avail}, "disk_free_mib": disk,
                          "profile": hardware.select_profile(total)}
                    decision = resources.choose(doc, hw, "community")
                    per_model = {}
                    for m in doc["models"]:
                        la = manifest.launch_admission(m, hw)
                        ok, _, est = resources.admit({"model_size": m["size"], "model_sha256": m["sha256"],
                                                      "resources": m.get("resources"), "ctx_size": la["context"]},
                                                     hw, {})
                        per_model[m["id"]] = {"launch_allowed": la["allowed"], "launch_reason": la["reason"],
                                              "required_mib": la["required_mib"], "context": la["context"],
                                              "admit": ok, "estimate_mib": est["required_mib"]}
                    chosen = decision.get("model")
                    vectors.append({"android": android, "total_mib": total, "available_mib": avail, "disk_mib": disk,
                                    "profile": hw["profile"], "chosen": chosen["id"] if chosen else None,
                                    "launch_admissible_now": bool(decision.get("launch_admissible_now")),
                                    "models": per_model})
    OUT.write_text(json.dumps({"source": "runtime/bootstrap (Python reference)", "catalog": doc["version"],
                               "vectors": vectors}, indent=1, sort_keys=True) + "\n")
    print(f"wrote {len(vectors)} vectors to {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
