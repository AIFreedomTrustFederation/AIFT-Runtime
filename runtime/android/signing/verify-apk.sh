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
# apksigner prints "Signer #1 certificate SHA-256 digest: …" or, in newer build tools,
# scheme-prefixed "V2 Signer: certificate SHA-256 digest: …" lines. Every reported scheme must
# name the same single certificate, and it must be the pinned one.
digests="$(sed -nE 's/^(Signer #[0-9]+|V[0-9]+(\.[0-9]+)? Signer):? certificate SHA-256 digest: ([0-9a-f]{64})$/\3/p' <<<"$certs" | sort -u)"
count="$(grep -c . <<<"$digests" || true)"
if [ "$count" != 1 ]; then
  echo "expected exactly one signing certificate, found ${count:-0}" >&2
  exit 1
fi
got="$digests"
if [ "$got" != "$want" ]; then
  echo "certificate mismatch: got $got, expected $want" >&2
  exit 1
fi
grep -E '^Verified using v[0-9]+ scheme' <<<"$certs" || true
echo "OK: $apk signed by pinned certificate $want"
