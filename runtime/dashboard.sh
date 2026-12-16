#!/usr/bin/env bash
# Prefer the installed workspace runtime; fall back to this checkout.
if [ -z "${AIFT_RUNTIME_DIR:-}" ]; then
  if [ -d "$HOME/AIFT/runtime" ]; then AIFT_RUNTIME_DIR="$HOME/AIFT/runtime"
  else AIFT_RUNTIME_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"; fi
fi
source "$AIFT_RUNTIME_DIR/common.sh"
source "$AIFT_RUNTIME_DIR/repo.sh"

aift_dashboard() {
  local out="$AIFT_REPORTS/federation-dashboard.md"

  {
    echo "# AIFT Federation Dashboard"
    echo
    echo "Generated: $(date -u +"%Y-%m-%dT%H:%M:%SZ")"
    echo
    echo "Workspace: \`$AIFT_WORKSPACE\`"
    echo
    while IFS= read -r p; do
      echo "## $(repo_name "$p")"
      echo
      echo "- Branch: \`$(git_branch "$p")\`"
      echo "- Commit: \`$(git_commit "$p")\`"
      echo "- Changed files: \`$(git_changed_count "$p")\`"
      echo "- Language: \`$(detect_language "$p")\`"
      echo "- Runtime: \`$(detect_runtime "$p")\`"
      echo
    done < <(repo_paths)
  } > "$out"

  echo "Dashboard written: $out"
}
