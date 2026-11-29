#!/usr/bin/env python3
"""Write an aift.aetherion.release-manifest.v1 document for built runtime archives.

Usage: make-runtime-manifest.py --version V --base-url URL --out manifest.json ARCHIVE...
Runtime entries only: model entries are added separately, and only after the
model's license and redistribution terms are confirmed and approved.
"""

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from aetherion_bootstrap import manifest  # noqa: E402


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--version", required=True)
    p.add_argument("--base-url", required=True)
    p.add_argument("--channel", default="preview")
    p.add_argument("--repository", default="AIFreedomTrustFederation/AIFT-Runtime")
    p.add_argument("--out", required=True)
    p.add_argument("archives", nargs="+")
    a = p.parse_args()
    lock = json.loads((Path(__file__).resolve().parent / "llama-cpp.lock.json").read_text())
    runtimes = []
    for path in map(Path, a.archives):
        m = re.fullmatch(r"aetherion-runtime-([a-z]+-[a-z0-9]+)\.tar\.gz", path.name)
        if not m:
            raise SystemExit(f"unexpected archive name: {path.name}")
        data = path.read_bytes()
        runtimes.append({
            "target": m.group(1), "format": "tar.gz",
            "entrypoint": f"aetherion-runtime-{m.group(1)}/bin/llama-server",
            "urls": [f"{a.base_url.rstrip('/')}/{path.name}"],
            "sha256": hashlib.sha256(data).hexdigest(), "size": len(data),
            "license": {"id": "MIT", "redistribution": "allowed", "url": f"{lock['repository']}/blob/{lock['commit']}/LICENSE"},
            "upstream": {"repo": lock["repository"], "tag": lock["tag"], "commit": lock["commit"]},
            "provenance": {"type": "github-attestation", "repository": a.repository,
                           "verify": f"gh attestation verify {path.name} --repo {a.repository}"},
        })
    doc = {"schema": "aift.aetherion.release-manifest.v1", "version": a.version, "channel": a.channel,
           "runtimes": sorted(runtimes, key=lambda r: r["target"]), "models": []}
    manifest.validate(doc)
    Path(a.out).write_text(json.dumps(doc, indent=2) + "\n")
    print(a.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
