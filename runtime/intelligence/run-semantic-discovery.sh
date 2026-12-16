#!/usr/bin/env bash
# Prefer the installed workspace runtime; fall back to this checkout.
if [ -z "${AIFT_RUNTIME_DIR:-}" ]; then
  if [ -d "$HOME/AIFT/runtime" ]; then AIFT_RUNTIME_DIR="$HOME/AIFT/runtime"
  else AIFT_RUNTIME_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"; fi
fi

python3 \
$AIFT_RUNTIME_DIR/intelligence/semantic-discovery.py

