#!/usr/bin/env bash
# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.
#
# Measures session start latency for one agent: cold (pool 0, no pods), then
# pooled (pool 1, standby pod Running). Restores the original pool size and
# deletes the probe sessions. Existing sessions of the agent are deleted.
# Usage: ./measure-cold-start.sh [agent] [prompt]
# Requires: az, curl, jq, kubectl.
set -euo pipefail

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=common.sh
source "$script_dir/common.sh"

agent="${1:-travel-city-guide}"
prompt="${2:-Name one landmark in Los Angeles in five words.}"
timeout="${TIMEOUT_SECONDS:-300}"
original_size="$(get_pool_size "$agent")"
trap 'set_pool_size "$agent" "$original_size"; echo "Restored $agent standby_pool.size=$original_size"' EXIT

wait_for() { # wait_for <jq-filter-returning-bool> <description>
  local deadline=$((SECONDS + timeout))
  until [[ "$(sandbox_pods | jq --arg a "$agent" "$1")" == "true" ]]; do
    (( SECONDS > deadline )) && { echo "Timed out waiting for $2." >&2; exit 1; }
    sleep 5
  done
}

probe() { # probe <mode> -> prints a JSON sample
  local headers body start end
  headers="$(mktemp)"
  body="$(jq -n --arg p "$prompt" '{input: $p}')"
  start=$(date +%s.%N)
  curl -sS --fail-with-body -D "$headers" -o /dev/null -X POST \
    "$ENDPOINT/agents/$agent/endpoint/protocols/openai/responses?api-version=$API_VERSION" \
    -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -d "$body"
  end=$(date +%s.%N)
  hdr() { grep -i "^$1:" "$headers" | head -1 | cut -d' ' -f2- | tr -d '\r'; }
  jq -n --arg mode "$1" --arg agent "$agent" --arg total "$(awk -v s="$start" -v e="$end" 'BEGIN { print e - s }')" \
    --arg start_type "$(hdr x-ms-debug-latency-session-start-type)" \
    --arg infra "$(hdr x-ms-debug-latency-infra-setup-ms)" \
    --arg ready "$(hdr x-ms-debug-latency-container-readiness-ms)" \
    --arg resp "$(hdr x-ms-debug-latency-container-response-ms)" \
    --arg session "$(hdr x-agent-session-id)" \
    '{mode: $mode, agent: $agent, total_s: (($total | tonumber) * 10 | round / 10),
      session_start_type: $start_type,
      infra_setup_ms: ($infra | tonumber? // null),
      container_readiness_ms: ($ready | tonumber? // null),
      container_response_ms: ($resp | tonumber? // null),
      session_id: $session}'
  rm -f "$headers"
}

echo "Cold: pool 0, waiting for $agent pods to drain..."
set_pool_size "$agent" 0
for s in $(active_sessions "$agent"); do delete_session "$agent" "$s"; done
wait_for '[.[] | select(.agent == $a)] | length == 0' "$agent pods to drain"
cold="$(probe cold)"
delete_session "$agent" "$(jq -r .session_id <<<"$cold")"

echo "Pooled: pool 1, waiting for a standby pod..."
set_pool_size "$agent" 1
wait_for '[.[] | select(.agent == $a and .standby and .phase == "Running")] | length >= 1' "a Running standby pod"
# A standby pod can be Running before Foundry marks it claimable.
sleep "${SETTLE_SECONDS:-15}"
pooled="$(probe pooled)"
delete_session "$agent" "$(jq -r .session_id <<<"$pooled")"

results_dir="$(dirname "$script_dir")/results"
mkdir -p "$results_dir"
file="$results_dir/$(date +%Y%m%d-%H%M%S)-$agent.json"
jq -n --arg agent "$agent" --arg prompt "$prompt" --arg at "$(date -Iseconds)" \
  --argjson cold "$cold" --argjson pooled "$pooled" \
  '{measured_at: $at, agent: $agent, prompt: $prompt, samples: [$cold, $pooled] | map(del(.session_id))}' | tee "$file"
echo "Saved $file"
