#!/usr/bin/env bash
# Prefer the installed workspace runtime; fall back to this checkout.
if [ -z "${AIFT_RUNTIME_DIR:-}" ]; then
  if [ -d "$HOME/AIFT/runtime" ]; then AIFT_RUNTIME_DIR="$HOME/AIFT/runtime"
  else AIFT_RUNTIME_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"; fi
fi
source "$AIFT_RUNTIME_DIR/common.sh"
source "$AIFT_RUNTIME_DIR/pull.sh"
source "$AIFT_RUNTIME_DIR/registry.sh"
source "$AIFT_RUNTIME_DIR/intel.sh"
source "$AIFT_RUNTIME_DIR/dashboard.sh"
source "$AIFT_RUNTIME_DIR/graph.sh"
source "$AIFT_RUNTIME_DIR/doctor.sh"
source "$AIFT_RUNTIME_DIR/verify.sh"
source "$AIFT_RUNTIME_DIR/push.sh"

aift_update() {
  echo "======================================"
  echo " AIFT Full Update Workflow"
  echo "======================================"

  aift_pull || return $?
  aift_registry
  aift_intelligence
  aift_dashboard
  aift_graph
  aift_doctor
  aift_verify
  aift_push
}
