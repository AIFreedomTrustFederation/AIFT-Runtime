#!/usr/bin/env bash
# Single-command Aetherion device acceptance (Termux on Android, or any Linux host).
#
#   bash runtime/android/acceptance/aetherion-android-acceptance.sh [--archive FILE --attest] [...]
#
# Runs `aetherion-bootstrap acceptance` against the INSTALLED slot (run `install` first) and writes
# record.json + record.md under $AETHERION_HOME/acceptance/<UTC timestamp>/ (or --out DIR).
# It starts only its own gateway on free ports and never stops or restarts existing services.
# Exit codes: 0 physical PASS · 4 INCOMPLETE (provenance not fully verified) · 10 non-physical PASS · 1 FAIL · 3 BLOCKED.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
bootstrap="$(cd "$here/../../bootstrap" && pwd)"

if ! command -v python3 >/dev/null 2>&1; then
  echo "python3 is required (Termux: pkg install python)" >&2
  exit 2
fi

export PYTHONPYCACHEPREFIX="${TMPDIR:-/tmp}/aetherion-acceptance-pycache"
export PYTHONPATH="$bootstrap${PYTHONPATH:+:$PYTHONPATH}"
exec python3 -m aetherion_bootstrap acceptance "$@"
