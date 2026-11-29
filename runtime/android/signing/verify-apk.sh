#!/usr/bin/env bash
# Verify an APK's signature and that its signing certificate matches the pinned SHA-256 fingerprint.
# Usage: verify-apk.sh APK EXPECTED_CERT_SHA256   (fingerprint: 64 hex chars, colons optional)
# Works for debug acceptance too: pass the debug certificate's fingerprint.
set -Eeuo pipefail

apk="${1:?apk}"
want="$(printf '%s' "${2:?expected certificate sha256}" | tr -d ':' | tr 'A-F' 'a-f')"
[[ "$want" =~ ^[0-9a-f]{64}$ ]] || { echo "expected fingerprint must be 64 hex characters" >&2; exit 2; }
apksigner="$(command -v apksigner || printf "%s\n" "${ANDROID_HOME:-/usr/local/lib/android/sdk}"/build-tools/*/apksigner | sort -V | tail -1)"
[ -x "$apksigner" ] || { echo "apksigner not found" >&2; exit 2; }

certs="$("$apksigner" verify --verbose --print-certs "$apk")"
got="$(printf '%s\n' "$certs" | sed -n 's/^Signer #1 certificate SHA-256 digest: //p' | head -1)"
if [ "$got" != "$want" ]; then
  echo "certificate mismatch: got ${got:-none}, expected $want" >&2
  exit 1
fi
printf '%s\n' "$certs" | grep -E '^Verified using v[0-9]+ scheme' || true
echo "OK: $apk signed by pinned certificate $want"
