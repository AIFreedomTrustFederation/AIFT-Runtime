#!/usr/bin/env bash
# Prefer the installed workspace runtime; fall back to this checkout.
if [ -z "${AIFT_RUNTIME_DIR:-}" ]; then
  if [ -d "$HOME/AIFT/runtime" ]; then AIFT_RUNTIME_DIR="$HOME/AIFT/runtime"
  else AIFT_RUNTIME_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"; fi
fi
source "$AIFT_RUNTIME_DIR/common.sh"
source "$AIFT_RUNTIME_DIR/repo.sh"

aift_graph() {
  local out="$AIFT_REPORTS/federation-graph.txt"

  {
    echo "AI Freedom Trust Federation"
    echo "├── Control Plane"
    echo "│   ├── $AIFT_WORKSPACE/aift-os.sh"
    echo "│   ├── $AIFT_WORKSPACE/runtime"
    echo "│   ├── $AIFT_REGISTRY/federation-index.json"
    echo "│   └── $AIFT_INTEL/federation-intelligence.json"

    while IFS= read -r p; do
      echo "├── $(repo_name "$p")"
      echo "│   ├── Language: $(detect_language "$p")"
      echo "│   └── Runtime: $(detect_runtime "$p")"
    done < <(repo_paths)

    echo "└── Principle"
    echo "    └── One workspace, many sovereign repositories, shared local-first runtime"
  } > "$out"

  cat "$out"
}
