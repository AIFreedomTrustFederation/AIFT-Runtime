#!/usr/bin/env bash
# Prefer the installed workspace runtime; fall back to this checkout.
if [ -z "${AIFT_RUNTIME_DIR:-}" ]; then
  if [ -d "$HOME/AIFT/runtime" ]; then AIFT_RUNTIME_DIR="$HOME/AIFT/runtime"
  else AIFT_RUNTIME_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"; fi
fi
source "$AIFT_RUNTIME_DIR/common.sh"

aift_doctor() {
  echo "======================================"
  echo " AIFT Runtime Doctor"
  echo "======================================"
  echo "Workspace: $AIFT_WORKSPACE"
  echo "Runtime: $AIFT_WORKSPACE/runtime"
  echo "Repos: $(repo_paths | wc -l | tr -d ' ')"
  command -v git >/dev/null && echo "✅ git" || echo "❌ git"
  command -v gh >/dev/null && echo "✅ gh" || echo "⚠️ gh missing"
  command -v npm >/dev/null && echo "✅ npm" || echo "⚠️ npm missing"
}
