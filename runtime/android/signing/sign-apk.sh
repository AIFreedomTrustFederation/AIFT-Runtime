#!/usr/bin/env bash
# Sign an UNSIGNED, already-aligned release APK with the owner's key, then verify it.
# Used only by .github/workflows/aetherion-android-sign.yml behind a disabled gate.
# Inputs (environment): KEYSTORE_FILE, KEYSTORE_PASSWORD, KEY_ALIAS, KEY_PASSWORD, EXPECTED_CERT_SHA256.
# Never echo secrets; never write the keystore anywhere but the runner temp dir passed in.
set -Eeuo pipefail

in="${1:?unsigned apk}"
out="${2:?signed apk output}"
: "${KEYSTORE_FILE:?}" "${KEYSTORE_PASSWORD:?}" "${KEY_ALIAS:?}" "${KEY_PASSWORD:?}" "${EXPECTED_CERT_SHA256:?}"

apksigner="$(command -v apksigner || printf "%s\n" "${ANDROID_HOME:-/usr/local/lib/android/sdk}"/build-tools/*/apksigner | sort -V | tail -1)"
zipalign="$(dirname "$apksigner")/zipalign"
[ -x "$apksigner" ] || { echo "apksigner not found" >&2; exit 2; }

"$zipalign" -c -P 16 -v 4 "$in" >/dev/null   # 16 KiB page alignment for native libs (Android 15+)
"$apksigner" sign --ks "$KEYSTORE_FILE" --ks-key-alias "$KEY_ALIAS" \
  --ks-pass env:KEYSTORE_PASSWORD --key-pass env:KEY_PASSWORD \
  --v2-signing-enabled true --v3-signing-enabled true --out "$out" "$in"
"$(dirname "$0")/verify-apk.sh" "$out" "$EXPECTED_CERT_SHA256"
