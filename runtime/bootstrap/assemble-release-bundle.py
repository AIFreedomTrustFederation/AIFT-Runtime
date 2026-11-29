#!/usr/bin/env python3
"""Assemble a DRAFT-ONLY Aetherion runtime release bundle (no model weights, ever).

Usage: assemble-release-bundle.py --version V --base-url URL --artifacts DIR --out DIR [--repo-root PATH]

Inputs: the CI artifacts aetherion-runtime-<target>.tar.gz and .tar.gz.sha256.
Output directory contents:
  aetherion-runtime-<target>.tar.gz(.sha256)  attested runtime archives (unchanged bytes)
  aetherion-release-manifest.json             aift.aetherion.release-manifest.v1, runtimes only
  THIRD-PARTY-NOTICES.txt                     identical copy found inside every archive
  LICENSE                                     AIFT-Runtime license (MIT)
  NOTICE.md                                   what is and is not in the release, how to verify
  SHA256SUMS                                  every file above
Refuses to run if any input looks like a model (".gguf" name or GGUF magic) or is not a
runtime archive, if a .sha256 does not match, or if archives disagree on their notices.
"""

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ARCHIVE_RE = re.compile(r"aetherion-runtime-([a-z]+-[a-z0-9]+)\.tar\.gz")
MAX_ARCHIVE = 256 * 1024 * 1024


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def archive_member(path: Path, name: str) -> bytes | None:
    """Return member ``*/name`` after checking that NO member of the archive is a model."""
    found = None
    with tarfile.open(path, "r:gz") as tar:
        for m in tar.getmembers():
            if not m.isfile():
                continue
            data = tar.extractfile(m).read()
            if m.name.endswith(".gguf") or data[:4] == b"GGUF":
                raise SystemExit(f"{path.name}: contains a model file ({m.name}); refusing")
            if m.name.endswith("/" + name):
                found = data
    return found


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--version", required=True)
    p.add_argument("--base-url", required=True)
    p.add_argument("--artifacts", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--repo-root", default=str(HERE.parents[1]))
    a = p.parse_args()
    src, out = Path(a.artifacts), Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    archives = []
    for f in sorted(src.rglob("*")):
        if not f.is_file():
            continue
        if f.suffix == ".gguf" or f.open("rb").read(4) == b"GGUF":
            raise SystemExit(f"{f}: model weights are never part of a runtime release")
        if ARCHIVE_RE.fullmatch(f.name):
            archives.append(f)
        elif not (f.name.endswith(".tar.gz.sha256") and ARCHIVE_RE.fullmatch(f.name[:-7])):
            raise SystemExit(f"{f}: unexpected file in artifacts")
    if not archives:
        raise SystemExit("no runtime archives found")
    notices = None
    for f in archives:
        if f.stat().st_size > MAX_ARCHIVE:
            raise SystemExit(f"{f.name}: larger than {MAX_ARCHIVE} bytes; refusing")
        side = f.with_name(f.name + ".sha256")
        if not side.is_file() or side.read_text().split()[0] != sha256(f):
            raise SystemExit(f"{f.name}: missing or mismatched .sha256")
        text = archive_member(f, "THIRD-PARTY-NOTICES.txt")
        if text is None:
            raise SystemExit(f"{f.name}: no THIRD-PARTY-NOTICES.txt inside the archive")
        if notices is not None and text != notices:
            raise SystemExit(f"{f.name}: third-party notices differ between archives")
        notices = text
        shutil.copy2(f, out / f.name)
        shutil.copy2(side, out / side.name)
    (out / "THIRD-PARTY-NOTICES.txt").write_bytes(notices)
    shutil.copy2(Path(a.repo_root) / "LICENSE", out / "LICENSE")
    subprocess.run([sys.executable, str(HERE / "make-runtime-manifest.py"), "--version", a.version,
                    "--base-url", a.base_url, "--out", str(out / "aetherion-release-manifest.json"),
                    *[str(out / f.name) for f in archives]], check=True)
    targets = sorted(ARCHIVE_RE.fullmatch(f.name).group(1) for f in archives)
    lock = json.loads((HERE / "llama-cpp.lock.json").read_text())
    (out / "NOTICE.md").write_text(f"""# Aetherion runtime {a.version} — DRAFT, not published

* Contents: CPU-only `llama-server` runtimes for {", ".join(targets)}, built in GitHub Actions from
  llama.cpp {lock.get("tag", "?")} (`{lock.get("commit", "?")}`), with GitHub artifact attestations.
* **No model weights.** Models are downloaded by the user's own bootstrap from their upstream
  publishers (Hugging Face URLs pinned to a commit revision and SHA-256 in the model catalog), under
  their own licenses. The Community Edition installs only permissively licensed models. The Research
  Edition (Qwen Research License) is opt-in and limited to non-commercial research and evaluation.
  Genesis models are in development and none is release-eligible.
* Licenses: AIFT-Runtime is MIT (`LICENSE`). llama.cpp/ggml and every vendored component compiled
  into `llama-server` are listed with their license texts in `THIRD-PARTY-NOTICES.txt`, which is also
  inside every archive.
* Verify: `sha256sum -c SHA256SUMS` and
  `gh attestation verify aetherion-runtime-<target>.tar.gz --repo AIFreedomTrustFederation/AIFT-Runtime`.
* Status: a draft for owner review. Physical-device acceptance is recorded separately and is
  not implied by this bundle.
""", encoding="utf-8")
    sums = [f"{sha256(f)}  {f.name}" for f in sorted(out.iterdir()) if f.is_file() and f.name != "SHA256SUMS"]
    (out / "SHA256SUMS").write_text("\n".join(sums) + "\n")
    print(json.dumps({"version": a.version, "out": str(out), "files": sorted(x.name for x in out.iterdir())}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
