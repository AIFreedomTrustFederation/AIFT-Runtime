#!/usr/bin/env bash
# One command: install the Community model from a downloaded, attested runtime archive, run the
# device acceptance harness, and bundle the evidence.
#
#   bash runtime/android/acceptance/install-and-accept.sh \
#        aetherion-runtime-android-arm64.tar.gz [--accept-license Apache-2.0] [harness options...]
#
# The archive is a CI artifact of the exact commit under test (download it with
# `gh run download <run-id> -n aetherion-runtime-android-arm64`). Its SHA-256 is recorded and
# re-checked by the harness; with `gh` installed the build attestation is verified too.
# Model licences are accepted only by you, with --accept-license (nothing is accepted for you).
# Installation downloads the model but does not start it; the acceptance run applies the
# 2048 MiB Android floor before launching anything and never stops other services.
#
# Output: $AETHERION_HOME/acceptance/<UTC>/ with record.json, record.md, install.json, detect.json,
# SHA256SUMS, and evidence.tar.gz next to it. Exit code: the harness verdict (0 physical PASS,
# 4 INCOMPLETE, 10 non-physical PASS, 1 FAIL, 3 BLOCKED); 2 usage; 5 install refused.
set -euo pipefail

archive="${1:-}"
[[ -n "$archive" && -f "$archive" ]] || { sed -n '2,19p' "$0" >&2; exit 2; }
shift
license=()
harness=()
while (($#)); do
  case "$1" in
    --accept-license) license=(--accept-license "${2:?licence id}"); shift 2 ;;
    *) harness+=("$1"); shift ;;
  esac
done

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo="$(cd "$here/../../.." && pwd)"
B="$repo/runtime/bootstrap/aetherion-bootstrap"
catalog="${AETHERION_CATALOG:-$repo/runtime/bootstrap/manifests/aetherion-models.v1.json}"  # override: tests only
archive="$(cd "$(dirname "$archive")" && pwd)/$(basename "$archive")"
case "$(basename "$archive")" in
  aetherion-runtime-android-arm64.tar.gz) target=android-arm64 ;;
  aetherion-runtime-linux-x64.tar.gz) target=linux-x64 ;;
  aetherion-runtime-linux-arm64.tar.gz) target=linux-arm64 ;;
  *) echo "unrecognised runtime archive name: $(basename "$archive")" >&2; exit 2 ;;
esac

stamp="$(date -u +%Y%m%dT%H%M%SZ)"
home="${AETHERION_HOME:-}"
if [[ -z "$home" ]]; then
  home="$(PYTHONPATH="$repo/runtime/bootstrap" python3 -c 'from aetherion_bootstrap import install; print(install.default_home())')"
fi
out="$home/acceptance/$stamp"
mkdir -p "$out"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

# Local runtime manifest for exactly this archive (digest pinned; the archive is not modified).
python3 - "$archive" "$target" "$work/runtime.json" <<'PY'
import hashlib, json, os, sys
path, target, dest = sys.argv[1:4]
h = hashlib.sha256()
with open(path, "rb") as f:
    for chunk in iter(lambda: f.read(1 << 20), b""):
        h.update(chunk)
json.dump({"schema": "aift.aetherion.release-manifest.v1", "version": "local-" + h.hexdigest()[:12], "channel": "test",
           "runtimes": [{"target": target, "format": "tar.gz",
                         "entrypoint": f"aetherion-runtime-{target}/bin/llama-server", "urls": ["file://" + path],
                         "sha256": h.hexdigest(), "size": os.path.getsize(path),
                         "license": {"id": "MIT", "redistribution": "allowed"}}],
           "models": []}, open(dest, "w"))
print(f"runtime archive {os.path.basename(path)} sha256 {h.hexdigest()}")
PY

"$B" --home "$home" detect > "$out/detect.json"
rc=0
"$B" --home "$home" install --manifest "$work/runtime.json" --manifest "$catalog" --allow-file-urls \
  "${license[@]}" > "$out/install.json" || rc=$?
if ((rc != 0)); then
  echo "install refused (exit $rc); see $out/install.json and the message above. Nothing was started." >&2
  [[ $rc == 4 ]] && echo "If you have read the model licence, re-run with --accept-license <id>." >&2
  exit 5
fi

# AETHERION_GH: path to gh, or empty to run without attestation (tests); default: gh on PATH.
gh_bin="${AETHERION_GH-$(command -v gh || true)}"
attest=()
[[ -n "$gh_bin" && -x "$gh_bin" ]] && attest=(--attest)
rc=0
AETHERION_HOME="$home" bash "$here/aetherion-android-acceptance.sh" --archive "$archive" "${attest[@]}" \
  --out "$out" "${harness[@]}" || rc=$?

(cd "$out" && sha256sum record.json record.md install.json detect.json > SHA256SUMS)
tar -czf "$out.evidence.tar.gz" -C "$(dirname "$out")" "$(basename "$out")"
echo "evidence: $out.evidence.tar.gz (sha256 $(sha256sum "$out.evidence.tar.gz" | cut -d' ' -f1))"
[[ ${#attest[@]} -eq 0 ]] && echo "note: gh is not available, so the build attestation was not verified (verdict at best INCOMPLETE on a phone)." >&2
exit "$rc"
