#!/usr/bin/env bash
# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.
#
# Shows or sets the warm-pool (standby pool) size of hosted agents.
# Usage:
#   ./set-warm-pool.sh                    # status of the four demo agents
#   ./set-warm-pool.sh 1                  # one standby session per demo agent
#   ./set-warm-pool.sh 1 travel-concierge # only one agent
#   ./set-warm-pool.sh 0                  # turn the pools off
#   ./set-warm-pool.sh --wait 2           # set, then wait until the cluster matches
#   ./set-warm-pool.sh --delete-sessions --wait 0   # also end live conversations: 0 pods
# This is the Bash version; set-warm-pool.ps1 is for PowerShell (pwsh).
# Env: FOUNDRY_PROJECT_ENDPOINT (else read from the demo azd env), KUBE_CONTEXT (optional),
#      TIMEOUT_SECONDS for --wait (default 300).
# Requires: az, curl, jq, kubectl.
set -euo pipefail

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

wait=false
delete_sessions=false
args=()
for arg in "$@"; do
  case "$arg" in
    --wait|-w|-Wait) wait=true ;;
    --delete-sessions|-DeleteSessions) delete_sessions=true ;;
    *) args+=("$arg") ;;
  esac
done
set -- "${args[@]+"${args[@]}"}"

# shellcheck source=common.sh
source "$script_dir/common.sh"

size="${1:-}"
shift || true
agents=("$@")
[[ ${#agents[@]} -eq 0 ]] && agents=("${DEMO_AGENTS[@]}")

if [[ -n "$size" ]]; then
  if ! [[ "$size" =~ ^[0-9]+$ ]] || (( size > 50 )); then
    echo "Size must be an integer between 0 and 50." >&2
    exit 1
  fi
  for agent in "${agents[@]}"; do
    set_pool_size "$agent" "$size"
    echo "  [set] $agent standby_pool.size=$size"
  done
fi

if [[ "$delete_sessions" == true ]]; then
  for agent in "${agents[@]}"; do
    for s in $(active_sessions "$agent"); do
      delete_session "$agent" "$s"
      echo "  [deleted] $agent session ${s:0:12}..."
    done
  done
fi

if [[ "$wait" == true && -n "$size" ]]; then
  timeout="${TIMEOUT_SECONDS:-300}"
  deadline=$((SECONDS + timeout))
  echo "Waiting for the cluster to match (timeout ${timeout}s)..."
  while true; do
    pods="$(sandbox_pods)"
    done_all=true
    for agent in "${agents[@]}"; do
      read -r standby _ running total <<<"$(agent_pod_summary "$agent" "$pods")"
      leftover=$standby
      [[ "$delete_sessions" == true ]] && leftover=$total
      if (( size == 0 && leftover > 0 )) || (( size > 0 && (standby < size || running < total) )); then
        done_all=false
      fi
    done
    [[ "$done_all" == true ]] && break
    if (( SECONDS > deadline )); then
      echo "Warning: the pools didn't reach size $size in ${timeout}s. Check node capacity." >&2
      break
    fi
    sleep 5
  done
fi

pods="$(sandbox_pods)"
printf '%-26s %-9s %-8s %-8s %-8s\n' AGENT POOLSIZE STANDBY SESSIONS RUNNING
for agent in "${agents[@]}"; do
  read -r standby sessions running _ <<<"$(agent_pod_summary "$agent" "$pods")"
  printf '%-26s %-9s %-8s %-8s %-8s\n' "$agent" "$(get_pool_size "$agent")" "$standby" "$sessions" "$running"
done
