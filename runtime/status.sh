#!/usr/bin/env bash
# Prefer the installed workspace runtime; fall back to this checkout.
if [ -z "${AIFT_RUNTIME_DIR:-}" ]; then
  if [ -d "$HOME/AIFT/runtime" ]; then AIFT_RUNTIME_DIR="$HOME/AIFT/runtime"
  else AIFT_RUNTIME_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"; fi
fi
source "$AIFT_RUNTIME_DIR/common.sh"

aift_status() {
  while IFS= read -r p; do
    echo
    echo "======================================"
    echo "$(repo_name "$p")"
    echo "======================================"
    echo "Branch: $(git_branch "$p")"
    echo "Commit: $(git_commit "$p")"
    echo "Changed files: $(git_changed_count "$p")"
    cd "$p"
    git status --short || true
  done < <(repo_paths)
}
