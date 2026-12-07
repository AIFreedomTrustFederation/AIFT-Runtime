#!/usr/bin/env bash
# Universal Desktop <-> Android gateway interoperability: runs the website's own Phase II browser
# acceptance suite (real-gateway mode) against the app's Java gateway stack on 127.0.0.1:8796,
# with the fake llama-server as the model (no inference quality is claimed).
#
#   bash runtime/android/aetherion-app/run-desktop-interop.sh /path/to/www.aifreedomtrust.com
#
# Needs: JDK 11+, python3, node + Playwright + Chrome (as the website's CI uses), ports 4179 and
# 8796 free. Leaves nothing running.
set -euo pipefail
site_repo="$(cd "${1:?website checkout}" && pwd)"
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo="$(cd "$here/../../.." && pwd)"
work="$(mktemp -d)"
pids=()
cleanup() { for p in "${pids[@]}"; do kill "$p" 2>/dev/null || true; done; wait 2>/dev/null || true; rm -rf "$work"; }
trap cleanup EXIT
for port in 4179 8796; do
  if (exec 3<>"/dev/tcp/127.0.0.1/$port") 2>/dev/null; then echo "127.0.0.1:$port is in use; not touching it" >&2; exit 3; fi
done
mapfile -t sources < <(find "$here/core/src/main/java" "$here/core/src/test/java" -name '*.java' | sort)
javac --release 11 -d "$work/classes" "${sources[@]}"
python3 "$site_repo/scripts/stage_public_site.py" --out "$work/site" > "$work/stage.log"
node "$site_repo/tests/serve-with-headers.mjs" "$work/site" 4179 > "$work/site.log" 2>&1 & pids+=($!)
java -cp "$work/classes" org.aift.aetherion.core.GatewayInterop "$repo/tests/fixtures/fake_llama_server.py" 8796 \
  "$work/code" 4000 http://127.0.0.1:4179 > "$work/gateway.log" 2>&1 & pids+=($!)
for _ in $(seq 100); do grep -q '"event":"serving"' "$work/gateway.log" 2>/dev/null && break; sleep 0.2; done
grep -q '"event":"serving"' "$work/gateway.log" || { cat "$work/gateway.log" >&2; exit 1; }
cd "$site_repo"
AIFT_OS_BASE=http://127.0.0.1:4179/ AIFT_OS_ARTIFACTS="$work/artifacts" AIFT_GATEWAY_CODE_FILE="$work/code" \
  AIFT_GATEWAY_REAL=1 AIFT_GATEWAY_IDLE_MS=4000 node tests/aift-os-phase2-browser.mjs
