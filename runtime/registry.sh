#!/usr/bin/env bash
# Prefer the installed workspace runtime; fall back to this checkout.
if [ -z "${AIFT_RUNTIME_DIR:-}" ]; then
  if [ -d "$HOME/AIFT/runtime" ]; then AIFT_RUNTIME_DIR="$HOME/AIFT/runtime"
  else AIFT_RUNTIME_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"; fi
fi
source "$AIFT_RUNTIME_DIR/common.sh"
source "$AIFT_RUNTIME_DIR/repo.sh"

aift_registry() {
  local out="$AIFT_REGISTRY/federation-index.json"

  echo "Building registry: $out"

  {
    echo "{"
    echo '  "generatedAt": "'"$(date -u +"%Y-%m-%dT%H:%M:%SZ")"'",'
    echo '  "workspace": "'"$(json_escape "$AIFT_WORKSPACE")"'",'
    echo '  "repositories": ['

    local first=1
    local p name branch commit changed language runtime
    while IFS= read -r p; do
      [[ -n "$p" ]] || continue
      [ "$first" = 0 ] && echo ","
      first=0

      name="$(repo_name "$p")"
      branch="$(git_branch "$p")"
      commit="$(git_commit "$p")"
      changed="$(git_changed_count "$p")"
      language="$(detect_language "$p")"
      runtime="$(detect_runtime "$p")"

      cat <<JSON
    {
      "name": "$(json_escape "$name")",
      "path": "$(json_escape "$p")",
      "branch": "$(json_escape "$branch")",
      "commit": "$(json_escape "$commit")",
      "changedFiles": $changed,
      "language": "$(json_escape "$language")",
      "runtime": "$(json_escape "$runtime")",
      "repoManifest": "$(json_escape "$p/aift.repo.json")",
      "federationDoc": "$(json_escape "$p/FEDERATION.md")"
    }
JSON
    done < <(repo_paths)

    echo
    echo "  ]"
    echo "}"
  } > "$out"

  echo "Registry written."
}
