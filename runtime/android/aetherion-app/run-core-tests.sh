#!/usr/bin/env bash
# Compile and run the Aetherion Android app's platform-independent core tests on a plain JVM.
# No Android SDK, Gradle or network needed. Requires JDK 11+ and python3 (for the fake runtime).
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo="$(cd "$here/../../.." && pwd)"
out="$(mktemp -d)"
trap 'rm -rf "$out"' EXIT
mapfile -t sources < <(find "$here/core/src/main/java" "$here/core/src/test/java" -name '*.java' | sort)
javac -Xlint:all -Werror --release 11 -d "$out" "${sources[@]}"
java -cp "$out" org.aift.aetherion.core.CoreTests \
  "$repo/runtime/bootstrap/manifests/aetherion-models.v1.json" \
  "$here/core/src/test/resources/parity-vectors.json" \
  "$repo/tests/fixtures/fake_llama_server.py" \
  "$repo/tests/gateway_contract.py"

# Signed update metadata and bounded APK verification (no network or Android SDK).
java -cp "$out" org.aift.aetherion.core.UpdatePolicyTests

# Atomic admission for active runtime work and installation preparation.
java -cp "$out" org.aift.aetherion.core.MaintenanceGateTests
